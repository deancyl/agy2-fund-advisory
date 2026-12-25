# -*- coding: utf-8 -*-
"""
v2.9.4 Batch 2 量化风控与调仓体验根治回归测试（100% 纯合成数据，零用户隐私）
==========================================================================
覆盖：
1. 海外 QDII 跨市场 Beta 根治（hs300_beta vs cross_market_beta，100% 美股组合绝不再显示 0.12）；
2. 浮亏安全垫诚实话术根治（is_in_floating_loss=True 时 floating_profit_cushion=0.0，禁粉饰“账面浮盈”或“大跌X%触及成本线”）；
3. 全市场通用 tail_sweep（含内存 holding_days=120 不被倒退清零 + 锁定期/7天锁双保护）；
4. 基于 fund_catalog.parquet 的通用 find_sibling_a_class_code、同基 A/C 双持检测与通用 c_to_a_opportunities / c_replace；
5. PortfolioManager.save_state() 8 位成本精度与显式 cost_basis 回读零漂移 + locked_holdings_summary 全组合锁定期统计。
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY_DIR = ROOT_DIR / "AGY2_FundAdvisory"
for _p in (str(ROOT_DIR), str(AGY_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def test_overseas_qdii_cross_market_beta_and_domestic_preservation():
    from domain_models import FundHolding, HoldingBatch
    from portfolio_manager import PortfolioManager

    pm = PortfolioManager(db_path=":memory:", ledger_json_path="temp_overseas_beta.json")
    pm.available_cash = 0.0
    pm.holdings = {
        "050025": FundHolding(
            fund_code="050025",
            fund_name="博时标普500ETF联接A",
            share_class="A",
            shares=5000.0,
            cost_price=2.0,
            current_nav=2.0,
            market_value=10000.0,
            cost_basis=10000.0,
            batches=[HoldingBatch(batch_id="b1", buy_date="2026-01-01", shares=5000.0, cost_nav=2.0, holding_days=120)],
        ),
        "017641": FundHolding(
            fund_code="017641",
            fund_name="摩根标普500指数(QDII)人民币A",
            share_class="A",
            shares=5000.0,
            cost_price=2.0,
            current_nav=2.0,
            market_value=10000.0,
            cost_basis=10000.0,
            batches=[HoldingBatch(batch_id="b2", buy_date="2026-01-01", shares=5000.0, cost_nav=2.0, holding_days=120)],
        ),
        "017436": FundHolding(
            fund_code="017436",
            fund_name="华宝纳斯达克精选股票发起式(QDII)A",
            share_class="A",
            shares=5000.0,
            cost_price=2.0,
            current_nav=2.0,
            market_value=10000.0,
            cost_basis=10000.0,
            batches=[HoldingBatch(batch_id="b3", buy_date="2026-01-01", shares=5000.0, cost_nav=2.0, holding_days=120)],
        ),
    }

    res = pm.calculate_portfolio_cushion_and_stress_model(current_index_point=3920.0)
    assert res["has_cross_market_exposure"] is True
    assert res["overseas_weight_pct"] == 100.0
    assert res["hs300_beta"] < 0.35, f"Local HS300 correlation should stay low, got {res['hs300_beta']}"
    assert res["cross_market_beta"] >= 0.85, f"Cross-market equity beta must reflect US equity vol, got {res['cross_market_beta']}"
    assert res["portfolio_weighted_beta"] == res["cross_market_beta"]
    assert res["portfolio_weighted_beta"] >= 0.85, "100% US equity portfolio must never report Beta ~0.12"

    # 验证离线兜底路径同样对海外股票基维持 >= 0.85 下限
    with mock.patch.object(PortfolioManager, "_load_beta_aligned_matrix", return_value=None):
        prof_fb = PortfolioManager.calculate_asset_beta_profile("017641", "摩根标普500指数(QDII)人民币A")
        assert prof_fb["hs300_beta"] < 0.25
        assert prof_fb["cross_market_beta"] >= 0.85
        assert prof_fb["effective_beta"] >= 0.85

    # 验证本土纯债与科技成长 Beta 回归不偏移
    assert abs(PortfolioManager.calculate_asset_historical_beta("002351", "易方达裕祥回报债券A")) < 0.05
    assert PortfolioManager.calculate_asset_historical_beta("013841", "银华集成电路混合C") > 1.0


def test_floating_loss_safety_margin_honesty_and_no_false_cushion():
    from domain_models import FundHolding, HoldingBatch
    from portfolio_manager import PortfolioManager

    # 构造轻微浮亏（-1.5%，-1500元）但未来一年预估票息较高（>3000元）的稳健红利/固收组合
    pm = PortfolioManager(db_path=":memory:", ledger_json_path="temp_honest_loss.json")
    pm.available_cash = 0.0
    pm.holdings = {
        "005561": FundHolding(
            fund_code="005561",
            fund_name="创金合信中证红利低波动指数A",
            share_class="A",
            shares=50000.0,
            cost_price=1.02,
            current_nav=1.00,
            market_value=50000.0,
            cost_basis=51000.0,
            floating_pnl=-1000.0,
            floating_pnl_pct=-1.96,
            batches=[HoldingBatch(batch_id="b1", buy_date="2026-01-01", shares=50000.0, cost_nav=1.02, holding_days=120)],
        ),
        "002351": FundHolding(
            fund_code="002351",
            fund_name="易方达裕祥回报债券A",
            share_class="A",
            shares=50000.0,
            cost_price=1.01,
            current_nav=1.00,
            market_value=50000.0,
            cost_basis=50500.0,
            floating_pnl=-500.0,
            floating_pnl_pct=-0.99,
            batches=[HoldingBatch(batch_id="b2", buy_date="2026-01-01", shares=50000.0, cost_nav=1.01, holding_days=120)],
        ),
    }

    res = pm.calculate_portfolio_cushion_and_stress_model(current_index_point=3920.0)
    assert res["is_in_floating_loss"] is True
    assert res["floating_profit_cushion"] == 0.0
    assert res["break_even_drop_pct"] == 0.0
    assert res["annual_yield_cushion"] > 1500.0
    assert res["comprehensive_cushion"] > 0.0  # 未来票息 > 当前浮亏，旧版会在此触发粉饰话术！
    assert res["yield_recovery_months"] is not None and res["yield_recovery_months"] > 0.0

    summary = res["safety_margin_summary"]
    assert "账面浮盈" not in summary, f"Must not claim floating profit cushion in loss state: {summary}"
    assert "大跌" not in summary and "跌光" not in summary and "触及本金成本线" not in summary, f"Forbidden whitewash phrasing: {summary}"
    assert "浮亏" in summary and "尚无浮盈安全垫" in summary
    assert "预估票息" in summary and "个月" in summary
    assert "回本" in summary
    assert all(sc["is_capital_safe"] is False for sc in res["stress_scenarios"])


def test_universal_catalog_sibling_a_class_and_dual_ac_detection():
    from domain_models import FundHolding, HoldingBatch
    from lookthrough_analyzer import find_sibling_a_class_code, detect_dual_ac_holdings

    # 1. 标准后缀 C -> A
    assert find_sibling_a_class_code("011613", "华夏上证科创板50成份ETF联接C") == "011612"
    assert find_sibling_a_class_code("008164", "南方标普中国A股大盘红利低波50ETF联接C") == "008163"
    # 2. QDII 币种后缀 C人民币 -> A人民币
    assert find_sibling_a_class_code("008401", "大成标普500等权重指数(QDII)C人民币") == "096001"
    # 3. A 类份额不应被误判为 C 类
    assert find_sibling_a_class_code("008163", "南方标普中国A股大盘红利低波50ETF联接A") is None

    # 4. 同基 A+C 双持自动识别（覆盖两组）
    holdings = {
        "008163": FundHolding(
            fund_code="008163", fund_name="南方标普中国A股大盘红利低波50ETF联接A", share_class="A",
            shares=1000.0, cost_price=1.0, current_nav=1.0, market_value=1000.0,
            batches=[HoldingBatch(batch_id="a1", buy_date="2026-01-01", shares=1000.0, cost_nav=1.0, holding_days=120)],
        ),
        "008164": FundHolding(
            fund_code="008164", fund_name="南方标普中国A股大盘红利低波50ETF联接C", share_class="C",
            shares=5.0, cost_price=1.0, current_nav=1.0, market_value=5.0,
            batches=[HoldingBatch(batch_id="c1", buy_date="2026-01-01", shares=5.0, cost_nav=1.0, holding_days=120)],
        ),
        "096001": FundHolding(
            fund_code="096001", fund_name="大成标普500等权重指数(QDII)A人民币", share_class="A",
            shares=1500.0, cost_price=1.0, current_nav=1.0, market_value=1500.0,
            batches=[HoldingBatch(batch_id="a2", buy_date="2026-01-01", shares=1500.0, cost_nav=1.0, holding_days=120)],
        ),
        "008401": FundHolding(
            fund_code="008401", fund_name="大成标普500等权重指数(QDII)C人民币", share_class="C",
            shares=1200.0, cost_price=1.0, current_nav=1.0, market_value=1200.0,
            batches=[HoldingBatch(batch_id="c2", buy_date="2026-01-01", shares=1200.0, cost_nav=1.0, holding_days=120)],
        ),
    }
    duals = detect_dual_ac_holdings(holdings)
    pair_codes = {(d["a_code"], d["c_code"]) for d in duals}
    assert ("008163", "008164") in pair_codes
    assert ("096001", "008401") in pair_codes
    assert all(d["suggestion"] and d["combined_market_value"] > 0 for d in duals)


def test_universal_tail_sweep_c_replace_and_lock_guard():
    import strategy_bridge
    from domain_models import FundHolding, HoldingBatch
    from portfolio_manager import PortfolioManager
    from rebalance_grouping import group_rebalance_orders_by_intent
    from strategy_bridge import StrategyBridge

    yesterday = (datetime.now().date() - timedelta(days=1)).strftime("%Y-%m-%d")
    pm = PortfolioManager(db_path=":memory:", ledger_json_path="temp_tail_c_replace.json")
    pm.available_cash = 10.0

    # 故意设置 buy_date=yesterday + 内存 holding_days=120，验证 _recalculate_totals() 绝不把显式模拟天数倒退回 1 天
    pm.holdings = {
        # 3 只未锁定 <200 碎片尾仓（应全部进入 tail_sweep）
        "008115": FundHolding(
            fund_code="008115", fund_name="天弘中证红利低波动100ETF联接C", share_class="C",
            shares=2.0, cost_price=1.0, current_nav=1.0, market_value=2.0,
            batches=[HoldingBatch(batch_id="t1", buy_date=yesterday, shares=2.0, cost_nav=1.0, holding_days=120, safety_lock=False)],
        ),
        "004043": FundHolding(
            fund_code="004043", fund_name="华夏鼎茂债券C", share_class="C",
            shares=50.0, cost_price=1.0, current_nav=1.0, market_value=50.0,
            batches=[HoldingBatch(batch_id="t2", buy_date=yesterday, shares=50.0, cost_nav=1.0, holding_days=120, safety_lock=False)],
        ),
        "009505": FundHolding(
            fund_code="009505", fund_name="富国上海金ETF联接C", share_class="C",
            shares=150.0, cost_price=1.0, current_nav=1.0, market_value=150.0,
            batches=[HoldingBatch(batch_id="t3", buy_date=yesterday, shares=150.0, cost_nav=1.0, holding_days=120, safety_lock=False)],
        ),
        # 1 只含 30 天锁定期且仅持 15 天的 <200 碎片仓（不得强行清尾）
        "018757": FundHolding(
            fund_code="018757", fund_name="睿远稳益增强30天持有债券C", share_class="C",
            shares=80.0, cost_price=1.0, current_nav=1.0, market_value=80.0,
            batches=[HoldingBatch(batch_id="t4", buy_date=yesterday, shares=80.0, cost_nav=1.0, holding_days=15, safety_lock=False)],
        ),
        # 1 只未满 7 天的 <200 碎片仓（7天罚息红线拦截）
        "000217": FundHolding(
            fund_code="000217", fund_name="华安黄金易ETF联接C", share_class="C",
            shares=60.0, cost_price=1.0, current_nav=1.0, market_value=60.0,
            batches=[HoldingBatch(batch_id="t5", buy_date=yesterday, shares=60.0, cost_nav=1.0, holding_days=2, safety_lock=True)],
        ),
        # 2 只非 011613 的长期 C 类（>=500、>=30天、未锁定）：
        # - 005562 (轻度浮亏 -9.09%, 开放申购非QDII -> 应允许自动 C->A 换仓为 005561)
        # - 008164/008163 (同基 A/C 双持且开放申购非QDII -> 应允许自动 C->A 合并为 008163)
        # - 008401/096001 (QDII 且目标 A 类暂停申购/限额50元 -> 必须保留在诊断列表并拦截自动换仓！)
        "005562": FundHolding(
            fund_code="005562", fund_name="创金合信中证红利低波动指数C", share_class="C",
            shares=10000.0, cost_price=1.10, current_nav=1.00, market_value=10000.0,
            cost_basis=11000.0, floating_pnl=-1000.0, floating_pnl_pct=-9.09,
            batches=[HoldingBatch(batch_id="c1", buy_date=yesterday, shares=10000.0, cost_nav=1.10, holding_days=120, safety_lock=False)],
        ),
        "008164": FundHolding(
            fund_code="008164", fund_name="南方标普中国A股大盘红利低波50ETF联接C", share_class="C",
            shares=3000.0, cost_price=0.98, current_nav=1.00, market_value=3000.0,
            cost_basis=2940.0, floating_pnl=60.0, floating_pnl_pct=2.04,
            batches=[HoldingBatch(batch_id="c3", buy_date=yesterday, shares=3000.0, cost_nav=0.98, holding_days=120, safety_lock=False)],
        ),
        "008163": FundHolding(
            fund_code="008163", fund_name="南方标普中国A股大盘红利低波50ETF联接A", share_class="A",
            shares=3000.0, cost_price=1.00, current_nav=1.00, market_value=3000.0,
            batches=[HoldingBatch(batch_id="a3", buy_date=yesterday, shares=3000.0, cost_nav=1.00, holding_days=120, safety_lock=False)],
        ),
        "008401": FundHolding(
            fund_code="008401", fund_name="大成标普500等权重指数(QDII)C人民币", share_class="C",
            shares=5000.0, cost_price=0.95, current_nav=1.00, market_value=5000.0,
            cost_basis=4750.0, floating_pnl=250.0, floating_pnl_pct=5.26,
            batches=[HoldingBatch(batch_id="c2", buy_date=yesterday, shares=5000.0, cost_nav=0.95, holding_days=120, safety_lock=False)],
        ),
        "096001": FundHolding(
            fund_code="096001", fund_name="大成标普500等权重指数(QDII)A人民币", share_class="A",
            shares=5000.0, cost_price=1.00, current_nav=1.00, market_value=5000.0,
            batches=[HoldingBatch(batch_id="a1", buy_date=yesterday, shares=5000.0, cost_nav=1.00, holding_days=120, safety_lock=False)],
        ),
        "002351": FundHolding(
            fund_code="002351", fund_name="易方达裕祥回报债券A", share_class="A",
            shares=10000.0, cost_price=1.00, current_nav=1.00, market_value=10000.0,
            batches=[HoldingBatch(batch_id="b0", buy_date=yesterday, shares=10000.0, cost_nav=1.00, holding_days=120, safety_lock=False)],
        ),
    }

    # 目标权重（模拟 ledger_smooth 保留存量权重）
    tw = {
        "005562": 0.28,
        "008164": 0.08,
        "008163": 0.08,
        "008401": 0.14,
        "096001": 0.14,
        "002351": 0.27,
        "008115": 0.001,
        "004043": 0.002,
        "009505": 0.007,
    }
    with mock.patch.object(strategy_bridge, "fetch_realtime_fund_quote", side_effect=RuntimeError("offline")):
        res = StrategyBridge.generate_ai_rebalance_orders(
            current_holdings=pm.holdings,
            available_cash=pm.available_cash,
            target_weights_funds=tw,
            pm=pm,
            mode="gentle",
            min_buffer_pct=3.0,
        )

    grp = group_rebalance_orders_by_intent(res["items"])
    tail_codes = {it["fund_code"] for it in grp["tail_items"]}
    assert tail_codes == {"008115", "004043", "009505"}, f"Expected 3 unlocked tails, got {tail_codes}"
    assert "018757" not in tail_codes, "Locked <200 fund must not be force-swept"
    assert "000217" not in tail_codes, "<7d fund must not be force-swept"
    assert abs(grp["tail_total_cash"] - 202.0) < 0.01

    # 通用 c_to_a_opportunities 覆盖全部 >=500 & >=30天 C 类（不再仅认 011613）
    opps = {op["c_code"]: op for op in res["c_to_a_opportunities"]}
    assert "005562" in opps and opps["005562"]["a_code"] == "005561"
    assert opps["005562"]["is_in_floating_loss"] is True
    assert "浮亏" in opps["005562"]["loss_caution_tip"]
    assert opps["005562"]["estimated_annual_fee_saving"] == 40.0
    assert "008164" in opps and opps["008164"]["a_code"] == "008163"
    assert opps["008164"]["is_dual_ac_held"] is True
    assert "008401" in opps and opps["008401"]["a_code"] == "096001"
    assert opps["008401"]["is_dual_ac_held"] is True
    # Batch 4 P0 硬闸门：QDII/暂停申购对 008401->096001 必须保留在诊断列表并拦截自动换仓
    assert opps["008401"]["auto_switch_blocked"] is True
    assert opps["008401"]["auto_switch_blocked_reason"], "QDII/suspended pair must explain auto_switch_blocked_reason"

    # group_rebalance_orders_by_intent 稳定捕获合规开放申购 C→A 置换对，且严禁放行 QDII/暂停申购对
    c_sell_codes = {it["fund_code"] for it in grp["c_items"] if it["action"] == "SELL"}
    c_buy_codes = {it["fund_code"] for it in grp["c_items"] if it["action"] == "BUY"}
    assert {"005562", "008164"}.issubset(c_sell_codes)
    assert {"005561", "008163"}.issubset(c_buy_codes)
    assert "008401" not in c_sell_codes and "096001" not in c_buy_codes
    assert res["funding_summary"]["funding_balanced"] is True


def test_save_state_zero_drift_cost_precision_and_locked_holdings_summary(tmp_path):
    from domain_models import FundHolding, HoldingBatch
    from portfolio_manager import PortfolioManager

    ledger_json = tmp_path / "precision_ledger.json"
    ledger_db = tmp_path / "precision_ledger.db"

    pm = PortfolioManager(db_path=str(ledger_db), ledger_json_path=str(ledger_json))
    exact_shares = 45678.91
    exact_cost_basis = 65432.17
    pm.add_or_update_holding(
        fund_code="005561",
        fund_name="创金合信中证红利低波动指数A",
        shares=exact_shares,
        nav=1.40,
        cost_basis=exact_cost_basis,
        holding_days=120,
    )
    pm.add_or_update_holding(
        fund_code="018757",
        fund_name="睿远稳益增强30天持有债券C",
        shares=20000.0,
        nav=1.00,
        cost_basis=20000.0,
        holding_days=10,
    )
    pm.add_or_update_holding(
        fund_code="999101",
        fund_name="示例稳健6个月持有混合(FOF)C",
        shares=30000.0,
        nav=1.00,
        cost_basis=30000.0,
        holding_days=50,
    )
    pm.save_state(record_snapshot=False)

    # 1. 回读后 cost_basis 必须 0.00 漂移，且 cost_price 保留 8 位高精度
    pm_reloaded = PortfolioManager(db_path=str(ledger_db), ledger_json_path=str(ledger_json))
    h_big = pm_reloaded.holdings["005561"]
    assert h_big.cost_basis == exact_cost_basis, f"cost_basis drifted: {h_big.cost_basis} vs {exact_cost_basis}"
    assert abs(h_big.shares * h_big.cost_price - exact_cost_basis) < 0.005

    # 2. 模拟历史 6 位截断 JSON（有显式 cost_basis）回读，仍应零漂移保留精确 cost_basis
    raw_state = json.loads(ledger_json.read_text(encoding="utf-8"))
    for hd in raw_state["holdings"]:
        if hd["fund_code"] == "005561":
            hd["cost_price"] = round(exact_cost_basis / exact_shares, 6)
            for b in hd["batches"]:
                b["cost_nav"] = round(exact_cost_basis / exact_shares, 6)
    ledger_json.write_text(json.dumps(raw_state, ensure_ascii=False, indent=2), encoding="utf-8")

    pm_legacy = PortfolioManager(db_path=str(ledger_db), ledger_json_path=str(ledger_json))
    assert pm_legacy.holdings["005561"].cost_basis == exact_cost_basis

    # 3. locked_holdings_summary 全组合锁定期统计（含阿拉伯数字与中文数字“三个月持有”）
    from lookthrough_analyzer import infer_lock_period_days
    assert infer_lock_period_days("999102", "示例多元配置三个月持有混合(FOF)C") == 90
    assert infer_lock_period_days("999103", "示例一年持有期债券A") == 365

    lk = pm_reloaded.get_locked_holdings_summary()
    assert lk["locked_fund_count"] == 2
    assert lk["active_locked_count"] == 2
    assert lk["locked_total_amount"] == 50000.0
    total_mv = pm_reloaded.total_market_value
    assert abs(lk["locked_weight_pct"] - round(50000.0 / total_mv * 100.0, 2)) < 0.02
    by_code = {x["fund_code"]: x for x in lk["items"]}
    assert by_code["018757"]["lock_period_days"] == 30 and by_code["018757"]["remaining_lock_days"] == 20
    assert by_code["999101"]["lock_period_days"] == 180 and by_code["999101"]["remaining_lock_days"] == 130

    # 验证诊断汇总接口均挂载 locked_holdings_summary
    cush = pm_reloaded.calculate_portfolio_cushion_and_stress_model()
    assert cush["locked_holdings_summary"]["locked_fund_count"] == 2
    pen = pm_reloaded.calculate_portfolio_penetration_risk()
    assert pen["locked_holdings_summary"]["locked_fund_count"] == 2
