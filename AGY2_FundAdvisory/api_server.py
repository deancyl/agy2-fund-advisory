# -*- coding: utf-8 -*-
"""
AGY2 Cross-Platform Local API Server (v5.13-G33)
为 Windows 电脑版 (Tauri + React .exe) 与 Android 手机版 (Capacitor/React .apk)
提供统一、纯净、零 HTML 与零 Emoji 污染的 REST JSON 数据底座。
"""

import base64
from contextlib import asynccontextmanager
import ipaddress
import logging
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
import anyio
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

CURRENT_DIR = Path(__file__).resolve().parent
ROOT_DIR = CURRENT_DIR if (CURRENT_DIR / "AGY2_FundAdvisory").exists() else CURRENT_DIR.parent
AGY2_DIR = CURRENT_DIR if CURRENT_DIR.name == "AGY2_FundAdvisory" else (ROOT_DIR / "AGY2_FundAdvisory")

for p in [str(AGY2_DIR), str(ROOT_DIR)]:
    if p not in sys.path:
        sys.path.insert(0, p)

import runtime_paths
from multi_ledger_manager import MultiLedgerManager
from strategy_bridge import StrategyBridge
from portfolio_manager import (
    CORE_STRATEGY_POOL,
    fetch_realtime_index_quote,
    prefetch_batch_fund_quotes,
    HoldingItem,
)
from advisory_engine import ActiveRiskSentry, compute_ten_dimension_votes
import sector_watchlist
import cashflow_planner
import execution_tracker
import shadow_portfolio_tracker
import data_resilience_guard
import forward_audit_logger
import valuation_calibration
from ledger_backup_vault import LedgerBackupVault
from rebalance_grouping import group_rebalance_orders_by_intent, load_daily_checkin, save_daily_checkin
import holding_age_service

logger = logging.getLogger("agy2.api")
_LEDGER_WRITE_LOCK = threading.RLock()

_EXTRA_CORS_ORIGINS = [
    o.strip() for o in os.environ.get("AGY2_CORS_ORIGINS", "").split(",") if o.strip()
]
_ALLOWED_CORS_ORIGINS = [
    "http://localhost",
    "https://localhost",
    "http://127.0.0.1",
    "http://localhost:3000",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:1420",
    "http://localhost:8501",
    "http://127.0.0.1:8501",
    "http://localhost:8585",
    "http://127.0.0.1:8585",
    "tauri://localhost",
    "http://tauri.localhost",
    "https://tauri.localhost",
    "capacitor://localhost",
] + _EXTRA_CORS_ORIGINS

_C_SHARE_MAP_LOCK = threading.Lock()
_C_SHARE_MAP_CACHE: Optional[Dict[str, Dict[str, str]]] = None

_UNIVERSE_COMPARISON_META: Dict[str, Dict[str, Any]] = {
    "index_only": {
        "label": "低费指数核心",
        "tagline": "低费透明 · 零风格漂移 · 适合多数场外投资者长期拿稳",
        "pros": "运作费率低（0.15%~0.60%）、无经理离职/风格漂移风险、跨周期回撤更可控",
        "cons": "难赚极端个股超额；场外美股/海外被动指数受外汇额度常有限购",
        "recommended": True,
    },
    "full_market": {
        "label": "全市场含主动",
        "tagline": "含绩优主动权益与固收+ · 搏结构市超额与更宽海外额度",
        "pros": "可纳入长跑主动基金、固收+及高限额大厂主动全球 QDII，震荡结构市弹性更强",
        "cons": "年运作费率偏高（1.2%~1.5%），存在基金经理风格漂移或阶段性跑输指数风险",
        "recommended": False,
    },
}


def _normalize_base_fund_name_for_share(name: str) -> str:
    s = re.sub(r"\s+", "", str(name or ""))
    # 剥离尾部分类后缀（兼容 QDII 常见的 A人民币/C人民币/人民币A/人民币C/A(人民币)/C(人民币) 及 A类/C类/A份额）
    s = re.sub(
        r"(?:人民币[A-Z](?:类|份额)?|[（(]?[A-Z]类?[）)]?[（(]?人民币[）)]?|[（(][A-Z]类?[）)]|[A-Z](?:类|份额)?)$",
        "",
        s,
        flags=re.IGNORECASE,
    )
    return s.strip()


def _infer_share_class_from_name(name: str, explicit: Optional[str] = None) -> str:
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


def _lookup_c_share_sibling(code: str, fund_name: str) -> Optional[Dict[str, str]]:
    """从公开 fund_catalog.parquet 检索同基金对应的无锁定期场外 C 类份额代码（用于 ≤12 个月短期省费提示）。"""
    global _C_SHARE_MAP_CACHE
    with _C_SHARE_MAP_LOCK:
        if _C_SHARE_MAP_CACHE is None:
            idx_map: Dict[str, Dict[str, str]] = {}
            try:
                import pandas as pd
                from market_lakehouse import is_lockup_or_banned_fund

                cat_path = runtime_paths.get_data_dir() / "master" / "fund_catalog.parquet"
                if cat_path.exists():
                    df_cat = pd.read_parquet(cat_path)
                    code_col = next((c for c in ("基金代码", "symbol", "fund_code") if c in df_cat.columns), None)
                    name_col = next((c for c in ("基金简称", "name", "fund_name") if c in df_cat.columns), None)
                    if code_col and name_col:
                        for raw_c, raw_n in zip(df_cat[code_col], df_cat[name_col]):
                            fn = str(raw_n or "").strip()
                            if not re.search(r"(?:[（(]C类?[）)]|C(?:类|份额)?)$", fn):
                                continue
                            fc = str(raw_c or "").strip().zfill(6)
                            if is_lockup_or_banned_fund(fn, fc):
                                continue
                            base_n = _normalize_base_fund_name_for_share(fn)
                            if base_n and base_n not in idx_map:
                                idx_map[base_n] = {"code": fc, "name": fn}
            except Exception:
                idx_map = {}
            _C_SHARE_MAP_CACHE = idx_map
        cmap = _C_SHARE_MAP_CACHE

    base_q = _normalize_base_fund_name_for_share(fund_name)
    if not base_q:
        return None
    hit = cmap.get(base_q)
    if hit and hit["code"] != str(code).strip().zfill(6):
        return hit
    return None


def _record_daily_forward_audit_snapshot(pm: Any = None, snap: Optional[Dict[str, Any]] = None) -> bool:
    """每日幂等冻结一次前瞻实盘裁决快照（仅在 A 股交易日落盘，同日最多 1 条，严禁空权重/0点位脏行）。"""
    try:
        import forward_audit_logger
        from market_lakehouse import load_elite_lakehouse

        # 接入真实交易日历：非交易日（周末/法定节假日）直接跳过，杜绝节假日写入脏行
        today_str = datetime.now().strftime("%Y-%m-%d")
        try:
            from trading_calendar import CalendarParser
            cp = CalendarParser()
            tc = cp.total_count() if callable(getattr(cp, "total_count", None)) else int(getattr(cp, "total_count", 0) or 0)
            if tc > 0:
                td_today = cp.get_trade_days(today_str, today_str)
                if not td_today:
                    return False
        except Exception:
            if datetime.now().weekday() >= 5:
                return False

        cur_snap = snap if snap is not None else StrategyBridge.get_latest_market_snapshot(force_reload=False)
        regime = str((cur_snap or {}).get("market_state_code") or (cur_snap or {}).get("market_state") or "NEUTRAL")
        hs300_pt = float(
            (cur_snap or {}).get("c300_price")
            or (cur_snap or {}).get("point")
            or (cur_snap or {}).get("hs300_close")
            or (cur_snap or {}).get("hs300_point")
            or 0.0
        )
        if hs300_pt <= 0.0:
            try:
                q_300 = fetch_realtime_index_quote("sh000300", use_cache=True) or {}
                hs300_pt = float(
                    q_300.get("point")
                    or q_300.get("c300_price")
                    or q_300.get("price")
                    or q_300.get("close")
                    or 0.0
                )
            except Exception:
                hs300_pt = 0.0

        # 优先采用最近一次已缓存求解权重，其次取当前活跃账本持仓权重（同时兼容 FundHolding 对象与 dict 结构）
        target_w: Dict[str, float] = {}
        try:
            from goal_driven_selector import _SOLVER_CACHE, _SOLVER_CACHE_LOCK
            with _SOLVER_CACHE_LOCK:
                if _SOLVER_CACHE:
                    latest_item = max(_SOLVER_CACHE.values(), key=lambda x: x[0])
                    target_w = dict((latest_item[1] or {}).get("final_weights") or {})
        except Exception:
            pass
        if not target_w and pm is not None:
            holdings = getattr(pm, "holdings", {}) or {}
            mv_map: Dict[str, float] = {}
            for k, v in holdings.items():
                mv_val = float(
                    v.get("market_value", 0.0) if isinstance(v, dict) else getattr(v, "market_value", 0.0)
                )
                if mv_val > 0.0:
                    mv_map[str(k).strip().zfill(6)] = mv_val
            tot_mv = sum(mv_map.values())
            if tot_mv > 0.0:
                target_w = {c: round(mv / tot_mv, 4) for c, mv in mv_map.items()}

        if not target_w or hs300_pt <= 0.0:
            return False

        nav_map: Dict[str, float] = {}
        try:
            nav_df, _, _ = load_elite_lakehouse()
            if nav_df is not None and not nav_df.empty:
                for c in target_w:
                    if c in nav_df.columns:
                        s = nav_df[c].dropna()
                        if not s.empty:
                            nav_map[c] = round(float(s.iloc[-1]), 4)
        except Exception:
            pass

        action_txt = _arbitrate_market_verdict(cur_snap or {}).get("short_label", "NORMAL")
        return bool(
            forward_audit_logger.record_daily_verdict_if_needed(
                regime=regime,
                target_weights=target_w,
                fund_nav_map=nav_map,
                hs300_point=hs300_pt,
                action_summary=action_txt,
            )
        )
    except Exception:
        return False


def _warmup_engine_background() -> None:
    """后台异步预热引擎快照、活跃持仓批量行情与每日幂等前瞻实盘审计快照，避免首个客户端请求承受冷启动阻塞"""
    try:
        mlm = MultiLedgerManager.get_instance()
        lid = mlm.get_active_ledger_id() or "combat_29_funds"
        pm = mlm.get_pm(lid)
        snap = StrategyBridge.get_latest_market_snapshot(force_reload=False)
        codes = list((getattr(pm, "holdings", {}) or {}).keys())
        if codes:
            prefetch_batch_fund_quotes(codes)
        with ThreadPoolExecutor(max_workers=3) as pool:
            for sym in ("sh000300", "sh000688", "sh000922"):
                pool.submit(fetch_realtime_index_quote, sym, True)
        _record_daily_forward_audit_snapshot(pm=pm, snap=snap)
    except Exception:
        pass


_BRIEFING_SCHEDULER: Optional[Any] = None
_BRIEFING_SCHEDULER_LOCK = threading.Lock()


def _resolve_active_ledger_id_safe() -> str:
    try:
        mlm = MultiLedgerManager.get_instance()
        return str(mlm.get_active_ledger_id() or "main_live")
    except Exception:
        return "main_live"


def _generate_live_slot_briefing(
    slot: str,
    ledger_id: Optional[str] = None,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    from briefing_engine import generate_slot_briefing, load_daily_archive, _now_cst
    from data_loader import fetch_market_turnover_and_sentiment
    from market_lakehouse import load_elite_lakehouse
    from phase2_workflow_engine import build_cutoff_quick_brief, evaluate_holding_take_profit_radar

    _, lid, pm, snap = _get_active_context(ledger_id)
    today_s = _now_cst().strftime("%Y-%m-%d")
    if not force_refresh:
        arch = load_daily_archive(today_s)
        existing = (((arch.get("ledgers") or {}).get(lid) or {}).get("slots") or {}).get(slot)
        if isinstance(existing, dict) and existing.get("data_quality") != "degraded_offline":
            return existing

    holdings = getattr(pm, "holdings", {}) or {}
    verdict = _arbitrate_market_verdict(snap)

    index_quotes: Dict[str, Any] = {}
    turnover_info: Optional[Dict[str, Any]] = None
    holding_quotes: Optional[Dict[str, Any]] = None
    cutoff_brief: Optional[Dict[str, Any]] = None

    if slot in ("midday", "pre_close"):
        codes = [str(c).strip().zfill(6) for c in holdings.keys()]
        with ThreadPoolExecutor(max_workers=5) as pool:
            f_q = pool.submit(prefetch_batch_fund_quotes, codes) if codes else None
            f_idx = {
                sym: pool.submit(fetch_realtime_index_quote, sym, True)
                for sym in ("sh000300", "sh000688", "sh000922")
            }
            f_turn = pool.submit(fetch_market_turnover_and_sentiment) if slot == "midday" else None
            if f_q is not None:
                try:
                    holding_quotes = f_q.result() or {}
                except Exception:
                    holding_quotes = {}
            for sym, fut in f_idx.items():
                try:
                    index_quotes[sym] = fut.result() or {}
                except Exception:
                    index_quotes[sym] = {}
            if f_turn is not None:
                try:
                    turnover_info = f_turn.result()
                except Exception:
                    turnover_info = None

    if slot == "pre_close":
        nav_df_tp, _, _ = load_elite_lakehouse()
        tp_map = evaluate_holding_take_profit_radar(holdings, nav_matrix=nav_df_tp, ledger_id=lid)
        h_rows = [
            {
                "fund_code": str(code).strip().zfill(6),
                "fund_name": str(getattr(h, "fund_name", code)),
                "take_profit": tp_map.get(str(code).strip().zfill(6), {}),
            }
            for code, h in holdings.items()
        ]
        reb_summary: Optional[Dict[str, Any]] = None
        try:
            if holdings:
                reb_summary = api_v1_rebalance(ledger_id=lid)
        except Exception:
            reb_summary = None
        cutoff_brief = build_cutoff_quick_brief(
            holdings_rows=h_rows,
            rebalance_summary=reb_summary,
            market_verdict=verdict,
        )

    card = generate_slot_briefing(
        slot=slot,
        ledger_id=lid,
        holdings=holdings,
        market_verdict=verdict,
        index_quotes=index_quotes,
        turnover_info=turnover_info,
        holding_quotes=holding_quotes,
        cutoff_brief=cutoff_brief,
    )
    sched = _get_briefing_scheduler(auto_start=False)
    if sched is not None:
        sched.notify_new_briefing()
    return card


def _get_briefing_scheduler(auto_start: bool = False):
    global _BRIEFING_SCHEDULER
    with _BRIEFING_SCHEDULER_LOCK:
        if _BRIEFING_SCHEDULER is None:
            from briefing_scheduler import BriefingScheduler
            _BRIEFING_SCHEDULER = BriefingScheduler(
                generator_fn=lambda slot: _generate_live_slot_briefing(slot, ledger_id=None, force_refresh=True),
                active_ledger_fn=_resolve_active_ledger_id_safe,
            )
        if auto_start:
            _BRIEFING_SCHEDULER.start()
        return _BRIEFING_SCHEDULER


@asynccontextmanager
async def _lifespan(app_inst: FastAPI):
    try:
        runtime_paths.bootstrap_public_seeds()
    except Exception as exc:
        logger.warning("启动种子自举异常（已跳过）: %s", exc)
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        threading.Thread(target=_warmup_engine_background, name="agy2-api-warmup", daemon=True).start()
    sched = None
    if os.environ.get("AGY2_DISABLE_BRIEFING_SCHEDULER", "").strip() != "1" and not os.environ.get("PYTEST_CURRENT_TEST"):
        try:
            sched = _get_briefing_scheduler(auto_start=True)
        except Exception as exc:
            logger.warning("简报调度器启动异常（已跳过）: %s", exc)
    try:
        yield
    finally:
        if sched is not None:
            try:
                sched.stop(timeout=2.0)
            except Exception:
                pass


# 模块加载时也幂等执行一次种子自举（保障非 lifespan 测试或单测挂载空 AGY2_DATA_DIR 时立即可用）
try:
    runtime_paths.bootstrap_public_seeds()
except Exception:
    pass


app = FastAPI(title="AGY2-FundAdvisory Local Quant API", version="2.9.8", lifespan=_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_CORS_ORIGINS,
    allow_origin_regex=r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$",
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-AGY2-Client", "X-AGY2-Token"],
)


def _get_required_auth_token() -> str:
    return os.environ.get("AGY2_AUTH_TOKEN", "").strip()


_ALLOWED_LOCAL_HOST_RE = re.compile(r"^(localhost|127\.0\.0\.1|\[::1\]|testserver)(:\d+)?$", re.IGNORECASE)
_ALLOWED_LAN_SUFFIX_RE = re.compile(r"^[a-z0-9-]+\.(?:local|lan)$", re.IGNORECASE)


def _is_private_lan_host(hostname: str) -> bool:
    if _ALLOWED_LAN_SUFFIX_RE.match(hostname):
        return True
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return ip.version == 4 and (ip.is_private and not ip.is_loopback and not ip.is_unspecified)


def _extract_host_without_port(host_hdr: str) -> str:
    raw = str(host_hdr or "").strip()
    if not raw:
        return ""
    if raw.startswith("["):
        end = raw.find("]")
        return raw[: end + 1].lower() if end > 0 else raw.lower()
    return raw.split(":", 1)[0].strip().lower()


def _is_allowed_host_header(host_hdr: str) -> bool:
    if not host_hdr or _ALLOWED_LOCAL_HOST_RE.match(host_hdr):
        return True
    extra_raw = os.environ.get("AGY2_ALLOWED_HOSTS", "").strip()
    if not extra_raw:
        return False
    hostname = _extract_host_without_port(host_hdr)
    if not hostname:
        return False
    for token in (item.strip().lower() for item in extra_raw.split(",") if item.strip()):
        if token == "*":
            # 拒绝裸通配 "*"，防止公网/服务器部署彻底关闭 DNS-Rebinding 防御
            continue
        if token in ("lan", "private") and _is_private_lan_host(hostname):
            return True
        if token.startswith("*.") and hostname.endswith(token[1:]) and len(hostname) > len(token) - 1:
            return True
        if hostname == _extract_host_without_port(token):
            return True
    return False


@app.middleware("http")
async def _local_security_middleware(request: Request, call_next):
    import hmac
    from fastapi.responses import JSONResponse

    # 1. DNS-Rebinding 防御：默认仅接受本机回环 Host 头；Docker/NAS 可通过 AGY2_ALLOWED_HOSTS=LAN 或域名放行
    host_hdr = str(request.headers.get("host") or "").strip()
    if host_hdr and not _is_allowed_host_header(host_hdr):
        return JSONResponse(status_code=403, content={"detail": "Forbidden Host header"})

    # 2. 桌面端每次启动随机 Token 鉴权（AGY2_AUTH_TOKEN 存在时激活，放行健康探针与静态首页）
    expected_token = _get_required_auth_token()
    path = request.url.path or "/"
    if expected_token and request.method != "OPTIONS" and path.startswith("/api/"):
        if path not in ("/api/v1/health", "/api/health"):
            provided = str(request.headers.get("x-agy2-token") or "").strip()
            if not provided:
                auth_hdr = str(request.headers.get("authorization") or "").strip()
                if auth_hdr.lower().startswith("bearer "):
                    provided = auth_hdr[7:].strip()
            if not provided or not hmac.compare_digest(provided, expected_token):
                return JSONResponse(status_code=401, content={"detail": "Unauthorized local API request"})

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    return response

_OVERVIEW_CACHE: Dict[str, Any] = {}
_OVERVIEW_CACHE_LOCK = threading.Lock()
_OVERVIEW_TTL_SEC = 30.0
_BACKTEST_CURVES_CACHE: Dict[str, Any] = {}
_BACKTEST_CURVES_LOCK = threading.Lock()


def _invalidate_overview_cache(lid: Optional[str] = None) -> None:
    with _OVERVIEW_CACHE_LOCK:
        if lid:
            _OVERVIEW_CACHE.pop(lid, None)
        else:
            _OVERVIEW_CACHE.clear()


def _detect_c_replace_code(lid: str, holdings: Dict[str, Any]) -> Optional[str]:
    """动态识别当前账本中满 30 天且可零费率 C 转 A 的标的，消除 combat_29_funds 硬编码。"""
    if lid == "combat_29_funds":
        return "011613"
    h = (holdings or {}).get("011613")
    if h is not None:
        days = int(getattr(h, "holding_days", 0) or 0)
        mv = float(getattr(h, "market_value", 0.0) or 0.0)
        if days >= 30 and mv >= 200.0:
            return "011613"
    return None

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]")


def _clean_text(val: Any) -> str:
    s = str(val or "")
    s = _HTML_TAG_RE.sub("", s)
    s = _EMOJI_RE.sub("", s)
    s = re.sub(r"[ \t\r\f\v]{2,}", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _sanitize_v1_payload(obj: Any) -> Any:
    """递归剥离 HTML 标签与 Unicode Emoji，保证 /api/v1/* 返回纯净结构化 JSON。"""
    if isinstance(obj, str):
        return _clean_text(obj)
    if isinstance(obj, list):
        return [_sanitize_v1_payload(x) for x in obj]
    if isinstance(obj, tuple):
        return [_sanitize_v1_payload(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k): _sanitize_v1_payload(v) for k, v in obj.items()}
    return obj


def _get_active_context(ledger_id: Optional[str] = None):
    mlm = MultiLedgerManager.get_instance()
    lid = ledger_id or mlm.get_active_ledger_id() or "combat_29_funds"
    try:
        pm = mlm.get_pm(lid)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"账本未找到: {lid}")
    snap = StrategyBridge.get_latest_market_snapshot(force_reload=False)
    return mlm, lid, pm, snap


def _target_weights_for_ledger(
    lid: str,
    snap: Dict[str, Any],
    pm: Optional[Any] = None,
    tier: str = "C3",
) -> Dict[str, float]:
    rx = StrategyBridge.get_combat_29_vs_reconstructed_6_preset() if lid == "combat_29_funds" else {}
    if rx and rx.get("reconstructed_6_weights"):
        return dict(rx["reconstructed_6_weights"])

    # 个人自定义账本的「稳健低换手」模式：以用户现有核心持仓 (>=¥200) 为主锚，
    # 仅按单基集中度上限(28%)与档位权益上限做平滑裁剪，严禁无理由要求用户卖光全部老基金！
    holdings = getattr(pm, "holdings", None) if pm is not None else None
    avail_cash = float(getattr(pm, "available_cash", 0.0) or 0.0) if pm is not None else 0.0
    if isinstance(holdings, dict) and holdings:
        core_rows = []
        tot_eq = avail_cash
        for code, h in holdings.items():
            mv = float(getattr(h, "market_value", 0.0) or 0.0)
            if mv <= 0.01:
                continue
            tot_eq += mv
            h_days_raw = getattr(h, "holding_days", None)
            h_days = int(h_days_raw) if h_days_raw is not None else 30
            if mv < 200.0 and h_days >= 7:
                continue
            fname = str(getattr(h, "fund_name", code) or code)
            cat_label = ""
            if pm is not None and hasattr(pm, "classify_fund_asset_class"):
                try:
                    cat_label = str(pm.classify_fund_asset_class(code, fname) or "")
                except Exception:
                    cat_label = ""
            if cat_label == "纯债固收" or (not cat_label and any(k in fname for k in ("债", "纯债", "短债", "利率", "信用", "裕祥", "裕丰", "同业存单")) and "可转债" not in fname):
                is_bond = True
                is_gold = False
                eq_weight = 0.0
            elif cat_label == "黄金对冲" or (not cat_label and any(k in fname for k in ("黄金", "贵金属"))):
                is_bond = False
                is_gold = True
                eq_weight = 0.0
            elif cat_label == "固收+/稳健FOF":
                is_bond = False
                is_gold = False
                eq_weight = 0.25
            else:
                is_bond = False
                is_gold = False
                eq_weight = 1.0
            has_lock = bool(re.search(r"持有|定开", fname))
            is_c_share = _infer_share_class(fname, getattr(h, "share_class", None)) == "C"
            is_overseas = bool(
                any(
                    k in fname.upper()
                    for k in ("QDII", "纳斯达克", "纳指", "标普", "海外", "美国", "全球", "日经", "德国", "亚太", "新兴市场", "恒生", "港股")
                )
                or (pm is not None and hasattr(pm, "is_qdii_fund") and pm.is_qdii_fund(code, fname))
            )
            core_rows.append((str(code).strip().zfill(6), mv, is_bond, is_gold, eq_weight, has_lock, is_c_share, is_overseas))
        if core_rows and tot_eq > 100.0:
            tier_u = str(tier or "C3").upper()
            eq_cap = {"C1": 0.25, "C2": 0.45, "C3": 0.65, "C4": 0.80, "C5": 0.95}.get(tier_u, 0.65)
            tot_core_mv = sum(r[1] for r in core_rows)
            overseas_core_mv = sum(r[1] for r in core_rows if r[7])
            bond_core_mv = sum(r[1] for r in core_rows if r[2])
            is_pure_overseas_mandate = (
                tot_core_mv > 0.0
                and (overseas_core_mv / tot_core_mv) >= 0.70
                and (bond_core_mv / tot_core_mv) <= 0.05
            )
            effective_eq_cap = 0.95 if (tier_u in ("C4", "C5") and is_pure_overseas_mandate) else eq_cap
            tier_single_cap = {"C1": 0.25, "C2": 0.28, "C3": 0.30, "C4": 0.35, "C5": 0.40}.get(tier_u, 0.30)
            single_cap = tier_single_cap if len(core_rows) >= 3 else (0.50 if (len(core_rows) == 2 and tier_u in ("C4", "C5") and is_pure_overseas_mandate) else (0.45 if len(core_rows) == 2 else 1.0))
            tw: Dict[str, float] = {}
            trimmed_single_excess = 0.0
            for c, mv, is_bond, is_gold, eq_weight, _, _, _ in core_rows:
                w = mv / tot_eq
                if (not is_bond) and (eq_weight >= 0.5) and w > single_cap + 0.03:
                    trimmed_single_excess += (w - single_cap)
                    w = single_cap
                tw[c] = w

            # 高弹性档位(C4/C5)或当前权益未超上限时，先将单基超配释放的权重在账户内其他未超配存量标的间均衡再分配，
            # 避免对海外/AI/激进专户无条件强灌国内债基
            if trimmed_single_excess > 0.005:
                cur_eq_after_single = sum(tw[c] * eq_weight for c, _, _, _, eq_weight, _, _, _ in core_rows)
                eq_headroom = max(0.0, effective_eq_cap - cur_eq_after_single)
                internal_budget = trimmed_single_excess if tier_u in ("C4", "C5") else min(trimmed_single_excess, eq_headroom)
                if internal_budget > 0.005:
                    receivers = [
                        (c, max(0.0, single_cap - tw[c]), eq_weight)
                        for c, _, is_bond, _, eq_weight, _, _, _ in core_rows
                        if (not is_bond) and (eq_weight >= 0.5) and tw[c] < single_cap - 1e-4
                    ]
                    total_cap_room = sum(r[1] for r in receivers)
                    if total_cap_room > 1e-4:
                        alloc_pool = min(internal_budget, total_cap_room)
                        if tier_u not in ("C4", "C5"):
                            alloc_pool = min(alloc_pool, eq_headroom)
                        for rc, room, _ in receivers:
                            tw[rc] = tw[rc] + alloc_pool * (room / total_cap_room)

            eq_sum = sum(tw[c] * eq_weight for c, _, _, _, eq_weight, _, _, _ in core_rows)
            if eq_sum > effective_eq_cap + 0.05:
                scale = effective_eq_cap / eq_sum
                for c, _, _, _, eq_weight, _, _, _ in core_rows:
                    if eq_weight >= 0.5:
                        tw[c] = tw[c] * scale

            rem = max(0.0, 1.0 - sum(tw.values()))
            if rem > 0.02 and not (tier_u in ("C4", "C5") and is_pure_overseas_mandate):
                unlocked_a_bonds = [
                    c for c, _, is_bond, _, _, has_lock, is_c, _ in core_rows
                    if is_bond and not has_lock and not is_c
                ]
                unlocked_bonds = [
                    c for c, _, is_bond, _, _, has_lock, _, _ in core_rows
                    if is_bond and not has_lock
                ]
                bond_alloc = StrategyBridge.select_diversified_bond_anchors(
                    tier=tier_u,
                    rem_weight=rem,
                    existing_bond_codes=unlocked_a_bonds or unlocked_bonds,
                )
                for b_code, b_w in bond_alloc.items():
                    tw[b_code] = tw.get(b_code, 0.0) + b_w
            s_tw = sum(tw.values())
            if s_tw > 0:
                return {k: round(v / s_tw, 4) for k, v in tw.items() if v > 0.001}

    return dict(StrategyBridge.compute_dynamic_tier_weights(tier or "C3", snap).get("weights", {}))


def _compute_executable_post_weights(
    holdings: Dict[str, Any],
    items: List[Dict[str, Any]],
    fallback_weights: Dict[str, float],
) -> Tuple[Dict[str, float], str]:
    """根据当前持仓市值与资金闭环裁剪后的实际可执行订单，推算调仓落地后的真实组合权重。"""
    post_mv: Dict[str, float] = {}
    for code, h in (holdings or {}).items():
        c = str(code).strip().zfill(6)
        mv = float(getattr(h, "market_value", 0.0) or 0.0)
        if mv > 1e-4:
            post_mv[c] = post_mv.get(c, 0.0) + mv

    for it in (items or []):
        d_amt = float(it.get("diff_amount") or 0.0)
        if abs(d_amt) <= 1e-4:
            continue
        c = str(it.get("fund_code") or it.get("code") or "").strip().zfill(6)
        if not c:
            continue
        post_mv[c] = max(0.0, post_mv.get(c, 0.0) + d_amt)

    clean_mv = {c: v for c, v in post_mv.items() if v > 1e-4}
    tot = sum(clean_mv.values())
    if tot > 1e-4:
        return ({c: round(v / tot, 4) for c, v in clean_mv.items()}, "executable_orders")
    return (dict(fallback_weights or {}), "ideal_target")


def _build_maintenance_only_target_weights(
    holdings: Dict[str, Any],
    avail_cash: float,
    pm: Optional[Any],
    fallback_tw: Dict[str, float],
) -> Dict[str, float]:
    """效用门控触发时的低摩擦维护目标：保留现有核心持仓权重不动，仅清扫 <¥200 且满7天尾仓并归拢至主锚。"""
    tot_mv = sum(float(getattr(h, "market_value", 0.0) or 0.0) for h in (holdings or {}).values())
    tot_eq = tot_mv + max(0.0, float(avail_cash or 0.0))
    if tot_eq <= 1e-4:
        return dict(fallback_tw or {})
    tw_m: Dict[str, float] = {}
    swept_mv = 0.0
    for code, h in (holdings or {}).items():
        c = str(code).strip().zfill(6)
        mv = float(getattr(h, "market_value", 0.0) or 0.0)
        if mv <= 0.01:
            continue
        h_days_raw = getattr(h, "holding_days", None)
        h_days = int(h_days_raw) if h_days_raw is not None else 30
        if mv < 200.0 and h_days >= 7:
            swept_mv += mv
            continue
        tw_m[c] = mv / tot_eq
    if swept_mv > 0.01 and tw_m:
        # 优先将尾仓回收资金归拢至组合内已有非锁定期债基或最大持仓，零新增陌生标的
        anchor = None
        for c in tw_m:
            h_obj = (holdings or {}).get(c)
            fn = str(getattr(h_obj, "fund_name", c) or c)
            if any(k in fn for k in ("债", "纯债", "短债", "同业存单")) and "可转债" not in fn and not re.search(r"持有|定开", fn):
                anchor = c
                break
        if not anchor:
            anchor = max(tw_m.keys(), key=lambda x: tw_m[x])
        tw_m[anchor] = tw_m.get(anchor, 0.0) + (swept_mv / tot_eq)
    s = sum(tw_m.values())
    if s > 1e-4:
        return {k: round(v / s, 4) for k, v in tw_m.items() if v > 0.001}
    return dict(fallback_tw or {})


def _classify_goal_comparison_verdict(
    hit_delta: float,
    p05_delta: float,
    utility_gate_triggered: bool = False,
) -> str:
    if utility_gate_triggered:
        return "maintenance_only"
    if abs(hit_delta) < 0.1 and abs(p05_delta) < 0.1:
        return "neutral"
    if hit_delta >= 0.0 and p05_delta >= -0.2:
        return "improved"
    if hit_delta > 0.5:
        return "improved"
    if hit_delta < 0.0 and p05_delta > 0.0:
        return "risk_tradeoff"
    if hit_delta < 0.0 and p05_delta <= 0.0:
        return "degraded"
    return "neutral"


def _resolve_core_anchor_code(lid: str, target_weights: Optional[Dict[str, float]] = None) -> str:
    """解析尾仓归拢主锚：combat_29_funds 兼容 002351，其余账本优先复用目标纯债/中短债锚点，严禁硬编码单一二级债基。"""
    if lid == "combat_29_funds":
        return "002351"
    tw = target_weights or {}
    for cand in StrategyBridge._SHORT_MED_BOND_POOL + StrategyBridge._PURE_RATE_BOND_POOL:
        if cand in tw:
            return cand
    return StrategyBridge.select_primary_bond_anchor()


