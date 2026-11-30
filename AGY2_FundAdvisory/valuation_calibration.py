# -*- coding: utf-8 -*-
"""
AGY2 盘中估值误差回检、归因诊断与动态自修复引擎 (Direction 1)
==============================================================
严格遵守宪法第二条：
  1. 盘后官方净值 (is_official_nav=True) 拥有绝对主权，绝不被覆盖；
  2. 东财/天天官方盘中实时估值原样保留为主展示值；
  3. 本模块建立长达 60 个交易日的「盘中估值 vs 盘后官方净值」配对误差台账，
     自动计算 MAE / RMSE / 系统偏置 / OLS 有效仓位斜率 / 相关性，
     产出四类客观误差归因（高可信 / 仓位漂移 / 风格漂移 / QDII时差汇率 / 系统偏置），
     并输出动态自修复系数与参考纠偏值（对无官方估值的穿透标的直接生效）。
"""

from __future__ import annotations

import json
import math
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

import runtime_paths

_LEDGER_LOCK = threading.Lock()
_MAX_DAYS_PER_FUND = 60


def _get_ledger_path() -> Path:
    return runtime_paths.get_data_dir() / "valuation_error_ledger.json"


def _load_ledger_raw() -> Dict[str, Any]:
    p = _get_ledger_path()
    if not p.is_file():
        return {"version": 1, "funds": {}}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("funds"), dict):
            return data
    except Exception:
        pass
    return {"version": 1, "funds": {}}


