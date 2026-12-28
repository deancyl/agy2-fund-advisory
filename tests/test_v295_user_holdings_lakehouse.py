# -*- coding: utf-8 -*-
"""
v2.9.5 User Holdings Historical NAV Lakehouse Extension & Consumer Wiring Tests
================================================================================
100% synthetic data & `tmp_path` / `AGY2_DATA_DIR` isolation (zero personal holdings, zero network calls):
  1. `.gitignore` strictly blocks `user_holdings_nav_matrix.parquet` and `user_holdings_nav_meta.json`.
  2. `sync_user_holdings_nav_matrix`:
     - Exact return schema & all 4 statuses (`no_missing`, `updated`, `up_to_date`, `partial`);
     - Primary `Data_ACWorthTrend` parsing & `Data_netWorthTrend` fallback ONLY when `Data_ACWorthTrend` empty;
     - STRICT QUANT INVARIANT: ZERO `bfill()` (all dates before fund inception stay NaN!), `ffill(limit=5)` only on small interior gaps;
     - Atomic writes (no leftover `.tmp` files) & `market_elite_nav_matrix.parquet` untouched;
     - Per-fund metadata (`start_date`, `end_date`, `valid_days`, `source`, `synced_at`).
  3. `load_unified_nav_matrix` (elite precedence, extension merge, codes slicing, mtime cache invalidation)
     & `get_unified_nav_coverage` exact contract.
  4. `collect_all_live_ledger_codes` collects `main_live` + `live_*` while skipping `sandbox_*`, `test_*`, `demo_*`, `combat_29_funds`.
  5. Consumer integration: `private_advice_auditor.py` (T+1/T+5/T+20 + Dim B dual coverage & honest note),
     `portfolio_manager.py`, `strategy_bridge.py`, `advisory_engine.py`, and `scripts/run_daily_forward_tracker.py`.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple
from unittest import mock

import numpy as np
import pandas as pd
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY_DIR = ROOT_DIR / "AGY2_FundAdvisory"
SCRIPTS_DIR = ROOT_DIR / "scripts"
for _p in (str(ROOT_DIR), str(AGY_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _ts_ms(date_str: str) -> int:
    # Asia/Shanghai midnight in UTC ms
    return int(pd.Timestamp(date_str, tz="Asia/Shanghai").value // 1_000_000)


def _make_pingzhong_js(
    ac_points: List[Tuple[str, float]] = None,
    nw_points: List[Tuple[str, float, Any]] = None,
) -> str:
    parts = []
    if ac_points is not None:
        arr = [[_ts_ms(d), v] for d, v in ac_points]
        parts.append(f"var Data_ACWorthTrend = {json.dumps(arr)};")
    if nw_points is not None:
        arr = [{"x": _ts_ms(d), "y": v, "equityReturn": er, "unitMoney": ""} for d, v, er in nw_points]
        parts.append(f"var Data_netWorthTrend = {json.dumps(arr)};")
    return "\n".join(parts)


class _FakeHTTPResp:
    def __init__(self, text: str):
        self._data = text.encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self) -> "_FakeHTTPResp":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False


def _seed_synthetic_elite(data_dir: Path, dates: pd.DatetimeIndex, cols: Dict[str, Any]) -> Path:
    proc = data_dir / "processed"
    proc.mkdir(parents=True, exist_ok=True)
    elite_path = proc / "market_elite_nav_matrix.parquet"
    df = pd.DataFrame(cols, index=dates)
    df.to_parquet(elite_path)
    meta_rows = [
        {"fund_code": str(c).zfill(6), "fund_name": f"合成精英_{c}", "asset_class": "equity"}
        for c in cols.keys()
    ]
    pd.DataFrame(meta_rows).to_parquet(proc / "market_elite_meta.parquet")
    return elite_path


def test_gitignore_blocks_user_holdings_nav_files():
    gi_text = (ROOT_DIR / ".gitignore").read_text(encoding="utf-8")
    assert "data/processed/user_holdings_nav_matrix.parquet" in gi_text
    assert "data/processed/user_holdings_nav_meta.json" in gi_text

    for rel in (
        "data/processed/user_holdings_nav_matrix.parquet",
        "data/processed/user_holdings_nav_meta.json",
        "AGY2_FundAdvisory/data/processed/user_holdings_nav_matrix.parquet",
        "AGY2_FundAdvisory/data/processed/user_holdings_nav_meta.json",
    ):
        proc = subprocess.run(
            ["git", "check-ignore", "-v", rel],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"Expected git check-ignore hit for {rel}, stderr={proc.stderr}"


def test_sync_no_bfill_acworth_networth_fallback_atomic_and_statuses(tmp_path, monkeypatch):
    import user_holdings_lakehouse as uhl

    # 25 consecutive weekdays: 2026-03-02 .. 2026-04-03
    dates = pd.bdate_range("2026-03-02", periods=25)
    d_strs = [d.strftime("%Y-%m-%d") for d in dates]
    elite_path = _seed_synthetic_elite(
        tmp_path,
        dates,
        {"900001": np.linspace(1.00, 1.12, len(dates))},
    )
    elite_bytes_before = elite_path.read_bytes()

    # 900101: launched on day 10 (index 10), has 2-day QDII holiday gap at index 13-14 (<=5 -> ffilled),
    #         and 7-day suspension gap at index 16-22 (>5 -> days 21-22 must stay NaN!), resumes day 23-24.
    ac_101 = [(d_strs[10], 1.00), (d_strs[11], 1.02), (d_strs[12], 1.05), (d_strs[15], 1.08), (d_strs[23], 1.10), (d_strs[24], 1.11)]
    js_101 = _make_pingzhong_js(ac_points=ac_101)

    # 900102: Data_ACWorthTrend empty, falls back to Data_netWorthTrend (starts at day 5)
    nw_102 = [
        (d_strs[i], round(1.50 + 0.01 * (i - 5), 4), 1.0 if i > 5 else 0.0)
        for i in range(5, 25)
    ]
    js_102 = _make_pingzhong_js(ac_points=[], nw_points=nw_102)

    # 900103: fails HTTP fetch (simulates missing/delisted code)
    def _fake_urlopen(req, timeout=12.0):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "900101.js" in url:
            return _FakeHTTPResp(js_101)
        if "900102.js" in url:
            return _FakeHTTPResp(js_102)
        raise TimeoutError(f"simulated timeout for {url}")

    monkeypatch.setattr(uhl.urllib.request, "urlopen", _fake_urlopen)

    # 1. All codes already in elite -> status == "no_missing"
    res_nm = uhl.sync_user_holdings_nav_matrix(["900001", "900001.OF"], data_dir=tmp_path)
    assert res_nm["status"] == "no_missing"
    assert res_nm["requested_count"] == 1
    assert res_nm["already_in_elite_count"] == 1
    assert res_nm["synced_count"] == 0
    assert res_nm["failed_codes"] == []
    assert res_nm["coverage_before_pct"] == 100.0
    assert res_nm["coverage_after_pct"] == 100.0
    assert res_nm["elite_coverage_pct"] == 100.0

    # 2. Sync mix of elite + 2 valid non-elite + 1 failing -> status == "partial"
    res_part = uhl.sync_user_holdings_nav_matrix(
        ["900001", "900101", "900102", "900103", "900101"],
        data_dir=tmp_path,
        max_workers=4,
        timeout_sec=5.0,
    )
    assert res_part["status"] == "partial"
    assert res_part["requested_count"] == 4
    assert res_part["already_in_elite_count"] == 1
    assert res_part["synced_count"] == 2
    assert res_part["failed_codes"] == ["900103"]
    assert res_part["elite_coverage_pct"] == 25.0
    assert res_part["coverage_before_pct"] == 25.0
    assert res_part["coverage_after_pct"] == 75.0
    assert res_part["latest_date"] == d_strs[-1]
    assert res_part["elapsed_sec"] >= 0.0

    # Public elite file MUST remain byte-for-byte untouched!
    assert elite_path.read_bytes() == elite_bytes_before

    # Atomic write check: parquet & meta exist and zero lingering .tmp files
    user_nav_path = tmp_path / uhl.USER_HOLDINGS_NAV_FILENAME
    user_meta_path = tmp_path / uhl.USER_HOLDINGS_META_FILENAME
    assert user_nav_path.is_file()
    assert user_meta_path.is_file()
    leftover_tmps = list((tmp_path / "processed").glob("*.tmp"))
    assert leftover_tmps == []

    # Verify ZERO bfill() and exact ffill(limit=5) behavior on 900101
    df_user = pd.read_parquet(user_nav_path)
    assert list(df_user.columns) == ["900101", "900102"]
    s101 = df_user["900101"]
    # Strictly NaN for ALL dates before inception (indices 0..9)
    assert s101.iloc[:10].isna().all(), "STRICT QUANT VIOLATION: bfill detected before inception!"
    # Exact real NAV on day 10..12
    assert s101.iloc[10] == pytest.approx(1.00, abs=1e-6)
    assert s101.iloc[12] == pytest.approx(1.05, abs=1e-6)
    # Interior 2-day gap (indices 13..14) forward-filled from day 12 (1.05)
    assert s101.iloc[13] == pytest.approx(1.05, abs=1e-6)
    assert s101.iloc[14] == pytest.approx(1.05, abs=1e-6)
    assert s101.iloc[15] == pytest.approx(1.08, abs=1e-6)
    # Interior 7-day gap (indices 16..22): first 5 days (16..20) ffilled, days 21..22 MUST stay NaN!
    assert s101.iloc[20] == pytest.approx(1.08, abs=1e-6)
    assert pd.isna(s101.iloc[21])
    assert pd.isna(s101.iloc[22])
    assert s101.iloc[23] == pytest.approx(1.10, abs=1e-6)

    # Verify 900102 netWorthTrend fallback & ZERO bfill() before day 5
    s102 = df_user["900102"]
    assert s102.iloc[:5].isna().all(), "STRICT QUANT VIOLATION: bfill detected on 900102!"
    assert s102.iloc[5] == pytest.approx(1.50, abs=1e-6)
    assert s102.iloc[6] == pytest.approx(1.50 * 1.01, abs=1e-6)

    # Verify metadata JSON fields
    meta = json.loads(user_meta_path.read_text(encoding="utf-8"))
    assert meta["funds"]["900101"]["source"] == "eastmoney_pingzhongdata_acworth"
    assert meta["funds"]["900101"]["start_date"] == d_strs[10]
    assert meta["funds"]["900101"]["end_date"] == d_strs[24]
    assert meta["funds"]["900101"]["valid_days"] == 6
    assert meta["funds"]["900101"]["synced_at"]
    assert meta["funds"]["900102"]["source"] == "eastmoney_pingzhongdata_networth"
    assert meta["funds"]["900102"]["start_date"] == d_strs[5]

    # 3. Second call with only covered codes (force=False) -> status == "up_to_date" (ZERO HTTP calls)
    monkeypatch.setattr(uhl.urllib.request, "urlopen", mock.Mock(side_effect=AssertionError("should not fetch")))
    res_utd = uhl.sync_user_holdings_nav_matrix(["900001", "900101", "900102"], data_dir=tmp_path, force=False)
    assert res_utd["status"] == "up_to_date"
    assert res_utd["synced_count"] == 0
    assert res_utd["coverage_before_pct"] == 100.0
    assert res_utd["coverage_after_pct"] == 100.0

    # 4. Sync with force=True and all succeeding -> status == "updated"
    monkeypatch.setattr(uhl.urllib.request, "urlopen", _fake_urlopen)
    res_upd = uhl.sync_user_holdings_nav_matrix(["900001", "900101", "900102"], data_dir=tmp_path, force=True)
    assert res_upd["status"] == "updated"
    assert res_upd["synced_count"] == 2
    assert res_upd["failed_codes"] == []


def test_unified_loader_cache_precedence_and_coverage_api(tmp_path):
    import user_holdings_lakehouse as uhl

    dates = pd.bdate_range("2026-04-01", periods=10)
    _seed_synthetic_elite(
        tmp_path,
        dates,
        {"900001": np.full(10, 2.00), "900002": np.full(10, 3.00)},
    )
    # Write a user parquet that overlaps 900001 (with bogus 9.99) + adds 900201
    user_p = tmp_path / uhl.USER_HOLDINGS_NAV_FILENAME
    pd.DataFrame(
        {"900001": np.full(10, 9.99), "900201": np.linspace(1.0, 1.09, 10)},
        index=dates,
    ).to_parquet(user_p)

    # Elite precedence: 900001 must remain 2.00, while 900201 is appended cleanly
    unified = uhl.load_unified_nav_matrix(data_dir=tmp_path)
    assert set(unified.columns) == {"900001", "900002", "900201"}
    assert float(unified["900001"].iloc[-1]) == pytest.approx(2.00, abs=1e-6)
    assert float(unified["900201"].iloc[-1]) == pytest.approx(1.09, abs=1e-6)

    # Codes slicing
    sliced = uhl.load_unified_nav_matrix(data_dir=tmp_path, codes=["900201", "999999"])
    assert list(sliced.columns) == ["900201"]

    # Coverage API exact math
    cov = uhl.get_unified_nav_coverage(["900001", "900201", "900202", "900203"], data_dir=tmp_path)
    assert cov == {
        "total_codes": 4,
        "elite_hit_count": 1,
        "extension_hit_count": 1,
        "unified_hit_count": 2,
        "missing_codes": ["900202", "900203"],
        "elite_coverage_pct": 25.0,
        "unified_coverage_pct": 50.0,
    }

    # mtime cache invalidation: update user parquet to add 900202
    time.sleep(0.02)
    pd.DataFrame(
        {"900201": np.linspace(1.0, 1.09, 10), "900202": np.linspace(1.2, 1.3, 10)},
        index=dates,
    ).to_parquet(user_p)
    cov2 = uhl.get_unified_nav_coverage(["900001", "900201", "900202", "900203"], data_dir=tmp_path)
    assert cov2["extension_hit_count"] == 2
    assert cov2["unified_hit_count"] == 3
    assert cov2["unified_coverage_pct"] == 75.0
    assert cov2["missing_codes"] == ["900203"]


def test_collect_all_live_ledger_codes_filters_non_live(tmp_path):
    import user_holdings_lakehouse as uhl

    led_dir = tmp_path / "ledgers"
    led_dir.mkdir(parents=True, exist_ok=True)
    # main_live (dict-style holdings)
    (tmp_path / "portfolio_ledger.json").write_text(
        json.dumps({"holdings": {"900001": {"shares": 100}, "900002": {"shares": 200}}}),
        encoding="utf-8",
    )
    # live_family (list-style holdings)
    (led_dir / "live_family.json").write_text(
        json.dumps({"holdings": [{"fund_code": "900003"}, {"fund_code": "900002"}]}),
        encoding="utf-8",
    )
    # Skipped ledgers: sandbox, test, combat_29_funds, ephemeral
    for fname, code in (
        ("sandbox_demo.json", "999001"),
        ("test_only.json", "999002"),
        ("combat_29_funds.json", "999003"),
        ("live_ephemeral.json", "999004"),
    ):
        (led_dir / fname).write_text(
            json.dumps({"holdings": [{"fund_code": code}]}),
            encoding="utf-8",
        )

    (tmp_path / "ledgers_index.json").write_text(
        json.dumps({
            "version": "1.0",
            "ledgers": [
                {"id": "main_live", "type": "live", "file": "portfolio_ledger.json"},
                {"id": "live_family", "type": "live", "file": "data/ledgers/live_family.json"},
                {"id": "sandbox_demo", "type": "sandbox", "file": "data/ledgers/sandbox_demo.json"},
                {"id": "test_only", "type": "test", "file": "data/ledgers/test_only.json"},
                {"id": "combat_29_funds", "type": "live", "file": "data/ledgers/combat_29_funds.json"},
                {"id": "live_ephemeral", "type": "live", "is_ephemeral_test": True, "file": "data/ledgers/live_ephemeral.json"},
            ],
        }),
        encoding="utf-8",
    )

    codes = uhl.collect_all_live_ledger_codes(data_dir=tmp_path)
    assert codes == ["900001", "900002", "900003"]


def test_private_advice_auditor_unified_nav_attribution_and_dim_b_boundary(tmp_path):
    import private_advice_auditor as paa
    import user_holdings_lakehouse as uhl

    dates = pd.bdate_range("2026-03-02", periods=25)
    d_strs = [d.strftime("%Y-%m-%d") for d in dates]

    # Elite has ONLY 900001 (1 out of 4 funds -> 25.0% elite coverage)
    _seed_synthetic_elite(tmp_path, dates, {"900001": [1.00] * 25})

    # User holdings extension has 900301 & 900302 (bringing unified coverage to 3/4 = 75.0%)
    # 900301: T0=1.00, T+1=1.02 (+2.0% - 0.15% = +1.85% WIN), T+5=1.05 (+4.85% WIN), T+20=1.10 (+9.85% WIN)
    nav_301 = [1.00] * 25
    nav_301[1] = 1.02
    nav_301[5] = 1.05
    nav_301[20] = 1.10
    nav_302 = [1.00] * 25
    pd.DataFrame({"900301": nav_301, "900302": nav_302}, index=dates).to_parquet(
        tmp_path / uhl.USER_HOLDINGS_NAV_FILENAME
    )

    lid = "synth_unified_audit"
    pm = {
        "holdings": {
            "900001": {"fund_name": "精英基金", "shares": 1000.0, "current_nav": 1.00, "cost_price": 1.00},
            "900301": {"fund_name": "扩展基金A", "shares": 1000.0, "current_nav": 1.00, "cost_price": 1.00},
            "900302": {"fund_name": "扩展基金B", "shares": 1000.0, "current_nav": 1.00, "cost_price": 1.00},
            "900399": {"fund_name": "缺失基金", "shares": 1000.0, "current_nav": 1.00, "cost_price": 1.00},
        },
        "available_cash": 1000.0,
        "in_transit_cash": 0.0,
    }
    reb = {
        "items": [
            {"fund_code": "900301", "fund_name": "扩展基金A", "action": "BUY", "amount": 10000.0, "est_fee": 15.0},
        ],
    }

    rec = paa.record_ledger_advice_snapshot(
        ledger_id=lid,
        pm=pm,
        tier="C3",
        market_snapshot={"date": d_strs[0], "lag_trade_days": 0, "ten_dim_valid_count": 7},
        rebalance_result=reb,
        data_dir=tmp_path,
        trade_date=d_strs[0],
    )
    assert rec["quality_gate"] == "VERIFIED"
    assert rec["record"]["lakehouse_coverage_pct"] == 75.0
    assert rec["record"]["elite_lakehouse_coverage_pct"] == 25.0
    assert rec["record"]["user_holdings_nav_coverage_count"] == 2

    # Evaluate completely offline (allow_network_backfill=False): T+1/T+5/T+20 MUST resolve for 900301!
    ev = paa.evaluate_private_four_dimensions(
        ledger_id=lid,
        pm=pm,
        data_dir=tmp_path,
        tier="C3",
        allow_network_backfill=False,
    )
    dim_a = ev["dim_a_advice_accuracy"]
    assert dim_a["status"] == "EVALUATED"
    assert dim_a["horizons"]["T+1"]["evaluated_count"] == 1
    assert dim_a["horizons"]["T+1"]["avg_net_return_pct"] == pytest.approx(1.85, abs=0.02)
    assert dim_a["horizons"]["T+5"]["evaluated_count"] == 1
    assert dim_a["horizons"]["T+5"]["avg_net_return_pct"] == pytest.approx(4.85, abs=0.02)
    assert dim_a["horizons"]["T+20"]["evaluated_count"] == 1
    assert dim_a["horizons"]["T+20"]["avg_net_return_pct"] == pytest.approx(9.85, abs=0.02)

    dim_b = ev["dim_b_prediction_boundary"]
    assert dim_b["lakehouse_coverage_pct"] == 75.0
    assert dim_b["elite_lakehouse_coverage_pct"] == 25.0
    assert dim_b["user_holdings_nav_coverage_count"] == 2
    assert "75.0%" in dim_b["honest_boundary_note"]
    assert "25.0%" in dim_b["honest_boundary_note"]
    assert "2 只" in dim_b["honest_boundary_note"]


def test_consumer_wiring_portfolio_manager_strategy_bridge_advisory_and_tracker(tmp_path, monkeypatch):
    import advisory_engine as ae
    import portfolio_manager as pm_mod
    import run_daily_forward_tracker as rdft
    import strategy_bridge as sb_mod
    import user_holdings_lakehouse as uhl

    monkeypatch.setenv("AGY2_DATA_DIR", str(tmp_path))

    dates = pd.bdate_range("2025-11-03", periods=80)
    d_strs = [d.strftime("%Y-%m-%d") for d in dates]
    _seed_synthetic_elite(tmp_path, dates, {"900001": np.linspace(1.0, 1.05, len(dates))})

    # Synthetic overseas QDII fund 900501 in user_holdings_nav_matrix with sharp drawdown at end (1.50 -> 1.32, -12% HWM DD)
    rng = np.random.default_rng(42)
    nav_501 = np.concatenate([
        np.linspace(1.0, 1.50, 60) * (1.0 + rng.normal(0.0, 0.008, 60)),
        np.linspace(1.48, 1.32, 20),
    ])
    nav_501[59] = 1.50
    nav_501[-1] = 1.32
    pd.DataFrame({"900501": nav_501}, index=dates).to_parquet(tmp_path / uhl.USER_HOLDINGS_NAV_FILENAME)

    # 1. PortfolioManager._load_beta_elite_nav_matrix() seamlessly sees 900501
    df_pm = pm_mod.PortfolioManager._load_beta_elite_nav_matrix()
    assert df_pm is not None and "900501" in df_pm.columns

    # 2. StrategyBridge coverage stats counts 900501 as unified lakehouse hit (extension) while tracking elite separately
    sb_mod.StrategyBridge._LAKEHOUSE_CODES_CACHE = {"mtime": -1.0, "codes": set()}
    cov_sb = sb_mod.StrategyBridge.compute_lakehouse_coverage_stats({"900001": 0.4, "900501": 0.6})
    assert cov_sb["lakehouse_weight_pct"] == 100.0
    assert cov_sb["elite_weight_pct"] == 40.0
    assert cov_sb["extension_weight_pct"] == 60.0
    assert cov_sb["proxy_fallback_ratio_pct"] == 0.0
    assert cov_sb["proxy_extrapolated_warning"] == ""

    # 3. ActiveRiskSentry.inspect_portfolio reads real 60-day HWM drawdown (-12%) for 900501 from unified matrix
    sentry = ae.ActiveRiskSentry(watchdog_path=str(tmp_path / "watchdog.json"))
    rep = sentry.inspect_portfolio(
        holdings=[{
            "fund_code": "900501",
            "fund_name": "合成非精英美股QDII",
            "share_class": "A",
            "shares": 1000.0,
            "cost_price": 1.00,
            "current_nav": 1.32,
            "market_value": 1320.0,
            "holding_days": 90,
        }],
        market_snapshot={"date": d_strs[-1], "lag_trade_days": 0},
    )
    hwm_alerts = [a for a in rep.get("alerts", []) if a.get("dimension") == "移动止盈"]
    assert len(hwm_alerts) >= 1, f"Expected HWM drawdown take-profit alert from unified matrix, got {rep.get('alerts')}"

    # 4. run_daily_forward_tracker._record_all_live_private_ledgers invokes sync_user_holdings_nav_matrix first
    led_dir = tmp_path / "ledgers"
    led_dir.mkdir(parents=True, exist_ok=True)
    (led_dir / "live_sync_check.json").write_text(
        json.dumps({
            "version": "AGY2_PORTFOLIO_V2",
            "available_cash": 500.0,
            "holdings": [{
                "fund_code": "900501",
                "fund_name": "合成非精英美股QDII",
                "share_class": "A",
                "shares": 1000.0,
                "cost_price": 1.00,
                "current_nav": 1.32,
                "market_value": 1320.0,
                "first_buy_date": "2025-11-03",
            }],
        }),
        encoding="utf-8",
    )
    (tmp_path / "ledgers_index.json").write_text(
        json.dumps({
            "version": "1.0",
            "active_ledger_id": "live_sync_check",
            "ledgers": [{
                "id": "live_sync_check",
                "name": "合成同步测试实盘",
                "type": "live",
                "file": "data/ledgers/live_sync_check.json",
                "db_file": "data/ledgers/live_sync_check.db",
                "default_tier": "C3",
            }],
        }),
        encoding="utf-8",
    )

    sync_called_with: List[List[str]] = []
    orig_sync = uhl.sync_user_holdings_nav_matrix

    def _spy_sync(codes, **kwargs):
        sync_called_with.append(list(codes))
        return orig_sync(codes, **kwargs)

    monkeypatch.setattr(uhl, "sync_user_holdings_nav_matrix", _spy_sync)
    import valuation_engine as ve_mod
    monkeypatch.setattr(ve_mod, "prefetch_batch_fund_quotes", lambda codes: {"900501": {"official_nav": 1.32}})

    rec_res = rdft._record_all_live_private_ledgers(data_dir=tmp_path, trade_date=d_strs[-1])
    assert sync_called_with == [["900501"]]
    assert rec_res["user_holdings_nav_sync"]["status"] == "up_to_date"
    assert rec_res["recorded_count"] == 1
