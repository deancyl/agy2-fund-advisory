# -*- coding: utf-8 -*-
"""
多账本合并只读领域服务与家庭全局上下文聚合（consolidated_service.py）。

职责：
1. 抽离原 api_server.py 的多账本合并逻辑为 build_consolidated_portfolio_summary，
   补齐跨户 A+C 双持年化白交费估算、全局资产比例与跨户摩擦/集中度指标；
2. 提供轻量只读 build_household_context，供分账户诊断引用家庭总盘子占比与防守安全垫，
   绝不触发写盘、绝不触发网络爬虫、绝不进入 _OVERVIEW_CACHE_LOCK，异常时安全降级 available=False。
"""
from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import runtime_paths


_SERVICE_FEE_MAP_CACHE: Optional[Dict[str, float]] = None
_SERVICE_FEE_MAP_LOCK = threading.Lock()


def normalize_base_fund_name_for_share(name: str) -> str:
    s = re.sub(r"\s+", "", str(name or ""))
    s = re.sub(
        r"(?:人民币[A-Z](?:类|份额)?|[（(]?[A-Z]类?[）)]?[（(]?人民币[）)]?|[（(][A-Z]类?[）)]|[A-Z](?:类|份额)?)$",
        "",
        s,
        flags=re.IGNORECASE,
    )
    return s.strip()


def infer_share_class_from_name(name: str, explicit: Optional[str] = None) -> str:
    fname = re.sub(r"\s+", "", str(name or ""))
    m_c = re.search(
        r"(?:人民币C(?:类|份额)?|[（(]?C类?[）)]?[（(]?人民币[）)]?|[（(]C类?[）)]|C(?:类|份额)?)$",
        fname,
        re.IGNORECASE,
    )
    if m_c:
        return "C"
    m_a = re.search(
        r"(?:人民币A(?:类|份额)?|[（(]?A类?[）)]?[（(]?人民币[）)]?|[（(]A类?[）)]|A(?:类|份额)?)$",
        fname,
        re.IGNORECASE,
    )
    if m_a:
        return "A"
    s = str(explicit or "").upper().strip()
    return s if s in ("A", "C") else "A"


def _load_service_fee_rate_map() -> Dict[str, float]:
    """只读加载 fund_trading_rules.parquet 中的 C 类销售服务费率（年化 %，例如 0.40 表示 0.40%/年）。"""
    global _SERVICE_FEE_MAP_CACHE
    with _SERVICE_FEE_MAP_LOCK:
        if _SERVICE_FEE_MAP_CACHE is not None:
            return _SERVICE_FEE_MAP_CACHE
        fee_map: Dict[str, float] = {}
        candidates = [
            runtime_paths.get_data_dir() / "mart" / "fund_trading_rules.parquet",
            Path(__file__).resolve().parent.parent / "data" / "mart" / "fund_trading_rules.parquet",
        ]
        for p in candidates:
            if not p.exists():
                continue
            try:
                import pandas as pd
                df = pd.read_parquet(p)
                code_col = next((c for c in ("fund_code", "code") if c in df.columns), None)
                fee_col = next(
                    (
                        c
                        for c in (
                            "sales_service_fee_pct",
                            "service_fee_rate_pct",
                            "sales_service_fee",
                            "service_fee_rate",
                        )
                        if c in df.columns
                    ),
                    None,
                )
                if code_col and fee_col:
                    for raw_c, raw_f in zip(df[code_col], df[fee_col]):
                        try:
                            c_str = str(raw_c).strip().zfill(6)
                            f_val = float(raw_f)
                            if f_val > 0.0:
                                # 若表中以小数存储（如 0.004 表示 0.4%），统一转为百分数 0.40
                                fee_map[c_str] = round(f_val * 100.0 if f_val < 0.05 else f_val, 4)
                        except Exception:
                            continue
                if fee_map:
                    break
            except Exception:
                continue
        _SERVICE_FEE_MAP_CACHE = fee_map
        return fee_map


def _is_live_ledger_meta(meta: Dict[str, Any]) -> bool:
    lid = str(meta.get("id", "") or "").strip()
    if not lid or lid == "combat_29_funds":
        return False
    if bool(meta.get("is_ephemeral_test", False)):
        return False
    ltype = str(meta.get("type", "live") or "live").lower()
    if ltype in ("sandbox", "demo", "test"):
        return False
    return True


