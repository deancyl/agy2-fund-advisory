# -*- coding: utf-8 -*-
"""
AGY2 全球免费权威情报聚合构建器 (scripts/build_global_news_feed.py)
==================================================================
运行于 GitHub Actions（海外高速网络，纯标准库零第三方依赖），每日 4 次将实测通过的
海内外权威免费公开源清洗、分类、去重，打包为单一精简 JSON 资产 `global_news_latest.json`
发布至独立 Release `news-latest`（零 git commit 污染，供 Windows / Web / Android 免代理经
国内镜像 `gh-proxy` / `ghfast` 毫秒级拉取）：
  1. 美联储官方 RSS（press_all / press_monetary）-> 中文结构化事件标牌
  2. 欧洲央行官方 RSS（ecb.europa.eu/rss/press.html）-> 中文结构化事件标牌
  3. 香港金管局简体中文官方新闻稿 RSS（hkma.gov.hk）
  4. CNBC 市场与商业要闻 RSS（映射中文主题标牌 + 赛道标签）
  5. 全球宏观经济日历（WSCN awtmt macrodatas + 东财财经日历备用，含预期值 vs 实际公布值）
  6. 全球标红与焦点要闻备份（WSCN awtmt global-channel score>=2 + 东财 101 焦点）
"""

from __future__ import annotations

import argparse
import email.utils
import json
import math
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

CST = timezone(timedelta(hours=8))

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "*/*",
}

# 严格对齐 AGY2_FundAdvisory/data_loader.py 的 14 个真实赛道键
SECTOR_KEYWORDS_CN_EN: Dict[str, Tuple[str, ...]] = {
    "dividend_low_vol": ("红利", "高股息", "分红", "股息率", "低波", "央企分红", "dividend"),
    "csi_dividend": ("中证红利", "红利", "高股息", "分红", "股息率"),
    "csi_300": ("沪深300", "核心资产", "蓝筹", "A股", "沪指", "china stocks", "csi 300"),
    "csi_500": ("中证500", "中盘"),
    "csi_1000": ("中证1000", "小盘股", "专精特新"),
    "star_50": ("科创50", "科创板", "硬科技"),
    "semiconductor": (
        "半导体", "芯片", "集成电路", "光刻机", "晶圆", "算力", "GPU", "AI芯片",
        "semiconductor", "chip", "nvidia", "tsmc", "asml", "amd", "intel", "ai ",
    ),
    "pharma_health": ("医药", "医疗", "创新药", "医保", "集采", "CXO", "pharma", "biotech"),
    "consumer_liquor": ("白酒", "消费", "茅台", "内需", "促消费", "retail sales", "consumer"),
    "banking_dividend": ("银行", "净息差", "国有大行", "存贷款", "bank", "banking"),
    "domestic_gold": ("黄金", "金价", "伦敦金", "黄金ETF", "央行购金", "避险", "gold", "bullion"),
    "us_sp500_nasdaq": (
        "美股", "标普", "纳斯达克", "纳指", "英伟达", "苹果", "非农", "CPI", "美联储",
        "s&p", "nasdaq", "dow", "wall street", "fed", "federal reserve", "fomc",
        "inflation", "payroll", "treasury", "apple", "microsoft", "tesla", "alphabet",
    ),
    "hstech": (
        "恒生科技", "港股", "腾讯", "阿里", "美团", "南向资金", "香港", "金管局",
        "hang seng", "hong kong", "hkma", "alibaba", "tencent", "baidu",
    ),
    "pure_bond": (
        "纯债", "债券", "利率债", "信用债", "收益率", "长债", "国债", "降息", "降准", "逆回购",
        "treasury", "bond", "yield", "rate cut", "rate hike", "monetary policy", "interest rate",
    ),
}

MACRO_KW_CN_EN: Tuple[str, ...] = (
    "央行", "货币政策", "逆回购", "MLF", "LPR", "降准", "降息", "社融", "M2", "国债",
    "财政", "汇率", "人民币", "美联储", "鲍威尔", "流动性", "通胀", "CPI", "PPI", "PMI", "非农",
    "federal reserve", "fomc", "monetary", "interest rate", "inflation", "cpi", "gdp",
    "ecb", "central bank", "treasury", "tariff", "payroll", "unemployment", "yield",
)