def _resolve_ledger_default_tier(lid: str, mlm: Optional[Any] = None, fallback: str = "C3") -> str:
    """只读查询账本默认风险档位，未配置时回退 fallback。"""
    try:
        mgr = mlm or MultiLedgerManager.get_instance()
        meta = next((x for x in (mgr.list_ledgers() or []) if x.get("id") == lid), {})
        t = str(meta.get("default_tier") or "").upper().strip()
        if t in _RISK_TIER_META:
            return t
    except Exception:
        pass
    return fallback


def _infer_share_class(fund_name: str, share_class: Optional[str] = None) -> str:
    sc = str(share_class or "").strip().upper()
    if sc in ("A", "C", "E", "I"):
        return sc
    fn = str(fund_name or "").strip().upper()
    if fn.endswith("C") or "C类" in fn or "(C)" in fn or "（C）" in fn:
        return "C"
    return "A"


def _humanize_backup_reason(reason: str) -> str:
    r = str(reason or "").strip()
    if not r:
        return "自动冷备快照"
    if any("\u4e00" <= ch <= "\u9fff" for ch in r):
        return r
    low = r.lower()
    if low.startswith("api_batch_delete_"):
        return "批量删除持仓前自动冷备"
    if low.startswith("api_delete_holding_"):
        code = r.rsplit("_", 1)[-1]
        return f"删除持仓 {code} 前自动冷备"
    if low.startswith("delete_"):
        code = r.split("_", 1)[-1]
        return f"删除持仓 {code} 前自动冷备"
    if "reconcile" in low:
        return "编辑/新增持仓前自动冷备"
    if "import_commit" in low or "import_text" in low or "import_ocr" in low:
        return "导入持仓前自动冷备"
    if "cross_device_sync" in low or "ledger_import" in low:
        return "导入 JSON 备份前自动冷备"
    if "update_cash" in low:
        return "调整可用现金前自动冷备"
    if "delete_ledger" in low:
        return "删除账本前自动冷备"
    if "create_ledger" in low:
        return "新建账本前自动冷备"
    if "manual" in low:
        return "手动冷备快照"
    if "pre_rollback" in low:
        return "回滚前安全备份"
    return r


def _redemption_fee_status(holding_days: int, share_class: str) -> Dict[str, Any]:
    s_cls = str(share_class or "A").strip().upper()
    if holding_days < 7:
        return {
            "fee_rate_pct": 1.5,
            "status_code": "PENALTY_LOCKED",
            "label": "未满7天1.5%罚息",
            "rule_note": "证监会规定：自份额确认日起持有不足7个自然日，赎回强制收1.5%费用并全额计入基金财产",
        }
    if s_cls == "C":
        if holding_days >= 30:
            return {
                "fee_rate_pct": 0.0,
                "status_code": "EXEMPT",
                "label": "满30天免赎",
                "rule_note": "C类份额满30个自然日主流免赎回费（以基金合同为准）",
            }
        return {
            "fee_rate_pct": 0.5,
            "status_code": "SHORT_HOLD",
            "label": "C类7-29天0.5%",
            "rule_note": f"已避开1.5%惩罚费；再持约 {max(1, 30 - holding_days)} 个自然日满30天主流免赎",
        }
    if holding_days >= 365:
        return {
            "fee_rate_pct": 0.0,
            "status_code": "EXEMPT",
            "label": "满1年免赎",
            "rule_note": "A类份额满1年常见低费/免赎区间（部分产品满2年免赎）",
        }
    if holding_days >= 180:
        return {
            "fee_rate_pct": 0.25,
            "status_code": "LOW_FEE",
            "label": "低费0.25%",
            "rule_note": "A类份额持有满半年，进入低费阶梯",
        }
    if holding_days >= 30:
        return {
            "fee_rate_pct": 0.5,
            "status_code": "STANDARD_FEE",
            "label": "标准0.5%",
            "rule_note": "A类份额常规赎回费阶梯（具体以基金合同为准）",
        }
    return {
        "fee_rate_pct": 0.75,
        "status_code": "SHORT_HOLD",
        "label": "短期0.75%",
        "rule_note": "已过7天惩罚期，仍处A类短期较高赎回费区间",
    }


def _compute_mae_stats(quotes_map: Dict[str, Any], total_holdings: int) -> Dict[str, Any]:
    off_diffs: List[float] = []
    dual_diffs: List[float] = []
    for q in quotes_map.values():
        if not q:
            continue
        est_v = getattr(q, "est_gszzl", getattr(q, "gszzl", None))
        off_v = getattr(q, "official_chg_pct", None)
        tt_v = getattr(q, "tiantian_gszzl", None)
        pen_v = getattr(q, "penetration_gszzl", None)
        if getattr(q, "is_official_nav", False) and off_v is not None and est_v is not None:
            off_diffs.append(abs(float(est_v) - float(off_v)))
        if tt_v is not None and pen_v is not None:
            dual_diffs.append(abs(float(pen_v) - float(tt_v)))
    off_cnt = len(off_diffs)
    return {
        "official_published_count": off_cnt,
        "total_holdings_count": total_holdings,
        "mae_pct": round(sum(off_diffs) / off_cnt, 4) if off_cnt > 0 else None,
        "dual_source_diff_pct": round(sum(dual_diffs) / len(dual_diffs), 4) if dual_diffs else None,
        "is_official_nav": (total_holdings > 0 and off_cnt == total_holdings),
    }


def _arbitrate_market_verdict(
    snap: Dict[str, Any],
    portfolio_pnl_pct: Optional[float] = None,
    ledger_id: Optional[str] = None,
) -> Dict[str, Any]:
    """联合技术均线状态与十维量化投票做宏观仲裁，保障 overview / blueprint / 报告口径 100% 一致。"""
    state_code = str(snap.get("market_state_code") or snap.get("regime") or "NEUTRAL").upper()
    short_label = str(snap.get("market_state") or snap.get("advisory_verdict") or "待同步")
    detail = str(snap.get("core_action_advice") or snap.get("advisory_takeaway") or "保持均衡配置。")
    action_tag = (
        "分批进攻"
        if ("BULL" in state_code or "OFFENSIVE" in state_code)
        else ("防守控仓" if ("BEAR" in state_code or "DEFENSE" in state_code or "RISK" in state_code) else "安心持仓")
    )
    vote_summary = {"bull": 0, "neutral": 0, "bear": 0}
    valid_dimensions = 0
    try:
        tdv_ov = compute_ten_dimension_votes(
            snapshot=snap,
            portfolio_pnl_pct=portfolio_pnl_pct,
            ledger_id=ledger_id,
        ) or {}
        valid_dimensions = int(tdv_ov.get("valid_count", (tdv_ov.get("summary") or {}).get("valid_dimensions", 0)) or 0)
        vote_summary = {
            "bull": int(tdv_ov.get("bull_count", 0) or 0),
            "neutral": int(tdv_ov.get("neutral_count", 0) or 0),
            "bear": int(tdv_ov.get("bear_count", 0) or 0),
        }
        if ("BEAR" in state_code) and vote_summary["bull"] >= 5 and vote_summary["bull"] >= vote_summary["bear"] + 3:
            short_label = "左侧筑底分歧"
            action_tag = "均衡分批布局"
            detail = (
                f"技术均线仍处弱势磨底区，但量化宏观投票显著偏多（{vote_summary['bull']}多 / "
                f"{vote_summary['neutral']}中 / {vote_summary['bear']}空，低估值与宽松利率提供支撑），"
                f"属典型左侧估值底与技术底背离期：建议股债均衡、逢低分批布局，忌恐慌割肉或满仓单押。"
            )
        elif ("BULL" in state_code) and vote_summary["bear"] >= 5 and vote_summary["bear"] >= vote_summary["bull"] + 3:
            short_label = "高位趋势分歧"
            action_tag = "逢高止盈控波"
            detail = (
                f"趋势均线仍处多头，但量化宏观投票偏空（{vote_summary['bull']}多 / "
                f"{vote_summary['neutral']}中 / {vote_summary['bear']}空），建议兑现部分浮盈、抬升固收与红利防御比例。"
            )
    except Exception:
        pass
    return {
        "state_code": state_code,
        "short_label": short_label,
        "action_tag": action_tag,
        "detail": detail,
        "vote_summary": vote_summary,
        "valid_dimensions": valid_dimensions,
    }


def _safe_index_point(snap: Dict[str, Any]) -> float:
    q = fetch_realtime_index_quote("sh000300", use_cache=True) or {}
    return float(q.get("point") or snap.get("c300_close") or snap.get("hs300_point") or snap.get("c300_price") or 0.0)


class CashflowPlanRequest(BaseModel):
    ledger_id: Optional[str] = None
    monthly_new_cash: float = 3000.0
    plan_months: int = 3
    rigid_reserve: float = 0.0
    monthly_cash: Optional[float] = None
    reserve_fund: Optional[float] = None
    target_source: Optional[str] = None
    tier: Optional[str] = None
    model: Optional[str] = None
    fund_count: Optional[int] = None
    universe_mode: Optional[str] = None
    target_return_pct: Optional[float] = None
    horizon_months: Optional[int] = None
    exclude_codes: Optional[List[str]] = None
    include_codes: Optional[List[str]] = None

    def get_monthly_cash(self) -> float:
        return float(self.monthly_cash if self.monthly_cash is not None else self.monthly_new_cash)

    def get_reserve(self) -> float:
        return float(self.reserve_fund if self.reserve_fund is not None else self.rigid_reserve)


class RestoreBackupRequest(BaseModel):
    snapshot_id: str


class ImportTextRequest(BaseModel):
    ledger_id: Optional[str] = None
    text: str
    available_cash: Optional[float] = None
    mode: str = "preview"


class ShadowFreezeRequest(BaseModel):
    ledger_id: Optional[str] = None
    baseline_name: Optional[str] = None


class PrivateAuditSnapshotRequest(BaseModel):
    ledger_id: Optional[str] = None
    tier: str = "C3"
    record_all_live: bool = False
    force_update_same_day: bool = False


class SectorItemRequest(BaseModel):
    code: str
    name: Optional[str] = ""


class WatchlistUpdateRequest(BaseModel):
    action: str = "add"  # add / remove / reset
    code: str = ""
    name: str = ""


class LedgerImportRequest(BaseModel):
    ledger_id: Optional[str] = None
    holdings: Any = None
    available_cash: Optional[float] = None
    replace_existing: bool = True


class RebalanceExecuteRequest(BaseModel):
    ledger_id: Optional[str] = None
    mode: str = "gentle"
    confirm_backup: bool = True


# =====================================================================
# Legacy /api/* endpoints (G32 compatibility)
# =====================================================================

@app.get("/api/health", deprecated=True)
def api_health() -> Dict[str, Any]:
    health = data_resilience_guard.DataSourceHealthRegistry.get_health_summary()
    return {"status": "ok", "version": "2.9.8", "data_sources": health}


@app.get("/api/v1/health")
async def api_v1_health() -> Dict[str, Any]:
    """轻量级本地探针（供 Tauri 2 桌面客户端 Sidecar 启动检测，< 2ms 响应）。"""
    return {
        "status": "ok",
        "version": "2.9.8",
        "pid": os.getpid(),
        "data_dir": str(runtime_paths.get_data_dir()),
        "web_dist_ready": bool((_WEB_DIST_DIR / "index.html").exists()),
    }


@app.get("/api/overview", deprecated=True)
def api_overview(ledger_id: Optional[str] = None) -> Dict[str, Any]:
    mlm, lid, pm, snap = _get_active_context(ledger_id)
    pnl = pm.calculate_intraday_pnl() if hasattr(pm, "calculate_intraday_pnl") else {}
    indices = {}
    for sym, name in [("sh000300", "沪深300"), ("sh000688", "科创50"), ("sh000922", "中证红利")]:
        q = fetch_realtime_index_quote(sym, use_cache=True) or {}
        indices[sym] = {
            "name": q.get("name", name),
            "point": q.get("point"),
            "change_pct": q.get("change_pct"),
        }
    return {
        "ledger_id": lid,
        "market_state": snap.get("market_state", "待同步"),
        "regime": snap.get("regime", "NEUTRAL"),
        "plan_mode": "存量瘦身重构" if lid == "combat_29_funds" else "动态股债平衡",
        "indices": indices,
        "total_equity": round(float(getattr(pm, "total_equity", 0.0)), 2),
        "available_cash": round(float(getattr(pm, "available_cash", 0.0)), 2),
        "today_est_pnl": round(float(pnl.get("total_est_pnl", 0.0) or 0.0), 2),
        "today_est_pnl_pct": round(float(pnl.get("total_est_pnl_pct", 0.0) or 0.0), 2),
        "holding_count": len(getattr(pm, "holdings", {})),
    }


@app.get("/api/holdings", deprecated=True)
def api_holdings(ledger_id: Optional[str] = None) -> Dict[str, Any]:
    _, lid, pm, _ = _get_active_context(ledger_id)
    rows = []
    for code, h in getattr(pm, "holdings", {}).items():
        sh = float(getattr(h, "shares", 0.0))
        nav = float(getattr(h, "current_nav", 1.0))
        cost = float(getattr(h, "cost_price", nav))
        mv = round(sh * nav, 2)
        pnl = round(mv - sh * cost, 2)
        rows.append({
            "fund_code": code,
            "fund_name": getattr(h, "fund_name", code),
            "share_class": getattr(h, "share_class", "A"),
            "market_value": mv,
            "floating_pnl": pnl,
            "floating_pnl_pct": round((pnl / (sh * cost) * 100.0) if (sh * cost) > 0 else 0.0, 2),
        })
    rows.sort(key=lambda x: x["market_value"], reverse=True)
    return {"ledger_id": lid, "count": len(rows), "items": rows}


@app.get("/api/rebalance", deprecated=True)
def api_rebalance(ledger_id: Optional[str] = None) -> Dict[str, Any]:
    mlm, lid, pm, snap = _get_active_context(ledger_id)
    tw = _target_weights_for_ledger(lid, snap, pm=pm, tier=_resolve_ledger_default_tier(lid, mlm))
    res = StrategyBridge.generate_ai_rebalance_orders(
        pm.holdings,
        pm.available_cash,
        tw,
        pm=pm,
        mode="gentle",
        min_buffer_pct=3.0,
        c_replace="011613" if lid == "combat_29_funds" else None,
        core_anchor_code=_resolve_core_anchor_code(lid, tw),
    )
    grouped = group_rebalance_orders_by_intent(res.get("items", []))
    return {
        "ledger_id": lid,
        "is_empty": grouped["is_empty"],
        "tail_sweep": {"title": grouped["tail_sweep"]["title"], "recovered_cash": grouped["tail_total_cash"], "items": grouped["tail_items"]},
        "c_replace": {"title": grouped["c_replace"]["title"], "c_sell_count": grouped["c_replace"].get("c_sell_count", 0), "items": grouped["c_items"]},
        "core_trades": {"title": grouped["core_trades"]["title"], "items": grouped["core_items"]},
        "buffer_hold": {"title": grouped["buffer_hold"]["title"], "count": len(grouped["hold_items"]), "items": grouped["hold_items"]},
    }


@app.post("/api/cashflow/plan", deprecated=True)
def api_cashflow_plan(req: CashflowPlanRequest) -> Dict[str, Any]:
    mlm, lid, pm, snap = _get_active_context(req.ledger_id)
    tw = _target_weights_for_ledger(lid, snap, pm=pm, tier=_resolve_ledger_default_tier(lid, mlm))
    holdings = getattr(pm, "holdings", {}) or {}
    codes = list(holdings.keys())
    quotes_map = prefetch_batch_fund_quotes(codes) if codes else {}
    investable = cashflow_planner.enforce_liquidity_redline(pm.available_cash, req.get_reserve())
    dca = cashflow_planner.plan_incremental_investment(
        current_holdings=holdings,
        target_weights=tw,
        monthly_new_cash=req.get_monthly_cash(),
        plan_months=req.plan_months,
        available_cash=investable,
        quotes_or_nav_map=quotes_map,
    )
    bullets = cashflow_planner.generate_left_side_bullet_plan(
        investable_spare_cash=investable,
        current_index_point=_safe_index_point(snap),
    )
    return {"ledger_id": lid, "investable_cash": investable, "dca_plan": dca, "left_side_bullets": bullets}


@app.get("/api/backups", deprecated=True)
def api_list_backups() -> Dict[str, Any]:
    return {"snapshots": LedgerBackupVault.list_snapshots()}


@app.post("/api/backups/restore", deprecated=True)
def api_restore_backup(req: RestoreBackupRequest) -> Dict[str, Any]:
    ok = LedgerBackupVault.restore_snapshot(req.snapshot_id)
    if not ok:
        raise HTTPException(status_code=400, detail=f"Snapshot restore failed: {req.snapshot_id}")
    return {"restored": True, "snapshot_id": req.snapshot_id}


@app.get("/api/forward-audit", deprecated=True)
def api_forward_audit() -> Dict[str, Any]:
    logs = forward_audit_logger.load_decision_audit_log()
    return {"count": len(logs), "logs": logs[-30:]}


# =====================================================================
# Structured v1 Endpoints (Zero HTML, Zero Emoji, Full 8-Topic Coverage)
# =====================================================================

def _compute_intraday_pnl_from_quotes(holdings: Dict[str, Any], quotes_map: Dict[str, Any]) -> Dict[str, float]:
    """复用已批量预取的 FundQuote.gszzl 直接计算当日估算盈亏，避免二次调用 calculate_intraday_pnl"""
    total_mv = 0.0
    total_pnl = 0.0
    for code, h in (holdings or {}).items():
        sh = float(getattr(h, "shares", 0.0) or 0.0)
        mv = float(getattr(h, "market_value", 0.0) or 0.0)
        if mv <= 0.0 and sh > 0.0:
            mv = sh * float(getattr(h, "current_nav", 1.0) or 1.0)
        if sh <= 0.0 or mv <= 0.0:
            continue
        total_mv += mv
        q = quotes_map.get(code)
        gszzl = 0.0
        if q is not None:
            try:
                raw_g = getattr(q, "gszzl", None)
                if raw_g is None and isinstance(q, dict):
                    raw_g = q.get("gszzl")
                gszzl = float(raw_g or 0.0)
            except Exception:
                gszzl = 0.0
        total_pnl += round(mv * (gszzl / 100.0), 2)
    total_pnl = round(total_pnl, 2)
    pnl_pct = round((total_pnl / total_mv * 100.0), 2) if total_mv > 0 else 0.0
    return {"total_est_pnl": total_pnl, "total_est_pnl_pct": pnl_pct}


