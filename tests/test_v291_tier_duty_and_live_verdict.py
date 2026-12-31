# -*- coding: utf-8 -*-
"""
AGY2 v2.9.1 Regression & Tier Duty Fulfillment Gate
===================================================
1. Style cluster & true-growth precision (cyclical_resource separated, CSI 1000 -> cn_mid_small,
   HK-bank dividend cap in C4/C5, quota_relaxed QDII <= 10% cap).
2. Constitutional eq_max overflow absorption into fixed-income cushion & ERP valuation bonus direction.
3. Real lakehouse C1~C5 duty ladder invariants (C1/C2 drawdown redlines, C5 offensive allocation,
   and live_forward_only trailing 5-year causal window).
4. 20-trading-day cooldown anti-bypass (model recommendation change alone cannot bypass 20d cooldown after day 7)
   & SHA256-verified generate_live_verdict_report.py counterfactual / version-segment checks.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY_DIR = ROOT_DIR / "AGY2_FundAdvisory"
SCRIPTS_DIR = ROOT_DIR / "scripts"
for _p in (str(ROOT_DIR), str(AGY_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def test_style_cluster_hk_bank_cap_and_quota_relaxed_qdii_cap():
    from goal_driven_selector import _enforce_exact_fund_bounds, classify_style_cluster

    assert classify_style_cluster("050024", {"bucket_10": "sector_theme_index", "fund_name": "博时上证自然资源ETF联接A"}) == "cyclical_resource"
    assert classify_style_cluster("160638", {"bucket_10": "sector_theme_index", "fund_name": "鹏华中证一带一路主题指数(LOF)A"}) == "cyclical_resource"
    assert classify_style_cluster("006165", {"bucket_10": "broad_index", "fund_name": "建信中证1000指数增强A"}) == "cn_mid_small"
    assert classify_style_cluster("010736", {"bucket_10": "broad_index", "fund_name": "易方达沪深300指数增强A"}) == "cn_broad"
    assert classify_style_cluster("006809", {"bucket_10": "hk_offshore", "asset_class": "hk_equity", "fund_name": "泰康香港银行指数A"}) == "dividend_bank"

    codes = ["010736", "012907", "017547", "006809", "000614", "009033"]
    meta_map = {
        "010736": {"asset_class": "equity", "bucket_10": "broad_index", "fund_name": "易方达沪深300指数增强A"},
        "012907": {"asset_class": "equity", "bucket_10": "quant_mid_small", "fund_name": "鹏扬中证科创创业50ETF联接A"},
        "017547": {"asset_class": "equity", "bucket_10": "quant_mid_small", "fund_name": "天弘国证2000指数增强A"},
        "006809": {"asset_class": "hk_equity", "bucket_10": "hk_offshore", "fund_name": "泰康香港银行指数A"},
        "000614": {"asset_class": "qdii", "bucket_10": "overseas_qdii", "fund_name": "华安德国(DAX)联接A", "daily_limit_amount": 1000.0, "quota_relaxed": True},
        "009033": {"asset_class": "gold", "bucket_10": "commodity_gold", "fund_name": "建信上海金ETF联接A"},
    }
    raw_w = {"006809": 0.40, "000614": 0.30, "010736": 0.10, "012907": 0.08, "017547": 0.06, "009033": 0.06}
    w_c5 = _enforce_exact_fund_bounds(raw_w, codes, meta_map=meta_map, tier="C5", model_id="barbell_growth")

    assert abs(sum(w_c5.values()) - 1.0) <= 1e-4
    assert w_c5["006809"] <= 0.13, f"HK bank dividend fund escaped C5 dividend_bank cap: {w_c5}"
    assert w_c5["000614"] <= 0.11, f"Quota-relaxed ¥1000/day QDII fund exceeded 10% cap: {w_c5}"
    assert w_c5["012907"] + w_c5["017547"] >= 0.30, f"C5 true growth sleeve under-allocated: {w_c5}"


def test_constitutional_eq_max_enforced_and_erp_bonus_direction():
    from portfolio_optimizer import WinRateOptimizer, apply_asset_class_constitutional_limits

    metrics_df = pd.DataFrame([
        {"fund_code": "006210", "fund_name": "东方臻宝纯债A", "bucket": "pure_bond", "bucket_10": "pure_bond", "asset_class": "bond"},
        {"fund_code": "007901", "fund_name": "汇添富中短债A", "bucket": "short_bond", "bucket_10": "short_bond", "asset_class": "bond"},
        {"fund_code": "002910", "fund_name": "测试主动权益混合A", "bucket": "active_balanced_equity", "bucket_10": "active_balanced_equity", "asset_class": "equity"},
    ])
    raw = {"006210": 0.25, "007901": 0.25, "002910": 0.50}
    w_c1 = apply_asset_class_constitutional_limits(raw, tier="C1", metrics_df=metrics_df)
    w_c2 = apply_asset_class_constitutional_limits(raw, tier="C2", metrics_df=metrics_df)

    assert w_c1["002910"] <= 0.185, f"C1 eq_max=18% overflowed into equity: {w_c1}"
    assert w_c1["006210"] + w_c1["007901"] >= 0.815
    assert w_c2["002910"] <= 0.355, f"C2 eq_max=35% overflowed into equity: {w_c2}"

    # Verify ERP >= 75 rewards equity (not pure bond) and ERP <= 25 rewards pure bond
    dates = pd.bdate_range("2023-01-02", periods=320)
    rng = np.random.default_rng(42)
    nav_mat = pd.DataFrame({
        "006210": np.cumprod(1.0 + rng.normal(0.00012, 0.0008, len(dates))),
        "010736": np.cumprod(1.0 + rng.normal(0.00025, 0.0110, len(dates))),
    }, index=dates)
    cand_df = pd.DataFrame([
        {"fund_code": "006210", "fund_name": "纯债A", "bucket": "pure_bond"},
        {"fund_code": "010736", "fund_name": "沪深300A", "bucket": "broad_index"},
    ])
    opt_cheap_eq = WinRateOptimizer(nav_mat, cand_df, 126, 0.06, tier="C3", market_snapshot={"erp_percentile": 85.0})
    opt_expensive_eq = WinRateOptimizer(nav_mat, cand_df, 126, 0.06, tier="C3", market_snapshot={"erp_percentile": 15.0})
    m_cheap = opt_cheap_eq._precompute_individual_metrics().set_index("fund_code")
    m_exp = opt_expensive_eq._precompute_individual_metrics().set_index("fund_code")

    assert m_cheap.loc["010736", "conditional_win_rate"] >= m_exp.loc["010736", "conditional_win_rate"]
    assert m_exp.loc["006210", "conditional_win_rate"] > m_cheap.loc["006210", "conditional_win_rate"]


def test_real_lakehouse_c1_c5_duty_ladder_and_live_5y_window():
    from goal_driven_selector import clear_goal_solver_cache, classify_style_cluster, solve_goal_driven_portfolio

    clear_goal_solver_cache()
    res_c1_fm = solve_goal_driven_portfolio(risk_level="C1", fund_count=6, model_id="risk_parity", target_return_pct=4.0, horizon_months=12, universe_mode="full_market", skip_external_detail=True)
    res_c2_fm = solve_goal_driven_portfolio(risk_level="C2", fund_count=6, model_id="dividend_defense", target_return_pct=13.5, horizon_months=24, universe_mode="full_market", skip_external_detail=True)
    res_c1_ix = solve_goal_driven_portfolio(risk_level="C1", fund_count=6, model_id="all_weather", target_return_pct=4.0, horizon_months=12, universe_mode="index_only", skip_external_detail=True)
    res_c5_ix = solve_goal_driven_portfolio(risk_level="C5", fund_count=6, model_id="barbell_growth", target_return_pct=52.0, horizon_months=36, universe_mode="index_only", skip_external_detail=True)

    for label, res, redline in (("C1_FM", res_c1_fm, -5.0), ("C2_FM", res_c2_fm, -10.0), ("C5_IX", res_c5_ix, -35.0)):
        bt = res["real_bt_df"]
        col = "strategy_nav_otc" if "strategy_nav_otc" in bt.columns else "strategy_nav"
        s = bt[col].dropna()
        mdd_pct = float(((s - s.cummax()) / s.cummax()).min() * 100.0)
        assert mdd_pct >= redline, f"{label} breached drawdown redline {redline}%: got {mdd_pct:.2f}%"

    # C1 must hold 0% cyclical_resource / ai_semi_tech
    for c in res_c1_ix["final_weights"]:
        cl = classify_style_cluster(c, res_c1_ix["fund_cards_meta"][c])
        assert cl not in ("cyclical_resource", "ai_semi_tech", "cn_mid_small")

    # C5 strict OOS annualized return must exceed C1 strict OOS annualized return, with dividend_bank <= 13%
    c5_div_w = sum(
        w for c, w in res_c5_ix["final_weights"].items()
        if classify_style_cluster(c, res_c5_ix["fund_cards_meta"][c]) == "dividend_bank"
    )
    assert c5_div_w <= 0.13, f"C5 barbell_growth over-allocated to dividend_bank: {c5_div_w:.2%}"
    assert float(res_c5_ix["solver_audit"]["strict_oos_cagr_pct"]) > float(res_c1_ix["solver_audit"]["strict_oos_cagr_pct"]) + 4.0

    # live_forward_only=True uses trailing window ending at latest lakehouse date
    res_live = solve_goal_driven_portfolio(
        risk_level="C5", fund_count=6, model_id="barbell_growth", target_return_pct=55.0, horizon_months=36,
        universe_mode="index_only", skip_external_detail=True, live_forward_only=True
    )
    assert res_live["funnel_audit"]["train_split_date"] == res_live["funnel_audit"]["lakehouse_latest_date"]


def test_20d_cooldown_not_bypassed_by_new_recommendation_and_verdict_report(tmp_path):
    import forward_audit_logger as fal
    import paper_trading_verifier as ptv
    from generate_live_verdict_report import generate_live_verdict_report

    # 1. Build 180-day flat-price sandbox lakehouse to test pure recommendation change vs 20-day cooldown
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2026-01-02", periods=180)]
    codes = ["006210", "007901", "010736", "005561"]
    nav_df = pd.DataFrame({c: np.linspace(1.0, 1.02, len(dates)) for c in codes}, index=dates)
    meta_df = pd.DataFrame([
        {"fund_code": "006210", "fund_name": "纯债A", "bucket_10": "pure_bond", "asset_class": "bond", "is_index_eligible": True},
        {"fund_code": "007901", "fund_name": "短债A", "bucket_10": "short_bond", "asset_class": "bond", "is_index_eligible": True},
        {"fund_code": "010736", "fund_name": "沪深300A", "bucket_10": "broad_index", "asset_class": "equity", "is_index_eligible": True},
        {"fund_code": "005561", "fund_name": "红利低波A", "bucket_10": "dividend_value", "asset_class": "equity", "is_index_eligible": True},
    ])
    proc = tmp_path / "data" / "processed"
    proc.mkdir(parents=True, exist_ok=True)
    nav_df.to_parquet(proc / "market_elite_nav_matrix.parquet")
    meta_df.to_parquet(proc / "market_elite_meta.parquet")
    ptv.update_public_paper_trading_ledger(data_dir=tmp_path / "data", oos_init_days=40)

    sim_dates = dates[-25:]
    w_a = {"006210": 0.50, "010736": 0.50}
    w_b = {"007901": 0.50, "005561": 0.50}

    # Day 0: initial lock with w_a
    ptv.record_production_recommendation(data_dir=tmp_path / "data", asof_date=sim_dates[0], solver_fn=lambda _t: {"final_weights": w_a})
    # Day 10 (>7 calendar days, <20 trade days, <8pp natural price drift): recommend w_b -> must NOT bypass 20d cooldown!
    ptv.record_production_recommendation(data_dir=tmp_path / "data", asof_date=sim_dates[10], solver_fn=lambda _t: {"final_weights": w_b})
    ptv.record_production_recommendation(data_dir=tmp_path / "data", asof_date=sim_dates[11], solver_fn=lambda _t: {"final_weights": w_b})
    led_mid = ptv.load_public_paper_trading_ledger(data_dir=tmp_path / "data")
    assert led_mid["production_live"]["tiers"]["C3"]["rebalance_count"] == 0, "Model change bypassed 20-trading-day cooldown!"

    # Day 21 (>=20 trade days): recommend w_b -> periodic rebalance window opens and executes on Day 22!
    ptv.record_production_recommendation(data_dir=tmp_path / "data", asof_date=sim_dates[21], solver_fn=lambda _t: {"final_weights": w_b})
    ptv.record_production_recommendation(data_dir=tmp_path / "data", asof_date=sim_dates[22], solver_fn=lambda _t: {"final_weights": w_b})
    led_end = ptv.load_public_paper_trading_ledger(data_dir=tmp_path / "data")
    assert led_end["production_live"]["tiers"]["C3"]["rebalance_count"] == 1

    # 2. Build 6-day hash-chained OOS ledger spanning v2.9.0 -> v2.9.1 and verify report generation + tamper refusal
    ledger_jsonl = tmp_path / "forward_oos_ledger.jsonl"
    prev_sha = "GENESIS"
    recs = []
    for i in range(6):
        ver = "2.9.0" if i < 3 else "2.9.1"
        rec = {
            "schema_version": "1.1",
            "trade_date": dates[i],
            "date": dates[i],
            "strategy_version": ver,
            "git_sha": "abc1234",
            "universe_mode": "index_only",
            "market_signal": {"market_state": "震荡均衡", "market_state_code": "NEUTRAL", "equity_tilt_pct": 0.0},
            "benchmarks": {
                "hs300_point": 3950.0 + i * 5,
                "hs300_daily_ret_pct": 0.2 if i > 0 else 0.0,
                "bond_daily_ret_pct": 0.03 if i > 0 else 0.0,
                "hs300_nav": round(1.0 + 0.002 * i, 6),
                "bond_nav": round(1.0 + 0.0003 * i, 6),
                "bench_30_70_nav": round(1.0 + 0.0008 * i, 6),
                "equal_weight_nav": round(1.0 + 0.001 * i, 6),
            },
            "tiers": {
                t: {
                    "nav": round(1.0 + (0.0015 + 0.0003 * idx_t) * i, 6),
                    "daily_ret_pct": (0.15 + 0.03 * idx_t) if i > 0 else 0.0,
                    "rebalance_count": 0,
                    "cumulative_fee_pct": 0.0,
                    "current_weights": {"006210": 0.5, "010736": 0.5},
                    "frozen_next_day_weights": {"006210": 0.5, "010736": 0.5},
                    "executability": {"restricted_codes": [], "restricted_weight_pct": 0.0},
                }
                for idx_t, t in enumerate(("C1", "C2", "C3", "C4", "C5"))
            },
            "prev_sha256": prev_sha,
        }
        rec["entry_sha256"] = fal.compute_entry_sha256(rec)
        prev_sha = rec["entry_sha256"]
        recs.append(rec)

    ledger_jsonl.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", encoding="utf-8")
    out_md = tmp_path / "live_verdict_report.md"
    out_js = tmp_path / "live_verdict_report.json"
    rep = generate_live_verdict_report(ledger_jsonl, data_dir=tmp_path / "data", output_md_path=out_md, output_json_path=out_js)

    assert rep["chain_verified"] is True
    assert len(rep["version_segments"]) == 2
    assert rep["tiers"]["C5"]["buy_and_hold_return_pct"] is not None
    assert rep["tiers"]["C5"]["excess_ci90_pct"] is None
    md_text = out_md.read_text(encoding="utf-8")
    assert "样本<10日待累积" in md_text
    assert "策略版本分段留痕" in md_text

    # Circular Block Bootstrap CI90 must require >= max(10, 2*block_size) return days to avoid single-point collapse
    from generate_live_verdict_report import compute_block_bootstrap_excess_ci
    assert compute_block_bootstrap_excess_ci([0.1, -0.2, 0.3, -0.1, 0.05], block_size=5) is None
    ci_10 = compute_block_bootstrap_excess_ci([0.1, -0.2, 0.3, -0.1, 0.05, 0.25, -0.35, 0.15, -0.05, 0.2], block_size=5)
    assert ci_10 is not None and ci_10[0] < ci_10[1]

    # Tamper 1 byte -> report generator MUST refuse and raise RuntimeError
    bad_txt = ledger_jsonl.read_text(encoding="utf-8").replace("abc1234", "abc9999", 1)
    ledger_jsonl.write_text(bad_txt, encoding="utf-8")
    with pytest.raises(RuntimeError, match="CORRUPTED"):
        generate_live_verdict_report(ledger_jsonl, data_dir=tmp_path / "data")


def test_benchmark_stale_flag_and_aligned_matrix_fresh_calc(tmp_path):
    """回归：基准矩阵落后 1 天时必须显式标记 benchmark_stale=True；对齐当日时应算出真实非零基准收益。"""
    import pandas as pd
    import run_daily_forward_tracker as tracker

    proc = tmp_path / "processed"
    proc.mkdir(parents=True, exist_ok=True)
    am_path = proc / "aligned_matrix_total_return.parquet"

    # Case 1: aligned_matrix 滞后停在 2026-12-16，而记账 trade_date 为 2026-12-17
    df_stale = pd.DataFrame(
        {
            "date": ["2026-12-15", "2026-12-16"],
            "H00300": [6000.0, 6020.0],
            "930609": [200.0, 200.2],
        }
    )
    df_stale.to_parquet(am_path, index=False)
    prev_rec = {"trade_date": "2026-12-16", "benchmarks": {"hs300_nav": 1.0, "bond_nav": 1.0, "bench_30_70_nav": 1.0, "equal_weight_nav": 1.0}}
    b_stale = tracker._compute_three_benchmarks(tmp_path, "2026-12-17", prev_rec)
    assert b_stale["aligned_asof_date"] == "2026-12-16"
    assert b_stale["benchmark_stale"] is True
    assert b_stale["bench_degraded"] is True

    # Case 2: aligned_matrix 推进到 2026-12-17 后，benchmark_stale=False 且基准收益非零
    df_fresh = pd.DataFrame(
        {
            "date": ["2026-12-15", "2026-12-16", "2026-12-17"],
            "H00300": [6000.0, 6020.0, 6080.2],
            "930609": [200.0, 200.2, 200.4002],
        }
    )
    df_fresh.to_parquet(am_path, index=False)
    b_fresh = tracker._compute_three_benchmarks(tmp_path, "2026-12-17", prev_rec)
    assert b_fresh["aligned_asof_date"] == "2026-12-17"
    assert b_fresh["benchmark_stale"] is False
    assert b_fresh["bench_degraded"] is False
    assert abs(b_fresh["hs300_daily_ret_pct"] - 1.0) < 1e-3
    assert b_fresh["hs300_nav"] > 1.009


def test_bond_930609_frozen_fallback_ten_dim_score_and_qdii_drift(tmp_path, monkeypatch):
    """回归：H11009 优先作为债券基准（930609 滞后不误报 bond_stale）、ten_dim_score 读取 summary.total_score、0调仓 QDII 回填差额不误算为调仓盈亏。"""
    import json
    import pandas as pd
    import forward_audit_logger as fal
    import run_daily_forward_tracker as tracker
    from generate_live_verdict_report import generate_live_verdict_report

    # 1. H11009 is primary T+0 bond benchmark: 930609 frozen flat does not trigger false bond_stale
    proc = tmp_path / "processed"
    proc.mkdir(parents=True, exist_ok=True)
    df_bond = pd.DataFrame(
        {
            "date": ["2026-12-16", "2026-12-17"],
            "H00300": [6000.0, 6060.0],
            "930609": [1499.9028, 1499.9028],
            "H11009": [252.5, 253.005],
        }
    )
    df_bond.to_parquet(proc / "aligned_matrix_total_return.parquet", index=False)
    prev_rec = {"trade_date": "2026-12-16", "benchmarks": {"hs300_nav": 1.0, "bond_nav": 1.0, "bench_30_70_nav": 1.0, "equal_weight_nav": 1.0}}
    b = tracker._compute_three_benchmarks(tmp_path, "2026-12-17", prev_rec)
    assert b["bond_stale"] is False
    assert b["bond_source"] == "H11009"
    assert abs(b["bond_daily_ret_pct"] - 0.2) < 1e-3

    # 1b. When H11009 itself freezes flat while 930609 moves -> fallback to 930609 with bond_stale=True
    df_bond_h_stale = pd.DataFrame(
        {
            "date": ["2026-12-16", "2026-12-17"],
            "H00300": [6000.0, 6060.0],
            "930609": [1500.0, 1503.0],
            "H11009": [252.5, 252.5],
        }
    )
    df_bond_h_stale.to_parquet(proc / "aligned_matrix_total_return.parquet", index=False)
    b_fb = tracker._compute_three_benchmarks(tmp_path, "2026-12-17", prev_rec)
    assert b_fb["bond_stale"] is True
    assert b_fb["bond_source"] == "930609_fallback"
    assert abs(b_fb["bond_daily_ret_pct"] - 0.2) < 1e-3

    # 2. _extract_local_market_signal reads summary.total_score instead of silent 0.0
    import advisory_engine
    import strategy_bridge
    monkeypatch.setattr(
        strategy_bridge.StrategyBridge,
        "get_latest_market_snapshot",
        classmethod(lambda cls, **kw: {"market_state": "偏弱震荡", "market_state_code": "WEAK", "erp_percentile": 85.0}),
    )
    monkeypatch.setattr(
        advisory_engine,
        "compute_ten_dimension_votes",
        lambda **kw: {"summary": {"total_score": 62.5, "verdict": "防守防御"}, "equity_tilt_pct": -0.05},
    )
    sig = tracker._extract_local_market_signal(hs300_point=6000.0)
    assert sig["ten_dim_score"] == 62.5
    assert sig["equity_tilt_pct"] == -5.0

    # 3. rebalance_count=0 with QDII backfill gap -> rebalance_net_contribution_pct stays 0.0 and drift recorded
    nav_df = pd.DataFrame(
        {"000614": [1.0, 1.05]},
        index=pd.to_datetime(["2026-12-16", "2026-12-17"]),
    )
    nav_df.to_parquet(proc / "market_elite_nav_matrix.parquet")
    prev_sha = "GENESIS"
    recs = []
    for i, td in enumerate(["2026-12-16", "2026-12-17"]):
        rec = {
            "schema_version": "1.1",
            "trade_date": td,
            "date": td,
            "strategy_version": "2.9.1",
            "git_sha": "abc1234",
            "universe_mode": "index_only",
            "market_signal": {"market_state": "偏弱震荡", "market_state_code": "WEAK", "equity_tilt_pct": -5.0},
            "benchmarks": {"hs300_point": 6000.0, "hs300_daily_ret_pct": 0.0, "bond_daily_ret_pct": 0.0, "hs300_nav": 1.0, "bond_nav": 1.0, "bench_30_70_nav": 1.0, "equal_weight_nav": 1.0},
            "tiers": {
                "C2": {
                    "nav": 1.0 if i == 0 else 1.001,
                    "daily_ret_pct": 0.0 if i == 0 else 0.1,
                    "rebalance_count": 0,
                    "cumulative_fee_pct": 0.0,
                    "current_weights": {"000614": 1.0},
                    "frozen_next_day_weights": {"000614": 1.0},
                    "executability": {"restricted_codes": [], "restricted_weight_pct": 0.0},
                }
            },
            "prev_sha256": prev_sha,
        }
        rec["entry_sha256"] = fal.compute_entry_sha256(rec)
        prev_sha = rec["entry_sha256"]
        recs.append(rec)
    lp = tmp_path / "ledger.jsonl"
    lp.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", encoding="utf-8")
    out_md = tmp_path / "report.md"
    rep = generate_live_verdict_report(lp, data_dir=tmp_path, output_md_path=out_md)
    assert rep["tiers"]["C2"]["rebalance_net_contribution_pct"] == 0.0
    assert abs(rep["tiers"]["C2"]["nav_backfill_drift_pct"] - (-4.9)) < 1e-2
    assert "QDII 等 T+1 基金事后补齐净值所致" in out_md.read_text(encoding="utf-8")


def test_qdii_telescoping_catchup_via_last_known_navs():
    """回归：QDII T+1 滞后并在次日事后回填时，last_known_navs 必须无损跨日补齐全部涨跌幅，不丢失回填段收益。"""
    import pandas as pd
    import paper_trading_verifier as ptv

    # Day 1 (2026-12-17): 000614 尚未公布净值 -> ffill 为 1.0
    nav_day1 = pd.DataFrame(
        {"000614": [1.0, 1.0]},
        index=["2026-12-16", "2026-12-17"],
    )
    lk = {"000614": 1.0}
    r1, w1, _ = ptv._advance_portfolio_one_day(
        dt="2026-12-17",
        g_idx=1,
        prev_date="2026-12-16",
        nav_ff=nav_day1,
        meta_map={},
        date_to_idx={"2026-12-16": 0, "2026-12-17": 1, "2026-12-18": 2},
        invested_w={"000614": 1.0},
        pending_buys=[],
        entry_dates={"000614": "2026-12-16"},
        inception_date="2026-12-16",
        last_known_navs=lk,
    )
    assert abs(r1 - 0.0) < 1e-9
    assert abs(lk["000614"] - 1.0) < 1e-9

    # Day 2 (2026-12-18): 湖仓事后回填 12-17=1.02 并新增 12-18=1.05
    # 若不记录 last_known_navs，1.05/1.02 仅得 +2.94%，丢失 12-17 的 +2%；使用 last_known_navs 应无损补齐满额 +5.0%
    nav_day2 = pd.DataFrame(
        {"000614": [1.0, 1.02, 1.05]},
        index=["2026-12-16", "2026-12-17", "2026-12-18"],
    )
    r2, _, _ = ptv._advance_portfolio_one_day(
        dt="2026-12-18",
        g_idx=2,
        prev_date="2026-12-17",
        nav_ff=nav_day2,
        meta_map={},
        date_to_idx={"2026-12-16": 0, "2026-12-17": 1, "2026-12-18": 2},
        invested_w=w1,
        pending_buys=[],
        entry_dates={"000614": "2026-12-16"},
        inception_date="2026-12-16",
        last_known_navs=lk,
    )
    assert abs((1.0 + r1) * (1.0 + r2) - 1.05) < 1e-6
    assert abs(lk["000614"] - 1.05) < 1e-6

