# -*- coding: utf-8 -*-
"""
v2.9.4 Batch 3: Private Ledger Four-Dimensional Forward Audit & Same-Denominator Shadow Tracker Tests
=====================================================================================================
100% synthetic data & AGY2_DATA_DIR / tmp_path isolation (zero personal holdings or real ledger IDs):
  1. `.gitignore` strictly blocks `data/private_audit/` and `AGY2_FundAdvisory/data/private_audit/`.
  2. SHA256 hash chain idempotency, force same-day update, 1-byte tamper & non-monotonic date rejection.
  3. Quality gate honesty: `DEGRADED` snapshots never leak into verified win-rate statistics.
  4. T+1 / T+5 / T+20 after-fee official NAV attribution + lakehouse vs non-lakehouse stratification + Dim C risk defense.
  5. `shadow_portfolio_tracker` same-denominator mathematical identities (floating loss start, cash, in-transit, friction fees, legacy fallback).
  6. `scripts/run_daily_forward_tracker.py` private audit `fund_nav_snapshot` non-empty fix (escapes `PENDING_NAV`) & `--record-private-ledgers`.
"""

from __future__ import annotations

import json
import subprocess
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


def _make_synthetic_pm(
    holdings: Dict[str, Dict[str, Any]],
    available_cash: float = 0.0,
    in_transit_cash: float = 0.0,
    cumulative_fees: float = 0.0,
) -> Dict[str, Any]:
    return {
        "holdings": holdings,
        "available_cash": available_cash,
        "in_transit_cash": in_transit_cash,
        "cumulative_fees": cumulative_fees,
    }


def _build_synthetic_lakehouse(data_dir: Path, dates: pd.DatetimeIndex, nav_cols: Dict[str, Any]) -> None:
    proc = data_dir / "processed"
    proc.mkdir(parents=True, exist_ok=True)
    nav_df = pd.DataFrame(nav_cols, index=dates)
    nav_df.to_parquet(proc / "market_elite_nav_matrix.parquet")
    meta_rows = []
    for idx, code in enumerate(nav_cols.keys()):
        meta_rows.append({
            "fund_code": str(code).zfill(6),
            "fund_name": f"合成精英基金_{idx + 1}",
            "bucket_10": "pure_bond" if idx % 2 == 0 else "broad_index",
            "asset_class": "bond" if idx % 2 == 0 else "equity",
            "is_index_eligible": True,
        })
    pd.DataFrame(meta_rows).to_parquet(proc / "market_elite_meta.parquet")