@app.get("/api/v1/overview")
def api_v1_overview(ledger_id: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
    mlm = MultiLedgerManager.get_instance()
    req_lid = ledger_id or mlm.get_active_ledger_id() or "combat_29_funds"
    now_ts = time.time()
    if not force:
        with _OVERVIEW_CACHE_LOCK:
            cached = _OVERVIEW_CACHE.get(req_lid)
            if cached and (now_ts - cached[0]) < _OVERVIEW_TTL_SEC:
                return cached[1]

    try:
        _, lid, pm, snap = _get_active_context(req_lid)
        snap_error = ""
    except HTTPException:
        raise
    except Exception as exc:
        # 极端容灾降级（如完全断网且空数据卷无基准种子）：仍优先返回实时指数与账本资产，不把整站顶栏打成 500
        lid = req_lid
        try:
            pm = mlm.get_pm(lid)
        except Exception:
            pm = None
        snap = {}
        snap_error = str(exc)
    holdings = getattr(pm, "holdings", {}) or {}
    codes = list(holdings.keys())

    idx_specs = [("sh000300", "沪深300"), ("sh000688", "科创50"), ("sh000922", "中证红利")]
    quotes_map: Dict[str, Any] = {}
    indices: Dict[str, Any] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        q_fut = pool.submit(prefetch_batch_fund_quotes, codes) if codes else None
        idx_futs = {pool.submit(fetch_realtime_index_quote, sym, True): (sym, name) for sym, name in idx_specs}
        if q_fut is not None:
            try:
                quotes_map = q_fut.result(timeout=8.0) or {}
            except Exception:
                quotes_map = {}
        for fut, (sym, name) in idx_futs.items():
            try:
                q = fut.result(timeout=4.0) or {}
            except Exception:
                q = {}
            indices[sym] = {
                "name": q.get("name", name),
                "point": q.get("point"),
                "change_pct": q.get("change_pct"),
                "is_fallback": bool(q.get("is_fallback", False)),
            }

    mae_stats = _compute_mae_stats(quotes_map, len(codes))
    pnl = _compute_intraday_pnl_from_quotes(holdings, quotes_map)

    mkt_val = sum(float(getattr(h, "shares", 0.0)) * float(getattr(h, "current_nav", 1.0)) for h in holdings.values())
    cost_val = sum(float(getattr(h, "shares", 0.0)) * float(getattr(h, "cost_price", getattr(h, "current_nav", 1.0))) for h in holdings.values())
    cum_pnl = round(mkt_val - cost_val, 2)
    cum_pnl_pct = round((cum_pnl / cost_val * 100.0) if cost_val > 0 else 0.0, 2)

    if snap_error:
        state_code = "DEGRADED"
        raw_short_label = "行情基线待初始化"
        action_tag = "检查种子/网络"
        raw_detail = f"未能加载全收益基线矩阵（{snap_error[:160]}）；请确认 data/processed 公开种子文件完整或容器可访问公网行情源。"
        vote_summary = {"bull": 0, "neutral": 0, "bear": 0}
        ten_dim_valid_count = 0
    else:
        arb = _arbitrate_market_verdict(
            snap,
            portfolio_pnl_pct=(cum_pnl_pct if holdings else None),
            ledger_id=lid,
        )
        state_code = arb["state_code"]
        raw_short_label = arb["short_label"]
        raw_detail = arb["detail"]
        action_tag = arb["action_tag"]
        vote_summary = arb["vote_summary"]
        ten_dim_valid_count = int(arb.get("valid_dimensions", 0) or 0)
    plan_mode = "存量瘦身重构" if lid == "combat_29_funds" else "动态股债平衡"

    # 真实数据新鲜度与精英湖仓覆盖率诚实降级门禁
    snap_date_s = str(snap.get("date") or snap.get("as_of_date") or snap.get("latest_date") or snap.get("trade_date") or "").strip()[:10]
    lakehouse_latest_date = ""
    try:
        from market_lakehouse import get_lakehouse_status as _get_lh_st
        lakehouse_latest_date = str((_get_lh_st() or {}).get("latest_date") or "").strip()[:10]
    except Exception:
        lakehouse_latest_date = ""
    effective_ref_date = min([d for d in (snap_date_s, lakehouse_latest_date) if d], default="")
    latest_completed_td = ""
    data_lag_trade_days = 0
    try:
        import remote_bundle_sync as _rbs
        latest_completed_td = str(_rbs._resolve_latest_completed_trade_date() or "").strip()[:10]
        if effective_ref_date and latest_completed_td and effective_ref_date < latest_completed_td:
            from trading_calendar import CalendarParser as _CalP
            _cp = _CalP()
            _tc = _cp.total_count() if callable(getattr(_cp, "total_count", None)) else int(getattr(_cp, "total_count", 0) or 0)
            if _tc > 0:
                data_lag_trade_days = max(0, int(_cp.count_trade_days(effective_ref_date, latest_completed_td)) - 1)
            else:
                d_s = datetime.strptime(effective_ref_date, "%Y-%m-%d").date()
                d_c = datetime.strptime(latest_completed_td, "%Y-%m-%d").date()
                data_lag_trade_days = max(0, (d_c - d_s).days - 2)
    except Exception:
        pass

    lakehouse_coverage_pct = None
    elite_coverage_pct = None
    user_holdings_nav_count = 0
    missing_nav_codes: List[str] = []
    if codes:
        uhl_mod = _load_user_holdings_lakehouse()
        if uhl_mod is not None and hasattr(uhl_mod, "get_unified_nav_coverage"):
            try:
                cov = uhl_mod.get_unified_nav_coverage(codes) or {}
                if cov.get("unified_coverage_pct") is not None:
                    lakehouse_coverage_pct = round(float(cov["unified_coverage_pct"]), 1)
                if cov.get("elite_coverage_pct") is not None:
                    elite_coverage_pct = round(float(cov["elite_coverage_pct"]), 1)
                user_holdings_nav_count = int(cov.get("extension_hit_count") or 0)
                missing_nav_codes = [str(x).strip().zfill(6) for x in (cov.get("missing_codes") or []) if str(x).strip()]
            except Exception:
                lakehouse_coverage_pct = None
                elite_coverage_pct = None
                user_holdings_nav_count = 0
                missing_nav_codes = []
        if lakehouse_coverage_pct is None:
            try:
                el_p = runtime_paths.resolve_data_file("processed/market_elite_meta.parquet")
                if el_p.exists():
                    import pandas as _pd
                    _el_df = _pd.read_parquet(el_p)
                    _col = "fund_code" if "fund_code" in _el_df.columns else ("symbol" if "symbol" in _el_df.columns else None)
                    if _col:
                        _el_set = {str(x).strip().zfill(6) for x in _el_df[_col].dropna().tolist()}
                        norm_codes = [str(c).strip().zfill(6) for c in codes]
                        hit_cnt = sum(1 for c in norm_codes if c in _el_set)
                        elite_coverage_pct = round(hit_cnt / max(len(norm_codes), 1) * 100.0, 1)
                        lakehouse_coverage_pct = elite_coverage_pct
                        missing_nav_codes = [c for c in norm_codes if c not in _el_set]
            except Exception:
                lakehouse_coverage_pct = None
                elite_coverage_pct = None

    age_stats = holding_age_service.compute_ledger_holding_age_stats(holdings)
    data_health_payload = dict(data_resilience_guard.DataSourceHealthRegistry.get_health_summary() or {})
    data_health_payload.update({
        "lakehouse_coverage_pct": lakehouse_coverage_pct,
        "elite_coverage_pct": elite_coverage_pct,
        "user_holdings_nav_count": user_holdings_nav_count,
        "missing_nav_codes": missing_nav_codes,
        "under_7d_count": age_stats["under_7d_count"],
        "all_under_7d_placeholder": age_stats["all_under_7d_placeholder"],
    })

    degraded_reasons: List[str] = []
    if snap_error:
        degraded_reasons.append(f"基线加载失败: {snap_error[:80]}")
    if data_lag_trade_days > 3:
        degraded_reasons.append(f"基线数据滞后 {data_lag_trade_days} 个交易日（当前截至 {effective_ref_date or snap_date_s or '未知'}，最新收盘 {latest_completed_td}）")
    if (not snap_error) and ten_dim_valid_count < 4:
        degraded_reasons.append(f"十维投票仅 {ten_dim_valid_count}/10 有效维度")
    is_degraded = bool(degraded_reasons)
    if data_lag_trade_days > 3 and "数据滞后" not in raw_short_label:
        raw_short_label = f"{raw_short_label}（数据滞后降级）"
        action_tag = "同步数据后再判"

    top_alert = None
    try:
        s_rep = ActiveRiskSentry().inspect_portfolio(holdings=holdings, snapshot=snap)
        alerts = s_rep.get("alerts") or []
        if alerts:
            a0 = alerts[0]
            top_alert = {
                "level": a0.get("level", "yellow"),
                "dimension": a0.get("dimension", "风控"),
                "title": a0.get("title") or a0.get("message", ""),
                "action": a0.get("action", ""),
            }
    except Exception:
        pass

    has_live_index = any(
        isinstance(indices.get(k), dict) and indices.get(k, {}).get("point") is not None and float(indices.get(k, {}).get("point") or 0) > 0
        for k in ("sh000300", "sh000688", "sh000922")
    )

    # 统一确定性账户诊断（严格在 _OVERVIEW_CACHE_LOCK 之外计算，绝不触盘/绝不触发网络爬虫）
    overview_account_diagnosis: Optional[Dict[str, Any]] = None
    try:
        from consolidated_service import build_household_context
        from account_diagnosis_engine import build_account_diagnosis
        _ov_meta = next((x for x in (mlm.list_ledgers() or []) if x.get("id") == lid), {})
        _ov_name = str(_ov_meta.get("name") or lid)
        _ov_eq = round(float(getattr(pm, "total_equity", 0.0)), 2) if pm is not None else 0.0
        _hh_ctx = build_household_context(mlm, lid, active_ledger_equity=_ov_eq)
        overview_account_diagnosis = build_account_diagnosis(
            scope="sub_account",
            ledger_id=lid,
            ledger_name=_ov_name,
            holdings=holdings,
            available_cash=float(getattr(pm, "available_cash", 0.0) or 0.0) if pm is not None else 0.0,
            in_transit_cash=float(getattr(pm, "in_transit_cash", 0.0) or 0.0) if pm is not None else 0.0,
            household_context=_hh_ctx,
            ten_dim_vote={"summary": vote_summary, "stance": raw_short_label},
            risk_alerts=[top_alert] if top_alert else [],
            data_freshness={
                "snapshot_date": snap_date_s,
                "lakehouse_latest_date": lakehouse_latest_date,
                "lakehouse_coverage_pct": lakehouse_coverage_pct,
            },
        )
    except Exception as exc:
        logger.warning("overview account_diagnosis 生成跳过 (%s): %s", lid, exc)

    payload = {
        "ledger_id": lid,
        "total_equity": round(float(getattr(pm, "total_equity", 0.0)), 2),
        "available_cash": round(float(getattr(pm, "available_cash", 0.0)), 2),
        "in_transit_cash": round(float(getattr(pm, "in_transit_cash", 0.0)), 2),
        "holding_count": len(holdings),
        "today_est_pnl": round(float(pnl.get("total_est_pnl", 0.0) or 0.0), 2),
        "today_est_pnl_pct": round(float(pnl.get("total_est_pnl_pct", 0.0) or 0.0), 2),
        "cumulative_pnl": cum_pnl,
        "cumulative_pnl_pct": cum_pnl_pct,
        "is_official_nav": mae_stats["is_official_nav"] if holdings else False,
        "index_feed_status": "live" if has_live_index else "offline",
        "market_verdict": {
            "short_label": raw_short_label,
            "action_tag": action_tag,
            "regime": state_code,
            "plan_mode": plan_mode,
            "detail_explanation": raw_detail,
            "vote_summary": vote_summary,
            "degraded": is_degraded,
            "degraded_reasons": degraded_reasons,
            "data_safety_note": "每次写入账本前自动生成不可变冷备快照，支持一键可逆还原。",
        },
        "data_freshness": {
            "snapshot_date": snap_date_s,
            "lakehouse_latest_date": lakehouse_latest_date,
            "latest_completed_trade_date": latest_completed_td,
            "lag_trade_days": data_lag_trade_days,
            "lakehouse_coverage_pct": lakehouse_coverage_pct,
            "ten_dim_valid_count": ten_dim_valid_count,
        },
        "indices": indices,
        "data_health": data_health_payload,
        "valuation_mae": mae_stats,
        "top_risk_alert": top_alert,
        "account_diagnosis": overview_account_diagnosis,
    }
    sanitized = _sanitize_v1_payload(payload)
    if not snap_error:
        with _OVERVIEW_CACHE_LOCK:
            _OVERVIEW_CACHE[lid] = (time.time(), sanitized)
    return sanitized


@app.get("/api/v1/holdings")
def api_v1_holdings(ledger_id: Optional[str] = None) -> Dict[str, Any]:
    _, lid, pm, snap = _get_active_context(ledger_id)
    holdings = getattr(pm, "holdings", {}) or {}
    codes = list(holdings.keys())
    quotes_map = prefetch_batch_fund_quotes(codes) if codes else {}
    total_eq = float(getattr(pm, "total_equity", 0.0)) or 1.0

    risk_map: Dict[str, List[str]] = {}
    try:
        s_rep = ActiveRiskSentry().inspect_portfolio(holdings=holdings, snapshot=snap)
        for a in (s_rep.get("alerts") or []):
            fc = str(a.get("fund_code", "")).strip()
            dim = str(a.get("dimension", "")).strip()
            if fc and dim and dim not in risk_map.setdefault(fc, []):
                risk_map[fc].append(dim)
    except Exception:
        pass

    tp_map: Dict[str, Dict[str, Any]] = {}
    try:
        from market_lakehouse import load_elite_lakehouse
        from phase2_workflow_engine import evaluate_holding_take_profit_radar
        nav_df_tp, _, _ = load_elite_lakehouse()
        tp_map = evaluate_holding_take_profit_radar(holdings, nav_matrix=nav_df_tp, ledger_id=lid)
    except Exception:
        tp_map = {}

    val_cal_summary = valuation_calibration.summarize_portfolio_valuation_calibration(
        codes,
        fund_names={c: getattr(h, "fund_name", c) for c, h in holdings.items()},
        current_quotes=quotes_map,
    ) if codes else {
        "total_funds": 0,
        "calibrated_funds": 0,
        "self_repaired_count": 0,
        "portfolio_avg_mae_pct": None,
        "drift_alert_count": 0,
        "drift_alerts": [],
        "items": [],
    }
    val_health_map: Dict[str, Dict[str, Any]] = {
        str(it.get("fund_code", "")).zfill(6): it for it in (val_cal_summary.get("items") or [])
    }

    rows = []
    for code, h in holdings.items():
        sh = float(getattr(h, "shares", 0.0))
        nav = float(getattr(h, "current_nav", 1.0))
        cost = float(getattr(h, "cost_price", nav))
        mv = round(sh * nav, 2)
        pnl = round(mv - sh * cost, 2)
        s_cls = _infer_share_class(getattr(h, "fund_name", code), getattr(h, "share_class", None))
        batches = list(getattr(h, "batches", []) or [])
        h_days_raw = getattr(h, "holding_days", None)
        h_days = int(h_days_raw) if h_days_raw is not None else 30
        safe_shares = round(sum(float(b.shares) for b in batches if int(b.holding_days) >= 7 and not bool(b.safety_lock)), 4) if batches else (round(sh, 4) if h_days >= 7 else 0.0)
        locked_shares = round(max(0.0, sh - safe_shares), 4)
        min_days = min((int(b.holding_days) for b in batches), default=h_days)
        max_days = max((int(b.holding_days) for b in batches), default=h_days)
        first_bdate = str(getattr(h, "first_buy_date", "") or "")
        if not first_bdate and batches:
            valid_dates = [str(b.buy_date) for b in batches if str(getattr(b, "buy_date", "") or "").strip()]
            first_bdate = min(valid_dates) if valid_dates else ""

        q = quotes_map.get(code)
        est_chg = round(float(getattr(q, "est_gszzl", getattr(q, "gszzl", 0.0))), 2) if q else 0.0
        off_chg_raw = getattr(q, "official_chg_pct", None) if q else None
        is_off = bool(getattr(q, "is_official_nav", False) and off_chg_raw is not None) if q else False
        off_chg = round(float(off_chg_raw), 2) if off_chg_raw is not None else None
        est_diff = round(est_chg - off_chg, 2) if (is_off and off_chg is not None) else None
        c6 = str(code).strip().zfill(6)

        rows.append({
            "fund_code": code,
            "fund_name": getattr(h, "fund_name", code),
            "asset_class": pm.classify_fund_asset_class(code, getattr(h, "fund_name", code)),
            "share_class": s_cls,
            "shares": round(sh, 4),
            "current_nav": round(nav, 4),
            "cost_price": round(cost, 4),
            "market_value": mv,
            "weight_pct": round(mv / total_eq * 100.0, 2),
            "floating_pnl": pnl,
            "floating_pnl_pct": round((pnl / (sh * cost) * 100.0) if (sh * cost) > 0 else 0.0, 2),
            "est_chg_pct": est_chg,
            "official_chg_pct": off_chg,
            "is_official_nav": is_off,
            "est_diff_pct": est_diff,
            "holding_days": h_days,
            "min_holding_days": min_days,
            "max_holding_days": max_days,
            "first_buy_date": first_bdate or None,
            "batches_count": len(batches),
            "safe_shares": safe_shares,
            "locked_shares": locked_shares,
            "batches": [
                {
                    "batch_id": str(b.batch_id),
                    "buy_date": str(b.buy_date),
                    "shares": round(float(b.shares), 4),
                    "cost_nav": round(float(b.cost_nav), 4),
                    "holding_days": int(b.holding_days),
                    "safety_lock": bool(b.safety_lock),
                }
                for b in batches
            ],
            "redemption_fee_status": _redemption_fee_status(h_days, s_cls),
            "take_profit": tp_map.get(c6),
            "valuation_health": val_health_map.get(c6),
            "risk_tags": risk_map.get(code, []),
        })
    rows.sort(key=lambda x: x["market_value"], reverse=True)
    tp_summary = {
        "lock_count": sum(1 for r in rows if (r.get("take_profit") or {}).get("status") == "LOCK_PARTIAL"),
        "watch_count": sum(1 for r in rows if (r.get("take_profit") or {}).get("status") == "TARGET_REACHED"),
        "penalty_count": sum(1 for r in rows if (r.get("take_profit") or {}).get("status") == "HOLD_PENALTY"),
        "deep_value_count": sum(1 for r in rows if (r.get("take_profit") or {}).get("status") == "DEEP_VALUE_ZONE"),
    }
    locked_holdings_summary: Dict[str, Any] = {}
    dual_ac_holdings: List[Dict[str, Any]] = []
    try:
        from portfolio_manager import summarize_locked_holdings as _sum_locked, detect_dual_ac_holdings as _det_dual_ac
        locked_holdings_summary = _sum_locked(holdings) if holdings else {"locked_count": 0, "locked_amount": 0.0, "locked_weight_pct": 0.0, "items": []}
        dual_ac_holdings = _det_dual_ac(holdings) if holdings else []
    except Exception:
        locked_holdings_summary = {}
        dual_ac_holdings = []
    return _sanitize_v1_payload({
        "ledger_id": lid,
        "count": len(rows),
        "take_profit_summary": tp_summary,
        "locked_holdings_summary": locked_holdings_summary,
        "dual_ac_holdings": dual_ac_holdings,
        "valuation_calibration_summary": {
            "total_funds": val_cal_summary.get("total_funds", 0),
            "calibrated_funds": val_cal_summary.get("calibrated_funds", 0),
            "self_repaired_count": val_cal_summary.get("self_repaired_count", 0),
            "portfolio_avg_mae_pct": val_cal_summary.get("portfolio_avg_mae_pct"),
            "drift_alert_count": val_cal_summary.get("drift_alert_count", 0),
            "drift_alerts": val_cal_summary.get("drift_alerts", []),
        },
        "items": rows,
    })


@app.get("/api/v1/valuation/calibration")
def api_v1_valuation_calibration(ledger_id: Optional[str] = None) -> Dict[str, Any]:
    _, lid, pm, _ = _get_active_context(ledger_id)
    holdings = getattr(pm, "holdings", {}) or {}
    codes = list(holdings.keys())
    quotes_map = prefetch_batch_fund_quotes(codes) if codes else {}
    summary = valuation_calibration.summarize_portfolio_valuation_calibration(
        codes,
        fund_names={c: getattr(h, "fund_name", c) for c, h in holdings.items()},
        current_quotes=quotes_map,
    )
    return _sanitize_v1_payload({"ledger_id": lid, **summary})


@app.get("/api/v1/rebalance")
def api_v1_rebalance(
    ledger_id: Optional[str] = None,
    min_buffer_pct: float = 3.0,
    target_return_pct: float = 10.0,
    horizon_months: int = 12,
    tier: str = "C3",
    target_source: str = "ledger_smooth",
    model: str = "all_weather",
    fund_count: int = 6,
    universe_mode: str = "index_only",
    exclude_codes: Optional[str] = None,
    include_codes: Optional[str] = None,
) -> Dict[str, Any]:
    _, lid, pm, snap = _get_active_context(ledger_id)
    clean_tier = str(tier or "C3").upper().strip()
    if clean_tier not in _RISK_TIER_META:
        clean_tier = "C3"
    clean_source = str(target_source or "ledger_smooth").strip().lower()
    if clean_source not in ("ledger_smooth", "full_market_solved"):
        clean_source = "ledger_smooth"
    clean_model = str(model or "all_weather").strip().lower()
    if clean_model not in _QUANT_MODELS_META:
        clean_model = "all_weather"
    u_mode = str(universe_mode or "index_only").strip().lower()
    if u_mode not in ("full_market", "index_only"):
        u_mode = "index_only"
    n_funds = max(3, min(8, int(fund_count or 6)))
    ex_list = _parse_code_list(exclude_codes)
    in_list = _parse_code_list(include_codes)

    solved_for_reb: Optional[Dict[str, Any]] = None
    cards_meta_reb: Dict[str, Dict[str, Any]] = {}
    if clean_source == "full_market_solved":
        from goal_driven_selector import solve_goal_driven_portfolio
        solved_for_reb = solve_goal_driven_portfolio(
            risk_level=clean_tier,
            fund_count=n_funds,
            model_id=clean_model,
            target_return_pct=float(target_return_pct),
            horizon_months=int(horizon_months),
            universe_mode=u_mode,
            market_snapshot=snap,
            force_recompute=False,
            exclude_codes=ex_list,
            include_codes=in_list,
        )
        tw = dict(solved_for_reb["final_weights"])
        cards_meta_reb = dict(solved_for_reb.get("fund_cards_meta") or {})
        u_lbl = "全市场量化海选" if u_mode == "full_market" else "仅指数低费池"
        c_suffix = ""
        if ex_list or in_list:
            c_suffix = f" · 排除{len(ex_list)}/锁定{len(in_list)}"
        target_summary = f"已对齐量化实验室方案：{_QUANT_MODELS_META[clean_model]['name']} · {clean_tier} · {u_lbl} · {n_funds}只{c_suffix}"
    else:
        tw = _target_weights_for_ledger(lid, snap, pm=pm, tier=clean_tier)
        target_summary = f"稳健低换手模式（{clean_tier}）：优先保护现有核心持仓，仅对单基超配或股债失衡做最小化微调"

    res = StrategyBridge.generate_ai_rebalance_orders(
        pm.holdings,
        pm.available_cash,
        tw,
        pm=pm,
        mode="gentle",
        min_buffer_pct=min_buffer_pct,
        c_replace=_detect_c_replace_code(lid, pm.holdings),
        core_anchor_code=_resolve_core_anchor_code(lid, tw),
    )
    items = res.get("items", [])
    # 全市场目标模式下补全湖仓新基金中文名称，避免退化为纯代码
    if cards_meta_reb:
        for it in items:
            c_key = str(it.get("fund_code") or it.get("code") or "").strip().zfill(6)
            cm = cards_meta_reb.get(c_key)
            if cm and cm.get("fund_name"):
                cur_n = str(it.get("fund_name") or it.get("name") or "").strip()
                if (not cur_n) or cur_n == c_key or cur_n.startswith("公募基金_"):
                    it["fund_name"] = cm["fund_name"]
                    if "name" in it:
                        it["name"] = cm["fund_name"]
    grouped = group_rebalance_orders_by_intent(items)

    quota_split_plans = []
    for it in (grouped["c_items"] + grouped["core_items"]):
        amt = float(it.get("diff_amount") or it.get("amount") or 0.0)
        if amt <= 0:
            continue
        code = str(it.get("fund_code", "") or it.get("code", "")).strip()
        cm = cards_meta_reb.get(code, {})
        name = str(it.get("fund_name", "") or it.get("name", "") or cm.get("fund_name") or code)
        meta = CORE_STRATEGY_POOL.get(code, {})
        d_lim = float(cm.get("daily_limit") or meta.get("daily_limit", 1e8))
        is_qdii = bool(pm.is_qdii_fund(code, name)) if hasattr(pm, "is_qdii_fund") else ("QDII" in name.upper() or "纳斯达克" in name or "标普500" in name)
        settlement = execution_tracker.estimate_settlement_timeline("BUY", is_qdii=is_qdii)
        if amt > d_lim and d_lim < 1e7:
            cal = execution_tracker.split_quota_dca_calendar(code, name, amt, daily_limit=d_lim)
            cal["settlement"] = settlement
            quota_split_plans.append(cal)
        else:
            quota_split_plans.append({
                "fund_code": code,
                "fund_name": name,
                "needs_split": False,
                "total_amount": round(amt, 2),
                "days_needed": 1,
                "settlement": settlement,
            })

    # 严格先卖后买排序（清理尾仓卖出 -> C转A卖出 -> 核心卖出 -> C转A买入 -> 核心买入），消除“先买后卖”顺序错误
    def _actionable_sort_key(pair: Any) -> Any:
        grp_prio, it = pair
        amt_v = float(it.get("diff_amount") or it.get("amount") or 0.0)
        is_buy_flag = 1 if amt_v > 0 else 0
        return (is_buy_flag, grp_prio, -abs(amt_v))

    tagged_actionable = (
        [(0, it) for it in grouped["tail_items"]]
        + [(1, it) for it in grouped["c_items"]]
        + [(2, it) for it in grouped["core_items"]]
    )
    tagged_actionable = [
        pair for pair in tagged_actionable
        if abs(float(pair[1].get("diff_amount") or pair[1].get("amount") or 0.0)) > 1e-4
    ]
    tagged_actionable.sort(key=_actionable_sort_key)
    actionable = [it for _, it in tagged_actionable]

    funding_summary = res.get("funding_summary") or {}
    cheat_lines = []
    if float(funding_summary.get("funding_gap", 0.0) or 0.0) > 1.0:
        cheat_lines.append(
            f"[资金闭环提示] 可用现金+可执行卖出回笼 ¥{float(funding_summary.get('available_funding_pool', 0.0)):,.2f}，"
            f"存在 ¥{float(funding_summary.get('funding_gap', 0.0)):,.2f} 资金缺口，无源买单已自动暂缓/裁剪。"
        )
    for idx, it in enumerate(actionable, 1):
        c_code = str(it.get("fund_code", it.get("code", "")))
        c_name = _clean_text(it.get("fund_name", it.get("name", "")))
        amt = float(it.get("diff_amount") or it.get("amount") or 0.0)
        act_s = "买入" if amt > 0 else "卖出"
        cheat_lines.append(f"{idx}. {c_code} {c_name} {act_s} ¥{abs(amt):,.2f}")

    # 目标收益 × 目标周期：基于「资金闭环后实际可执行落地权重」对比调仓前/后历史达成概率，
    # 并在「稳健低换手」模式下执行效用门控：若原持仓底线已安全 (P05 >= 0%) 而机械压权益令达标率明显下降，
    # 则自动收缩为「仅低摩擦维护（清理尾仓 + C转A）」，避免为了微弱底线增幅牺牲核心达标率。
    goal_comparison: Optional[Dict[str, Any]] = None
    utility_gate_info: Optional[Dict[str, Any]] = None
    try:
        from goal_driven_selector import evaluate_goal_achievement
        tot_mv = sum(float(getattr(h, "market_value", 0.0) or 0.0) for h in (pm.holdings or {}).values())
        cur_w = {
            str(c).strip().zfill(6): round(float(getattr(h, "market_value", 0.0) or 0.0) / tot_mv, 4)
            for c, h in (pm.holdings or {}).items()
            if float(getattr(h, "market_value", 0.0) or 0.0) > 1e-4
        } if tot_mv > 1e-4 else {}
        if cur_w and tw:
            exec_after_w, eval_basis = _compute_executable_post_weights(pm.holdings, items, tw)
            # 仅当全市场方案且可执行权重与理想目标几乎一致时复用 solved_for_reb 缓存，防止资金缺口裁剪后口径失真
            use_solved_bt = False
            if solved_for_reb and clean_source == "full_market_solved":
                all_k = set(exec_after_w.keys()) | set(tw.keys())
                max_w_diff = max((abs(exec_after_w.get(k, 0.0) - tw.get(k, 0.0)) for k in all_k), default=0.0)
                if max_w_diff < 0.03 and bool(funding_summary.get("funding_balanced", True)):
                    use_solved_bt = True
            after_bt_override = solved_for_reb.get("real_bt_df") if use_solved_bt else None
            with ThreadPoolExecutor(max_workers=2) as gpool:
                f_before = gpool.submit(evaluate_goal_achievement, cur_w, target_return_pct, horizon_months, clean_tier, snap)
                f_after = gpool.submit(evaluate_goal_achievement, exec_after_w, target_return_pct, horizon_months, clean_tier, snap, after_bt_override)
                before_eval = f_before.result(timeout=10.0)
                after_eval = f_after.result(timeout=10.0)
            hit_delta = round(after_eval["historical_hit_rate_pct"] - before_eval["historical_hit_rate_pct"], 1)
            p05_delta = round(after_eval["p05_worst_return_pct"] - before_eval["p05_worst_return_pct"], 2)
            before_p05 = float(before_eval.get("p05_worst_return_pct", 0.0))

            # 稳健低换手效用门控：原持仓底线已安全却机械降权伤达标率，或双降（达标率与底线均恶化）
            raw_core_cnt = len(grouped.get("core_items") or [])
            should_gate = (
                clean_source == "ledger_smooth"
                and lid != "combat_29_funds"
                and raw_core_cnt > 0
                and (
                    (hit_delta < -0.5 and p05_delta <= 0.0)
                    or (before_p05 >= 0.0 and hit_delta <= -2.0 and p05_delta < abs(hit_delta) * 0.6)
                )
            )
            if should_gate:
                tw_maint = _build_maintenance_only_target_weights(pm.holdings, pm.available_cash, pm, tw)
                res_maint = StrategyBridge.generate_ai_rebalance_orders(
                    pm.holdings,
                    pm.available_cash,
                    tw_maint,
                    pm=pm,
                    mode="gentle",
                    min_buffer_pct=min_buffer_pct,
                    c_replace=_detect_c_replace_code(lid, pm.holdings),
                    core_anchor_code=_resolve_core_anchor_code(lid, tw_maint),
                )
                items = res_maint.get("items", [])
                grouped = group_rebalance_orders_by_intent(items)
                funding_summary = res_maint.get("funding_summary") or {}
                res = res_maint

                # 重新构建限购计划与先卖后买清单
                quota_split_plans = []
                for it in (grouped["c_items"] + grouped["core_items"]):
                    amt = float(it.get("diff_amount") or it.get("amount") or 0.0)
                    if amt <= 0:
                        continue
                    code = str(it.get("fund_code", "") or it.get("code", "")).strip()
                    name = str(it.get("fund_name", "") or it.get("name", "") or code)
                    meta = CORE_STRATEGY_POOL.get(code, {})
                    d_lim = float(meta.get("daily_limit", 1e8))
                    is_qdii = bool(pm.is_qdii_fund(code, name)) if hasattr(pm, "is_qdii_fund") else ("QDII" in name.upper() or "纳斯达克" in name or "标普500" in name)
                    settlement = execution_tracker.estimate_settlement_timeline("BUY", is_qdii=is_qdii)
                    if amt > d_lim and d_lim < 1e7:
                        cal = execution_tracker.split_quota_dca_calendar(code, name, amt, daily_limit=d_lim)
                        cal["settlement"] = settlement
                        quota_split_plans.append(cal)
                    else:
                        quota_split_plans.append({
                            "fund_code": code,
                            "fund_name": name,
                            "needs_split": False,
                            "total_amount": round(amt, 2),
                            "days_needed": 1,
                            "settlement": settlement,
                        })
                tagged_actionable = (
                    [(0, it) for it in grouped["tail_items"]]
                    + [(1, it) for it in grouped["c_items"]]
                    + [(2, it) for it in grouped["core_items"]]
                )
                tagged_actionable = [
                    pair for pair in tagged_actionable
                    if abs(float(pair[1].get("diff_amount") or pair[1].get("amount") or 0.0)) > 1e-4
                ]
                tagged_actionable.sort(key=_actionable_sort_key)
                actionable = [it for _, it in tagged_actionable]
                cheat_lines = []
                if float(funding_summary.get("funding_gap", 0.0) or 0.0) > 1.0:
                    cheat_lines.append(
                        f"[资金闭环提示] 可用现金+可执行卖出回笼 ¥{float(funding_summary.get('available_funding_pool', 0.0)):,.2f}，"
                        f"存在 ¥{float(funding_summary.get('funding_gap', 0.0)):,.2f} 资金缺口，无源买单已自动暂缓/裁剪。"
                    )
                for idx, it in enumerate(actionable, 1):
                    c_code = str(it.get("fund_code", it.get("code", "")))
                    c_name = _clean_text(it.get("fund_name", it.get("name", "")))
                    amt = float(it.get("diff_amount") or it.get("amount") or 0.0)
                    act_s = "买入" if amt > 0 else "卖出"
                    cheat_lines.append(f"{idx}. {c_code} {c_name} {act_s} ¥{abs(amt):,.2f}")

                exec_after_w, eval_basis = _compute_executable_post_weights(pm.holdings, items, tw_maint)
                after_eval = evaluate_goal_achievement(exec_after_w, target_return_pct, horizon_months, clean_tier, snap)
                new_hit_delta = round(after_eval["historical_hit_rate_pct"] - before_eval["historical_hit_rate_pct"], 1)
                new_p05_delta = round(after_eval["p05_worst_return_pct"] - before_eval["p05_worst_return_pct"], 2)
                gate_reason = (
                    f"原持仓极差底线已安全（P05 {before_p05:+.2f}%），若机械压降权益将令历史达标率下滑 {hit_delta:.1f}%（底线仅变化 {p05_delta:+.2f}%），"
                    f"性价比不划算；效用门控已自动暂缓 {raw_core_cnt} 笔核心降权，仅保留尾仓清扫与 C→A 省费维护。"
                )
                utility_gate_info = {
                    "triggered": True,
                    "mode": "maintenance_only",
                    "suppressed_core_trades_count": raw_core_cnt,
                    "raw_hit_rate_delta_pct": hit_delta,
                    "raw_worst_return_delta_pct": p05_delta,
                    "reason": gate_reason,
                }
                hit_delta = new_hit_delta
                p05_delta = new_p05_delta
                target_summary = f"稳健低换手（{clean_tier} · 效用门控保护）：核心仓位暂不硬压，仅执行尾仓清理与 C→A 低摩擦省费"

            verdict = _classify_goal_comparison_verdict(hit_delta, p05_delta, utility_gate_triggered=bool(utility_gate_info))
            goal_comparison = {
                "target_return_pct": round(float(target_return_pct), 1),
                "horizon_months": int(horizon_months),
                "tier": clean_tier,
                "before": before_eval,
                "after": after_eval,
                "hit_rate_delta_pct": hit_delta,
                "worst_return_delta_pct": p05_delta,
                "evaluation_basis": eval_basis,
                "verdict": verdict,
                "utility_gate": utility_gate_info,
            }
    except Exception:
        goal_comparison = None

    age_stats_reb = holding_age_service.compute_ledger_holding_age_stats(getattr(pm, "holdings", {}) or {})
    holding_age_advisory: Optional[Dict[str, Any]] = None
    if age_stats_reb["under_7d_count"] > 0:
        blocked_sell_count = sum(
            1
            for it in items
            if (
                "7天安全锁拦截" in str(it.get("action") or "")
                or "7天安全红线拦截" in str(it.get("safety_warning") or "")
                or "未满7天" in str(it.get("safety_warning") or "")
                or "未满7天" in str(it.get("reason") or "")
            )
        )
        if age_stats_reb["all_under_7d_placeholder"]:
            sugg_action = (
                "检测到绝大多数持仓持有天数不足7天（常见于截图导入未含买入日期），7天免罚护栏已暂停卖出调仓；"
                "若实际已持有满7天/1个月/1年，请先一键批量校准持有天数以解锁完整调仓建议。"
            )
        elif blocked_sell_count > 0:
            sugg_action = (
                f"当前有 {age_stats_reb['under_7d_count']} 只持仓未满7天（已拦截 {blocked_sell_count} 笔卖出/换仓建议以防 1.5% 惩罚赎回费）；"
                "如为历史存量老仓，可一键校准持有天数解锁。"
            )
        else:
            sugg_action = (
                f"当前有 {age_stats_reb['under_7d_count']} 只持仓未满7天，已启用 1.5% 惩罚赎回费保护；"
                "如为截图导入的老仓，可批量校准真实持有天数。"
            )
        holding_age_advisory = {
            "under_7d_count": age_stats_reb["under_7d_count"],
            "total_holdings": age_stats_reb["total_holdings"],
            "all_under_7d_placeholder": age_stats_reb["all_under_7d_placeholder"],
            "blocked_sell_count": blocked_sell_count,
            "suggested_action": sugg_action,
        }

    # 生成多维文字分析建议 + 操作级人文关怀语录 + 统一账户诊断（纯只读分析）
    advisory_narrative: Optional[Dict[str, Any]] = None
    humanistic_care: Optional[Dict[str, str]] = None
    rebalance_account_diagnosis: Optional[Dict[str, Any]] = None
    try:
        from rebalance_narrative import build_rebalance_advisory_narrative
        from consolidated_service import build_household_context
        _mlm_nar = MultiLedgerManager.get_instance()
        ledger_meta = next((x for x in (_mlm_nar.list_ledgers() or []) if x.get("id") == lid), {})
        ledger_name_str = str(ledger_meta.get("name") or lid)
        _reb_eq = round(float(getattr(pm, "total_equity", 0.0)), 2) if pm is not None else 0.0
        _reb_hh_ctx = build_household_context(_mlm_nar, lid, active_ledger_equity=_reb_eq)
        advisory_narrative = build_rebalance_advisory_narrative(
            ledger_id=lid,
            ledger_name=ledger_name_str,
            tier=clean_tier,
            target_source=clean_source,
            holdings=getattr(pm, "holdings", {}) or {},
            pm=pm,
            snap=snap,
            grouped=grouped,
            funding_summary=funding_summary,
            c_to_a_opportunities=res.get("c_to_a_opportunities") or [],
            goal_comparison=goal_comparison,
            holding_age_advisory=holding_age_advisory,
            household_context=_reb_hh_ctx,
        )
        humanistic_care = advisory_narrative.get("humanistic_care")
        rebalance_account_diagnosis = advisory_narrative.get("account_diagnosis")
    except Exception as exc:
        logger.warning("rebalance_narrative 生成跳过 (%s): %s", lid, exc)

    payload = {
        "ledger_id": lid,
        "tier": clean_tier,
        "target_source": clean_source,
        "target_summary": target_summary,
        "plan_mode": "对齐首页全市场方案" if clean_source == "full_market_solved" else ("存量瘦身重构" if lid == "combat_29_funds" else "动态股债平衡"),
        "is_empty": grouped["is_empty"],
        "goal_comparison": goal_comparison,
        "holding_age_advisory": holding_age_advisory,
        "advisory_narrative": advisory_narrative,
        "account_diagnosis": rebalance_account_diagnosis,
        "humanistic_care": humanistic_care,
        "operation_care_quote": humanistic_care,
        "groups": {
            "tail_sweep": {"title": grouped["tail_sweep"]["title"], "count": len(grouped["tail_items"]), "recovered_cash": grouped["tail_total_cash"], "items": grouped["tail_items"]},
            "c_replace": {"title": grouped["c_replace"]["title"], "count": len(grouped["c_items"]), "c_sell_count": grouped["c_replace"].get("c_sell_count", 0), "items": grouped["c_items"]},
            "core_trades": {"title": grouped["core_trades"]["title"], "count": len(grouped["core_items"]), "items": grouped["core_items"]},
            "buffer_hold": {"title": grouped["buffer_hold"]["title"], "count": len(grouped["hold_items"]), "items": grouped["hold_items"]},
        },
        "tail_sweep": {"title": grouped["tail_sweep"]["title"], "count": len(grouped["tail_items"]), "summary": grouped["tail_sweep"].get("summary_text", ""), "recovered_cash": grouped["tail_total_cash"], "items": grouped["tail_items"]},
        "c_replace": {"title": grouped["c_replace"]["title"], "count": len(grouped["c_items"]), "summary": grouped["c_replace"].get("summary_text", ""), "c_sell_count": grouped["c_replace"].get("c_sell_count", 0), "items": grouped["c_items"]},
        "core_trades": {"title": grouped["core_trades"]["title"], "count": len(grouped["core_items"]), "summary": grouped["core_trades"].get("summary_text", ""), "items": grouped["core_items"]},
        "buffer_hold": {"title": grouped["buffer_hold"]["title"], "count": len(grouped["hold_items"]), "summary": grouped["buffer_hold"].get("summary_text", ""), "items": grouped["hold_items"]},
        "quota_split_plans": quota_split_plans,
        "funding_summary": funding_summary,
        "c_to_a_opportunities": res.get("c_to_a_opportunities") or [],
        "dual_ac_holdings": res.get("dual_ac_holdings") or [],
        "locked_holdings_summary": res.get("locked_holdings_summary") or {},
        "cheat_sheet_lines": cheat_lines,
        "cheat_sheet_text": (
            (("\n".join(cheat_lines) if cheat_lines else "今日无需买卖操作。")
             + (f"\n\n【{humanistic_care.get('tag') or '投顾陪伴'}】{humanistic_care['quote']}"
                if (isinstance(humanistic_care, dict) and humanistic_care.get("quote"))
                else ""))
        ),
    }
    return _sanitize_v1_payload(payload)


@app.post("/api/v1/rebalance/execute")
def api_v1_rebalance_execute(req: RebalanceExecuteRequest) -> Dict[str, Any]:
    with _LEDGER_WRITE_LOCK:
        mlm, lid, pm, snap = _get_active_context(req.ledger_id)
        if req.confirm_backup:
            try:
                LedgerBackupVault.create_snapshot(reason=f"rebalance_execute_{lid}")
            except Exception as exc:
                logger.warning("rebalance/execute 备份快照跳过 (%s): %s", lid, exc)
        ledger_meta = next((x for x in (mlm.list_ledgers() or []) if x.get("id") == lid), {})
        exec_tier = str(ledger_meta.get("default_tier") or "C3").upper()
        tw = _target_weights_for_ledger(lid, snap, pm=pm, tier=exec_tier)
        res = StrategyBridge.generate_ai_rebalance_orders(
            pm.holdings,
            pm.available_cash,
            tw,
            pm=pm,
            mode=req.mode or "gentle",
            min_buffer_pct=3.0,
            c_replace="011613" if lid == "combat_29_funds" else None,
            core_anchor_code=_resolve_core_anchor_code(lid, tw),
        )
        items = res.get("items", []) if isinstance(res, dict) else []
        return _sanitize_v1_payload({
            "status": "ready",
            "ledger_id": lid,
            "mode": req.mode or "gentle",
            "order_count": len(items),
            "items": items,
            "summary": res.get("summary", ""),
        })


def _is_valid_fund_display_name(name: Any, code: str) -> bool:
    s = str(name or "").strip()
    if not s or s == code or s.startswith("公募基金_"):
        return False
    return True


def _resolve_cashflow_fund_name(
    code: str,
    item: Dict[str, Any],
    holdings: Dict[str, Any],
    cards_meta: Optional[Dict[str, Dict[str, Any]]] = None,
) -> str:
    """按 本地字段 -> 持仓 -> 求解器元数据 -> 策略池 -> 本地基金目录/交易规则 的顺序解析中文基金名，严禁慢速联网。"""
    for cand in (item.get("fund_name"), item.get("基金名称")):
        if _is_valid_fund_display_name(cand, code):
            return str(cand).strip()
    h_obj = holdings.get(code)
    if h_obj is not None:
        h_name = getattr(h_obj, "fund_name", "")
        if _is_valid_fund_display_name(h_name, code):
            return str(h_name).strip()
    if cards_meta:
        cm_name = (cards_meta.get(code) or {}).get("fund_name", "")
        if _is_valid_fund_display_name(cm_name, code):
            return str(cm_name).strip()
    pool_name = (CORE_STRATEGY_POOL.get(code) or {}).get("fund_name", "")
    if _is_valid_fund_display_name(pool_name, code):
        return str(pool_name).strip()
    try:
        from lookthrough_analyzer import _lookup_catalog_and_elite_meta
        cat_meta = _lookup_catalog_and_elite_meta(code)
        cat_name = (cat_meta or {}).get("fund_name", "")
        if _is_valid_fund_display_name(cat_name, code):
            return str(cat_name).strip()
    except Exception:
        pass
    try:
        tr_meta = StrategyBridge._load_trading_rules_map().get(code) or {}
        tr_name = tr_meta.get("fund_name", "")
        if _is_valid_fund_display_name(tr_name, code):
            return str(tr_name).strip()
    except Exception:
        pass
    return code


@app.post("/api/v1/cashflow/plan")
def api_v1_cashflow_plan(req: CashflowPlanRequest) -> Dict[str, Any]:
    mlm, lid, pm, snap = _get_active_context(req.ledger_id)
    eff_tier = str(req.tier or "").upper().strip()
    if eff_tier not in _RISK_TIER_META:
        eff_tier = _resolve_ledger_default_tier(lid, mlm)
    clean_source = str(req.target_source or "ledger_smooth").strip().lower()
    if clean_source not in ("ledger_smooth", "full_market_solved"):
        clean_source = "ledger_smooth"

    cards_meta: Dict[str, Dict[str, Any]] = {}
    if clean_source == "full_market_solved":
        from goal_driven_selector import solve_goal_driven_portfolio
        clean_model = str(req.model or "all_weather").strip().lower()
        if clean_model not in _QUANT_MODELS_META:
            clean_model = "all_weather"
        u_mode = str(req.universe_mode or "index_only").strip().lower()
        if u_mode not in ("full_market", "index_only"):
            u_mode = "index_only"
        n_funds = max(3, min(8, int(req.fund_count or 6)))
        t_ret = float(req.target_return_pct if req.target_return_pct is not None else 10.0)
        h_months = int(req.horizon_months if req.horizon_months is not None else 12)
        ex_list = _parse_code_list(req.exclude_codes)
        in_list = _parse_code_list(req.include_codes)
        solved = solve_goal_driven_portfolio(
            risk_level=eff_tier,
            fund_count=n_funds,
            model_id=clean_model,
            target_return_pct=t_ret,
            horizon_months=h_months,
            universe_mode=u_mode,
            market_snapshot=snap,
            force_recompute=False,
            exclude_codes=ex_list,
            include_codes=in_list,
        )
        tw = dict(solved["final_weights"])
        cards_meta = dict(solved.get("fund_cards_meta") or {})
    else:
        tw = _target_weights_for_ledger(lid, snap, pm=pm, tier=eff_tier)
    holdings = getattr(pm, "holdings", {}) or {}
    codes = list(holdings.keys())
    quotes_map = prefetch_batch_fund_quotes(codes) if codes else {}
    investable = cashflow_planner.enforce_liquidity_redline(pm.available_cash, req.get_reserve())
    dca = cashflow_planner.plan_incremental_investment(
        current_holdings=holdings,
        target_weights=tw,
        monthly_new_cash=req.get_monthly_cash(),
        plan_months=req.plan_months,
        available_cash=investable,
        quotes_or_nav_map=quotes_map,
    )
    inv_cash = float(investable.get("investable_cash", 0.0)) if isinstance(investable, dict) else float(investable or 0.0)
    bullets = cashflow_planner.generate_left_side_bullet_plan(
        investable_spare_cash=inv_cash + float(req.get_monthly_cash()) * int(req.plan_months),
        current_index_point=_safe_index_point(snap),
    )
    # 标准化 dca_plan.allocations 字段，同时保留原中文字段兼容旧调用方
    if isinstance(dca, dict) and isinstance(dca.get("allocations"), list):
        norm_allocs = []
        for it in dca["allocations"]:
            if not isinstance(it, dict):
                continue
            code = str(it.get("fund_code") or it.get("基金代码") or "").strip().zfill(6)
            fname = _resolve_cashflow_fund_name(code, it, holdings, cards_meta=cards_meta)
            m_amt = float(it.get("monthly_amount") or it.get("每月定投金额(元)") or it.get("amount") or 0.0)
            gap_amt = float(it.get("gap_amount") or it.get("当前市值缺口(元)") or 0.0)
            pct_raw = str(it.get("目标配置占比") or it.get("target_weight_pct") or "0").replace("%", "").strip()
            try:
                w_pct = float(pct_raw)
            except Exception:
                w_pct = 0.0
            merged = dict(it)
            merged.update({
                "fund_code": code,
                "fund_name": fname,
                "monthly_amount": round(m_amt, 2),
                "target_weight_pct": round(w_pct, 2),
                "gap_amount": round(gap_amt, 2),
                "reason": f"当前距目标权重缺口约 ¥{gap_amt:,.0f}，用新钱定向补齐免赎回费" if gap_amt > 0 else "按目标权重均衡定投",
            })
            norm_allocs.append(merged)
        dca = dict(dca)
        dca["allocations"] = norm_allocs
    return _sanitize_v1_payload({
        "ledger_id": lid,
        "target_source": clean_source,
        "tier": eff_tier,
        "liquidity_guard": investable,
        "dca_plan": dca,
        "left_side_bullets": bullets,
    })


@app.get("/api/v1/audit/trackers")
def api_v1_audit_trackers(ledger_id: Optional[str] = None) -> Dict[str, Any]:
    _, lid, pm, _ = _get_active_context(ledger_id)
    holdings = getattr(pm, "holdings", {}) or {}
    baseline = shadow_portfolio_tracker.get_shadow_baseline(lid) or {}
    shadow_codes = list((baseline.get("holdings") or {}).keys())
    all_codes = list(dict.fromkeys(list(holdings.keys()) + shadow_codes))
    quotes_map = prefetch_batch_fund_quotes(all_codes) if all_codes else {}
    nav_map: Dict[str, float] = {}
    for c in all_codes:
        q = quotes_map.get(c)
        q_nav = float(getattr(q, "official_nav", 0.0) or getattr(q, "gsz", 0.0) or getattr(q, "dwjz", 0.0) or 0.0) if q else 0.0
        if q_nav > 0.0:
            nav_map[c] = q_nav
        elif c in holdings:
            h = holdings[c]
            h_nav = float(getattr(h, "current_nav", 0.0) or getattr(h, "latest_nav", 0.0) or getattr(h, "cost_price", 0.0) or 0.0)
            if h_nav > 0.0:
                nav_map[c] = h_nav
    shadow_comp = shadow_portfolio_tracker.compare_live_vs_shadow(lid, holdings, nav_map)
    c300_q = fetch_realtime_index_quote("sh000300", use_cache=True) or {}
    c300_pt = float(c300_q.get("point") or 0.0) or None
    fwd_eval = forward_audit_logger.evaluate_forward_performance(current_nav_map=nav_map, current_hs300=c300_pt)
    logs = forward_audit_logger.load_decision_audit_log()
    import paper_trading_verifier as ptv
    three_way = ptv.compute_three_way_return_attribution(
        holdings=holdings,
        shadow_comp=shadow_comp,
        forward_audit=fwd_eval,
    )
    paper_summary = ptv.summarize_paper_trading_compact(ptv.load_public_paper_trading_ledger())
    return _sanitize_v1_payload({
        "ledger_id": lid,
        "shadow_tracker": shadow_comp,
        "forward_audit": fwd_eval,
        "three_way_attribution": three_way,
        "public_paper_trading": paper_summary,
        "recent_logs_count": len(logs),
        "recent_logs": logs[-30:],
    })


@app.get("/api/v1/audit/paper_trading")
def api_v1_audit_paper_trading() -> Dict[str, Any]:
    import paper_trading_verifier as ptv
    ledger = ptv.load_public_paper_trading_ledger()
    return _sanitize_v1_payload(ptv.summarize_paper_trading_compact(ledger))


def _is_live_private_audit_ledger_meta(meta: Dict[str, Any]) -> bool:
    lid = str(meta.get("id", "") or "").strip()
    if not lid:
        return False
    ltype = str(meta.get("type", "live") or "live").lower().strip()
    if bool(meta.get("is_ephemeral_test", False)):
        return False
    if ltype in ("sandbox", "demo", "test"):
        return False
    if lid == "combat_29_funds":
        return False
    lid_low = lid.lower()
    if lid_low.startswith(("demo_", "test_", "sandbox_")) or "ephemeral" in lid_low:
        return False
    return True


def _collect_fast_quotes_and_nav_map(holdings: Dict[str, Any], extra_codes: Optional[List[str]] = None) -> Tuple[Dict[str, Any], Dict[str, float]]:
    h_codes = list((holdings or {}).keys())
    all_codes = list(dict.fromkeys(h_codes + list(extra_codes or [])))
    quotes_map = prefetch_batch_fund_quotes(all_codes) if all_codes else {}
    nav_map: Dict[str, float] = {}
    for c in all_codes:
        q = quotes_map.get(c)
        q_nav = float(getattr(q, "official_nav", 0.0) or getattr(q, "gsz", 0.0) or getattr(q, "dwjz", 0.0) or 0.0) if q else 0.0
        if q_nav > 0.0:
            nav_map[c] = q_nav
        elif holdings and c in holdings:
            h = holdings[c]
            h_nav = float(getattr(h, "current_nav", 0.0) or getattr(h, "latest_nav", 0.0) or getattr(h, "cost_price", 0.0) or 0.0)
            if h_nav > 0.0:
                nav_map[c] = h_nav
    return quotes_map, nav_map


@app.get("/api/v1/audit/private_verdict")
def api_v1_audit_private_verdict(
    ledger_id: Optional[str] = None,
    tier: str = "C3",
) -> Dict[str, Any]:
    import private_advice_auditor

    _, lid, pm, _ = _get_active_context(ledger_id)
    clean_tier = str(tier or "C3").upper().strip()
    if clean_tier not in _RISK_TIER_META:
        clean_tier = "C3"
    holdings = getattr(pm, "holdings", {}) or {}
    baseline = shadow_portfolio_tracker.get_shadow_baseline(lid) or {}
    shadow_codes = list((baseline.get("holdings") or {}).keys())
    _, nav_map = _collect_fast_quotes_and_nav_map(holdings, extra_codes=shadow_codes)
    verdict = private_advice_auditor.evaluate_private_four_dimensions(
        ledger_id=lid,
        pm=pm,
        current_nav_map=nav_map,
        tier=clean_tier,
    )
    return _sanitize_v1_payload(verdict)


@app.post("/api/v1/audit/private_snapshot")
def api_v1_audit_private_snapshot(req: PrivateAuditSnapshotRequest) -> Dict[str, Any]:
    import private_advice_auditor

    clean_tier = str(req.tier or "C3").upper().strip()
    if clean_tier not in _RISK_TIER_META:
        clean_tier = "C3"

    with _LEDGER_WRITE_LOCK:
        mlm = MultiLedgerManager.get_instance()
        snap = StrategyBridge.get_latest_market_snapshot(force_reload=False)
        targets: List[Tuple[str, Any]] = []

        if req.record_all_live:
            for meta in mlm.list_ledgers():
                if not _is_live_private_audit_ledger_meta(meta):
                    continue
                lid = str(meta.get("id", "")).strip()
                try:
                    pm_item = mlm.get_pm(lid)
                except Exception:
                    continue
                if len(getattr(pm_item, "holdings", {}) or {}) > 0:
                    targets.append((lid, pm_item))
        else:
            _, lid, pm_item, _ = _get_active_context(req.ledger_id)
            targets.append((lid, pm_item))

        recorded_ledgers: List[Dict[str, Any]] = []
        for lid, pm_item in targets:
            holdings = getattr(pm_item, "holdings", {}) or {}
            quotes_map, _ = _collect_fast_quotes_and_nav_map(holdings)
            tw = _target_weights_for_ledger(lid, snap, pm=pm_item, tier=clean_tier)
            reb_res = StrategyBridge.generate_ai_rebalance_orders(
                holdings,
                float(getattr(pm_item, "available_cash", 0.0) or 0.0),
                tw,
                pm=pm_item,
                mode="gentle",
                min_buffer_pct=3.0,
                c_replace=_detect_c_replace_code(lid, holdings),
                core_anchor_code=_resolve_core_anchor_code(lid, tw),
            )
            rec = private_advice_auditor.record_ledger_advice_snapshot(
                ledger_id=lid,
                pm=pm_item,
                tier=clean_tier,
                market_snapshot=snap,
                rebalance_result=reb_res,
                quotes_map=quotes_map,
                force_update_same_day=bool(req.force_update_same_day),
            )
            if isinstance(rec, dict):
                recorded_ledgers.append(rec)

        gates = [str(r.get("quality_gate") or "").upper() for r in recorded_ledgers]
        if not recorded_ledgers:
            overall_gate = "EMPTY"
        elif any(g == "DEGRADED" for g in gates):
            overall_gate = "DEGRADED"
        elif all(g == "VERIFIED" for g in gates if g):
            overall_gate = "VERIFIED"
        else:
            overall_gate = gates[0] if gates and gates[0] else "UNKNOWN"

        head_sha = ""
        for r in reversed(recorded_ledgers):
            h = str(r.get("head_sha256") or r.get("record_sha256") or r.get("sha256") or "").strip()
            if h:
                head_sha = h
                break

        return _sanitize_v1_payload({
            "recorded": len(recorded_ledgers) > 0,
            "record_all_live": bool(req.record_all_live),
            "tier": clean_tier,
            "recorded_count": len(recorded_ledgers),
            "recorded_ledgers": recorded_ledgers,
            "quality_gate": overall_gate,
            "head_sha256": head_sha,
        })


@app.post("/api/v1/shadow/freeze")
def api_v1_shadow_freeze(req: ShadowFreezeRequest) -> Dict[str, Any]:
    with _LEDGER_WRITE_LOCK:
        _, lid, pm, _ = _get_active_context(req.ledger_id)
        holdings = getattr(pm, "holdings", {}) or {}
        if not holdings:
            raise HTTPException(status_code=400, detail=f"账本持仓为空，无法冻结躺平影子基准: {lid}")
        b_name = req.baseline_name or f"{lid} 原始躺平基准线"
        quotes_map = {}
        try:
            quotes_map = prefetch_batch_fund_quotes(list(holdings.keys())) or {}
        except Exception:
            quotes_map = {}
        spec_path = shadow_portfolio_tracker.freeze_shadow_baseline(
            lid,
            holdings,
            baseline_name=b_name,
            available_cash=float(getattr(pm, "available_cash", 0.0) or 0.0),
            in_transit_cash=float(getattr(pm, "in_transit_cash", 0.0) or 0.0),
            pm=pm,
            quotes_or_nav_map=quotes_map,
        )
        baseline = shadow_portfolio_tracker.get_shadow_baseline(lid) or {}
        return _sanitize_v1_payload({
            "frozen": True,
            "ledger_id": lid,
            "baseline_name": baseline.get("baseline_name", b_name),
            "frozen_date": baseline.get("frozen_date", ""),
            "frozen_timestamp": baseline.get("frozen_timestamp", ""),
            "holdings_count": int(baseline.get("holdings_count", len(holdings))),
            "initial_total_market_value": float(baseline.get("initial_total_market_value", 0.0)),
            "baseline_path": str(spec_path),
        })


class CreateBackupRequest(BaseModel):
    reason: Optional[str] = "手动冷备快照"


@app.get("/api/v1/backups")
def api_v1_list_backups() -> Dict[str, Any]:
    raw_snaps = LedgerBackupVault.list_snapshots()
    snaps = []
    for s in raw_snaps:
        reason_str = str(s.get("reason", ""))
        sid_str = str(s.get("snapshot_id", ""))
        if any(tok in reason_str.lower() or tok in sid_str.lower() for tok in ("g29_gate_test", "test_rollback", "pytest")):
            continue
        item = dict(s)
        item["display_reason"] = _humanize_backup_reason(reason_str)
        snaps.append(item)
    return _sanitize_v1_payload({"count": len(snaps), "snapshots": snaps})


@app.post("/api/v1/backups")
def api_v1_create_backup(req: Optional[CreateBackupRequest] = None) -> Dict[str, Any]:
    with _LEDGER_WRITE_LOCK:
        reason = str((req.reason if req and req.reason else "手动冷备快照")).strip() or "手动冷备快照"
        snap_dir = LedgerBackupVault.create_snapshot(reason=reason)
        return _sanitize_v1_payload({
            "created": True,
            "snapshot_id": snap_dir.name,
            "reason": reason,
            "display_reason": _humanize_backup_reason(reason),
        })


@app.post("/api/v1/backups/restore")
def api_v1_restore_backup(req: RestoreBackupRequest) -> Dict[str, Any]:
    with _LEDGER_WRITE_LOCK:
        ok = LedgerBackupVault.restore_snapshot(req.snapshot_id)
        if not ok:
            raise HTTPException(status_code=400, detail=f"快照恢复失败: {req.snapshot_id}")
        try:
            MultiLedgerManager.get_instance()._pm_cache.clear()
        except Exception:
            pass
        _invalidate_overview_cache()
        return _sanitize_v1_payload({"restored": True, "snapshot_id": req.snapshot_id})


@app.post("/api/v1/import/text")
def api_v1_import_text(req: ImportTextRequest) -> Dict[str, Any]:
    if not str(req.text or "").strip():
        raise HTTPException(status_code=400, detail="导入文本不能为空")
    with _LEDGER_WRITE_LOCK:
        _, lid, pm, _ = _get_active_context(req.ledger_id)
        parsed = pm.parse_smart_text_holdings(req.text)
        applied = False
        undo_snapshot_id = None
        if req.mode in ("merge", "overwrite") and parsed:
            snap_dir = LedgerBackupVault.create_snapshot(reason=f"api_import_text_{lid}")
            undo_snapshot_id = snap_dir.name
            is_overwrite = (req.mode == "overwrite")
            pm.import_from_smart_text(
                parsed,
                available_cash=float(req.available_cash if req.available_cash is not None else (pm.available_cash if is_overwrite else 0.0)),
                replace_existing=is_overwrite,
            )
            if not is_overwrite and req.available_cash is not None:
                pm.available_cash = round(max(0.0, float(req.available_cash)), 2)
            pm.save_state()
            _invalidate_overview_cache(lid)
            applied = True
        return _sanitize_v1_payload({
            "ledger_id": lid,
            "mode": req.mode,
            "applied": applied,
            "parsed_count": len(parsed),
            "items": parsed,
            "undo_snapshot_id": undo_snapshot_id,
            "undo_summary": f"已导入 {len(parsed)} 只持仓" if applied else None,
        })


async def _extract_ocr_request_inputs(request: Request):
    ctype = str(request.headers.get("content-type", "")).lower()
    ledger_id: Optional[str] = None
    mode = "preview"
    image_bytes = b""

    if "multipart/form-data" in ctype:
        form = await request.form()
        up_file = form.get("file")
        if up_file is not None and hasattr(up_file, "read"):
            image_bytes = await up_file.read()
        ledger_id = str(form.get("ledger_id")) if form.get("ledger_id") else None
        if form.get("mode"):
            mode = str(form.get("mode"))
    else:
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"无效的 JSON 请求体: {exc}")
        if isinstance(body, dict):
            ledger_id = body.get("ledger_id")
            mode = str(body.get("mode", "preview"))
            b64 = str(body.get("image_base64", "") or "")
            if "," in b64:
                b64 = b64.split(",", 1)[1]
            if b64:
                try:
                    image_bytes = base64.b64decode(b64)
                except Exception:
                    raise HTTPException(status_code=400, detail="无效的 image_base64 编码")
    return ledger_id, mode, image_bytes


