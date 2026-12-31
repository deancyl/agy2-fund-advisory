# -*- coding: utf-8 -*-
"""
AGY2 Daily Forward OOS Tracker & Immutable SHA256 Hash-Chain CLI
================================================================
独立无状态前瞻验真与哈希链归档 CLI（支持 GitHub Actions 云端、Windows 本机任务计划与 NAS Docker 复用）：

1. `--mode public`:
   读取已验证的 `data/` 湖仓与 `public_paper_trading_nav.json`（Track B `production_live`, `index_only`），
   按当前冻结策略版本追加写入 1 条带密码学 SHA256 哈希链的当日 C1~C5 公有前向审计记录
   （含冻结明日权重、沪深300 / 股债30-70 / 等权三基准收益、换手与费率、strategy_version、git_sha），
   生成轻量化 `forward_scorecard.json` 并强制核验整条哈希链完整性。
   支持 `--dry-run`（零落盘污染，仅内存模拟演练与链校验）。

2. `--mode check-idempotent`:
   供 GitHub Actions 多时间窗 cron 幂等防重复触发：校验云端 `data-latest/manifest.json` 与
   `oos-ledger` 最新记录日期是否均已覆盖 `latest_completed_trade_date` 且通过 hygiene_gate。

3. `--mode local-verify`:
   供 Windows 静默任务计划（`launch_forward_tracker_silent.vbs`）与 NAS Linux/Docker cron 调用：
   先探测云端 `data-latest` 是否已包含最新已收盘交易日；若云端超时/滞后则自动在本地执行
   东方财富增量日更与本地哈希链留底，并将执行结果原子写入 `data/cache/local_forward_tracker_last_run.json`。
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY_DIR = ROOT_DIR / "AGY2_FundAdvisory"
for _p in (str(ROOT_DIR), str(AGY_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import forward_audit_logger as fal
import paper_trading_verifier as ptv
import remote_bundle_sync as rbs
from trading_calendar import CalendarParser


DEFAULT_TIERS = ("C1", "C2", "C3", "C4", "C5")
TIER_DD_REDLINE_PCT = {"C1": -5.0, "C2": -10.0, "C3": -18.0, "C4": -25.0, "C5": -35.0}


def _resolve_git_sha() -> str:
    env_sha = str(os.environ.get("AGY2_GIT_SHA") or os.environ.get("GITHUB_SHA") or "").strip()
    if env_sha and env_sha.lower() != "unknown":
        return env_sha[:7]
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(ROOT_DIR),
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
        sha = out.decode("utf-8", errors="ignore").strip()
        if sha:
            return sha
    except Exception:
        pass
    return "unknown"


def _resolve_strategy_version() -> str:
    return str(getattr(ptv, "PROD_STRATEGY_VERSION", "2.9.0") or "2.9.0")


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load_jsonl_records(path: Path) -> List[Dict[str, Any]]:
    if not path.is_file():
        return []
    out: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as f:
        for idx, line in enumerate(f, start=1):
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except Exception as exc:
                raise ValueError(f"Malformed JSONL at {path}:{idx}: {exc}") from exc
            if not isinstance(obj, dict):
                raise ValueError(f"Non-object JSONL entry at {path}:{idx}")
            out.append(obj)
    return out


def verify_oos_ledger_chain(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """核验前向 OOS 账本 SHA256 哈希链、严格单调日期与零重复交易日。"""
    chain = fal.verify_hash_chain(records)
    if not chain.get("valid"):
        return chain

    seen_dates = set()
    prev_date = ""
    for idx, rec in enumerate(records):
        td = str(rec.get("trade_date") or rec.get("date") or "").strip()
        if not td:
            return {
                "valid": False,
                "total_records": len(records),
                "hashed_count": chain.get("hashed_count", 0),
                "head_sha256": chain.get("head_sha256"),
                "broken_index": idx,
                "reason": f"missing trade_date at index {idx}",
            }
        if td in seen_dates:
            return {
                "valid": False,
                "total_records": len(records),
                "hashed_count": chain.get("hashed_count", 0),
                "head_sha256": chain.get("head_sha256"),
                "broken_index": idx,
                "reason": f"duplicate trade_date {td} at index {idx}",
            }
        if prev_date and td < prev_date:
            return {
                "valid": False,
                "total_records": len(records),
                "hashed_count": chain.get("hashed_count", 0),
                "head_sha256": chain.get("head_sha256"),
                "broken_index": idx,
                "reason": f"non-monotonic trade_date {td} < {prev_date} at index {idx}",
            }
        if "entry_sha256" not in rec:
            return {
                "valid": False,
                "total_records": len(records),
                "hashed_count": chain.get("hashed_count", 0),
                "head_sha256": chain.get("head_sha256"),
                "broken_index": idx,
                "reason": f"missing entry_sha256 at index {idx}",
            }
        seen_dates.add(td)
        prev_date = td

    return chain


def _extract_latest_trade_date_from_lakehouse(data_dir: Path) -> str:
    nav_p = data_dir / "processed" / "market_elite_nav_matrix.parquet"
    if nav_p.is_file():
        df = pd.read_parquet(nav_p)
        if not df.empty:
            return str(pd.to_datetime(df.index).max())[:10]
    am_p = data_dir / "processed" / "aligned_matrix_total_return.parquet"
    if am_p.is_file():
        df = pd.read_parquet(am_p)
        if "date" in df.columns and not df.empty:
            return str(pd.to_datetime(df["date"]).max())[:10]
    raise FileNotFoundError(f"Cannot infer latest trade_date from {data_dir}")


def _compute_three_benchmarks(
    data_dir: Path,
    trade_date: str,
    prev_record: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    从真实 aligned_matrix_total_return.parquet 计算三大客观基准：
      1. HS300 (H00300 全收益)
      2. BENCHMARK_30_70 (30% 沪深300全收益 + 70% 中证全债/国债全收益)
      3. EQUAL_WEIGHT (全收益对齐矩阵可用资产等权组合)
    """
    am_p = data_dir / "processed" / "aligned_matrix_total_return.parquet"
    hs300_raw_p = data_dir / "processed" / "indices" / "000300.SH.parquet"

    hs300_point: Optional[float] = None
    hs300_point_source: str = ""
    if hs300_raw_p.is_file():
        try:
            idx_df = pd.read_parquet(hs300_raw_p)
            d_col = "date" if "date" in idx_df.columns else ("trade_date" if "trade_date" in idx_df.columns else None)
            if d_col and "close" in idx_df.columns:
                idx_df = idx_df.copy()
                idx_df["_d"] = pd.to_datetime(idx_df[d_col], errors="coerce").dt.strftime("%Y-%m-%d")
                idx_df = idx_df[idx_df["_d"] <= trade_date].sort_values("_d")
                s_c = pd.to_numeric(idx_df["close"], errors="coerce").dropna()
                if not s_c.empty and float(s_c.iloc[-1]) > 0:
                    hs300_point = round(float(s_c.iloc[-1]), 2)
                    hs300_point_source = "000300.SH"
        except Exception:
            hs300_point = None

    if hs300_point is None:
        val_p = data_dir / "mart" / "index_valuations.parquet"
        if val_p.is_file():
            try:
                vdf = pd.read_parquet(val_p)
                if "date" in vdf.columns and "close" in vdf.columns:
                    sym_col = "symbol" if "symbol" in vdf.columns else ("index_code" if "index_code" in vdf.columns else None)
                    if sym_col:
                        sub = vdf[vdf[sym_col].astype(str).str.contains("000300", na=False)].copy()
                        if not sub.empty:
                            sub["_d"] = pd.to_datetime(sub["date"], errors="coerce").dt.strftime("%Y-%m-%d")
                            sub = sub[sub["_d"] <= trade_date].sort_values("_d")
                            sc = pd.to_numeric(sub["close"], errors="coerce").dropna()
                            if not sc.empty and float(sc.iloc[-1]) > 0:
                                hs300_point = round(float(sc.iloc[-1]), 2)
                                hs300_point_source = "mart_000300"
            except Exception:
                pass

    hs300_ret = 0.0
    bond_ret = 0.0
    b3070_ret = 0.0
    eqw_ret = 0.0
    bond_missing = False
    bond_stale = False
    bond_source = "H11009"
    am_used_date = trade_date

    if am_p.is_file():
        am_df = pd.read_parquet(am_p)
        if "date" in am_df.columns:
            am_df = am_df.copy()
            am_df["_d"] = pd.to_datetime(am_df["date"], errors="coerce").dt.strftime("%Y-%m-%d")
            am_df = am_df[am_df["_d"] <= trade_date].sort_values("_d").reset_index(drop=True)
            if not am_df.empty:
                am_used_date = str(am_df["_d"].iloc[-1])
                if hs300_point is None and "H00300" in am_df.columns:
                    v = pd.to_numeric(am_df["H00300"], errors="coerce").dropna()
                    if not v.empty and float(v.iloc[-1]) > 0:
                        hs300_point = round(float(v.iloc[-1]), 2)
                        hs300_point_source = "H00300_total_return"

                prev_dt = str(prev_record.get("trade_date") or "") if isinstance(prev_record, dict) else ""
                if prev_dt and len(am_df) >= 2:
                    cur_row = am_df.iloc[-1]
                    prev_rows = am_df[am_df["_d"] <= prev_dt]
                    prev_row = prev_rows.iloc[-1] if not prev_rows.empty else am_df.iloc[-2]

                    def _col_ret(col_name: str) -> Optional[float]:
                        if col_name not in am_df.columns:
                            return None
                        c_v = pd.to_numeric(cur_row.get(col_name), errors="coerce")
                        p_v = pd.to_numeric(prev_row.get(col_name), errors="coerce")
                        if pd.notna(c_v) and pd.notna(p_v) and float(p_v) > 0 and float(c_v) > 0:
                            return float(c_v) / float(p_v) - 1.0
                        return None

                    r_hs = _col_ret("H00300")
                    if r_hs is not None:
                        hs300_ret = r_hs
                    r_bond_930609 = _col_ret("930609")
                    r_bond_h11009 = _col_ret("H11009")
                    r_bond = r_bond_h11009
                    bond_source = "H11009"
                    # 优先采用 T+0 准时发布的官方中证综合债全收益 H11009；仅当缺失或疑为平盘停更而 930609 有真实变动时回退
                    if r_bond_h11009 is not None and abs(r_bond_h11009) < 1e-9 and r_bond_930609 is not None and abs(r_bond_930609) > 1e-6:
                        r_bond = r_bond_930609
                        bond_stale = True
                        bond_source = "930609_fallback"
                    elif r_bond is None and r_bond_930609 is not None:
                        r_bond = r_bond_930609
                        bond_source = "930609"
                    if r_bond is not None:
                        bond_ret = r_bond
                    elif r_hs is not None:
                        bond_missing = True
                    if r_hs is not None and r_bond is not None:
                        b3070_ret = 0.30 * r_hs + 0.70 * r_bond
                    elif r_hs is not None:
                        b3070_ret = 0.30 * r_hs

                    eq_cols = [c for c in ("H00300", "H00922", "STAR50_STITCH", "930609", "AU9999", "SPX_CNY") if c in am_df.columns]
                    eq_rets = [r for r in (_col_ret(c) for c in eq_cols) if r is not None]
                    if eq_rets:
                        eqw_ret = float(np.mean(eq_rets))

    prev_b = (prev_record or {}).get("benchmarks") if isinstance(prev_record, dict) else {}
    prev_b = prev_b if isinstance(prev_b, dict) else {}

    if not prev_record:
        hs300_nav = 1.0
        bond_nav = 1.0
        b3070_nav = 1.0
        eqw_nav = 1.0
        hs300_ret = 0.0
        bond_ret = 0.0
        b3070_ret = 0.0
        eqw_ret = 0.0
    else:
        hs300_nav = float(prev_b.get("hs300_nav", 1.0)) * (1.0 + hs300_ret)
        bond_nav = float(prev_b.get("bond_nav", 1.0)) * (1.0 + bond_ret)
        b3070_nav = float(prev_b.get("bench_30_70_nav", 1.0)) * (1.0 + b3070_ret)
        eqw_nav = float(prev_b.get("equal_weight_nav", 1.0)) * (1.0 + eqw_ret)

    benchmark_stale = bool(am_used_date and trade_date and am_used_date < trade_date)

    return {
        "aligned_asof_date": am_used_date,
        "hs300_point": hs300_point,
        "hs300_point_source": hs300_point_source,
        "hs300_daily_ret_pct": round(hs300_ret * 100.0, 4),
        "bond_daily_ret_pct": round(bond_ret * 100.0, 4),
        "bench_30_70_daily_ret_pct": round(b3070_ret * 100.0, 4),
        "equal_weight_daily_ret_pct": round(eqw_ret * 100.0, 4),
        "hs300_nav": round(hs300_nav, 6),
        "bond_nav": round(bond_nav, 6),
        "bench_30_70_nav": round(b3070_nav, 6),
        "equal_weight_nav": round(eqw_nav, 6),
        "equal_weight_label": "六大资产指数等权",
        "bond_source": bond_source,
        "bond_stale": bond_stale,
        "benchmark_stale": benchmark_stale,
        "bench_degraded": bool(bond_missing or benchmark_stale or bond_stale),
    }


