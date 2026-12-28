"""v2.9.5 批量持有天数校准 API、持仓历史净值湖仓同步 API、Overview/Rebalance 诊断与导入预设回归测试。"""
from __future__ import annotations

import json
import sqlite3
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from AGY2_FundAdvisory import api_server, holding_age_service, ledger_backup_vault, multi_ledger_manager


@pytest.fixture
def isolated_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """完全隔离工作区、MultiLedgerManager、LedgerBackupVault 与网络行情（零触碰真实账本）。"""
    work_dir = tmp_path / "ws"
    work_dir.mkdir(parents=True, exist_ok=True)
    backup_dir = work_dir / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("AGY2_DATA_DIR", str(work_dir / "data"))
    monkeypatch.chdir(work_dir)
    for mod in {ledger_backup_vault, sys.modules.get("ledger_backup_vault")}:
        if mod is not None:
            monkeypatch.setattr(mod, "BACKUP_ROOT_DIR", backup_dir)
            monkeypatch.setattr(mod, "_resolve_default_path", lambda rel_path: work_dir / rel_path)

    monkeypatch.setattr(multi_ledger_manager.MultiLedgerManager, "_instance", None)
    monkeypatch.setattr(multi_ledger_manager.MultiLedgerManager, "_recently_created_lids", set())
    mlm = multi_ledger_manager.MultiLedgerManager(workspace_root=work_dir)
    monkeypatch.setattr(multi_ledger_manager.MultiLedgerManager, "_instance", mlm)
    monkeypatch.setattr(api_server.MultiLedgerManager, "get_instance", classmethod(lambda cls, workspace_root=None: mlm))
    api_server._invalidate_overview_cache(None)

    # 阻断测试中多余的外网实时行情拉取，确保毫秒级确定性离线运行
    monkeypatch.setattr(api_server, "prefetch_batch_fund_quotes", lambda codes: {})
    monkeypatch.setattr(
        api_server,
        "fetch_realtime_index_quote",
        lambda sym, *args, **kwargs: {"name": sym, "point": 3800.0, "change_pct": 0.2, "is_fallback": True},
    )

    client = TestClient(api_server.app)
    yield client, mlm, work_dir, backup_dir

    api_server._invalidate_overview_cache(None)
    monkeypatch.setattr(multi_ledger_manager.MultiLedgerManager, "_instance", None)
    monkeypatch.setattr(multi_ledger_manager.MultiLedgerManager, "_recently_created_lids", set())


def _seed_live_ledger(
    client: TestClient,
    mlm: Any,
    name: str,
    items: List[Dict[str, Any]],
    *,
    ledger_type: str = "live",
    cash: float = 0.0,
) -> str:
    lid = mlm.create_ledger(name=name, base_cash=cash, ledger_type=ledger_type)
    r = client.post(
        "/api/v1/import/commit",
        json={
            "ledger_id": lid,
            "mode": "overwrite",
            "available_cash": cash,
            "auto_sync_nav": False,
            "items": items,
        },
    )
    assert r.status_code == 200, r.text
    return lid


