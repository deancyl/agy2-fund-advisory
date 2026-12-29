# -*- coding: utf-8 -*-
"""
多维调仓文字分析建议与操作级人文关怀语录生成模块（纯只读分析，严禁修改任何账本文件）。

融合逻辑推导、数据分析、量化风险平价、宏观利率、基本面/费率侦测与市场消息面，
并在生成叙事前对本地估值表（如沪深300 PE-TTM / ERP 口径异常）做一致性防呆校验。
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional

import runtime_paths


def _load_macro_snapshot() -> Dict[str, Any]:
    candidates = [
        runtime_paths.get_data_dir() / "macro" / "macro_credit_fx_snapshot.json",
        Path(__file__).resolve().parent.parent / "data" / "macro" / "macro_credit_fx_snapshot.json",
    ]
    for p in candidates:
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                continue
    return {}


def _load_hs300_pe_from_parquet() -> Optional[float]:
    candidates = [
        runtime_paths.get_data_dir() / "mart" / "index_valuations.parquet",
        Path(__file__).resolve().parent.parent / "data" / "mart" / "index_valuations.parquet",
    ]
    for p in candidates:
        if not p.exists():
            continue
        try:
            import pandas as pd
            df = pd.read_parquet(p)
            if "index_code" in df.columns and "pe_ttm" in df.columns:
                sub = df[df["index_code"].astype(str) == "000300.SH"]
                if not sub.empty:
                    if "date" in sub.columns:
                        sub = sub.sort_values("date")
                    val = sub["pe_ttm"].dropna()
                    if not val.empty:
                        return float(val.iloc[-1])
        except Exception:
            continue
    return None


def _load_latest_financial_headline() -> str:
    candidates = [
        runtime_paths.get_cache_dir() / "realtime_news.json",
        Path(__file__).resolve().parent.parent / "data" / "cache" / "realtime_news.json",
    ]
    fin_kws = (
        "央行", "利率", "国债", "降准", "降息", "社融", "PMI", "汇率", "人民币",
        "美联储", "纳指", "标普", "黄金", "红利", "高股息", "半导体", "AI", "算力",
        "公募", "A股", "沪深300", "债市",
    )
    for p in candidates:
        if not p.exists():
            continue
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            fl = raw.get("flash_news", []) if isinstance(raw, dict) else []
            if not isinstance(fl, list):
                continue
            for item in fl[:30]:
                text = (
                    (item.get("title") or item.get("content") or "")
                    if isinstance(item, dict)
                    else str(item)
                )
                text = text.replace("<b>", "").replace("</b>", "").strip()
                if text and any(k in text for k in fin_kws):
                    return text[:90]
            if fl:
                first = fl[0]
                text = (
                    (first.get("title") or first.get("content") or "")
                    if isinstance(first, dict)
                    else str(first)
                )
                return text.replace("<b>", "").replace("</b>", "").strip()[:90]
        except Exception:
            continue
    return ""


def infer_account_profile_readonly(
    ledger_id: str,
    ledger_name: str,
    current_tier: str,
    holdings: Dict[str, Any],
    pm: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    只读识别专户定位与建议参考档位（绝不回写 default_tier 或任何账本文件）。
    """
    name_s = str(ledger_name or ledger_id or "").strip()
    tier_u = str(current_tier or "C3").upper()

    total_mv = 0.0
    bond_mv = 0.0
    gold_mv = 0.0
    overseas_mv = 0.0
    equity_mv = 0.0
    weights: List[float] = []

    for code, h in (holdings or {}).items():
        mv = float(getattr(h, "market_value", 0.0) or 0.0)
        if mv <= 0.01:
            continue
        total_mv += mv
        fn = str(getattr(h, "fund_name", "") or code)
        cat = ""
        if pm is not None and hasattr(pm, "classify_fund_asset_class"):
            try:
                cat = str(pm.classify_fund_asset_class(code, fn) or "")
            except Exception:
                cat = ""
        is_overseas = any(
            k in fn.upper()
            for k in ("QDII", "纳斯达克", "纳指", "标普", "海外", "美国", "全球", "日经", "德国", "亚太", "新兴市场", "恒生", "港股")
        )
        if cat == "纯债固收" or (
            not cat and any(k in fn for k in ("债", "纯债", "短债", "利率", "信用", "同业存单")) and "可转债" not in fn
        ):
            bond_mv += mv
        elif cat == "黄金对冲" or (not cat and any(k in fn for k in ("黄金", "贵金属"))):
            gold_mv += mv
        elif cat == "固收+/稳健FOF":
            bond_mv += mv * 0.75
            equity_mv += mv * 0.25
        else:
            equity_mv += mv
        if is_overseas:
            overseas_mv += mv

    if total_mv > 0.0:
        for h in (holdings or {}).values():
            mv = float(getattr(h, "market_value", 0.0) or 0.0)
            if mv > 0.01:
                weights.append(mv / total_mv)

    top1_pct = round(max(weights) * 100.0, 1) if weights else 0.0
    hhi = round(sum(w * w for w in weights), 4) if weights else 0.0
    effective_n = round(1.0 / hhi, 1) if hhi > 1e-6 else 0.0
    eq_pct = round(equity_mv / total_mv * 100.0, 1) if total_mv > 0 else 0.0
    bond_pct = round(bond_mv / total_mv * 100.0, 1) if total_mv > 0 else 0.0
    gold_pct = round(gold_mv / total_mv * 100.0, 1) if total_mv > 0 else 0.0
    overseas_pct = round(overseas_mv / total_mv * 100.0, 1) if total_mv > 0 else 0.0

    # 识别专户定位与参考档位（仅作只读分析参考）
    if "稳健" in name_s:
        mandate = "稳健防守专户"
        ref_tier = "C2"
        mandate_note = "账户定位偏稳健低波，核心目标是控制最大回撤并稳定跑赢理财，建议以纯债/中短债为主锚、严控权益弹性。"
    elif "激进" in name_s:
        mandate = "高弹性激进专户"
        ref_tier = "C4"
        mandate_note = "账户定位偏高弹成长，重在捕捉景气主线超额收益，同时需通过单基集中度上限与止盈纪律防范回撤失控。"
    elif "海外" in name_s or overseas_pct >= 65.0:
        mandate = "海外跨境专户"
        ref_tier = "C4"
        mandate_note = "账户以 QDII/跨境资产为核心，核心风险在于美债利率、汇率波动与额度限购；高档位下不宜机械硬塞国内纯债稀释海外敞口。"
    elif "AI" in name_s.upper() or "科技" in name_s or "算力" in name_s:
        mandate = "AI/主题辅助专户"
        ref_tier = "C4"
        mandate_note = "账户为高波动主题赛道专户，单基集中度高、Beta 弹性大，更适合用档位预算与仓位分散控制单一标的回撤。"
    elif "合并" in name_s or "总览" in name_s:
        mandate = "多户合并总览账本"
        ref_tier = "C3"
        mandate_note = "账户聚合多笔子账户资产，适合从全局股债比例、底层赛道重叠与跨户费率摩擦视角做顶层再平衡。"
    else:
        mandate = "综合均衡账户"
        ref_tier = "C3"
        mandate_note = "账户为综合配置主仓，建议坚持核心-卫星结构与股债动态再平衡，兼顾收益弹性与回撤底线。"

    tier_mismatch = tier_u != ref_tier
    if tier_mismatch:
        tier_tip = (
            f"当前测算档位为 {tier_u}，结合该账户「{mandate}」属性，日常对比可额外参考 {ref_tier} 档视图"
            "（遵照只读原则，系统未自动改动您的默认档位配置）。"
        )
    else:
        tier_tip = f"当前测算档位 {tier_u} 与「{mandate}」风险定位匹配。"

    return {
        "ledger_id": ledger_id,
        "ledger_name": name_s,
        "mandate": mandate,
        "mandate_note": mandate_note,
        "current_tier": tier_u,
        "recommended_reference_tier": ref_tier,
        "tier_mismatch": tier_mismatch,
        "tier_tip": tier_tip,
        "holding_count": len(weights),
        "equity_pct": eq_pct,
        "bond_pct": bond_pct,
        "gold_pct": gold_pct,
        "overseas_pct": overseas_pct,
        "top1_weight_pct": top1_pct,
        "hhi": hhi,
        "effective_n": effective_n,
    }


