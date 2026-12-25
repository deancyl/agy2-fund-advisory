# -*- coding: utf-8 -*-
"""
v2.9.4 Batch 4 交易安全、回测代理与核心量化清雷回归测试（100% 纯合成数据，零真实隐私持仓）
====================================================================================
覆盖全部 6 项核心修复：
1. c_replace 4 道硬闸门（暂停申购/极严限购/QDII港股通/最短持有期/迷你清盘基/深度浮亏）
   + 买前安检 status=="暂停申购" 与 daily_limit<100 修复
   + 后置成对核验物理杜绝“拦截 BUY 却放行 SELL”卖空踏空
   + 禁止 need_renorm 缩水等额转换 + 诚实核算 1 折/原价补差费与回本周期；
2. 普通 SELL 分支补齐封闭锁定期拦截（180天锁仓 FOF 严禁卖出）；
3. build_custom_portfolio_backtest 根治 H00300 静默黑洞（按 classify_fund_asset_class 映射真实大类代理）
   + evaluate_goal_achievement 显式透出 lakehouse_weight_pct / proxy_fallback_ratio_pct / proxy_extrapolated_warning；
4. tail_sweep 真实阶梯赎回费（A<180d 0.5%、C<30d 0.5%）、QDII T+4~T+7 提醒、total_redemption_fee 100% 守恒
   + full_market_solved 同指数等价持仓防空转（005561 vs 008114）；
5. evaluate_today_rebalance_suitability 同步检查 market_lakehouse 滞后（>3 交易日强制 HOLD_ON）；
6. 清理残留错码（000058 / 001015 / 011860）与修复六维打分缺数逆向高分（55/60/55 + data_incomplete=True）。
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY_DIR = ROOT_DIR / "AGY2_FundAdvisory"
for _p in (str(ROOT_DIR), str(AGY_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _make_holding(
    code: str,
    name: str,
    share_class: str,
    mv: float,
    holding_days: int = 120,
    floating_pnl_pct: float = 2.0,
):
    from domain_models import FundHolding, HoldingBatch

    nav = 1.0
    cost_basis = round(mv / (1.0 + floating_pnl_pct / 100.0), 2) if (1.0 + floating_pnl_pct / 100.0) > 0.05 else mv
    cost_price = round(cost_basis / max(mv, 1e-6), 6)
    pnl = round(mv - cost_basis, 2)
    buy_d = (datetime.now().date() - timedelta(days=holding_days)).strftime("%Y-%m-%d")
    return FundHolding(
        fund_code=code,
        fund_name=name,
        share_class=share_class,
        shares=mv,
        cost_price=cost_price,
        current_nav=nav,
        market_value=mv,
        cost_basis=cost_basis,
        floating_pnl=pnl,
        floating_pnl_pct=floating_pnl_pct,
        batches=[
            HoldingBatch(
                batch_id=f"b_{code}",
                buy_date=buy_d,
                shares=mv,
                cost_nav=cost_price,
                holding_days=holding_days,
                safety_lock=(holding_days < 7),
            )
        ],
    )


def test_c_replace_four_gates_equal_swap_honest_fee_and_paired_rollback():
    import strategy_bridge
    from strategy_bridge import StrategyBridge

    # 1. 构造 6 组 C->A 候选：
    #    - 005562 -> 005561: 合规开放申购非QDII、轻度盈利 -> 允许自动等额转换，且按 0.12% 真实计费、严禁缩水
    #    - 008401 -> 096001: QDII + 目标A类暂停申购/限额50 -> 严禁自动生成 SELL/BUY
    #    - 018757 -> 018756: 最短持有期30天（即使已持120天，转入将重锁）+ 暂停申购 -> 严禁自动换仓
    #    - 008164 -> 008163: 模拟深度浮亏 -18% -> 标 caution 且不自动塞进 PRIORITY_1_SWITCH
    #    - 000217 -> 000216: 模拟目标A类极严限购 (daily_limit=100 vs mv=4000, 需40天) -> 严禁自动换仓
    #    - 011613 -> 011612: 模拟迷你清盘基 (aum=0.22亿 -> 22百万元 < 50百万元) -> 严禁自动换仓
    holdings = {
        "005562": _make_holding("005562", "创金合信中证红利低波动指数C", "C", 5000.0, holding_days=120, floating_pnl_pct=3.0),
        "008401": _make_holding("008401", "大成标普500等权重指数(QDII)C人民币", "C", 3000.0, holding_days=120, floating_pnl_pct=5.0),
        "018757": _make_holding("018757", "睿远稳益增强30天持有债券C", "C", 4000.0, holding_days=120, floating_pnl_pct=1.0),
        "008164": _make_holding("008164", "南方标普中国A股大盘红利低波50ETF联接C", "C", 3000.0, holding_days=120, floating_pnl_pct=-18.0),
        "000217": _make_holding("000217", "华安黄金易(ETF联接)C", "C", 4000.0, holding_days=120, floating_pnl_pct=2.0),
        "011613": _make_holding("011613", "华夏上证科创板50成份ETF联接C", "C", 3000.0, holding_days=120, floating_pnl_pct=1.0),
        "002351": _make_holding("002351", "易方达裕祥回报债券A", "A", 8000.0, holding_days=200, floating_pnl_pct=2.0),
    }
    tw = {
        "005562": 0.16,
        "008401": 0.10,
        "018757": 0.13,
        "008164": 0.10,
        "000217": 0.13,
        "011613": 0.10,
        "002351": 0.28,
    }

    fake_quotas = {
        "005561": {"status": "开放申购", "daily_limit": 1e11, "is_suspended": False},
        "096001": {"status": "暂停申购", "daily_limit": 50.0, "is_suspended": False},  # 刻意 is_suspended=False 测 status 捕获
        "018756": {"status": "暂停申购", "daily_limit": 0.01, "is_suspended": False},
        "008163": {"status": "开放申购", "daily_limit": 1e11, "is_suspended": False},
        "000216": {"status": "限制大额", "daily_limit": 100.0, "is_suspended": False},
        "011612": {"status": "开放申购", "daily_limit": 1e11, "is_suspended": False},
    }
    fake_metas = {
        "005561": {"aum": 18.0, "liquidation_risk": False},
        "005562": {"aum": 18.0, "liquidation_risk": False},
        "011612": {"aum": 0.22, "liquidation_risk": True},   # 0.22亿 = 22百万元 < 50百万元清盘红线
        "011613": {"aum": 0.22, "liquidation_risk": True},
        "000216": {"aum": 50.0, "liquidation_risk": False},
        "008163": {"aum": 10.0, "liquidation_risk": False},
    }

    with mock.patch("portfolio_manager.fetch_realtime_fund_quota", side_effect=lambda c, use_cache=True: fake_quotas.get(str(c).zfill(6), {"status": "开放申购", "daily_limit": 1e11})), \
         mock.patch("cache_manager.FundMetadataManager.get_fund_metadata", side_effect=lambda c, cache_only=True: fake_metas.get(str(c).zfill(6), {"aum": 10.0, "liquidation_risk": False})), \
         mock.patch.object(strategy_bridge, "fetch_realtime_fund_quote", side_effect=RuntimeError("offline")):
        res = StrategyBridge.generate_ai_rebalance_orders(
            current_holdings=holdings,
            available_cash=0.0,
            target_weights_funds=tw,
            mode="gentle",
            min_buffer_pct=3.0,
        )

    opps = {op["c_code"]: op for op in res["c_to_a_opportunities"]}
    by_code = {it["fund_code"]: it for it in res["items"]}

    # 仅 005562->005561 合法放行，其余 5 组全部保留在诊断列表且写明 auto_switch_blocked_reason
    assert res["c_replace_pairs"] == {"005562": "005561"}
    for blocked_c in ("008401", "018757", "008164", "000217", "011613"):
        assert blocked_c in opps
        assert opps[blocked_c]["auto_switch_blocked"] is True
        assert opps[blocked_c]["auto_switch_blocked_reason"], f"{blocked_c} must report auto_switch_blocked_reason"
        assert by_code[blocked_c]["action"] == "HOLD", f"Blocked c_replace {blocked_c} must not emit SELL"

    # 深度浮亏标的显式标 caution
    assert opps["008164"]["caution"] == "深度浮亏/回本周期过长，慎折腾"

    # 合法对 005562->005561：诚实核算 0.12% 补差费 + 原价参考 + 回本周期 + 绝不缩水
    sell_item = by_code["005562"]
    buy_item = by_code["005561"]
    assert sell_item["action"] == "SELL" and buy_item["action"] == "BUY"
    assert sell_item["sell_amount"] == 5000.0
    assert sell_item["est_fee"] == 6.0  # 5000 * 0.12% = 6.00，绝不是 0.0
    assert sell_item["full_fee_rate_pct"] == 1.2
    assert sell_item["full_fee_est"] == 60.0
    assert sell_item["payback_months_discounted"] == 3.6
    assert buy_item["buy_amount"] == round(sell_item["sell_amount"] - sell_item["est_fee"], 2)  # 4994.00 等额转换不缩水

    # 2. 测试后置成对核验：若买前安检临时拦截了目标 A 类 BUY，对应 C 类 SELL 必须同步回退为 HOLD，杜绝卖空踏空！
    with mock.patch("portfolio_manager.fetch_realtime_fund_quota", return_value={"status": "开放申购", "daily_limit": 1e11}), \
         mock.patch("cache_manager.FundMetadataManager.get_fund_metadata", return_value={"aum": 20.0, "liquidation_risk": False}), \
         mock.patch("data_resilience_guard.inspect_buy_candidate_safety", return_value={"is_cleared": False, "safe_to_buy": False, "blocking_reasons": ["模拟临时熔断暂停申购"]}), \
         mock.patch.object(strategy_bridge, "fetch_realtime_fund_quote", side_effect=RuntimeError("offline")):
        res_pair = StrategyBridge.generate_ai_rebalance_orders(
            current_holdings={
                "005562": _make_holding("005562", "创金合信中证红利低波动指数C", "C", 5000.0, holding_days=120, floating_pnl_pct=3.0),
                "002351": _make_holding("002351", "易方达裕祥回报债券A", "A", 5000.0, holding_days=200, floating_pnl_pct=2.0),
            },
            available_cash=0.0,
            target_weights_funds={"005562": 0.50, "002351": 0.50},
            mode="gentle",
        )
    by_pair = {it["fund_code"]: it for it in res_pair["items"]}
    assert by_pair["005561"]["action"] == "HOLD" and by_pair["005561"]["safety_blocked"] is True
    assert by_pair["005562"]["action"] == "HOLD" and by_pair["005562"]["amount"] == 0.0 and by_pair["005562"]["diff_amount"] == 0.0
    assert by_pair["005562"]["safety_blocked"] is True
    assert "防踏空" in by_pair["005562"]["safety_warning"]
    assert res_pair["total_sell_amount"] == 0.0


def test_normal_sell_blocks_active_lock_period_fof():
    import strategy_bridge
    from strategy_bridge import StrategyBridge

    # 180 天封闭锁仓 FOF（已持 120 天 < 180 天），full_market_solved 目标权重为 0（要求清仓）
    h_locked = _make_holding("999801", "示例如意盈安6个月持有混合(FOF)A", "A", 15000.0, holding_days=120, floating_pnl_pct=1.5)
    h_bond = _make_holding("002351", "易方达裕祥回报债券A", "A", 15000.0, holding_days=200, floating_pnl_pct=2.0)

    with mock.patch("portfolio_manager.fetch_realtime_fund_quota", return_value={"status": "开放申购", "daily_limit": 1e11}), \
         mock.patch.object(strategy_bridge, "fetch_realtime_fund_quote", side_effect=RuntimeError("offline")):
        res = StrategyBridge.generate_ai_rebalance_orders(
            current_holdings={"999801": h_locked, "002351": h_bond},
            available_cash=0.0,
            target_weights_funds={"002351": 1.0},  # 强制清仓 999801
            mode="forced",
            min_buffer_pct=0.0,
        )
    by_code = {it["fund_code"]: it for it in res["items"]}
    it_lk = by_code["999801"]
    assert it_lk["action"] == "HOLD"
    assert it_lk["diff_amount"] == 0.0 and it_lk["amount"] == 0.0
    assert it_lk["safety_blocked"] is True
    assert "🔒【封闭锁定期拦截】" in it_lk["safety_warning"]
    assert it_lk["lock_period_days"] == 180
    assert res["total_sell_amount"] == 0.0

    # 对照组：已持有 200 天 >= 180 天，应允许正常 SELL
    h_unlocked = _make_holding("999801", "示例如意盈安6个月持有混合(FOF)A", "A", 15000.0, holding_days=200, floating_pnl_pct=1.5)
    with mock.patch("portfolio_manager.fetch_realtime_fund_quota", return_value={"status": "开放申购", "daily_limit": 1e11}), \
         mock.patch.object(strategy_bridge, "fetch_realtime_fund_quote", side_effect=RuntimeError("offline")):
        res_ok = StrategyBridge.generate_ai_rebalance_orders(
            current_holdings={"999801": h_unlocked, "002351": h_bond},
            available_cash=0.0,
            target_weights_funds={"002351": 1.0},
            mode="gentle",
        )
    by_ok = {it["fund_code"]: it for it in res_ok["items"]}
    assert by_ok["999801"]["action"] == "SELL" and by_ok["999801"]["amount"] > 10000.0


def test_custom_backtest_no_h00300_blackhole_and_goal_coverage_warning():
    from goal_driven_selector import evaluate_goal_achievement
    from strategy_bridge import StrategyBridge

    # 1. 全非湖仓纯债组合：绝不能静默映射为 H00300，必须映射至 H11009（纯债指数）
    bt_bond = StrategyBridge.build_custom_portfolio_backtest(
        fund_weights={"990101": 1.0},
        fund_names={"990101": "合成利率纯债债券A"},
    )
    assert abs(float(bt_bond["weight_bond"].iloc[0]) - 1.0) < 1e-6
    assert abs(float(bt_bond["weight_ashare"].iloc[0]) - 0.0) < 1e-6
    audit_b = bt_bond.attrs["proxy_mapping_audit"]["990101"]
    assert audit_b["asset_class"] == "纯债固收"
    assert audit_b["proxy_components"] == [("H11009", 1.0)]
    corr_bond_h300 = float(pd.Series(bt_bond["strategy_nav"]).pct_change().corr(pd.Series(bt_bond["h300_nav"]).pct_change()))
    assert corr_bond_h300 < 0.30, f"Pure bond proxy must not collapse to H00300, corr={corr_bond_h300}"

    # 2. 固收+/稳健FOF 与 多元均衡FOF 复合代理校验（25/75 与 50/50）
    bt_fof_cons = StrategyBridge.build_custom_portfolio_backtest(
        fund_weights={"990104": 1.0},
        fund_names={"990104": "合成稳健6个月持有混合(FOF)A"},
    )
    assert abs(float(bt_fof_cons["weight_ashare"].iloc[0]) - 0.25) < 1e-6
    assert abs(float(bt_fof_cons["weight_bond"].iloc[0]) - 0.75) < 1e-6

    bt_fof_bal = StrategyBridge.build_custom_portfolio_backtest(
        fund_weights={"990105": 1.0},
        fund_names={"990105": "合成进取成长混合(FOF)A"},
    )
    assert abs(float(bt_fof_bal["weight_ashare"].iloc[0]) - 0.50) < 1e-6
    assert abs(float(bt_fof_bal["weight_bond"].iloc[0]) - 0.50) < 1e-6

    # 3. 验证其余核心大类（黄金、美股、红利低波、红利高股息、科技成长、中小盘、中盘均衡）全部精确映射
    cases = [
        ("990103", "合成黄金ETF联接A", [("AU9999", 1.0)]),
        ("990102", "合成纳斯达克精选(QDII)A", [("SPX_CNY", 1.0)]),
        ("990106", "合成中证红利低波指数A", [("H30269", 1.0)]),
        ("990107", "合成中证红利高股息指数A", [("H00922", 1.0)]),
        ("990108", "合成科创50芯片指数A", [("STAR50_STITCH", 1.0)]),
        ("990109", "合成中证1000指数增强A", [("H00852", 1.0)]),
        ("990110", "合成中证500指数增强A", [("H00905", 1.0)]),
    ]
    for code, fname, expected_comps in cases:
        comps, _ = StrategyBridge._resolve_fund_proxy_components(code, fname)
        assert comps == expected_comps, f"{code} ({fname}) expected {expected_comps}, got {comps}"

    # 4. evaluate_goal_achievement 显式透出 lakehouse_weight_pct / proxy_fallback_ratio_pct / proxy_extrapolated_warning
    goal_proxy = evaluate_goal_achievement(
        fund_weights={"990101": 0.60, "990104": 0.40},
        target_return_pct=6.0,
        horizon_months=12,
        tier="C2",
    )
    assert goal_proxy["lakehouse_weight_pct"] == 0.0
    assert goal_proxy["proxy_fallback_ratio_pct"] == 100.0
    assert "超半数" in goal_proxy["proxy_extrapolated_warning"]
    assert "269真净值湖仓" in goal_proxy["proxy_extrapolated_warning"]

    # 对照组：全部命中 269 湖仓真实代码（取实际湖仓前 2 只代码，零硬编码风险）
    lh_codes = sorted(list(StrategyBridge._get_lakehouse_fund_codes()))
    if len(lh_codes) >= 2:
        goal_lh = evaluate_goal_achievement(
            fund_weights={lh_codes[0]: 0.50, lh_codes[1]: 0.50},
            target_return_pct=6.0,
            horizon_months=12,
            tier="C2",
        )
        assert goal_lh["lakehouse_weight_pct"] == 100.0
        assert goal_lh["proxy_fallback_ratio_pct"] == 0.0
        assert goal_lh["proxy_extrapolated_warning"] == ""


def test_tail_sweep_real_fees_qdii_hint_fee_conservation_and_same_index_guard():
    import strategy_bridge
    from strategy_bridge import StrategyBridge

    # 1. tail_sweep 真实赎回费 + QDII 尾仓 T+4~T+7 提醒 + total_redemption_fee 100% 守恒
    holdings = {
        "990201": _make_holding("990201", "示例尾仓短持A", "A", 100.0, holding_days=120),          # A<180d -> 0.5% = 0.50
        "990202": _make_holding("990202", "示例尾仓长持A", "A", 100.0, holding_days=200),          # A>=180d -> 0.00
        "990203": _make_holding("990203", "示例尾仓短持C", "C", 100.0, holding_days=15),           # C<30d -> 0.5% = 0.50
        "990204": _make_holding("990204", "示例尾仓长持C", "C", 100.0, holding_days=60),           # C>=30d -> 0.00
        "990205": _make_holding("990205", "示例纳斯达克(QDII)A", "A", 100.0, holding_days=120),    # QDII + A<180d -> 0.50 + T+4~T+7
        "005561": _make_holding("005561", "创金合信中证红利低波动指数A", "A", 50000.0, holding_days=120),
        "002351": _make_holding("002351", "易方达裕祥回报债券A", "A", 50000.0, holding_days=200),
    }
    # 模拟 full_market_solved 推荐另一只同指数红利低波 A 类 008114（取代已重仓的 005561）
    tw = {
        "008114": 0.50,
        "002351": 0.50,
    }
    with mock.patch("portfolio_manager.fetch_realtime_fund_quota", return_value={"status": "开放申购", "daily_limit": 1e11}), \
         mock.patch.object(strategy_bridge, "fetch_realtime_fund_quote", side_effect=RuntimeError("offline")):
        res = StrategyBridge.generate_ai_rebalance_orders(
            current_holdings=holdings,
            available_cash=0.0,
            target_weights_funds=tw,
            mode="gentle",
            min_buffer_pct=3.0,
        )

    by_code = {it["fund_code"]: it for it in res["items"]}
    # 尾仓真实赎回费核验
    assert by_code["990201"]["action"] == "SELL" and by_code["990201"]["est_fee"] == 0.50
    assert by_code["990202"]["action"] == "SELL" and by_code["990202"]["est_fee"] == 0.0
    assert by_code["990203"]["action"] == "SELL" and by_code["990203"]["est_fee"] == 0.50
    assert by_code["990204"]["action"] == "SELL" and by_code["990204"]["est_fee"] == 0.0
    assert by_code["990205"]["action"] == "SELL" and by_code["990205"]["est_fee"] == 0.50
    assert by_code["990205"]["is_qdii"] is True
    assert by_code["990205"]["settlement_days_hint"] == "T+4~T+7"
    assert "T+4~T+7" in by_code["990205"]["safety_warning"]

    # 同指数防空转核验：已重仓 005561（红利低波A），目标推荐 008114（红利低波100A）必须避免无意义空转
    assert by_code["005561"]["action"] == "HOLD"
    assert "008114" not in by_code or by_code["008114"]["action"] != "BUY"
    avoided = res.get("same_index_churn_avoided") or []
    assert len(avoided) == 1
    assert avoided[0]["held_code"] == "005561" and avoided[0]["replaced_target_code"] == "008114"
    assert avoided[0]["est_friction_saved_yuan"] > 100.0
    assert "同指数防空转" in by_code["005561"]["safety_warning"]

    # 顶层 total_redemption_fee 与所有 SELL 订单 est_fee 之和 100% 严格相等
    sell_fee_sum = round(sum(float(it.get("est_fee", 0.0)) for it in res["items"] if it.get("action") == "SELL"), 2)
    assert res["total_redemption_fee"] == sell_fee_sum == 1.50


def test_suitability_enforces_lakehouse_staleness_gate():
    import market_lakehouse
    from strategy_bridge import StrategyBridge

    h_bond = _make_holding("002351", "易方达裕祥回报债券A", "A", 10000.0, holding_days=200)

    class _PM:
        holdings = {"002351": h_bond}
        available_cash = 0.0
        in_transit_cash = 0.0
        total_equity = 10000.0

        def get_penalty_free_redeemable_shares(self, code):
            return 10000.0

    today_str = datetime.now().date().strftime("%Y-%m-%d")
    stale_lh_date = (datetime.now().date() - timedelta(days=30)).strftime("%Y-%m-%d")

    fresh_snap = {
        "date": today_str,
        "market_state_code": "BULL_EXPANSION",
        "bias_20": 2.5,
        "erp_percentile": 65.0,
    }

    from types import SimpleNamespace
    golden_win = SimpleNamespace(window_type="GOLDEN_WINDOW", effective_trade_date=today_str)

    # snapshot 新鲜，但 lakehouse 滞后 30 天 -> 必须强制 HOLD_ON 且标明真实截止日 stale_lh_date
    with mock.patch.object(StrategyBridge, "get_latest_market_snapshot", return_value=fresh_snap), \
         mock.patch.object(market_lakehouse, "get_lakehouse_status", return_value={"status": "ready", "latest_date": stale_lh_date}), \
         mock.patch("trading_clock_fee.TradingClock.get_market_window_status", return_value=golden_win):
        suit = StrategyBridge.evaluate_today_rebalance_suitability(_PM(), active_tier="C3")

    assert suit["verdict_level"] == "HOLD_ON"
    assert suit["is_data_stale"] is True
    assert suit["data_lag_trade_days"] > 3
    assert suit["effective_ref_date"] == stale_lh_date
    assert stale_lh_date in suit["verdict_title"]
    assert stale_lh_date in suit["reasons_4d"]["market_position_reason"]

    # 对照组：snapshot 与 lakehouse 均为当日新鲜 -> 不应误报数据滞后
    with mock.patch.object(StrategyBridge, "get_latest_market_snapshot", return_value=fresh_snap), \
         mock.patch.object(market_lakehouse, "get_lakehouse_status", return_value={"status": "ready", "latest_date": today_str}), \
         mock.patch("trading_clock_fee.TradingClock.get_market_window_status", return_value=golden_win):
        suit_fresh = StrategyBridge.evaluate_today_rebalance_suitability(_PM(), active_tier="C3")

    assert suit_fresh["is_data_stale"] is False
    assert suit_fresh["verdict_level"] == "SUITABLE"


def test_fixed_stale_catalog_codes_and_six_dim_missing_data_conservative_score():
    import domain_models as dm
    import lookthrough_analyzer as lt
    import strategy_bridge as sb
    from portfolio_manager import PortfolioManager

    # 1. 对照权威 fund_catalog.parquet 校验 000058 / 001015 / 011860 已彻底纠正
    cat_df = pd.read_parquet(ROOT_DIR / "data" / "master" / "fund_catalog.parquet")
    cat_df["symbol"] = cat_df["symbol"].astype(str).str.zfill(6)
    cat_map = cat_df.set_index("symbol")["fund_name"].astype(str).to_dict()

    assert dm.EXTENDED_FUND_CATALOG["000058"]["fund_name"] == cat_map["000058"] == "国联安安泰灵活配置混合A"
    assert lt.FUND_LOOK_THROUGH_DATA["000058"]["fund_name"] == "国联安安泰灵活配置混合A"

    u18 = {it["code"]: it for it in sb.UNIVERSE_18_CHAMPION_POOL}
    assert u18["001015"]["name"] == cat_map["001015"] == "华夏沪深300指数增强A"
    assert u18["001015"]["index_col"] == "H00300"
    assert u18["011860"]["name"] == cat_map["011860"] == "南方中证1000ETF发起联接A"
    assert u18["011860"]["index_col"] == "H00852"

    # 2. 六维打分缺失数据时必须落回保守中性分 (55/60/55) 并显式返回 data_incomplete=True，绝不再给 92.19 虚高分
    pm = PortfolioManager(db_path=":memory:", ledger_json_path="temp_six_dim_missing.json")
    with mock.patch("runtime_paths.resolve_data_file", return_value=Path("__nonexistent_storage__.duckdb")):
        sc = pm.compute_fund_six_dimension_score("999999", snapshot={})

    assert sc["data_incomplete"] is True
    assert sc["is_fallback"] is True
    assert sc["alpha_score"] == 55.0
    assert sc["fee_score"] == 60.0
    assert sc["smart_money_score"] == 55.0
    assert sc["total_score"] < 75.0, f"Missing-data score must stay conservative (<75), got {sc['total_score']}"
