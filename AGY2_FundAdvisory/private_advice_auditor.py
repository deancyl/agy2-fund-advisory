# -*- coding: utf-8 -*-
"""
AGY2 Private Ledger Four-Dimensional Forward Audit Engine
=========================================================
私有真实持仓四维回检核心引擎（本地隐私目录 `data/private_audit/`，严格受 `.gitignore` 屏蔽）：
  1. 密码学防篡改 SHA256 哈希链 JSONL 快照留痕（复用 `forward_audit_logger.compute_entry_sha256`）
  2. 诚实质量门禁（`VERIFIED` vs `DEGRADED`）：数据滞后 > 3 个交易日、十维有效投票 < 4 维、
     或缺少持仓净值快照时强制标为 `DEGRADED`，严禁混入正常胜率统计！
  3. 事后 `T+1 / T+5 / T+20` 扣费官方净值归因（严格区分湖仓内子集 vs 非湖仓外推子集，严禁虚构净值）
  4. 同分母 `shadow_portfolio_tracker` 实盘 vs 原始躺平四维实证体检卡（Dim A/B/C/D）
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np
import pandas as pd

import forward_audit_logger as fal
import runtime_paths
import shadow_portfolio_tracker as spt
import user_holdings_lakehouse as uhl

SCHEMA_VERSION = "1.0"
EVAL_HORIZONS: Tuple[Tuple[str, int, int], ...] = (
    ("T+1", 1, 3),
    ("T+5", 5, 8),
    ("T+20", 20, 28),
)


def _safe_ledger_id(ledger_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_\-]", "_", str(ledger_id or "default").strip())
    return cleaned or "default"


def get_private_audit_path(ledger_id: str, data_dir: Optional[Path] = None) -> Path:
    """解析私有建议审计账本 JSONL 落盘路径：`<data_dir>/private_audit/<safe_ledger_id>_advice_log.jsonl`。"""
    base = Path(data_dir).resolve() if data_dir is not None else runtime_paths.get_data_dir()
    return base / "private_audit" / f"{_safe_ledger_id(ledger_id)}_advice_log.jsonl"


def _extract_pos_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        f = float(val)
        if np.isnan(f) or np.isinf(f) or f <= 0.0:
            return None
        return f
    except (TypeError, ValueError):
        return None


def _extract_quote_nav(quote: Any) -> Optional[float]:
    if quote is None:
        return None
    if isinstance(quote, (int, float)):
        return _extract_pos_float(quote)
    if isinstance(quote, dict):
        for k in ("official_nav", "dwjz", "gsz", "current_nav", "latest_nav", "nav", "unit_nav"):
            v = _extract_pos_float(quote.get(k))
            if v is not None:
                return v
        return None
    for k in ("official_nav", "dwjz", "gsz", "current_nav", "latest_nav", "nav", "unit_nav"):
        v = _extract_pos_float(getattr(quote, k, None))
        if v is not None:
            return v
    return None


def _extract_holding_field(h: Any, field: str, default: Any = None) -> Any:
    if isinstance(h, dict):
        return h.get(field, default)
    return getattr(h, field, default)


def _resolve_lakehouse_paths(data_dir: Optional[Path] = None) -> Tuple[Optional[Path], Optional[Path]]:
    if data_dir is not None:
        base = Path(data_dir).resolve()
        nav_p = base / "processed" / "market_elite_nav_matrix.parquet"
        meta_p = base / "processed" / "market_elite_meta.parquet"
        return (nav_p if nav_p.is_file() else None, meta_p if meta_p.is_file() else None)
    nav_p = runtime_paths.resolve_data_file("processed/market_elite_nav_matrix.parquet")
    meta_p = runtime_paths.resolve_data_file("processed/market_elite_meta.parquet")
    return (nav_p if nav_p.is_file() else None, meta_p if meta_p.is_file() else None)


def _load_lakehouse_metadata(data_dir: Optional[Path] = None) -> Tuple[Set[str], str]:
    """返回 (统一湖仓6位基金代码集合[269精英+用户持仓扩展], 湖仓最新日期 YYYY-MM-DD)。"""
    codes: Set[str] = set()
    latest_date = ""
    _, meta_p = _resolve_lakehouse_paths(data_dir)
    if meta_p is not None:
        try:
            meta_df = pd.read_parquet(meta_p)
            col = "fund_code" if "fund_code" in meta_df.columns else ("symbol" if "symbol" in meta_df.columns else None)
            if col:
                codes.update(str(x).strip().zfill(6) for x in meta_df[col].dropna().tolist() if str(x).strip())
        except Exception:
            pass
    try:
        nav_df = uhl.load_unified_nav_matrix(data_dir=data_dir)
        if not nav_df.empty:
            codes.update(str(c).strip().zfill(6) for c in nav_df.columns if str(c).strip() and nav_df[c].notna().any())
            latest_date = str(pd.to_datetime(nav_df.index, errors="coerce").max())[:10]
    except Exception:
        pass
    return codes, latest_date


def _count_lag_trade_days(from_date_str: str, to_date_str: str) -> int:
    """计算两个日期之间的交易日滞后数（>= 0）。"""
    d1 = str(from_date_str or "").strip()[:10]
    d2 = str(to_date_str or "").strip()[:10]
    if not d1 or not d2:
        return 999
    if d1 >= d2:
        return 0
    try:
        from trading_calendar import CalendarParser
        cal = CalendarParser()
        tdays = cal.get_trade_days(d1, d2)
        if tdays:
            # 排除起点当日，统计起点之后到终点（含终点）的交易日数
            norm1 = d1.replace("-", "")[:8]
            after_days = [d for d in tdays if d > norm1]
            return max(0, len(after_days))
    except Exception:
        pass
    try:
        bd = pd.bdate_range(start=d1, end=d2)
        return max(0, len(bd) - 1)
    except Exception:
        try:
            dt1 = datetime.strptime(d1, "%Y-%m-%d").date()
            dt2 = datetime.strptime(d2, "%Y-%m-%d").date()
            return max(0, (dt2 - dt1).days)
        except Exception:
            return 999


def _load_private_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.is_file():
        return []
    records: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if not s:
                continue
            records.append(json.loads(s))
    return records


def _extract_orders_from_rebalance(
    rebalance_result: Optional[Dict[str, Any]],
    lakehouse_codes: Set[str],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """从调仓引擎或 API 返回对象中规范化提取推荐指令列表与资金闭环摘要。"""
    if not isinstance(rebalance_result, dict):
        return [], {}

    raw_items: List[Dict[str, Any]] = []
    if isinstance(rebalance_result.get("recommended_orders"), list):
        raw_items = list(rebalance_result["recommended_orders"])
    elif isinstance(rebalance_result.get("items"), list):
        raw_items = list(rebalance_result["items"])
    elif isinstance(rebalance_result.get("orders"), list):
        raw_items = list(rebalance_result["orders"])
    elif isinstance(rebalance_result.get("groups"), dict):
        groups = rebalance_result["groups"]
        for g_key in ("tail_sweep", "c_replace", "core_trades", "buffer_hold"):
            g_obj = groups.get(g_key)
            if isinstance(g_obj, dict) and isinstance(g_obj.get("items"), list):
                raw_items.extend(g_obj["items"])

    normalized: List[Dict[str, Any]] = []
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        raw_code = str(it.get("fund_code") or it.get("code") or "").strip()
        if not raw_code:
            continue
        code = raw_code.zfill(6) if raw_code.isdigit() else raw_code
        fname = str(it.get("fund_name") or it.get("name") or code)
        raw_action = str(it.get("action") or "").strip().upper()
        diff_amt = it.get("diff_amount")
        raw_amt = it.get("amount")
        if raw_amt is not None:
            amt = abs(float(raw_amt or 0.0))
        elif diff_amt is not None:
            amt = abs(float(diff_amt or 0.0))
        else:
            amt = 0.0

        if not raw_action:
            if diff_amt is not None and float(diff_amt or 0.0) > 1e-4:
                raw_action = "BUY"
            elif diff_amt is not None and float(diff_amt or 0.0) < -1e-4:
                raw_action = "SELL"
            else:
                raw_action = "HOLD"

        est_fee_raw = it.get("est_fee")
        est_fee = round(max(0.0, float(est_fee_raw)), 2) if est_fee_raw is not None else 0.0
        lp_days = int(it.get("lock_period_days", 0) or 0)
        safety_warning = str(it.get("safety_warning") or "")
        safety_blocked = bool(it.get("safety_blocked", False))
        reason = str(
            it.get("reason")
            or it.get("action_text")
            or it.get("role_desc")
            or safety_warning
            or raw_action
        )

        normalized.append({
            "fund_code": code,
            "fund_name": fname,
            "action": raw_action,
            "amount": round(amt, 2),
            "est_fee": est_fee,
            "lock_period_days": lp_days,
            "safety_warning": safety_warning,
            "safety_blocked": safety_blocked,
            "reason": reason,
            "in_lakehouse": bool(code in lakehouse_codes),
        })

    funding_summary = dict(rebalance_result.get("funding_summary") or {})
    return normalized, funding_summary


def _resolve_ten_dim_valid_count(
    market_snapshot: Dict[str, Any],
    tier: str,
    lag_trade_days: int,
) -> int:
    for key in ("ten_dim_valid_count", "valid_dimensions"):
        if market_snapshot.get(key) is not None:
            try:
                return max(0, min(10, int(market_snapshot[key])))
            except (TypeError, ValueError):
                pass
    try:
        from advisory_engine import compute_ten_dimension_votes
        snap_for_vote = dict(market_snapshot)
        # 若调用方验证的是历史合成交易日且相对该交易日 lag<=3，不因系统时钟晚于历史日期误判 stale
        if lag_trade_days <= 3 and snap_for_vote:
            snap_for_vote["date"] = datetime.now().strftime("%Y-%m-%d")
        res = compute_ten_dimension_votes(snapshot=snap_for_vote, tier=tier) or {}
        if res.get("valid_dimensions") is not None:
            return max(0, min(10, int(res["valid_dimensions"])))
        dims = res.get("dimensions") or []
        if isinstance(dims, list) and dims:
            return sum(1 for d in dims if isinstance(d, dict) and d.get("data_status") == "ok")
    except Exception:
        pass
    return 0


def _rechain_records(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    chained: List[Dict[str, Any]] = []
    prev_sha = "GENESIS"
    for rec in records:
        clean = {k: v for k, v in rec.items() if k not in ("entry_sha256", "prev_sha256")}
        clean["prev_sha256"] = prev_sha
        clean["entry_sha256"] = fal.compute_entry_sha256(clean)
        prev_sha = clean["entry_sha256"]
        chained.append(clean)
    return chained


def _load_lakehouse_latest_navs(
    codes: Set[str],
    trade_date: str,
    data_dir: Optional[Path] = None,
) -> Dict[str, float]:
    """从统一历史净值湖仓（269 精英 + 用户持仓扩展库）读取截至 `trade_date` 的最新真实净值。"""
    out: Dict[str, float] = {}
    if not codes:
        return out
    try:
        df = uhl.load_unified_nav_matrix(data_dir=data_dir, codes=list(codes))
        if df.empty:
            return out
        idx_str = pd.to_datetime(df.index, errors="coerce").strftime("%Y-%m-%d")
        sub = df[idx_str <= str(trade_date)[:10]]
        if sub.empty:
            sub = df
        col_map = {str(c).strip().zfill(6): c for c in sub.columns}
        for code in codes:
            col = col_map.get(code)
            if col is None:
                continue
            s = pd.to_numeric(sub[col], errors="coerce").dropna()
            if not s.empty and float(s.iloc[-1]) > 0.0:
                out[code] = round(float(s.iloc[-1]), 6)
    except Exception:
        return out
    return out


def _baseline_needs_same_day_calibration(
    baseline: Optional[Dict[str, Any]],
    trade_date: str,
    quotes_map: Dict[str, Any],
    force_update_same_day: bool = False,
) -> bool:
    """判断 T0 躺平基线是否需要新建或同日自愈校准（针对占位 nav=1.0, shares≈mv 基线）。"""
    if baseline is None:
        return True
    b_date = str(baseline.get("frozen_date") or "")[:10]
    if b_date != str(trade_date)[:10]:
        return False
    if force_update_same_day:
        return True
    b_holdings = baseline.get("holdings") or {}
    if not isinstance(b_holdings, dict) or not quotes_map:
        return False
    for raw_c, item in b_holdings.items():
        if not isinstance(item, dict):
            continue
        f_nav = float(item.get("frozen_nav", 0.0) or 0.0)
        f_sh = float(item.get("frozen_shares", 0.0) or 0.0)
        f_mv = float(item.get("frozen_market_value", 0.0) or 0.0)
        if f_sh > 0.0 and f_mv > 0.0 and abs(f_nav - 1.0) < 1e-6 and abs(f_sh - f_mv) < 0.05:
            norm_c = str(raw_c).strip().zfill(6) if str(raw_c).strip().isdigit() else str(raw_c).strip()
            q_nav = _extract_quote_nav(quotes_map.get(norm_c) if norm_c in quotes_map else quotes_map.get(raw_c))
            if q_nav is not None and q_nav > 0.001 and abs(q_nav - 1.0) > 1e-4:
                return True
    return False


def record_ledger_advice_snapshot(
    ledger_id: str,
    pm: Any,
    tier: str = "C3",
    market_snapshot: Optional[Dict[str, Any]] = None,
    rebalance_result: Optional[Dict[str, Any]] = None,
    quotes_map: Optional[Dict[str, Any]] = None,
    data_dir: Optional[Path] = None,
    trade_date: Optional[str] = None,
    force_update_same_day: bool = False,
) -> Dict[str, Any]:
    """
    将单个私有实盘账本当日的持仓净值、调仓建议、资金闭环与数据质量门禁以 SHA256 哈希链
    原子落盘至 `<data_dir>/private_audit/<safe_ledger_id>_advice_log.jsonl`。
    同一 `trade_date` 默认幂等不重复追加；若尚无 `shadow_portfolio_tracker` 躺平基线（或同日占位基线需自愈校准）则自动初始化/刷新。
    """
    lid = str(ledger_id or "default").strip() or "default"
    clean_tier = str(tier or "C3").upper().strip() or "C3"
    t_date = str(trade_date or datetime.now().strftime("%Y-%m-%d"))[:10]
    target_path = get_private_audit_path(lid, data_dir=data_dir)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    existing = _load_private_jsonl(target_path)
    same_day_idx = next((i for i, r in enumerate(existing) if str(r.get("trade_date") or "")[:10] == t_date), None)

    holdings = (pm.get("holdings", {}) if isinstance(pm, dict) else getattr(pm, "holdings", {})) or {}
    available_cash = round(
        max(0.0, float((pm.get("available_cash", 0.0) if isinstance(pm, dict) else getattr(pm, "available_cash", 0.0)) or 0.0)),
        2,
    )
    in_transit_cash = round(
        max(0.0, float((pm.get("in_transit_cash", 0.0) if isinstance(pm, dict) else getattr(pm, "in_transit_cash", 0.0)) or 0.0)),
        2,
    )
    qmap = dict(quotes_map or {})
    holding_norm_codes = {
        (str(c).strip().zfill(6) if str(c).strip().isdigit() else str(c).strip())
        for c in holdings.keys()
        if str(c).strip()
    }
    missing_q_codes = {
        c for c in holding_norm_codes
        if _extract_quote_nav(qmap.get(c)) is None
    }
    if missing_q_codes:
        lh_navs = _load_lakehouse_latest_navs(missing_q_codes, t_date, data_dir=data_dir)
        for lc, lv in lh_navs.items():
            qmap.setdefault(lc, lv)

    # 幂等保护：同交易日已落盘且未开启强制覆盖时直接返回既有快照（若同日躺平基线缺失或为未校准占位符则顺带自愈）
    if same_day_idx is not None and not force_update_same_day:
        shadow_init = False
        existing_bl = spt.get_shadow_baseline(lid, data_dir=data_dir)
        if holdings and _baseline_needs_same_day_calibration(existing_bl, t_date, qmap, force_update_same_day=False):
            spt.freeze_shadow_baseline(
                lid,
                holdings,
                baseline_name=f"{lid} 初始躺平基准({t_date})",
                available_cash=available_cash,
                in_transit_cash=in_transit_cash,
                pm=pm,
                frozen_date=t_date,
                data_dir=data_dir,
                quotes_or_nav_map=qmap,
            )
            shadow_init = True
        ex_rec = existing[same_day_idx]
        return {
            "recorded": False,
            "already_recorded": True,
            "status": "already_recorded",
            "ledger_id": lid,
            "trade_date": t_date,
            "tier": ex_rec.get("tier", clean_tier),
            "quality_gate": ex_rec.get("quality_gate", "DEGRADED"),
            "degraded_reasons": ex_rec.get("degraded_reasons") or [],
            "entry_sha256": ex_rec.get("entry_sha256"),
            "head_sha256": existing[-1].get("entry_sha256"),
            "shadow_baseline_initialized": shadow_init,
            "path": str(target_path),
            "record": ex_rec,
        }

    snap = dict(market_snapshot or {})
    lakehouse_codes, lakehouse_latest_date = _load_lakehouse_metadata(data_dir=data_dir)

    # 1. 构建真实持仓与官方/估值净值快照（严禁虚构 1.0 净值；截图导入占位持仓按真实净值反算等效份额，防市值乘爆）
    holdings_snapshot: Dict[str, Dict[str, Any]] = {}
    holdings_nav_snapshot: Dict[str, float] = {}
    for raw_code, h in holdings.items():
        raw_c = str(raw_code).strip()
        if not raw_c:
            continue
        code = raw_c.zfill(6) if raw_c.isdigit() else raw_c
        sh = float(_extract_holding_field(h, "shares", 0.0) or 0.0)
        fname = str(_extract_holding_field(h, "fund_name", code) or code)
        s_class = str(_extract_holding_field(h, "share_class", "A") or "A")
        h_days = int(_extract_holding_field(h, "holding_days", 0) or 0)
        direct_mv = _extract_pos_float(_extract_holding_field(h, "market_value", None))

        h_nav: Optional[float] = None
        for field in ("current_nav", "latest_nav", "nav", "unit_nav"):
            h_nav = _extract_pos_float(_extract_holding_field(h, field, None))
            if h_nav is not None:
                break

        q_nav = _extract_quote_nav(qmap.get(code) if code in qmap else qmap.get(raw_c))
        is_placeholder = bool(
            sh > 0.0
            and direct_mv is not None
            and direct_mv > 0.0
            and h_nav is not None
            and abs(h_nav - 1.0) < 1e-6
            and abs(sh - direct_mv) < 0.05
        )

        nav = q_nav if q_nav is not None else h_nav
        if nav is None and direct_mv is not None and sh > 0.0:
            nav = direct_mv / sh
        if nav is None:
            nav = _extract_pos_float(_extract_holding_field(h, "cost_price", None))

        cost_price = _extract_pos_float(_extract_holding_field(h, "cost_price", None)) or nav
        if is_placeholder and q_nav is not None and q_nav > 0.001 and direct_mv is not None:
            mv = round(float(direct_mv), 2)
            eff_shares = round(mv / float(q_nav), 6)
        else:
            eff_shares = round(sh, 4)
            mv = round(sh * nav, 2) if (sh > 0.0 and nav is not None) else round(direct_mv or 0.0, 2)

        if nav is not None and nav > 0.0:
            holdings_nav_snapshot[code] = round(float(nav), 6)

        holdings_snapshot[code] = {
            "fund_code": code,
            "fund_name": fname,
            "share_class": s_class,
            "shares": eff_shares,
            "nav": round(float(nav), 6) if nav is not None else None,
            "cost_price": round(float(cost_price), 6) if cost_price is not None else None,
            "market_value": mv,
            "holding_days": h_days,
            "in_lakehouse": bool(code in lakehouse_codes),
        }

    total_mv = round(sum(float(item["market_value"]) for item in holdings_snapshot.values()), 2)
    total_equity = round(total_mv + available_cash + in_transit_cash, 2)

    # 2. 规范化提取建议订单与目标标的 T0 净值
    recommended_orders, funding_summary = _extract_orders_from_rebalance(rebalance_result, lakehouse_codes)
    order_nav_snapshot: Dict[str, float] = {}
    for od in recommended_orders:
        oc = str(od["fund_code"])
        if oc in holdings_nav_snapshot:
            order_nav_snapshot[oc] = holdings_nav_snapshot[oc]
        else:
            q_n = _extract_quote_nav(qmap.get(oc))
            if q_n is not None and q_n > 0.0:
                order_nav_snapshot[oc] = round(float(q_n), 6)

    # 3. 数据新鲜度、湖仓覆盖率、十维有效数与诚实质量门禁
    snap_date = str(
        snap.get("data_freshness_date")
        or snap.get("date")
        or snap.get("as_of_date")
        or snap.get("latest_date")
        or snap.get("trade_date")
        or ""
    ).strip()[:10]
    if snap.get("data_freshness_date"):
        data_freshness_date = snap_date
    else:
        candidates = [d for d in (snap_date, lakehouse_latest_date) if d]
        data_freshness_date = min(candidates) if candidates else ""

    if snap.get("lag_trade_days") is not None:
        try:
            lag_trade_days = max(0, int(snap["lag_trade_days"]))
        except (TypeError, ValueError):
            lag_trade_days = _count_lag_trade_days(data_freshness_date, t_date)
    else:
        lag_trade_days = _count_lag_trade_days(data_freshness_date, t_date)

    cov_snap = uhl.get_unified_nav_coverage(list(holdings_snapshot.keys()), data_dir=data_dir) if holdings_snapshot else None
    if holdings_snapshot and (lakehouse_codes or (cov_snap and cov_snap.get("unified_hit_count", 0) > 0)):
        lakehouse_coverage_pct = round(float(cov_snap["unified_coverage_pct"]), 1) if cov_snap else 0.0
        elite_lakehouse_coverage_pct = round(float(cov_snap["elite_coverage_pct"]), 1) if cov_snap else 0.0
        user_holdings_nav_coverage_count = int(cov_snap["extension_hit_count"]) if cov_snap else 0
    elif snap.get("lakehouse_coverage_pct") is not None:
        lakehouse_coverage_pct = round(float(snap["lakehouse_coverage_pct"]), 1)
        elite_lakehouse_coverage_pct = lakehouse_coverage_pct
        user_holdings_nav_coverage_count = 0
    else:
        lakehouse_coverage_pct = 0.0
        elite_lakehouse_coverage_pct = 0.0
        user_holdings_nav_coverage_count = 0

    ten_dim_valid_count = _resolve_ten_dim_valid_count(snap, clean_tier, lag_trade_days)
    market_regime = str(
        snap.get("market_state_code")
        or snap.get("market_regime")
        or snap.get("regime")
        or snap.get("market_state")
        or "NEUTRAL"
    )

    degraded_reasons: List[str] = []
    if lag_trade_days > 3:
        degraded_reasons.append(
            f"行情/湖仓数据滞后 {lag_trade_days} 个交易日（数据截面 {data_freshness_date or '未知'} vs 记账日 {t_date}）"
        )
    if ten_dim_valid_count < 4:
        degraded_reasons.append(f"十维宏观投票有效维度不足（{ten_dim_valid_count}/10 < 4）")
    if len(holdings_nav_snapshot) == 0:
        degraded_reasons.append("缺少有效持仓净值快照（holdings_nav_snapshot 为空）")

    is_verified = bool(
        lag_trade_days <= 3
        and ten_dim_valid_count >= 4
        and len(holdings_nav_snapshot) > 0
    )
    quality_gate = "VERIFIED" if is_verified else "DEGRADED"

    new_record: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "trade_date": t_date,
        "recorded_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "ledger_id": lid,
        "tier": clean_tier,
        "data_freshness_date": data_freshness_date,
        "lag_trade_days": lag_trade_days,
        "lakehouse_coverage_pct": lakehouse_coverage_pct,
        "elite_lakehouse_coverage_pct": elite_lakehouse_coverage_pct,
        "user_holdings_nav_coverage_count": user_holdings_nav_coverage_count,
        "ten_dim_valid_count": ten_dim_valid_count,
        "market_regime": market_regime,
        "quality_gate": quality_gate,
        "degraded_reasons": degraded_reasons,
        "total_equity": total_equity,
        "available_cash": available_cash,
        "in_transit_cash": in_transit_cash,
        "holdings_snapshot": holdings_snapshot,
        "holdings_nav_snapshot": holdings_nav_snapshot,
        "order_nav_snapshot": order_nav_snapshot,
        "recommended_orders": recommended_orders,
        "funding_summary": funding_summary,
    }

    # 4. 写入防篡改 SHA256 哈希链 JSONL
    if same_day_idx is not None and force_update_same_day:
        updated_list = list(existing)
        updated_list[same_day_idx] = new_record
        updated_list.sort(key=lambda r: str(r.get("trade_date") or ""))
        chained = _rechain_records(updated_list)
        content = "\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in chained) + "\n"
        runtime_paths.atomic_write_text(target_path, content, encoding="utf-8")
        final_rec = next(r for r in chained if str(r.get("trade_date") or "")[:10] == t_date)
        head_sha = chained[-1]["entry_sha256"]
    else:
        prev_sha = str(existing[-1].get("entry_sha256") or "GENESIS") if existing else "GENESIS"
        new_record["prev_sha256"] = prev_sha
        new_record["entry_sha256"] = fal.compute_entry_sha256(new_record)
        with open(target_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(new_record, ensure_ascii=False, separators=(",", ":")) + "\n")
            f.flush()
        final_rec = new_record
        head_sha = new_record["entry_sha256"]

    # 5. 若尚无 shadow_portfolio_tracker 躺平基线（或同日强制更新/占位基线需校准），自动初始化/刷新 T0 基线（同分母）
    shadow_initialized = False
    existing_bl = spt.get_shadow_baseline(lid, data_dir=data_dir)
    if holdings and _baseline_needs_same_day_calibration(
        existing_bl,
        t_date,
        qmap,
        force_update_same_day=bool(force_update_same_day),
    ):
        spt.freeze_shadow_baseline(
            lid,
            holdings,
            baseline_name=f"{lid} 初始躺平基准({t_date})",
            available_cash=available_cash,
            in_transit_cash=in_transit_cash,
            pm=pm,
            frozen_date=t_date,
            data_dir=data_dir,
            quotes_or_nav_map=qmap,
        )
        shadow_initialized = True

    return {
        "recorded": True,
        "already_recorded": False,
        "status": "updated" if (same_day_idx is not None and force_update_same_day) else "recorded",
        "ledger_id": lid,
        "trade_date": t_date,
        "tier": clean_tier,
        "quality_gate": quality_gate,
        "degraded_reasons": degraded_reasons,
        "entry_sha256": final_rec["entry_sha256"],
        "head_sha256": head_sha,
        "shadow_baseline_initialized": shadow_initialized,
        "path": str(target_path),
        "record": final_rec,
    }


def verify_private_audit_chain(ledger_id: str, data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """严格校验私有建议账本的 SHA256 哈希链完整性与交易日期严格单调递增性。"""
    lid = str(ledger_id or "default").strip() or "default"
    target_path = get_private_audit_path(lid, data_dir=data_dir)
    if not target_path.is_file():
        return {
            "valid": True,
            "ledger_id": lid,
            "total_records": 0,
            "hashed_count": 0,
            "head_sha256": None,
            "broken_index": None,
            "reason": "empty",
        }

    records: List[Dict[str, Any]] = []
    try:
        with open(target_path, "r", encoding="utf-8") as f:
            for line_idx, line in enumerate(f, start=1):
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except Exception as exc:
                    return {
                        "valid": False,
                        "ledger_id": lid,
                        "total_records": len(records),
                        "hashed_count": 0,
                        "head_sha256": None,
                        "broken_index": len(records),
                        "reason": f"malformed_json at line {line_idx}: {exc}",
                    }
                if not isinstance(obj, dict):
                    return {
                        "valid": False,
                        "ledger_id": lid,
                        "total_records": len(records),
                        "hashed_count": 0,
                        "head_sha256": None,
                        "broken_index": len(records),
                        "reason": f"non_object_entry at line {line_idx}",
                    }
                records.append(obj)
    except Exception as exc:
        return {
            "valid": False,
            "ledger_id": lid,
            "total_records": 0,
            "hashed_count": 0,
            "head_sha256": None,
            "broken_index": 0,
            "reason": f"read_error: {exc}",
        }

    chain = fal.verify_hash_chain(records)
    if not chain.get("valid"):
        return {
            "valid": False,
            "ledger_id": lid,
            "total_records": len(records),
            "hashed_count": int(chain.get("hashed_count", 0) or 0),
            "head_sha256": chain.get("head_sha256"),
            "broken_index": chain.get("broken_index"),
            "reason": str(chain.get("reason") or "hash_chain_invalid"),
        }

    prev_date = ""
    seen_dates: Set[str] = set()
    for idx, rec in enumerate(records):
        if not rec.get("entry_sha256"):
            return {
                "valid": False,
                "ledger_id": lid,
                "total_records": len(records),
                "hashed_count": int(chain.get("hashed_count", 0) or 0),
                "head_sha256": chain.get("head_sha256"),
                "broken_index": idx,
                "reason": f"missing entry_sha256 at index {idx}",
            }
        td = str(rec.get("trade_date") or "").strip()[:10]
        if not td:
            return {
                "valid": False,
                "ledger_id": lid,
                "total_records": len(records),
                "hashed_count": int(chain.get("hashed_count", 0) or 0),
                "head_sha256": chain.get("head_sha256"),
                "broken_index": idx,
                "reason": f"missing trade_date at index {idx}",
            }
        if td in seen_dates:
            return {
                "valid": False,
                "ledger_id": lid,
                "total_records": len(records),
                "hashed_count": int(chain.get("hashed_count", 0) or 0),
                "head_sha256": chain.get("head_sha256"),
                "broken_index": idx,
                "reason": f"duplicate trade_date {td} at index {idx}",
            }
        if prev_date and td < prev_date:
            return {
                "valid": False,
                "ledger_id": lid,
                "total_records": len(records),
                "hashed_count": int(chain.get("hashed_count", 0) or 0),
                "head_sha256": chain.get("head_sha256"),
                "broken_index": idx,
                "reason": f"non_monotonic trade_date {td} < {prev_date} at index {idx}",
            }
        seen_dates.add(td)
        prev_date = td

    return {
        "valid": True,
        "ledger_id": lid,
        "total_records": len(records),
        "hashed_count": int(chain.get("hashed_count", 0) or 0),
        "head_sha256": chain.get("head_sha256"),
        "broken_index": None,
        "reason": "ok",
    }


def _load_real_nav_series(
    codes: Set[str],
    records: List[Dict[str, Any]],
    current_nav_map: Optional[Dict[str, Any]],
    data_dir: Optional[Path] = None,
) -> Tuple[Dict[str, Dict[str, float]], Set[str], str]:
    """
    组装纯真实历史净值字典 `code -> {YYYY-MM-DD: nav}`（严禁虚构净值）：
      1. 统一本地湖仓（`market_elite_nav_matrix.parquet` + `user_holdings_nav_matrix.parquet`）官方复权净值；
      2. 历史私有快照中的 `holdings_nav_snapshot` 与 `order_nav_snapshot`；
      3. 调用方传入的 `current_nav_map`（绑定至最新评估日期）。
    """
    nav_series: Dict[str, Dict[str, float]] = {}
    lakehouse_codes, lakehouse_latest = _load_lakehouse_metadata(data_dir=data_dir)

    if codes:
        try:
            df = uhl.load_unified_nav_matrix(data_dir=data_dir, codes=list(codes))
            if not df.empty:
                col_map = {str(c).strip().zfill(6): c for c in df.columns}
                date_strs = [str(d)[:10] for d in pd.to_datetime(df.index, errors="coerce")]
                for code in codes:
                    raw_col = col_map.get(code)
                    if raw_col is None:
                        continue
                    series = pd.to_numeric(df[raw_col], errors="coerce")
                    per_code = nav_series.setdefault(code, {})
                    for d_s, val in zip(date_strs, series.tolist()):
                        if d_s and d_s != "NaT" and pd.notna(val) and float(val) > 0.0:
                            per_code[d_s] = round(float(val), 6)
        except Exception:
            pass

    for rec in records:
        td = str(rec.get("trade_date") or "").strip()[:10]
        if not td:
            continue
        for map_key in ("holdings_nav_snapshot", "order_nav_snapshot"):
            nav_d = rec.get(map_key) or {}
            if not isinstance(nav_d, dict):
                continue
            for raw_c, v in nav_d.items():
                val = _extract_pos_float(v)
                if val is None:
                    continue
                c = str(raw_c).strip().zfill(6) if str(raw_c).strip().isdigit() else str(raw_c).strip()
                nav_series.setdefault(c, {}).setdefault(td, round(val, 6))

    if current_nav_map:
        today_s = datetime.now().strftime("%Y-%m-%d")
        latest_rec_d = str(records[-1].get("trade_date") or "")[:10] if records else ""
        default_eval_d = max([d for d in (today_s, latest_rec_d, lakehouse_latest) if d], default=today_s)
        for raw_c, q in current_nav_map.items():
            val = _extract_quote_nav(q)
            if val is None:
                continue
            c = str(raw_c).strip().zfill(6) if str(raw_c).strip().isdigit() else str(raw_c).strip()
            q_date = default_eval_d
            if isinstance(q, dict):
                qd = str(q.get("official_pdate") or q.get("nav_date") or q.get("date") or "").strip()[:10]
                if len(qd) == 10:
                    q_date = qd
            elif hasattr(q, "official_pdate") or hasattr(q, "nav_date"):
                qd = str(getattr(q, "official_pdate", "") or getattr(q, "nav_date", "") or "").strip()[:10]
                if len(qd) == 10:
                    q_date = qd
            nav_series.setdefault(c, {})[q_date] = round(val, 6)

    return nav_series, lakehouse_codes, lakehouse_latest


def _find_horizon_nav(
    code: str,
    t0_date: str,
    k_trade_days: int,
    max_trade_days: int,
    nav_series: Dict[str, Dict[str, float]],
    is_lakehouse: bool,
) -> Optional[Tuple[str, float]]:
    """
    在真实净值序列中定位 `t0_date` 之后第 `k_trade_days` 个交易日的官方净值。
    若尚未到达该窗口或缺失真实净值，返回 None（严禁插值/虚构）。
    """
    series = nav_series.get(code)
    if not series:
        return None
    future_dates = sorted(d for d in series.keys() if d > t0_date)
    if not future_dates:
        return None

    # 精英湖仓内日频序列：若连续覆盖，直接按交易日距离匹配，避免误取远期快照
    for cand_d in future_dates:
        td_dist = _count_lag_trade_days(t0_date, cand_d)
        if td_dist >= k_trade_days:
            if td_dist <= max_trade_days:
                return cand_d, series[cand_d]
            # 湖仓日频若前几个点已超窗，说明该窗口期停牌/缺数，不再跨窗强凑
            return None

    # 兼容合成连续日历序列（如湖仓中仅有连续 k 个真实交易日点，恰好覆盖第 k 个点）
    if is_lakehouse and len(future_dates) >= k_trade_days:
        cand_d = future_dates[k_trade_days - 1]
        td_dist = _count_lag_trade_days(t0_date, cand_d)
        if k_trade_days <= td_dist <= max_trade_days:
            return cand_d, series[cand_d]
    return None


def _compute_curve_mdd_pct(values: List[float]) -> float:
    clean = [float(v) for v in values if v is not None and float(v) > 0.0]
    if len(clean) < 2:
        return 0.0
    arr = np.asarray(clean, dtype=float)
    peak = np.maximum.accumulate(arr)
    dd = np.where(peak > 0.0, (arr / peak) - 1.0, 0.0)
    return round(float(np.min(dd)) * 100.0, 2)


def _finalize_subset_stats(acc: Dict[str, Any]) -> Dict[str, Any]:
    ev = int(acc["evaluated"])
    wins = int(acc["wins"])
    return {
        "order_count": int(acc["total"]),
        "evaluated_count": ev,
        "pending_count": int(acc["pending"]),
        "win_count": wins,
        "win_rate_pct": round(wins / ev * 100.0, 1) if ev > 0 else None,
        "avg_net_return_pct": round(acc["net_ret_sum"] / ev, 2) if ev > 0 else None,
    }


def _get_nav_history_cache_path(data_dir: Optional[Path] = None) -> Path:
    base = Path(data_dir).resolve() if data_dir is not None else runtime_paths.get_data_dir()
    return base / "private_audit" / "nav_history_cache.json"


def _load_nav_history_cache(cache_path: Path) -> Dict[str, Any]:
    if not cache_path.is_file():
        return {"funds": {}}
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("funds"), dict):
            return raw
    except Exception:
        pass
    return {"funds": {}}


def _save_nav_history_cache(cache_path: Path, cache_obj: Dict[str, Any]) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        runtime_paths.atomic_write_json(cache_path, cache_obj)
    except Exception:
        pass


def _backfill_missing_official_nav_series(
    code: str,
    start_date: str,
    end_date: str,
    allow_network: bool = True,
    data_dir: Optional[Path] = None,
    timeout_sec: float = 6.0,
) -> Dict[str, float]:
    """
    对湖仓外断更基金按需回补真实官方历史复权净值序列（带本地磁盘缓存 `data/private_audit/nav_history_cache.json`
    与单次超时保护），调用 `market_lakehouse._fetch_pingzhongdata_adjusted_nav`，严禁虚构插值。
    返回窗口 `[start_date, end_date]` 内的 `{YYYY-MM-DD: adj_nav}` 映射。
    """
    raw_c = str(code or "").strip()
    if not raw_c:
        return {}
    norm_c = raw_c.zfill(6) if raw_c.isdigit() else raw_c
    s_date = str(start_date or "").strip()[:10]
    e_date = str(end_date or datetime.now().strftime("%Y-%m-%d")).strip()[:10]

    cache_path = _get_nav_history_cache_path(data_dir=data_dir)
    cache_obj = _load_nav_history_cache(cache_path)
    funds_cache: Dict[str, Any] = cache_obj.setdefault("funds", {})
    entry = funds_cache.get(norm_c) if isinstance(funds_cache.get(norm_c), dict) else None

    def _slice_window(nav_dict: Dict[str, Any]) -> Dict[str, float]:
        out: Dict[str, float] = {}
        for d_k, v in (nav_dict or {}).items():
            ds = str(d_k)[:10]
            if not ds:
                continue
            if s_date and ds < s_date:
                continue
            if e_date and ds > e_date:
                continue
            fv = _extract_pos_float(v)
            if fv is not None:
                out[ds] = round(fv, 6)
        return out

    cached_navs = entry.get("navs") if isinstance(entry, dict) else None
    if isinstance(cached_navs, dict) and cached_navs:
        latest_cached_d = max(str(d)[:10] for d in cached_navs.keys())
        win_cached = _slice_window(cached_navs)
        # 若缓存已覆盖到评估截止日，或关闭了网络回补，直接命中磁盘缓存
        if (e_date and latest_cached_d >= e_date) or (not allow_network):
            return win_cached
        # 若窗口内已有超过起点的真实历史点且缓存为今日刷新，直接复用避免高频重复请求
        updated_at = str(entry.get("updated_at") or "")[:10]
        if updated_at == datetime.now().strftime("%Y-%m-%d") and any(d > s_date for d in win_cached):
            return win_cached

    if not allow_network:
        return _slice_window(cached_navs or {})

    # 负缓存：若当日刚拉取失败/404，避免同日反复超时阻塞
    if isinstance(entry, dict) and entry.get("failed_date") == datetime.now().strftime("%Y-%m-%d"):
        return _slice_window(cached_navs or {})

    try:
        import market_lakehouse as ml
        req_timeout = int(max(2, min(10, round(float(timeout_sec)))))
        fetched = ml._fetch_pingzhongdata_adjusted_nav(norm_c, timeout=req_timeout)
        df_s = fetched.get("df") if isinstance(fetched, dict) else None
        if df_s is not None and not df_s.empty and "date" in df_s.columns:
            val_col = "adj_nav" if "adj_nav" in df_s.columns else ("unit_nav" if "unit_nav" in df_s.columns else None)
            if val_col is not None:
                merged_navs: Dict[str, float] = {}
                if isinstance(cached_navs, dict):
                    for dk, dv in cached_navs.items():
                        fv = _extract_pos_float(dv)
                        if fv is not None:
                            merged_navs[str(dk)[:10]] = round(fv, 6)
                for row_d, row_v in zip(df_s["date"].tolist(), df_s[val_col].tolist()):
                    ds = str(pd.to_datetime(row_d, errors="coerce"))[:10]
                    fv = _extract_pos_float(row_v)
                    if ds and ds != "NaT" and fv is not None:
                        merged_navs[ds] = round(fv, 6)
                funds_cache[norm_c] = {
                    "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "latest_nav_date": max(merged_navs.keys()) if merged_navs else "",
                    "navs": merged_navs,
                }
                _save_nav_history_cache(cache_path, cache_obj)
                return _slice_window(merged_navs)
    except Exception:
        funds_cache[norm_c] = {
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "failed_date": datetime.now().strftime("%Y-%m-%d"),
            "navs": cached_navs if isinstance(cached_navs, dict) else {},
        }
        _save_nav_history_cache(cache_path, cache_obj)

    return _slice_window(cached_navs or {})


def _merge_backfilled_navs_anchored(
    code: str,
    t0_date: str,
    backfilled_adj: Dict[str, float],
    nav_series: Dict[str, Dict[str, float]],
    base_nav0: Optional[float] = None,
) -> int:
    """
    将官方复权净值序列安全并入 `nav_series[code]`：
    若该标的在 `t0_date` 已有实盘单位净值 `base_nav0`，则按官方复权比值
    `adj[d] / adj[anchor_t0]` 锚定至 `base_nav0` 同一口径，杜绝单位净值与复权净值混算跳变。
    """
    if not backfilled_adj:
        return 0
    per_code = nav_series.setdefault(code, {})
    anchor_nav0 = base_nav0 if (base_nav0 is not None and base_nav0 > 0.0) else _extract_pos_float(per_code.get(t0_date))

    adj_dates = sorted(backfilled_adj.keys())
    adj_t0: Optional[float] = None
    if anchor_nav0 is not None:
        le_dates = [d for d in adj_dates if d <= t0_date]
        if le_dates:
            adj_t0 = _extract_pos_float(backfilled_adj.get(le_dates[-1]))

    added = 0
    for d_s, adj_v in backfilled_adj.items():
        if d_s in per_code:
            continue
        if anchor_nav0 is not None and adj_t0 is not None and adj_t0 > 0.0:
            per_code[d_s] = round(anchor_nav0 * (adj_v / adj_t0), 6)
        else:
            per_code[d_s] = round(adj_v, 6)
        added += 1
    return added


def evaluate_private_four_dimensions(
    ledger_id: str,
    pm: Any,
    current_nav_map: Optional[Dict[str, Any]] = None,
    data_dir: Optional[Path] = None,
    tier: str = "C3",
    allow_network_backfill: bool = True,
    backfill_budget_sec: float = 12.0,
) -> Dict[str, Any]:
    """
    输出私有真实持仓四维实证体检卡：
      - Dim A: 每日建议正确性（T+1 / T+5 / T+20 扣费官方净值归因，严禁混入 DEGRADED 快照）
      - Dim B: 预测边界透明度（数据滞后天数、湖仓覆盖率、十维有效维数、降级占比）
      - Dim C: 抗风险表现（实盘 vs 躺平最大回撤差、锁定期预警次数、7天红线拦截次数）
      - Dim D: 赚钱能力（同分母 shadow_portfolio_tracker 实盘 vs 原持仓躺平对照）
    """
    lid = str(ledger_id or "default").strip() or "default"
    chain = verify_private_audit_chain(lid, data_dir=data_dir)
    target_path = get_private_audit_path(lid, data_dir=data_dir)
    records = _load_private_jsonl(target_path) if chain.get("valid") else []

    total_snapshots = len(records)
    verified_recs = [r for r in records if str(r.get("quality_gate") or "").upper() == "VERIFIED"]
    degraded_recs = [r for r in records if str(r.get("quality_gate") or "").upper() != "VERIFIED"]
    verified_snapshots = len(verified_recs)
    degraded_snapshots = len(degraded_recs)
    latest_rec = records[-1] if records else None
    latest_snapshot_date = str(latest_rec.get("trade_date") or "")[:10] if latest_rec else ""

    live_holdings = (pm.get("holdings", {}) if isinstance(pm, dict) else getattr(pm, "holdings", {})) or {}
    live_avail = round(
        max(0.0, float((pm.get("available_cash", 0.0) if isinstance(pm, dict) else getattr(pm, "available_cash", 0.0)) or 0.0)),
        2,
    )
    live_in_transit = round(
        max(0.0, float((pm.get("in_transit_cash", 0.0) if isinstance(pm, dict) else getattr(pm, "in_transit_cash", 0.0)) or 0.0)),
        2,
    )
    cum_friction = round(
        max(0.0, float((pm.get("cumulative_fees", 0.0) if isinstance(pm, dict) else getattr(pm, "cumulative_fees", 0.0)) or 0.0)),
        2,
    )

    # 收集全量涉及的基金代码并加载真实净值序列
    baseline = spt.get_shadow_baseline(lid, data_dir=data_dir)
    all_codes: Set[str] = set()
    for c in live_holdings.keys():
        cs = str(c).strip()
        if cs:
            all_codes.add(cs.zfill(6) if cs.isdigit() else cs)
    if isinstance(baseline, dict):
        for c in (baseline.get("holdings") or {}).keys():
            cs = str(c).strip()
            if cs:
                all_codes.add(cs.zfill(6) if cs.isdigit() else cs)
    for rec in records:
        for c in (rec.get("holdings_nav_snapshot") or {}).keys():
            all_codes.add(str(c).strip().zfill(6) if str(c).strip().isdigit() else str(c).strip())
        for od in (rec.get("recommended_orders") or []):
            oc = str(od.get("fund_code") or "").strip()
            if oc:
                all_codes.add(oc.zfill(6) if oc.isdigit() else oc)

    nav_series, lakehouse_codes, lakehouse_latest = _load_real_nav_series(
        all_codes,
        records,
        current_nav_map,
        data_dir=data_dir,
    )

    # ── 按需回补非湖仓基金断更窗口内的官方历史复权净值（带磁盘缓存与总超时预算）──
    backfill_requests: Dict[str, Tuple[str, Optional[float]]] = {}
    today_s_ref = datetime.now().strftime("%Y-%m-%d")
    eval_end_date = max(
        [d for d in (today_s_ref, latest_snapshot_date, lakehouse_latest) if d],
        default=today_s_ref,
    )
    for rec in verified_recs:
        t0 = str(rec.get("trade_date") or "").strip()[:10]
        if not t0:
            continue
        rec_navs = dict(rec.get("holdings_nav_snapshot") or {})
        rec_navs.update(rec.get("order_nav_snapshot") or {})
        for od in (rec.get("recommended_orders") or []):
            if not isinstance(od, dict):
                continue
            if str(od.get("action") or "").upper() not in ("BUY", "SELL"):
                continue
            if float(od.get("amount") or 0.0) <= 0.0 or bool(od.get("safety_blocked", False)):
                continue
            raw_c = str(od.get("fund_code") or "").strip()
            code = raw_c.zfill(6) if raw_c.isdigit() else raw_c
            if not code:
                continue
            in_lh = bool(od.get("in_lakehouse")) or bool(code in lakehouse_codes)
            if in_lh:
                continue
            # 检查是否存在已到期但缺失的窗口（如断更 4+ 天导致 T+1/T+5 缺口）
            needs_fill = False
            for _, k_days, max_days in EVAL_HORIZONS:
                if _count_lag_trade_days(t0, eval_end_date) >= k_days:
                    if _find_horizon_nav(code, t0, k_days, max_days, nav_series, False) is None:
                        needs_fill = True
                        break
            if needs_fill:
                prev_req = backfill_requests.get(code)
                nav0_cand = _extract_pos_float(rec_navs.get(code))
                if prev_req is None or t0 < prev_req[0]:
                    backfill_requests[code] = (t0, nav0_cand)

    if backfill_requests:
        bf_deadline = time.monotonic() + max(1.0, float(backfill_budget_sec))
        for bf_code, (bf_start, bf_nav0) in backfill_requests.items():
            rem_sec = bf_deadline - time.monotonic()
            if rem_sec <= 0.5:
                break
            bf_navs = _backfill_missing_official_nav_series(
                code=bf_code,
                start_date=bf_start,
                end_date=eval_end_date,
                allow_network=allow_network_backfill,
                data_dir=data_dir,
                timeout_sec=min(5.0, rem_sec),
            )
            if bf_navs:
                _merge_backfilled_navs_anchored(bf_code, bf_start, bf_navs, nav_series, base_nav0=bf_nav0)

    # ── Dim A: 每日建议正确性（仅统计 VERIFIED 快照，绝不混入 DEGRADED）──
    horizon_acc: Dict[str, Dict[str, Any]] = {
        h_name: {
            "evaluated": 0,
            "pending": 0,
            "wins": 0,
            "net_ret_sum": 0.0,
            "buy_eval": 0,
            "buy_wins": 0,
            "sell_eval": 0,
            "sell_wins": 0,
        }
        for h_name, _, _ in EVAL_HORIZONS
    }
    lh_acc = {"total": 0, "evaluated": 0, "pending": 0, "wins": 0, "net_ret_sum": 0.0}
    non_lh_acc = {"total": 0, "evaluated": 0, "pending": 0, "wins": 0, "net_ret_sum": 0.0}

    verified_actionable_orders = 0
    verified_hold_snapshots = 0

    for rec in verified_recs:
        t0 = str(rec.get("trade_date") or "").strip()[:10]
        rec_navs = dict(rec.get("holdings_nav_snapshot") or {})
        rec_navs.update(rec.get("order_nav_snapshot") or {})
        orders = rec.get("recommended_orders") or []
        actionable = [
            od for od in orders
            if isinstance(od, dict)
            and str(od.get("action") or "").upper() in ("BUY", "SELL")
            and float(od.get("amount") or 0.0) > 0.0
            and not bool(od.get("safety_blocked", False))
        ]
        if not actionable:
            verified_hold_snapshots += 1
            continue

        for od in actionable:
            verified_actionable_orders += 1
            raw_c = str(od.get("fund_code") or "").strip()
            code = raw_c.zfill(6) if raw_c.isdigit() else raw_c
            action = str(od.get("action") or "").upper()
            amt = float(od.get("amount") or 0.0)
            est_fee = float(od.get("est_fee") or 0.0) if od.get("est_fee") is not None else (
                amt * 0.0015 if action == "BUY" else amt * 0.005
            )
            fee_pct = (est_fee / amt * 100.0) if amt > 0.0 else 0.0
            in_lh = bool(od.get("in_lakehouse")) or bool(code in lakehouse_codes)
            sub_acc = lh_acc if in_lh else non_lh_acc
            sub_acc["total"] += 1

            nav0 = _extract_pos_float(rec_navs.get(code))
            if nav0 is None and code in nav_series:
                nav0 = _extract_pos_float(nav_series[code].get(t0))

            # 用于湖仓内/外分层归因的主窗口：优先 T+5，其次 T+1，再次 T+20
            primary_eval_result: Optional[Tuple[bool, float]] = None

            for h_name, k_days, max_days in EVAL_HORIZONS:
                h_st = horizon_acc[h_name]
                if nav0 is None or nav0 <= 0.0:
                    h_st["pending"] += 1
                    continue
                found = _find_horizon_nav(code, t0, k_days, max_days, nav_series, in_lh)
                if found is None:
                    h_st["pending"] += 1
                    continue
                _, nav_k = found
                raw_ret_pct = (nav_k - nav0) / nav0 * 100.0
                if action == "BUY":
                    net_ret_pct = raw_ret_pct - fee_pct
                    is_win = net_ret_pct > 0.0
                    h_st["buy_eval"] += 1
                    if is_win:
                        h_st["buy_wins"] += 1
                else:
                    # 卖出归因：卖出后该基金下跌幅度覆盖赎回费即视为成功避险
                    net_ret_pct = (-raw_ret_pct) - fee_pct
                    is_win = net_ret_pct > 0.0
                    h_st["sell_eval"] += 1
                    if is_win:
                        h_st["sell_wins"] += 1

                h_st["evaluated"] += 1
                h_st["net_ret_sum"] += net_ret_pct
                if is_win:
                    h_st["wins"] += 1

                if h_name == "T+5" or (primary_eval_result is None and h_name == "T+1") or (primary_eval_result is None and h_name == "T+20"):
                    primary_eval_result = (is_win, net_ret_pct)

            if primary_eval_result is not None:
                sub_acc["evaluated"] += 1
                sub_acc["net_ret_sum"] += primary_eval_result[1]
                if primary_eval_result[0]:
                    sub_acc["wins"] += 1
            else:
                sub_acc["pending"] += 1

    horizons_out: Dict[str, Dict[str, Any]] = {}
    total_horizon_evals = 0
    for h_name, _, _ in EVAL_HORIZONS:
        st = horizon_acc[h_name]
        ev = int(st["evaluated"])
        total_horizon_evals += ev
        horizons_out[h_name] = {
            "evaluated_count": ev,
            "pending_count": int(st["pending"]),
            "win_count": int(st["wins"]),
            "win_rate_pct": round(st["wins"] / ev * 100.0, 1) if ev > 0 else None,
            "avg_net_return_pct": round(st["net_ret_sum"] / ev, 2) if ev > 0 else None,
            "buy_evaluated": int(st["buy_eval"]),
            "buy_win_rate_pct": round(st["buy_wins"] / st["buy_eval"] * 100.0, 1) if st["buy_eval"] > 0 else None,
            "sell_evaluated": int(st["sell_eval"]),
            "sell_win_rate_pct": round(st["sell_wins"] / st["sell_eval"] * 100.0, 1) if st["sell_eval"] > 0 else None,
        }

    hold_or_degraded_cnt = degraded_snapshots + verified_hold_snapshots
    hold_or_degraded_ratio_pct = (
        round(hold_or_degraded_cnt / total_snapshots * 100.0, 1) if total_snapshots > 0 else 0.0
    )

    if total_snapshots == 0:
        status_a = "EMPTY"
        summary_a = "尚未记录私有持仓建议快照，点击「记录今日建议快照」启动 SHA256 前瞻回检。"
    elif verified_snapshots == 0:
        status_a = "DEGRADED_ONLY"
        summary_a = (
            f"已归档 {total_snapshots} 期快照，但全部处于质量门禁降级（DEGRADED），"
            "已按诚实准则隔离，绝不混入正常胜率统计。"
        )
    elif total_horizon_evals == 0:
        status_a = "PENDING_MATURITY"
        summary_a = (
            f"已有 {verified_snapshots} 期 VERIFIED 有效快照（{verified_actionable_orders} 笔可执行建议），"
            "待 T+1 / T+5 / T+20 真实官方净值落地后自动打分。"
        )
    else:
        status_a = "EVALUATED"
        parts = []
        for h_name in ("T+1", "T+5", "T+20"):
            hr = horizons_out[h_name]
            if hr["evaluated_count"] > 0:
                parts.append(f"{h_name} 扣费胜率 {hr['win_rate_pct']:.1f}% ({hr['win_count']}/{hr['evaluated_count']})")
        summary_a = "；".join(parts) + f"（已剔除 {degraded_snapshots} 期降级快照）。"

    dim_a_advice_accuracy = {
        "status": status_a,
        "verified_order_count": verified_actionable_orders,
        "degraded_excluded_count": degraded_snapshots,
        "hold_snapshot_count": verified_hold_snapshots,
        "horizons": horizons_out,
        "lakehouse_subset": _finalize_subset_stats(lh_acc),
        "non_lakehouse_subset": _finalize_subset_stats(non_lh_acc),
        "hold_or_degraded_ratio_pct": hold_or_degraded_ratio_pct,
        "summary": summary_a,
    }

    # ── Dim B: 预测边界透明度（区分统一真实历史净值覆盖率 vs 纯269精英湖仓覆盖率 + 扩展库补齐数）──
    eval_holding_codes = [
        str(c).strip().zfill(6) if str(c).strip().isdigit() else str(c).strip()
        for c in live_holdings.keys()
        if str(c).strip()
    ]
    if not eval_holding_codes and latest_rec is not None:
        eval_holding_codes = [
            str(c).strip().zfill(6) if str(c).strip().isdigit() else str(c).strip()
            for c in (latest_rec.get("holdings_snapshot") or {}).keys()
            if str(c).strip()
        ]
    live_cov = uhl.get_unified_nav_coverage(eval_holding_codes, data_dir=data_dir) if eval_holding_codes else None

    if latest_rec is not None:
        latest_lag = int(latest_rec.get("lag_trade_days", 0) or 0)
        latest_ten_dim = int(latest_rec.get("ten_dim_valid_count", 0) or 0)
        latest_gate = str(latest_rec.get("quality_gate") or "DEGRADED")
        latest_degraded_reasons = list(latest_rec.get("degraded_reasons") or [])
        if live_cov is not None and (live_cov.get("unified_hit_count", 0) > 0 or lakehouse_codes):
            latest_cov = float(live_cov["unified_coverage_pct"])
            elite_cov = float(live_cov["elite_coverage_pct"])
            ext_hit_cnt = int(live_cov["extension_hit_count"])
        else:
            latest_cov = float(latest_rec.get("lakehouse_coverage_pct", 0.0) or 0.0)
            elite_cov = float(latest_rec.get("elite_lakehouse_coverage_pct", latest_cov) or 0.0)
            ext_hit_cnt = int(latest_rec.get("user_holdings_nav_coverage_count", 0) or 0)
    else:
        today_s = datetime.now().strftime("%Y-%m-%d")
        latest_lag = _count_lag_trade_days(lakehouse_latest, today_s) if lakehouse_latest else 999
        if live_cov is not None:
            latest_cov = float(live_cov["unified_coverage_pct"])
            elite_cov = float(live_cov["elite_coverage_pct"])
            ext_hit_cnt = int(live_cov["extension_hit_count"])
        else:
            latest_cov = 0.0
            elite_cov = 0.0
            ext_hit_cnt = 0
        latest_ten_dim = 0
        latest_gate = "EMPTY"
        latest_degraded_reasons = []

    degraded_ratio_pct = round(degraded_snapshots / total_snapshots * 100.0, 1) if total_snapshots > 0 else 0.0
    boundary_bits = [
        f"最新数据滞后 {latest_lag} 个交易日",
        (
            f"持仓真实历史净值覆盖率 {latest_cov:.1f}%"
            f"（其中269精英湖仓覆盖 {elite_cov:.1f}%，本地持仓扩展净值库补齐 {ext_hit_cnt} 只）"
        ),
        f"十维有效投票 {latest_ten_dim}/10 维",
    ]
    if latest_gate == "DEGRADED":
        boundary_bits.append("当前处于诚实降级状态（已禁止混入胜率统计）")
    elif latest_cov < 100.0:
        boundary_bits.append("尚未入库基金采用真实净值外推对照并独立分层统计")
    else:
        boundary_bits.append("全部持仓均已由真实历史净值湖仓完整覆盖")

    dim_b_prediction_boundary = {
        "latest_lag_trade_days": latest_lag,
        "lakehouse_coverage_pct": round(latest_cov, 1),
        "elite_lakehouse_coverage_pct": round(elite_cov, 1),
        "user_holdings_nav_coverage_count": int(ext_hit_cnt),
        "ten_dim_valid_count": latest_ten_dim,
        "degraded_ratio_pct": degraded_ratio_pct,
        "latest_quality_gate": latest_gate,
        "latest_degraded_reasons": latest_degraded_reasons,
        "honest_boundary_note": "；".join(boundary_bits) + "。",
    }

    # ── Dim D: 赚钱能力（同分母实盘 vs 原持仓躺平）──
    eval_nav_map: Dict[str, Any] = {}
    for c in all_codes:
        if current_nav_map and (c in current_nav_map):
            eval_nav_map[c] = current_nav_map[c]
        elif c in nav_series and nav_series[c]:
            latest_d_c = max(nav_series[c].keys())
            eval_nav_map[c] = nav_series[c][latest_d_c]

    shadow_comp = spt.compare_live_vs_shadow(
        lid,
        live_holdings,
        eval_nav_map,
        live_available_cash=live_avail,
        live_in_transit_cash=live_in_transit,
        cumulative_fees=cum_friction,
        pm=pm,
        data_dir=data_dir,
    )

    if shadow_comp.get("has_baseline"):
        b_date = str(shadow_comp.get("baseline_date") or shadow_comp.get("frozen_date") or "")
        b_eq = float(shadow_comp.get("baseline_total_equity", 0.0))
        l_eq = float(shadow_comp.get("live_total_equity", 0.0))
        s_eq = float(shadow_comp.get("shadow_total_equity", 0.0))
        l_ret = float(shadow_comp.get("live_return_pct", 0.0))
        s_ret = float(shadow_comp.get("shadow_return_pct", 0.0))
        ex_ret = float(shadow_comp.get("excess_return_pct", 0.0))
        ex_yuan = float(shadow_comp.get("excess_yuan", 0.0))
        same_denom_ok = bool(shadow_comp.get("same_denominator_verified", True))
        if abs(ex_yuan) < 0.01 and total_snapshots <= 1:
            verdict_d = "T0 同分母对照起点已锁定，待后续交易日实证拉锯"
        elif ex_yuan > 0.0:
            verdict_d = f"听建议实盘跑赢原持仓躺平 ¥{ex_yuan:+,.2f}（{ex_ret:+.2f}%）"
        elif ex_yuan < 0.0:
            verdict_d = f"实盘暂落后原持仓躺平 ¥{ex_yuan:+,.2f}（{ex_ret:+.2f}%）"
        else:
            verdict_d = "实盘与原持仓躺平收益率持平（¥0.00）"
    else:
        live_mv_now = 0.0
        for raw_c, h in live_holdings.items():
            sh = float(_extract_holding_field(h, "shares", 0.0) or 0.0)
            c_norm = str(raw_c).strip().zfill(6) if str(raw_c).strip().isdigit() else str(raw_c).strip()
            h_nav_raw = _extract_pos_float(_extract_holding_field(h, "current_nav", None)) or 0.0
            c_nav = _extract_quote_nav(eval_nav_map.get(c_norm)) or h_nav_raw
            direct_mv = _extract_pos_float(_extract_holding_field(h, "market_value", None)) or 0.0
            is_ph = bool(sh > 0.0 and direct_mv > 0.0 and abs(h_nav_raw - 1.0) < 1e-6 and abs(sh - direct_mv) < 0.05)
            if is_ph:
                live_mv_now += direct_mv
            else:
                live_mv_now += (sh * c_nav) if (sh > 0.0 and c_nav > 0.0) else direct_mv
        b_date = ""
        b_eq = round(live_mv_now + live_avail + live_in_transit, 2)
        l_eq = b_eq
        s_eq = b_eq
        l_ret = 0.0
        s_ret = 0.0
        ex_ret = 0.0
        ex_yuan = 0.0
        same_denom_ok = False
        verdict_d = "尚未建立 T0 躺平对照基线，记录首日快照后将自动冻结同分母起点"

    dim_d_money_making = {
        "baseline_date": b_date,
        "baseline_total_equity": round(b_eq, 2),
        "live_total_equity": round(l_eq, 2),
        "shadow_hold_total_equity": round(s_eq, 2),
        "live_ret_pct": round(l_ret, 2),
        "shadow_hold_ret_pct": round(s_ret, 2),
        "net_excess_ret_pct": round(ex_ret, 2),
        "net_excess_yuan": round(ex_yuan, 2),
        "net_external_cashflow": round(float(shadow_comp.get("net_external_cashflow", 0.0) or 0.0), 2),
        "cashflow_adjusted": bool(shadow_comp.get("cashflow_adjusted", True)),
        "cumulative_friction_yuan": round(cum_friction, 2),
        "same_denominator_verified": same_denom_ok,
        "verdict": verdict_d,
    }

    # ── Dim C: 抗风险表现（最大回撤差 + 锁定期/7天保护次数）──
    live_curve: List[float] = []
    shadow_curve: List[float] = []
    lock_warnings_cnt = 0
    penalty_7d_cnt = 0

    base_holdings = (baseline.get("holdings") or {}) if isinstance(baseline, dict) else {}
    base_cash = (
        float(baseline.get("initial_available_cash", 0.0) or 0.0)
        + float(baseline.get("initial_in_transit_cash", 0.0) or 0.0)
    ) if isinstance(baseline, dict) else 0.0

    for rec in records:
        td = str(rec.get("trade_date") or "").strip()[:10]
        rec_eq = _extract_pos_float(rec.get("total_equity"))
        if rec_eq is not None:
            live_curve.append(rec_eq)

        if base_holdings:
            sh_mv = 0.0
            rec_navs = rec.get("holdings_nav_snapshot") or {}
            for code, item in base_holdings.items():
                c_norm = str(code).strip().zfill(6) if str(code).strip().isdigit() else str(code).strip()
                f_sh = float(item.get("frozen_shares", 0.0) or 0.0)
                c_nav = _extract_pos_float(rec_navs.get(c_norm))
                if c_nav is None and c_norm in nav_series:
                    c_nav = _extract_pos_float(nav_series[c_norm].get(td))
                if c_nav is None:
                    c_nav = _extract_pos_float(item.get("frozen_nav")) or 1.0
                sh_mv += f_sh * c_nav
            shadow_curve.append(round(sh_mv + base_cash, 2))
        elif rec_eq is not None:
            shadow_curve.append(rec_eq)

        for od in (rec.get("recommended_orders") or []):
            if not isinstance(od, dict):
                continue
            warn = str(od.get("safety_warning") or "")
            lp_d = int(od.get("lock_period_days", 0) or 0)
            if lp_d > 0 or ("锁定期" in warn) or ("封闭" in warn):
                lock_warnings_cnt += 1
            if ("7天" in warn) and (
                bool(od.get("safety_blocked", False))
                or ("拦截" in warn)
                or ("未满7天" in warn)
                or ("惩罚" in warn)
                or ("保护" in warn)
            ):
                penalty_7d_cnt += 1

    if l_eq > 0.0:
        if not live_curve or abs(live_curve[-1] - l_eq) > 1e-2:
            live_curve.append(l_eq)
    if s_eq > 0.0:
        if not shadow_curve or abs(shadow_curve[-1] - s_eq) > 1e-2:
            shadow_curve.append(s_eq)

    live_mdd_pct = _compute_curve_mdd_pct(live_curve)
    shadow_mdd_pct = _compute_curve_mdd_pct(shadow_curve)
    drawdown_saved_pct = round(live_mdd_pct - shadow_mdd_pct, 2)

    if len(live_curve) < 2:
        summary_c = (
            f"样本尚处起点（回撤均 0.00%），累计触发锁定期预警 {lock_warnings_cnt} 次、7 天免罚拦截 {penalty_7d_cnt} 次。"
        )
    elif drawdown_saved_pct >= 0.0:
        summary_c = (
            f"实盘最大回撤 {live_mdd_pct:.2f}% 优于原持仓躺平 {shadow_mdd_pct:.2f}%（少亏 {drawdown_saved_pct:+.2f}pct），"
            f"累计锁定期预警 {lock_warnings_cnt} 次、7 天免罚拦截 {penalty_7d_cnt} 次。"
        )
    else:
        summary_c = (
            f"实盘最大回撤 {live_mdd_pct:.2f}% 暂深于原持仓躺平 {shadow_mdd_pct:.2f}%（差值 {drawdown_saved_pct:+.2f}pct），"
            f"累计锁定期预警 {lock_warnings_cnt} 次、7 天免罚拦截 {penalty_7d_cnt} 次。"
        )

    dim_c_risk_defense = {
        "live_max_drawdown_pct": live_mdd_pct,
        "shadow_hold_max_drawdown_pct": shadow_mdd_pct,
        "drawdown_saved_pct": drawdown_saved_pct,
        "lock_period_warnings_count": lock_warnings_cnt,
        "penalty_7d_blocks_count": penalty_7d_cnt,
        "summary": summary_c,
    }

    # ── 成熟度评级与轻量脱敏快照列表 ──
    if total_snapshots == 0:
        maturity_stage = "UNINITIALIZED"
    elif verified_snapshots == 0:
        maturity_stage = "DEGRADED_OBSERVATION"
    elif verified_snapshots < 5:
        maturity_stage = "EARLY_STAGE"
    elif verified_snapshots < 20:
        maturity_stage = "SHORT_TERM_T5"
    else:
        maturity_stage = "MATURE_T20"

    recent_snapshots: List[Dict[str, Any]] = []
    for rec in reversed(records[-20:]):
        orders = rec.get("recommended_orders") or []
        act_cnt = sum(
            1 for od in orders
            if isinstance(od, dict)
            and str(od.get("action") or "").upper() in ("BUY", "SELL")
            and float(od.get("amount") or 0.0) > 0.0
            and not bool(od.get("safety_blocked", False))
        )
        r_gate = str(rec.get("quality_gate") or "DEGRADED")
        r_lag = int(rec.get("lag_trade_days", 0) or 0)
        r_reg = str(rec.get("market_regime") or "NEUTRAL")
        r_gate_cn = "已验真" if r_gate.upper() == "VERIFIED" else "诚实降级"
        r_summary = f"{r_gate_cn}｜{r_reg}｜可执行建议 {act_cnt}/{len(orders)} 笔｜滞后 {r_lag} 交易日"
        recent_snapshots.append({
            "trade_date": str(rec.get("trade_date") or "")[:10],
            "recorded_at": str(rec.get("recorded_at") or ""),
            "tier": str(rec.get("tier") or tier),
            "quality_gate": r_gate,
            "lag_trade_days": r_lag,
            "lakehouse_coverage_pct": float(rec.get("lakehouse_coverage_pct", 0.0) or 0.0),
            "ten_dim_valid_count": int(rec.get("ten_dim_valid_count", 0) or 0),
            "market_regime": r_reg,
            "total_equity": round(float(rec.get("total_equity", 0.0) or 0.0), 2),
            "orders_count": len(orders),
            "actionable_orders_count": act_cnt,
            "degraded_reasons": list(rec.get("degraded_reasons") or []),
            "entry_sha256": str(rec.get("entry_sha256") or ""),
            "summary": r_summary,
        })

    return {
        "ledger_id": lid,
        "tier": str(tier or "C3").upper().strip(),
        "quality_gate": latest_gate,
        "chain_verified": bool(chain.get("valid")),
        "chain_reason": str(chain.get("reason") or "ok"),
        "head_sha256": chain.get("head_sha256"),
        "same_denominator_verified": same_denom_ok,
        "total_snapshots": total_snapshots,
        "verified_snapshots": verified_snapshots,
        "degraded_snapshots": degraded_snapshots,
        "latest_snapshot_date": latest_snapshot_date,
        "maturity_stage": maturity_stage,
        "dim_a_advice_accuracy": dim_a_advice_accuracy,
        "dim_b_prediction_boundary": dim_b_prediction_boundary,
        "dim_c_risk_defense": dim_c_risk_defense,
        "dim_d_money_making": dim_d_money_making,
        "recent_snapshots": recent_snapshots,
    }
