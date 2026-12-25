# -*- coding: utf-8 -*-
"""
v2.9.4 Batch 4: 风控哨兵重写、现金流剥离、断更历史净值回补与调度闭环单测
=======================================================================
100% 纯合成数据 + AGY2_DATA_DIR / tmp_path 隔离（严禁包含任何真实持仓或私有账本 ID）：
  1. shadow_portfolio_tracker 外部出入金剥离（+50,000 入金 / -4,000 提现零虚增超额 + 改良 Dietz 分母）
  2. run_daily_forward_tracker --record-private-ledgers 真盘后净值拉取 + 真实平滑目标权重 + 3 个调度脚本接通
  3. private_advice_auditor 48 只非湖仓基金断更历史官方净值按需回补（含磁盘缓存与锚定零跳变）+ 顶层 quality_gate 对齐
  4. ActiveRiskSentry 锁定期告警 / 批量未满7天聚合 / 稳健FOF真实权益占比 / 禁浮亏喊超买 / QDII双向汇率 / 主题与集群集中度 / 008888 修正
  5. PortfolioManager 动态相关性真实持仓集群感知 + generate_zero_start_blueprint C3/C4/C5 改推 A 类底仓
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict

import numpy as np
import pandas as pd
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY_DIR = ROOT_DIR / "AGY2_FundAdvisory"
SCRIPTS_DIR = ROOT_DIR / "scripts"
for _p in (str(ROOT_DIR), str(AGY_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


# =============================================================================
# 1. shadow_portfolio_tracker 外部出入金剥离
# =============================================================================

def test_shadow_tracker_external_cashflow_stripping_deposit_and_withdraw(tmp_path: Path):
    import shadow_portfolio_tracker as spt

    lid = "synth_cf_strip"
    init_holdings = {
        "880001": {
            "fund_name": "合成稳健基A",
            "shares": 10000.0,
            "current_nav": 1.00,
            "cost_price": 1.00,
            "market_value": 10000.0,
        },
    }
    spt.freeze_shadow_baseline(
        lid,
        init_holdings,
        baseline_name="合成现金流剥离测试基线",
        available_cash=2000.0,
        in_transit_cash=0.0,
        frozen_date="2026-05-10",
        data_dir=tmp_path,
    )

    # 场景 A：市场净值不动，基线日之后外部转入 +50,000 元（基线日及之前流水应忽略）
    cf_file = tmp_path / f"cashflows_{lid}.json"
    cf_file.write_text(
        json.dumps([
            {"date": "2026-05-01", "tx_type": "DEPOSIT", "amount": 9999.0},   # <= baseline_date，忽略
            {"date": "2026-05-10", "tx_type": "DEPOSIT", "amount": 8888.0},   # == baseline_date，忽略
            {"date": "2026-05-12", "tx_type": "DEPOSIT", "amount": 50000.0},  # > baseline_date，计入 +50,000
        ]),
        encoding="utf-8",
    )

    # 实盘把 50,000 元全额加仓到同净值 1.00 的基金里（市场净值未变）
    live_after_deposit = {
        "880001": {
            "fund_name": "合成稳健基A",
            "shares": 60000.0,
            "current_nav": 1.00,
            "cost_price": 1.00,
            "market_value": 60000.0,
        },
    }
    res_dep = spt.compare_live_vs_shadow(
        lid,
        live_after_deposit,
        {"880001": 1.00},
        live_available_cash=2000.0,
        data_dir=tmp_path,
    )
    assert res_dep["cashflow_adjusted"] is True
    assert res_dep["net_external_cashflow"] == pytest.approx(50000.0, abs=0.01)
    assert res_dep["excess_yuan"] == pytest.approx(0.0, abs=0.01)
    assert res_dep["excess_return_pct"] == pytest.approx(0.0, abs=0.01)
    assert res_dep["live_return_pct"] == pytest.approx(0.0, abs=0.01)
    assert res_dep["shadow_return_pct"] == pytest.approx(0.0, abs=0.01)
    assert res_dep["effective_denominator"] == pytest.approx(62000.0, abs=0.01)

    # 场景 B：市场净值不动，外部提现 -4,000 元（赎回 2000 份 + 提走 2000 现金）
    cf_file.write_text(
        json.dumps([
            {"date": "2026-05-15", "tx_type": "WITHDRAW", "amount": 4000.0},
        ]),
        encoding="utf-8",
    )
    live_after_withdraw = {
        "880001": {
            "fund_name": "合成稳健基A",
            "shares": 8000.0,
            "current_nav": 1.00,
            "cost_price": 1.00,
            "market_value": 8000.0,
        },
    }
    res_wd = spt.compare_live_vs_shadow(
        lid,
        live_after_withdraw,
        {"880001": 1.00},
        live_available_cash=0.0,
        data_dir=tmp_path,
    )
    assert res_wd["cashflow_adjusted"] is True
    assert res_wd["net_external_cashflow"] == pytest.approx(-4000.0, abs=0.01)
    assert res_wd["excess_yuan"] == pytest.approx(0.0, abs=0.01)
    assert res_wd["excess_return_pct"] == pytest.approx(0.0, abs=0.01)

    # 场景 C：显式传入 net_external_cashflow=+50000 且实盘真实跑赢市场 +620 元
    res_explicit = spt.compare_live_vs_shadow(
        lid,
        {
            "880001": {"fund_name": "合成稳健基A", "shares": 60620.0, "current_nav": 1.00, "cost_price": 1.00},
        },
        {"880001": 1.00},
        live_available_cash=2000.0,
        net_external_cashflow=50000.0,
        data_dir=tmp_path,
    )
    assert res_explicit["net_external_cashflow"] == pytest.approx(50000.0, abs=0.01)
    assert res_explicit["excess_yuan"] == pytest.approx(620.0, abs=0.01)
    # 改良 Dietz 分母 = 12000 + 50000 = 62000 => 620 / 62000 = +1.00%
    assert res_explicit["excess_return_pct"] == pytest.approx(1.00, abs=0.01)


# =============================================================================
# 2. 定时前瞻脚本 --record-private-ledgers 3 连断链根治 + 调度脚本接通
# =============================================================================

def test_record_all_live_private_ledgers_fetches_real_nav_and_non_self_target_weights(tmp_path: Path, monkeypatch):
    import private_advice_auditor as paa
    import run_daily_forward_tracker as rdft
    import valuation_engine as ve_mod
    from strategy_bridge import StrategyBridge

    # 构造 1 个合成实盘账本，含 3 只非湖仓占位持仓（nav=1.0, shares==mv），且单基高度集中 (80% 科技基)
    led_dir = tmp_path / "ledgers"
    led_dir.mkdir(parents=True, exist_ok=True)
    lid = "synth_live_non_lh"
    (led_dir / f"{lid}.json").write_text(
        json.dumps({
            "version": "AGY2_PORTFOLIO_V2",
            "available_cash": 1000.0,
            "in_transit_cash": 0.0,
            "total_market_value": 10000.0,
            "total_equity": 11000.0,
            "holdings": [
                {
                    "fund_code": "880101",
                    "fund_name": "合成人工智能科技混合A",
                    "share_class": "A",
                    "shares": 8000.0,
                    "cost_price": 1.00,
                    "current_nav": 1.00,
                    "market_value": 8000.0,
                    "first_buy_date": "2025-10-01",
                    "batches": [{"batch_id": "b1", "buy_date": "2025-10-01", "shares": 8000.0, "cost_nav": 1.00, "holding_days": 120}],
                },
                {
                    "fund_code": "880102",
                    "fund_name": "合成宽基蓝筹指数A",
                    "share_class": "A",
                    "shares": 1000.0,
                    "cost_price": 1.00,
                    "current_nav": 1.00,
                    "market_value": 1000.0,
                    "first_buy_date": "2025-10-01",
                    "batches": [{"batch_id": "b2", "buy_date": "2025-10-01", "shares": 1000.0, "cost_nav": 1.00, "holding_days": 120}],
                },
                {
                    "fund_code": "880103",
                    "fund_name": "合成纯债稳健债券A",
                    "share_class": "A",
                    "shares": 1000.0,
                    "cost_price": 1.00,
                    "current_nav": 1.00,
                    "market_value": 1000.0,
                    "first_buy_date": "2025-10-01",
                    "batches": [{"batch_id": "b3", "buy_date": "2025-10-01", "shares": 1000.0, "cost_nav": 1.00, "holding_days": 120}],
                },
            ],
        }),
        encoding="utf-8",
    )
    (tmp_path / "ledgers_index.json").write_text(
        json.dumps({
            "version": "1.0",
            "active_ledger_id": lid,
            "ledgers": [
                {
                    "id": lid,
                    "name": "合成非湖仓实盘",
                    "type": "live",
                    "file": f"data/ledgers/{lid}.json",
                    "db_file": f"data/ledgers/{lid}.db",
                    "default_tier": "C3",
                }
            ],
        }),
        encoding="utf-8",
    )

    class _FakeQuote:
        def __init__(self, code: str, nav: float):
            self.fund_code = code
            self.official_nav = nav
            self.dwjz = nav
            self.gsz = nav

    fetched_codes_seen = []

    def _mock_prefetch(codes):
        fetched_codes_seen.extend(list(codes))
        return {
            "880101": _FakeQuote("880101", 2.15),
            "880102": _FakeQuote("880102", 1.48),
            "880103": _FakeQuote("880103", 1.12),
        }

    captured_tw: Dict[str, float] = {}
    orig_gen = StrategyBridge.generate_ai_rebalance_orders

    def _spy_gen(holdings, avail_cash, target_weights, **kwargs):
        captured_tw.clear()
        captured_tw.update(target_weights or {})
        return orig_gen(holdings, avail_cash, target_weights, **kwargs)

    monkeypatch.setattr(ve_mod, "prefetch_batch_fund_quotes", _mock_prefetch)
    monkeypatch.setattr(
        StrategyBridge,
        "get_latest_market_snapshot",
        classmethod(lambda cls, **kw: {"date": "2026-06-15", "lag_trade_days": 0, "ten_dim_valid_count": 7, "market_state_code": "NEUTRAL"}),
    )
    monkeypatch.setattr(StrategyBridge, "generate_ai_rebalance_orders", staticmethod(_spy_gen))

    res = rdft._record_all_live_private_ledgers(data_dir=tmp_path, trade_date="2026-06-15")
    assert res["recorded_count"] == 1
    # 1. 验证调用了 prefetch_batch_fund_quotes 拉取全部非湖仓持仓真实净值
    assert set(fetched_codes_seen) >= {"880101", "880102", "880103"}
    audit_path = paa.get_private_audit_path(lid, data_dir=tmp_path)
    rec = json.loads(audit_path.read_text(encoding="utf-8").splitlines()[-1])
    assert rec["holdings_nav_snapshot"]["880101"] == pytest.approx(2.15, abs=1e-4)
    assert rec["holdings_nav_snapshot"]["880102"] == pytest.approx(1.48, abs=1e-4)
    assert rec["holdings_nav_snapshot"]["880103"] == pytest.approx(1.12, abs=1e-4)

    # 2. 验证目标权重非自身当前权重 cur_w（880101 当前约 72.7%/80%，应被单基上限 28% 裁剪并回补纯债 880103）
    assert captured_tw["880101"] <= 0.30, f"Single-fund cap must trim 880101, got {captured_tw}"
    assert captured_tw["880103"] > 0.40, f"Trimmed weight should route to unlocked bond anchor 880103, got {captured_tw}"


def test_scheduler_scripts_wire_record_private_ledgers():
    ps1_text = (SCRIPTS_DIR / "install_windows_forward_tracker.ps1").read_text(encoding="utf-8")
    assert "[switch]$RecordPrivateLedgers" in ps1_text
    assert "--record-private-ledgers" in ps1_text

    sh_text = (SCRIPTS_DIR / "install_nas_forward_tracker_cron.sh").read_text(encoding="utf-8")
    assert "--record-private-ledgers)" in sh_text
    assert "RECORD_PRIVATE_LEDGERS=1" in sh_text
    assert "--record-private-ledgers" in sh_text

    vbs_text = (SCRIPTS_DIR / "launch_forward_tracker_silent.vbs").read_text(encoding="utf-8")
    assert "--record-private-ledgers" in vbs_text


# =============================================================================
# 3. 48 只非湖仓基金断更历史官方净值按需回补 + 顶层 quality_gate 对齐
# =============================================================================

def test_non_lakehouse_gap_backfill_resolves_t1_and_top_level_quality_gate(tmp_path: Path, monkeypatch):
    import market_lakehouse as ml
    import private_advice_auditor as paa

    # 合成连续 10 个交易日，用户仅在 Day 0（DEGRADED）与 Day 1（VERIFIED）记录快照，随后断更 5 个交易日！
    dates = pd.bdate_range("2026-04-06", periods=10)
    d_strs = [d.strftime("%Y-%m-%d") for d in dates]

    lid = "synth_gap_backfill"
    pm = {
        "holdings": {
            "880201": {
                "fund_name": "合成非湖仓成长混合A",
                "shares": 5000.0,
                "current_nav": 1.20,
                "cost_price": 1.15,
                "holding_days": 60,
            }
        },
        "available_cash": 1000.0,
        "in_transit_cash": 0.0,
    }

    # Day 0: DEGRADED 历史快照
    r0 = paa.record_ledger_advice_snapshot(
        ledger_id=lid,
        pm=pm,
        tier="C3",
        market_snapshot={"date": "2026-03-01", "lag_trade_days": 20, "ten_dim_valid_count": 2},
        rebalance_result={"items": []},
        quotes_map={"880201": 1.18},
        data_dir=tmp_path,
        trade_date=d_strs[0],
    )
    assert r0["quality_gate"] == "DEGRADED"

    # Day 1: VERIFIED 快照，产生 BUY 880201 建议（T0 单位净值 = 1.20，费率 0.15%）
    r1 = paa.record_ledger_advice_snapshot(
        ledger_id=lid,
        pm=pm,
        tier="C3",
        market_snapshot={"date": d_strs[1], "lag_trade_days": 0, "ten_dim_valid_count": 8},
        rebalance_result={
            "items": [
                {"fund_code": "880201", "fund_name": "合成非湖仓成长混合A", "action": "BUY", "amount": 10000.0, "est_fee": 15.0}
            ]
        },
        quotes_map={"880201": 1.20},
        data_dir=tmp_path,
        trade_date=d_strs[1],
    )
    assert r1["quality_gate"] == "VERIFIED"

    # 模拟 4 个交易日后才评估（仅传入 Day 6 的 current_nav_map，T+1 窗口 [1,3] 在原快照中完全断更！）
    # 同时构造官方复权净值（不同数值基准 adj_nav 从 2.00 起步，验证锚定换算无跳变）：
    # Day 1: 2.000 -> Day 2 (T+1): 2.060 (+3.00%) -> Day 6 (T+5): 2.120 (+6.00%)
    adj_vals = [1.98, 2.00, 2.06, 2.07, 2.08, 2.10, 2.12, 2.13, 2.14, 2.15]
    fetch_calls = []

    def _mock_fetch_pingzhong(code: str, timeout: int = 10):
        fetch_calls.append(code)
        return {
            "fund_code": code,
            "df": pd.DataFrame({"date": dates, "adj_nav": adj_vals, "unit_nav": [v * 0.6 for v in adj_vals]}),
        }

    monkeypatch.setattr(ml, "_fetch_pingzhongdata_adjusted_nav", _mock_fetch_pingzhong)

    ev1 = paa.evaluate_private_four_dimensions(
        ledger_id=lid,
        pm=pm,
        current_nav_map={"880201": {"official_nav": 1.272, "official_pdate": d_strs[6]}},
        data_dir=tmp_path,
        tier="C3",
    )

    # 1. 验证成功按需回补并写入磁盘缓存，T+1 和 T+5 均脱离 pending 且扣费收益率精准
    assert fetch_calls == ["880201"]
    cache_p = tmp_path / "private_audit" / "nav_history_cache.json"
    assert cache_p.is_file()
    t1 = ev1["dim_a_advice_accuracy"]["horizons"]["T+1"]
    assert t1["evaluated_count"] == 1
    assert t1["pending_count"] == 0
    assert t1["win_rate_pct"] == 100.0
    assert t1["avg_net_return_pct"] == pytest.approx(2.85, abs=0.02)  # +3.00% - 0.15%

    t5 = ev1["dim_a_advice_accuracy"]["horizons"]["T+5"]
    assert t5["evaluated_count"] == 1
    assert t5["avg_net_return_pct"] == pytest.approx(5.85, abs=0.02)  # +6.00% - 0.15%

    # 2. 验证顶层 quality_gate 取最新快照 VERIFIED（不被 Day 0 的 DEGRADED 永久锁死）
    assert ev1["quality_gate"] == "VERIFIED"
    assert len(ev1["recent_snapshots"]) == 2
    for rs in ev1["recent_snapshots"]:
        assert rs.get("entry_sha256")
        assert rs.get("summary")
        assert rs.get("quality_gate") in ("VERIFIED", "DEGRADED")

    # 3. 二次评估在离线模式（allow_network_backfill=False）直接命中磁盘缓存，不再联网
    ev2 = paa.evaluate_private_four_dimensions(
        ledger_id=lid,
        pm=pm,
        current_nav_map={"880201": {"official_nav": 1.272, "official_pdate": d_strs[6]}},
        data_dir=tmp_path,
        tier="C3",
        allow_network_backfill=False,
    )
    assert len(fetch_calls) == 1
    assert ev2["dim_a_advice_accuracy"]["horizons"]["T+1"]["evaluated_count"] == 1


# =============================================================================
# 4. ActiveRiskSentry 5 大风控盲区与误报重写 + 008888 错标修正
# =============================================================================

def test_radar_catalog_008888_corrected_to_c_class():
    from advisory_engine import RADAR_SECTOR_CATALOG

    semi = RADAR_SECTOR_CATALOG["semiconductor"]
    assert semi["top_fund_code"] == "008888"
    assert semi["top_fund_name"] == "华夏国证半导体芯片ETF联接C"
    assert semi["default_fund"]["name"] == "华夏国证半导体芯片ETF联接C"
    assert semi["default_fund"]["share_class"] == "C"


def test_active_risk_sentry_locked_holdings_and_bulk_short_lock_aggregation(tmp_path: Path):
    from advisory_engine import ActiveRiskSentry

    sentry = ActiveRiskSentry(watchdog_path=str(tmp_path / "wd.json"))

    # 构造 10 只批量导入未满 7 天基金（其中含 2 只封闭持有期基金），验证聚合防刷屏 + 封闭锁定期告警
    holdings = []
    for idx in range(10):
        code = f"88100{idx}"
        if idx == 0:
            name = "合成稳益增强30天持有债券C"
        elif idx == 1:
            name = "合成稳健6个月持有混合(FOF)A"
        else:
            name = f"合成纯债基金{idx}A"
        holdings.append({
            "fund_code": code,
            "fund_name": name,
            "share_class": "C" if name.endswith("C") else "A",
            "holding_days": 2,
            "market_value": 5000.0,
            "cost_price": 1.0,
            "current_nav": 1.0,
        })

    rep = sentry.inspect_portfolio(
        holdings=holdings,
        market_snapshot={"date": "2026-06-15", "lag_trade_days": 0},
        fund_metadata={h["fund_code"]: {"aum_billion": 10.0} for h in holdings},
    )
    alerts = rep["alerts"]

    # 1. 未满 7 天红牌应聚合为 1 条（不再输出 10 条淹没核心风险）
    short_lock_alerts = [a for a in alerts if a.get("dimension") == "未满7天锁仓" and a.get("level") == "red"]
    assert len(short_lock_alerts) == 1
    assert short_lock_alerts[0].get("is_aggregated") is True
    assert short_lock_alerts[0].get("aggregated_count") == 10

    # 2. 必须检出 2 只封闭持有期基金并输出封闭锁定期告警
    lk_alerts = [a for a in alerts if a.get("dimension") == "封闭锁定期"]
    assert len(lk_alerts) == 1
    assert lk_alerts[0]["locked_fund_count"] == 2
    assert lk_alerts[0]["active_locked_count"] == 2
    assert rep["locked_holdings_summary"]["locked_fund_count"] == 2


def test_active_risk_sentry_stable_fof_equity_ratio_no_false_alarm(tmp_path: Path):
    from advisory_engine import ActiveRiskSentry

    sentry = ActiveRiskSentry(watchdog_path=str(tmp_path / "wd_fof.json"))
    # 稳健专户：60% 固收+/稳健FOF（权益折算 25% => 15%）+ 40% 纯债（0%）=> 真实权益仅 15%，绝不超 C2 上限 40%！
    holdings = [
        {"fund_code": "882001", "fund_name": "合成稳健养老一年持有混合(FOF)A", "share_class": "A", "holding_days": 120, "market_value": 30000.0, "cost_price": 1.0, "current_nav": 1.0},
        {"fund_code": "882002", "fund_name": "合成安悦稳健6个月持有混合(FOF)C", "share_class": "C", "holding_days": 120, "market_value": 30000.0, "cost_price": 1.0, "current_nav": 1.0},
        {"fund_code": "002351", "fund_name": "易方达裕祥回报债券A", "share_class": "A", "holding_days": 120, "market_value": 40000.0, "cost_price": 1.0, "current_nav": 1.0},
    ]
    rep = sentry.inspect_portfolio(
        holdings=holdings,
        market_snapshot={"date": "2026-06-15", "lag_trade_days": 0},
        fund_metadata={h["fund_code"]: {"aum_billion": 20.0} for h in holdings},
        investor_risk_tier="C2",
    )
    suit_alerts = [a for a in rep["alerts"] if a.get("dimension") == "投资者适当性"]
    assert not suit_alerts, f"Stable FOF + pure bond C2 portfolio must NOT falsely breach equity cap: {suit_alerts}"


def test_active_risk_sentry_blocks_overbought_on_losing_or_stale_and_qdii_two_way_fx_and_theme_concentration(tmp_path: Path):
    from advisory_engine import ActiveRiskSentry

    sentry = ActiveRiskSentry(watchdog_path=str(tmp_path / "wd_rules.json"))

    # 场景 1: 浮亏 -15% 科技基，即使显式/赛道 bias_20 = +8.5%，绝不允许喊"短期暴涨超买"止盈
    holdings_loss = [
        {
            "fund_code": "883001",
            "fund_name": "合成半导体芯片主题混合A",
            "share_class": "A",
            "holding_days": 90,
            "market_value": 42000.0,
            "cost_price": 1.20,
            "current_nav": 1.02,  # 浮亏 -15%
            "bias_20": 8.5,
        },
        {
            "fund_code": "883002",
            "fund_name": "合成人工智能算力混合A",
            "share_class": "A",
            "holding_days": 90,
            "market_value": 38000.0,
            "cost_price": 1.20,
            "current_nav": 1.00,  # 浮亏 -16.7%
        },
        {
            "fund_code": "050025",
            "fund_name": "博时标普500ETF联接A",
            "share_class": "A",
            "holding_days": 90,
            "market_value": 20000.0,
            "cost_price": 1.00,
            "current_nav": 1.02,
        },
    ]
    rep = sentry.inspect_portfolio(
        holdings=holdings_loss,
        market_snapshot={"date": "2026-06-15", "lag_trade_days": 10},
        fund_metadata={h["fund_code"]: {"aum_billion": 20.0} for h in holdings_loss},
    )
    alerts = rep["alerts"]

    # 绝不能对浮亏基喊超买止盈
    overbought_alerts = [a for a in alerts if a.get("dimension") == "超买拥挤"]
    assert not overbought_alerts, f"Losing fund must NOT get overbought take-profit alert: {overbought_alerts}"

    # 未锁汇 QDII 必须输出双向汇率风险提示，绝不输出单边锁汇增厚报喜
    fx_risk_alerts = [a for a in alerts if a.get("dimension") == "跨境汇率风险"]
    assert len(fx_risk_alerts) == 1
    assert "升值" in fx_risk_alerts[0]["desc"] and "双向汇率" in fx_risk_alerts[0]["title"]
    assert not [a for a in alerts if a.get("action_type") == "fx_hedged_arbitrage"]

    # 科技/半导体/AI 集群占比 80% 且加权回撤 > 10% -> 必须触发红色集群回撤集中度预警
    tech_cluster_alerts = [
        a for a in alerts
        if a.get("dimension") == "同类集中度与单基上限" and a.get("sector") == "高波科技成长"
    ]
    assert len(tech_cluster_alerts) == 1
    assert tech_cluster_alerts[0]["level"] == "red"
    assert tech_cluster_alerts[0]["cluster_pnl_pct"] <= -10.0

    # 场景 2: 红利主题合计占比 > 30% -> 显式触发主题集中度告警
    holdings_div = [
        {"fund_code": "005561", "fund_name": "创金合信红利低波A", "share_class": "A", "holding_days": 90, "market_value": 20000.0, "cost_price": 1.0, "current_nav": 1.05},
        {"fund_code": "100032", "fund_name": "富国中证红利增强A", "share_class": "A", "holding_days": 90, "market_value": 20000.0, "cost_price": 1.0, "current_nav": 1.03},
        {"fund_code": "002351", "fund_name": "易方达裕祥回报债券A", "share_class": "A", "holding_days": 90, "market_value": 60000.0, "cost_price": 1.0, "current_nav": 1.01},
    ]
    rep_div = sentry.inspect_portfolio(
        holdings=holdings_div,
        market_snapshot={"date": "2026-06-15", "lag_trade_days": 0},
        fund_metadata={h["fund_code"]: {"aum_billion": 20.0} for h in holdings_div},
    )
    div_alerts = [a for a in rep_div["alerts"] if a.get("dimension") == "主题集中度" and a.get("theme") == "红利高股息"]
    assert len(div_alerts) == 1
    assert div_alerts[0]["ratio"] == pytest.approx(0.40, abs=0.01)


# =============================================================================
# 5. 动态相关性真实持仓集群感知 + 零起步蓝图改推 A 类底仓
# =============================================================================

def test_dynamic_correlation_mutation_detects_high_vol_ai_tech_cluster():
    from portfolio_manager import PortfolioManager

    # 纯合成 95% 科技/AI 浮亏 -18.5% 专户，不传 simulated_corr
    ai_holdings = {
        "884001": {"fund_code": "884001", "fund_name": "合成人工智能主题混合A", "market_value": 50000.0, "cost_price": 1.25, "current_nav": 1.01},
        "884002": {"fund_code": "884002", "fund_name": "合成半导体芯片算力混合C", "market_value": 45000.0, "cost_price": 1.22, "current_nav": 1.00},
        "002351": {"fund_code": "002351", "fund_name": "易方达裕祥回报债券A", "market_value": 5000.0, "cost_price": 1.00, "current_nav": 1.01},
    }
    res = PortfolioManager.evaluate_dynamic_correlation_mutation(holdings=ai_holdings)
    assert res["is_triggered"] is True, f"95% AI/tech cluster must trigger correlation alarm: {res}"
    assert res["is_liquidity_shift_triggered"] is True
    assert res["correlation_source"] == "holdings_cluster_aware"
    assert res["current_correlation"] >= 0.80
    assert res["dominant_cluster_weight_pct"] >= 90.0
    assert "相关性健康" not in res["alert_title"]
    assert "共振" in res["alert_title"]


def test_zero_start_blueprint_c3_c4_c5_recommend_a_class_core():
    from portfolio_manager import PortfolioManager

    for tier in ("C3", "C4", "C5"):
        bp = PortfolioManager.generate_zero_start_blueprint(total_capital=100000.0, tier=tier)
        codes = {str(it["fund_code"]).strip().zfill(6) for it in bp["items"]}
        assert "011612" in codes, f"{tier} blueprint must recommend 011612 (A class), got {codes}"
        assert "011613" not in codes, f"{tier} blueprint must NOT default to C class 011613, got {codes}"
        assert "006382" not in codes, f"{tier} blueprint must NOT default to C class 006382, got {codes}"
        if tier in ("C3", "C4"):
            assert "001052" in codes, f"{tier} blueprint must recommend 001052 (A class), got {codes}"