def test_gitignore_blocks_private_audit_directories():
    gi_text = (ROOT_DIR / ".gitignore").read_text(encoding="utf-8")
    assert "data/private_audit/" in gi_text
    assert "AGY2_FundAdvisory/data/private_audit/" in gi_text

    for sample_rel in (
        "data/private_audit/synth_demo_advice_log.jsonl",
        "AGY2_FundAdvisory/data/private_audit/synth_demo_advice_log.jsonl",
    ):
        proc = subprocess.run(
            ["git", "check-ignore", "-v", sample_rel],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"Expected git check-ignore hit for {sample_rel}, stderr={proc.stderr}"
        assert "private_audit" in proc.stdout


def test_private_audit_hash_chain_idempotency_and_tamper_detection(tmp_path):
    import private_advice_auditor as paa
    import shadow_portfolio_tracker as spt

    lid = "synth_chain_ledger"
    pm = _make_synthetic_pm(
        holdings={
            "900001": {"fund_name": "合成债券A", "shares": 5000.0, "current_nav": 1.20, "cost_price": 1.10, "holding_days": 90},
            "900002": {"fund_name": "合成宽基A", "shares": 4000.0, "current_nav": 1.50, "cost_price": 1.40, "holding_days": 60},
        },
        available_cash=2000.0,
        in_transit_cash=500.0,
    )
    snap_ok = {
        "date": "2026-06-01",
        "lag_trade_days": 0,
        "ten_dim_valid_count": 7,
        "market_state_code": "NEUTRAL",
    }
    reb = {
        "items": [
            {"fund_code": "900001", "fund_name": "合成债券A", "action": "BUY", "amount": 1000.0, "est_fee": 1.5, "lock_period_days": 30, "safety_warning": "🔒 30天持有锁定期提醒"},
        ],
        "funding_summary": {"available_cash": 2000.0, "funding_balanced": True},
    }

    r1 = paa.record_ledger_advice_snapshot(
        ledger_id=lid,
        pm=pm,
        tier="C3",
        market_snapshot=snap_ok,
        rebalance_result=reb,
        data_dir=tmp_path,
        trade_date="2026-06-01",
    )
    assert r1["recorded"] is True
    assert r1["quality_gate"] == "VERIFIED"
    assert r1["shadow_baseline_initialized"] is True

    # Auto-initialized shadow baseline persists cash + total equity
    bl = spt.get_shadow_baseline(lid, data_dir=tmp_path)
    assert bl is not None
    assert bl["initial_total_market_value"] == pytest.approx(12000.0, abs=0.01)
    assert bl["initial_available_cash"] == pytest.approx(2000.0, abs=0.01)
    assert bl["initial_in_transit_cash"] == pytest.approx(500.0, abs=0.01)
    assert bl["initial_total_equity"] == pytest.approx(14500.0, abs=0.01)

    # Same-day idempotency: second call without force_update_same_day must NOT append
    r1_dup = paa.record_ledger_advice_snapshot(
        ledger_id=lid,
        pm=pm,
        tier="C3",
        market_snapshot=snap_ok,
        rebalance_result=reb,
        data_dir=tmp_path,
        trade_date="2026-06-01",
    )
    assert r1_dup["recorded"] is False
    assert r1_dup["already_recorded"] is True
    assert r1_dup["entry_sha256"] == r1["entry_sha256"]

    # Force same-day update re-chains cleanly
    r1_upd = paa.record_ledger_advice_snapshot(
        ledger_id=lid,
        pm=pm,
        tier="C2",
        market_snapshot=snap_ok,
        rebalance_result=reb,
        data_dir=tmp_path,
        trade_date="2026-06-01",
        force_update_same_day=True,
    )
    assert r1_upd["recorded"] is True
    assert r1_upd["tier"] == "C2"

    # Append Day 2
    snap_d2 = dict(snap_ok, date="2026-06-02")
    r2 = paa.record_ledger_advice_snapshot(
        ledger_id=lid,
        pm=pm,
        tier="C3",
        market_snapshot=snap_d2,
        rebalance_result=reb,
        data_dir=tmp_path,
        trade_date="2026-06-02",
    )
    assert r2["recorded"] is True
    assert r2["record"]["prev_sha256"] == r1_upd["entry_sha256"]

    v_ok = paa.verify_private_audit_chain(lid, data_dir=tmp_path)
    assert v_ok["valid"] is True
    assert v_ok["total_records"] == 2
    assert v_ok["hashed_count"] == 2
    assert v_ok["head_sha256"] == r2["entry_sha256"]

    # 1-byte tamper detection
    audit_path = paa.get_private_audit_path(lid, data_dir=tmp_path)
    raw_lines = audit_path.read_text(encoding="utf-8").splitlines()
    tampered_rec = json.loads(raw_lines[0])
    tampered_rec["total_equity"] = float(tampered_rec["total_equity"]) + 0.01
    audit_path.write_text(
        "\n".join([json.dumps(tampered_rec, ensure_ascii=False)] + raw_lines[1:]) + "\n",
        encoding="utf-8",
    )
    v_bad = paa.verify_private_audit_chain(lid, data_dir=tmp_path)
    assert v_bad["valid"] is False
    assert v_bad["broken_index"] == 0


def test_degraded_snapshots_never_mix_into_verified_accuracy(tmp_path):
    import private_advice_auditor as paa

    dates = pd.bdate_range("2026-05-04", periods=15)
    d_strs = [d.strftime("%Y-%m-%d") for d in dates]
    # 900010 surges +30% right after Day 0 (DEGRADED); 900011 drops -3% after Day 1 (VERIFIED)
    nav_10 = [1.00] + [1.30] * 14
    nav_11 = [1.00, 1.00] + [0.97] * 13
    _build_synthetic_lakehouse(tmp_path, dates, {"900010": nav_10, "900011": nav_11})

    lid = "synth_degraded_gate"
    pm = _make_synthetic_pm(
        holdings={
            "900010": {"fund_name": "合成滞后基", "shares": 1000.0, "current_nav": 1.00, "cost_price": 1.00},
            "900011": {"fund_name": "合成正常基", "shares": 1000.0, "current_nav": 1.00, "cost_price": 1.00},
        },
        available_cash=1000.0,
    )

    # Day 0: DEGRADED (lag_trade_days=12 > 3) with huge winning BUY on 900010
    res_deg = paa.record_ledger_advice_snapshot(
        ledger_id=lid,
        pm=pm,
        tier="C3",
        market_snapshot={"date": "2026-04-10", "lag_trade_days": 12, "ten_dim_valid_count": 2},
        rebalance_result={"items": [{"fund_code": "900010", "action": "BUY", "amount": 1000.0, "est_fee": 1.5}]},
        data_dir=tmp_path,
        trade_date=d_strs[0],
    )
    assert res_deg["quality_gate"] == "DEGRADED"
    assert len(res_deg["degraded_reasons"]) >= 2

    # When ONLY degraded snapshots exist, accuracy MUST remain DEGRADED_ONLY with 0 evaluated orders
    ev_only_deg = paa.evaluate_private_four_dimensions(lid, pm, data_dir=tmp_path, tier="C3")
    assert ev_only_deg["chain_verified"] is True
    assert ev_only_deg["verified_snapshots"] == 0
    assert ev_only_deg["degraded_snapshots"] == 1
    assert ev_only_deg["maturity_stage"] == "DEGRADED_OBSERVATION"
    assert ev_only_deg["dim_a_advice_accuracy"]["status"] == "DEGRADED_ONLY"
    assert ev_only_deg["dim_a_advice_accuracy"]["horizons"]["T+1"]["evaluated_count"] == 0
    assert ev_only_deg["dim_a_advice_accuracy"]["horizons"]["T+1"]["win_rate_pct"] is None

    # Day 1: VERIFIED snapshot with losing BUY on 900011 (-3% - 0.15% = -3.15%)
    res_ver = paa.record_ledger_advice_snapshot(
        ledger_id=lid,
        pm=pm,
        tier="C3",
        market_snapshot={"date": d_strs[1], "lag_trade_days": 0, "ten_dim_valid_count": 6},
        rebalance_result={"items": [{"fund_code": "900011", "action": "BUY", "amount": 1000.0, "est_fee": 1.5}]},
        data_dir=tmp_path,
        trade_date=d_strs[1],
    )
    assert res_ver["quality_gate"] == "VERIFIED"

    ev_mixed = paa.evaluate_private_four_dimensions(lid, pm, data_dir=tmp_path, tier="C3")
    assert ev_mixed["verified_snapshots"] == 1
    assert ev_mixed["degraded_snapshots"] == 1
    t1 = ev_mixed["dim_a_advice_accuracy"]["horizons"]["T+1"]
    # Only the 1 VERIFIED order (900011, -3.15%) is counted; the +30% DEGRADED order is strictly excluded!
    assert t1["evaluated_count"] == 1
    assert t1["win_count"] == 0
    assert t1["win_rate_pct"] == 0.0
    assert t1["avg_net_return_pct"] == pytest.approx(-3.15, abs=0.02)


def test_t1_t5_t20_after_fee_attribution_lakehouse_stratification_and_risk_defense(tmp_path):
    import private_advice_auditor as paa

    # 25 consecutive weekdays (starting Monday 2026-03-02, no CN holiday in March)
    dates = pd.bdate_range("2026-03-02", periods=25)
    d_strs = [d.strftime("%Y-%m-%d") for d in dates]

    # 900001 (in-lakehouse BUY): T0=1.000, T+1=1.001 (+0.10% raw, < 0.15% fee => NET LOSS -0.05%),
    #                            T+5=1.030 (+3.00% raw => NET +2.85% WIN),
    #                            T+20=1.080 (+8.00% raw => NET +7.85% WIN)
    nav_01 = [1.000] * 25
    nav_01[1] = 1.001
    nav_01[5] = 1.030
    nav_01[20] = 1.080

    # 900002 (in-lakehouse SELL): T0=2.000, T+1=1.960 (-2.0% raw => avoided net +1.50% WIN after 0.50% fee),
    #                             T+5=1.900 (-5.0% raw => avoided net +4.50% WIN),
    #                             T+20=2.040 (+2.0% raw => missed gain net -2.50% LOSS)
    nav_02 = [2.000] * 25
    nav_02[1] = 1.960
    nav_02[5] = 1.900
    nav_02[20] = 2.040

    _build_synthetic_lakehouse(tmp_path, dates, {"900001": nav_01, "900002": nav_02})

    lid = "synth_four_dim"
    pm_d0 = _make_synthetic_pm(
        holdings={
            "900001": {"fund_name": "合成湖仓买基", "shares": 5000.0, "current_nav": 1.000, "cost_price": 1.000},
            "900002": {"fund_name": "合成湖仓卖基", "shares": 5000.0, "current_nav": 2.000, "cost_price": 2.000},
            "900099": {"fund_name": "合成非湖仓外推基", "shares": 2000.0, "current_nav": 1.000, "cost_price": 1.000},
        },
        available_cash=2000.0,
    )
    reb_d0 = {
        "items": [
            {"fund_code": "900001", "fund_name": "合成湖仓买基", "action": "BUY", "amount": 10000.0, "est_fee": 15.0, "lock_period_days": 30, "safety_warning": "🔒 30天持有锁定期提醒"},
            {"fund_code": "900002", "fund_name": "合成湖仓卖基", "action": "SELL", "amount": 10000.0, "est_fee": 50.0, "lock_period_days": 0, "safety_warning": ""},
            {"fund_code": "900099", "fund_name": "合成非湖仓外推基", "action": "BUY", "amount": 5000.0, "est_fee": 7.5, "lock_period_days": 0, "safety_warning": ""},
            {"fund_code": "900098", "fund_name": "合成7天拦截基", "action": "SELL", "amount": 3000.0, "est_fee": 0.0, "safety_blocked": True, "safety_warning": "🔴【7天安全红线拦截】未满7天禁止卖出"},
        ],
    }

    r0 = paa.record_ledger_advice_snapshot(
        ledger_id=lid,
        pm=pm_d0,
        tier="C3",
        market_snapshot={"date": d_strs[0], "lag_trade_days": 0, "ten_dim_valid_count": 8},
        rebalance_result=reb_d0,
        data_dir=tmp_path,
        trade_date=d_strs[0],
    )
    assert r0["quality_gate"] == "VERIFIED"
    # 2 out of 3 holdings are in lakehouse -> 66.7%
    assert r0["record"]["lakehouse_coverage_pct"] == pytest.approx(66.7, abs=0.1)

    # Record Day 5 snapshot to provide real T+5 NAV for non-lakehouse fund 900099 (1.040 => +4.0% - 0.15% = +3.85% WIN)
    # and simulate shallower live drawdown vs shadow drawdown (live rotated out of dropping 900002)
    pm_d5 = _make_synthetic_pm(
        holdings={
            "900001": {"fund_name": "合成湖仓买基", "shares": 14000.0, "current_nav": 1.030, "cost_price": 1.000},
            "900099": {"fund_name": "合成非湖仓外推基", "shares": 2000.0, "current_nav": 1.040, "cost_price": 1.000},
        },
        available_cash=2500.0,
    )
    paa.record_ledger_advice_snapshot(
        ledger_id=lid,
        pm=pm_d5,
        tier="C3",
        market_snapshot={"date": d_strs[5], "lag_trade_days": 0, "ten_dim_valid_count": 7},
        rebalance_result={"items": []},
        data_dir=tmp_path,
        trade_date=d_strs[5],
    )

    ev = paa.evaluate_private_four_dimensions(
        ledger_id=lid,
        pm=pm_d5,
        current_nav_map={"900001": 1.030, "900002": 1.900, "900099": 1.040},
        data_dir=tmp_path,
        tier="C3",
    )
    assert ev["chain_verified"] is True
    assert ev["same_denominator_verified"] is True

    dim_a = ev["dim_a_advice_accuracy"]
    assert dim_a["status"] == "EVALUATED"
    assert dim_a["verified_order_count"] == 3  # blocked 900098 excluded from directional orders

    # T+1: 900001 (-0.05% LOSS after 0.15% fee), 900002 (+1.50% WIN after 0.50% fee); 900099 pending at T+1
    h_t1 = dim_a["horizons"]["T+1"]
    assert h_t1["evaluated_count"] == 2
    assert h_t1["win_count"] == 1
    assert h_t1["win_rate_pct"] == 50.0
    assert h_t1["buy_win_rate_pct"] == 0.0
    assert h_t1["sell_win_rate_pct"] == 100.0

    # T+5: 900001 (+2.85% WIN), 900002 (+4.50% WIN), 900099 (+3.85% WIN)
    h_t5 = dim_a["horizons"]["T+5"]
    assert h_t5["evaluated_count"] == 3
    assert h_t5["win_count"] == 3
    assert h_t5["win_rate_pct"] == 100.0
    assert h_t5["avg_net_return_pct"] == pytest.approx((2.85 + 4.50 + 3.85) / 3.0, abs=0.02)

    # T+20: 900001 (+7.85% WIN), 900002 (-2.50% LOSS); 900099 pending at T+20
    h_t20 = dim_a["horizons"]["T+20"]
    assert h_t20["evaluated_count"] == 2
    assert h_t20["win_count"] == 1
    assert h_t20["win_rate_pct"] == 50.0

    # Lakehouse vs non-lakehouse stratification
    assert dim_a["lakehouse_subset"]["order_count"] == 2
    assert dim_a["lakehouse_subset"]["evaluated_count"] == 2
    assert dim_a["non_lakehouse_subset"]["order_count"] == 1
    assert dim_a["non_lakehouse_subset"]["evaluated_count"] == 1
    assert dim_a["non_lakehouse_subset"]["win_rate_pct"] == 100.0

    # Dim B boundary transparency
    dim_b = ev["dim_b_prediction_boundary"]
    assert dim_b["latest_lag_trade_days"] == 0
    assert dim_b["ten_dim_valid_count"] == 7

    # Dim C risk defense counts & drawdown saved
    dim_c = ev["dim_c_risk_defense"]
    assert dim_c["lock_period_warnings_count"] == 1
    assert dim_c["penalty_7d_blocks_count"] == 1
    assert dim_c["live_max_drawdown_pct"] == 0.0
    assert dim_c["shadow_hold_max_drawdown_pct"] < 0.0
    assert dim_c["drawdown_saved_pct"] > 0.0

    # Dim D money making beats shadow hold
    dim_d = ev["dim_d_money_making"]
    assert dim_d["same_denominator_verified"] is True
    assert dim_d["baseline_total_equity"] == pytest.approx(19000.0, abs=0.01)
    assert dim_d["net_excess_yuan"] > 0.0
    assert dim_d["net_excess_ret_pct"] > 0.0


def test_shadow_portfolio_same_denominator_math_with_floating_loss_cash_and_fees(tmp_path):
    import shadow_portfolio_tracker as spt

    lid = "synth_same_denom"
    # Start with DEEP floating loss (cost_price=2.0 vs current_nav=1.0 => -50% historical unrealized loss!)
    # Plus cash & in-transit cash
    init_holdings = {
        "910001": {"fund_name": "深套权益基", "shares": 10000.0, "current_nav": 1.00, "cost_price": 2.00, "cost_basis": 20000.0},
    }
    spt.freeze_shadow_baseline(
        lid,
        init_holdings,
        baseline_name="浮亏起点同分母测试",
        available_cash=2000.0,
        in_transit_cash=500.0,
        frozen_date="2026-07-01",
        data_dir=tmp_path,
    )

    # T0: live == shadow -> BOTH returns MUST be 0.00% (never -50% from cost_basis bug!)
    c0 = spt.compare_live_vs_shadow(
        lid,
        init_holdings,
        {"910001": 1.00},
        live_available_cash=2000.0,
        live_in_transit_cash=500.0,
        cumulative_fees=0.0,
        data_dir=tmp_path,
    )
    assert c0["same_denominator_verified"] is True
    assert c0["baseline_total_equity"] == pytest.approx(12500.0, abs=0.01)
    assert c0["live_total_equity"] == pytest.approx(12500.0, abs=0.01)
    assert c0["shadow_total_equity"] == pytest.approx(12500.0, abs=0.01)
    assert c0["live_return_pct"] == 0.0
    assert c0["shadow_return_pct"] == 0.0
    assert c0["excess_yuan"] == 0.0
    assert c0["excess_return_pct"] == 0.0

    # T1: 910001 drops to 0.90; live had switched half to 910002 (5000 shares @ 1.00 -> 1.08),
    # with live_avail=2100, live_in_transit=400, cumulative_fees=50.
    live_t1 = {
        "910001": {"fund_name": "深套权益基", "shares": 5000.0, "current_nav": 0.90, "cost_price": 2.00, "cost_basis": 10000.0},
        "910002": {"fund_name": "稳健债券基", "shares": 5000.0, "current_nav": 1.08, "cost_price": 1.00, "cost_basis": 5000.0},
    }
    pm_t1 = _make_synthetic_pm(live_t1, available_cash=2100.0, in_transit_cash=400.0)
    c1 = spt.compare_live_vs_shadow(
        lid,
        live_t1,
        {"910001": 0.90, "910002": 1.08},
        cumulative_fees=50.0,
        pm=pm_t1,
        data_dir=tmp_path,
    )
    # Shadow: 10000*0.90 + 2000 + 500 = 11500.0 (ret = -1000/12500 = -8.00%)
    # Live:   5000*0.90 + 5000*1.08 + 2100 + 400 - 50 = 4500 + 5400 + 2500 - 50 = 12350.0 (ret = -150/12500 = -1.20%)
    # Excess: +850.0 yuan, +6.80% == 850 / 12500 * 100
    assert c1["same_denominator_verified"] is True
    assert c1["baseline_total_equity"] == pytest.approx(12500.0, abs=0.01)
    assert c1["shadow_total_equity"] == pytest.approx(11500.0, abs=0.01)
    assert c1["live_total_equity"] == pytest.approx(12350.0, abs=0.01)
    assert c1["shadow_return_pct"] == pytest.approx(-8.00, abs=0.01)
    assert c1["live_return_pct"] == pytest.approx(-1.20, abs=0.01)
    assert c1["excess_yuan"] == pytest.approx(850.0, abs=0.01)
    assert c1["excess_rmb"] == pytest.approx(850.0, abs=0.01)
    assert c1["excess_return_pct"] == pytest.approx(6.80, abs=0.01)

    # Legacy baseline compatibility (missing initial_total_equity / initial_available_cash)
    legacy_lid = "synth_legacy_bl"
    legacy_path = tmp_path / "frozen_shadow_baselines" / f"{legacy_lid}_baseline.json"
    legacy_path.write_text(
        json.dumps({
            "ledger_id": legacy_lid,
            "frozen_date": "2026-01-10",
            "initial_total_market_value": 10000.0,
            "holdings_count": 1,
            "holdings": {
                "910001": {"fund_code": "910001", "frozen_shares": 10000.0, "frozen_nav": 1.0, "frozen_market_value": 10000.0},
            },
        }),
        encoding="utf-8",
    )
    c_leg = spt.compare_live_vs_shadow(
        legacy_lid,
        {"910001": {"shares": 10000.0, "current_nav": 1.10, "cost_price": 2.00}},
        {"910001": 1.10},
        data_dir=tmp_path,
    )
    assert c_leg["same_denominator_verified"] is True
    assert c_leg["baseline_total_equity"] == pytest.approx(10000.0, abs=0.01)
    assert c_leg["live_return_pct"] == pytest.approx(10.0, abs=0.01)
    assert c_leg["shadow_return_pct"] == pytest.approx(10.0, abs=0.01)
    assert c_leg["excess_yuan"] == 0.0


def test_placeholder_nav_screenshot_ledger_calibration_and_same_day_self_heal(tmp_path):
    """
    验证截图导入占位口径（current_nav=1.0, shares==market_value）在真实 T0 净值 2.25 下：
      1. T0 同日 `live_total_equity == shadow_hold_total_equity == baseline_total_equity`（0.00% 误差，杜绝 +125% 虚增幻觉）；
      2. T+1 净值上涨 +10%（2.25 -> 2.475）时，实盘与躺平双边均精确映射为 +10.00%（含现金按同分母 E0 计算）；
      3. 同日已存在未校准占位基线时，`record_ledger_advice_snapshot` 带真实 quotes 自动同日自愈刷新 T0 基线。
    """
    import private_advice_auditor as paa
    import shadow_portfolio_tracker as spt

    lid = "synth_placeholder_screenshot"
    # Pure synthetic placeholder holding: market_value=10000, shares=10000, current_nav=1.0
    pm_ph = _make_synthetic_pm(
        holdings={
            "920001": {
                "fund_name": "合成截图导入基",
                "shares": 10000.0,
                "current_nav": 1.0,
                "cost_price": 1.0,
                "market_value": 10000.0,
            },
        },
        available_cash=0.0,
        in_transit_cash=0.0,
    )

    # 1. Record T0 snapshot with real quote NAV=2.25
    r0 = paa.record_ledger_advice_snapshot(
        ledger_id=lid,
        pm=pm_ph,
        tier="C3",
        market_snapshot={"date": "2026-08-03", "lag_trade_days": 0, "ten_dim_valid_count": 7},
        rebalance_result={"items": []},
        quotes_map={"920001": {"official_nav": 2.25}},
        data_dir=tmp_path,
        trade_date="2026-08-03",
    )
    assert r0["recorded"] is True
    assert r0["record"]["total_equity"] == pytest.approx(10000.0, abs=0.01)
    bl = spt.get_shadow_baseline(lid, data_dir=tmp_path)
    assert bl is not None
    assert bl["holdings"]["920001"]["frozen_nav"] == pytest.approx(2.25, abs=1e-6)
    assert bl["holdings"]["920001"]["frozen_shares"] == pytest.approx(10000.0 / 2.25, abs=1e-4)
    assert bl["holdings"]["920001"]["frozen_market_value"] == pytest.approx(10000.0, abs=0.01)

    # T0 evaluation at real NAV=2.25: ZERO phantom gain!
    ev_t0 = paa.evaluate_private_four_dimensions(
        ledger_id=lid,
        pm=pm_ph,
        current_nav_map={"920001": 2.25},
        data_dir=tmp_path,
        tier="C3",
    )
    d0 = ev_t0["dim_d_money_making"]
    assert d0["same_denominator_verified"] is True
    assert d0["baseline_total_equity"] == pytest.approx(10000.0, abs=0.01)
    assert d0["live_total_equity"] == pytest.approx(10000.0, abs=0.01)
    assert d0["shadow_hold_total_equity"] == pytest.approx(10000.0, abs=0.01)
    assert d0["live_ret_pct"] == pytest.approx(0.0, abs=0.01)
    assert d0["shadow_hold_ret_pct"] == pytest.approx(0.0, abs=0.01)
    assert d0["net_excess_yuan"] == pytest.approx(0.0, abs=0.01)

    # 2. T+1 real NAV rises +10% (2.25 -> 2.475): BOTH live & shadow map to exact +10.00%
    ev_t1 = paa.evaluate_private_four_dimensions(
        ledger_id=lid,
        pm=pm_ph,
        current_nav_map={"920001": 2.475},
        data_dir=tmp_path,
        tier="C3",
    )
    d1 = ev_t1["dim_d_money_making"]
    assert d1["live_total_equity"] == pytest.approx(11000.0, abs=0.02)
    assert d1["shadow_hold_total_equity"] == pytest.approx(11000.0, abs=0.02)
    assert d1["live_ret_pct"] == pytest.approx(10.0, abs=0.01)
    assert d1["shadow_hold_ret_pct"] == pytest.approx(10.0, abs=0.01)
    assert d1["net_excess_yuan"] == pytest.approx(0.0, abs=0.02)

    # 3. Same-day self-heal: legacy uncalibrated placeholder baseline frozen earlier today gets auto-calibrated
    lid_heal = "synth_placeholder_self_heal"
    spt.freeze_shadow_baseline(
        lid_heal,
        pm_ph["holdings"],
        baseline_name="未校准占位旧基线",
        available_cash=0.0,
        frozen_date="2026-08-03",
        data_dir=tmp_path,
    )
    bl_before = spt.get_shadow_baseline(lid_heal, data_dir=tmp_path)
    assert bl_before["holdings"]["920001"]["frozen_nav"] == pytest.approx(1.0, abs=1e-6)

    paa.record_ledger_advice_snapshot(
        ledger_id=lid_heal,
        pm=pm_ph,
        tier="C3",
        market_snapshot={"date": "2026-08-03", "lag_trade_days": 0, "ten_dim_valid_count": 7},
        rebalance_result={"items": []},
        quotes_map={"920001": 2.25},
        data_dir=tmp_path,
        trade_date="2026-08-03",
    )
    bl_after = spt.get_shadow_baseline(lid_heal, data_dir=tmp_path)
    assert bl_after["holdings"]["920001"]["frozen_nav"] == pytest.approx(2.25, abs=1e-6)
    c_heal = spt.compare_live_vs_shadow(lid_heal, pm_ph["holdings"], {"920001": 2.25}, data_dir=tmp_path)
    assert c_heal["live_total_equity"] == pytest.approx(10000.0, abs=0.01)
    assert c_heal["shadow_total_equity"] == pytest.approx(10000.0, abs=0.01)
    assert c_heal["live_return_pct"] == pytest.approx(0.0, abs=0.01)
    assert c_heal["shadow_return_pct"] == pytest.approx(0.0, abs=0.01)


def test_run_daily_forward_tracker_private_audit_nav_snapshot_and_record_private_ledgers(tmp_path, monkeypatch):
    import forward_audit_logger as fal
    import private_advice_auditor as paa
    import run_daily_forward_tracker as rdft

    monkeypatch.setenv("AGY2_DATA_DIR", str(tmp_path))

    # Build minimal synthetic lakehouse + aligned matrix
    dates = pd.bdate_range("2026-01-02", periods=60)
    d_strs = [d.strftime("%Y-%m-%d") for d in dates]
    _build_synthetic_lakehouse(
        tmp_path,
        dates,
        {
            "006210": np.linspace(1.00, 1.03, len(dates)),
            "010736": np.linspace(1.00, 1.10, len(dates)),
        },
    )
    am_df = pd.DataFrame({
        "date": d_strs,
        "H00300": np.linspace(3800.0, 4000.0, len(dates)),
        "930609": np.linspace(100.0, 102.0, len(dates)),
    })
    am_df.to_parquet(tmp_path / "processed" / "aligned_matrix_total_return.parquet")

    # Seed 1 synthetic live ledger + 1 sandbox ledger inside tmp_path
    led_dir = tmp_path / "ledgers"
    led_dir.mkdir(parents=True, exist_ok=True)
    live_lid = "synth_live_001"
    sandbox_lid = "sandbox_ignore_001"
    for lid_i, mv_i in ((live_lid, 10300.0), (sandbox_lid, 5000.0)):
        (led_dir / f"{lid_i}.json").write_text(
            json.dumps({
                "version": "AGY2_PORTFOLIO_V2",
                "available_cash": 1000.0,
                "in_transit_cash": 0.0,
                "total_market_value": mv_i,
                "total_equity": mv_i + 1000.0,
                "holdings": [{
                    "fund_code": "006210",
                    "fund_name": "合成纯债A",
                    "share_class": "A",
                    "shares": round(mv_i / 1.03, 4),
                    "cost_price": 1.00,
                    "current_nav": 1.03,
                    "market_value": mv_i,
                    "first_buy_date": "2025-11-01",
                }],
            }),
            encoding="utf-8",
        )
    (tmp_path / "ledgers_index.json").write_text(
        json.dumps({
            "version": "1.0",
            "active_ledger_id": live_lid,
            "ledgers": [
                {"id": live_lid, "name": "合成实盘账本", "type": "live", "file": f"data/ledgers/{live_lid}.json", "db_file": f"data/ledgers/{live_lid}.db", "default_tier": "C3"},
                {"id": sandbox_lid, "name": "合成沙盒账本", "type": "sandbox", "file": f"data/ledgers/{sandbox_lid}.json", "db_file": f"data/ledgers/{sandbox_lid}.db", "default_tier": "C3"},
            ],
        }),
        encoding="utf-8",
    )

    # Stub network & public mode so test is 100% deterministic and offline
    monkeypatch.setattr(rdft, "_fetch_remote_manifest_safe", lambda timeout=6.0: {"latest_trade_date": d_strs[-1]})
    monkeypatch.setattr(rdft.rbs, "sync_public_bundle_with_fallback", lambda **kwargs: {"status": "ok", "source": "local_synth", "latest_date": d_strs[-1]})
    monkeypatch.setattr(rdft.rbs, "_resolve_latest_completed_trade_date", lambda: d_strs[-1])

    ledger_path = tmp_path / "processed" / "forward_oos_ledger.jsonl"
    scorecard_path = tmp_path / "processed" / "forward_scorecard.json"
    fake_pub_entry = {
        "trade_date": d_strs[-1],
        "benchmarks": {"hs300_point": 4000.0},
        "market_signal": {"market_state_code": "NEUTRAL", "ten_dim_score": 62.0, "equity_tilt_pct": 0.0},
    }
    ledger_path.write_text(json.dumps(fake_pub_entry) + "\n", encoding="utf-8")

    monkeypatch.setattr(
        rdft,
        "run_public_mode",
        lambda **kwargs: {
            "status": "appended",
            "trade_date": d_strs[-1],
            "records_count": 1,
            "chain_check": {"valid": True, "head_sha256": "abc123"},
            "scorecard": {
                "tiers": {
                    "C3": {"frozen_next_day_weights": {"006210": 0.5, "010736": 0.5}},
                },
            },
        },
    )

    summary = rdft.run_local_verify_mode(
        data_dir=tmp_path,
        ledger_path=ledger_path,
        scorecard_path=scorecard_path,
        include_private_audit=True,
        record_private_ledgers=True,
    )

    # 1. Private forward_decision_audit.jsonl MUST contain non-empty fund_nav_snapshot & escape PENDING_NAV!
    assert summary["private_audit_appended"] is True
    assert summary["private_nav_snapshot_count"] == 2
    logs = fal.load_decision_audit_log()
    assert len(logs) == 1
    assert set(logs[0]["fund_nav_snapshot"].keys()) == {"006210", "010736"}
    assert logs[0]["fund_nav_snapshot"]["006210"] == pytest.approx(1.03, abs=0.001)
    assert logs[0]["fund_nav_snapshot"]["010736"] == pytest.approx(1.10, abs=0.001)

    eval_res = fal.evaluate_forward_performance(
        current_nav_map={"006210": 1.05, "010736": 1.15},
        current_hs300=4040.0,
        as_of_date=d_strs[-1],
    )
    assert eval_res["eval_status"] == "EVALUATED"
    assert eval_res["evaluated_count"] == 1

    # 2. record_private_ledgers=True recorded live ledger and skipped sandbox ledger
    pl_audit = summary["private_ledgers_audit"]
    assert pl_audit["recorded_count"] == 1
    assert pl_audit["ledgers"][0]["ledger_id"] == live_lid
    assert paa.verify_private_audit_chain(live_lid, data_dir=tmp_path)["valid"] is True
    assert not paa.get_private_audit_path(sandbox_lid, data_dir=tmp_path).exists()
