# -*- coding: utf-8 -*-
"""
AGY2 公开云端双轨纸面实盘验真引擎 + 用户组合收益三归因引擎 (v2.7.3)
========================================================================
彻底升级为“历史时点去前视回测 (Track A: backtest_pit) + 生产策略纯前向实盘 (Track B: production_live)”双轨验真：
  1. Track A (`backtest_pit`):
     - 仅使用截至 T-1 的历史复权净值切片（nav_ff.loc[:prev_date]）调用 `pit_universe.build_pit_universe`
       实时重算历史绩效筛池，彻底切断今日 1/2/3 年收益、星级、经理年限与规模字段的前视泄露；
     - 采用 ffill(limit=5) 消除 QDII 净值滞后期间的虚假 0 波动；
     - 卖出按真实持有天数计费（<7 天 1.50% 惩罚性赎回费，>=7 天 0.50%）；
     - 换基卖出资金严格实行在途清算延迟（国内 T+1、QDII T+3 期间现金 0 收益）；
     - 附带 5 日分块自助法（Block Bootstrap, n=2000）90% 置信区间与残余幸存者偏差声明。
  2. Track B (`production_live`):
     - 直接调用生产推荐引擎 `goal_driven_selector.solve_goal_driven_portfolio`（C1~C5）；
     - 收盘后生成的推荐严格自下一交易日起按 T+1 收盘净值建仓/调仓（资金在途/费率同轨），
       历史已落账日期只增不改（Append-Only Immutability），绝不回填历史。
  3. 用户实盘收益三归因恒等式（β + α + 择时与交易纪律 == 总收益率）。
"""

from __future__ import annotations

import json
import math
import os
from datetime import datetime, timedelta
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

import pit_universe
import runtime_paths

INITIAL_CAPITAL = 100_000.0
BUY_FEE_RATE = 0.0012
SELL_FEE_RATE = 0.0050
PENALTY_SELL_FEE_RATE = 0.0150
DRIFT_REBALANCE_THRESHOLD = 0.08
PROD_DRIFT_THRESHOLD = 0.08
PROD_REBALANCE_INTERVAL_DAYS = 20
PROD_HOLD_LOCK_CAL_DAYS = 7
PROD_TRACK_POLICY = "v29_index_only_hysteresis"
PROD_STRATEGY_VERSION = "2.9.1"
DEFAULT_OOS_WINDOW_DAYS = 750

# 各风险档位在长期实盘跟踪轨中的真实岗位职责画像（3 年期现实目标与代表模型，告别全档套用同一 10%/12m）
TIER_LIVE_PROFILE: Dict[str, Dict[str, Any]] = {
    "C1": {"model_id": "risk_parity", "target_return_pct": 12.0, "horizon_months": 36},
    "C2": {"model_id": "all_weather", "target_return_pct": 20.0, "horizon_months": 36},
    "C3": {"model_id": "all_weather", "target_return_pct": 30.0, "horizon_months": 36},
    "C4": {"model_id": "all_weather", "target_return_pct": 42.0, "horizon_months": 36},
    "C5": {"model_id": "barbell_growth", "target_return_pct": 55.0, "horizon_months": 36},
}


def _resolve_git_sha_short() -> str:
    env_sha = str(os.environ.get("AGY2_GIT_SHA") or os.environ.get("GITHUB_SHA") or "").strip()
    if env_sha and env_sha.lower() != "unknown":
        return env_sha[:7]
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(runtime_paths.get_workspace_root()),
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        return out.decode("utf-8", errors="ignore").strip() or "unknown"
    except Exception:
        return "unknown"


def _calendar_days_between(start_date_str: str, end_date_str: str) -> int:
    """严格按中国公募 7 个自然日法规计算自然日差，非交易日索引差。"""
    try:
        d0 = datetime.strptime(str(start_date_str)[:10], "%Y-%m-%d").date()
        d1 = datetime.strptime(str(end_date_str)[:10], "%Y-%m-%d").date()
        return max(0, (d1 - d0).days)
    except Exception:
        return 0

TIER_TARGET_SPECS: Dict[str, Dict[str, Any]] = {
    "C1": {"label": "C1 稳健保本型", "bond_target": 0.72, "gold_target": 0.08, "qdii_target": 0.04, "equity_target": 0.16},
    "C2": {"label": "C2 谨慎增值型", "bond_target": 0.52, "gold_target": 0.10, "qdii_target": 0.08, "equity_target": 0.30},
    "C3": {"label": "C3 均衡全天候", "bond_target": 0.32, "gold_target": 0.12, "qdii_target": 0.12, "equity_target": 0.44},
    "C4": {"label": "C4 积极进取型", "bond_target": 0.18, "gold_target": 0.10, "qdii_target": 0.14, "equity_target": 0.58},
    "C5": {"label": "C5 激进成长型", "bond_target": 0.08, "gold_target": 0.08, "qdii_target": 0.14, "equity_target": 0.70},
}


def _get_paper_ledger_path(data_dir: Optional[Path] = None) -> Path:
    base = Path(data_dir) if data_dir is not None else runtime_paths.get_data_dir()
    return base / "processed" / "public_paper_trading_nav.json"


def _is_qdii_asset(code: str, meta_map: Dict[str, Dict[str, Any]]) -> bool:
    info = meta_map.get(code) or {}
    ac = str(info.get("asset_class") or "").lower()
    b10 = str(info.get("bucket_10") or "").lower()
    fn = str(info.get("fund_name") or "").upper()
    # 先排除标普/道琼斯冠名的纯国内 A 股指数基金（如 008163 标普中国A股红利低波50）
    if (
        "QDII" not in fn
        and "美国" not in fn
        and "美股" not in fn
        and "标普500" not in fn
        and (
            any(k in fn for k in ("标普中国", "标普A股", "中国A股", "道琼斯中国", "MSCI中国A", "标普红利"))
            or ("标普" in fn and "红利低波" in fn)
        )
    ):
        return False
    return (
        (ac == "qdii")
        or (b10 == "overseas_qdii")
        or ("QDII" in fn)
        or ("纳斯达克" in fn)
        or ("标普500" in fn)
    )


def _solve_oos_tier_weights(
    nav_slice: pd.DataFrame,
    meta_map: Dict[str, Dict[str, Any]],
    tier: str,
    incumbent_codes: Optional[set] = None,
) -> Dict[str, float]:
    """
    严格仅使用 nav_slice（截至 prev_date 历史窗口，绝无未来数据）为指定风险档位求解跨资产低波动 ERC 组合权重。
    """
    spec = TIER_TARGET_SPECS[tier]
    incumbents = incumbent_codes or set()
    if nav_slice.empty:
        return {}
    tail_valid = nav_slice.iloc[-1].dropna()
    valid_cols = [c for c in tail_valid.index if nav_slice[c].dropna().shape[0] >= 120 and c in meta_map]
    if not valid_cols:
        return {}

    sub = nav_slice[valid_cols].tail(750)
    rets = sub.pct_change().dropna(how="all")

    sleeves: Dict[str, List[Tuple[str, float, float]]] = {
        "pure_bond": [],
        "gold": [],
        "qdii": [],
        "dividend": [],
        "broad": [],
        "growth": [],
    }
    for c in valid_cols:
        r = rets[c].dropna()
        if len(r) < 60:
            continue
        vol = float(r.std() * math.sqrt(252.0))
        eq_curve = (1.0 + r).cumprod()
        max_dd = abs(float(((eq_curve - eq_curve.cummax()) / eq_curve.cummax()).min()))
        ann_ret = float((eq_curve.iloc[-1]) ** (252.0 / max(len(r), 1)) - 1.0)
        fee = float(meta_map[c].get("est_total_operating_fee") or 0.6)
        calmar = ann_ret / max(max_dd, 0.015)
        sharpe = (ann_ret - 0.018) / max(vol, 0.012)
        hyst_bonus = 0.35 if c in incumbents else 0.0
        stability_score = 0.45 * min(sharpe, 2.5) + 0.35 * min(calmar, 3.0) - 0.60 * fee - 0.80 * max_dd + hyst_bonus

        ac = str(meta_map[c].get("asset_class") or "equity").lower()
        b10 = str(meta_map[c].get("bucket_10") or "")
        fname = str(meta_map[c].get("fund_name") or "")
        is_dividend_or_bank = (
            b10 == "dividend_value"
            or any(k in fname for k in ("红利", "低波", "高股息", "银行"))
        )
        if b10 in ("short_bond", "pure_bond") or (ac == "bond" and b10 != "fixed_income_plus" and vol <= 0.045):
            bond_score = -12.0 * vol - 2.0 * max_dd - 1.0 * fee + 0.4 * min(sharpe, 3.0) + hyst_bonus
            sleeves["pure_bond"].append((c, bond_score, max(vol, 0.005)))
        elif ac == "gold" or b10 == "commodity_gold":
            sleeves["gold"].append((c, -1.5 * fee + 0.3 * min(sharpe, 2.0) + hyst_bonus, max(vol, 0.08)))
        elif ac == "qdii" or b10 == "overseas_qdii":
            sleeves["qdii"].append((c, stability_score, max(vol, 0.10)))
        elif is_dividend_or_bank:
            sleeves["dividend"].append((c, stability_score, max(vol, 0.10)))
        elif b10 == "broad_index":
            sleeves["broad"].append((c, stability_score, max(vol, 0.12)))
        elif b10 in ("sector_theme_index", "active_sector_growth", "quant_mid_small", "active_balanced_equity"):
            # 成长/科技卫星桶采用风险调整成长弹性评分，避免低波金融挤出真正成长资产
            growth_score = (
                0.40 * min(sharpe, 2.5)
                + 0.35 * min(ann_ret * 2.5, 1.5)
                + 0.25 * min(calmar, 3.0)
                - 0.35 * fee
                - 0.30 * max_dd
                + hyst_bonus
            )
            sleeves["growth"].append((c, growth_score, max(vol, 0.14)))

    for sl in sleeves:
        sleeves[sl].sort(key=lambda x: x[1], reverse=True)

    eq_w = spec["equity_target"]
    if tier in ("C1", "C2"):
        eq_plan = [("dividend", 1, eq_w * 0.65), ("broad", 1, eq_w * 0.35)]
    elif tier == "C3":
        eq_plan = [("dividend", 1, eq_w * 0.40), ("broad", 1, eq_w * 0.30), ("growth", 1, eq_w * 0.30)]
    elif tier == "C4":
        eq_plan = [("dividend", 1, eq_w * 0.25), ("broad", 1, eq_w * 0.30), ("growth", 2, eq_w * 0.45)]
    else:
        eq_plan = [("dividend", 1, eq_w * 0.20), ("broad", 1, eq_w * 0.25), ("growth", 2, eq_w * 0.55)]

    picked_weights: Dict[str, float] = {}
    alloc_plan = [
        ("pure_bond", 2, spec["bond_target"]),
        ("gold", 1, spec["gold_target"]),
        ("qdii", 1, spec["qdii_target"]),
        *eq_plan,
    ]
    for sl, cnt, target_w in alloc_plan:
        cands = sleeves.get(sl) or []
        if not cands or target_w <= 1e-6:
            continue
        chosen = cands[:cnt]
        inv_vols = [1.0 / max(v, 0.005) for _, _, v in chosen]
        tot_iv = sum(inv_vols) or 1.0
        for (c, _, _), iv in zip(chosen, inv_vols):
            picked_weights[c] = picked_weights.get(c, 0.0) + target_w * (iv / tot_iv)

    tot = sum(picked_weights.values())
    if tot <= 1e-9:
        return {}
    items = sorted(picked_weights.items(), key=lambda x: x[1], reverse=True)
    out: Dict[str, float] = {}
    acc = 0.0
    for idx, (c, w) in enumerate(items):
        if idx == len(items) - 1:
            out[c] = round(max(0.0, 1.0 - acc), 4)
        else:
            nw = round(w / tot, 4)
            out[c] = nw
            acc += nw
    return out