def test_bulk_holding_days_single_ledger_sqlite_json_and_zero_financial_mutation(isolated_api):
    client, mlm, work_dir, backup_dir = isolated_api
    lid = _seed_live_ledger(
        client,
        mlm,
        "招行实盘主仓",
        [
            {
                "fund_code": "110020",
                "fund_name": "易方达沪深300ETF联接A",
                "shares": 4321.1234,
                "cost_price": 1.2345,
                "current_nav": 1.4567,
                "market_value": 6294.58,
                "holding_days": 2,
            },
            {
                "fund_code": "005561",
                "fund_name": "创金合信中证红利低波动指数A",
                "shares": 2000.0,
                "cost_price": 1.5,
                "current_nav": 1.6,
                "market_value": 3200.0,
                "holding_days": 45,
            },
        ],
    )

    pm_before = mlm.get_pm(lid)
    snap_before = {
        c: (h.shares, h.cost_price, h.cost_basis, h.current_nav, h.market_value, h.floating_pnl)
        for c, h in pm_before.holdings.items()
    }

    # 1. only_under_days=7 仅更新未满7天的 110020，跳过已持 45 天的 005561
    r_cal = client.post(
        "/api/v1/holdings/bulk_holding_days",
        json={
            "ledger_id": lid,
            "only_under_days": 7,
            "holding_days": 365,
        },
    )
    assert r_cal.status_code == 200, r_cal.text
    d = r_cal.json()
    expected_date = (datetime.now().date() - timedelta(days=365)).strftime("%Y-%m-%d")
    assert d["status"] == "ok"
    assert d["updated_ledgers"] == [lid]
    assert d["updated_count"] == 1
    assert d["skipped_count"] == 1
    assert d["applied_holding_days"] == 365
    assert d["applied_confirm_date"] == expected_date
    assert d["backup_created"] is True
    assert any(p.is_dir() and "bulk_holding_days" in p.name for p in backup_dir.iterdir())

    # 2. 校验内存 PortfolioManager 状态与财务字段 0 篡改
    pm_after = mlm.get_pm(lid)
    assert pm_after.holdings["110020"].holding_days == 365
    assert pm_after.holdings["110020"].first_buy_date == expected_date
    assert all(b.safety_lock is False and b.holding_days == 365 for b in pm_after.holdings["110020"].batches)
    assert pm_after.holdings["005561"].holding_days == 45  # 未被覆盖！

    for c, orig in snap_before.items():
        h = pm_after.holdings[c]
        assert (h.shares, h.cost_price, h.cost_basis, h.current_nav, h.market_value, h.floating_pnl) == orig

    # 3. 校验 SQLite (holdings + holding_batches) 与 JSON 镜像双轨一致落盘
    meta = mlm.get_ledger_meta(lid)
    db_path = work_dir / meta["db_file"]
    json_path = work_dir / meta["file"]

    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    cur.execute("SELECT first_buy_date, shares, cost_basis, market_value FROM holdings WHERE fund_code='110020'")
    row_h = cur.fetchone()
    assert row_h[0] == expected_date
    assert abs(row_h[1] - snap_before["110020"][0]) < 1e-9
    assert abs(row_h[2] - snap_before["110020"][2]) < 1e-9
    assert abs(row_h[3] - snap_before["110020"][4]) < 1e-9

    cur.execute("SELECT buy_date, holding_days, safety_lock FROM holding_batches WHERE fund_code='110020'")
    row_b = cur.fetchone()
    conn.close()
    assert row_b == (expected_date, 365, 0)

    json_state = json.loads(json_path.read_text(encoding="utf-8"))
    j_110020 = next(x for x in json_state["holdings"] if x["fund_code"] == "110020")
    assert j_110020["first_buy_date"] == expected_date
    assert j_110020["batches"][0]["holding_days"] == 365
    assert j_110020["batches"][0]["safety_lock"] is False


