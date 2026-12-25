# -*- coding: utf-8 -*-
"""
AGY2 智能文本粘贴与长截图切片 OCR 导入引擎 (v2.9.4 Batch 2 彻底根治版)
====================================================================
核心能力：
1. 长截图 100% 原始宽度无损切片 + 切片重叠带空间 IoU 边缘裁剪优先去重 + 同行连续重复 token 折叠；
2. 进程级缓存的 28,177 全市场基金倒排索引（6位代码 → 去标点精确 → 核心词干+份额约束+IDF bigram 倒排召回+精排打分）；
3. 废除宽泛 ALIAS_MAP 前置子串劫持与静默吞单，低置信度(<0.78)或近分候选显式标 is_questionable=True 并透出 Top-3 candidates 与 raw_line；
4. 自动提取招行/支付宝等账户上下文（account_name / declared_total_mv / declared_cash / in_transit_notes），硬拦截总计/黄金/专项/活期/转入中，输出分项加总强校验告警；
5. 标准契约 API：parse_screenshot_ocr_holdings（向后兼容）、parse_screenshot_ocr_detailed、parse_batch_screenshots_ocr（多图自动分账 + 同户滚屏重叠去重）。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import difflib
import io
import math
import re
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import numpy as np
import pandas as pd

import runtime_paths
from domain_models import CORE_STRATEGY_POOL, EXTENDED_FUND_CATALOG
from valuation_engine import fetch_realtime_fund_quote

try:
    from valuation_engine import prefetch_batch_fund_quotes as _prefetch_batch_fund_quotes
except Exception:  # pragma: no cover
    _prefetch_batch_fund_quotes = None

WORKSPACE_ROOT = runtime_paths.get_workspace_root()

# 保存原始函数引用用于检测单测 monkeypatch
_ORIG_FETCH_REALTIME_QUOTE = fetch_realtime_fund_quote

_LOCAL_FUND_CATALOG_CACHE: Optional[pd.DataFrame] = None
_GLOBAL_CATALOG_DATA: Optional[List[Tuple[str, str, str]]] = None


# =====================================================================
# 文本归一化、份额识别与数值清洗基础工具
# =====================================================================

_NON_SHARE_CLASS_TOKENS = (
    "QDII-FOF", "FOF-LOF", "QDII", "FOF", "LOF", "ETF", "A500", "A50",
    "REITS", "REIT", "ESG", "MSCI", "NASDAQ", "AI", "ICT", "HK", "US",
)

_CN_NUM_PERIOD_MAP = (
    ("十二个月", "12个月"),
    ("六个月", "6个月"),
    ("三个月", "3个月"),
    ("一个月", "1个月"),
    ("三年", "3年"),
    ("两年", "2年"),
    ("二年", "2年"),
    ("一年", "1年"),
)

_BOILERPLATE_STEM_WORDS = (
    "ETF发起式联接", "ETF发起联接", "ETF联接", "发起式联接", "发起联接",
    "发起式", "发起", "联接", "ETF",
    "QDII-FOF", "FOF-LOF", "QDII", "FOF", "LOF",
    "证券投资基金", "基金",
    "混合型", "债券型", "股票型", "指数型",
    "混合", "债券", "股票", "指数", "主题",
    "人民币", "持有期", "持有", "型",
)

# 仅用于极短用户手动粘贴简称的精确等值兜底（绝不做长名称子串劫持！）
# 且所有代码均与 data/master/fund_catalog.parquet 官方目录严格对齐
_SHORT_USER_ALIAS_EXACT: Dict[str, Tuple[str, str]] = {
    # key(去标点去尾份额): (A类/主代码, C类代码)
    "红利低波": ("005561", "005562"),
    "低波": ("005561", "005562"),
    "创金合信红利低波": ("005561", "005562"),
    "创金合信中证红利低波": ("005561", "005562"),
    "创金合信中证红利": ("005561", "005562"),
    "创金合信红利": ("005561", "005562"),
    "华泰柏瑞红利低波": ("007466", "007467"),
    "华泰柏瑞中证红利低波": ("007466", "007467"),
    "华泰低波": ("007466", "007467"),
    "沪深300": ("110020", "007339"),
    "易方达沪深300": ("110020", "007339"),
    "易方达300": ("110020", "007339"),
    "广发纳斯达克100": ("270042", "006479"),
    "广发纳指": ("270042", "006479"),
    "华安纳斯达克100": ("040046", "040046"),
    "华宝纳斯达克精选": ("017436", "017437"),
    "裕祥回报": ("002351", "017420"),
    "易方达裕祥": ("002351", "017420"),
    "易方达裕祥回报": ("002351", "017420"),
    "富国中证红利": ("100032", "008682"),
    "富国红利增强": ("100032", "008682"),
    "富国红利": ("100032", "008682"),
    "科创50": ("011612", "011613"),
    "华夏科创50": ("011612", "011613"),
    "华夏科创50ETF联接": ("011612", "011613"),
    "华夏上证科创板50": ("011612", "011613"),
    "博时黄金": ("002610", "002611"),
    "博时黄金ETF": ("002610", "002611"),
    "博时黄金ETF联接": ("002610", "002611"),
    "华安黄金": ("000216", "000217"),
    "华安黄金ETF联接": ("000216", "000217"),
    "黄金ETF联接": ("000216", "000217"),
    "黄金ETF": ("000216", "000217"),
    "黄金": ("000216", "000217"),
    "招商中证白酒": ("161725", "012414"),
    "招商白酒": ("161725", "012414"),
    "中证白酒": ("161725", "012414"),
    "白酒": ("161725", "012414"),
    "易方达蓝筹": ("005827", "005827"),
    "易方达蓝筹精选": ("005827", "005827"),
    "蓝筹精选": ("005827", "005827"),
    "银华集成电路": ("013840", "013841"),
    "富国中证1000": ("016633", "016634"),
    "华夏中证500": ("001052", "006382"),
    "博时标普500": ("050025", "006075"),
    "博时标普": ("050025", "006075"),
    "摩根标普500": ("017641", "019305"),
    "摩根标普": ("017641", "019305"),
    "华夏中证红利质量": ("016440", "016441"),
    "南方中证新能源": ("012831", "012832"),
    "华夏中证动漫游戏": ("012768", "012769"),
    "招商中证红利": ("012643", "012644"),
    "招商中证红利ETF联接": ("012643", "012644"),
    "睿远稳益增强": ("018756", "018757"),
}


def normalize_ocr_number_str(text: str) -> str:
    """
    修复 OCR 将千分位逗号误识为小数点的问题：
    例如 '-1.234.56' -> '-1,234.56'，'12.345.67' -> '12,345.67'，'1.234.567.89' -> '1,234,567.89'。
    """
    if not text:
        return ""
    # 反复把 (\d)\.(\d{3})\.(\d{1,2}) 左侧点替换为逗号
    prev = None
    cur = str(text)
    while cur != prev:
        prev = cur
        cur = re.sub(r'(?<![0-9.])([+-]?\d{1,3})\.(\d{3})(?=\.\d{1,4}\b|\.\d{3}\b)', r'\1,\2', cur)
    return cur


def _extract_share_class(raw_name: str) -> str:
    """
    从基金名称提取显式份额类别（A/C/E/I/Y/H/D）；单份额无字母则返回 ""。
    严格规避 QDII / FOF / LOF / ETF / A500 / A50 / AI 等非份额字母误判。
    """
    if not raw_name:
        return ""
    s = str(raw_name).strip()
    # 去掉尾部状态徽标与括号说明
    s = re.sub(r'(?:在途|转出中|转入中|确认中|冻结中|定投中)$', '', s).strip()
    s = re.sub(r'[\(（](?:后端|前端|现汇|现钞|定开|LOF|FOF|QDII|QDII-FOF|FOF-LOF)[\)）]', '', s, flags=re.IGNORECASE).strip()

    # 显式 “X类” 或 “X份额”
    m_cls = re.search(r'([ACEIYHD])\s*(?:类|份额)\s*$', s, flags=re.IGNORECASE)
    if m_cls:
        return m_cls.group(1).upper()

    # 先遮蔽非份额英文缩写，避免 QDII 末尾 I 或 AI 末尾 I 或 A500 误判
    masked = s
    for tok in _NON_SHARE_CLASS_TOKENS:
        masked = re.sub(re.escape(tok), " ", masked, flags=re.IGNORECASE)

    # 形如 “...C人民币” / “...A人民币” / “...人民币A” / “...混合C” / “...联接A” / “...50C”
    m_rmb_before = re.search(r'([ACEIYHD])\s*(?:人民币|美元|港元|港币)\s*$', masked, flags=re.IGNORECASE)
    if m_rmb_before:
        return m_rmb_before.group(1).upper()

    m_tail = re.search(r'(?:^|[\u4e00-\u9fff0-9\)\）\s])([ACEIYHD])\s*$', masked, flags=re.IGNORECASE)
    if m_tail:
        return m_tail.group(1).upper()

    return ""


def _normalize_fund_name(raw_name: str) -> str:
    """去标点、括号、省略号、空白并统一大小写与常见锁定期中文数字。"""
    if not raw_name:
        return ""
    s = str(raw_name).strip().upper()
    s = re.sub(r'[\.]{2,}|…', '', s)
    for cn_p, ar_p in _CN_NUM_PERIOD_MAP:
        s = s.replace(cn_p, ar_p)
    s = re.sub(r'[\s\(\)（）\[\]【】《》<>:：;；,，。、\-—·/\\!！?？"\'`~～▲▼⋮★☆●◆]+', '', s)
    return s


def _extract_core_stem(norm_name: str, share_class: str = "") -> str:
    """
    剥离基金模板结构词（发起式/ETF/联接/混合/债券/股票/指数/QDII/FOF/LOF/人民币/持有期/尾份额），
    保留最具区分度的“管理人 + 核心产品名”词干。
    """
    s = norm_name
    if share_class and s.endswith(share_class):
        s = s[:-len(share_class)]
    # 剥离尾随 “A人民币” / “C人民币”
    if share_class and s.endswith(f"{share_class}人民币"):
        s = s[:-(len(share_class) + 3)]
    for w in _BOILERPLATE_STEM_WORDS:
        s = s.replace(w, "")
    if share_class and s.endswith(share_class):
        s = s[:-len(share_class)]
    return s


def _is_ordered_subsequence(short_s: str, long_s: str) -> bool:
    """判断 short_s 是否按顺序完整出现在 long_s 中。"""
    if not short_s or not long_s or len(short_s) > len(long_s):
        return False
    it = iter(long_s)
    return all(ch in it for ch in short_s)


# =====================================================================
# 进程级缓存的 28,177 全量基金倒排索引
# =====================================================================

@dataclass(frozen=True)
class _CatalogEntry:
    code: str
    name: str
    pinyin: str
    fund_type: str
    share_class_explicit: str  # "", "A", "C", "E", "I", "Y", "H", "D"
    share_class_display: str   # "A", "C", "E", ...
    norm_name: str
    stem_name: str
    manager_prefix: str        # 前2位汉字
    num_tokens: Tuple[str, ...]
    is_backend: bool
    is_usd: bool
    char_counter: Counter


class _FundCatalogIndex:
    """
    进程级单例全市场基金倒排索引：
    - O(1) 6位代码精确索引
    - O(1) 去标点全名精确索引
    - O(1) 核心词干+份额精确索引
    - IDF 加权 bigram 倒排召回（单次匹配 < 2ms，彻底告别 28,177 全表 difflib 扫描）
    """

    def __init__(self) -> None:
        self.entries: List[_CatalogEntry] = []
        self.by_code: Dict[str, int] = {}
        self.by_norm_name: Dict[str, List[int]] = defaultdict(list)
        self.by_stem_class: Dict[Tuple[str, str], List[int]] = defaultdict(list)
        self.bigram_index: Dict[str, List[int]] = defaultdict(list)
        self.bigram_idf: Dict[str, float] = {}
        self.known_managers: Set[str] = set()
        self._match_cache: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._build()

    def _add_entry(self, code: str, name: str, pinyin: str, fund_type: str) -> None:
        code = str(code).strip().zfill(6)
        name = str(name).strip()
        if not code or not name or code in self.by_code:
            return
        cls_exp = _extract_share_class(name)
        cls_disp = cls_exp or ("C" if code.endswith(("3", "7")) and "A" not in name else "A")
        norm = _normalize_fund_name(name)
        stem = _extract_core_stem(norm, cls_exp)
        cjk_chars = "".join(re.findall(r'[\u4e00-\u9fff]', name))
        mgr = cjk_chars[:2] if len(cjk_chars) >= 2 else ""
        nums = tuple(sorted(set(re.findall(r'A\d+|\d+', norm))))
        is_backend = ("后端" in name)
        is_usd = any(k in name for k in ("美元", "现汇", "现钞", "港元", "港币"))
        idx = len(self.entries)
        entry = _CatalogEntry(
            code=code,
            name=name,
            pinyin=str(pinyin or "").strip().upper(),
            fund_type=str(fund_type or "公募基金").strip(),
            share_class_explicit=cls_exp,
            share_class_display=cls_disp,
            norm_name=norm,
            stem_name=stem,
            manager_prefix=mgr,
            num_tokens=nums,
            is_backend=is_backend,
            is_usd=is_usd,
            char_counter=Counter(stem or norm),
        )
        self.entries.append(entry)
        self.by_code[code] = idx
        if norm:
            self.by_norm_name[norm].append(idx)
        if stem and len(stem) >= 3:
            self.by_stem_class[(stem, cls_exp)].append(idx)

    def _build(self) -> None:
        global _LOCAL_FUND_CATALOG_CACHE, _GLOBAL_CATALOG_DATA
        cat_file = runtime_paths.resolve_data_file("master/fund_catalog.parquet")
        if not cat_file.exists():
            alt = WORKSPACE_ROOT / "data" / "master" / "fund_catalog.parquet"
            if alt.exists():
                cat_file = alt

        df = _LOCAL_FUND_CATALOG_CACHE
        if (df is None or df.empty) and cat_file.exists():
            try:
                df = pd.read_parquet(cat_file)
                _LOCAL_FUND_CATALOG_CACHE = df
            except Exception:
                df = pd.DataFrame()

        raw_tuples: List[Tuple[str, str, str]] = []
        if df is not None and not df.empty:
            symbols = df["symbol"].astype(str).str.strip().str.zfill(6).tolist()
            names = df["fund_name"].astype(str).str.strip().tolist()
            pinyins = (
                df["pinyin_abbr"].astype(str).str.strip().tolist()
                if "pinyin_abbr" in df.columns
                else [""] * len(symbols)
            )
            ftypes = (
                df["fund_type"].astype(str).str.strip().tolist()
                if "fund_type" in df.columns
                else ["公募基金"] * len(symbols)
            )
            for sym, nm, py, ft in zip(symbols, names, pinyins, ftypes):
                raw_tuples.append((sym, nm, py))
                self._add_entry(sym, nm, py, ft)

        # 补充核心池与扩展池中尚未在 parquet 出现的标的（parquet 官方名永远优先）
        for pool in (CORE_STRATEGY_POOL, EXTENDED_FUND_CATALOG):
            for code, meta in pool.items():
                c6 = str(code).strip().zfill(6)
                if c6 not in self.by_code:
                    fn = str(meta.get("fund_name", f"基金_{c6}")).strip()
                    ft = str(meta.get("style", "公募基金"))
                    raw_tuples.append((c6, fn, ""))
                    self._add_entry(c6, fn, "", ft)

        _GLOBAL_CATALOG_DATA = raw_tuples

        # 构建已知管理人前缀集合（出现 >= 3 次的前2字 CJK 前缀）
        mgr_counts: Counter = Counter()
        for idx, e in enumerate(self.entries):
            if e.manager_prefix:
                mgr_counts[e.manager_prefix] += 1
            # 构建去重 bigram 倒排表（覆盖 norm_name 与 stem_name）
            bgs: Set[str] = set()
            for src in (e.norm_name, e.stem_name):
                if len(src) >= 2:
                    for i in range(len(src) - 1):
                        bgs.add(src[i:i + 2])
            for bg in bgs:
                self.bigram_index[bg].append(idx)

        self.known_managers = {m for m, cnt in mgr_counts.items() if cnt >= 3}

        total_n = max(len(self.entries), 1)
        for bg, postings in self.bigram_index.items():
            df_cnt = len(postings)
            self.bigram_idf[bg] = math.log((total_n + 1.0) / (df_cnt + 1.0)) + 0.5

    def _pick_best_from_indices(
        self,
        indices: Sequence[int],
        raw_str: str,
        pref_cls: str,
    ) -> int:
        want_backend = ("后端" in raw_str)
        want_usd = any(k in raw_str for k in ("美元", "现汇", "现钞", "港元", "港币"))

        def _rank_key(idx: int) -> Tuple[int, int, int, int]:
            e = self.entries[idx]
            cls_ok = 1 if (not pref_cls or e.share_class_explicit == pref_cls) else 0
            be_ok = 1 if (e.is_backend == want_backend) else 0
            usd_ok = 1 if (e.is_usd == want_usd) else 0
            return (cls_ok, be_ok, usd_ok, -idx)

        return max(indices, key=_rank_key)

    def match(
        self,
        raw_name: str,
        preferred_share_class: Optional[str] = None,
        yesterday_return: Optional[float] = None,
    ) -> Dict[str, Any]:
        if not raw_name or not str(raw_name).strip():
            return {}
        raw_str = str(raw_name).strip()
        pref_cls = str(preferred_share_class).strip().upper() if preferred_share_class else ""
        cache_key = (raw_str, pref_cls)
        if yesterday_return is None and cache_key in self._match_cache:
            # 返回浅拷贝避免调用方就地修改污染缓存
            cached = self._match_cache[cache_key]
            out = dict(cached)
            if "candidates" in out:
                out["candidates"] = [dict(c) for c in out["candidates"]]
            return out

        res = self._match_uncached(raw_str, pref_cls, yesterday_return)
        if yesterday_return is None and len(self._match_cache) < 8192:
            self._match_cache[cache_key] = dict(res)
        return res

    def _format_candidate(self, e: _CatalogEntry, score: float) -> Dict[str, Any]:
        return {
            "fund_code": e.code,
            "fund_name": e.name,
            "share_class": e.share_class_display,
            "score": round(max(0.0, min(1.0, float(score))), 4),
        }

    def _match_uncached(
        self,
        raw_str: str,
        pref_cls: str,
        yesterday_return: Optional[float],
    ) -> Dict[str, Any]:
        # ── Stage 1: 6 位精确基金代码 ──
        code_m = re.search(r'(?<!\d)(\d{6})(?!\d)', raw_str)
        if code_m:
            c = code_m.group(1)
            idx = self.by_code.get(c)
            if idx is not None:
                e = self.entries[idx]
                s_cls = pref_cls or e.share_class_display
                cand = self._format_candidate(e, 1.0)
                cand["share_class"] = s_cls
                return {
                    "fund_code": e.code,
                    "fund_name": e.name,
                    "share_class": s_cls,
                    "score": 1.0,
                    "is_questionable": False,
                    "candidates": [cand],
                    "raw_name": raw_str,
                    "cross_check_verified": False,
                }
            if c in CORE_STRATEGY_POOL:
                m = CORE_STRATEGY_POOL[c]
                s_cls = pref_cls or m.get("share_class", "A")
                fn = m.get("fund_name", f"基金_{c}")
                return {
                    "fund_code": c,
                    "fund_name": fn,
                    "share_class": s_cls,
                    "score": 1.0,
                    "is_questionable": False,
                    "candidates": [{"fund_code": c, "fund_name": fn, "share_class": s_cls, "score": 1.0}],
                    "raw_name": raw_str,
                    "cross_check_verified": False,
                }

        # 剥离尾随在途/转出中等 UI 徽标后再归一化
        clean_title = re.sub(r'\s*(?:在途|转出中|转入中|确认中|冻结中|定投中)\s*$', '', raw_str).strip()
        has_ellipsis = bool(re.search(r'\.{2,}|…', clean_title))
        q_cls = pref_cls or _extract_share_class(clean_title)
        norm_q = _normalize_fund_name(clean_title)
        if not norm_q or len(norm_q) < 2:
            return {}
        stem_q = _extract_core_stem(norm_q, q_cls)
        cjk_q = "".join(re.findall(r'[\u4e00-\u9fff]', clean_title))
        q_mgr = cjk_q[:2] if len(cjk_q) >= 2 and cjk_q[:2] in self.known_managers else ""
        q_nums = set(re.findall(r'A\d+|\d+', norm_q))
        want_backend = ("后端" in clean_title)
        want_usd = any(k in clean_title for k in ("美元", "现汇", "现钞", "港元", "港币"))

        # ── Stage 2: 全量目录去标点精确匹配 O(1) ──
        exact_hits = self.by_norm_name.get(norm_q)
        if exact_hits:
            best_idx = self._pick_best_from_indices(exact_hits, clean_title, q_cls)
            e = self.entries[best_idx]
            if not q_cls or not e.share_class_explicit or e.share_class_explicit == q_cls:
                cands = [self._format_candidate(self.entries[i], 1.0 if i == best_idx else 0.92) for i in exact_hits[:3]]
                return {
                    "fund_code": e.code,
                    "fund_name": e.name,
                    "share_class": q_cls or e.share_class_display,
                    "score": 1.0,
                    "is_questionable": False,
                    "candidates": cands,
                    "raw_name": raw_str,
                    "cross_check_verified": False,
                }

        # ── Stage 2.5: 精确短别名（仅当整串完全等于短别名时触发，绝不做长名子串劫持！） ──
        alias_probe = norm_q[:-1] if (q_cls and norm_q.endswith(q_cls)) else norm_q
        if alias_probe in _SHORT_USER_ALIAS_EXACT:
            a_code, c_code = _SHORT_USER_ALIAS_EXACT[alias_probe]
            chosen_code = c_code if q_cls == "C" else a_code
            idx = self.by_code.get(chosen_code)
            if idx is not None:
                e = self.entries[idx]
                s_cls = q_cls or e.share_class_display
                cand_list = [self._format_candidate(e, 0.96)]
                other_code = a_code if chosen_code == c_code else c_code
                if other_code != chosen_code and other_code in self.by_code:
                    cand_list.append(self._format_candidate(self.entries[self.by_code[other_code]], 0.82))
                return {
                    "fund_code": e.code,
                    "fund_name": e.name,
                    "share_class": s_cls,
                    "score": 0.96,
                    "is_questionable": False,
                    "candidates": cand_list[:3],
                    "raw_name": raw_str,
                    "raw_keyword": alias_probe,
                    "cross_check_verified": False,
                }

        # ── Stage 3: 倒排索引候选召回（核心词干直达 + IDF 加权 bigram 召回） ──
        cand_scores: Dict[int, float] = defaultdict(float)

        # 3a. 核心词干+份额精确直达（超高召回权重）
        if stem_q and len(stem_q) >= 3:
            for idx in self.by_stem_class.get((stem_q, q_cls), ()):
                cand_scores[idx] += 50.0
            if not q_cls:
                for alt_cls in ("", "A", "C"):
                    for idx in self.by_stem_class.get((stem_q, alt_cls), ()):
                        cand_scores[idx] += 35.0

        # 3b. Bigram 倒排表 IDF 累加
        q_bigrams: Set[str] = set()
        for src in (norm_q, stem_q):
            if len(src) >= 2:
                for i in range(len(src) - 1):
                    q_bigrams.add(src[i:i + 2])

        for bg in q_bigrams:
            postings = self.bigram_index.get(bg)
            if not postings:
                continue
            idf = self.bigram_idf.get(bg, 1.0)
            # 若存在明确管理人前缀且 posting 极大，先累加后在 top-K 阶段用管理人加权
            for idx in postings:
                cand_scores[idx] += idf

        if not cand_scores:
            return {}

        # 若明确了管理人前缀，对同管理人候选做召回提权，避免超大 posting 截断漏掉简称基金
        if q_mgr:
            mgr_boost = 4.0
            for idx in list(cand_scores.keys()):
                if self.entries[idx].manager_prefix == q_mgr:
                    cand_scores[idx] += mgr_boost

        # 取召回 Top-80 进入精排
        if len(cand_scores) > 80:
            top_recall = sorted(cand_scores.items(), key=lambda kv: kv[1], reverse=True)[:80]
            recall_indices = [idx for idx, _ in top_recall]
        else:
            recall_indices = list(cand_scores.keys())

        # ── Stage 4: 精排打分（词干一致 + 顺序子序列 + 份额强约束 + 管理人前缀 + 板块/指数数字；绝不在排序前饱和截断！） ──
        q_counter = Counter(stem_q or norm_q)
        q_stem_len = max(len(stem_q), 1)
        norm_q_no_cls = norm_q[:-1] if (q_cls and norm_q.endswith(q_cls)) else norm_q
        _BOARD_TAGS = ("科创", "创业板", "北证", "港股通", "恒生", "标普", "纳斯达克", "纳指", "黄金", "上海金", "有色", "半导体", "人工智能", "红利低波", "红利质量", "红利价值", "央企红利")
        q_boards = [tag for tag in _BOARD_TAGS if tag in norm_q]

        # (raw_rank_score, display_score, entry)
        scored: List[Tuple[float, float, _CatalogEntry]] = []
        for idx in recall_indices:
            e = self.entries[idx]

            # 1) 全名与词干相似度
            full_sim = difflib.SequenceMatcher(None, norm_q, e.norm_name).ratio()
            if stem_q and e.stem_name:
                stem_sim = difflib.SequenceMatcher(None, stem_q, e.stem_name).ratio()
            else:
                stem_sim = full_sim

            # 2) 字符集 F1 覆盖度
            overlap_cnt = sum((q_counter & e.char_counter).values())
            c_stem_len = max(len(e.stem_name or e.norm_name), 1)
            cov_q = overlap_cnt / q_stem_len
            cov_c = overlap_cnt / c_stem_len
            char_f1 = (2.0 * cov_q * cov_c / (cov_q + cov_c)) if (cov_q + cov_c) > 0 else 0.0

            raw_score = 0.36 * full_sim + 0.42 * stem_sim + 0.22 * char_f1
            exact_stem_hit = False

            # 3) 核心词干精确命中（彻底解决“易方达如意盈安发起式” vs “易方达如意盈泽 / 易方达如意安诚”！）
            if stem_q and e.stem_name and stem_q == e.stem_name and len(stem_q) >= 4:
                exact_stem_hit = True
                raw_score += 0.35

            # 4) 顺序子序列 / 简称包含加分（解决目录简称如 “天弘半导体设备” ⊆ “天弘中证半导体材料设备”）
            if stem_q and e.stem_name and len(stem_q) >= 4 and len(e.stem_name) >= 4:
                shorter, longer = (
                    (e.stem_name, stem_q) if len(e.stem_name) <= len(stem_q) else (stem_q, e.stem_name)
                )
                len_ratio = len(shorter) / max(len(longer), 1)
                if len_ratio >= 0.45 and _is_ordered_subsequence(shorter, longer):
                    raw_score += 0.16 * (0.5 + 0.5 * len_ratio)

            # 5) 省略号截断前缀匹配（如 “创金合信中证红利...”）
            if has_ellipsis and len(norm_q_no_cls) >= 4 and e.norm_name.startswith(norm_q_no_cls):
                raw_score += 0.24

            # 6) 份额后缀强约束 (A/C/E/I/Y/H)
            if q_cls:
                if e.share_class_explicit == q_cls:
                    raw_score += 0.12
                elif e.share_class_explicit:
                    raw_score -= 0.42
                else:
                    raw_score -= 0.22
            else:
                if e.share_class_explicit == "":
                    raw_score += 0.12
                elif e.share_class_explicit == "A":
                    raw_score += 0.02
                else:
                    raw_score -= 0.08

            # 7) 基金公司管理人前缀强约束（严禁跨公司误配）
            if q_mgr:
                if e.manager_prefix == q_mgr:
                    raw_score += 0.16
                else:
                    raw_score -= 0.45

            # 8) 关键板块/主题词一致性（如 “上证科创板人工智能” 绝不落入 “中证人工智能”）
            for btag in q_boards:
                if btag in e.norm_name:
                    raw_score += 0.09
                else:
                    raw_score -= 0.12

            # 9) 指数/期限数字一致性约束（如 500 vs 300, 100 vs 50, A500 vs 500, 6个月 vs 3个月）
            if q_nums:
                c_nums = set(e.num_tokens)
                if q_nums == c_nums:
                    raw_score += 0.07
                elif q_nums.issubset(c_nums):
                    raw_score += 0.02
                else:
                    missing = q_nums - c_nums
                    if any(m in ("50", "100", "300", "500", "1000", "2000", "A500", "A50") for m in missing):
                        raw_score -= 0.18
                    else:
                        raw_score -= 0.08

            # 10) 后端收费与外币份额惩罚
            if e.is_backend and not want_backend:
                raw_score -= 0.30
            if e.is_usd and not want_usd:
                raw_score -= 0.38

            # 将 raw_score 映射为单调且保区分度的 [0, 0.99] 置信度分
            if exact_stem_hit and (not q_cls or e.share_class_explicit == q_cls) and (not q_mgr or e.manager_prefix == q_mgr):
                disp_score = min(0.99, max(0.92, 0.72 + 0.22 * min(raw_score, 1.35)))
            else:
                # 线性压平上限 0.97，避免次优候选提前饱和到 1.0
                disp_score = max(0.0, min(0.97, raw_score / 1.28))

            scored.append((raw_score, disp_score, e))

        # 严格按未截断的 raw_score 排序！
        scored.sort(key=lambda tup: (tup[0], -int(tup[2].code)), reverse=True)

        # ── Stage 5: 可选昨日收益率双因子交叉验真 ──
        if yesterday_return is not None and scored:
            for raw_sc, disp_sc, e in scored[:12]:
                if disp_sc < 0.45:
                    break
                try:
                    q = fetch_realtime_fund_quote(e.code)
                    cand_ret = (
                        float(q.gszzl) / 100.0
                        if (q and hasattr(q, "gszzl") and q.gszzl is not None)
                        else None
                    )
                except Exception:
                    cand_ret = None
                if cand_ret is not None and abs(cand_ret - yesterday_return) <= 0.003:
                    boosted = round(min(1.0, disp_sc + 0.18), 4)
                    top3 = [self._format_candidate(e, boosted)] + [
                        self._format_candidate(ce, cs) for _, cs, ce in scored[:3] if ce.code != e.code
                    ][:2]
                    return {
                        "fund_code": e.code,
                        "fund_name": e.name,
                        "share_class": q_cls or e.share_class_display,
                        "score": boosted,
                        "is_questionable": boosted < 0.78,
                        "candidates": top3,
                        "raw_name": raw_str,
                        "cross_check_verified": True,
                        "yesterday_return_diff": round(abs(cand_ret - yesterday_return), 4),
                    }

        best_raw, best_score, best_e = scored[0]
        if best_score < 0.45:
            return {}

        top3 = [self._format_candidate(ce, cs) for _, cs, ce in scored[:3]]
        second_score = scored[1][1] if len(scored) >= 2 else 0.0
        ambiguous_close = (len(scored) >= 2 and best_score < 0.92 and (best_score - second_score) < 0.03)
        is_questionable = bool(best_score < 0.78 or ambiguous_close)

        return {
            "fund_code": best_e.code,
            "fund_name": best_e.name,
            "share_class": q_cls or best_e.share_class_display,
            "score": round(best_score, 4),
            "is_questionable": is_questionable,
            "candidates": top3,
            "raw_name": raw_str,
            "cross_check_verified": False,
        }


_CATALOG_INDEX_LOCK = threading.Lock()
_CATALOG_INDEX_SINGLETON: Optional[_FundCatalogIndex] = None


def _get_catalog_index() -> _FundCatalogIndex:
    global _CATALOG_INDEX_SINGLETON
    if _CATALOG_INDEX_SINGLETON is None:
        with _CATALOG_INDEX_LOCK:
            if _CATALOG_INDEX_SINGLETON is None:
                _CATALOG_INDEX_SINGLETON = _FundCatalogIndex()
    return _CATALOG_INDEX_SINGLETON


def _load_fund_catalog_data() -> List[Tuple[str, str, str]]:
    """加载 28,177 基金大字典到内存单例（保持向后兼容）。"""
    _get_catalog_index()
    return _GLOBAL_CATALOG_DATA or []


def search_funds_in_catalog(keyword: str, limit: int = 10) -> List[Dict[str, str]]:
    """
    按基金代码、中文名、拼音缩写从本地 28,177 基金库中高速检索匹配标的。
    """
    if not keyword or not str(keyword).strip():
        return []

    kw = str(keyword).strip().upper()
    idx_obj = _get_catalog_index()
    results: List[Dict[str, str]] = []
    seen: Set[str] = set()

    # 1. 精确代码优先
    if kw in idx_obj.by_code:
        e = idx_obj.entries[idx_obj.by_code[kw]]
        results.append({
            "fund_code": e.code,
            "fund_name": e.name,
            "fund_type": e.fund_type,
            "category": e.fund_type,
            "share_class": e.share_class_display,
        })
        seen.add(e.code)

    # 2. 核心池与扩展池优先
    combined_pool = {**CORE_STRATEGY_POOL, **EXTENDED_FUND_CATALOG}
    for code, meta in combined_pool.items():
        if code in seen:
            continue
        fname = str(meta.get("fund_name", ""))
        if kw in code or kw in fname.upper():
            style_val = meta.get("style", "公募基金")
            results.append({
                "fund_code": code,
                "fund_name": fname,
                "fund_type": style_val,
                "category": style_val,
                "share_class": meta.get("share_class", "A"),
            })
            seen.add(code)
            if len(results) >= limit:
                return results[:limit]

    # 3. 全量索引检索
    for e in idx_obj.entries:
        if e.code in seen:
            continue
        if kw in e.code or kw in e.name.upper() or (e.pinyin and kw in e.pinyin):
            results.append({
                "fund_code": e.code,
                "fund_name": e.name,
                "fund_type": e.fund_type,
                "category": e.fund_type,
                "share_class": e.share_class_display,
            })
            seen.add(e.code)
            if len(results) >= limit:
                break

    return results[:limit]


def fuzzy_match_fund_by_name(
    raw_name: str,
    preferred_share_class: Optional[str] = None,
    yesterday_return: Optional[float] = None,
    **kwargs,
) -> Dict[str, Any]:
    """
    全市场基金名称模糊匹配器（倒排索引高速版）：
    1. 6 位精确代码 → O(1)；
    2. 全量 28,177 目录去标点精确匹配 → O(1)；
    3. 进程级缓存 IDF bigram 倒排召回 + 核心词干/管理人前缀/份额后缀(A/C/E/I)强约束 + 精排打分；
    4. 低置信度 (< 0.78) 或相近多候选显式标 is_questionable=True 并透出 Top-3 candidates。
    """
    return _get_catalog_index().match(
        raw_name=raw_name,
        preferred_share_class=preferred_share_class,
        yesterday_return=yesterday_return,
    )


# =====================================================================
# 批量净值回填辅助（尊重单测 monkeypatch，线上走并发批量拉取）
# =====================================================================

def _batch_fetch_navs(fund_codes: Sequence[str]) -> Dict[str, float]:
    unique_codes = list(dict.fromkeys(str(c).strip().zfill(6) for c in fund_codes if c))
    if not unique_codes:
        return {}

    nav_map: Dict[str, float] = {}
    is_patched = (fetch_realtime_fund_quote is not _ORIG_FETCH_REALTIME_QUOTE)

    if not is_patched and _prefetch_batch_fund_quotes is not None:
        try:
            q_dict = _prefetch_batch_fund_quotes(unique_codes)
            if isinstance(q_dict, dict):
                for code, q in q_dict.items():
                    if q is not None and getattr(q, "dwjz", 0) > 0:
                        nav_map[str(code).zfill(6)] = float(q.dwjz)
        except Exception:
            pass

    missing = [c for c in unique_codes if c not in nav_map]
    for code in missing:
        try:
            q = fetch_realtime_fund_quote(code)
            nav_map[code] = float(q.dwjz) if (q and getattr(q, "dwjz", 0) > 0) else 1.0
        except Exception:
            nav_map[code] = 1.0

    return nav_map


# =====================================================================
# 非公募/总计/UI Chrome 严格拦截规则
# =====================================================================

_STOP_EXACT: Set[str] = {
    "持仓金额", "持有金额", "持有收益", "持仓收益", "昨日收益", "昨日盈亏",
    "累计收益", "今年收益", "日收益", "持有天数", "持仓份额", "持有份额",
    "持仓收益率", "持有收益率", "金额", "收益", "资产", "全部", "排序",
    "基金名称", "基金", "活期存款", "定期存款", "理财", "余额宝", "朝朝宝",
    "总持仓", "基金资产", "基金总额", "持仓汇总", "参考总资产", "总资产",
    "总资产元", "AI辅助投资", "专项账户", "账户总览", "我的资产", "定投计划",
    "转入转出", "历史记录", "资产轨迹", "黄金", "贵金属", "股票", "保险",
    "管理", "在途", "转出中", "转入中", "近1月", "近3月", "近1年", "创建以来",
    "稳健投资专户", "激进投资专户", "海外投资专户", "普通基金主账户",
    "招行黄金账户", "黄金账户", "什么是专项账户", "单位万元",
}

_NON_FUND_LINE_PATTERNS: Tuple[re.Pattern, ...] = (
    re.compile(r'招行黄金账户|黄金账户|积存金|贵金属账户'),
    re.compile(r'专项账户|什么是专项账户|查看操作指引|了解如何使用专项账户'),
    re.compile(r'^(?:活期存款|定期存款|朝朝宝|余额宝|理财产品|现金管理)\b'),
    re.compile(r'另转入中|即将转出至|该产品有\s*[0-9,.]+\s*份额|当前有\s*\d+\s*笔交易'),
    re.compile(r'^号\d{4}.*(?:专户|账户)'),
    re.compile(r'^(?:总资产|参考总资产|账户总览|我的资产|定投计划|转入转出|历史记录|资产轨迹|单位[\(（]万元[\)）])'),
    re.compile(r'^(?:近\d+[月年天]|创建以来|成立以来)$'),
    re.compile(r'^(?:基金|黄金|理财|存款|股票|保险)[▲▼>⋮]?\s*[:：]?\s*[¥￥]?[+-]?[0-9,]+(?:\.[0-9]+)?\s*[>▲▼:：⋮]?$'),
    re.compile(r'^(?:累计收益|今年收益|持仓收益|昨日收益|持有收益)\s*[+-]?[0-9,.]+'),
    re.compile(r'^\d{1,2}:\d{2}(?:\s|$)'),
    re.compile(r'^\d{2}\.\d{2}\.\d{2}(?:\s|$)'),
)

_ACCOUNT_TITLE_BLOCKLIST: Set[str] = {
    "基金", "黄金", "理财", "活期存款", "定期存款", "总资产", "累计收益",
    "今年收益", "持仓收益", "昨日收益", "持仓金额", "转入转出", "历史记录",
    "资产轨迹", "我的资产", "定投计划", "管理", "排序", "全部", "专项账户",
    "招行黄金账户", "什么是专项账户", "单位(万元)", "单位万元",
}

_FUND_TITLE_KEYWORDS = (
    "ETF", "联接", "混合", "债券", "指数", "发起式", "发起", "基金", "价值",
    "成长", "回报", "精选", "优势", "优选", "红利", "低波", "蓝筹", "标普",
    "纳指", "纳斯达克", "白酒", "新能源", "芯片", "半导体", "黄金", "纯债",
    "短债", "稳健", "量化", "科创", "港股通", "QDII", "FOF", "LOF", "轮动",
    "平衡", "均衡", "启航", "配置", "有色", "医药", "消费", "医疗", "人工智能",
    "科技", "电力", "上海金", "鼎茂", "锦绣", "智胜", "如意", "盈泰", "盈鑫",
)


def _is_non_fund_or_summary_line(line: str) -> bool:
    """严格判定是否为总计行、非公募账户、图表刻度、在途提示等应拦截行。"""
    s = normalize_ocr_number_str(str(line or "").strip())
    if not s:
        return True
    # 含 6 位基金代码的行一律不误杀（除非明显是“银行卡尾号”提示）
    if re.search(r'(?<!\d)\d{6}(?!\d)', s) and not re.search(r'尾号|银行卡|转出至', s):
        return False

    for pat in _NON_FUND_LINE_PATTERNS:
        if pat.search(s):
            return True

    # 剥离尾随数字/符号后检查停用词
    head_only = re.sub(
        r'[¥￥]?\s*[+-]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?\s*(?:元|万|份|%)?.*$',
        '',
        s,
    ).strip()
    clean_head = re.sub(r'[\s\(\)（）:：¥￥元,，▲▼<>⋮>]+', '', head_only or s)
    if not clean_head or clean_head in _STOP_EXACT:
        return True
    # 去掉“管理”后缀再判专户标题
    clean_no_mgr = re.sub(r'管理$', '', clean_head)
    if clean_no_mgr in _STOP_EXACT:
        return True
    # 仅含纯数字/日期/单位的图表坐标行
    if re.match(r'^[+-]?[0-9,.\s:%元万B/sKkMm]+$', s):
        return True
    return False


# =====================================================================
# 切片重叠区去重与同行连续重复 token 折叠
# =====================================================================

@dataclass
class _OCRBox:
    x1: float
    y1: float
    x2: float
    y2: float
    text: str
    conf: float
    slice_idx: int
    edge_margin: float  # 距离切片可能被裁断边缘的像素距离（越大越完整）

    @property
    def yc(self) -> float:
        return 0.5 * (self.y1 + self.y2)

    @property
    def height(self) -> float:
        return max(1.0, self.y2 - self.y1)


def _x_iou(a: _OCRBox, b: _OCRBox) -> Tuple[float, float]:
    """返回 (x_iou, x_containment_ratio)。"""
    inter = max(0.0, min(a.x2, b.x2) - max(a.x1, b.x1))
    if inter <= 0.0:
        return 0.0, 0.0
    w_a = max(1.0, a.x2 - a.x1)
    w_b = max(1.0, b.x2 - b.x1)
    union = w_a + w_b - inter
    iou = inter / max(union, 1.0)
    contain = inter / min(w_a, w_b)
    return iou, contain


def _box_quality_score(box: _OCRBox) -> float:
    """
    评估同一重叠文本块在两个相邻切片中的识别质量：
    - 处于切片内部（edge_margin >= 18px）远优于贴边可能被裁断的文本框；
    - 正常数字（无双小数点如 '-1.234.56'）优于异常数字；
    - 更高置信度、更完整高度与文本长度优先。
    """
    interior_bonus = 10.0 if box.edge_margin >= 18.0 else (box.edge_margin / 18.0) * 5.0
    double_dot_penalty = -1.5 if re.search(r'\d+\.\d{3}\.\d', box.text) else 0.0
    garble_penalty = -1.2 if re.search(r'^\d{2}\s+\d$|[Il|]作|1O0', box.text) else 0.0
    return interior_bonus + box.conf * 2.0 + min(box.height, 60.0) * 0.03 + double_dot_penalty + garble_penalty


def deduplicate_ocr_boxes(
    boxes: Sequence[Dict[str, Any]],
    overlap_px: float = 150.0,
) -> List[Dict[str, Any]]:
    """
    基于切片 y_offset 重叠带 + 纵向中心距离 + 横向 x-IoU 的 OCR 文本框空间去重。
    输入每项 dict 至少含 {x1, y1, x2, y2, text, conf, slice_idx, edge_margin}（或兼容缺省值）。
    返回去重后的 dict 列表（按 y1, x1 排序）。
    """
    if not boxes:
        return []

    parsed: List[_OCRBox] = []
    for raw in boxes:
        t = str(raw.get("text", "")).strip()
        if not t:
            continue
        parsed.append(
            _OCRBox(
                x1=float(raw.get("x1", 0.0)),
                y1=float(raw.get("y1", 0.0)),
                x2=float(raw.get("x2", raw.get("x1", 0.0) + max(20.0, len(t) * 14.0))),
                y2=float(raw.get("y2", raw.get("y1", 0.0) + 32.0)),
                text=t,
                conf=float(raw.get("conf", 1.0)),
                slice_idx=int(raw.get("slice_idx", 0)),
                edge_margin=float(raw.get("edge_margin", 999.0)),
            )
        )

    parsed.sort(key=lambda b: (b.y1, b.x1))
    kept: List[_OCRBox] = []

    for cur in parsed:
        merged = False
        cur_norm = _normalize_fund_name(normalize_ocr_number_str(cur.text))
        for i in range(len(kept) - 1, -1, -1):
            prev = kept[i]
            # 已按 y1 排序，超过纵向阈值即可提前停止回溯
            if cur.y1 - prev.y2 > max(28.0, overlap_px * 0.25):
                break
            max_h = max(cur.height, prev.height)
            y_dist = abs(cur.yc - prev.yc)
            y_inter = max(0.0, min(cur.y2, prev.y2) - max(cur.y1, prev.y1))
            y_overlap_ratio = y_inter / max(1.0, min(cur.height, prev.height))
            if y_dist > max(22.0, 0.70 * max_h) and y_overlap_ratio < 0.30:
                continue

            xiou, xcontain = _x_iou(cur, prev)
            if cur.slice_idx != prev.slice_idx:
                # 相邻切片重叠区：只要空间高度重合（x-IoU >= 0.35 或包含率 >= 0.65），
                # 即使边缘裁剪导致文本略有差异（如 5,000.00 vs 0,000.00，0.90 vs 06 0）也判为同一视觉框！
                if xiou >= 0.35 or xcontain >= 0.65:
                    if _box_quality_score(cur) > _box_quality_score(prev):
                        kept[i] = cur
                    merged = True
                    break
            else:
                # 同切片内仅在空间极度重合且文本归一化一致时去重
                prev_norm = _normalize_fund_name(normalize_ocr_number_str(prev.text))
                if xiou >= 0.65 and cur_norm == prev_norm:
                    if _box_quality_score(cur) > _box_quality_score(prev):
                        kept[i] = cur
                    merged = True
                    break

        if not merged:
            kept.append(cur)

    kept.sort(key=lambda b: (b.y1, b.x1))
    return [
        {
            "x1": b.x1,
            "y1": b.y1,
            "x2": b.x2,
            "y2": b.y2,
            "text": b.text,
            "conf": b.conf,
            "slice_idx": b.slice_idx,
            "edge_margin": b.edge_margin,
        }
        for b in kept
    ]


def collapse_duplicate_line_tokens(line: str) -> str:
    """
    折叠同行连续重复 token（兜底防切片重叠/脏粘贴导致的重复）：
    - '基金 基金 12,345.67 12.345.67' -> '基金 12,345.67'
    - '昨日收益 昨日收益 12.34 12.34 2,500.00 2,500.00' -> '昨日收益 12.34 2,500.00'
    - '10,000.00 10,000.00 -25.50 -25.50 -1,234.56 -1.234.56' -> '10,000.00 -25.50 -1,234.56'
    同时严格保护合法的不同列相等数值（如 '1.00 0.00 0.00' 不会被错折叠成 '1.00 0.00'）！
    """
    if not line or not str(line).strip():
        return ""
    norm_line = normalize_ocr_number_str(str(line).strip())
    tokens = norm_line.split()
    if len(tokens) < 2:
        return norm_line

    def _tok_key(tok: str) -> str:
        t = normalize_ocr_number_str(tok).strip()
        # 统一数字千分位进行比较（12,345.67 == 12345.67）
        if re.match(r'^[+-]?[0-9,]+(?:\.[0-9]+)?$', t):
            return t.replace(",", "")
        return re.sub(r'[\s:：>▲▼⋮]+$', '', t)

    # 情形 1：整行呈完全成对重复 [A, A, B, B, C, C, ...]（切片未去重典型特征）
    if len(tokens) >= 2 and len(tokens) % 2 == 0:
        if all(_tok_key(tokens[i]) == _tok_key(tokens[i + 1]) for i in range(0, len(tokens), 2)):
            return " ".join(tokens[i] for i in range(0, len(tokens), 2))

    # 情形 2：半行重复 [A, B, C, A, B, C]
    if len(tokens) >= 4 and len(tokens) % 2 == 0:
        half = len(tokens) // 2
        if all(_tok_key(tokens[i]) == _tok_key(tokens[i + half]) for i in range(half)):
            return " ".join(tokens[:half])

    # 情形 3：连续重复的非数字 token（如 '基金 基金'、'昨日收益 昨日收益'）或前有重复标签伴随的重复数字
    out: List[str] = []
    has_non_num_dup = False
    i = 0
    while i < len(tokens):
        cur = tokens[i]
        cur_k = _tok_key(cur)
        is_num = bool(re.match(r'^[+-]?[0-9]+(?:\.[0-9]+)?$', cur_k))
        if i + 1 < len(tokens) and _tok_key(tokens[i + 1]) == cur_k:
            if not is_num:
                has_non_num_dup = True
                out.append(cur)
                i += 2
                continue
            elif has_non_num_dup:
                # 同一行已出现重复中文标签（如 '基金 基金 12,345.67 12,345.67'），紧跟的成对数字也折叠
                out.append(cur)
                i += 2
                continue
        out.append(cur)
        i += 1
    return " ".join(out)


# =====================================================================
# 智能文本粘贴解析引擎 (parse_smart_text_holdings)
# =====================================================================

def _extract_signed_numbers(text: str) -> List[float]:
    s = normalize_ocr_number_str(text)
    nums = re.findall(r'([+-]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)', s)
    out: List[float] = []
    for n in nums:
        try:
            out.append(float(n.replace(",", "")))
        except Exception:
            pass
    return out


def _build_holding_item(
    fund_code: str,
    fund_name: str,
    share_class: str,
    amount: float,
    shares: float,
    floating_pnl: float,
    current_nav: float,
    h_days: int,
    cleaned_line: str,
    explicit_cost_nav: Optional[float] = None,
    explicit_pnl_pct: Optional[float] = None,
    yesterday_pnl: Optional[float] = None,
    match_info: Optional[Dict[str, Any]] = None,
    in_transit: bool = False,
    status_tag: Optional[str] = None,
    holding_days_estimated: bool = False,
) -> Dict[str, Any]:
    if amount > 0 and shares <= 0:
        shares = round(amount / current_nav, 4) if current_nav > 0 else round(amount, 4)
    elif shares > 0 and amount <= 0:
        amount = round(shares * current_nav, 2)
    elif amount <= 0 and shares <= 0:
        amount = 10000.0
        shares = round(amount / current_nav, 4) if current_nav > 0 else 10000.0

    market_value = round(amount, 2)

    if explicit_cost_nav and explicit_cost_nav > 0:
        cost_price = explicit_cost_nav
        cost_basis = round(shares * cost_price, 2)
        floating_pnl = round(market_value - cost_basis, 2)
        pnl_pct = round((market_value / cost_basis - 1.0) * 100.0, 2) if cost_basis > 0 else 0.0
    elif explicit_pnl_pct is not None and abs(floating_pnl) < 1e-4:
        pnl_pct = explicit_pnl_pct
        cost_price = (
            round(current_nav / (1.0 + pnl_pct / 100.0), 4)
            if (1.0 + pnl_pct / 100.0) > 0
            else current_nav
        )
        cost_basis = round(shares * cost_price, 2)
        floating_pnl = round(market_value - cost_basis, 2)
    else:
        cost_basis = round(max(0.01, market_value - floating_pnl), 2)
        cost_price = round(cost_basis / shares, 4) if shares > 0 else current_nav
        pnl_pct = round((market_value / cost_basis - 1.0) * 100.0, 2) if cost_basis > 0 else 0.0

    if h_days < 7:
        h_tag = "<7d"
    elif h_days < 30:
        h_tag = "7-29d"
    else:
        h_tag = ">=30d"

    y_ret: Optional[float] = None
    if yesterday_pnl is not None and (market_value - yesterday_pnl) > 0.01:
        y_ret = round(yesterday_pnl / (market_value - yesterday_pnl), 4)

    mi = match_info or {}
    match_score = round(float(mi.get("score", 1.0)), 4)
    is_questionable = bool(mi.get("is_questionable", match_score < 0.78))
    candidates = list(mi.get("candidates") or [
        {"fund_code": fund_code, "fund_name": fund_name, "share_class": share_class, "score": match_score}
    ])

    item: Dict[str, Any] = {
        "fund_code": fund_code,
        "fund_name": fund_name,
        "raw_name": str(mi.get("raw_name") or fund_name),
        "share_class": share_class,
        "amount": market_value,
        "shares": shares,
        "cost_nav": cost_price,
        "current_nav": current_nav,
        "market_value": market_value,
        "cost_price": cost_price,
        "cost_basis": cost_basis,
        "pnl": round(floating_pnl, 2),
        "floating_pnl": round(floating_pnl, 2),
        "floating_pnl_pct": pnl_pct,
        "yesterday_pnl": round(float(yesterday_pnl), 2) if yesterday_pnl is not None else 0.0,
        "yesterday_return": y_ret,
        "match_score": match_score,
        "is_questionable": is_questionable,
        "candidates": candidates[:3],
        "cross_check_verified": bool(mi.get("cross_check_verified", False)),
        "holding_days": h_days,
        "holding_days_estimated": holding_days_estimated,
        "holding_tag": h_tag,
        "dividend_method": "cash" if share_class == "A" else "reinvest",
        "in_transit": bool(in_transit),
        "status_tag": status_tag,
        "raw_line": cleaned_line,
    }
    return item


def _parse_single_holding_block(
    cleaned_line: str,
    idx_obj: _FundCatalogIndex,
) -> Optional[Dict[str, Any]]:
    """解析单个基金文本块（不含联网拉净值，净值统一批量回填）。"""
    if not cleaned_line or _is_non_fund_or_summary_line(cleaned_line):
        return None

    cleaned_line = normalize_ocr_number_str(cleaned_line)

    # 检测状态徽标
    in_transit = False
    status_tag: Optional[str] = None
    if re.search(r'(?:^|\s)转出中(?:\s|$)', cleaned_line):
        in_transit = True
        status_tag = "转出中"
    elif re.search(r'(?:^|\s)在途(?:\s|$)', cleaned_line):
        in_transit = True
        status_tag = "在途"

    # ── 先提取昨日收益（兼容“昨日收益 +12.34”、“昨日盈亏 -88.88”、“日收益 +5.0”及招行主账户两行卡） ──
    yesterday_pnl: Optional[float] = None
    cmb_main_mv: Optional[float] = None
    cmb_main_fpnl: Optional[float] = None

    # 招行主账户卡片特征：昨日收益 <y_pnl> <mv> ... 持仓收益 <f_pnl> 持仓金额
    cmb_main_m = re.search(
        r'昨日收益\s*[:：]?\s*([+-]?[0-9,]+(?:\.[0-9]+)?)\s+([0-9,]+(?:\.[0-9]+)?)\s+持仓收益\s*[:：]?\s*([+-]?[0-9,]+(?:\.[0-9]+)?)\s+持仓金额',
        cleaned_line,
    )
    if cmb_main_m:
        try:
            yesterday_pnl = float(cmb_main_m.group(1).replace(",", ""))
            cmb_main_mv = float(cmb_main_m.group(2).replace(",", ""))
            cmb_main_fpnl = float(cmb_main_m.group(3).replace(",", ""))
        except Exception:
            cmb_main_mv = None

    y_label_m = re.search(
        r'(?:昨日收益|昨日盈亏|日收益)\s*[:：]?\s*([+-]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)',
        cleaned_line,
    )
    if y_label_m and yesterday_pnl is None:
        try:
            yesterday_pnl = float(y_label_m.group(1).replace(",", ""))
        except Exception:
            pass

    # 剥离“昨日收益 <val>”防止昨日收益数字干扰基金代码或金额
    remain_line = re.sub(
        r'(?:昨日收益|昨日盈亏|日收益)\s*[:：]?\s*[+-]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?',
        ' ',
        cleaned_line,
    )
    remain_line = re.sub(r'(?:昨日收益|昨日盈亏|日收益)', ' ', remain_line)

    fund_code: Optional[str] = None
    fund_name: Optional[str] = None
    share_class: Optional[str] = None
    match_info: Dict[str, Any] = {}

    # 1. 优先提取 6 位基金代码
    code_match = re.search(r'(?<!\d)(\d{6})(?!\d)', remain_line)
    if code_match:
        fund_code = code_match.group(1)
        match_info = idx_obj.match(fund_code)
        if match_info:
            fund_name = match_info.get("fund_name")
            share_class = match_info.get("share_class")
        remain_line = remain_line.replace(fund_code, " ", 1)
    else:
        # 2. 提取纯净基金名称前缀（剥离数值、金额标签、持有天数、状态标签）
        # 若原始首段（第一个空白前或首个数字前）就是清晰基金名，优先使用它
        title_before_num = re.split(
            r'\s+(?:持仓金额|持有金额|昨日收益|昨日盈亏|日收益|持仓收益|持有收益|累计收益|持有收益率|持仓收益率|金额|市值|资产|收益|盈利|亏损|浮亏|浮盈|成本|现价|锁定\d|在途|转出中|[¥￥]?[+-]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?\s*(?:元|万|份|股)|[¥￥]?[+-]?[0-9]+(?:,[0-9]{3})*\.[0-9]+\b|[¥￥]?[+-]?[0-9]+(?:,[0-9]{3})+\b)',
            cleaned_line,
            maxsplit=1,
        )[0].strip()
        # 去除首段内嵌的 “(持有30天)” 等括号持有期说明
        title_probe = re.sub(r'[\(（](?:锁定|持有|已持|买了)?\s*\d+\s*(?:天|日|个月|年)[\)）]', '', title_before_num).strip()
        title_probe = re.sub(r'\s*(?:在途|转出中|转入中)\s*$', '', title_probe).strip()
        # 若仍混入纯数字金额（如 “华夏科创50C 20000 亏500”），剥离独立空格分隔的金额数字
        title_probe_no_amt = re.sub(r'\s+[+-]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?(?=\s|$)', '', title_probe).strip()
        if len(title_probe_no_amt) >= 3:
            title_probe = title_probe_no_amt
        # 若仍混入金额数字，再做一次剥离
        if not title_probe or len(title_probe) < 3:
            name_probe = re.sub(
                r'(?:持仓金额|持有金额|昨日收益|昨日盈亏|日收益|持仓收益|持有收益|累计收益|持有收益率|持仓收益率)',
                ' ',
                remain_line,
            )
            name_probe = re.sub(
                r'[¥￥]?\s*[+-]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?\s*(?:元|万|份|%)?',
                ' ',
                name_probe,
            )
            title_probe = re.sub(r'\s+', ' ', name_probe).strip()

        if _is_non_fund_or_summary_line(title_probe):
            return None

        match_info = idx_obj.match(title_probe)
        if match_info and match_info.get("score", 0) >= 0.45:
            fund_code = match_info["fund_code"]
            fund_name = match_info["fund_name"]
            share_class = match_info.get("share_class", "A")
            if title_probe and title_probe in remain_line:
                remain_line = remain_line.replace(title_probe, " ", 1)
            if fund_name and fund_name in remain_line:
                remain_line = remain_line.replace(fund_name, " ", 1)
        else:
            # 兜底分词搜索（排除纯数字）
            words = [
                w for w in re.findall(r'[\u4e00-\u9fa5A-Za-z0-9]+', title_probe)
                if not w.isdigit() and len(w) >= 2 and w not in _STOP_EXACT
            ]
            for w in words:
                matches = search_funds_in_catalog(w, limit=1)
                if matches:
                    fund_code = matches[0]["fund_code"]
                    fund_name = matches[0]["fund_name"]
                    share_class = matches[0].get("share_class", "A")
                    match_info = {
                        "fund_code": fund_code,
                        "fund_name": fund_name,
                        "share_class": share_class,
                        "score": 0.55,
                        "is_questionable": True,
                        "candidates": [{
                            "fund_code": fund_code,
                            "fund_name": fund_name,
                            "share_class": share_class,
                            "score": 0.55,
                        }],
                        "raw_name": title_probe,
                    }
                    remain_line = remain_line.replace(w, " ", 1)
                    break

    if not fund_code:
        return None

    combined_pool = {**CORE_STRATEGY_POOL, **EXTENDED_FUND_CATALOG}
    meta = combined_pool.get(fund_code, {})
    if not fund_name:
        fund_name = meta.get("fund_name", f"基金_{fund_code}")
    if not share_class:
        share_class = _extract_share_class(fund_name) or meta.get("share_class", "A")

    # 清理基金名称与指数数字，避免科创50/中证1000/6个月持有等数字污染金额
    if fund_name in remain_line:
        remain_line = remain_line.replace(fund_name, " ")
    for alias_kw in (
        "中证2000", "中证1000", "中证800", "中证500", "沪深300", "中证A500", "A500", "A50",
        "科创100", "科创50", "创业板50", "标普500", "富时100", "富时A50", "日经225",
        "纳斯达克100", "纳指100", "红利低波100", "红利低波50", "央企红利50", "科创创业50",
        "30天持有", "60天持有", "90天持有", "180天持有", "360天持有", "365天持有",
        "1年持有", "2年持有", "3年持有", "6个月持有期", "6个月持有", "3个月持有", "三个月持有", "12个月持有",
        "ETF联接", "ETF", "联接", "A类", "C类", "E类", "在途", "转出中",
    ):
        remain_line = remain_line.replace(alias_kw, " ")

    # ── 持有天数解析 ──
    h_days = 30
    holding_days_estimated = True
    lock_match = re.search(
        r'[\(（]?(?:锁定|持有|已持|持仓|买了|买入|历时)?\s*(\d+)\s*(?:天|日)(?:持有)?[\)）]?',
        remain_line,
    )
    if lock_match:
        h_days = int(lock_match.group(1))
        holding_days_estimated = False
        remain_line = remain_line.replace(lock_match.group(0), " ")
    else:
        m_m = re.search(r'[\(（]?(\d+)\s*(?:个)?月(?:持有期|持有)?[\)）]?', remain_line)
        if m_m:
            h_days = int(m_m.group(1)) * 30
            holding_days_estimated = False
            remain_line = remain_line.replace(m_m.group(0), " ")
        else:
            y_m = re.search(r'[\(（]?(\d+)\s*年(?:持有期|持有)?[\)）]?', remain_line)
            if y_m:
                h_days = int(y_m.group(1)) * 365
                holding_days_estimated = False
                remain_line = remain_line.replace(y_m.group(0), " ")
            elif any(k in cleaned_line for k in ("已持满", "满30天", "免赎回费", "免赎")):
                h_days = 45
                holding_days_estimated = False
            elif any(k in cleaned_line for k in ("刚买", "未满7天", "不满7天", "新买")):
                h_days = 3
                holding_days_estimated = False

    amount = 0.0
    shares = 0.0
    floating_pnl = 0.0
    explicit_cost_nav: Optional[float] = None
    explicit_curr_nav: Optional[float] = None
    explicit_pnl_pct: Optional[float] = None

    # 若命中招行主账户两行卡结构，直接精确赋值
    if cmb_main_mv is not None and cmb_main_mv > 0:
        amount = cmb_main_mv
        floating_pnl = float(cmb_main_fpnl or 0.0)
    else:
        # 检查“万”单位
        wan_match = re.search(r'(\d+(?:\.\d+)?)\s*万', remain_line)
        if wan_match:
            amount = float(wan_match.group(1)) * 10000.0
            remain_line = remain_line.replace(wan_match.group(0), " ")

        # 显式成本 / 现价
        cost_match = re.search(r'(?:成本|买入净值|成本价)[:：\s]*(\d+\.\d+)', remain_line)
        if cost_match:
            explicit_cost_nav = float(cost_match.group(1))
            remain_line = remain_line.replace(cost_match.group(0), " ")

        curr_match = re.search(r'(?:现价|最新净值|当前净值)[:：\s]*(\d+\.\d+)', remain_line)
        if curr_match:
            explicit_curr_nav = float(curr_match.group(1))
            remain_line = remain_line.replace(curr_match.group(0), " ")

        pct_match = re.search(r'([+-]?\d+(?:\.\d+)?)\s*%', remain_line)
        if pct_match:
            explicit_pnl_pct = float(pct_match.group(1))
            remain_line = remain_line.replace(pct_match.group(0), " ")

        # 显式金额标签
        amt_match = re.search(
            r'(?:持仓金额|持有金额|金额|市值|持有资产|资产)[:：\s]*([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)',
            remain_line,
        )
        if amt_match:
            amount = float(amt_match.group(1).replace(",", ""))
            remain_line = remain_line.replace(amt_match.group(0), " ")

        # 显式浮盈亏标签
        loss_match = re.search(
            r'(?:亏损(?!率)|浮亏|亏|损|跌)[:：\s]*([+-]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)',
            remain_line,
        )
        if loss_match:
            floating_pnl = -abs(float(loss_match.group(1).replace(",", "")))
            remain_line = remain_line.replace(loss_match.group(0), " ")
        else:
            gain_match = re.search(
                r'(?:持仓收益(?!率)|持有收益(?!率)|累计收益(?!率)|收益(?!率)|盈利(?!率)|浮盈|赚|盈|涨)[:：\s]*([+-]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)',
                remain_line,
            )
            if gain_match:
                floating_pnl = float(gain_match.group(1).replace(",", ""))
                remain_line = remain_line.replace(gain_match.group(0), " ")

        # 招行专户 / 支付宝三联卡：“值在前、标签在后” [持仓金额, 昨日收益, 持仓收益] + 持仓金额 昨日收益 持仓收益
        if (
            amount <= 0
            and abs(floating_pnl) < 1e-4
            and any(lb in cleaned_line for lb in ("持仓金额", "持有金额", "持仓收益", "持有收益"))
        ):
            parsed_tri = _extract_signed_numbers(remain_line)
            if len(parsed_tri) >= 3 and parsed_tri[0] > 0:
                amount = parsed_tri[0]
                if yesterday_pnl is None:
                    yesterday_pnl = parsed_tri[1]
                floating_pnl = parsed_tri[2]
            elif len(parsed_tri) == 2 and parsed_tri[0] > 0:
                amount = parsed_tri[0]
                floating_pnl = parsed_tri[1]

        # 份额
        shares_match = re.search(r'([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)\s*(?:份|股)', remain_line)
        if shares_match:
            shares = float(shares_match.group(1).replace(",", ""))
            remain_line = remain_line.replace(shares_match.group(0), " ")

        # 带“元”或“¥”的金额
        if amount <= 0:
            yuan_match = re.search(r'(?:¥|￥)?\s*([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)\s*元', remain_line)
            if yuan_match:
                amount = float(yuan_match.group(1).replace(",", ""))
                remain_line = remain_line.replace(yuan_match.group(0), " ")

        # 兜底取首个正数（保留百元以下尾仓）
        if amount <= 0:
            for val in _extract_signed_numbers(remain_line):
                if val > 0:
                    amount = val
                    break

    return {
        "fund_code": fund_code,
        "fund_name": fund_name,
        "share_class": share_class,
        "amount": amount,
        "shares": shares,
        "floating_pnl": floating_pnl,
        "explicit_cost_nav": explicit_cost_nav,
        "explicit_curr_nav": explicit_curr_nav,
        "explicit_pnl_pct": explicit_pnl_pct,
        "yesterday_pnl": yesterday_pnl,
        "h_days": h_days,
        "holding_days_estimated": holding_days_estimated,
        "match_info": match_info,
        "in_transit": in_transit,
        "status_tag": status_tag,
        "cleaned_line": cleaned_line,
    }


def _line_is_fund_header_cached(line: str, idx_obj: _FundCatalogIndex, cache: Dict[str, bool]) -> bool:
    """带单次解析内缓存的基金标题行判断，避免块聚合循环重复触发全表扫描。"""
    if line in cache:
        return cache[line]
    s = collapse_duplicate_line_tokens(line)
    if not s or _is_non_fund_or_summary_line(s):
        cache[line] = False
        return False
    if re.search(r'(?<!\d)\d{6}(?!\d)', s):
        cache[line] = True
        return True
    head_only = re.sub(
        r'[¥￥]?\s*[+-]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?\s*(?:元|万|份|%)?.*$',
        '',
        s,
    ).strip()
    clean_s = re.sub(r'[\s\(\)（）:：¥￥元,，▲▼<>⋮>]+', '', head_only or s)
    if not clean_s or clean_s in _STOP_EXACT or len(clean_s) < 4:
        cache[line] = False
        return False
    if re.match(r'^[+-]?\d+(?:\.\d+)?%?$', clean_s):
        cache[line] = False
        return False
    if any(w in clean_s for w in _FUND_TITLE_KEYWORDS):
        cache[line] = True
        return True
    m = idx_obj.match(clean_s)
    ok = bool(m and m.get("score", 0) >= 0.62)
    cache[line] = ok
    return ok


def parse_smart_text_holdings(text: str, catalog_df: Optional[pd.DataFrame] = None) -> List[Dict[str, Any]]:
    """
    智能文本粘贴一键识别引擎 (Smart Text Holdings Parser)
    支持单行粘贴、支付宝/招行多行卡片粘贴、千分位、负收益、持有天数与昨日收益提取。
    """
    if not text or not str(text).strip():
        return []

    raw_text = str(text).strip()
    if "\n" in raw_text:
        raw_lines = [collapse_duplicate_line_tokens(l.strip()) for l in raw_text.splitlines() if l.strip()]
    elif "；" in raw_text:
        raw_lines = [collapse_duplicate_line_tokens(l.strip()) for l in raw_text.split("；") if l.strip()]
    elif ";" in raw_text:
        raw_lines = [collapse_duplicate_line_tokens(l.strip()) for l in raw_text.split(";") if l.strip()]
    else:
        raw_lines = [collapse_duplicate_line_tokens(raw_text)]

    idx_obj = _get_catalog_index()
    header_cache: Dict[str, bool] = {}

    def _line_has_val(s: str) -> bool:
        rem = re.sub(r'(?<!\d)\d{6}(?!\d)', '', s)
        return bool(re.search(r'\d+', rem))

    aggregated_blocks: List[str] = []
    cur_blk: List[str] = []
    cur_has_id = False
    cur_has_val = False

    def _is_hard_section_barrier(s: str) -> bool:
        """仅拦截明确的分组汇总/非公募账户头（绝不拦截属于基金卡片的纯数字行或持仓金额/收益标签行）。"""
        st = normalize_ocr_number_str(s.strip())
        if not st:
            return True
        for pat in _NON_FUND_LINE_PATTERNS:
            if pat.search(st):
                return True
        clean_head = re.sub(r'[\s\(\)（）:：¥￥元,，▲▼<>⋮>]+', '', st)
        clean_no_mgr = re.sub(r'管理$', '', clean_head)
        if clean_no_mgr in {
            "AI辅助投资", "专项账户", "账户总览", "我的资产", "定投计划",
            "转入转出", "历史记录", "资产轨迹", "招行黄金账户", "黄金账户",
            "活期存款", "定期存款", "稳健投资专户", "激进投资专户", "海外投资专户",
            "普通基金主账户", "什么是专项账户", "单位万元",
        }:
            return True
        return False

    for l in raw_lines:
        if not l:
            continue
        # 若遇到明确的非公募/总计/账户分区头，先封口当前块并跳过该行
        if _is_hard_section_barrier(l):
            if cur_blk and cur_has_id and cur_has_val:
                aggregated_blocks.append(" ".join(cur_blk))
                cur_blk = []
                cur_has_id = False
                cur_has_val = False
            continue

        l_has_id = _line_is_fund_header_cached(l, idx_obj, header_cache)
        l_has_val = _line_has_val(l)

        if not cur_blk:
            if l_has_id:
                cur_blk = [l]
                cur_has_id = True
                cur_has_val = l_has_val
            continue

        if cur_has_id and cur_has_val and l_has_id:
            aggregated_blocks.append(" ".join(cur_blk))
            cur_blk = [l]
            cur_has_id = True
            cur_has_val = l_has_val
        elif not cur_has_id and l_has_id:
            cur_blk = [l]
            cur_has_id = True
            cur_has_val = l_has_val
        elif l_has_id and not l_has_val and cur_has_id and not cur_has_val:
            if any(re.search(r'(?<!\d)\d{6}(?!\d)', x) for x in cur_blk) and re.search(r'(?<!\d)\d{6}(?!\d)', l):
                aggregated_blocks.append(" ".join(cur_blk))
                cur_blk = [l]
                cur_has_id = True
                cur_has_val = l_has_val
            else:
                cur_blk.append(l)
                cur_has_val = cur_has_val or l_has_val
        else:
            cur_blk.append(l)
            cur_has_id = cur_has_id or l_has_id
            cur_has_val = cur_has_val or l_has_val

    if cur_blk and cur_has_id:
        aggregated_blocks.append(" ".join(cur_blk))

    raw_parsed: List[Dict[str, Any]] = []
    for blk in aggregated_blocks:
        p = _parse_single_holding_block(blk, idx_obj)
        if p is not None:
            raw_parsed.append(p)

    if not raw_parsed:
        return []

    # 批量并发拉取所需净值（仅对未提供 explicit_curr_nav 的标的）
    need_nav_codes = [
        p["fund_code"] for p in raw_parsed if not (p["explicit_curr_nav"] and p["explicit_curr_nav"] > 0)
    ]
    nav_map = _batch_fetch_navs(need_nav_codes)

    parsed_results: List[Dict[str, Any]] = []
    for p in raw_parsed:
        cur_nav = (
            float(p["explicit_curr_nav"])
            if (p["explicit_curr_nav"] and p["explicit_curr_nav"] > 0)
            else nav_map.get(p["fund_code"], 1.0)
        )
        item = _build_holding_item(
            fund_code=p["fund_code"],
            fund_name=p["fund_name"],
            share_class=p["share_class"],
            amount=p["amount"],
            shares=p["shares"],
            floating_pnl=p["floating_pnl"],
            current_nav=cur_nav,
            h_days=p["h_days"],
            cleaned_line=p["cleaned_line"],
            explicit_cost_nav=p["explicit_cost_nav"],
            explicit_pnl_pct=p["explicit_pnl_pct"],
            yesterday_pnl=p["yesterday_pnl"],
            match_info=p["match_info"],
            in_transit=p["in_transit"],
            status_tag=p["status_tag"],
            holding_days_estimated=p["holding_days_estimated"],
        )
        parsed_results.append(item)

    # 文本粘贴去重：同 code 且原始名相似/确为重复粘贴行时去重；不同基金绝不静默吞单
    clean_dedup_results: List[Dict[str, Any]] = []
    seen_by_code: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for item in parsed_results:
        fc = item.get("fund_code")
        if not fc:
            continue
        existing_list = seen_by_code.get(fc)
        if not existing_list:
            seen_by_code[fc].append(item)
            clean_dedup_results.append(item)
        else:
            # 判断是否为同一基金的重复行（精确代码输入或原始名称高度一致）
            cur_rn = _normalize_fund_name(item.get("raw_name", ""))
            is_true_dup = False
            for prev in existing_list:
                prev_rn = _normalize_fund_name(prev.get("raw_name", ""))
                if cur_rn == prev_rn or difflib.SequenceMatcher(None, cur_rn, prev_rn).ratio() >= 0.75:
                    is_true_dup = True
                    break
            if not is_true_dup:
                # 罕见的低置信度误撞码：绝不静默吞单，双方均显式标 is_questionable
                item["is_questionable"] = True
                for prev in existing_list:
                    prev["is_questionable"] = True
                seen_by_code[fc].append(item)
                clean_dedup_results.append(item)

    return clean_dedup_results


parse_batch_fund_text_input = parse_smart_text_holdings


# =====================================================================
# 长截图自适应无损横向切片算法
# =====================================================================

def slice_long_screenshot_for_ocr(
    image_bytes: bytes,
    target_height: int = 1000,
    overlap: int = 150,
) -> List[Tuple[Any, int]]:
    """
    手机持仓长截图自适应无损横向切片算法：
    - 保持原始图片 100% 原始宽度不压缩；
    - 纵向按 target_height (默认 1000px)、上下重叠 overlap (默认 150px) 自动切分子图；
    - 返回 [(slice_image_PIL, y_offset), ...]
    """
    from PIL import Image

    if not image_bytes:
        return []

    try:
        img = Image.open(io.BytesIO(image_bytes))
    except Exception:
        return []

    if img.mode != "RGB":
        img = img.convert("RGB")

    w, h = img.size
    if h <= target_height:
        return [(img, 0)]

    step = target_height - overlap
    if step <= 0:
        step = max(1, target_height // 2)

    slices: List[Tuple[Any, int]] = []
    cur_y = 0
    while cur_y < h:
        end_y = min(cur_y + target_height, h)
        cropped = img.crop((0, cur_y, w, end_y))
        slices.append((cropped, cur_y))
        if end_y >= h:
            break
        cur_y += step

    return slices


# =====================================================================
# 进程级 RapidOCR 引擎池（免重复加载模型，兼容单测 patch）
# =====================================================================

_OCR_POOL_LOCK = threading.Lock()
_OCR_ENGINE_POOL: List[Tuple[Any, threading.Lock]] = []
_REAL_RAPIDOCR_CLS: Any = None


def _get_rapidocr_engines(pool_size: int = 1) -> Tuple[List[Tuple[Any, threading.Lock]], bool]:
    """
    获取 (RapidOCR实例, 专属推理锁) 列表。
    返回 (engines, is_mocked)：
    - 若单测 patch 了 rapidocr_onnxruntime.RapidOCR，直接调用被 patch 的构造函数；
    - 生产环境按需复用进程级缓存的 RapidOCR(use_cls=False) 实例池，线程安全且免重复加载模型。
    """
    global _REAL_RAPIDOCR_CLS
    try:
        import rapidocr_onnxruntime as _ro
        cls = _ro.RapidOCR
    except ImportError as exc:
        raise RuntimeError(
            "当前本机 Python 环境缺少离线 OCR 组件 rapidocr-onnxruntime，请先安装或改用「粘贴文本」导入"
        ) from exc

    is_mocked = not (isinstance(cls, type) and getattr(cls, "__module__", "").startswith("rapidocr_onnxruntime"))
    if is_mocked:
        return [(cls(), threading.Lock())], True

    if _REAL_RAPIDOCR_CLS is None:
        _REAL_RAPIDOCR_CLS = cls
    elif cls is not _REAL_RAPIDOCR_CLS:
        return [(cls(), threading.Lock())], True

    need = max(1, min(pool_size, 6))
    with _OCR_POOL_LOCK:
        while len(_OCR_ENGINE_POOL) < need:
            eng = cls(use_cls=False, intra_op_num_threads=2, inter_op_num_threads=1)
            _OCR_ENGINE_POOL.append((eng, threading.Lock()))
        return list(_OCR_ENGINE_POOL[:need]), False


def _run_rapidocr_on_slices(
    slices: Sequence[Tuple[Any, int]],
    overlap: int = 150,
) -> List[Dict[str, Any]]:
    """对切片执行 RapidOCR（生产环境自动多实例并行 + 高宽屏自适应提速 + 坐标等比还原），输出带边缘距离信息的框列表。"""
    if not slices:
        return []

    n_slices = len(slices)
    engines, is_mocked = _get_rapidocr_engines(pool_size=min(6, n_slices))

    def _infer_one(task: Tuple[int, Any, int]) -> List[Dict[str, Any]]:
        s_idx, slice_img, y_offset = task
        engine, eng_lock = engines[s_idx % len(engines)]
        is_first = (s_idx == 0)
        is_last = (s_idx == n_slices - 1)
        scale = 1.0
        try:
            orig_w, orig_h = slice_img.size
            slice_h = float(orig_h)
            infer_img = slice_img
            # 对超宽手机高清图（如 1080px / 1440px）等比缩至 720px 送入 DBNet+CRNN，
            # 汉字高度仍保持 ~28px（贴近 CRNN 32px 标准输入），大幅提速且等比还原原始像素坐标
            if not is_mocked and orig_w > 760 and hasattr(slice_img, "resize"):
                from PIL import Image
                scale = 720.0 / float(orig_w)
                new_h = max(32, int(round(orig_h * scale)))
                infer_img = slice_img.resize((720, new_h), Image.BILINEAR)
        except Exception:
            slice_h = 1000.0
            infer_img = slice_img

        try:
            np_img = np.array(infer_img)
            with eng_lock:
                if is_mocked:
                    ocr_res, _ = engine(np_img)
                else:
                    ocr_res, _ = engine(np_img, use_cls=False)
        except TypeError:
            with eng_lock:
                ocr_res, _ = engine(np.array(infer_img))
        except Exception:
            return []

        if not ocr_res:
            return []

        inv_scale = 1.0 / scale
        out: List[Dict[str, Any]] = []
        for box, text, conf in ocr_res:
            t = str(text).strip()
            if not t:
                continue
            xs = [float(p[0]) * inv_scale for p in box]
            ys = [float(p[1]) * inv_scale for p in box]
            lx1, lx2 = min(xs), max(xs)
            ly1, ly2 = min(ys), max(ys)
            top_m = 999.0 if is_first else ly1
            bot_m = 999.0 if is_last else max(0.0, slice_h - ly2)
            out.append({
                "x1": lx1,
                "y1": ly1 + y_offset,
                "x2": lx2,
                "y2": ly2 + y_offset,
                "text": t,
                "conf": float(conf),
                "slice_idx": s_idx,
                "edge_margin": min(top_m, bot_m),
            })
        return out

    tasks = [(i, sl_img, y_off) for i, (sl_img, y_off) in enumerate(slices)]
    all_boxes: List[Dict[str, Any]] = []

    if not is_mocked and len(engines) > 1 and n_slices > 1:
        with ThreadPoolExecutor(max_workers=len(engines)) as ex:
            for chunk in ex.map(_infer_one, tasks):
                all_boxes.extend(chunk)
    else:
        for task in tasks:
            all_boxes.extend(_infer_one(task))

    return deduplicate_ocr_boxes(all_boxes, overlap_px=float(overlap))


# =====================================================================
# 视觉行聚类 + 账户上下文提取 + 精准持仓结构解析
# =====================================================================

@dataclass
class _VisualRow:
    y1: float
    y2: float
    yc: float
    boxes: List[Dict[str, Any]]
    text: str
    avg_conf: float


def _group_boxes_into_visual_rows(boxes: Sequence[Dict[str, Any]]) -> List[_VisualRow]:
    """将去重后的 OCR 文本框按纵向中心对齐为从上到下、从左到右的视觉行。"""
    if not boxes:
        return []
    ordered = sorted(boxes, key=lambda b: (0.5 * (b["y1"] + b["y2"]), b["x1"]))
    raw_rows: List[Tuple[float, List[Dict[str, Any]]]] = []
    for b in ordered:
        yc = 0.5 * (b["y1"] + b["y2"])
        bh = max(12.0, b["y2"] - b["y1"])
        if raw_rows:
            prev_yc, prev_boxes = raw_rows[-1]
            prev_h = max(12.0, sum(pb["y2"] - pb["y1"] for pb in prev_boxes) / len(prev_boxes))
            tol = max(20.0, 0.55 * max(bh, prev_h))
            if abs(yc - prev_yc) <= tol:
                prev_boxes.append(b)
                new_yc = sum(0.5 * (pb["y1"] + pb["y2"]) for pb in prev_boxes) / len(prev_boxes)
                raw_rows[-1] = (new_yc, prev_boxes)
                continue
        raw_rows.append((yc, [b]))

    visual_rows: List[_VisualRow] = []
    for r_yc, r_boxes in raw_rows:
        r_boxes.sort(key=lambda b: b["x1"])
        joined = " ".join(str(b["text"]).strip() for b in r_boxes if str(b["text"]).strip())
        collapsed = collapse_duplicate_line_tokens(joined)
        if not collapsed:
            continue
        visual_rows.append(
            _VisualRow(
                y1=min(b["y1"] for b in r_boxes),
                y2=max(b["y2"] for b in r_boxes),
                yc=r_yc,
                boxes=r_boxes,
                text=collapsed,
                avg_conf=sum(float(b["conf"]) for b in r_boxes) / max(len(r_boxes), 1),
            )
        )
    return visual_rows


def _extract_account_context_and_slice_fund_rows(
    rows: Sequence[_VisualRow],
) -> Tuple[Optional[str], Optional[float], Optional[float], List[str], List[_VisualRow]]:
    """
    从视觉行中提取：
    - account_name（账户头：普通基金主账户 / 稳健投资专户 / 激进投资专户 / 海外投资专户 / AI辅助投资等）
    - declared_total_mv（截图声明的基金总额）
    - declared_cash（活期存款余额）
    - in_transit_notes（交易进行中 / 另转入中 / 份额转出提示等）
    - fund_rows（剔除顶部总览/图表与底部非公募黄金/专项折叠区后的纯净基金区域行）
    """
    account_name: Optional[str] = None
    declared_total_mv: Optional[float] = None
    declared_total_assets: Optional[float] = None
    declared_cash: Optional[float] = None
    in_transit_notes: List[str] = []

    def _add_note(note: str) -> None:
        n = re.sub(r'\s+', ' ', str(note or "")).strip()
        n = re.sub(r'^[）\)\]>·•]+\s*', '', n)
        n = re.sub(r'\s*[>▲▼]+$', '', n).strip()
        if n and n not in in_transit_notes:
            in_transit_notes.append(n)

    # 1. 顶部扫描账户名称（前 8 行或 y <= 300）
    for r in rows[:8]:
        if r.y1 > 320 and account_name:
            break
        txt = r.text.strip()
        # 跳过状态栏时间/网速/未读角标
        if re.match(r'^\d{1,2}:\d{2}\b', txt) or re.match(r'^[\d\sB/sKkMm%]+$', txt):
            continue
        # 去除右上角 “管理” 与消息角标 “99” / “99+”（使用前瞻避免吞掉相邻分隔空格）
        cand = re.sub(r'(?:^|\s)(?:管理|99\+?|99)(?=\s|$)', '', txt).strip()
        cand = re.sub(r'[\s>⋮▲▼]+$', '', cand).strip()
        if not cand or cand in _ACCOUNT_TITLE_BLOCKLIST:
            continue
        if re.search(r'总资产|昨日收益|累计收益|今年收益|持仓收益|基金\s+[0-9,]', cand):
            continue
        if cand in ("账户总览", "基金总览", "我的基金", "基金持仓"):
            account_name = "普通基金主账户"
            break
        # 招行专户或自定义账户标题（如 稳健投资专户 / 激进投资专户 / 海外投资专户 / AI辅助投资）
        if 2 <= len(cand) <= 24 and re.search(r'[\u4e00-\u9fff]', cand):
            # 确认不是具体基金名（具体基金名通常含混合/债券/ETF/指数/联接/A/C）
            if not any(k in cand for k in ("ETF", "联接", "混合", "债券", "指数", "发起式", "股票", "QDII", "FOF", "LOF")):
                account_name = cand
                break

    # 2. 扫描全图上下文指标、基金区起止边界、在途/转出提示
    fund_section_start_idx: Optional[int] = None
    fund_section_end_idx: int = len(rows)

    i = 0
    n = len(rows)
    while i < n:
        txt = normalize_ocr_number_str(rows[i].text.strip())

        # 总资产(元) + 下一行金额
        if re.match(r'^总资产(?:[\(（]元[\)）])?$', txt):
            if i + 1 < n:
                nums_next = _extract_signed_numbers(rows[i + 1].text)
                if nums_next and nums_next[0] >= 0:
                    declared_total_assets = round(nums_next[0], 2)
        elif re.match(r'^总资产(?:[\(（]元[\)）])?\s*[:：]?\s*([0-9,]+(?:\.[0-9]+)?)', txt):
            m_ta = re.match(r'^总资产(?:[\(（]元[\)）])?\s*[:：]?\s*([0-9,]+(?:\.[0-9]+)?)', txt)
            if m_ta:
                declared_total_assets = round(float(m_ta.group(1).replace(",", "")), 2)

        # 活期存款
        m_cash = re.match(r'^活期存款[▲▼>⋮]?\s*[:：]?\s*([0-9,]+(?:\.[0-9]+)?)', txt)
        if m_cash:
            declared_cash = round(float(m_cash.group(1).replace(",", "")), 2)
        elif txt in ("活期存款", "活期存款▲", "活期存款▼") and i + 1 < n:
            nums_next = _extract_signed_numbers(rows[i + 1].text)
            if nums_next and nums_next[0] >= 0:
                declared_cash = round(nums_next[0], 2)

        # 基金总额分组头：“基金 12,345.67 >” / “基金▲ 12,345.67 >” / “基金 50,000.00”
        m_fund_hdr = re.match(
            r'^(?:基金|基金资产|基金总额|持有基金)[▲▼>⋮]?\s*[:：]?\s*[¥￥]?\s*([0-9,]+(?:\.[0-9]+)?)\s*[>▲▼:：⋮]?$',
            txt,
        )
        if m_fund_hdr and declared_total_mv is None:
            declared_total_mv = round(float(m_fund_hdr.group(1).replace(",", "")), 2)
            fund_section_start_idx = i + 1

        # 在途 / 跨户转入 / 份额转出说明
        if re.search(r'当前有\s*\d+\s*笔交易进行中', txt):
            _add_note(txt)
        elif re.search(r'另转入中', txt):
            _add_note(txt)
        elif re.search(r'该产品有\s*[0-9,.]+\s*份额.*转出', txt):
            note_txt = txt
            # 合并紧随其后的折行续文（如 “号9999）示例专户”）
            if i + 1 < n and re.search(r'^号\d{4}|专户$|账户$', rows[i + 1].text.strip()):
                note_txt = note_txt + rows[i + 1].text.strip()
            _add_note(note_txt)

        # 检测基金列表之后的非公募分区终止线（黄金 / 招行黄金账户 / 专项账户 / 查看操作指引）
        if fund_section_start_idx is not None and i >= fund_section_start_idx:
            if (
                re.match(r'^黄金[▲▼>⋮]?\s*[:：]?\s*[0-9,]+(?:\.[0-9]+)?\s*[>▲▼]?$', txt)
                or re.search(r'招行黄金账户|黄金账户|专项账户|什么是专项账户|查看操作指引|了解如何使用专项账户', txt)
                or re.match(r'^(?:定期存款|理财|朝朝宝|贵金属)[▲▼>⋮]?\s+[0-9,]+(?:\.[0-9]+)?', txt)
            ):
                fund_section_end_idx = min(fund_section_end_idx, i)

        i += 1

    # 若无显式 “基金 <总额>” 头，但存在总资产与活期存款，则推算基金总额
    if declared_total_mv is None and declared_total_assets is not None:
        declared_total_mv = round(max(0.0, declared_total_assets - float(declared_cash or 0.0)), 2)

    if fund_section_start_idx is not None:
        fund_rows = list(rows[fund_section_start_idx:fund_section_end_idx])
    else:
        # 无显式 “基金” 分区头（如支付宝/天天基金/单图截取）：过滤底部非公募分隔与明显顶部汇总行
        fund_rows = []
        for r in rows:
            txt = normalize_ocr_number_str(r.text.strip())
            if re.search(r'招行黄金账户|黄金账户|专项账户|什么是专项账户|查看操作指引', txt):
                break
            fund_rows.append(r)

    return account_name, declared_total_mv, declared_cash, in_transit_notes, fund_rows


def _parse_fund_rows_structured(
    fund_rows: Sequence[_VisualRow],
    idx_obj: _FundCatalogIndex,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    基于结构化视觉行直接组装基金卡片并精准提取持仓金额、昨日收益、持仓收益与在途状态。
    同时完美兼容：
    1) 招行普通主账户两行卡（Row1: 昨日收益 y_pnl mv; Row2: 持仓收益 f_pnl 持仓金额）
    2) 招行专户/支付宝三联卡（Row1: mv y_pnl f_pnl; Row2: 持仓金额 昨日收益 持仓收益）
    3) 通用单行/多行混合文本卡
    """
    header_cache: Dict[str, bool] = {}
    blocks: List[List[_VisualRow]] = []
    cur: List[_VisualRow] = []
    extra_notes: List[str] = []

    def _is_metric_or_label_row(txt: str) -> bool:
        t = normalize_ocr_number_str(txt).strip()
        # 纯数字行（三联卡数值行，含 1~3 个带正负号数字）
        if re.match(r'^(?:[+-]?[0-9,]+(?:\.[0-9]+)?\s*){1,4}$', t):
            return True
        # 含核心指标标签的行（持仓金额 / 昨日收益 / 持仓收益 / 持有金额 / 持有收益）
        if re.search(r'^(?:持仓金额|持有金额|昨日收益|昨日盈亏|日收益|持仓收益|持有收益|累计收益)', t):
            return True
        if all(tok in ("持仓金额", "持有金额", "昨日收益", "昨日盈亏", "持仓收益", "持有收益") for tok in t.split()):
            return True
        return False

    for r in fund_rows:
        txt = normalize_ocr_number_str(r.text.strip())
        if not txt:
            continue

        # 跳过卡片下方附带的转出提示行（已由上下文捕获，切勿污染数值）
        if re.search(r'该产品有\s*[0-9,.]+\s*份额|即将转出至|^号\d{4}.*(?:专户|账户)', txt):
            continue

        # 跳过非基金汇总/图表/UI行
        if _is_non_fund_or_summary_line(txt) and not _is_metric_or_label_row(txt):
            continue

        is_metric = _is_metric_or_label_row(txt)
        is_hdr = (not is_metric) and _line_is_fund_header_cached(txt, idx_obj, header_cache)

        if is_hdr:
            if cur:
                blocks.append(cur)
            cur = [r]
        elif cur:
            cur.append(r)

    if cur:
        blocks.append(cur)

    raw_parsed: List[Dict[str, Any]] = []
    for blk in blocks:
        title_row = blk[0]
        title_txt = normalize_ocr_number_str(title_row.text.strip())
        body_rows = blk[1:]
        body_texts = [normalize_ocr_number_str(br.text.strip()) for br in body_rows]

        # 判定在途/转出中状态
        in_transit = False
        status_tag: Optional[str] = None
        if re.search(r'(?:^|\s)转出中(?:\s|$)', title_txt):
            in_transit = True
            status_tag = "转出中"
        elif re.search(r'(?:^|\s)在途(?:\s|$)', title_txt):
            in_transit = True
            status_tag = "在途"

        # 若为单行自包含（如测试 mock 的 "005561 创金合信红利低波 50000元"），直接走统一单块解析
        if not body_rows:
            p = _parse_single_holding_block(title_txt, idx_obj)
            if p is not None:
                raw_parsed.append(p)
            continue

        # 标题行可能含基金名 + 徽标，剥离徽标匹配目录
        clean_title = re.sub(r'\s*(?:在途|转出中|转入中|确认中)\s*$', '', title_txt).strip()
        if _is_non_fund_or_summary_line(clean_title):
            continue

        # 先从 body_rows 精确解析三元组 (mv, yesterday_pnl, floating_pnl)
        mv_val: Optional[float] = None
        y_pnl: Optional[float] = None
        f_pnl: Optional[float] = None

        # Pattern A: 招行主账户两行卡
        #   Row A1: 昨日收益 <y_pnl> <mv>
        #   Row A2: 持仓收益 <f_pnl> 持仓金额
        for bt in body_texts:
            m_a1 = re.match(r'^昨日收益\s*[:：]?\s*([+-]?[0-9,]+(?:\.[0-9]+)?)\s+([0-9,]+(?:\.[0-9]+)?)$', bt)
            if m_a1:
                y_pnl = float(m_a1.group(1).replace(",", ""))
                mv_val = float(m_a1.group(2).replace(",", ""))
                continue
            m_a2 = re.match(r'^持仓收益\s*[:：]?\s*([+-]?[0-9,]+(?:\.[0-9]+)?)\s*(?:持仓金额|持有金额)?$', bt)
            if m_a2:
                f_pnl = float(m_a2.group(1).replace(",", ""))
                continue

        # Pattern B: 招行专户 / 支付宝三联卡
        #   Row B1: <mv> <y_pnl> <f_pnl>  (单行3数 或 连续3行各1数)
        #   Row B2: 持仓金额 昨日收益 持仓收益
        if mv_val is None:
            has_tri_labels = any(
                ("持仓金额" in bt or "持有金额" in bt) and ("持仓收益" in bt or "持有收益" in bt)
                for bt in body_texts
            ) or (
                any("持仓金额" in bt or "持有金额" in bt for bt in body_texts)
                and any("持仓收益" in bt or "持有收益" in bt for bt in body_texts)
            )
            if has_tri_labels:
                # 收集所有纯数字行（在标签之前优先）
                num_vals: List[float] = []
                for bt in body_texts:
                    if re.match(r'^(?:[+-]?[0-9,]+(?:\.[0-9]+)?\s*){1,4}$', bt):
                        num_vals.extend(_extract_signed_numbers(bt))
                if len(num_vals) >= 3 and num_vals[0] > 0:
                    mv_val = num_vals[0]
                    y_pnl = num_vals[1]
                    f_pnl = num_vals[2]
                elif len(num_vals) == 2 and num_vals[0] > 0:
                    mv_val = num_vals[0]
                    f_pnl = num_vals[1]

        # Pattern C: 回退到合并文本块解析（兼容键在前的自定义布局，如 "持有金额 20000 昨日收益 +150"）
        full_blk_text = " ".join([title_txt] + body_texts)
        if mv_val is None:
            p = _parse_single_holding_block(full_blk_text, idx_obj)
            if p is not None:
                raw_parsed.append(p)
            continue

        # 精确匹配基金代码与名称
        match_info = idx_obj.match(clean_title)
        if not match_info or not match_info.get("fund_code"):
            # 若标题行本身含代码或可通过整块匹配
            p = _parse_single_holding_block(full_blk_text, idx_obj)
            if p is not None:
                raw_parsed.append(p)
            continue

        fc = match_info["fund_code"]
        fn = match_info["fund_name"]
        s_cls = match_info.get("share_class", "A")

        if in_transit and status_tag:
            extra_notes.append(f"{fn}({fc}) 状态：{status_tag}")

        raw_parsed.append({
            "fund_code": fc,
            "fund_name": fn,
            "share_class": s_cls,
            "amount": float(mv_val),
            "shares": 0.0,
            "floating_pnl": float(f_pnl or 0.0),
            "explicit_cost_nav": None,
            "explicit_curr_nav": None,
            "explicit_pnl_pct": None,
            "yesterday_pnl": y_pnl,
            "h_days": 30,
            "holding_days_estimated": True,
            "match_info": match_info,
            "in_transit": in_transit,
            "status_tag": status_tag,
            "cleaned_line": full_blk_text,
        })

    if not raw_parsed:
        return [], extra_notes

    nav_map = _batch_fetch_navs([p["fund_code"] for p in raw_parsed])
    items: List[Dict[str, Any]] = []
    seen_same_img: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for p in raw_parsed:
        cur_nav = (
            float(p["explicit_curr_nav"])
            if (p.get("explicit_curr_nav") and p["explicit_curr_nav"] > 0)
            else nav_map.get(p["fund_code"], 1.0)
        )
        item = _build_holding_item(
            fund_code=p["fund_code"],
            fund_name=p["fund_name"],
            share_class=p["share_class"],
            amount=p["amount"],
            shares=p["shares"],
            floating_pnl=p["floating_pnl"],
            current_nav=cur_nav,
            h_days=p["h_days"],
            cleaned_line=p["cleaned_line"],
            explicit_cost_nav=p.get("explicit_cost_nav"),
            explicit_pnl_pct=p.get("explicit_pnl_pct"),
            yesterday_pnl=p.get("yesterday_pnl"),
            match_info=p.get("match_info"),
            in_transit=p.get("in_transit", False),
            status_tag=p.get("status_tag"),
            holding_days_estimated=p.get("holding_days_estimated", True),
        )
        fc = item["fund_code"]
        existing_list = seen_same_img.get(fc)
        if not existing_list:
            seen_same_img[fc].append(item)
            items.append(item)
        else:
            # 同一截图中若撞码：仅当原始名与金额均几乎一致才判为重复，绝不静默吞掉不同基金
            cur_rn = _normalize_fund_name(item.get("raw_name", ""))
            cur_mv = float(item.get("market_value", 0.0))
            is_dup = False
            for prev in existing_list:
                prev_rn = _normalize_fund_name(prev.get("raw_name", ""))
                prev_mv = float(prev.get("market_value", 0.0))
                if (
                    (cur_rn == prev_rn or difflib.SequenceMatcher(None, cur_rn, prev_rn).ratio() >= 0.85)
                    and abs(cur_mv - prev_mv) <= max(0.05, 0.005 * max(cur_mv, prev_mv))
                ):
                    is_dup = True
                    break
            if not is_dup:
                item["is_questionable"] = True
                for prev in existing_list:
                    prev["is_questionable"] = True
                seen_same_img[fc].append(item)
                items.append(item)

    return items, extra_notes