def _classify_asset_class_safe(code: str, fund_name: str) -> str:
    try:
        from lookthrough_analyzer import LookthroughAnalyzerMixin
        return str(LookthroughAnalyzerMixin.classify_fund_asset_class(code, fund_name) or "其他")
    except Exception:
        return "其他"


def _is_overseas_holding(fund_name: str, asset_class: str) -> bool:
    if asset_class in ("美股海外对冲", "港股价值均衡"):
        return True
    fn_u = str(fund_name or "").upper()
    return any(
        k in fn_u
        for k in ("QDII", "纳斯达克", "纳指", "标普", "海外", "美国", "全球", "日经", "德国", "亚太", "新兴市场", "恒生", "港股")
    )


def _accumulate_bucket_mv(
    mv: float,
    fund_name: str,
    asset_class: str,
) -> Tuple[float, float, float, float]:
    """返回 (equity_mv, bond_mv, gold_mv, overseas_mv) 增量。"""
    if mv <= 0.0:
        return 0.0, 0.0, 0.0, 0.0
    overseas_mv = mv if _is_overseas_holding(fund_name, asset_class) else 0.0
    if asset_class in ("纯债固收", "货币现金", "短债") or (
        any(k in fund_name for k in ("纯债", "短债", "利率债", "国债", "信用债", "同业存单", "货币"))
        and "可转债" not in fund_name
        and "固收+" not in fund_name
    ):
        return 0.0, mv, 0.0, overseas_mv
    if asset_class == "黄金对冲" or any(k in fund_name for k in ("黄金", "贵金属")):
        return 0.0, 0.0, mv, overseas_mv
    if asset_class == "固收+/稳健FOF":
        return mv * 0.25, mv * 0.75, 0.0, overseas_mv
    return mv, 0.0, 0.0, overseas_mv


def _extract_holding_fields(raw_code: Any, h: Any) -> Dict[str, Any]:
    code = str(raw_code).strip().zfill(6)
    if isinstance(h, dict):
        fname = str(h.get("fund_name") or code)
        mv = float(h.get("market_value") or 0.0)
        sh = float(h.get("shares") or 0.0)
        cp = float(h.get("cost_price") or h.get("cost_nav") or 0.0)
        cb = float(h.get("cost_basis") if h.get("cost_basis") is not None else (sh * cp))
        pnl = float(h.get("floating_pnl") if h.get("floating_pnl") is not None else (mv - cb))
        s_cls = str(h.get("share_class") or "").upper().strip()
    else:
        fname = str(getattr(h, "fund_name", code) or code)
        mv = float(getattr(h, "market_value", 0.0) or 0.0)
        sh = float(getattr(h, "shares", 0.0) or 0.0)
        cp = float(getattr(h, "cost_price", 0.0) or getattr(h, "cost_nav", 0.0) or 0.0)
        cb_raw = getattr(h, "cost_basis", None)
        cb = float(cb_raw if cb_raw is not None else (sh * cp))
        pnl_raw = getattr(h, "floating_pnl", None)
        pnl = float(pnl_raw if pnl_raw is not None else (mv - cb))
        s_cls = str(getattr(h, "share_class", "") or "").upper().strip()

    return {
        "code": code,
        "fund_name": fname,
        "market_value": mv,
        "shares": sh,
        "cost_basis": cb,
        "floating_pnl": pnl,
        "share_class": infer_share_class_from_name(fname, s_cls),
    }


