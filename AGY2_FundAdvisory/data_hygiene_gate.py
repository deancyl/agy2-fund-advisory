# -*- coding: utf-8 -*-
"""
AGY2 统一数据洁净网关与原子落盘守卫 (data_hygiene_gate.py)
===========================================================
核心职责（Layer 1 机械防线）：
  1. read_single_series_parquet: 读取多标的长表（含 index_code/symbol/commodity 等识别列）时，
     强制要求传入主键过滤条件 (id_col, id_val)，物理根治 TWII 冒充 HSTECH 及多标的混读跳变；
  2. validate_price_series: 写盘前强制执行正值校验、分资产单日涨跌幅硬门禁、可选 A 股交易日历校验；
  3. atomic_write_parquet: 校验通过后写入同目录 .tmp.<pid> 再 os.replace() 原子替换，根治半截毁库；
  4. check_table_freshness: 统一交易日口径新鲜度裁决。
"""

from __future__ import annotations

import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional, Set, Tuple, Union

import numpy as np
import pandas as pd

MULTI_SERIES_ID_COLS: Tuple[str, ...] = ("index_code", "symbol", "commodity", "fund_code", "asset_code")

ASSET_MAX_DAILY_JUMP: Dict[str, float] = {
    "pure_bond": 0.03,
    "short_bond": 0.03,
    "bond": 0.05,
    "gold": 0.12,
    "commodity": 0.15,
    "equity": 0.22,
    "index": 0.22,
    "qdii": 0.22,
    "fund": 0.22,
}

# 非价格型波动率指数（如 000188.SH 中国波指 iVIX，日内 >30% 波动属正常定义）
VOLATILITY_INDEX_CODES: Set[str] = {"000188", "000188.SH"}

# 已人工/官方复核的历史真实极端行情/官方基点重置白名单 (symbol_upper, YYYY-MM-DD)
KNOWN_HISTORICAL_REBASE_WHITELIST: Set[Tuple[str, str]] = {
    ("000901.SH", "2010-04-02"),  # 中证小康指数官方编制基点重置
    ("399901.SZ", "2010-04-02"),  # 中证小康指数官方编制基点重置
    ("000901", "2010-04-02"),
    ("399901", "2010-04-02"),
    ("HSTECH", "2022-03-16"),     # 2022-03-16 国务院金稳委会议，无涨跌停港股恒生科技单日实涨 +22.20%
}

# A 股 1996-12-16 起才实行 ±10% 涨跌停制度，此前存在真实单日 >22% 历史事件（如 1992-05-21 +105%）
A_SHARE_PRICE_LIMIT_START = "1996-12-16"


def _normalize_date_str(val: Any) -> str:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return ""
    try:
        return pd.Timestamp(val).strftime("%Y-%m-%d")
    except Exception:
        s = str(val).strip()
        return s[:10] if len(s) >= 10 else s


