# -*- coding: utf-8 -*-
"""
AGY2 主动通知与每日三时段简报统一引擎 (AGY2_FundAdvisory/briefing_engine.py)
==========================================================================
严格遵守《主动通知与每日三时段简报系统设计文档 (2026-12-01)》四大铁律：
  1. 交易日三时段确定性节律（盘前 08:45 / 午休 11:35 / 尾盘 14:30~14:50 必达），非交易日静默；
  2. 100% 纯本地量化事实卡片（零 LLM、零 API Key、零个人持仓出机），无显著催化绝不编造涨跌理由；
  3. 四层金字塔消息源（L1 持仓官方公告 + L2 标红/焦点要闻 + L3 实算外盘与宏观日历 + L4 降噪补充）
     + 方案 G1 GitHub Actions `news-latest` 双轨交叉印证（客户端零海外直连、零代理探测、6h 鲜度门禁）；
  4. 通知栏金额默认脱敏（`mask_amounts_in_notification = True`），活跃账本动态解析（严禁硬编码 `"default"`）。
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import runtime_paths
from data_loader import (
    MACRO_KEYWORDS,
    NEWS_BLACKLIST,
    SECTOR_KEYWORD_RULES,
    _filter_news_item,
    _tag_news_item,
    fetch_realtime_market_news_and_catalysts,
)
from remote_bundle_sync import DEFAULT_NEWS_RELEASE_MIRRORS
from trading_calendar import CalendarParser

CST = timezone(timedelta(hours=8))

VALID_SLOTS: Tuple[str, ...] = ("pre_market", "midday", "pre_close")
SLOT_LABELS: Dict[str, str] = {
    "pre_market": "盘前隔夜简报",
    "midday": "午休半日复盘",
    "pre_close": "尾盘操作定调",
}

DEFAULT_PREFERENCES: Dict[str, Any] = {
    "enabled": True,
    "mask_amounts_in_notification": True,
    "empty_ledger_market_fallback": True,
    "enable_global_intel_pack": True,
    "browser_notification_enabled": False,
    "english_source_mode": "summary_fold",  # summary_fold | inline | zh_only
    "auto_prepare_on_open": True,
    "slots": {
        "pre_market": {"enabled": True, "time": "08:45"},
        "midday": {"enabled": True, "time": "11:35"},
        "pre_close": {"enabled": True, "time": "14:30"},
    },
}

SUB_CATEGORY_LABELS: Dict[str, str] = {
    "domestic_fund_notice": "境内 · 持仓官方公告",
    "domestic_policy_macro": "境内 · 宏观与政策",
    "domestic_market_sector": "境内 · A股与赛道",
    "overseas_central_bank": "境外 · 海外央行与官宣",
    "overseas_macro_data": "境外 · 宏观预期差",
    "overseas_market_zh": "境外 · 中文市场要闻",
    "overseas_market_en": "境外 · 英文一手快讯",
}

_DOMESTIC_HINT_KW: Tuple[str, ...] = (
    "中国人民银行", "央行", "证监会", "财政部", "统计局", "发改委", "国务院", "外管局",
    "A股", "沪指", "深成指", "创业板", "科创50", "科创板", "沪深300", "中证", "北向资金",
    "逆回购", "MLF", "LPR", "社融", "降准", "中国PMI", "中国CPI", "公募基金",
)
_OVERSEAS_HINT_KW: Tuple[str, ...] = (
    "美联储", "鲍威尔", "FOMC", "美股", "纳斯达克", "纳指", "标普", "道琼斯", "美国", "特朗普", "白宫",
    "英伟达", "苹果", "微软", "特斯拉", "欧洲央行", "欧元区", "日本央行", "日元", "英国央行",
    "港股", "恒生", "香港金管局", "伦敦金", "COMEX", "布伦特", "WTI", "中东", "俄乌", "关税",
)
_OVERSEAS_CB_KW: Tuple[str, ...] = (
    "美联储", "FOMC", "鲍威尔", "欧洲央行", "日本央行", "英国央行", "香港金管局", "联邦基金利率",
)


def classify_news_region_and_lang(
    title: str,
    source: str = "",
    tags: Optional[Sequence[str]] = None,
    matched_sectors: Optional[Sequence[str]] = None,
    explicit_region: Optional[str] = None,
    explicit_sub: Optional[str] = None,
    explicit_lang: Optional[str] = None,
) -> Tuple[str, str, str, str]:
    """
    两级正交分类：
      1) 先分语言 lang: 'zh' | 'en'
      2) 一级分 region_group: 'domestic'（境内） | 'overseas'（境外）
      3) 二级细分 sub_category（7 细分）
    """
    src = str(source or "").strip().lower()
    t = str(title or "").strip()
    tag_list = list(tags or [])
    sec_list = list(matched_sectors or [])

    # 1. 语种判定（剥离前端注入的【...】中文标牌后再统计拉丁字母与汉字占比）
    if explicit_lang in ("zh", "en"):
        lang = explicit_lang
    elif src in ("global_fed", "global_ecb", "global_cnbc"):
        lang = "en"
    else:
        body_no_badge = re.sub(r"^【[^】]{1,20}】\s*", "", t)
        latin_cnt = len(re.findall(r"[A-Za-z]", body_no_badge))
        cjk_cnt = len(re.findall(r"[\u4e00-\u9fff]", body_no_badge))
        lang = "en" if (latin_cnt >= 16 and latin_cnt > cjk_cnt * 2) else "zh"

    # 2. 境内 / 境外一级分类
    if explicit_region in ("domestic", "overseas") and src in (
        "global_fed", "global_ecb", "global_hkma", "global_cnbc", "em_focus_105", "em_focus_106"
    ):
        region = explicit_region
    elif src in ("global_fed", "global_ecb", "global_hkma", "global_cnbc", "em_focus_105", "em_focus_106"):
        region = "overseas"
    else:
        dom_hits = sum(1 for k in _DOMESTIC_HINT_KW if k in t)
        ovs_hits = sum(1 for k in _OVERSEAS_HINT_KW if k in t)
        if any(s in ("us_sp500_nasdaq", "hstech") for s in sec_list):
            ovs_hits += 1
        if any(s in ("csi_300", "csi_500", "csi_1000", "star_50", "dividend_low_vol", "csi_dividend") for s in sec_list):
            dom_hits += 1
        if lang == "en":
            region = "overseas"
        elif dom_hits > ovs_hits:
            region = "domestic"
        elif ovs_hits > dom_hits:
            region = "overseas"
        elif explicit_region in ("domestic", "overseas"):
            region = explicit_region
        else:
            region = "overseas" if src.startswith("wscn") or src.startswith("global_") else "domestic"

    # 3. 二级细分
    if region == "domestic":
        if src == "em_f10_notice" or explicit_sub == "domestic_fund_notice":
            sub = "domestic_fund_notice"
        else:
            is_pol = ("宏观流动性" in tag_list) or any(
                k in t for k in ("央行", "证监会", "财政部", "统计局", "发改委", "国务院", "逆回购", "LPR", "MLF", "降准", "降息", "社融", "PMI", "CPI", "国债")
            )
            sub = "domestic_policy_macro" if is_pol else "domestic_market_sector"
    else:
        if src in ("global_fed", "global_ecb", "global_hkma") or any(k in t for k in _OVERSEAS_CB_KW):
            sub = "overseas_central_bank"
        elif lang == "en":
            sub = "overseas_market_en"
        elif explicit_sub in SUB_CATEGORY_LABELS and explicit_sub.startswith("overseas_"):
            sub = explicit_sub
        elif any(k in t for k in ("CPI", "PCE", "非农", "PMI", "GDP", "失业率", "初请", "零售销售", "通胀")):
            sub = "overseas_macro_data"
        else:
            sub = "overseas_market_zh"

    return region, sub, SUB_CATEGORY_LABELS.get(sub, sub), lang

# 暴露桶 -> data_loader.py 真实 14 赛道键映射
BUCKET_TO_SECTORS: Dict[str, Tuple[str, ...]] = {
    "csi_300": ("csi_300", "csi_500", "csi_1000"),
    "dividend_low_vol": ("dividend_low_vol", "csi_dividend", "banking_dividend"),
    "tech_growth": ("star_50", "semiconductor"),
    "us_global": ("us_sp500_nasdaq",),
    "hk_offshore": ("hstech",),
    "gold_commodity": ("domestic_gold",),
    "bond": ("pure_bond",),
    "consumer_med": ("consumer_liquor", "pharma_health"),
}

BUCKET_LABELS: Dict[str, str] = {
    "csi_300": "A股宽基",
    "dividend_low_vol": "红利低波",
    "tech_growth": "科技成长",
    "us_global": "美股海外",
    "hk_offshore": "港股科技",
    "gold_commodity": "黄金商品",
    "bond": "固收纯债",
    "consumer_med": "消费医药",
}

AUTHORITY_KEYWORDS: Tuple[str, ...] = (
    "央行", "中国人民银行", "证监会", "财政部", "统计局", "发改委", "国务院", "外管局",
    "美联储", "鲍威尔", "FOMC", "欧洲央行", "香港金管局", "财政政策", "货币政策",
)

# L4 个股微噪声过滤词（排除单一个股公告/券商早报观点/小期货流水账）
MICRO_NOISE_PATTERNS: Tuple[str, ...] = (
    "减持", "增持", "大宗交易", "问询函", "监管函", "龙虎榜", "停牌", "复牌",
    "早报", "午评", "晚评", "研报指出", "券商认为", "主力合约", "涨停", "跌停",
    "业绩快报", "股东拟", "回购股份", "质押", "解禁",
)

# L1 持仓基金官方公告分类规则（只保留 4 类高价值事件，过滤招募书/系统维护/定期报告）
NOTICE_EXCLUDE_KEYWORDS: Tuple[str, ...] = (
    "招募说明书", "产品资料概要", "系统维护", "网上交易", "季报", "年报", "年度报告",
    "中期报告", "销售机构", "代销", "费率优惠", "风险提示性公告", "基金合同", "托管协议",
)
NOTICE_TYPE_RULES: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    ("limit_purchase", "申购限额变动", ("暂停申购", "暂停大额", "限制申购", "大额申购", "恢复申购", "恢复大额", "限额")),
    ("dividend", "基金分红公告", ("分红", "收益分配", "派息")),
    ("manager_change", "基金经理变更", ("基金经理变更", "增聘基金经理", "解聘基金经理", "离任", "新任基金经理")),
    ("liquidation_risk", "清盘/转型预警", ("清算", "清盘", "基金份额持有人大会", "资产净值低于", "终止合同", "转型")),
)

_HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "*/*",
}

_BRIEFING_IO_LOCK = threading.RLock()
_GLOBAL_INTEL_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}
_GLOBAL_INTEL_TTL_SEC = 900.0  # 15 min local cache


def _now_cst(now_dt: Optional[datetime] = None) -> datetime:
    if now_dt is None:
        return datetime.now(CST)
    if now_dt.tzinfo is None:
        return now_dt.replace(tzinfo=CST)
    return now_dt.astimezone(CST)


def _safe_float(v: Any, default: Optional[float] = None) -> Optional[float]:
    if v is None or v == "":
        return default
    if isinstance(v, (int, float)):
        f = float(v)
        return f if math.isfinite(f) else default
    m = re.search(r"-?\d+(?:\.\d+)?", str(v).replace(",", ""))
    if not m:
        return default
    try:
        f = float(m.group(0))
        return f if math.isfinite(f) else default
    except Exception:
        return default


def _briefings_dir(data_dir: Optional[Path] = None) -> Path:
    base = Path(data_dir).resolve() if data_dir is not None else runtime_paths.get_data_dir()
    p = base / "briefings"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _atomic_write_json(path: Path, payload: Any) -> None:
    with _BRIEFING_IO_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)


def _read_json_safe(path: Path, default: Any) -> Any:
    if not path.exists():
        return copy.deepcopy(default)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return copy.deepcopy(default)


def _http_get_bytes(url: str, headers: Optional[Dict[str, str]] = None, timeout: float = 3.0) -> bytes:
    h = dict(_HTTP_HEADERS)
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


# =====================================================================
# 1. Preferences, Archive & Delivery State Persistence
# =====================================================================

def _validate_hhmm(raw: str, min_hhmm: str, max_hhmm: str, field_name: str) -> str:
    s = str(raw or "").strip()
    if not re.match(r"^\d{2}:\d{2}$", s):
        raise ValueError(f"{field_name} 时间格式无效，需为 HH:MM（如 14:30）")
    hh, mm = int(s[:2]), int(s[3:5])
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError(f"{field_name} 时间越界: {s}")
    if not (min_hhmm <= s <= max_hhmm):
        raise ValueError(f"{field_name} 必须在 {min_hhmm}~{max_hhmm} 范围内（当前: {s}）")
    return s


def load_briefing_preferences(data_dir: Optional[Path] = None) -> Dict[str, Any]:
    path = _briefings_dir(data_dir) / "preferences.json"
    saved = _read_json_safe(path, {})
    merged = copy.deepcopy(DEFAULT_PREFERENCES)
    if isinstance(saved, dict):
        for k in (
            "enabled",
            "mask_amounts_in_notification",
            "empty_ledger_market_fallback",
            "enable_global_intel_pack",
            "browser_notification_enabled",
            "auto_prepare_on_open",
        ):
            if k in saved:
                merged[k] = bool(saved[k])
        if saved.get("english_source_mode") in ("summary_fold", "inline", "zh_only"):
            merged["english_source_mode"] = str(saved["english_source_mode"])
        saved_slots = saved.get("slots") if isinstance(saved.get("slots"), dict) else {}
        for slot in VALID_SLOTS:
            sc = saved_slots.get(slot)
            if isinstance(sc, dict):
                if "enabled" in sc:
                    merged["slots"][slot]["enabled"] = bool(sc["enabled"])
                if "time" in sc and isinstance(sc["time"], str):
                    merged["slots"][slot]["time"] = sc["time"].strip()
    return merged


def save_briefing_preferences(patch: Dict[str, Any], data_dir: Optional[Path] = None) -> Dict[str, Any]:
    cur = load_briefing_preferences(data_dir)
    if not isinstance(patch, dict):
        raise ValueError("preferences payload must be a JSON object")

    for k in (
        "enabled",
        "mask_amounts_in_notification",
        "empty_ledger_market_fallback",
        "enable_global_intel_pack",
        "browser_notification_enabled",
        "auto_prepare_on_open",
    ):
        if k in patch:
            cur[k] = bool(patch[k])
    if "english_source_mode" in patch:
        mode = str(patch["english_source_mode"] or "").strip()
        if mode not in ("summary_fold", "inline", "zh_only"):
            raise ValueError("english_source_mode must be 'summary_fold', 'inline', or 'zh_only'")
        cur["english_source_mode"] = mode

    slot_bounds = {
        "pre_market": ("07:00", "09:20"),
        "midday": ("11:30", "12:45"),
        "pre_close": ("14:30", "14:50"),
    }
    if isinstance(patch.get("slots"), dict):
        for slot, (lo, hi) in slot_bounds.items():
            sc = patch["slots"].get(slot)
            if not isinstance(sc, dict):
                continue
            if "enabled" in sc:
                cur["slots"][slot]["enabled"] = bool(sc["enabled"])
            if "time" in sc:
                cur["slots"][slot]["time"] = _validate_hhmm(sc["time"], lo, hi, f"slots.{slot}.time")

    _atomic_write_json(_briefings_dir(data_dir) / "preferences.json", cur)
    return cur


def load_delivery_state(data_dir: Optional[Path] = None) -> Dict[str, Any]:
    path = _briefings_dir(data_dir) / "delivery_state.json"
    st = _read_json_safe(path, {"items": {}})
    if not isinstance(st, dict) or not isinstance(st.get("items"), dict):
        return {"items": {}}
    return st


def record_delivery_ack(
    briefing_id: str,
    channel: str,
    action: str = "delivered",
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    bid = str(briefing_id or "").strip()
    ch = str(channel or "web").strip().lower()
    act = str(action or "delivered").strip().lower()
    if not bid:
        raise ValueError("briefing_id is required")
    if act not in ("delivered", "read"):
        raise ValueError("action must be 'delivered' or 'read'")

    with _BRIEFING_IO_LOCK:
        st = load_delivery_state(data_dir)
        entry = st["items"].setdefault(bid, {"delivered_channels": [], "read": False, "updated_at": ""})
        if act == "delivered":
            if ch not in entry["delivered_channels"]:
                entry["delivered_channels"].append(ch)
        else:
            entry["read"] = True
            if ch not in entry["delivered_channels"]:
                entry["delivered_channels"].append(ch)
        entry["updated_at"] = _now_cst().strftime("%Y-%m-%dT%H:%M:%S+08:00")
        # 保留最近 180 条送达记录，防无限增长
        if len(st["items"]) > 180:
            keys_sorted = sorted(st["items"].keys())
            for old_k in keys_sorted[:-180]:
                st["items"].pop(old_k, None)
        _atomic_write_json(_briefings_dir(data_dir) / "delivery_state.json", st)
        return {"briefing_id": bid, "channel": ch, "action": act, "state": entry}


def _daily_file(trade_date: str, data_dir: Optional[Path] = None) -> Path:
    safe_d = re.sub(r"[^0-9-]", "", str(trade_date or ""))[:10]
    return _briefings_dir(data_dir) / f"{safe_d}.json"


def load_daily_archive(trade_date: str, data_dir: Optional[Path] = None) -> Dict[str, Any]:
    raw = _read_json_safe(_daily_file(trade_date, data_dir), {})
    if not isinstance(raw, dict):
        raw = {}
    raw.setdefault("trade_date", trade_date)
    raw.setdefault("ledgers", {})
    return raw


def _prune_old_archives(data_dir: Optional[Path] = None, keep_days: int = 30) -> None:
    bdir = _briefings_dir(data_dir)
    date_files = sorted(p for p in bdir.glob("????-??-??.json") if p.is_file())
    if len(date_files) > keep_days:
        for old_p in date_files[:-keep_days]:
            try:
                old_p.unlink()
            except Exception:
                pass


def save_briefing_card(
    card: Dict[str, Any],
    pre_market_anchor: Optional[Dict[str, Any]] = None,
    data_dir: Optional[Path] = None,
) -> None:
    td = str(card.get("trade_date") or _now_cst().strftime("%Y-%m-%d"))[:10]
    lid = str(card.get("ledger_id") or "")
    slot = str(card.get("slot") or "")
    with _BRIEFING_IO_LOCK:
        arch = load_daily_archive(td, data_dir)
        led_bucket = arch["ledgers"].setdefault(lid, {"slots": {}, "pre_market_anchor": None})
        led_bucket["slots"][slot] = card
        if pre_market_anchor is not None:
            led_bucket["pre_market_anchor"] = pre_market_anchor
        arch["updated_at"] = _now_cst().strftime("%Y-%m-%dT%H:%M:%S+08:00")
        _atomic_write_json(_daily_file(td, data_dir), arch)
        _prune_old_archives(data_dir, keep_days=30)


def load_pre_market_anchor(trade_date: str, ledger_id: str, data_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    arch = load_daily_archive(trade_date, data_dir)
    led = (arch.get("ledgers") or {}).get(str(ledger_id))
    if isinstance(led, dict) and isinstance(led.get("pre_market_anchor"), dict):
        return led["pre_market_anchor"]
    return None


def list_briefing_history(
    ledger_id: str,
    days: int = 7,
    data_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    bdir = _briefings_dir(data_dir)
    files = sorted((p for p in bdir.glob("????-??-??.json") if p.is_file()), reverse=True)
    out: List[Dict[str, Any]] = []
    lim = max(1, min(30, int(days or 7)))
    for fp in files:
        arch = _read_json_safe(fp, {})
        led = (arch.get("ledgers") or {}).get(str(ledger_id))
        if not isinstance(led, dict):
            continue
        slots = led.get("slots") or {}
        if not slots:
            continue
        out.append({
            "trade_date": str(arch.get("trade_date") or fp.stem),
            "slots": {s: slots.get(s) for s in VALID_SLOTS if slots.get(s)},
            "pre_market_anchor": led.get("pre_market_anchor"),
        })
        if len(out) >= lim:
            break
    return out


# =====================================================================
# 2. Live Verified 4-Tier Sources + Track B Global Intel (No Proxy Detect)
# =====================================================================

def fetch_overnight_live_snapshot(timeout: float = 3.0) -> Dict[str, Dict[str, Any]]:
    """
    隔夜/盘中跨市场实时行情（严禁沿用旧硬编码常数充当实时信号）：
      主源：东财 push2 批量 57ms（NDX, SPX, HSTECH, USDCNH, GC00Y, 518880）
      备源：新浪 hq.sinajs.cn 批量 150ms
    每项显式附带 `is_live: bool`。
    """
    out: Dict[str, Dict[str, Any]] = {
        "us_nasdaq": {"label": "纳斯达克", "chg_pct": None, "price": None, "is_live": False, "source": "none"},
        "us_sp500": {"label": "标普500", "chg_pct": None, "price": None, "is_live": False, "source": "none"},
        "hk_hstech": {"label": "恒生科技", "chg_pct": None, "price": None, "is_live": False, "source": "none"},
        "fx_usdcnh": {"label": "离岸人民币", "chg_pct": None, "price": None, "is_live": False, "source": "none"},
        "gold_global": {"label": "国际金价", "chg_pct": None, "price": None, "is_live": False, "source": "none"},
        "gold_cn": {"label": "国内黄金ETF", "chg_pct": None, "price": None, "is_live": False, "source": "none"},
    }
    code_map = {
        "NDX": "us_nasdaq",
        "SPX": "us_sp500",
        "HSTECH": "hk_hstech",
        "USDCNH": "fx_usdcnh",
        "GC00Y": "gold_global",
        "518880": "gold_cn",
    }

    # 1. EastMoney push2 batch
    try:
        url = (
            "https://push2.eastmoney.com/api/qt/ulist.np/get"
            "?fltt=2&fields=f12,f14,f2,f3,f18"
            "&secids=100.NDX,100.SPX,124.HSTECH,133.USDCNH,101.GC00Y,1.518880"
        )
        raw = _http_get_bytes(url, headers={"Referer": "https://quote.eastmoney.com/"}, timeout=timeout)
        d = json.loads(raw.decode("utf-8", errors="ignore"))
        for row in (d.get("data") or {}).get("diff") or []:
            f12 = str(row.get("f12") or "").strip().upper()
            key = code_map.get(f12)
            if not key:
                continue
            price = _safe_float(row.get("f2"))
            chg = _safe_float(row.get("f3"))
            if price is not None and chg is not None and -30.0 <= chg <= 30.0:
                out[key]["price"] = round(price, 4 if key == "fx_usdcnh" else 2)
                out[key]["chg_pct"] = round(chg, 2)
                out[key]["is_live"] = True
                out[key]["source"] = "eastmoney_push2"
    except Exception:
        pass

    # 2. Sina fallback for any missing key
    if not all(v["is_live"] for v in out.values()):
        try:
            s_url = "https://hq.sinajs.cn/list=gb_ixic,gb_inx,rt_hkHSTECH,fx_susdcnh,sh518880"
            raw = _http_get_bytes(s_url, headers={"Referer": "https://finance.sina.com.cn"}, timeout=timeout)
            txt = raw.decode("gbk", errors="ignore")
            for ln in txt.splitlines():
                if '="' not in ln:
                    continue
                lhs, rhs = ln.split('="', 1)
                parts = rhs.rstrip('";').split(",")
                if lhs.endswith("gb_ixic") and not out["us_nasdaq"]["is_live"] and len(parts) > 2:
                    p, c = _safe_float(parts[1]), _safe_float(parts[2])
                    if p is not None and c is not None:
                        out["us_nasdaq"].update({"price": round(p, 2), "chg_pct": round(c, 2), "is_live": True, "source": "sina"})
                elif lhs.endswith("gb_inx") and not out["us_sp500"]["is_live"] and len(parts) > 2:
                    p, c = _safe_float(parts[1]), _safe_float(parts[2])
                    if p is not None and c is not None:
                        out["us_sp500"].update({"price": round(p, 2), "chg_pct": round(c, 2), "is_live": True, "source": "sina"})
                elif lhs.endswith("rt_hkHSTECH") and not out["hk_hstech"]["is_live"] and len(parts) > 8:
                    p, c = _safe_float(parts[6]), _safe_float(parts[8])
                    if p is not None and c is not None:
                        out["hk_hstech"].update({"price": round(p, 2), "chg_pct": round(c, 2), "is_live": True, "source": "sina"})
                elif lhs.endswith("fx_susdcnh") and not out["fx_usdcnh"]["is_live"] and len(parts) > 8:
                    p, prev = _safe_float(parts[1]), _safe_float(parts[3])
                    if p is not None and prev and prev > 0:
                        out["fx_usdcnh"].update({
                            "price": round(p, 4),
                            "chg_pct": round((p / prev - 1.0) * 100.0, 2),
                            "is_live": True,
                            "source": "sina",
                        })
                elif lhs.endswith("sh518880") and not out["gold_cn"]["is_live"] and len(parts) > 3:
                    p, prev = _safe_float(parts[3]), _safe_float(parts[2])
                    if p is not None and prev and prev > 0:
                        out["gold_cn"].update({
                            "price": round(p, 3),
                            "chg_pct": round((p / prev - 1.0) * 100.0, 2),
                            "is_live": True,
                            "source": "sina",
                        })
        except Exception:
            pass

    return out


def classify_fund_notice(title: str) -> Optional[Tuple[str, str]]:
    """严格过滤 L1 持仓官方公告：仅放行限购/分红/换经理/清盘 4 类高价值事件。"""
    t = str(title or "").strip()
    if not t:
        return None
    if any(ex in t for ex in NOTICE_EXCLUDE_KEYWORDS):
        # 若标题同时含明确暂停大额/限购/分红/清盘，则高价值优先于常规词
        if not any(kw in t for _, _, kws in NOTICE_TYPE_RULES for kw in kws):
            return None
    for ntype, label, kws in NOTICE_TYPE_RULES:
        if any(kw in t for kw in kws):
            return ntype, label
    return None


def fetch_l1_holding_notices(
    holdings_meta: List[Tuple[str, str, float]],
    now_dt: Optional[datetime] = None,
    max_funds: int = 10,
    timeout: float = 2.5,
) -> List[Dict[str, Any]]:
    """
    L1 持仓基金官方公告（东财 F10 api.fund.eastmoney.com/f10/JJGG，实测 ~250ms）：
    并发扫描核心持仓近 36 小时高价值官方公告。
    """
    if not holdings_meta:
        return []
    now_c = _now_cst(now_dt)
    cutoff_date = (now_c.date() - timedelta(days=2)).strftime("%Y-%m-%d")
    core = sorted(holdings_meta, key=lambda x: x[2], reverse=True)
    eligible = [x for x in core if x[2] >= 200.0][:max_funds] or core[:min(5, len(core))]

    def _one(item: Tuple[str, str, float]) -> List[Dict[str, Any]]:
        code, name, _mv = item
        url = f"https://api.fund.eastmoney.com/f10/JJGG?fundcode={code}&pageIndex=1&pageSize=6&type=0"
        try:
            raw = _http_get_bytes(url, headers={"Referer": f"https://fundf10.eastmoney.com/jjgg_{code}.html"}, timeout=timeout)
            d = json.loads(raw.decode("utf-8", errors="ignore"))
            rows = d.get("Data") or []
            matched: List[Dict[str, Any]] = []
            for r in rows:
                pub = str(r.get("PUBLISHDATE") or "")[:10]
                if not pub or pub < cutoff_date:
                    continue
                title = str(r.get("TITLE") or "").strip()
                cls = classify_fund_notice(title)
                if not cls:
                    continue
                ntype, nlabel = cls
                matched.append({
                    "fund_code": code,
                    "fund_name": name,
                    "notice_type": ntype,
                    "notice_label": nlabel,
                    "title": title[:110],
                    "date": pub,
                })
            return matched[:2]
        except Exception:
            return []

    out: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(6, len(eligible))) as pool:
        for res in pool.map(_one, eligible):
            out.extend(res)
    out.sort(key=lambda x: x.get("date", ""), reverse=True)
    return out[:6]


def _fetch_em_kuaixun_col(col_id: str, page: int = 1, timeout: float = 2.5) -> List[Dict[str, Any]]:
    url = f"https://newsapi.eastmoney.com/kuaixun/v1/getlist_{col_id}_ajaxResult_50_{page}_.html"
    try:
        raw = _http_get_bytes(url, headers={"Referer": "https://kuaixun.eastmoney.com/"}, timeout=timeout)
        txt = raw.decode("utf-8", errors="ignore")
        s, e = txt.find("{"), txt.rfind("}")
        if s == -1 or e <= s:
            return []
        d = json.loads(txt[s : e + 1])
        is_focus = col_id in ("101", "105", "106")
        out: List[Dict[str, Any]] = []
        for it in d.get("LivesList") or []:
            title = re.sub(r"\s+", " ", str(it.get("title") or "")).strip()
            digest = re.sub(r"\s+", " ", str(it.get("digest") or title)).strip()
            tm = str(it.get("showtime") or "")
            if not title:
                continue
            tags, sectors = _tag_news_item(title, digest)
            out.append({
                "title": title[:140],
                "digest": digest[:200],
                "time": tm[-8:] if len(tm) >= 8 else tm,
                "datetime": tm,
                "source": f"em_focus_{col_id}" if is_focus else f"em_live_{col_id}",
                "source_tier": "L2_red_headline" if is_focus else "L4_live_flash",
                "is_important": is_focus,
                "tags": tags,
                "matched_sectors": sectors,
                "url": str(it.get("url_w") or ""),
            })
        return out
    except Exception:
        return []


def _fetch_wscn_red_lives(timeout: float = 2.5) -> List[Dict[str, Any]]:
    url = "https://api-one-wscn.awtmt.com/apiv1/content/lives?channel=global-channel&client=pc&limit=40"
    try:
        raw = _http_get_bytes(url, headers={"Referer": "https://wallstreetcn.com/"}, timeout=timeout)
        d = json.loads(raw.decode("utf-8", errors="ignore"))
        out: List[Dict[str, Any]] = []
        for it in (d.get("data") or {}).get("items") or []:
            sc = int(it.get("score") or 0)
            if sc < 2:
                continue
            title = re.sub(r"\s+", " ", str(it.get("title") or it.get("content_text") or "")).strip()
            if not title:
                continue
            ts = int(it.get("display_time") or 0)
            dt = datetime.fromtimestamp(ts, tz=CST) if ts > 0 else _now_cst()
            tags, sectors = _tag_news_item(title, title)
            out.append({
                "title": title[:140],
                "digest": title[:200],
                "time": dt.strftime("%H:%M:%S"),
                "datetime": dt.strftime("%Y-%m-%d %H:%M:%S"),
                "source": "wscn_red",
                "source_tier": "L2_red_headline",
                "is_important": True,
                "tags": tags,
                "matched_sectors": sectors,
                "url": str(it.get("uri") or ""),
            })
        return out
    except Exception:
        return []


def _fetch_wscn_macro_surprises(now_dt: Optional[datetime] = None, timeout: float = 2.5) -> List[Dict[str, Any]]:
    now_c = _now_cst(now_dt)
    now_ts = int(now_c.timestamp())
    url = f"https://api-one-wscn.awtmt.com/apiv1/finance/macrodatas?start={now_ts - 30 * 3600}&end={now_ts + 3600}"
    major = {"美国", "中国", "欧元区", "日本", "英国", "德国", "香港", "中国香港"}
    try:
        raw = _http_get_bytes(url, headers={"Referer": "https://wallstreetcn.com/"}, timeout=timeout)
        d = json.loads(raw.decode("utf-8", errors="ignore"))
        out: List[Dict[str, Any]] = []
        seen = set()
        for it in (d.get("data") or {}).get("items") or []:
            imp = int(it.get("importance") or 0)
            country = str(it.get("country") or "").strip()
            actual_s = str(it.get("actual") or "").strip()
            forecast_s = str(it.get("forecast") or "").strip()
            title = str(it.get("title") or "").strip()
            if imp < 2 or not actual_s or actual_s in ("--", "-") or not title:
                continue
            if country and country not in major and imp < 3:
                continue
            dk = f"{country}:{title}"
            if dk in seen:
                continue
            seen.add(dk)
            a_num = _safe_float(actual_s)
            f_num = _safe_float(forecast_s)
            surprise_dir = "in_line"
            if a_num is not None and f_num is not None:
                diff = a_num - f_num
                tol = max(0.05, abs(f_num) * 0.03)
                if diff > tol:
                    surprise_dir = "above"
                elif diff < -tol:
                    surprise_dir = "below"
            elif not forecast_s or forecast_s in ("--", "-"):
                surprise_dir = "published"
            unit = str(it.get("unit") or "").strip()
            pub_ts = int(it.get("public_date") or 0)
            rel_dt = datetime.fromtimestamp(pub_ts, tz=CST) if pub_ts > 0 else now_c
            out.append({
                "region": country or "全球",
                "region_group": "domestic" if country in ("中国", "中国大陆") else "overseas",
                "indicator": title[:60],
                "importance": imp,
                "actual": f"{actual_s}{unit}" if (unit and unit not in actual_s) else actual_s,
                "forecast": (f"{forecast_s}{unit}" if (unit and forecast_s and unit not in forecast_s) else forecast_s) or "--",
                "surprise_dir": surprise_dir,
                "released_at": rel_dt.strftime("%Y-%m-%d %H:%M:%S"),
            })
        out.sort(
            key=lambda x: (
                int(x.get("importance", 0)),
                1 if x.get("surprise_dir") in ("above", "below") else 0,
                str(x.get("released_at", "")),
            ),
            reverse=True,
        )
        return out[:8]
    except Exception:
        return []


def fetch_track_b_global_intel(
    now_dt: Optional[datetime] = None,
    enabled: bool = True,
    timeout_per_mirror: float = 2.5,
    mirror_urls: Optional[Sequence[Tuple[str, str]]] = None,
    fetcher: Optional[Callable[[str, float], bytes]] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    轨道 B（GitHub Actions `news-latest` 全球权威情报包）：
    客户端零海外直连、零代理探测——按序走国内镜像链 `gh-proxy -> ghfast -> gh-proxy.org -> github`，
    强制 6 小时鲜度门禁（`freshness_ttl_sec`），超时或过期自动无缝回退轨道 A。
    """
    if not enabled:
        return None, "global_intel_disabled_by_user"

    now_c = _now_cst(now_dt)
    now_ts = now_c.timestamp()
    if fetcher is None and _GLOBAL_INTEL_CACHE["data"] is not None:
        if (time.time() - float(_GLOBAL_INTEL_CACHE["ts"])) < _GLOBAL_INTEL_TTL_SEC:
            cached = _GLOBAL_INTEL_CACHE["data"]
            if _is_track_b_fresh(cached, now_c):
                return cached, None

    urls = list(mirror_urls or DEFAULT_NEWS_RELEASE_MIRRORS)
    http_fn = fetcher or (lambda u, t: _http_get_bytes(u, timeout=t))
    last_err = "all_mirrors_failed"
    for name, url in urls:
        try:
            raw = http_fn(url, timeout_per_mirror)
            data = json.loads(raw.decode("utf-8", errors="ignore"))
            if not isinstance(data, dict) or "global_headlines" not in data:
                last_err = f"{name}:invalid_schema"
                continue
            if not _is_track_b_fresh(data, now_c):
                return None, "track_b_stale_over_6h"
            data["_mirror"] = name
            if fetcher is None:
                _GLOBAL_INTEL_CACHE["ts"] = time.time()
                _GLOBAL_INTEL_CACHE["data"] = data
            return data, None
        except Exception as exc:
            last_err = f"{name}:{type(exc).__name__}"
            continue
    return None, f"track_b_unavailable:{last_err}"