def test_bulk_holding_days_apply_all_live_confirm_date_and_validation(isolated_api):
    client, mlm, _work_dir, _backup_dir = isolated_api

    lid_a = _seed_live_ledger(
        client,
        mlm,
        "实盘账户A",
        [{"fund_code": "110020", "fund_name": "易方达沪深300ETF联接A", "shares": 1000, "cost_price": 1.0, "current_nav": 1.1, "holding_days": 1}],
        ledger_type="live",
    )
    lid_b = _seed_live_ledger(
        client,
        mlm,
        "实盘账户B",
        [{"fund_code": "011612", "fund_name": "华夏科创50ETF联接A", "shares": 2000, "cost_price": 1.0, "current_nav": 1.2, "holding_days": 3}],
        ledger_type="live",
    )
    lid_sb = _seed_live_ledger(
        client,
        mlm,
        "沙盒账户S",
        [{"fund_code": "000216", "fund_name": "华安黄金ETF联接A", "shares": 500, "cost_price": 1.0, "current_nav": 1.3, "holding_days": 2}],
        ledger_type="sandbox",
    )

    # 1. apply_all_live=True 仅校准 live 账本，绝不碰 sandbox 账本
    target_cdate = (datetime.now().date() - timedelta(days=200)).strftime("%Y-%m-%d")
    r_all = client.post(
        "/api/v1/holdings/bulk_holding_days",
        json={"apply_all_live": True, "confirm_date": target_cdate},
    )
    assert r_all.status_code == 200, r_all.text
    d_all = r_all.json()
    assert set(d_all["updated_ledgers"]) == {lid_a, lid_b}
    assert d_all["updated_count"] == 2
    assert d_all["applied_holding_days"] == 200
    assert d_all["applied_confirm_date"] == target_cdate
    assert d_all["backup_created"] is True

    assert mlm.get_pm(lid_a).holdings["110020"].holding_days == 200
    assert mlm.get_pm(lid_b).holdings["011612"].holding_days == 200
    assert mlm.get_pm(lid_sb).holdings["000216"].holding_days == 2  # sandbox untouched!

    # 2. fund_codes 局部更新
    r_fc = client.post(
        "/api/v1/holdings/bulk_holding_days",
        json={"ledger_id": lid_a, "fund_codes": ["110020"], "holding_days": 3},
    )
    assert r_fc.status_code == 200
    assert mlm.get_pm(lid_a).holdings["110020"].holding_days == 3
    assert mlm.get_pm(lid_a).holdings["110020"].batches[0].safety_lock is True

    # 3. 参数边界校验：负数 / >36500 / 错误日期 / 缺参 / 不存在账本
    assert client.post("/api/v1/holdings/bulk_holding_days", json={"ledger_id": lid_a, "holding_days": -1}).status_code == 400
    assert client.post("/api/v1/holdings/bulk_holding_days", json={"ledger_id": lid_a, "holding_days": 36501}).status_code == 400
    assert client.post("/api/v1/holdings/bulk_holding_days", json={"ledger_id": lid_a, "confirm_date": "2025/99/99"}).status_code == 400
    assert client.post("/api/v1/holdings/bulk_holding_days", json={"ledger_id": lid_a}).status_code == 400
    assert client.post("/api/v1/holdings/bulk_holding_days", json={"ledger_id": "nonexistent_lid", "holding_days": 30}).status_code == 404