def _save_ledger_raw(data: Dict[str, Any]) -> None:
    p = _get_ledger_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _prune_fund_days(days_map: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    if len(days_map) <= _MAX_DAYS_PER_FUND:
        return days_map
    keep = sorted(days_map.keys())[-_MAX_DAYS_PER_FUND:]
    return {k: days_map[k] for k in keep}


def _safe_float(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _in_capture_window(now: datetime) -> bool:
    """仅允许 14:45:00 ~ 15:00:59 本地交易尾盘窗口写入盘中估值样本，消除早盘行情时间错位污染。"""
    secs = now.hour * 3600 + now.minute * 60 + now.second
    return (14 * 3600 + 45 * 60) <= secs <= (15 * 3600 + 59)


def _captured_at_in_window(ts: Any) -> bool:
    s = str(ts or "").strip()
    if len(s) < 16:
        return False
    hm = s[11:16]
    try:
        hh_s, mm_s = hm.split(":", 1)
        hh, mm = int(hh_s), int(mm_s)
        return (14 * 60 + 45) <= (hh * 60 + mm) <= (15 * 60)
    except Exception:
        return False


def record_intraday_estimate(
    fund_code: str,
    trade_date: str,
    est_chg_pct: float,
    source: str = "eastmoney",
    fund_name: str = "",
    now: Optional[datetime] = None,
) -> None:
    """记录单只基金某交易日 14:45–15:00 窗口内的盘中估算涨跌幅。"""
    cur_now = now if now is not None else datetime.now()
    code = str(fund_code).strip().zfill(6)
    dt = str(trade_date).strip()[:10]
    val = _safe_float(est_chg_pct)
    if not code or len(dt) != 10 or val is None:
        return
    if not (_in_capture_window(cur_now) and dt == cur_now.strftime("%Y-%m-%d")):
        return
    with _LEDGER_LOCK:
        ledger = _load_ledger_raw()
        f_entry = ledger["funds"].setdefault(code, {"fund_name": fund_name or code, "days": {}})
        if fund_name:
            f_entry["fund_name"] = fund_name
        day = f_entry["days"].setdefault(dt, {})
        day["est_chg_pct"] = round(val, 4)
        day["source"] = str(source or "eastmoney")
        day["est_captured_at"] = cur_now.strftime("%Y-%m-%d %H:%M:%S")
        # If official_chg_pct was already recorded, recompute residual immediately
        off = _safe_float(day.get("official_chg_pct"))
        if off is not None:
            err = off - val
            day["err_pct"] = round(err, 4)
            day["abs_err_pct"] = round(abs(err), 4)
        f_entry["days"] = _prune_fund_days(f_entry["days"])
        _save_ledger_raw(ledger)


def reconcile_official_nav_close(
    fund_code: str,
    official_date: str,
    official_chg_pct: float,
    fund_name: str = "",
) -> Optional[Dict[str, Any]]:
    """
    盘后官方净值公布后，与同日已记录的盘中估值自动配对并写入误差残差。
    若当日存在配对盘中估值，返回配对误差明细字典；否则记录官方值备查。
    """
    code = str(fund_code).strip().zfill(6)
    dt = str(official_date).strip()[:10]
    off = _safe_float(official_chg_pct)
    if not code or len(dt) != 10 or off is None:
        return None
    with _LEDGER_LOCK:
        ledger = _load_ledger_raw()
        f_entry = ledger["funds"].setdefault(code, {"fund_name": fund_name or code, "days": {}})
        if fund_name:
            f_entry["fund_name"] = fund_name
        day = f_entry["days"].setdefault(dt, {})
        day["official_chg_pct"] = round(off, 4)
        day["official_recorded_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        est = _safe_float(day.get("est_chg_pct"))
        paired = None
        if est is not None:
            err = off - est
            day["err_pct"] = round(err, 4)
            day["abs_err_pct"] = round(abs(err), 4)
            paired = {
                "fund_code": code,
                "date": dt,
                "est_chg_pct": round(est, 4),
                "official_chg_pct": round(off, 4),
                "err_pct": round(err, 4),
                "abs_err_pct": round(abs(err), 4),
            }
        f_entry["days"] = _prune_fund_days(f_entry["days"])
        _save_ledger_raw(ledger)
        return paired


def batch_ingest_quotes_for_calibration(
    quotes_map: Dict[str, Any],
    now: Optional[datetime] = None,
) -> int:
    """
    在一次锁内批量吸收实时行情（仅 14:45–15:00 当日快照）或盘后官方净值对象（兼容 RealtimeFundQuote 与 dict），
    零串行磁盘 I/O 抖动。返回本次写入/配对的记录数。
    """
    if not quotes_map:
        return 0
    cur_now = now if now is not None else datetime.now()
    now_str = cur_now.strftime("%Y-%m-%d %H:%M:%S")
    today_s = now_str[:10]
    in_win = _in_capture_window(cur_now)
    touched = 0
    with _LEDGER_LOCK:
        ledger = _load_ledger_raw()
        for raw_code, q in quotes_map.items():
            code = str(raw_code).strip().zfill(6)
            if not code or q is None:
                continue
            get_f = (lambda k, d=None: q.get(k, d)) if isinstance(q, dict) else (lambda k, d=None: getattr(q, k, d))
            fname = str(get_f("name") or get_f("fund_name") or code)
            is_off = bool(get_f("is_official_nav", False))
            pdate = str(get_f("official_pdate") or get_f("jzrq") or "")[:10]
            gztime = str(get_f("gztime") or "")[:10]
            off_chg = _safe_float(get_f("official_chg_pct"))
            est_chg = _safe_float(get_f("est_gszzl"))
            if est_chg is None:
                est_chg = _safe_float(get_f("penetration_gszzl"))
            if est_chg is None:
                est_chg = _safe_float(get_f("gszzl"))
            src = str(get_f("est_source") or get_f("data_source") or get_f("source") or "eastmoney")

            f_entry = ledger["funds"].setdefault(code, {"fund_name": fname, "days": {}})
            if fname and fname != code:
                f_entry["fund_name"] = fname

            # 1. Record intraday estimate ONLY during 14:45–15:00 window & today's gztime
            if (not is_off) and in_win and est_chg is not None and gztime == today_s and src != "平盘兜底":
                day = f_entry["days"].setdefault(gztime, {})
                day["est_chg_pct"] = round(est_chg, 4)
                day["source"] = src
                day["est_captured_at"] = now_str
                touched += 1

            # 2. Reconcile official post-close NAV against same-day window estimate
            if is_off and off_chg is not None and len(pdate) == 10:
                day = f_entry["days"].setdefault(pdate, {})
                day["official_chg_pct"] = round(off_chg, 4)
                day["official_recorded_at"] = now_str
                if _safe_float(day.get("est_chg_pct")) is None and in_win and pdate == today_s and est_chg is not None and src != "平盘兜底":
                    day["est_chg_pct"] = round(est_chg, 4)
                    day["source"] = src
                    day["est_captured_at"] = now_str
                prev_est = _safe_float(day.get("est_chg_pct"))
                if prev_est is not None and _captured_at_in_window(day.get("est_captured_at")):
                    err = off_chg - prev_est
                    day["err_pct"] = round(err, 4)
                    day["abs_err_pct"] = round(abs(err), 4)
                touched += 1

            f_entry["days"] = _prune_fund_days(f_entry["days"])
        if touched > 0:
            _save_ledger_raw(ledger)
    return touched


def _is_qdii_or_overseas(fund_name: str) -> bool:
    n = str(fund_name or "").upper()
    return any(k in n for k in ("QDII", "纳斯达克", "纳指", "标普", "美股", "全球", "恒生", "港股", "日经", "德国", "海外"))


def evaluate_fund_valuation_health(
    fund_code: str,
    fund_name: str = "",
    current_est_chg_pct: Optional[float] = None,
    is_official_nav: bool = False,
    _ledger_override: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    基于近 20 个配对交易日（仅 14:45–15:00 尾盘采样 + MAD 离群剔除）计算单只基金估值精度、归因分类与动态自修复参考值。
    """
    code = str(fund_code).strip().zfill(6)
    ledger = _ledger_override if _ledger_override is not None else _load_ledger_raw()
    f_entry = (ledger.get("funds") or {}).get(code) or {}
    fname = fund_name or str(f_entry.get("fund_name") or code)
    days_map: Dict[str, Dict[str, Any]] = f_entry.get("days") or {}

    paired_rows: List[Dict[str, Any]] = []
    for dt in sorted(days_map.keys()):
        d = days_map[dt]
        e = _safe_float(d.get("est_chg_pct"))
        o = _safe_float(d.get("official_chg_pct"))
        if e is not None and o is not None and _captured_at_in_window(d.get("est_captured_at")):
            paired_rows.append(
                {
                    "date": dt,
                    "est_chg_pct": round(e, 4),
                    "official_chg_pct": round(o, 4),
                    "err_pct": round(o - e, 4),
                    "abs_err_pct": round(abs(o - e), 4),
                }
            )

    recent = paired_rows[-20:]
    if len(recent) >= 5:
        raw_errs = np.array([r["err_pct"] for r in recent], dtype=float)
        med = float(np.median(raw_errs))
        mad = float(np.median(np.abs(raw_errs - med)))
        thresh = 3.0 * 1.4826 * mad
        if mad > 1e-6:
            recent = [r for r in recent if abs(r["err_pct"] - med) <= thresh]

    n = len(recent)
    if n < 3:
        return {
            "fund_code": code,
            "fund_name": fname,
            "sample_days": n,
            "mae_pct": None,
            "rmse_pct": None,
            "mean_bias_pct": 0.0,
            "scale_factor": 1.0,
            "corr": None,
            "stars": 4 if n == 0 else 4,
            "trust_level": "collecting",
            "attribution_code": "COLLECTING",
            "attribution_label": f"误差采样中 ({n}/10日，仅采集 14:45–15:00 快照)",
            "self_repair_applied": False,
            "calibrated_chg_pct": round(current_est_chg_pct, 2) if current_est_chg_pct is not None else None,
            "action_advice": "系统正在自动累计 14:45–15:00 盘中估值与盘后官方净值配对样本，满 10 个交易日后开启动态自校准。",
            "recent_pairs": recent[-5:],
        }

    est_arr = np.array([r["est_chg_pct"] for r in recent], dtype=float)
    off_arr = np.array([r["official_chg_pct"] for r in recent], dtype=float)
    err_arr = off_arr - est_arr

    mae = float(np.mean(np.abs(err_arr)))
    rmse = float(np.sqrt(np.mean(err_arr ** 2)))
    mean_bias = float(np.median(err_arr))

    # OLS slope: official = scale_factor * est + intercept
    var_est = float(np.var(est_arr))
    var_off = float(np.var(off_arr))
    if var_est > 1e-6:
        cov_eo = float(np.mean((est_arr - np.mean(est_arr)) * (off_arr - np.mean(off_arr))))
        scale_factor = cov_eo / var_est
        corr = cov_eo / math.sqrt(max(var_est * var_off, 1e-12)) if var_off > 1e-6 else 1.0
    else:
        scale_factor = 1.0
        corr = 1.0

    scale_clamped = float(np.clip(scale_factor, 0.65, 1.25))
    # Median residual after applying OLS scale avoids double-counting proportional drift on zero-intercept funds
    res_arr = off_arr - scale_clamped * est_arr
    bias_clamped = float(np.clip(float(np.median(res_arr)), -0.35, 0.35))
    corr_clamped = float(np.clip(corr, -1.0, 1.0))

    # Four-class objective attribution
    is_qdii = _is_qdii_or_overseas(fname)
    if mae <= 0.20:
        attr_code = "HIGH_ACCURACY"
        attr_label = f"高可信 · 均差±{mae:.2f}%"
        stars, trust = 5, "high"
        advice = "历史盘中估值与盘后官方净值高度一致，14:30 申赎决策可直接信赖。"
    elif is_qdii and mae > 0.40:
        attr_code = "QDII_FX_LAG"
        attr_label = f"海外时差/汇率错配 · ±{mae:.2f}%"
        stars, trust = (3 if mae <= 0.80 else 2), ("medium" if mae <= 0.80 else "low")
        advice = "海外 QDII 受隔夜美股/港股与离岸汇率折算影响较大，建议以分批定投为主，勿按单日盘中估值重仓博弈。"
    elif corr_clamped >= 0.82 and abs(scale_factor - 1.0) >= 0.12:
        attr_code = "POSITION_DRIFT"
        attr_label = f"仓位/Beta漂移 · 系数{scale_factor:.2f}"
        stars, trust = (4 if mae <= 0.40 else 3), "medium"
        advice = f"基金实际仓位/弹性与估算基准存在比例差异（OLS斜率 {scale_factor:.2f}），系统已自动应用动态仓位系数纠偏。"
    elif corr_clamped < 0.72 and mae > 0.35:
        attr_code = "STYLE_DRIFT"
        attr_label = f"风格漂移/重仓失效 · ±{mae:.2f}%"
        stars, trust = 2, "low"
        advice = "近 20 日盘中估值与官方净值相关性偏低，疑似基金经理大幅调仓或季报重仓失效，14:30 操作慎用盘中估值。"
    elif abs(mean_bias) >= 0.15:
        attr_code = "SYSTEMATIC_BIAS"
        attr_label = f"系统偏置 {mean_bias:+.2f}%"
        stars, trust = 4, "medium"
        advice = f"估值存在稳定单向偏置（中位偏差 {mean_bias:+.2f}%），可能源于费率或大额申赎摊薄，系统已启用去偏置校准。"
    else:
        attr_code = "NORMAL_NOISE"
        attr_label = f"常规波动 · 均差±{mae:.2f}%"
        stars, trust = (4 if mae <= 0.35 else 3), "medium"
        advice = "盘中估值误差处于正常波动范围，可作为 14:30 仓位管理参考。"

    # Self-repair activates when >= 10 paired days & strong linear relationship (corr >= 0.72)
    can_repair = (not is_official_nav) and n >= 10 and corr_clamped >= 0.72 and (
        attr_code in ("POSITION_DRIFT", "SYSTEMATIC_BIAS") or mae > 0.20
    )
    calibrated = None
    if current_est_chg_pct is not None:
        if can_repair:
            calibrated = round(float(current_est_chg_pct) * scale_clamped + bias_clamped, 2)
        else:
            calibrated = round(float(current_est_chg_pct), 2)

    return {
        "fund_code": code,
        "fund_name": fname,
        "sample_days": n,
        "mae_pct": round(mae, 3),
        "rmse_pct": round(rmse, 3),
        "mean_bias_pct": round(mean_bias, 3),
        "scale_factor": round(scale_clamped, 3),
        "raw_scale_factor": round(scale_factor, 3),
        "corr": round(corr_clamped, 3),
        "stars": stars,
        "trust_level": trust,
        "attribution_code": attr_code,
        "attribution_label": attr_label,
        "self_repair_applied": can_repair,
        "calibrated_chg_pct": calibrated,
        "action_advice": advice,
        "recent_pairs": recent[-5:],
    }


def get_self_repair_params(fund_code: str) -> Optional[Dict[str, float]]:
    """供 valuation_engine 四级穿透估算调用：返回经过统计检验的 (scale_factor, mean_bias_pct)。"""
    diag = evaluate_fund_valuation_health(fund_code)
    if diag.get("sample_days", 0) >= 10 and (diag.get("corr") or 0.0) >= 0.75:
        return {
            "scale_factor": float(diag["scale_factor"]),
            "mean_bias_pct": float(diag["mean_bias_pct"]),
            "mae_pct": float(diag["mae_pct"] or 0.0),
        }
    return None


def summarize_portfolio_valuation_calibration(
    codes: Sequence[str],
    fund_names: Optional[Dict[str, str]] = None,
    current_quotes: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """汇总组合级估值回检精度、高漂移警示基金清单及逐基诊断详情。"""
    ledger = _load_ledger_raw()
    names = fund_names or {}
    quotes = current_quotes or {}
    items: List[Dict[str, Any]] = []
    maes: List[float] = []
    repaired_cnt = 0
    drift_alerts: List[Dict[str, Any]] = []

    for raw_c in codes:
        c = str(raw_c).strip().zfill(6)
        q = quotes.get(c)
        cur_est = None
        is_off = False
        if q is not None:
            if isinstance(q, dict):
                cur_est = _safe_float(q.get("gszzl"))
                is_off = bool(q.get("is_official_nav", False))
            else:
                cur_est = _safe_float(getattr(q, "gszzl", None))
                is_off = bool(getattr(q, "is_official_nav", False))
        diag = evaluate_fund_valuation_health(
            c,
            fund_name=names.get(c, ""),
            current_est_chg_pct=cur_est,
            is_official_nav=is_off,
            _ledger_override=ledger,
        )
        items.append(diag)
        if diag["mae_pct"] is not None:
            maes.append(float(diag["mae_pct"]))
        if diag["self_repair_applied"]:
            repaired_cnt += 1
        if diag["attribution_code"] in ("STYLE_DRIFT", "POSITION_DRIFT", "QDII_FX_LAG"):
            drift_alerts.append(
                {
                    "fund_code": c,
                    "fund_name": diag["fund_name"],
                    "attribution_code": diag["attribution_code"],
                    "attribution_label": diag["attribution_label"],
                    "mae_pct": diag["mae_pct"],
                    "advice": diag["action_advice"],
                }
            )

    avg_mae = round(sum(maes) / len(maes), 3) if maes else None
    return {
        "total_funds": len(items),
        "calibrated_funds": len(maes),
        "self_repaired_count": repaired_cnt,
        "portfolio_avg_mae_pct": avg_mae,
        "drift_alert_count": len(drift_alerts),
        "drift_alerts": drift_alerts,
        "items": items,
    }
