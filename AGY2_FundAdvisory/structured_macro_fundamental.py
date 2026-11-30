# -*- coding: utf-8 -*-
"""
AGY2 宏观信用/外汇储备/底层基本面与结构化事件排雷引擎 (Direction 2)
====================================================================
100% 纯客观结构化数据驱动（零外部 LLM API Key，零高频情绪噪声过拟合）：
  1. 宏观信用与外储周期 (L1 公开权威统计 -> L2 本地快照 -> L3 局部湖仓动态降级且显式标记 is_fallback)：
     - 股债性价比 ERP (100/沪深300 PE - 10Y国债)
     - 信用与货币周期 (M1/M2 同比与 M1-M2 剪刀差)
     - 实体景气度 (官方制造业 PMI)
     - 跨境流动性与外储 (国家外汇储备规模/变动 + 中美10Y利差 + 离岸人民币 USD/CNH)
  2. 基金底层基本面质量与前十大重仓去重叠：
     - 规模清盘红线 (<0.5亿 / <1亿)、申购限额冲击 (<=1000元)、费率效率、标的估值分位、基金经理任期 (<90天预警)
     - 前十大重仓股 Jaccard 重叠度计算，选基初筛直接拦截重仓高度雷同的“假分散”主动基
  3. 组合结构化事件排雷哨兵：
     - 客观扫描持仓中的迷你基清盘风险、限购/暂停申购、新换经理未满90天、高费率拖累与重仓抱团。
"""

from __future__ import annotations

import json
import math
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import numpy as np
import pandas as pd

import runtime_paths