def test_rebalance_unlock_from_zero_sells_to_real_sells_and_overview_cache_invalidation(isolated_api, monkeypatch: pytest.MonkeyPatch):
    client, mlm, _work_dir, _backup_dir = isolated_api

    # 模拟真实场景：纯权益集中持仓（全未满7天，模拟截图导入默认2天）
    lid = _seed_live_ledger(
        client,
        mlm,
        "全锁死解锁验证",
        [
            {
                "fund_code": "011612",
                "fund_name": "华夏科创50ETF联接A",
                "shares": 50000.0,
                "cost_price": 1.0,
                "current_nav": 1.0,
                "market_value": 50000.0,
                "holding_days": 2,
            },
            {
                "fund_code": "110020",
                "fund_name": "易方达沪深300ETF联接A",
                "shares": 30000.0,
                "cost_price": 1.0,
                "current_nav": 1.0,
                "market_value": 30000.0,
                "holding_days": 2,
            },
            {
                "fund_code": "005561",
                "fund_name": "创金合信中证红利低波动指数A",
                "shares": 20000.0,
                "cost_price": 1.0,
                "current_nav": 1.0,
                "market_value": 20000.0,
                "holding_days": 1,
            },
        ],
        cash=0.0,
    )

    # 注入轻量快照，避免依赖外网/大盘重算
    fake_snap = {"date": "2026-12-25", "hs300_point": 3900.0, "erp_pct": 5.0}
    monkeypatch.setattr(
        api_server,
        "_get_active_context",
        lambda req_lid=None: (mlm, req_lid or lid, mlm.get_pm(req_lid or lid), fake_snap),
    )

    # 1. 校准前：overview 缓存写入 under_7d_count=3, all_under_7d_placeholder=True
    ov1 = client.get(f"/api/v1/overview?ledger_id={lid}").json()
    assert ov1["data_health"]["under_7d_count"] == 3
    assert ov1["data_health"]["all_under_7d_placeholder"] is True

    # 2. 校准前：rebalance 在 C1 保守档下本应大幅卖权益补债，但被7天锁全部拦截 -> 0 笔真实卖单 + holding_age_advisory 命中
    reb1 = client.get(f"/api/v1/rebalance?ledger_id={lid}&tier=C1&target_source=ledger_smooth").json()
    adv1 = reb1.get("holding_age_advisory")
    assert adv1 is not None
    assert adv1["under_7d_count"] == 3
    assert adv1["total_holdings"] == 3
    assert adv1["all_under_7d_placeholder"] is True
    assert adv1["blocked_sell_count"] >= 1
    assert "校准" in adv1["suggested_action"]

    sell_orders_before = [
        it
        for grp in ("tail_sweep", "c_replace", "core_trades")
        for it in (reb1.get(grp, {}).get("items") or [])
        if float(it.get("diff_amount") or 0.0) < -1e-4
    ]
    assert len(sell_orders_before) == 0, f"全 <7 天时严禁出现可执行卖单，实际: {sell_orders_before}"

    # 3. 一键批量校准为满 1 年（365天）
    r_bulk = client.post(
        "/api/v1/holdings/bulk_holding_days",
        json={"ledger_id": lid, "holding_days": 365},
    )
    assert r_bulk.status_code == 200
    assert r_bulk.json()["updated_count"] == 3

    # 4. 不传 force=true，立即再查 overview -> 必须命中缓存失效，立刻变为 under_7d_count=0！
    ov2 = client.get(f"/api/v1/overview?ledger_id={lid}").json()
    assert ov2["data_health"]["under_7d_count"] == 0
    assert ov2["data_health"]["all_under_7d_placeholder"] is False

    # 5. 再查 rebalance -> 解锁真实卖单，且 holding_age_advisory 清除！
    reb2 = client.get(f"/api/v1/rebalance?ledger_id={lid}&tier=C1&target_source=ledger_smooth").json()
    assert reb2.get("holding_age_advisory") is None
    sell_orders_after = [
        it
        for grp in ("tail_sweep", "c_replace", "core_trades")
        for it in (reb2.get(grp, {}).get("items") or [])
        if float(it.get("diff_amount") or 0.0) < -1e-4
    ]
    assert len(sell_orders_after) >= 1, "校准满 365 天后应解锁真实减仓/调仓卖单"


