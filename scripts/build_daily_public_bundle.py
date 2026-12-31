# -*- coding: utf-8 -*-
"""
AGY2 每日公共市场数据包构建器 (scripts/build_daily_public_bundle.py)
==================================================================
供 GitHub Actions (`daily-market-data.yml`) 与本地一键演练使用：
  1. （非 --skip-network 模式）刷新全市场场外申购/限购规则表（保留原费率与基金类型列），
     刷新宏观与估值副表（bond_zh_us_rate / index_valuations / interbank_rates），
     执行湖仓原位清洗（清零锁定期/场内基/假海外）与东财批量增量日更；
  2. 打包前强制执行双矩阵日期一致性与数据洁净自检（主步骤失败立即返回非 0 退出码）；
  3. 严格按 PUBLIC_BUNDLE_WHITELIST（13 个 100% 纯公开市场与宏观/估值副表文件，零用户隐私）打包：
     - `agy2-market-bundle-latest.tar.gz`（桌面/Python 端）
  4. 同步产出 Phase 4 纯本地轻内核二进制契约包：
     - `agy2-mobile-compact-v1.tar.gz`（`nav_f32.bin` little-endian float32 + `bundle_meta.json`）
  5. 生成含 SHA256 校验码、副表新鲜度报告与最新交易日的 `manifest.json`。
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY2_DIR = ROOT_DIR / "AGY2_FundAdvisory"
for p in (str(AGY2_DIR), str(ROOT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import runtime_paths
from data_hygiene_gate import atomic_write_parquet, check_table_freshness, validate_price_series
from remote_bundle_sync import (
    DEFAULT_BUNDLE_FILENAME,
    DEFAULT_MANIFEST_FILENAME,
    PUBLIC_BUNDLE_WHITELIST,
    compute_file_sha256,
)

MOBILE_COMPACT_FILENAME = "agy2-mobile-compact-v1.tar.gz"


def _safe_num(val: Any, default: float = 0.0) -> float:
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except Exception:
        return default


def _refresh_trading_rules_preserving_fees(data_dir: Path) -> Dict[str, Any]:
    """
    联网刷新 fund_trading_rules.parquet，同时严格保留既有的 est_management_fee /
    est_custodian_fee / est_sales_service_fee / est_total_operating_fee 与 fund_type 列。
    """
    rules_path = data_dir / "master" / "fund_trading_rules.parquet"
    if not rules_path.exists():
        return {"status": "missing_existing_rules"}

    try:
        import akshare_compat

        df_old = pd.read_parquet(rules_path)
        df_new = akshare_compat.fund_purchase_em()
        if df_new is None or df_new.empty:
            return {"status": "upstream_empty_kept_existing"}

        col_map = {
            "基金代码": "symbol",
            "基金简称": "fund_name",
            "基金类型": "fund_type",
            "最新净值/万份收益": "nav",
            "申购状态": "purchase_status",
            "赎回状态": "redemption_status",
            "购买起点": "min_purchase_amount",
            "日累计限定金额": "daily_limit_amount",
            "手续费": "discount_purchase_fee_pct",
            "下一开放日": "next_open_date",
        }
        renamed = df_new.rename(columns={k: v for k, v in col_map.items() if k in df_new.columns}).copy()
        if "symbol" not in renamed.columns or "purchase_status" not in renamed.columns:
            return {"status": "unexpected_schema_kept_existing"}

        renamed["symbol"] = renamed["symbol"].astype(str).str.strip().str.zfill(6)
        renamed = renamed.drop_duplicates(subset=["symbol"], keep="first")

        # 合并保留既有费率与类型字段
        preserve_cols = [
            c for c in (
                "symbol",
                "wind_code",
                "fund_type",
                "est_management_fee",
                "est_custodian_fee",
                "est_sales_service_fee",
                "est_total_operating_fee",
            )
            if c in df_old.columns
        ]
        old_keep = df_old[preserve_cols].copy()
        old_keep["symbol"] = old_keep["symbol"].astype(str).str.strip().str.zfill(6)
        old_keep = old_keep.drop_duplicates(subset=["symbol"], keep="first")

        merged = renamed.merge(old_keep, on="symbol", how="left", suffixes=("", "_old"))
        if "fund_type_old" in merged.columns:
            if "fund_type" in merged.columns:
                merged["fund_type"] = merged["fund_type"].fillna(merged["fund_type_old"])
            else:
                merged["fund_type"] = merged["fund_type_old"]
            merged.drop(columns=["fund_type_old"], inplace=True)

        if "wind_code" not in merged.columns:
            merged["wind_code"] = merged["symbol"] + ".OF"
        else:
            merged["wind_code"] = merged["wind_code"].fillna(merged["symbol"] + ".OF")

        merged["daily_limit_amount"] = pd.to_numeric(merged.get("daily_limit_amount"), errors="coerce").fillna(1e10)
        merged["min_purchase_amount"] = pd.to_numeric(merged.get("min_purchase_amount"), errors="coerce").fillna(10.0)
        merged["nav"] = pd.to_numeric(merged.get("nav"), errors="coerce")
        merged["discount_purchase_fee_pct"] = pd.to_numeric(merged.get("discount_purchase_fee_pct"), errors="coerce").fillna(0.15)
        merged["purchase_status"] = merged["purchase_status"].astype(str).fillna("开放申购")
        merged["redemption_status"] = merged.get("redemption_status", pd.Series("开放赎回", index=merged.index)).astype(str).fillna("开放赎回")
        merged["is_purchase_allowed"] = ~merged["purchase_status"].str.contains("暂停|封闭|场内", na=False)
        merged["is_redemption_allowed"] = ~merged["redemption_status"].str.contains("暂停|封闭", na=False)
        merged["is_large_amount_limited"] = merged["daily_limit_amount"] < 1e6
        for fee_c, def_v in (
            ("est_management_fee", 0.5),
            ("est_custodian_fee", 0.1),
            ("est_sales_service_fee", 0.0),
            ("est_total_operating_fee", 0.6),
        ):
            if fee_c not in merged.columns:
                merged[fee_c] = def_v
            else:
                merged[fee_c] = pd.to_numeric(merged[fee_c], errors="coerce").fillna(def_v)
        merged["updated_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        atomic_write_parquet(merged, rules_path, index=False)
        return {"status": "refreshed", "rows": int(len(merged))}
    except Exception as exc:
        print(f"[WARN] Trading rules refresh skipped (kept existing): {exc}", file=sys.stderr)
        return {"status": "error_kept_existing", "error": str(exc)}


def _refresh_macro_and_valuation_subtables(data_dir: Path, skip_network: bool = False) -> Dict[str, Any]:
    """
    每日同步并核验 3 张核心宏观与估值副表的新鲜度（彻底消灭 Android 紧凑包长期发 18~50 天旧宏观的断更漏洞）：
      - data/macro/bond_zh_us_rate.parquet
      - data/mart/index_valuations.parquet
      - data/macro/interbank_rates.parquet
    """
    report: Dict[str, Any] = {}
    bond_p = data_dir / "macro" / "bond_zh_us_rate.parquet"
    val_p = data_dir / "mart" / "index_valuations.parquet"
    ib_p = data_dir / "macro" / "interbank_rates.parquet"

    if not skip_network:
        # 1. 中美 10Y 国债收益率（复用 data_loader 既有中债/美债同步器）
        try:
            import data_loader as _dl
            if hasattr(_dl, "sync_macro_and_fx_parquet_if_stale"):
                res_bf = _dl.sync_macro_and_fx_parquet_if_stale(force=True, timeout=10.0)
                det = res_bf.get("details") if isinstance(res_bf, dict) else {}
                report["bond_sync"] = {
                    "status": "ok" if (res_bf or {}).get("bond_synced") else "checked",
                    "treasury_date": str((res_bf or {}).get("treasury_date") or ""),
                    "detail": str((det or {}).get("bond", "synced")),
                }
            else:
                report["bond_sync"] = {"status": "skipped_no_helper"}
        except Exception as exc:
            report["bond_sync"] = {"status": "degraded_kept_existing", "error": str(exc)}

        # 2. 沪深300 估值 PE/PB 副表（index_valuations.parquet）
        try:
            import akshare as _ak
            df_pe = _ak.stock_index_pe_lg(symbol="沪深300")
            if df_pe is not None and not df_pe.empty:
                d_col = next((c for c in df_pe.columns if "日期" in str(c) or "date" in str(c).lower()), None)
                c_col = next((c for c in df_pe.columns if "指数" in str(c) or "close" in str(c).lower()), None)
                pe_col = next((c for c in df_pe.columns if "滚动市盈率" in str(c) or "pe_ttm" in str(c).lower() or "市盈率" in str(c)), None)
                if d_col and pe_col:
                    new_iv = pd.DataFrame({
                        "date": pd.to_datetime(df_pe[d_col], errors="coerce").dt.strftime("%Y-%m-%d"),
                        "close": pd.to_numeric(df_pe[c_col], errors="coerce") if c_col else np.nan,
                        "pe_ttm": pd.to_numeric(df_pe[pe_col], errors="coerce"),
                        "index_code": "000300.SH",
                        "index_name": "沪深300",
                    }).dropna(subset=["date", "pe_ttm"])
                    if not new_iv.empty:
                        if val_p.exists():
                            old_iv = pd.read_parquet(val_p)
                            if "date" in old_iv.columns:
                                old_iv["date"] = pd.to_datetime(old_iv["date"], errors="coerce").dt.strftime("%Y-%m-%d")
                            merged_iv = pd.concat([old_iv, new_iv], ignore_index=True)
                            dedup_cols = [c for c in ("date", "index_code") if c in merged_iv.columns]
                            merged_iv = merged_iv.dropna(subset=["date"]).drop_duplicates(subset=dedup_cols, keep="last").sort_values("date").reset_index(drop=True)
                        else:
                            merged_iv = new_iv.sort_values("date").reset_index(drop=True)
                        atomic_write_parquet(merged_iv, val_p, index=False)
                        report["index_valuations_sync"] = {"status": "ok", "latest_date": str(merged_iv["date"].iloc[-1])[:10]}
                    else:
                        report["index_valuations_sync"] = {"status": "empty_kept_existing"}
                else:
                    report["index_valuations_sync"] = {"status": "schema_mismatch_kept_existing"}
            else:
                report["index_valuations_sync"] = {"status": "empty_kept_existing"}
        except Exception as exc:
            report["index_valuations_sync"] = {"status": "degraded_kept_existing", "error": str(exc)}

        # 3. 银行间回购利率 DR007 / SHIBOR（interbank_rates.parquet）
        try:
            import akshare_compat as _akc
            df_repo = _akc.repo_rate_hist(
                start_date=(datetime.date.today() - datetime.timedelta(days=30)).strftime("%Y%m%d"),
                end_date=datetime.date.today().strftime("%Y%m%d"),
            )
            if df_repo is not None and not df_repo.empty:
                d_col = next((c for c in df_repo.columns if "date" in str(c).lower() or "日期" in str(c)), df_repo.columns[0])
                r7_col = next((c for c in df_repo.columns if "fr007" in str(c).lower() or "dr007" in str(c).lower() or "7" in str(c)), None)
                r1_col = next((c for c in df_repo.columns if "fr001" in str(c).lower() or "dr001" in str(c).lower() or "1" in str(c)), None)
                if r7_col:
                    dr7 = pd.to_numeric(df_repo[r7_col], errors="coerce")
                    new_ib = pd.DataFrame({
                        "date": pd.to_datetime(df_repo[d_col], errors="coerce").dt.strftime("%Y-%m-%d"),
                        "dr007": dr7,
                        "dr001": pd.to_numeric(df_repo[r1_col], errors="coerce") if r1_col else np.nan,
                        "policy_rate_7d": 1.50,
                        "dr007_spread_bp": ((dr7 - 1.50) * 100.0).round(1),
                        "updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    }).dropna(subset=["date", "dr007"])
                    if not new_ib.empty:
                        if ib_p.exists():
                            old_ib = pd.read_parquet(ib_p)
                            if "date" in old_ib.columns:
                                old_ib["date"] = pd.to_datetime(old_ib["date"], errors="coerce").dt.strftime("%Y-%m-%d")
                            merged_ib = pd.concat([old_ib, new_ib], ignore_index=True)
                            merged_ib = merged_ib.dropna(subset=["date"]).drop_duplicates(subset=["date"], keep="last").sort_values("date").reset_index(drop=True)
                        else:
                            merged_ib = new_ib.sort_values("date").reset_index(drop=True)
                        atomic_write_parquet(merged_ib, ib_p, index=False)
                        report["interbank_rates_sync"] = {"status": "ok", "latest_date": str(merged_ib["date"].iloc[-1])[:10]}
                    else:
                        report["interbank_rates_sync"] = {"status": "empty_kept_existing"}
                else:
                    report["interbank_rates_sync"] = {"status": "schema_mismatch_kept_existing"}
            else:
                report["interbank_rates_sync"] = {"status": "empty_kept_existing"}
        except Exception as exc:
            report["interbank_rates_sync"] = {"status": "degraded_kept_existing", "error": str(exc)}

    # 统一新鲜度裁决：联网模式严格对照真实 latest_completed_trade_date（禁止拿 nav_mat 自己比自己）
    nav_p = data_dir / "processed" / "market_elite_nav_matrix.parquet"
    am_p = data_dir / "processed" / "aligned_matrix_total_return.parquet"
    ref_trade_date = ""
    if not skip_network:
        try:
            import remote_bundle_sync as _rbs
            ref_trade_date = str(_rbs._resolve_latest_completed_trade_date() or "").strip()[:10]
        except Exception:
            ref_trade_date = ""
    if not ref_trade_date:
        cand_dates = []
        if nav_p.exists():
            try:
                cand_dates.append(str(pd.to_datetime(pd.read_parquet(nav_p).index).max())[:10])
            except Exception:
                pass
        if am_p.exists():
            try:
                _am = pd.read_parquet(am_p)
                if "date" in _am.columns and not _am.empty:
                    cand_dates.append(str(pd.to_datetime(_am["date"]).max())[:10])
            except Exception:
                pass
        ref_trade_date = max(cand_dates) if cand_dates else ""

    freshness: Dict[str, Any] = {}
    for key, path_obj in (
        ("bond_zh_us_rate", bond_p),
        ("index_valuations", val_p),
        ("interbank_rates", ib_p),
    ):
        latest_s = ""
        if path_obj.exists():
            try:
                tmp_df = pd.read_parquet(path_obj)
                if "date" in tmp_df.columns and not tmp_df.empty:
                    latest_s = str(pd.to_datetime(tmp_df["date"], errors="coerce").max())[:10]
            except Exception:
                latest_s = ""
        freshness[key] = check_table_freshness(latest_s, ref_trade_date, max_lag_trade_days=5)
    report["freshness"] = freshness
    return report


def _verify_bundle_hygiene_before_packaging(data_dir: Path, network_report: Dict[str, Any], skip_network: bool) -> Dict[str, Any]:
    """
    打包前强制洁净与双矩阵日期一致性门禁：
    若主步骤失败或核心净值矩阵含非正值/异常大跳变，立即抛错返回非 0 退出码，严禁静默发布损坏数据包！
    """
    if not skip_network:
        lk_sync = network_report.get("lakehouse_sync") or {}
        if lk_sync.get("status") == "error":
            raise RuntimeError(f"Primary lakehouse daily sync failed: {lk_sync}")

    nav_p = data_dir / "processed" / "market_elite_nav_matrix.parquet"
    am_p = data_dir / "processed" / "aligned_matrix_total_return.parquet"
    if not nav_p.exists() or not am_p.exists():
        raise FileNotFoundError("Core matrices missing before bundle packaging")

    nav_df = pd.read_parquet(nav_p).sort_index()
    am_df = pd.read_parquet(am_p)
    if nav_df.empty or am_df.empty:
        raise ValueError("Core matrices are empty before bundle packaging")

    for col in nav_df.columns:
        s = nav_df[col].dropna()
        if not s.empty:
            validate_price_series(s, asset_kind="fund", symbol=str(col))

    am_idx = pd.to_datetime(am_df["date"], errors="coerce").dt.strftime("%Y-%m-%d") if "date" in am_df.columns else am_df.index
    for col in am_df.columns:
        if col == "date" or not pd.api.types.is_numeric_dtype(am_df[col]):
            continue
        kind = "bond" if col in ("930609", "H11009") else ("gold" if col == "AU9999" else "equity")
        validate_price_series(pd.Series(am_df[col].to_numpy(), index=am_idx), asset_kind=kind, symbol=str(col))

    nav_latest = str(pd.to_datetime(nav_df.index).max())[:10]
    am_latest = str(pd.to_datetime(am_df["date"]).max())[:10] if "date" in am_df.columns else ""
    date_gap = check_table_freshness(min(nav_latest, am_latest), max(nav_latest, am_latest), max_lag_trade_days=5)

    latest_completed_td = ""
    if not skip_network:
        try:
            import remote_bundle_sync as _rbs
            latest_completed_td = str(_rbs._resolve_latest_completed_trade_date() or "").strip()[:10]
        except Exception:
            latest_completed_td = ""
    nav_vs_completed = check_table_freshness(nav_latest, latest_completed_td, max_lag_trade_days=2) if latest_completed_td else {"lag_trade_days": None, "is_fresh": True}

    if not skip_network:
        lk_sync = network_report.get("lakehouse_sync") or {}
        expected_nav_date = min(am_latest, latest_completed_td) if (am_latest and latest_completed_td) else am_latest
        if lk_sync.get("status") == "partial" and int(lk_sync.get("appended_days", 0) or 0) == 0 and expected_nav_date and nav_latest < expected_nav_date:
            raise RuntimeError(
                f"Lakehouse sync stalled (status=partial, appended_days=0, nav_latest={nav_latest} < aligned_latest={am_latest}, expected_nav_date={expected_nav_date}, latest_completed_trade_date={latest_completed_td or 'unknown'}); aborting publish to prevent false-green stale bundle."
            )

    return {
        "status": "passed",
        "nav_latest_date": nav_latest,
        "aligned_latest_date": am_latest,
        "latest_completed_trade_date": latest_completed_td or None,
        "nav_lag_vs_completed_trade_days": nav_vs_completed.get("lag_trade_days"),
        "dual_matrix_gap_trade_days": date_gap.get("lag_trade_days"),
        "dual_matrix_aligned": bool(date_gap.get("is_fresh")),
    }


def _build_mobile_compact_archive(data_dir: Path, out_tar: Path) -> Dict[str, Any]:
    """
    导出 Phase 4 跨平台轻内核紧凑数据包（零 Parquet 依赖）：
      - nav_f32.bin: row-major [n_dates, n_funds] IEEE-754 little-endian float32
      - bundle_meta.json: 完整日期轴 + 排序基金元数据
    """
    nav_path = data_dir / "processed" / "market_elite_nav_matrix.parquet"
    meta_path = data_dir / "processed" / "market_elite_meta.parquet"
    nav_df = pd.read_parquet(nav_path)
    meta_df = pd.read_parquet(meta_path)

    nav_df = nav_df.sort_index()
    meta_map: Dict[str, Dict[str, Any]] = {}
    for _, r in meta_df.iterrows():
        c = str(r.get("fund_code", "")).strip().zfill(6)
        meta_map[c] = r.to_dict()

    codes = sorted([str(c).strip().zfill(6) for c in nav_df.columns if str(c).strip().zfill(6) in meta_map])
    sub_nav = nav_df[codes]
    dates = [pd.Timestamp(d).strftime("%Y-%m-%d") for d in sub_nav.index]
    arr_f32 = np.ascontiguousarray(sub_nav.to_numpy(dtype=np.float32), dtype="<f4")

    funds_list: List[Dict[str, Any]] = []
    for c in codes:
        m = meta_map[c]
        funds_list.append({
            "code": c,
            "name": str(m.get("fund_name", c)),
            "bucket_10": str(m.get("bucket_10", "")),
            "bucket_label": str(m.get("bucket_label", "")),
            "asset_class": str(m.get("asset_class", "equity")),
            "is_index_eligible": bool(m.get("is_index_eligible", False)),
            "est_total_operating_fee": round(_safe_num(m.get("est_total_operating_fee"), 0.6), 4),
            "daily_limit_amount": _safe_num(m.get("daily_limit_amount"), 1e10),
            "purchase_status": str(m.get("purchase_status", "开放申购")),
            "real_scale_yi": round(_safe_num(m.get("real_scale_yi"), 0.0), 2) or None,
        })

    # Extract real official index & macro snapshots from pure-public local parquets
    indices_snapshot: Dict[str, Dict[str, Any]] = {}
    macro_snapshot: Dict[str, Any] = {}
    aligned_path = data_dir / "processed" / "aligned_matrix_total_return.parquet"
    if aligned_path.exists():
        try:
            am_df = pd.read_parquet(aligned_path)
            if "date" in am_df.columns:
                am_df = am_df.sort_values("date")
            for sym, col, label in [
                ("sh000300", "H00300", "沪深300(全收益)"),
                ("sh000688", "STAR50_STITCH", "科创50"),
                ("sh000922", "H00922", "中证红利(全收益)"),
            ]:
                if col in am_df.columns:
                    s = pd.to_numeric(am_df[col], errors="coerce").dropna()
                    if len(s) >= 2:
                        last_v = float(s.iloc[-1])
                        prev_v = float(s.iloc[-2])
                        chg = round((last_v / prev_v - 1.0) * 100.0, 2) if prev_v > 0 else 0.0
                        indices_snapshot[sym] = {
                            "name": label,
                            "point": round(last_v, 2),
                            "change_pct": chg,
                            "is_fallback": False,
                        }
        except Exception:
            pass

    bond_path = data_dir / "macro" / "bond_zh_us_rate.parquet"
    val_path = data_dir / "mart" / "index_valuations.parquet"
    try:
        cn_10y = None
        us_10y = None
        macro_date = dates[-1] if dates else ""
        if bond_path.exists():
            br = pd.read_parquet(bond_path)
            if "date" in br.columns:
                br = br.sort_values("date")
            s_cn = pd.to_numeric(br.get("cn_yield_10y"), errors="coerce").dropna()
            s_us = pd.to_numeric(br.get("us_yield_10y"), errors="coerce").dropna()
            if len(s_cn) > 0:
                cn_10y = round(float(s_cn.iloc[-1]), 4)
            if len(s_us) > 0:
                us_10y = round(float(s_us.iloc[-1]), 4)
            if "date" in br.columns and len(br) > 0:
                macro_date = str(br["date"].iloc[-1])[:10]

        hs300_pe = None
        hs300_close = None
        if val_path.exists():
            iv = pd.read_parquet(val_path)
            sub300 = iv[iv["index_code"].astype(str).str.contains("000300", na=False)]
            if not sub300.empty:
                sub300 = sub300.sort_values("date")
                last300 = sub300.iloc[-1]
                hs300_pe = round(_safe_num(last300.get("pe_ttm"), 0.0), 2) or None
                hs300_close = round(_safe_num(last300.get("close"), 0.0), 2) or None

        spread_bp = round((cn_10y - us_10y) * 100.0, 1) if (cn_10y is not None and us_10y is not None) else None
        erp_pct = round((100.0 / hs300_pe) - cn_10y, 2) if (hs300_pe and hs300_pe > 0 and cn_10y is not None) else None
        macro_snapshot = {
            "macro_date": macro_date,
            "cn_yield_10y": cn_10y,
            "us_yield_10y": us_10y,
            "cn_us_spread_bp": spread_bp,
            "hs300_pe_ttm": hs300_pe,
            "hs300_close": hs300_close,
            "erp_pct": erp_pct,
        }
    except Exception:
        pass

    # Embed Direction 2 (Macro Credit / FX) & Direction 3 (Public C1~C5 Paper-Trading) into bundle_meta.json for Android Rust Core
    macro_credit_compact: Dict[str, Any] = {}
    paper_trading_compact: Dict[str, Any] = {}
    try:
        import structured_macro_fundamental as _smf
        macro_credit_compact = _smf.load_macro_credit_fx_snapshot(data_dir=data_dir, allow_network=False)
    except Exception:
        macro_credit_compact = {}
    try:
        import paper_trading_verifier as _ptv
        _pt_full = _ptv.load_public_paper_trading_ledger(data_dir=data_dir)
        paper_trading_compact = _ptv.summarize_paper_trading_compact(_pt_full)
    except Exception:
        paper_trading_compact = {}

    # Embed A-share trading calendar (ISO YYYY-MM-DD, last 2 years through next year) for Android Rust Core & Kotlin alarm
    trade_calendar_iso: List[str] = []
    try:
        cal_path = data_dir / "cache" / "cn_trade_dates.json"
        if cal_path.exists():
            raw_cal = json.loads(cal_path.read_text(encoding="utf-8"))
            if isinstance(raw_cal, list):
                cur_year = datetime.date.today().year
                min_y = str(cur_year - 2)
                max_y = str(cur_year + 2)
                seen_cal = set()
                for item in raw_cal:
                    digits = str(item or "").replace("-", "").strip()[:8]
                    if len(digits) == 8 and digits.isdigit():
                        yr = digits[:4]
                        if min_y <= yr <= max_y:
                            iso = f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
                            if iso not in seen_cal:
                                seen_cal.add(iso)
                                trade_calendar_iso.append(iso)
                trade_calendar_iso.sort()
    except Exception:
        trade_calendar_iso = []

    # Embed optional forward OOS scorecard summary if generated
    forward_scorecard_compact: Dict[str, Any] = {}
    sc_path = data_dir / "processed" / "forward_scorecard.json"
    if sc_path.exists():
        try:
            forward_scorecard_compact = json.loads(sc_path.read_text(encoding="utf-8"))
        except Exception:
            forward_scorecard_compact = {}

    meta_payload = {
        "schema_version": "1.3",
        "dtype": "float32_le",
        "layout": "row_major_dates_x_funds",
        "n_dates": int(len(dates)),
        "n_funds": int(len(codes)),
        "start_date": dates[0] if dates else "",
        "end_date": dates[-1] if dates else "",
        "dates": dates,
        "funds": funds_list,
        "indices": indices_snapshot,
        "macro_snapshot": macro_snapshot,
        "macro_credit": macro_credit_compact,
        "paper_trading": paper_trading_compact,
        "forward_scorecard": forward_scorecard_compact,
        "trade_calendar": trade_calendar_iso,
    }

    with tempfile.TemporaryDirectory(prefix="agy2_mobile_") as td:
        td_p = Path(td)
        bin_p = td_p / "nav_f32.bin"
        meta_p = td_p / "bundle_meta.json"
        bin_p.write_bytes(arr_f32.tobytes(order="C"))
        meta_p.write_text(json.dumps(meta_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

        with tarfile.open(out_tar, "w:gz") as tf:
            tf.add(meta_p, arcname="bundle_meta.json")
            tf.add(bin_p, arcname="nav_f32.bin")

    return {
        "n_dates": int(len(dates)),
        "n_funds": int(len(codes)),
        "latest_trade_date": dates[-1] if dates else "",
        "nav_bin_bytes": int(arr_f32.nbytes),
    }


def build_daily_public_bundle(output_dir: Path, skip_network: bool = False) -> Dict[str, Any]:
    data_dir = runtime_paths.get_data_dir()
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    network_report: Dict[str, Any] = {"skipped": bool(skip_network)}
    if not skip_network:
        from market_lakehouse import incremental_daily_sync, reclassify_and_clean_existing_lakehouse

        network_report["trading_rules"] = _refresh_trading_rules_preserving_fees(data_dir)
        network_report["reclassify"] = reclassify_and_clean_existing_lakehouse()
        network_report["lakehouse_sync"] = incremental_daily_sync(cooldown_minutes=0)
        try:
            from data_loader import DataLoader

            dl = DataLoader()
            aligned_df = dl.sync_latest_market_data()
            aligned_latest = ""
            if aligned_df is not None and not aligned_df.empty and "date" in aligned_df.columns:
                aligned_latest = str(pd.to_datetime(aligned_df["date"]).max())[:10]
            network_report["aligned_matrix"] = {
                "status": "ok",
                "rows": int(len(aligned_df)) if aligned_df is not None else 0,
                "latest_date": aligned_latest,
            }
        except Exception as exc:
            print(f"[WARN] Aligned total-return matrix refresh skipped (kept existing): {exc}", file=sys.stderr)
            network_report["aligned_matrix"] = {"status": "error_kept_existing", "error": str(exc)}

    network_report["macro_subtables"] = _refresh_macro_and_valuation_subtables(data_dir, skip_network=bool(skip_network))

    # 生成/推进 Direction 2 (宏观信用外储 + 基金基本面快照) & Direction 3 (公开纸面实盘 C1~C5 账本)
    # 离线 --skip-network 模式下若快照文件已就绪则保持原样，避免无意义覆写 tracked 种子文件的时间戳
    try:
        import structured_macro_fundamental as _smf
        mc_p = data_dir / "macro" / "macro_credit_fx_snapshot.json"
        ff_p = data_dir / "processed" / "fund_fundamental_snapshot.json"
        if (not skip_network) or (not mc_p.exists()):
            mc_snap = _smf.fetch_and_cache_macro_credit_fx_snapshot(data_dir=data_dir, allow_network=not skip_network)
        else:
            mc_snap = _smf.load_macro_credit_fx_snapshot(data_dir=data_dir, allow_network=False)
        if (not skip_network) or (not ff_p.exists()):
            ff_snap = _smf.build_fund_fundamental_snapshot(data_dir=data_dir)
        else:
            ff_snap = json.loads(ff_p.read_text(encoding="utf-8"))
        network_report["macro_credit_fx"] = {
            "status": "ok",
            "score": mc_snap.get("macro_credit_score"),
            "is_fallback": mc_snap.get("is_fallback"),
        }
        network_report["fund_fundamental"] = {"status": "ok", "count": ff_snap.get("count", 0)}
    except Exception as exc:
        print(f"[WARN] Macro/fundamental snapshot generation error: {exc}", file=sys.stderr)
        network_report["macro_credit_fx"] = {"status": "error", "error": str(exc)}

    try:
        import paper_trading_verifier as _ptv
        pt_p = data_dir / "processed" / "public_paper_trading_nav.json"
        if (not skip_network) or (not pt_p.exists()):
            pt_ledger = _ptv.update_public_paper_trading_ledger(data_dir=data_dir)
        else:
            pt_ledger = _ptv.load_public_paper_trading_ledger(data_dir=data_dir)
        has_prod_tiers = bool((pt_ledger.get("production_live") or {}).get("tiers"))
        if (not skip_network) or (not has_prod_tiers):
            prod_rep = _ptv.record_production_recommendation(data_dir=data_dir)
        else:
            prod_rep = {"status": "skipped_existing_offline", "tiers": len((pt_ledger.get("production_live") or {}).get("tiers") or {})}
        network_report["paper_trading"] = {
            "status": "ok",
            "schema_version": pt_ledger.get("schema_version", "2.0"),
            "inception_date": pt_ledger.get("inception_date", ""),
            "tiers": len(pt_ledger.get("tiers") or {}),
            "production_live": prod_rep,
        }
    except Exception as exc:
        print(f"[WARN] Paper trading ledger update error: {exc}", file=sys.stderr)
        network_report["paper_trading"] = {"status": "error", "error": str(exc)}

    # 确保 A 股真实交易日历 cache/cn_trade_dates.json 存在（供白名单打包与双端跳过法定休市日）
    cal_file = data_dir / "cache" / "cn_trade_dates.json"
    if not cal_file.exists():
        try:
            from trading_calendar import CalendarParser
            cp = CalendarParser()
            cal_file.parent.mkdir(parents=True, exist_ok=True)
            cal_file.write_text(json.dumps(cp._trade_days_str), encoding="utf-8")
        except Exception as exc:
            print(f"[WARN] Trade calendar seed error: {exc}", file=sys.stderr)

    # 打包前强制执行双矩阵日期一致性与洁净自检（主步骤失败立即抛错阻止发布损坏包）
    hygiene_report = _verify_bundle_hygiene_before_packaging(data_dir, network_report, skip_network=bool(skip_network))
    network_report["hygiene_gate"] = hygiene_report

    # 校验白名单全部纯公开文件就绪
    missing: List[str] = []
    for rel in PUBLIC_BUNDLE_WHITELIST:
        p = data_dir / rel
        if not p.exists():
            missing.append(rel)
    if missing:
        raise FileNotFoundError(f"Missing required public bundle files: {missing}")

    # 1. 打包主公共数据包（严格白名单 13 纯公开文件，零用户隐私）
    bundle_tar = output_dir / DEFAULT_BUNDLE_FILENAME
    with tarfile.open(bundle_tar, "w:gz") as tf:
        for rel in sorted(PUBLIC_BUNDLE_WHITELIST):
            src = data_dir / rel
            tf.add(src, arcname=rel)

    # 2. 打包 Phase 4 跨平台轻内核 float32 紧凑包
    mobile_tar = output_dir / MOBILE_COMPACT_FILENAME
    compact_info = _build_mobile_compact_archive(data_dir, mobile_tar)

    # 3. 输出带 SHA256 的 manifest.json
    bundle_sha = compute_file_sha256(bundle_tar)
    mobile_sha = compute_file_sha256(mobile_tar)
    latest_date = compact_info["latest_trade_date"]
    st_file = data_dir / "processed" / "market_elite_sync_status.json"
    if st_file.exists():
        try:
            st_obj = json.loads(st_file.read_text(encoding="utf-8"))
            latest_date = str(st_obj.get("latest_date") or latest_date)[:10]
        except Exception:
            pass

    manifest = {
        "schema_version": "2.2.0",
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "latest_trade_date": latest_date,
        "fund_count": compact_info["n_funds"],
        "trading_days": compact_info["n_dates"],
        "bundle_file": DEFAULT_BUNDLE_FILENAME,
        "sha256": bundle_sha,
        "bundle_size_bytes": int(bundle_tar.stat().st_size),
        "mobile_compact_file": MOBILE_COMPACT_FILENAME,
        "mobile_compact_sha256": mobile_sha,
        "mobile_compact_size_bytes": int(mobile_tar.stat().st_size),
        "files": sorted(PUBLIC_BUNDLE_WHITELIST),
        "freshness_report": (network_report.get("macro_subtables") or {}).get("freshness", {}),
        "hygiene_gate": hygiene_report,
        "network_report": network_report,
    }
    manifest_path = output_dir / DEFAULT_MANIFEST_FILENAME
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def repack_mobile_compact_in_place(output_dir: Path) -> Dict[str, Any]:
    """
    仅重打 Phase 4 轻内核紧凑包（用于嵌入最新 forward_scorecard.json）并增量更新 manifest.json 中
    mobile_compact_sha256 / mobile_compact_size_bytes，完整保留原联网同步 network_report 不被覆盖。
    """
    data_dir = runtime_paths.get_data_dir()
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    mobile_tar = output_dir / MOBILE_COMPACT_FILENAME
    compact_info = _build_mobile_compact_archive(data_dir, mobile_tar)
    mobile_sha = compute_file_sha256(mobile_tar)
    mobile_size = int(mobile_tar.stat().st_size)

    manifest_path = output_dir / DEFAULT_MANIFEST_FILENAME
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["mobile_compact_sha256"] = mobile_sha
        manifest["mobile_compact_size_bytes"] = mobile_size
        manifest["forward_scorecard_embedded"] = (data_dir / "processed" / "forward_scorecard.json").is_file()
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        return manifest
    return build_daily_public_bundle(output_dir, skip_network=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build AGY2 daily public market data bundle & compact float32 package.")
    parser.add_argument("--output-dir", required=True, help="Directory to write tar.gz bundles and manifest.json")
    parser.add_argument("--skip-network", action="store_true", help="Skip live network refresh and package local public files only")
    parser.add_argument(
        "--repack-mobile-only",
        action="store_true",
        help="Repack only agy2-mobile-compact-v1.tar.gz (e.g. after embedding forward_scorecard.json) while preserving manifest.json network_report",
    )
    args = parser.parse_args()

    if args.repack_mobile_only:
        manifest = repack_mobile_compact_in_place(Path(args.output_dir))
    else:
        manifest = build_daily_public_bundle(Path(args.output_dir), skip_network=bool(args.skip_network))
    print(
        f"[OK] Built public bundle ({manifest['bundle_size_bytes'] / 1024 / 1024:.2f} MB) & "
        f"mobile compact ({manifest['mobile_compact_size_bytes'] / 1024 / 1024:.2f} MB) | "
        f"funds={manifest['fund_count']} | latest_date={manifest['latest_trade_date']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