@app.post("/api/v1/import/ocr")
def api_v1_import_ocr(request: Request) -> Dict[str, Any]:
    ledger_id, mode, image_bytes = anyio.from_thread.run(_extract_ocr_request_inputs, request)
    if not image_bytes:
        raise HTTPException(status_code=400, detail="未上传有效的截图文件")

    with _LEDGER_WRITE_LOCK:
        _, lid, pm, _ = _get_active_context(ledger_id)
        account_name: Optional[str] = None
        declared_total_mv: Optional[float] = None
        declared_cash: Optional[float] = None
        in_transit_notes: List[str] = []
        sum_check_diff: Optional[float] = None
        sum_check_warning: Optional[str] = None
        try:
            import ocr_importer as _ocr_mod
            if hasattr(_ocr_mod, "parse_batch_screenshots_ocr"):
                batch_res = _ocr_mod.parse_batch_screenshots_ocr([("upload.png", image_bytes)])
                accs = (batch_res or {}).get("accounts") or []
                if accs:
                    a0 = accs[0]
                    account_name = a0.get("account_name")
                    declared_total_mv = a0.get("declared_total_mv")
                    declared_cash = a0.get("declared_cash")
                    in_transit_notes = list(a0.get("in_transit_notes") or [])
                    sum_check_diff = a0.get("sum_check_diff")
                    sum_check_warning = a0.get("sum_check_warning")
                parsed = list((batch_res or {}).get("all_items") or [])
            else:
                parsed = pm.parse_screenshot_ocr_holdings(image_bytes)
        except Exception as exc:
            logger.exception("OCR 截图解析失败 (%s): %s", lid, exc)
            raise HTTPException(status_code=422, detail=f"截图 OCR 解析异常: {exc}")

        sum_mv = round(sum(float(it.get("market_value") or it.get("amount") or 0.0) for it in parsed if isinstance(it, dict)), 2)
        if declared_total_mv is not None and sum_check_diff is None:
            sum_check_diff = round(sum_mv - float(declared_total_mv), 2)
            if abs(sum_check_diff) > 0.05:
                sum_check_warning = f"识别合计 ¥{sum_mv:,.2f} 与截图声明总额 ¥{float(declared_total_mv):,.2f} 相差 ¥{sum_check_diff:+,.2f}"

        applied = False
        undo_snapshot_id = None
        if mode in ("merge", "overwrite") and parsed:
            snap_dir = LedgerBackupVault.create_snapshot(reason=f"api_import_ocr_{lid}")
            undo_snapshot_id = snap_dir.name
            is_overwrite = (mode == "overwrite")
            pm.import_from_smart_text(parsed, available_cash=(pm.available_cash if is_overwrite else 0.0), replace_existing=is_overwrite)
            pm.save_state()
            _invalidate_overview_cache(lid)
            applied = True

        return _sanitize_v1_payload({
            "ledger_id": lid,
            "mode": mode,
            "applied": applied,
            "parsed_count": len(parsed),
            "items": parsed,
            "account_name": account_name,
            "declared_total_mv": declared_total_mv,
            "declared_cash": declared_cash,
            "in_transit_notes": in_transit_notes,
            "sum_mv": sum_mv,
            "sum_check_diff": sum_check_diff,
            "sum_check_warning": sum_check_warning,
            "undo_snapshot_id": undo_snapshot_id,
        })


async def _extract_ocr_batch_inputs(request: Request) -> List[Tuple[str, bytes]]:
    ctype = str(request.headers.get("content-type", "")).lower()
    files_payload: List[Tuple[str, bytes]] = []
    if "multipart/form-data" in ctype:
        form = await request.form()
        multi_items = form.getlist("files") + form.getlist("file")
        for item in multi_items:
            if item is not None and hasattr(item, "read"):
                raw_bytes = await item.read()
                if raw_bytes:
                    fname = str(getattr(item, "filename", "") or f"screenshot_{len(files_payload) + 1}.png")
                    files_payload.append((fname, raw_bytes))
    else:
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"无效的 JSON 请求体: {exc}")
        if isinstance(body, dict):
            raw_list = body.get("files") or []
            for idx, entry in enumerate(raw_list):
                if not isinstance(entry, dict):
                    continue
                b64 = str(entry.get("image_base64") or entry.get("content") or "")
                if "," in b64:
                    b64 = b64.split(",", 1)[1]
                if b64:
                    try:
                        files_payload.append((str(entry.get("filename") or f"screenshot_{idx + 1}.png"), base64.b64decode(b64)))
                    except Exception:
                        continue
    return files_payload


@app.post("/api/v1/import/ocr_batch")
def api_v1_import_ocr_batch(request: Request) -> Dict[str, Any]:
    """多图批量离线 OCR + 自动按账户分组校验接口。"""
    files_payload = anyio.from_thread.run(_extract_ocr_batch_inputs, request)
    if not files_payload:
        raise HTTPException(status_code=400, detail="未上传有效的截图文件列表")

    t0 = time.perf_counter()
    try:
        import ocr_importer as _ocr_mod
        if hasattr(_ocr_mod, "parse_batch_screenshots_ocr"):
            batch_res = _ocr_mod.parse_batch_screenshots_ocr(files_payload)
            if isinstance(batch_res, dict) and "accounts" in batch_res:
                batch_res.setdefault("total_files", len(files_payload))
                all_items = batch_res.get("all_items")
                if all_items is None:
                    all_items = [it for acc in (batch_res.get("accounts") or []) for it in (acc.get("items") or [])]
                    batch_res["all_items"] = all_items
                batch_res.setdefault("total_items", len(all_items))
                batch_res.setdefault("total_elapsed_ms", round((time.perf_counter() - t0) * 1000))
                return _sanitize_v1_payload(batch_res)

        # 兼容降级：若 ocr_importer 尚未提供批量函数，则逐图调用单图解析并按文件聚合
        _, _, pm, _ = _get_active_context(None)
        accounts: List[Dict[str, Any]] = []
        all_items: List[Dict[str, Any]] = []
        for idx, (fname, raw_bytes) in enumerate(files_payload):
            st = time.perf_counter()
            items = pm.parse_screenshot_ocr_holdings(raw_bytes) or []
            sum_mv = round(sum(float(it.get("market_value") or it.get("amount") or 0.0) for it in items if isinstance(it, dict)), 2)
            acc_name = Path(fname).stem.strip() or f"导入账户 {idx + 1}"
            accounts.append({
                "account_name": acc_name,
                "declared_total_mv": None,
                "declared_cash": None,
                "in_transit_notes": [],
                "items": items,
                "sum_mv": sum_mv,
                "sum_check_diff": None,
                "sum_check_warning": None,
                "elapsed_ms": round((time.perf_counter() - st) * 1000),
            })
            all_items.extend(items)
        return _sanitize_v1_payload({
            "accounts": accounts,
            "all_items": all_items,
            "total_files": len(files_payload),
            "total_items": len(all_items),
            "total_elapsed_ms": round((time.perf_counter() - t0) * 1000),
        })
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("批量 OCR 截图解析失败: %s", exc)
        raise HTTPException(status_code=422, detail=f"批量 OCR 解析异常: {exc}")


def _load_user_holdings_lakehouse():
    """延迟加载 user_holdings_lakehouse 模块（兼容 AGY2_FundAdvisory 包路径与 sys.modules 单测替身）。"""
    for mod_name in ("user_holdings_lakehouse", "AGY2_FundAdvisory.user_holdings_lakehouse"):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            return mod
    try:
        import user_holdings_lakehouse as _uhl
        return _uhl
    except Exception:
        try:
            from AGY2_FundAdvisory import user_holdings_lakehouse as _uhl
            return _uhl
        except Exception:
            return None


def _trigger_background_holdings_nav_sync(fund_codes: List[str]) -> bool:
    """导入提交成功后在后台守护线程非阻塞补齐持仓历史净值（单测/离线模式下安全跳过）。"""
    norm_codes = sorted({str(c).strip().zfill(6) for c in (fund_codes or []) if re.match(r"^\d{6}$", str(c).strip().zfill(6))})
    if not norm_codes:
        return False
    if os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules or os.environ.get("AGY2_OFFLINE_MODE") == "1":
        return False

    def _worker() -> None:
        try:
            uhl = _load_user_holdings_lakehouse()
            if uhl is not None and hasattr(uhl, "sync_user_holdings_nav_matrix"):
                uhl.sync_user_holdings_nav_matrix(norm_codes, force=False)
                _invalidate_overview_cache(None)
        except Exception as exc:
            logger.debug("后台自动补齐持仓历史净值失败（可稍后手动触发）: %s", exc)

    t = threading.Thread(target=_worker, name="agy2-bg-holdings-nav-sync", daemon=True)
    t.start()
    return True


def _clean_import_items(
    raw_items: List[Dict[str, Any]],
    fallback_hd: Optional[int] = None,
) -> List[Dict[str, Any]]:
    clean_items: List[Dict[str, Any]] = []
    today_dt = datetime.now().date()
    for raw in (raw_items or []):
        if not isinstance(raw, dict):
            continue
        code = str(raw.get("fund_code") or raw.get("code") or "").strip()
        if code.isdigit():
            code = code.zfill(6)
        if not re.match(r"^\d{6}$", code):
            continue
        mv = float(raw.get("market_value") or raw.get("amount") or 0.0)
        sh = float(raw.get("shares") or 0.0)
        if mv <= 0 and sh <= 0:
            continue
        row = dict(raw)
        row["fund_code"] = code
        row["fund_name"] = str(raw.get("fund_name") or raw.get("name") or code).strip()
        if mv > 0:
            row["market_value"] = round(mv, 2)
        if sh > 0:
            row["shares"] = round(sh, 4)

        # 优先尊重明确传入的 confirm_date / first_buy_date，其次尊重非占位行级 holding_days，
        # 若行级 holding_days 仅为 OCR 占位估计（holding_days_estimated=True）且调用方指定了 default_holding_days，
        # 则以 default_holding_days 覆盖占位值，杜绝被静默打回 1 天或 3 天！
        raw_cdate = str(raw.get("confirm_date") or raw.get("first_buy_date") or "").strip()
        resolved_hd: Optional[int] = None
        resolved_cdate: Optional[str] = None
        if raw_cdate:
            try:
                c_dt = datetime.strptime(raw_cdate[:10], "%Y-%m-%d").date()
                resolved_hd = max(0, (today_dt - c_dt).days)
                resolved_cdate = c_dt.strftime("%Y-%m-%d")
            except Exception:
                pass
        is_estimated_row = bool(raw.get("holding_days_estimated", False))
        if resolved_hd is None:
            if raw.get("holding_days") is not None and not (is_estimated_row and fallback_hd is not None):
                resolved_hd = max(0, int(raw.get("holding_days")))
            elif fallback_hd is not None:
                resolved_hd = max(0, int(fallback_hd))
            elif raw.get("holding_days") is not None:
                resolved_hd = max(0, int(raw.get("holding_days")))
        if resolved_hd is not None:
            row["holding_days"] = resolved_hd
            row["first_buy_date"] = resolved_cdate or (today_dt - timedelta(days=resolved_hd)).strftime("%Y-%m-%d")
        clean_items.append(row)
    return clean_items


def _enforce_imported_holding_days(pm: Any, clean_items: List[Dict[str, Any]]) -> None:
    """导入后精确落位每只标的的 holding_days / buy_date / first_buy_date / safety_lock，杜绝被合并逻辑静默回退。"""
    today_dt = datetime.now().date()
    holdings = getattr(pm, "holdings", None) or {}
    for row in clean_items:
        code = row.get("fund_code")
        if not code or code not in holdings:
            continue
        if row.get("holding_days") is None:
            continue
        hd = max(0, int(row["holding_days"]))
        bdate = str(row.get("first_buy_date") or "").strip() or (today_dt - timedelta(days=hd)).strftime("%Y-%m-%d")
        h = holdings[code]
        h.first_buy_date = bdate
        batches = list(getattr(h, "batches", None) or [])
        if batches:
            for b in batches:
                b.buy_date = bdate
                b.holding_days = hd
                b.safety_lock = (hd < 7)
        else:
            from AGY2_FundAdvisory.domain_models import HoldingBatch
            h.batches = [
                HoldingBatch(
                    batch_id=f"B_IMP_{code}_001",
                    buy_date=bdate,
                    shares=float(getattr(h, "shares", 0.0)),
                    cost_nav=float(getattr(h, "cost_price", 1.0)),
                    fee=0.0,
                    holding_days=hd,
                    safety_lock=(hd < 7),
                    notes=f"导入校准持有期 ({hd}天)",
                )
            ]


class ImportCommitRequest(BaseModel):
    ledger_id: Optional[str] = None
    mode: str = "merge"  # merge | overwrite
    available_cash: Optional[float] = None
    default_holding_days: Optional[int] = None
    assume_over_7d: bool = False
    auto_sync_nav: bool = True
    items: List[Dict[str, Any]] = []


class BatchAccountCommitItem(BaseModel):
    account_name: str
    ledger_id: Optional[str] = None
    ledger_type: str = "live"
    mode: str = "merge"
    available_cash: Optional[float] = None
    default_holding_days: Optional[int] = None
    assume_over_7d: bool = False
    items: List[Dict[str, Any]] = []


class ImportCommitBatchAccountsRequest(BaseModel):
    mode: str = "merge"
    default_holding_days: Optional[int] = None
    assume_over_7d: bool = False
    auto_sync_nav: bool = True
    accounts: List[BatchAccountCommitItem] = []


@app.post("/api/v1/import/commit")
def api_v1_import_commit(req: ImportCommitRequest) -> Dict[str, Any]:
    """将用户在预览核对表中校对/删改后的最终持仓列表精确写入账本（100% 所见即所写，写入前自动冷备）。"""
    fallback_hd: Optional[int] = None
    if req.default_holding_days is not None:
        fallback_hd = max(0, int(req.default_holding_days))
    elif req.assume_over_7d:
        fallback_hd = 30
    clean_items = _clean_import_items(req.items or [], fallback_hd=fallback_hd)

    if not clean_items:
        raise HTTPException(status_code=400, detail="没有有效的待写入基金记录")

    write_mode = "overwrite" if str(req.mode or "merge").strip().lower() == "overwrite" else "merge"
    with _LEDGER_WRITE_LOCK:
        _, lid, pm, _ = _get_active_context(req.ledger_id)
        snap_dir = LedgerBackupVault.create_snapshot(reason=f"api_import_commit_{lid}")
        is_overwrite = (write_mode == "overwrite")
        pm.import_from_smart_text(
            clean_items,
            available_cash=float(req.available_cash if (is_overwrite and req.available_cash is not None) else (pm.available_cash if is_overwrite else 0.0)),
            replace_existing=is_overwrite,
        )
        _enforce_imported_holding_days(pm, clean_items)
        if not is_overwrite and req.available_cash is not None:
            pm.available_cash = round(max(0.0, float(req.available_cash)), 2)
        pm.save_state()
        _invalidate_overview_cache(lid)
        mode_cn = "全量覆盖" if is_overwrite else "合并写入"

    if req.auto_sync_nav:
        _trigger_background_holdings_nav_sync([it["fund_code"] for it in clean_items])

    return _sanitize_v1_payload({
        "ledger_id": lid,
        "mode": write_mode,
        "applied": True,
        "committed_count": len(clean_items),
        "undo_snapshot_id": snap_dir.name,
        "undo_summary": f"已{mode_cn} {len(clean_items)} 只持仓",
    })


