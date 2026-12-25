# -*- coding: utf-8 -*-
"""
v2.9.4 Batch 3: 私有持仓四维实证回检 API 集成测试（纯合成数据 + AGY2_DATA_DIR 隔离）。
严禁读取或写入任何真实持仓账本。
"""

import importlib
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY2_DIR = ROOT_DIR / "AGY2_FundAdvisory"
for p in (str(AGY2_DIR), str(ROOT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)


class _DummyQuote:
    def __init__(self, code: str, nav: float):
        self.fund_code = code
        self.official_nav = nav
        self.gsz = nav
        self.dwjz = nav
        self.is_fallback = False
        self.source = "unit_test_mock"


@pytest.fixture()
def isolated_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AGY2_DATA_DIR", str(data_dir))
    monkeypatch.setenv("AGY2_ALLOW_LOCAL_NOAUTH", "1")

    import runtime_paths
    import multi_ledger_manager
    import shadow_portfolio_tracker
    import api_server

    importlib.reload(runtime_paths)
    importlib.reload(multi_ledger_manager)
    importlib.reload(shadow_portfolio_tracker)
    importlib.reload(api_server)

    # 重置 api_server 与 multi_ledger_manager 双方引用的单例，确保隔离目录生效
    multi_ledger_manager.MultiLedgerManager._instance = None
    api_server.MultiLedgerManager._instance = None
    mlm = api_server.MultiLedgerManager.get_instance()

    # 创建一个合成实盘账本（非 demo/sandbox/test 类型）
    live_id = mlm.create_ledger(name="合成实盘A", ledger_type="live", base_cash=5000.0)
    pm_live = mlm.get_pm(live_id)
    pm_live.add_or_update_holding(
        fund_code="000001",
        fund_name="合成稳健混合A",
        shares=1000.0,
        nav=1.25,
        cost_price=1.20,
        holding_days=30,
    )
    pm_live.add_or_update_holding(
        fund_code="002351",
        fund_name="合成纯债A",
        shares=5000.0,
        nav=1.06,
        cost_price=1.05,
        holding_days=60,
    )

    # 再创建一个合成沙盒账本（应被 record_all_live=True 排除）
    demo_id = mlm.create_ledger(name="合成沙盒", ledger_type="sandbox", base_cash=10000.0)
    pm_demo = mlm.get_pm(demo_id)
    pm_demo.add_or_update_holding(
        fund_code="000001",
        fund_name="合成稳健混合A",
        shares=500.0,
        nav=1.25,
        cost_price=1.20,
        holding_days=10,
    )

    if hasattr(mlm, "switch_ledger"):
        mlm.switch_ledger(live_id)

    def _mock_prefetch(codes):
        return {str(c): _DummyQuote(str(c), 1.25 if str(c) == "000001" else 1.06) for c in (codes or [])}

    with patch.object(api_server, "prefetch_batch_fund_quotes", side_effect=_mock_prefetch):
        client = TestClient(api_server.app)
        yield {
            "client": client,
            "data_dir": data_dir,
            "live_id": live_id,
            "demo_id": demo_id,
            "api_server": api_server,
        }


def test_private_snapshot_and_verdict_single_ledger(isolated_api):
    client = isolated_api["client"]
    live_id = isolated_api["live_id"]

    # 1. 空状态先查一次 verdict
    r0 = client.get(f"/api/v1/audit/private_verdict?ledger_id={live_id}&tier=C3")
    assert r0.status_code == 200, r0.text
    v0 = r0.json()
    assert v0["ledger_id"] == live_id
    assert "dim_a_advice_accuracy" in v0
    assert "dim_b_prediction_boundary" in v0
    assert "dim_c_risk_defense" in v0
    assert "dim_d_money_making" in v0
    assert "recent_snapshots" in v0

    # 2. 单账本记录今日快照
    rs = client.post(
        "/api/v1/audit/private_snapshot",
        json={"ledger_id": live_id, "tier": "C3", "record_all_live": False, "force_update_same_day": True},
    )
    assert rs.status_code == 200, rs.text
    snap_res = rs.json()
    assert snap_res["recorded"] is True
    assert snap_res["recorded_count"] == 1
    assert snap_res["quality_gate"] in ("VERIFIED", "DEGRADED", "UNKNOWN")
    assert isinstance(snap_res["recorded_ledgers"], list)
    assert len(snap_res["recorded_ledgers"]) == 1

    # 3. 再次读取 verdict 验证哈希链验真与四维结构
    r1 = client.get(f"/api/v1/audit/private_verdict?ledger_id={live_id}&tier=C3")
    assert r1.status_code == 200, r1.text
    v1 = r1.json()
    assert v1["chain_verified"] is True
    assert v1["total_snapshots"] >= 1
    assert isinstance(v1["head_sha256"], str) and len(v1["head_sha256"]) >= 16
    assert "horizons" in v1["dim_a_advice_accuracy"]
    for hz in ("T+1", "T+5", "T+20"):
        assert hz in v1["dim_a_advice_accuracy"]["horizons"]
    assert "latest_lag_trade_days" in v1["dim_b_prediction_boundary"]
    assert "live_max_drawdown_pct" in v1["dim_c_risk_defense"]
    assert "net_excess_yuan" in v1["dim_d_money_making"]


def test_private_snapshot_record_all_live_excludes_sandbox(isolated_api):
    client = isolated_api["client"]
    live_id = isolated_api["live_id"]
    demo_id = isolated_api["demo_id"]

    rs = client.post(
        "/api/v1/audit/private_snapshot",
        json={"tier": "C3", "record_all_live": True, "force_update_same_day": True},
    )
    assert rs.status_code == 200, rs.text
    body = rs.json()
    assert body["record_all_live"] is True
    assert body["recorded"] is True
    recorded_ids = [str(item.get("ledger_id", "")) for item in body["recorded_ledgers"]]
    assert live_id in recorded_ids
    assert demo_id not in recorded_ids
    assert "combat_29_funds" not in recorded_ids
