# -*- coding: utf-8 -*-
"""
AGY2 User Holdings Historical NAV Lakehouse Extension (user_holdings_lakehouse.py)
===================================================================================
面向真实用户持仓的本地私有历史复权/累计净值扩展湖仓（严格受 `.gitignore` 隔离，零污染 269 公开精英池）：
  1. 对用户实盘持仓中未命中 `market_elite_nav_matrix.parquet`（269 只精英基）或已滞后的基金，
     通过东方财富静态 CDN `https://fund.eastmoney.com/pingzhongdata/{code}.js` 并发拉取真实历史净值
     （优先 `Data_ACWorthTrend`，空则回退 `Data_netWorthTrend`），妥善兼容 QDII / 债券 / FOF / 新成立基金；
  2. 对齐至 `market_elite_nav_matrix.parquet` 的 A 股交易日轴（并纳入最新已获取的有效交易日）；
     严格遵守量化无未来函数纪律：**绝对禁止 `bfill()`**，仅在基金首个真实有效净值日之后使用
     `ffill(limit=5)` 填补节假日/时区差小缺口；
  3. 全部落盘采用同目录 `tempfile` + `os.replace` 原子写入至：
     - `<data_dir>/processed/user_holdings_nav_matrix.parquet`
     - `<data_dir>/processed/user_holdings_nav_meta.json`
  4. 提供带轻量 mtime 缓存的统一读取入口 `load_unified_nav_matrix` 与双口径覆盖率核算 `get_unified_nav_coverage`。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import numpy as np
import pandas as pd

import runtime_paths

USER_HOLDINGS_NAV_FILENAME = "processed/user_holdings_nav_matrix.parquet"
USER_HOLDINGS_META_FILENAME = "processed/user_holdings_nav_meta.json"
ELITE_NAV_FILENAME = "processed/market_elite_nav_matrix.parquet"

_CACHE_LOCK = threading.RLock()
_UNIFIED_NAV_CACHE: Dict[Tuple[Any, ...], pd.DataFrame] = {}
_SINGLE_FILE_COLS_CACHE: Dict[Tuple[str, float, int], Set[str]] = {}


def _resolve_base_dir(data_dir: Optional[Path] = None) -> Path:
    if data_dir is not None:
        return Path(data_dir).resolve()
    return runtime_paths.get_data_dir()


def _resolve_elite_nav_path(data_dir: Optional[Path] = None) -> Path:
    if data_dir is not None:
        return Path(data_dir).resolve() / ELITE_NAV_FILENAME
    return runtime_paths.resolve_data_file(ELITE_NAV_FILENAME)


def _resolve_user_nav_path(data_dir: Optional[Path] = None) -> Path:
    return _resolve_base_dir(data_dir) / USER_HOLDINGS_NAV_FILENAME


def _resolve_user_meta_path(data_dir: Optional[Path] = None) -> Path:
    return _resolve_base_dir(data_dir) / USER_HOLDINGS_META_FILENAME


def _normalize_single_code(raw_code: Any) -> Optional[str]:
    s = str(raw_code or "").strip().upper()
    if s.endswith(".OF"):
        s = s[:-3].strip()
    if not s:
        return None
    if s.isdigit() and len(s) <= 6:
        return s.zfill(6)
    return None


def _normalize_fund_codes(fund_codes: Sequence[str]) -> List[str]:
    seen: Set[str] = set()
    out: List[str] = []
    for raw in fund_codes or []:
        code = _normalize_single_code(raw)
        if code and code not in seen:
            seen.add(code)
            out.append(code)
    return out


def _normalize_nav_dataframe(df: Optional[pd.DataFrame]) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    work = df.copy()
    if "date" in work.columns:
        work["date"] = pd.to_datetime(work["date"], errors="coerce")
        work = work.dropna(subset=["date"]).sort_values("date").set_index("date")
    elif not isinstance(work.index, pd.DatetimeIndex):
        work.index = pd.to_datetime(work.index, errors="coerce")
        work = work[work.index.notna()]
    work.index = pd.DatetimeIndex(work.index).normalize()
    work = work[~work.index.duplicated(keep="last")].sort_index()

    rename_map: Dict[Any, str] = {}
    keep_cols: List[Any] = []
    seen_cols: Set[str] = set()
    for col in work.columns:
        norm = _normalize_single_code(col)
        if norm and norm not in seen_cols:
            seen_cols.add(norm)
            rename_map[col] = norm
            keep_cols.append(col)
    if not keep_cols:
        return pd.DataFrame(index=work.index)
    work = work[keep_cols].rename(columns=rename_map)
    for col in work.columns:
        work[col] = pd.to_numeric(work[col], errors="coerce")
        work.loc[work[col] <= 0.0, col] = np.nan
    return work


def _atomic_write_parquet(df: pd.DataFrame, target_path: Path) -> Path:
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(target.parent),
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_name = tf.name
        df.to_parquet(tmp_name)
        os.replace(tmp_name, str(target))
        tmp_name = None
    finally:
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return target


def _file_stat_sig(path: Path) -> Tuple[str, float, int]:
    try:
        if path.is_file():
            st = path.stat()
            return (str(path.resolve()), float(st.st_mtime), int(st.st_size))
    except OSError:
        pass
    return (str(path), -1.0, -1)


def _read_parquet_valid_codes(path: Path) -> Set[str]:
    if not path.is_file():
        return set()
    sig = _file_stat_sig(path)
    with _CACHE_LOCK:
        cached = _SINGLE_FILE_COLS_CACHE.get(sig)
        if cached is not None:
            return set(cached)
    try:
        df = _normalize_nav_dataframe(pd.read_parquet(path))
        valid = {str(c) for c in df.columns if df[c].notna().any()}
    except Exception:
        valid = set()
    with _CACHE_LOCK:
        if len(_SINGLE_FILE_COLS_CACHE) > 32:
            _SINGLE_FILE_COLS_CACHE.clear()
        _SINGLE_FILE_COLS_CACHE[sig] = set(valid)
    return valid


def _parse_pingzhongdata_js(code: str, raw_js: str) -> Optional[Dict[str, Any]]:
    """
    解析东方财富 `pingzhongdata/{code}.js` 文本：
      1. 优先解析 `Data_ACWorthTrend`（累计/复权净值趋势 `[ts_ms, val]`）；
      2. 仅当 `Data_ACWorthTrend` 缺失或无有效点时，回退解析 `Data_netWorthTrend`
         （优先基于 `equityReturn` 累乘构造复权净值并锚定首个有效单位净值，缺 `equityReturn` 则用 `y`）。
    """
    if not raw_js or not isinstance(raw_js, str):
        return None

    # 1. Primary: Data_ACWorthTrend
    m_ac = re.search(r"var\s+Data_ACWorthTrend\s*=\s*(\[.*?\]);", raw_js, re.S)
    if m_ac:
        try:
            ac_list = json.loads(m_ac.group(1))
        except Exception:
            ac_list = []
        if isinstance(ac_list, list) and ac_list:
            dates: List[pd.Timestamp] = []
            vals: List[float] = []
            for item in ac_list:
                if not isinstance(item, (list, tuple)) or len(item) < 2:
                    continue
                ts_ms, y_val = item[0], item[1]
                if ts_ms is None or y_val is None:
                    continue
                try:
                    fv = float(y_val)
                    if not np.isfinite(fv) or fv <= 0.0:
                        continue
                    dt = (
                        pd.to_datetime(int(ts_ms), unit="ms", utc=True)
                        .tz_convert("Asia/Shanghai")
                        .tz_localize(None)
                        .normalize()
                    )
                except Exception:
                    continue
                dates.append(dt)
                vals.append(fv)
            if dates:
                s = pd.Series(vals, index=pd.DatetimeIndex(dates), dtype="float64")
                s = s[~s.index.duplicated(keep="last")].sort_index()
                if not s.empty:
                    return {
                        "code": code,
                        "series": s,
                        "source": "eastmoney_pingzhongdata_acworth",
                        "start_date": str(s.index[0])[:10],
                        "end_date": str(s.index[-1])[:10],
                        "valid_days": int(s.notna().sum()),
                    }

    # 2. Fallback: Data_netWorthTrend (ONLY if Data_ACWorthTrend empty)
    m_nw = re.search(r"var\s+Data_netWorthTrend\s*=\s*(\[.*?\]);", raw_js, re.S)
    if m_nw:
        try:
            nw_list = json.loads(m_nw.group(1))
        except Exception:
            nw_list = []
        if isinstance(nw_list, list) and nw_list:
            dates = []
            unit_navs: List[float] = []
            eq_rets: List[float] = []
            for item in nw_list:
                if not isinstance(item, dict):
                    continue
                ts_ms = item.get("x")
                y_val = item.get("y")
                if ts_ms is None or y_val is None:
                    continue
                try:
                    fv = float(y_val)
                    if not np.isfinite(fv) or fv <= 0.0:
                        continue
                    dt = (
                        pd.to_datetime(int(ts_ms), unit="ms", utc=True)
                        .tz_convert("Asia/Shanghai")
                        .tz_localize(None)
                        .normalize()
                    )
                except Exception:
                    continue
                er = item.get("equityReturn")
                try:
                    er_f = float(er) if er not in (None, "", "--") else np.nan
                    if not np.isfinite(er_f):
                        er_f = np.nan
                except Exception:
                    er_f = np.nan
                dates.append(dt)
                unit_navs.append(fv)
                eq_rets.append(er_f)
            if dates:
                df_nw = pd.DataFrame({"date": dates, "unit_nav": unit_navs, "eq_ret": eq_rets})
                df_nw = df_nw.drop_duplicates(subset=["date"], keep="last").sort_values("date").reset_index(drop=True)
                if df_nw["eq_ret"].notna().any() and len(df_nw) >= 2:
                    fb_ret = df_nw["unit_nav"].pct_change().fillna(0.0) * 100.0
                    clean_ret = df_nw["eq_ret"].combine_first(fb_ret).fillna(0.0).clip(-22.0, 28.0)
                    clean_ret.iloc[0] = 0.0
                    base_y0 = float(df_nw["unit_nav"].iloc[0])
                    nav_vals = base_y0 * np.cumprod(1.0 + clean_ret.to_numpy(dtype=np.float64) / 100.0)
                else:
                    nav_vals = df_nw["unit_nav"].to_numpy(dtype=np.float64)
                s = pd.Series(nav_vals, index=pd.DatetimeIndex(df_nw["date"]), dtype="float64")
                s = s[np.isfinite(s) & (s > 0.0)]
                if not s.empty:
                    return {
                        "code": code,
                        "series": s,
                        "source": "eastmoney_pingzhongdata_networth",
                        "start_date": str(s.index[0])[:10],
                        "end_date": str(s.index[-1])[:10],
                        "valid_days": int(s.notna().sum()),
                    }

    return None


def _fetch_eastmoney_pingzhongdata_nav(code: str, timeout_sec: float = 12.0) -> Optional[Dict[str, Any]]:
    """请求东方财富静态 CDN `pingzhongdata/{code}.js` 并提取真实历史净值序列。"""
    url = f"https://fund.eastmoney.com/pingzhongdata/{code}.js"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": runtime_paths.DEFAULT_HTTP_USER_AGENT,
            "Referer": "https://fundf10.eastmoney.com/",
        },
    )
    with urllib.request.urlopen(req, timeout=float(timeout_sec)) as resp:
        raw_bytes = resp.read()
    raw_js = raw_bytes.decode("utf-8", errors="ignore")
    return _parse_pingzhongdata_js(code, raw_js)


def _align_series_no_bfill(series: pd.Series, target_index: pd.DatetimeIndex) -> pd.Series:
    """
    将单基真实净值序列对齐至目标交易日轴：
      - 严禁 bfill()（零未来函数/前视泄露）：基金首个真实有效净值日之前严格保持 NaN；
      - 仅在首个有效日之后允许最多 5 个交易日的向前填充 ffill(limit=5) 处理 QDII 节假日/时区小缺口。
    """
    clean = pd.to_numeric(series, errors="coerce")
    clean = clean[np.isfinite(clean) & (clean > 0.0)]
    if clean.empty or len(target_index) == 0:
        return pd.Series(np.nan, index=target_index, dtype="float64")

    clean.index = pd.DatetimeIndex(clean.index).normalize()
    clean = clean[~clean.index.duplicated(keep="last")].sort_index()
    first_valid_date = clean.index[0]

    union_idx = target_index.union(clean.index).sort_values()
    aligned = clean.reindex(union_idx).ffill(limit=5).reindex(target_index)
    # 绝对禁止向成立首日之前回填（零 look-ahead leakage）
    aligned.loc[aligned.index < first_valid_date] = np.nan
    return aligned.astype("float64")


def _load_existing_meta(meta_path: Path) -> Dict[str, Any]:
    if not meta_path.is_file():
        return {"funds": {}}
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            if not isinstance(raw.get("funds"), dict):
                raw["funds"] = {}
            return raw
    except Exception:
        pass
    return {"funds": {}}


def _is_code_fresh(
    code: str,
    user_df: pd.DataFrame,
    meta_funds: Dict[str, Any],
    ref_date: str,
    today_str: str,
) -> bool:
    if code not in user_df.columns:
        return False
    col_s = user_df[code].dropna()
    if col_s.empty:
        return False
    meta_entry = meta_funds.get(code) if isinstance(meta_funds.get(code), dict) else {}
    end_date = str(meta_entry.get("end_date") or str(col_s.index.max())[:10]).strip()[:10]
    synced_at_day = str(meta_entry.get("synced_at") or "").strip()[:10]

    if not ref_date:
        return True
    if end_date >= ref_date:
        return True
    # QDII / T+2 延迟基金若今日已同步且滞后 <= 3 个自然日，视为当前已最新，避免同日反复重拉
    try:
        day_diff = (pd.Timestamp(ref_date) - pd.Timestamp(end_date)).days
        if day_diff <= 3 and synced_at_day == today_str:
            return True
    except Exception:
        pass
    return False


def sync_user_holdings_nav_matrix(
    fund_codes: Sequence[str],
    *,
    data_dir: Optional[Path] = None,
    force: bool = False,
    max_workers: int = 8,
    timeout_sec: float = 12.0,
) -> Dict[str, Any]:
    """
    增量同步用户真实持仓的本地私有历史净值扩展矩阵（`user_holdings_nav_matrix.parquet`）。
    绝不修改公开的 269 精英矩阵 `market_elite_nav_matrix.parquet`，绝不使用 `bfill()`。
    """
    t0 = time.monotonic()
    norm_codes = _normalize_fund_codes(fund_codes)
    requested_count = len(norm_codes)

    elite_path = _resolve_elite_nav_path(data_dir)
    user_nav_path = _resolve_user_nav_path(data_dir)
    user_meta_path = _resolve_user_meta_path(data_dir)

    elite_df = pd.DataFrame()
    if elite_path.is_file():
        try:
            elite_df = _normalize_nav_dataframe(pd.read_parquet(elite_path))
        except Exception:
            elite_df = pd.DataFrame()

    user_df = pd.DataFrame()
    if user_nav_path.is_file():
        try:
            user_df = _normalize_nav_dataframe(pd.read_parquet(user_nav_path))
        except Exception:
            user_df = pd.DataFrame()

    meta_obj = _load_existing_meta(user_meta_path)
    meta_funds: Dict[str, Any] = dict(meta_obj.get("funds") or {})

    elite_valid_codes = {str(c) for c in elite_df.columns if elite_df[c].notna().any()}
    user_valid_codes = {str(c) for c in user_df.columns if user_df[c].notna().any()}

    elite_latest = str(elite_df.index.max())[:10] if not elite_df.empty else ""
    user_latest = str(user_df.index.max())[:10] if not user_df.empty else ""
    today_str = datetime.now().strftime("%Y-%m-%d")
    ref_date = elite_latest or user_latest or today_str

    already_in_elite_count = sum(1 for c in norm_codes if c in elite_valid_codes)
    before_hit_count = sum(1 for c in norm_codes if (c in elite_valid_codes or c in user_valid_codes))
    elite_coverage_pct = round(already_in_elite_count / requested_count * 100.0, 2) if requested_count > 0 else 0.0
    coverage_before_pct = round(before_hit_count / requested_count * 100.0, 2) if requested_count > 0 else 0.0

    non_elite_codes = [c for c in norm_codes if c not in elite_valid_codes]
    if requested_count == 0 or not non_elite_codes:
        latest_date = max([d for d in (elite_latest, user_latest) if d], default="")
        return {
            "status": "no_missing",
            "requested_count": requested_count,
            "already_in_elite_count": already_in_elite_count,
            "synced_count": 0,
            "failed_codes": [],
            "coverage_before_pct": coverage_before_pct,
            "coverage_after_pct": coverage_before_pct,
            "elite_coverage_pct": elite_coverage_pct,
            "latest_date": latest_date,
            "elapsed_sec": round(time.monotonic() - t0, 3),
        }

    codes_to_fetch = (
        list(non_elite_codes)
        if force
        else [c for c in non_elite_codes if not _is_code_fresh(c, user_df, meta_funds, ref_date, today_str)]
    )

    if not codes_to_fetch:
        latest_date = max([d for d in (elite_latest, user_latest) if d], default="")
        return {
            "status": "up_to_date",
            "requested_count": requested_count,
            "already_in_elite_count": already_in_elite_count,
            "synced_count": 0,
            "failed_codes": [],
            "coverage_before_pct": coverage_before_pct,
            "coverage_after_pct": coverage_before_pct,
            "elite_coverage_pct": elite_coverage_pct,
            "latest_date": latest_date,
            "elapsed_sec": round(time.monotonic() - t0, 3),
        }

    # 并发拉取缺失/滞后的用户持仓历史净值
    fetched_map: Dict[str, Dict[str, Any]] = {}
    failed_codes: List[str] = []
    worker_cnt = max(1, min(int(max_workers or 8), len(codes_to_fetch)))

    with ThreadPoolExecutor(max_workers=worker_cnt, thread_name_prefix="agy2_uh_nav") as pool:
        future_to_code = {
            pool.submit(_fetch_eastmoney_pingzhongdata_nav, code, float(timeout_sec)): code
            for code in codes_to_fetch
        }
        for fut in as_completed(future_to_code):
            code = future_to_code[fut]
            try:
                res = fut.result()
            except Exception:
                res = None
            if res is not None and isinstance(res.get("series"), pd.Series) and not res["series"].empty:
                fetched_map[code] = res
            else:
                failed_codes.append(code)

    failed_codes.sort()
    synced_count = len(fetched_map)

    if synced_count > 0:
        # 构造目标 A 股交易日轴：以 market_elite_nav_matrix.parquet 为基准，并纳入最新拉取的有效工作日
        extra_dates: Set[pd.Timestamp] = set()
        elite_max_ts = elite_df.index.max() if not elite_df.empty else None

        if not user_df.empty:
            for dt_val in user_df.index:
                if elite_max_ts is None or dt_val > elite_max_ts:
                    if dt_val.weekday() < 5:
                        extra_dates.add(dt_val)

        for item in fetched_map.values():
            ser: pd.Series = item["series"]
            for dt_val in ser.index:
                if elite_max_ts is None or dt_val > elite_max_ts:
                    if dt_val.weekday() < 5:
                        extra_dates.add(dt_val)

        if not elite_df.empty:
            base_idx = elite_df.index
            if extra_dates:
                target_index = base_idx.union(pd.DatetimeIndex(sorted(extra_dates))).sort_values()
            else:
                target_index = base_idx
        else:
            all_dts: Set[pd.Timestamp] = set(extra_dates)
            for item in fetched_map.values():
                all_dts.update(item["series"].index.tolist())
            if not user_df.empty:
                all_dts.update(user_df.index.tolist())
            target_index = pd.DatetimeIndex(sorted(all_dts))

        # 组装新矩阵：保留既有非精英列（严禁 bfill），合入本次新拉取列
        new_cols: Dict[str, pd.Series] = {}
        if not user_df.empty:
            for col in user_df.columns:
                c_str = str(col)
                if c_str in fetched_map or c_str in elite_valid_codes:
                    continue
                if user_df[col].notna().any():
                    new_cols[c_str] = _align_series_no_bfill(user_df[col], target_index)

        synced_at_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for code, item in sorted(fetched_map.items()):
            aligned_s = _align_series_no_bfill(item["series"], target_index)
            if aligned_s.notna().any():
                new_cols[code] = aligned_s
                meta_funds[code] = {
                    "start_date": item["start_date"],
                    "end_date": item["end_date"],
                    "valid_days": int(item["valid_days"]),
                    "source": item["source"],
                    "synced_at": synced_at_str,
                }
            else:
                if code not in failed_codes:
                    failed_codes.append(code)
                synced_count -= 1

        failed_codes.sort()
        if new_cols:
            out_df = pd.DataFrame(new_cols, index=target_index)
            out_df = out_df.reindex(sorted(out_df.columns), axis=1)
            out_df.index.name = "date"
            _atomic_write_parquet(out_df, user_nav_path)

            out_latest = str(out_df.index.max())[:10] if not out_df.empty else ""
            meta_payload = {
                "schema_version": "1.0",
                "updated_at": synced_at_str,
                "latest_date": out_latest,
                "fund_count": int(len(out_df.columns)),
                "funds": {k: meta_funds[k] for k in sorted(meta_funds.keys()) if k in out_df.columns},
            }
            runtime_paths.atomic_write_json(user_meta_path, meta_payload)
            user_valid_codes = {str(c) for c in out_df.columns if out_df[c].notna().any()}
            user_latest = out_latest

            # 清理缓存确保后续读取立即可见
            with _CACHE_LOCK:
                _UNIFIED_NAV_CACHE.clear()
                _SINGLE_FILE_COLS_CACHE.clear()

    after_hit_count = sum(1 for c in norm_codes if (c in elite_valid_codes or c in user_valid_codes))
    coverage_after_pct = round(after_hit_count / requested_count * 100.0, 2) if requested_count > 0 else 0.0
    latest_date = max([d for d in (elite_latest, user_latest) if d], default="")

    if synced_count > 0 and not failed_codes:
        status = "updated"
    elif failed_codes:
        status = "partial"
    else:
        status = "up_to_date"

    return {
        "status": status,
        "requested_count": requested_count,
        "already_in_elite_count": already_in_elite_count,
        "synced_count": synced_count,
        "failed_codes": failed_codes,
        "coverage_before_pct": coverage_before_pct,
        "coverage_after_pct": coverage_after_pct,
        "elite_coverage_pct": elite_coverage_pct,
        "latest_date": latest_date,
        "elapsed_sec": round(time.monotonic() - t0, 3),
    }


def load_unified_nav_matrix(
    data_dir: Optional[Path] = None,
    codes: Optional[Sequence[str]] = None,
) -> pd.DataFrame:
    """
    加载统一历史净值矩阵（`market_elite_nav_matrix.parquet` + `user_holdings_nav_matrix.parquet`）。
    保留 269 精英列为权威主列，平滑追加非精英用户持仓扩展列，内置轻量 mtime 缓存保障热路径性能。
    """
    elite_path = _resolve_elite_nav_path(data_dir)
    user_path = _resolve_user_nav_path(data_dir)

    cache_key = (_file_stat_sig(elite_path), _file_stat_sig(user_path))
    unified: Optional[pd.DataFrame] = None
    with _CACHE_LOCK:
        unified = _UNIFIED_NAV_CACHE.get(cache_key)

    if unified is None:
        elite_df = pd.DataFrame()
        if elite_path.is_file():
            try:
                elite_df = _normalize_nav_dataframe(pd.read_parquet(elite_path))
            except Exception:
                elite_df = pd.DataFrame()

        user_df = pd.DataFrame()
        if user_path.is_file():
            try:
                user_df = _normalize_nav_dataframe(pd.read_parquet(user_path))
            except Exception:
                user_df = pd.DataFrame()

        if elite_df.empty and user_df.empty:
            unified = pd.DataFrame()
        elif user_df.empty:
            unified = elite_df
        elif elite_df.empty:
            unified = user_df
        else:
            ext_cols = [c for c in user_df.columns if c not in elite_df.columns]
            if not ext_cols:
                unified = elite_df
            else:
                unified = pd.concat([elite_df, user_df[ext_cols]], axis=1, join="outer").sort_index()

        with _CACHE_LOCK:
            if len(_UNIFIED_NAV_CACHE) > 8:
                _UNIFIED_NAV_CACHE.clear()
            _UNIFIED_NAV_CACHE[cache_key] = unified

    if codes is None:
        return unified.copy(deep=False)

    req_codes = _normalize_fund_codes(codes)
    if not req_codes or unified.empty:
        return pd.DataFrame(index=unified.index) if not unified.empty else pd.DataFrame()
    present = [c for c in req_codes if c in unified.columns]
    if not present:
        return pd.DataFrame(index=unified.index)
    return unified[present].copy()


def get_unified_nav_coverage(
    fund_codes: Sequence[str],
    *,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    精准核算指定基金列表的真实历史净值覆盖率（区分纯 269 精英池命中 vs 用户持仓扩展库命中）。
    """
    norm_codes = _normalize_fund_codes(fund_codes)
    total_codes = len(norm_codes)

    elite_path = _resolve_elite_nav_path(data_dir)
    user_path = _resolve_user_nav_path(data_dir)

    elite_codes = _read_parquet_valid_codes(elite_path)
    user_codes = _read_parquet_valid_codes(user_path)

    elite_hit_count = 0
    extension_hit_count = 0
    missing_codes: List[str] = []

    for code in norm_codes:
        if code in elite_codes:
            elite_hit_count += 1
        elif code in user_codes:
            extension_hit_count += 1
        else:
            missing_codes.append(code)

    unified_hit_count = elite_hit_count + extension_hit_count
    elite_coverage_pct = round(elite_hit_count / total_codes * 100.0, 2) if total_codes > 0 else 0.0
    unified_coverage_pct = round(unified_hit_count / total_codes * 100.0, 2) if total_codes > 0 else 0.0

    return {
        "total_codes": total_codes,
        "elite_hit_count": elite_hit_count,
        "extension_hit_count": extension_hit_count,
        "unified_hit_count": unified_hit_count,
        "missing_codes": missing_codes,
        "elite_coverage_pct": elite_coverage_pct,
        "unified_coverage_pct": unified_coverage_pct,
    }