def read_single_series_parquet(
    path: Union[str, Path],
    id_col: Optional[str] = None,
    id_val: Optional[str] = None,
    date_col: str = "date",
    value_col: str = "close",
) -> pd.Series:
    """
    安全读取单标的时序 Parquet。
    若底层文件为多标的长表（存在 MULTI_SERIES_ID_COLS 中某列且唯一值 > 1），
    未显式提供 (id_col, id_val) 或过滤后为空将直接抛出 ValueError，严禁静默混读。
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Parquet file not found: {p}")

    df = pd.read_parquet(p)
    if df is None or df.empty:
        raise ValueError(f"Empty parquet file: {p}")

    # 检测多标的长表识别列（先剥离交易所后缀 .SH/.SZ/.OF 等，避免同标的不同格式如 ['000933.SH', '000933'] 被误判为多标的）
    multi_cols = []
    for c in MULTI_SERIES_ID_COLS:
        if c in df.columns:
            norm_ids = df[c].dropna().astype(str).str.strip().str.upper().str.split(".").str[0]
            norm_ids = norm_ids[norm_ids != ""]
            if int(norm_ids.nunique()) > 1:
                multi_cols.append(c)
    if multi_cols:
        if not id_col or id_val is None or str(id_val).strip() == "":
            raise ValueError(
                f"Multi-series parquet {p.name} contains multiple entities in {multi_cols}; "
                f"must pass explicit id_col and id_val filter."
            )
        if id_col not in df.columns:
            raise ValueError(f"id_col='{id_col}' not found in {p.name} (columns={list(df.columns)})")
        target_clean = str(id_val).strip().upper()
        col_clean = df[id_col].astype(str).str.strip().str.upper()
        filtered = df[col_clean == target_clean].copy()
        if filtered.empty and "." not in target_clean:
            filtered = df[col_clean.str.split(".").str[0] == target_clean].copy()
        if filtered.empty:
            raise ValueError(f"No rows matched {id_col}='{id_val}' in {p.name}")
        df = filtered
    elif id_col and id_val is not None and id_col in df.columns:
        target_clean = str(id_val).strip().upper()
        col_clean = df[id_col].astype(str).str.strip().str.upper()
        filtered = df[col_clean == target_clean].copy()
        if filtered.empty and "." not in target_clean:
            filtered = df[col_clean.str.split(".").str[0] == target_clean].copy()
        if filtered.empty:
            raise ValueError(f"No rows matched {id_col}='{id_val}' in {p.name}")
        df = filtered

    # 解析日期列与数值列
    resolved_date_col = date_col if date_col in df.columns else None
    if resolved_date_col is None:
        for cand in ("date", "日期", "trade_date", "time"):
            if cand in df.columns:
                resolved_date_col = cand
                break
    if resolved_date_col is None:
        raise ValueError(f"Date column '{date_col}' not found in {p.name}")

    resolved_val_col = value_col if value_col in df.columns else None
    if resolved_val_col is None:
        for cand in ("close", "收盘", "adj_nav", "ac_nav", "cum_nav", "unit_nav", "nav"):
            if cand in df.columns:
                resolved_val_col = cand
                break
    if resolved_val_col is None:
        raise ValueError(f"Value column '{value_col}' not found in {p.name}")

    dt_idx = pd.to_datetime(df[resolved_date_col], errors="coerce")
    vals = pd.to_numeric(df[resolved_val_col], errors="coerce")
    valid_mask = dt_idx.notna() & vals.notna()
    s = pd.Series(vals[valid_mask].to_numpy(dtype=float), index=dt_idx[valid_mask].dt.strftime("%Y-%m-%d"))
    s = s.sort_index()
    s = s[~s.index.duplicated(keep="last")]
    return s


def _get_cn_trade_days_set() -> Optional[Set[str]]:
    try:
        try:
            from trading_calendar import CalendarParser
        except ImportError:
            from AGY2_FundAdvisory.trading_calendar import CalendarParser
        cp = CalendarParser()
        tc = cp.total_count() if callable(getattr(cp, "total_count", None)) else int(getattr(cp, "total_count", 0) or 0)
        if tc > 0:
            return {f"{d[:4]}-{d[4:6]}-{d[6:8]}" for d in cp._trade_days_str if len(d) >= 8}
    except Exception:
        pass
    return None


def validate_price_series(
    series: pd.Series,
    asset_kind: str = "equity",
    check_cn_calendar: bool = False,
    symbol: Optional[str] = None,
    allow_pre_1997_index: bool = True,
) -> Dict[str, Any]:
    """
    写盘/落库前硬洁净门禁：
      - 严禁全空或存在 <= 0 非正价格/净值；
      - 分资产单日涨跌幅硬门禁（pure_bond/short_bond<=3%、gold<=12%、equity/index/qdii<=22%）；
      - 可选 A 股交易日历校验（拦截法定节假日/周末伪随机造数行）。
    不合规时直接抛出 ValueError 阻断写入。
    """
    if series is None or len(series) == 0:
        raise ValueError("Price/NAV series is empty")

    s_num = pd.to_numeric(series, errors="coerce")
    s_valid = s_num.dropna()
    if s_valid.empty:
        raise ValueError("Price/NAV series is entirely NaN")

    if bool((s_valid <= 0.0).any()):
        bad_cnt = int((s_valid <= 0.0).sum())
        raise ValueError(f"Non-positive values detected ({bad_cnt} rows <= 0) for {symbol or asset_kind}")

    if not bool(np.isfinite(s_valid.to_numpy(dtype=float)).all()):
        raise ValueError(f"Infinite values detected for {symbol or asset_kind}")

    sym_upper = str(symbol or "").strip().upper()
    kind_key = str(asset_kind or "equity").strip().lower()
    max_jump = float(ASSET_MAX_DAILY_JUMP.get(kind_key, 0.22))

    # 校验单日涨跌幅
    max_observed_jump = 0.0
    if len(s_valid) >= 2 and sym_upper not in VOLATILITY_INDEX_CODES:
        pct = s_valid.pct_change().dropna()
        for dt_label, chg in pct.items():
            abs_chg = abs(float(chg))
            if abs_chg > max_observed_jump:
                max_observed_jump = abs_chg
            if abs_chg <= max_jump:
                continue
            dt_str = _normalize_date_str(dt_label)
            if allow_pre_1997_index and kind_key == "index" and dt_str and dt_str < A_SHARE_PRICE_LIMIT_START:
                continue
            if sym_upper and (sym_upper, dt_str) in KNOWN_HISTORICAL_REBASE_WHITELIST:
                continue
            raise ValueError(
                f"Single-day jump {chg * 100.0:+.2f}% on {dt_str or dt_label} exceeds "
                f"{kind_key} limit ({max_jump * 100.0:.1f}%) for {symbol or 'series'}"
            )

    # 可选 A 股交易日历校验
    if check_cn_calendar:
        trade_days = _get_cn_trade_days_set()
        if trade_days:
            min_cal = min(trade_days)
            max_cal = max(trade_days)
            bad_dates = []
            for idx_label in s_valid.index:
                dt_str = _normalize_date_str(idx_label)
                if not dt_str or dt_str < min_cal or dt_str > max_cal:
                    continue
                if dt_str not in trade_days:
                    # 中国公募基金在年中/年末法定节假日（06-30 / 12-31）常发布官方会计估值日净值
                    if kind_key == "fund" and dt_str[5:] in ("06-30", "12-31", "03-31", "09-30"):
                        continue
                    bad_dates.append(dt_str)
            if bad_dates:
                raise ValueError(
                    f"Non-trading-day rows detected ({len(bad_dates)}, e.g. {bad_dates[:5]}) for {symbol or asset_kind}"
                )

    return {
        "ok": True,
        "count": int(len(s_valid)),
        "max_abs_daily_jump": round(max_observed_jump, 6),
        "limit": max_jump,
    }


def atomic_write_parquet(
    df: pd.DataFrame,
    target_path: Union[str, Path],
    validate_kind: Optional[Union[str, Mapping[str, str]]] = None,
    value_col: Optional[str] = None,
    date_col: Optional[str] = None,
    check_cn_calendar: bool = False,
    symbol: Optional[str] = None,
    skip_validate_cols: Optional[Iterable[str]] = None,
    **to_parquet_kwargs: Any,
) -> Path:
    """
    洁净校验 + 原子替换写入 Parquet（同目录 .tmp.<pid>.<tid> -> os.replace）。
    """
    target = Path(target_path)
    if validate_kind is not None and df is not None and not df.empty:
        skip_set = set(skip_validate_cols or ()) | {"date", "日期", "trade_date", "time", "volume", "amount", "change", "change_pct", "daily_return", "yield_pct", "pre_close"}
        skip_set |= set(MULTI_SERIES_ID_COLS)

        idx_dates = None
        if date_col and date_col in df.columns:
            idx_dates = pd.to_datetime(df[date_col], errors="coerce").dt.strftime("%Y-%m-%d")
        elif "date" in df.columns:
            idx_dates = pd.to_datetime(df["date"], errors="coerce").dt.strftime("%Y-%m-%d")

        if value_col and value_col in df.columns:
            s = pd.Series(df[value_col].to_numpy(), index=idx_dates if idx_dates is not None else df.index)
            kind = validate_kind if isinstance(validate_kind, str) else validate_kind.get(value_col, "equity")
            validate_price_series(s, asset_kind=kind, check_cn_calendar=check_cn_calendar, symbol=symbol or value_col)
        else:
            for col in df.columns:
                if col in skip_set:
                    continue
                if not pd.api.types.is_numeric_dtype(df[col]):
                    continue
                kind = validate_kind if isinstance(validate_kind, str) else validate_kind.get(str(col), "equity")
                s = pd.Series(df[col].to_numpy(), index=idx_dates if idx_dates is not None else df.index)
                if s.notna().any():
                    validate_price_series(s, asset_kind=kind, check_cn_calendar=check_cn_calendar, symbol=str(col))

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".{target.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        df.to_parquet(tmp_path, **to_parquet_kwargs)
        os.replace(tmp_path, target)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass
        raise
    return target


def check_table_freshness(
    latest_date: Any,
    latest_completed_trade_date: Any,
    max_lag_trade_days: int = 2,
) -> Dict[str, Any]:
    """统一按 A 股交易日口径判定数据表新鲜度。"""
    latest_s = _normalize_date_str(latest_date)
    ref_s = _normalize_date_str(latest_completed_trade_date)
    if not latest_s or not ref_s:
        return {
            "is_fresh": False,
            "is_stale": True,
            "lag_trade_days": None,
            "latest_date": latest_s,
            "latest_completed_trade_date": ref_s,
        }
    if latest_s >= ref_s:
        return {
            "is_fresh": True,
            "is_stale": False,
            "lag_trade_days": 0,
            "latest_date": latest_s,
            "latest_completed_trade_date": ref_s,
        }

    lag_days = 0
    trade_days = _get_cn_trade_days_set()
    if trade_days:
        lag_days = sum(1 for d in trade_days if latest_s < d <= ref_s)
    else:
        try:
            d0 = datetime.strptime(latest_s, "%Y-%m-%d").date()
            d1 = datetime.strptime(ref_s, "%Y-%m-%d").date()
            lag_days = max(0, len(pd.bdate_range(d0, d1)) - 1)
        except Exception:
            lag_days = 999

    return {
        "is_fresh": lag_days <= int(max_lag_trade_days),
        "is_stale": lag_days > int(max_lag_trade_days),
        "lag_trade_days": int(lag_days),
        "latest_date": latest_s,
        "latest_completed_trade_date": ref_s,
    }
