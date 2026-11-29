# -*- coding: utf-8 -*-
"""v2.5.0 Three-Track Verification Tests:
1. Quant Money-Making & Protect-Gains 5 Loophole Fixes:
   - broad_index classification restored (CSI 300 Enhanced no longer hijacked into quant_mid_small)
   - HK bank/dividend merged into dividend_bank risk cluster (prevents 49% bank+dividend crowding)
   - Multi-regime Walk-Forward OOS (>=4 splits spanning 2022 bear stress + 2024-26 recovery)
   - OOS short-window fallback eliminates bogus 0.0% winrate when holding_days >= len(val_nav)
   - Non-lakehouse HWM persistence + asset-class adaptive take-profit thresholds + XIRR missing opening principal guard & seed
2. Android-First Mobile Shell & Humanistic Care static/contract invariants.
"""

from __future__ import annotations

import datetime
import sys
from pathlib import Path

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY2_DIR = ROOT_DIR / "AGY2_FundAdvisory"
if str(AGY2_DIR) not in sys.path:
    sys.path.insert(0, str(AGY2_DIR))


def test_broad_index_classification_and_bank_dividend_anti_cluster():
    from market_lakehouse import classify_fund_bucket_10, load_elite_lakehouse
    from goal_driven_selector import classify_style_cluster

    # 1. CSI 300 / A500 / SSE 50 enhanced funds MUST classify as broad_index, NOT quant_mid_small
    assert classify_fund_bucket_10("股票型", "易方达沪深300指数增强A", "010736", "开放申购") == "broad_index"
    assert classify_fund_bucket_10("股票型", "南方中证A500ETF联接A", "022434", "开放申购") == "broad_index"
    assert classify_fund_bucket_10("股票型", "建信中证500指数增强A", "000478", "开放申购") == "quant_mid_small"

    # 2. Local cleaned lakehouse now has >= 15 broad_index funds (previously only 2!)
    _, meta_df, _ = load_elite_lakehouse()
    broad_cnt = int((meta_df["bucket_10"] == "broad_index").sum())
    assert broad_cnt >= 15, f"Expected >= 15 broad_index funds, got {broad_cnt}"

    # 3. HK Bank / Dividend shares dividend_bank risk cluster with A-share bank & dividend_low_vol
    hk_bank_cl = classify_style_cluster("501025", {"bucket_10": "hk_offshore", "fund_name": "鹏华中证香港银行投资指数(LOF)A"})
    hk_tech_cl = classify_style_cluster("013402", {"bucket_10": "hk_offshore", "fund_name": "华夏恒生科技ETF联接A"})
    assert hk_bank_cl == "dividend_bank"
    assert hk_tech_cl == "hk_offshore"


def test_multi_regime_walk_forward_covers_2022_bear_and_oos_short_window_no_false_zero():
    from market_lakehouse import load_elite_lakehouse
    from goal_driven_selector import _evaluate_true_walk_forward_oos, solve_goal_driven_portfolio
    from strategy_bridge import StrategyBridge

    nav_df, meta_df, _ = load_elite_lakehouse()
    wf = _evaluate_true_walk_forward_oos(
        nav_df=nav_df,
        meta_df=meta_df,
        tier="C3",
        model_id="all_weather",
        n_funds=6,
        holding_days=252,
        req_cagr_dec=0.10,
        universe_mode="index_only",
        strict_70_30_pct=70.0,
    )
    splits = wf.get("splits") or []
    assert len(splits) >= 4, f"Walk-Forward should span >= 4 multi-regime splits, got {len(splits)}"
    assert wf.get("wf_bear_split_count", 0) >= 1, f"Walk-Forward must include >= 1 bear-stress split: {splits}"
    assert any(str(s.get("test_start", "")).startswith(("2021", "2022", "2023")) for s in splits)

    # C4 index_only 24m (holding_days=500) must NOT return bogus 0.0% OOS due to 5-day tail window
    snap = StrategyBridge.get_latest_market_snapshot(force_reload=False)
    res_c4 = solve_goal_driven_portfolio(
        risk_level="C4",
        model_id="all_weather",
        target_return_pct=16.0,
        horizon_months=24,
        universe_mode="index_only",
        fund_count=6,
        market_snapshot=snap,
    )
    oos_pct = float((res_c4.get("solver_audit") or {}).get("oos_conditional_win_rate_pct", 0.0))
    assert oos_pct > 0.0, f"C4 index_only 24m OOS returned bogus 0.0%!"


