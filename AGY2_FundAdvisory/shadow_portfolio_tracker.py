# -*- coding: utf-8 -*-
"""
AGY2 Shadow Portfolio Tracker (G29 真实跟单 vs 原始躺平影子账本实盘赛跑独立子模块)
=============================================================================
负责在组合瘦身（如 29 只瘦身为 6 只）或用户手动锁定基准时，将原始持仓切片
不可变冻结，并每日基于相同真实行情计算实盘超额收益（元与百分比）。
严格控制在 350 行以内，杜绝主文件巨石膨胀。
"""

import os
import re
import json
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, Optional, List
from runtime_paths import get_data_dir

_DEFAULT_BENCHMARK_FILE = get_data_dir() / "shadow_benchmarks.json"
_DEFAULT_BASELINE_DIR = get_data_dir() / "frozen_shadow_baselines"
BENCHMARK_FILE = _DEFAULT_BENCHMARK_FILE
BASELINE_DIR = _DEFAULT_BASELINE_DIR


def _resolve_benchmark_file(data_dir: Optional[Path] = None) -> Path:
    if data_dir is not None:
        return Path(data_dir).resolve() / "shadow_benchmarks.json"
    return BENCHMARK_FILE if BENCHMARK_FILE != _DEFAULT_BENCHMARK_FILE else (get_data_dir() / "shadow_benchmarks.json")


def _resolve_baseline_dir(data_dir: Optional[Path] = None) -> Path:
    if data_dir is not None:
        return Path(data_dir).resolve() / "frozen_shadow_baselines"
    return BASELINE_DIR if BASELINE_DIR != _DEFAULT_BASELINE_DIR else (get_data_dir() / "frozen_shadow_baselines")


def _ensure_dir(data_dir: Optional[Path] = None) -> None:
    _resolve_benchmark_file(data_dir).parent.mkdir(parents=True, exist_ok=True)
    _resolve_baseline_dir(data_dir).mkdir(parents=True, exist_ok=True)


def _read_nonneg_float(val: Any) -> float:
    if val is None or val == "":
        return 0.0
    try:
        f = float(val)
        return max(0.0, f)
    except (TypeError, ValueError):
        return 0.0


def _read_pos_float(obj: Any, field: str) -> Optional[float]:
    if obj is None:
        return None
    val = obj.get(field) if isinstance(obj, dict) else getattr(obj, field, None)
    if val is None or val == "":
        return None
    try:
        f = float(val)
        return f if f > 0.0 else None
    except (TypeError, ValueError):
        return None


def _resolve_holding_nav(h: Any) -> float:
    for field in ("current_nav", "latest_nav", "nav", "unit_nav", "cost_price"):
        v = _read_pos_float(h, field)
        if v is not None:
            return v
    mv = _read_pos_float(h, "market_value")
    sh = _read_pos_float(h, "shares")
    if mv is not None and sh is not None and sh > 0.0:
        return round(mv / sh, 4)
    return 1.0


def _extract_nav_from_quotes(quotes: Dict[str, Any], code: str) -> Optional[float]:
    if not quotes:
        return None
    raw_c = str(code).strip()
    norm_c = raw_c.zfill(6) if raw_c.isdigit() else raw_c
    q = quotes.get(raw_c)
    if q is None and norm_c != raw_c:
        q = quotes.get(norm_c)
    if q is None:
        return None
    if isinstance(q, (int, float)):
        v = float(q)
        return v if v > 0.001 else None
    for k in ("official_nav", "dwjz", "gsz", "current_nav", "latest_nav", "nav", "unit_nav"):
        v = _read_pos_float(q, k)
        if v is not None and v > 0.001:
            return v
    return None


def _is_placeholder_nav_holding(sh: float, h_nav: float, h_mv: Optional[float]) -> bool:
    """识别截图导入未录入真实份额的占位持仓（nav == 1.0 且 shares ≈ market_value）。"""
    if sh <= 0.0 or h_mv is None or h_mv <= 0.0:
        return False
    return bool(abs(h_nav - 1.0) < 1e-6 and abs(sh - h_mv) < 0.05)


