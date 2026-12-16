# -*- coding: utf-8 -*-
"""
v2.9.0 Permanent Quantitative Integrity, Anti-Leakage & OOS Black-Box Guardrails
================================================================================
焊死五大永久红线（纳入 ci-quality-gate.yml 与 daily-market-data.yml）：
  1. 全仓递归 AST & 正则静态门禁（shift(-...)、无界 bfill、nan_to_num(nan=1.0)、
     不带主键读 global_indices.parquet、benchmark/selector 随机噪声造假、硬编码假绩效、
     AST 未定义名称防静默 NameError、lakehouse 入库打分严禁引用历史涨幅/星级）。
  2. 全库 Data Hygiene 洁净门禁 + data_hygiene_gate 主键隔离与跳变拦截单测。
  3. 尾段 30% 暴力扰动（×10 / ×0.1）零泄露比特级一致测试（goal_driven_selector & advisory_engine）。
  4. Python <-> Rust 共享 bucket_contract.json 100% 契约同步 & 全栈 universe_mode=index_only 默认值（保留 full_market 诚实偏差提示）。
  5. 前向 OOS 黑匣子防乒乓 7 自然日锁仓、1.50% 惩罚费先扣后 pop、旧轨归档与 SHA256 哈希链 1 字节防篡改门禁。
"""

from __future__ import annotations

import ast
import builtins
import inspect
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Set

import numpy as np
import pandas as pd
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY_DIR = ROOT_DIR / "AGY2_FundAdvisory"
SCRIPTS_DIR = ROOT_DIR / "scripts"
SRC_DIR = ROOT_DIR / "src"

