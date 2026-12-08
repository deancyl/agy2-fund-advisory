# -*- coding: utf-8 -*-
"""
AGY2 v2.8.6 Regression Gate:
1. ERC / Black-Litterman exact box-simplex projection (sum==1 & min_w<=w<=max_w)
2. Ten-dim freshness uses trading days (no false stale after long CN holidays)
3. Three-way attribution uses real H11009 bond benchmark & trading calendar
4. Stress MC uses isolated rng & explicit is_fallback flag on short samples
5. evaluate_goal_achievement exposes eval_error instead of silent pass
6. remote_bundle_sync domestic mirror chain & mandatory sha256 rejection
7. Lakehouse status contract (latest_completed_trade_date / needs_sync) & L1-L4 refresh state machine
"""

import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "AGY2_FundAdvisory"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def test_box_simplex_projection_strict_bounds_and_sum():
    from portfolio_optimizer import WinRateOptimizer

    raw = np.array([0.85, 0.01, 0.01, 0.01, 0.12], dtype=np.float64)
    min_w, max_w = 0.05, 0.35
    proj = WinRateOptimizer._project_box_simplex(raw, min_w, max_w)
    assert proj.shape == raw.shape
    assert abs(float(np.sum(proj)) - 1.0) <= 1e-9
    assert float(np.min(proj)) >= min_w - 1e-9
    assert float(np.max(proj)) <= max_w + 1e-9

    # Extreme upper-bound saturation case
    raw2 = np.array([0.99, 0.99, 0.001, 0.001, 0.001], dtype=np.float64)
    proj2 = WinRateOptimizer._project_box_simplex(raw2, 0.04, 0.40)
    assert abs(float(np.sum(proj2)) - 1.0) <= 1e-9
    assert float(np.min(proj2)) >= 0.04 - 1e-9
    assert float(np.max(proj2)) <= 0.40 + 1e-9


def test_ten_dim_freshness_respects_trading_calendar(monkeypatch):
    import advisory_engine
    from trading_calendar import CalendarParser

    cal = CalendarParser()
    # Find a real holiday gap > 5 calendar days with only 1 trading day gap (e.g. Spring Festival / National Day)
    days = cal.get_trade_days("2025-01-01", "2026-12-31")
    holiday_pair = None
    for i in range(1, len(days)):
        d0 = datetime.strptime(days[i - 1], "%Y%m%d").date()
        d1 = datetime.strptime(days[i], "%Y%m%d").date()
        if (d1 - d0).days >= 7:
            holiday_pair = (d0.strftime("%Y-%m-%d"), d1)
            break
    assert holiday_pair is not None, "Expected at least one >=7 calendar-day holiday gap in 2025-2026"
    prev_td_str, reopen_date = holiday_pair

    class _FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(reopen_date.year, reopen_date.month, reopen_date.day, 10, 0, 0)

    monkeypatch.setattr("datetime.datetime", _FakeDatetime)

    res = advisory_engine.compute_ten_dimension_votes(
        snapshot={"date": prev_td_str, "cgb_10y_yield": 1.65, "erp_percentile": 72.0, "erp_val": 5.2},
        macro_multi={"cgb_10y_yield": 1.65, "us_10y_yield": 4.20},
    )
    votes = res.get("dimensions", [])
    assert len(votes) >= 1
    assert votes[0].get("data_status") == "ok", f"Holiday reopen day falsely marked stale: {votes[0]}"

    # Negative case: >3 trading days stale MUST trigger stale status
    stale_idx = max(0, days.index(reopen_date.strftime("%Y%m%d")) - 5)
    stale_td_str = datetime.strptime(days[stale_idx], "%Y%m%d").strftime("%Y-%m-%d")
    res_stale = advisory_engine.compute_ten_dimension_votes(
        snapshot={"date": stale_td_str, "cgb_10y_yield": 1.65, "erp_percentile": 72.0, "erp_val": 5.2},
        macro_multi={"cgb_10y_yield": 1.65, "us_10y_yield": 4.20},
    )
    assert res_stale["dimensions"][0].get("data_status") == "stale"


def test_three_way_attribution_uses_real_h11009_benchmark(tmp_path):
    from paper_trading_verifier import compute_three_way_return_attribution

    proc = tmp_path / "processed"
    proc.mkdir(parents=True, exist_ok=True)
    dates = pd.bdate_range("2026-01-02", periods=60)
    # Deliberately make H11009 return +10.0% over the window (distinct from hardcoded 3.2%/252)
    h11009_vals = np.linspace(100.0, 110.0, len(dates))
    am_df = pd.DataFrame({"date": dates.strftime("%Y-%m-%d"), "H11009": h11009_vals, "H00300": np.linspace(100.0, 105.0, len(dates))})
    am_df.to_parquet(proc / "aligned_matrix_total_return.parquet", index=False)

    holdings = {
        "002351": {
            "fund_name": "易方达裕祥回报债券A",
            "asset_class": "纯债固收",
            "shares": 1000.0,
            "current_nav": 1.12,
            "cost_price": 1.00,
            "holding_days": 90,
        }
    }
    res = compute_three_way_return_attribution(holdings, data_dir=tmp_path)
    assert res["has_holdings"] is True
    # Must reflect real H11009 gain (~10%), NOT hardcoded 3.2 * (90/252) ~= 1.14%
    assert res["market_beta_pct"] > 5.0, f"Expected real H11009 benchmark return, got {res['market_beta_pct']}"