CNBC_KEEP_KW: Tuple[str, ...] = (
    "fed", "fomc", "powell", "inflation", "cpi", "ppi", "jobs", "payroll", "unemployment",
    "treasury", "yield", "rate", "s&p", "nasdaq", "dow", "stocks", "market", "gold", "oil",
    "china", "tariff", "nvidia", "apple", "microsoft", "semiconductor", "chip", "ai", "bank",
    "recession", "gdp", "ecb", "boj", "dollar", "yuan",
)

HKMA_KEEP_KW: Tuple[str, ...] = (
    "外汇基金", "货币", "利率", "人民币", "债券", "银行", "流动性", "贴现窗", "外汇储备", "跨境", "金融稳定",
)


def _http_get(url: str, headers: Optional[Dict[str, str]] = None, timeout: float = 6.0) -> bytes:
    h = dict(HTTP_HEADERS)
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _parse_float(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    s = str(raw).strip().replace(",", "").replace("%", "")
    if not s or s in ("--", "-", "null", "None"):
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        v = float(m.group(0))
        return v if math.isfinite(v) else None
    except Exception:
        return None


def _tag_text(text: str) -> Tuple[List[str], List[str]]:
    low = text.lower()
    tags: List[str] = []
    sectors: List[str] = []
    if any(k.lower() in low for k in MACRO_KW_CN_EN):
        tags.append("宏观流动性")
    for sec, kws in SECTOR_KEYWORDS_CN_EN.items():
        if any(kw.lower() in low for kw in kws):
            sectors.append(sec)
    if sectors:
        tags.append("赛道催化")
    if not tags:
        tags.append("全球要闻")
    return tags, sectors


def _parse_rss_time(pub_str: str) -> Optional[datetime]:
    s = str(pub_str or "").strip()
    if not s:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(CST)
    except Exception:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s[:25], fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(CST)
        except Exception:
            continue
    return None


def _classify_en_central_bank_title(source_key: str, raw_title: str) -> str:
    low = raw_title.lower()
    if source_key == "fed":
        if any(k in low for k in ("fomc", "monetary", "interest rate", "federal funds", "statement", "minutes", "beige book")):
            prefix = "【美联储·货币政策】"
        elif any(k in low for k in ("bank", "capital", "stress test", "supervision", "enforcement")):
            prefix = "【美联储·银行监管】"
        else:
            prefix = "【美联储·官方声明】"
        return f"{prefix} {raw_title}"
    if source_key == "ecb":
        if any(k in low for k in ("monetary", "interest rate", "inflation", "governing council", "press conference")):
            prefix = "【欧洲央行·货币政策】"
        else:
            prefix = "【欧洲央行·官方声明】"
        return f"{prefix} {raw_title}"
    if any(k in low for k in ("fed", "rate", "inflation", "cpi", "jobs", "payroll", "treasury", "tariff", "gdp")):
        prefix = "【全球宏观与利率】"
    elif any(k in low for k in ("nvidia", "chip", "semiconductor", "ai", "apple", "microsoft", "nasdaq")):
        prefix = "【美股与科技市场】"
    elif any(k in low for k in ("gold", "oil", "crude", "commodity")):
        prefix = "【大宗与黄金市场】"
    elif any(k in low for k in ("china", "hong kong", "yuan")):
        prefix = "【海外涉华市场】"
    else:
        prefix = "【海外市场要闻】"
    return f"{prefix} {raw_title}"


def _fetch_rss_items(
    source_key: str,
    url: str,
    now_cst: datetime,
    max_age_hours: int = 36,
    limit: int = 8,
    filter_kws: Optional[Tuple[str, ...]] = None,
    cn_prefix_mode: bool = False,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    t0 = time.time()
    try:
        raw = _http_get(url, timeout=6.0)
        root = ET.fromstring(raw)
        nodes = root.findall(".//item") or root.findall(".//{http://www.w3.org/2005/Atom}entry")
        cutoff = now_cst - timedelta(hours=max_age_hours)
        out: List[Dict[str, Any]] = []
        for nd in nodes:
            title_el = nd.find("title") if nd.find("title") is not None else nd.find("{http://www.w3.org/2005/Atom}title")
            link_el = nd.find("link") if nd.find("link") is not None else nd.find("{http://www.w3.org/2005/Atom}link")
            pub_el = (
                nd.find("pubDate")
                if nd.find("pubDate") is not None
                else (
                    nd.find("{http://www.w3.org/2005/Atom}updated")
                    if nd.find("{http://www.w3.org/2005/Atom}updated") is not None
                    else nd.find("{http://purl.org/dc/elements/1.1/}date")
                )
            )
            raw_title = re.sub(r"\s+", " ", (title_el.text or "")).strip() if title_el is not None else ""
            if not raw_title:
                continue
            link = ""
            if link_el is not None:
                link = (link_el.text or link_el.attrib.get("href") or "").strip()
            pub_dt = _parse_rss_time(pub_el.text if pub_el is not None else "")
            if pub_dt is not None and pub_dt < cutoff:
                continue
            if filter_kws:
                low = raw_title.lower()
                if not any(kw.lower() in low for kw in filter_kws):
                    continue
            display_title = _classify_en_central_bank_title(source_key, raw_title) if cn_prefix_mode else raw_title
            tags, sectors = _tag_text(f"{display_title} {raw_title}")
            if source_key in ("fed", "ecb"):
                if "宏观流动性" not in tags:
                    tags.append("宏观流动性")
                if "us_sp500_nasdaq" not in sectors and source_key == "fed":
                    sectors.append("us_sp500_nasdaq")
                if "pure_bond" not in sectors:
                    sectors.append("pure_bond")
            if source_key == "hkma" and "hstech" not in sectors:
                sectors.append("hstech")
            dt_use = pub_dt or now_cst
            lang = "zh" if source_key == "hkma" else "en"
            sub_cat = "overseas_central_bank" if source_key in ("fed", "ecb", "hkma") else "overseas_market_en"
            out.append({
                "title": display_title[:140],
                "raw_title": raw_title[:140],
                "time": dt_use.strftime("%H:%M:%S"),
                "datetime": dt_use.strftime("%Y-%m-%d %H:%M:%S"),
                "source": f"global_{source_key}",
                "source_tier": "track_b_official" if source_key in ("fed", "ecb", "hkma") else "track_b_global",
                "region_group": "overseas",
                "sub_category": sub_cat,
                "lang": lang,
                "is_important": source_key in ("fed", "ecb", "hkma"),
                "tags": tags,
                "matched_sectors": sectors,
                "url": link,
            })
            if len(out) >= limit:
                break
        return out, {"ok": True, "count": len(out), "ms": int((time.time() - t0) * 1000)}
    except Exception as exc:
        return [], {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:80]}", "ms": int((time.time() - t0) * 1000)}


def _fetch_macro_surprises(now_cst: datetime) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """拉取过去 36 小时全球高星级已公布宏观经济数据（预期值 vs 实际公布值）。"""
    t0 = time.time()
    now_ts = int(now_cst.timestamp())
    url = f"https://api-one-wscn.awtmt.com/apiv1/finance/macrodatas?start={now_ts - 36 * 3600}&end={now_ts + 3600}"
    major_countries = {"美国", "中国", "欧元区", "日本", "英国", "德国", "香港", "中国香港"}
    try:
        raw = _http_get(url, headers={"Referer": "https://wallstreetcn.com/"}, timeout=6.0)
        d = json.loads(raw.decode("utf-8", errors="ignore"))
        items = (d.get("data") or {}).get("items") or []
        out: List[Dict[str, Any]] = []
        seen = set()
        for it in items:
            imp = int(it.get("importance") or 0)
            country = str(it.get("country") or "").strip()
            actual_s = str(it.get("actual") or "").strip()
            forecast_s = str(it.get("forecast") or "").strip()
            previous_s = str(it.get("previous") or "").strip()
            title = str(it.get("title") or "").strip()
            if imp < 2 or not actual_s or actual_s in ("--", "-") or not title:
                continue
            if country and country not in major_countries and imp < 3:
                continue
            dedup_k = f"{country}:{title}"
            if dedup_k in seen:
                continue
            seen.add(dedup_k)

            a_num = _parse_float(actual_s)
            f_num = _parse_float(forecast_s)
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

            pub_ts = int(it.get("public_date") or 0)
            rel_dt = datetime.fromtimestamp(pub_ts, tz=CST) if pub_ts > 0 else now_cst
            unit = str(it.get("unit") or "").strip()
            out.append({
                "region": country or "全球",
                "region_group": "domestic" if country in ("中国", "中国大陆") else "overseas",
                "indicator": title[:60],
                "importance": imp,
                "actual": f"{actual_s}{unit}" if (unit and unit not in actual_s) else actual_s,
                "forecast": (f"{forecast_s}{unit}" if (unit and forecast_s and unit not in forecast_s) else forecast_s) or "--",
                "previous": (f"{previous_s}{unit}" if (unit and previous_s and unit not in previous_s) else previous_s) or "--",
                "surprise_dir": surprise_dir,
                "released_at": rel_dt.strftime("%Y-%m-%d %H:%M:%S"),
            })
        # 按重要度 + 是否超预期 + 时间倒序保留前 15 条
        out.sort(
            key=lambda x: (
                int(x.get("importance", 0)),
                1 if x.get("surprise_dir") in ("above", "below") else 0,
                str(x.get("released_at", "")),
            ),
            reverse=True,
        )
        return out[:15], {"ok": True, "count": len(out[:15]), "ms": int((time.time() - t0) * 1000)}
    except Exception as exc:
        return [], {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:80]}", "ms": int((time.time() - t0) * 1000)}