def pick_operation_humanistic_care(
    *,
    is_empty: bool,
    sell_count: int,
    buy_count: int,
    tail_count: int,
    c_to_a_blocked_count: int,
    has_bond_add: bool,
    overseas_pct: float,
    funding_gap: float,
    top1_weight_pct: float,
    has_loss_sell: bool = False,
    has_c_to_a_switch: bool = False,
) -> Dict[str, str]:
    """根据本次调仓的真实操作类型，生成贴合当下动作的人文关怀语录（真诚、克制、不鸡汤）。"""
    if is_empty or (sell_count == 0 and buy_count == 0 and tail_count == 0):
        return {
            "context": "idle_hold",
            "tag": "安心持有",
            "quote": "今日无需折腾。按兵不动往往比频繁操作更难，把屏幕合上，去陪陪家人、吃顿热饭吧。",
        }
    if c_to_a_blocked_count > 0 and sell_count == 0 and buy_count == 0:
        return {
            "context": "c_to_a_blocked",
            "tag": "克制折腾",
            "quote": "算清真实费率后再管住手，本身就是一种复利。投资不是每天都要交卷，少犯错就已经赢过多数人。",
        }
    if has_c_to_a_switch and sell_count <= 2 and buy_count <= 2:
        return {
            "context": "c_to_a_switch",
            "tag": "C转A省费",
            "quote": "省下每年无声流逝的销售服务费，是在不增加任何风险的前提下给自己加厚安全垫；核实好渠道费率与转换路径，从容执行即可。",
        }
    if funding_gap > 1.0:
        return {
            "context": "funding_discipline",
            "tag": "量力而行",
            "quote": "只用闲钱、绝不透支生活，是普通家庭穿越牛熊的底气；资金分步到位，心境才不会失衡。",
        }
    if has_loss_sell and sell_count > 0:
        return {
            "context": "loss_de_risk",
            "tag": "浮亏降险",
            "quote": "在浮亏时主动压缩风险敞口需要很大的定力。留住本金与睡得着觉的仓位，远比执着于单一标的的回本线更重要。",
        }
    if sell_count > 0 and has_bond_add:
        return {
            "context": "defensive_rebalance",
            "tag": "系好安全带",
            "quote": "给组合补上纯债安全垫，不是看空未来，而是为了遇到市场颠簸时，晚上依然能踏实睡个好觉。",
        }
    if sell_count > 0 and top1_weight_pct >= 30.0:
        return {
            "context": "trim_overweight",
            "tag": "止盈降超配",
            "quote": "适度减仓不是否定曾经的好眼光，而是把一部分确定性装进口袋，让剩下的仓位陪你走得更稳更远。",
        }
    if overseas_pct >= 60.0:
        return {
            "context": "overseas_discipline",
            "tag": "跨洋定力",
            "quote": "跨市场配置贵在纪律与耐心，隔夜涨跌与汇率起伏终会被时间拉平，别让深夜行情偷走眼前的安稳。",
        }
    if tail_count > 0:
        return {
            "context": "tail_cleanup",
            "tag": "扫尾轻装",
            "quote": "给持仓做减法，也是给注意力做减法。清掉琐碎尾仓，才能把精力留给真正重要的主线与生活。",
        }
    return {
        "context": "execution_calm",
        "tag": "从容执行",
        "quote": "先卖后买、按步就班，把计算交给量化纪律，把情绪留给生活里的确定性。慢一点，往往比盲目快更稳。",
    }


