# -*- coding: utf-8 -*-
"""
AGY2 v2.7.3 正确性修复、PIT 双轨验证与组合防守门禁测试
=====================================================
覆盖：
  1. PIT 候选池严格隔离“今日后验元数据字段”（极端篡改 today meta 不影响选池排序）；
  2. 纸面实盘季度调仓仅读取 <= prev_date 切片（T 日净值异动零前视泄露）；
  3. ffill(limit=5) 防止 QDII T+2 缺失日抹平收益，且新买入基金遵守在途 0 收益延迟；
  4. 分块自助法（Block Bootstrap）n < 20 返回 insufficient 且固定 seed 完全可复现；
  5. 估值校准仅采集 14:45–15:00 当日快照，官方涨跌幅缺失时严禁自充，修复门槛 n >= 10；
  6. 估值因子组 (③⑥⑨) 复合均值去重、有效票剔除缺失维度；
  7. 黑天鹅熔断主动降仓 -10% 与组合回撤硬/软降仓至最低权益上限；
  8. 生产端仓位 < 5pp 不调仓滞后保护（沙盒 tmp_path 隔离）。
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY2_DIR = ROOT_DIR / "AGY2_FundAdvisory"
for p in (str(AGY2_DIR), str(ROOT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import advisory_engine
import paper_trading_verifier as ptv
import pit_universe
import valuation_calibration


def _build_synthetic_lakehouse(tmp_path: Path, n_days: int = 240, inject_dt_spike: str | None = None, inject_qdii_nan: bool = False):
    dates = pd.bdate_range("2025-07-01", periods=n_days)
    rng = np.random.default_rng(12345)

    specs = [
        ("000001", "纯债甲", "pure_bond", "bond", 0.30, 0.00015, 0.0005),
        ("000002", "纯债乙", "pure_bond", "bond", 0.35, 0.00012, 0.0006),
        ("000003", "红利甲", "dividend_value", "equity", 0.50, 0.00040, 0.007),
        ("000004", "红利乙", "dividend_value", "equity", 0.55, 0.00030, 0.008),
        ("000005", "宽基300甲", "broad_index", "equity", 0.45, 0.00035, 0.009),
        ("000006", "宽基300乙", "broad_index", "equity", 0.50, 0.00025, 0.010),
        ("000007", "黄金甲", "commodity_gold", "gold", 0.50, 0.00030, 0.008),
        ("000008", "纳指QDII", "overseas_qdii", "qdii", 0.60, 0.00045, 0.011),
        ("000009", "成长甲", "active_balanced_equity", "equity", 1.20, 0.00030, 0.013),
    ]

    nav_data = {}
    meta_rows = []
    for code, name, b10, ac, fee, mu, sig in specs:
        r = rng.normal(mu, sig, size=n_days)
        nav_data[code] = np.cumprod(1.0 + r)
        meta_rows.append({
            "fund_code": code,
            "fund_name": name,
            "bucket_10": b10,
            "asset_class": ac,
            "est_total_operating_fee": fee,
        })

    nav_df = pd.DataFrame(nav_data, index=dates)
    if inject_dt_spike is not None:
        ts = pd.Timestamp(inject_dt_spike)
        if ts in nav_df.index:
            # Massive spike strictly ON rebalance date dt for non-held 000004 -> must NOT affect dt rebalance decision
            nav_df.loc[ts, "000004"] *= 2.85

    if inject_qdii_nan and n_days > 20:
        # Simulate QDII T+2 missing NAV then +5% jump upon publication
        t_idx = n_days - 5
        nav_df.iloc[t_idx, nav_df.columns.get_loc("000008")] = np.nan
        nav_df.iloc[t_idx + 1, nav_df.columns.get_loc("000008")] = np.nan
        prev_val = float(nav_df.iloc[t_idx - 1, nav_df.columns.get_loc("000008")])
        nav_df.iloc[t_idx + 2 :, nav_df.columns.get_loc("000008")] = prev_val * 1.05

    proc = tmp_path / "processed"
    proc.mkdir(parents=True, exist_ok=True)
    nav_df.to_parquet(proc / "market_elite_nav_matrix.parquet")
    pd.DataFrame(meta_rows).to_parquet(proc / "market_elite_meta.parquet")

    bench = pd.DataFrame({
        "date": dates,
        "H00300": np.cumprod(1.0 + rng.normal(0.0002, 0.009, size=n_days)),
        "BENCHMARK_50_50": np.cumprod(1.0 + rng.normal(0.00015, 0.0045, size=n_days)),
    })
    bench.to_parquet(proc / "aligned_matrix_total_return.parquet")
    return nav_df, pd.DataFrame(meta_rows)


def test_v273_pit_universe_ignores_today_posterior_meta():
    dates = pd.bdate_range("2024-01-01", periods=260)
    # 4 funds in the same bucket with strictly ordered historical curves
    nav_df = pd.DataFrame({
        "100001": np.linspace(1.0, 1.40, len(dates)),
        "100002": np.linspace(1.0, 1.25, len(dates)),
        "100003": np.linspace(1.0, 1.15, len(dates)),
        "100004": np.linspace(1.0, 1.02, len(dates)),
    }, index=dates)

    meta_clean = pd.DataFrame([
        {"fund_code": "100001", "fund_name": "甲", "bucket_10": "broad_index", "asset_class": "equity", "est_total_operating_fee": 0.2},
        {"fund_code": "100002", "fund_name": "乙", "bucket_10": "broad_index", "asset_class": "equity", "est_total_operating_fee": 0.3},
        {"fund_code": "100003", "fund_name": "丙", "bucket_10": "broad_index", "asset_class": "equity", "est_total_operating_fee": 0.4},
        {"fund_code": "100004", "fund_name": "丁", "bucket_10": "broad_index", "asset_class": "equity", "est_total_operating_fee": 0.5},
    ])
    meta_inverted_today = meta_clean.copy()
    # Invert posterior today-only fields to try to trick a leaky selector
    meta_inverted_today["return_1y"] = [-99.0, -50.0, 10.0, 999.0]
    meta_inverted_today["return_3y"] = [-99.0, -50.0, 10.0, 999.0]
    meta_inverted_today["five_star_cnt"] = [0, 0, 1, 5]
    meta_inverted_today["max_star"] = [1.0, 1.0, 3.0, 5.0]
    meta_inverted_today["mgr_career_days"] = [10, 20, 500, 3000]
    meta_inverted_today["real_scale_yi"] = [0.1, 0.2, 5.0, 200.0]
    meta_inverted_today["screen_score"] = [0.0, 0.1, 0.5, 99.9]

    asof = dates[200].strftime("%Y-%m-%d")
    res_clean = pit_universe.build_pit_universe(nav_df, meta_clean, asof=asof, min_history_days=180)
    res_inv = pit_universe.build_pit_universe(nav_df, meta_inverted_today, asof=asof, min_history_days=180)
    assert res_clean == res_inv
    assert res_clean[0] == "100001"


def test_v273_paper_trading_decision_uses_strictly_prev_date_and_no_t_lookahead(tmp_path):
    d1 = tmp_path / "run_base"
    d2 = tmp_path / "run_spike"
    nav_df, _ = _build_synthetic_lakehouse(d1, n_days=240)
    all_dt = [d.strftime("%Y-%m-%d") for d in nav_df.index]
    tail_60 = all_dt[-60:]
    # Last quarter boundary in the 60-day OOS window
    q_dates = [
        tail_60[i] for i in range(1, len(tail_60))
        if ((int(tail_60[i][5:7]) - 1) // 3) != ((int(tail_60[i - 1][5:7]) - 1) // 3)
    ]
    q_date = q_dates[-1]

    pt_base = ptv.update_public_paper_trading_ledger(data_dir=d1, oos_init_days=60)
    held_c3 = set(pt_base["tiers"]["C3"]["target_weights"].keys())
    unheld = next(c for c in ["000003", "000004", "000005", "000006"] if c not in held_c3)

    # Copy base lakehouse to d2 and inject a huge +200% spike on an UNHELD fund strictly ON q_date
    nav_spike, _ = _build_synthetic_lakehouse(d2, n_days=240)
    ts = pd.Timestamp(q_date)
    nav_spike.loc[ts:, unheld] *= 3.0
    nav_spike.to_parquet(d2 / "processed" / "market_elite_nav_matrix.parquet")

    pt_spike = ptv.update_public_paper_trading_ledger(data_dir=d2, oos_init_days=60)

    # Since q_date rebalance strictly uses <= prev_date, the spike ON q_date must be invisible
    logs_base = [x for x in pt_base["tiers"]["C3"]["rebalance_log"] if x["date"] <= q_date]
    logs_spike = [x for x in pt_spike["tiers"]["C3"]["rebalance_log"] if x["date"] <= q_date]
    assert logs_base == logs_spike
    assert unheld not in pt_spike["tiers"]["C3"]["target_weights"]


def test_v273_ffill_captures_delayed_qdii_nav_and_ci_reproducibility(tmp_path):
    d_qdii = tmp_path / "qdii_ffill"
    nav_df, _ = _build_synthetic_lakehouse(d_qdii, n_days=240, inject_qdii_nan=True)
    pt = ptv.update_public_paper_trading_ledger(data_dir=d_qdii, oos_init_days=60)
    assert pt["schema_version"] == "2.0"
    assert pt["tiers"]["C5"]["metrics"]["total_days"] == 60
    # Missing-then-+5% jump day must produce a clear positive return instead of being zeroed out
    hist = pt["tiers"]["C5"]["history"]
    pub_day_ret = hist[-3]["daily_ret_pct"]
    assert abs(pub_day_ret) > 0.1

    # Block bootstrap CI: <20 days returns insufficient; >=20 days deterministic with fixed seed
    insuff = ptv._block_bootstrap_ci([0.001] * 19)
    assert insuff["status"] == "insufficient"
    assert insuff["n_days"] == 19
    assert insuff["ann_excess_pct"] is None
    assert insuff["ci90_low_pct"] is None
    assert insuff["significant"] is None

    rng = np.random.default_rng(7)
    ex = rng.normal(0.0005, 0.008, 45).tolist()
    c1 = ptv._block_bootstrap_ci(ex, block=5, n_boot=2000, seed=20261130)
    c2 = ptv._block_bootstrap_ci(ex, block=5, n_boot=2000, seed=20261130)
    assert c1 == c2
    assert c1["status"] == "ok"
    assert c1["ci90_low_pct"] <= c1["ci90_high_pct"]
    assert c1["significant"] == (c1["ci90_low_pct"] > 0.0)


def test_v273_valuation_window_rejects_out_of_window_and_no_fake_official(tmp_path, monkeypatch):
    monkeypatch.setattr(valuation_calibration.runtime_paths, "get_data_dir", lambda: tmp_path)

    # Out-of-window (10:30) MUST NOT be recorded
    valuation_calibration.record_intraday_estimate(
        "110020", "2026-11-30", 1.80, now=datetime(2026, 11, 30, 10, 30, 0)
    )
    valuation_calibration.batch_ingest_quotes_for_calibration(
        {"161725": {"name": "白酒", "gszzl": 2.1, "gztime": "2026-11-30 10:30", "is_official_nav": False}},
        now=datetime(2026, 11, 30, 10, 30, 0),
    )
    raw = valuation_calibration._load_ledger_raw()
    assert raw.get("funds", {}).get("110020") is None
    assert raw.get("funds", {}).get("161725") is None

    # Official quote with official_chg_pct=None MUST NOT copy gszzl into official_chg_pct
    valuation_calibration.batch_ingest_quotes_for_calibration(
        {"110020": {"name": "300ETF", "gszzl": 1.25, "official_chg_pct": None, "jzrq": "2026-11-30", "is_official_nav": True}},
        now=datetime(2026, 11, 30, 20, 0, 0),
    )
    raw2 = valuation_calibration._load_ledger_raw()
    assert raw2.get("funds", {}).get("110020") is None

    # 8 window-valid days (< 10) must NOT enable self-repair yet
    for i, e in enumerate([1.2, -0.9, 2.0, -1.5, 0.8, 1.6, -1.1, 1.4]):
        dt = f"2026-11-{i + 10:02d}"
        valuation_calibration.record_intraday_estimate("000001", dt, e, now=datetime(2026, 11, i + 10, 14, 52, 0))
        valuation_calibration.reconcile_official_nav_close("000001", dt, round(0.80 * e, 4))
    diag8 = valuation_calibration.evaluate_fund_valuation_health("000001", current_est_chg_pct=1.0, is_official_nav=False)
    assert diag8["sample_days"] == 8
    assert diag8["self_repair_applied"] is False


def test_v273_ten_dim_valuation_composite_and_defense(tmp_path, monkeypatch):
    # 1. Valuation group (3, 6, 9) must average rather than sum (+10, +5, +5 -> +6.67, not +20)
    sectors = [
        {"name": f"赛道{i}", "sector_id": f"s{i}", "val_percentile": 20.0 + i, "crowding_score": 65.0}
        for i in range(14)
    ]
    snap_val = {
        "date": datetime.now().strftime("%Y-%m-%d"),
        "erp_percentile": 85.0,
        "erp_val": 6.5,
        "ruler_multiplier": 1.65,
        "cgb_10y_yield": 2.05,  # NEUTRAL (0%)
        "dr007": 1.85,
        "dr007_spread_bp": 10.0,  # BULL (+3%)
    }
    res_val = advisory_engine.compute_ten_dimension_votes(snapshot=snap_val, radar_top3=sectors[:3], all_sectors=sectors)
    vc = res_val["valuation_composite"]
    assert vc["member_ids"] == [3, 6, 9]
    assert vc["delta_pct"] == pytest.approx((10.0 + 5.0 + 5.0) / 3.0, abs=0.05)
    # Dim 3 (+10), Dim 6 (+5), Dim 9 (+5) -> composite +6.67 + Dim 2 (+3) = +9.67 -> target C3 = 60 + 10 = 70 (not 83)
    assert res_val["target_equity_pct"] == 70
    assert res_val["effective_vote_count"] < 8  # missing dims excluded cleanly

    # 2. Circuit breaker active de-risking (-10% below base equity)
    snap_cb = {
        "date": datetime.now().strftime("%Y-%m-%d"),
        "ivix_index": 35.0,
        "erp_percentile": 90.0,
        "erp_val": 6.8,
        "cgb_10y_yield": 1.70,
    }
    res_cb = advisory_engine.compute_ten_dimension_votes(snapshot=snap_cb, tier="C3", all_sectors=sectors)
    assert res_cb["circuit_breaker_triggered"] is True
    assert res_cb["target_equity_pct"] <= 50  # 60 - 10 = 50 (with -8 from dim 10 -> 42)
    assert "熔断主动降仓 -10%" in res_cb["causal_formula"]

    # 3. Portfolio drawdown hard & soft de-risking
    res_hard = advisory_engine.compute_ten_dimension_votes(
        snapshot={"date": datetime.now().strftime("%Y-%m-%d"), "erp_percentile": 85.0},
        tier="C3",
        portfolio_pnl_pct=-15.5,
        all_sectors=sectors,
    )
    assert res_hard["drawdown_derisk"] == "hard"
    assert res_hard["target_equity_pct"] == 40  # C3 min_eq

    res_soft = advisory_engine.compute_ten_dimension_votes(
        snapshot={"date": datetime.now().strftime("%Y-%m-%d"), "erp_percentile": 85.0},
        tier="C3",
        portfolio_pnl_pct=-10.0,
        all_sectors=sectors,
    )
    assert res_soft["drawdown_derisk"] == "soft"
    assert res_soft["target_equity_pct"] <= 50

    # 4. Position non-rebalance hysteresis (< 5pp held via state file)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(advisory_engine, "_EQUITY_TARGET_STATE_PATH", tmp_path / "eq_state.json")

    r1 = advisory_engine.compute_ten_dimension_votes(
        snapshot={"date": datetime.now().strftime("%Y-%m-%d"), "cgb_10y_yield": 2.05},
        tier="C3",
        ledger_id="test_hyst",
        all_sectors=[],
    )
    assert r1["hysteresis_held"] is False
    # Shift by +3pp (< 5pp): must hold previous target
    r2 = advisory_engine.compute_ten_dimension_votes(
        snapshot={"date": datetime.now().strftime("%Y-%m-%d"), "cgb_10y_yield": 1.70},
        tier="C3",
        ledger_id="test_hyst",
        all_sectors=[],
    )
    assert r2["hysteresis_held"] is True
    assert r2["target_equity_pct"] == r1["target_equity_pct"]