def test_non_lakehouse_hwm_persistence_and_adaptive_take_profit_profiles(tmp_path, monkeypatch):
    import runtime_paths
    import phase2_workflow_engine as p2

    monkeypatch.setattr(runtime_paths, "get_data_dir", lambda: tmp_path)

    # Non-lakehouse holding (code 999888 NOT in nav_matrix!)
    # Day 1: fund rallies from 1.00 -> 1.32 (+32%, high-beta tech fund)
    empty_nav = pd.DataFrame()
    h_day1 = {
        "999888": {
            "fund_name": "测试人工智能芯片ETF联接A",
            "shares": 1000.0,
            "cost_price": 1.00,
            "current_nav": 1.32,
            "holding_days": 60,
        },
        "999777": {
            "fund_name": "测试固收+二级债基A",
            "shares": 1000.0,
            "cost_price": 1.00,
            "current_nav": 1.12,
            "holding_days": 60,
        },
    }
    r1 = p2.evaluate_holding_take_profit_radar(h_day1, nav_matrix=empty_nav, ledger_id="test_hwm")
    # Adaptive profiles: Tech (+22%/-7.5%) vs Fixed-Income+ (+10%/-3.0%)
    assert r1["999888"]["target_profit_pct"] == 22.0 and r1["999888"]["trailing_dd_pct"] == 7.5
    assert r1["999777"]["target_profit_pct"] == 10.0 and r1["999777"]["trailing_dd_pct"] == 3.0
    assert r1["999888"]["status"] == "TARGET_REACHED"
    assert r1["999777"]["status"] == "TARGET_REACHED"

    # Day 2: Tech pulls back -4.5% (1.32 -> 1.26) -> should STILL HOLD (not shaken out prematurely!)
    # Fixed-Income+ pulls back -3.6% (1.12 -> 1.08) -> triggers LOCK_PARTIAL via HWM cache!
    h_day2 = {
        "999888": {
            "fund_name": "测试人工智能芯片ETF联接A",
            "shares": 1000.0,
            "cost_price": 1.00,
            "current_nav": 1.26,
            "holding_days": 65,
        },
        "999777": {
            "fund_name": "测试固收+二级债基A",
            "shares": 1000.0,
            "cost_price": 1.00,
            "current_nav": 1.08,
            "holding_days": 65,
        },
    }
    r2 = p2.evaluate_holding_take_profit_radar(h_day2, nav_matrix=empty_nav, ledger_id="test_hwm")
    assert r2["999888"]["peak_source"] == "hwm_cache" and r2["999888"]["peak_nav"] == 1.32
    assert r2["999888"]["status"] == "TARGET_REACHED"  # -4.55% < -7.5% tolerance -> let winner run!
    assert r2["999777"]["peak_source"] == "hwm_cache" and r2["999777"]["peak_nav"] == 1.12
    assert r2["999777"]["status"] == "LOCK_PARTIAL"  # -3.57% >= -3.0% -> lock gains!


def test_xirr_missing_opening_principal_guard_and_one_click_seed(tmp_path, monkeypatch):
    import runtime_paths
    import phase2_workflow_engine as p2

    monkeypatch.setattr(runtime_paths, "get_data_dir", lambda: tmp_path)
    holdings = {
        "110020": {
            "fund_name": "易方达沪深300ETF联接A",
            "shares": 50000.0,
            "cost_price": 1.00,
            "current_nav": 1.10,
            "holding_days": 180,
            "first_buy_date": "2026-05-01",
        }
    }
    # User logs only a small incremental ¥1,000 BUY on a ¥55,000 portfolio -> MUST trigger opening_balance_warning!
    p2.append_ledger_cashflow("test_open", "2026-10-01", "BUY", 1000.0, "110020")
    s1 = p2.summarize_ledger_xirr("test_open", holdings=holdings, total_equity=55000.0, available_cash=0.0, as_of_date=datetime.date(2026, 11, 29))
    assert s1["missing_opening_principal"] is True
    assert s1["opening_principal_gap"] == 49000.0
    assert "一键补录期初本金" in s1["opening_balance_warning"]

    # One-click seed opening principal -> resolves warning and brings XIRR into realistic range!
    seeded = p2.seed_opening_cashflow_from_holdings("test_open", holdings=holdings, available_cash=0.0, as_of_date=datetime.date(2026, 11, 29))
    assert seeded is not None and seeded["amount"] == 49000.0
    s2 = p2.summarize_ledger_xirr("test_open", holdings=holdings, total_equity=55000.0, available_cash=0.0, as_of_date=datetime.date(2026, 11, 29))
    assert s2["missing_opening_principal"] is False
    assert s2["total_invested"] == 50000.0
    assert 5.0 <= float(s2["xirr_pct"]) <= 35.0


def test_mobile_shell_and_humanistic_care_artifacts_present():
    care_ts = (ROOT_DIR / "web/src/utils/humanisticCare.ts").read_text(encoding="utf-8")
    assert "基金有风险，投资需谨慎" in care_ts
    assert "投资不是你唯一需要关注的，家庭也同样重要" in care_ts
    assert "无论你遇到什么样的绝境，想一想家庭" in care_ts
    # Tone stratification: heavy "绝境" copy must ONLY live in drawdown_empathy, not loading
    loading_section = care_ts.split("loading:")[1].split("idle_hold:")[0]
    assert "绝境" not in loading_section

    splash_html = (ROOT_DIR / "desktop/splash/index.html").read_text(encoding="utf-8")
    assert "基金有风险，投资需谨慎" in splash_html
    assert "家庭也同样重要" in splash_html
    assert "绝境" not in splash_html

    mobile_nav = (ROOT_DIR / "web/src/components/MobileBottomNav.tsx").read_text(encoding="utf-8")
    assert "mobile-bottom-nav" in mobile_nav
    assert "safe-bottom-bar" in mobile_nav

    echart_box = (ROOT_DIR / "web/src/components/EChartBox.tsx").read_text(encoding="utf-8")
    assert "confine: true" in echart_box

    ctx_ts = (ROOT_DIR / "web/src/context/WorkbenchContext.tsx").read_text(encoding="utf-8")
    assert "agy2_mobile_default_tab" in ctx_ts
    assert "mobileDefaultTab" in ctx_ts