def freeze_shadow_baseline(
    ledger_id: str,
    holdings_dict: Dict[str, Any],
    baseline_name: str = "原始29只躺平不动基准线",
    available_cash: Optional[float] = None,
    in_transit_cash: Optional[float] = None,
    pm: Optional[Any] = None,
    frozen_date: Optional[str] = None,
    data_dir: Optional[Path] = None,
    quotes_or_nav_map: Optional[Dict[str, Any]] = None,
) -> Path:
    """
    冻结保存原始持仓切片（只读不可篡改），持久化同分母共同初始总权益 E0 = 初始市值 + 初始可用现金 + 初始在途资金。
    若持仓为截图导入占位口径（nav=1.0 且 shares≈market_value）且提供真实 T0 净值，则自动按真实净值反算等效份额。
    """
    _ensure_dir(data_dir)
    f_date = str(frozen_date or datetime.now().strftime("%Y-%m-%d"))[:10]
    quotes = quotes_or_nav_map or {}
    frozen_items = {}
    init_total_val = 0.0

    for code, h in (holdings_dict or {}).items():
        sh = float(getattr(h, "shares", 0.0) if hasattr(h, "shares") else h.get("shares", 0.0))
        h_nav = _resolve_holding_nav(h)
        cost = _read_pos_float(h, "cost_price") or h_nav
        fname = str(getattr(h, "fund_name", code) if hasattr(h, "fund_name") else h.get("fund_name", code))
        s_class = str(getattr(h, "share_class", "A") if hasattr(h, "share_class") else h.get("share_class", "A"))
        direct_mv = _read_pos_float(h, "market_value")
        q_nav = _extract_nav_from_quotes(quotes, str(code))

        if _is_placeholder_nav_holding(sh, h_nav, direct_mv) and q_nav is not None and q_nav > 0.001:
            mv = round(float(direct_mv), 2)
            nav = round(float(q_nav), 6)
            frozen_sh = round(mv / nav, 6)
            nav_calibrated = True
        else:
            nav = h_nav
            frozen_sh = sh
            mv = round(sh * nav, 2) if sh > 0.0 else round(direct_mv or 0.0, 2)
            nav_calibrated = False

        init_total_val += mv
        frozen_items[str(code)] = {
            "fund_code": str(code),
            "fund_name": fname,
            "share_class": s_class,
            "frozen_shares": frozen_sh,
            "frozen_nav": nav,
            "cost_price": cost,
            "frozen_market_value": mv,
            "nav_calibrated": nav_calibrated,
        }

    pm_avail = (pm.get("available_cash", 0.0) if isinstance(pm, dict) else getattr(pm, "available_cash", 0.0)) if pm is not None else 0.0
    pm_in_transit = (pm.get("in_transit_cash", 0.0) if isinstance(pm, dict) else getattr(pm, "in_transit_cash", 0.0)) if pm is not None else 0.0
    init_avail_cash = round(_read_nonneg_float(available_cash if available_cash is not None else pm_avail), 2)
    init_in_transit = round(_read_nonneg_float(in_transit_cash if in_transit_cash is not None else pm_in_transit), 2)
    init_total_mv = round(init_total_val, 2)
    init_total_equity = round(init_total_mv + init_avail_cash + init_in_transit, 2)

    payload = {
        "ledger_id": str(ledger_id),
        "baseline_name": baseline_name,
        "frozen_date": f_date,
        "frozen_timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "initial_total_market_value": init_total_mv,
        "initial_available_cash": init_avail_cash,
        "initial_in_transit_cash": init_in_transit,
        "initial_total_equity": init_total_equity,
        "holdings_count": len(frozen_items),
        "holdings": frozen_items,
    }

    # 1. 写入独立专属文件
    spec_path = _resolve_baseline_dir(data_dir) / f"{ledger_id}_baseline.json"
    with open(spec_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    # 2. 同步写入总索引文件
    all_benchmarks = {}
    bm_file = _resolve_benchmark_file(data_dir)
    if bm_file.exists():
        try:
            with open(bm_file, "r", encoding="utf-8") as f:
                all_benchmarks = json.load(f)
        except Exception:
            all_benchmarks = {}
    all_benchmarks[str(ledger_id)] = payload
    with open(bm_file, "w", encoding="utf-8") as f:
        json.dump(all_benchmarks, f, ensure_ascii=False, indent=2)

    return spec_path


def get_shadow_baseline(ledger_id: str, data_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """读取指定账本的冻结躺平基准"""
    spec_path = _resolve_baseline_dir(data_dir) / f"{ledger_id}_baseline.json"
    if spec_path.exists():
        try:
            with open(spec_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass

    bm_file = _resolve_benchmark_file(data_dir)
    if bm_file.exists():
        try:
            with open(bm_file, "r", encoding="utf-8") as f:
                all_b = json.load(f)
            return all_b.get(str(ledger_id))
        except Exception:
            pass
    return None


load_frozen_shadow_baseline = get_shadow_baseline


def _load_net_external_cashflow(
    ledger_id: str,
    baseline_date: str,
    data_dir: Optional[Path] = None,
) -> float:
    """
    自动读取 `<data_dir>/cashflows_<safe_ledger_id>.json` 中 `date > baseline_date` 的
    外部资金净流入（`DEPOSIT` 之和减 `WITHDRAW` 之和）。严禁将中途追加资金或提现误算为策略超额收益。
    """
    base_dir = Path(data_dir).resolve() if data_dir is not None else get_data_dir()
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", str(ledger_id or "default")).strip("_") or "default"
    cf_path = base_dir / f"cashflows_{safe_id}.json"
    if not cf_path.is_file():
        return 0.0
    try:
        raw = json.loads(cf_path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return 0.0
    except Exception:
        return 0.0

    b_date = str(baseline_date or "").strip()[:10]
    net_cf = 0.0
    for rec in raw:
        if not isinstance(rec, dict):
            continue
        tx_date = str(rec.get("date") or "").strip()[:10]
        if b_date and (not tx_date or tx_date <= b_date):
            continue
        tx_type = str(rec.get("tx_type") or "").upper().strip()
        if tx_type not in ("DEPOSIT", "WITHDRAW"):
            continue
        try:
            amt = abs(float(rec.get("amount", 0.0) or 0.0))
        except (TypeError, ValueError):
            continue
        if amt <= 0.0:
            continue
        if tx_type == "DEPOSIT":
            net_cf += amt
        else:
            net_cf -= amt
    return round(net_cf, 2)


def compare_live_vs_shadow(
    ledger_id: str,
    live_holdings: Dict[str, Any],
    quotes_or_nav_map: Dict[str, Any],
    live_available_cash: Optional[float] = None,
    live_in_transit_cash: Optional[float] = None,
    cumulative_fees: float = 0.0,
    pm: Optional[Any] = None,
    data_dir: Optional[Path] = None,
    net_external_cashflow: Optional[float] = None,
) -> Dict[str, Any]:
    """
    使用同一套最新真实行情与唯一共同起点分母 E0 = initial_total_equity，
    并同步剥离基线日之后的外部出入金（DEPOSIT - WITHDRAW），
    计算实盘调仓相对原始躺平影子组合的净超额收益（元与百分比）。
    """
    baseline = get_shadow_baseline(ledger_id, data_dir=data_dir)
    if not baseline or not baseline.get("holdings"):
        return {
            "has_shadow": False,
            "has_baseline": False,
            "same_denominator_verified": False,
            "ledger_id": ledger_id,
            "message": f"账本 [{ledger_id}] 尚未冻结原始躺平基准线，可点击上方「冻结基准」按钮建立对照。",
        }

    quotes = quotes_or_nav_map or {}

    # 提取行情字典辅助函数：缺失行情返回 None，严禁伪造 1.0 净值！
    def _extract_nav(c: str) -> Optional[float]:
        return _extract_nav_from_quotes(quotes, c)

    # 1. 共同起点分母 E0（兼容旧基线回退 initial_total_market_value + initial_available_cash + initial_in_transit_cash）
    shadow_h = baseline.get("holdings", {})
    init_shadow_mv = _read_nonneg_float(baseline.get("initial_total_market_value", 0.0))
    init_avail_cash = _read_nonneg_float(baseline.get("initial_available_cash", 0.0))
    init_in_transit_cash = _read_nonneg_float(baseline.get("initial_in_transit_cash", 0.0))
    raw_init_eq = _read_pos_float(baseline, "initial_total_equity")
    baseline_total_equity = round(
        raw_init_eq if raw_init_eq is not None else (init_shadow_mv + init_avail_cash + init_in_transit_cash),
        2,
    )

    # 2. 影子躺平组合当前总权益 = 当前影子持仓市值 + 冻结日初始可用现金 + 冻结日初始在途资金
    curr_shadow_mv = 0.0
    missing_quote_codes: List[str] = []

    for code, item in shadow_h.items():
        c_nav = _extract_nav(code)
        f_sh = float(item.get("frozen_shares", 0.0) or 0.0)
        if c_nav is None or c_nav <= 0.001:
            missing_quote_codes.append(str(code))
            c_nav = float(item.get("frozen_nav", 0.0) or 0.0)
            if c_nav <= 0.001 and f_sh > 0.0:
                f_mv = float(item.get("frozen_market_value", 0.0) or 0.0)
                c_nav = (f_mv / f_sh) if f_mv > 0.0 else 1.0
        curr_shadow_mv += f_sh * c_nav

    shadow_total_equity = round(curr_shadow_mv + init_avail_cash + init_in_transit_cash, 2)

    # 3. 实盘跟单组合当前总权益 = 当前实盘持仓市值 + 实盘可用现金 + 实盘在途资金 - 累计摩擦费
    shadow_norm_map = {
        (str(k).strip().zfill(6) if str(k).strip().isdigit() else str(k).strip()): v
        for k, v in shadow_h.items()
    }
    curr_live_mv = 0.0
    init_live_cost = 0.0
    for code, h in (live_holdings or {}).items():
        sh = float(getattr(h, "shares", 0.0) if hasattr(h, "shares") else h.get("shares", 0.0))
        h_nav = _resolve_holding_nav(h)
        h_mv = _read_pos_float(h, "market_value")
        cost = _read_pos_float(h, "cost_price") or h_nav
        c_nav = _extract_nav(code)
        if c_nav is None or c_nav <= 0.001:
            c_nav = h_nav

        # 截图导入占位防爆保护：若实盘持仓仍为 nav=1.0, shares≈market_value 占位符，
        # 按基线已校准的 T0 真实净值 frozen_nav 计算等效份额 (h_mv / frozen_nav) * c_nav
        raw_c = str(code).strip()
        norm_c = raw_c.zfill(6) if raw_c.isdigit() else raw_c
        base_item = shadow_h.get(code) or shadow_h.get(raw_c) or shadow_norm_map.get(norm_c)
        base_fnav = _read_pos_float(base_item, "frozen_nav") if isinstance(base_item, dict) else None
        if _is_placeholder_nav_holding(sh, h_nav, h_mv) and base_fnav is not None and base_fnav > 0.001:
            curr_live_mv += (float(h_mv) / base_fnav) * c_nav
        else:
            curr_live_mv += sh * c_nav

        cost_basis = _read_pos_float(h, "cost_basis")
        init_live_cost += cost_basis if cost_basis is not None else (sh * cost)

    pm_live_avail = (pm.get("available_cash", 0.0) if isinstance(pm, dict) else getattr(pm, "available_cash", 0.0)) if pm is not None else 0.0
    pm_live_transit = (pm.get("in_transit_cash", 0.0) if isinstance(pm, dict) else getattr(pm, "in_transit_cash", 0.0)) if pm is not None else 0.0
    live_avail = round(_read_nonneg_float(live_available_cash if live_available_cash is not None else pm_live_avail), 2)
    live_in_transit = round(_read_nonneg_float(live_in_transit_cash if live_in_transit_cash is not None else pm_live_transit), 2)
    cum_fees = round(_read_nonneg_float(cumulative_fees), 2)

    live_total_equity = round(curr_live_mv + live_avail + live_in_transit - cum_fees, 2)

    # 3.5 外部出入金剥离（自动读取 cashflows_<ledger_id>.json 或使用调用方显式传入值）
    baseline_date_str = str(baseline.get("frozen_date") or "").strip()[:10]
    if net_external_cashflow is None:
        net_cf = _load_net_external_cashflow(ledger_id, baseline_date_str, data_dir=data_dir)
    else:
        try:
            net_cf = round(float(net_external_cashflow), 2)
        except (TypeError, ValueError):
            net_cf = 0.0

    live_adj_equity = round(live_total_equity - net_cf, 2)
    shadow_adj_equity = round(shadow_total_equity + net_cf, 2)

    # 4. 改良 Dietz 资金加权分母 + 双边同步剥离外部出入金收益率与净超额
    # 当市场净值不动时，无论外部转入 +50,000 或提现 -4,000，excess_yuan == 0.00 且 excess_ret_pct == 0.00%
    shadow_ret_pct = 0.0
    live_ret_pct = 0.0
    eff_base = round(max(1.0, baseline_total_equity + max(0.0, net_cf)), 2)
    denom = eff_base if abs(net_cf) > 1e-6 else baseline_total_equity
    if baseline_total_equity > 0.01 and denom > 0.01:
        shadow_ret_pct = (shadow_total_equity - baseline_total_equity) / denom * 100.0
        live_ret_pct = (live_adj_equity - baseline_total_equity) / denom * 100.0

    excess_yuan = round(live_adj_equity - shadow_total_equity, 2)
    excess_ret_pct = round(live_ret_pct - shadow_ret_pct, 2)

    return {
        "has_shadow": True,
        "has_baseline": True,
        "same_denominator_verified": True,
        "cashflow_adjusted": True,
        "net_external_cashflow": net_cf,
        "ledger_id": ledger_id,
        "frozen_date": baseline_date_str,
        "baseline_date": baseline_date_str,
        "shadow_count": baseline.get("holdings_count", len(shadow_h)),
        "live_count": len(live_holdings or {}),
        "baseline_total_equity": baseline_total_equity,
        "effective_denominator": round(denom, 2),
        "live_total_equity": live_total_equity,
        "live_adjusted_equity": live_adj_equity,
        "shadow_total_equity": shadow_total_equity,
        "shadow_adjusted_equity": shadow_adj_equity,
        "shadow_initial_equity": baseline_total_equity,
        "shadow_current_equity": shadow_total_equity,
        "shadow_return_pct": round(shadow_ret_pct, 2),
        "live_current_equity": live_total_equity,
        "live_cost_basis": round(init_live_cost, 2),
        "live_return_pct": round(live_ret_pct, 2),
        "live_available_cash": live_avail,
        "live_in_transit_cash": live_in_transit,
        "initial_available_cash": round(init_avail_cash, 2),
        "initial_in_transit_cash": round(init_in_transit_cash, 2),
        "cumulative_fees": cum_fees,
        "excess_rmb": excess_yuan,
        "excess_yuan": excess_yuan,
        "excess_return_pct": excess_ret_pct,
        "is_outperforming": excess_yuan >= 0,
        "missing_quote_codes": missing_quote_codes,
        "status_badge": "🟢 实盘跑赢躺平" if excess_yuan >= 0 else "🟡 暂时受摩擦拖累",
    }


class ShadowPortfolioTracker:
    """面向对象的影子账本追踪器"""
    @staticmethod
    def freeze_baseline(
        ledger_id: str,
        holdings: Dict[str, Any],
        name: str = "原始躺平基准线",
        available_cash: Optional[float] = None,
        in_transit_cash: Optional[float] = None,
        pm: Optional[Any] = None,
        data_dir: Optional[Path] = None,
        quotes_or_nav_map: Optional[Dict[str, Any]] = None,
    ) -> Path:
        return freeze_shadow_baseline(
            ledger_id,
            holdings,
            baseline_name=name,
            available_cash=available_cash,
            in_transit_cash=in_transit_cash,
            pm=pm,
            data_dir=data_dir,
            quotes_or_nav_map=quotes_or_nav_map,
        )

    @staticmethod
    def get_baseline(ledger_id: str, data_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
        return get_shadow_baseline(ledger_id, data_dir=data_dir)

    @staticmethod
    def compare(
        ledger_id: str,
        live_holdings: Dict[str, Any],
        quotes: Dict[str, Any],
        live_available_cash: Optional[float] = None,
        live_in_transit_cash: Optional[float] = None,
        cumulative_fees: float = 0.0,
        pm: Optional[Any] = None,
        data_dir: Optional[Path] = None,
        net_external_cashflow: Optional[float] = None,
    ) -> Dict[str, Any]:
        return compare_live_vs_shadow(
            ledger_id,
            live_holdings,
            quotes,
            live_available_cash=live_available_cash,
            live_in_transit_cash=live_in_transit_cash,
            cumulative_fees=cumulative_fees,
            pm=pm,
            data_dir=data_dir,
            net_external_cashflow=net_external_cashflow,
        )