@app.post("/api/v1/import/commit_batch_accounts")
def api_v1_import_commit_batch_accounts(req: ImportCommitBatchAccountsRequest) -> Dict[str, Any]:
    """一键将核对后的多个分账组分别自动新建/匹配账本并原子写入（每次写前冷备）。"""
    if not req.accounts:
        raise HTTPException(status_code=400, detail="没有待提交的分账组")

    results: List[Dict[str, Any]] = []
    total_committed = 0
    all_committed_codes: List[str] = []

    with _LEDGER_WRITE_LOCK:
        mlm = MultiLedgerManager.get_instance()
        for acc in req.accounts:
            acc_name = str(acc.account_name or "").strip() or "未命名导入账户"
            fallback_hd: Optional[int] = None
            if acc.default_holding_days is not None:
                fallback_hd = max(0, int(acc.default_holding_days))
            elif acc.assume_over_7d:
                fallback_hd = 30
            elif req.default_holding_days is not None:
                fallback_hd = max(0, int(req.default_holding_days))
            elif req.assume_over_7d:
                fallback_hd = 30

            clean_items = _clean_import_items(acc.items or [], fallback_hd=fallback_hd)
            if not clean_items:
                continue

            created_new = False
            target_lid = str(acc.ledger_id or "").strip() or None
            if target_lid and not mlm.get_ledger_meta(target_lid):
                target_lid = None

            if not target_lid:
                existing = next(
                    (l for l in mlm.list_ledgers() if str(l.get("name", "")).strip() == acc_name),
                    None,
                )
                if existing:
                    target_lid = str(existing.get("id"))
                else:
                    init_cash = round(max(0.0, float(acc.available_cash or 0.0)), 2)
                    ltype = acc.ledger_type if acc.ledger_type in ("live", "sandbox", "family") else "live"
                    target_lid = mlm.create_ledger(
                        name=acc_name,
                        base_cash=init_cash,
                        ledger_type=ltype,
                        description=f"批量 OCR 分账导入：{acc_name}",
                    )
                    created_new = True

            write_mode = "overwrite" if str(acc.mode or req.mode or "merge").strip().lower() == "overwrite" else "merge"
            is_overwrite = (write_mode == "overwrite")
            pm = mlm.get_pm(target_lid)
            snap_dir = LedgerBackupVault.create_snapshot(reason=f"api_import_batch_{target_lid}")
            cash_arg = float(
                acc.available_cash
                if (is_overwrite and acc.available_cash is not None)
                else (pm.available_cash if is_overwrite else 0.0)
            )
            pm.import_from_smart_text(
                clean_items,
                available_cash=cash_arg,
                replace_existing=is_overwrite,
            )
            _enforce_imported_holding_days(pm, clean_items)
            if not is_overwrite and acc.available_cash is not None:
                pm.available_cash = round(max(0.0, float(acc.available_cash)), 2)
            pm.save_state()
            _invalidate_overview_cache(target_lid)
            total_committed += len(clean_items)
            all_committed_codes.extend(it["fund_code"] for it in clean_items)
            results.append({
                "account_name": acc_name,
                "ledger_id": target_lid,
                "created_new": created_new,
                "mode": write_mode,
                "committed_count": len(clean_items),
                "available_cash": round(float(getattr(pm, "available_cash", 0.0) or 0.0), 2),
                "undo_snapshot_id": snap_dir.name,
            })

    if not results:
        raise HTTPException(status_code=400, detail="没有有效的待写入分账基金记录")

    if req.auto_sync_nav:
        _trigger_background_holdings_nav_sync(all_committed_codes)

    return _sanitize_v1_payload({
        "applied": True,
        "committed_accounts": len(results),
        "total_committed_items": total_committed,
        "undo_snapshot_id": results[-1]["undo_snapshot_id"],
        "undo_summary": f"已分账写入 {len(results)} 个账户共 {total_committed} 只持仓",
        "results": results,
    })


@app.post("/api/v1/import/ocr_batch_commit")
def api_v1_import_ocr_batch_commit(req: ImportCommitBatchAccountsRequest) -> Dict[str, Any]:
    """批量 OCR 分账提交契约别名（等价于 /api/v1/import/commit_batch_accounts）。"""
    return api_v1_import_commit_batch_accounts(req)


class BulkHoldingDaysRequest(BaseModel):
    ledger_id: Optional[str] = None
    apply_all_live: bool = False
    fund_codes: Optional[List[str]] = None
    only_under_days: Optional[int] = None
    holding_days: Optional[int] = None
    confirm_date: Optional[str] = None


