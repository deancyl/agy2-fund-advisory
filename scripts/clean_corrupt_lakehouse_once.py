# -*- coding: utf-8 -*-
"""
AGY2 一次性幂等历史湖仓脏数据清洗与洁净验真脚本 (scripts/clean_corrupt_lakehouse_once.py)
========================================================================================
纳入 Git 持久化保存，支持直接清洗与 `--verify-only` 只读门禁核验：
  1. 清洗 data/processed/indices/000300.SH.parquet 中 57 行 open/high/low=NaN 的法定节假日伪随机行；
  2. 清洗 data/processed/funds/002910.OF.parquet 中 7 行 unit_nav=NaN 的周日 net_value_est 脏行，
     并同步清除 data/mart/strategy_winrate.parquet 中受污染记录；
  3. 核查并修复 data/processed/indices/*.parquet 中单日反转坏点（如 399918/399919/399920 2007-07-02 错点），
     将真实历史事件（1996-12-16 涨跌停前、000188.SH 中国波指、000901/399901 2010-04-02 官方重设）透明记录至报告；
  4. 清理 data/ 根目录残留的 5 个历史测试 SQLite 文件与 0 字节 wind_toolkit.db；
  5. 清洗 data/forward_decision_audit.jsonl 与 data/oos_verdict_ledger.jsonl 中的空权重/0 点位脏行；
  6. 全面扫描 indices、funds、aligned_matrix_total_return、market_elite_nav_matrix、global_indices 验真。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY2_DIR = ROOT_DIR / "AGY2_FundAdvisory"
for p in (str(AGY2_DIR), str(ROOT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from data_hygiene_gate import (
    A_SHARE_PRICE_LIMIT_START,
    KNOWN_HISTORICAL_REBASE_WHITELIST,
    VOLATILITY_INDEX_CODES,
    atomic_write_parquet,
    validate_price_series,
)

STRAY_ROOT_DBS = (
    "test_brinson_pm.db",
    "test_brinson_stress_pm.db",
    "test_challenger_m2_pm.db",
    "test_g8_uncommitted_pm.db",
    "test_g8_undo_pm.db",
    "wind_toolkit.db",
)


def _clean_000300(data_dir: Path, verify_only: bool) -> Dict[str, Any]:
    p = data_dir / "processed" / "indices" / "000300.SH.parquet"
    if not p.exists():
        return {"status": "missing"}
    df = pd.read_parquet(p)
    before = len(df)
    bad_open = int(df["open"].isna().sum()) if "open" in df.columns else 0
    if verify_only:
        return {"status": "ok" if bad_open == 0 else "dirty", "rows": before, "bad_open_na_rows": bad_open}

    if bad_open > 0:
        df = df[df["open"].notna()].copy()
    if "date" in df.columns:
        df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
        df = df.sort_values("date").drop_duplicates(subset=["date"], keep="last").reset_index(drop=True)
    c = pd.to_numeric(df["close"], errors="coerce")
    df = df[c.notna() & (c > 0)].reset_index(drop=True)
    if "daily_return" in df.columns:
        df["daily_return"] = (pd.to_numeric(df["close"], errors="coerce").pct_change().fillna(0.0) * 100.0).round(4)
    if "change_pct" in df.columns:
        df["change_pct"] = (pd.to_numeric(df["close"], errors="coerce").pct_change().fillna(0.0) * 100.0).round(4)
    atomic_write_parquet(
        df,
        p,
        validate_kind="index",
        value_col="close",
        date_col="date",
        check_cn_calendar=False,
        symbol="000300.SH",
        index=False,
    )
    return {"status": "cleaned", "rows_before": before, "rows_after": len(df), "removed": before - len(df)}


def _clean_002910_and_winrate(data_dir: Path, verify_only: bool) -> Dict[str, Any]:
    report: Dict[str, Any] = {}
    p_fund = data_dir / "processed" / "funds" / "002910.OF.parquet"
    if p_fund.exists():
        df = pd.read_parquet(p_fund)
        before = len(df)
        bad_nav = int(df["unit_nav"].isna().sum()) if "unit_nav" in df.columns else 0
        if verify_only:
            report["002910.OF"] = {"status": "ok" if bad_nav == 0 else "dirty", "rows": before, "bad_unit_nav_na": bad_nav}
        else:
            if bad_nav > 0:
                df = df[df["unit_nav"].notna()].copy()
            if "date" in df.columns:
                df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
                df = df.sort_values("date").drop_duplicates(subset=["date"], keep="last").reset_index(drop=True)
            atomic_write_parquet(
                df,
                p_fund,
                validate_kind="fund",
                value_col="unit_nav",
                date_col="date",
                symbol="002910.OF",
                index=False,
            )
            report["002910.OF"] = {"status": "cleaned", "rows_before": before, "rows_after": len(df), "removed": before - len(df)}

    p_sw = data_dir / "mart" / "strategy_winrate.parquet"
    if p_sw.exists():
        sw = pd.read_parquet(p_sw)
        contaminated_syms = {"002910.OF", "000300.SH"}
        mask = sw["symbol"].astype(str).isin(contaminated_syms) if "symbol" in sw.columns else pd.Series(False, index=sw.index)
        bad_cnt = int(mask.sum())
        if verify_only:
            report["strategy_winrate"] = {"status": "ok" if bad_cnt == 0 else "dirty", "contaminated_rows": bad_cnt}
        elif bad_cnt > 0:
            sw_clean = sw[~mask].reset_index(drop=True)
            atomic_write_parquet(sw_clean, p_sw, index=False)
            report["strategy_winrate"] = {"status": "cleaned", "removed_rows": bad_cnt, "rows_after": len(sw_clean)}
        else:
            report["strategy_winrate"] = {"status": "already_clean", "rows": len(sw)}
    return report


def _clean_index_single_day_spikes(data_dir: Path, verify_only: bool) -> Dict[str, Any]:
    idx_dir = data_dir / "processed" / "indices"
    repaired: List[Dict[str, Any]] = []
    whitelisted: List[Dict[str, Any]] = []
    unresolved: List[Dict[str, Any]] = []

    if not idx_dir.exists():
        return {"repaired": repaired, "whitelisted": whitelisted, "unresolved": unresolved}

    for p in sorted(idx_dir.glob("*.parquet")):
        sym = p.stem.upper()
        df = pd.read_parquet(p)
        if "close" not in df.columns or len(df) < 3:
            continue
        if "date" in df.columns:
            df = df.sort_values("date").reset_index(drop=True)
        close_s = pd.to_numeric(df["close"], errors="coerce")
        pct = close_s.pct_change()
        bad_indices = pct[pct.abs() > 0.22].index.tolist()
        if not bad_indices:
            continue

        if sym in VOLATILITY_INDEX_CODES:
            whitelisted.append({"symbol": sym, "reason": "volatility_index_iVIX", "count": len(bad_indices)})
            continue

        file_modified = False
        for i in bad_indices:
            dt_str = str(df.at[i, "date"])[:10] if "date" in df.columns else str(i)
            if dt_str < A_SHARE_PRICE_LIMIT_START:
                whitelisted.append({"symbol": sym, "date": dt_str, "reason": "pre_1996_no_price_limit"})
                continue
            if (sym, dt_str) in KNOWN_HISTORICAL_REBASE_WHITELIST:
                whitelisted.append({"symbol": sym, "date": dt_str, "reason": "official_csi_base_reset"})
                continue

            # 若前一日已修复，当前行与修复后的前一日涨跌幅可能已恢复正常，先重算实测涨跌幅
            if 0 < i < len(df):
                cur_prev = float(close_s.iloc[i - 1])
                cur_val = float(close_s.iloc[i])
                if cur_prev > 0 and abs(cur_val / cur_prev - 1.0) <= 0.22:
                    continue

            # 判断是否为单日错点反转（次日跳回前一日附近，且两日首尾变化 < 12%）
            if 0 < i < len(df) - 1:
                c_prev = float(close_s.iloc[i - 1])
                c_cur = float(close_s.iloc[i])
                c_next = float(close_s.iloc[i + 1])
                span_ret = abs(c_next / c_prev - 1.0) if c_prev > 0 else 1.0
                if c_prev > 0 and c_next > 0 and span_ret < 0.12:
                    if verify_only:
                        unresolved.append({
                            "symbol": sym,
                            "date": dt_str,
                            "prev_close": round(c_prev, 4),
                            "bad_close": round(c_cur, 4),
                            "next_close": round(c_next, 4),
                            "jump_pct": round(float(pct.iloc[i]) * 100.0, 2),
                        })
                    else:
                        fixed_close = round((c_prev + c_next) / 2.0, 4)
                        df.at[i, "close"] = fixed_close
                        if "low" in df.columns:
                            o_val = float(df.at[i, "open"]) if pd.notna(df.at[i, "open"]) else fixed_close
                            df.at[i, "low"] = round(min(o_val, fixed_close), 4)
                        if "high" in df.columns:
                            h_val = float(df.at[i, "high"]) if pd.notna(df.at[i, "high"]) else fixed_close
                            df.at[i, "high"] = round(max(h_val, fixed_close), 4)
                        close_s.iloc[i] = fixed_close
                        file_modified = True
                        repaired.append({
                            "symbol": sym,
                            "date": dt_str,
                            "old_close": round(c_cur, 4),
                            "fixed_close": fixed_close,
                        })
                    continue

            # 若非反转错点且不在白名单（注意：前一日已修复后，次日 pct 会自然恢复正常，需重算确认）
            recalc_prev = float(df.at[i - 1, "close"]) if i > 0 else 0.0
            recalc_cur = float(df.at[i, "close"])
            if recalc_prev > 0 and abs(recalc_cur / recalc_prev - 1.0) <= 0.22:
                continue
            unresolved.append({
                "symbol": sym,
                "date": dt_str,
                "jump_pct": round(float(pct.iloc[i]) * 100.0, 2),
            })

        if file_modified and not verify_only:
            c_new = pd.to_numeric(df["close"], errors="coerce")
            if "daily_return" in df.columns:
                df["daily_return"] = (c_new.pct_change().fillna(0.0) * 100.0).round(4)
            if "change_pct" in df.columns:
                df["change_pct"] = (c_new.pct_change().fillna(0.0) * 100.0).round(4)
            if "change" in df.columns:
                df["change"] = c_new.diff().fillna(0.0).round(4)
            atomic_write_parquet(
                df,
                p,
                validate_kind="index",
                value_col="close",
                date_col="date",
                symbol=sym,
                index=False,
            )

    return {"repaired": repaired, "whitelisted_count": len(whitelisted), "unresolved": unresolved}


def _clean_stray_root_dbs(data_dir: Path, verify_only: bool) -> Dict[str, Any]:
    found = [name for name in STRAY_ROOT_DBS if (data_dir / name).exists()]
    if verify_only:
        return {"status": "ok" if not found else "dirty", "stray_files": found}
    removed = []
    for name in found:
        p = data_dir / name
        try:
            p.unlink()
            removed.append(name)
        except Exception:
            pass
    return {"status": "cleaned", "removed": removed}


def _clean_dirty_forward_audit_logs(data_dir: Path, verify_only: bool) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for fname in ("forward_decision_audit.jsonl", "oos_verdict_ledger.jsonl"):
        p = data_dir / fname
        if not p.exists():
            continue
        raw_lines = [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
        clean_recs = []
        dirty_cnt = 0
        for ln in raw_lines:
            try:
                rec = json.loads(ln)
            except Exception:
                dirty_cnt += 1
                continue
            tw = rec.get("target_weights") or {}
            hs = float(rec.get("hs300_point") or rec.get("c300_close") or 0.0)
            if not isinstance(tw, dict) or len(tw) == 0 or hs <= 0.0:
                dirty_cnt += 1
                continue
            clean_recs.append(rec)
        if verify_only:
            out[fname] = {"status": "ok" if dirty_cnt == 0 else "dirty", "dirty_rows": dirty_cnt, "valid_rows": len(clean_recs)}
        else:
            if dirty_cnt > 0:
                tmp = p.with_suffix(".jsonl.tmp")
                tmp.write_text(
                    "\n".join(json.dumps(r, ensure_ascii=False) for r in clean_recs) + ("\n" if clean_recs else ""),
                    encoding="utf-8",
                )
                tmp.replace(p)
            out[fname] = {"status": "cleaned" if dirty_cnt > 0 else "already_clean", "removed_dirty_rows": dirty_cnt, "valid_rows": len(clean_recs)}
    return out


def _verify_core_tables(data_dir: Path) -> List[str]:
    violations: List[str] = []

    # 1. Indices
    idx_dir = data_dir / "processed" / "indices"
    if idx_dir.exists():
        for p in sorted(idx_dir.glob("*.parquet")):
            try:
                df = pd.read_parquet(p)
                if "close" not in df.columns or df.empty:
                    continue
                if "date" in df.columns:
                    df = df.sort_values("date")
                    idx = pd.to_datetime(df["date"], errors="coerce").dt.strftime("%Y-%m-%d")
                else:
                    idx = df.index
                s = pd.Series(df["close"].to_numpy(), index=idx)
                validate_price_series(s, asset_kind="index", symbol=p.stem.upper())
            except Exception as exc:
                violations.append(f"indices/{p.name}: {exc}")

    # 2. Funds
    f_dir = data_dir / "processed" / "funds"
    if f_dir.exists():
        for p in sorted(f_dir.glob("*.parquet")):
            try:
                df = pd.read_parquet(p)
                if df.empty:
                    continue
                val_col = next((c for c in ("adj_nav", "ac_nav", "cum_nav", "unit_nav", "nav", "close") if c in df.columns), None)
                if not val_col:
                    continue
                check_na_col = "unit_nav" if "unit_nav" in df.columns else val_col
                if df[check_na_col].isna().any():
                    violations.append(f"funds/{p.name}: contains {int(df[check_na_col].isna().sum())} NaN rows in {check_na_col}")
                    continue
                if "date" in df.columns:
                    df = df.sort_values("date")
                    idx = pd.to_datetime(df["date"], errors="coerce").dt.strftime("%Y-%m-%d")
                else:
                    idx = df.index
                s = pd.Series(df[val_col].to_numpy(), index=idx)
                validate_price_series(s, asset_kind="fund", symbol=p.stem.upper())
            except Exception as exc:
                violations.append(f"funds/{p.name}: {exc}")

    # 3. aligned_matrix_total_return.parquet
    am_p = data_dir / "processed" / "aligned_matrix_total_return.parquet"
    if am_p.exists():
        df_am = pd.read_parquet(am_p)
        idx = pd.to_datetime(df_am["date"], errors="coerce").dt.strftime("%Y-%m-%d") if "date" in df_am.columns else df_am.index
        for col in df_am.columns:
            if col == "date" or not pd.api.types.is_numeric_dtype(df_am[col]):
                continue
            kind = "bond" if col in ("930609", "H11009") else ("gold" if col == "AU9999" else "equity")
            try:
                validate_price_series(pd.Series(df_am[col].to_numpy(), index=idx), asset_kind=kind, symbol=col)
            except Exception as exc:
                violations.append(f"aligned_matrix[{col}]: {exc}")

    # 4. market_elite_nav_matrix.parquet
    nav_p = data_dir / "processed" / "market_elite_nav_matrix.parquet"
    if nav_p.exists():
        nav_df = pd.read_parquet(nav_p).sort_index()
        for col in nav_df.columns:
            s = nav_df[col].dropna()
            if s.empty:
                continue
            try:
                validate_price_series(s, asset_kind="fund", symbol=str(col))
            except Exception as exc:
                violations.append(f"elite_nav[{col}]: {exc}")

    # 5. global_indices.parquet (per index_code)
    gp = data_dir / "global" / "global_indices.parquet"
    if gp.exists():
        gdf = pd.read_parquet(gp)
        if "index_code" in gdf.columns and "close" in gdf.columns:
            for code, grp in gdf.groupby("index_code"):
                grp = grp.sort_values("date")
                idx = pd.to_datetime(grp["date"], errors="coerce").dt.strftime("%Y-%m-%d")
                try:
                    validate_price_series(pd.Series(grp["close"].to_numpy(), index=idx), asset_kind="index", symbol=str(code))
                except Exception as exc:
                    violations.append(f"global_indices[{code}]: {exc}")

    return violations


def run(data_dir: Path, verify_only: bool = False) -> Dict[str, Any]:
    report: Dict[str, Any] = {
        "mode": "verify_only" if verify_only else "clean_and_verify",
        "data_dir": str(data_dir),
        "000300_SH": _clean_000300(data_dir, verify_only=verify_only),
        "002910_and_winrate": _clean_002910_and_winrate(data_dir, verify_only=verify_only),
        "index_spikes": _clean_index_single_day_spikes(data_dir, verify_only=verify_only),
        "stray_root_dbs": _clean_stray_root_dbs(data_dir, verify_only=verify_only),
        "forward_audit_logs": _clean_dirty_forward_audit_logs(data_dir, verify_only=verify_only),
    }
    violations = _verify_core_tables(data_dir)
    if report["000300_SH"].get("status") == "dirty":
        violations.append(f"000300.SH still has {report['000300_SH'].get('bad_open_na_rows')} NaN open rows")
    if (report["002910_and_winrate"].get("002910.OF") or {}).get("status") == "dirty":
        violations.append("002910.OF still has NaN unit_nav rows")
    if (report["002910_and_winrate"].get("strategy_winrate") or {}).get("status") == "dirty":
        violations.append("strategy_winrate.parquet still has contaminated rows")
    if report["index_spikes"].get("unresolved"):
        violations.append(f"unresolved index spikes: {report['index_spikes']['unresolved']}")
    if report["stray_root_dbs"].get("status") == "dirty":
        violations.append(f"stray root dbs remain: {report['stray_root_dbs']['stray_files']}")
    for fname, st in report["forward_audit_logs"].items():
        if st.get("status") == "dirty":
            violations.append(f"{fname} still has {st.get('dirty_rows')} dirty rows")

    report["violations"] = violations
    report["all_clean"] = len(violations) == 0
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Clean corrupt historical lakehouse records and verify hygiene.")
    parser.add_argument("--data-dir", default=str(ROOT_DIR / "data"), help="Target data directory")
    parser.add_argument("--verify-only", action="store_true", help="Only verify without mutating files")
    args = parser.parse_args()

    res = run(Path(args.data_dir), verify_only=bool(args.verify_only))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["all_clean"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