def _fetch_wscn_red_backup(now_cst: datetime) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    t0 = time.time()
    url = "https://api-one-wscn.awtmt.com/apiv1/content/lives?channel=global-channel&client=pc&limit=40"
    try:
        raw = _http_get(url, headers={"Referer": "https://wallstreetcn.com/"}, timeout=6.0)
        d = json.loads(raw.decode("utf-8", errors="ignore"))
        items = (d.get("data") or {}).get("items") or []
        out: List[Dict[str, Any]] = []
        for it in items:
            if int(it.get("score") or 0) < 2:
                continue
            title = str(it.get("title") or it.get("content_text") or "").strip()
            title = re.sub(r"\s+", " ", title)
            if not title:
                continue
            ts = int(it.get("display_time") or 0)
            dt = datetime.fromtimestamp(ts, tz=CST) if ts > 0 else now_cst
            tags, sectors = _tag_text(title)
            out.append({
                "title": title[:140],
                "time": dt.strftime("%H:%M:%S"),
                "datetime": dt.strftime("%Y-%m-%d %H:%M:%S"),
                "source": "wscn_red",
                "source_tier": "L2_red_headline",
                "region_group": "overseas",
                "sub_category": "overseas_market_zh",
                "lang": "zh",
                "is_important": True,
                "tags": tags,
                "matched_sectors": sectors,
                "url": str(it.get("uri") or ""),
            })
            if len(out) >= 12:
                break
        return out, {"ok": True, "count": len(out), "ms": int((time.time() - t0) * 1000)}
    except Exception as exc:
        return [], {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:80]}", "ms": int((time.time() - t0) * 1000)}


