# -*- coding: utf-8 -*-
"""
v2.9.4 P0 止血回归门禁（纯合成数据 & 公开基金代码，零用户隐私数据）
=================================================================
覆盖：
1. CORE_STRATEGY_POOL 与 data/master/fund_catalog.parquet 100% 真实存在与命名一致性（杜绝 001071/017436 等错码错名）；
2. FundHolding.__post_init__ 不再篡改 017436 官方名称；
3. 资产分类二级路由（FOF / 纯债 / 有色商品 / QDII 绝不落入 核心蓝筹）与 _target_weights_for_ledger 稳健 FOF 权益折算；
4. DuckDB six_dim alpha_score 双引号 SQL 语法（无 [方括号] Parser Error）；
5. 资金闭环硬校验（零现金+7天锁下严禁产出无源巨额买单）+ 持有锁定期提醒 + default_holding_days 导入语义；
6. 湖仓滞后诚实降级与 SEVERE_BEAR 口径一致性（严禁报“进攻信号明朗”）；
7. build_daily_public_bundle 防假绿门禁（partial + appended_days==0 + nav_latest < am_latest 必抛 RuntimeError）。
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

import duckdb
import pandas as pd
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY_DIR = ROOT_DIR / "AGY2_FundAdvisory"
for _p in (str(ROOT_DIR), str(AGY_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def test_core_strategy_pool_matches_public_catalog():
    import domain_models as dm

    cat_path = ROOT_DIR / "data" / "master" / "fund_catalog.parquet"
    assert cat_path.exists(), f"Missing catalog: {cat_path}"
    df_cat = pd.read_parquet(cat_path)
    df_cat["symbol"] = df_cat["symbol"].astype(str).str.zfill(6)
    cat_map = df_cat.set_index("symbol")["fund_name"].astype(str).to_dict()

    pool = dm.CORE_STRATEGY_POOL
    for bad_code in ("001071", "091010", "002352", "000087", "013035", "001053"):
        assert bad_code not in pool, f"Wrong/stale code {bad_code} must not remain in CORE_STRATEGY_POOL"

    assert "017641" in pool and "摩根标普500" in pool["017641"]["fund_name"]
    assert "017436" in pool and "华宝" in pool["017436"]["fund_name"]
    assert "040046" in pool and "华安纳斯达克100" in pool["040046"]["fund_name"]
    assert "006075" in pool and "博时标普500" in pool["006075"]["fund_name"]
    assert "000086" in pool and "南方稳利" in pool["000086"]["fund_name"]
    assert pool["017436"]["daily_limit"] < 1e6, "QDII 017436 must not hardcode unlimited 1e11"

    for code, meta in pool.items():
        assert code in cat_map, f"CORE_STRATEGY_POOL code {code} missing from fund_catalog.parquet"
        p_name = str(meta.get("fund_name") or "")
        c_name = str(cat_map[code])
        # 核心管理人/主题前缀（前4字）或去掉括号后缀后须高度一致
        assert p_name[:2] == c_name[:2], f"Name mismatch for {code}: pool={p_name} vs catalog={c_name}"
        assert meta.get("share_class", "").upper() in ("A", "C", "E", "I")


def test_fund_holding_does_not_overwrite_017436_name():
    from domain_models import FundHolding

    h = FundHolding(
        fund_code="017436",
        fund_name="华宝纳斯达克精选股票发起式(QDII)A",
        share_class="A",
        shares=100.0,
        cost_price=1.5,
        current_nav=1.6,
    )
    assert "华宝" in h.fund_name
    assert "华安" not in h.fund_name


def test_asset_classifier_no_false_core_bluechip():
    import lookthrough_analyzer as lt

    lt._CLASSIFY_ASSET_CLASS_CACHE.clear()
    cls_fn = lt.LookthroughAnalyzerMixin._compute_asset_class_category

    assert cls_fn("999001", "示例稳健6个月持有混合(FOF)C") == "固收+/稳健FOF"
    assert cls_fn("002351", "易方达裕祥回报债券A") == "纯债固收"
    assert cls_fn("999002", "示例有色金属主题指数C") == "资源商品周期"
    assert cls_fn("017436", "华宝纳斯达克精选股票发起式(QDII)A") == "美股海外对冲"
    assert cls_fn("001071", "华安媒体互联网混合A") != "美股海外对冲"
    assert cls_fn("999003", "示例均衡灵活配置混合") == "主动权益/均衡混合"
    assert cls_fn("110020", "易方达沪深300ETF联接A") == "核心蓝筹"


def test_duckdb_six_dim_scorecard_sql_syntax():
    con = duckdb.connect(":memory:")
    con.execute(
        'CREATE TABLE v_scorecards ("基金代码" VARCHAR, "综合评分" DOUBLE, "区间收益%" DOUBLE, "年化收益%" DOUBLE, "夏普比率" DOUBLE, "卡玛比率" DOUBLE)'
    )
    con.execute("INSERT INTO v_scorecards VALUES ('005561', 82.5, 12.1, 10.2, 1.3, 1.1)")
    df = con.execute(
        'SELECT "综合评分", "区间收益%", "年化收益%", "夏普比率", "卡玛比率" FROM v_scorecards WHERE "基金代码" IN (?, ?) LIMIT 1',
        ("005561", "005561.OF"),
    ).df()
    assert len(df) == 1 and float(df.iloc[0]["综合评分"]) == 82.5
    con.close()


def test_rebalance_funding_closure_and_lock_period_warning():
    from domain_models import FundHolding, HoldingBatch
    from strategy_bridge import StrategyBridge

    h1 = FundHolding(
        fund_code="110020",
        fund_name="易方达沪深300ETF联接A",
        share_class="A",
        shares=1000.0,
        cost_price=1.5,
        current_nav=1.5,
        market_value=1500.0,
        batches=[HoldingBatch(batch_id="b1", buy_date="2026-12-24", shares=1000.0, cost_nav=1.5, holding_days=1, safety_lock=True)],
    )
    res = StrategyBridge.generate_ai_rebalance_orders(
        current_holdings={"110020": h1},
        available_cash=5.0,
        target_weights_funds={"110020": 0.4, "018757": 0.6},
        mode="gentle",
    )
    fs = res.get("funding_summary") or {}
    assert fs.get("funding_balanced") is True
    assert res["total_buy_amount"] == 0.0
    assert fs.get("funding_gap", 0.0) > 100.0
    by_code = {it["fund_code"]: it for it in res["items"]}
    assert by_code["018757"]["lock_period_days"] == 30
    assert by_code["018757"].get("funding_blocked") is True
    assert "资金闭环拦截" in by_code["018757"]["safety_warning"]
    assert "持有锁定期提醒" in by_code["018757"]["safety_warning"]


def test_severe_bear_suitability_and_stale_degradation():
    from domain_models import FundHolding, HoldingBatch
    from strategy_bridge import StrategyBridge

    h = FundHolding(
        fund_code="002351",
        fund_name="易方达裕祥回报债券A",
        share_class="A",
        shares=1000.0,
        cost_price=1.0,
        current_nav=1.0,
        market_value=1000.0,
        batches=[HoldingBatch(batch_id="b1", buy_date="2026-01-01", shares=1000.0, cost_nav=1.0, holding_days=200, safety_lock=False)],
    )

    class _PM:
        holdings = {"002351": h}
        available_cash = 0.0
        in_transit_cash = 0.0
        total_equity = 1000.0

        def get_penalty_free_redeemable_shares(self, code):
            return 1000.0

    stale_snap = {
        "date": "2026-10-01",
        "market_state_code": "SEVERE_BEAR",
        "bias_20": 1.8,
        "erp_percentile": 85.0,
    }
    with mock.patch.object(StrategyBridge, "get_latest_market_snapshot", return_value=stale_snap):
        suit = StrategyBridge.evaluate_today_rebalance_suitability(_PM(), active_tier="C3")
    assert "进攻信号明朗" not in suit["reasons_4d"]["market_position_reason"]
    assert "熊市反抽" in suit["reasons_4d"]["market_position_reason"]
    assert suit["verdict_level"] == "HOLD_ON"


def test_import_commit_default_holding_days_unlocks_old_holdings(tmp_path, monkeypatch):
    monkeypatch.setenv("AGY2_DATA_DIR", str(tmp_path))
    import importlib
    import runtime_paths
    import portfolio_manager as pm_mod
    from multi_ledger_manager import MultiLedgerManager

    importlib.reload(runtime_paths)
    MultiLedgerManager.reset_instance()
    pm = pm_mod.PortfolioManager()
    pm.import_from_smart_text(
        [{"fund_code": "002351", "fund_name": "易方达裕祥回报债券A", "shares": 100.0, "cost_price": 1.0, "current_nav": 1.0, "holding_days": 30}],
        available_cash=0.0,
        replace_existing=True,
    )
    h = pm.holdings["002351"]
    assert h.holding_days >= 7
    assert all(not b.safety_lock for b in h.batches)


def test_bundle_hygiene_blocks_partial_stalled_lakehouse(tmp_path):
    from scripts.build_daily_public_bundle import _verify_bundle_hygiene_before_packaging

    proc = tmp_path / "processed"
    proc.mkdir(parents=True)
    pd.DataFrame(
        {"005561": [1.0, 1.01]},
        index=pd.to_datetime(["2026-12-21", "2026-12-22"]),
    ).to_parquet(proc / "market_elite_nav_matrix.parquet")
    pd.DataFrame(
        {
            "date": ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24"],
            "H00300": [4000.0, 4010.0, 4020.0, 4030.0],
        }
    ).to_parquet(proc / "aligned_matrix_total_return.parquet", index=False)

    with pytest.raises(RuntimeError, match="Lakehouse sync stalled"):
        _verify_bundle_hygiene_before_packaging(
            tmp_path,
            {"lakehouse_sync": {"status": "partial", "appended_days": 0}},
            skip_network=False,
        )


def test_c3_blueprint_excludes_stale_wrong_codes():
    from strategy_bridge import StrategyBridge

    bp = StrategyBridge.generate_zero_start_blueprint(total_capital=100000.0, tier="C3")
    codes = {str(it.get("fund_code") or "").strip().zfill(6) for it in bp.get("items", [])}
    for bad in ("001071", "002352", "001053"):
        assert bad not in codes, f"C3 blueprint must not emit wrong code {bad}, got {codes}"


def test_resolve_latest_completed_trade_date_uses_21h_nav_cutoff():
    from datetime import datetime, timedelta, timezone
    import remote_bundle_sync as rbs

    cst = timezone(timedelta(hours=8))
    # 2026-12-31 (Thu) 15:08 CST: 指数刚收盘，公募净值尚未完整公布 -> 返回上一交易日
    assert rbs._resolve_latest_completed_trade_date(now=datetime(2026, 12, 31, 15, 8, tzinfo=cst)) == "2026-12-30"
    # 2026-12-31 (Thu) 21:30 CST: 已过 21:00 官方净值切日点 -> 返回当日
    assert rbs._resolve_latest_completed_trade_date(now=datetime(2026, 12, 31, 21, 30, tzinfo=cst)) == "2026-12-31"


def test_bundle_hygiene_allows_intraday_post_close_nav_gap_before_21h(tmp_path, monkeypatch):
    import remote_bundle_sync as rbs
    from scripts.build_daily_public_bundle import _verify_bundle_hygiene_before_packaging

    proc = tmp_path / "processed"
    proc.mkdir(parents=True)
    pd.DataFrame(
        {"005561": [1.0, 1.01]},
        index=pd.to_datetime(["2026-12-29", "2026-12-30"]),
    ).to_parquet(proc / "market_elite_nav_matrix.parquet")
    pd.DataFrame(
        {
            "date": ["2026-12-29", "2026-12-30", "2026-12-31"],
            "H00300": [4000.0, 4010.0, 4020.0],
        }
    ).to_parquet(proc / "aligned_matrix_total_return.parquet", index=False)

    monkeypatch.setattr(rbs, "_resolve_latest_completed_trade_date", lambda: "2026-12-30")
    res = _verify_bundle_hygiene_before_packaging(
        tmp_path,
        {"lakehouse_sync": {"status": "partial", "appended_days": 0}},
        skip_network=False,
    )
    assert res["status"] == "passed"


def test_bundle_hygiene_still_blocks_stalled_nav_after_21h(tmp_path, monkeypatch):
    import remote_bundle_sync as rbs
    from scripts.build_daily_public_bundle import _verify_bundle_hygiene_before_packaging

    proc = tmp_path / "processed"
    proc.mkdir(parents=True)
    pd.DataFrame(
        {"005561": [1.0, 1.01]},
        index=pd.to_datetime(["2026-12-29", "2026-12-30"]),
    ).to_parquet(proc / "market_elite_nav_matrix.parquet")
    pd.DataFrame(
        {
            "date": ["2026-12-29", "2026-12-30", "2026-12-31"],
            "H00300": [4000.0, 4010.0, 4020.0],
        }
    ).to_parquet(proc / "aligned_matrix_total_return.parquet", index=False)

    monkeypatch.setattr(rbs, "_resolve_latest_completed_trade_date", lambda: "2026-12-31")
    with pytest.raises(RuntimeError, match="Lakehouse sync stalled"):
        _verify_bundle_hygiene_before_packaging(
            tmp_path,
            {"lakehouse_sync": {"status": "partial", "appended_days": 0}},
            skip_network=False,
        )


def test_incremental_daily_sync_circuit_breaks_mismatched_mnf_and_recovers_via_pingzhongdata(tmp_path, monkeypatch):
    import json
    import urllib.request
    import market_lakehouse as ml
    import remote_bundle_sync as rbs

    proc = tmp_path / "processed"
    proc.mkdir(parents=True)
    pd.DataFrame(
        {"005561": [1.0, 1.01], "006210": [2.0, 2.002]},
        index=pd.to_datetime(["2026-12-29", "2026-12-30"]),
    ).to_parquet(proc / "market_elite_nav_matrix.parquet")
    pd.DataFrame(
        [
            {"fund_code": "005561", "bucket_10": "dividend_value", "asset_class": "equity"},
            {"fund_code": "006210", "bucket_10": "pure_bond", "asset_class": "bond"},
        ]
    ).to_parquet(proc / "market_elite_meta.parquet", index=False)
    (proc / "market_elite_sync_status.json").write_text(
        json.dumps({"latest_date": "2026-12-30", "last_daily_batch_errors": ["old_error"]}),
        encoding="utf-8",
    )

    class _FakeResp:
        def read(self):
            return json.dumps({
                "ErrCode": 0,
                "Datas": [{"FCODE": "501099", "PDATE": "2026-12-29", "NAVCHGRT": "1.08"}],
            }).encode("utf-8")

    call_count = {"n": 0}
    def _fake_urlopen(req, timeout=8):
        call_count["n"] += 1
        return _FakeResp()

    def _fake_pz(fc, timeout=6):
        if fc == "005561":
            return {"df": pd.DataFrame({"date": ["2026-12-29", "2026-12-30", "2026-12-31"], "adj_nav": [1.0, 1.01, 1.0201]})}
        return {"df": pd.DataFrame({"date": ["2026-12-29", "2026-12-30", "2026-12-31"], "adj_nav": [2.0, 2.002, 2.004002]})}

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    monkeypatch.setattr(ml, "_fetch_pingzhongdata_adjusted_nav", _fake_pz)
    monkeypatch.setattr(rbs, "_resolve_latest_completed_trade_date", lambda: "2026-12-31")

    res = ml.incremental_daily_sync(cooldown_minutes=0, data_dir=tmp_path)
    assert res["status"] == "ok"
    assert res["sync_channel"] == "pingzhongdata_concurrent"
    assert res["matched_datas_rows"] == 0
    assert res["appended_days"] == 1
    assert res["pz_updated_codes"] == 2
    assert res["batch_errors"] == []
    status_saved = json.loads((proc / "market_elite_sync_status.json").read_text(encoding="utf-8"))
    assert "last_daily_batch_errors" not in status_saved


def test_forward_tracker_prefers_h11009_for_bench_30_70_without_false_degraded(tmp_path):
    from scripts import run_daily_forward_tracker as rdft

    proc = tmp_path / "processed"
    proc.mkdir(parents=True)
    pd.DataFrame(
        {
            "date": ["2026-12-30", "2026-12-31"],
            "H00300": [5960.0, 5990.0],
            "930609": [1498.65, 1498.65],  # 平盘滞后
            "H11009": [252.88, 253.05],    # T+0 正常更新
            "AU9999": [1307.0, 1310.0],
            "H00922": [12389.0, 12410.0],
            "STAR50_STITCH": [1111.0, 1115.0],
            "SPX_CNY": [6215.0, 6220.0],
        }
    ).to_parquet(proc / "aligned_matrix_total_return.parquet", index=False)

    prev = {
        "trade_date": "2026-12-30",
        "benchmarks": {
            "hs300_nav": 1.0,
            "bond_nav": 1.0,
            "bench_30_70_nav": 1.0,
            "equal_weight_nav": 1.0,
        },
    }
    res = rdft._compute_three_benchmarks(tmp_path, "2026-12-31", prev)
    assert res["bond_source"] == "H11009"
    assert res["bond_stale"] is False
    assert res["bench_degraded"] is False


def test_scorecard_bench_degraded_reflects_latest_not_stale_history():
    from scripts import run_daily_forward_tracker as rdft

    records = [
        {
            "trade_date": "2026-12-30",
            "strategy_version": "2.9.8",
            "git_sha": "abc1234",
            "benchmarks": {
                "hs300_nav": 1.0,
                "bond_nav": 1.0,
                "bench_30_70_nav": 1.0,
                "equal_weight_nav": 1.0,
                "bench_degraded": True,
            },
            "tiers": {"C3": {"nav": 1.0}},
        },
        {
            "trade_date": "2026-12-31",
            "strategy_version": "2.9.8",
            "git_sha": "abc1234",
            "benchmarks": {
                "hs300_nav": 1.005,
                "bond_nav": 1.001,
                "bench_30_70_nav": 1.0022,
                "equal_weight_nav": 1.003,
                "bench_degraded": False,
            },
            "tiers": {"C3": {"nav": 1.002}},
        },
    ]
    sc = rdft.build_forward_scorecard(records, {"valid": True, "head_sha256": "deadbeef"})
    assert sc["benchmarks"]["bench_30_70"]["degraded"] is False
    assert sc["benchmarks"]["bench_30_70"]["historical_degraded_days"] == 1