def _compute_underwater_stats(navs: List[float]) -> Tuple[int, int]:
    """返回 (current_underwater_days, max_underwater_days)。"""
    if len(navs) < 2:
        return 0, 0
    peak = navs[0]
    cur_uw = 0
    max_uw = 0
    for v in navs:
        if v >= peak - 1e-9:
            peak = v
            cur_uw = 0
        else:
            cur_uw += 1
            if cur_uw > max_uw:
                max_uw = cur_uw
    return cur_uw, max_uw


def _extract_local_market_signal(hs300_point: Optional[float] = None) -> Dict[str, Any]:
    """纯本地零阻塞读取当日投顾大脑市场定调与十维评分快照，失败返回显式 is_fallback=True，绝不阻塞记账。"""
    try:
        from strategy_bridge import StrategyBridge
        from advisory_engine import compute_ten_dimension_votes

        snap = StrategyBridge.get_latest_market_snapshot(force_reload=False, include_live_tail=False) or {}
        tdv = compute_ten_dimension_votes(snapshot=snap, tier="C3") or {}
        tdv_summary = tdv.get("summary") if isinstance(tdv.get("summary"), dict) else {}
        raw_score = tdv_summary.get("total_score", tdv.get("composite_score", tdv.get("net_score")))
        ten_dim_score = round(float(raw_score), 2) if raw_score is not None else None
        return {
            "market_state": str(snap.get("market_state") or tdv_summary.get("verdict") or tdv.get("regime_label") or "震荡均衡"),
            "market_state_code": str(snap.get("market_state_code") or "NEUTRAL"),
            "erp_percentile": round(float(snap.get("erp_percentile", 50.0) or 50.0), 1),
            "ten_dim_score": ten_dim_score,
            "equity_tilt_pct": round(float(tdv.get("equity_tilt_pct", 0.0) or 0.0) * 100.0, 2),
            "hs300_point": hs300_point,
            "is_fallback": bool(snap.get("is_fallback", False)),
        }
    except Exception as exc:
        return {
            "market_state": "UNKNOWN",
            "market_state_code": "NEUTRAL",
            "erp_percentile": None,
            "ten_dim_score": None,
            "equity_tilt_pct": 0.0,
            "hs300_point": hs300_point,
            "is_fallback": True,
            "error": str(exc),
        }


