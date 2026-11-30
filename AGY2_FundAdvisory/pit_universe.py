# -*- coding: utf-8 -*-
"""
AGY2 历史时点（Point-in-Time）去前视候选池构建器
====================================================
严禁使用市场元数据快照中基于“今日”后验结果计算的任何绩效/评级/经理/规模字段
（严禁读取 return_*, five_star_cnt, max_star, mgr_*, real_scale_yi, screen_score），
仅允许读取静态身份属性与截至 `asof` 日期之前（含当日）的复权净值切片，
在每个风格桶内实时重算滚动 1/2/3 年收益、回撤与费率效率，筛选历史当时可得的候选池。
"""

from __future__ import annotations

import math
from typing import Any, Dict, List

import numpy as np
import pandas as pd


_ACTIVE_BUCKETS = {
    "active_balanced_equity",
    "active_sector_growth",
    "quant_mid_small",
}


def get_pit_survivorship_note(eligible_count: int) -> str:
    return (
        f"候选池限于当前存续的 {int(eligible_count)} 只基金，已清盘基金无法纳入，回测结果仍可能偏高"
    )


def _pct_rank(s: pd.Series) -> pd.Series:
    return s.rank(pct=True, na_option="bottom").fillna(0.5)


def _slice_nav_asof(nav_df: pd.DataFrame, asof: str) -> pd.DataFrame:
    if nav_df.empty:
        return nav_df
    idx = nav_df.index
    if isinstance(idx, pd.DatetimeIndex):
        cutoff = pd.Timestamp(str(asof)[:10])
        return nav_df.loc[idx <= cutoff]
    asof_str = str(asof)[:10]
    str_idx = pd.Index([str(x)[:10] for x in idx])
    mask = str_idx <= asof_str
    return nav_df.iloc[mask]


def build_pit_universe(
    nav_df: pd.DataFrame,
    meta_df: pd.DataFrame,
    asof: str,
    min_history_days: int = 750,
) -> List[str]:
    """
    严格基于 `<= asof` 的净值切片构建历史时点（Point-in-Time）候选基金列表。
    仅允许使用 meta_df 中的静态字段: fund_code, fund_name, bucket_10, asset_class, est_total_operating_fee。
    """
    if nav_df is None or nav_df.empty or meta_df is None or meta_df.empty:
        return []

    nav_slice = _slice_nav_asof(nav_df, asof).sort_index()
    if nav_slice.empty:
        return []

    # Strictly extract only static identity & fee fields (zero today-only posterior columns)
    static_rows: List[Dict[str, Any]] = []
    for _, r in meta_df.iterrows():
        code = str(r.get("fund_code") or "").strip().zfill(6)
        if not code or code not in nav_slice.columns:
            continue
        s = pd.to_numeric(nav_slice[code], errors="coerce").dropna()
        if len(s) < int(min_history_days):
            continue

        # Recompute trailing 1y / 2y / 3y returns & 3y max drawdown strictly inside <= asof
        s3 = s.tail(min(750, len(s)))
        p_now = float(s3.iloc[-1])
        p_3y = float(s3.iloc[0])
        s2 = s.tail(min(500, len(s)))
        p_2y = float(s2.iloc[0])
        s1 = s.tail(min(250, len(s)))
        p_1y = float(s1.iloc[0])

        ret_3y = (p_now / p_3y - 1.0) if p_3y > 0 else 0.0
        ret_2y = (p_now / p_2y - 1.0) if p_2y > 0 else 0.0
        ret_1y = (p_now / p_1y - 1.0) if p_1y > 0 else 0.0

        peak = s3.cummax()
        dd_series = (s3 - peak) / peak.replace(0.0, np.nan)
        max_dd = abs(float(dd_series.min())) if not dd_series.empty and np.isfinite(dd_series.min()) else 0.25

        raw_fee = r.get("est_total_operating_fee")
        try:
            fee = float(raw_fee) if raw_fee is not None and pd.notna(raw_fee) else 0.60
        except Exception:
            fee = 0.60

        static_rows.append(
            {
                "fund_code": code,
                "fund_name": str(r.get("fund_name") or code),
                "bucket_10": str(r.get("bucket_10") or "broad_index"),
                "asset_class": str(r.get("asset_class") or "equity"),
                "est_total_operating_fee": fee,
                "pit_return_3y": float(ret_3y),
                "pit_return_2y": float(ret_2y),
                "pit_return_1y": float(ret_1y),
                "pit_max_dd": float(max_dd),
            }
        )

    if not static_rows:
        return []

    df = pd.DataFrame(static_rows)
    picked: List[str] = []
    for b10, grp in df.groupby("bucket_10", sort=False):
        g = grp.copy()
        r3 = _pct_rank(g["pit_return_3y"])
        r2 = _pct_rank(g["pit_return_2y"])
        r1 = _pct_rank(g["pit_return_1y"])
        fee_s = 1.0 - _pct_rank(g["est_total_operating_fee"])
        dd_s = 1.0 - _pct_rank(g["pit_max_dd"])

        if str(b10) in _ACTIVE_BUCKETS:
            g["pit_score"] = 0.35 * r3 + 0.25 * r2 + 0.15 * r1 + 0.15 * dd_s + 0.10 * fee_s
        else:
            g["pit_score"] = 0.30 * r3 + 0.20 * r2 + 0.10 * r1 + 0.20 * dd_s + 0.20 * fee_s

        g = g.sort_values(["pit_score", "fund_code"], ascending=[False, True])
        keep_n = len(g) if len(g) <= 3 else max(3, int(math.ceil(len(g) * 0.50)))
        picked.extend(g["fund_code"].head(keep_n).tolist())

    # Deduplicate preserving order
    seen = set()
    out: List[str] = []
    for c in picked:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


def build_pit_universe_with_note(
    nav_df: pd.DataFrame,
    meta_df: pd.DataFrame,
    asof: str,
    min_history_days: int = 750,
) -> Dict[str, Any]:
    codes = build_pit_universe(nav_df, meta_df, asof=asof, min_history_days=min_history_days)
    return {
        "asof": str(asof)[:10],
        "fund_codes": codes,
        "eligible_count": len(codes),
        "survivorship_note": get_pit_survivorship_note(len(codes)),
    }