def _block_bootstrap_ci(
    daily_excess: List[float],
    block: int = 5,
    n_boot: int = 2000,
    seed: int = 20261130,
) -> Dict[str, Any]:
    """
    对每日超额收益序列执行移动分块自助法（Block Bootstrap），输出年化超额及其 90% 置信区间。
    样本不足 20 个交易日时返回 insufficient。
    """
    arr = np.asarray([float(x) for x in daily_excess if x is not None and math.isfinite(float(x))], dtype=float)
    n = int(arr.size)
    if n < 20:
        return {
            "status": "insufficient",
            "n_days": n,
            "ann_excess_pct": None,
            "ci90_low_pct": None,
            "ci90_high_pct": None,
            "significant": None,
        }

    ann_excess = float(np.mean(arr) * 252.0 * 100.0)
    b = max(1, min(int(block), n))
    n_blocks = int(math.ceil(n / float(b)))
    max_start = max(1, n - b + 1)

    rng = np.random.default_rng(int(seed))
    boot_means = np.empty(int(n_boot), dtype=float)
    for k in range(int(n_boot)):
        starts = rng.integers(0, max_start, size=n_blocks)
        sample = np.concatenate([arr[s:s + b] for s in starts])[:n]
        boot_means[k] = float(np.mean(sample)) * 252.0 * 100.0

    low_p = float(np.percentile(boot_means, 5.0))
    high_p = float(np.percentile(boot_means, 95.0))
    return {
        "status": "ok",
        "n_days": n,
        "ann_excess_pct": round(ann_excess, 2),
        "ci90_low_pct": round(low_p, 2),
        "ci90_high_pct": round(high_p, 2),
        "significant": bool(low_p > 0.0),
    }