def test_overview_data_health_and_sync_holdings_nav_with_mocked_lakehouse(isolated_api, monkeypatch: pytest.MonkeyPatch):
    client, mlm, _work_dir, _backup_dir = isolated_api

    lid1 = _seed_live_ledger(
        client,
        mlm,
        "湖仓覆盖实盘1",
        [
            {"fund_code": "110020", "fund_name": "易方达沪深300ETF联接A", "shares": 1000, "cost_price": 1.0, "current_nav": 1.1, "holding_days": 2},
            {"fund_code": "019999", "fund_name": "测试外部持仓基金A", "shares": 1000, "cost_price": 1.0, "current_nav": 1.2, "holding_days": 2},
            {"fund_code": "018888", "fund_name": "测试外部持仓基金B", "shares": 1000, "cost_price": 1.0, "current_nav": 1.3, "holding_days": 2},
        ],
    )
    lid2 = _seed_live_ledger(
        client,
        mlm,
        "湖仓覆盖实盘2",
        [
            {"fund_code": "017777", "fund_name": "测试外部持仓基金C", "shares": 1000, "cost_price": 1.0, "current_nav": 1.0, "holding_days": 60},
        ],
    )

    fake_snap = {"date": "2026-12-25", "hs300_point": 3900.0, "erp_pct": 5.0}
    monkeypatch.setattr(
        api_server,
        "_get_active_context",
        lambda req_lid=None: (mlm, req_lid or lid1, mlm.get_pm(req_lid or lid1), fake_snap),
    )

    sync_calls: List[Dict[str, Any]] = []
    synced_state = {"done": False}

    fake_uhl = types.ModuleType("user_holdings_lakehouse")

    def _fake_get_cov(fund_codes, *, data_dir=None):
        norm = [str(c).strip().zfill(6) for c in fund_codes]
        elite_hits = sum(1 for c in norm if c == "110020")
        ext_hits = sum(1 for c in norm if c in ("019999", "018888", "017777")) if synced_state["done"] else (1 if "019999" in norm else 0)
        missing = [] if synced_state["done"] else [c for c in norm if c not in ("110020", "019999")]
        tot = max(len(norm), 1)
        return {
            "total_codes": len(norm),
            "elite_hit_count": elite_hits,
            "extension_hit_count": ext_hits,
            "unified_hit_count": elite_hits + ext_hits,
            "missing_codes": missing,
            "elite_coverage_pct": round(elite_hits / tot * 100.0, 1),
            "unified_coverage_pct": round((elite_hits + ext_hits) / tot * 100.0, 1),
        }

    def _fake_sync(fund_codes, *, data_dir=None, force=False, max_workers=8, timeout_sec=12.0):
        codes_list = list(fund_codes)
        sync_calls.append({"codes": codes_list, "force": force})
        synced_state["done"] = True
        return {
            "status": "updated",
            "requested_count": len(codes_list),
            "already_in_elite_count": 1 if "110020" in codes_list else 0,
            "synced_count": max(0, len(codes_list) - (1 if "110020" in codes_list else 0)),
            "failed_codes": [],
            "coverage_before_pct": 66.7,
            "coverage_after_pct": 100.0,
            "elite_coverage_pct": 33.3,
            "latest_date": "2026-12-25",
            "elapsed_sec": 0.12,
        }

    def _fake_collect(*, data_dir=None):
        return ["110020", "019999", "018888", "017777"]

    fake_uhl.get_unified_nav_coverage = _fake_get_cov
    fake_uhl.sync_user_holdings_nav_matrix = _fake_sync
    fake_uhl.collect_all_live_ledger_codes = _fake_collect
    monkeypatch.setitem(sys.modules, "user_holdings_lakehouse", fake_uhl)

    # 1. Overview data_health 暴露完整统一覆盖率 + 精英池覆盖率 + 缺口代码 + 未满7天诊断
    ov1 = client.get(f"/api/v1/overview?ledger_id={lid1}").json()
    dh1 = ov1["data_health"]
    assert dh1["lakehouse_coverage_pct"] == 66.7
    assert dh1["elite_coverage_pct"] == 33.3
    assert dh1["user_holdings_nav_count"] == 1
    assert dh1["missing_nav_codes"] == ["018888"]
    assert dh1["under_7d_count"] == 3
    assert dh1["all_under_7d_placeholder"] is True
    assert ov1["data_freshness"]["lakehouse_coverage_pct"] == 66.7

    # 2. 调用 POST /api/v1/lakehouse/sync_holdings_nav (all_live_ledgers=True)
    r_sync = client.post(
        "/api/v1/lakehouse/sync_holdings_nav",
        json={"all_live_ledgers": True, "force": True},
    )
    assert r_sync.status_code == 200, r_sync.text
    d_sync = r_sync.json()
    assert d_sync["status"] == "updated"
    assert d_sync["coverage_after_pct"] == 100.0
    assert set(d_sync["ledger_ids"]) == {lid1, lid2}
    assert set(sync_calls[-1]["codes"]) == {"110020", "019999", "018888", "017777"}
    assert sync_calls[-1]["force"] is True

    # 3. 缓存立即失效，再次 GET /api/v1/overview 看到 100% 覆盖率
    ov2 = client.get(f"/api/v1/overview?ledger_id={lid1}").json()
    assert ov2["data_health"]["lakehouse_coverage_pct"] == 100.0
    assert ov2["data_health"]["missing_nav_codes"] == []


