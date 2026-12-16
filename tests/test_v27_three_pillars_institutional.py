# -*- coding: utf-8 -*-
"""
AGY2 v2.7.0 机构级三大支柱端到端回归测试门禁
================================================
1. Direction 1 — 盘中估值误差回检、四类客观归因与动态自修复（严禁覆盖盘后官方净值）
2. Direction 2 — 宏观信用/外储/基本面质量分与前十大重仓股 Jaccard 去重叠拦截 + 组合结构化排雷
3. Direction 3 — 公开云端纸面实盘验真（C1~C5 零未来函数、扣费、只增不改）+ 实盘收益三归因恒等式
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY2_DIR = ROOT_DIR / "AGY2_FundAdvisory"
for p in (str(AGY2_DIR), str(ROOT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import valuation_calibration
import structured_macro_fundamental as smf
import paper_trading_verifier as ptv
from goal_driven_selector import _shortlist_goal_driven_candidates


# =========================================================================
# Direction 1 Tests: 60-Day Error Ledger, Attribution & Self-Repair
# =========================================================================

def test_d1_valuation_position_drift_ols_and_self_repair(tmp_path, monkeypatch):
    from datetime import datetime
    monkeypatch.setattr(valuation_calibration.runtime_paths, "get_data_dir", lambda: tmp_path)

    # Simulate 10 paired days captured in the 14:45-15:00 window where official = 0.80 * est
    ests = [1.20, -0.90, 2.00, -1.50, 0.80, 1.60, -1.10, 0.50, -2.00, 1.40]
    for i, e in enumerate(ests):
        dt = f"2026-10-{i + 10:02d}"
        cap_now = datetime(2026, 10, i + 10, 14, 52, 0)
        valuation_calibration.record_intraday_estimate("110020", dt, e, source="eastmoney", fund_name="易方达沪深300ETF联接A", now=cap_now)
        paired = valuation_calibration.reconcile_official_nav_close("110020", dt, round(0.80 * e, 4), fund_name="易方达沪深300ETF联接A")
        assert paired is not None
        assert abs(paired["err_pct"] - (0.80 * e - e)) < 1e-3

    diag = valuation_calibration.evaluate_fund_valuation_health(
        "110020",
        fund_name="易方达沪深300ETF联接A",
        current_est_chg_pct=2.00,
        is_official_nav=False,
    )
    assert diag["sample_days"] == 10
    assert diag["attribution_code"] == "POSITION_DRIFT"
    assert abs(diag["scale_factor"] - 0.80) < 0.03
    assert diag["self_repair_applied"] is True
    assert abs(diag["calibrated_chg_pct"] - 1.60) < 0.08

    # Constitutional Rule #2: Official post-close NAV MUST NEVER be overwritten by self-repair
    diag_off = valuation_calibration.evaluate_fund_valuation_health(
        "110020",
        fund_name="易方达沪深300ETF联接A",
        current_est_chg_pct=2.00,
        is_official_nav=True,
    )
    assert diag_off["self_repair_applied"] is False
    assert diag_off["calibrated_chg_pct"] == 2.00


def test_d1_valuation_style_drift_detection(tmp_path, monkeypatch):
    from datetime import datetime
    monkeypatch.setattr(valuation_calibration.runtime_paths, "get_data_dir", lambda: tmp_path)

    # Low correlation / divergent active manager style drift (captured in 14:45-15:00 window)
    pairs = [
        (1.5, -0.8), (-1.2, 0.9), (0.9, -1.1), (-0.7, 1.3),
        (1.8, -0.4), (-1.4, 0.6), (0.6, -1.2), (-0.9, 0.8),
    ]
    for i, (e, o) in enumerate(pairs):
        dt = f"2026-10-{i + 1:02d}"
        cap_now = datetime(2026, 10, i + 1, 14, 52, 0)
        valuation_calibration.record_intraday_estimate("005827", dt, e, fund_name="易方达蓝筹精选混合", now=cap_now)
        valuation_calibration.reconcile_official_nav_close("005827", dt, o, fund_name="易方达蓝筹精选混合")

    diag = valuation_calibration.evaluate_fund_valuation_health("005827", fund_name="易方达蓝筹精选混合")
    assert diag["attribution_code"] == "STYLE_DRIFT"
    assert diag["stars"] == 2
    assert diag["self_repair_applied"] is False


# =========================================================================
# Direction 2 Tests: Macro Credit/FX, Fundamental Quality & Top-10 Jaccard
# =========================================================================

def test_d2_macro_credit_fx_snapshot_and_structured_events():
    mc = smf.load_macro_credit_fx_snapshot(allow_network=False)
    assert 0.0 <= float(mc["macro_credit_score"]) <= 100.0
    assert len(mc["dimensions"]) >= 4
    # ERP must be dynamically computed from local parquets (not fallback)
    erp_dim = next(d for d in mc["dimensions"] if d["key"] == "erp")
    assert erp_dim["is_fallback"] is False

    # Structured event risk sentry catches mini-fund (<0.5亿), daily quota shock, fresh manager, and top-10 overlap
    fake_fmap = {
        "900001": {
            "scale_yi": 0.35,
            "est_total_operating_fee": 1.85,
            "daily_limit_amount": 500.0,
            "purchase_status": "开放申购",
            "asset_class": "equity",
            "manager_tenure_days": 45,
            "quality_score": 32.0,
            "top10_stocks": ["600519", "000858", "300750", "601318", "000333", "600036"],
        },
        "900002": {
            "scale_yi": 25.0,
            "est_total_operating_fee": 0.60,
            "daily_limit_amount": 1e10,
            "purchase_status": "开放申购",
            "asset_class": "equity",
            "manager_tenure_days": 1500,
            "quality_score": 88.0,
            "top10_stocks": ["600519", "000858", "300750", "601318", "000333", "600276"],
        },
    }
    holdings = {
        "900001": SimpleNamespace(fund_name="测试迷你限购混合A", shares=5000.0, current_nav=1.0),
        "900002": SimpleNamespace(fund_name="测试高重叠精选混合A", shares=5000.0, current_nav=1.0),
    }
    ev = smf.evaluate_portfolio_structured_events(holdings, fundamental_map=fake_fmap)
    event_types = {a["event_type"] for a in ev["alerts"]}
    assert "MINI_FUND_LIQUIDATION_RISK" in event_types
    assert "DAILY_QUOTA_SHOCK" in event_types
    assert "MANAGER_CHANGE_FRESH" in event_types
    assert "TOP10_STOCK_CROWDING" in event_types
    assert len(ev["overlap_pairs"]) == 1
    assert ev["overlap_pairs"][0]["jaccard_overlap"] >= 0.50


def test_d2_shortlist_blocks_top10_jaccard_overlap_active_funds():
    rng = np.random.default_rng(42)
    dates = pd.date_range("2025-01-01", periods=200, freq="B")
    # Three uncorrelated synthetic nav series so return correlation won't trigger first
    nav_df = pd.DataFrame({
        "100001": np.cumprod(1.0 + rng.normal(0.0008, 0.01, len(dates))),
        "100002": np.cumprod(1.0 + rng.normal(0.0007, 0.01, len(dates))),
        "100003": np.cumprod(1.0 + rng.normal(0.0006, 0.01, len(dates))),
    }, index=dates)
    scanned_df = pd.DataFrame([
        {"fund_code": "100001", "bucket_10": "active_balanced_equity", "sharpe": 1.6, "calmar": 2.0, "max_dd": -0.10, "conditional_win_rate": 0.85, "no_loss_rate": 0.90, "max_star": 5.0, "five_star_cnt": 3, "est_total_operating_fee": 0.8, "annual_return": 0.14},
        {"fund_code": "100002", "bucket_10": "active_balanced_equity", "sharpe": 1.5, "calmar": 1.9, "max_dd": -0.11, "conditional_win_rate": 0.82, "no_loss_rate": 0.88, "max_star": 5.0, "five_star_cnt": 2, "est_total_operating_fee": 0.8, "annual_return": 0.13},
        {"fund_code": "100003", "bucket_10": "active_balanced_equity", "sharpe": 1.4, "calmar": 1.8, "max_dd": -0.11, "conditional_win_rate": 0.80, "no_loss_rate": 0.86, "max_star": 4.0, "five_star_cnt": 1, "est_total_operating_fee": 0.8, "annual_return": 0.12},
    ])
    # 100001 and 100002 share 7/8 top-10 stocks (Jaccard >= 0.70); 100003 is completely disjoint
    fmap = {
        "100001": {"quality_score": 85.0, "risk_flags": [], "top10_stocks": ["600519", "000858", "300750", "601318", "000333", "600036"]},
        "100002": {"quality_score": 84.0, "risk_flags": [], "top10_stocks": ["600519", "000858", "300750", "601318", "000333", "600276"]},
        "100003": {"quality_score": 82.0, "risk_flags": [], "top10_stocks": ["601899", "600900", "601088", "600028", "601988", "601288"]},
    }
    picked, _ = _shortlist_goal_driven_candidates(
        scanned_df=scanned_df,
        nav_df=nav_df,
        tier="C3",
        model_id="all_weather",
        req_cagr_pct=10.0,
        n_funds=2,
        universe_mode="full_market",
        fundamental_map=fmap,
    )
    # In primary bucket selection, 100001 and 100003 are picked BEFORE fallback fills 100002
    assert picked[0] == "100001"
    assert picked[1] == "100003"


# =========================================================================
# Direction 3 Tests: Immutable Paper-Trading Verifier & 3-Way Attribution
# =========================================================================

def test_d3_public_paper_trading_immutability_and_fee_accounting(tmp_path):
    # Strictly sandboxed copy of read-only lakehouse fixtures in tmp_path — never mutate production data/
    import shutil

    real_processed = ROOT_DIR / "data" / "processed"
    sandbox_processed = tmp_path / "processed"
    sandbox_processed.mkdir(parents=True, exist_ok=True)
    for fname in (
        "market_elite_nav_matrix.parquet",
        "market_elite_meta.parquet",
        "aligned_matrix_total_return.parquet",
    ):
        src = real_processed / fname
        if src.is_file():
            shutil.copy2(src, sandbox_processed / fname)

    pt1 = ptv.update_public_paper_trading_ledger(data_dir=tmp_path, oos_init_days=40)
    assert set(pt1["tiers"].keys()) == {"C1", "C2", "C3", "C4", "C5"}
    for t_key, t_obj in pt1["tiers"].items():
        m = t_obj["metrics"]
        assert m["total_days"] >= 35
        assert m["max_drawdown_pct"] <= 0.0
        assert sum(t_obj["current_weights"].values()) == pytest.approx(1.0, abs=0.01)
    # Risk monotonicity: C1 max drawdown must be gentler than C5 max drawdown
    assert abs(pt1["tiers"]["C1"]["metrics"]["max_drawdown_pct"]) < abs(pt1["tiers"]["C5"]["metrics"]["max_drawdown_pct"])

    # Re-running on same data must be strictly idempotent (zero duplicate dates, zero mutation of prior NAVs)
    c3_len_before = len(pt1["tiers"]["C3"]["history"])
    c3_last_before = pt1["tiers"]["C3"]["history"][-1]["nav"]
    pt2 = ptv.update_public_paper_trading_ledger(data_dir=tmp_path)
    assert len(pt2["tiers"]["C3"]["history"]) == c3_len_before
    assert pt2["tiers"]["C3"]["history"][-1]["nav"] == c3_last_before


def test_d3_three_way_return_attribution_exact_identity():
    holdings = {
        "110020": SimpleNamespace(fund_name="易方达沪深300ETF联接A", shares=5000.0, cost_price=1.20, current_nav=1.35, holding_days=120, asset_class="equity"),
        "000086": SimpleNamespace(fund_name="广发纯债债券A", shares=8000.0, cost_price=1.10, current_nav=1.14, holding_days=180, asset_class="bond"),
        "000216": SimpleNamespace(fund_name="华安黄金易ETF联接A", shares=1500.0, cost_price=2.40, current_nav=2.75, holding_days=90, asset_class="gold"),
    }
    res = ptv.compute_three_way_return_attribution(holdings, data_dir=ROOT_DIR / "data")
    assert res["has_holdings"] is True
    lhs = res["market_beta_pct"] + res["selection_alpha_pct"] + res["timing_discipline_pct"]
    assert abs(lhs - res["total_return_pct"]) <= 0.02, f"Identity broken: {lhs} != {res['total_return_pct']}"
    assert abs(res["identity_residual_pct"]) <= 0.02


def test_v27_api_endpoints_integration():
    from fastapi.testclient import TestClient
    import api_server

    client = TestClient(api_server.app)

    r_cal = client.get("/api/v1/valuation/calibration")
    assert r_cal.status_code == 200
    assert "total_funds" in r_cal.json()

    r_mf = client.get("/api/v1/diagnose/macro_fundamental")
    assert r_mf.status_code == 200
    j_mf = r_mf.json()
    assert "macro_credit" in j_mf and "portfolio_events" in j_mf
    assert 0.0 <= float(j_mf["macro_credit"]["macro_credit_score"]) <= 100.0

    r_pt = client.get("/api/v1/audit/paper_trading")
    assert r_pt.status_code == 200
    j_pt = r_pt.json()
    assert len(j_pt.get("tiers") or []) == 5

    r_trk = client.get("/api/v1/audit/trackers")
    assert r_trk.status_code == 200
    j_trk = r_trk.json()
    assert "three_way_attribution" in j_trk
    assert "public_paper_trading" in j_trk