def _extract_codes_from_ledger_json(ledger_path: Path) -> List[str]:
    if not ledger_path.is_file():
        return []
    try:
        raw = json.loads(ledger_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(raw, dict):
        return []
    holdings = raw.get("holdings")
    found: List[str] = []
    if isinstance(holdings, dict):
        for k, v in holdings.items():
            c = _normalize_single_code(k)
            if not c and isinstance(v, dict):
                c = _normalize_single_code(v.get("fund_code") or v.get("code"))
            if c:
                found.append(c)
    elif isinstance(holdings, list):
        for item in holdings:
            if isinstance(item, dict):
                c = _normalize_single_code(item.get("fund_code") or item.get("code"))
                if c:
                    found.append(c)
    return found


def collect_all_live_ledger_codes(data_dir: Optional[Path] = None) -> List[str]:
    """
    汇总全部真实实盘账本（`main_live` 及 `live_*` / `type=="live"`）的去重 6 位基金代码，
    严格排除 `sandbox_*` / `test_*` / `demo_*` / `combat_29_funds` / `is_ephemeral_test` 账本。
    """
    base = _resolve_base_dir(data_dir)
    ws_root = runtime_paths.get_workspace_root()
    is_default_ws_data = (base == (ws_root / "data").resolve())

    index_path = base / "ledgers_index.json"
    candidate_files: List[Path] = []
    seen_paths: Set[Path] = set()

    def _add_path(p: Path) -> None:
        rp = p.resolve()
        if rp not in seen_paths and rp.is_file():
            seen_paths.add(rp)
            candidate_files.append(rp)

    def _resolve_rel_ledger(rel_str: str) -> Optional[Path]:
        if not rel_str:
            return None
        p = Path(rel_str)
        if p.is_absolute():
            return p if p.is_file() else None
        norm = str(rel_str).replace("\\", "/")
        if is_default_ws_data:
            cands = [ws_root / norm, base / (norm[5:] if norm.startswith("data/") else norm)]
        else:
            sub = norm[5:] if norm.startswith("data/") else norm
            cands = [base / sub, base / norm]
        for cand in cands:
            if cand.is_file():
                return cand
        return None

    if index_path.is_file():
        try:
            idx_obj = json.loads(index_path.read_text(encoding="utf-8"))
        except Exception:
            idx_obj = {}
        for meta in (idx_obj.get("ledgers") or []):
            if not isinstance(meta, dict):
                continue
            lid = str(meta.get("id") or "").strip()
            ltype = str(meta.get("type") or "live").strip().lower()
            if (
                not lid
                or bool(meta.get("is_ephemeral_test", False))
                or ltype in ("sandbox", "demo", "test")
                or lid == "combat_29_funds"
                or lid.startswith(("sandbox_", "test_", "demo_"))
            ):
                continue
            if not (lid == "main_live" or lid.startswith("live_") or ltype == "live"):
                continue
            resolved = _resolve_rel_ledger(str(meta.get("file") or ""))
            if resolved is not None:
                _add_path(resolved)
    else:
        # 索引缺失时的安全兜底扫描：仅扫描 main_live 对应的 portfolio_ledger.json 与 ledgers/live_*.json
        _add_path(base / "portfolio_ledger.json")
        if is_default_ws_data:
            _add_path(ws_root / "portfolio_ledger.json")
        led_dir = base / "ledgers"
        if led_dir.is_dir():
            for fp in sorted(led_dir.glob("live_*.json")):
                _add_path(fp)

    all_codes: List[str] = []
    for fp in candidate_files:
        all_codes.extend(_extract_codes_from_ledger_json(fp))
    return sorted(set(all_codes))