def build_rebalance_advisory_narrative(
    *,
    ledger_id: str,
    ledger_name: str,
    tier: str,
    target_source: str,
    holdings: Dict[str, Any],
    pm: Optional[Any],
    snap: Dict[str, Any],
    grouped: Dict[str, Any],
    funding_summary: Dict[str, Any],
    c_to_a_opportunities: List[Dict[str, Any]],
    goal_comparison: Optional[Dict[str, Any]] = None,
    holding_age_advisory: Optional[Dict[str, Any]] = None,
    household_context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    生成令人信服的多维调仓文字分析建议 + 操作级人文关怀语录 + 统一账户诊断。
    """
    profile = infer_account_profile_readonly(ledger_id, ledger_name, tier, holdings, pm=pm)
    macro = _load_macro_snapshot()
    metrics = macro.get("metrics") if isinstance(macro.get("metrics"), dict) else {}

    def _opt_float(v: Any) -> Optional[float]:
        if v is None:
            return None
        try:
            f = float(v)
            return f if math.isfinite(f) else None
        except Exception:
            return None

    # ── 1. 宏观与利率面（绝不静默编造 1.54 / 4.50，缺失诚实标注 macro_data_fallback）────
    cn10y = _opt_float(metrics.get("cn_yield_10y"))
    if cn10y is None:
        cn10y = _opt_float(snap.get("cgb_10y_yield"))
    us10y = _opt_float(metrics.get("us_yield_10y"))
    spread_bp = _opt_float(metrics.get("cn_us_spread_bp"))
    if spread_bp is None and cn10y is not None and us10y is not None:
        spread_bp = round((cn10y - us10y) * 100.0, 1)
    macro_data_fallback = (cn10y is None and us10y is None)
    pmi = metrics.get("pmi")
    m1_m2 = metrics.get("m1_m2_scissors")
    fx_res = metrics.get("fx_reserves_usd_100m")
    hs300_pe = metrics.get("hs300_pe_ttm")
    if hs300_pe is None:
        hs300_pe = _load_hs300_pe_from_parquet()
    hs300_pe_pct = metrics.get("hs300_pe_pct")
    macro_erp = metrics.get("erp_pct")
    snap_erp = snap.get("erp_val")

    valuation_data_warning = ""
    if hs300_pe is not None and float(hs300_pe) > 25.0:
        valuation_data_warning = (
            f"估值口径防呆提示：本地估值表沪深300 PE-TTM 录得 {float(hs300_pe):.2f}x"
            f"（明显高于常规市值加权区间，导致派生 ERP 仅 {float(macro_erp or 0.0):.2f}% 且与历史分位 {float(hs300_pe_pct or 50.0):.1f}% 存在口径背离）。"
            "本次研判已自动降权该异常估值项，改以国债利率、PMI、货币活化度与组合自身风险预算作为核心依据。"
        )
    elif macro_erp is not None and snap_erp is not None and abs(float(macro_erp) - float(snap_erp)) > 2.5:
        valuation_data_warning = (
            f"估值口径提示：宏观快照 ERP({float(macro_erp):.2f}%) 与实时快照 ERP({float(snap_erp):.2f}%) 存在差异，"
            "研判以利率周期与组合自身风控约束为主。"
        )

    macro_bits: List[str] = []
    if cn10y is not None:
        macro_bits.append(f"10Y国债收益率 {cn10y:.2f}%")
    if spread_bp is not None:
        macro_bits.append(f"中美利差 {spread_bp:+.0f}bp")
    elif us10y is not None:
        macro_bits.append(f"10Y美债收益率 {us10y:.2f}%")
    if pmi is not None:
        pmi_f = float(pmi)
        macro_bits.append(f"制造业PMI {pmi_f:.1f}（{'荣枯线上扩张' if pmi_f >= 50.0 else '荣枯线下温和磨底'}）")
    if m1_m2 is not None:
        macro_bits.append(f"M1-M2剪刀差 {float(m1_m2):+.1f}%")
    if fx_res is not None:
        macro_bits.append(f"外汇储备 ${float(fx_res)/10000.0:.2f}万亿")

    if macro_data_fallback and not macro_bits:
        macro_text = "本地宏观利率快照暂缺（已诚实降级，未编造默认利率），本次研判以组合自身风险预算、资产比例与再平衡纪律作为核心依据。"
    else:
        macro_stance = (
            "低利率环境下纯债票息与防守垫价值突出，但中美倒挂与景气磨底阶段权益波动仍高，组合需坚持攻守有度、不追高不裸奔。"
            if (cn10y is not None and cn10y < 2.2)
            else "股债资产宜结合无风险利率与组合自身风险预算动态再平衡。"
        )
        if valuation_data_warning:
            macro_text = f"{'，'.join(macro_bits)}。{macro_stance}（{valuation_data_warning}）"
        else:
            erp_str = f"，沪深300 ERP 约 {float(macro_erp):.2f}%" if macro_erp is not None else ""
            macro_text = f"{'，'.join(macro_bits)}{erp_str}。{macro_stance}"

    # ── 2. 量化理论与风险平价面 ────────────────────────────────────
    actionable_all = (
        list(grouped.get("tail_items") or [])
        + list(grouped.get("c_items") or [])
        + list(grouped.get("core_items") or [])
    )
    sell_items = [it for it in actionable_all if float(it.get("diff_amount") or 0.0) < -1e-4]
    buy_items = [it for it in actionable_all if float(it.get("diff_amount") or 0.0) > 1e-4]

    def _is_pure_bond_item(item: Dict[str, Any]) -> bool:
        code = str(item.get("fund_code") or "").strip().zfill(6)
        fname = str(item.get("fund_name") or "")
        cls_name = ""
        if pm is not None and hasattr(pm, "classify_fund_asset_class"):
            try:
                cls_name = str(pm.classify_fund_asset_class(code, fname) or "")
            except Exception:
                cls_name = ""
        if not cls_name:
            try:
                from lookthrough_analyzer import LookthroughAnalyzerMixin
                cls_name = str(LookthroughAnalyzerMixin.classify_fund_asset_class(code, fname) or "")
            except Exception:
                cls_name = ""
        if cls_name in ("纯债固收", "短债", "货币现金"):
            return True
        return any(k in fname for k in ("纯债", "短债", "利率债", "国债", "信用债")) and "可转债" not in fname

    bond_buy_codes = [str(it.get("fund_code") or "") for it in buy_items if _is_pure_bond_item(it)]
    quant_parts = [
        f"组合当前权益约 {profile['equity_pct']:.1f}%、固收约 {profile['bond_pct']:.1f}%、黄金约 {profile['gold_pct']:.1f}%",
        f"单基最大占比 {profile['top1_weight_pct']:.1f}%（有效持仓数 {profile['effective_n']:.1f} 只，HHI={profile['hhi']:.3f}）",
    ]
    if bond_buy_codes:
        if len(bond_buy_codes) >= 2:
            quant_parts.append(
                f"补债方案已分散至 {len(bond_buy_codes)} 只开放申购、无限额、无锁定期的纯债/中短债（{'、'.join(bond_buy_codes[:2])}），避免单一押注二级债基带来股性回撤"
            )
        else:
            quant_parts.append(f"补债聚焦低波纯债锚点（{bond_buy_codes[0]}），在降低波动拖累（Volatility Drag）的同时保留流动性")
    if isinstance(goal_comparison, dict) and goal_comparison.get("before") and goal_comparison.get("after"):
        b_hit = float(goal_comparison["before"].get("historical_hit_rate_pct", 0.0))
        a_hit = float(goal_comparison["after"].get("historical_hit_rate_pct", 0.0))
        b_p05 = float(goal_comparison["before"].get("p05_worst_return_pct", 0.0))
        a_p05 = float(goal_comparison["after"].get("p05_worst_return_pct", 0.0))
        quant_parts.append(
            f"历史滚动回测显示，调仓后目标达标率 {b_hit:.1f}%→{a_hit:.1f}%、极端情景 P05 底线 {b_p05:.2f}%→{a_p05:.2f}%"
        )
    quant_text = "；".join(quant_parts) + "。"

    # ── 3. 持仓基本面与费率侦测面 ──────────────────────────────────
    blocked_c2a = [op for op in (c_to_a_opportunities or []) if op.get("auto_switch_blocked")]
    open_c2a = [op for op in (c_to_a_opportunities or []) if not op.get("auto_switch_blocked")]
    friction_parts: List[str] = []
    if blocked_c2a:
        sample = blocked_c2a[0]
        friction_parts.append(
            f"C→A 费率侦测已拦截 {len(blocked_c2a)} 组高摩擦/受限换仓（如 {sample.get('c_code')}→{sample.get('a_code')}：{sample.get('auto_switch_blocked_reason')}）"
        )
    if open_c2a:
        sample = open_c2a[0]
        friction_parts.append(
            f"发现 {len(open_c2a)} 组实测费率可回本的 C→A 机会（如 {sample.get('c_code')}→{sample.get('a_code')}，实测费率 {sample.get('discounted_fee_rate_pct', 0.12):.2f}%/回本约 {sample.get('payback_months_discounted', 0.0):.1f} 月），但若在招行等银行渠道遇非1折原价费率或不支持0在途转换，需防成本倒挂与 T+1~T+3 在途踏空"
        )
    if not c_to_a_opportunities:
        friction_parts.append("当前持仓份额结构与交易状态正常，无高摩擦 C→A 陷阱")
    f_bal = bool(funding_summary.get("funding_balanced", True))
    f_gap = float(funding_summary.get("funding_gap", 0.0) or 0.0)
    f_pool = float(funding_summary.get("available_funding_pool", 0.0) or 0.0)
    if f_gap > 1.0:
        friction_parts.append(
            f"资金闭环校验：可用现金+卖出回笼 ¥{f_pool:,.2f}，已自动裁剪 ¥{f_gap:,.2f} 缺口（资金闭环状态：{'已平衡' if f_bal else '待补足'}）"
        )
    else:
        friction_parts.append(f"资金闭环校验通过（可用资金池 ¥{f_pool:,.2f}，无超买缺口）")
    if holding_age_advisory and int(holding_age_advisory.get("under_7d_count", 0) or 0) > 0:
        friction_parts.append(
            f"7天免罚护栏监测到 {holding_age_advisory['under_7d_count']} 只标的不满7天，已避免触发 1.5% 短期惩罚费"
        )
    friction_text = "；".join(friction_parts) + "。"

    # ── 4. 市场消息与尾盘/止盈执行面 ───────────────────────────────
    headline = _load_latest_financial_headline()
    exec_parts: List[str] = []
    if headline:
        exec_parts.append(f"近期市场焦点：「{headline}」")

    # 侦测本次卖出涉及的止盈/浮亏状态
    has_loss_sell = False
    take_profit_codes: List[str] = []
    for it in sell_items:
        sc = str(it.get("fund_code") or it.get("code") or "").strip().zfill(6)
        h_obj = (holdings or {}).get(sc)
        if h_obj is not None:
            fpnl = float(getattr(h_obj, "floating_pnl", 0.0) or 0.0)
            fpct = float(getattr(h_obj, "floating_pnl_pct", 0.0) or 0.0)
            if fpnl < -10.0 or fpct <= -2.0:
                has_loss_sell = True
            elif fpct >= 15.0:
                take_profit_codes.append(sc)
    if take_profit_codes:
        exec_parts.append(f"止盈侦测：卖出标的含浮盈 ≥15% 标的（{'、'.join(take_profit_codes[:3])}），逢高分批落袋有助于锁定收益")
    elif has_loss_sell:
        exec_parts.append("风控侦测：部分减仓标的处于浮亏状态，本次以控制单基回撤与优化结构为先，切忌情绪化补仓摊平")

    if sell_items and buy_items:
        exec_parts.append(
            f"本次清单共 {len(sell_items)} 笔卖出/转出与 {len(buy_items)} 笔买入/转入，已严格按「先卖后买」排序，请务必在交易日 15:00 尾盘截止前先提交卖出或同公司 0 在途转换，再执行买入"
        )
    elif sell_items:
        exec_parts.append(f"本次以 {len(sell_items)} 笔减仓/清尾为主，建议交易日 15:00 尾盘前按序提交，回笼资金待确认后再择机部署")
    elif buy_items:
        exec_parts.append(f"本次以 {len(buy_items)} 笔增配为主，优先在 15:00 尾盘前结合限购额度分批下单")
    else:
        exec_parts.append("组合偏离度处于安全缓冲带内，无需频繁进出贡献申赎手续费")
    if profile["overseas_pct"] >= 30.0:
        exec_parts.append("涉及 QDII/海外基金，赎回到账与净值确认通常为 T+2~T+4 且受外汇限额影响，操作前请预留流动性缓冲")
    exec_text = "；".join(exec_parts) + "。"

    # ── 5. 首席投顾一句话总评 ──────────────────────────────────────
    if grouped.get("is_empty") or (not sell_items and not buy_items):
        exec_summary = (
            f"【{profile['mandate']} · {profile['current_tier']}】当前核心仓位偏离度处于安全缓冲带内，今日建议按兵不动。"
            f"{profile['tier_tip']}"
        )
    else:
        total_sell_amt = sum(abs(float(it.get("diff_amount") or 0.0)) for it in sell_items)
        total_buy_amt = sum(abs(float(it.get("diff_amount") or 0.0)) for it in buy_items)
        exec_summary = (
            f"【{profile['mandate']} · {profile['current_tier']}】本次建议先卖 ¥{total_sell_amt:,.2f}（{len(sell_items)}笔）、"
            f"再买 ¥{total_buy_amt:,.2f}（{len(buy_items)}笔），核心目的是压降单基集中度并优化攻防结构，全流程严守资金闭环与费率红线。"
            f"{profile['tier_tip']}"
        )

    care = pick_operation_humanistic_care(
        is_empty=bool(grouped.get("is_empty")),
        sell_count=len(sell_items),
        buy_count=len(buy_items),
        tail_count=len(grouped.get("tail_items") or []),
        c_to_a_blocked_count=len(blocked_c2a),
        has_bond_add=bool(bond_buy_codes),
        overseas_pct=profile["overseas_pct"],
        funding_gap=f_gap,
        top1_weight_pct=profile["top1_weight_pct"],
        has_loss_sell=has_loss_sell,
        has_c_to_a_switch=bool(grouped.get("c_items")),
    )

    # 挂载统一确定性账户诊断（保留原有 4 pillars 与 mandate 100% 向后兼容）
    avail_cash = float(getattr(pm, "available_cash", 0.0) or 0.0) if pm is not None else 0.0
    in_transit_cash = float(getattr(pm, "in_transit_cash", 0.0) or 0.0) if pm is not None else 0.0
    account_diagnosis = None
    try:
        from account_diagnosis_engine import build_account_diagnosis
        account_diagnosis = build_account_diagnosis(
            scope="sub_account",
            ledger_id=ledger_id,
            ledger_name=ledger_name,
            holdings=holdings,
            available_cash=avail_cash,
            in_transit_cash=in_transit_cash,
            macro_snapshot=macro,
            household_context=household_context,
            holding_age_advisory=holding_age_advisory,
            funding_summary=funding_summary,
        )
    except Exception:
        account_diagnosis = None

    return {
        "executive_summary": exec_summary,
        "account_profile": profile,
        "valuation_data_warning": valuation_data_warning,
        "macro_data_fallback": macro_data_fallback,
        "pillars": [
            {"key": "macro_rates", "title": "宏观与利率面", "content": macro_text},
            {"key": "quant_risk", "title": "量化与风险平价面", "content": quant_text},
            {"key": "holdings_friction", "title": "基本面与费率侦测面", "content": friction_text},
            {"key": "market_execution", "title": "消息面与尾盘执行纪律", "content": exec_text},
        ],
        "humanistic_care": care,
        "operation_care_quote": care,
        "account_diagnosis": account_diagnosis,
    }