def build_consolidated_portfolio_summary(
    mlm: Any,
    ledger_ids: Optional[List[str]] = None,
    quotes_map: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    跨账本合并总览纯只读领域服务（严禁落盘修改任何账本，严禁触发网络爬虫）。
    """
    all_metas = mlm.list_ledgers() if hasattr(mlm, "list_ledgers") else []

    target_metas: List[Dict[str, Any]] = []
    if ledger_ids is not None:
        meta_by_id = {str(m.get("id", "")): m for m in all_metas}
        for rid in ledger_ids:
            rid_s = str(rid).strip()
            if rid_s in meta_by_id:
                target_metas.append(meta_by_id[rid_s])
    else:
        for m in all_metas:
            if not _is_live_ledger_meta(m):
                continue
            lid = str(m.get("id", ""))
            try:
                pm = mlm.get_pm(lid)
                if len(getattr(pm, "holdings", {}) or {}) > 0:
                    target_metas.append(m)
            except Exception:
                continue

    fund_agg: Dict[str, Dict[str, Any]] = {}
    ledger_breakdown: List[Dict[str, Any]] = []
    total_available_cash = 0.0
    total_in_transit_cash = 0.0
    total_fund_mv = 0.0
    total_cost_basis = 0.0
    total_floating_pnl = 0.0

    global_eq_mv = 0.0
    global_bond_mv = 0.0
    global_gold_mv = 0.0
    global_overseas_mv = 0.0

    for m in target_metas:
        lid = str(m.get("id", ""))
        lname = str(m.get("name", lid))
        ltype = str(m.get("type", "live") or "live")
        try:
            pm = mlm.get_pm(lid)
        except Exception:
            continue

        holdings_dict = getattr(pm, "holdings", {}) or {}
        avail_cash = round(float(getattr(pm, "available_cash", 0.0) or 0.0), 2)
        in_transit = round(float(getattr(pm, "in_transit_cash", 0.0) or 0.0), 2)
        l_mv = 0.0
        l_cost = 0.0
        l_pnl = 0.0

        for raw_code, h in holdings_dict.items():
            hf = _extract_holding_fields(raw_code, h)
            code = hf["code"]
            fname = hf["fund_name"]
            mv = hf["market_value"]
            sh = hf["shares"]
            cb = hf["cost_basis"]
            pnl = hf["floating_pnl"]
            s_cls = hf["share_class"]

            # 若外部传入实时行情覆盖且有份额，可按只读内存计算估值（不改原 pm 对象）
            if quotes_map and code in quotes_map and sh > 0:
                q = quotes_map[code]
                q_nav = float(q.get("nav") or q.get("gsz") or 0.0) if isinstance(q, dict) else 0.0
                if q_nav > 0:
                    mv = sh * q_nav
                    pnl = mv - cb

            l_mv += mv
            l_cost += cb
            l_pnl += pnl

            entry = fund_agg.get(code)
            if entry is None:
                asset_cls = _classify_asset_class_safe(code, fname)
                entry = {
                    "fund_code": code,
                    "fund_name": fname,
                    "share_class": s_cls,
                    "asset_class": asset_cls,
                    "market_value": 0.0,
                    "cost_basis": 0.0,
                    "floating_pnl": 0.0,
                    "shares": 0.0,
                    "accounts": [],
                }
                fund_agg[code] = entry
            entry["market_value"] += mv
            entry["cost_basis"] += cb
            entry["floating_pnl"] += pnl
            entry["shares"] += sh
            entry["accounts"].append({
                "ledger_id": lid,
                "ledger_name": lname,
                "market_value": round(mv, 2),
                "shares": round(sh, 4),
                "floating_pnl": round(pnl, 2),
            })

            de, db, dg, do = _accumulate_bucket_mv(mv, fname, entry["asset_class"])
            global_eq_mv += de
            global_bond_mv += db
            global_gold_mv += dg
            global_overseas_mv += do

        l_mv = round(l_mv, 2)
        l_cost = round(l_cost, 2)
        l_pnl = round(l_pnl, 2)
        l_eq = round(l_mv + avail_cash + in_transit, 2)
        total_available_cash += avail_cash
        total_in_transit_cash += in_transit
        total_fund_mv += l_mv
        total_cost_basis += l_cost
        total_floating_pnl += l_pnl
        ledger_breakdown.append({
            "ledger_id": lid,
            "ledger_name": lname,
            "ledger_type": ltype,
            "holding_count": len(holdings_dict),
            "fund_market_value": l_mv,
            "available_cash": avail_cash,
            "in_transit_cash": in_transit,
            "floating_pnl": l_pnl,
            "total_equity": l_eq,
            "weight_pct": 0.0,
        })

    total_fund_mv = round(total_fund_mv, 2)
    total_cost_basis = round(total_cost_basis, 2)
    total_floating_pnl = round(total_floating_pnl, 2)
    total_available_cash = round(total_available_cash, 2)
    total_in_transit_cash = round(total_in_transit_cash, 2)
    total_cash = round(total_available_cash + total_in_transit_cash, 2)
    total_equity = round(total_fund_mv + total_cash, 2)
    total_floating_pnl_pct = round((total_floating_pnl / total_cost_basis) * 100.0, 2) if total_cost_basis > 0 else 0.0

    for lb in ledger_breakdown:
        lb["weight_pct"] = round((lb["total_equity"] / total_equity) * 100.0, 2) if total_equity > 0 else 0.0
    ledger_breakdown.sort(key=lambda x: x["total_equity"], reverse=True)

    consolidated_funds: List[Dict[str, Any]] = []
    asset_class_map: Dict[str, Dict[str, Any]] = {}
    base_name_groups: Dict[str, List[Dict[str, Any]]] = {}

    for entry in fund_agg.values():
        mv = round(entry["market_value"], 2)
        cb = round(entry["cost_basis"], 2)
        pnl = round(entry["floating_pnl"], 2)
        pnl_pct = round((pnl / cb) * 100.0, 2) if cb > 0 else 0.0
        w_pct = round((mv / total_equity) * 100.0, 2) if total_equity > 0 else 0.0
        acc_count = len({a["ledger_id"] for a in entry["accounts"]})
        item = {
            "fund_code": entry["fund_code"],
            "fund_name": entry["fund_name"],
            "share_class": entry["share_class"],
            "asset_class": entry["asset_class"],
            "market_value": mv,
            "cost_basis": cb,
            "floating_pnl": pnl,
            "floating_pnl_pct": pnl_pct,
            "shares": round(entry["shares"], 4),
            "weight_pct": w_pct,
            "account_count": acc_count,
            "accounts": entry["accounts"],
        }
        consolidated_funds.append(item)

        ac = entry["asset_class"]
        if ac not in asset_class_map:
            asset_class_map[ac] = {"asset_class": ac, "market_value": 0.0, "fund_count": 0}
        asset_class_map[ac]["market_value"] += mv
        asset_class_map[ac]["fund_count"] += 1

        base_n = normalize_base_fund_name_for_share(entry["fund_name"])
        if base_n:
            base_name_groups.setdefault(base_n, []).append(item)

    consolidated_funds.sort(key=lambda x: x["market_value"], reverse=True)
    duplicate_funds = [f for f in consolidated_funds if f["account_count"] >= 2]

    asset_class_breakdown = [
        {
            "asset_class": v["asset_class"],
            "market_value": round(v["market_value"], 2),
            "weight_pct": round((v["market_value"] / total_equity) * 100.0, 2) if total_equity > 0 else 0.0,
            "fund_count": v["fund_count"],
        }
        for v in asset_class_map.values()
    ]
    if total_cash > 0:
        asset_class_breakdown.append({
            "asset_class": "现金与在途",
            "market_value": total_cash,
            "weight_pct": round((total_cash / total_equity) * 100.0, 2) if total_equity > 0 else 0.0,
            "fund_count": 0,
        })
    asset_class_breakdown.sort(key=lambda x: x["market_value"], reverse=True)

    # 跨户 A+C 双持年化白交费估算（优先读 fund_trading_rules.parquet，缺失按 0.40%/年并显式标 is_estimated=True）
    service_fee_map = _load_service_fee_rate_map()
    ac_dual_pairs: List[Dict[str, Any]] = []
    total_ac_fee_waste = 0.0
    any_ac_fee_estimated = False

    for base_n, grp in base_name_groups.items():
        classes = {g["share_class"] for g in grp}
        if "A" in classes and "C" in classes:
            a_items = [g for g in grp if g["share_class"] == "A"]
            c_items = [g for g in grp if g["share_class"] == "C"]
            a_mv = round(sum(g["market_value"] for g in a_items), 2)
            c_mv = round(sum(g["market_value"] for g in c_items), 2)
            comb_mv = round(sum(g["market_value"] for g in grp), 2)

            pair_waste = 0.0
            pair_estimated = False
            weighted_rate_num = 0.0
            for ci in c_items:
                c_code = str(ci["fund_code"]).zfill(6)
                if c_code in service_fee_map:
                    rate_pct = float(service_fee_map[c_code])
                else:
                    rate_pct = 0.40
                    pair_estimated = True
                pair_waste += ci["market_value"] * (rate_pct / 100.0)
                weighted_rate_num += ci["market_value"] * rate_pct
            avg_rate_pct = round(weighted_rate_num / c_mv, 3) if c_mv > 0 else 0.40
            pair_waste = round(pair_waste, 2)
            total_ac_fee_waste += pair_waste
            any_ac_fee_estimated = any_ac_fee_estimated or pair_estimated

            ac_dual_pairs.append({
                "base_name": base_n,
                "a_codes": [g["fund_code"] for g in a_items],
                "c_codes": [g["fund_code"] for g in c_items],
                "a_market_value": a_mv,
                "c_market_value": c_mv,
                "combined_market_value": comb_mv,
                "c_service_fee_rate_pct": avg_rate_pct,
                "annual_fee_waste_yuan": pair_waste,
                "is_estimated": pair_estimated,
            })
    ac_dual_pairs.sort(key=lambda x: x["combined_market_value"], reverse=True)
    total_ac_fee_waste = round(total_ac_fee_waste, 2)

    eq_pct = round((global_eq_mv / total_equity) * 100.0, 2) if total_equity > 0 else 0.0
    bond_pct = round((global_bond_mv / total_equity) * 100.0, 2) if total_equity > 0 else 0.0
    gold_pct = round((global_gold_mv / total_equity) * 100.0, 2) if total_equity > 0 else 0.0
    overseas_pct = round((global_overseas_mv / total_equity) * 100.0, 2) if total_equity > 0 else 0.0
    cash_pct = round((total_cash / total_equity) * 100.0, 2) if total_equity > 0 else 0.0
    defense_pad_pct = round(min(100.0, bond_pct + gold_pct + cash_pct), 2)

    max_fund = consolidated_funds[0] if consolidated_funds else None
    dup_mv = sum(f["market_value"] for f in duplicate_funds)
    dup_weight_pct = round((dup_mv / total_equity) * 100.0, 2) if total_equity > 0 else 0.0

    cross_account_metrics = {
        "equity_pct": eq_pct,
        "bond_pct": bond_pct,
        "gold_pct": gold_pct,
        "overseas_pct": overseas_pct,
        "cash_pct": cash_pct,
        "defense_pad_pct": defense_pad_pct,
        "max_single_fund_code": max_fund["fund_code"] if max_fund else "",
        "max_single_fund_weight_pct": max_fund["weight_pct"] if max_fund else 0.0,
        "duplicate_fund_count": len(duplicate_funds),
        "duplicate_weight_pct": dup_weight_pct,
        "ac_dual_pair_count": len(ac_dual_pairs),
        "ac_dual_annual_fee_waste_yuan": total_ac_fee_waste,
        "ac_dual_fee_estimated": any_ac_fee_estimated,
    }

    return {
        "readonly": True,
        "ledger_count": len(ledger_breakdown),
        "unique_fund_count": len(consolidated_funds),
        "total_fund_mv": total_fund_mv,
        "total_cost_basis": total_cost_basis,
        "total_floating_pnl": total_floating_pnl,
        "total_floating_pnl_pct": total_floating_pnl_pct,
        "total_available_cash": total_available_cash,
        "total_in_transit_cash": total_in_transit_cash,
        "total_equity": total_equity,
        "asset_class_breakdown": asset_class_breakdown,
        "duplicate_funds": duplicate_funds,
        "ac_dual_pairs": ac_dual_pairs,
        "ac_dual_annual_fee_waste_yuan": total_ac_fee_waste,
        "ac_dual_fee_estimated": any_ac_fee_estimated,
        "cross_account_metrics": cross_account_metrics,
        "ledger_breakdown": ledger_breakdown,
        "holdings": consolidated_funds,
    }


def build_household_context(
    mlm: Any,
    active_ledger_id: str,
    active_ledger_equity: Optional[float] = None,
) -> Dict[str, Any]:
    """
    轻量只读计算当前活跃分账户在家庭实盘总资产中的占比与全局防守安全垫。
    设计红线：
    - 严禁触发写盘、严禁触发网络请求、严禁进入 _OVERVIEW_CACHE_LOCK；
    - 过滤 sandbox/demo/test/is_ephemeral_test/combat_29_funds；
    - 优先直接读取 mlm._pm_cache 避免触发未缓存账本的磁盘迁移写盘；
    - 异常时安全降级 available=False。
    """
    fallback = {
        "available": False,
        "account_share_of_total_pct": 0.0,
        "household_defense_pad_pct": 0.0,
        "household_equity_pct": 0.0,
        "household_total_equity": 0.0,
        "live_ledger_count": 0,
        "cross_layer_note": "",
    }
    if mlm is None:
        return fallback

    try:
        all_metas = mlm.list_ledgers() if hasattr(mlm, "list_ledgers") else []
        live_metas = [m for m in all_metas if _is_live_ledger_meta(m)]
        if not live_metas:
            return fallback

        pm_cache = getattr(mlm, "_pm_cache", None)
        if not isinstance(pm_cache, dict):
            pm_cache = {}

        total_equity = 0.0
        total_eq_mv = 0.0
        total_bond_mv = 0.0
        total_gold_mv = 0.0
        total_cash = 0.0
        active_eq = float(active_ledger_equity) if active_ledger_equity is not None else 0.0
        counted_ledgers = 0
        seen_active = False

        for m in live_metas:
            lid = str(m.get("id", "")).strip()
            pm = pm_cache.get(lid)
            if pm is None:
                # 仅在调用方提供了只读兼容对象（如测试桩）且无 _pm_cache 时才安全回退 get_pm
                if not pm_cache and hasattr(mlm, "get_pm"):
                    try:
                        pm = mlm.get_pm(lid)
                    except Exception:
                        pm = None
                if pm is None:
                    continue

            holdings_dict = getattr(pm, "holdings", {}) or {}
            avail_cash = float(getattr(pm, "available_cash", 0.0) or 0.0)
            in_transit = float(getattr(pm, "in_transit_cash", 0.0) or 0.0)
            l_mv = 0.0
            for raw_code, h in holdings_dict.items():
                hf = _extract_holding_fields(raw_code, h)
                mv = hf["market_value"]
                if mv <= 0.0:
                    continue
                l_mv += mv
                ac = _classify_asset_class_safe(hf["code"], hf["fund_name"])
                de, db, dg, _ = _accumulate_bucket_mv(mv, hf["fund_name"], ac)
                total_eq_mv += de
                total_bond_mv += db
                total_gold_mv += dg

            l_cash = avail_cash + in_transit
            l_eq = l_mv + l_cash
            if l_eq <= 0.0 and not holdings_dict:
                continue
            counted_ledgers += 1
            total_cash += l_cash
            total_equity += l_eq
            if lid == str(active_ledger_id or "").strip():
                seen_active = True
                if active_ledger_equity is None:
                    active_eq = l_eq

        # 若活跃户本身不在 live_metas（例如当前查看的是测试/独立户但给了 active_ledger_equity）
        if not seen_active and active_eq > 0.0 and total_equity <= 0.0:
            return fallback

        if total_equity <= 1e-6:
            return fallback

        share_pct = round(min(100.0, max(0.0, (active_eq / total_equity) * 100.0)), 1)
        defense_pct = round(min(100.0, ((total_bond_mv + total_gold_mv + total_cash) / total_equity) * 100.0), 1)
        hh_eq_pct = round(min(100.0, (total_eq_mv / total_equity) * 100.0), 1)

        if counted_ledgers <= 1:
            note = f"当前仅监测到 1 个实盘账户，本户即家庭全局主盘（全局防守安全垫 {defense_pct:.1f}%、权益占比 {hh_eq_pct:.1f}%）。"
        elif share_pct <= 25.0:
            note = (
                f"本户在家庭实盘总资产中占比 {share_pct:.1f}%（属于卫星/辅助仓位），"
                f"家庭全局防守安全垫（纯债+黄金+现金）达 {defense_pct:.1f}%、全局权益 {hh_eq_pct:.1f}%，局部波动不会动摇家庭基本盘。"
            )
        else:
            note = (
                f"本户占家庭实盘总资产 {share_pct:.1f}%（属于核心主力账户），"
                f"家庭全局防守安全垫 {defense_pct:.1f}%、全局权益 {hh_eq_pct:.1f}%，本户仓位纪律直接决定家庭整体回撤上限。"
            )

        return {
            "available": True,
            "account_share_of_total_pct": share_pct,
            "household_defense_pad_pct": defense_pct,
            "household_equity_pct": hh_eq_pct,
            "household_total_equity": round(total_equity, 2),
            "live_ledger_count": counted_ledgers,
            "cross_layer_note": note,
        }
    except Exception:
        return fallback