def test_import_flow_respects_default_and_per_row_holding_days_and_reconcile(isolated_api):
    client, mlm, _work_dir, _backup_dir = isolated_api

    # 1. /api/v1/import/ocr_batch_commit 别名 + default_holding_days=365 覆盖 OCR 占位 (holding_days_estimated=True)，
    #    同时严格保留用户单行显式修改的 holding_days=15 (holding_days_estimated=False)！
    r_batch = client.post(
        "/api/v1/import/ocr_batch_commit",
        json={
            "mode": "overwrite",
            "default_holding_days": 365,
            "auto_sync_nav": False,
            "accounts": [
                {
                    "account_name": "招行OCR预设验证",
                    "available_cash": 100.0,
                    "items": [
                        {
                            "fund_code": "110020",
                            "fund_name": "易方达沪深300ETF联接A",
                            "shares": 1000.0,
                            "cost_price": 1.0,
                            "current_nav": 1.1,
                            "holding_days": 1,
                            "holding_days_estimated": True,
                        },
                        {
                            "fund_code": "005561",
                            "fund_name": "创金合信中证红利低波动指数A",
                            "shares": 2000.0,
                            "cost_price": 1.0,
                            "current_nav": 1.1,
                            "holding_days": 15,
                            "holding_days_estimated": False,
                        },
                    ],
                }
            ],
        },
    )
    assert r_batch.status_code == 200, r_batch.text
    lid = r_batch.json()["results"][0]["ledger_id"]

    pm = mlm.get_pm(lid)
    assert pm.holdings["110020"].holding_days == 365
    assert pm.holdings["110020"].batches[0].safety_lock is False
    assert pm.holdings["005561"].holding_days == 15
    assert pm.holdings["005561"].batches[0].safety_lock is False

    # 2. merge 模式二次提交修改单行 holding_days=180，绝不静默打回 1 或 3！
    r_merge = client.post(
        "/api/v1/import/commit",
        json={
            "ledger_id": lid,
            "mode": "merge",
            "default_holding_days": 180,
            "auto_sync_nav": False,
            "items": [
                {
                    "fund_code": "005561",
                    "fund_name": "创金合信中证红利低波动指数A",
                    "shares": 2000.0,
                    "cost_price": 1.0,
                    "current_nav": 1.1,
                    "holding_days": 3,
                    "holding_days_estimated": True,
                }
            ],
        },
    )
    assert r_merge.status_code == 200
    assert mlm.get_pm(lid).holdings["005561"].holding_days == 180

    # 3. /api/v1/holdings/reconcile 尊重 default_holding_days 与 per-row holding_days
    r_rec = client.post(
        "/api/v1/holdings/reconcile",
        json={
            "ledger_id": lid,
            "dry_run": False,
            "default_holding_days": 180,
            "updates": [
                {
                    "fund_code": "000216",
                    "fund_name": "华安黄金ETF联接A",
                    "shares": 500.0,
                    "cost_price": 2.0,
                    "current_nav": 2.1,
                },
                {
                    "fund_code": "011612",
                    "fund_name": "华夏科创50ETF联接A",
                    "shares": 800.0,
                    "cost_price": 1.0,
                    "current_nav": 1.05,
                    "holding_days": 30,
                },
            ],
        },
    )
    assert r_rec.status_code == 200
    pm2 = mlm.get_pm(lid)
    assert pm2.holdings["000216"].holding_days == 180
    assert pm2.holdings["011612"].holding_days == 30
