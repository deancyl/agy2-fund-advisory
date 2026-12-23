# -*- coding: utf-8 -*-
"""
AGY2 v2.9.3 全量审计复核修复回归门禁
覆盖：
  1. Dockerfile HEALTHCHECK 与 api_server 免鉴权探针一致性；
  2. .dockerignore 排除巨型构建目录并放行 Dockerfile 全部 data/processed 种子；
  3. lookthrough_analyzer DuckDB 单连接关闭、等值 IN 查询与北向缓存；
  4. sqlite_utils WAL / busy_timeout / 二级索引幂等创建（隔离目录）；
  5. runtime_paths.atomic_write_json 并发写盘无损坏无残留 .tmp；
  6. runtime_paths.call_with_timeout 硬超时不阻塞主线程；
  7. pyproject.toml、openapi_v1.json 与 api_server.py 版本号一致性。
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY2_DIR = ROOT_DIR / "AGY2_FundAdvisory"
for p in (str(AGY2_DIR), str(ROOT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)


def test_dockerfile_healthcheck_and_dockerignore_alignment():
    dockerfile = (ROOT_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "/api/v1/health" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "/api/v1/lakehouse/status" not in dockerfile.split("HEALTHCHECK", 1)[1].split("CMD [", 1)[0]

    dockerignore = [
        ln.strip()
        for ln in (ROOT_DIR / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    for must_exclude in ("desktop", "mobile", "build", "李大霄", "src", "wind_cli.py", "data/processed/*"):
        assert must_exclude in dockerignore, f"Missing in .dockerignore: {must_exclude}"

    for seed in (
        "!data/processed/aligned_matrix_total_return.parquet",
        "!data/processed/market_elite_nav_matrix.parquet",
        "!data/processed/market_elite_meta.parquet",
        "!data/processed/market_elite_sync_status.json",
    ):
        assert seed in dockerignore, f"Seed whitelisted missing in .dockerignore: {seed}"


def test_sqlite_utils_wal_timeout_and_indexes(tmp_path):
    from sqlite_utils import ensure_evolution_indexes, ensure_portfolio_indexes, sqlite_session

    p_db = tmp_path / "portfolio_state.db"
    with sqlite_session(p_db) as conn:
        jm = conn.execute("PRAGMA journal_mode;").fetchone()[0].lower()
        bt = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
        assert jm == "wal"
        assert bt >= 5000
        conn.execute("CREATE TABLE holding_batches (batch_id TEXT PRIMARY KEY, fund_code TEXT)")
        conn.execute(
            "CREATE TABLE pending_orders (order_id TEXT PRIMARY KEY, fund_code TEXT, status TEXT, effective_trade_date TEXT)"
        )
        conn.execute("CREATE TABLE portfolio_snapshots (id INTEGER PRIMARY KEY, created_at TEXT)")
        conn.execute("CREATE TABLE next_day_plans (plan_id TEXT PRIMARY KEY, target_date TEXT)")
        ensure_portfolio_indexes(conn)
        # Idempotent second pass
        ensure_portfolio_indexes(conn)
        idxs = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        assert "idx_holding_batches_fund_code" in idxs
        assert "idx_pending_orders_fund_status" in idxs
        assert "idx_pending_orders_eff_date" in idxs

    e_db = tmp_path / "evolution.db"
    with sqlite_session(e_db) as conn:
        conn.execute("CREATE TABLE trials (trial_id INTEGER PRIMARY KEY, ast_hash TEXT, status TEXT, island TEXT)")
        ensure_evolution_indexes(conn)
        idxs = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        assert "idx_trials_ast_hash" in idxs
        assert "idx_trials_status_island" in idxs


def test_atomic_write_json_concurrent_safety(tmp_path):
    import runtime_paths

    target = tmp_path / "concurrent.json"
    errors = []

    def _writer(i: int):
        try:
            for j in range(10):
                runtime_paths.atomic_write_json(target, {"worker": i, "seq": j, "payload": "ok" * 20})
        except Exception as exc:
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(_writer, range(6)))

    assert not errors
    data = json.loads(target.read_text(encoding="utf-8"))
    assert "worker" in data and "seq" in data
    leftovers = list(tmp_path.glob("*.tmp"))
    assert not leftovers


def test_call_with_timeout_enforces_deadline():
    import runtime_paths

    t0 = time.monotonic()
    with pytest.raises(TimeoutError):
        runtime_paths.call_with_timeout(lambda: time.sleep(2.0), timeout_sec=0.15, label="slow_mock")
    elapsed = time.monotonic() - t0
    assert elapsed < 0.8

    assert runtime_paths.call_with_timeout(lambda: 42, timeout_sec=1.0, label="fast_mock") == 42


def test_lookthrough_duckdb_uses_context_and_no_leading_wildcard():
    src = (AGY2_DIR / "lookthrough_analyzer.py").read_text(encoding="utf-8")
    assert "with duckdb.connect(str(db_p), read_only=True) as conn:" in src
    assert "WHERE [基金代码] IN (?, ?)" in src
    assert "LIKE ?" not in src or "[基金代码] LIKE ?" not in src
    assert "_get_northbound_avg_flow" in src


def test_version_alignment_and_config_cleanup():
    import api_server

    app_ver = api_server.app.version
    pyp = (ROOT_DIR / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', pyp, re.M)
    assert m and m.group(1) == app_ver
    assert "app_gui:main" not in pyp
    assert not (ROOT_DIR / "pytest.ini").exists()

    req_api = (ROOT_DIR / "requirements-api.txt").read_text(encoding="utf-8")
    assert "orjson" not in req_api

    for rel in ("docs/openapi_v1.json", "AGY2_FundAdvisory/docs/openapi_v1.json"):
        doc = json.loads((ROOT_DIR / rel).read_text(encoding="utf-8"))
        assert doc["info"]["version"] == app_ver