def _compute_tier_metrics(history: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not history:
        empty_ci = _block_bootstrap_ci([])
        return {
            "latest_date": "",
            "latest_nav": 1.0,
            "latest_equity": INITIAL_CAPITAL,
            "total_return_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "sharpe": None,
            "win_day_rate_pct": 0.0,
            "excess_vs_hs300_pct": 0.0,
            "excess_vs_5050_pct": 0.0,
            "total_days": 0,
            "live_forward_days": 0,
            "ci_vs_hs300": empty_ci,
            "ci_vs_5050": empty_ci,
        }
    navs = np.array([float(r["nav"]) for r in history], dtype=float)
    b300s = np.array([float(r.get("bench_hs300_nav", 1.0)) for r in history], dtype=float)
    b5050s = np.array([float(r.get("bench_5050_nav", 1.0)) for r in history], dtype=float)

    peak = np.maximum.accumulate(navs)
    dds = (navs - peak) / np.maximum(peak, 1e-9) * 100.0
    max_dd = float(np.min(dds))
    if len(navs) >= 2:
        daily_rets = np.diff(navs) / np.maximum(navs[:-1], 1e-9)
        b300_rets = np.diff(b300s) / np.maximum(b300s[:-1], 1e-9)
        b5050_rets = np.diff(b5050s) / np.maximum(b5050s[:-1], 1e-9)
        ex_300 = (daily_rets - b300_rets).tolist()
        ex_5050 = (daily_rets - b5050_rets).tolist()
    else:
        daily_rets = np.array([], dtype=float)
        ex_300 = []
        ex_5050 = []

    vol = float(np.std(daily_rets, ddof=1) * math.sqrt(252.0)) if len(daily_rets) >= 2 else 0.0
    mean_r = float(np.mean(daily_rets) * 252.0) if len(daily_rets) >= 1 else 0.0
    sharpe = round((mean_r - 0.018) / vol, 2) if (len(history) >= 120 and vol > 1e-6) else None
    win_rate = round(float(np.mean(daily_rets > 0.0) * 100.0), 1) if len(daily_rets) >= 1 else 0.0

    last = history[-1]
    tot_ret = round((float(last["nav"]) - 1.0) * 100.0, 2)
    b300 = round((float(last.get("bench_hs300_nav", 1.0)) - 1.0) * 100.0, 2)
    b5050 = round((float(last.get("bench_5050_nav", 1.0)) - 1.0) * 100.0, 2)
    live_days = sum(1 for r in history if bool(r.get("is_live_appended")))

    return {
        "latest_date": str(last.get("date", "")),
        "latest_nav": round(float(last["nav"]), 4),
        "latest_equity": round(float(last["nav"]) * INITIAL_CAPITAL, 2),
        "total_return_pct": tot_ret,
        "bench_hs300_return_pct": b300,
        "bench_5050_return_pct": b5050,
        "excess_vs_hs300_pct": round(tot_ret - b300, 2),
        "excess_vs_5050_pct": round(tot_ret - b5050, 2),
        "max_drawdown_pct": round(max_dd, 2),
        "sharpe": sharpe,
        "win_day_rate_pct": win_rate,
        "total_days": len(history),
        "live_forward_days": live_days,
        "ci_vs_hs300": _block_bootstrap_ci(ex_300),
        "ci_vs_5050": _block_bootstrap_ci(ex_5050),
    }


def _load_benchmarks_series(data_dir: Path) -> Tuple[pd.Series, pd.Series]:
    aligned_path = data_dir / "processed" / "aligned_matrix_total_return.parquet"
    if not aligned_path.exists():
        aligned_path = runtime_paths.resolve_data_file("processed/aligned_matrix_total_return.parquet")
    if not aligned_path.exists():
        return pd.Series(dtype=float), pd.Series(dtype=float)
    df = pd.read_parquet(aligned_path)
    if "date" in df.columns:
        df["dt"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
        df = df.set_index("dt").sort_index()
    s300 = pd.to_numeric(df.get("H00300"), errors="coerce").dropna() if "H00300" in df.columns else pd.Series(dtype=float)
    s50 = pd.to_numeric(df.get("BENCHMARK_50_50"), errors="coerce").dropna() if "BENCHMARK_50_50" in df.columns else pd.Series(dtype=float)
    return s300, s50


def _combine_allocated_weights(
    invested_w: Dict[str, float],
    pending_buys: List[Dict[str, Any]],
) -> Dict[str, float]:
    combined: Dict[str, float] = {k: float(v) for k, v in invested_w.items() if float(v) > 1e-6}
    for pb in pending_buys:
        c = str(pb.get("code") or "")
        w = float(pb.get("weight") or 0.0)
        if c and w > 1e-6:
            combined[c] = combined.get(c, 0.0) + w
    tot = sum(combined.values()) or 1.0
    return {k: round(v / tot, 4) for k, v in combined.items() if v > 1e-6}


def _advance_portfolio_one_day(
    dt: str,
    g_idx: int,
    prev_date: str,
    nav_ff: pd.DataFrame,
    meta_map: Dict[str, Dict[str, Any]],
    date_to_idx: Dict[str, int],
    invested_w: Dict[str, float],
    pending_buys: List[Dict[str, Any]],
    entry_dates: Dict[str, str],
    inception_date: str,
    last_known_navs: Optional[Dict[str, float]] = None,
) -> Tuple[float, Dict[str, float], List[Dict[str, Any]]]:
    """
    先结算到期在途买入资金，再计算 (prev_date -> dt) 当日收益；未到期在途现金当日计 0 收益。
    若提供 last_known_navs，则对 QDII 等 T+1 延迟公布基金按“上次已入账真实净值 -> 当日可用净值”
    自动实现无损跨日补齐（不改写历史净值，且事后回填不丢收益）。
    返回 (day_ret, drifted_invested_weights, still_pending_buys) —— 所有权重按当日总资产归一化。
    """
    active_w: Dict[str, float] = dict(invested_w)
    newly_settled: set[str] = set()
    remaining_pending: List[Dict[str, Any]] = []
    for pb in pending_buys:
        if g_idx >= int(pb.get("settle_ready_idx", 0)):
            c = str(pb["code"])
            amt = float(pb["weight"])
            if amt > 1e-9:
                if c not in active_w:
                    newly_settled.add(c)
                active_w[c] = active_w.get(c, 0.0) + amt
                entry_dates.setdefault(c, dt)
        else:
            remaining_pending.append(pb)

    day_ret = 0.0
    raw_after: Dict[str, float] = {}
    for code, w in active_w.items():
        if w <= 1e-9:
            continue
        r_i = 0.0
        if code in nav_ff.columns:
            p_prev_mat = nav_ff.at[prev_date, code] if prev_date in nav_ff.index else np.nan
            p_curr = nav_ff.at[dt, code] if dt in nav_ff.index else np.nan
            if last_known_navs is not None and code not in newly_settled and code in last_known_navs and last_known_navs[code] > 0:
                p_prev = last_known_navs[code]
            else:
                p_prev = p_prev_mat
            if pd.notna(p_prev) and pd.notna(p_curr) and float(p_prev) > 0:
                r_i = float(p_curr) / float(p_prev) - 1.0
            if last_known_navs is not None and pd.notna(p_curr) and float(p_curr) > 0:
                last_known_navs[code] = float(p_curr)
        day_ret += w * r_i
        raw_after[code] = w * (1.0 + r_i)

    cash_in_transit = sum(float(pb.get("weight", 0.0)) for pb in remaining_pending)
    tot_assets = sum(raw_after.values()) + cash_in_transit
    if tot_assets <= 1e-9:
        tot_assets = 1.0

    drifted_w = {k: v / tot_assets for k, v in raw_after.items() if v > 1e-9}
    scaled_pending = []
    for pb in remaining_pending:
        scaled_pending.append({**pb, "weight": float(pb["weight"]) / tot_assets})

    return day_ret, drifted_w, scaled_pending


def _execute_rebalance_at_close(
    dt: str,
    g_idx: int,
    drifted_w: Dict[str, float],
    pending_buys: List[Dict[str, Any]],
    new_tgt: Dict[str, float],
    meta_map: Dict[str, Dict[str, Any]],
    date_to_idx: Dict[str, int],
    entry_dates: Dict[str, str],
    inception_date: str,
    min_turnover: float = 0.04,
    enforce_hold_lock: bool = False,
) -> Tuple[bool, float, float, Dict[str, float], List[Dict[str, Any]]]:
    """
    在收盘后执行调仓：
      - 严格按中国公募法规：持有 < 7 个自然日（而非交易日索引差）卖出计提 1.50% 惩罚性赎回费，否则 0.50%；
      - 必须先查 entry_dates 算清赎回费，最后再执行 entry_dates.pop(c, None)，根治清仓漏收 1.50% 惩罚费 Bug；
      - 当 enforce_hold_lock=True（Track B production_live 防乒乓迟滞模式）：
        1. 持有不足 7 个自然日的已确认持仓严禁反向卖出；
        2. 尚在途（pending_buys 未交割）的买入单严禁次日反向撤单卖出；
      - 买入按 0.12% 申购费率；增量买入资金进入在途清算队列（国内 T+1 / QDII T+3）。
    """
    effective_cur = _combine_allocated_weights(drifted_w, pending_buys)

    # Track B 强锁仓保护：保护持有 <7 自然日或尚在途资金不被次日反向卖出撤单
    eff_tgt: Dict[str, float] = dict(new_tgt)
    if enforce_hold_lock:
        pending_by_c: Dict[str, float] = {}
        for pb in pending_buys:
            pc = str(pb.get("code") or "")
            pending_by_c[pc] = pending_by_c.get(pc, 0.0) + float(pb.get("weight") or 0.0)

        locked_floors: Dict[str, float] = {}
        for c in set(effective_cur) | set(eff_tgt):
            cur_inv = float(drifted_w.get(c, 0.0))
            cur_pend = float(pending_by_c.get(c, 0.0))
            ent_dt = entry_dates.get(c, inception_date)
            held_cal = _calendar_days_between(ent_dt, dt)
            floor_w = 0.0
            if cur_pend > 1e-6:
                # 在途买入严禁反向撤单
                floor_w += cur_pend
            if cur_inv > 1e-6 and held_cal < PROD_HOLD_LOCK_CAL_DAYS:
                # 持有不足 7 个自然日严禁触发 1.50% 惩罚费卖出
                floor_w += cur_inv
            if floor_w > 1e-6:
                locked_floors[c] = floor_w

        if locked_floors:
            # 精确凸投影到 {w >= locked_floor, sum(w) == 1.0}：
            # 无论某锁定标的的目标权重是否高于其 floor，都严禁把任何锁定持仓或在途买入压低至 floor 以下！
            floors_sum = sum(locked_floors.values())
            if floors_sum >= 1.0 - 1e-6:
                eff_tgt = {c: fl / max(floors_sum, 1e-9) for c, fl in locked_floors.items() if fl > 1e-9}
            else:
                rem = 1.0 - floors_sum
                extras: Dict[str, float] = {}
                for c in set(locked_floors) | set(eff_tgt):
                    fl = float(locked_floors.get(c, 0.0))
                    ex = max(0.0, float(eff_tgt.get(c, 0.0)) - fl)
                    if ex > 1e-9:
                        extras[c] = ex
                extra_sum = sum(extras.values())
                projected: Dict[str, float] = {c: fl for c, fl in locked_floors.items() if fl > 1e-9}
                if extra_sum > 1e-9:
                    for c, ex in extras.items():
                        projected[c] = projected.get(c, 0.0) + rem * (ex / extra_sum)
                else:
                    # 无任何增量目标时按原锁仓占比保底归一化
                    projected = {c: fl / max(floors_sum, 1e-9) for c, fl in locked_floors.items() if fl > 1e-9}
                eff_tgt = {c: v for c, v in projected.items() if v > 1e-9}

    all_c = set(effective_cur) | set(eff_tgt)
    buy_turn = sum(max(0.0, eff_tgt.get(c, 0.0) - effective_cur.get(c, 0.0)) for c in all_c)
    sell_turn = sum(max(0.0, effective_cur.get(c, 0.0) - eff_tgt.get(c, 0.0)) for c in all_c)
    if (buy_turn + sell_turn) < min_turnover:
        return False, 0.0, 0.0, drifted_w, pending_buys

    sell_fee_dec = 0.0
    kept_w: Dict[str, float] = {}
    new_pending: List[Dict[str, Any]] = []

    # First keep existing pending buys up to eff_tgt
    pending_by_code: Dict[str, List[Dict[str, Any]]] = {}
    for pb in pending_buys:
        pending_by_code.setdefault(str(pb["code"]), []).append(pb)

    for c in all_c:
        tgt_val = float(eff_tgt.get(c, 0.0))
        cur_inv = float(drifted_w.get(c, 0.0))
        cur_p_list = pending_by_code.get(c, [])
        cur_p_sum = sum(float(x["weight"]) for x in cur_p_list)
        cur_tot = cur_inv + cur_p_sum

        if tgt_val >= cur_tot:
            if cur_inv > 1e-9:
                kept_w[c] = cur_inv
            for x in cur_p_list:
                new_pending.append(dict(x))
            add_w = tgt_val - cur_tot
            if add_w > 1e-6:
                s_days = 3 if _is_qdii_asset(c, meta_map) else 1
                new_pending.append({
                    "code": c,
                    "weight": add_w,
                    "rebalance_date": dt,
                    "settle_days": s_days,
                    "settle_ready_idx": g_idx + s_days + 1,
                })
                if c not in entry_dates:
                    entry_dates[c] = dt
        else:
            if enforce_hold_lock and cur_p_list:
                # 强锁仓保护：严禁撤销在途买入，全部保留 pending_buys，仅从已确认持仓 cur_inv 中减仓
                for x in cur_p_list:
                    new_pending.append(dict(x))
                kept_inv = max(0.0, tgt_val - cur_p_sum)
                if kept_inv > 1e-9:
                    kept_w[c] = min(cur_inv, kept_inv)
                    inv_sold = max(0.0, cur_inv - kept_w[c])
                else:
                    inv_sold = cur_inv
            elif tgt_val > 1e-9:
                # 非锁仓模式：优先缩减在途买入，再卖出已确认持仓（兼容 cur_inv == 0 场景）
                if cur_inv >= tgt_val:
                    kept_w[c] = tgt_val
                    inv_sold = cur_inv - tgt_val
                else:
                    if cur_inv > 1e-9:
                        kept_w[c] = cur_inv
                    rem = max(0.0, tgt_val - cur_inv)
                    for x in cur_p_list:
                        take = min(rem, float(x["weight"]))
                        if take > 1e-9:
                            new_pending.append({**x, "weight": take})
                            rem -= take
                    inv_sold = 0.0
            else:
                inv_sold = cur_inv

            # 关键账务修复：必须先基于 entry_dates 计算真实持有自然日并计提 1.50%/0.50% 赎回费，最后再 pop(c)！
            if inv_sold > 1e-9:
                ent_dt = entry_dates.get(c, inception_date)
                held_cal_days = _calendar_days_between(ent_dt, dt)
                rate = PENALTY_SELL_FEE_RATE if held_cal_days < PROD_HOLD_LOCK_CAL_DAYS else SELL_FEE_RATE
                sell_fee_dec += inv_sold * rate

            if tgt_val <= 1e-6:
                entry_dates.pop(c, None)

    buy_fee_dec = buy_turn * BUY_FEE_RATE
    total_fee_dec = buy_fee_dec + sell_fee_dec

    # Re-normalize kept + new_pending cleanly so weight invariants hold
    tot_post = sum(kept_w.values()) + sum(float(pb["weight"]) for pb in new_pending)
    if tot_post > 1e-9 and abs(tot_post - 1.0) > 1e-6:
        kept_w = {k: v / tot_post for k, v in kept_w.items()}
        new_pending = [{**pb, "weight": float(pb["weight"]) / tot_post} for pb in new_pending]

    return True, total_fee_dec, (buy_turn + sell_turn) * 50.0, kept_w, new_pending


def update_public_paper_trading_ledger(
    data_dir: Optional[Path] = None,
    oos_init_days: int = DEFAULT_OOS_WINDOW_DAYS,
) -> Dict[str, Any]:
    """
    增量推进公开云端双轨纸面实盘验真账本（Track A: backtest_pit；Track B: production_live 保留只追加）。
    """
    base = Path(data_dir) if data_dir is not None else runtime_paths.get_data_dir()
    out_path = _get_paper_ledger_path(base)

    nav_path = base / "processed" / "market_elite_nav_matrix.parquet"
    meta_path = base / "processed" / "market_elite_meta.parquet"
    if not nav_path.exists():
        nav_path = runtime_paths.resolve_data_file("processed/market_elite_nav_matrix.parquet")
    if not meta_path.exists():
        meta_path = runtime_paths.resolve_data_file("processed/market_elite_meta.parquet")
    if not nav_path.exists() or not meta_path.exists():
        return {"schema_version": "2.0", "status": "missing_lakehouse", "tiers": {}, "production_live": {}}

    nav_raw = pd.read_parquet(nav_path).sort_index()
    nav_raw.index = pd.to_datetime(nav_raw.index).strftime("%Y-%m-%d")
    nav_ff = nav_raw.ffill(limit=5)
    meta_df = pd.read_parquet(meta_path)
    meta_map: Dict[str, Dict[str, Any]] = {}
    for _, r in meta_df.iterrows():
        c = str(r.get("fund_code", "")).strip().zfill(6)
        meta_map[c] = r.to_dict()

    all_dates = list(nav_ff.index)
    if len(all_dates) < 80:
        return {"schema_version": "2.0", "status": "insufficient_history", "tiers": {}, "production_live": {}}
    date_to_idx = {d: i for i, d in enumerate(all_dates)}

    s300, s50 = _load_benchmarks_series(base)

    existing: Optional[Dict[str, Any]] = None
    if out_path.is_file():
        try:
            loaded = json.loads(out_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and loaded.get("schema_version") == "2.0" and isinstance(loaded.get("tiers"), dict) and loaded["tiers"]:
                existing = loaded
        except Exception:
            existing = None

    surv_note = pit_universe.get_pit_survivorship_note(len(nav_ff.columns))
    prod_live_existing = existing.get("production_live") if isinstance(existing, dict) else None

    is_fresh_init = existing is None
    if is_fresh_init:
        start_idx = max(65, len(all_dates) - max(10, int(oos_init_days)))
        inception_date = all_dates[start_idx]
        ledger: Dict[str, Any] = {
            "schema_version": "2.0",
            "inception_date": inception_date,
            "initial_capital": INITIAL_CAPITAL,
            "fee_model": {
                "buy_fee_rate": BUY_FEE_RATE,
                "sell_fee_rate": SELL_FEE_RATE,
                "penalty_sell_fee_rate": PENALTY_SELL_FEE_RATE,
            },
            "survivorship_note": surv_note,
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "tiers": {},
            "production_live": prod_live_existing if isinstance(prod_live_existing, dict) else {"started_at": "", "tiers": {}},
        }
    else:
        ledger = existing
        inception_date = str(ledger.get("inception_date") or all_dates[max(65, len(all_dates) - oos_init_days)])
        ledger["survivorship_note"] = surv_note
        ledger["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if not isinstance(ledger.get("production_live"), dict):
            ledger["production_live"] = {"started_at": "", "tiers": {}}

    def _bench_val(series: pd.Series, dt: str, fallback: float = 1.0) -> float:
        if series.empty:
            return fallback
        if dt in series.index:
            return float(series.loc[dt])
        le = series.loc[series.index <= dt]
        if not le.empty:
            return float(le.iloc[-1])
        return float(series.iloc[0])

    b300_base = _bench_val(s300, inception_date, 1.0)
    b50_base = _bench_val(s50, inception_date, 1.0)
    pit_min_days = min(750, max(120, date_to_idx.get(inception_date, 120) - 5))

    for tier, spec in TIER_TARGET_SPECS.items():
        t_obj = ledger["tiers"].get(tier)
        if not isinstance(t_obj, dict) or not t_obj.get("history"):
            init_slice = nav_ff.loc[:inception_date]
            pit_cols = pit_universe.build_pit_universe(init_slice, meta_df, asof=inception_date, min_history_days=pit_min_days)
            sub_cols = [c for c in pit_cols if c in init_slice.columns]
            w_init = _solve_oos_tier_weights(init_slice[sub_cols] if sub_cols else init_slice, meta_map, tier)
            t_obj = {
                "tier": tier,
                "label": spec["label"],
                "track_type": "backtest_pit",
                "survivorship_note": surv_note,
                "inception_date": inception_date,
                "current_weights": dict(w_init),
                "invested_weights": dict(w_init),
                "target_weights": dict(w_init),
                "pending_buys": [],
                "entry_dates": {c: inception_date for c in w_init},
                "rebalance_count": 0,
                "cumulative_fee_pct": 0.0,
                "history": [
                    {
                        "date": inception_date,
                        "nav": 1.0,
                        "daily_ret_pct": 0.0,
                        "bench_hs300_nav": 1.0,
                        "bench_5050_nav": 1.0,
                        "rebalanced": False,
                        "fee_pct": 0.0,
                        "is_live_appended": False,
                    }
                ],
                "rebalance_log": [
                    {
                        "date": inception_date,
                        "reason": "INITIAL_PIT_LOCK",
                        "turnover_pct": 0.0,
                        "fee_pct": 0.0,
                        "weights": dict(w_init),
                    }
                ],
            }
            ledger["tiers"][tier] = t_obj

        history: List[Dict[str, Any]] = t_obj["history"]
        last_date = str(history[-1]["date"])
        new_dates = [d for d in all_dates if d > last_date]

        cur_nav = float(history[-1]["nav"])
        invested_w: Dict[str, float] = {k: float(v) for k, v in (t_obj.get("invested_weights") or t_obj.get("current_weights") or {}).items()}
        tgt_w: Dict[str, float] = {k: float(v) for k, v in (t_obj.get("target_weights") or invested_w).items()}
        pending_buys: List[Dict[str, Any]] = list(t_obj.get("pending_buys") or [])
        entry_dates: Dict[str, str] = {str(k): str(v) for k, v in (t_obj.get("entry_dates") or {c: inception_date for c in invested_w}).items()}
        prev_date = last_date

        for dt in new_dates:
            g_idx = date_to_idx[dt]
            day_ret, drifted_w, pending_buys = _advance_portfolio_one_day(
                dt=dt,
                g_idx=g_idx,
                prev_date=prev_date,
                nav_ff=nav_ff,
                meta_map=meta_map,
                date_to_idx=date_to_idx,
                invested_w=invested_w,
                pending_buys=pending_buys,
                entry_dates=entry_dates,
                inception_date=inception_date,
            )

            # Quarterly re-selection uses STRICT <= prev_date PIT data (ZERO T lookahead!)
            cur_q = (int(dt[5:7]) - 1) // 3
            prev_q = (int(prev_date[5:7]) - 1) // 3
            quarter_changed = (dt[:4] != prev_date[:4]) or (cur_q != prev_q)
            effective_drifted = _combine_allocated_weights(drifted_w, pending_buys)
            max_drift = max((abs(effective_drifted.get(k, 0.0) - tgt_w.get(k, 0.0)) for k in set(effective_drifted) | set(tgt_w)), default=0.0)
            fee_pct_today = 0.0
            did_reb = False

            if quarter_changed or max_drift >= DRIFT_REBALANCE_THRESHOLD:
                if quarter_changed:
                    hist_slice = nav_ff.loc[:prev_date]
                    pit_cols = pit_universe.build_pit_universe(hist_slice, meta_df, asof=prev_date, min_history_days=pit_min_days)
                    sub_cols = [c for c in pit_cols if c in hist_slice.columns]
                    new_tgt = _solve_oos_tier_weights(
                        hist_slice[sub_cols] if sub_cols else hist_slice,
                        meta_map,
                        tier,
                        incumbent_codes=set(effective_drifted.keys()),
                    )
                else:
                    new_tgt = dict(tgt_w)

                if new_tgt:
                    did_reb, fee_dec, turn_pct, invested_w, pending_buys = _execute_rebalance_at_close(
                        dt=dt,
                        g_idx=g_idx,
                        drifted_w=drifted_w,
                        pending_buys=pending_buys,
                        new_tgt=new_tgt,
                        meta_map=meta_map,
                        date_to_idx=date_to_idx,
                        entry_dates=entry_dates,
                        inception_date=inception_date,
                        min_turnover=0.04,
                    )
                    if did_reb:
                        fee_pct_today = round(fee_dec * 100.0, 4)
                        day_ret -= fee_dec
                        tgt_w = dict(new_tgt)
                        t_obj["rebalance_count"] = int(t_obj.get("rebalance_count", 0)) + 1
                        t_obj["cumulative_fee_pct"] = round(float(t_obj.get("cumulative_fee_pct", 0.0)) + fee_pct_today, 4)
                        t_obj.setdefault("rebalance_log", []).append({
                            "date": dt,
                            "reason": "QUARTERLY_PIT_SCHEDULE" if quarter_changed else "DRIFT_THRESHOLD",
                            "turnover_pct": round(turn_pct, 2),
                            "fee_pct": fee_pct_today,
                            "weights": dict(new_tgt),
                        })
                    else:
                        invested_w = drifted_w
                else:
                    invested_w = drifted_w
            else:
                invested_w = drifted_w

            cur_nav = cur_nav * (1.0 + day_ret)
            b300_nav = _bench_val(s300, dt, b300_base) / max(b300_base, 1e-9)
            b50_nav = _bench_val(s50, dt, b50_base) / max(b50_base, 1e-9)

            history.append({
                "date": dt,
                "nav": round(cur_nav, 6),
                "daily_ret_pct": round(day_ret * 100.0, 4),
                "bench_hs300_nav": round(b300_nav, 6),
                "bench_5050_nav": round(b50_nav, 6),
                "rebalanced": did_reb,
                "fee_pct": fee_pct_today,
                "is_live_appended": False,
            })
            prev_date = dt

        t_obj["track_type"] = "backtest_pit"
        t_obj["survivorship_note"] = surv_note
        t_obj["invested_weights"] = {k: round(v, 4) for k, v in invested_w.items()}
        t_obj["pending_buys"] = pending_buys
        t_obj["entry_dates"] = entry_dates
        t_obj["current_weights"] = _combine_allocated_weights(invested_w, pending_buys)
        t_obj["target_weights"] = {k: round(v, 4) for k, v in tgt_w.items()}
        t_obj["holdings_detail"] = [
            {
                "fund_code": c,
                "fund_name": str((meta_map.get(c) or {}).get("fund_name", c)),
                "weight_pct": round(float(w) * 100.0, 2),
            }
            for c, w in sorted(t_obj["current_weights"].items(), key=lambda x: x[1], reverse=True)
            if float(w) > 1e-4
        ]
        t_obj["metrics"] = _compute_tier_metrics(history)

    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, out_path)
    except Exception:
        pass
    return ledger


def record_production_recommendation(
    data_dir: Optional[Path] = None,
    asof_date: Optional[str] = None,
    solver_fn: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    轨道 B（production_live）：直接调用生产推荐引擎 goal_driven_selector.solve_goal_driven_portfolio，
    记录 C1~C5 当日推荐组合，严格从下一交易日起按 T+1 收盘净值前向跟踪。只增不改，不回填历史。
    """
    base = Path(data_dir) if data_dir is not None else runtime_paths.get_data_dir()
    ledger = load_public_paper_trading_ledger(data_dir=base)
    out_path = _get_paper_ledger_path(base)

    nav_path = base / "processed" / "market_elite_nav_matrix.parquet"
    meta_path = base / "processed" / "market_elite_meta.parquet"
    if not nav_path.exists():
        nav_path = runtime_paths.resolve_data_file("processed/market_elite_nav_matrix.parquet")
    if not meta_path.exists():
        meta_path = runtime_paths.resolve_data_file("processed/market_elite_meta.parquet")
    if not nav_path.exists() or not meta_path.exists():
        return {"status": "missing_lakehouse", "errors": {}}

    nav_raw = pd.read_parquet(nav_path).sort_index()
    nav_raw.index = pd.to_datetime(nav_raw.index).strftime("%Y-%m-%d")
    nav_ff = nav_raw.ffill(limit=5)
    meta_df = pd.read_parquet(meta_path)
    meta_map: Dict[str, Dict[str, Any]] = {}
    for _, r in meta_df.iterrows():
        c = str(r.get("fund_code", "")).strip().zfill(6)
        meta_map[c] = r.to_dict()

    all_dates = list(nav_ff.index)
    if not all_dates:
        return {"status": "empty_dates", "errors": {}}
    date_to_idx = {d: i for i, d in enumerate(all_dates)}
    target_asof = str(asof_date or all_dates[-1])[:10]
    s300, s50 = _load_benchmarks_series(base)

    def _bench_val(series: pd.Series, dt: str, fallback: float = 1.0) -> float:
        if series.empty:
            return fallback
        if dt in series.index:
            return float(series.loc[dt])
        le = series.loc[series.index <= dt]
        if not le.empty:
            return float(le.iloc[-1])
        return float(series.iloc[0])

    prod = ledger.get("production_live")
    # 决策 2：若存在旧版 v2.8 未受防乒乓护栏保护的 production_live 记录，原样封存至 production_live_legacy_v28（零涂改），以干净切点开启 v2.9 index_only 新轨
    if (
        isinstance(prod, dict)
        and prod.get("tiers")
        and prod.get("track_policy") != PROD_TRACK_POLICY
    ):
        if "production_live_legacy_v28" not in ledger:
            ledger["production_live_legacy_v28"] = {
                **prod,
                "archived_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "archived_reason": "原样归档 v2.8 旧生产轨（受 full_market 选美波动 + C2 高频往返乒乓换手 + entry_dates.pop 漏计惩罚费污染），绝不事后涂改历史。",
                "anomalies": [
                    "full_market_daily_churn_ping_pong",
                    "no_20d_rebalance_hysteresis_or_7d_hold_lock",
                    "entry_dates_pop_before_penalty_fee_bug",
                ],
            }
        prod = {
            "started_at": "",
            "track_policy": PROD_TRACK_POLICY,
            "universe_mode": "index_only",
            "strategy_version": PROD_STRATEGY_VERSION,
            "git_sha": _resolve_git_sha_short(),
            "rebalance_interval_trade_days": PROD_REBALANCE_INTERVAL_DAYS,
            "drift_threshold_pp": round(PROD_DRIFT_THRESHOLD * 100.0, 1),
            "hold_lock_calendar_days": PROD_HOLD_LOCK_CAL_DAYS,
            "tiers": {},
        }
        ledger["production_live"] = prod
    elif not isinstance(prod, dict):
        prod = {
            "started_at": "",
            "track_policy": PROD_TRACK_POLICY,
            "universe_mode": "index_only",
            "strategy_version": PROD_STRATEGY_VERSION,
            "git_sha": _resolve_git_sha_short(),
            "rebalance_interval_trade_days": PROD_REBALANCE_INTERVAL_DAYS,
            "drift_threshold_pp": round(PROD_DRIFT_THRESHOLD * 100.0, 1),
            "hold_lock_calendar_days": PROD_HOLD_LOCK_CAL_DAYS,
            "tiers": {},
        }
        ledger["production_live"] = prod
    else:
        prod.setdefault("track_policy", PROD_TRACK_POLICY)
        prod.setdefault("universe_mode", "index_only")
        prod["strategy_version"] = PROD_STRATEGY_VERSION
        cur_sha = _resolve_git_sha_short()
        if cur_sha != "unknown" or not prod.get("git_sha"):
            prod["git_sha"] = cur_sha
        prod.setdefault("rebalance_interval_trade_days", PROD_REBALANCE_INTERVAL_DAYS)
        prod.setdefault("drift_threshold_pp", round(PROD_DRIFT_THRESHOLD * 100.0, 1))
        prod.setdefault("hold_lock_calendar_days", PROD_HOLD_LOCK_CAL_DAYS)

    prod_tiers = prod.setdefault("tiers", {})
    errors: Dict[str, str] = {}

    lazy_solver = solver_fn
    solver_init_err: Optional[str] = None

    def _get_solver():
        nonlocal lazy_solver, solver_init_err
        if lazy_solver is not None:
            return lazy_solver
        if solver_init_err is not None:
            return None
        try:
            from goal_driven_selector import solve_goal_driven_portfolio
            from strategy_bridge import StrategyBridge
            snap = StrategyBridge.get_latest_market_snapshot(force_reload=False)

            def _default_solver(tier_arg: str) -> Dict[str, Any]:
                prof = TIER_LIVE_PROFILE.get(
                    tier_arg,
                    {"model_id": "all_weather", "target_return_pct": 30.0, "horizon_months": 36},
                )
                return solve_goal_driven_portfolio(
                    risk_level=tier_arg,
                    fund_count=6,
                    model_id=str(prof["model_id"]),
                    target_return_pct=float(prof["target_return_pct"]),
                    horizon_months=int(prof["horizon_months"]),
                    universe_mode="index_only",
                    market_snapshot=snap,
                    investment_amount=INITIAL_CAPITAL,
                    skip_external_detail=True,
                    live_forward_only=True,
                )

            lazy_solver = _default_solver
            return lazy_solver
        except Exception as exc:
            solver_init_err = str(exc)
            return None

    for tier, spec in TIER_TARGET_SPECS.items():
        t_obj = prod_tiers.get(tier)
        need_solve = (
            (not isinstance(t_obj, dict))
            or (not t_obj.get("history"))
            or (str(t_obj.get("last_rec_date") or "") < target_asof)
        )
        rec_weights: Optional[Dict[str, float]] = None
        target_eq_pct: Optional[float] = None
        if need_solve:
            try:
                fn = _get_solver()
                if fn is None:
                    if solver_init_err:
                        errors[tier] = solver_init_err
                else:
                    res = fn(tier) or {}
                    fw = res.get("final_weights") or {}
                    if fw:
                        tot = sum(float(v) for v in fw.values()) or 1.0
                        rec_weights = {
                            str(k).strip().zfill(6): round(float(v) / tot, 4)
                            for k, v in fw.items()
                            if float(v) > 1e-6
                        }
                    target_eq_pct = res.get("target_equity_pct") or ((res.get("solver_audit") or {}).get("target_equity_pct"))
            except Exception as exc:
                errors[tier] = str(exc)

        t_obj = prod_tiers.get(tier)
        if not isinstance(t_obj, dict) or not t_obj.get("history"):
            if not rec_weights:
                continue
            start_dt = target_asof if target_asof in date_to_idx else all_dates[-1]
            if not prod.get("started_at"):
                prod["started_at"] = start_dt
            t_obj = {
                "tier": tier,
                "label": spec["label"],
                "track_type": "production_live",
                "universe_mode": "index_only",
                "strategy_version": PROD_STRATEGY_VERSION,
                "git_sha": str(prod.get("git_sha") or _resolve_git_sha_short()),
                "inception_date": start_dt,
                "last_rebalance_date": start_dt,
                "current_weights": dict(rec_weights),
                "invested_weights": dict(rec_weights),
                "target_weights": dict(rec_weights),
                "pending_buys": [],
                "entry_dates": {c: start_dt for c in rec_weights},
                "pending_recommendation": None,
                "last_rec_date": start_dt,
                "rebalance_count": 0,
                "cumulative_fee_pct": 0.0,
                "history": [
                    {
                        "date": start_dt,
                        "nav": 1.0,
                        "daily_ret_pct": 0.0,
                        "bench_hs300_nav": 1.0,
                        "bench_5050_nav": 1.0,
                        "rebalanced": False,
                        "fee_pct": 0.0,
                        "is_live_appended": True,
                        "target_equity_pct": target_eq_pct,
                    }
                ],
                "rebalance_log": [
                    {
                        "date": start_dt,
                        "reason": "PRODUCTION_INITIAL_LOCK",
                        "turnover_pct": 0.0,
                        "fee_pct": 0.0,
                        "weights": dict(rec_weights),
                    }
                ],
            }
            prod_tiers[tier] = t_obj
        else:
            history = t_obj["history"]
            inc_dt = str(t_obj.get("inception_date") or history[0]["date"])
            last_dt = str(history[-1]["date"])
            new_dates = [d for d in all_dates if last_dt < d <= target_asof]

            b300_base = _bench_val(s300, inc_dt, 1.0)
            b50_base = _bench_val(s50, inc_dt, 1.0)
            cur_nav = float(history[-1]["nav"])
            invested_w: Dict[str, float] = {k: float(v) for k, v in (t_obj.get("invested_weights") or t_obj.get("current_weights") or {}).items()}
            tgt_w: Dict[str, float] = {k: float(v) for k, v in (t_obj.get("target_weights") or invested_w).items()}
            pending_buys: List[Dict[str, Any]] = list(t_obj.get("pending_buys") or [])
            entry_dates: Dict[str, str] = {str(k): str(v) for k, v in (t_obj.get("entry_dates") or {}).items()}
            pending_rec = t_obj.get("pending_recommendation")
            # 维护每只持仓基金“上次已入账净值”，自动跨日补齐 QDII T+1 事后回填收益（零篡改历史净值）
            raw_lk = t_obj.get("last_known_navs")
            last_known_navs: Dict[str, float] = {
                str(k): float(v) for k, v in (raw_lk or {}).items() if v is not None and float(v) > 0
            }
            if not last_known_navs and last_dt in nav_ff.index:
                for _c in invested_w:
                    if _c in nav_ff.columns:
                        _v0 = nav_ff.at[last_dt, _c]
                        if pd.notna(_v0) and float(_v0) > 0:
                            last_known_navs[_c] = float(_v0)
            prev_date = last_dt

            for dt in new_dates:
                g_idx = date_to_idx[dt]
                day_ret, drifted_w, pending_buys = _advance_portfolio_one_day(
                    dt=dt,
                    g_idx=g_idx,
                    prev_date=prev_date,
                    nav_ff=nav_ff,
                    meta_map=meta_map,
                    date_to_idx=date_to_idx,
                    invested_w=invested_w,
                    pending_buys=pending_buys,
                    entry_dates=entry_dates,
                    inception_date=inc_dt,
                    last_known_navs=last_known_navs,
                )

                fee_pct_today = 0.0
                did_reb = False
                # T+1 防乒乓再平衡纪律护栏：
                #   1. 默认每 20 个交易日（月度）定期再平衡，或单资产/组合漂移 >= 8.0pp 才允许提前调仓；
                #   2. 强锁仓保护 (enforce_hold_lock=True)：持有 <7 自然日或尚在途资金严禁次日反向卖出撤单。
                last_reb_dt = str(t_obj.get("last_rebalance_date") or inc_dt)
                trade_days_since_reb = max(0, g_idx - date_to_idx.get(last_reb_dt, g_idx))
                if isinstance(pending_rec, dict) and str(pending_rec.get("generated_on", "")) < dt:
                    cand_w = {str(k): float(v) for k, v in (pending_rec.get("weights") or {}).items()}
                    if cand_w:
                        effective_cur = _combine_allocated_weights(drifted_w, pending_buys)
                        # 区分“已持仓相对原锁定目标 tgt_w 的自然行情漂移”与“模型换基新推荐”：
                        # 提前再平衡仅由自然涨跌漂移 >= 8pp 触发；模型新推荐换基须等满 20 个交易日定期窗口（严防绕过冷却期）
                        nat_max_diff = max(
                            (abs(effective_cur.get(k, 0.0) - tgt_w.get(k, 0.0)) for k in set(effective_cur) | set(tgt_w)),
                            default=0.0,
                        )
                        nat_l1_half = 0.5 * sum(
                            abs(effective_cur.get(k, 0.0) - tgt_w.get(k, 0.0))
                            for k in set(effective_cur) | set(tgt_w)
                        )
                        periodic_due = trade_days_since_reb >= PROD_REBALANCE_INTERVAL_DAYS
                        drift_triggered = (nat_max_diff >= PROD_DRIFT_THRESHOLD) or (nat_l1_half >= PROD_DRIFT_THRESHOLD)
                        if periodic_due or drift_triggered:
                            did_reb, fee_dec, turn_pct, invested_w, pending_buys = _execute_rebalance_at_close(
                                dt=dt,
                                g_idx=g_idx,
                                drifted_w=drifted_w,
                                pending_buys=pending_buys,
                                new_tgt=cand_w,
                                meta_map=meta_map,
                                date_to_idx=date_to_idx,
                                entry_dates=entry_dates,
                                inception_date=inc_dt,
                                min_turnover=0.04,
                                enforce_hold_lock=True,
                            )
                            if did_reb:
                                fee_pct_today = round(fee_dec * 100.0, 4)
                                day_ret -= fee_dec
                                tgt_w = _combine_allocated_weights(invested_w, pending_buys)
                                t_obj["last_rebalance_date"] = dt
                                t_obj["rebalance_count"] = int(t_obj.get("rebalance_count", 0)) + 1
                                t_obj["cumulative_fee_pct"] = round(float(t_obj.get("cumulative_fee_pct", 0.0)) + fee_pct_today, 4)
                                t_obj.setdefault("rebalance_log", []).append({
                                    "date": dt,
                                    "reason": "PRODUCTION_MONTHLY_20D" if periodic_due else "PRODUCTION_DRIFT_8PP",
                                    "turnover_pct": round(turn_pct, 2),
                                    "fee_pct": fee_pct_today,
                                    "weights": dict(tgt_w),
                                })
                            else:
                                invested_w = drifted_w
                        else:
                            invested_w = drifted_w
                    else:
                        invested_w = drifted_w
                    pending_rec = None
                else:
                    invested_w = drifted_w

                cur_nav = cur_nav * (1.0 + day_ret)
                b300_nav = _bench_val(s300, dt, b300_base) / max(b300_base, 1e-9)
                b50_nav = _bench_val(s50, dt, b50_base) / max(b50_base, 1e-9)
                history.append({
                    "date": dt,
                    "nav": round(cur_nav, 6),
                    "daily_ret_pct": round(day_ret * 100.0, 4),
                    "bench_hs300_nav": round(b300_nav, 6),
                    "bench_5050_nav": round(b50_nav, 6),
                    "rebalanced": did_reb,
                    "fee_pct": fee_pct_today,
                    "is_live_appended": True,
                })
                prev_date = dt

            # Store today's newly generated recommendation for T+1 execution on the next trading date
            if rec_weights and str(t_obj.get("last_rec_date") or "") < target_asof:
                pending_rec = {
                    "generated_on": target_asof,
                    "weights": rec_weights,
                    "target_equity_pct": target_eq_pct,
                }
                t_obj["last_rec_date"] = target_asof

            t_obj["invested_weights"] = {k: round(v, 4) for k, v in invested_w.items()}
            t_obj["pending_buys"] = pending_buys
            t_obj["entry_dates"] = entry_dates
            t_obj["pending_recommendation"] = pending_rec
            t_obj["last_known_navs"] = {k: round(v, 6) for k, v in last_known_navs.items() if k in invested_w}
            t_obj["current_weights"] = _combine_allocated_weights(invested_w, pending_buys)
            t_obj["target_weights"] = {k: round(v, 4) for k, v in tgt_w.items()}

        t_obj["holdings_detail"] = [
            {
                "fund_code": c,
                "fund_name": str((meta_map.get(c) or {}).get("fund_name", c)),
                "weight_pct": round(float(w) * 100.0, 2),
            }
            for c, w in sorted(t_obj["current_weights"].items(), key=lambda x: x[1], reverse=True)
            if float(w) > 1e-4
        ]
        t_obj["metrics"] = _compute_tier_metrics(t_obj["history"])

    ledger["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, out_path)
    except Exception:
        pass
    return {"status": "ok" if not errors else "partial", "asof_date": target_asof, "errors": errors, "tiers": len(prod_tiers)}


def load_public_paper_trading_ledger(data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """读取公开云端双轨纸面实盘验真账本；缺失或为旧版 schema 时即时重建。"""
    base = Path(data_dir) if data_dir is not None else runtime_paths.get_data_dir()
    p = _get_paper_ledger_path(base)
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if (
                isinstance(data, dict)
                and data.get("schema_version") == "2.0"
                and isinstance(data.get("tiers"), dict)
                and data["tiers"]
            ):
                return data
        except Exception:
            pass
    return update_public_paper_trading_ledger(data_dir=base)


def _summarize_tiers_dict(
    tiers_dict: Dict[str, Any],
    default_inception: str,
    track_type: str,
    default_surv_note: str,
) -> List[Dict[str, Any]]:
    tiers_out: List[Dict[str, Any]] = []
    for t_key in ("C1", "C2", "C3", "C4", "C5"):
        t_obj = (tiers_dict or {}).get(t_key)
        if not t_obj:
            continue
        m = t_obj.get("metrics") or {}
        hist = t_obj.get("history") or []
        tiers_out.append({
            "tier": t_key,
            "label": t_obj.get("label", t_key),
            "track_type": t_obj.get("track_type", track_type),
            "survivorship_note": t_obj.get("survivorship_note", default_surv_note),
            "inception_date": t_obj.get("inception_date", default_inception),
            "latest_date": m.get("latest_date", ""),
            "latest_nav": m.get("latest_nav", 1.0),
            "latest_equity": m.get("latest_equity", INITIAL_CAPITAL),
            "total_return_pct": m.get("total_return_pct", 0.0),
            "bench_hs300_return_pct": m.get("bench_hs300_return_pct", 0.0),
            "bench_5050_return_pct": m.get("bench_5050_return_pct", 0.0),
            "excess_vs_hs300_pct": m.get("excess_vs_hs300_pct", 0.0),
            "excess_vs_5050_pct": m.get("excess_vs_5050_pct", 0.0),
            "max_drawdown_pct": m.get("max_drawdown_pct", 0.0),
            "sharpe": m.get("sharpe"),
            "win_day_rate_pct": m.get("win_day_rate_pct", 0.0),
            "total_days": m.get("total_days", 0),
            "live_forward_days": m.get("live_forward_days", 0),
            "ci_vs_hs300": m.get("ci_vs_hs300"),
            "ci_vs_5050": m.get("ci_vs_5050"),
            "rebalance_count": int(t_obj.get("rebalance_count", 0)),
            "cumulative_fee_pct": float(t_obj.get("cumulative_fee_pct", 0.0)),
            "holdings_detail": t_obj.get("holdings_detail") or [],
            "recent_curve": [
                {
                    "date": h["date"],
                    "nav": round(float(h["nav"]), 4),
                    "bench_hs300_nav": round(float(h.get("bench_hs300_nav", 1.0)), 4),
                    "bench_5050_nav": round(float(h.get("bench_5050_nav", 1.0)), 4),
                }
                for h in hist[-60:]
            ],
        })
    return tiers_out


def summarize_paper_trading_compact(ledger: Dict[str, Any]) -> Dict[str, Any]:
    """生成轻量双轨摘要（嵌入 Android bundle_meta.json 及 API 看板）。"""
    inc_dt = str(ledger.get("inception_date", ""))
    surv_note = str(ledger.get("survivorship_note") or "")
    tiers_out = _summarize_tiers_dict(
        ledger.get("tiers") or {},
        default_inception=inc_dt,
        track_type="backtest_pit",
        default_surv_note=surv_note,
    )
    prod_raw = ledger.get("production_live") or {}
    prod_tiers = _summarize_tiers_dict(
        prod_raw.get("tiers") or {},
        default_inception=str(prod_raw.get("started_at", "")),
        track_type="production_live",
        default_surv_note="",
    )
    prod_days = max((int(t.get("live_forward_days") or 0) for t in prod_tiers), default=0)
    return {
        "schema_version": str(ledger.get("schema_version", "2.0")),
        "inception_date": inc_dt,
        "updated_at": ledger.get("updated_at", ""),
        "initial_capital": INITIAL_CAPITAL,
        "survivorship_note": surv_note,
        "tiers": tiers_out,
        "production_live": {
            "started_at": str(prod_raw.get("started_at", "")),
            "track_policy": str(prod_raw.get("track_policy", PROD_TRACK_POLICY)),
            "universe_mode": str(prod_raw.get("universe_mode", "index_only")),
            "strategy_version": str(prod_raw.get("strategy_version", PROD_STRATEGY_VERSION)),
            "git_sha": str(prod_raw.get("git_sha", "")),
            "live_forward_days": prod_days,
            "has_legacy_v28_archive": bool(ledger.get("production_live_legacy_v28")),
            "tiers": prod_tiers,
        },
    }


# =========================================================================
# 用户实盘收益三归因引擎 (β + α + 择时与交易纪律 == 总收益率)
# =========================================================================

def _map_asset_to_benchmark_col(code: str, name: str, asset_class: str) -> str:
    n = str(name or "")
    ac = str(asset_class or "").lower()
    if ac == "bond" or any(k in n for k in ("债", "固收", "裕祥", "裕丰")):
        return "H11009"
    if ac == "gold" or "黄金" in n:
        return "AU9999"
    if "红利" in n or "低波" in n:
        return "H30269"
    if "科创" in n or "芯片" in n or "半导体" in n or "300" in n:
        return "H00300"
    if "500" in n or "中盘" in n:
        return "H00905"
    if "1000" in n:
        return "H00852"
    if "标普" in n or "纳斯达克" in n or "纳指" in n or ac == "qdii":
        return "NDX"
    return "BENCHMARK_50_50"


def compute_three_way_return_attribution(
    holdings: Dict[str, Any],
    data_dir: Optional[Path] = None,
    shadow_comp: Optional[Dict[str, Any]] = None,
    forward_audit: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    严格满足会计恒等式：
      total_return_pct == market_beta_pct + selection_alpha_pct + timing_discipline_pct
    """
    if not holdings:
        return {
            "has_holdings": False,
            "total_cost": 0.0,
            "total_market_value": 0.0,
            "total_return_pct": 0.0,
            "market_beta_pct": 0.0,
            "selection_alpha_pct": 0.0,
            "timing_discipline_pct": 0.0,
            "identity_residual_pct": 0.0,
            "verdict": "当前账本暂无持仓，导入实盘持仓后即可自动拆解收益来源。",
            "fund_breakdown": [],
            "decision_hit_rate": None,
        }

    base = Path(data_dir) if data_dir is not None else runtime_paths.get_data_dir()
    aligned_path = base / "processed" / "aligned_matrix_total_return.parquet"
    if not aligned_path.exists():
        aligned_path = runtime_paths.resolve_data_file("processed/aligned_matrix_total_return.parquet")
    nav_path = base / "processed" / "market_elite_nav_matrix.parquet"
    if not nav_path.exists():
        nav_path = runtime_paths.resolve_data_file("processed/market_elite_nav_matrix.parquet")

    am_df = pd.read_parquet(aligned_path).sort_values("date") if aligned_path.exists() else pd.DataFrame()
    nav_df = pd.read_parquet(nav_path).sort_index() if nav_path.exists() else pd.DataFrame()

    try:
        try:
            from trading_calendar import CalendarParser as _PTCalParser
        except ImportError:
            from AGY2_FundAdvisory.trading_calendar import CalendarParser as _PTCalParser
        _cal_parser = _PTCalParser()
        _pt_tc = _cal_parser.total_count() if callable(getattr(_cal_parser, "total_count", None)) else int(getattr(_cal_parser, "total_count", 0) or 0)
        if _pt_tc <= 0:
            _cal_parser = None
    except Exception:
        _cal_parser = None
    _cal_today = datetime.now().date()

    def _calendar_to_trade_lookback(cal_days: int) -> int:
        d_clamped = max(1, min(int(cal_days), 750))
        if _cal_parser is not None:
            try:
                start_d = _cal_today - timedelta(days=d_clamped)
                td_cnt = int(_cal_parser.count_trade_days(start_d, _cal_today))
                if td_cnt >= 2:
                    return td_cnt - 1
            except Exception:
                pass
        return max(1, int(round(d_clamped * 242.0 / 365.0)))

    def _window_return_pct(col: str, days: int) -> float:
        d_clamped = max(1, min(int(days), 750))
        eff_col = col
        if col == "BOND_PROXY":
            if not am_df.empty and "H11009" in am_df.columns:
                eff_col = "H11009"
            elif not am_df.empty and "930609" in am_df.columns:
                eff_col = "930609"
            else:
                # 仅在离线缺失债券指数列时兜底（按自然日 365 折算）
                return round(3.2 * (d_clamped / 365.0), 4)
        if am_df.empty or eff_col not in am_df.columns:
            return 0.0
        s = pd.to_numeric(am_df[eff_col], errors="coerce").dropna()
        if len(s) < 2:
            return 0.0
        lookback = min(len(s) - 1, _calendar_to_trade_lookback(d_clamped))
        v0 = float(s.iloc[-1 - lookback])
        v1 = float(s.iloc[-1])
        return round((v1 / v0 - 1.0) * 100.0, 4) if v0 > 0 else 0.0

    def _fund_buyhold_return_pct(code: str, days: int) -> Optional[float]:
        if nav_df.empty or code not in nav_df.columns:
            return None
        s = pd.to_numeric(nav_df[code], errors="coerce").dropna()
        if len(s) < 2:
            return None
        lookback = min(len(s) - 1, _calendar_to_trade_lookback(days))
        v0 = float(s.iloc[-1 - lookback])
        v1 = float(s.iloc[-1])
        return round((v1 / v0 - 1.0) * 100.0, 4) if v0 > 0 else None

    total_cost = 0.0
    total_mv = 0.0
    weighted_beta = 0.0
    weighted_alpha = 0.0
    breakdown: List[Dict[str, Any]] = []

    for raw_c, h in holdings.items():
        c = str(raw_c).strip().zfill(6)
        sh = float(getattr(h, "shares", 0.0) if not isinstance(h, dict) else h.get("shares", 0.0))
        nav = float(getattr(h, "current_nav", 1.0) if not isinstance(h, dict) else h.get("current_nav", 1.0))
        cost = float(getattr(h, "cost_price", nav) if not isinstance(h, dict) else h.get("cost_price", nav))
        h_days = int(getattr(h, "holding_days", 30) if not isinstance(h, dict) else h.get("holding_days", 30))
        fname = str(getattr(h, "fund_name", c) if not isinstance(h, dict) else h.get("fund_name", c))
        ac = str(getattr(h, "asset_class", "") if not isinstance(h, dict) else h.get("asset_class", ""))

        mv = sh * nav
        cb = sh * cost
        if cb <= 0:
            continue
        total_cost += cb
        total_mv += mv

        actual_ret_pct = (mv / cb - 1.0) * 100.0
        bench_col = _map_asset_to_benchmark_col(c, fname, ac)
        beta_pct = _window_return_pct(bench_col, h_days)
        bh_ret = _fund_buyhold_return_pct(c, h_days)
        if bh_ret is not None:
            alpha_pct = bh_ret - beta_pct
        else:
            alpha_pct = actual_ret_pct - beta_pct

        weighted_beta += cb * beta_pct
        weighted_alpha += cb * alpha_pct
        breakdown.append({
            "fund_code": c,
            "fund_name": fname,
            "benchmark": bench_col,
            "holding_days": h_days,
            "cost_basis": round(cb, 2),
            "market_value": round(mv, 2),
            "total_return_pct": round(actual_ret_pct, 2),
            "market_beta_pct": round(beta_pct, 2),
            "selection_alpha_pct": round(alpha_pct, 2),
            "timing_discipline_pct": round(actual_ret_pct - beta_pct - alpha_pct, 2),
        })

    if total_cost <= 0:
        total_ret = 0.0
        port_beta = 0.0
        port_alpha = 0.0
    else:
        total_ret = round((total_mv / total_cost - 1.0) * 100.0, 2)
        port_beta = round(weighted_beta / total_cost, 2)
        port_alpha = round(weighted_alpha / total_cost, 2)

    shadow_alpha_override = None
    if isinstance(shadow_comp, dict) and shadow_comp.get("has_baseline"):
        s_live = shadow_comp.get("live_return_pct")
        s_base = shadow_comp.get("shadow_return_pct")
        if s_live is not None and s_base is not None:
            shadow_alpha_override = round(float(s_live) - float(s_base), 2)

    port_timing = round(total_ret - port_beta - port_alpha, 2)
    residual = round((port_beta + port_alpha + port_timing) - total_ret, 4)

    if port_alpha > 0.5 and port_timing >= -0.3:
        verdict = f"选基超额 (+{port_alpha:.2f}%) 与交易纪律 ({port_timing:+.2f}%) 均为正贡献，超越对应市场基准。"
    elif port_timing < -1.0:
        verdict = f"择时/加减仓损耗 ({port_timing:+.2f}%) 拖累了总收益，建议减少情绪化追涨杀跌，严守分批调仓纪律。"
    elif port_alpha < -1.0:
        verdict = f"所选基金整体跑输对应资产基准 ({port_alpha:+.2f}%)，建议对照量化实验室替换低性价比标的。"
    else:
        verdict = f"组合收益主要由市场 Beta ({port_beta:+.2f}%) 驱动，选基 Alpha ({port_alpha:+.2f}%) 与纪律 ({port_timing:+.2f}%) 保持平稳。"

    hit_rate = None
    if isinstance(forward_audit, dict):
        eval_cnt = int(forward_audit.get("evaluated_count") or 0)
        win_cnt = int(forward_audit.get("win_count") or 0)
        hit_rate = {
            "evaluated_decisions": eval_cnt,
            "win_count": win_cnt,
            "win_rate_pct": round(win_cnt / eval_cnt * 100.0, 1) if eval_cnt > 0 else None,
            "avg_excess_vs_hs300_pct": forward_audit.get("avg_excess_return_pct"),
            "shadow_discipline_delta_pct": shadow_alpha_override,
        }

    breakdown.sort(key=lambda x: x["market_value"], reverse=True)
    return {
        "has_holdings": True,
        "total_cost": round(total_cost, 2),
        "total_market_value": round(total_mv, 2),
        "total_return_pct": total_ret,
        "market_beta_pct": port_beta,
        "selection_alpha_pct": port_alpha,
        "timing_discipline_pct": port_timing,
        "identity_residual_pct": residual,
        "shadow_discipline_delta_pct": shadow_alpha_override,
        "verdict": verdict,
        "fund_breakdown": breakdown[:20],
        "decision_hit_rate": hit_rate,
    }