def _safe_float(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        return f if math.isfinite(f) else None
    m = re.search(r"-?\d+(?:\.\d+)?", str(v).replace(",", ""))
    if not m:
        return None
    try:
        f = float(m.group(0))
        return f if math.isfinite(f) else None
    except Exception:
        return None


def _get_macro_snapshot_path(data_dir: Optional[Path] = None) -> Path:
    base = Path(data_dir) if data_dir is not None else runtime_paths.get_data_dir()
    return base / "macro" / "macro_credit_fx_snapshot.json"


def _get_fund_fundamental_path(data_dir: Optional[Path] = None) -> Path:
    base = Path(data_dir) if data_dir is not None else runtime_paths.get_data_dir()
    return base / "processed" / "fund_fundamental_snapshot.json"


def _read_local_bond_and_valuation(data_dir: Path) -> Dict[str, Any]:
    """始终从本地 Parquet 湖仓动态实算 10Y 中美利差与沪深300/主要指数估值分位（绝不写死静态结果）。"""
    out: Dict[str, Any] = {
        "macro_date": "",
        "cn_yield_10y": None,
        "us_yield_10y": None,
        "cn_us_spread_bp": None,
        "hs300_pe_ttm": None,
        "hs300_pe_pct": None,
        "erp_pct": None,
        "index_pe_map": {},
    }
    bond_path = data_dir / "macro" / "bond_zh_us_rate.parquet"
    if not bond_path.exists():
        bond_path = runtime_paths.resolve_data_file("macro/bond_zh_us_rate.parquet")
    if bond_path.exists():
        try:
            br = pd.read_parquet(bond_path)
            if "date" in br.columns:
                br = br.sort_values("date")
                out["macro_date"] = str(br["date"].iloc[-1])[:10]
            s_cn = pd.to_numeric(br.get("cn_yield_10y"), errors="coerce").dropna()
            s_us = pd.to_numeric(br.get("us_yield_10y"), errors="coerce").dropna()
            if len(s_cn) > 0:
                out["cn_yield_10y"] = round(float(s_cn.iloc[-1]), 4)
            if len(s_us) > 0:
                out["us_yield_10y"] = round(float(s_us.iloc[-1]), 4)
            if out["cn_yield_10y"] is not None and out["us_yield_10y"] is not None:
                out["cn_us_spread_bp"] = round((out["cn_yield_10y"] - out["us_yield_10y"]) * 100.0, 1)
        except Exception:
            pass

    val_path = data_dir / "mart" / "index_valuations.parquet"
    if not val_path.exists():
        val_path = runtime_paths.resolve_data_file("mart/index_valuations.parquet")
    if val_path.exists():
        try:
            iv = pd.read_parquet(val_path)
            if not iv.empty and "index_code" in iv.columns and "pe_ttm" in iv.columns:
                for ic, grp in iv.groupby(iv["index_code"].astype(str)):
                    g = grp.sort_values("date") if "date" in grp.columns else grp
                    pe_s = pd.to_numeric(g["pe_ttm"], errors="coerce").dropna()
                    if len(pe_s) < 5:
                        continue
                    cur_pe = float(pe_s.iloc[-1])
                    pct = float((pe_s <= cur_pe).mean() * 100.0)
                    out["index_pe_map"][str(ic)] = {
                        "pe_ttm": round(cur_pe, 2),
                        "pe_percentile": round(pct, 1),
                    }
                    if "000300" in str(ic):
                        out["hs300_pe_ttm"] = round(cur_pe, 2)
                        out["hs300_pe_pct"] = round(pct, 1)
        except Exception:
            pass

    if out["hs300_pe_ttm"] and out["hs300_pe_ttm"] > 0 and out["cn_yield_10y"] is not None:
        out["erp_pct"] = round((100.0 / out["hs300_pe_ttm"]) - out["cn_yield_10y"], 2)
    return out


def _fetch_live_akshare_macro_credit_fx() -> Dict[str, Any]:
    """L1 公开权威宏观统计拉取（国家统计局/央行/外管局经 AkShare 公共接口），单项独立容错绝不阻塞。"""
    live: Dict[str, Any] = {
        "m1_yoy": None,
        "m2_yoy": None,
        "m1_m2_scissors": None,
        "money_date": "",
        "pmi": None,
        "pmi_prev": None,
        "pmi_date": "",
        "fx_reserves_usd_100m": None,
        "fx_reserves_mom_pct": None,
        "fx_date": "",
        "usdcnh": None,
    }
    try:
        import akshare as ak
    except Exception:
        return live

    # 1. M1 / M2 货币供应量同比
    try:
        df_m = ak.macro_china_money_supply()
        if df_m is not None and not df_m.empty:
            cols = [str(c) for c in df_m.columns]
            # AkShare returns newest first or oldest first; parse date-like column
            date_col = cols[0]
            m2_col = next((c for c in cols if "M2" in c.upper() and ("同比" in c or "增长" in c)), None)
            m1_col = next((c for c in cols if "M1" in c.upper() and ("同比" in c or "增长" in c)), None)
            if m2_col and m1_col:
                # Pick first valid row (AkShare macro_china_money_supply is typically newest-first; check order)
                r_first = df_m.iloc[0]
                r_last = df_m.iloc[-1]
                row = r_first if str(r_first[date_col]) >= str(r_last[date_col]) else r_last
                m1 = _safe_float(row[m1_col])
                m2 = _safe_float(row[m2_col])
                if m1 is not None and m2 is not None:
                    live["m1_yoy"] = round(m1, 2)
                    live["m2_yoy"] = round(m2, 2)
                    live["m1_m2_scissors"] = round(m1 - m2, 2)
                    live["money_date"] = str(row[date_col]).strip()
    except Exception:
        pass

    # 2. 官方制造业 PMI
    try:
        df_p = ak.macro_china_pmi()
        if df_p is not None and not df_p.empty:
            cols = [str(c) for c in df_p.columns]
            date_col = cols[0]
            pmi_col = next((c for c in cols if "制造业" in c and "指数" in c), None) or (cols[1] if len(cols) > 1 else None)
            if pmi_col:
                newest_first = str(df_p.iloc[0][date_col]) >= str(df_p.iloc[-1][date_col])
                ordered = df_p if newest_first else df_p.iloc[::-1]
                vals: List[Tuple[str, float]] = []
                for _, rr in ordered.iterrows():
                    v = _safe_float(rr[pmi_col])
                    if v is not None and 20.0 <= v <= 80.0:
                        vals.append((str(rr[date_col]).strip(), v))
                        if len(vals) >= 2:
                            break
                if vals:
                    live["pmi_date"] = vals[0][0]
                    live["pmi"] = round(vals[0][1], 2)
                    if len(vals) >= 2:
                        live["pmi_prev"] = round(vals[1][1], 2)
    except Exception:
        pass

    # 3. 国家外汇储备
    try:
        fn = getattr(ak, "macro_china_fx_gold", None) or getattr(ak, "macro_china_fx_reserves_yearly", None)
        if fn is not None:
            df_fx = fn()
            if df_fx is not None and not df_fx.empty:
                cols = [str(c) for c in df_fx.columns]
                date_col = cols[0]
                fx_col = (
                    next((c for c in cols if "外汇" in c and ("数值" in c or "储备" in c)), None)
                    or next((c for c in cols if "外汇" in c), None)
                    or next((c for c in cols if "数值" in c and "黄金" not in c), None)
                )
                if fx_col:
                    newest_first = str(df_fx.iloc[0][date_col]) >= str(df_fx.iloc[-1][date_col])
                    ordered = df_fx if newest_first else df_fx.iloc[::-1]
                    fx_vals: List[Tuple[str, float]] = []
                    for _, rr in ordered.iterrows():
                        v = _safe_float(rr[fx_col])
                        if v is not None and v > 10000.0:
                            fx_vals.append((str(rr[date_col]).strip(), v))
                            if len(fx_vals) >= 2:
                                break
                    if fx_vals:
                        live["fx_date"] = fx_vals[0][0]
                        live["fx_reserves_usd_100m"] = round(fx_vals[0][1], 2)
                        if len(fx_vals) >= 2 and fx_vals[1][1] > 0:
                            live["fx_reserves_mom_pct"] = round((fx_vals[0][1] / fx_vals[1][1] - 1.0) * 100.0, 2)
    except Exception:
        pass

    # 4. 离岸人民币 USD/CNH
    try:
        from data_loader import DataLoader
        fx_rt = DataLoader.fetch_realtime_usdcnh_fx(use_cache=True)
        if isinstance(fx_rt, dict):
            r = _safe_float(fx_rt.get("rate") or fx_rt.get("usdcnh_rate"))
            if r is not None and 5.0 <= r <= 9.0:
                live["usdcnh"] = round(r, 4)
    except Exception:
        pass

    return live


def _score_macro_credit_dimensions(merged: Dict[str, Any]) -> Dict[str, Any]:
    """将结构化宏观指标严格按透明量化规则合成为 0..100 客观景气/信用分与维度明细。"""
    dims: List[Dict[str, Any]] = []
    scores: List[Tuple[float, float]] = []  # (score_0_100, weight)

    # 1. ERP 股债性价比 (权重 35%)
    erp = _safe_float(merged.get("erp_pct"))
    pe = _safe_float(merged.get("hs300_pe_ttm"))
    if erp is not None:
        # ERP 2.0% -> 25分, 4.5% -> 60分, 6.5%+ -> 92分
        erp_score = float(np.clip(25.0 + (erp - 2.0) * 15.0, 10.0, 95.0))
        sig = "偏多进攻" if erp >= 5.2 else ("偏空防御" if erp <= 3.0 else "中性均衡")
        dims.append({
            "key": "erp",
            "name": "股票相对债券便宜吗 (ERP)",
            "value_str": f"{erp:.2f}%" + (f" (PE {pe:.1f}x)" if pe else ""),
            "signal": sig,
            "score": round(erp_score, 1),
            "is_fallback": False,
            "note": "越大说明买股票比买国债更划算；>5.2% 属于历史偏便宜区间",
        })
        scores.append((erp_score, 0.35))

    # 2. M1-M2 信用剪刀差 (权重 25%)
    m1 = _safe_float(merged.get("m1_yoy"))
    m2 = _safe_float(merged.get("m2_yoy"))
    sc = _safe_float(merged.get("m1_m2_scissors"))
    if sc is not None and m1 is not None and m2 is not None:
        # 剪刀差 -8% -> 25分, -3% -> 55分, +2% -> 85分
        cr_score = float(np.clip(55.0 + (sc + 3.0) * 6.0, 15.0, 92.0))
        sig = "资金活跃" if sc >= -1.5 else ("资金偏冷" if sc <= -5.5 else "温和回暖")
        dims.append({
            "key": "m1_m2_scissors",
            "name": "市场资金活不活跃 (M1-M2)",
            "value_str": f"{sc:+.2f}% (M1 {m1:.1f}% / M2 {m2:.1f}%)",
            "signal": sig,
            "score": round(cr_score, 1),
            "is_fallback": False,
            "note": f"央行公开统计 ({merged.get('money_date') or '最新期'})；差值收窄或转正说明企业愿意把钱拿出来投资消费",
        })
        scores.append((cr_score, 0.25))
    else:
        dims.append({
            "key": "m1_m2_scissors",
            "name": "市场资金活不活跃 (M1-M2)",
            "value_str": "离线待同步",
            "signal": "中性观望",
            "score": 50.0,
            "is_fallback": True,
            "note": "未获取到最新央行 M1/M2 统计（离线降级中性，不伪造数据）",
        })

    # 3. 官方制造业 PMI (权重 20%)
    pmi = _safe_float(merged.get("pmi"))
    pmi_prev = _safe_float(merged.get("pmi_prev"))
    if pmi is not None:
        # PMI 48 -> 25分, 50 -> 55分, 52 -> 85分
        pmi_score = float(np.clip(55.0 + (pmi - 50.0) * 15.0, 15.0, 92.0))
        sig = "订单扩张" if pmi >= 50.3 else ("景气偏弱" if pmi <= 49.4 else "荣枯线附近")
        delta_s = f" ({pmi - pmi_prev:+.1f})" if pmi_prev is not None else ""
        dims.append({
            "key": "pmi",
            "name": "实体工厂忙不忙 (制造业PMI)",
            "value_str": f"{pmi:.1f}{delta_s}",
            "signal": sig,
            "score": round(pmi_score, 1),
            "is_fallback": False,
            "note": f"国家统计局 ({merged.get('pmi_date') or '最新月'})；高于 50 说明实体经济在扩张，低于 50 说明偏冷",
        })
        scores.append((pmi_score, 0.20))
    else:
        dims.append({
            "key": "pmi",
            "name": "实体工厂忙不忙 (制造业PMI)",
            "value_str": "离线待同步",
            "signal": "中性观望",
            "score": 50.0,
            "is_fallback": True,
            "note": "未获取到最新制造业 PMI（离线降级中性，不伪造数值）",
        })

    # 4. 外汇储备与中美利差 (权重 20%)
    spread_bp = _safe_float(merged.get("cn_us_spread_bp"))
    fx_res = _safe_float(merged.get("fx_reserves_usd_100m"))
    fx_mom = _safe_float(merged.get("fx_reserves_mom_pct"))
    usdcnh = _safe_float(merged.get("usdcnh"))
    if spread_bp is not None or fx_res is not None:
        ext_score = 52.0
        if spread_bp is not None:
            # -280bp -> 35分, -150bp -> 52分, 0bp -> 72分
            ext_score = float(np.clip(72.0 + spread_bp * 0.13, 25.0, 88.0))
        if fx_mom is not None:
            ext_score = float(np.clip(ext_score + fx_mom * 4.0, 20.0, 92.0))
        parts = []
        if fx_res is not None:
            parts.append(f"外储 ${fx_res / 10000.0:.2f}万亿")
        if spread_bp is not None:
            parts.append(f"中美利差 {spread_bp:+.0f}bp")
        if usdcnh is not None:
            parts.append(f"汇率 {usdcnh:.3f}")
        sig = "外资友好" if ext_score >= 62.0 else ("汇率承压" if ext_score <= 40.0 else "跨境平稳")
        dims.append({
            "key": "fx_and_rates",
            "name": "外汇储备与中美利率",
            "value_str": " · ".join(parts) if parts else "--",
            "signal": sig,
            "score": round(ext_score, 1),
            "is_fallback": False,
            "note": "外储稳增且中美利差收窄，通常更有利于外资回流 A 股",
        })
        scores.append((ext_score, 0.20))

    if scores:
        tot_w = sum(w for _, w in scores)
        composite = round(sum(s * w for s, w in scores) / tot_w, 1)
    else:
        composite = 50.0

    # Objective tactical equity tilt (-8% .. +8%)
    tilt_pct = round(float(np.clip((composite - 50.0) * 0.22, -8.0, 8.0)), 1)
    if composite >= 65.0:
        regime = "高赔率·信用共振偏多"
    elif composite >= 54.0:
        regime = "估值占优·温和修复均衡"
    elif composite >= 44.0:
        regime = "宽货币弱信用·红利固收底仓优先"
    else:
        regime = "宏观承压·严控回撤防御优先"

    any_fallback = any(d.get("is_fallback") for d in dims)
    all_live_count = sum(1 for d in dims if not d.get("is_fallback"))
    return {
        "updated_at": merged.get("updated_at") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "macro_date": merged.get("macro_date") or "",
        "macro_credit_score": composite,
        "regime_label": regime,
        "equity_tilt_pct": tilt_pct,
        "is_fallback": all_live_count == 0,
        "partial_fallback": any_fallback and all_live_count > 0,
        "metrics": {
            "cn_yield_10y": merged.get("cn_yield_10y"),
            "us_yield_10y": merged.get("us_yield_10y"),
            "cn_us_spread_bp": merged.get("cn_us_spread_bp"),
            "hs300_pe_ttm": merged.get("hs300_pe_ttm"),
            "hs300_pe_pct": merged.get("hs300_pe_pct"),
            "erp_pct": merged.get("erp_pct"),
            "m1_yoy": merged.get("m1_yoy"),
            "m2_yoy": merged.get("m2_yoy"),
            "m1_m2_scissors": merged.get("m1_m2_scissors"),
            "pmi": merged.get("pmi"),
            "pmi_prev": merged.get("pmi_prev"),
            "fx_reserves_usd_100m": merged.get("fx_reserves_usd_100m"),
            "fx_reserves_mom_pct": merged.get("fx_reserves_mom_pct"),
            "usdcnh": merged.get("usdcnh"),
        },
        "dimensions": dims,
    }


def fetch_and_cache_macro_credit_fx_snapshot(
    data_dir: Optional[Path] = None,
    allow_network: bool = True,
) -> Dict[str, Any]:
    """拉取/融合 L1 公开宏观信用外储数据 + 本地 Parquet 湖仓，并原子持久化至 L2 快照。"""
    base = Path(data_dir) if data_dir is not None else runtime_paths.get_data_dir()
    snap_path = _get_macro_snapshot_path(base)

    # Load previous L2 snapshot as carry-over for monthly indicators if offline
    prev_metrics: Dict[str, Any] = {}
    if snap_path.is_file():
        try:
            old = json.loads(snap_path.read_text(encoding="utf-8"))
            if isinstance(old, dict):
                prev_metrics = dict(old.get("metrics") or {})
                for k in ("money_date", "pmi_date", "fx_date"):
                    if old.get(k):
                        prev_metrics[k] = old[k]
        except Exception:
            pass

    local_bv = _read_local_bond_and_valuation(base)
    live = _fetch_live_akshare_macro_credit_fx() if allow_network else {}

    merged: Dict[str, Any] = {**prev_metrics}
    for k, v in local_bv.items():
        if v is not None and v != "" and k != "index_pe_map":
            merged[k] = v
    for k, v in live.items():
        if v is not None and v != "":
            merged[k] = v
    merged["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    result = _score_macro_credit_dimensions(merged)
    for k in ("money_date", "pmi_date", "fx_date"):
        if merged.get(k):
            result[k] = merged[k]

    try:
        snap_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = snap_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, snap_path)
    except Exception:
        pass
    return result


def load_macro_credit_fx_snapshot(
    data_dir: Optional[Path] = None,
    allow_network: bool = False,
) -> Dict[str, Any]:
    """快速读取 L2 宏观信用/外储快照；缺失时用本地 Parquet 即时合成（零阻塞）。"""
    base = Path(data_dir) if data_dir is not None else runtime_paths.get_data_dir()
    snap_path = _get_macro_snapshot_path(base)
    if not allow_network and snap_path.is_file():
        try:
            data = json.loads(snap_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "macro_credit_score" in data:
                return data
        except Exception:
            pass
    return fetch_and_cache_macro_credit_fx_snapshot(data_dir=base, allow_network=allow_network)


# =========================================================================
# 基金底层基本面质量、前十大重仓去重叠与组合结构化事件排雷
# =========================================================================

_BUCKET_TO_INDEX_CODE = {
    "broad_index": "000300",
    "dividend_value": "000922",
    "quant_mid_small": "000905",
    "active_balanced_equity": "000300",
    "active_sector_growth": "000688",
    "sector_theme_index": "000905",
}


def compute_top10_jaccard_overlap(stocks_a: Sequence[str], stocks_b: Sequence[str]) -> float:
    """计算两只基金前十大重仓股集合的 Jaccard 相似度 (0.0 .. 1.0)。"""
    sa: Set[str] = {str(x).strip().split(".")[0].zfill(6) for x in (stocks_a or []) if str(x).strip()}
    sb: Set[str] = {str(x).strip().split(".")[0].zfill(6) for x in (stocks_b or []) if str(x).strip()}
    if not sa or not sb:
        return 0.0
    inter = len(sa & sb)
    union = len(sa | sb)
    return round(inter / union, 4) if union > 0 else 0.0


def _score_single_fund_fundamental(
    scale_yi: Optional[float],
    fee_pct: float,
    daily_limit: float,
    purchase_status: str,
    asset_class: str,
    pe_pct: Optional[float] = None,
    manager_tenure_days: Optional[int] = None,
) -> Tuple[float, List[str]]:
    """计算单只基金 0..100 客观基本面质量分与结构化风险标签。"""
    score = 72.0
    flags: List[str] = []

    # 1. 规模清盘安全垫
    if scale_yi is not None and scale_yi > 0:
        if scale_yi < 0.5:
            score -= 28.0
            flags.append("MINI_FUND_LIQUIDATION_RISK")
        elif scale_yi < 1.0:
            score -= 14.0
            flags.append("SMALL_SCALE_CAUTION")
        elif 2.0 <= scale_yi <= 150.0:
            score += 8.0
        elif scale_yi > 250.0 and asset_class == "equity":
            score -= 4.0  # 超大规模主动基船大难掉头

    # 2. 费率效率
    ac = str(asset_class or "equity").lower()
    if ac in ("bond", "short_bond"):
        if fee_pct <= 0.45:
            score += 8.0
        elif fee_pct >= 0.85:
            score -= 10.0
            flags.append("HIGH_FEE_DRAG")
    else:
        if fee_pct <= 0.65:
            score += 10.0
        elif fee_pct >= 1.65:
            score -= 10.0
            flags.append("HIGH_FEE_DRAG")

    # 3. 申购限额与流动性冲击
    ps = str(purchase_status or "")
    if "暂停" in ps or "封闭" in ps:
        score -= 20.0
        flags.append("PURCHASE_SUSPENDED")
    elif daily_limit <= 1000.0:
        score -= 12.0
        flags.append("DAILY_QUOTA_SHOCK")
    elif daily_limit <= 10000.0:
        score -= 5.0

    # 4. 标的估值分位（越便宜越加分，极端泡沫扣分）
    if pe_pct is not None:
        if pe_pct <= 30.0:
            score += 7.0
        elif pe_pct >= 82.0:
            score -= 8.0
            flags.append("HIGH_VALUATION_ZONE")

    # 5. 基金经理任期稳定性
    if manager_tenure_days is not None:
        if manager_tenure_days < 90:
            score -= 14.0
            flags.append("MANAGER_CHANGE_FRESH")
        elif manager_tenure_days >= 1095:
            score += 6.0

    return round(float(np.clip(score, 10.0, 100.0)), 1), flags


def build_fund_fundamental_snapshot(
    data_dir: Optional[Path] = None,
    existing_top10_map: Optional[Dict[str, List[str]]] = None,
    existing_tenure_map: Optional[Dict[str, int]] = None,
) -> Dict[str, Any]:
    """
    从纯公开湖仓元数据 + 本地指数估值表构建 269 只基金基本面质量快照 (`fund_fundamental_snapshot.json`)。
    保留已缓存的前十大重仓股与基金经理任期信息，零私密数据。
    """
    base = Path(data_dir) if data_dir is not None else runtime_paths.get_data_dir()
    out_path = _get_fund_fundamental_path(base)

    prev_funds: Dict[str, Any] = {}
    if out_path.is_file():
        try:
            old = json.loads(out_path.read_text(encoding="utf-8"))
            if isinstance(old, dict) and isinstance(old.get("funds"), dict):
                prev_funds = old["funds"]
        except Exception:
            pass

    meta_path = base / "processed" / "market_elite_meta.parquet"
    if not meta_path.exists():
        meta_path = runtime_paths.resolve_data_file("processed/market_elite_meta.parquet")
    if not meta_path.exists():
        return {"updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "count": 0, "funds": {}}

    bv = _read_local_bond_and_valuation(base)
    idx_pe_map: Dict[str, Dict[str, float]] = bv.get("index_pe_map") or {}
    meta_df = pd.read_parquet(meta_path)

    # Also read local holdings cache if available (`data/fund_top10_cache.json`)
    top10_extra: Dict[str, List[str]] = dict(existing_top10_map or {})
    tenure_extra: Dict[str, int] = dict(existing_tenure_map or {})

    funds_out: Dict[str, Dict[str, Any]] = {}
    for _, r in meta_df.iterrows():
        c = str(r.get("fund_code", "")).strip().zfill(6)
        if not c:
            continue
        prev = prev_funds.get(c) or {}
        scale = _safe_float(r.get("real_scale_yi"))
        if scale is not None and scale <= 0:
            scale = None
        fee = _safe_float(r.get("est_total_operating_fee"))
        fee = fee if fee is not None else 0.6
        dlim = _safe_float(r.get("daily_limit_amount"))
        dlim = dlim if dlim is not None else 1e10
        pstat = str(r.get("purchase_status") or "开放申购")
        ac = str(r.get("asset_class") or "equity")
        b10 = str(r.get("bucket_10") or "")

        pe_pct = None
        pe_ttm = None
        idx_code = _BUCKET_TO_INDEX_CODE.get(b10)
        if idx_code:
            for k_idx, v_idx in idx_pe_map.items():
                if idx_code in str(k_idx):
                    pe_ttm = v_idx.get("pe_ttm")
                    pe_pct = v_idx.get("pe_percentile")
                    break

        top10 = top10_extra.get(c) or prev.get("top10_stocks") or []
        tenure = tenure_extra.get(c) if c in tenure_extra else prev.get("manager_tenure_days")

        q_score, flags = _score_single_fund_fundamental(
            scale_yi=scale,
            fee_pct=fee,
            daily_limit=dlim,
            purchase_status=pstat,
            asset_class=ac,
            pe_pct=pe_pct,
            manager_tenure_days=tenure,
        )
        funds_out[c] = {
            "fund_code": c,
            "fund_name": str(r.get("fund_name") or c),
            "bucket_10": b10,
            "asset_class": ac,
            "scale_yi": round(scale, 2) if scale is not None else None,
            "est_total_operating_fee": round(fee, 3),
            "daily_limit_amount": dlim,
            "purchase_status": pstat,
            "benchmark_pe_ttm": pe_ttm,
            "benchmark_pe_pct": pe_pct,
            "manager_tenure_days": tenure,
            "top10_stocks": list(top10)[:10],
            "quality_score": q_score,
            "risk_flags": flags,
        }

    payload = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(funds_out),
        "funds": funds_out,
    }
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, out_path)
    except Exception:
        pass
    return payload


def load_fund_fundamental_snapshot(data_dir: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    """读取基金基本面质量字典；若快照尚不存在则自动从湖仓即时构建。"""
    base = Path(data_dir) if data_dir is not None else runtime_paths.get_data_dir()
    p = _get_fund_fundamental_path(base)
    if p.is_file():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("funds"), dict) and raw["funds"]:
                return raw["funds"]
        except Exception:
            pass
    built = build_fund_fundamental_snapshot(data_dir=base)
    return built.get("funds") or {}


def evaluate_portfolio_structured_events(
    holdings: Dict[str, Any],
    data_dir: Optional[Path] = None,
    fundamental_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    对当前账本真实持仓（>=200元核心及活跃持仓）进行客观结构化事件排雷：
      - 迷你基清盘红线 (<0.5亿高危 / 0.5~1亿预警)
      - 暂停申购或大额限购冲击 (<=1000元/日)
      - 新任基金经理未满90天观察期
      - 高综合费率拖累
      - 两只权益基金前十大重仓股 Jaccard 重叠度 >= 0.50（隐性抱团）
    """
    fmap = fundamental_map if fundamental_map is not None else load_fund_fundamental_snapshot(data_dir=data_dir)
    alerts: List[Dict[str, Any]] = []
    holding_items: List[Dict[str, Any]] = []
    equity_top10: List[Tuple[str, str, List[str]]] = []

    for raw_c, h in (holdings or {}).items():
        c = str(raw_c).strip().zfill(6)
        sh = _safe_float(getattr(h, "shares", None) if not isinstance(h, dict) else h.get("shares")) or 0.0
        nav = _safe_float(getattr(h, "current_nav", None) if not isinstance(h, dict) else h.get("current_nav")) or 1.0
        mv = round(sh * nav, 2)
        if mv < 200.0:
            continue
        fname = str(getattr(h, "fund_name", c) if not isinstance(h, dict) else h.get("fund_name", c))
        fm = fmap.get(c) or {}
        scale = _safe_float(fm.get("scale_yi"))
        fee = _safe_float(fm.get("est_total_operating_fee"))
        dlim = _safe_float(fm.get("daily_limit_amount"))
        pstat = str(fm.get("purchase_status") or "")
        tenure = fm.get("manager_tenure_days")
        top10 = fm.get("top10_stocks") or []
        q_score = fm.get("quality_score")

        if top10 and str(fm.get("asset_class") or "equity").lower() not in ("bond", "short_bond", "gold"):
            equity_top10.append((c, fname, list(top10)))

        fund_alerts: List[str] = []
        if scale is not None and scale < 0.5:
            alerts.append({
                "fund_code": c,
                "fund_name": fname,
                "event_type": "MINI_FUND_LIQUIDATION_RISK",
                "severity": "high",
                "title": f"清盘预警 · 规模仅 {scale:.2f} 亿",
                "detail": "基金资产净值低于 0.5 亿元清盘红线，存在强制清盘或转型风险，建议择机切换至同赛道百亿级/宽基标的。",
            })
            fund_alerts.append("清盘红线")
        elif scale is not None and scale < 1.0:
            alerts.append({
                "fund_code": c,
                "fund_name": fname,
                "event_type": "SMALL_SCALE_CAUTION",
                "severity": "medium",
                "title": f"迷你基关注 · 规模 {scale:.2f} 亿",
                "detail": "规模偏小（<1亿元），大额申赎易造成净值剧烈波动，建议控制单基仓位。",
            })
            fund_alerts.append("迷你基")

        if "暂停" in pstat or "封闭" in pstat:
            alerts.append({
                "fund_code": c,
                "fund_name": fname,
                "event_type": "PURCHASE_SUSPENDED",
                "severity": "medium",
                "title": f"申购受限 · {pstat}",
                "detail": "当前处于暂停申购或封闭状态，无法按原计划定投补仓，请确认替代标的。",
            })
            fund_alerts.append("暂停申购")
        elif dlim is not None and dlim <= 1000.0:
            alerts.append({
                "fund_code": c,
                "fund_name": fname,
                "event_type": "DAILY_QUOTA_SHOCK",
                "severity": "medium",
                "title": f"严格限购 · 单日上限 ¥{dlim:,.0f}",
                "detail": "单日申购限额极低，大额调仓需拆单多日或启用同指数平替标的。",
            })
            fund_alerts.append("严限购")

        if tenure is not None and int(tenure) < 90:
            alerts.append({
                "fund_code": c,
                "fund_name": fname,
                "event_type": "MANAGER_CHANGE_FRESH",
                "severity": "high",
                "title": f"新换基金经理 · 任职仅 {int(tenure)} 天",
                "detail": "基金经理变更未满 90 天，历史业绩参考性下降，建议观察持仓风格是否发生漂移。",
            })
            fund_alerts.append("新换经理")

        if fee is not None and fee >= 1.70:
            alerts.append({
                "fund_code": c,
                "fund_name": fname,
                "event_type": "HIGH_FEE_DRAG",
                "severity": "low",
                "title": f"高费率提示 · 综合运作费 {fee:.2f}%/年",
                "detail": "年化管理+托管+销售服务费偏高，长期复利损耗明显，若无稳定超额建议考虑低费指数替代。",
            })
            fund_alerts.append("高费率")

        holding_items.append({
            "fund_code": c,
            "fund_name": fname,
            "market_value": mv,
            "scale_yi": scale,
            "est_total_operating_fee": fee,
            "quality_score": q_score,
            "risk_badges": fund_alerts,
        })

    # Pairwise top-10 stock overlap crowding check
    overlap_pairs: List[Dict[str, Any]] = []
    for i in range(len(equity_top10)):
        c1, n1, s1 = equity_top10[i]
        for j in range(i + 1, len(equity_top10)):
            c2, n2, s2 = equity_top10[j]
            jac = compute_top10_jaccard_overlap(s1, s2)
            if jac >= 0.50:
                overlap_pairs.append({
                    "fund_a": c1,
                    "fund_a_name": n1,
                    "fund_b": c2,
                    "fund_b_name": n2,
                    "jaccard_overlap": jac,
                })
                alerts.append({
                    "fund_code": f"{c1}/{c2}",
                    "fund_name": f"{n1} × {n2}",
                    "event_type": "TOP10_STOCK_CROWDING",
                    "severity": "medium",
                    "title": f"重仓股高度重叠 · Jaccard {jac * 100:.0f}%",
                    "detail": "两只权益基金前十大重仓股高度雷同，存在“买多只却押注同一批股票”的假分散风险。",
                })

    sev_order = {"high": 0, "medium": 1, "low": 2}
    alerts.sort(key=lambda x: sev_order.get(x.get("severity", "low"), 3))
    return {
        "inspected_holdings": len(holding_items),
        "alert_count": len(alerts),
        "high_risk_count": sum(1 for a in alerts if a.get("severity") == "high"),
        "overlap_pairs": overlap_pairs,
        "alerts": alerts,
        "holdings_quality": holding_items,
    }