def test_stress_mc_short_sample_marks_fallback_and_is_reproducible():
    from winrate_engine import simulate_monte_carlo_block_bootstrap_stress

    short_bt = pd.DataFrame({"strategy_nav": [1.0, 1.01, 1.005, 1.02, 1.015]})
    r1 = simulate_monte_carlo_block_bootstrap_stress(
        {"005561": 1.0}, total_capital=100000.0, n_simulations=200, random_seed=123, df_bt=short_bt
    )
    r2 = simulate_monte_carlo_block_bootstrap_stress(
        {"005561": 1.0}, total_capital=100000.0, n_simulations=200, random_seed=123, df_bt=short_bt
    )
    assert r1["is_fallback"] is True
    assert r1["sample_days"] < 20
    assert r1["cvar_99_pct"] == r2["cvar_99_pct"]
    assert r1["cvar_99_pct"] >= r1["var_95_pct"]


def test_evaluate_goal_achievement_surfaces_eval_error(monkeypatch):
    import goal_driven_selector

    def _boom(*args, **kwargs):
        raise RuntimeError("injected_backtest_failure")

    monkeypatch.setattr(goal_driven_selector.StrategyBridge, "build_custom_portfolio_backtest", staticmethod(_boom))
    res = goal_driven_selector.evaluate_goal_achievement(
        fund_weights={"005561": 0.5, "002351": 0.5},
        target_return_pct=8.0,
        horizon_months=12,
        tier="C3",
        market_snapshot={"date": "2026-12-08"},
    )
    assert res.get("eval_error") is not None
    assert "injected_backtest_failure" in str(res.get("eval_error"))


def test_remote_bundle_sync_mirrors_and_mandatory_sha256(tmp_path, monkeypatch):
    import remote_bundle_sync

    monkeypatch.delenv("AGY2_BUNDLE_URL", raising=False)
    monkeypatch.delenv("AGY2_MIRROR_BUNDLE_URL", raising=False)
    urls = remote_bundle_sync._candidate_base_urls()
    assert len(urls) >= 4
    assert "gh-proxy.com" in urls[0]
    assert urls[-1] == remote_bundle_sync.DEFAULT_GITHUB_RELEASE_BASE

    # Manifest missing sha256 MUST be rejected and fall back to local_fallback_fn
    called = []

    def _missing_sha_fetcher(url: str, timeout: float) -> bytes:
        called.append(url)
        if url.endswith("manifest.json"):
            return json.dumps({"latest_trade_date": "2099-01-01", "bundle_file": "b.tar.gz"}).encode("utf-8")
        return b"should_never_download_when_sha_missing"

    fb_hit = {"n": 0}

    def _local_fb():
        fb_hit["n"] += 1
        return {"status": "up_to_date", "latest_date": "2026-12-08"}

    res = remote_bundle_sync.sync_public_bundle_with_fallback(
        data_dir=tmp_path,
        timeout_sec=2.0,
        fetcher=_missing_sha_fetcher,
        local_fallback_fn=_local_fb,
    )
    assert fb_hit["n"] == 1
    assert res["sync_channel"] == "direct_eastmoney_fallback"
    assert all(u.endswith("manifest.json") for u in called), "Must reject missing sha256 BEFORE downloading bundle"


def test_lakehouse_status_contract_and_web_refresh_state_machine():
    import api_server

    st = api_server.api_v1_lakehouse_status()
    assert "latest_completed_trade_date" in st
    assert "needs_sync" in st
    assert isinstance(st["needs_sync"], bool)

    sm_path = ROOT / "web" / "src" / "utils" / "refreshStateMachine.ts"
    ctx_path = ROOT / "web" / "src" / "context" / "WorkbenchContext.tsx"
    assert sm_path.exists()
    sm_src = sm_path.read_text(encoding="utf-8")
    ctx_src = ctx_path.read_text(encoding="utf-8")
    for token in ("evaluateProactiveRefreshAction", "isCnTradingSession", "isPostCloseOfficialWindow", "'L4'"):
        assert token in sm_src
    for token in ("evaluateProactiveRefreshAction", "runLakehouseDailySync", "lakehouseOutdatedHint"):
        assert token in ctx_src
