# -*- coding: utf-8 -*-
"""
AGY2 批量持有天数校准服务 (v2.9.5)
==================================
独立于 portfolio_manager.py 的原子批量持有期校准模块，解决截图导入缺乏买入日期
导致的批量 7 天惩罚锁死问题。

核心不变量：
1. 严禁修改任何持仓的 shares / market_value / cost_basis / cost_price / current_nav / floating_pnl；
2. 每次写盘前必须为对应账本创建冷备快照（LedgerBackupVault.create_snapshot）；
3. 同步更新内存 PortfolioManager、SQLite (holdings + holding_batches) 与 JSON 镜像；
4. 遵循证监会自然日规范：safety_lock = (holding_days < 7)。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

_CURRENT_DIR = Path(__file__).resolve().parent
_ROOT_DIR = _CURRENT_DIR.parent if _CURRENT_DIR.name == "AGY2_FundAdvisory" else _CURRENT_DIR
for _p in (str(_CURRENT_DIR), str(_ROOT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from domain_models import HoldingBatch
from ledger_backup_vault import LedgerBackupVault
from multi_ledger_manager import MultiLedgerManager

MAX_HOLDING_DAYS = 36500


def validate_and_resolve_holding_age(
    holding_days: Optional[int] = None,
    confirm_date: Optional[str] = None,
    *,
    today: Optional[date] = None,
) -> Tuple[int, str]:
    """
    校验并解析目标持有天数与份额确认日。
    优先级：若传入非空 confirm_date，则按 YYYY-MM-DD 反推 holding_days = max(0, (today - confirm_date).days)；
    否则校验 holding_days 处于 [0, 36500] 整数区间并推导 confirm_date。
    """
    today_dt = today or datetime.now().date()

    raw_cd = str(confirm_date or "").strip()
    if raw_cd:
        try:
            parsed_dt = datetime.strptime(raw_cd[:10], "%Y-%m-%d").date()
        except ValueError as exc:
            raise ValueError(f"confirm_date 格式无效，必须为 YYYY-MM-DD: {raw_cd}") from exc
        if len(raw_cd) > 10 and raw_cd[10:11] not in ("T", " "):
            raise ValueError(f"confirm_date 格式无效，必须为 YYYY-MM-DD: {raw_cd}")
        derived_days = max(0, (today_dt - parsed_dt).days)
        if derived_days > MAX_HOLDING_DAYS:
            raise ValueError(f"由 confirm_date 推导的持有天数超出范围 (0~{MAX_HOLDING_DAYS}): {derived_days}")
        return derived_days, parsed_dt.strftime("%Y-%m-%d")

    if holding_days is None:
        raise ValueError("必须提供 holding_days 或 confirm_date")

    if isinstance(holding_days, bool):
        raise ValueError("holding_days 必须为整数，不能为布尔值")

    try:
        if isinstance(holding_days, float):
            if not holding_days.is_integer():
                raise ValueError(f"holding_days 必须为整数: {holding_days}")
            days_int = int(holding_days)
        else:
            days_int = int(holding_days)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"holding_days 必须为整数: {holding_days}") from exc

    if days_int < 0 or days_int > MAX_HOLDING_DAYS:
        raise ValueError(f"holding_days 必须在 0 ~ {MAX_HOLDING_DAYS} 之间，收到: {days_int}")

    applied_date = (today_dt - timedelta(days=days_int)).strftime("%Y-%m-%d")
    return days_int, applied_date


def compute_effective_min_holding_days(holding: Any, *, today: Optional[date] = None) -> int:
    """计算单只持仓的有效最短持有自然日（FIFO 悲观防线口径）。"""
    batches = list(getattr(holding, "batches", None) or [])
    if batches:
        vals: List[int] = []
        today_dt = today or datetime.now().date()
        for b in batches:
            raw_d = getattr(b, "holding_days", None)
            if raw_d is not None:
                vals.append(max(0, int(raw_d)))
            else:
                b_str = str(getattr(b, "buy_date", "") or "").strip()
                if b_str:
                    try:
                        b_dt = datetime.strptime(b_str[:10], "%Y-%m-%d").date()
                        vals.append(max(0, (today_dt - b_dt).days))
                        continue
                    except Exception:
                        pass
                vals.append(30)
        if vals:
            return min(vals)

    raw_h = getattr(holding, "holding_days", None)
    if raw_h is not None:
        return max(0, int(raw_h))
    return 30


def compute_ledger_holding_age_stats(holdings: Dict[str, Any]) -> Dict[str, Any]:
    """统计单个账本未满 7 天标的数与是否疑似全量占位 (<7天占比 >= 80%)。"""
    total = len(holdings or {})
    under_7d = sum(1 for h in (holdings or {}).values() if compute_effective_min_holding_days(h) < 7)
    all_placeholder = bool(total > 0 and (under_7d / total) >= 0.8)
    return {
        "total_holdings": total,
        "under_7d_count": under_7d,
        "all_under_7d_placeholder": all_placeholder,
    }


def is_live_ledger_meta(meta: Dict[str, Any]) -> bool:
    """判定是否为应参与批量实盘操作/补齐净值的实盘账本（跳过演示/沙盒/临时测试账本）。"""
    lid = str(meta.get("id") or "").strip()
    ltype = str(meta.get("type") or "live").strip().lower()
    if not lid:
        return False
    if bool(meta.get("is_ephemeral_test", False)):
        return False
    if lid == "combat_29_funds":
        return False
    if ltype in ("sandbox", "demo", "test"):
        return False
    return lid == "main_live" or lid.startswith("live_") or ltype == "live"


def select_target_ledgers(
    mlm: Any,
    *,
    ledger_id: Optional[str] = None,
    apply_all_live: bool = False,
) -> List[str]:
    """解析本次批量校准涉及的目标账本 ID 列表。"""
    if apply_all_live:
        targets: List[str] = []
        for meta in mlm.list_ledgers():
            if not is_live_ledger_meta(meta):
                continue
            lid = str(meta.get("id") or "").strip()
            try:
                pm = mlm.get_pm(lid)
                if len(getattr(pm, "holdings", None) or {}) > 0:
                    targets.append(lid)
            except Exception:
                continue
        return targets

    req_lid = str(ledger_id or "").strip() or str(mlm.get_active_ledger_id() or "").strip() or "main_live"
    if req_lid != "main_live" and not mlm.get_ledger_meta(req_lid):
        raise KeyError(f"账本不存在: {req_lid}")
    return [req_lid]


def _normalize_code_filter(fund_codes: Optional[Sequence[str]]) -> Optional[Set[str]]:
    if not fund_codes:
        return None
    out: Set[str] = set()
    for raw in fund_codes:
        c = str(raw or "").strip()
        if not c:
            continue
        if c.isdigit():
            c = c.zfill(6)
        out.add(c)
    return out or None


def bulk_update_holding_days(
    *,
    mlm: Any = None,
    ledger_id: Optional[str] = None,
    apply_all_live: bool = False,
    fund_codes: Optional[Sequence[str]] = None,
    only_under_days: Optional[int] = None,
    holding_days: Optional[int] = None,
    confirm_date: Optional[str] = None,
    create_backup: bool = True,
    today: Optional[date] = None,
) -> Dict[str, Any]:
    """
    批量校准一个或多个账本的持仓持有天数与份额确认日。
    严格守恒 shares / cost_price / cost_basis / current_nav / market_value / floating_pnl。
    """
    today_dt = today or datetime.now().date()
    applied_days, applied_confirm_date = validate_and_resolve_holding_age(
        holding_days=holding_days,
        confirm_date=confirm_date,
        today=today_dt,
    )

    if only_under_days is not None:
        if isinstance(only_under_days, bool):
            raise ValueError("only_under_days 必须为整数")
        only_under_int: Optional[int] = int(only_under_days)
        if only_under_int < 0 or only_under_int > MAX_HOLDING_DAYS + 1:
            raise ValueError(f"only_under_days 超出有效范围: {only_under_int}")
    else:
        only_under_int = None

    code_filter = _normalize_code_filter(fund_codes)
    manager = mlm if mlm is not None else MultiLedgerManager.get_instance()
    target_lids = select_target_ledgers(manager, ledger_id=ledger_id, apply_all_live=apply_all_live)

    updated_ledgers: List[str] = []
    updated_count = 0
    skipped_count = 0
    backup_created = False
    last_snapshot_id: Optional[str] = None

    for lid in target_lids:
        pm = manager.get_pm(lid)
        holdings = getattr(pm, "holdings", None) or {}
        if not holdings:
            continue

        matched_codes: List[str] = []
        skipped_here = 0

        for code, h in holdings.items():
            norm_code = str(code).strip().zfill(6) if str(code).strip().isdigit() else str(code).strip()
            if code_filter is not None and norm_code not in code_filter and code not in code_filter:
                skipped_here += 1
                continue
            if only_under_int is not None:
                eff_min = compute_effective_min_holding_days(h, today=today_dt)
                if eff_min >= only_under_int:
                    skipped_here += 1
                    continue
            matched_codes.append(code)

        skipped_count += skipped_here
        if not matched_codes:
            continue

        if create_backup:
            snap_dir = LedgerBackupVault.create_snapshot(reason=f"bulk_holding_days_{lid}")
            backup_created = True
            last_snapshot_id = snap_dir.name

        # 快照原金额/份额/成本字段，校准后严格校验零漂移
        preserved_financials: Dict[str, Tuple[float, float, float, float, float, float, float]] = {}
        for code, h in holdings.items():
            preserved_financials[code] = (
                float(getattr(h, "shares", 0.0)),
                float(getattr(h, "cost_price", 1.0)),
                float(getattr(h, "cost_basis", 0.0)),
                float(getattr(h, "current_nav", 1.0)),
                float(getattr(h, "market_value", 0.0)),
                float(getattr(h, "floating_pnl", 0.0)),
                float(getattr(h, "floating_pnl_pct", 0.0)),
            )

        is_locked = applied_days < 7
        for code in matched_codes:
            h = holdings[code]
            h.first_buy_date = applied_confirm_date
            batches = list(getattr(h, "batches", None) or [])
            if not batches:
                h.batches = [
                    HoldingBatch(
                        batch_id=f"B_CAL_{code}_001",
                        buy_date=applied_confirm_date,
                        shares=float(getattr(h, "shares", 0.0)),
                        cost_nav=float(getattr(h, "cost_price", 1.0)),
                        fee=0.0,
                        holding_days=applied_days,
                        safety_lock=is_locked,
                        notes=f"批量持有期校准 ({applied_days}天)",
                    )
                ]
            else:
                for b in batches:
                    b.buy_date = applied_confirm_date
                    b.holding_days = applied_days
                    b.safety_lock = is_locked

        # 若 baseline_date 晚于 today_dt，避免 _recalculate_totals 把 calc_days 算歪；
        # 正常情况下 baseline_date <= today_dt，save_state() 会同步落盘 SQLite (holdings + holding_batches) 与 JSON 镜像
        pm.save_state(record_snapshot=True)

        # 精确回写保护：防止浮点微差改动原始 shares/cost_basis/market_value/floating_pnl
        needs_resave = False
        for code, snap_fin in preserved_financials.items():
            h = holdings.get(code)
            if h is None:
                continue
            orig_sh, orig_cp, orig_cb, orig_nav, orig_mv, orig_pnl, orig_pnl_pct = snap_fin
            if (
                abs(float(h.shares) - orig_sh) > 1e-9
                or abs(float(h.cost_basis) - orig_cb) > 1e-9
                or abs(float(h.market_value) - orig_mv) > 1e-9
                or abs(float(h.floating_pnl) - orig_pnl) > 1e-9
            ):
                h.shares = orig_sh
                h.cost_price = orig_cp
                h.cost_basis = orig_cb
                h.current_nav = orig_nav
                h.market_value = orig_mv
                h.floating_pnl = orig_pnl
                h.floating_pnl_pct = orig_pnl_pct
                needs_resave = True
        if needs_resave:
            # 直接写入精确状态，避免二次重算误差
            state_dict = pm._export_state_dict()
            try:
                conn = pm._get_db_connection()
                cur = conn.cursor()
                for code, h in holdings.items():
                    cur.execute(
                        """
                        UPDATE holdings
                        SET shares=?, cost_price=?, current_nav=?, market_value=?, cost_basis=?,
                            floating_pnl=?, floating_pnl_pct=?, first_buy_date=?
                        WHERE fund_code=?
                        """,
                        (
                            h.shares, h.cost_price, h.current_nav, h.market_value,
                            h.cost_basis, h.floating_pnl, h.floating_pnl_pct,
                            h.first_buy_date, code,
                        ),
                    )
                conn.commit()
                conn.close()
            except Exception:
                pass
            if not getattr(pm, "_is_memory", False):
                try:
                    import json as _json
                    with open(pm.ledger_json_path, "w", encoding="utf-8") as f:
                        _json.dump(state_dict, f, ensure_ascii=False, indent=2)
                except Exception:
                    pass

        updated_ledgers.append(lid)
        updated_count += len(matched_codes)

    return {
        "status": "ok",
        "updated_ledgers": updated_ledgers,
        "updated_count": updated_count,
        "skipped_count": skipped_count,
        "applied_holding_days": applied_days,
        "applied_confirm_date": applied_confirm_date,
        "backup_created": backup_created,
        "undo_snapshot_id": last_snapshot_id,
    }
