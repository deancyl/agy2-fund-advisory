"""
v2.9.4 Batch 4 API 透出、影子基线校准与只读 GET 无写盘副作用单元测试（纯合成数据，零私有持仓）。
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
AGY_DIR = REPO_ROOT / "AGY2_FundAdvisory"
if str(AGY_DIR) not in sys.path:
    sys.path.insert(0, str(AGY_DIR))


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AGY2_DATA_DIR", str(data_dir))
    monkeypatch.delenv("AGY2_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("AGY2_MOBILE_LOCAL", raising=False)

    import multi_ledger_manager as mlm_mod
    import api_server

    mlm_mod.MultiLedgerManager.reset_instance()
    with api_server._OVERVIEW_CACHE_LOCK:
        api_server._OVERVIEW_CACHE.clear()

    # 写入一个纯合成主账本（1只封闭期A类 + 1只C类）
    ledger_path = data_dir / "portfolio_ledger.json"
    ledger_payload = {
        "available_cash": 1234.56,
        "in_transit_cash": 300.0,
        "holdings": {
            "018757": {
                "fund_code": "018757",
                "fund_name": "合成红利30天持有期C",
                "share_class": "C",
                "shares": 1000.0,
                "cost_price": 1.0,
                "current_nav": 1.05,
                "market_value": 1050.0,
                "holding_days": 10,
            },
            "002351": {
                "fund_code": "002351",
                "fund_name": "合成纯债A",
                "share_class": "A",
                "shares": 2000.0,
                "cost_price": 1.0,
                "current_nav": 1.02,
                "market_value": 2040.0,
                "holding_days": 120,
            },
        },
    }
    ledger_path.write_text(json.dumps(ledger_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    yield tmp_path, data_dir, api_server, mlm_mod
    mlm_mod.MultiLedgerManager.reset_instance()


def test_multi_ledger_manager_no_rewrite_on_readonly_init(isolated_env):
    tmp_path, data_dir, _api_server, mlm_mod = isolated_env
    # 首次初始化建索引
    mgr1 = mlm_mod.MultiLedgerManager(workspace_root=data_dir)
    idx_file = mgr1.index_file
    assert idx_file.exists()

    # 将 mtime 人为回拨 10 秒，验证二次只读初始化不会重写磁盘文件
    old_mtime = time.time() - 10.0
    os.utime(idx_file, (old_mtime, old_mtime))
    before_mtime = idx_file.stat().st_mtime

    mlm_mod.MultiLedgerManager(workspace_root=data_dir)
    after_mtime = idx_file.stat().st_mtime
    assert after_mtime == pytest.approx(before_mtime, abs=0.001)


def test_overview_degraded_reason_uses_effective_ref_date(isolated_env):
    _tmp_path, _data_dir, api_server, _mlm_mod = isolated_env
    client = TestClient(api_server.app)

    fake_snap = {
        "date": "2026-12-25",
        "regime": "NEUTRAL",
        "market_verdict": {"short_label": "震荡", "action_tag": "观望"},
        "ten_dim_votes": [{"status": "VALID"} for _ in range(6)],
    }
    fake_pm = MagicMock(
        holdings={"002351": MagicMock(fund_code="002351", fund_name="合成纯债A", shares=2000.0, cost_price=1.0, current_nav=1.02, market_value=2040.0, share_class="A", batches=[])},
        total_equity=3274.56,
        available_cash=1234.56,
        in_transit_cash=0.0,
    )
    fake_pm.calc_portfolio_pnl = MagicMock(return_value={"total_est_pnl": 0.0, "total_est_pnl_pct": 0.0})

    with (
        patch.object(api_server, "_get_active_context", return_value=(MagicMock(), "main_live", fake_pm, fake_snap)),
        patch.object(api_server, "prefetch_batch_fund_quotes", return_value={}),
        patch("market_lakehouse.get_lakehouse_status", return_value={"latest_date": "2026-11-25"}),
        patch("remote_bundle_sync._resolve_latest_completed_trade_date", return_value="2026-12-25"),
    ):
        res = client.get("/api/v1/overview?ledger_id=main_live")

    assert res.status_code == 200
    body = res.json()
    mv = body.get("market_verdict") or {}
    reasons = mv.get("degraded_reasons") or []
    lag_reasons = [r for r in reasons if "滞后" in r]
    assert len(lag_reasons) == 1
    assert "2026-11-25" in lag_reasons[0]
    assert "当前截至 2026-12-25" not in lag_reasons[0]
    assert mv.get("degraded") is True


def test_holdings_and_rebalance_expose_batch2_fields(isolated_env):
    _tmp_path, _data_dir, api_server, _mlm_mod = isolated_env
    client = TestClient(api_server.app)

    fake_reb = {
        "items": [],
        "funding_summary": {
            "available_cash": 1234.56,
            "sell_proceeds_est": 0.0,
            "available_funding_pool": 1234.56,
            "ideal_buy_amount": 0.0,
            "executable_buy_amount": 0.0,
            "funding_gap": 0.0,
            "funding_balanced": True,
        },
        "c_to_a_opportunities": [{"c_code": "018757", "a_code": "018756", "reason": "paused_buy"}],
        "dual_ac_holdings": [{"base_name": "合成纯债", "a_codes": ["002351"], "c_codes": ["002352"]}],
        "locked_holdings_summary": {"locked_count": 1, "locked_amount": 1050.0, "locked_weight_pct": 34.0},
    }

    with (
        patch.object(api_server, "prefetch_batch_fund_quotes", return_value={}),
        patch.object(api_server.StrategyBridge, "generate_ai_rebalance_orders", return_value=fake_reb),
    ):
        r_hold = client.get("/api/v1/holdings?ledger_id=main_live")
        r_reb = client.get("/api/v1/rebalance?ledger_id=main_live&target_source=ledger_smooth")

    assert r_hold.status_code == 200
    h_json = r_hold.json()
    assert "locked_holdings_summary" in h_json
    assert "dual_ac_holdings" in h_json

    assert r_reb.status_code == 200
    rb_json = r_reb.json()
    assert rb_json.get("c_to_a_opportunities") == fake_reb["c_to_a_opportunities"]
    assert rb_json.get("dual_ac_holdings") == fake_reb["dual_ac_holdings"]
    assert rb_json.get("locked_holdings_summary") == fake_reb["locked_holdings_summary"]


def test_shadow_freeze_passes_pm_cash_and_quotes(isolated_env):
    tmp_path, _data_dir, api_server, _mlm_mod = isolated_env
    client = TestClient(api_server.app)

    fake_holdings = {
        "018757": MagicMock(fund_code="018757", fund_name="合成红利30天持有期C", shares=1000.0, current_nav=1.05),
        "002351": MagicMock(fund_code="002351", fund_name="合成纯债A", shares=2000.0, current_nav=1.02),
    }
    fake_pm = MagicMock(holdings=fake_holdings, available_cash=1234.56, in_transit_cash=300.0)
    fake_quotes = {"002351": {"dwjz": 1.025}}
    mock_freeze = MagicMock(return_value=tmp_path / "shadow_baseline_main_live.json")

    with (
        patch.object(api_server, "_get_active_context", return_value=(MagicMock(), "main_live", fake_pm, {})),
        patch.object(api_server, "prefetch_batch_fund_quotes", return_value=fake_quotes),
        patch.object(api_server.shadow_portfolio_tracker, "freeze_shadow_baseline", mock_freeze),
        patch.object(
            api_server.shadow_portfolio_tracker,
            "get_shadow_baseline",
            return_value={
                "baseline_name": "测试冻结",
                "frozen_date": "2026-12-25",
                "frozen_timestamp": "2026-12-25 15:00:00",
                "holdings_count": 2,
                "initial_total_market_value": 3090.0,
            },
        ),
    ):
        res = client.post("/api/v1/shadow/freeze", json={"ledger_id": "main_live", "baseline_name": "测试冻结"})

    assert res.status_code == 200
    assert res.json().get("frozen") is True
    assert mock_freeze.call_count == 1
    kwargs = mock_freeze.call_args.kwargs
    assert kwargs.get("pm") is fake_pm
    assert kwargs.get("available_cash") == pytest.approx(1234.56)
    assert kwargs.get("in_transit_cash") == pytest.approx(300.0)
    assert kwargs.get("quotes_or_nav_map") == fake_quotes