def _compute_sum_check(
    items: Sequence[Dict[str, Any]],
    declared_total_mv: Optional[float],
) -> Tuple[float, Optional[float], Optional[str]]:
    sum_mv = round(sum(float(it.get("market_value") or it.get("amount") or 0.0) for it in items), 2)
    if declared_total_mv is None:
        return sum_mv, None, None
    diff = round(sum_mv - float(declared_total_mv), 2)
    if abs(diff) > 0.05:
        warn = (
            f"识别持仓合计 ¥{sum_mv:,.2f} 与截图声明基金总额 ¥{float(declared_total_mv):,.2f} "
            f"相差 ¥{diff:+,.2f}，请核对是否存在漏识别、重识别或金额识别误差"
        )
        return sum_mv, diff, warn
    return sum_mv, diff, None


# =====================================================================
# 对外标准契约 API：单图详版、单图兼容版、多图批量自动分账版
# =====================================================================

def parse_screenshot_ocr_detailed(image_bytes: bytes) -> Dict[str, Any]:
    """
    长截图 OCR 结构化详版解析 API：
    返回：
    {
        account_name, declared_total_mv, declared_cash, in_transit_notes,
        items, sum_mv, sum_check_diff, sum_check_warning,
        elapsed_ms, ocr_elapsed_ms, match_elapsed_ms
    }
    """
    t0 = time.perf_counter()
    empty_res: Dict[str, Any] = {
        "account_name": None,
        "declared_total_mv": None,
        "declared_cash": None,
        "in_transit_notes": [],
        "items": [],
        "sum_mv": 0.0,
        "sum_check_diff": None,
        "sum_check_warning": None,
        "elapsed_ms": 0.0,
        "ocr_elapsed_ms": 0.0,
        "match_elapsed_ms": 0.0,
    }
    if not image_bytes:
        return empty_res

    slices = slice_long_screenshot_for_ocr(image_bytes, target_height=1600, overlap=150)
    if not slices:
        return empty_res

    t_ocr0 = time.perf_counter()
    dedup_boxes = _run_rapidocr_on_slices(slices, overlap=150)
    ocr_ms = round((time.perf_counter() - t_ocr0) * 1000.0, 2)

    if not dedup_boxes:
        empty_res["ocr_elapsed_ms"] = ocr_ms
        empty_res["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return empty_res

    t_match0 = time.perf_counter()
    idx_obj = _get_catalog_index()
    visual_rows = _group_boxes_into_visual_rows(dedup_boxes)
    account_name, declared_total_mv, declared_cash, in_transit_notes, fund_rows = (
        _extract_account_context_and_slice_fund_rows(visual_rows)
    )

    items, extra_notes = _parse_fund_rows_structured(fund_rows, idx_obj)
    for n in extra_notes:
        if n not in in_transit_notes:
            in_transit_notes.append(n)

    # 若视觉行解析为空（极端非标准单行截图），兜底走 parse_smart_text_holdings
    if not items:
        fallback_text = "\n".join(r.text for r in fund_rows)
        items = parse_smart_text_holdings(fallback_text)

    if account_name:
        for it in items:
            it["account_name"] = account_name

    sum_mv, sum_diff, sum_warn = _compute_sum_check(items, declared_total_mv)
    match_ms = round((time.perf_counter() - t_match0) * 1000.0, 2)
    total_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    return {
        "account_name": account_name,
        "declared_total_mv": declared_total_mv,
        "declared_cash": declared_cash,
        "in_transit_notes": in_transit_notes,
        "items": items,
        "sum_mv": sum_mv,
        "sum_check_diff": sum_diff,
        "sum_check_warning": sum_warn,
        "elapsed_ms": total_ms,
        "ocr_elapsed_ms": ocr_ms,
        "match_elapsed_ms": match_ms,
    }


def parse_screenshot_ocr_holdings(image_bytes: bytes) -> List[Dict[str, Any]]:
    """
    通过手机持仓长截图高清切片与 RapidOCR 提取结构化持仓（100% 向后兼容）。
    """
    return parse_screenshot_ocr_detailed(image_bytes).get("items", [])


parse_long_screenshot_holdings = parse_screenshot_ocr_holdings


def parse_batch_screenshots_ocr(files: List[Tuple[str, bytes]]) -> Dict[str, Any]:
    """
    多图批量 OCR 解析与自动分账聚合 API：
    - 按 account_name 自动分组（如招行 普通基金主账户 / 稳健投资专户 / 激进投资专户 / 海外投资专户 / AI辅助投资）；
    - 同账户多图滚屏重叠按 (fund_code + 近似金额) 自动去重并保留更高置信度项；
    - 跨不同账户的同代码持仓（如普通户与专户均持有同一基金）完整分账保留，绝不误删；
    - 返回：{accounts: [...], all_items: [...], total_files, total_items, total_elapsed_ms}。
    """
    t0 = time.perf_counter()
    if not files:
        return {
            "accounts": [],
            "all_items": [],
            "total_files": 0,
            "total_items": 0,
            "total_elapsed_ms": 0.0,
        }

    # 预热索引单例，避免多线程首次竞争
    _get_catalog_index()

    per_file_results: List[Tuple[str, Dict[str, Any]]] = []
    for fname, fbytes in files:
        res = parse_screenshot_ocr_detailed(fbytes)
        per_file_results.append((str(fname or "upload.png"), res))

    grouped: Dict[str, Dict[str, Any]] = {}
    account_order: List[str] = []

    for fname, res in per_file_results:
        acc_name = res.get("account_name") or "默认账户"
        if acc_name not in grouped:
            account_order.append(acc_name)
            grouped[acc_name] = {
                "account_name": acc_name,
                "source_files": [fname],
                "declared_total_mv": res.get("declared_total_mv"),
                "declared_cash": res.get("declared_cash"),
                "in_transit_notes": list(res.get("in_transit_notes") or []),
                "items": [],
                "elapsed_ms": float(res.get("elapsed_ms") or 0.0),
            }
        else:
            g = grouped[acc_name]
            g["source_files"].append(fname)
            if g["declared_total_mv"] is None and res.get("declared_total_mv") is not None:
                g["declared_total_mv"] = res.get("declared_total_mv")
            if g["declared_cash"] is None and res.get("declared_cash") is not None:
                g["declared_cash"] = res.get("declared_cash")
            for note in res.get("in_transit_notes") or []:
                if note not in g["in_transit_notes"]:
                    g["in_transit_notes"].append(note)
            g["elapsed_ms"] = round(g["elapsed_ms"] + float(res.get("elapsed_ms") or 0.0), 2)

        g_items: List[Dict[str, Any]] = grouped[acc_name]["items"]
        for it in res.get("items") or []:
            item_copy = dict(it)
            item_copy["account_name"] = acc_name
            item_copy["source_file"] = fname
            fc = item_copy.get("fund_code")
            mv = float(item_copy.get("market_value") or 0.0)

            # 同账户跨图滚屏重叠去重：按 fund_code + 近似金额判定
            dup_idx: Optional[int] = None
            for idx_e, ex_it in enumerate(g_items):
                if ex_it.get("fund_code") != fc:
                    continue
                ex_mv = float(ex_it.get("market_value") or 0.0)
                if abs(mv - ex_mv) <= max(0.05, 0.005 * max(mv, ex_mv)):
                    dup_idx = idx_e
                    break

            if dup_idx is not None:
                # 保留匹配置信度更高或字段更完整者
                prev_it = g_items[dup_idx]
                if float(item_copy.get("match_score", 0.0)) > float(prev_it.get("match_score", 0.0)):
                    g_items[dup_idx] = item_copy
            else:
                g_items.append(item_copy)

    accounts_out: List[Dict[str, Any]] = []
    all_items: List[Dict[str, Any]] = []
    for acc_name in account_order:
        g = grouped[acc_name]
        sum_mv, sum_diff, sum_warn = _compute_sum_check(g["items"], g["declared_total_mv"])
        g["sum_mv"] = sum_mv
        g["sum_check_diff"] = sum_diff
        g["sum_check_warning"] = sum_warn
        g["elapsed_ms"] = round(g["elapsed_ms"], 2)
        accounts_out.append(g)
        all_items.extend(g["items"])

    return {
        "accounts": accounts_out,
        "all_items": all_items,
        "total_files": len(files),
        "total_items": len(all_items),
        "total_elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }
