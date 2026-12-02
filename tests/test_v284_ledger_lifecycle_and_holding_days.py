"""v2.8.4 快捷账本全生命周期、官方持有期自然日规范、FIFO 批次、批量删除与确定性一键撤销回归测试"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from AGY2_FundAdvisory import api_server, ledger_backup_vault, multi_ledger_manager
from AGY2_FundAdvisory.domain_models import FundHolding, HoldingBatch
from AGY2_FundAdvisory.portfolio_manager import PortfolioManager
from AGY2_FundAdvisory.winrate_engine import WinRateEngine


@pytest.fixture
def isolated_api_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """在独立临时目录隔离 MultiLedgerManager 与 LedgerBackupVault，绝不污染实盘账本。"""
    work_dir = tmp_path / "workspace"
    work_dir.mkdir(parents=True, exist_ok=True)
    backup_dir = work_dir / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)

    # 切工作目录到临时沙盒，并同步隔离两个模块别名，保障实盘账本与备份目录 100% 不受污染
    monkeypatch.chdir(work_dir)
    for mod in {ledger_backup_vault, sys.modules.get("ledger_backup_vault")}:
        if mod is not None:
            monkeypatch.setattr(mod, "BACKUP_ROOT_DIR", backup_dir)
            monkeypatch.setattr(mod, "_resolve_default_path", lambda rel_path: work_dir / rel_path)

    # 重置 MultiLedgerManager 单例
    monkeypatch.setattr(multi_ledger_manager.MultiLedgerManager, "_instance", None)
    mlm = multi_ledger_manager.MultiLedgerManager(workspace_root=work_dir)
    monkeypatch.setattr(multi_ledger_manager.MultiLedgerManager, "_instance", mlm)
    monkeypatch.setattr(api_server.MultiLedgerManager, "get_instance", classmethod(lambda cls, workspace_root=None: mlm))

    client = TestClient(api_server.app)
    yield client, mlm, work_dir

    monkeypatch.setattr(multi_ledger_manager.MultiLedgerManager, "_instance", None)


def test_ledger_full_lifecycle_and_zero_cash_bug(isolated_api_client):
    client, _mlm, _ = isolated_api_client

    # 1. 新建空白账本 initial_cash=0 不得变成 100000
    r_create = client.post("/api/v1/ledgers", json={"name": "2026测试账本", "initial_cash": 0})
    assert r_create.status_code == 200
    d_create = r_create.json()
    lid = d_create["ledger_id"]
    assert d_create["available_cash"] == 0.0

    r_list = client.get("/api/v1/ledgers").json()
    created_meta = next(x for x in r_list["items"] if x["id"] == lid)
    assert created_meta["available_cash"] == 0.0
    assert created_meta["total_equity"] == 0.0
    assert created_meta["is_protected"] is False

    # 2. 重命名 + 改现金
    r_patch = client.patch(f"/api/v1/ledgers/{lid}", json={"name": "2026实盘主仓", "available_cash": 3500.5})
    assert r_patch.status_code == 200
    assert r_patch.json()["name"] == "2026实盘主仓"
    assert r_patch.json()["undo_snapshot_id"]

    r_list2 = client.get("/api/v1/ledgers").json()
    updated_meta = next(x for x in r_list2["items"] if x["id"] == lid)
    assert updated_meta["name"] == "2026实盘主仓"
    assert updated_meta["available_cash"] == 3500.5

    # 3. 克隆账本
    r_clone = client.post(f"/api/v1/ledgers/{lid}/clone", json={"target_name": "模拟沙盒副本"})
    assert r_clone.status_code == 200
    clone_id = r_clone.json()["ledger_id"]
    assert clone_id != lid

    # 4. 受保护主实盘账本禁止删除 (403)
    r_prot = client.delete("/api/v1/ledgers/main_live")
    assert r_prot.status_code == 403

    # 5. 删除新建的普通账本 + 返回撤销快照 ID
    r_del = client.delete(f"/api/v1/ledgers/{clone_id}")
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True
    assert r_del.json()["undo_snapshot_id"]


def test_reconcile_dual_mode_holding_days_fifo_and_no_zero_out(isolated_api_client):
    client, _mlm, _ = isolated_api_client
    lid = client.post("/api/v1/ledgers", json={"name": "双模编辑测试", "initial_cash": 0}).json()["ledger_id"]

    # 1. 按金额 + 盈亏新增持仓，持有 35 个自然日 -> 不得被 _recalculate_totals() 清零！
    r_add = client.post(
        "/api/v1/holdings/reconcile",
        json={
            "ledger_id": lid,
            "dry_run": False,
            "updates": [
                {
                    "fund_code": "011613",
                    "fund_name": "华夏科创50ETF联接C",
                    "mode": "overwrite",
                    "input_mode": "amount",
                    "market_value": 5000.0,
                    "floating_pnl": 500.0,
                    "current_nav": 2.0,
                    "holding_days": 35,
                }
            ],
        },
    )
    assert r_add.status_code == 200
    assert r_add.json()["applied"] is True
    assert r_add.json()["undo_snapshot_id"]

    h1 = client.get(f"/api/v1/holdings?ledger_id={lid}").json()["items"]
    assert len(h1) == 1
    row = h1[0]
    assert row["fund_code"] == "011613"
    assert row["share_class"] == "C"
    assert abs(row["shares"] - 2500.0) < 0.01
    assert abs(row["cost_price"] - 1.8) < 0.001
    assert row["holding_days"] == 35
    assert row["redemption_fee_status"]["fee_rate_pct"] == 0.0
    assert "免赎" in row["redemption_fee_status"]["label"]

    # 2. 同代码追加买入（mode=append，刚买 2 天）-> 保留老批次 35 天免罚份额 + 新增 2 天锁仓份额（FIFO）
    r_append = client.post(
        "/api/v1/holdings/reconcile",
        json={
            "ledger_id": lid,
            "dry_run": False,
            "updates": [
                {
                    "fund_code": "011613",
                    "fund_name": "华夏科创50ETF联接C",
                    "mode": "append",
                    "input_mode": "amount",
                    "market_value": 1000.0,
                    "current_nav": 2.0,
                    "holding_days": 2,
                }
            ],
        },
    )
    assert r_append.status_code == 200
    h2 = client.get(f"/api/v1/holdings?ledger_id={lid}").json()["items"][0]
    assert h2["batches_count"] == 2
    assert abs(h2["shares"] - 3000.0) < 0.01
    assert abs(h2["safe_shares"] - 2500.0) < 0.01
    assert abs(h2["locked_shares"] - 500.0) < 0.01
    assert h2["min_holding_days"] == 2
    assert h2["max_holding_days"] == 35

    # 3. 覆盖校准按份额 + 成本净值 + 持有天数改为 10 天 -> 不得被回滚！
    r_edit = client.post(
        "/api/v1/holdings/reconcile",
        json={
            "ledger_id": lid,
            "dry_run": False,
            "updates": [
                {
                    "fund_code": "011613",
                    "mode": "overwrite",
                    "input_mode": "shares",
                    "shares": 3200.0,
                    "cost_price": 1.75,
                    "current_nav": 2.0,
                    "holding_days": 10,
                }
            ],
        },
    )
    assert r_edit.status_code == 200
    h3 = client.get(f"/api/v1/holdings?ledger_id={lid}").json()["items"][0]
    assert abs(h3["shares"] - 3200.0) < 0.01
    assert abs(h3["cost_price"] - 1.75) < 0.001
    assert h3["holding_days"] == 10
    assert h3["redemption_fee_status"]["fee_rate_pct"] == 0.5


def test_batch_delete_json_sync_and_deterministic_undo(isolated_api_client):
    client, _mlm, _ = isolated_api_client
    lid = client.post("/api/v1/ledgers", json={"name": "批量撤销测试", "initial_cash": 500}).json()["ledger_id"]

    # 写入 3 只持仓（含 2 只 <200 元尾仓）
    r_init = client.post(
        "/api/v1/holdings/reconcile",
        json={
            "ledger_id": lid,
            "dry_run": False,
            "updates": [
                {"fund_code": "110020", "fund_name": "易方达沪深300ETF联接A", "input_mode": "amount", "market_value": 8000, "current_nav": 1.5, "holding_days": 120},
                {"fund_code": "000058", "fund_name": "华夏中小板ETF联接A", "input_mode": "amount", "market_value": 120, "current_nav": 1.2, "holding_days": 45},
                {"fund_code": "005561", "fund_name": "创金合信红利低波A", "input_mode": "amount", "market_value": 150, "current_nav": 2.0, "holding_days": 60},
            ],
        },
    )
    assert r_init.status_code == 200
    assert len(client.get(f"/api/v1/holdings?ledger_id={lid}").json()["items"]) == 3

    # 导出 JSON 备份应完整包含 holding_days 与 batches
    exported = client.get(f"/api/v1/ledger/export?ledger_id={lid}").json()
    assert exported["holdings"]["110020"]["holding_days"] == 120
    assert len(exported["holdings"]["110020"]["batches"]) == 1

    # 批量删除 2 只尾仓，校验原子返回 undo_snapshot_id
    r_bdel = client.post(
        "/api/v1/holdings/batch_delete",
        json={"ledger_id": lid, "fund_codes": ["000058", "005561"]},
    )
    assert r_bdel.status_code == 200
    d_bdel = r_bdel.json()
    assert d_bdel["deleted_count"] == 2
    undo_id = d_bdel["undo_snapshot_id"]
    assert undo_id
    assert len(client.get(f"/api/v1/holdings?ledger_id={lid}").json()["items"]) == 1

    # 点击「撤销」还原快照 -> 3 只持仓 100% 恢复！
    r_undo = client.post("/api/v1/backups/restore", json={"snapshot_id": undo_id})
    assert r_undo.status_code == 200
    assert len(client.get(f"/api/v1/holdings?ledger_id={lid}").json()["items"]) == 3

    # 手动备份 + 中文摘要校验
    r_manual = client.post("/api/v1/backups", json={"reason": "调仓前手动快照"})
    assert r_manual.status_code == 200
    snaps = client.get("/api/v1/backups").json()["snapshots"]
    assert any(s.get("display_reason") == "调仓前手动快照" for s in snaps)

    # JSON 备份回导（空账本导入不得归零）
    lid2 = client.post("/api/v1/ledgers", json={"name": "JSON回导验证", "initial_cash": 0}).json()["ledger_id"]
    r_imp = client.post(
        "/api/v1/ledger/import",
        json={
            "ledger_id": lid2,
            "holdings": exported["holdings"],
            "available_cash": exported["available_cash"],
            "replace_existing": True,
        },
    )
    assert r_imp.status_code == 200
    assert r_imp.json()["holdings_count"] == 3
    imp_rows = client.get(f"/api/v1/holdings?ledger_id={lid2}").json()["items"]
    assert len(imp_rows) == 3
    row_300 = next(x for x in imp_rows if x["fund_code"] == "110020")
    assert row_300["shares"] > 5000
    assert row_300["holding_days"] == 120


def test_holding_days_progression_and_winrate_calendar_fee(tmp_path: Path):
    # 1. 验证真实近期新买（8天前确认，昨日曾处于 1~6 天）不再被永久冻结，必须自动解锁！
    pm = PortfolioManager(
        db_path=str(tmp_path / "p.db"),
        ledger_json_path=str(tmp_path / "p.json"),
    )
    eight_days_ago = (datetime.now().date() - timedelta(days=8)).strftime("%Y-%m-%d")
    pm.holdings["011613"] = FundHolding(
        fund_code="011613",
        fund_name="华夏科创50ETF联接C",
        share_class="C",
        shares=1000.0,
        cost_price=1.0,
        current_nav=1.05,
        first_buy_date=eight_days_ago,
        batches=[
            HoldingBatch(
                batch_id="B_REAL_1",
                buy_date=eight_days_ago,
                shares=1000.0,
                cost_nav=1.0,
                holding_days=3,  # 模拟 5 天前保存时曾为 3 天
                safety_lock=True,
            )
        ],
    )
    pm._recalculate_totals()
    assert pm.holdings["011613"].holding_days == 8
    assert pm.holdings["011613"].batches[0].safety_lock is False

    # 2. 验证 0 天持仓不再触发 `0 or 30` 穿透，且 CSRC 赎回费 5 档准确
    assert api_server._redemption_fee_status(0, "C")["fee_rate_pct"] == 1.5
    assert api_server._redemption_fee_status(6, "A")["fee_rate_pct"] == 1.5
    assert api_server._redemption_fee_status(7, "C")["fee_rate_pct"] == 0.5
    assert api_server._redemption_fee_status(30, "C")["fee_rate_pct"] == 0.0
    assert api_server._redemption_fee_status(365, "A")["fee_rate_pct"] == 0.0

    # 3. 验证 winrate_engine 250 交易日正确折算为 365 自然日计算赎回费（A类 365天=0.05% 而非 250天=0.10%）
    ret_1y = WinRateEngine.compute_friction_adjusted_return(1.0, 1.1, holding_days=250, fund_type="A")
    expected_1y = (1.1 * (1.0 - 0.0005)) / (1.0 * 1.0015) - 1.0
    assert abs(ret_1y - expected_1y) < 1e-6

    # 验证 Student-t 蒙特卡洛日收益截断（绝不出现 -100% 穿透致 NaN/负净值）
    rng = np.random.default_rng(7)
    daily_rets = rng.normal(0.0004, 0.025, size=300)
    nav_series = pd.Series(np.cumprod(1.0 + daily_rets))
    mc = WinRateEngine.monte_carlo_winrate(
        nav_series, holding_days=250, target_annual_return=0.08, n_paths=1500, fund_type="C", seed=42
    )
    assert np.isfinite(mc["cvar_95_annualized"])
    assert mc["cvar_95_annualized"] > -1.0
