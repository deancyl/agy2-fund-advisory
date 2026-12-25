"""v2.9.4 Batch 2 多账本安全保护、跨账本只读合并总览与批量分账导入回归测试（纯合成数据，零私有持仓）。"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from AGY2_FundAdvisory import api_server, ledger_backup_vault, multi_ledger_manager


@pytest.fixture
def isolated_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    work_dir = tmp_path / "ws"
    work_dir.mkdir(parents=True, exist_ok=True)
    backup_dir = work_dir / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)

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

    client = TestClient(api_server.app)
    yield client, mlm, work_dir

    monkeypatch.setattr(multi_ledger_manager.MultiLedgerManager, "_instance", None)
    monkeypatch.setattr(multi_ledger_manager.MultiLedgerManager, "_recently_created_lids", set())


def test_ledger_with_test_name_never_silently_deleted_after_45s(isolated_api):
    _client, mlm, work_dir = isolated_api

    # 1. 创建一个名称含「测试」「压力测试」「apptest」的实盘账本，以及一个 id 以 test_ 开头的用户账本
    old_ts = (datetime.now() - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")
    keep_ids = []
    for idx, (lid, lname) in enumerate([
        ("live_user_keep_1", "实盘测试账本"),
        ("live_user_keep_2", "压力测试实盘组合"),
        ("test_custom_keep_3", "apptest 家庭长持"),
    ]):
        f_rel = f"data/ledgers/{lid}.json"
        f_abs = work_dir / f_rel
        f_abs.parent.mkdir(parents=True, exist_ok=True)
        f_abs.write_text(json.dumps({"holdings": [], "available_cash": 100.0 * (idx + 1)}, ensure_ascii=False), encoding="utf-8")
        data = mlm._read_index()
        data["ledgers"].append({
            "id": lid,
            "name": lname,
            "type": "live",
            "file": f_rel,
            "db_file": f"data/ledgers/{lid}.db",
            "created_at": old_ts,
            "updated_at": old_ts,
        })
        mlm._write_index(data)
        keep_ids.append(lid)

    # 2. 创建一个显式携带 is_ephemeral_test=True 的内部沙盒临时账本
    eph_id = "eph_temp_001"
    eph_rel = f"data/ledgers/{eph_id}.json"
    eph_abs = work_dir / eph_rel
    eph_abs.write_text(json.dumps({"holdings": [], "available_cash": 0.0}), encoding="utf-8")
    data = mlm._read_index()
    data["ledgers"].append({
        "id": eph_id,
        "name": "内部临时沙盒",
        "type": "sandbox",
        "is_ephemeral_test": True,
        "file": eph_rel,
        "db_file": f"data/ledgers/{eph_id}.db",
        "created_at": old_ts,
        "updated_at": old_ts,
    })
    mlm._write_index(data)

    # 清空最近创建集合，重新初始化索引
    multi_ledger_manager.MultiLedgerManager._recently_created_lids.clear()
    mlm2 = multi_ledger_manager.MultiLedgerManager(workspace_root=work_dir)
    remaining_ids = {l["id"] for l in mlm2.list_ledgers()}

    # 所有用户实盘账本（哪怕名字含测试/压力测试/apptest/test_前缀）必须全部保留且 JSON 存在
    for lid in keep_ids:
        assert lid in remaining_ids, f"用户账本 {lid} 不应被静默删除"
        assert (work_dir / f"data/ledgers/{lid}.json").exists()

    # 显式标记 is_ephemeral_test=True 的临时账本被清理
    assert eph_id not in remaining_ids
    assert not eph_abs.exists()


def test_commit_batch_accounts_and_consolidated_readonly_overview(isolated_api):
    client, mlm, work_dir = isolated_api

    # 1. 批量分账提交 2 个实盘账户（含跨户重复基金 005561 与同基 A/C 双持 000216 + 000217）
    payload = {
        "mode": "overwrite",
        "default_holding_days": 45,
        "accounts": [
            {
                "account_name": "稳健账户",
                "available_cash": 1200.5,
                "items": [
                    {
                        "fund_code": "005561",
                        "fund_name": "创金合信中证红利低波动指数A",
                        "market_value": 5000.0,
                        "shares": 2500.0,
                        "cost_price": 1.8,
                        "current_nav": 2.0,
                        "floating_pnl": 500.0,
                    },
                    {
                        "fund_code": "000216",
                        "fund_name": "华安黄金ETF联接A",
                        "market_value": 2000.0,
                        "shares": 1000.0,
                        "cost_price": 1.9,
                        "current_nav": 2.0,
                        "floating_pnl": 100.0,
                    },
                ],
            },
            {
                "account_name": "进攻账户",
                "available_cash": 300.0,
                "items": [
                    {
                        "fund_code": "005561",
                        "fund_name": "创金合信中证红利低波动指数A",
                        "market_value": 3000.0,
                        "shares": 1500.0,
                        "cost_price": 2.0,
                        "current_nav": 2.0,
                        "floating_pnl": 0.0,
                    },
                    {
                        "fund_code": "000217",
                        "fund_name": "华安黄金ETF联接C",
                        "market_value": 1500.0,
                        "shares": 750.0,
                        "cost_price": 2.0,
                        "current_nav": 2.0,
                        "floating_pnl": 0.0,
                    },
                ],
            },
        ],
    }

    r_batch = client.post("/api/v1/import/commit_batch_accounts", json=payload)
    assert r_batch.status_code == 200
    d_batch = r_batch.json()
    assert d_batch["applied"] is True
    assert d_batch["committed_accounts"] == 2
    assert d_batch["total_committed_items"] == 4
    assert all(res["created_new"] is True for res in d_batch["results"])
    assert all(res["undo_snapshot_id"] for res in d_batch["results"])

    # 验证 default_holding_days=45 与 available_cash 已正确落盘
    lid1 = d_batch["results"][0]["ledger_id"]
    h1 = client.get(f"/api/v1/holdings?ledger_id={lid1}").json()["items"]
    assert all(row["holding_days"] == 45 for row in h1)

    # 额外建一个沙盒账本（默认不应被 consolidated 聚合）
    sb_id = mlm.create_ledger(name="沙盒演练账本", base_cash=50000.0, ledger_type="sandbox")
    mlm.get_pm(sb_id).import_from_smart_text(
        [{"fund_code": "110020", "fund_name": "易方达沪深300ETF联接A", "market_value": 9999.0, "shares": 9999.0, "cost_price": 1.0}],
        available_cash=50000.0,
        replace_existing=True,
    )
    mlm.get_pm(sb_id).save_state()

    # 记录索引快照，验证 consolidated 严格只读不落盘
    idx_before = (work_dir / "data" / "ledgers_index.json").read_text(encoding="utf-8")

    r_cons = client.get("/api/v1/ledgers/consolidated")
    assert r_cons.status_code == 200
    cons = r_cons.json()
    assert cons["readonly"] is True
    assert cons["ledger_count"] == 2  # 排除 sandbox 与空 main_live
    assert cons["unique_fund_count"] == 3  # 005561, 000216, 000217
    assert abs(cons["total_fund_mv"] - 11500.0) < 0.01
    assert abs(cons["total_available_cash"] - 1500.5) < 0.01
    assert abs(cons["total_equity"] - 13000.5) < 0.01
    assert len(cons["asset_class_breakdown"]) >= 1
    assert len(cons["ledger_breakdown"]) == 2

    # 跨户重复基金：005561（2户合计 8000）
    dup_codes = [d["fund_code"] for d in cons["duplicate_funds"]]
    assert dup_codes == ["005561"]
    assert cons["duplicate_funds"][0]["account_count"] == 2
    assert abs(cons["duplicate_funds"][0]["market_value"] - 8000.0) < 0.01

    # 同基 A+C 双持：华安黄金ETF联接（000216 + 000217）
    assert len(cons["ac_dual_pairs"]) == 1
    pair = cons["ac_dual_pairs"][0]
    assert "000216" in pair["a_codes"]
    assert "000217" in pair["c_codes"]
    assert abs(pair["combined_market_value"] - 3500.0) < 0.01

    # 再次校验索引文件完全未变化
    idx_after = (work_dir / "data" / "ledgers_index.json").read_text(encoding="utf-8")
    assert idx_after == idx_before


def test_ocr_batch_and_single_ocr_enhanced_fields(isolated_api, monkeypatch: pytest.MonkeyPatch):
    client, _mlm, _work_dir = isolated_api

    fake_batch_result = {
        "accounts": [
            {
                "account_name": "海外专户",
                "declared_total_mv": 10000.0,
                "declared_cash": 12.34,
                "in_transit_notes": ["在途 ¥200.00"],
                "items": [
                    {
                        "fund_code": "017641",
                        "fund_name": "摩根标普500指数(QDII)A",
                        "share_class": "A",
                        "market_value": 9950.0,
                        "floating_pnl": 120.0,
                        "is_questionable": False,
                        "match_score": 0.98,
                    }
                ],
                "sum_mv": 9950.0,
                "sum_check_diff": -50.0,
                "sum_check_warning": "差额 -50.00 元",
                "elapsed_ms": 120,
            }
        ],
        "all_items": [
            {
                "fund_code": "017641",
                "fund_name": "摩根标普500指数(QDII)A",
                "share_class": "A",
                "market_value": 9950.0,
                "floating_pnl": 120.0,
                "is_questionable": False,
                "match_score": 0.98,
            }
        ],
        "total_files": 1,
        "total_items": 1,
        "total_elapsed_ms": 120,
    }

    fake_mod = SimpleNamespace(parse_batch_screenshots_ocr=lambda _files: dict(fake_batch_result))
    monkeypatch.setitem(sys.modules, "ocr_importer", fake_mod)

    # 1. 多图批量 OCR 接口契约
    r_batch = client.post(
        "/api/v1/import/ocr_batch",
        files=[("files", ("overseas.png", b"\x89PNG\r\n\x1a\nfake", "image/png"))],
    )
    assert r_batch.status_code == 200
    b = r_batch.json()
    assert b["total_files"] == 1
    assert b["total_items"] == 1
    assert b["accounts"][0]["account_name"] == "海外专户"
    assert b["accounts"][0]["sum_check_diff"] == -50.0
    assert b["accounts"][0]["sum_check_warning"]

    # 2. 单图 OCR 接口向后兼容 + 增强字段透出
    r_single = client.post(
        "/api/v1/import/ocr",
        files={"file": ("overseas.png", b"\x89PNG\r\n\x1a\nfake", "image/png")},
        data={"mode": "preview"},
    )
    assert r_single.status_code == 200
    s = r_single.json()
    assert s["parsed_count"] == 1
    assert len(s["items"]) == 1
    assert s["account_name"] == "海外专户"
    assert s["declared_total_mv"] == 10000.0
    assert s["declared_cash"] == 12.34
    assert s["sum_check_diff"] == -50.0
    assert s["sum_check_warning"]


def test_consolidated_detects_qdii_rmb_ac_dual_pairs(isolated_api):
    """验证 QDII 常见的 A人民币 / C人民币 / 人民币A / 人民币C / C(人民币) 双持识别准确无遗漏。"""
    client, _mlm, _work_dir = isolated_api

    payload = {
        "mode": "overwrite",
        "default_holding_days": 60,
        "accounts": [
            {
                "account_name": "海外账户甲",
                "available_cash": 0.0,
                "items": [
                    {
                        "fund_code": "900101",
                        "fund_name": "合成全球指数(QDII)A",
                        "share_class": "A",
                        "market_value": 2000.0,
                        "shares": 1000.0,
                        "cost_price": 2.0,
                        "current_nav": 2.0,
                    },
                    {
                        "fund_code": "900102",
                        "fund_name": "合成全球指数(QDII)C人民币",
                        "share_class": "A",  # 故意模拟旧账本错误默认标为 A，必须以基金名后缀为准识别为 C
                        "market_value": 1500.0,
                        "shares": 750.0,
                        "cost_price": 2.0,
                        "current_nav": 2.0,
                    },
                ],
            },
            {
                "account_name": "海外账户乙",
                "available_cash": 0.0,
                "items": [
                    {
                        "fund_code": "900201",
                        "fund_name": "合成亚太优选(QDII)人民币A",
                        "market_value": 1200.0,
                        "shares": 600.0,
                        "cost_price": 2.0,
                        "current_nav": 2.0,
                    },
                    {
                        "fund_code": "900202",
                        "fund_name": "合成亚太优选(QDII)C(人民币)",
                        "market_value": 800.0,
                        "shares": 400.0,
                        "cost_price": 2.0,
                        "current_nav": 2.0,
                    },
                ],
            },
        ],
    }

    r_b = client.post("/api/v1/import/commit_batch_accounts", json=payload)
    assert r_b.status_code == 200

    r_cons = client.get("/api/v1/ledgers/consolidated")
    assert r_cons.status_code == 200
    cons = r_cons.json()

    by_code = {h["fund_code"]: h for h in cons["holdings"]}
    assert by_code["900101"]["share_class"] == "A"
    assert by_code["900102"]["share_class"] == "C"
    assert by_code["900201"]["share_class"] == "A"
    assert by_code["900202"]["share_class"] == "C"

    assert len(cons["ac_dual_pairs"]) == 2
    p_by_base = {p["base_name"]: p for p in cons["ac_dual_pairs"]}
    assert p_by_base["合成全球指数(QDII)"]["a_codes"] == ["900101"]
    assert p_by_base["合成全球指数(QDII)"]["c_codes"] == ["900102"]
    assert abs(p_by_base["合成全球指数(QDII)"]["combined_market_value"] - 3500.0) < 0.01
    assert p_by_base["合成亚太优选(QDII)"]["a_codes"] == ["900201"]
    assert p_by_base["合成亚太优选(QDII)"]["c_codes"] == ["900202"]
    assert abs(p_by_base["合成亚太优选(QDII)"]["combined_market_value"] - 2000.0) < 0.01