def _is_track_b_fresh(payload: Dict[str, Any], now_cst: datetime) -> bool:
    gen_s = str(payload.get("generated_at_utc") or "").strip()
    if not gen_s:
        return False
    try:
        dt_utc = datetime.strptime(gen_s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except Exception:
        return False
    ttl = int(payload.get("freshness_ttl_sec") or 21600)
    ttl = max(3600, min(43200, ttl))
    age = (now_cst.astimezone(timezone.utc) - dt_utc).total_seconds()
    return -600 <= age <= ttl


# =====================================================================
# 3. Portfolio Exposure Mapping & Filtering / Cross-Verification Ranking
# =====================================================================

def _infer_fund_bucket(fund_name: str, bucket_10: str = "", asset_class: str = "") -> str:
    b10 = str(bucket_10 or "").lower()
    ac = str(asset_class or "").lower()
    fn = str(fund_name or "")
    if "gold" in b10 or "gold" in ac or any(k in fn for k in ("黄金", "贵金属", "白银")):
        return "gold_commodity"
    if "us_" in b10 or any(k in fn for k in ("纳斯达克", "纳指", "标普500", "美股", "道琼斯")):
        return "us_global"
    if "hk_" in b10 or any(k in fn for k in ("恒生", "港股", "香港", "中概")):
        return "hk_offshore"
    if "bond" in b10 or ac == "bond" or (
        any(k in fn for k in ("债", "纯债", "短债", "利率债", "信用债", "裕祥", "裕丰", "同业存单"))
        and not any(k in fn for k in ("可转债",))
    ):
        return "bond"
    if "dividend" in b10 or any(k in fn for k in ("红利", "高股息", "央企", "银行")):
        return "dividend_low_vol"
    if "tech" in b10 or any(k in fn for k in ("科创", "芯片", "半导体", "科技", "人工智能", "AI", "算力", "创业板", "机器人")):
        return "tech_growth"
    if any(k in fn for k in ("消费", "白酒", "医药", "医疗", "创新药")):
        return "consumer_med"
    return "csi_300"


def compute_portfolio_exposure(holdings: Dict[str, Any]) -> Tuple[str, float, float, Dict[str, float], Dict[str, List[str]], List[Tuple[str, str, float]]]:
    """
    返回：(scope, total_mv, equity_weight, bucket_weights, bucket_holding_labels, holdings_meta)
    """
    rows: List[Tuple[str, str, float, str]] = []
    total_mv = 0.0
    for code, h in (holdings or {}).items():
        if isinstance(h, dict):
            mv = float(_safe_float(h.get("market_value"), 0.0) or 0.0)
            name = str(h.get("fund_name") or h.get("name") or code)
            b10 = str(h.get("bucket_10") or "")
            ac = str(h.get("asset_class") or "")
        else:
            mv = float(_safe_float(getattr(h, "market_value", 0.0), 0.0) or 0.0)
            name = str(getattr(h, "fund_name", code))
            b10 = str(getattr(h, "bucket_10", "") or "")
            ac = str(getattr(h, "asset_class", "") or "")
        if mv <= 0.01:
            continue
        code6 = str(code).strip().zfill(6)
        bucket = _infer_fund_bucket(name, b10, ac)
        rows.append((code6, name, mv, bucket))
        total_mv += mv

    if total_mv < 1.0 or not rows:
        return "market_overview", 0.0, 0.55, {}, {}, []

    # 优先市值 >= 200 元的核心持仓，若全为小额则用全部
    core = [r for r in rows if r[2] >= 200.0] or rows
    core_mv = sum(r[2] for r in core) or total_mv
    bucket_mv: Dict[str, float] = {}
    bucket_labels: Dict[str, List[str]] = {}
    for code6, name, mv, bucket in core:
        bucket_mv[bucket] = bucket_mv.get(bucket, 0.0) + mv
        bucket_labels.setdefault(bucket, []).append(f"{code6} {name}")
        # 二级债/固收+ 附带 20% 权益宽基暴露
        if bucket == "bond" and any(k in name for k in ("裕祥", "裕丰", "二级债", "固收+", "偏债", "双债")):
            bucket_mv["csi_300"] = bucket_mv.get("csi_300", 0.0) + mv * 0.20

    norm_den = sum(bucket_mv.values()) or core_mv
    bucket_weights = {k: round(v / norm_den, 4) for k, v in bucket_mv.items()}
    bond_w = bucket_weights.get("bond", 0.0)
    equity_weight = max(0.0, min(1.0, 1.0 - bond_w))
    holdings_meta = [(r[0], r[1], r[2]) for r in rows]
    return "portfolio_focused", round(total_mv, 2), round(equity_weight, 4), bucket_weights, bucket_labels, holdings_meta


def filter_and_rank_news(
    track_a_items: List[Dict[str, Any]],
    track_b_items: List[Dict[str, Any]],
    scope: str,
    bucket_weights: Dict[str, float],
    bucket_labels: Dict[str, List[str]],
    window_start: Optional[datetime] = None,
    macro_surprises: Optional[List[Dict[str, Any]]] = None,
    max_items: int = 6,
    min_score: int = 25,
    allow_l4_fallback: bool = False,
    english_source_mode: str = "summary_fold",
) -> List[Dict[str, Any]]:
    """
    四层过滤与双源交叉印证排序 + 境内/境外两级细分 + 中英文语种策略（summary_fold / inline / zh_only）。
    """
    # 收集轨道 A 与轨道 B 各自命中的主题集合，用于双源交叉印证
    a_topics = set()
    b_topics = set()
    for it in track_a_items:
        for s in it.get("matched_sectors") or []:
            a_topics.add(s)
        if "宏观流动性" in (it.get("tags") or []):
            a_topics.add("__macro__")
    for it in track_b_items:
        for s in it.get("matched_sectors") or []:
            b_topics.add(s)
        if "宏观流动性" in (it.get("tags") or []):
            b_topics.add("__macro__")
    corroborated_topics = a_topics & b_topics
    has_macro_surprise = any(
        str(m.get("surprise_dir") or "") in ("above", "below")
        for m in (macro_surprises or [])
    )

    # 反向索引：14 赛道键 -> 持仓桶权重 & 关联基金列表
    sector_weight: Dict[str, float] = {}
    sector_holdings: Dict[str, List[str]] = {}
    for bkey, w in bucket_weights.items():
        for sec in BUCKET_TO_SECTORS.get(bkey, ()):
            sector_weight[sec] = sector_weight.get(sec, 0.0) + w
            sector_holdings.setdefault(sec, []).extend(bucket_labels.get(bkey, [])[:2])

    combined = list(track_a_items) + list(track_b_items)
    scored: List[Dict[str, Any]] = []

    for it in combined:
        title = str(it.get("title") or "").strip()
        if not title:
            continue
        tier = str(it.get("source_tier") or "L4_live_flash")
        is_imp = bool(it.get("is_important") or tier in ("L2_red_headline", "track_b_official"))
        if tier == "L4_live_flash" and not allow_l4_fallback:
            continue

        # 过滤规则：L2/轨道B 官方标红消息免受地缘黑名单一刀切；普通未标红快讯严格走黑名单与个股微噪声过滤
        if not is_imp:
            if any(bk in title for bk in NEWS_BLACKLIST):
                continue
            if any(mn in title for mn in MICRO_NOISE_PATTERNS):
                continue
        else:
            # 即使是 L2 焦点也过滤纯个股减持/问询函/早报垃圾
            if any(mn in title for mn in ("减持", "大宗交易", "问询函", "监管函", "龙虎榜", "早报", "午评", "晚评")):
                continue

        # 时间窗口过滤（若能解析出 datetime）
        dt_str = str(it.get("datetime") or "").strip()
        if window_start is not None and len(dt_str) >= 16:
            try:
                it_dt = datetime.strptime(dt_str[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST)
                if it_dt < window_start:
                    continue
            except Exception:
                pass

        tags = list(it.get("tags") or [])
        secs = list(it.get("matched_sectors") or [])
        if not tags and not secs:
            tags, secs = _tag_news_item(title, str(it.get("digest") or ""))

        is_macro = "宏观流动性" in tags
        is_auth = any(ak in title for ak in AUTHORITY_KEYWORDS)
        item_topics = set(secs) | ({"__macro__"} if is_macro else set())
        cross_verified = bool(item_topics & corroborated_topics) or (is_macro and has_macro_surprise)

        related_holdings: List[str] = []
        matched_weight = 0.0
        for s in secs:
            if s in sector_weight:
                matched_weight += sector_weight[s]
                for h_lbl in sector_holdings.get(s, []):
                    if h_lbl not in related_holdings:
                        related_holdings.append(h_lbl)
        matched_weight = min(1.0, matched_weight)

        if scope == "portfolio_focused":
            score = int(
                min(
                    100,
                    round(
                        matched_weight * 80.0
                        + (25 if is_macro else 0)
                        + (15 if (is_imp or is_auth) else 0)
                        + (20 if cross_verified else 0)
                    ),
                )
            )
            # 仅有持仓暴露或强宏观/官方政策才保留
            if matched_weight <= 0.0 and not (is_macro and (is_imp or is_auth)):
                score = min(score, 15)
        else:
            has_core = any(s in ("csi_300", "dividend_low_vol", "us_sp500_nasdaq", "star_50", "hstech", "domestic_gold", "pure_bond") for s in secs)
            score = int(
                min(
                    100,
                    (40 if is_macro else 0)
                    + (25 if (is_imp or is_auth) else 0)
                    + (20 if cross_verified else 0)
                    + (15 if has_core else 0),
                )
            )

        if score < min_score:
            continue

        reg_group, sub_cat, sub_lbl, lang = classify_news_region_and_lang(
            title=title,
            source=str(it.get("source") or "eastmoney"),
            tags=tags,
            matched_sectors=secs,
            explicit_region=it.get("region_group"),
            explicit_sub=it.get("sub_category"),
            explicit_lang=it.get("lang"),
        )
        if english_source_mode == "zh_only" and lang == "en":
            continue

        scored.append({
            "title": title,
            "time": str(it.get("time") or (dt_str[-8:] if len(dt_str) >= 8 else "")),
            "datetime": dt_str,
            "source": str(it.get("source") or "eastmoney"),
            "source_tier": tier,
            "region_group": reg_group,
            "sub_category": sub_cat,
            "sub_category_label": sub_lbl,
            "lang": lang,
            "cross_verified": cross_verified,
            "tags": tags,
            "matched_sectors": secs,
            "related_holdings": related_holdings[:3],
            "relevance_score": score,
            "url": str(it.get("url") or ""),
        })

    scored.sort(
        key=lambda x: (
            int(x["relevance_score"]),
            1 if x["cross_verified"] else 0,
            str(x.get("datetime") or ""),
        ),
        reverse=True,
    )

    # 前 12 字去重 + 境内/境外配额均衡 + 中英文分层保留
    deduped_zh_dom: List[Dict[str, Any]] = []
    deduped_zh_ovs: List[Dict[str, Any]] = []
    deduped_en_ovs: List[Dict[str, Any]] = []
    deduped_inline: List[Dict[str, Any]] = []
    seen = set()
    for it in scored:
        norm = re.sub(r"[\s\[\]【】·:：,，。!！?？\"'“”]", "", it["title"])[:12].lower()
        if not norm or norm in seen:
            continue
        seen.add(norm)
        if english_source_mode == "inline":
            deduped_inline.append(it)
            if len(deduped_inline) >= max_items:
                break
        else:
            if it["lang"] == "en":
                if len(deduped_en_ovs) < 3:
                    deduped_en_ovs.append(it)
            elif it["region_group"] == "domestic":
                if len(deduped_zh_dom) < max(2, max_items // 2 + 1):
                    deduped_zh_dom.append(it)
            else:
                if len(deduped_zh_ovs) < max(2, max_items // 2 + 1):
                    deduped_zh_ovs.append(it)

    if english_source_mode == "inline":
        return deduped_inline
    primary_zh = sorted(
        deduped_zh_dom + deduped_zh_ovs,
        key=lambda x: (int(x["relevance_score"]), 1 if x["cross_verified"] else 0, str(x.get("datetime") or "")),
        reverse=True,
    )[:max_items]
    if english_source_mode == "summary_fold":
        return primary_zh + deduped_en_ovs
    return primary_zh


def build_grouped_news(
    matched_news: List[Dict[str, Any]],
    holding_notices: List[Dict[str, Any]],
    macro_surprises: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """按境内/境外一级分类 + 7 细分二级结构组织，供前端分栏展示与双端同构。"""
    dom_policy: List[Dict[str, Any]] = []
    dom_sector: List[Dict[str, Any]] = []
    ovs_cb: List[Dict[str, Any]] = []
    ovs_zh: List[Dict[str, Any]] = []
    ovs_en: List[Dict[str, Any]] = []

    for it in matched_news or []:
        reg = str(it.get("region_group") or "domestic")
        sub = str(it.get("sub_category") or "")
        lang = str(it.get("lang") or "zh")
        if reg == "domestic":
            if sub == "domestic_policy_macro":
                dom_policy.append(it)
            else:
                dom_sector.append(it)
        else:
            if sub == "overseas_central_bank":
                ovs_cb.append(it)
            elif lang == "en" or sub == "overseas_market_en":
                ovs_en.append(it)
            else:
                ovs_zh.append(it)

    dom_macro_data = [m for m in (macro_surprises or []) if m.get("region_group") == "domestic"]
    ovs_macro_data = [m for m in (macro_surprises or []) if m.get("region_group") != "domestic"]
    return {
        "domestic": {
            "label": "境内资讯",
            "fund_notices": list(holding_notices or []),
            "policy_macro": dom_policy,
            "market_sector": dom_sector,
            "macro_data": dom_macro_data,
            "count": len(holding_notices or []) + len(dom_policy) + len(dom_sector),
        },
        "overseas": {
            "label": "境外资讯",
            "central_bank": ovs_cb,
            "market_zh": ovs_zh,
            "market_en": ovs_en,
            "macro_data": ovs_macro_data,
            "count": len(ovs_cb) + len(ovs_zh) + len(ovs_en),
        },
    }


def resolve_current_proactive_slot(
    now_dt: Optional[datetime] = None,
    preferences: Optional[Dict[str, Any]] = None,
) -> str:
    """按当前北京时间解析“此刻最应主动呈现的时段”（早/午/晚全天覆盖，打开应用零空白）。"""
    now_c = _now_cst(now_dt)
    hhmm = now_c.strftime("%H:%M")
    prefs = preferences or DEFAULT_PREFERENCES
    slots_cfg = prefs.get("slots") or {}
    t_mid = str((slots_cfg.get("midday") or {}).get("time") or "11:35")
    t_close = str((slots_cfg.get("pre_close") or {}).get("time") or "14:30")
    if hhmm < t_mid:
        return "pre_market"
    if hhmm < t_close:
        return "midday"
    return "pre_close"


# =====================================================================
# 4. Privacy Masking Helper (Default ON: Strip ¥ Amounts)
# =====================================================================

def _mask_currency_amounts(text: str) -> str:
    """确保脱敏通知正文不包含具体 ¥ 金额与元数。"""
    s = re.sub(r"[¥￥]\s*[\d,]+(?:\.\d+)?\s*(?:万?元)?", "若干金额", str(text or ""))
    s = re.sub(r"[\d,]+(?:\.\d+)?\s*(?:万元|元)", "相关仓位", s)
    return s


def _build_notification_preview(
    slot: str,
    trade_date: str,
    body_masked: str,
    body_full: str,
) -> Dict[str, str]:
    mmdd = trade_date[5:10] if len(trade_date) >= 10 else trade_date
    titles = {
        "pre_market": f"AGY2 盘前简报 · {mmdd}",
        "midday": f"AGY2 午休复盘 · {mmdd}",
        "pre_close": f"AGY2 尾盘定调 · {mmdd}",
    }
    return {
        "title": titles.get(slot, f"AGY2 智投简报 · {mmdd}"),
        "body_masked": _mask_currency_amounts(body_masked)[:140],
        "body_full": str(body_full or body_masked)[:160],
    }


# =====================================================================
# 5. Three-Slot Deterministic Briefing Builders
# =====================================================================

def _build_pre_market_anchor(
    scope: str,
    equity_weight: float,
    bucket_weights: Dict[str, float],
    overnight: Dict[str, Dict[str, Any]],
    ten_dim_bias: str,
    now_c: datetime,
) -> Dict[str, Any]:
    ndx = overnight.get("us_nasdaq", {})
    spx = overnight.get("us_sp500", {})
    hst = overnight.get("hk_hstech", {})
    gld = overnight.get("gold_global", {}) if overnight.get("gold_global", {}).get("is_live") else overnight.get("gold_cn", {})
    fx = overnight.get("fx_usdcnh", {})

    fx_adj = 0.0
    if fx.get("is_live") and fx.get("chg_pct") is not None:
        # 离岸人民币贬值 (USDCNH 上涨) 对 A 股权益小幅承压
        fx_adj = max(-0.35, min(0.35, -0.4 * float(fx["chg_pct"])))

    weighted_proxy = 0.0
    if scope == "portfolio_focused" and bucket_weights:
        for bkey, w in bucket_weights.items():
            if bkey == "us_global" and ndx.get("is_live") and ndx.get("chg_pct") is not None:
                weighted_proxy += w * float(ndx["chg_pct"])
            elif bkey == "tech_growth" and ndx.get("is_live") and ndx.get("chg_pct") is not None:
                weighted_proxy += w * (0.35 * float(ndx["chg_pct"]) + fx_adj)
            elif bkey == "hk_offshore" and hst.get("is_live") and hst.get("chg_pct") is not None:
                weighted_proxy += w * (0.5 * float(hst["chg_pct"]) + fx_adj)
            elif bkey == "gold_commodity" and gld.get("is_live") and gld.get("chg_pct") is not None:
                weighted_proxy += w * float(gld["chg_pct"])
            elif bkey in ("csi_300", "dividend_low_vol", "consumer_med"):
                weighted_proxy += w * fx_adj
    else:
        us_val = float(spx["chg_pct"]) if (spx.get("is_live") and spx.get("chg_pct") is not None) else (
            float(ndx["chg_pct"]) if (ndx.get("is_live") and ndx.get("chg_pct") is not None) else 0.0
        )
        weighted_proxy = 0.35 * us_val + fx_adj

    weighted_proxy = round(max(-3.0, min(3.0, weighted_proxy)), 2)

    if weighted_proxy >= 0.45 or (ten_dim_bias == "bullish" and weighted_proxy >= -0.15):
        bias = "bullish"
        bias_label = "偏暖"
    elif weighted_proxy <= -0.45 or (ten_dim_bias == "bearish" and weighted_proxy <= 0.15):
        bias = "bearish"
        bias_label = "偏谨慎"
    else:
        bias = "neutral"
        bias_label = "中性震荡"

    half_w = round(max(0.35, min(0.90, 0.35 + 0.55 * equity_weight)), 2)
    band = [round(weighted_proxy - half_w, 2), round(weighted_proxy + half_w, 2)]
    return {
        "expected_bias": bias,
        "expected_bias_label": bias_label,
        "overnight_proxy_pct": weighted_proxy,
        "expected_band_pct": band,
        "ten_dim_bias": ten_dim_bias,
        "equity_weight": equity_weight,
        "anchor_created_at": now_c.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
    }


def _evaluate_expectation_check(
    actual_pct: float,
    anchor: Optional[Dict[str, Any]],
    ten_dim_bias: str,
    equity_weight: float,
) -> Dict[str, Any]:
    if anchor and isinstance(anchor.get("expected_band_pct"), list) and len(anchor["expected_band_pct"]) == 2:
        lo, hi = float(anchor["expected_band_pct"][0]), float(anchor["expected_band_pct"][1])
        exp_bias = str(anchor.get("expected_bias") or "neutral")
        baseline_source = "pre_market_anchor"
    else:
        half_w = round(max(0.35, min(0.90, 0.35 + 0.55 * equity_weight)), 2)
        base = 0.25 if ten_dim_bias == "bullish" else (-0.25 if ten_dim_bias == "bearish" else 0.0)
        lo, hi = round(base - half_w, 2), round(base + half_w, 2)
        exp_bias = ten_dim_bias
        baseline_source = "prev_close_ten_dim_fallback"

    mid = round((lo + hi) / 2.0, 2)
    delta = round(actual_pct - mid, 2)
    margin = 0.35
    if actual_pct > hi + margin:
        status, status_label = "outperformed", "强于预期"
    elif actual_pct < lo - margin:
        status, status_label = "underperformed", "弱于预期"
    else:
        status, status_label = "aligned", "符合预期"

    src_note = (
        "对照今早盘前量化预期锚"
        if baseline_source == "pre_market_anchor"
        else "未记录今早盘前锚，已按昨日十维基线对照"
    )
    explanation = (
        f"{src_note}（预期区间 {lo:+.2f}% ~ {hi:+.2f}%），"
        f"上午实算 {actual_pct:+.2f}%，判定为【{status_label}】（相对预期中值 {delta:+.2f}pp）。"
    )
    return {
        "status": status,
        "status_label": status_label,
        "expected_bias": exp_bias,
        "expected_band_pct": [round(lo, 2), round(hi, 2)],
        "actual_pct": round(actual_pct, 2),
        "delta_vs_mid_pct": delta,
        "baseline_source": baseline_source,
        "explanation": explanation,
    }


def _extract_ten_dim_bias(market_verdict: Optional[Dict[str, Any]]) -> Tuple[str, str, Optional[float]]:
    mv = market_verdict or {}
    short_lbl = str(mv.get("short_label") or mv.get("regime_label") or "均衡观察").strip()
    eq_tgt = _safe_float(mv.get("target_equity_pct") or mv.get("equity_target_pct"))
    score = _safe_float(mv.get("composite_score") or mv.get("score"))
    if any(k in short_lbl for k in ("进攻", "偏多", "积极", "机会")) or (score is not None and score >= 62.0):
        return "bullish", short_lbl, eq_tgt
    if any(k in short_lbl for k in ("防御", "偏空", "谨慎", "回避")) or (score is not None and score <= 38.0):
        return "bearish", short_lbl, eq_tgt
    return "neutral", short_lbl, eq_tgt


def generate_slot_briefing(
    slot: str,
    ledger_id: str,
    holdings: Dict[str, Any],
    market_verdict: Optional[Dict[str, Any]] = None,
    index_quotes: Optional[Dict[str, Any]] = None,
    turnover_info: Optional[Dict[str, Any]] = None,
    holding_quotes: Optional[Dict[str, Any]] = None,
    cutoff_brief: Optional[Dict[str, Any]] = None,
    now_dt: Optional[datetime] = None,
    data_dir: Optional[Path] = None,
    preferences: Optional[Dict[str, Any]] = None,
    fetcher_overrides: Optional[Dict[str, Any]] = None,
    persist: bool = True,
) -> Dict[str, Any]:
    """
    统一三时段纯本地事实卡片生成入口（无 LLM、零编造因果、支持全注入离线单测）。
    """
    if slot not in VALID_SLOTS:
        raise ValueError(f"Unsupported briefing slot: {slot}")

    now_c = _now_cst(now_dt)
    trade_date = now_c.strftime("%Y-%m-%d")
    prefs = preferences or load_briefing_preferences(data_dir)
    ov = fetcher_overrides or {}

    cal = CalendarParser()
    is_trade_day = bool(ov["is_trade_day"]) if "is_trade_day" in ov else bool(cal.is_trade_day(trade_date))

    scope, total_mv, equity_weight, bucket_weights, bucket_labels, holdings_meta = compute_portfolio_exposure(holdings)
    if scope == "market_overview" and not prefs.get("empty_ledger_market_fallback", True):
        # 即使关闭空仓切换，也仅保持 market_overview 标签并在摘要注明
        pass

    ten_dim_bias, verdict_label, target_eq_pct = _extract_ten_dim_bias(market_verdict)
    briefing_id = f"{trade_date}:{slot}:{ledger_id}"
    stale_reasons: List[str] = []

    # 并发拉取各层级外部源（支持单测完全注入）
    overnight: Dict[str, Dict[str, Any]] = {}
    l1_notices: List[Dict[str, Any]] = []
    track_a_news: List[Dict[str, Any]] = []
    macro_surprises: List[Dict[str, Any]] = []
    track_b_payload: Optional[Dict[str, Any]] = None
    track_b_err: Optional[str] = None

    if slot in ("pre_market", "midday"):
        if ov:
            overnight = ov.get("overnight", {})
            l1_notices = ov.get("l1_notices", [])
            track_a_news = ov.get("track_a_news", [])
            macro_surprises = ov.get("macro_surprises", [])
            track_b_payload = ov.get("track_b_payload")
            track_b_err = ov.get("track_b_err")
            if track_b_payload is not None and not _is_track_b_fresh(track_b_payload, now_c):
                track_b_payload = None
                track_b_err = "track_b_stale_over_6h"
        else:
            with ThreadPoolExecutor(max_workers=6) as pool:
                f_ov = pool.submit(fetch_overnight_live_snapshot, 3.0)
                f_l1 = pool.submit(fetch_l1_holding_notices, holdings_meta, now_c, 10, 2.5) if (slot == "pre_market" and holdings_meta) else None
                f_em1 = pool.submit(_fetch_em_kuaixun_col, "101", 1, 2.5)
                f_em2 = pool.submit(_fetch_em_kuaixun_col, "101", 2, 2.5) if slot == "pre_market" else None
                f_em5 = pool.submit(_fetch_em_kuaixun_col, "105", 1, 2.5) if slot == "pre_market" else None
                f_wscn = pool.submit(_fetch_wscn_red_lives, 2.5)
                f_mac = pool.submit(_fetch_wscn_macro_surprises, now_c, 2.5)
                f_tb = pool.submit(
                    fetch_track_b_global_intel,
                    now_c,
                    bool(prefs.get("enable_global_intel_pack", True)),
                    2.5,
                )
                overnight = f_ov.result()
                if f_l1 is not None:
                    l1_notices = f_l1.result()
                track_a_news.extend(f_wscn.result())
                track_a_news.extend(f_em1.result())
                if f_em2 is not None:
                    track_a_news.extend(f_em2.result())
                if f_em5 is not None:
                    track_a_news.extend(f_em5.result())
                macro_surprises = f_mac.result()
                track_b_payload, track_b_err = f_tb.result()

        if track_b_err and track_b_err != "global_intel_disabled_by_user":
            stale_reasons.append(track_b_err)

    track_b_news: List[Dict[str, Any]] = []
    if isinstance(track_b_payload, dict):
        track_b_news = list(track_b_payload.get("global_headlines") or [])
        if not macro_surprises:
            macro_surprises = list(track_b_payload.get("macro_surprises") or [])[:6]

    quant_signals: List[Dict[str, Any]] = []
    matched_news: List[Dict[str, Any]] = []
    expectation_check: Optional[Dict[str, Any]] = None
    priority_actions: List[Dict[str, Any]] = []
    pre_market_anchor: Optional[Dict[str, Any]] = None
    data_quality = "live_verified"
    has_actionable = False
    action_verdict = "INFO_ONLY"
    headline = ""
    rule_summary = ""
    body_masked = ""
    body_full = ""

    # -----------------------------------------------------------------
    # SLOT 1: PRE-MARKET (08:45)
    # -----------------------------------------------------------------
    if slot == "pre_market":
        live_ov_count = sum(1 for v in overnight.values() if v.get("is_live"))
        if live_ov_count == 0 and not track_a_news and not track_b_news:
            data_quality = "degraded_offline"
            stale_reasons.append("overnight_and_news_offline")
        elif live_ov_count < 3:
            data_quality = "partial_live"

        # 量化硬信号层
        signal_keys = [
            ("us_nasdaq", "us_global", "tech_growth"),
            ("us_sp500", "us_global", None),
            ("hk_hstech", "hk_offshore", None),
            ("gold_global", "gold_commodity", None),
            ("fx_usdcnh", None, None),
        ]
        for sk, b1, b2 in signal_keys:
            info = overnight.get(sk) or {}
            if not info.get("is_live") or info.get("chg_pct") is None:
                continue
            chg = float(info["chg_pct"])
            rel_w = bucket_weights.get(b1, 0.0) + (bucket_weights.get(b2, 0.0) if b2 else 0.0) if b1 else 0.0
            impact = f"关联持仓占比 {rel_w * 100:.1f}%" if (scope == "portfolio_focused" and rel_w >= 0.05) else "全球跨市场晴雨表"
            tone = "positive" if chg > 0.25 else ("negative" if chg < -0.25 else "neutral")
            quant_signals.append({
                "key": sk,
                "label": f"隔夜{info.get('label', sk)}",
                "value_text": f"{chg:+.2f}%",
                "tone": tone,
                "is_live": True,
                "impact_note": impact,
            })

        quant_signals.append({
            "key": "ten_dim_verdict",
            "label": "十维宏观定调",
            "value_text": verdict_label + (f" ({target_eq_pct:.0f}%)" if target_eq_pct is not None else ""),
            "tone": "positive" if ten_dim_bias == "bullish" else ("negative" if ten_dim_bias == "bearish" else "neutral"),
            "is_live": True,
            "impact_note": "纯本地十维模型最新状态",
        })

        win_start = (now_c - timedelta(hours=20)).replace(hour=15, minute=0, second=0, microsecond=0)
        if now_c.hour < 15:
            win_start = (now_c - timedelta(days=1)).replace(hour=15, minute=0, second=0, microsecond=0)

        eng_mode = str(prefs.get("english_source_mode") or "summary_fold")
        matched_news = filter_and_rank_news(
            track_a_items=track_a_news,
            track_b_items=track_b_news,
            scope=scope,
            bucket_weights=bucket_weights,
            bucket_labels=bucket_labels,
            window_start=win_start,
            macro_surprises=macro_surprises,
            max_items=6,
            min_score=25,
            allow_l4_fallback=False,
            english_source_mode=eng_mode,
        )

        pre_market_anchor = _build_pre_market_anchor(
            scope=scope,
            equity_weight=equity_weight,
            bucket_weights=bucket_weights,
            overnight=overnight,
            ten_dim_bias=ten_dim_bias,
            now_c=now_c,
        )

        if l1_notices:
            action_verdict = "RISK_WATCH"
            has_actionable = True

        # 汇总文案（非大模型确定性模板）
        ov_parts = []
        for sk in ("us_nasdaq", "gold_global", "fx_usdcnh"):
            info = overnight.get(sk) or {}
            if info.get("is_live") and info.get("chg_pct") is not None:
                ov_parts.append(f"{info['label']}{float(info['chg_pct']):+.2f}%")
        ov_str = "、".join(ov_parts) if ov_parts else "外盘实时信号暂缺"

        if data_quality == "degraded_offline":
            headline = "当前离线或上游超时，盘前数据未就绪"
            rule_summary = "当前网络不可用，未能拉取昨夜外盘与要闻数据，请联网后在应用内手动刷新，暂不构成判断依据。"
            body_masked = rule_summary
            body_full = rule_summary
        else:
            notice_tip = f"持仓基金新增 {len(l1_notices)} 条官方公告（含{l1_notices[0]['notice_label']}）；" if l1_notices else ""
            if matched_news:
                cv_cnt = sum(1 for x in matched_news if x.get("cross_verified"))
                cv_txt = f"（含 {cv_cnt} 条双源交叉印证）" if cv_cnt else ""
                scope_txt = "持仓相关" if scope == "portfolio_focused" else "全市场宏观"
                headline = f"{ov_str}，命中{scope_txt} {len(matched_news)} 条重点要闻"
                rule_summary = (
                    f"{notice_tip}隔夜量化映射偏{pre_market_anchor['expected_bias_label']}"
                    f"（基准区间 {pre_market_anchor['expected_band_pct'][0]:+.2f}% ~ {pre_market_anchor['expected_band_pct'][1]:+.2f}%），"
                    f"共命中 {len(matched_news)} 条{scope_txt}要闻{cv_txt}，建议按既定仓位观察上午量能。"
                )
            else:
                headline = f"{ov_str}，隔夜无显著突发消息"
                rule_summary = (
                    f"{notice_tip}隔夜无新增持仓突发消息，属常规市场延续；"
                    f"盘前量化预期{pre_market_anchor['expected_bias_label']}"
                    f"（区间 {pre_market_anchor['expected_band_pct'][0]:+.2f}% ~ {pre_market_anchor['expected_band_pct'][1]:+.2f}%），关注开盘后自身趋势与量能。"
                )
            body_masked = f"{ov_str}；{notice_tip}盘前预期{pre_market_anchor['expected_bias_label']}，命中 {len(matched_news)} 条重点要闻。"
            body_full = body_masked

    # -----------------------------------------------------------------
    # SLOT 2: MIDDAY (11:35)
    # -----------------------------------------------------------------
    elif slot == "midday":
        idx_map = index_quotes or {}
        hs300_chg = _safe_float((idx_map.get("sh000300") or {}).get("chg_pct"))
        star50_chg = _safe_float((idx_map.get("sh000688") or {}).get("chg_pct"))
        div_chg = _safe_float((idx_map.get("sh000922") or {}).get("chg_pct"))

        # 计算持仓半日穿透估值涨跌幅（遵循宪法第二条：直接使用官方实时估值 chg_pct，严禁篡改）
        actual_pct: Optional[float] = None
        live_fund_cnt = 0
        contributors: List[Tuple[str, str, float, float]] = []  # (code, name, chg_pct, contrib_pct)
        if scope == "portfolio_focused" and holding_quotes and total_mv > 0:
            w_chg_sum = 0.0
            w_mv_sum = 0.0
            for code6, name, mv in holdings_meta:
                q = holding_quotes.get(code6) or {}
                q_date = str(q.get("gztime") or q.get("nav_date") or q.get("date") or "")[:10]
                q_chg = _safe_float(q.get("chg_pct") if q.get("chg_pct") is not None else q.get("gszzl"))
                # 新鲜度校验：禁止拿非当日旧估值冒充今日盘中
                if q_chg is not None and (not q_date or q_date == trade_date):
                    w_chg_sum += mv * q_chg
                    w_mv_sum += mv
                    live_fund_cnt += 1
                    contributors.append((code6, name, q_chg, (mv / total_mv) * q_chg))
            if w_mv_sum > 0:
                actual_pct = round(w_chg_sum / w_mv_sum, 2)
        elif hs300_chg is not None:
            actual_pct = round(hs300_chg, 2)

        if actual_pct is None and hs300_chg is None:
            data_quality = "degraded_offline"
            stale_reasons.append("midday_quotes_unavailable")
        elif scope == "portfolio_focused" and live_fund_cnt == 0 and hs300_chg is not None:
            actual_pct = round(hs300_chg, 2)
            data_quality = "partial_live"
            stale_reasons.append("holding_intraday_quotes_fallback_to_hs300")

        if actual_pct is not None:
            quant_signals.append({
                "key": "portfolio_midday" if scope == "portfolio_focused" else "hs300_midday",
                "label": "组合上午实算估算" if scope == "portfolio_focused" else "沪深300上午涨跌",
                "value_text": f"{actual_pct:+.2f}%",
                "tone": "positive" if actual_pct > 0.2 else ("negative" if actual_pct < -0.2 else "neutral"),
                "is_live": data_quality != "degraded_offline",
                "impact_note": f"已校验 {live_fund_cnt} 只当日实时估值" if scope == "portfolio_focused" else "空仓大盘基准",
            })

        for idx_k, lbl in (("sh000300", "沪深300"), ("sh000688", "科创50"), ("sh000922", "中证红利")):
            c_v = _safe_float((idx_map.get(idx_k) or {}).get("chg_pct"))
            if c_v is not None:
                quant_signals.append({
                    "key": idx_k,
                    "label": lbl,
                    "value_text": f"{c_v:+.2f}%",
                    "tone": "positive" if c_v > 0.25 else ("negative" if c_v < -0.25 else "neutral"),
                    "is_live": True,
                    "impact_note": "上午实时指数",
                })

        if isinstance(turnover_info, dict) and turnover_info.get("turnover_str"):
            quant_signals.append({
                "key": "market_turnover",
                "label": "两市半日量能",
                "value_text": str(turnover_info.get("turnover_str")),
                "tone": "neutral",
                "is_live": True,
                "impact_note": str(turnover_info.get("sentiment_label") or "交投情绪"),
            })

        # 客观预期核对
        anchor = load_pre_market_anchor(trade_date, ledger_id, data_dir)
        if actual_pct is not None:
            expectation_check = _evaluate_expectation_check(actual_pct, anchor, ten_dim_bias, equity_weight)

        # 上午窗口 [09:00, now] 快讯匹配，L1/L2 不足 2 条时允许 L4（已过滤个股微噪声）补充
        morning_start = now_c.replace(hour=9, minute=0, second=0, microsecond=0)
        eng_mode = str(prefs.get("english_source_mode") or "summary_fold")
        matched_news = filter_and_rank_news(
            track_a_items=track_a_news,
            track_b_items=track_b_news,
            scope=scope,
            bucket_weights=bucket_weights,
            bucket_labels=bucket_labels,
            window_start=morning_start,
            macro_surprises=macro_surprises,
            max_items=5,
            min_score=30,
            allow_l4_fallback=False,
            english_source_mode=eng_mode,
        )
        if len(matched_news) < 2:
            l4_pool = ov.get("l4_news")
            if l4_pool is None and not ov:
                try:
                    raw_l4 = fetch_realtime_market_news_and_catalysts(limit=50, force_refresh=False)
                    l4_pool = [
                        {**x, "source_tier": "L4_live_flash", "is_important": False}
                        for x in (raw_l4.get("news") or [])
                    ]
                except Exception:
                    l4_pool = []
            if l4_pool:
                matched_news = filter_and_rank_news(
                    track_a_items=track_a_news + list(l4_pool),
                    track_b_items=track_b_news,
                    scope=scope,
                    bucket_weights=bucket_weights,
                    bucket_labels=bucket_labels,
                    window_start=morning_start,
                    macro_surprises=macro_surprises,
                    max_items=5,
                    min_score=30,
                    allow_l4_fallback=True,
                    english_source_mode=eng_mode,
                )

        # 四档诚实归因模板（严禁编造涨跌理由！）
        contributors.sort(key=lambda x: abs(x[3]), reverse=True)
        lead_fund = contributors[0] if contributors else None
        high_rel_catalyst = any(int(x.get("relevance_score", 0)) >= 35 for x in matched_news)
        has_morning_macro_surprise = any(
            str(m.get("surprise_dir") or "") in ("above", "below")
            and str(m.get("released_at") or "").startswith(trade_date)
            for m in macro_surprises
        )

        if data_quality == "degraded_offline" or actual_pct is None:
            headline = "当前离线或行情超时，午休复盘数据未就绪"
            rule_summary = "未能获取当日上午有效实时估值与指数数据，暂不作涨跌归因，请联网后手动刷新。"
            body_masked = rule_summary
            body_full = rule_summary
        else:
            exp_lbl = expectation_check["status_label"] if expectation_check else "待对照"
            lead_txt = f"主要驱动来自 {lead_fund[1]}（{lead_fund[2]:+.2f}%）" if lead_fund else ""
            if high_rel_catalyst or has_morning_macro_surprise:
                headline = f"上午 {actual_pct:+.2f}%（{exp_lbl}），命中盘中关联催化"
                rule_summary = (
                    f"{expectation_check['explanation'] if expectation_check else ''}"
                    f"{(lead_txt + '，') if lead_txt else ''}盘中同步出现相关要闻/宏观数据（见上方原条），具体持续性需待 14:30 尾盘确认。"
                )
            elif abs(actual_pct) < 0.30:
                matched_news = []
                headline = f"上午窄幅震荡 {actual_pct:+.2f}%（{exp_lbl}），无显著突发消息"
                rule_summary = (
                    f"{expectation_check['explanation'] if expectation_check else ''}"
                    "上午窄幅震荡，无显著突发消息，属常规波动。"
                )
            elif hs300_chg is not None and abs(actual_pct - hs300_chg) >= 0.80:
                matched_news = []
                rel_word = "强于" if actual_pct > hs300_chg else "弱于"
                headline = f"上午 {actual_pct:+.2f}% 显著{rel_word}大盘（{exp_lbl}），未检出突发消息"
                rule_summary = (
                    f"{expectation_check['explanation'] if expectation_check else ''}"
                    f"组合表现显著{rel_word}大盘，但海内外公开要闻未检出明确突发催化，"
                    f"{(lead_txt + '，') if lead_txt else ''}主要属自身板块轮动，切忌情绪化追涨杀跌。"
                )
            else:
                matched_news = []
                headline = f"上午 {actual_pct:+.2f}%（{exp_lbl}），跟随大盘常规联动"
                rule_summary = (
                    f"{expectation_check['explanation'] if expectation_check else ''}"
                    "无显著突发消息，主要跟随大盘/隔夜外盘常规联动。"
                )
            body_masked = f"上午实算 {actual_pct:+.2f}%，{exp_lbl}；{('命中盘中催化' if matched_news else '无显著突发消息，属常规波动/跟盘')}。"
            body_full = body_masked

    # -----------------------------------------------------------------
    # SLOT 3: PRE-CLOSE (14:30, GUARANTEED DAILY OPERATION VERDICT)
    # -----------------------------------------------------------------
    else:
        cb = cutoff_brief or {}
        raw_actions = list(cb.get("priority_actions") or [])
        quotes_ok = True
        if scope == "portfolio_focused" and holding_quotes is not None:
            valid_q = 0
            for code6, _, _ in holdings_meta:
                q = holding_quotes.get(code6) or {}
                q_date = str(q.get("gztime") or q.get("nav_date") or q.get("date") or "")[:10]
                if _safe_float(q.get("chg_pct") if q.get("chg_pct") is not None else q.get("gszzl")) is not None:
                    if not q_date or q_date == trade_date:
                        valid_q += 1
            if holdings_meta and valid_q == 0:
                quotes_ok = False
        if ov.get("force_offline"):
            quotes_ok = False

        if not quotes_ok:
            data_quality = "degraded_offline"
            action_verdict = "OFFLINE_HOLD"
            has_actionable = False
            stale_reasons.append("pre_close_realtime_quotes_unavailable")
            headline = "当前离线，无法获取 14:30 实时估值，今日暂缓操作"
            rule_summary = "当前离线或行情拉取超时，无法校验 14:30 实时估值与止盈阈值，暂不生成调仓指令，请联网后手动刷新核对。"
            body_masked = "当前离线无法获取 14:30 实时估值，暂不构成操作依据，请联网后打开核对。"
            body_full = body_masked
        else:
            eff_date = str(cb.get("effective_trade_date") or trade_date)
            countdown = str(cb.get("countdown_str") or "距离 15:00 截止不足 30 分钟")
            quant_signals.append({
                "key": "cutoff_window",
                "label": "15:00 申赎截止",
                "value_text": countdown,
                "tone": "neutral",
                "is_live": True,
                "impact_note": f"15:00 前下单按 {eff_date} 净值确认",
            })
            quant_signals.append({
                "key": "ten_dim_verdict",
                "label": "尾盘量化定调",
                "value_text": verdict_label + (f" ({target_eq_pct:.0f}%)" if target_eq_pct is not None else ""),
                "tone": "positive" if ten_dim_bias == "bullish" else ("negative" if ten_dim_bias == "bearish" else "neutral"),
                "is_live": True,
                "impact_note": f"止盈触发 {int(cb.get('profit_lock_count') or 0)} 只 · 7日锁仓保护 {int(cb.get('penalty_lock_count') or 0)} 只",
            })

            if scope == "market_overview":
                action_verdict = "HOLD_STEADY"
                has_actionable = False
                headline = f"当前空仓 · 市场定调【{verdict_label}】"
                rule_summary = (
                    f"当前账本尚未建仓；十维模型最新定调为【{verdict_label}】"
                    + (f"（参考权益中枢 {target_eq_pct:.0f}%）" if target_eq_pct is not None else "")
                    + "，若计划开启定投可在 15:00 前参考“量化方案”分批建仓，不强迫下单。"
                )
                body_masked = f"当前空仓，市场定调【{verdict_label}】，15:00 前可按需参考量化方案。"
                body_full = body_masked
            elif raw_actions:
                action_verdict = "ACTION_REQUIRED"
                has_actionable = True
                priority_actions = raw_actions[:3]
                top_tags = "、".join(dict.fromkeys(str(a.get("tag") or "调仓") for a in priority_actions))
                headline = f"今日 15:00 前建议执行 {len(priority_actions)} 项操作（{top_tags}）"
                first_act = priority_actions[0]
                rule_summary = (
                    f"尾盘实时估值与风控校验完成，建议在 15:00 前优先处理【{first_act.get('tag', '调仓')} · "
                    f"{first_act.get('fund_name', '')}】等共 {len(priority_actions)} 项动作（按 {eff_date} 净值确认），"
                    "明细与费用请点击下方前往“调仓执行”核对。"
                )
                body_masked = f"15:00 前建议处理 {len(priority_actions)} 项操作（{top_tags}），具体金额请在应用内查看。"
                body_full = f"15:00 前建议处理 {len(priority_actions)} 项操作（{top_tags}）：{first_act.get('fund_name', '')} {first_act.get('summary', '')}"
            else:
                action_verdict = "HOLD_STEADY"
                has_actionable = False
                headline = "今日无需操作，继续持有"
                rule_summary = (
                    "今日无需操作，继续持有——当前组合与量化目标仓位偏差处于滞回容忍区间内，"
                    "无移动止盈、C转A 到期或风控红灯触发（15:00 前安心保持不动即可）。"
                )
                body_masked = "今日无需操作，继续持有（仓位偏差在滞回容忍内，无止盈或风控红灯）。"
                body_full = body_masked

    for ms in macro_surprises:
        if "region_group" not in ms:
            ms["region_group"] = "domestic" if str(ms.get("region") or "") in ("中国", "中国大陆") else "overseas"
    grouped_news = build_grouped_news(matched_news, l1_notices, macro_surprises[:6])

    card: Dict[str, Any] = {
        "schema_version": "1.1",
        "briefing_id": briefing_id,
        "trade_date": trade_date,
        "slot": slot,
        "slot_label": SLOT_LABELS[slot],
        "ledger_id": ledger_id,
        "scope": scope,
        "generated_at": now_c.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "data_quality": data_quality,
        "is_trade_day": is_trade_day,
        "has_actionable_signal": has_actionable,
        "action_verdict": action_verdict,
        "headline": headline,
        "notification_preview": _build_notification_preview(slot, trade_date, body_masked, body_full),
        "quant_signals": quant_signals,
        "expectation_check": expectation_check,
        "holding_notices": l1_notices,
        "macro_surprises": macro_surprises[:6],
        "matched_news": matched_news,
        "grouped_news": grouped_news,
        "catalysts_found": bool(matched_news or l1_notices),
        "rule_summary": rule_summary,
        "priority_actions": priority_actions,
        "stale_reasons": stale_reasons,
    }

    if persist:
        save_briefing_card(card, pre_market_anchor=pre_market_anchor, data_dir=data_dir)
    return card


def get_today_briefings_overview(
    ledger_id: str,
    now_dt: Optional[datetime] = None,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    now_c = _now_cst(now_dt)
    today_s = now_c.strftime("%Y-%m-%d")
    prefs = load_briefing_preferences(data_dir)
    cal = CalendarParser()
    is_trade_day = bool(cal.is_trade_day(today_s))

    arch = load_daily_archive(today_s, data_dir)
    led = (arch.get("ledgers") or {}).get(str(ledger_id), {})
    slots_map = led.get("slots") if isinstance(led, dict) else {}
    if not isinstance(slots_map, dict):
        slots_map = {}

    delivery = load_delivery_state(data_dir).get("items", {})
    unread_count = 0
    latest_unread_card: Optional[Dict[str, Any]] = None
    out_slots: Dict[str, Any] = {}
    for s in VALID_SLOTS:
        c = slots_map.get(s)
        out_slots[s] = c
        if isinstance(c, dict):
            bid = str(c.get("briefing_id") or "")
            if bid and not bool((delivery.get(bid) or {}).get("read", False)):
                unread_count += 1
                latest_unread_card = c

    recommended_slot = resolve_current_proactive_slot(now_c, prefs)
    hhmm = now_c.strftime("%H:%M")
    next_slot: Optional[str] = None
    next_slot_time: Optional[str] = None
    for s in VALID_SLOTS:
        sc = (prefs.get("slots") or {}).get(s) or {}
        if sc.get("enabled") and hhmm < str(sc.get("time") or "23:59"):
            next_slot = s
            next_slot_time = str(sc.get("time") or "")
            break

    # 若今日非交易日，附带最近一个有归档的交易日方便前端展示
    latest_archive = None
    if not is_trade_day and not any(out_slots.values()):
        hist = list_briefing_history(ledger_id=ledger_id, days=1, data_dir=data_dir)
        if hist:
            latest_archive = hist[0]

    return {
        "trade_date": today_s,
        "is_trade_day": is_trade_day,
        "ledger_id": ledger_id,
        "recommended_slot": recommended_slot,
        "next_slot": next_slot,
        "next_slot_time": next_slot_time,
        "unread_count": unread_count,
        "latest_unread_card": latest_unread_card,
        "slots": out_slots,
        "latest_archive": latest_archive,
        "preferences": prefs,
    }


def get_pending_briefings_for_channel(
    channel: str,
    ledger_id: str,
    now_dt: Optional[datetime] = None,
    data_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    now_c = _now_cst(now_dt)
    today_s = now_c.strftime("%Y-%m-%d")
    ch = str(channel or "web").strip().lower()
    prefs = load_briefing_preferences(data_dir)
    if not prefs.get("enabled", True):
        return []

    arch = load_daily_archive(today_s, data_dir)
    led = (arch.get("ledgers") or {}).get(str(ledger_id), {})
    slots_map = (led.get("slots") or {}) if isinstance(led, dict) else {}
    delivery = load_delivery_state(data_dir).get("items", {})
    mask = bool(prefs.get("mask_amounts_in_notification", True))

    pending: List[Dict[str, Any]] = []
    for s in VALID_SLOTS:
        card = slots_map.get(s)
        if not isinstance(card, dict):
            continue
        bid = str(card.get("briefing_id") or "")
        if not bid:
            continue
        st = delivery.get(bid) or {}
        if ch in (st.get("delivered_channels") or []) or bool(st.get("read", False)):
            continue
        prev = card.get("notification_preview") or {}
        pending.append({
            "briefing_id": bid,
            "slot": s,
            "slot_label": card.get("slot_label") or SLOT_LABELS[s],
            "ledger_id": ledger_id,
            "trade_date": today_s,
            "title": str(prev.get("title") or f"AGY2 {SLOT_LABELS[s]}"),
            "body": str(prev.get("body_masked") if mask else prev.get("body_full") or card.get("headline") or ""),
            "action_verdict": card.get("action_verdict"),
            "is_test": False,
        })
    return pending