for _p in (str(ROOT_DIR), str(AGY_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


# =============================================================================
# Guardrail 1: Full-Repo Recursive AST & Regex Static Redline Gate
# =============================================================================

def _iter_production_python_files() -> List[Path]:
    files: List[Path] = []
    for base in (AGY_DIR, SCRIPTS_DIR, SRC_DIR):
        if not base.exists():
            continue
        for p in sorted(base.rglob("*.py")):
            parts = set(p.parts)
            if "__pycache__" in parts or "tests" in parts or "archive" in parts:
                continue
            files.append(p)
    return files


def _collect_ast_assigned_names(node: ast.AST) -> Set[str]:
    names: Set[str] = set()
    if isinstance(node, ast.Name):
        names.add(node.id)
    elif isinstance(node, (ast.Tuple, ast.List)):
        for elt in node.elts:
            names.update(_collect_ast_assigned_names(elt))
    elif isinstance(node, ast.Starred):
        names.update(_collect_ast_assigned_names(node.value))
    return names


def _find_undefined_names_in_module(tree: ast.Module) -> List[str]:
    """轻量作用域敏感 AST 检查，捕获缺失 import（如 timedelta）或拼写错误（如 nav_df）等静默 NameError。"""
    builtin_names = set(dir(builtins)) | {
        "__name__", "__file__", "__doc__", "__package__", "__spec__", "__annotations__", "__loader__",
    }

    def _collect_scope_bindings(stmts: List[ast.stmt]) -> Set[str]:
        bound: Set[str] = set()
        for stmt in stmts:
            for sub in ast.walk(stmt):
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if sub is stmt or sub in stmts:
                        bound.add(sub.name)
                    continue
                if isinstance(sub, ast.Import):
                    for alias in sub.names:
                        bound.add(alias.asname or alias.name.split(".")[0])
                elif isinstance(sub, ast.ImportFrom):
                    for alias in sub.names:
                        if alias.name == "*":
                            bound.add("*")
                        else:
                            bound.add(alias.asname or alias.name)
                elif isinstance(sub, ast.Assign):
                    for t in sub.targets:
                        bound.update(_collect_ast_assigned_names(t))
                elif isinstance(sub, ast.AnnAssign):
                    bound.update(_collect_ast_assigned_names(sub.target))
                elif isinstance(sub, ast.AugAssign):
                    bound.update(_collect_ast_assigned_names(sub.target))
                elif isinstance(sub, (ast.For, ast.AsyncFor)):
                    bound.update(_collect_ast_assigned_names(sub.target))
                elif isinstance(sub, (ast.With, ast.AsyncWith)):
                    for item in sub.items:
                        if item.optional_vars is not None:
                            bound.update(_collect_ast_assigned_names(item.optional_vars))
                elif isinstance(sub, ast.ExceptHandler):
                    if sub.name:
                        bound.add(sub.name)
                elif isinstance(sub, ast.NamedExpr):
                    bound.add(sub.target.id)
                elif isinstance(sub, ast.comprehension):
                    bound.update(_collect_ast_assigned_names(sub.target))
                elif isinstance(sub, (ast.Global, ast.Nonlocal)):
                    bound.update(sub.names)
        return bound

    # Collect top-level bindings (including defs inside if/try at module level)
    module_bindings: Set[str] = set(builtin_names)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            # Only collect top-level or conditional top-level defs accurately via parent scan below
            pass

    def _collect_shallow_bindings(stmts: List[ast.stmt]) -> Set[str]:
        b: Set[str] = set()
        for s in stmts:
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                b.add(s.name)
            elif isinstance(s, ast.Import):
                for a in s.names:
                    b.add(a.asname or a.name.split(".")[0])
            elif isinstance(s, ast.ImportFrom):
                for a in s.names:
                    b.add("*" if a.name == "*" else (a.asname or a.name))
            elif isinstance(s, ast.Assign):
                for t in s.targets:
                    b.update(_collect_ast_assigned_names(t))
            elif isinstance(s, ast.AnnAssign):
                b.update(_collect_ast_assigned_names(s.target))
            elif isinstance(s, ast.AugAssign):
                b.update(_collect_ast_assigned_names(s.target))
            elif isinstance(s, (ast.For, ast.AsyncFor)):
                b.update(_collect_ast_assigned_names(s.target))
                b.update(_collect_shallow_bindings(s.body))
                b.update(_collect_shallow_bindings(s.orelse))
            elif isinstance(s, (ast.If, ast.While)):
                b.update(_collect_shallow_bindings(s.body))
                b.update(_collect_shallow_bindings(s.orelse))
            elif isinstance(s, (ast.With, ast.AsyncWith)):
                for item in s.items:
                    if item.optional_vars is not None:
                        b.update(_collect_ast_assigned_names(item.optional_vars))
                b.update(_collect_shallow_bindings(s.body))
            elif isinstance(s, ast.Try):
                b.update(_collect_shallow_bindings(s.body))
                b.update(_collect_shallow_bindings(s.orelse))
                b.update(_collect_shallow_bindings(s.finalbody))
                for h in s.handlers:
                    if h.name:
                        b.add(h.name)
                    b.update(_collect_shallow_bindings(h.body))
            elif isinstance(s, (ast.Global, ast.Nonlocal)):
                b.update(s.names)
        return b

    module_bindings.update(_collect_shallow_bindings(tree.body))
    if "*" in module_bindings:
        return []

    undef: List[str] = []

    def _check_function(fn: ast.AST, outer_scope: Set[str]) -> None:
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return
        local_scope = set(outer_scope)
        args = fn.args
        for a in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
            local_scope.add(a.arg)
        if args.vararg:
            local_scope.add(args.vararg.arg)
        if args.kwarg:
            local_scope.add(args.kwarg.arg)
        local_scope.update(_collect_shallow_bindings(fn.body))
        if "*" in local_scope:
            return

        def _visit_expr(expr: Optional[ast.AST], scope: Set[str]) -> None:
            if expr is None:
                return
            if isinstance(expr, ast.Name) and isinstance(expr.ctx, ast.Load):
                if expr.id not in scope:
                    undef.append(f"{fn.name}:L{getattr(expr, 'lineno', 0)}:{expr.id}")
                return
            if isinstance(expr, ast.Lambda):
                l_scope = set(scope)
                for a in list(expr.args.posonlyargs) + list(expr.args.args) + list(expr.args.kwonlyargs):
                    l_scope.add(a.arg)
                if expr.args.vararg:
                    l_scope.add(expr.args.vararg.arg)
                if expr.args.kwarg:
                    l_scope.add(expr.args.kwarg.arg)
                _visit_expr(expr.body, l_scope)
                return
            if isinstance(expr, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
                c_scope = set(scope)
                for gen in expr.generators:
                    _visit_expr(gen.iter, c_scope)
                    c_scope.update(_collect_ast_assigned_names(gen.target))
                    for if_c in gen.ifs:
                        _visit_expr(if_c, c_scope)
                if isinstance(expr, ast.DictComp):
                    _visit_expr(expr.key, c_scope)
                    _visit_expr(expr.value, c_scope)
                else:
                    _visit_expr(expr.elt, c_scope)
                return
            if isinstance(expr, ast.NamedExpr):
                _visit_expr(expr.value, scope)
                scope.add(expr.target.id)
                return
            for child in ast.iter_child_nodes(expr):
                _visit_expr(child, scope)

        def _visit_stmts(stmts: List[ast.stmt], scope: Set[str]) -> None:
            for st in stmts:
                if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for dec in st.decorator_list:
                        _visit_expr(dec, scope)
                    for d in st.args.defaults:
                        _visit_expr(d, scope)
                    for d in st.args.kw_defaults:
                        _visit_expr(d, scope)
                    _check_function(st, scope)
                elif isinstance(st, ast.ClassDef):
                    for b in st.bases:
                        _visit_expr(b, scope)
                    c_scope = set(scope) | _collect_shallow_bindings(st.body)
                    for sub in st.body:
                        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            _check_function(sub, c_scope)
                elif isinstance(st, ast.AnnAssign):
                    # Skip stringified / postponed type annotations; check target & value only
                    _visit_expr(st.value, scope)
                elif isinstance(st, (ast.For, ast.AsyncFor)):
                    _visit_expr(st.iter, scope)
                    _visit_stmts(st.body, scope)
                    _visit_stmts(st.orelse, scope)
                elif isinstance(st, (ast.If, ast.While)):
                    _visit_expr(st.test, scope)
                    _visit_stmts(st.body, scope)
                    _visit_stmts(st.orelse, scope)
                elif isinstance(st, (ast.With, ast.AsyncWith)):
                    for item in st.items:
                        _visit_expr(item.context_expr, scope)
                    _visit_stmts(st.body, scope)
                elif isinstance(st, ast.Try):
                    _visit_stmts(st.body, scope)
                    for h in st.handlers:
                        if h.type:
                            _visit_expr(h.type, scope)
                        _visit_stmts(h.body, scope)
                    _visit_stmts(st.orelse, scope)
                    _visit_stmts(st.finalbody, scope)
                else:
                    for child in ast.iter_child_nodes(st):
                        _visit_expr(child, scope)

        _visit_stmts(fn.body, local_scope)

    for top in tree.body:
        if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _check_function(top, module_bindings)
        elif isinstance(top, ast.ClassDef):
            cls_scope = set(module_bindings) | _collect_shallow_bindings(top.body)
            for sub in top.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _check_function(sub, cls_scope)
    return undef


def test_g1_full_repo_recursive_ast_and_regex_redlines():
    py_files = _iter_production_python_files()
    assert len(py_files) >= 20, "Expected >= 20 production python files to scan"

    shift_neg_violations: List[str] = []
    unbounded_bfill_violations: List[str] = []
    nan_to_one_violations: List[str] = []

    for fpath in py_files:
        src = fpath.read_text(encoding="utf-8", errors="ignore")
        rel = fpath.relative_to(ROOT_DIR).as_posix()
        tree = ast.parse(src, filename=rel)

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            attr_name = func.attr if isinstance(func, ast.Attribute) else (func.id if isinstance(func, ast.Name) else "")

            # 1a. Zero negative shift(-k) future leakage
            if attr_name == "shift" and node.args:
                arg0 = node.args[0]
                if (
                    isinstance(arg0, ast.UnaryOp)
                    and isinstance(arg0.op, ast.USub)
                    and isinstance(arg0.operand, ast.Constant)
                    and isinstance(arg0.operand.value, (int, float))
                    and arg0.operand.value > 0
                ):
                    shift_neg_violations.append(f"{rel}:L{node.lineno}")

            # 1b. Zero unbounded .bfill() without explicit limit
            if attr_name == "bfill":
                has_limit = bool(node.args) or any(kw.arg == "limit" for kw in node.keywords)
                if not has_limit:
                    unbounded_bfill_violations.append(f"{rel}:L{node.lineno}")

            # 1c. Zero np.nan_to_num(..., nan=1.0) silent distortion
            if attr_name == "nan_to_num":
                for kw in node.keywords:
                    if kw.arg == "nan" and isinstance(kw.value, ast.Constant) and kw.value.value == 1.0:
                        nan_to_one_violations.append(f"{rel}:L{node.lineno}")

    assert not shift_neg_violations, f"Negative shift(-k) future leakage detected: {shift_neg_violations}"
    assert not unbounded_bfill_violations, f"Unbounded .bfill() detected: {unbounded_bfill_violations}"
    assert not nan_to_one_violations, f"nan_to_num(..., nan=1.0) detected: {nan_to_one_violations}"

    # 1d. Zero synthetic random.normal in benchmark.py (when local src/ exists) & goal_driven_selector.py
    for rel_p in ("src/analysis/benchmark.py", "AGY2_FundAdvisory/goal_driven_selector.py"):
        target_p = ROOT_DIR / rel_p
        if rel_p.startswith("src/") and not target_p.is_file():
            continue
        text = target_p.read_text(encoding="utf-8")
        assert not re.search(r"\b(np\.random|rng)\.normal\s*\(", text), f"Synthetic random.normal prohibited in {rel_p}"

    # 1d-2. Verify build_daily_public_bundle macro sync helper matches real data_loader export
    import data_loader as _dl_check
    bundle_src = (SCRIPTS_DIR / "build_daily_public_bundle.py").read_text(encoding="utf-8")
    assert "sync_macro_and_fx_parquet_if_stale" in bundle_src
    assert hasattr(_dl_check, "sync_macro_and_fx_parquet_if_stale")
    assert "sync_macro_bond_and_fx_if_stale" not in bundle_src

    # 1e. Zero bare global_indices.parquet read without index_code / read_single_series_parquet
    advisory_src = (AGY_DIR / "advisory_engine.py").read_text(encoding="utf-8")
    assert "read_single_series_parquet" in advisory_src, "advisory_engine.py must route parquet reads via data_hygiene_gate"
    # Ensure no direct pd.read_parquet(global_path) without filtering inside advisory_engine.py
    assert not re.search(r"pd\.read_parquet\s*\(\s*global_path\s*\)", advisory_src), "Bare pd.read_parquet(global_path) forbidden!"

    # 1f. Zero hardcoded fake metrics & personal hardcoded amounts
    router_rs = (ROOT_DIR / "mobile/agy2-core/src/router.rs").read_text(encoding="utf-8")
    assert '"monthly_win_rate_pct": 62.5' not in router_rs, "Hardcoded monthly_win_rate_pct: 62.5 must remain deleted in router.rs"

    bridge_src = (AGY_DIR / "strategy_bridge.py").read_text(encoding="utf-8")
    assert "11.93" not in bridge_src and "21.31" not in bridge_src, "Hardcoded Trial 29 metrics 11.93/21.31 must remain deleted"
    assert "442.70" not in bridge_src and "962.57" not in bridge_src, "Hardcoded personal amounts 442.70/962.57 must remain deleted"

    app_gui_src = (AGY_DIR / "app_gui.py").read_text(encoding="utf-8")
    assert "442.70" not in app_gui_src and "962.57" not in app_gui_src, "Hardcoded personal amounts 442.70/962.57 must remain deleted from app_gui.py"

    assert '"sharpe": 1.85' not in advisory_src and '"win_rate": 62.5' not in advisory_src, "Hardcoded GP fallback metrics must remain deleted"

    # 1g. AST check: market_lakehouse._score_and_select_bucket_ex_ante must NEVER reference return_1y/2y/3y or star rating
    lh_tree = ast.parse((AGY_DIR / "market_lakehouse.py").read_text(encoding="utf-8"))
    ex_ante_fn = next(
        (n for n in ast.walk(lh_tree) if isinstance(n, ast.FunctionDef) and n.name == "_score_and_select_bucket_ex_ante"),
        None,
    )
    assert ex_ante_fn is not None, "_score_and_select_bucket_ex_ante missing from market_lakehouse.py"
    forbidden_cols = {"return_1y", "return_2y", "return_3y", "max_star", "five_star_cnt"}
    found_forbidden = {
        n.value for n in ast.walk(ex_ante_fn)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in forbidden_cols
    }
    assert not found_forbidden, f"Ex-ante bucket selector referenced lookahead/survivorship cols: {found_forbidden}"

    # 1h. AST undefined-name static check on critical refactored modules (prevents timedelta / nav_df NameError regressions)
    for rel_p in (
        "AGY2_FundAdvisory/data_hygiene_gate.py",
        "AGY2_FundAdvisory/paper_trading_verifier.py",
        "AGY2_FundAdvisory/portfolio_optimizer.py",
        "AGY2_FundAdvisory/goal_driven_selector.py",
        "AGY2_FundAdvisory/forward_audit_logger.py",
        "scripts/run_daily_forward_tracker.py",
    ):
        tree = ast.parse((ROOT_DIR / rel_p).read_text(encoding="utf-8"), filename=rel_p)
        undef = _find_undefined_names_in_module(tree)
        assert not undef, f"AST undefined names detected in {rel_p}: {undef}"


# =============================================================================
# Guardrail 2: Full-Lakehouse Data Hygiene Gate & Gate Unit Tests
# =============================================================================

def test_g2_full_lakehouse_data_hygiene_and_gate_invariants(tmp_path):
    import clean_corrupt_lakehouse_once as cleaner
    import data_hygiene_gate as dhg

    # 2a. Real lakehouse verification MUST pass with zero violations
    report = cleaner.run(ROOT_DIR / "data", verify_only=True)
    assert report["all_clean"] is True, f"Lakehouse hygiene violations found: {report['violations']}"
    assert report["violations"] == []

    # 2a-2. CalendarParser integration MUST work (total_count is @property, never silently swallowed TypeError)
    cn_days = dhg._get_cn_trade_days_set()
    assert cn_days is not None and len(cn_days) > 1000, "CN trading calendar must load via CalendarParser.total_count"
    with pytest.raises(ValueError, match="Non-trading-day"):
        dhg.validate_price_series(
            pd.Series([1.0, 1.01], index=["2026-11-22", "2026-11-23"]),  # 2026-11-22 is Sunday
            asset_kind="index",
            check_cn_calendar=True,
            symbol="TEST_SUN",
        )

    # 2b. Multi-series long table MUST reject reads without id_col & id_val
    gp = ROOT_DIR / "data" / "global" / "global_indices.parquet"
    if gp.is_file():
        with pytest.raises(ValueError, match="Multi-series"):
            dhg.read_single_series_parquet(gp)
        hstech = dhg.read_single_series_parquet(gp, id_col="index_code", id_val="HSTECH")
        assert len(hstech) > 100
        # HSTECH is in the ~3,000-11,000 range, never TWII's ~22,000+ range!
        assert float(hstech.iloc[-1]) < 15000.0

    # 2c. validate_price_series blocks non-positive values and pure_bond >3% spikes
    dates = pd.date_range("2025-01-02", periods=5, freq="B").strftime("%Y-%m-%d")
    with pytest.raises(ValueError, match="(?i)non-positive"):
        dhg.validate_price_series(pd.Series([1.0, 1.01, 0.0, 1.02, 1.03], index=dates), asset_kind="fund", symbol="TEST")
    with pytest.raises(ValueError, match="(?i)exceed|jump"):
        dhg.validate_price_series(pd.Series([1.0, 1.001, 1.06, 1.061, 1.062], index=dates), asset_kind="pure_bond", symbol="BOND")

    # 2d. Real historical whitelisted event (HSTECH 2022-03-16 +22.20%) passes cleanly
    dhg.validate_price_series(
        pd.Series([3472.42, 4243.39], index=["2022-03-15", "2022-03-16"]),
        asset_kind="index",
        symbol="HSTECH",
    )

    # 2e. BenchmarkManager (present in local workspace; src/ is gitignored on CI) refuses random-walk fabrication
    if (SRC_DIR / "analysis" / "benchmark.py").is_file():
        from src.analysis.benchmark import BenchmarkManager
        from src.storage.lakehouse import LakehouseManager
        bm = BenchmarkManager(lakehouse=LakehouseManager(data_dir=tmp_path / "empty_data"))
        bm._resolve_aligned_matrix_path = lambda: None  # simulate offline missing aligned matrix
        with pytest.raises(FileNotFoundError):
            bm.get_or_create_default_benchmark("000300.SH")
        assert not list((tmp_path / "empty_data").rglob("*.parquet")), "BenchmarkManager must NEVER write synthetic parquet noise"


# =============================================================================
# Guardrail 3: Tail-30% Violent Perturbation (x10 / x0.1) Zero-Leakage Test
# =============================================================================

def _build_synthetic_nav_and_meta(n_days: int = 420) -> tuple[pd.DataFrame, pd.DataFrame]:
    dates = pd.bdate_range("2024-01-02", periods=n_days)
    rng = np.random.default_rng(20260901)
    specs = [
        ("110020", "沪深300ETF联接A", "broad_index", "equity", True, 0.0003, 0.011),
        ("000961", "天弘沪深300ETF联接A", "broad_index", "equity", True, 0.00025, 0.0105),
        ("100032", "富国中证红利指数增强A", "dividend_value", "equity", True, 0.0004, 0.009),
        ("007466", "华泰柏瑞中证红利低波ETF联接A", "dividend_value", "equity", True, 0.00045, 0.008),
        ("011612", "华夏科创50ETF联接A", "sector_theme_index", "equity", True, 0.00035, 0.016),
        ("006210", "鹏华丰禄纯债A", "pure_bond", "bond", True, 0.00014, 0.0012),
        ("002910", "易方达中债7-10年国开债A", "pure_bond", "bond", True, 0.00016, 0.0018),
        ("004042", "嘉实超短债A", "short_bond", "bond", True, 0.00010, 0.0005),
        ("000216", "华安黄金易ETF联接A", "commodity_gold", "gold", True, 0.00035, 0.008),
        ("017436", "华宝纳斯达克100联接A", "overseas_qdii", "overseas", True, 0.0005, 0.012),
        ("001234", "测试主动均衡混合A", "active_balanced_equity", "equity", False, 0.0004, 0.013),
    ]
    nav_cols: Dict[str, np.ndarray] = {}
    meta_rows: List[Dict[str, Any]] = []
    for code, name, b10, ac, is_idx, mu, sig in specs:
        rets = rng.normal(mu, sig, size=n_days)
        nav_cols[code] = np.cumprod(1.0 + rets)
        meta_rows.append({
            "fund_code": code,
            "fund_name": name,
            "bucket_10": b10,
            "bucket_label": b10,
            "asset_class": ac,
            "is_index_eligible": is_idx,
            "est_total_operating_fee": 0.25 if is_idx else 1.45,
            "daily_limit_amount": 1e10,
            "purchase_status": "开放申购",
            "real_scale_yi": 50.0,
        })
    return pd.DataFrame(nav_cols, index=dates), pd.DataFrame(meta_rows)


def test_g3_tail_30_violent_perturbation_zero_leakage():
    import advisory_engine as ae
    import goal_driven_selector as gds

    # 3a. goal_driven_selector.solve_goal_driven_portfolio 70/30 strict pre-split on REAL 269-fund lakehouse
    nav_clean, meta_df, _ = gds.load_elite_lakehouse()
    assert nav_clean is not None and meta_df is not None and nav_clean.shape[1] >= 25
    nav_clean = nav_clean.sort_index()
    split_idx = int(len(nav_clean) * 0.70)
    nav_pert = nav_clean.copy()
    for j in range(nav_pert.shape[1]):
        mult = 10.0 if j % 2 == 0 else 0.1
        nav_pert.iloc[split_idx:, j] = nav_pert.iloc[split_idx:, j] * mult

    res_clean = gds.solve_goal_driven_portfolio(
        risk_level="C3",
        fund_count=6,
        model_id="all_weather",
        universe_mode="index_only",
        nav_override=nav_clean,
        meta_override=meta_df,
        skip_external_detail=True,
    )
    res_pert = gds.solve_goal_driven_portfolio(
        risk_level="C3",
        fund_count=6,
        model_id="all_weather",
        universe_mode="index_only",
        nav_override=nav_pert,
        meta_override=meta_df,
        skip_external_detail=True,
    )

    assert res_clean["solver_audit"]["lakehouse_enabled"] is True, "Must exercise full 269-fund lakehouse path!"
    assert res_clean["solver_audit"]["oos_is_fallback"] is False, "Strict 70/30 OOS must be real, not fallback!"
    assert res_clean["final_weights"] == res_pert["final_weights"], (
        f"Future leakage in solve_goal_driven_portfolio! clean={res_clean['final_weights']} vs pert={res_pert['final_weights']}"
    )
    assert sorted(res_clean["final_weights"].keys()) == sorted(res_pert["final_weights"].keys())

    # 3b. OnlineHeuristicFactorEvolver rolling 60d walk-forward strict causal isolation
    # Perturb the final 20 days of the 60-day rolling evaluation window by x10 / x0.1;
    # all dynamic NAVs and evolved weights strictly BEFORE tail_cut MUST remain BIT-IDENTICAL!
    rng = np.random.default_rng(7788)
    n_t, n_s = 220, 6
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2025-01-02", periods=n_t)]
    pm_clean = np.cumprod(1.0 + rng.normal(0.0004, 0.012, size=(n_t, n_s)), axis=0) * 100.0
    pm_pert = pm_clean.copy()
    tail_cut = n_t - 20
    for j in range(n_s):
        pm_pert[tail_cut:, j] *= (10.0 if j % 2 == 0 else 0.1)

    sec_ids = [f"SEC_{i}" for i in range(n_s)]
    evolver = ae.OnlineHeuristicFactorEvolver()
    r_clean = evolver.get_60d_rolling_nav_and_trajectory(
        window_days=140,
        price_matrix_override=pm_clean,
        sector_ids_override=sec_ids,
        dates_override=dates,
    )
    r_pert = evolver.get_60d_rolling_nav_and_trajectory(
        window_days=140,
        price_matrix_override=pm_pert,
        sector_ids_override=sec_ids,
        dates_override=dates,
    )
    # Compare all dynamic NAV & weight trajectory points strictly BEFORE tail_cut date
    cut_date = dates[tail_cut]
    pre_clean = [(d, v) for d, v in zip(r_clean["dates"], r_clean["nav_dynamic"]) if d < cut_date]
    pre_pert = [(d, v) for d, v in zip(r_pert["dates"], r_pert["nav_dynamic"]) if d < cut_date]
    assert len(pre_clean) >= 10, f"Expected >=10 pre-cut trajectory dates, got {len(pre_clean)}"
    assert pre_clean == pre_pert, "Future leakage in OnlineHeuristicFactorEvolver rolling nav_dynamic!"
    traj_clean = [t for t in r_clean.get("trajectory", []) if str(t.get("date", "")) < cut_date]
    traj_pert = [t for t in r_pert.get("trajectory", []) if str(t.get("date", "")) < cut_date]
    assert traj_clean == traj_pert, "Future leakage in OnlineHeuristicFactorEvolver rolling trajectory weights!"


# =============================================================================
# Guardrail 4: Python <-> Rust bucket_contract.json & Full-Stack index_only Gate
# =============================================================================

def test_g4_python_rust_bucket_contract_and_index_only_defaults():
    import goal_driven_selector as gds
    import market_lakehouse as ml
    import api_server

    contract_path = AGY_DIR / "bucket_contract.json"
    assert contract_path.is_file(), "Missing shared bucket_contract.json"
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    raw_buckets = contract.get("buckets") or []
    contract_buckets = (
        {str(b["bucket_id"]) for b in raw_buckets if isinstance(b, dict) and b.get("bucket_id")}
        if isinstance(raw_buckets, list)
        else set(raw_buckets.keys())
    )
    assert len(contract_buckets) == 13, f"Expected 13 canonical buckets, got {len(contract_buckets)}"

    # 4a. Python BUCKET_10_CONFIG 100% parity
    py_buckets = set(ml.BUCKET_10_CONFIG.keys())
    assert py_buckets == contract_buckets, f"Python BUCKET_10_CONFIG mismatch: {py_buckets ^ contract_buckets}"

    # 4b. Rust CANONICAL_BUCKETS 100% parity
    rust_src = (ROOT_DIR / "mobile/agy2-core/src/quant_engine.rs").read_text(encoding="utf-8")
    m = re.search(r"pub const CANONICAL_BUCKETS:\s*(?:&\[&str\]|\[&str;\s*\d+\])\s*=\s*&?\[(.*?)\];", rust_src, re.S)
    assert m is not None, "CANONICAL_BUCKETS constant missing from quant_engine.rs"
    rust_buckets = set(re.findall(r'"([a-z0-9_]+)"', m.group(1)))
    assert rust_buckets == contract_buckets, f"Rust CANONICAL_BUCKETS mismatch: {rust_buckets ^ contract_buckets}"

    # 4c. Full-stack universe_mode defaults locked to index_only
    sig_gds = inspect.signature(gds.solve_goal_driven_portfolio)
    assert sig_gds.parameters["universe_mode"].default == "index_only"

    for openapi_rel in ("AGY2_FundAdvisory/docs/openapi_v1.json", "docs/openapi_v1.json"):
        spec_text = (ROOT_DIR / openapi_rel).read_text(encoding="utf-8")
        assert '"default": "full_market"' not in spec_text, f"Stale full_market default in {openapi_rel}"

    client_ts = (ROOT_DIR / "web/src/api/client.ts").read_text(encoding="utf-8")
    assert "universe_mode ?? 'full_market'" not in client_ts
    rebal_tsx = (ROOT_DIR / "web/src/pages/RebalancePage.tsx").read_text(encoding="utf-8")
    assert "universeMode || 'full_market'" not in rebal_tsx
    assert "universeMode || 'index_only'" in rebal_tsx

    # 4d. full_market remains supported on REAL lakehouse AND carries honest survivorship bias warning + 30% haircut
    nav_df, meta_df, _ = gds.load_elite_lakehouse()
    res_fm = gds.solve_goal_driven_portfolio(
        risk_level="C3",
        fund_count=6,
        model_id="all_weather",
        universe_mode="full_market",
        nav_override=nav_df,
        meta_override=meta_df,
        skip_external_detail=True,
    )
    assert res_fm["solver_audit"]["lakehouse_enabled"] is True
    assert res_fm["universe_mode"] == "full_market"
    assert res_fm["selection_bias_haircut_pct"] == 30.0
    assert bool(res_fm.get("survivorship_bias_warning")), "full_market must expose explicit survivorship_bias_warning"
    cagr_rng = res_fm.get("conservative_expected_cagr_range")
    assert isinstance(cagr_rng, list) and len(cagr_rng) == 2 and cagr_rng[0] <= cagr_rng[1]

    # Confirm api_server blueprint & rebalance endpoints default to index_only
    sig_bp = inspect.signature(api_server.api_v1_recommend_blueprint)
    assert sig_bp.parameters["universe_mode"].default == "index_only"
    sig_rb = inspect.signature(api_server.api_v1_rebalance)
    assert sig_rb.parameters["universe_mode"].default == "index_only"


# =============================================================================
# Guardrail 5: Forward OOS Black-Box Anti-Ping-Pong, Fee Ordering & SHA256 Gate
# =============================================================================

def test_g5_forward_blackbox_anti_pingpong_and_sha256_hash_chain(tmp_path, monkeypatch):
    import forward_audit_logger as fal
    import paper_trading_verifier as ptv
    import run_daily_forward_tracker as tracker

    # 5a. Exact 1.50% penalty fee MUST be charged BEFORE entry_dates.pop() on forced liquidation (<7 cal days)
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2026-11-02", periods=10)]
    date_to_idx = {d: i for i, d in enumerate(dates)}
    meta_map = {
        "110020": {"fund_name": "沪深300A", "asset_class": "equity", "bucket_10": "broad_index"},
        "006210": {"fund_name": "纯债A", "asset_class": "bond", "bucket_10": "pure_bond"},
    }
    entry_dates = {"110020": dates[0], "006210": dates[0]}  # held 3 calendar days at dates[3]
    did_reb, fee_dec, turn_pct, new_inv, new_pend = ptv._execute_rebalance_at_close(
        dt=dates[2],
        g_idx=2,
        drifted_w={"110020": 0.50, "006210": 0.50},
        pending_buys=[],
        new_tgt={"006210": 1.00},
        meta_map=meta_map,
        date_to_idx=date_to_idx,
        entry_dates=entry_dates,
        inception_date=dates[0],
        min_turnover=0.04,
        enforce_hold_lock=False,
    )
    assert did_reb is True
    # 0.50 sold at 1.50% CSRC <7d penalty = 0.0075 redemption fee alone!
    assert fee_dec >= 0.0075, f"Expected >= 0.0075 (1.50% penalty on 50% liquidation), got {fee_dec}"
    assert "110020" not in entry_dates, "Fully liquidated code must be popped AFTER fee accounting"

    # 5b. With enforce_hold_lock=True, <7 calendar-day holding & unsettled pending_buys are strictly protected!
    entry_dates_locked = {"110020": dates[0], "006210": dates[0]}
    pend_locked = [{"code": "000216", "weight": 0.20, "confirm_idx": 4, "buy_date": dates[1]}]
    did_reb_l, fee_l, turn_l, inv_l, pend_after = ptv._execute_rebalance_at_close(
        dt=dates[2],
        g_idx=2,
        drifted_w={"110020": 0.40, "006210": 0.40},
        pending_buys=pend_locked,
        new_tgt={"006210": 1.00},
        meta_map=meta_map,
        date_to_idx=date_to_idx,
        entry_dates=entry_dates_locked,
        inception_date=dates[0],
        min_turnover=0.04,
        enforce_hold_lock=True,
    )
    assert did_reb_l is False, "Hold lock must block selling <7 calendar-day holdings!"
    assert fee_l == 0.0
    assert len(pend_after) == 1 and pend_after[0]["code"] == "000216", "Unsettled pending_buys must NOT be cancelled!"

    # 5b-2. Even when the SAME fund has unlocked invested weight (held >=7 cal days) + unsettled pending_buy,
    # enforce_hold_lock=True MUST preserve pending_buy intact and trim ONLY from invested weight!
    entry_dates_mix = {"110020": "2026-10-15", "006210": "2026-10-15"}
    pend_mix = [{"code": "110020", "weight": 0.20, "rebalance_date": dates[1], "settle_days": 1, "settle_ready_idx": 5}]
    did_reb_m, _, _, kept_m, pend_m = ptv._execute_rebalance_at_close(
        dt=dates[2],
        g_idx=2,
        drifted_w={"110020": 0.30, "006210": 0.50},
        pending_buys=pend_mix,
        new_tgt={"110020": 0.25, "006210": 0.75},
        meta_map=meta_map,
        date_to_idx=date_to_idx,
        entry_dates=entry_dates_mix,
        inception_date="2026-10-15",
        min_turnover=0.04,
        enforce_hold_lock=True,
    )
    assert did_reb_m is True
    kept_110020_pend = sum(float(x["weight"]) for x in pend_m if x["code"] == "110020")
    assert kept_110020_pend >= 0.199, f"Pending buy on 110020 was cancelled under hold lock! pend={pend_m}"
    assert abs(kept_m.get("110020", 0.0) - 0.05) < 1e-4, f"Expected trimmed invested weight ~0.05, got {kept_m}"

    # 5c. Track B legacy v2.8 archiving + 15-day oscillating weights anti-ping-pong simulation
    sandbox_data = tmp_path / "sandbox_data"
    sandbox_proc = sandbox_data / "processed"
    sandbox_proc.mkdir(parents=True, exist_ok=True)
    for fname in (
        "market_elite_nav_matrix.parquet",
        "market_elite_meta.parquet",
        "aligned_matrix_total_return.parquet",
    ):
        src = ROOT_DIR / "data" / "processed" / fname
        if src.is_file():
            shutil.copy2(src, sandbox_proc / fname)

    # Seed Track A first, then inject a simulated legacy pre-v2.9 Track B to verify non-destructive archive
    ptv.update_public_paper_trading_ledger(data_dir=sandbox_data, oos_init_days=40)
    ledger_json = sandbox_proc / "public_paper_trading_nav.json"
    raw_ledger = json.loads(ledger_json.read_text(encoding="utf-8"))
    raw_ledger["production_live"] = {
        "started_at": "2026-11-27",
        "tiers": {"C3": {"history": [{"date": "2026-11-27", "nav": 1.0}], "rebalance_count": 11}},
    }
    ledger_json.write_text(json.dumps(raw_ledger, ensure_ascii=False), encoding="utf-8")

    nav_df = pd.read_parquet(sandbox_proc / "market_elite_nav_matrix.parquet").sort_index()
    sim_dates = [pd.Timestamp(d).strftime("%Y-%m-%d") for d in nav_df.index[-16:]]
    # Pick 4 valid codes from real nav matrix
    valid_codes = [str(c).zfill(6) for c in nav_df.columns[:4]]
    osc_weights_a = {valid_codes[0]: 0.50, valid_codes[1]: 0.50}
    osc_weights_b = {valid_codes[2]: 0.50, valid_codes[3]: 0.50}

    for step_idx, dt_str in enumerate(sim_dates):
        w_today = osc_weights_a if step_idx % 2 == 0 else osc_weights_b
        ptv.record_production_recommendation(
            data_dir=sandbox_data,
            asof_date=dt_str,
            solver_fn=lambda _tier, _w=w_today: {"final_weights": dict(_w)},
        )

    after_ledger = json.loads(ledger_json.read_text(encoding="utf-8"))
    assert "production_live_legacy_v28" in after_ledger, "Legacy v2.8 production_live must be archived untouched"
    assert after_ledger["production_live_legacy_v28"]["tiers"]["C3"]["rebalance_count"] == 11
    assert after_ledger["production_live"]["universe_mode"] == "index_only"
    assert after_ledger["production_live"]["track_policy"] == "v29_index_only_hysteresis"
    c3_prod = after_ledger["production_live"]["tiers"]["C3"]
    # Over 15 trading days with daily 100% oscillation, 7-calendar-day lock limits total rebalances severely (<=3 vs 14!)
    assert c3_prod["rebalance_count"] <= 3, f"Ping-pong not suppressed! rebalance_count={c3_prod['rebalance_count']}"

    # 5d. forward_audit_logger dirty rejection & 1-byte SHA256 tamper detection
    p_log = tmp_path / "fwd_primary.jsonl"
    s_log = tmp_path / "fwd_secondary.jsonl"
    monkeypatch.setattr(fal, "PRIMARY_LOG_PATH", p_log)
    monkeypatch.setattr(fal, "SECONDARY_LOG_PATH", s_log)

    assert fal.append_daily_decision_snapshot({"date": "2026-12-01", "target_weights": {}, "hs300_point": 3900.0}) is False
    assert fal.append_daily_decision_snapshot({"date": "2026-12-01", "target_weights": {"110020": 1.0}, "hs300_point": 0.0}) is False
    assert fal.append_daily_decision_snapshot({"date": "2026-12-01", "target_weights": {"110020": 0.6, "006210": 0.4}, "hs300_point": 3910.5}) is True
    assert fal.append_daily_decision_snapshot({"date": "2026-12-02", "target_weights": {"110020": 0.6, "006210": 0.4}, "hs300_point": 3925.0}) is True
    assert fal.append_daily_decision_snapshot({"date": "2026-12-03", "target_weights": {"110020": 0.55, "006210": 0.45}, "hs300_point": 3902.1}) is True

    ok_chain = fal.verify_hash_chain(p_log)
    assert ok_chain["valid"] is True and ok_chain["hashed_count"] == 3

    # Tamper 1 byte in record #1 (3925.0 -> 3925.1)
    lines = p_log.read_text(encoding="utf-8").splitlines()
    lines[1] = lines[1].replace("3925.0", "3925.1")
    p_log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    bad_chain = fal.verify_hash_chain(p_log)
    assert bad_chain["valid"] is False and bad_chain["broken_index"] == 1

    # Prefix-truncation attack (deleting GENESIS line 0) MUST fail verify_hash_chain
    trunc_log = tmp_path / "fwd_truncated.jsonl"
    orig_lines = s_log.read_text(encoding="utf-8").splitlines()
    trunc_log.write_text("\n".join(orig_lines[1:]) + "\n", encoding="utf-8")
    trunc_check = fal.verify_hash_chain(trunc_log)
    assert trunc_check["valid"] is False and trunc_check["broken_index"] == 0

    # Malformed JSON line MUST fail verify_hash_chain (never silently return valid=True!)
    corrupt_json_log = tmp_path / "fwd_malformed.jsonl"
    corrupt_json_log.write_text("{broken_json\n", encoding="utf-8")
    malformed_check = fal.verify_hash_chain(corrupt_json_log)
    assert malformed_check["valid"] is False

    # 5e. run_daily_forward_tracker end-to-end append, idempotency, check-idempotent & tamper refusal
    import remote_bundle_sync as rbs
    assert hasattr(rbs, "get_bundle_release_bases") and len(rbs.get_bundle_release_bases()) >= 1
    monkeypatch.setattr(
        tracker,
        "_fetch_remote_manifest_safe",
        lambda timeout=8.0: {"latest_trade_date": "2099-12-31", "hygiene_gate": {"status": "passed"}},
    )
    idem_res = tracker.run_check_idempotent_mode(ledger_path=None)
    assert idem_res["mode"] == "check-idempotent" and idem_res["already_up_to_date"] is True

    oos_jsonl = tmp_path / "forward_oos_ledger.jsonl"
    sc_json = tmp_path / "forward_scorecard.json"
    r1 = tracker.run_public_mode(data_dir=sandbox_data, ledger_path=oos_jsonl, scorecard_path=sc_json, dry_run=False)
    assert r1["status"] == "appended" and r1["chain_check"]["valid"] is True
    r2 = tracker.run_public_mode(data_dir=sandbox_data, ledger_path=oos_jsonl, scorecard_path=sc_json, dry_run=False)
    assert r2["status"] == "already_recorded" and r2["appended"] is False

    # Confirm StrategyBridge C1 keeps open pure bond 006210 in defensive bucket (not misclassified as equity!)
    from strategy_bridge import StrategyBridge
    c1_w = StrategyBridge.compute_dynamic_tier_weights(
        tier="C1",
        market_snapshot={"market_state_code": "BULL", "c300_annualized_vol": 0.16},
    )
    assert c1_w.get("006210", 0.0) >= 0.19, f"C1 pure bond 006210 misclassified as equity! weights={c1_w}"
    assert c1_w.get("005561", 0.0) >= 0.18, f"C1 dividend equity 005561 slashed by bond misclassification! weights={c1_w}"

    # Tamper 1 byte in oos_jsonl -> next run MUST raise RuntimeError
    raw_oos = oos_jsonl.read_text(encoding="utf-8")
    oos_jsonl.write_text(raw_oos.replace('"index_only"', '"full_market"', 1), encoding="utf-8")
    with pytest.raises(RuntimeError, match="CORRUPTED"):
        tracker.run_public_mode(data_dir=sandbox_data, ledger_path=oos_jsonl, scorecard_path=sc_json, dry_run=False)