@app.post("/api/v1/holdings/bulk_holding_days")
def api_v1_holdings_bulk_holding_days(req: BulkHoldingDaysRequest) -> Dict[str, Any]:
    """批量校准持仓持有天数/份额确认日（写前自动冷备，严格零修改份额/市值/成本，实时失效概览缓存）。"""
    with _LEDGER_WRITE_LOCK:
        try:
            res = holding_age_service.bulk_update_holding_days(
                mlm=MultiLedgerManager.get_instance(),
                ledger_id=req.ledger_id,
                apply_all_live=bool(req.apply_all_live),
                fund_codes=req.fund_codes,
                only_under_days=req.only_under_days,
                holding_days=req.holding_days,
                confirm_date=req.confirm_date,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        _invalidate_overview_cache(None)
        return _sanitize_v1_payload(res)


class HoldingsReconcileRequest(BaseModel):
    ledger_id: Optional[str] = None
    updates: Any = []
    dry_run: bool = True
    default_holding_days: Optional[int] = None


class BatchDeleteHoldingsRequest(BaseModel):
    ledger_id: Optional[str] = None
    fund_codes: List[str] = []
    reason: Optional[str] = None


@app.post("/api/v1/holdings/reconcile")
def api_v1_holdings_reconcile(req: HoldingsReconcileRequest) -> Dict[str, Any]:
    with _LEDGER_WRITE_LOCK:
        _, lid, pm, _ = _get_active_context(req.ledger_id)
        raw_updates = req.updates
        norm_updates: Dict[str, Dict[str, Any]] = {}
        if isinstance(raw_updates, list):
            for item in raw_updates:
                if isinstance(item, dict):
                    c = str(item.get("fund_code") or item.get("code") or "").strip().zfill(6)
                    if c:
                        norm_updates[c] = item
        elif isinstance(raw_updates, dict):
            for k, v in raw_updates.items():
                c = str(k).strip().zfill(6)
                if isinstance(v, dict):
                    norm_updates[c] = v
                elif isinstance(v, (int, float)):
                    norm_updates[c] = {"shares": float(v)}

        diff_res = execution_tracker.reconcile_incremental_holdings_diff(getattr(pm, "holdings", {}), norm_updates)

        applied = False
        undo_snapshot_id = None
        modified_codes: List[str] = []
        if not req.dry_run and norm_updates:
            snap_dir = LedgerBackupVault.create_snapshot(reason=f"api_reconcile_{lid}")
            undo_snapshot_id = snap_dir.name
            today_dt = datetime.now().date()
            from AGY2_FundAdvisory.domain_models import HoldingBatch
            for code, upd in norm_updates.items():
                curr = pm.holdings.get(code)
                mode = str(upd.get("mode") or "overwrite").strip().lower()
                is_append = (mode == "append" or bool(upd.get("append_batch", False)))

                # 解析最新净值（优先传入 -> 存量净值 -> 1.0）
                existing_nav = float(getattr(curr, "current_nav", 1.0) or 1.0) if curr else 1.0
                nav = float(upd.get("current_nav") or existing_nav or 1.0)
                if nav <= 0:
                    nav = existing_nav if existing_nav > 0 else 1.0

                # 支持双模输入：按金额(+盈亏) 或 按份额(+成本净值)
                mv_in = upd.get("market_value")
                if mv_in is None:
                    mv_in = upd.get("amount")
                sh_in = upd.get("shares")
                cp_in = upd.get("cost_price")
                pnl_in = upd.get("floating_pnl")

                if mv_in is not None and float(mv_in) > 0 and (sh_in is None or str(upd.get("input_mode") or "").lower() == "amount"):
                    mv_val = float(mv_in)
                    shares_val = round(mv_val / nav, 4)
                    if pnl_in is not None and str(pnl_in).strip() != "":
                        cost_basis = max(0.01, mv_val - float(pnl_in))
                        cost_val = round(cost_basis / max(shares_val, 1e-6), 4)
                    elif cp_in is not None and float(cp_in) > 0:
                        cost_val = float(cp_in)
                    else:
                        cost_val = float(getattr(curr, "cost_price", nav) or nav) if (curr and not is_append) else nav
                else:
                    shares_val = float(sh_in) if sh_in is not None else (float(getattr(curr, "shares", 0.0)) if curr else 0.0)
                    if cp_in is not None and float(cp_in) > 0:
                        cost_val = float(cp_in)
                    elif pnl_in is not None and shares_val > 0:
                        cost_basis = max(0.01, shares_val * nav - float(pnl_in))
                        cost_val = round(cost_basis / shares_val, 4)
                    else:
                        cost_val = float(getattr(curr, "cost_price", nav) or nav) if curr else nav

                # 持有天数 / 份额确认日解析（符合证监会自然日规范）
                confirm_date_str = str(upd.get("confirm_date") or upd.get("first_buy_date") or "").strip()
                h_days_explicit = upd.get("holding_days")
                h_days: Optional[int] = None
                buy_date_str: Optional[str] = None
                if confirm_date_str:
                    try:
                        c_dt = datetime.strptime(confirm_date_str[:10], "%Y-%m-%d").date()
                        h_days = max(0, (today_dt - c_dt).days)
                        buy_date_str = c_dt.strftime("%Y-%m-%d")
                    except Exception:
                        pass
                if h_days is None and h_days_explicit is not None and str(h_days_explicit).strip() != "":
                    h_days = max(0, int(float(h_days_explicit)))
                    buy_date_str = (today_dt - timedelta(days=h_days)).strftime("%Y-%m-%d")
                if h_days is None and req.default_holding_days is not None:
                    h_days = max(0, int(req.default_holding_days))
                    buy_date_str = (today_dt - timedelta(days=h_days)).strftime("%Y-%m-%d")

                fname = str(upd.get("fund_name") or "").strip() or (str(getattr(curr, "fund_name", code)) if curr else code)

                if curr is None:
                    eff_days = h_days if h_days is not None else 30
                    eff_bdate = buy_date_str or (today_dt - timedelta(days=eff_days)).strftime("%Y-%m-%d")
                    pm.add_or_update_holding(
                        fund_code=code,
                        shares=shares_val,
                        nav=nav,
                        cost_price=cost_val,
                        holding_days=eff_days,
                        fund_name=fname,
                        notes="快捷手动新增持仓",
                        append_batch=False,
                        record_snapshot=False,
                    )
                    if code in pm.holdings and pm.holdings[code].batches:
                        pm.holdings[code].first_buy_date = eff_bdate
                        pm.holdings[code].batches[0].buy_date = eff_bdate
                        pm.holdings[code].batches[0].holding_days = eff_days
                        pm.holdings[code].batches[0].safety_lock = (eff_days < 7)
                elif is_append:
                    eff_days = h_days if h_days is not None else 0
                    eff_bdate = buy_date_str or (today_dt - timedelta(days=eff_days)).strftime("%Y-%m-%d")
                    pm.add_or_update_holding(
                        fund_code=code,
                        shares=shares_val,
                        nav=nav,
                        cost_price=cost_val,
                        holding_days=eff_days,
                        fund_name=fname,
                        notes=f"追加买入批次（确认日 {eff_bdate}）",
                        append_batch=True,
                        record_snapshot=False,
                    )
                    if code in pm.holdings and pm.holdings[code].batches:
                        pm.holdings[code].batches[-1].buy_date = eff_bdate
                        pm.holdings[code].batches[-1].holding_days = eff_days
                        pm.holdings[code].batches[-1].safety_lock = (eff_days < 7)
                else:
                    # 覆盖校准已有持仓：同步更新 batches，确保 _recalculate_totals() 不会回滚修改！
                    if fname and fname != code:
                        curr.fund_name = fname
                    curr.current_nav = nav
                    curr.share_class = _infer_share_class(curr.fund_name, getattr(curr, "share_class", None))
                    existing_days = int(getattr(curr, "holding_days", 30)) if getattr(curr, "holding_days", None) is not None else 30
                    eff_days = h_days if h_days is not None else existing_days
                    eff_bdate = buy_date_str or str(getattr(curr, "first_buy_date", "") or "") or (today_dt - timedelta(days=eff_days)).strftime("%Y-%m-%d")
                    if h_days is not None or not curr.batches or len(curr.batches) == 1:
                        curr.first_buy_date = eff_bdate
                        curr.batches = [
                            HoldingBatch(
                                batch_id=(curr.batches[0].batch_id if curr.batches else f"B_MANUAL_{code}_001"),
                                buy_date=eff_bdate,
                                shares=round(max(0.0, shares_val), 4),
                                cost_nav=round(max(0.0001, cost_val), 4),
                                fee=0.0,
                                holding_days=eff_days,
                                safety_lock=(eff_days < 7),
                                notes="行内校准更新",
                            )
                        ]
                    else:
                        # 多批次且未覆盖持有天数：按比例缩放份额并更新成本，完整保留各历史批次 FIFO 天数
                        old_tot = sum(float(b.shares) for b in curr.batches)
                        if old_tot > 1e-6 and shares_val > 0:
                            ratio = shares_val / old_tot
                            for b_item in curr.batches:
                                b_item.shares = round(b_item.shares * ratio, 4)
                                b_item.cost_nav = round(max(0.0001, cost_val), 4)
                    curr.shares = round(max(0.0, shares_val), 4)
                    curr.cost_price = round(max(0.0001, cost_val), 4)
                modified_codes.append(code)

            pm._recalculate_totals()
            pm.save_state()
            _invalidate_overview_cache(lid)
            applied = True

        return _sanitize_v1_payload({
            "ledger_id": lid,
            "dry_run": req.dry_run,
            "applied": applied,
            "total_checked": diff_res.get("total_checked", len(norm_updates)),
            "modified_count": len(modified_codes) if applied else diff_res.get("modified_count", 0),
            "diff_items": diff_res.get("diff_items", []),
            "undo_snapshot_id": undo_snapshot_id,
            "undo_summary": f"已更新 {len(modified_codes)} 只持仓" if applied else None,
        })


@app.post("/api/v1/holdings/batch_delete")
def api_v1_batch_delete_holdings(req: BatchDeleteHoldingsRequest) -> Dict[str, Any]:
    codes = []
    seen = set()
    for raw in (req.fund_codes or []):
        c = str(raw or "").strip().zfill(6)
        if c and c not in seen:
            seen.add(c)
            codes.append(c)
    if not codes:
        raise HTTPException(status_code=400, detail="请至少选择 1 只待删除基金")
    with _LEDGER_WRITE_LOCK:
        _, lid, pm, _ = _get_active_context(req.ledger_id)
        existing_targets = [c for c in codes if c in pm.holdings]
        if not existing_targets:
            raise HTTPException(status_code=404, detail="所选基金不在当前账本中")
        reason_label = str(req.reason or f"api_batch_delete_{lid}_{len(existing_targets)}")
        snap_dir = LedgerBackupVault.create_snapshot(reason=reason_label)
        for c in existing_targets:
            del pm.holdings[c]
        pm._recalculate_totals()
        pm.save_state()
        _invalidate_overview_cache(lid)
        return _sanitize_v1_payload({
            "ledger_id": lid,
            "deleted": True,
            "deleted_count": len(existing_targets),
            "deleted_codes": existing_targets,
            "undo_snapshot_id": snap_dir.name,
            "undo_summary": f"已批量删除 {len(existing_targets)} 只持仓",
        })


@app.get("/api/v1/ledger/export")
def api_v1_ledger_export(ledger_id: Optional[str] = None) -> Dict[str, Any]:
    from dataclasses import asdict
    _, lid, pm, _ = _get_active_context(ledger_id)
    holdings_dict = {}
    for code, h in getattr(pm, "holdings", {}).items():
        sh = float(getattr(h, "shares", 0.0))
        nav = float(getattr(h, "current_nav", 1.0))
        cost = float(getattr(h, "cost_price", 1.0))
        h_days_raw = getattr(h, "holding_days", None)
        h_days = int(h_days_raw) if h_days_raw is not None else 30
        batches_list = [
            asdict(b) if hasattr(b, "__dataclass_fields__") else dict(b)
            for b in (getattr(h, "batches", []) or [])
        ]
        holdings_dict[code] = {
            "fund_code": code,
            "fund_name": str(getattr(h, "fund_name", code)),
            "shares": sh,
            "cost_price": cost,
            "current_nav": nav,
            "market_value": round(sh * nav, 2),
            "share_class": _infer_share_class(getattr(h, "fund_name", code), getattr(h, "share_class", None)),
            "holding_days": h_days,
            "first_buy_date": str(getattr(h, "first_buy_date", "") or "") or None,
            "batches": batches_list,
        }
    pending = [
        o if isinstance(o, dict) else (asdict(o) if hasattr(o, "__dataclass_fields__") else getattr(o, "__dict__", str(o)))
        for o in getattr(pm, "pending_orders", [])
    ]
    checkins = load_daily_checkin()
    return _sanitize_v1_payload({
        "ledger_id": lid,
        "exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total_equity": round(float(getattr(pm, "total_equity", 0.0)), 2),
        "available_cash": round(float(getattr(pm, "available_cash", 0.0)), 2),
        "holdings": holdings_dict,
        "pending_orders": pending,
        "checkins": checkins,
    })


@app.post("/api/v1/ledger/import")
def api_v1_ledger_import(req: LedgerImportRequest) -> Dict[str, Any]:
    with _LEDGER_WRITE_LOCK:
        _, lid, pm, _ = _get_active_context(req.ledger_id)
        undo_snapshot_id = None
        try:
            snap_dir = LedgerBackupVault.create_snapshot(reason=f"cross_device_sync_{lid}")
            undo_snapshot_id = snap_dir.name
        except Exception as exc:
            logger.warning("ledger/import 备份快照失败 (%s): %s", lid, exc)

        h_items = req.holdings
        if isinstance(h_items, dict):
            h_items = list(h_items.values())
        elif not isinstance(h_items, list):
            h_items = []

        if req.replace_existing:
            pm.holdings.clear()

        from AGY2_FundAdvisory.domain_models import HoldingBatch
        today_dt = datetime.now().date()
        imported_cnt = 0
        for item in h_items:
            if not isinstance(item, dict):
                continue
            code = str(item.get("fund_code") or item.get("code") or "").strip().zfill(6)
            if not code or not re.match(r"^\d{6}$", code):
                continue
            name = str(item.get("fund_name") or item.get("name") or code)
            nav = float(item.get("current_nav") or item.get("nav") or item.get("cost_price") or 1.0)
            if nav <= 0:
                nav = 1.0
            cost = float(item.get("cost_price") or item.get("cost") or nav)
            if cost <= 0:
                cost = nav
            shares = float(item.get("shares") or item.get("vol") or 0.0)
            if shares <= 0 and float(item.get("market_value") or 0.0) > 0:
                shares = round(float(item["market_value"]) / nav, 4)
            if shares <= 0:
                continue
            s_class = _infer_share_class(name, item.get("share_class"))
            h_days_raw = item.get("holding_days")
            h_days = max(0, int(h_days_raw)) if h_days_raw is not None else 30
            first_bdate = str(item.get("first_buy_date") or "").strip() or (today_dt - timedelta(days=h_days)).strftime("%Y-%m-%d")

            raw_batches = item.get("batches")
            rebuilt_batches: List[HoldingBatch] = []
            if isinstance(raw_batches, list) and raw_batches:
                for idx_b, rb in enumerate(raw_batches):
                    if not isinstance(rb, dict):
                        continue
                    b_sh = float(rb.get("shares") or 0.0)
                    if b_sh <= 0:
                        continue
                    b_days = max(0, int(rb.get("holding_days") if rb.get("holding_days") is not None else h_days))
                    b_date = str(rb.get("buy_date") or "").strip() or (today_dt - timedelta(days=b_days)).strftime("%Y-%m-%d")
                    rebuilt_batches.append(HoldingBatch(
                        batch_id=str(rb.get("batch_id") or f"B_IMP_{code}_{idx_b+1:03d}"),
                        buy_date=b_date,
                        shares=round(b_sh, 4),
                        cost_nav=round(float(rb.get("cost_nav") or cost), 4),
                        fee=float(rb.get("fee") or 0.0),
                        holding_days=b_days,
                        safety_lock=bool(rb.get("safety_lock", b_days < 7)),
                        notes=str(rb.get("notes") or "JSON备份导入"),
                    ))
            if not rebuilt_batches:
                rebuilt_batches = [HoldingBatch(
                    batch_id=f"B_IMP_{code}_001",
                    buy_date=first_bdate,
                    shares=round(shares, 4),
                    cost_nav=round(cost, 4),
                    fee=0.0,
                    holding_days=h_days,
                    safety_lock=(h_days < 7),
                    notes="JSON备份导入",
                )]

            holding = HoldingItem(
                fund_code=code,
                fund_name=name,
                shares=round(shares, 4),
                cost_price=round(cost, 4),
                current_nav=round(nav, 4),
                share_class=s_class,
                first_buy_date=first_bdate,
                batches=rebuilt_batches,
            )
            pm.holdings[code] = holding
            imported_cnt += 1

        if req.available_cash is not None:
            pm.available_cash = round(max(0.0, float(req.available_cash)), 2)

        if hasattr(pm, "_recalculate_totals"):
            pm._recalculate_totals()
        if hasattr(pm, "save_state"):
            try:
                pm.save_state(record_snapshot=True)
            except Exception as exc:
                logger.exception("ledger/import 落盘失败 (%s): %s", lid, exc)
                raise HTTPException(status_code=500, detail=f"账本落盘失败: {exc}")
        _invalidate_overview_cache(lid)

        return _sanitize_v1_payload({
            "status": "ok",
            "ledger_id": lid,
            "holdings_count": len(pm.holdings),
            "imported_count": imported_cnt,
            "undo_snapshot_id": undo_snapshot_id,
            "undo_summary": f"已导入 JSON 备份（{imported_cnt} 只持仓）",
        })


class CheckinItemRequest(BaseModel):
    fund_code: str
    action: str = "BUY"
    amount: float = 0.0
    checked: bool = True
    date_str: str = ""


@app.get("/api/v1/holdings/movers")
def api_v1_holdings_movers(ledger_id: Optional[str] = None) -> Dict[str, Any]:
    _, lid, pm, _ = _get_active_context(ledger_id)
    holdings = getattr(pm, "holdings", {}) or {}
    quotes = prefetch_batch_fund_quotes(list(holdings.keys()))

    items = []
    for code, h in holdings.items():
        q = quotes.get(code)
        chg = float(getattr(q, "gszzl", 0.0) or getattr(q, "official_chg_pct", 0.0) or 0.0) if q else 0.0
        sh = float(getattr(h, "shares", 0.0))
        nav = float(getattr(q, "official_nav", 0.0) or getattr(q, "gsz", 0.0) or getattr(h, "current_nav", 1.0) or 1.0)
        mv = round(sh * nav, 2)
        items.append({
            "fund_code": code,
            "fund_name": str(getattr(h, "fund_name", code)),
            "change_pct": round(chg, 2),
            "market_value": mv,
        })

    gainers = sorted([x for x in items if x["change_pct"] > 0], key=lambda x: x["change_pct"], reverse=True)[:3]
    losers = sorted([x for x in items if x["change_pct"] < 0], key=lambda x: x["change_pct"])[:3]

    return _sanitize_v1_payload({
        "ledger_id": lid,
        "has_data": len(items) > 0,
        "top_gainers": gainers,
        "top_losers": losers,
        "total_holdings_count": len(items),
    })


@app.get("/api/v1/rebalance/checkin")
def api_v1_get_checkin(date_str: Optional[str] = None) -> Dict[str, Any]:
    data = load_daily_checkin(date_str)
    return _sanitize_v1_payload(data)


@app.post("/api/v1/rebalance/checkin")
def api_v1_post_checkin(req: CheckinItemRequest) -> Dict[str, Any]:
    with _LEDGER_WRITE_LOCK:
        res = save_daily_checkin(
            fund_code=req.fund_code,
            action=req.action,
            amount=req.amount,
            checked=req.checked,
            date_str=req.date_str or "",
        )
        return _sanitize_v1_payload(res)


@app.get("/api/v1/alerts/push")
def api_v1_alerts_push(ledger_id: Optional[str] = None) -> Dict[str, Any]:
    _, lid, pm, snapshot = _get_active_context(ledger_id)
    holdings = getattr(pm, "holdings", {}) or {}

    alerts = []
    try:
        sentry = ActiveRiskSentry()
        s_rep = sentry.inspect_portfolio(holdings=holdings, snapshot=snapshot)
        for a in (s_rep.get("alerts") or []):
            alerts.append({
                "id": f"risk_{a.get('fund_code', 'port')}_{a.get('dimension', 'gen')}",
                "level": a.get("level", "yellow"),
                "title": a.get("title") or a.get("message", "风控提示"),
                "detail": a.get("action") or a.get("detail", ""),
                "fund_code": a.get("fund_code"),
                "created_at": datetime.now().isoformat(),
            })
    except Exception as exc:
        logger.warning("alerts/push 风控哨巡检异常 (%s): %s", lid, exc)

    return _sanitize_v1_payload({
        "ledger_id": lid,
        "unread_count": len(alerts),
        "alerts": alerts,
    })


@app.get("/api/v1/review/{subview}")
def api_v1_review_subview(subview: str, ledger_id: Optional[str] = None) -> Dict[str, Any]:
    _, lid, pm, snapshot = _get_active_context(ledger_id)
    subview = subview.lower().strip()

    if subview == "timemachine":
        return _sanitize_v1_payload({
            "subview": "timemachine",
            "ledger_id": lid,
            "status": "ready",
            "available_benchmarks": ["000300.SH", "000905.SH", "000852.SH", "H30269.CSI"],
            "description": "历史时光机区间回测，支持 9 大基准自由对比与动态仓位穿透。",
        })
    elif subview == "rolling_winrate":
        return _sanitize_v1_payload({
            "subview": "rolling_winrate",
            "ledger_id": lid,
            "status": "ready",
            "windows": ["1Y", "2Y", "3Y"],
            "target_winrate": 0.82,
            "description": "近三年滚动任意买入点持有满 1 年胜率统计分析。",
        })
    elif subview == "forward_audit":
        audit_res = forward_audit_logger.evaluate_forward_performance() if hasattr(forward_audit_logger, "evaluate_forward_performance") else {}
        return _sanitize_v1_payload({
            "subview": "forward_audit",
            "ledger_id": lid,
            "audit_result": audit_res,
        })
    elif subview == "shadow_race":
        baseline = shadow_portfolio_tracker.get_shadow_baseline(lid) or {}
        holdings = getattr(pm, "holdings", {}) or {}
        shadow_codes = list((baseline.get("holdings") or {}).keys())
        all_codes = list(dict.fromkeys(list(holdings.keys()) + shadow_codes))
        quotes_map = prefetch_batch_fund_quotes(all_codes) if all_codes else {}
        nav_map = {
            c: float(getattr(quotes_map.get(c), "official_nav", 0.0) or getattr(quotes_map.get(c), "gsz", 0.0) or 1.0)
            for c in all_codes
        }
        comp = shadow_portfolio_tracker.compare_live_vs_shadow(lid, holdings, nav_map)
        return _sanitize_v1_payload({
            "subview": "shadow_race",
            "ledger_id": lid,
            "comparison": comp,
        })
    else:
        raise HTTPException(status_code=400, detail=f"未知的复盘子视图: {subview}")


@app.get("/api/v1/diagnose/macro_fundamental")
def api_v1_diagnose_macro_fundamental(
    ledger_id: Optional[str] = None,
    refresh_network: bool = False,
) -> Dict[str, Any]:
    import structured_macro_fundamental as smf

    _, lid, pm, _ = _get_active_context(ledger_id)
    holdings = getattr(pm, "holdings", {}) or {}
    macro_credit = smf.load_macro_credit_fx_snapshot(allow_network=bool(refresh_network))
    portfolio_events = smf.evaluate_portfolio_structured_events(holdings)
    return _sanitize_v1_payload({
        "ledger_id": lid,
        "macro_credit": macro_credit,
        "portfolio_events": portfolio_events,
    })


@app.get("/api/v1/diagnose/{subview}")
def api_v1_diagnose_subview(subview: str, ledger_id: Optional[str] = None) -> Dict[str, Any]:
    _, lid, pm, snapshot = _get_active_context(ledger_id)
    subview = subview.lower().strip()
    holdings = getattr(pm, "holdings", {}) or {}

    if subview == "risk_check":
        s_rep = ActiveRiskSentry().inspect_portfolio(holdings=holdings, snapshot=snapshot)
        return _sanitize_v1_payload({
            "subview": "risk_check",
            "ledger_id": lid,
            "active_sentry": s_rep,
        })

    if subview == "exposure":
        if not holdings:
            cash_val = round(float(getattr(pm, "available_cash", 0.0) or 0.0), 2)
            return _sanitize_v1_payload({
                "subview": "exposure",
                "ledger_id": lid,
                "status": "empty",
                "holdings_count": 0,
                "total_equity": cash_val,
                "asset_classes": {"可用现金": 1.0} if cash_val > 0 else {},
                "top_industries": {},
            })
        cur_cats: Dict[str, float] = {}
        total_mv = 0.0
        for code, h in holdings.items():
            mv = float(getattr(h, "market_value", 0.0) or (float(getattr(h, "shares", 0.0) or 0.0) * float(getattr(h, "current_nav", 1.0) or 1.0)))
            cat = pm.classify_fund_asset_class(code, getattr(h, "fund_name", code))
            cur_cats[cat] = cur_cats.get(cat, 0.0) + mv
            total_mv += mv
        cash_val = float(getattr(pm, "available_cash", 0.0) or 0.0)
        if cash_val > 0:
            cur_cats["可用现金"] = cur_cats.get("可用现金", 0.0) + cash_val
            total_mv += cash_val
        asset_classes = {
            k: round(v / total_mv, 4) if total_mv > 1e-6 else 0.0
            for k, v in sorted(cur_cats.items(), key=lambda x: x[1], reverse=True)
        }
        top_industries: Dict[str, float] = {}
        df_ind = pm.calculate_look_through_industry_exposure(holdings_override=holdings)
        if df_ind is not None and not df_ind.empty:
            for _, row in df_ind.head(10).iterrows():
                ind_name = str(row.get("行业", "")).strip()
                ind_pct = float(row.get("暴露占比(%)", 0.0) or 0.0)
                if ind_name:
                    top_industries[ind_name] = round(ind_pct / 100.0, 4)
        tw = _target_weights_for_ledger(lid, snapshot, pm=pm, tier=_resolve_ledger_default_tier(lid))
        tgt_cats: Dict[str, float] = {}
        for tcode, tw_val in (tw or {}).items():
            tname = (CORE_STRATEGY_POOL.get(tcode) or {}).get("fund_name", tcode)
            tcat = pm.classify_fund_asset_class(tcode, tname)
            tgt_cats[tcat] = tgt_cats.get(tcat, 0.0) + float(tw_val or 0.0)
        target_classes = {
            k: round(v, 4)
            for k, v in sorted(tgt_cats.items(), key=lambda x: x[1], reverse=True)
            if v > 1e-4
        }
        return _sanitize_v1_payload({
            "subview": "exposure",
            "ledger_id": lid,
            "status": "ready",
            "holdings_count": len(holdings),
            "total_equity": round(total_mv, 2),
            "asset_classes": asset_classes,
            "target_classes": target_classes,
            "top_industries": top_industries,
        })

    if subview == "overlap":
        if not holdings:
            return _sanitize_v1_payload({
                "subview": "overlap",
                "ledger_id": lid,
                "status": "empty",
                "holdings_count": 0,
                "max_total_overlap": 0.0,
                "max_non_diag_unexcused": 0.0,
                "alerts": [],
                "common_stocks_details": [],
            })
        overlap_res = pm.calculate_stock_overlap_matrix(holdings_override=holdings) or {}
        return _sanitize_v1_payload({
            "subview": "overlap",
            "ledger_id": lid,
            "status": "ready",
            "holdings_count": len(holdings),
            "max_total_overlap": round(float(overlap_res.get("max_total_overlap", 0.0) or 0.0), 4),
            "max_non_diag_unexcused": round(float(overlap_res.get("max_non_diag_unexcused", 0.0) or 0.0), 4),
            "exempt_pairs": overlap_res.get("exempt_pairs") or [],
            "alerts": overlap_res.get("alerts") or [],
            "common_stocks_details": (overlap_res.get("common_stocks_details") or [])[:20],
        })

    if subview == "stress_test":
        if not holdings:
            return _sanitize_v1_payload({
                "subview": "stress_test",
                "ledger_id": lid,
                "status": "empty",
                "holdings_count": 0,
                "penetration_risk": {},
                "cvar_bootstrap": {},
                "stress_model": {},
            })
        penetration = pm.calculate_portfolio_penetration_risk(holdings_override=holdings) or {}
        cvar_raw = pm.simulate_portfolio_cvar_bootstrap_instance(total_capital=pm.get_total_asset_value()) or {}
        cvar_compact = {k: v for k, v in cvar_raw.items() if k != "monte_carlo_3d_data"}
        cushion_raw = pm.calculate_portfolio_cushion_and_stress_model(current_index_point=_safe_index_point(snapshot)) or {}
        cushion_compact = {k: v for k, v in cushion_raw.items() if k != "holding_betas"}
        return _sanitize_v1_payload({
            "subview": "stress_test",
            "ledger_id": lid,
            "status": "ready",
            "holdings_count": len(holdings),
            "penetration_risk": {
                "portfolio_risk_index": penetration.get("portfolio_risk_index"),
                "risk_level": penetration.get("risk_level"),
                "risk_badge": penetration.get("risk_badge"),
                "danger_stock_count": penetration.get("danger_stock_count", 0),
                "watch_stock_count": penetration.get("watch_stock_count", 0),
            },
            "cvar_bootstrap": cvar_compact,
            "stress_model": cushion_compact,
        })

    if subview == "ten_dim_votes":
        cum_pnl_pct_v = None
        if holdings:
            _mv_v = sum(float(getattr(h, "shares", 0.0)) * float(getattr(h, "current_nav", 1.0)) for h in holdings.values())
            _cv_v = sum(float(getattr(h, "shares", 0.0)) * float(getattr(h, "cost_price", getattr(h, "current_nav", 1.0))) for h in holdings.values())
            cum_pnl_pct_v = round(((_mv_v - _cv_v) / _cv_v * 100.0) if _cv_v > 0 else 0.0, 2)
        vote_res = compute_ten_dimension_votes(
            snapshot=snapshot,
            portfolio_pnl_pct=cum_pnl_pct_v,
            ledger_id=lid,
        ) or {}
        votes = vote_res.get("votes") or vote_res.get("dimensions") or []
        return _sanitize_v1_payload({
            "subview": "ten_dim_votes",
            "ledger_id": lid,
            "overall_regime": (vote_res.get("summary") or {}).get("verdict") or snapshot.get("regime", "NEUTRAL"),
            "market_state_code": snapshot.get("market_state_code", "NEUTRAL"),
            "as_of": str(snapshot.get("date") or snapshot.get("as_of_date") or ""),
            "dimensions_count": len(votes) if isinstance(votes, list) else 10,
            "valid_count": int(vote_res.get("valid_count", 0) or 0),
            "effective_vote_count": int(vote_res.get("effective_vote_count", 0) or 0),
            "vote_summary": {k: v for k, v in vote_res.items() if k not in ("votes", "dimensions")},
            "votes": votes,
        })

    raise HTTPException(status_code=400, detail=f"未知的诊断子视图: {subview}")


@app.get("/api/v1/backtest/summary")
def api_v1_backtest_summary(ledger_id: Optional[str] = None) -> Dict[str, Any]:
    _, lid, _, _ = _get_active_context(ledger_id)
    trial29 = StrategyBridge.load_trial29_metrics() or {}
    oos_eval = forward_audit_logger.evaluate_forward_performance() or {}
    return _sanitize_v1_payload({
        "ledger_id": lid,
        "source": "evolution_db_trial29_and_forward_audit",
        "trial_id": trial29.get("trial_id", 29),
        "strategy_name": trial29.get("strategy_name", ""),
        "created_at": trial29.get("created_at", ""),
        "annualized_return_pct": trial29.get("cagr_full", trial29.get("cagr_pct")),
        "live_calibrated_cagr_pct": trial29.get("cagr_full_otc"),
        "holdout_cagr_pct": trial29.get("cagr_holdout"),
        "max_drawdown_pct": trial29.get("overall_mdd"),
        "sharpe_ratio": trial29.get("overall_sharpe"),
        "holdout_sharpe_ratio": trial29.get("holdout_sharpe"),
        "win_rate_pct": trial29.get("slice_win_rate"),
        "monthly_win_rate_pct": trial29.get("monthly_win_rate"),
        "survival_rate_pct": trial29.get("survival_rate"),
        "oos_sample_count": oos_eval.get("sample_count", 0),
        "oos_excess_alpha_pct": oos_eval.get("excess_alpha_pct"),
        "oos_win_rate_pct": oos_eval.get("win_rate_pct"),
    })


_SECTORS_QUOTE_CACHE: Dict[str, Any] = {"ts": 0.0, "key": "", "data": []}
_SECTORS_CACHE_LOCK = threading.Lock()
_SECTORS_CACHE_TTL_SEC = 30.0


def _fetch_sectors_with_quotes_cached(items: List[Dict[str, Any]], force_refresh: bool = False) -> List[Dict[str, Any]]:
    now = time.time()
    cache_key = ",".join(f"{it.get('code', '')}:{it.get('name', '')}" for it in items)
    with _SECTORS_CACHE_LOCK:
        if (
            not force_refresh
            and _SECTORS_QUOTE_CACHE["key"] == cache_key
            and (now - float(_SECTORS_QUOTE_CACHE["ts"])) < _SECTORS_CACHE_TTL_SEC
            and _SECTORS_QUOTE_CACHE["data"]
        ):
            return list(_SECTORS_QUOTE_CACHE["data"])

    if not items:
        with _SECTORS_CACHE_LOCK:
            _SECTORS_QUOTE_CACHE["ts"] = now
            _SECTORS_QUOTE_CACHE["key"] = ""
            _SECTORS_QUOTE_CACHE["data"] = []
        return []

    def _one(it: Dict[str, Any]) -> Dict[str, Any]:
        try:
            chg = float(sector_watchlist.fetch_sector_change_pct(it) or 0.0)
        except Exception:
            chg = 0.0
        return {
            "code": it.get("code", ""),
            "name": it.get("name", ""),
            "asset_type": it.get("asset_type", "ETF"),
            "change_pct": round(chg, 2),
        }

    workers = min(6, max(1, len(items)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        out = list(pool.map(_one, items))

    with _SECTORS_CACHE_LOCK:
        _SECTORS_QUOTE_CACHE["ts"] = time.time()
        _SECTORS_QUOTE_CACHE["key"] = cache_key
        _SECTORS_QUOTE_CACHE["data"] = out
    return out


@app.get("/api/v1/watchlist")
def api_v1_get_watchlist() -> Dict[str, Any]:
    out = _fetch_sectors_with_quotes_cached(sector_watchlist.load_sector_watchlist(), force_refresh=False)
    return _sanitize_v1_payload({"count": len(out), "items": out})


@app.post("/api/v1/watchlist")
def api_v1_update_watchlist(req: WatchlistUpdateRequest) -> Dict[str, Any]:
    with _LEDGER_WRITE_LOCK:
        act = req.action.lower()
        if act == "add" and req.code:
            items = sector_watchlist.add_sector_item(req.code, req.name or "")
        elif act == "remove" and req.code:
            items = sector_watchlist.remove_sector_item(req.code)
        elif act == "reset":
            items = sector_watchlist.reset_sector_watchlist()
        else:
            items = sector_watchlist.load_sector_watchlist()
        out = _fetch_sectors_with_quotes_cached(items, force_refresh=True)
        return _sanitize_v1_payload({"status": "ok", "count": len(out), "items": out})


@app.delete("/api/v1/watchlist/{code}")
def api_v1_delete_watchlist_item(code: str) -> Dict[str, Any]:
    with _LEDGER_WRITE_LOCK:
        out = _fetch_sectors_with_quotes_cached(sector_watchlist.remove_sector_item(code), force_refresh=True)
        return _sanitize_v1_payload({"status": "ok", "count": len(out), "items": out})


@app.get("/api/v1/sectors", deprecated=True)
def api_v1_get_sectors() -> List[Dict[str, Any]]:
    return api_v1_get_watchlist()["items"]


@app.post("/api/v1/sectors", deprecated=True)
def api_v1_add_sector(req: SectorItemRequest) -> List[Dict[str, Any]]:
    return api_v1_update_watchlist(WatchlistUpdateRequest(action="add", code=req.code, name=req.name or ""))["items"]


@app.delete("/api/v1/sectors/{code}", deprecated=True)
def api_v1_remove_sector(code: str) -> List[Dict[str, Any]]:
    return api_v1_delete_watchlist_item(code)["items"]


@app.get("/api/v1/funds/search")
def api_v1_funds_search(q: str = "", limit: int = 8) -> Dict[str, Any]:
    clean_q = str(q or "").strip()
    clean_lim = max(1, min(int(limit), 20))
    if not clean_q:
        return _sanitize_v1_payload({"query": "", "count": 0, "items": []})
    try:
        from data_loader import search_index_and_fund_candidates
        results = search_index_and_fund_candidates(clean_q, clean_lim)
    except Exception as exc:
        logger.warning("funds/search 检索异常 (q=%s): %s", clean_q, exc)
        results = []
    items = []
    for it in results:
        items.append({
            "code": str(it.get("code", "")),
            "name": str(it.get("name", "")),
            "asset_type": str(it.get("asset_type", "fund")),
            "sector": str(it.get("sector", "")),
        })
    return _sanitize_v1_payload({"query": clean_q, "count": len(items), "items": items})


@app.get("/api/v1/funds/{fund_code}/detail")
def api_v1_fund_detail(fund_code: str, dca_monthly: float = 1000.0) -> Dict[str, Any]:
    from fund_detail_service import get_fund_full_detail
    data = get_fund_full_detail(fund_code=fund_code, dca_monthly=dca_monthly)
    return _sanitize_v1_payload(data)


class ActiveLedgerRequest(BaseModel):
    ledger_id: str


class CreateLedgerRequest(BaseModel):
    name: str
    description: str = ""
    initial_cash: float = 0.0


class UpdateCashRequest(BaseModel):
    ledger_id: Optional[str] = None
    available_cash: float


class UpdateLedgerRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    available_cash: Optional[float] = None


class CloneLedgerRequest(BaseModel):
    target_name: Optional[str] = None
    ledger_type: str = "sandbox"


@app.get("/api/v1/ledgers")
def api_v1_list_ledgers() -> Dict[str, Any]:
    mlm = MultiLedgerManager.get_instance()
    active_id = mlm.get_active_ledger_id() or "combat_29_funds"
    items = []
    for meta in mlm.list_ledgers():
        lid = str(meta.get("id", ""))
        try:
            pm = mlm.get_pm(lid)
            cnt = len(getattr(pm, "holdings", {}) or {})
            eq = round(float(getattr(pm, "total_equity", 0.0) or 0.0), 2)
            cash = round(float(getattr(pm, "available_cash", 0.0) or 0.0), 2)
        except Exception:
            cnt = 0
            eq = 0.0
            cash = 0.0
        items.append({
            "id": lid,
            "name": str(meta.get("name", lid)),
            "description": str(meta.get("description", "")),
            "is_demo": lid == "combat_29_funds",
            "is_protected": bool(meta.get("is_protected", False) or lid in ("main_live", "combat_29_funds")),
            "holding_count": cnt,
            "available_cash": cash,
            "total_equity": eq,
            "is_active": lid == active_id,
        })
    return _sanitize_v1_payload({"active_ledger_id": active_id, "count": len(items), "items": items})


@app.get("/api/v1/ledgers/consolidated")
def api_v1_ledgers_consolidated(ledger_ids: Optional[str] = None) -> Dict[str, Any]:
    """跨账本合并总览只读视角（严禁落盘修改任何账本）。"""
    from consolidated_service import build_consolidated_portfolio_summary
    from account_diagnosis_engine import build_account_diagnosis

    mlm = MultiLedgerManager.get_instance()
    requested_ids: Optional[List[str]] = None
    if ledger_ids is not None and str(ledger_ids).strip():
        requested_ids = [s.strip() for s in str(ledger_ids).split(",") if s.strip()]

    summary = build_consolidated_portfolio_summary(mlm, ledger_ids=requested_ids)
    try:
        summary["account_diagnosis"] = build_account_diagnosis(
            scope="consolidated",
            ledger_id="consolidated",
            consolidated_summary=summary,
        )
    except Exception as exc:
        logger.warning("consolidated account_diagnosis 生成跳过: %s", exc)
        summary["account_diagnosis"] = None

    return _sanitize_v1_payload(summary)


@app.post("/api/v1/ledgers/active")
def api_v1_set_active_ledger(req: ActiveLedgerRequest) -> Dict[str, Any]:
    with _LEDGER_WRITE_LOCK:
        mlm = MultiLedgerManager.get_instance()
        ok = mlm.set_active_ledger_id(req.ledger_id)
        if not ok:
            raise HTTPException(status_code=404, detail=f"账本不存在: {req.ledger_id}")
        _invalidate_overview_cache()
        return _sanitize_v1_payload({"active_ledger_id": req.ledger_id, "switched": True})


@app.post("/api/v1/ledgers")
def api_v1_create_ledger(req: CreateLedgerRequest) -> Dict[str, Any]:
    name = str(req.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="账本名称不能为空")
    with _LEDGER_WRITE_LOCK:
        mlm = MultiLedgerManager.get_instance()
        init_cash = round(max(0.0, float(req.initial_cash or 0.0)), 2)
        new_id = mlm.create_ledger(
            name=name,
            base_cash=init_cash,
            description=req.description or "用户自建实盘账本",
        )
        mlm.set_active_ledger_id(new_id)
        _invalidate_overview_cache()
        return _sanitize_v1_payload({"ledger_id": new_id, "name": name, "available_cash": init_cash, "created": True})


@app.patch("/api/v1/ledgers/{ledger_id}")
def api_v1_update_ledger(ledger_id: str, req: UpdateLedgerRequest) -> Dict[str, Any]:
    lid = str(ledger_id or "").strip()
    if not lid:
        raise HTTPException(status_code=400, detail="账本 ID 不能为空")
    with _LEDGER_WRITE_LOCK:
        mlm = MultiLedgerManager.get_instance()
        meta = mlm.get_ledger_meta(lid)
        if not meta:
            raise HTTPException(status_code=404, detail=f"账本不存在: {lid}")
        snap_dir = LedgerBackupVault.create_snapshot(reason=f"api_update_ledger_{lid}")
        if req.name is not None and str(req.name).strip():
            mlm.rename_ledger(lid, str(req.name).strip())
        if req.description is not None:
            data = mlm._read_index()
            for item in data.get("ledgers", []):
                if item.get("id") == lid:
                    item["description"] = str(req.description).strip()
                    item["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    break
            mlm._write_index(data)
        if req.available_cash is not None:
            pm = mlm.get_pm(lid)
            pm.available_cash = round(max(0.0, float(req.available_cash)), 2)
            pm._recalculate_totals()
            pm.save_state()
        _invalidate_overview_cache(lid)
        updated_meta = mlm.get_ledger_meta(lid) or meta
        return _sanitize_v1_payload({
            "ledger_id": lid,
            "name": updated_meta.get("name", lid),
            "description": updated_meta.get("description", ""),
            "updated": True,
            "undo_snapshot_id": snap_dir.name,
            "undo_summary": f"已更新账本「{updated_meta.get('name', lid)}」",
        })


@app.delete("/api/v1/ledgers/{ledger_id}")
def api_v1_delete_ledger(ledger_id: str) -> Dict[str, Any]:
    lid = str(ledger_id or "").strip()
    if not lid:
        raise HTTPException(status_code=400, detail="账本 ID 不能为空")
    with _LEDGER_WRITE_LOCK:
        mlm = MultiLedgerManager.get_instance()
        meta = mlm.get_ledger_meta(lid)
        if not meta:
            raise HTTPException(status_code=404, detail=f"账本不存在: {lid}")
        snap_dir = LedgerBackupVault.create_snapshot(reason=f"api_delete_ledger_{lid}")
        try:
            ok = mlm.delete_ledger(lid)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        if not ok:
            raise HTTPException(status_code=404, detail=f"账本删除失败: {lid}")
        _invalidate_overview_cache()
        return _sanitize_v1_payload({
            "ledger_id": lid,
            "deleted": True,
            "active_ledger_id": mlm.get_active_ledger_id(),
            "undo_snapshot_id": snap_dir.name,
            "undo_summary": f"已删除账本「{meta.get('name', lid)}」",
        })


@app.post("/api/v1/ledgers/{ledger_id}/clone")
def api_v1_clone_ledger(ledger_id: str, req: Optional[CloneLedgerRequest] = None) -> Dict[str, Any]:
    lid = str(ledger_id or "").strip()
    with _LEDGER_WRITE_LOCK:
        mlm = MultiLedgerManager.get_instance()
        meta = mlm.get_ledger_meta(lid)
        if not meta:
            raise HTTPException(status_code=404, detail=f"源账本不存在: {lid}")
        target_name = str(req.target_name).strip() if (req and req.target_name and str(req.target_name).strip()) else f"{meta.get('name', lid)} (副本)"
        ltype = req.ledger_type if (req and req.ledger_type) else "sandbox"
        new_id = mlm.clone_ledger(lid, target_name=target_name, ledger_type=ltype)
        mlm.set_active_ledger_id(new_id)
        _invalidate_overview_cache()
        return _sanitize_v1_payload({"ledger_id": new_id, "name": target_name, "cloned": True})


@app.delete("/api/v1/holdings/{fund_code}")
def api_v1_delete_holding(fund_code: str, ledger_id: Optional[str] = None) -> Dict[str, Any]:
    code = str(fund_code or "").strip().zfill(6)
    with _LEDGER_WRITE_LOCK:
        _, lid, pm, _ = _get_active_context(ledger_id)
        if code not in pm.holdings:
            raise HTTPException(status_code=404, detail=f"账本 {lid} 中未找到基金 {code}")
        fname = str(getattr(pm.holdings[code], "fund_name", code))
        snap_dir = LedgerBackupVault.create_snapshot(reason=f"api_delete_holding_{lid}_{code}")
        del pm.holdings[code]
        pm._recalculate_totals()
        pm.save_state()
        _invalidate_overview_cache(lid)
        return _sanitize_v1_payload({
            "ledger_id": lid,
            "fund_code": code,
            "deleted": True,
            "undo_snapshot_id": snap_dir.name,
            "undo_summary": f"已删除 {fname} ({code})",
        })


@app.post("/api/v1/holdings/cash")
def api_v1_update_cash(req: UpdateCashRequest) -> Dict[str, Any]:
    cash_val = max(0.0, float(req.available_cash))
    with _LEDGER_WRITE_LOCK:
        _, lid, pm, _ = _get_active_context(req.ledger_id)
        snap_dir = LedgerBackupVault.create_snapshot(reason=f"api_update_cash_{lid}")
        pm.available_cash = round(cash_val, 2)
        pm._recalculate_totals()
        pm.save_state()
        _invalidate_overview_cache(lid)
        return _sanitize_v1_payload({
            "ledger_id": lid,
            "available_cash": pm.available_cash,
            "updated": True,
            "undo_snapshot_id": snap_dir.name,
            "undo_summary": f"已更新可用现金为 ¥{pm.available_cash:,.2f}",
        })


_RISK_TIER_META: Dict[str, Dict[str, str]] = {
    "C1": {"label": "C1 稳健型", "drawdown_hint": "历史最大回撤约 3%~6%", "desc": "以纯债与高股息底仓为主，严控波动，适合稳健理财替代资金"},
    "C2": {"label": "C2 偏稳型", "drawdown_hint": "历史最大回撤约 6%~11%", "desc": "固收打底 + 红利增强，兼顾抗跌与温和增值"},
    "C3": {"label": "C3 均衡型", "drawdown_hint": "历史最大回撤约 12%~17%", "desc": "全天候攻守兼备，红利/宽基/债/海外/黄金多元分散，适合 1 年以上资金"},
    "C4": {"label": "C4 进取型", "drawdown_hint": "历史最大回撤约 18%~24%", "desc": "提高权益与科技弹性权重，博取中长期超额回报"},
    "C5": {"label": "C5 积极型", "drawdown_hint": "历史最大回撤约 24%+", "desc": "高弹性权益配置，适合能承受较大短期波动的长期资金"},
}

_FUND_PLAIN_WHY: Dict[str, Dict[str, str]] = {
    "005561": {"role": "红利低波主锚", "why": "高股息叠加低波动筛选，震荡市与防御期的核心抗跌收益来源"},
    "100032": {"role": "红利增强底仓", "why": "聚焦高分红蓝筹并叠加量化增强，长期复利稳健"},
    "110020": {"role": "A股核心宽基", "why": "覆盖A股最核心大盘资产，费率低廉，稳稳捕捉估值修复"},
    "000478": {"role": "中盘量化增强", "why": "锚定中证500中盘成长风格并叠加量化增强，衔接大盘与小盘轮动"},
    "004194": {"role": "小盘量化增强", "why": "覆盖中证1000高弹性小盘股并做量化选股增强，牛市修复期弹性显著"},
    "002351": {"role": "固收安全垫", "why": "稳健债券底仓，在权益大幅波动时提供正收益缓冲与补仓弹药"},
    "000086": {"role": "纯债压舱石", "why": "高信用等级债券配置，有效平滑组合净值波动"},
    "018757": {"role": "固收增强垫", "why": "稳健固收打底叠加少量权益增强，提升防御端票息回报"},
    "017436": {"role": "美股科技对冲", "why": "与A股低相关，分散单一市场风险，共享全球科技龙头的长期成长"},
    "050025": {"role": "美股宽基对冲", "why": "追踪标普500核心美股资产，与国内权益形成跨市场互补"},
    "011612": {"role": "硬核科技进攻", "why": "A类份额适合长期持有，低估值区间布局国产科技成长弹性"},
    "011613": {"role": "硬核科技进攻", "why": "紧跟硬核科技成长板块，低位分批布局放大反弹弹性"},
    "000216": {"role": "黄金避险气垫", "why": "对冲地缘与汇率波动风险，进一步压低组合整体最大回撤"},
}


_QUANT_MODELS_META: Dict[str, Dict[str, str]] = {
    "all_weather": {
        "id": "all_weather",
        "name": "全天候动态均衡模型",
        "tag": "全档位适配",
        "recommended_tiers": "C1~C5",
        "scenario": "适用场景：不确定牛熊拐点、希望跨周期稳健复利的大多数投资者",
        "principle": "在所选 C 档风险预算内，按十维宏观信号动态平衡红利、宽基、纯债、海外与黄金。",
    },
    "risk_parity": {
        "id": "risk_parity",
        "name": "风险平价抗跌模型",
        "tag": "推荐 C1~C3",
        "recommended_tiers": "C1~C3",
        "scenario": "适用场景：熊市/震荡防御期、厌恶大回撤、追求稳健持有体验的资金",
        "principle": "在所选 C 档风险预算内，按各资产近 60 日波动率倒数配权，让每类资产贡献均衡风险。",
    },
    "dividend_defense": {
        "id": "dividend_defense",
        "name": "高股息红利防御模型",
        "tag": "推荐 C1~C3",
        "recommended_tiers": "C1~C3",
        "scenario": "适用场景：利率下行期、市场震荡筑底、偏好高股息与纯债吃息的稳健配置",
        "principle": "在所选 C 档权益预算内，重点倾斜中证红利低波与红利增强，压降高波动成长敞口。",
    },
    "barbell_growth": {
        "id": "barbell_growth",
        "name": "杠铃攻守策略模型",
        "tag": "推荐 C3~C5",
        "recommended_tiers": "C3~C5",
        "scenario": "适用场景：科技估值处于历史低位、愿意“纯债黄金保底 + 科技/美股搏弹性”的配置",
        "principle": "在所选 C 档风险预算内，一端用纯债黄金守底线，另一端集中配置科创50与纳指100。",
    },
}

_MODEL_CANDIDATE_POOL: List[str] = [
    "005561",  # 红利低波
    "002351",  # 固收安全垫
    "110020",  # 沪深300
    "017436",  # 纳斯达克100
    "000216",  # 黄金
    "011612",  # 科创50A
    "100032",  # 红利增强
    "000086",  # 纯债压舱石
]


def _build_model_weights(model_id: str, tier: str, snap: Dict[str, Any], fund_count: int) -> Dict[str, float]:
    """根据用户选择的量化模型、风险档位与期望基金数量，动态计算总和严格为 1.0 的权重字典。"""
    import numpy as np

    base_res = StrategyBridge.compute_dynamic_tier_weights(tier=tier, market_snapshot=snap)
    base_w: Dict[str, float] = dict(base_res.get("weights", base_res) if isinstance(base_res, dict) else {})
    # 将 011613(C) 在空仓建仓推荐中统一优先映射到 011612(A) 避免长期持有C类高费率
    if "011613" in base_w:
        w_c = base_w.pop("011613")
        base_w["011612"] = round(base_w.get("011612", 0.0) + w_c, 4)

    # 风险档位对应的权益系数（用于调整非默认模型的进攻/防御倾斜）
    eq_scale_map = {"C1": 0.45, "C2": 0.72, "C3": 1.0, "C4": 1.25, "C5": 1.45}
    eq_s = eq_scale_map.get(tier, 1.0)

    if model_id == "risk_parity":
        # 按真实历史 60 日波动率倒数分配风险预算（对齐 aligned_matrix_total_return.parquet 真实列名）
        col_map = {
            "005561": "H30269", "100032": "H00922", "110020": "H00300",
            "002351": "H11009", "000086": "H11009", "017436": "SPX_CNY",
            "011612": "STAR50_STITCH", "000216": "AU9999",
        }
        vols: Dict[str, float] = {}
        try:
            df_mat = StrategyBridge.load_matrix()
            for code, col in col_map.items():
                if col in df_mat.columns:
                    s = df_mat[col].dropna().tail(61)
                    if len(s) >= 20:
                        v = float(s.pct_change().dropna().std() * np.sqrt(250))
                        if v > 0.005:
                            vols[code] = v
        except Exception:
            pass
        # 防御类适当控上限，避免纯债 90% 独大，保留多元分散
        raw = {}
        for code in _MODEL_CANDIDATE_POOL:
            v = vols.get(code, 0.16)
            inv_v = 1.0 / max(v, 0.04)
            is_bond = code in ("002351", "000086")
            raw[code] = inv_v * (0.55 / eq_s if is_bond else eq_s)
        # 避免两只纯债重复，保留主锚 002351 除非用户选 8 只
        if fund_count < 8:
            raw.pop("000086", None)
        weights = raw
    elif model_id == "dividend_defense":
        weights = {
            "005561": 0.34 * eq_s,
            "002351": 0.32 / eq_s,
            "100032": 0.16 * eq_s,
            "000216": 0.10,
            "110020": 0.08 * eq_s,
            "000086": 0.10 / eq_s,
            "017436": 0.06 * eq_s,
            "011612": 0.03 * eq_s,
        }
    elif model_id == "barbell_growth":
        weights = {
            "002351": 0.36 / eq_s,
            "011612": 0.22 * eq_s,
            "017436": 0.20 * eq_s,
            "000216": 0.12,
            "005561": 0.10 * eq_s,
            "110020": 0.08 * eq_s,
            "100032": 0.05 * eq_s,
            "000086": 0.08 / eq_s,
        }
    else:
        # all_weather: 以 StrategyBridge.compute_dynamic_tier_weights 为主体，按需补足候选池供大 N 选择
        weights = dict(base_w)
        fallback_fill = {"005561": 0.12, "110020": 0.10, "002351": 0.18, "017436": 0.10, "011612": 0.08, "000216": 0.08, "100032": 0.07, "000086": 0.06}
        for c, fw in fallback_fill.items():
            if len(weights) >= fund_count:
                break
            if c not in weights:
                weights[c] = fw

    # 过滤掉极小权重并按权重降序裁剪到用户指定的 fund_count
    cleaned = [(c, float(w)) for c, w in weights.items() if float(w) > 1e-4]
    cleaned.sort(key=lambda x: x[1], reverse=True)
    selected = cleaned[: max(2, min(8, int(fund_count)))]
    tot = sum(w for _, w in selected) or 1.0
    norm: Dict[str, float] = {}
    acc = 0.0
    for idx, (c, w) in enumerate(selected):
        if idx == len(selected) - 1:
            norm[c] = round(max(0.0, 1.0 - acc), 4)
        else:
            nw = round(w / tot, 4)
            norm[c] = nw
            acc += nw
    return norm


_EXTREME_CYCLE_CACHE: Dict[Tuple[Any, ...], Tuple[float, Dict[str, Any]]] = {}
_EXTREME_CYCLE_LOCK = threading.Lock()

_QUANT_JOBS: Dict[str, Dict[str, Any]] = {}
_QUANT_JOBS_LOCK = threading.Lock()


def _parse_code_list(raw: Any) -> List[str]:
    if not raw:
        return []
    tokens: List[str] = []
    if isinstance(raw, str):
        tokens = [t.strip() for t in re.split(r"[,;\s]+", raw) if t.strip()]
    elif isinstance(raw, (list, tuple, set)):
        tokens = [str(t or "").strip() for t in raw if str(t or "").strip()]
    out: List[str] = []
    for tok in tokens:
        c = tok.zfill(6) if tok.isdigit() else tok
        if c and c not in out:
            out.append(c)
    return sorted(out)


def _constraint_cache_tag(exclude_codes: List[str], include_codes: List[str]) -> str:
    ex_s = ",".join(exclude_codes) if exclude_codes else "-"
    in_s = ",".join(include_codes) if include_codes else "-"
    return f"ex:{ex_s}|in:{in_s}"


class QuantSolveRequest(BaseModel):
    risk_level: str = "C3"
    amount: float = 50000.0
    fund_count: int = 6
    model: str = "all_weather"
    target_return_pct: float = 10.0
    horizon_months: int = 12
    universe_mode: str = "index_only"
    period: str = "1y"
    force: bool = False
    exclude_codes: Optional[List[str]] = None
    include_codes: Optional[List[str]] = None


class LakehouseSyncRequest(BaseModel):
    cooldown_minutes: int = 30
    prefer_bundle: bool = True


def _build_blueprint_payload(
    solved: Dict[str, Any],
    tier: str,
    model_id: str,
    n_funds: int,
    cap: float,
    t_ret: float,
    h_mon: int,
    u_mode: str,
    pm: Any,
    snap: Dict[str, Any],
) -> Dict[str, Any]:
    from goal_driven_selector import _POOL_BY_CODE

    target_w = solved["final_weights"]
    factor_profiles = solved["factor_profiles"]
    alloc_breakdown = solved["allocation_breakdown"]
    goal_analysis = solved["goal_analysis"]
    solver_audit = solved["solver_audit"]
    allocation_logic_summary = solved["allocation_logic_summary"]
    cards_meta = solved.get("fund_cards_meta") or {}
    funnel_audit = solved.get("funnel_audit") or {}
    real_bt_info = solved.get("real_bt_info") or {}

    # 严格按用户选定的 fund_count 输出精确只数（支持全市场 266+ 精英湖仓任意入选标的）
    items = []
    regime_label = _arbitrate_market_verdict(snap)["short_label"]
    for code, w_frac in sorted(target_w.items(), key=lambda x: x[1], reverse=True):
        w_pct = round(float(w_frac) * 100.0, 1)
        buy_amt = round(cap * w_pct / 100.0, 2)

        cm = cards_meta.get(code) or {}
        meta = _FUND_PLAIN_WHY.get(code, {})
        pool_m = CORE_STRATEGY_POOL.get(code, {})
        opt_m = _POOL_BY_CODE.get(code, {})
        fname = str(cm.get("fund_name") or pool_m.get("fund_name") or opt_m.get("name") or code)
        d_lim = float(cm.get("daily_limit") or pool_m.get("daily_limit", 1e8))
        fp = factor_profiles.get(code) or {}
        ab = alloc_breakdown.get(code) or {}

        quant_signal = ""
        b20_val: Optional[float] = None
        crowd_score_val: Optional[float] = None
        ret20_val: Optional[float] = None
        q_tag_val = ""
        try:
            cr = pm.get_fund_smart_money_crowding(code) or {}
            b20 = float(cr.get("bias_20", 0.0) or 0.0)
            b20_val = round(b20, 2)
            crowd_score_val = round(float(cr.get("crowding_score", 50.0) or 50.0), 1)
            ret20_val = round(float(cr.get("ret_20d", 0.0) or 0.0), 2)
            q_raw = _clean_text(cr.get("quadrant_tag") or "")
            q_rename = {
                "低估击球区": "低估布局区",
                "放量分歧/避险区": "分歧避险区",
                "温和复苏区": "温和修复区",
                "右侧主升/偏热区": "高位偏热区",
            }
            q_tag = q_rename.get(q_raw, q_raw)
            q_tag_val = q_tag
            if q_tag:
                quant_signal = f"当前处于【{q_tag}】（MA20乖离 {b20:+.1f}%），"
        except Exception:
            pass

        role_text = str(cm.get("role") or meta.get("role") or opt_m.get("role") or pool_m.get("asset_class") or "核心配置")
        base_why = str(cm.get("why") or meta.get("why") or "符合当前量化风险预算与资产分散目标")
        raw_qs = fp.get("quant_score")
        q_score = int(round(float(raw_qs))) if raw_qs is not None else None
        pcr_pct = float(ab.get("risk_contribution_pcr_pct", w_pct))
        solver_w_pct = float(ab.get("solver_weight_pct", w_pct))
        tilt_delta_pct = float(ab.get("factor_tilt_delta_pct", 0.0))
        if q_score is not None and not fp.get("is_fallback"):
            _sh_txt = f"{float(fp['sharpe']):.2f}" if fp.get("sharpe") is not None else "--"
            _dd_txt = f"-{float(fp['max_dd_pct']):.1f}%" if fp.get("max_dd_pct") is not None else "--"
            _fee_txt = f"{float(fp['total_fee_pct']):.2f}%" if fp.get("total_fee_pct") is not None else "--"
            _factor_txt = (
                f"叠加详情多因子 {q_score} 分（夏普 {_sh_txt} / "
                f"最大回撤 {_dd_txt} / 费率 {_fee_txt}）"
                f"调整 {tilt_delta_pct:+.1f}%"
            )
        else:
            _factor_txt = "详情离线/超时兜底（零主观倾斜，维持量化原始权重）"
        quant_reason = (
            f"模型原始求解 {solver_w_pct:.1f}%，{_factor_txt} → 终值 {w_pct:.1f}%（风险贡献 PCR {pcr_pct:.1f}%）；{quant_signal}"
            f"围绕 {h_mon} 个月 +{t_ret:.0f}% 目标与 {tier} 回撤护栏生成。"
        )
        is_c_share = fname.endswith(("C", "C类")) or str(opt_m.get("share_class", "A")) == "C"
        c_share_code: Optional[str] = None
        c_share_name: Optional[str] = None
        if h_mon <= 12 and not is_c_share:
            sib_c = _lookup_c_share_sibling(code, fname)
            if sib_c:
                c_share_code = sib_c["code"]
                c_share_name = sib_c["name"]
                share_class_tip = (
                    f"持有 ≤1 年建议关注同基金 C 类 {c_share_code}（0 申购费 + 满 30 天免赎回费，较 A 类省约 0.4%~0.6% 交易摩擦）"
                )
            else:
                share_class_tip = "持有 ≤1 年可在银行/平台检索同基金 C 类份额（0 申购费 + 满 30 天免赎回费），长拿 ≥1.5 年首选 A 类"
        elif is_c_share:
            c_share_code = code
            c_share_name = fname
            share_class_tip = "当前即为 C 类份额，持有满 30 天免赎回费；若计划持有超过 1.5 年可优先 A 类省年化销售服务费"
        else:
            share_class_tip = "计划持有 >1 年，底仓首选 A 类份额（免每日计提 0.2%~0.4%/年销售服务费）"

        fee_note = (
            "C 类持有满 30 天免赎回费，适合作为防御/波段机动仓"
            if is_c_share
            else (share_class_tip if h_mon <= 12 else "底仓首选 A 类份额，长期持有免每日计提销售服务费")
        )
        quota_note = ""
        if d_lim < 1e7 and buy_amt > d_lim:
            days_need = max(2, int((buy_amt + d_lim - 1) // d_lim))
            quota_note = f"该基金单日限购 ¥{int(d_lim):,}，建议分约 {days_need} 个交易日买入或改用同类不限购标的承接"

        items.append({
            "fund_code": code,
            "fund_name": fname,
            "role": role_text,
            "bucket_10": str(cm.get("bucket_10") or ""),
            "bucket_label": str(cm.get("bucket_label") or role_text),
            "style_cluster": str(cm.get("style_cluster") or ""),
            "asset_class": str(cm.get("asset_class") or "equity"),
            "is_active_fund": bool(cm.get("is_active_fund", False)),
            "real_scale_yi": cm.get("real_scale_yi"),
            "max_star": cm.get("max_star", 0),
            "inception_date": str(cm.get("inception_date", ""))[:10],
            "purchase_status": str(cm.get("purchase_status") or "开放申购"),
            "why": base_why,
            "quant_reason": quant_reason,
            "quant_score": q_score,
            "factor_profile": fp,
            "allocation_breakdown": ab,
            "solver_weight_pct": solver_w_pct,
            "factor_tilt_delta_pct": tilt_delta_pct,
            "risk_contribution_pcr_pct": pcr_pct,
            "bias_20": b20_val,
            "crowding_score": crowd_score_val,
            "ret_20d": ret20_val,
            "quadrant_tag": q_tag_val,
            "c_share_code": c_share_code,
            "c_share_name": c_share_name,
            "share_class_tip": share_class_tip,
            "fee_note": fee_note,
            "quota_note": quota_note,
            "action_guide": quota_note or "不限购，可按建议金额分批或一次配置",
            "weight_pct": w_pct,
            "suggested_amount": buy_amt,
            "daily_limit": d_lim,
        })

    # 保证展示占比总和严格等于 100.0% 且金额平账
    if items:
        acc_w = 0.0
        for idx, x in enumerate(items):
            if idx == len(items) - 1:
                x["weight_pct"] = round(max(0.0, 100.0 - acc_w), 1)
            else:
                acc_w += x["weight_pct"]
            x["suggested_amount"] = round(cap * x["weight_pct"] / 100.0, 2)

    return _sanitize_v1_payload({
        "risk_level": tier,
        "risk_meta": _RISK_TIER_META[tier],
        "all_risk_levels": _RISK_TIER_META,
        "model": model_id,
        "model_meta": _QUANT_MODELS_META[model_id],
        "all_models": list(_QUANT_MODELS_META.values()),
        "universe_mode": u_mode,
        "universe_comparison": _UNIVERSE_COMPARISON_META,
        "fund_count": n_funds,
        "total_amount": round(cap, 2),
        "market_regime": regime_label,
        "goal_analysis": goal_analysis,
        "solver_audit": solver_audit,
        "walk_forward_audit": solved.get("walk_forward_audit") or {},
        "survivorship_bias_disclaimer": str(solver_audit.get("survivorship_bias_disclaimer") or ""),
        "survivorship_bias_warning": str(solved.get("survivorship_bias_warning") or solver_audit.get("survivorship_bias_warning") or ""),
        "conservative_expected_cagr_range": solved.get("conservative_expected_cagr_range") or solver_audit.get("conservative_expected_cagr_range"),
        "selection_bias_haircut_pct": solved.get("selection_bias_haircut_pct") or solver_audit.get("selection_bias_haircut_pct"),
        "constraint_audit": solved.get("constraint_audit") or {"exclude_codes": [], "include_codes": [], "warnings": []},
        "funnel_audit": funnel_audit,
        "real_bt_info": real_bt_info,
        "allocation_logic_summary": allocation_logic_summary,
        "portfolio_weights": target_w,
        "count": len(items),
        "items": items,
    })


def _build_backtest_curves_payload(
    solved_bundle: Optional[Dict[str, Any]],
    clean_tier: str,
    mode: str,
    clean_model: str,
    n_funds: int,
    clean_period: str,
    t_ret: float,
    h_mon: int,
    u_mode: str,
    snap: Dict[str, Any],
    force: bool = False,
    exclude_codes: Optional[List[str]] = None,
    include_codes: Optional[List[str]] = None,
) -> Dict[str, Any]:
    import numpy as np
    from extreme_cycle_analyzer import analyze_extreme_recovery_and_cycles
    from goal_driven_selector import reconcile_goal_vs_backtest, solve_goal_driven_portfolio

    ex_list = _parse_code_list(exclude_codes)
    in_list = _parse_code_list(include_codes)
    c_tag = _constraint_cache_tag(ex_list, in_list)

    period_days_map = {"3m": 63, "6m": 126, "1y": 252, "2y": 504, "all": 0}
    period_label_map = {"3m": "近 3 个月", "6m": "近 6 个月", "1y": "近 1 年", "2y": "近 2 年", "all": "全周期 (共同存续至今)"}
    if clean_period not in period_days_map:
        clean_period = "1y"

    proxy_early_df = None
    real_bt_info: Dict[str, Any] = {}
    funnel_audit: Optional[Dict[str, Any]] = None

    if mode == "preset_combat_29_vs_6":
        preset = StrategyBridge.get_combat_29_vs_reconstructed_6_preset() or {}
        primary_w = dict(preset.get("reconstructed_6_weights") or _build_model_weights(clean_model, clean_tier, snap, n_funds))
        secondary_w = dict(preset.get("raw_29_weights") or {})
        primary_name = "投顾重构 6 基核心组合"
        secondary_name = "原始 29 基存量组合"
        req_cagr_bt = round((((1.0 + t_ret / 100.0) ** (12.0 / h_mon)) - 1.0) * 100.0, 2)
        df_bt = StrategyBridge.build_custom_portfolio_backtest(
            fund_weights=primary_w,
            secondary_weights=secondary_w if secondary_w else None,
            tier=clean_tier,
            target_return_pct=max(3.0, min(30.0, req_cagr_bt)),
        )
    else:
        if solved_bundle is None:
            solved_bundle = solve_goal_driven_portfolio(
                risk_level=clean_tier,
                fund_count=n_funds,
                model_id=clean_model,
                target_return_pct=t_ret,
                horizon_months=h_mon,
                universe_mode=u_mode,
                market_snapshot=snap,
                force_recompute=bool(force),
                exclude_codes=ex_list,
                include_codes=in_list,
            )
        primary_w = dict(solved_bundle["final_weights"])
        secondary_w = None
        u_tag = "全市场" if u_mode == "full_market" else "低费指数"
        primary_name = f"{_QUANT_MODELS_META[clean_model]['name']} ({clean_tier}·{u_tag}·{n_funds}只)"
        secondary_name = ""
        df_bt = solved_bundle.get("real_bt_df")
        proxy_early_df = solved_bundle.get("proxy_early_df")
        real_bt_info = dict(solved_bundle.get("real_bt_info") or {})
        funnel_audit = solved_bundle.get("funnel_audit")
        if df_bt is None or df_bt.empty:
            req_cagr_bt = round((((1.0 + t_ret / 100.0) ** (12.0 / h_mon)) - 1.0) * 100.0, 2)
            df_bt = StrategyBridge.build_custom_portfolio_backtest(
                fund_weights=primary_w,
                secondary_weights=None,
                tier=clean_tier,
                target_return_pct=max(3.0, min(30.0, req_cagr_bt)),
            )

    if df_bt is None or df_bt.empty:
        return _sanitize_v1_payload({"status": "empty", "dates": []})

    # 按用户选定周期切片并重归一化起点为 1.000
    tail_n = period_days_map[clean_period]
    df_win = df_bt.tail(tail_n).copy() if (tail_n > 0 and len(df_bt) > tail_n) else df_bt.copy()

    def _rebase(series):
        vals = series.astype(float).ffill().bfill(limit=5)
        base = float(vals.iloc[0]) if len(vals) > 0 and float(vals.iloc[0]) > 0 else 1.0
        return vals / base

    nav_pri = _rebase(df_win["strategy_nav"])
    nav_otc = _rebase(df_win["strategy_nav_otc"]) if "strategy_nav_otc" in df_win.columns else (nav_pri * 0.995)
    nav_h300 = _rebase(df_win["bm_nav_沪深300"]) if "bm_nav_沪深300" in df_win.columns else None
    nav_div = _rebase(df_win["bm_nav_红利低波"]) if "bm_nav_红利低波" in df_win.columns else None
    nav_bond = _rebase(df_win["bm_nav_纯债指数"]) if "bm_nav_纯债指数" in df_win.columns else None
    nav_sec = _rebase(df_win["secondary_nav"]) if "secondary_nav" in df_win.columns else None

    def _dd_series(nav_s):
        peak = nav_s.cummax()
        return ((nav_s / peak) - 1.0) * 100.0

    dd_pri = _dd_series(nav_otc)
    dd_h300 = _dd_series(nav_h300) if nav_h300 is not None else None
    dd_sec = _dd_series(nav_sec) if nav_sec is not None else None

    # 实时计算所选周期内的客观绩效指标
    otc_ret = round((float(nav_otc.iloc[-1]) - 1.0) * 100.0, 2)
    theo_ret = round((float(nav_pri.iloc[-1]) - 1.0) * 100.0, 2)
    h300_ret = round((float(nav_h300.iloc[-1]) - 1.0) * 100.0, 2) if nav_h300 is not None else 0.0
    excess_ret = round(otc_ret - h300_ret, 2)
    n_days = max(len(df_win), 1)
    ann_ret = round((float(nav_otc.iloc[-1]) ** (252.0 / n_days) - 1.0) * 100.0, 2) if n_days >= 200 else None
    mdd_pct = round(float(dd_pri.min()), 2)
    h300_mdd = round(float(dd_h300.min()), 2) if dd_h300 is not None else 0.0

    daily_rets = nav_otc.pct_change().dropna()
    std_d = float(daily_rets.std()) if len(daily_rets) > 2 else 0.0
    sharpe = round(((float(daily_rets.mean()) * 252.0 - 0.02) / (std_d * np.sqrt(252.0))), 2) if std_d > 1e-8 else 0.0

    # 按周期合理计算正收益胜率（短周期按周、长周期按月，客观无绝对化夸大）
    bucket = 5 if n_days <= 90 else 21
    bucket_unit = "周" if bucket == 5 else "个月"
    win_rate_period_label = "周度正收益占比" if bucket == 5 else "月度正收益占比"
    chunk_rets = []
    arr = nav_otc.values
    for i in range(0, len(arr) - 1, bucket):
        j = min(i + bucket, len(arr) - 1)
        if arr[i] > 0:
            chunk_rets.append((arr[j] / arr[i]) - 1.0)
    pos_chunks = sum(1 for r in chunk_rets if r > 0)
    tot_chunks = max(len(chunk_rets), 1)
    win_pct = round(pos_chunks / tot_chunks * 100.0, 1)

    metrics_obj = {
        "period_return_pct": otc_ret,
        "theoretical_return_pct": theo_ret,
        "annualized_return_pct": ann_ret,
        "hs300_return_pct": h300_ret,
        "excess_return_pct": excess_ret,
        "max_drawdown_pct": mdd_pct,
        "hs300_mdd_pct": h300_mdd,
        "win_rate_label": win_rate_period_label,
        "win_rate_pct": win_pct,
        "win_rate_detail": f"{pos_chunks} / {tot_chunks} {bucket_unit}录得正收益",
        "sharpe_ratio": sharpe,
        "trading_days": n_days,
    }

    # 目标收益 vs 历史回测偏差归因
    goal_reconciliation = None
    if solved_bundle is not None:
        goal_reconciliation = reconcile_goal_vs_backtest(
            goal_analysis=solved_bundle["goal_analysis"],
            backtest_metrics=metrics_obj,
            period_key=clean_period,
            period_label=period_label_map[clean_period],
            tier=clean_tier,
            model_name=_QUANT_MODELS_META[clean_model]["name"],
            solver_audit=solved_bundle.get("solver_audit"),
        )

    # 极端市场预计修复天数、历史修复天数、完整牛熊周期与量化止盈锚点（全周期 df_bt + 早期透明参考）
    ext_key = (clean_tier, mode, clean_model, n_funds, round(t_ret, 1), h_mon, u_mode, c_tag)
    extreme_cycle_analysis = None
    if not force:
        with _EXTREME_CYCLE_LOCK:
            ec_hit = _EXTREME_CYCLE_CACHE.get(ext_key)
            if ec_hit and (time.time() - ec_hit[0]) < 600.0:
                extreme_cycle_analysis = ec_hit[1]
    if extreme_cycle_analysis is None:
        extreme_cycle_analysis = analyze_extreme_recovery_and_cycles(
            df_bt=df_bt,
            target_return_pct=t_ret,
            horizon_months=h_mon,
            tier=clean_tier,
            market_snapshot=snap,
            n_simulations=10000,
            df_proxy_early=proxy_early_df,
        )
        with _EXTREME_CYCLE_LOCK:
            _EXTREME_CYCLE_CACHE[ext_key] = (time.time(), extreme_cycle_analysis)

    # 计算固定双口径摘要（近 1 年 & 全周期）供 A/B 方案对比严格对齐口径
    def _quick_window_summary(sub_df: Any) -> Dict[str, Any]:
        col_s = "strategy_nav_otc" if "strategy_nav_otc" in sub_df.columns else "strategy_nav"
        s_nav = _rebase(sub_df[col_s])
        s_dd = _dd_series(s_nav)
        nd = max(len(sub_df), 1)
        ret_p = round((float(s_nav.iloc[-1]) - 1.0) * 100.0, 2)
        ann_p = round((float(s_nav.iloc[-1]) ** (252.0 / nd) - 1.0) * 100.0, 2) if nd >= 180 else ret_p
        dr = s_nav.pct_change().dropna()
        sd = float(dr.std()) if len(dr) > 2 else 0.0
        sh = round(((float(dr.mean()) * 252.0 - 0.02) / (sd * np.sqrt(252.0))), 2) if sd > 1e-8 else 0.0
        return {
            "return_pct": ret_p,
            "annualized_return_pct": ann_p,
            "max_drawdown_pct": round(float(s_dd.min()), 2),
            "sharpe_ratio": sh,
            "trading_days": nd,
        }

    benchmark_horizons = {
        "y1": _quick_window_summary(df_bt.tail(252) if len(df_bt) > 252 else df_bt),
        "all": _quick_window_summary(df_bt),
    }

    # 抽样用于前端 ECharts 渲染（约 260 点）
    n_rows = len(df_win)
    step = max(1, n_rows // 260)
    idx_list = list(range(0, n_rows, step))
    if idx_list[-1] != n_rows - 1:
        idx_list.append(n_rows - 1)

    dates = [str(d)[:10] for d in df_win["date"].iloc[idx_list].tolist()]
    d_start = dates[0] if dates else "2018-01-02"
    d_end = dates[-1] if dates else "2026-11-25"
    raw_slices = [
        {"start": "2018-01-02", "end": "2018-12-28", "label": "去杠杆熊市", "color": "rgba(239, 68, 68, 0.08)"},
        {"start": "2019-01-02", "end": "2020-12-31", "label": "核心资产牛市", "color": "rgba(16, 185, 129, 0.08)"},
        {"start": "2021-01-04", "end": "2021-12-31", "label": "赛道股分化", "color": "rgba(245, 158, 11, 0.08)"},
        {"start": "2022-01-04", "end": "2022-12-30", "label": "加息杀估值", "color": "rgba(239, 68, 68, 0.08)"},
        {"start": "2023-01-03", "end": "2024-08-30", "label": "高股息避险", "color": "rgba(56, 189, 248, 0.08)"},
        {"start": "2024-09-02", "end": "2025-06-30", "label": "924大转向", "color": "rgba(16, 185, 129, 0.08)"},
        {
            "start": "2025-07-01",
            "end": d_end,
            "label": "样本外区间" if mode == "preset_combat_29_vs_6" else "近阶段结构市",
            "color": "rgba(139, 92, 246, 0.10)" if mode == "preset_combat_29_vs_6" else "rgba(100, 116, 139, 0.08)",
        },
    ]
    # 仅保留落在真实回测日期区间内的背景切片，避免空 X 轴截断
    slices = []
    if clean_period == "all" and dates:
        for sl in raw_slices:
            if sl["end"] < d_start or sl["start"] > d_end:
                continue
            slices.append({
                **sl,
                "start": max(sl["start"], d_start),
                "end": min(sl["end"], d_end),
            })

    def _pick(s, digits=4):
        if s is None:
            return []
        return [round(float(x), digits) for x in s.iloc[idx_list].fillna(0.0).tolist()]

    def _col_alloc(col: str):
        if col not in df_win.columns:
            return []
        return [round(float(x) * 100.0, 1) for x in df_win[col].iloc[idx_list].fillna(0.0).tolist()]

    weight_vs_pcr: List[Dict[str, Any]] = []
    if solved_bundle is not None:
        ab_map = solved_bundle.get("allocation_breakdown") or {}
        cm_map = solved_bundle.get("fund_cards_meta") or {}
        for code, wf in sorted(primary_w.items(), key=lambda kv: -float(kv[1])):
            cm = cm_map.get(code) or {}
            ab = ab_map.get(code) or {}
            fname = str(cm.get("fund_name") or code)
            weight_vs_pcr.append({
                "fund_code": code,
                "fund_name": fname,
                "short_name": fname[:8],
                "bucket_label": str(cm.get("bucket_label") or ab.get("bucket") or "核心配置"),
                "weight_pct": round(float(wf) * 100.0, 1),
                "pcr_pct": round(float(ab.get("risk_contribution_pcr_pct", float(wf) * 100.0)), 1),
            })

    return _sanitize_v1_payload({
        "status": "ready",
        "tier": clean_tier,
        "model": clean_model,
        "universe_mode": u_mode,
        "fund_count": n_funds,
        "target_return_pct": t_ret,
        "horizon_months": h_mon,
        "period": clean_period,
        "period_label": period_label_map[clean_period],
        "date_range": f"{d_start} ~ {d_end}" if dates else "",
        "mode": mode,
        "primary_name": primary_name,
        "secondary_name": secondary_name,
        "portfolio_weights": primary_w,
        "weight_vs_pcr": weight_vs_pcr,
        "solver_audit": solved_bundle["solver_audit"] if solved_bundle else None,
        "funnel_audit": funnel_audit,
        "real_bt_info": real_bt_info,
        "goal_reconciliation": goal_reconciliation,
        "extreme_cycle_analysis": extreme_cycle_analysis,
        "metrics": metrics_obj,
        "benchmark_horizons": benchmark_horizons,
        "dates": dates,
        "nav": {
            "primary": _pick(nav_pri, 4),
            "primary_otc": _pick(nav_otc, 4),
            "secondary": _pick(nav_sec, 4),
            "hs300": _pick(nav_h300, 4),
            "dividend": _pick(nav_div, 4),
            "bond": _pick(nav_bond, 4),
        },
        "cagr": {
            "primary": theo_ret,
            "primary_otc": otc_ret,
            "secondary": round((float(nav_sec.iloc[-1]) - 1.0) * 100.0, 2) if nav_sec is not None else None,
            "hs300": h300_ret,
            "dividend": round((float(nav_div.iloc[-1]) - 1.0) * 100.0, 2) if nav_div is not None else None,
            "bond": round((float(nav_bond.iloc[-1]) - 1.0) * 100.0, 2) if nav_bond is not None else None,
        },
        "drawdown": {
            "primary": _pick(dd_pri, 2),
            "secondary": _pick(dd_sec, 2),
            "hs300": _pick(dd_h300, 2),
        },
        "allocation": {
            "ashare": _col_alloc("weight_ashare"),
            "bond": _col_alloc("weight_bond"),
            "gold": _col_alloc("weight_gold"),
            "spx": _col_alloc("weight_spx"),
        },
        "slices": slices,
    })


@app.get("/api/v1/lakehouse/status")
def api_v1_lakehouse_status() -> Dict[str, Any]:
    from datetime import datetime, timedelta, timezone
    from market_lakehouse import get_lakehouse_status

    st = dict(get_lakehouse_status() or {})
    latest_date = str(st.get("latest_date") or "").strip()[:10]
    completed_td = latest_date
    try:
        from trading_calendar import CalendarParser

        cal = CalendarParser()
        bj_now = datetime.now(timezone(timedelta(hours=8)))
        today_ymd = bj_now.strftime("%Y-%m-%d")
        after_close = bj_now.hour >= 15
        if after_close and cal.is_trade_day(today_ymd):
            completed_td = today_ymd
        else:
            prev = cal.get_offset_trade_day(today_ymd, -1)
            if prev:
                completed_td = f"{prev[:4]}-{prev[4:6]}-{prev[6:8]}" if len(prev) == 8 else prev[:10]
    except Exception:
        pass
    st["latest_completed_trade_date"] = completed_td
    st["needs_sync"] = bool(latest_date and completed_td and latest_date < completed_td)
    return _sanitize_v1_payload(st)


@app.post("/api/v1/lakehouse/sync_daily")
def api_v1_lakehouse_sync_daily(req: Optional[LakehouseSyncRequest] = None) -> Dict[str, Any]:
    from goal_driven_selector import clear_goal_solver_cache
    from market_lakehouse import incremental_daily_sync

    cd = int(req.cooldown_minutes) if req is not None else 30
    prefer_bundle = True if req is None else bool(getattr(req, "prefer_bundle", True))
    if prefer_bundle:
        from remote_bundle_sync import sync_public_bundle_with_fallback
        res = sync_public_bundle_with_fallback(cooldown_minutes=max(0, min(1440, cd)))
    else:
        res = incremental_daily_sync(cooldown_minutes=max(0, min(1440, cd)))
        appended = int(res.get("updated_dates", res.get("appended_days", 0)) or 0)
        res["updated_dates"] = appended
        if "requests_used" not in res and "requests_sent" in res:
            res["requests_used"] = int(res.get("requests_sent") or 0)
        if not res.get("latest_date") and isinstance(res.get("lakehouse"), dict):
            res["latest_date"] = res["lakehouse"].get("latest_date")
        if res.get("status") == "ok":
            res["status"] = "updated" if appended > 0 else "up_to_date"
        res.setdefault("sync_channel", "direct_eastmoney")
    if int(res.get("updated_dates", res.get("appended_days", 0)) or 0) > 0:
        clear_goal_solver_cache()
        with _BACKTEST_CURVES_LOCK:
            _BACKTEST_CURVES_CACHE.clear()
        with _EXTREME_CYCLE_LOCK:
            _EXTREME_CYCLE_CACHE.clear()
    _record_daily_forward_audit_snapshot()
    return _sanitize_v1_payload(res)


class SyncHoldingsNavRequest(BaseModel):
    ledger_id: Optional[str] = None
    all_live_ledgers: bool = False
    fund_codes: Optional[List[str]] = None
    force: bool = False


@app.post("/api/v1/lakehouse/sync_holdings_nav")
def api_v1_lakehouse_sync_holdings_nav(req: Optional[SyncHoldingsNavRequest] = None) -> Dict[str, Any]:
    """按需补齐当前账本/全部实盘账本/指定基金代码的本地真历史净值矩阵（不污染269公开精英种子）。"""
    body = req if req is not None else SyncHoldingsNavRequest()
    uhl = _load_user_holdings_lakehouse()
    if uhl is None or not hasattr(uhl, "sync_user_holdings_nav_matrix"):
        raise HTTPException(status_code=503, detail="user_holdings_lakehouse 模块暂不可用")

    mlm = MultiLedgerManager.get_instance()
    ledger_ids: List[str] = []
    codes_ordered: List[str] = []
    seen_codes: set = set()

    def _add_code(raw_c: Any) -> None:
        c = str(raw_c or "").strip()
        if c.isdigit():
            c = c.zfill(6)
        if re.match(r"^\d{6}$", c) and c not in seen_codes:
            seen_codes.add(c)
            codes_ordered.append(c)

    if body.fund_codes:
        for c in body.fund_codes:
            _add_code(c)
        if body.ledger_id:
            ledger_ids = [str(body.ledger_id).strip()]
    elif body.all_live_ledgers:
        ledger_ids = holding_age_service.select_target_ledgers(mlm, apply_all_live=True)
        for lid in ledger_ids:
            try:
                pm = mlm.get_pm(lid)
                for c in (getattr(pm, "holdings", None) or {}).keys():
                    _add_code(c)
            except Exception:
                continue
        if hasattr(uhl, "collect_all_live_ledger_codes"):
            try:
                for c in (uhl.collect_all_live_ledger_codes() or []):
                    _add_code(c)
            except Exception:
                pass
    else:
        lid = str(body.ledger_id or "").strip() or str(mlm.get_active_ledger_id() or "").strip() or "main_live"
        if lid != "main_live" and not mlm.get_ledger_meta(lid):
            raise HTTPException(status_code=404, detail=f"账本不存在: {lid}")
        ledger_ids = [lid]
        pm = mlm.get_pm(lid)
        for c in (getattr(pm, "holdings", None) or {}).keys():
            _add_code(c)

    sync_res = dict(uhl.sync_user_holdings_nav_matrix(codes_ordered, force=bool(body.force)) or {})
    sync_res["ledger_ids"] = ledger_ids
    _invalidate_overview_cache(None)
    return _sanitize_v1_payload(sync_res)


@app.post("/api/v1/quant/solve")
def api_v1_quant_solve_start(req: QuantSolveRequest) -> Dict[str, Any]:
    """启动异步全市场量化求解任务并立即返回 job_id（供前端 4 阶段真实进度条轮询）。"""
    import uuid
    from goal_driven_selector import solve_goal_driven_portfolio

    tier = str(req.risk_level or "C3").upper().strip()
    if tier not in _RISK_TIER_META:
        tier = "C3"
    model_id = str(req.model or "all_weather").strip().lower()
    if model_id not in _QUANT_MODELS_META:
        model_id = "all_weather"
    u_mode = str(req.universe_mode or "index_only").strip().lower()
    if u_mode not in ("full_market", "index_only"):
        u_mode = "index_only"
    n_funds = max(3, min(8, int(req.fund_count or 6)))
    cap = max(1000.0, float(req.amount or 50000.0))
    t_ret = max(2.0, min(60.0, float(req.target_return_pct or 10.0)))
    h_mon = max(3, min(60, int(req.horizon_months or 12)))
    clean_period = str(req.period or "1y").strip().lower()
    if clean_period not in ("3m", "6m", "1y", "2y", "all"):
        clean_period = "1y"
    ex_list = _parse_code_list(req.exclude_codes)
    in_list = _parse_code_list(req.include_codes)
    c_tag = _constraint_cache_tag(ex_list, in_list)

    job_id = uuid.uuid4().hex[:12]
    now_ts = time.time()
    job_rec: Dict[str, Any] = {
        "job_id": job_id,
        "status": "running",
        "progress_pct": 5,
        "stage_text": "正在初始化全市场量化求解引擎与本地真净值湖仓...",
        "created_ts": now_ts,
        "elapsed_ms": 0,
        "result": None,
        "error": None,
    }
    with _QUANT_JOBS_LOCK:
        # 清理超过 15 分钟的旧任务防内存增长
        if len(_QUANT_JOBS) > 40:
            stale = [k for k, v in _QUANT_JOBS.items() if (now_ts - float(v.get("created_ts", 0))) > 900.0]
            for k in stale:
                _QUANT_JOBS.pop(k, None)
        _QUANT_JOBS[job_id] = job_rec

    def _run_job() -> None:
        t0 = time.monotonic()

        def _cb(pct: int, msg: str) -> None:
            with _QUANT_JOBS_LOCK:
                if job_id in _QUANT_JOBS:
                    _QUANT_JOBS[job_id]["progress_pct"] = min(84, max(5, int(pct * 0.84)))
                    _QUANT_JOBS[job_id]["stage_text"] = str(msg)
                    _QUANT_JOBS[job_id]["elapsed_ms"] = int(round((time.monotonic() - t0) * 1000.0))

        try:
            _, _, pm, snap = _get_active_context(None)
            solved = solve_goal_driven_portfolio(
                risk_level=tier,
                fund_count=n_funds,
                model_id=model_id,
                target_return_pct=t_ret,
                horizon_months=h_mon,
                universe_mode=u_mode,
                market_snapshot=snap,
                force_recompute=bool(req.force),
                progress_cb=_cb,
                exclude_codes=ex_list,
                include_codes=in_list,
                investment_amount=cap,
            )
            with _QUANT_JOBS_LOCK:
                if job_id in _QUANT_JOBS:
                    _QUANT_JOBS[job_id]["progress_pct"] = 88
                    _QUANT_JOBS[job_id]["stage_text"] = "正在合成真实复权净值回测曲线与 10,000 次极端修复周期测算..."
                    _QUANT_JOBS[job_id]["elapsed_ms"] = int(round((time.monotonic() - t0) * 1000.0))

            bp_payload = _build_blueprint_payload(
                solved=solved,
                tier=tier,
                model_id=model_id,
                n_funds=n_funds,
                cap=cap,
                t_ret=t_ret,
                h_mon=h_mon,
                u_mode=u_mode,
                pm=pm,
                snap=snap,
            )
            bt_payload = _build_backtest_curves_payload(
                solved_bundle=solved,
                clean_tier=tier,
                mode="model_live",
                clean_model=model_id,
                n_funds=n_funds,
                clean_period=clean_period,
                t_ret=t_ret,
                h_mon=h_mon,
                u_mode=u_mode,
                snap=snap,
                force=bool(req.force),
                exclude_codes=ex_list,
                include_codes=in_list,
            )
            cache_key = f"{tier}:model_live:{model_id}:{n_funds}:{clean_period}:{round(t_ret, 1)}:{h_mon}:{u_mode}:{c_tag}"
            with _BACKTEST_CURVES_LOCK:
                _BACKTEST_CURVES_CACHE[cache_key] = (time.time(), bt_payload)

            with _QUANT_JOBS_LOCK:
                if job_id in _QUANT_JOBS:
                    _QUANT_JOBS[job_id]["status"] = "done"
                    _QUANT_JOBS[job_id]["progress_pct"] = 100
                    _QUANT_JOBS[job_id]["stage_text"] = "全市场量化选基、真实净值回测与极端周期测算完成"
                    _QUANT_JOBS[job_id]["elapsed_ms"] = int(round((time.monotonic() - t0) * 1000.0))
                    _QUANT_JOBS[job_id]["result"] = {
                        "blueprint": bp_payload,
                        "backtest_curves": bt_payload,
                    }
        except Exception as exc:
            logger.exception("异步量化求解失败: %s", exc)
            with _QUANT_JOBS_LOCK:
                if job_id in _QUANT_JOBS:
                    _QUANT_JOBS[job_id]["status"] = "error"
                    _QUANT_JOBS[job_id]["error"] = str(exc)
                    _QUANT_JOBS[job_id]["stage_text"] = f"求解中断：{exc}"
                    _QUANT_JOBS[job_id]["elapsed_ms"] = int(round((time.monotonic() - t0) * 1000.0))

    threading.Thread(target=_run_job, name=f"agy2-quant-solve-{job_id}", daemon=True).start()
    return _sanitize_v1_payload({
        "job_id": job_id,
        "status": "running",
        "progress_pct": 5,
        "stage_text": job_rec["stage_text"],
    })


@app.get("/api/v1/quant/solve/{job_id}")
def api_v1_quant_solve_status(job_id: str) -> Dict[str, Any]:
    with _QUANT_JOBS_LOCK:
        job = _QUANT_JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="求解任务不存在或已过期")
        snap_job = {
            "job_id": job["job_id"],
            "status": job["status"],
            "progress_pct": job["progress_pct"],
            "stage_text": job["stage_text"],
            "elapsed_ms": job["elapsed_ms"],
            "error": job.get("error"),
        }
        if job["status"] == "done":
            snap_job["result"] = job.get("result")
    return _sanitize_v1_payload(snap_job)


@app.get("/api/v1/recommend/blueprint")
def api_v1_recommend_blueprint(
    risk_level: str = "C3",
    amount: float = 50000.0,
    fund_count: int = 6,
    model: str = "all_weather",
    target_return_pct: float = 10.0,
    horizon_months: int = 12,
    universe_mode: str = "index_only",
    force: bool = False,
    exclude_codes: Optional[str] = None,
    include_codes: Optional[str] = None,
) -> Dict[str, Any]:
    from goal_driven_selector import solve_goal_driven_portfolio

    tier = str(risk_level or "C3").upper().strip()
    if tier not in _RISK_TIER_META:
        tier = "C3"
    model_id = str(model or "all_weather").strip().lower()
    if model_id not in _QUANT_MODELS_META:
        model_id = "all_weather"
    u_mode = str(universe_mode or "index_only").strip().lower()
    if u_mode not in ("full_market", "index_only"):
        u_mode = "index_only"
    n_funds = max(3, min(8, int(fund_count or 6)))
    cap = max(1000.0, float(amount or 50000.0))
    t_ret = max(2.0, min(60.0, float(target_return_pct or 10.0)))
    h_mon = max(3, min(60, int(horizon_months or 12)))
    ex_list = _parse_code_list(exclude_codes)
    in_list = _parse_code_list(include_codes)

    _, _, pm, snap = _get_active_context(None)
    solved = solve_goal_driven_portfolio(
        risk_level=tier,
        fund_count=n_funds,
        model_id=model_id,
        target_return_pct=t_ret,
        horizon_months=h_mon,
        universe_mode=u_mode,
        market_snapshot=snap,
        force_recompute=bool(force),
        exclude_codes=ex_list,
        include_codes=in_list,
        investment_amount=cap,
    )
    return _build_blueprint_payload(
        solved=solved,
        tier=tier,
        model_id=model_id,
        n_funds=n_funds,
        cap=cap,
        t_ret=t_ret,
        h_mon=h_mon,
        u_mode=u_mode,
        pm=pm,
        snap=snap,
    )


@app.get("/api/v1/charts/backtest_curves")
def api_v1_charts_backtest_curves(
    tier: str = "C3",
    mode: str = "model_live",
    model: str = "all_weather",
    fund_count: int = 6,
    period: str = "1y",
    target_return_pct: float = 10.0,
    horizon_months: int = 12,
    universe_mode: str = "index_only",
    force: bool = False,
    exclude_codes: Optional[str] = None,
    include_codes: Optional[str] = None,
) -> Dict[str, Any]:
    clean_tier = str(tier or "C3").upper().strip()
    if clean_tier not in _RISK_TIER_META:
        clean_tier = "C3"
    clean_model = str(model or "all_weather").strip().lower()
    if clean_model not in _QUANT_MODELS_META:
        clean_model = "all_weather"
    u_mode = str(universe_mode or "index_only").strip().lower()
    if u_mode not in ("full_market", "index_only"):
        u_mode = "index_only"
    n_funds = max(3, min(8, int(fund_count or 6)))
    t_ret = max(2.0, min(60.0, float(target_return_pct or 10.0)))
    h_mon = max(3, min(60, int(horizon_months or 12)))
    clean_period = str(period or "1y").strip().lower()
    if clean_period not in ("3m", "6m", "1y", "2y", "all"):
        clean_period = "1y"
    ex_list = _parse_code_list(exclude_codes)
    in_list = _parse_code_list(include_codes)
    c_tag = _constraint_cache_tag(ex_list, in_list)

    cache_key = f"{clean_tier}:{mode}:{clean_model}:{n_funds}:{clean_period}:{round(t_ret, 1)}:{h_mon}:{u_mode}:{c_tag}"
    if not force:
        with _BACKTEST_CURVES_LOCK:
            cached = _BACKTEST_CURVES_CACHE.get(cache_key)
            if cached and (time.time() - cached[0]) < 300.0:
                return cached[1]

    snap = StrategyBridge.get_latest_market_snapshot(force_reload=False)
    payload = _build_backtest_curves_payload(
        solved_bundle=None,
        clean_tier=clean_tier,
        mode=mode,
        clean_model=clean_model,
        n_funds=n_funds,
        clean_period=clean_period,
        t_ret=t_ret,
        h_mon=h_mon,
        u_mode=u_mode,
        snap=snap,
        force=bool(force),
        exclude_codes=ex_list,
        include_codes=in_list,
    )
    with _BACKTEST_CURVES_LOCK:
        _BACKTEST_CURVES_CACHE[cache_key] = (time.time(), payload)
    return payload


@app.get("/api/v1/charts/crowding_quadrant")
def api_v1_charts_crowding_quadrant(
    ledger_id: Optional[str] = None,
    codes: Optional[str] = None,
) -> Dict[str, Any]:
    _, lid, pm, _ = _get_active_context(ledger_id)
    holdings = getattr(pm, "holdings", {}) or {}
    # 若前端显式传入上方全市场推荐组合代码列表，则严格展示该方案的真实 MA20 乖离与拥挤度象限；否则回退当前账本核心持仓
    explicit_codes: List[str] = []
    if codes:
        for tok in str(codes).split(","):
            c = tok.strip().zfill(6) if tok.strip().isdigit() else tok.strip()
            if c and c not in explicit_codes:
                explicit_codes.append(c)

    if explicit_codes:
        core_codes = explicit_codes[:12]
        scope_mode = "recommended_portfolio"
    else:
        core_codes = [c for c, h in sorted(holdings.items(), key=lambda x: -float(getattr(x[1], "market_value", 0.0) or 0.0)) if float(getattr(h, "market_value", 0.0) or 0.0) >= 200.0]
        if not core_codes:
            core_codes = ["005561", "110020", "002351", "017436", "011612", "000216"]
        else:
            for c in ("005561", "110020", "002351", "017436", "011612", "000216"):
                if c not in core_codes and len(core_codes) < 12:
                    core_codes.append(c)
        scope_mode = "ledger_holdings"

    points = []
    for code in core_codes[:12]:
        try:
            d = pm.get_fund_smart_money_crowding(code, force_reload=True) or {}
            fname = str(d.get("fund_name") or code)
            points.append({
                "fund_code": code,
                "fund_name": fname,
                "short_name": str(d.get("short_name") or fname)[:10],
                "bias_20": round(float(d.get("bias_20", 0.0) or 0.0), 2),
                "crowding_score": round(float(d.get("crowding_score", 50.0) or 50.0), 1),
                "ret_20d": round(float(d.get("ret_20d", 0.0) or 0.0), 2),
                "quadrant": str(d.get("quadrant_tag") or "温和复苏区"),
                "advisory_tip": str(d.get("advisory_tip") or ""),
                "in_holdings": code in holdings,
            })
        except Exception:
            continue

    return _sanitize_v1_payload({"ledger_id": lid, "scope_mode": scope_mode, "count": len(points), "points": points})


@app.get("/api/v1/charts/scenario_backtest")
def api_v1_charts_scenario_backtest(
    start_date: str = "2024-09-18",
    tier: str = "C3",
    capital: float = 100000.0,
    dynamic_rebalance: bool = True,
    model: Optional[str] = None,
    fund_count: Optional[int] = None,
    target_return_pct: Optional[float] = None,
    horizon_months: Optional[int] = None,
    universe_mode: str = "index_only",
    exclude_codes: Optional[str] = None,
    include_codes: Optional[str] = None,
) -> Dict[str, Any]:
    clean_tier = str(tier or "C3").upper().strip()
    if clean_tier not in _RISK_TIER_META:
        clean_tier = "C3"
    clean_date = str(start_date or "2024-09-18").strip()[:10]
    cap = max(1000.0, float(capital or 100000.0))

    portfolio_name = f"动态策略模板 ({clean_tier})"
    used_proxy_early = False
    proxy_note = ""
    portfolio_weights: Optional[Dict[str, float]] = None

    if model is not None:
        from goal_driven_selector import simulate_portfolio_scenario_backtest, solve_goal_driven_portfolio

        clean_model = str(model or "all_weather").strip().lower()
        if clean_model not in _QUANT_MODELS_META:
            clean_model = "all_weather"
        u_mode = str(universe_mode or "index_only").strip().lower()
        if u_mode not in ("full_market", "index_only"):
            u_mode = "index_only"
        n_funds = max(3, min(8, int(fund_count or 6)))
        t_ret = max(2.0, min(60.0, float(target_return_pct if target_return_pct is not None else 10.0)))
        h_mon = max(3, min(60, int(horizon_months if horizon_months is not None else 12)))
        ex_list = _parse_code_list(exclude_codes)
        in_list = _parse_code_list(include_codes)

        snap = StrategyBridge.get_latest_market_snapshot(force_reload=False)
        solved = solve_goal_driven_portfolio(
            risk_level=clean_tier,
            fund_count=n_funds,
            model_id=clean_model,
            target_return_pct=t_ret,
            horizon_months=h_mon,
            universe_mode=u_mode,
            market_snapshot=snap,
            force_recompute=False,
            exclude_codes=ex_list,
            include_codes=in_list,
        )
        res = simulate_portfolio_scenario_backtest(
            solved_bundle=solved,
            start_date=clean_date,
            dynamic_rebalance=bool(dynamic_rebalance),
        )
        u_tag = "全市场" if u_mode == "full_market" else "低费指数"
        portfolio_name = f"{_QUANT_MODELS_META[clean_model]['name']} ({clean_tier}·{u_tag}·{n_funds}只)"
        used_proxy_early = bool(res.get("used_proxy_early", False))
        proxy_note = str(res.get("proxy_note", ""))
        portfolio_weights = res.get("portfolio_weights")
    else:
        res = StrategyBridge.run_historical_time_machine_backtest(
            target_date=clean_date,
            tier=clean_tier,
            capital=cap,
            dynamic_rebalance=bool(dynamic_rebalance),
        ) or {}

    curve_df = res.get("curve_df")
    dates: List[str] = []
    strat_nav: List[float] = []
    h300_nav: List[float] = []
    bm50_nav: List[float] = []
    if curve_df is not None and not curve_df.empty:
        n_rows = len(curve_df)
        step = max(1, n_rows // 240)
        idx_list = list(range(0, n_rows, step))
        if idx_list[-1] != n_rows - 1:
            idx_list.append(n_rows - 1)
        df_s = curve_df.iloc[idx_list]
        dates = [str(d)[:10] for d in df_s["date"].tolist()]
        strat_nav = [round(float(x), 4) for x in df_s["strategy_net_nav"].fillna(1.0).tolist()]
        h300_nav = [round(float(x), 4) for x in df_s["h300_nav"].fillna(1.0).tolist()]
        if "benchmark_nav" in df_s.columns:
            bm50_nav = [round(float(x), 4) for x in df_s["benchmark_nav"].fillna(1.0).tolist()]

    return _sanitize_v1_payload({
        "start_date": str(res.get("target_date") or clean_date),
        "tier": clean_tier,
        "portfolio_name": portfolio_name,
        "used_proxy_early": used_proxy_early,
        "proxy_note": proxy_note,
        "portfolio_weights": portfolio_weights,
        "dynamic_rebalance": bool(dynamic_rebalance),
        "kpis": {
            "m3": res.get("kpi_3m"),
            "m6": res.get("kpi_6m"),
            "y1": res.get("kpi_1y"),
            "all": res.get("kpi_all"),
        },
        "dates": dates,
        "strategy_nav": strat_nav,
        "hs300_nav": h300_nav,
        "balanced_nav": bm50_nav,
    })


@app.get("/api/v1/tools/etf_premiums")
def api_v1_tools_etf_premiums() -> Dict[str, Any]:
    _, _, pm, _ = _get_active_context(None)
    try:
        alerts = pm.check_etf_premiums() or []
    except Exception as exc:
        logger.warning("check_etf_premiums 异常: %s", exc)
        alerts = []
    is_offline = any(bool(a.get("is_offline_snapshot", False)) for a in alerts)
    first_ts = str(alerts[0].get("timestamp", "")) if alerts else ""
    first_src = str(alerts[0].get("source_label", "离线快照" if is_offline else "实时行情")) if alerts else "实时行情"
    items = [
        {
            "code": str(a.get("code", "")),
            "name": str(a.get("name", "")),
            "price": float(a.get("price", 0.0) or 0.0),
            "iopv": float(a.get("iopv", 0.0) or 0.0),
            "premium_pct": round(float(a.get("premium_pct", 0.0) or 0.0), 2),
            "timestamp": str(a.get("timestamp", "")),
            "is_offline_snapshot": bool(a.get("is_offline_snapshot", False)),
            "source_label": str(a.get("source_label", first_src)),
            "advice": "场内溢价超过 0.8% 安全线，建议改用场外联接基金或等待溢价回落，避免高位接盘。",
        }
        for a in alerts
    ]
    return _sanitize_v1_payload({
        "alert_count": len(items),
        "is_offline_snapshot": is_offline,
        "snapshot_timestamp": first_ts,
        "source_label": first_src,
        "items": items,
    })


@app.get("/api/v1/tools/dividend_advice")
def api_v1_tools_dividend_advice(ledger_id: Optional[str] = None) -> Dict[str, Any]:
    _, lid, pm, snap = _get_active_context(ledger_id)
    cur_erp = round(float(snap.get("erp_percentile", 75.0) or 75.0), 1)
    if cur_erp >= 70.0:
        rec_mode = "reinvest"
        rec_label = "红利再投资"
        summary = f"当前股债性价比（ERP）历史分位达 {cur_erp:.1f}%，处于偏低估区间：建议基金分红方式优先设为【红利再投资】，免申购费自动积累更多份额。"
    elif cur_erp <= 35.0:
        rec_mode = "cash"
        rec_label = "现金分红"
        summary = f"当前股债性价比（ERP）历史分位为 {cur_erp:.1f}%，处于偏高估区间：建议基金分红方式优先设为【现金分红】，零赎回费落袋为安。"
    else:
        rec_mode = "neutral"
        rec_label = "红利基金选再投资，成长基金选现金分红"
        summary = f"当前股债性价比（ERP）历史分位为 {cur_erp:.1f}%，处于中性均衡区间：红利与宽基底仓可设为【红利再投资】，高波动成长基金可设为【现金分红】。"

    return _sanitize_v1_payload({
        "ledger_id": lid,
        "erp_percentile": cur_erp,
        "recommended_mode": rec_mode,
        "recommended_label": rec_label,
        "summary": summary,
    })


# =====================================================================
# Phase 2 (v2.3.0): 分批建仓向导 / 14:30 尾盘速决 / 真实流水与 XIRR
# =====================================================================

class StagedEntryRequest(BaseModel):
    items: List[Dict[str, Any]]
    total_amount: float = 50000.0
    horizon_months: int = 24
    mode: str = "smart_3_tranche"
    market_regime: str = ""


class CashflowRecordRequest(BaseModel):
    ledger_id: Optional[str] = None
    date: str
    tx_type: str = "BUY"
    amount: float
    fund_code: str = ""
    fund_name: str = ""
    note: str = ""


@app.post("/api/v1/plan/staged_entry")
def api_v1_plan_staged_entry(req: StagedEntryRequest) -> Dict[str, Any]:
    from phase2_workflow_engine import build_staged_entry_plan

    plan = build_staged_entry_plan(
        items=req.items,
        total_amount=req.total_amount,
        horizon_months=req.horizon_months,
        mode=req.mode,
        market_regime=req.market_regime,
    )
    return _sanitize_v1_payload(plan)


@app.get("/api/v1/trading/cutoff_brief")
def api_v1_trading_cutoff_brief(
    ledger_id: Optional[str] = None,
    target_profit_pct: float = 15.0,
    target_source: str = "ledger_smooth",
    tier: Optional[str] = None,
    model: str = "all_weather",
    fund_count: int = 6,
    universe_mode: str = "index_only",
    horizon_months: int = 24,
) -> Dict[str, Any]:
    from market_lakehouse import load_elite_lakehouse
    from phase2_workflow_engine import build_cutoff_quick_brief, evaluate_holding_take_profit_radar

    mlm, lid, pm, snap = _get_active_context(ledger_id)
    holdings = getattr(pm, "holdings", {}) or {}
    nav_df_tp, _, _ = load_elite_lakehouse()
    tp_map = evaluate_holding_take_profit_radar(
        holdings, nav_matrix=nav_df_tp, ledger_id=lid
    )
    h_rows = [
        {
            "fund_code": str(code).strip().zfill(6),
            "fund_name": str(getattr(h, "fund_name", code)),
            "take_profit": tp_map.get(str(code).strip().zfill(6), {}),
        }
        for code, h in holdings.items()
    ]
    eff_tier = str(tier or "").upper().strip()
    if eff_tier not in _RISK_TIER_META:
        eff_tier = _resolve_ledger_default_tier(lid, mlm)
    reb_summary: Optional[Dict[str, Any]] = None
    try:
        if holdings:
            reb_summary = api_v1_rebalance(
                ledger_id=lid,
                tier=eff_tier,
                target_source=target_source,
                model=model,
                fund_count=fund_count,
                universe_mode=universe_mode,
                horizon_months=horizon_months,
            )
    except Exception:
        reb_summary = None

    verdict = _arbitrate_market_verdict(snap)
    brief = build_cutoff_quick_brief(
        holdings_rows=h_rows,
        rebalance_summary=reb_summary,
        market_verdict=verdict,
    )
    brief["ledger_id"] = lid
    return _sanitize_v1_payload(brief)


# =====================================================================
# Proactive Three-Slot Briefings & Notification REST Contract (v2.8)
# =====================================================================

class BriefingGenerateRequest(BaseModel):
    slot: str
    ledger_id: Optional[str] = None
    force_refresh: bool = False


class BriefingAckRequest(BaseModel):
    briefing_id: str
    channel: str = "web"
    action: str = "delivered"


class BriefingTestRequest(BaseModel):
    channel: str = "desktop"


@app.get("/api/v1/briefings/today")
def api_v1_briefings_today(ledger_id: Optional[str] = None) -> Dict[str, Any]:
    from briefing_engine import get_today_briefings_overview

    _, lid, _, _ = _get_active_context(ledger_id)
    return _sanitize_v1_payload(get_today_briefings_overview(ledger_id=lid))


@app.post("/api/v1/briefings/generate")
def api_v1_briefings_generate(req: BriefingGenerateRequest) -> Dict[str, Any]:
    try:
        card = _generate_live_slot_briefing(
            slot=str(req.slot or "").strip(),
            ledger_id=req.ledger_id,
            force_refresh=bool(req.force_refresh),
        )
        return _sanitize_v1_payload(card)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/v1/briefings/history")
def api_v1_briefings_history(ledger_id: Optional[str] = None, days: int = 7) -> Dict[str, Any]:
    from briefing_engine import list_briefing_history

    _, lid, _, _ = _get_active_context(ledger_id)
    items = list_briefing_history(ledger_id=lid, days=days)
    return _sanitize_v1_payload({"ledger_id": lid, "days": len(items), "items": items})


@app.get("/api/v1/briefings/preferences")
def api_v1_briefings_preferences_get() -> Dict[str, Any]:
    from briefing_engine import load_briefing_preferences

    return _sanitize_v1_payload(load_briefing_preferences())


@app.post("/api/v1/briefings/preferences")
def api_v1_briefings_preferences_set(payload: Dict[str, Any]) -> Dict[str, Any]:
    from briefing_engine import save_briefing_preferences

    try:
        saved = save_briefing_preferences(payload)
        return _sanitize_v1_payload(saved)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/v1/briefings/pending")
def api_v1_briefings_pending(
    channel: str = "web",
    ledger_id: Optional[str] = None,
    wait_sec: float = 0.0,
) -> Dict[str, Any]:
    lid = str(ledger_id or "").strip() or _resolve_active_ledger_id_safe()
    sched = _get_briefing_scheduler(auto_start=False)
    items = sched.pop_pending(channel=channel, ledger_id=lid, wait_sec=wait_sec)
    return _sanitize_v1_payload({"channel": channel, "ledger_id": lid, "items": items})


@app.post("/api/v1/briefings/ack")
def api_v1_briefings_ack(req: BriefingAckRequest) -> Dict[str, Any]:
    from briefing_engine import record_delivery_ack

    if str(req.briefing_id or "").startswith("test:"):
        return _sanitize_v1_payload({"status": "ok", "briefing_id": req.briefing_id, "is_test": True})
    try:
        res = record_delivery_ack(briefing_id=req.briefing_id, channel=req.channel, action=req.action)
        return _sanitize_v1_payload({"status": "ok", **res})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/v1/briefings/test")
def api_v1_briefings_test(req: BriefingTestRequest) -> Dict[str, Any]:
    ch = str(req.channel or "desktop").strip().lower()
    title = "AGY2 主动简报 · 通道测试"
    body = "通知通道工作正常：交易日 08:45 盘前、11:35 午休、14:30 尾盘将按时送达（默认隐藏金额防旁窥）。"
    if ch == "desktop":
        sched = _get_briefing_scheduler(auto_start=False)
        item = sched.enqueue_test_notification("desktop", title, body)
        return _sanitize_v1_payload({"status": "queued", "channel": "desktop", "item": item})
    return _sanitize_v1_payload({
        "status": "ready",
        "channel": ch,
        "item": {"briefing_id": f"test:{int(time.time() * 1000)}:{ch}", "title": title, "body": body, "is_test": True},
    })


class BriefingAutoPrepareRequest(BaseModel):
    ledger_id: Optional[str] = None


@app.post("/api/v1/briefings/auto_prepare")
def api_v1_briefings_auto_prepare(req: BriefingAutoPrepareRequest) -> Dict[str, Any]:
    """
    打开工作台时主动静默就绪：
    若已启用主动简报且当前应呈现时段尚未生成，自动生成该时段最新事实卡（无需用户点“立即生成”）。
    """
    from briefing_engine import (
        get_today_briefings_overview,
        load_briefing_preferences,
        resolve_current_proactive_slot,
    )

    _, lid, _, _ = _get_active_context(req.ledger_id)
    prefs = load_briefing_preferences()
    today = get_today_briefings_overview(ledger_id=lid)
    slot = resolve_current_proactive_slot(preferences=prefs)
    prepared = False
    card = (today.get("slots") or {}).get(slot)
    if prefs.get("enabled", True) and prefs.get("auto_prepare_on_open", True):
        if card is None or (isinstance(card, dict) and card.get("data_quality") == "degraded_offline"):
            try:
                card = _generate_live_slot_briefing(slot=slot, ledger_id=lid, force_refresh=False)
                prepared = True
                today = get_today_briefings_overview(ledger_id=lid)
            except Exception as exc:
                logger.warning("auto_prepare slot=%s skipped: %s", slot, exc)
    return _sanitize_v1_payload({
        "prepared": prepared,
        "slot": slot,
        "card": card,
        "today": today,
    })


@app.get("/api/v1/briefings/diagnostics")
def api_v1_briefings_diagnostics(ledger_id: Optional[str] = None) -> Dict[str, Any]:
    from briefing_engine import get_today_briefings_overview

    _, lid, _, _ = _get_active_context(ledger_id)
    sched = _get_briefing_scheduler(auto_start=False)
    today = get_today_briefings_overview(ledger_id=lid)
    diag = sched.get_diagnostics()
    return _sanitize_v1_payload({
        "ledger_id": lid,
        "is_trade_day": today.get("is_trade_day"),
        "recommended_slot": today.get("recommended_slot"),
        "next_slot": today.get("next_slot"),
        "next_slot_time": today.get("next_slot_time"),
        **diag,
    })


@app.get("/api/v1/ledger/cashflows")
def api_v1_ledger_cashflows_get(ledger_id: Optional[str] = None) -> Dict[str, Any]:
    from phase2_workflow_engine import summarize_ledger_xirr

    _, lid, pm, _ = _get_active_context(ledger_id)
    holdings = getattr(pm, "holdings", {}) or {}
    total_eq = float(getattr(pm, "total_equity", 0.0) or 0.0)
    avail_cash = float(getattr(pm, "available_cash", 0.0) or 0.0)
    return _sanitize_v1_payload(
        summarize_ledger_xirr(
            ledger_id=lid,
            holdings=holdings,
            total_equity=total_eq,
            available_cash=avail_cash,
        )
    )


@app.post("/api/v1/ledger/cashflows")
def api_v1_ledger_cashflows_add(req: CashflowRecordRequest) -> Dict[str, Any]:
    from phase2_workflow_engine import append_ledger_cashflow, summarize_ledger_xirr

    with _LEDGER_WRITE_LOCK:
        _, lid, pm, _ = _get_active_context(req.ledger_id)
        try:
            rec = append_ledger_cashflow(
                ledger_id=lid,
                tx_date=req.date,
                tx_type=req.tx_type,
                amount=req.amount,
                fund_code=req.fund_code,
                fund_name=req.fund_name,
                note=req.note,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        holdings = getattr(pm, "holdings", {}) or {}
        summary = summarize_ledger_xirr(
            ledger_id=lid,
            holdings=holdings,
            total_equity=float(getattr(pm, "total_equity", 0.0) or 0.0),
            available_cash=float(getattr(pm, "available_cash", 0.0) or 0.0),
        )
        return _sanitize_v1_payload({"added": rec, "summary": summary})


@app.post("/api/v1/ledger/cashflows/seed_opening")
def api_v1_ledger_cashflows_seed_opening(ledger_id: Optional[str] = None) -> Dict[str, Any]:
    """一键按当前账本持仓成本 + 现金补录历史期初本金，消除仅录增量流水时的 XIRR 偏高失真。"""
    from phase2_workflow_engine import seed_opening_cashflow_from_holdings, summarize_ledger_xirr

    with _LEDGER_WRITE_LOCK:
        _, lid, pm, _ = _get_active_context(ledger_id)
        holdings = getattr(pm, "holdings", {}) or {}
        avail_cash = float(getattr(pm, "available_cash", 0.0) or 0.0)
        seeded = seed_opening_cashflow_from_holdings(lid, holdings=holdings, available_cash=avail_cash)
        summary = summarize_ledger_xirr(
            ledger_id=lid,
            holdings=holdings,
            total_equity=float(getattr(pm, "total_equity", 0.0) or 0.0),
            available_cash=avail_cash,
        )
        return _sanitize_v1_payload({"seeded": bool(seeded is not None), "record": seeded, "summary": summary})


@app.delete("/api/v1/ledger/cashflows/{record_id}")
def api_v1_ledger_cashflows_delete(record_id: str, ledger_id: Optional[str] = None) -> Dict[str, Any]:
    from phase2_workflow_engine import delete_ledger_cashflow, summarize_ledger_xirr

    with _LEDGER_WRITE_LOCK:
        _, lid, pm, _ = _get_active_context(ledger_id)
        deleted = delete_ledger_cashflow(lid, record_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"未找到交易流水记录: {record_id}")
        holdings = getattr(pm, "holdings", {}) or {}
        summary = summarize_ledger_xirr(
            ledger_id=lid,
            holdings=holdings,
            total_equity=float(getattr(pm, "total_equity", 0.0) or 0.0),
            available_cash=float(getattr(pm, "available_cash", 0.0) or 0.0),
        )
        return _sanitize_v1_payload({"deleted": True, "record_id": record_id, "summary": summary})


# =====================================================================
# 单端口静态前端托管（当 web/dist 构建产物存在时自动挂载；支持 Tauri Sidecar 环境变量）
# =====================================================================
def _resolve_web_dist_dir() -> Path:
    env_dist = os.environ.get("AGY2_WEB_DIST_DIR", "").strip()
    if env_dist:
        cand = Path(env_dist).expanduser().resolve()
        if (cand / "index.html").exists():
            return cand
    for cand in (
        runtime_paths.get_bundle_root() / "web_dist",
        ROOT_DIR / "web" / "dist",
        runtime_paths.get_workspace_root() / "web" / "dist",
    ):
        if (cand / "index.html").exists():
            return cand.resolve()
    return ROOT_DIR / "web" / "dist"


_WEB_DIST_DIR = _resolve_web_dist_dir()
if (_WEB_DIST_DIR / "index.html").exists():
    from fastapi.responses import FileResponse, HTMLResponse
    from fastapi.staticfiles import StaticFiles

    _assets_dir = _WEB_DIST_DIR / "assets"
    if _assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(_assets_dir)), name="web_assets")

    def _build_spa_index_response():
        index_path = _WEB_DIST_DIR / "index.html"
        tok = _get_required_auth_token()
        is_desktop_shell = os.environ.get("AGY2_DESKTOP_SHELL", "").strip() == "1"
        if not tok and not is_desktop_shell:
            return FileResponse(str(index_path))
        html_raw = index_path.read_text(encoding="utf-8")
        meta_tags: List[str] = []
        if tok:
            meta_tags.append(f'<meta name="agy2-session-token" content="{tok}" />')
        if is_desktop_shell:
            meta_tags.append('<meta name="agy2-desktop-shell" content="1" />')
        inject_str = "\n  ".join(meta_tags)
        if "</head>" in html_raw:
            html_raw = html_raw.replace("</head>", f"  {inject_str}\n  </head>", 1)
        else:
            html_raw = inject_str + html_raw
        return HTMLResponse(
            content=html_raw,
            status_code=200,
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    def _serve_spa_root():
        return _build_spa_index_response()

    @app.get("/{full_path:path}", include_in_schema=False)
    def _serve_spa_fallback(full_path: str):
        if full_path.startswith("api/") or full_path in ("docs", "redoc", "openapi.json"):
            raise HTTPException(status_code=404, detail="Not Found")
        candidate = _WEB_DIST_DIR / full_path
        if candidate.is_file():
            return FileResponse(str(candidate))
        return _build_spa_index_response()
else:
    from fastapi.responses import HTMLResponse

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    def _serve_setup_guide():
        html = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>AGY2 智投 · 前端构建引导</title>
<style>body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC',sans-serif;background:#F8FAFC;color:#0F172A;margin:0;padding:48px 20px}
.box{max-width:640px;margin:0 auto;background:#fff;border:1px solid #E2E8F0;border-radius:10px;padding:28px 32px;box-shadow:0 2px 8px rgba(15,23,42,.04)}
h1{margin:0 0 10px;font-size:18px;color:#0A1628}p{font-size:13px;line-height:1.7;color:#475569}
pre{background:#0A1628;color:#F8FAFC;padding:14px 16px;border-radius:8px;font-size:12px;overflow:auto}
a{color:#1D4ED8;text-decoration:none;font-weight:600}</style></head>
<body><div class="box">
<h1>AGY2 后端服务已就绪，请先编译前端静态页面</h1>
<p>当前未检测到 <code>web/dist/index.html</code>（首次克隆仓库后需编译一次现代 Web 前端）。请在项目根目录执行以下命令，完成后刷新本页即可进入机构级投研工作台：</p>
<pre>cd web
npm install
npm run build</pre>
<p>后端量化引擎与 REST 接口已经正常启动，你可以先访问 <a href="/docs">OpenAPI 接口文档 (/docs)</a> 或 <a href="/api/v1/lakehouse/status">本地湖仓状态</a>。</p>
</div></body></html>"""
        return HTMLResponse(content=html, status_code=200)


def export_openapi_contract(output_path: Optional[Path] = None) -> Path:
    import json
    schema = app.openapi()
    targets = []
    if output_path:
        targets.append(output_path)
    else:
        ws_root = runtime_paths.get_workspace_root()
        bundle_root = runtime_paths.get_bundle_root()
        targets.append(ws_root / "docs" / "openapi_v1.json")
        agy_doc = bundle_root / "docs" / "openapi_v1.json"
        if agy_doc not in targets:
            targets.append(agy_doc)

    for target in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            json.dump(schema, f, ensure_ascii=False, indent=2)
    return targets[0]


def main() -> None:
    import argparse
    import multiprocessing
    import uvicorn

    multiprocessing.freeze_support()
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    parser = argparse.ArgumentParser(description="AGY2 Local Advisory REST API Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--export-openapi", action="store_true")
    parser.add_argument("--log-level", default="info")
    args = parser.parse_args()

    if args.export_openapi:
        out_p = export_openapi_contract()
        print(f"Exported OpenAPI contract to: {out_p}")
    else:
        uvicorn.run(app, host=args.host, port=args.port, reload=False, log_level=args.log_level)


if __name__ == "__main__":
    main()