def _fetch_em_focus_backup(now_cst: datetime) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    t0 = time.time()
    url = "https://newsapi.eastmoney.com/kuaixun/v1/getlist_101_ajaxResult_50_1_.html"
    try:
        raw = _http_get(url, headers={"Referer": "https://kuaixun.eastmoney.com/"}, timeout=6.0)
        txt = raw.decode("utf-8", errors="ignore")
        s, e = txt.find("{"), txt.rfind("}")
        d = json.loads(txt[s : e + 1]) if s != -1 and e > s else {}
        items = d.get("LivesList") or []
        out: List[Dict[str, Any]] = []
        for it in items[:18]:
            title = re.sub(r"\s+", " ", str(it.get("title") or "")).strip()
            if not title:
                continue
            tm = str(it.get("showtime") or now_cst.strftime("%Y-%m-%d %H:%M:%S"))
            tags, sectors = _tag_text(f"{title} {it.get('digest', '')}")
            out.append({
                "title": title[:140],
                "time": tm[-8:] if len(tm) >= 8 else tm,
                "datetime": tm,
                "source": "em_focus_101",
                "source_tier": "L2_red_headline",
                "region_group": "domestic",
                "sub_category": "domestic_policy_macro" if "宏观流动性" in tags else "domestic_market_sector",
                "lang": "zh",
                "is_important": True,
                "tags": tags,
                "matched_sectors": sectors,
                "url": str(it.get("url_w") or ""),
            })
        return out, {"ok": True, "count": len(out), "ms": int((time.time() - t0) * 1000)}
    except Exception as exc:
        return [], {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:80]}", "ms": int((time.time() - t0) * 1000)}