def _evaluate_executability_map(data_dir: Path) -> Dict[str, Dict[str, Any]]:
    meta_p = data_dir / "processed" / "market_elite_meta.parquet"
    if not meta_p.is_file():
        return {}
    try:
        import market_lakehouse as ml
        df = ml._merge_latest_trading_rules_into_meta(pd.read_parquet(meta_p))
        out: Dict[str, Dict[str, Any]] = {}
        for _, r in df.iterrows():
            fc = str(r.get("fund_code", "")).strip().zfill(6)
            out[fc] = {
                "is_purchase_allowed": bool(r.get("is_purchase_allowed", True)),
                "purchase_status": str(r.get("purchase_status", "开放申购")),
                "daily_limit_amount": float(r.get("daily_limit_amount", 1e10) or 1e10),
            }
        return out
    except Exception:
        return {}


def _check_weights_executability(weights: Dict[str, float], exec_map: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    if not weights or not exec_map:
        return {"restricted_codes": [], "restricted_weight_pct": 0.0}
    restricted: List[str] = []
    res_w = 0.0
    for code, w in weights.items():
        c = str(code).strip().zfill(6)
        info = exec_map.get(c)
        if not info:
            continue
        ps = str(info.get("purchase_status", ""))
        lim = float(info.get("daily_limit_amount", 1e10) or 1e10)
        if (not bool(info.get("is_purchase_allowed", True))) or ("暂停" in ps) or ("封闭" in ps) or (0 < lim < 1000.0):
            restricted.append(c)
            res_w += float(w) * 100.0
    return {
        "restricted_codes": sorted(restricted),
        "restricted_weight_pct": round(res_w, 2),
    }


def _compute_mdd_pct(navs: List[float]) -> float:
    if len(navs) < 2:
        return 0.0
    arr = np.asarray(navs, dtype=float)
    peak = np.maximum.accumulate(arr)
    dd = np.where(peak > 0, (arr / peak) - 1.0, 0.0)
    return round(float(np.min(dd)) * 100.0, 2)


def build_forward_scorecard(
    records: List[Dict[str, Any]],
    chain_check: Dict[str, Any],
) -> Dict[str, Any]:
    """构建面向前端 / Android 紧凑包 / Release 资产的轻量化前向成绩单 forward_scorecard.json。"""
    if not records:
        return {
            "schema_version": "1.0",
            "status": "empty",
            "live_forward_days": 0,
            "inception_date": "",
            "latest_trade_date": "",
            "strategy_version": _resolve_strategy_version(),
            "git_sha": _resolve_git_sha(),
            "universe_mode": "index_only",
            "chain_verified": bool(chain_check.get("valid")),
            "head_sha256": chain_check.get("head_sha256"),
            "benchmarks": {},
            "tiers": {},
        }

    first = records[0]
    last = records[-1]

    hs_navs = [float((r.get("benchmarks") or {}).get("hs300_nav", 1.0)) for r in records]
    bond_navs = [float((r.get("benchmarks") or {}).get("bond_nav", 1.0)) for r in records]
    b3070_navs = [float((r.get("benchmarks") or {}).get("bench_30_70_nav", 1.0)) for r in records]
    eqw_navs = [float((r.get("benchmarks") or {}).get("equal_weight_nav", 1.0)) for r in records]
    historical_degraded_days = sum(1 for r in records if bool((r.get("benchmarks") or {}).get("bench_degraded", False)))
    latest_degraded = bool(((records[-1].get("benchmarks") or {}).get("bench_degraded", False))) if records else False

    hs_ret_pct = round((hs_navs[-1] / max(hs_navs[0], 1e-9) - 1.0) * 100.0, 2)
    bond_ret_pct = round((bond_navs[-1] / max(bond_navs[0], 1e-9) - 1.0) * 100.0, 2)
    b3070_ret_pct = round((b3070_navs[-1] / max(b3070_navs[0], 1e-9) - 1.0) * 100.0, 2)
    eqw_ret_pct = round((eqw_navs[-1] / max(eqw_navs[0], 1e-9) - 1.0) * 100.0, 2)

    tiers_summary: Dict[str, Any] = {}
    for tier in DEFAULT_TIERS:
        t_navs: List[float] = []
        last_t: Dict[str, Any] = {}
        for r in records:
            t_map = r.get("tiers") or {}
            if isinstance(t_map, dict) and tier in t_map:
                t_navs.append(float(t_map[tier].get("nav", 1.0)))
                last_t = t_map[tier]
        if not t_navs:
            continue
        t_ret_pct = round((t_navs[-1] / max(t_navs[0], 1e-9) - 1.0) * 100.0, 2)
        mdd_pct = _compute_mdd_pct(t_navs)
        cur_uw, max_uw = _compute_underwater_stats(t_navs)
        dd_redline = TIER_DD_REDLINE_PCT.get(tier, -18.0)
        spec_t = getattr(ptv, "TIER_TARGET_SPECS", {}).get(tier) or {}
        eq_target = float(spec_t.get("equity_target", 0.44))
        risk_matched_ret = round(eq_target * hs_ret_pct + (1.0 - eq_target) * bond_ret_pct, 2)
        exec_info = last_t.get("executability") or {"restricted_codes": [], "restricted_weight_pct": 0.0}

        tiers_summary[tier] = {
            "latest_nav": round(t_navs[-1], 6),
            "total_return_pct": t_ret_pct,
            "risk_matched_bench_ret_pct": risk_matched_ret,
            "excess_vs_risk_matched_pct": round(t_ret_pct - risk_matched_ret, 2),
            "excess_vs_hs300_pct": round(t_ret_pct - hs_ret_pct, 2),
            "excess_vs_30_70_pct": round(t_ret_pct - b3070_ret_pct, 2),
            "excess_vs_equal_weight_pct": round(t_ret_pct - eqw_ret_pct, 2),
            "max_drawdown_pct": mdd_pct,
            "tier_dd_cap_pct": dd_redline,
            "dd_cap_breached": bool(mdd_pct < dd_redline - 1e-6),
            "current_underwater_days": cur_uw,
            "max_underwater_days": max_uw,
            "rebalance_count": int(last_t.get("rebalance_count", 0)),
            "cumulative_fee_pct": round(float(last_t.get("cumulative_fee_pct", 0.0)), 4),
            "restricted_codes": exec_info.get("restricted_codes", []),
            "restricted_weight_pct": float(exec_info.get("restricted_weight_pct", 0.0)),
            "frozen_next_day_weights": last_t.get("frozen_next_day_weights") or {},
            "sample_days": len(t_navs),
        }

    return {
        "schema_version": "1.1",
        "status": "active",
        "updated_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "inception_date": str(first.get("trade_date") or ""),
        "latest_trade_date": str(last.get("trade_date") or ""),
        "live_forward_days": len(records),
        "strategy_version": str(last.get("strategy_version") or _resolve_strategy_version()),
        "git_sha": str(last.get("git_sha") or _resolve_git_sha()),
        "universe_mode": str(last.get("universe_mode") or "index_only"),
        "track_policy": str(last.get("track_policy") or getattr(ptv, "PROD_TRACK_POLICY", "v29_index_only_hysteresis")),
        "chain_verified": bool(chain_check.get("valid")),
        "head_sha256": chain_check.get("head_sha256"),
        "market_signal": last.get("market_signal") or {},
        "benchmarks": {
            "hs300": {"return_pct": hs_ret_pct, "max_drawdown_pct": _compute_mdd_pct(hs_navs), "latest_nav": round(hs_navs[-1], 6), "label": "沪深300全收益"},
            "bench_30_70": {"return_pct": b3070_ret_pct, "max_drawdown_pct": _compute_mdd_pct(b3070_navs), "latest_nav": round(b3070_navs[-1], 6), "label": "股债30/70基准", "degraded": latest_degraded, "historical_degraded_days": historical_degraded_days},
            "equal_weight": {"return_pct": eqw_ret_pct, "max_drawdown_pct": _compute_mdd_pct(eqw_navs), "latest_nav": round(eqw_navs[-1], 6), "label": "六大资产指数等权"},
        },
        "tiers": tiers_summary,
    }


def _prepare_working_data_dir_for_dry_run(src_data_dir: Path, tmp_root: Path) -> Path:
    dst = tmp_root / "data"
    (dst / "processed").mkdir(parents=True, exist_ok=True)
    for rel in (
        "processed/market_elite_nav_matrix.parquet",
        "processed/market_elite_meta.parquet",
        "processed/aligned_matrix_total_return.parquet",
        "processed/public_paper_trading_nav.json",
        "processed/indices/000300.SH.parquet",
        "cache/cn_trade_dates.json",
    ):
        s = src_data_dir / rel
        if s.is_file():
            t = dst / rel
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(s, t)
    return dst


def run_public_mode(
    data_dir: Path,
    ledger_path: Path,
    scorecard_path: Path,
    asof_date: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    existing = load_jsonl_records(ledger_path)
    pre_chain = verify_oos_ledger_chain(existing)
    if not pre_chain.get("valid"):
        raise RuntimeError(f"Existing OOS ledger hash chain is CORRUPTED: {pre_chain}")

    tmp_ctx = tempfile.TemporaryDirectory(prefix="agy2_fwd_dry_") if dry_run else None
    try:
        work_data_dir = (
            _prepare_working_data_dir_for_dry_run(data_dir, Path(tmp_ctx.name))
            if tmp_ctx is not None
            else data_dir
        )

        # Ensure Track A & Track B production_live (index_only + hysteresis) are fresh
        ptv.update_public_paper_trading_ledger(data_dir=work_data_dir)
        prod_status = ptv.record_production_recommendation(
            data_dir=work_data_dir,
            asof_date=asof_date,
        )
        ledger_obj = ptv.load_public_paper_trading_ledger(data_dir=work_data_dir)
        trade_date = str(asof_date or prod_status.get("asof_date") or _extract_latest_trade_date_from_lakehouse(work_data_dir))[:10]

        existing_dates = {str(r.get("trade_date") or r.get("date") or "") for r in existing}
        if trade_date in existing_dates:
            scorecard = build_forward_scorecard(existing, pre_chain)
            if not dry_run:
                _atomic_write_json(scorecard_path, scorecard)
            return {
                "mode": "public",
                "status": "already_recorded",
                "dry_run": dry_run,
                "trade_date": trade_date,
                "appended": False,
                "records_count": len(existing),
                "chain_check": pre_chain,
                "scorecard": scorecard,
            }

        prod_raw = ledger_obj.get("production_live") or {}
        prod_tiers = prod_raw.get("tiers") or {}
        fallback_tiers = ledger_obj.get("tiers") or {}
        exec_map = _evaluate_executability_map(work_data_dir)

        tiers_payload: Dict[str, Any] = {}
        for tier in DEFAULT_TIERS:
            t_obj = prod_tiers.get(tier) or fallback_tiers.get(tier)
            if not isinstance(t_obj, dict) or not t_obj.get("history"):
                continue
            hist_all = [h for h in t_obj["history"] if str(h.get("date") or "")[:10] <= trade_date]
            if not hist_all:
                hist_all = list(t_obj["history"])
            last_h = hist_all[-1]
            cur_ledger_nav = float(last_h.get("nav", 1.0) or 1.0)
            prev_rec = existing[-1] if existing else None
            prev_dt = str(prev_rec.get("trade_date") or "")[:10] if isinstance(prev_rec, dict) else ""
            prev_t = ((prev_rec or {}).get("tiers") or {}).get(tier) if isinstance(prev_rec, dict) else None
            if prev_t:
                prev_nav = float(prev_t.get("nav", 1.0))
                # 跨日完整复利区间（即使中间跳过1+个交易日也不丢收益，与三大基准严格同口径）
                prev_ledger_nav = float(prev_t.get("ledger_nav") or 0.0)
                if prev_ledger_nav > 0.0 and cur_ledger_nav > 0.0:
                    span_mult = cur_ledger_nav / prev_ledger_nav
                else:
                    span_rows = [h for h in hist_all if str(h.get("date") or "")[:10] > prev_dt]
                    span_mult = 1.0
                    for sr in (span_rows or [last_h]):
                        span_mult *= 1.0 + float(sr.get("daily_ret_pct", 0.0)) / 100.0
                day_ret_pct = (span_mult - 1.0) * 100.0
                cur_nav = round(prev_nav * span_mult, 6)
            else:
                day_ret_pct = 0.0
                cur_nav = 1.0

            pend_rec = t_obj.get("pending_recommendation")
            frozen_w = (
                dict(pend_rec.get("weights"))
                if isinstance(pend_rec, dict) and isinstance(pend_rec.get("weights"), dict) and pend_rec.get("weights")
                else dict(t_obj.get("target_weights") or t_obj.get("current_weights") or {})
            )
            rebal_log = t_obj.get("rebalance_log") or []
            today_reb_entry = next((e for e in reversed(rebal_log) if str(e.get("date")) == trade_date), None)

            tiers_payload[tier] = {
                "nav": cur_nav,
                "ledger_nav": round(cur_ledger_nav, 6),
                "daily_ret_pct": round(day_ret_pct, 4),
                "rebalanced": bool(last_h.get("rebalanced", False)),
                "turnover_pct": round(float((today_reb_entry or {}).get("turnover_pct", 0.0)), 2),
                "fee_pct": round(float(last_h.get("fee_pct", 0.0)), 4),
                "cumulative_fee_pct": round(float(t_obj.get("cumulative_fee_pct", 0.0)), 4),
                "rebalance_count": int(t_obj.get("rebalance_count", 0)),
                "current_weights": dict(t_obj.get("current_weights") or {}),
                "frozen_next_day_weights": frozen_w,
                "executability": _check_weights_executability(frozen_w, exec_map),
            }

        if not tiers_payload:
            raise RuntimeError("No valid C1~C5 tiers available to record forward OOS entry.")

        prev_record = existing[-1] if existing else None
        prev_sha = str(prev_record.get("entry_sha256")) if isinstance(prev_record, dict) and prev_record.get("entry_sha256") else "GENESIS"
        benchmarks = _compute_three_benchmarks(work_data_dir, trade_date, prev_record)
        market_signal = _extract_local_market_signal(benchmarks.get("hs300_point"))

        entry: Dict[str, Any] = {
            "schema_version": "1.1",
            "trade_date": trade_date,
            "date": trade_date,
            "recorded_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "strategy_version": _resolve_strategy_version(),
            "git_sha": _resolve_git_sha(),
            "universe_mode": str(prod_raw.get("universe_mode") or "index_only"),
            "track_policy": str(prod_raw.get("track_policy") or getattr(ptv, "PROD_TRACK_POLICY", "v29_index_only_hysteresis")),
            "market_signal": market_signal,
            "benchmarks": benchmarks,
            "tiers": tiers_payload,
            "prev_sha256": prev_sha,
        }
        entry["entry_sha256"] = fal.compute_entry_sha256(entry)

        new_records = list(existing) + [entry]
        post_chain = verify_oos_ledger_chain(new_records)
        if not post_chain.get("valid"):
            raise RuntimeError(f"Post-append OOS hash chain verification failed: {post_chain}")

        scorecard = build_forward_scorecard(new_records, post_chain)

        if not dry_run:
            ledger_path.parent.mkdir(parents=True, exist_ok=True)
            with open(ledger_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
                f.flush()
            # Re-read from disk to guarantee byte-for-byte persistence integrity
            disk_records = load_jsonl_records(ledger_path)
            disk_chain = verify_oos_ledger_chain(disk_records)
            if not disk_chain.get("valid"):
                raise RuntimeError(f"On-disk OOS hash chain verification failed after write: {disk_chain}")
            _atomic_write_json(scorecard_path, scorecard)
            post_chain = disk_chain

        return {
            "mode": "public",
            "status": "dry_run_ok" if dry_run else "appended",
            "dry_run": dry_run,
            "trade_date": trade_date,
            "appended": True,
            "records_count": len(new_records),
            "entry_sha256": entry["entry_sha256"],
            "prev_sha256": entry["prev_sha256"],
            "chain_check": post_chain,
            "scorecard": scorecard,
        }
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def _fetch_remote_manifest_safe(timeout: float = 6.0) -> Optional[Dict[str, Any]]:
    bases = rbs.get_bundle_release_bases()
    for base in bases:
        url = f"{base.rstrip('/')}/{rbs.DEFAULT_MANIFEST_FILENAME}"
        try:
            raw = rbs._default_http_fetch(url, timeout=timeout)
            m = json.loads(raw.decode("utf-8"))
            if isinstance(m, dict):
                return m
        except Exception:
            continue
    return None


def run_check_idempotent_mode(ledger_path: Optional[Path] = None) -> Dict[str, Any]:
    latest_completed = str(rbs._resolve_latest_completed_trade_date() or "").strip()[:10]
    remote_manifest = _fetch_remote_manifest_safe(timeout=8.0)
    remote_date = str((remote_manifest or {}).get("latest_trade_date") or "")[:10]
    hygiene_ok = str(((remote_manifest or {}).get("hygiene_gate") or {}).get("status") or "") == "passed"

    ledger_date = ""
    ledger_ok = True
    if ledger_path is not None and ledger_path.is_file():
        recs = load_jsonl_records(ledger_path)
        chain = verify_oos_ledger_chain(recs)
        ledger_ok = bool(chain.get("valid"))
        if recs:
            ledger_date = str(recs[-1].get("trade_date") or "")[:10]
    elif ledger_path is not None:
        ledger_ok = False

    already_up_to_date = bool(
        latest_completed
        and remote_date >= latest_completed
        and hygiene_ok
        and (ledger_path is None or (ledger_ok and ledger_date >= latest_completed))
    )

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        try:
            with open(gh_out, "a", encoding="utf-8") as f:
                f.write(f"already_up_to_date={'true' if already_up_to_date else 'false'}\n")
                f.write(f"latest_completed_trade_date={latest_completed}\n")
                f.write(f"remote_trade_date={remote_date}\n")
                f.write(f"ledger_trade_date={ledger_date}\n")
        except Exception:
            pass

    return {
        "mode": "check-idempotent",
        "already_up_to_date": already_up_to_date,
        "latest_completed_trade_date": latest_completed,
        "remote_trade_date": remote_date,
        "remote_hygiene_ok": hygiene_ok,
        "ledger_trade_date": ledger_date,
        "ledger_chain_ok": ledger_ok,
    }


def _extract_fund_nav_snapshot_from_lakehouse(
    data_dir: Path,
    codes: List[str],
    trade_date: str,
) -> Dict[str, float]:
    """从统一本地湖仓（269 精英 + 用户持仓扩展库）提取截至 `trade_date` 的真实基金复权净值快照。"""
    if not codes:
        return {}
    out: Dict[str, float] = {}
    try:
        import user_holdings_lakehouse as uhl
        df = uhl.load_unified_nav_matrix(data_dir=data_dir, codes=codes)
        if df.empty:
            return {}
        idx_str = pd.to_datetime(df.index, errors="coerce").strftime("%Y-%m-%d")
        sub = df[idx_str <= str(trade_date)[:10]]
        if sub.empty:
            sub = df
        col_map = {str(c).strip().zfill(6): c for c in sub.columns}
        for raw_c in codes:
            norm_c = str(raw_c).strip().zfill(6) if str(raw_c).strip().isdigit() else str(raw_c).strip()
            col = col_map.get(norm_c)
            if col is None:
                continue
            s = pd.to_numeric(sub[col], errors="coerce").dropna()
            if not s.empty and float(s.iloc[-1]) > 0.0:
                out[norm_c] = round(float(s.iloc[-1]), 6)
    except Exception:
        return out
    return out


def _extract_quote_nav_value(q: Any) -> Optional[float]:
    if q is None:
        return None
    if isinstance(q, (int, float)):
        v = float(q)
        return round(v, 6) if v > 0.001 else None
    for k in ("official_nav", "dwjz", "gsz", "current_nav", "latest_nav", "nav", "unit_nav"):
        raw = q.get(k) if isinstance(q, dict) else getattr(q, k, None)
        if raw is None or raw == "":
            continue
        try:
            v = float(raw)
            if v > 0.001:
                return round(v, 6)
        except (TypeError, ValueError):
            continue
    return None


def _is_placeholder_nav_holding(h: Any) -> bool:
    sh = float(getattr(h, "shares", 0.0) or 0.0)
    mv = float(getattr(h, "market_value", 0.0) or 0.0)
    hn = float(getattr(h, "current_nav", 0.0) or getattr(h, "latest_nav", 0.0) or 0.0)
    return bool(sh > 0.0 and mv > 0.0 and abs(hn - 1.0) < 1e-6 and abs(sh - mv) < 0.05)


def _infer_share_class_for_tracker(fname: str, share_class: Optional[str]) -> str:
    sc = str(share_class or "").upper().strip()
    if sc in ("A", "C", "E", "I"):
        return sc
    name = str(fname or "").strip().upper()
    if name.endswith(("C", "C类", "(C)", "（C）", "C人民币", "C美元")):
        return "C"
    return "A"


def _detect_c_replace_code_for_ledger(lid: str, holdings: Dict[str, Any]) -> Optional[str]:
    if lid == "combat_29_funds":
        return "011613"
    h = (holdings or {}).get("011613")
    if h is not None:
        days = int(getattr(h, "holding_days", 0) or 0)
        mv = float(getattr(h, "market_value", 0.0) or 0.0)
        if days >= 30 and mv >= 200.0:
            return "011613"
    return None


def _compute_smooth_target_weights_for_ledger(
    lid: str,
    snap: Dict[str, Any],
    pm: Any,
    tier: str = "C3",
) -> Dict[str, float]:
    """与 api_server._target_weights_for_ledger 等价的真实平滑目标权重计算（按资产大类权益折算 + 单基/档位上限）。"""
    import re
    from strategy_bridge import StrategyBridge

    rx = StrategyBridge.get_combat_29_vs_reconstructed_6_preset() if lid == "combat_29_funds" else {}
    if rx and rx.get("reconstructed_6_weights"):
        return dict(rx["reconstructed_6_weights"])

    holdings = getattr(pm, "holdings", None) if pm is not None else None
    avail_cash = float(getattr(pm, "available_cash", 0.0) or 0.0) if pm is not None else 0.0
    if isinstance(holdings, dict) and holdings:
        core_rows = []
        tot_eq = avail_cash
        for code, h in holdings.items():
            mv = float(getattr(h, "market_value", 0.0) or 0.0)
            if mv <= 0.01:
                continue
            tot_eq += mv
            h_days_raw = getattr(h, "holding_days", None)
            h_days = int(h_days_raw) if h_days_raw is not None else 30
            if mv < 200.0 and h_days >= 7:
                continue
            fname = str(getattr(h, "fund_name", code) or code)
            cat_label = ""
            if pm is not None and hasattr(pm, "classify_fund_asset_class"):
                try:
                    cat_label = str(pm.classify_fund_asset_class(code, fname) or "")
                except Exception:
                    cat_label = ""
            if cat_label == "纯债固收" or (
                not cat_label
                and any(k in fname for k in ("债", "纯债", "短债", "利率", "信用", "裕祥", "裕丰", "同业存单"))
                and "可转债" not in fname
            ):
                is_bond = True
                is_gold = False
                eq_weight = 0.0
            elif cat_label == "黄金对冲" or (not cat_label and any(k in fname for k in ("黄金", "贵金属"))):
                is_bond = False
                is_gold = True
                eq_weight = 0.0
            elif cat_label == "固收+/稳健FOF":
                is_bond = False
                is_gold = False
                eq_weight = 0.25
            elif cat_label == "多元均衡FOF":
                is_bond = False
                is_gold = False
                eq_weight = 0.50
            else:
                is_bond = False
                is_gold = False
                eq_weight = 1.0
            has_lock = bool(re.search(r"持有|定开", fname))
            is_c_share = _infer_share_class_for_tracker(fname, getattr(h, "share_class", None)) == "C"
            norm_c = str(code).strip().zfill(6) if str(code).strip().isdigit() else str(code).strip()
            core_rows.append((norm_c, mv, is_bond, is_gold, eq_weight, has_lock, is_c_share))

        if core_rows and tot_eq > 100.0:
            eq_cap = {"C1": 0.25, "C2": 0.45, "C3": 0.65, "C4": 0.80, "C5": 0.95}.get(str(tier).upper(), 0.65)
            single_cap = 0.28 if len(core_rows) >= 3 else (0.45 if len(core_rows) == 2 else 1.0)
            tw: Dict[str, float] = {}
            for c, mv, is_bond, is_gold, eq_weight, _, _ in core_rows:
                w = mv / tot_eq
                if (not is_bond) and (eq_weight >= 0.5) and w > single_cap + 0.03:
                    w = single_cap
                tw[c] = w
            eq_sum = sum(tw[c] * eq_weight for c, _, _, _, eq_weight, _, _ in core_rows)
            if eq_sum > eq_cap + 0.05:
                scale = eq_cap / eq_sum
                for c, _, _, _, eq_weight, _, _ in core_rows:
                    if eq_weight >= 0.5:
                        tw[c] = tw[c] * scale
            rem = max(0.0, 1.0 - sum(tw.values()))
            if rem > 0.02:
                unlocked_a_bonds = [c for c, _, is_bond, _, _, has_lock, is_c in core_rows if is_bond and not has_lock and not is_c]
                unlocked_bonds = [c for c, _, is_bond, _, _, has_lock, _ in core_rows if is_bond and not has_lock]
                anchor = unlocked_a_bonds[0] if unlocked_a_bonds else (unlocked_bonds[0] if unlocked_bonds else "002351")
                tw[anchor] = tw.get(anchor, 0.0) + rem
            s_tw = sum(tw.values())
            if s_tw > 0:
                return {k: round(v / s_tw, 4) for k, v in tw.items() if v > 0.001}

    return dict(StrategyBridge.compute_dynamic_tier_weights(tier or "C3", snap).get("weights", {}))


def _record_all_live_private_ledgers(
    data_dir: Path,
    trade_date: Optional[str] = None,
) -> Dict[str, Any]:
    """遍历所有非测试实盘账本，批量拉取真实盘后官方净值 + 真实平滑目标权重后静默留痕。"""
    import private_advice_auditor as paa
    import valuation_engine as ve_mod
    from multi_ledger_manager import MultiLedgerManager
    from strategy_bridge import StrategyBridge

    t_date = str(trade_date or dt.datetime.now().strftime("%Y-%m-%d"))[:10]
    old_env = os.environ.get("AGY2_DATA_DIR")
    os.environ["AGY2_DATA_DIR"] = str(data_dir)
    MultiLedgerManager.reset_instance()
    recorded_items: List[Dict[str, Any]] = []
    skipped_items: List[Dict[str, Any]] = []
    uh_sync_summary: Dict[str, Any] = {"status": "skipped", "requested_count": 0}
    try:
        # 前置同步全部实盘账本持仓的本地私有历史净值扩展库，确保后续留痕与 T+1/T+5/T+20 归因具备完整真净值
        try:
            import user_holdings_lakehouse as uhl
            live_ledger_codes = uhl.collect_all_live_ledger_codes(data_dir=data_dir)
            if live_ledger_codes:
                uh_sync_summary = uhl.sync_user_holdings_nav_matrix(live_ledger_codes, data_dir=data_dir)
                print(
                    f"[user_holdings_lakehouse] status={uh_sync_summary.get('status')} "
                    f"requested={uh_sync_summary.get('requested_count')} "
                    f"elite={uh_sync_summary.get('already_in_elite_count')} "
                    f"synced={uh_sync_summary.get('synced_count')} "
                    f"failed={len(uh_sync_summary.get('failed_codes') or [])} "
                    f"coverage={uh_sync_summary.get('coverage_before_pct')}%->{uh_sync_summary.get('coverage_after_pct')}% "
                    f"elapsed={uh_sync_summary.get('elapsed_sec')}s"
                )
        except Exception as exc:
            uh_sync_summary = {"status": "error", "error": str(exc)}

        mlm = MultiLedgerManager.get_instance()
        try:
            snap = StrategyBridge.get_latest_market_snapshot(force_reload=False, include_live_tail=False) or {}
        except Exception:
            snap = {}

        # 第一遍收集全部待留痕的实盘账本与去重基金代码，统一批量并发拉取真实盘后官方净值（含湖仓外基金）
        live_targets: List[Tuple[str, str, Any]] = []
        all_live_codes: List[str] = []
        for meta in mlm.list_ledgers():
            lid = str(meta.get("id") or "").strip()
            ltype = str(meta.get("type") or "live").strip().lower()
            if (
                not lid
                or bool(meta.get("is_ephemeral_test", False))
                or ltype in ("sandbox", "demo", "test")
                or lid == "combat_29_funds"
                or lid.startswith(("sandbox_", "test_", "demo_"))
            ):
                skipped_items.append({"ledger_id": lid, "reason": "non_live_or_test"})
                continue
            try:
                pm = mlm.get_pm(lid)
                holdings = getattr(pm, "holdings", {}) or {}
                if not holdings:
                    skipped_items.append({"ledger_id": lid, "reason": "empty_holdings"})
                    continue
                tier = str(meta.get("default_tier") or "C3").upper().strip()
                if tier not in DEFAULT_TIERS:
                    tier = "C3"
                live_targets.append((lid, tier, pm))
                for raw_c in holdings.keys():
                    nc = str(raw_c).strip().zfill(6) if str(raw_c).strip().isdigit() else str(raw_c).strip()
                    if nc and nc not in all_live_codes:
                        all_live_codes.append(nc)
            except Exception as exc:
                skipped_items.append({"ledger_id": lid, "reason": f"error: {exc}"})

        batch_quotes: Dict[str, Any] = {}
        if all_live_codes:
            try:
                batch_quotes = ve_mod.prefetch_batch_fund_quotes(all_live_codes) or {}
            except Exception:
                batch_quotes = {}

        for lid, tier, pm in live_targets:
            try:
                holdings = getattr(pm, "holdings", {}) or {}
                codes = [str(c).strip().zfill(6) if str(c).strip().isdigit() else str(c).strip() for c in holdings.keys()]
                lh_navs = _extract_fund_nav_snapshot_from_lakehouse(data_dir, codes, t_date)

                # 优先级：1. 批量实时/盘后官方净值 -> 2. 本地湖仓复权净值 -> 3. 非占位账本当前净值（严禁对占位持仓直接落回 1.0）
                quotes_map: Dict[str, Any] = {}
                for raw_c, h in holdings.items():
                    nc = str(raw_c).strip().zfill(6) if str(raw_c).strip().isdigit() else str(raw_c).strip()
                    q_obj = batch_quotes.get(nc) or batch_quotes.get(str(raw_c))
                    q_nav = _extract_quote_nav_value(q_obj)
                    if q_nav is not None:
                        quotes_map[nc] = q_obj if isinstance(q_obj, dict) else q_nav
                    elif nc in lh_navs:
                        quotes_map[nc] = lh_navs[nc]
                    elif not _is_placeholder_nav_holding(h):
                        hn = float(getattr(h, "current_nav", 0.0) or getattr(h, "latest_nav", 0.0) or 0.0)
                        if hn > 0.001:
                            quotes_map[nc] = round(hn, 6)

                rebal_res: Optional[Dict[str, Any]] = None
                try:
                    target_w = _compute_smooth_target_weights_for_ledger(lid, snap, pm=pm, tier=tier)
                    if target_w:
                        rebal_res = StrategyBridge.generate_ai_rebalance_orders(
                            holdings,
                            float(getattr(pm, "available_cash", 0.0) or 0.0),
                            target_w,
                            pm=pm,
                            mode="gentle",
                            min_buffer_pct=3.0,
                            c_replace=_detect_c_replace_code_for_ledger(lid, holdings),
                            core_anchor_code="002351",
                        )
                except Exception:
                    rebal_res = None

                rec_out = paa.record_ledger_advice_snapshot(
                    ledger_id=lid,
                    pm=pm,
                    tier=tier,
                    market_snapshot=snap,
                    rebalance_result=rebal_res,
                    quotes_map=quotes_map,
                    data_dir=data_dir,
                    trade_date=t_date,
                )
                recorded_items.append({
                    "ledger_id": lid,
                    "tier": tier,
                    "status": rec_out.get("status"),
                    "quality_gate": rec_out.get("quality_gate"),
                    "head_sha256": rec_out.get("head_sha256"),
                })
            except Exception as exc:
                skipped_items.append({"ledger_id": lid, "reason": f"error: {exc}"})
    finally:
        MultiLedgerManager.reset_instance()
        if old_env is None:
            os.environ.pop("AGY2_DATA_DIR", None)
        else:
            os.environ["AGY2_DATA_DIR"] = old_env

    return {
        "trade_date": t_date,
        "recorded_count": len(recorded_items),
        "skipped_count": len(skipped_items),
        "ledgers": recorded_items,
        "skipped": skipped_items,
        "user_holdings_nav_sync": uh_sync_summary,
    }


def run_local_verify_mode(
    data_dir: Path,
    ledger_path: Path,
    scorecard_path: Path,
    include_private_audit: bool = False,
    record_private_ledgers: bool = False,
) -> Dict[str, Any]:
    """本机 / NAS 无人值守双保底核验：云端已达标则同步公共包，云端漂移滞后则本机直连东财增量补齐并本地哈希链留底。"""
    started_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    latest_completed = str(rbs._resolve_latest_completed_trade_date() or "").strip()[:10]
    remote_manifest = _fetch_remote_manifest_safe(timeout=6.0)
    remote_date = str((remote_manifest or {}).get("latest_trade_date") or "")[:10]
    remote_fresh = bool(latest_completed and remote_date >= latest_completed)

    sync_source = "none"
    sync_detail: Dict[str, Any] = {}

    def _local_fallback_sync() -> Dict[str, Any]:
        import market_lakehouse as ml
        lk_res = ml.incremental_daily_sync(cooldown_minutes=0, data_dir=data_dir)
        aligned_info: Dict[str, Any] = {"status": "skipped"}
        try:
            from data_loader import DataLoader
            dl = DataLoader()
            aligned_df = dl.sync_latest_market_data()
            aligned_latest = ""
            if aligned_df is not None and not aligned_df.empty and "date" in aligned_df.columns:
                aligned_latest = str(pd.to_datetime(aligned_df["date"]).max())[:10]
            aligned_info = {
                "status": "ok",
                "rows": int(len(aligned_df)) if aligned_df is not None else 0,
                "latest_date": aligned_latest,
            }
        except Exception as exc:
            aligned_info = {"status": "error_kept_existing", "error": str(exc)}
        return {"status": lk_res.get("status", "ok"), "lakehouse": lk_res, "aligned_matrix": aligned_info}

    sync_res = rbs.sync_public_bundle_with_fallback(
        data_dir=data_dir,
        local_fallback_fn=_local_fallback_sync,
        timeout_sec=8.0,
    )
    # 若远端包已解压但自身仍落后最新已收盘交易日（remote_stale=True），额外触发一次本机直连东财补齐最后缺口
    synced_latest = str(sync_res.get("latest_date") or "")[:10]
    if (
        sync_res.get("sync_channel") == "remote_bundle"
        and sync_res.get("remote_stale")
        and latest_completed
        and synced_latest < latest_completed
    ):
        bridge_res = _local_fallback_sync()
        sync_res["local_stale_bridge"] = bridge_res
        sync_res["sync_channel"] = "remote_bundle+direct_eastmoney_bridge"
    sync_source = str(sync_res.get("source") or sync_res.get("sync_channel") or "unknown")
    sync_detail = sync_res

    pub_res = run_public_mode(
        data_dir=data_dir,
        ledger_path=ledger_path,
        scorecard_path=scorecard_path,
        dry_run=False,
    )

    private_appended = False
    private_nav_snapshot_count = 0
    if include_private_audit:
        try:
            sc = pub_res.get("scorecard") or {}
            tiers_sc = sc.get("tiers") or {}
            c3 = tiers_sc.get("C3") or {}
            w_c3 = c3.get("frozen_next_day_weights") or {}
            all_tiers_w = {
                t_k: (tiers_sc.get(t_k) or {}).get("frozen_next_day_weights") or {}
                for t_k in DEFAULT_TIERS
                if (tiers_sc.get(t_k) or {}).get("frozen_next_day_weights")
            }
            all_w_codes: List[str] = list(dict.fromkeys(
                [str(k) for k in w_c3.keys()]
                + [str(k) for tw in all_tiers_w.values() for k in tw.keys()]
            ))
            pub_td = str(pub_res.get("trade_date") or "")[:10]
            fund_nav_snap = _extract_fund_nav_snapshot_from_lakehouse(data_dir, all_w_codes, pub_td)
            private_nav_snapshot_count = len(fund_nav_snap)
            last_rec = load_jsonl_records(ledger_path)[-1] or {}
            hs_pt = ((last_rec.get("benchmarks") or {}).get("hs300_point")) or 0.0
            msig = last_rec.get("market_signal") or _extract_local_market_signal(float(hs_pt) if hs_pt else None)
            reg_code = str(msig.get("market_state_code") or msig.get("market_state") or "NEUTRAL")
            if w_c3 and float(hs_pt) > 0:
                private_appended = fal.append_daily_decision_snapshot({
                    "date": pub_td,
                    "strategy_version": _resolve_strategy_version(),
                    "git_sha": _resolve_git_sha(),
                    "regime": reg_code,
                    "verdict_action": f"SCORE_{msig.get('ten_dim_score')}_TILT_{msig.get('equity_tilt_pct')}PCT",
                    "target_weights": w_c3,
                    "tiers_weights": all_tiers_w,
                    "fund_nav_snapshot": fund_nav_snap,
                    "market_signal": msig,
                    "hs300_point": float(hs_pt),
                })
        except Exception:
            private_appended = False

    private_ledgers_summary: Optional[Dict[str, Any]] = None
    if record_private_ledgers:
        try:
            private_ledgers_summary = _record_all_live_private_ledgers(
                data_dir=data_dir,
                trade_date=str(pub_res.get("trade_date") or dt.datetime.now().strftime("%Y-%m-%d"))[:10],
            )
        except Exception as exc:
            private_ledgers_summary = {"recorded_count": 0, "skipped_count": 0, "error": str(exc)}

    report_generated = False
    try:
        from generate_live_verdict_report import generate_live_verdict_report
        generate_live_verdict_report(
            ledger_path=ledger_path,
            data_dir=data_dir,
            output_md_path=data_dir / "reports" / "live_verdict_report.md",
            output_json_path=data_dir / "reports" / "live_verdict_report.json",
        )
        report_generated = True
    except Exception:
        report_generated = False

    summary = {
        "mode": "local-verify",
        "started_at": started_at,
        "finished_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "latest_completed_trade_date": latest_completed,
        "remote_trade_date": remote_date,
        "remote_fresh": remote_fresh,
        "sync_source": sync_source,
        "sync_status": sync_detail.get("status"),
        "ledger_status": pub_res.get("status"),
        "ledger_trade_date": pub_res.get("trade_date"),
        "records_count": pub_res.get("records_count"),
        "chain_verified": bool((pub_res.get("chain_check") or {}).get("valid")),
        "head_sha256": (pub_res.get("chain_check") or {}).get("head_sha256"),
        "private_audit_appended": private_appended,
        "private_nav_snapshot_count": private_nav_snapshot_count,
        "private_ledgers_audit": private_ledgers_summary,
        "verdict_report_generated": report_generated,
    }
    status_file = data_dir / "cache" / "local_forward_tracker_last_run.json"
    _atomic_write_json(status_file, summary)
    return summary


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="AGY2 Daily Forward OOS Tracker & Immutable Hash-Chain CLI")
    parser.add_argument(
        "--mode",
        choices=("public", "local-verify", "check-idempotent"),
        default="public",
        help="Execution mode: public (append hash-chained OOS entry), local-verify (unattended backup), check-idempotent (CI skip check)",
    )
    parser.add_argument("--data-dir", type=str, default=str(ROOT_DIR / "data"))
    parser.add_argument("--ledger-path", type=str, default="")
    parser.add_argument("--scorecard-path", type=str, default="")
    parser.add_argument("--asof-date", type=str, default="")
    parser.add_argument("--dry-run", action="store_true", help="Simulate in memory without mutating disk files")
    parser.add_argument("--include-private-audit", action="store_true", help="Also mirror C3 snapshot into local private audit log")
    parser.add_argument("--record-private-ledgers", action="store_true", help="Silently archive SHA256 advice snapshots for all live private ledgers")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir).resolve()
    ledger_path = Path(args.ledger_path).resolve() if args.ledger_path else (data_dir / "processed" / "forward_oos_ledger.jsonl")
    scorecard_path = Path(args.scorecard_path).resolve() if args.scorecard_path else (data_dir / "processed" / "forward_scorecard.json")

    if args.mode == "check-idempotent":
        res = run_check_idempotent_mode(ledger_path=Path(args.ledger_path).resolve() if args.ledger_path else None)
        print(f"ALREADY_UP_TO_DATE={'true' if res['already_up_to_date'] else 'false'}")
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.mode == "local-verify":
        res = run_local_verify_mode(
            data_dir=data_dir,
            ledger_path=ledger_path,
            scorecard_path=scorecard_path,
            include_private_audit=bool(args.include_private_audit),
            record_private_ledgers=bool(args.record_private_ledgers),
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("chain_verified") else 1

    res = run_public_mode(
        data_dir=data_dir,
        ledger_path=ledger_path,
        scorecard_path=scorecard_path,
        asof_date=args.asof_date.strip() or None,
        dry_run=bool(args.dry_run),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
