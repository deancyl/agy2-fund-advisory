# -*- coding: utf-8 -*-
"""
AGY2 统一 SQLite 连接与索引管理模块 (sqlite_utils.py)
===================================================
零业务依赖底层工具：
- 统一启用 busy_timeout=5000 与非内存/非只读库的 WAL + synchronous=NORMAL；
- 提供 sqlite_session 上下文管理器，保证 commit/rollback 与 finally close()；
- 幂等创建 portfolio_state.db 与 evolution.db 高频查询二级索引（绝不修改表结构或业务行）。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Union


def connect_sqlite(
    db_path: Union[str, Path],
    readonly: bool = False,
    timeout: float = 5.0,
) -> sqlite3.Connection:
    """建立带 WAL 与 busy_timeout 保护的 SQLite 连接。"""
    raw = str(db_path)
    is_memory = raw == ":memory:" or raw.startswith("file::memory:")
    if readonly and not is_memory:
        uri_path = Path(raw).resolve().as_posix()
        conn = sqlite3.connect(f"file:{uri_path}?mode=ro", uri=True, timeout=timeout)
    else:
        conn = sqlite3.connect(raw, timeout=timeout)
    try:
        conn.execute(f"PRAGMA busy_timeout={int(max(1000.0, timeout * 1000.0))}")
        if not is_memory and not readonly:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.Error:
        pass
    return conn


@contextmanager
def sqlite_session(
    db_path: Union[str, Path],
    readonly: bool = False,
    timeout: float = 5.0,
) -> Iterator[sqlite3.Connection]:
    """SQLite 事务会话上下文管理器：自动提交/回滚并在退出时必定关闭连接。"""
    conn = connect_sqlite(db_path, readonly=readonly, timeout=timeout)
    try:
        yield conn
        if not readonly:
            conn.commit()
    except Exception:
        if not readonly:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        raise
    finally:
        conn.close()


def ensure_portfolio_indexes(conn: sqlite3.Connection) -> None:
    """幂等创建 portfolio_state.db 高频查询二级索引。"""
    stmts = (
        "CREATE INDEX IF NOT EXISTS idx_holding_batches_fund_code ON holding_batches(fund_code)",
        "CREATE INDEX IF NOT EXISTS idx_pending_orders_fund_status ON pending_orders(fund_code, status)",
        "CREATE INDEX IF NOT EXISTS idx_pending_orders_eff_date ON pending_orders(effective_trade_date)",
        "CREATE INDEX IF NOT EXISTS idx_portfolio_snapshots_created_at ON portfolio_snapshots(created_at)",
        "CREATE INDEX IF NOT EXISTS idx_next_day_plans_target_date ON next_day_plans(target_date)",
    )
    for sql in stmts:
        try:
            conn.execute(sql)
        except sqlite3.Error:
            pass


def ensure_evolution_indexes(conn: sqlite3.Connection) -> None:
    """幂等创建 evolution.db 只读检索加速二级索引（不改动只读裁判模块或数据）。"""
    stmts = (
        "CREATE INDEX IF NOT EXISTS idx_trials_ast_hash ON trials(ast_hash)",
        "CREATE INDEX IF NOT EXISTS idx_trials_status_island ON trials(status, island)",
    )
    for sql in stmts:
        try:
            conn.execute(sql)
        except sqlite3.Error:
            pass