def build_global_news_payload(skip_network: bool = False) -> Dict[str, Any]:
    now_utc = datetime.now(timezone.utc)
    now_cst = now_utc.astimezone(CST)

    if skip_network:
        return {
            "schema_version": "1.0",
            "generated_at_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "generated_at_cst": now_cst.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
            "freshness_ttl_sec": 21600,
            "macro_surprises": [],
            "global_headlines": [],
            "source_health": {"skip_network": True},
        }

    jobs = {
        "fed_monetary": lambda: _fetch_rss_items(
            "fed", "https://www.federalreserve.gov/feeds/press_monetary.xml", now_cst, max_age_hours=72, limit=4, cn_prefix_mode=True
        ),
        "fed_all": lambda: _fetch_rss_items(
            "fed", "https://www.federalreserve.gov/feeds/press_all.xml", now_cst, max_age_hours=36, limit=4, cn_prefix_mode=True
        ),
        "ecb": lambda: _fetch_rss_items(
            "ecb", "https://www.ecb.europa.eu/rss/press.html", now_cst, max_age_hours=48, limit=4, cn_prefix_mode=True
        ),
        "hkma": lambda: _fetch_rss_items(
            "hkma",
            "https://www.hkma.gov.hk/gb_chi/other-information/rss/rss_press-release.xml",
            now_cst,
            max_age_hours=48,
            limit=5,
            filter_kws=HKMA_KEEP_KW,
            cn_prefix_mode=False,
        ),
        "cnbc_markets": lambda: _fetch_rss_items(
            "cnbc",
            "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664",
            now_cst,
            max_age_hours=24,
            limit=8,
            filter_kws=CNBC_KEEP_KW,
            cn_prefix_mode=True,
        ),
        "macro_surprises": lambda: _fetch_macro_surprises(now_cst),
        "wscn_red": lambda: _fetch_wscn_red_backup(now_cst),
        "em_focus_101": lambda: _fetch_em_focus_backup(now_cst),
    }

    results: Dict[str, Tuple[List[Dict[str, Any]], Dict[str, Any]]] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        fut_map = {k: pool.submit(fn) for k, fn in jobs.items()}
        for k, fut in fut_map.items():
            try:
                results[k] = fut.result(timeout=10.0)
            except Exception as exc:
                results[k] = ([], {"ok": False, "error": f"{type(exc).__name__}: {exc}"})

    source_health = {k: v[1] for k, v in results.items()}
    macro_surprises = results["macro_surprises"][0]

    raw_headlines: List[Dict[str, Any]] = []
    for key in ("fed_monetary", "fed_all", "ecb", "hkma", "wscn_red", "em_focus_101", "cnbc_markets"):
        raw_headlines.extend(results[key][0])

    # 按标题前缀去重并控制总条数 <= 40（确保 JSON 体积 < 40 KB）
    deduped: List[Dict[str, Any]] = []
    seen_prefix = set()
    for it in raw_headlines:
        norm = re.sub(r"[\s\[\]【】·:：,，。!！?？\"'“”]", "", str(it.get("title") or ""))[:18].lower()
        if not norm or norm in seen_prefix:
            continue
        seen_prefix.add(norm)
        deduped.append(it)

    deduped.sort(key=lambda x: (1 if x.get("is_important") else 0, str(x.get("datetime") or "")), reverse=True)
    deduped = deduped[:40]

    return {
        "schema_version": "1.0",
        "generated_at_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generated_at_cst": now_cst.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "freshness_ttl_sec": 21600,
        "macro_surprises": macro_surprises,
        "global_headlines": deduped,
        "source_health": source_health,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build AGY2 global free authoritative news intelligence JSON.")
    parser.add_argument("--output", required=True, help="Output JSON file path (e.g. dist_news/global_news_latest.json)")
    parser.add_argument("--skip-network", action="store_true", help="Emit valid empty schema without network calls")
    args = parser.parse_args()

    payload = build_global_news_payload(skip_network=bool(args.skip_network))
    out_p = Path(args.output).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    txt = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    tmp_p = out_p.with_suffix(".json.tmp")
    tmp_p.write_text(txt, encoding="utf-8")
    tmp_p.replace(out_p)

    print(
        f"[OK] Built global_news_latest.json ({len(txt.encode('utf-8')) / 1024:.1f} KB) | "
        f"headlines={len(payload['global_headlines'])} | macro_surprises={len(payload['macro_surprises'])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
