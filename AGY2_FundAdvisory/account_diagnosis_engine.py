# -*- coding: utf-8 -*-
"""
统一确定性账户诊断与双语域劝诫引擎（account_diagnosis_engine.py）。

核心原则：
1. 100% 脱离 LLM、零网络爬虫、毫秒级确定性；
2. 共享 AGY2_FundAdvisory/advisory_rules_v1.json（与 Rust 离线核心同源）；
3. 支持 sub_account（单分账户）与 consolidated（多账本合并总账户）双层视角；
4. 缺失宏观利率/净值/实证数据时诚实标 degraded / is_fallback，绝不静默编造常量。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

import runtime_paths
from portfolio_optimizer import calculate_portfolio_risk_contributions


_RULES_CACHE: Optional[Dict[str, Any]] = None


def load_advisory_rules() -> Dict[str, Any]:
    global _RULES_CACHE
    if _RULES_CACHE is not None:
        return _RULES_CACHE
    p = Path(__file__).resolve().parent / "advisory_rules_v1.json"
    if p.exists():
        _RULES_CACHE = json.loads(p.read_text(encoding="utf-8"))
        return _RULES_CACHE
    _RULES_CACHE = {}
    return _RULES_CACHE


def _load_macro_snapshot_readonly() -> Tuple[Dict[str, Any], bool]:
    """只读读取本地宏观快照；缺失时返回 ({}, True)，绝不伪造 1.54 / 4.50。"""
    candidates = [
        runtime_paths.get_data_dir() / "macro" / "macro_credit_fx_snapshot.json",
        Path(__file__).resolve().parent.parent / "data" / "macro" / "macro_credit_fx_snapshot.json",
    ]
    for p in candidates:
        if p.exists():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return raw, False
            except Exception:
                continue
    return {}, True


def _safe_float(val: Any, default: Optional[float] = None) -> Optional[float]:
    if val is None:
        return default
    try:
        f = float(val)
        return f if math.isfinite(f) else default
    except Exception:
        return default


def _classify_asset_class_safe(code: str, fund_name: str, explicit_ac: str = "") -> str:
    if explicit_ac and explicit_ac != "其他":
        return explicit_ac
    try:
        from lookthrough_analyzer import LookthroughAnalyzerMixin
        return str(LookthroughAnalyzerMixin.classify_fund_asset_class(code, fund_name) or "主动权益/均衡混合")
    except Exception:
        return "主动权益/均衡混合"


def _is_overseas(fund_name: str, asset_class: str) -> bool:
    if asset_class in ("美股海外对冲", "港股价值均衡"):
        return True
    fn_u = str(fund_name or "").upper()
    return any(
        k in fn_u
        for k in ("QDII", "纳斯达克", "纳指", "标普", "海外", "美国", "全球", "日经", "德国", "亚太", "新兴市场", "恒生", "港股")
    )


def _normalize_holdings_list(holdings: Any) -> List[Dict[str, Any]]:
    """兼容 dict[code -> Holding/dict] 与 consolidated list[dict]。"""
    out: List[Dict[str, Any]] = []
    if not holdings:
        return out
    items: List[Tuple[str, Any]] = []
    if isinstance(holdings, dict):
        for k, v in holdings.items():
            items.append((str(k).strip().zfill(6), v))
    elif isinstance(holdings, list):
        for v in holdings:
            if isinstance(v, dict):
                c = str(v.get("fund_code") or v.get("code") or "").strip().zfill(6)
                items.append((c, v))
            else:
                c = str(getattr(v, "fund_code", "") or getattr(v, "code", "")).strip().zfill(6)
                items.append((c, v))

    for code, h in items:
        if isinstance(h, dict):
            fname = str(h.get("fund_name") or code)
            mv = float(h.get("market_value") or 0.0)
            sh = float(h.get("shares") or 0.0)
            cp = float(h.get("cost_price") or h.get("cost_nav") or 0.0)
            cb = float(h.get("cost_basis") if h.get("cost_basis") is not None else (sh * cp))
            pnl = float(h.get("floating_pnl") if h.get("floating_pnl") is not None else (mv - cb))
            pnl_pct = _safe_float(h.get("floating_pnl_pct"))
            if pnl_pct is None:
                pnl_pct = round((pnl / cb) * 100.0, 2) if cb > 1e-6 else 0.0
            ac = _classify_asset_class_safe(code, fname, str(h.get("asset_class") or ""))
            under_7d = bool(h.get("is_under_7d") or h.get("under_7d") or False)
            holding_days = _safe_float(h.get("holding_days"))
            if holding_days is not None and holding_days < 7.0:
                under_7d = True
        else:
            fname = str(getattr(h, "fund_name", code) or code)
            mv = float(getattr(h, "market_value", 0.0) or 0.0)
            sh = float(getattr(h, "shares", 0.0) or 0.0)
            cp = float(getattr(h, "cost_price", 0.0) or getattr(h, "cost_nav", 0.0) or 0.0)
            cb_raw = getattr(h, "cost_basis", None)
            cb = float(cb_raw if cb_raw is not None else (sh * cp))
            pnl_raw = getattr(h, "floating_pnl", None)
            pnl = float(pnl_raw if pnl_raw is not None else (mv - cb))
            pnl_pct_raw = getattr(h, "floating_pnl_pct", None)
            pnl_pct = float(pnl_pct_raw) if pnl_pct_raw is not None else (round((pnl / cb) * 100.0, 2) if cb > 1e-6 else 0.0)
            ac = _classify_asset_class_safe(code, fname, str(getattr(h, "asset_class", "") or ""))
            under_7d = False
            holding_days = _safe_float(getattr(h, "holding_days", None))
            if holding_days is not None and holding_days < 7.0:
                under_7d = True

        if mv <= 0.01:
            continue
        out.append({
            "fund_code": code,
            "fund_name": fname,
            "market_value": mv,
            "cost_basis": cb,
            "floating_pnl": pnl,
            "floating_pnl_pct": round(float(pnl_pct), 2),
            "asset_class": ac,
            "is_overseas": _is_overseas(fname, ac),
            "under_7d": under_7d,
        })
    return out


def _cluster_objective_profile(
    *,
    scope: str,
    ledger_name: str,
    equity_pct: float,
    bond_pct: float,
    gold_pct: float,
    overseas_pct: float,
    cash_pct: float,
    portfolio_vol_annual: float,
    max_risk_pcr: float,
    top1_weight_pct: float,
    rules: Dict[str, Any],
) -> Dict[str, Any]:
    defense_pct = bond_pct + cash_pct + gold_pct
    if scope == "consolidated":
        if defense_pct >= 65.0 and equity_pct <= 25.0:
            role = "防守底仓"
        elif equity_pct >= 65.0:
            role = "成长卫星"
        else:
            role = "均衡核心"
    else:
        if defense_pct >= 65.0 and equity_pct <= 25.0:
            role = "防守底仓"
        elif overseas_pct >= 50.0:
            role = "跨境对冲"
        elif equity_pct >= 70.0 and (max_risk_pcr >= 40.0 or portfolio_vol_annual >= 20.0 or top1_weight_pct >= 35.0):
            role = "主题博弈"
        elif equity_pct >= 65.0:
            role = "成长卫星"
        else:
            role = "均衡核心"

    declared_hint = ""
    mismatch = False
    mismatch_explanation = ""
    name_s = str(ledger_name or "").strip()
    name_u = name_s.upper()

    hint_rules = (rules.get("profile_clustering") or {}).get("declared_hint_rules") or []
    for hr in hint_rules:
        kws = hr.get("keywords") or []
        if any((kw.upper() in name_u) or (kw in name_s) for kw in kws):
            declared_hint = str(hr.get("declared_hint") or "")
            max_eq = _safe_float(hr.get("max_allowed_equity_pct"))
            max_vol = _safe_float(hr.get("max_allowed_vol_pct"))
            min_overseas = _safe_float(hr.get("min_expected_overseas_pct"))
            min_eq = _safe_float(hr.get("min_expected_equity_pct"))

            if max_eq is not None and (equity_pct > max_eq or (max_vol is not None and portfolio_vol_annual > max_vol)):
                mismatch = True
            elif min_overseas is not None and overseas_pct < min_overseas:
                mismatch = True
            elif min_eq is not None and equity_pct < min_eq:
                mismatch = True

            if mismatch:
                tpl = str(hr.get("mismatch_template") or "")
                mismatch_explanation = tpl.format(
                    equity_pct=f"{equity_pct:.1f}",
                    portfolio_vol=f"{portfolio_vol_annual:.1f}",
                    overseas_pct=f"{overseas_pct:.1f}",
                )
            break

    return {
        "objective_role": role,
        "declared_hint": declared_hint,
        "name_reality_mismatch": mismatch,
        "mismatch_explanation": mismatch_explanation,
        "equity_pct": round(equity_pct, 1),
        "bond_pct": round(bond_pct, 1),
        "gold_pct": round(gold_pct, 1),
        "overseas_pct": round(overseas_pct, 1),
        "cash_pct": round(cash_pct, 1),
    }


def _render_care_variant(
    variant: Dict[str, Any],
    ctx: Dict[str, str],
) -> Dict[str, str]:
    def _fmt(s: str) -> str:
        res = str(s or "")
        for k, v in ctx.items():
            res = res.replace("{" + k + "}", v)
        return res

    empathy = _fmt(variant.get("empathy", ""))
    data_anchor = _fmt(variant.get("data_anchor", ""))
    micro_discipline = _fmt(variant.get("micro_discipline", ""))
    life_grounding = _fmt(variant.get("life_grounding", ""))
    full_text = "\n".join(p for p in (empathy, data_anchor, micro_discipline, life_grounding) if p)
    return {
        "tag": str(variant.get("tag") or "投顾建议"),
        "empathy": empathy,
        "data_anchor": data_anchor,
        "micro_discipline": micro_discipline,
        "life_grounding": life_grounding,
        "full_text": full_text,
    }


def _pick_deterministic_variant(
    variants: List[Dict[str, Any]],
    *,
    as_of_date: str,
    ledger_key: str,
    state_code: str,
    tone: str,
) -> Dict[str, Any]:
    if not variants:
        return {
            "tag": "纪律持仓",
            "empathy": "当前账户状态平稳。",
            "data_anchor": "",
            "micro_discipline": "保持既定资产配置纪律即可。",
            "life_grounding": "祝投资顺利、生活从容。",
        }
    seed = f"{as_of_date}|{ledger_key}|{state_code}|{tone}".encode("utf-8")
    idx = int(hashlib.sha256(seed).hexdigest(), 16) % len(variants)
    return variants[idx]


def build_account_diagnosis(
    *,
    scope: Literal["sub_account", "consolidated"] = "sub_account",
    ledger_id: str = "",
    ledger_name: str = "",
    holdings: Any = None,
    available_cash: float = 0.0,
    in_transit_cash: float = 0.0,
    returns_df: Any = None,
    pcr_result: Optional[Dict[str, Any]] = None,
    macro_snapshot: Optional[Dict[str, Any]] = None,
    household_context: Optional[Dict[str, Any]] = None,
    consolidated_summary: Optional[Dict[str, Any]] = None,
    holding_age_advisory: Optional[Dict[str, Any]] = None,
    funding_summary: Optional[Dict[str, Any]] = None,
    ten_dim_vote: Optional[Dict[str, Any]] = None,
    risk_alerts: Optional[List[Dict[str, Any]]] = None,
    data_freshness: Optional[Dict[str, Any]] = None,
    as_of_date: Optional[str] = None,
) -> Dict[str, Any]:
    """
    统一确定性账户诊断入口（分账户 / 总账户双层同构）。
    """
    rules = load_advisory_rules()
    today_s = str(as_of_date or datetime.date.today().isoformat())

    # 若 consolidated 视角未直接传 holdings/cash，则从 consolidated_summary 提取
    if scope == "consolidated" and isinstance(consolidated_summary, dict):
        if holdings is None:
            holdings = consolidated_summary.get("holdings") or []
        if available_cash == 0.0:
            available_cash = float(consolidated_summary.get("total_available_cash") or 0.0)
        if in_transit_cash == 0.0:
            in_transit_cash = float(consolidated_summary.get("total_in_transit_cash") or 0.0)
        if not ledger_name:
            ledger_name = f"多账本合并总览({int(consolidated_summary.get('ledger_count') or 0)}户)"

    norm_holdings = _normalize_holdings_list(holdings)
    total_fund_mv = sum(h["market_value"] for h in norm_holdings)
    total_cost = sum(h["cost_basis"] for h in norm_holdings)
    total_pnl = sum(h["floating_pnl"] for h in norm_holdings)
    total_cash = max(0.0, float(available_cash or 0.0)) + max(0.0, float(in_transit_cash or 0.0))
    total_equity = total_fund_mv + total_cash
    floating_pnl_pct = round((total_pnl / total_cost) * 100.0, 2) if total_cost > 1e-6 else 0.0

    # 资产结构拆解
    eq_mv = 0.0
    bond_mv = 0.0
    gold_mv = 0.0
    overseas_mv = 0.0
    weights_map: Dict[str, float] = {}
    asset_classes_map: Dict[str, str] = {}
    for h in norm_holdings:
        mv = h["market_value"]
        ac = h["asset_class"]
        fn = h["fund_name"]
        code = h["fund_code"]
        weights_map[code] = weights_map.get(code, 0.0) + mv
        asset_classes_map[code] = ac
        if ac in ("纯债固收", "货币现金", "短债"):
            bond_mv += mv
        elif ac == "黄金对冲":
            gold_mv += mv
        elif ac == "固收+/稳健FOF":
            bond_mv += mv * 0.75
            eq_mv += mv * 0.25
        else:
            eq_mv += mv
        if h["is_overseas"]:
            overseas_mv += mv

    denom = total_equity if total_equity > 1e-6 else (total_fund_mv if total_fund_mv > 1e-6 else 1.0)
    equity_pct = round((eq_mv / denom) * 100.0, 1)
    bond_pct = round((bond_mv / denom) * 100.0, 1)
    gold_pct = round((gold_mv / denom) * 100.0, 1)
    overseas_pct = round((overseas_mv / denom) * 100.0, 1)
    cash_pct = round((total_cash / denom) * 100.0, 1) if total_equity > 1e-6 else 0.0
    top1_weight_pct = round((max(weights_map.values()) / denom) * 100.0, 1) if weights_map else 0.0

    # 量化风险平价与混合协方差 PCR
    if isinstance(pcr_result, dict) and "pcr" in pcr_result:
        pcr_res = pcr_result
    else:
        pcr_res = calculate_portfolio_risk_contributions(
            weights_map,
            returns_df=returns_df,
            asset_classes=asset_classes_map,
        )

    risk_metrics = {
        "portfolio_vol_annual": round(float(pcr_res.get("portfolio_vol_annual") or 0.0), 2),
        "max_risk_asset": str(pcr_res.get("max_risk_asset") or ""),
        "max_risk_pcr": round(float(pcr_res.get("max_risk_pcr") or 0.0), 2),
        "diversification_ratio": round(float(pcr_res.get("diversification_ratio") or 1.0), 2),
        "effective_n": round(float(pcr_res.get("effective_n") or 0.0), 2),
        "vol_drag_annual_pct": round(float(pcr_res.get("vol_drag_annual_pct") or 0.0), 2),
        "cov_coverage_pct": round(float(pcr_res.get("cov_coverage_pct") or 0.0), 2),
        "is_fallback": bool(pcr_res.get("is_fallback", True)),
    }

    # 客观持仓聚类 & 名实背离
    profile = _cluster_objective_profile(
        scope=scope,
        ledger_name=ledger_name,
        equity_pct=equity_pct,
        bond_pct=bond_pct,
        gold_pct=gold_pct,
        overseas_pct=overseas_pct,
        cash_pct=cash_pct,
        portfolio_vol_annual=risk_metrics["portfolio_vol_annual"],
        max_risk_pcr=risk_metrics["max_risk_pcr"],
        top1_weight_pct=top1_weight_pct,
        rules=rules,
    )

    # 家庭全局上下文
    if scope == "consolidated":
        hh_defense = round(min(100.0, bond_pct + gold_pct + cash_pct), 1)
        hh_ctx = {
            "available": True,
            "account_share_of_total_pct": 100.0,
            "household_defense_pad_pct": hh_defense,
            "household_equity_pct": round(equity_pct, 1),
            "cross_layer_note": (
                f"当前为家庭实盘合并总览视角，全局防守安全垫（纯债+黄金+现金）占 {hh_defense:.1f}%、全局权益占 {equity_pct:.1f}%。"
            ),
        }
    elif isinstance(household_context, dict) and household_context.get("available"):
        hh_ctx = {
            "available": True,
            "account_share_of_total_pct": round(float(household_context.get("account_share_of_total_pct") or 0.0), 1),
            "household_defense_pad_pct": round(float(household_context.get("household_defense_pad_pct") or 0.0), 1),
            "household_equity_pct": round(float(household_context.get("household_equity_pct") or 0.0), 1),
            "cross_layer_note": str(household_context.get("cross_layer_note") or ""),
        }
    else:
        local_defense = round(min(100.0, bond_pct + gold_pct + cash_pct), 1)
        hh_ctx = {
            "available": False,
            "account_share_of_total_pct": 0.0,
            "household_defense_pad_pct": local_defense,
            "household_equity_pct": round(equity_pct, 1),
            "cross_layer_note": "未获取到跨账本全局聚合上下文，当前仅基于本账户独立数据评估。",
        }

    # 宏观数据（绝不编造 1.54 / 4.50）
    if macro_snapshot is not None:
        macro_raw = macro_snapshot if isinstance(macro_snapshot, dict) else {}
        macro_file_missing = not bool(macro_raw)
    else:
        macro_raw, macro_file_missing = _load_macro_snapshot_readonly()
    m_metrics = macro_raw.get("metrics") if isinstance(macro_raw.get("metrics"), dict) else macro_raw
    cn10y = _safe_float(m_metrics.get("cn_yield_10y"))
    us10y = _safe_float(m_metrics.get("us_yield_10y"))
    pmi = _safe_float(m_metrics.get("pmi"))
    erp_pct = _safe_float(m_metrics.get("erp_pct"))
    hs300_pe = _safe_float(m_metrics.get("hs300_pe_ttm"))
    macro_degraded = macro_file_missing or (cn10y is None and us10y is None and erp_pct is None)

    offline_degraded_items: List[str] = []
    if macro_degraded:
        offline_degraded_items.append("macro_rates_snapshot")
    if risk_metrics["is_fallback"]:
        offline_degraded_items.append("hybrid_covariance_prior_fill")

    # 微观摩擦指标
    under_7d_count = int((holding_age_advisory or {}).get("under_7d_count") or 0)
    if under_7d_count == 0:
        under_7d_count = sum(1 for h in norm_holdings if h.get("under_7d"))
    funding_gap = float((funding_summary or {}).get("funding_gap") or 0.0)

    duplicate_count = 0
    ac_dual_count = 0
    ac_fee_waste_yuan = 0.0
    ac_fee_estimated = False
    if isinstance(consolidated_summary, dict):
        duplicate_count = len(consolidated_summary.get("duplicate_funds") or [])
        ac_dual_pairs = consolidated_summary.get("ac_dual_pairs") or []
        ac_dual_count = len(ac_dual_pairs)
        ac_fee_waste_yuan = round(float(consolidated_summary.get("ac_dual_annual_fee_waste_yuan") or 0.0), 2)
        ac_fee_estimated = bool(consolidated_summary.get("ac_dual_fee_estimated", False))

    # ── 6 维量化证据图谱 ────────────────────────────────────────────
    # Pillar 1: 宏观与估值周期
    if macro_degraded:
        p1_signal = "degraded"
        p1_summary = "本地宏观利率/估值快照暂缺，系统未编造默认利率，本次研判以组合自身风险预算与资产结构为主。"
    else:
        bits = []
        if cn10y is not None:
            bits.append(f"10Y中债 {cn10y:.2f}%")
        if us10y is not None:
            bits.append(f"10Y美债 {us10y:.2f}%")
        if cn10y is not None and us10y is not None:
            bits.append(f"中美利差 {(cn10y - us10y) * 100.0:+.0f}bp")
        if pmi is not None:
            bits.append(f"PMI {pmi:.1f}")
        if erp_pct is not None and (hs300_pe is None or hs300_pe <= 25.0):
            bits.append(f"沪深300 ERP {erp_pct:.2f}%")
        p1_signal = "bullish" if (erp_pct is not None and erp_pct >= 5.0 and (hs300_pe is None or hs300_pe <= 25.0)) else (
            "cautious" if (cn10y is not None and cn10y < 2.0 and equity_pct >= 75.0) else "neutral"
        )
        p1_summary = f"{'，'.join(bits)}；宏观环境提示坚持股债动态平衡与风控边界。"
    pillar_macro = {
        "key": "macro_valuation",
        "title": "宏观与估值周期",
        "signal": p1_signal,
        "summary": p1_summary,
        "metrics": {
            "cn_yield_10y": cn10y,
            "us_yield_10y": us10y,
            "pmi": pmi,
            "erp_pct": erp_pct,
            "macro_data_fallback": macro_degraded,
        },
    }

    # Pillar 2: 组合风险平价 (MPT)
    p2_cautious = risk_metrics["max_risk_pcr"] > 35.0 or risk_metrics["diversification_ratio"] < 1.15
    p2_signal = "cautious" if p2_cautious else ("bullish" if risk_metrics["diversification_ratio"] >= 1.35 else "neutral")
    p2_summary = (
        f"估算年化波动 {risk_metrics['portfolio_vol_annual']:.1f}%，最大风险源 {risk_metrics['max_risk_asset'] or '无'} "
        f"贡献 {risk_metrics['max_risk_pcr']:.1f}% PCR，分散化比率 DR={risk_metrics['diversification_ratio']:.2f}，"
        f"有效持仓 {risk_metrics['effective_n']:.1f} 只。"
    )
    pillar_mpt = {
        "key": "mpt_risk_parity",
        "title": "组合风险平价 (MPT)",
        "signal": p2_signal,
        "summary": p2_summary,
        "metrics": dict(risk_metrics),
    }

    # Pillar 3: 技术面与筹码拥挤
    vote_label = ""
    vote_score = None
    if isinstance(ten_dim_vote, dict):
        vote_label = str(ten_dim_vote.get("stance") or ten_dim_vote.get("signal") or ten_dim_vote.get("summary") or "")
        vote_score = _safe_float(ten_dim_vote.get("score") or ten_dim_vote.get("composite_score"))
    p3_cautious = top1_weight_pct >= 35.0 or (equity_pct >= 80.0 and risk_metrics["portfolio_vol_annual"] >= 20.0)
    p3_signal = "cautious" if p3_cautious else "neutral"
    p3_extra = f"十维市场投票：{vote_label}；" if vote_label else ""
    p3_summary = (
        f"{p3_extra}单基最大权重 {top1_weight_pct:.1f}%，权益暴露 {equity_pct:.1f}%、"
        f"跨境暴露 {overseas_pct:.1f}%，波动率拖累约 {risk_metrics['vol_drag_annual_pct']:.2f}%/年。"
    )
    pillar_tech = {
        "key": "tech_crowding",
        "title": "技术面与筹码拥挤",
        "signal": p3_signal,
        "summary": p3_summary,
        "metrics": {
            "top1_weight_pct": top1_weight_pct,
            "equity_pct": equity_pct,
            "overseas_pct": overseas_pct,
            "vol_drag_annual_pct": risk_metrics["vol_drag_annual_pct"],
            "vote_score": vote_score,
        },
    }

    # Pillar 4: 穿透排雷与微观摩擦
    p4_issues: List[str] = []
    if under_7d_count > 0:
        p4_issues.append(f"{under_7d_count} 只持仓未满7天（防1.5%短期惩罚费）")
    if ac_dual_count > 0:
        est_tag = "（估算）" if ac_fee_estimated else ""
        p4_issues.append(f"跨户 A+C 双持 {ac_dual_count} 组，年化白交销售服务费约 ¥{ac_fee_waste_yuan:.2f}{est_tag}")
    if duplicate_count > 0:
        p4_issues.append(f"跨户重复持有 {duplicate_count} 只同代码基金")
    if funding_gap > 1.0:
        p4_issues.append(f"调仓存在 ¥{funding_gap:,.2f} 资金缺口")
    if risk_alerts:
        p4_issues.append(f"风险哨兵触发 {len(risk_alerts)} 条告警")
    p4_signal = "cautious" if p4_issues else "bullish"
    p4_summary = "；".join(p4_issues) + "。" if p4_issues else "未检出 7 天惩罚费风险、跨户 A+C 费率损耗或资金闭环异常。"
    pillar_friction = {
        "key": "fundamental_friction",
        "title": "穿透排雷与微观摩擦",
        "signal": p4_signal,
        "summary": p4_summary,
        "metrics": {
            "under_7d_count": under_7d_count,
            "duplicate_count": duplicate_count,
            "ac_dual_count": ac_dual_count,
            "ac_fee_waste_yuan": ac_fee_waste_yuan,
            "ac_fee_estimated": ac_fee_estimated,
            "funding_gap": round(funding_gap, 2),
        },
    }

    # Pillar 5: 极端尾部与修复周期
    est_tail_dd_pct = round(min(60.0, risk_metrics["portfolio_vol_annual"] * 1.65), 1)
    est_recovery_months = round(max(1.0, (est_tail_dd_pct / 4.5)), 1) if est_tail_dd_pct > 2.0 else 1.0
    p5_signal = "cautious" if (floating_pnl_pct <= -8.0 or est_tail_dd_pct >= 25.0) else "neutral"
    p5_summary = (
        f"当前账面浮盈亏 {floating_pnl_pct:+.2f}%；按年化波动 {risk_metrics['portfolio_vol_annual']:.1f}% 估算，"
        f"95% 极端尾部情景潜在回撤约 -{est_tail_dd_pct:.1f}%，历史均值修复周期约 {est_recovery_months:.1f} 个月。"
    )
    pillar_tail = {
        "key": "tail_recovery",
        "title": "极端尾部与修复周期",
        "signal": p5_signal,
        "summary": p5_summary,
        "metrics": {
            "floating_pnl_pct": floating_pnl_pct,
            "est_tail_drawdown_pct": est_tail_dd_pct,
            "est_recovery_months": est_recovery_months,
        },
    }

    # Pillar 6: 数据透明度与实证背书
    cov_pct = risk_metrics["cov_coverage_pct"]
    p6_signal = "degraded" if (cov_pct < 50.0 or macro_degraded) else ("neutral" if risk_metrics["is_fallback"] else "bullish")
    cov_note = (
        f"协方差实测收益率覆盖率 {cov_pct:.1f}%（{'含资产类先验混合填充' if risk_metrics['is_fallback'] else '全实测样本协方差'}）"
    )
    macro_note = "宏观快照缺失已诚实降级" if macro_degraded else "宏观快照有效"
    p6_summary = f"{cov_note}；{macro_note}；全部结论均由确定性量化规则推演（零 LLM 幻觉）。"
    pillar_trust = {
        "key": "empirical_trust",
        "title": "数据透明度与实证背书",
        "signal": p6_signal,
        "summary": p6_summary,
        "metrics": {
            "cov_coverage_pct": cov_pct,
            "is_fallback": risk_metrics["is_fallback"],
            "macro_data_fallback": macro_degraded,
            "offline_degraded_count": len(offline_degraded_items),
        },
    }

    six_pillars = [
        pillar_macro,
        pillar_mpt,
        pillar_tech,
        pillar_friction,
        pillar_tail,
        pillar_trust,
    ]

    # ── 4 级冲突仲裁（仅聚焦 Top 2 核心矛盾）────────────────────────
    conflicts: List[Tuple[int, float, Dict[str, Any]]] = []
    # L1: 生存底线与合规红线
    if under_7d_count > 0:
        conflicts.append((1, 100.0, {
            "priority": 1,
            "code": "L1_UNDER_7D_PENALTY",
            "headline": f"存在 {under_7d_count} 只未满 7 天筹码，严禁冲动赎回触发 1.5% 惩罚费",
            "action_verdict": "满 7 个自然日前锁定观察，绝不交冤枉罚金。",
        }))
    if funding_gap > 1.0:
        conflicts.append((1, 90.0, {
            "priority": 1,
            "code": "L1_FUNDING_GAP",
            "headline": f"调仓资金闭环存在 ¥{funding_gap:,.2f} 缺口",
            "action_verdict": "严守闲钱与先卖后买纪律，按可用资金池等比裁剪买入。",
        }))

    # L2: 尾部风险与集中度控制
    if profile["name_reality_mismatch"]:
        conflicts.append((2, 95.0, {
            "priority": 2,
            "code": "L2_NAME_REALITY_MISMATCH",
            "headline": f"账户名实背离：名义「{profile['declared_hint']}」实为「{profile['objective_role']}」",
            "action_verdict": "请按实际权益暴露与波动率对齐风控预算，或逐步回归名义定位。",
        }))
    if risk_metrics["max_risk_pcr"] > 35.0 and norm_holdings:
        conflicts.append((2, 85.0 + risk_metrics["max_risk_pcr"] * 0.1, {
            "priority": 2,
            "code": "L2_PCR_CONCENTRATION",
            "headline": f"单一标的 {risk_metrics['max_risk_asset']} 贡献 {risk_metrics['max_risk_pcr']:.1f}% 组合风险（超 35% 护栏）",
            "action_verdict": "逢高分批压降超配权重，或增配低相关纯债/黄金拉升分散化比率。",
        }))
    if floating_pnl_pct <= -8.0:
        conflicts.append((2, 80.0 + abs(floating_pnl_pct), {
            "priority": 2,
            "code": "L2_DEEP_DRAWDOWN",
            "headline": f"账面浮亏达 {floating_pnl_pct:.1f}%，处于回撤承压区间",
            "action_verdict": "优先稳住心态禁地板割肉，对照家庭安全垫分步审视结构。",
        }))

    # L3: 周期纪律与行为纠偏
    if floating_pnl_pct >= 18.0 or (equity_pct >= 80.0 and risk_metrics["portfolio_vol_annual"] >= 20.0):
        conflicts.append((3, 75.0, {
            "priority": 3,
            "code": "L3_OVERHEAT_FOMO",
            "headline": f"高权益/高浮盈区间（权益 {equity_pct:.1f}%，浮盈 {floating_pnl_pct:+.1f}%），谨防追高过热",
            "action_verdict": "按纪律分批止盈超配部分，反哺防守底仓。",
        }))
    if cash_pct >= 45.0 and norm_holdings:
        conflicts.append((3, 65.0, {
            "priority": 3,
            "code": "L3_CASH_DRAG",
            "headline": f"闲置现金占比高达 {cash_pct:.1f}%，存在长期复利拖累",
            "action_verdict": "留足生活备用金后，其余制定 3~6 期分批定投或低波纯债过渡方案。",
        }))
    if overseas_pct >= 40.0:
        conflicts.append((3, 60.0, {
            "priority": 3,
            "code": "L3_QDII_TIMEZONE",
            "headline": f"跨境资产占比 {overseas_pct:.1f}%，受隔夜外盘波动与 T+2~T+4 确认周期影响",
            "action_verdict": "降低盯盘频率，调仓前预留充足流动性缓冲。",
        }))

    # L4: 费率洁癖与结构清理
    if ac_dual_count > 0:
        conflicts.append((4, 55.0 + ac_fee_waste_yuan * 0.01, {
            "priority": 4,
            "code": "L4_AC_DUAL_FEE_WASTE",
            "headline": f"跨户 A+C 双持 {ac_dual_count} 组，年化白交销售服务费约 ¥{ac_fee_waste_yuan:.2f}",
            "action_verdict": "满 7 天后择机归并重复 C 类份额至 A 类低费率主仓。",
        }))
    if duplicate_count > 0:
        conflicts.append((4, 50.0, {
            "priority": 4,
            "code": "L4_DUPLICATE_HOLDINGS",
            "headline": f"跨户重复持有 {duplicate_count} 只同代码基金，容易掩盖真实集中度",
            "action_verdict": "以合并总览为准核定单基上限，避免跨户重复加仓。",
        }))

    max_conflicts = int((rules.get("conflict_priority") or {}).get("max_conflicts") or 2)
    conflicts.sort(key=lambda x: (x[0], -x[1]))
    top_conflicts = [c[2] for c in conflicts[:max_conflicts]]

    # ── 8 大行为金融学状态机 ────────────────────────────────────────
    single_pnls = [h["floating_pnl_pct"] for h in norm_holdings]
    max_single_gain = max(single_pnls) if single_pnls else 0.0
    min_single_loss = min(single_pnls) if single_pnls else 0.0
    holding_count = len(norm_holdings)

    triggered_states: List[Dict[str, Any]] = []
    state_defs = rules.get("behavioral_states") or []
    for st in state_defs:
        code = str(st.get("code") or "")
        th = st.get("thresholds") or {}
        hit = False
        if code == "loss_aversion_panic":
            hit = (
                floating_pnl_pct <= float(th.get("floating_pnl_pct_lte", -8.0))
                or min_single_loss <= float(th.get("min_single_loss_pct_lte", -15.0))
            )
        elif code == "myopic_loss_aversion":
            hit = under_7d_count >= int(th.get("under_7d_count_gte", 1))
        elif code == "disposition_effect":
            hit = (
                max_single_gain >= float(th.get("max_single_gain_pct_gte", 15.0))
                and min_single_loss <= float(th.get("min_single_loss_pct_lte", -10.0))
            )
        elif code == "fomo_overconfidence":
            hit = (
                floating_pnl_pct >= float(th.get("floating_pnl_pct_gte", 18.0))
                or (
                    equity_pct >= float(th.get("high_equity_pct_gte", 80.0))
                    and risk_metrics["portfolio_vol_annual"] >= float(th.get("high_vol_annual_gte", 20.0))
                )
            )
        elif code == "qdii_timezone_anxiety":
            hit = overseas_pct >= float(th.get("overseas_pct_gte", 40.0))
        elif code == "mental_accounting_silo":
            hit = (
                ac_dual_count >= int(th.get("ac_dual_pairs_gte", 1))
                or duplicate_count >= int(th.get("duplicate_funds_gte", 2))
                or bool(profile["name_reality_mismatch"])
            )
        elif code == "pseudo_diversification":
            hit = (
                holding_count >= int(th.get("min_holding_count", 4))
                and (
                    risk_metrics["diversification_ratio"] <= float(th.get("max_diversification_ratio", 1.18))
                    or risk_metrics["max_risk_pcr"] >= float(th.get("max_risk_pcr_gte", 38.0))
                )
            )
        elif code == "cash_drag_paralysis":
            hit = cash_pct >= float(th.get("cash_pct_gte", 45.0)) and holding_count > 0

        if hit:
            triggered_states.append(st)

    triggered_states.sort(key=lambda x: int(x.get("priority") or 99))
    if triggered_states:
        primary_st = triggered_states[0]
        primary_code = str(primary_st["code"])
        primary_label = str(primary_st["label"])
        recommended_tone = str(primary_st.get("default_tone") or "rational")
        tone_reason = str(primary_st.get("tone_reason") or "")
        triggered_codes = [str(s["code"]) for s in triggered_states]
    else:
        primary_code = "disciplined_equilibrium"
        primary_label = "纪律稳态与从容持有期"
        recommended_tone = "rational"
        tone_reason = "当前组合结构均衡、未触发情绪极端状态，采用 80/20 冷静精准剖析为主。"
        triggered_codes = ["disciplined_equilibrium"]

    # 四段式个人数据锚点模板渲染（同时生成 rational 与 empathic 双语域）
    account_label = ledger_name or ("家庭合并总账本" if scope == "consolidated" else (ledger_id or "当前账户"))
    template_ctx = {
        "account_label": account_label,
        "equity_pct": f"{equity_pct:.1f}",
        "bond_pct": f"{bond_pct:.1f}",
        "gold_pct": f"{gold_pct:.1f}",
        "overseas_pct": f"{overseas_pct:.1f}",
        "cash_pct": f"{cash_pct:.1f}",
        "floating_pnl_pct": f"{floating_pnl_pct:+.1f}",
        "portfolio_vol": f"{risk_metrics['portfolio_vol_annual']:.1f}",
        "max_risk_asset": risk_metrics["max_risk_asset"] or "核心标的",
        "max_risk_pcr": f"{risk_metrics['max_risk_pcr']:.1f}",
        "diversification_ratio": f"{risk_metrics['diversification_ratio']:.2f}",
        "effective_n": f"{risk_metrics['effective_n']:.1f}",
        "under_7d_count": str(under_7d_count),
        "household_share_pct": f"{hh_ctx['account_share_of_total_pct']:.1f}" if hh_ctx["available"] else "100.0",
        "household_defense_pct": f"{hh_ctx['household_defense_pad_pct']:.1f}",
        "ac_fee_waste_yuan": f"{ac_fee_waste_yuan:.2f}",
        "duplicate_count": str(duplicate_count),
        "top1_weight_pct": f"{top1_weight_pct:.1f}",
    }

    care_bank = (rules.get("care_templates") or {}).get(primary_code) or (rules.get("care_templates") or {}).get("disciplined_equilibrium") or {}
    ledger_key = ledger_id or scope
    rat_raw = _pick_deterministic_variant(
        care_bank.get("rational") or [],
        as_of_date=today_s,
        ledger_key=ledger_key,
        state_code=primary_code,
        tone="rational",
    )
    emp_raw = _pick_deterministic_variant(
        care_bank.get("empathic") or [],
        as_of_date=today_s,
        ledger_key=ledger_key,
        state_code=primary_code,
        tone="empathic",
    )
    care_variants = {
        "rational": _render_care_variant(rat_raw, template_ctx),
        "empathic": _render_care_variant(emp_raw, template_ctx),
    }

    # 一句话总判
    top_conflict_note = f"首要矛盾：{top_conflicts[0]['headline']}。" if top_conflicts else "各项核心风控指标均处于安全缓冲带内。"
    executive_summary = (
        f"【{profile['objective_role']} · {'合并总览' if scope == 'consolidated' else '分账户'}】"
        f"权益 {equity_pct:.1f}% / 固收 {bond_pct:.1f}% / 黄金 {gold_pct:.1f}% / 现金 {cash_pct:.1f}%，"
        f"估算年化波动 {risk_metrics['portfolio_vol_annual']:.1f}%（DR={risk_metrics['diversification_ratio']:.2f}）。"
        f"{top_conflict_note}"
    )

    return {
        "schema_version": "1.0",
        "scope": scope,
        "as_of_date": today_s,
        "profile": profile,
        "household_context": hh_ctx,
        "risk_metrics": risk_metrics,
        "six_pillars": six_pillars,
        "top_conflicts": top_conflicts,
        "behavioral_diagnosis": {
            "primary_state": primary_code,
            "primary_label": primary_label,
            "triggered_states": triggered_codes,
            "recommended_tone": recommended_tone,
            "tone_reason": tone_reason,
            "care_variants": care_variants,
        },
        "executive_summary": executive_summary,
        "offline_degraded_items": offline_degraded_items,
    }
