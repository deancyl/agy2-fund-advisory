# -*- coding: utf-8 -*-
"""
AGY2 全市场 28,177 只离线精英真实复权净值湖仓与防封禁同步引擎 (market_lakehouse.py)
核心能力：
  1. 纯本地 5 表联合海选（28,177 目录 + 20,659 业绩快照 + 18,566 机构评级 + 36,660 经理履历 + 27,884 交易规则），
     按 10 大风格桶均衡初筛约 360~400 只跨全品类高流动性合规候选（彻底打破 12 只固定池）；
  2. 防封禁静态 CDN 建库（pingzhongdata/{code}.js，1 只基金 = 1 次 GET，2 并发 + 随机抖动 + 断点续传 + 403/429 熔断）：
     - 从 Data_netWorthTrend.equityReturn 累乘构造【真实红利再投资复权净值】（根治 ACWorthTrend 分红失真）；
     - 同步解析官方单基净资产规模 Data_fluctuationScale（根治经理总规模误放迷你基）；
     - 统一对齐至 A 股交易日轴并 ffill(limit=5) 处理 QDII T+2 时区差；
  3. 极轻防封禁盘后增量日更（FundMNFInfo 50 只/批，360 只仅 8 次 HTTP 请求，< 2 秒，按官方 NAVCHGRT 累乘复权）；
  4. 5 张全市场基础表周/月低频整表刷新（全套 < 10 次请求，内置冷却锁防重复）；
  5. 支持 Wind 离线导出的标准 CSV/Parquet 一键合入同一湖仓契约。
"""

from __future__ import annotations

import datetime
import json
import random
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

import runtime_paths
from data_hygiene_gate import ASSET_MAX_DAILY_JUMP, atomic_write_parquet

WORKSPACE_ROOT = runtime_paths.get_workspace_root()
PROCESSED_DIR = runtime_paths.get_data_dir() / "processed"
CACHE_ELITE_DIR = runtime_paths.get_cache_dir() / "elite_nav"
ELITE_NAV_MATRIX_PATH = runtime_paths.resolve_data_file("processed/market_elite_nav_matrix.parquet")
ELITE_META_PATH = runtime_paths.resolve_data_file("processed/market_elite_meta.parquet")
ELITE_STATUS_PATH = runtime_paths.resolve_data_file("processed/market_elite_sync_status.json")


def _read_elite_nav_path() -> Path:
    return runtime_paths.resolve_data_file("processed/market_elite_nav_matrix.parquet")


def _read_elite_meta_path() -> Path:
    return runtime_paths.resolve_data_file("processed/market_elite_meta.parquet")


def _read_elite_status_path() -> Path:
    return runtime_paths.resolve_data_file("processed/market_elite_sync_status.json")


def _write_processed_path(filename: str) -> Path:
    p = runtime_paths.get_data_dir() / "processed" / filename
    p.parent.mkdir(parents=True, exist_ok=True)
    return p

# 12 大资产风格桶中文名、宪法资产大类映射与默认均衡配额（含中短债安全垫、港股离岸与综合商品隔离）
BUCKET_10_CONFIG: Dict[str, Dict[str, Any]] = {
    "short_bond": {
        "label": "中短债现金垫",
        "asset_class": "bond",
        "quota": 24,
        "is_active": False,
        "is_index_eligible": True,
        "min_scale_yi": 3.0,
    },
    "pure_bond": {
        "label": "纯债固收",
        "asset_class": "bond",
        "quota": 40,
        "is_active": False,
        "is_index_eligible": True,
        "min_scale_yi": 2.0,
    },
    "fixed_income_plus": {
        "label": "固收+二级债",
        "asset_class": "bond",
        "quota": 36,
        "is_active": True,
        "is_index_eligible": False,
        "min_scale_yi": 3.0,
    },
    "dividend_value": {
        "label": "红利低波价值",
        "asset_class": "equity",
        "quota": 30,
        "is_active": False,
        "is_index_eligible": True,
        "min_scale_yi": 2.0,
    },
    "broad_index": {
        "label": "A股核心宽基",
        "asset_class": "equity",
        "quota": 32,
        "is_active": False,
        "is_index_eligible": True,
        "min_scale_yi": 2.0,
    },
    "quant_mid_small": {
        "label": "量化与中小盘指增",
        "asset_class": "equity",
        "quota": 34,
        "is_active": False,
        "is_index_eligible": True,
        "min_scale_yi": 2.0,
    },
    "sector_theme_index": {
        "label": "行业主题指数",
        "asset_class": "equity",
        "quota": 32,
        "is_active": False,
        "is_index_eligible": True,
        "min_scale_yi": 2.0,
    },
    "hk_offshore": {
        "label": "港股与沪港深",
        "asset_class": "hk_equity",
        "quota": 20,
        "is_active": False,
        "is_index_eligible": True,
        "min_scale_yi": 2.0,
    },
    "active_balanced_equity": {
        "label": "主动绩优均衡",
        "asset_class": "equity",
        "quota": 50,
        "is_active": True,
        "is_index_eligible": False,
        "min_scale_yi": 5.0,
    },
    "active_sector_growth": {
        "label": "主动科技与行业成长",
        "asset_class": "equity",
        "quota": 40,
        "is_active": True,
        "is_index_eligible": False,
        "min_scale_yi": 5.0,
    },
    "overseas_qdii": {
        "label": "海外QDII跨市场",
        "asset_class": "qdii",
        "quota": 26,
        "is_active": False,
        "is_index_eligible": True,
        "min_scale_yi": 2.0,
    },
    "commodity_gold": {
        "label": "纯黄金避险",
        "asset_class": "gold",
        "quota": 16,
        "is_active": False,
        "is_index_eligible": True,
        "min_scale_yi": 2.0,
    },
    "other_commodity": {
        "label": "能源与综合商品",
        "asset_class": "commodity",
        "quota": 8,
        "is_active": True,
        "is_index_eligible": False,
        "min_scale_yi": 3.0,
    },
}

# 核心标杆种子代码（100% 场外开放式、零锁定期、零场内 ETF：已剔除 1 年锁定期 000086 与场内 ETF 510300）
_ANCHOR_SEED_CODES = [
    "002351", "006210", "006668", "006772", "005561", "100032",
    "000216", "000218", "050025", "110020", "017436", "270023",
    "011612", "000478", "004194", "090010", "002610", "017641", "161017",
]

# 定向补强标杆（高流动性大厂开放中短债 + 真实高限额开申大厂全球 QDII）
_DEFAULT_TOPUP_CODES = [
    # 12 只高流动性大厂开放中短债（零锁定期、日限额 >= 10 万、费率 <= 0.40%）
    "006668", "006772", "007901", "007319", "004155", "008505",
    "008686", "016717", "008448", "015530", "013520", "008820",
    # 6 只真实非中国高限额开申大厂场外全球/美股 QDII（零中概、零 REITs）
    "270023", "012920", "012060", "005698", "100055", "000614",
]

# 锁定期/封闭/后端/外币份额/滚动运作全量黑名单正则（覆盖阿拉伯与中文数字）
LOCKUP_NAME_PATTERN = re.compile(
    r"后端|定开|定期开放|封闭|持有期|个月持有|天持有|年持有|滚动持有|天滚动|个月滚动|滚动运作"
)
_FX_SHARE_PATTERN = re.compile(r"美元|现汇|现钞|港币|欧元")
# 纯场内 ETF 代码段（特别注意：519xxx 是上交所场外开放式基金代码段，绝不可误杀！）
_EXCHANGE_ONLY_PREFIXES = ("510", "511", "512", "513", "515", "516", "517", "518", "159", "560", "561", "562", "563", "588")

_LAKEHOUSE_MEM_LOCK = threading.Lock()
_LAKEHOUSE_MEM_CACHE: Dict[str, Any] = {"mtime": 0.0, "nav": None, "meta": None}


def is_lockup_or_banned_fund(
    fund_name: str,
    fund_code: str = "",
    purchase_status: str = "",
) -> bool:
    """
    判定标的是否触发中国场外开放式买基硬禁用红线：
      1. 锁定期 / 持有期 / 滚动运作 / 定期开放 / 封闭 / 后端收费；
      2. 纯场内交易 ETF（非场外联接、非 LOF 场外申购，防止无券商账户用户买不进去）；
      3. 美元/港币/欧元外币现汇份额。
    """
    fn = str(fund_name or "").strip()
    fc = str(fund_code or "").strip().zfill(6) if str(fund_code or "").strip().isdigit() else str(fund_code or "").strip()
    ps = str(purchase_status or "").strip()

    if LOCKUP_NAME_PATTERN.search(fn):
        return True
    if _FX_SHARE_PATTERN.search(fn):
        return True
    if "场内交易" in ps:
        return True
    if fc and fc.startswith(_EXCHANGE_ONLY_PREFIXES) and ("联接" not in fn) and ("LOF" not in fn.upper()):
        return True
    return False


def classify_fund_bucket_10(
    fund_type: str,
    fund_name: str,
    fund_code: str = "",
    purchase_status: str = "",
) -> str:
    """
    结合官方 fund_type、基金名称、代码与申购渠道精准归入 12 大风格桶：
      - 强制拦截货币/理财与纯场内 ETF；
      - 严格隔离纯黄金联接 vs 油气商品 FOF / 周期有色金属股票基；
      - 严格隔离真海外 QDII vs 标普冠名 A 股红利 / 中概互联 / 香港银行 / 美国 REITs；
      - 拆分中短债现金垫 (short_bond) 与中长纯债 (pure_bond)。
    """
    ft = str(fund_type or "").strip()
    fn = str(fund_name or "").strip()
    fc = str(fund_code or "").strip().zfill(6) if str(fund_code or "").strip().isdigit() else str(fund_code or "").strip()
    ps = str(purchase_status or "").strip()

    if "货币" in ft or "理财" in ft or "货币" in fn:
        return "EXCLUDE_MONEY"
    if "场内交易" in ps or (fc and fc.startswith(_EXCHANGE_ONLY_PREFIXES) and ("联接" not in fn) and ("LOF" not in fn.upper())):
        return "EXCLUDE_EXCHANGE_ONLY"

    # 1. 纯黄金避险槽位：严禁混入油气 FOF、有色金属股票基、黄金股/矿业股
    has_gold_kw = any(k in fn for k in ("黄金", "上海金", "AU9999"))
    has_non_bullion_kw = any(k in fn for k in ("矿", "股", "有色", "油", "通胀", "农业", "资源", "FOF", "商品", "精选"))
    if has_gold_kw and (not has_non_bullion_kw) and ("股票" not in ft) and ("混合" not in ft):
        return "commodity_gold"

    # 2. 非纯金商品 / 油气 / 抗通胀 / REITs 独立隔离，绝不占黄金或海外股票宽基槽位
    if (
        "REIT" in ft.upper()
        or "REIT" in fn.upper()
        or "商品" in ft
        or any(k in fn for k in ("抗通胀", "原油", "石油", "豆粕", "能源化工", "天然资源", "房地产指数", "美国房地产"))
    ):
        return "other_commodity"

    # 3. 标普/道琼斯冠名的纯国内 A 股指数（如 008163 标普红利低波50、501029 标普中国A股红利）：强制不判海外！
    is_domestic_sp_index = (
        any(k in fn for k in ("标普中国", "标普A股", "中国A股"))
        or ("标普红利" in fn and "美国" not in fn and "QDII" not in ft.upper() and "QDII" not in fn.upper())
    )

    # 4. 中概互联与港股离岸隔离（中概/港股与 A 股高度正相关，不得冒充欧美海外对冲！）
    is_china_internet = any(k in fn for k in ("中概", "海外中国互联", "海外互联", "中国互联网"))
    is_hk_market = any(k in fn for k in ("香港", "恒生", "港股", "H股"))
    if is_china_internet:
        return "hk_offshore"
    if is_hk_market and not any(k in fn for k in ("沪港深红利", "港股通红利")):
        return "hk_offshore"
    if ("沪港深" in fn) and any(k in fn for k in ("红利", "高股息")):
        return "dividend_value"

    # 5. 真正非中国的海外/美股/全球 QDII
    if (not is_domestic_sp_index) and (
        "QDII" in ft.upper()
        or "海外" in ft
        or any(k in fn for k in ("标普500", "纳斯达克", "纳指", "道琼斯", "美股", "日经", "德国", "法国", "越南", "印度", "亚太", "欧洲", "全球", "美国"))
    ):
        return "overseas_qdii"

    # 6. 短债现金垫 vs 中长纯债 vs 固收+二级债
    if "债券" in ft or "固收" in ft:
        if any(k in ft for k in ("混合", "偏债", "可转债")) or "FOF" in ft.upper():
            return "fixed_income_plus"
        if ("中短债" in ft) or any(k in fn for k in ("短债", "超短债", "中短债", "短融", "同业存单")):
            return "short_bond"
        if any(k in ft for k in ("长债", "利率债", "信用债", "纯债", "指数型-固收")):
            return "pure_bond"
        return "pure_bond"

    if any(k in ft for k in ("混合型-偏债", "混合型-绝对收益")) or "FOF" in ft.upper():
        return "fixed_income_plus"

    # 7. 红利低波价值
    if any(k in fn for k in ("红利", "高股息", "自由现金流")):
        return "dividend_value"

    # 8. 指数型 / ETF 联接 / 指增（先判大盘宽基再判中小盘指增，防止沪深300增强被误归入 quant_mid_small！）
    if "指数型" in ft or "ETF" in fn.upper() or "增强" in fn or "联接" in fn:
        if any(k in fn for k in ("芯片", "半导体", "医药", "医疗", "军工", "银行", "证券", "白酒", "消费", "光伏", "新能源", "人工智能", "AI", "通信", "算力", "游戏", "传媒", "有色", "煤炭", "电力", "创新药", "机器人", "汽车", "畜牧", "一带一路", "黄金股")):
            return "sector_theme_index"
        if any(k in fn for k in ("沪深300", "上证50", "中证A50", "A500", "中证100", "中证800", "央企")):
            return "broad_index"
        if any(k in fn for k in ("中证500", "中证1000", "中证2000", "国证2000", "创业板", "科创", "小盘", "增强")):
            return "quant_mid_small"
        return "sector_theme_index"

    # 9. 主动行业成长 vs 主动均衡权益
    if any(k in fn for k in ("科技", "芯片", "半导体", "人工智能", "AI", "算力", "医药", "医疗", "消费", "新能源", "光伏", "军工", "制造", "机器人", "电子", "计算机", "创新药", "数字")):
        return "active_sector_growth"
    return "active_balanced_equity"


def is_index_style_fund(
    fund_type: str,
    fund_name: str,
    bucket_10: str,
    operating_fee: float = 0.6,
) -> bool:
    """
    严格判定是否符合「低费指数核心池 (index_only)」口径：
      - 绝不允许 FOF、主动偏股/混合、非纯金高费商品基混入；
      - 运作总费率必须 <= 0.85%；
      - 仅放行纯债/中短债、纯黄金联接、以及被动宽基/红利/行业/海外/港股指数与低费标准指增。
    """
    ft = str(fund_type or "")
    fn = str(fund_name or "")
    try:
        fee_v = float(operating_fee) if operating_fee is not None and pd.notna(operating_fee) else 0.6
    except Exception:
        fee_v = 0.6

    if bucket_10 in ("other_commodity", "fixed_income_plus", "active_balanced_equity", "active_sector_growth", "EXCLUDE_MONEY", "EXCLUDE_EXCHANGE_ONLY"):
        return False
    if "FOF" in ft.upper() or "FOF" in fn.upper() or "混合" in ft or "混合" in fn:
        return False
    if fee_v > 0.85:
        return False
    if bucket_10 in ("short_bond", "pure_bond", "commodity_gold", "broad_index", "quant_mid_small", "sector_theme_index"):
        return True
    if "指数" in ft or "ETF" in fn.upper() or "指数" in fn or "联接" in fn:
        return True
    return False


_is_index_style_fund = is_index_style_fund


def build_local_five_table_screened_candidates(
    target_total: int = 360,
    require_3y: bool = True,
) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """
    第 1 层：纯本地 5 张全市场真表联合海选（0 网络请求，< 150ms），
    输出均衡覆盖 10 大资产风格桶的约 target_total 只全市场精英候选名单及完整漏斗统计。
    """
    cat_p = runtime_paths.resolve_data_file("master/fund_catalog.parquet")
    perf_p = runtime_paths.resolve_data_file("mart/fund_performance_snapshot.parquet")
    rat_p = runtime_paths.resolve_data_file("mart/fund_ratings.parquet")
    mgr_p = runtime_paths.resolve_data_file("master/fund_managers.parquet")
    rul_p = runtime_paths.resolve_data_file("master/fund_trading_rules.parquet")

    if not cat_p.exists():
        raise FileNotFoundError(f"缺少全市场基金目录表: {cat_p}")

    cat = pd.read_parquet(cat_p)
    total_market = len(cat)
    cat["fund_code"] = cat["symbol"].astype(str).str.strip().str.zfill(6)
    df = cat[["fund_code", "fund_name", "fund_type"]].drop_duplicates(subset=["fund_code"]).copy()

    if perf_p.exists():
        perf = pd.read_parquet(perf_p)
        perf["fund_code"] = perf["symbol"].astype(str).str.strip().str.zfill(6)
        p_cols = [c for c in ("fund_code", "nav_date", "return_3m", "return_6m", "return_1y", "return_2y", "return_3y", "return_ytd") if c in perf.columns]
        df = df.merge(perf[p_cols].drop_duplicates(subset=["fund_code"]), on="fund_code", how="left")

    if rat_p.exists():
        rat = pd.read_parquet(rat_p)
        rat["fund_code"] = rat["symbol"].astype(str).str.strip().str.zfill(6)
        for rc in ("5星评级家数", "rating_sh", "rating_zs", "rating_ja", "rating_morningstar"):
            if rc in rat.columns:
                rat[rc] = pd.to_numeric(rat[rc], errors="coerce").fillna(0.0)
        rat["five_star_cnt"] = rat.get("5星评级家数", pd.Series(0.0, index=rat.index))
        rat["max_star"] = rat[[c for c in ("rating_sh", "rating_zs", "rating_ja", "rating_morningstar") if c in rat.columns]].max(axis=1)
        r_keep = ["fund_code", "five_star_cnt", "max_star"]
        if "company" in rat.columns:
            r_keep.append("company")
        df = df.merge(rat[r_keep].drop_duplicates(subset=["fund_code"]), on="fund_code", how="left")
    else:
        df["five_star_cnt"] = 0.0
        df["max_star"] = 0.0

    if mgr_p.exists():
        mgr = pd.read_parquet(mgr_p)
        mgr["fund_code"] = mgr["fund_code"].astype(str).str.strip().str.zfill(6)
        mgr_agg = mgr.groupby("fund_code").agg(
            mgr_total_aum_yi=("aum_billion", "max"),
            mgr_career_days=("career_days", "max"),
            mgr_best_return_pct=("best_return_pct", "max"),
        ).reset_index()
        df = df.merge(mgr_agg, on="fund_code", how="left")
    else:
        df["mgr_total_aum_yi"] = np.nan
        df["mgr_career_days"] = np.nan
        df["mgr_best_return_pct"] = np.nan

    if rul_p.exists():
        rul = pd.read_parquet(rul_p)
        rul["fund_code"] = rul["symbol"].astype(str).str.strip().str.zfill(6)
        rul_cols = [c for c in ("fund_code", "is_purchase_allowed", "daily_limit_amount", "est_total_operating_fee", "purchase_status") if c in rul.columns]
        df = df.merge(rul[rul_cols].drop_duplicates(subset=["fund_code"]), on="fund_code", how="left")
    else:
        df["is_purchase_allowed"] = True
        df["daily_limit_amount"] = 1e10
        df["est_total_operating_fee"] = 0.8
        df["purchase_status"] = "开放申购"

    # 12 大风格桶分类 & 100% 场外开放式硬清洗
    df["bucket_10"] = [
        classify_fund_bucket_10(ft, fn, fc, ps)
        for ft, fn, fc, ps in zip(df["fund_type"], df["fund_name"], df["fund_code"], df.get("purchase_status", ""))
    ]
    df = df[~df["bucket_10"].isin(["EXCLUDE_MONEY", "EXCLUDE_EXCHANGE_ONLY"])].copy()

    # A/C 去重（保留 A 类主份额；全量封禁锁定期/滚动持有/外币/纯场内 ETF，种子池亦不得绕过！）
    fn_s = df["fund_name"].astype(str).str.strip()
    is_banned = pd.Series(
        [
            is_lockup_or_banned_fund(fn, fc, ps)
            for fn, fc, ps in zip(df["fund_name"], df["fund_code"], df.get("purchase_status", ""))
        ],
        index=df.index,
    )
    is_non_a = fn_s.str.endswith(("C", "C类", "E", "E类", "B", "B类", "I", "I类", "D", "D类", "H"))
    is_anchor = df["fund_code"].isin(_ANCHOR_SEED_CODES)

    # 开放申购且单日限额 >= 1000（避免暂停申购或 100 元超小限购买不进去）
    open_buy = df["is_purchase_allowed"].fillna(True).astype(bool) & (
        pd.to_numeric(df["daily_limit_amount"], errors="coerce").fillna(1e9) >= 1000.0
    )
    has_3y = df["return_3y"].notna() if ("return_3y" in df.columns and require_3y) else pd.Series(True, index=df.index)

    # 合规初筛池（锁定期/场内禁令对所有标的包括种子池严格生效）
    compliant_mask = (~is_banned) & (~is_non_a | is_anchor) & (open_buy | is_anchor) & (has_3y | is_anchor)
    compliant = df[compliant_mask].copy()
    compliant_count = len(compliant)

    # 同一基金基础名去重（防同类同名重复入围）
    compliant["_base_name"] = (
        compliant["fund_name"]
        .astype(str)
        .str.replace(r"(A类|C类|A|C|\(QDII\)|\(LOF\)|\(FOF\)|发起式|联接)$", "", regex=True)
        .str.strip()
    )

    # 仅保留客观事前特征（0 事后收益排序、0 星级选美排序，彻底根除入库前视偏差）
    compliant["mgr_career_days"] = pd.to_numeric(compliant["mgr_career_days"], errors="coerce").fillna(365.0)
    compliant["mgr_total_aum_yi"] = pd.to_numeric(compliant["mgr_total_aum_yi"], errors="coerce").fillna(2.0)
    compliant["est_total_operating_fee"] = pd.to_numeric(compliant["est_total_operating_fee"], errors="coerce").fillna(0.8)
    compliant["daily_limit_amount"] = pd.to_numeric(compliant["daily_limit_amount"], errors="coerce").fillna(1e10)
    if "company" not in compliant.columns:
        compliant["company"] = ""
    compliant["company"] = compliant["company"].fillna("").astype(str)

    scale_factor = float(target_total) / max(sum(cfg["quota"] for cfg in BUCKET_10_CONFIG.values()), 1)
    selected_parts: List[pd.DataFrame] = []
    seen_codes: set = set()
    seen_bases: set = set()

    # 先保底写入核心标杆种子
    anchors_df = compliant[compliant["fund_code"].isin(_ANCHOR_SEED_CODES)].copy()
    anchors_df["screen_score"] = 99.0
    for _, row in anchors_df.iterrows():
        c = row["fund_code"]
        if c not in seen_codes:
            seen_codes.add(c)
            seen_bases.add(row["_base_name"])
    selected_parts.append(anchors_df)

    # 行业主题与海外 QDII 客观主流赛道分层配额（确保零选美偏差且不丢核心代表性）
    subtrack_specs: Dict[str, List[Tuple[str, Tuple[str, ...], int]]] = {
        "overseas_qdii": [
            ("sp500", ("标普500", "S&P500", "标普"), 4),
            ("nasdaq", ("纳斯达克", "纳指", "NDX"), 4),
            ("global", ("全球", "发达市场", "MSCI世界", "海外"), 4),
            ("eu_jp", ("德国", "日经", "日本", "欧洲", "法国", "印度", "亚太"), 4),
        ],
        "sector_theme_index": [
            ("pharma", ("医药", "医疗", "生物", "创新药", "中药"), 4),
            ("consumer", ("消费", "白酒", "食品饮料", "家电"), 4),
            ("semi_tech", ("半导体", "芯片", "集成电路", "电子", "人工智能", "AI", "通信", "计算机"), 5),
            ("star_gem", ("科创", "创业板", "双创", "新能源", "光伏", "电池"), 4),
            ("bank_fin", ("银行", "证券", "金融", "保险", "券商"), 4),
            ("defense", ("军工", "国防", "高端制造", "机器人", "装备"), 4),
        ],
    }

    # 按 13 大风格桶客观事前抽取（严格 0 收益排序、0 星级排序）
    for b_key, cfg in BUCKET_10_CONFIG.items():
        grp = compliant[compliant["bucket_10"] == b_key].copy()
        if grp.empty:
            continue
        quota = max(12, int(round(cfg["quota"] * scale_factor)))
        already_in_bucket = int((anchors_df["bucket_10"] == b_key).sum())
        need = max(0, quota - already_in_bucket)
        if need <= 0:
            continue

        picked_rows = _score_and_select_bucket_ex_ante(
            grp=grp,
            b_key=b_key,
            is_active=bool(cfg["is_active"]),
            need=need,
            seen_codes=seen_codes,
            seen_bases=seen_bases,
            subtracks=subtrack_specs.get(b_key),
        )
        if picked_rows:
            selected_parts.append(pd.DataFrame(picked_rows))

    elite_df = pd.concat(selected_parts, ignore_index=True)
    elite_df = elite_df.drop_duplicates(subset=["fund_code"]).reset_index(drop=True)
    elite_df["bucket_label"] = elite_df["bucket_10"].map(lambda k: BUCKET_10_CONFIG.get(k, {}).get("label", "核心配置"))
    elite_df["asset_class"] = elite_df["bucket_10"].map(lambda k: BUCKET_10_CONFIG.get(k, {}).get("asset_class", "equity"))
    elite_df["is_active_fund"] = elite_df["bucket_10"].map(lambda k: bool(BUCKET_10_CONFIG.get(k, {}).get("is_active", False)))
    elite_df["is_index_eligible"] = [
        is_index_style_fund(ft, fn, b10, fee)
        for ft, fn, b10, fee in zip(
            elite_df["fund_type"],
            elite_df["fund_name"],
            elite_df["bucket_10"],
            elite_df.get("est_total_operating_fee", 0.6),
        )
    ]
    elite_df["pool_selection_policy"] = "ex_ante_objective_v29"
    elite_df = elite_df.drop(columns=["_base_name"], errors="ignore")

    funnel_stats = {
        "total_market_funds": int(total_market),
        "compliant_screened_funds": int(compliant_count),
        "elite_candidate_count": int(len(elite_df)),
        "pool_selection_policy": "ex_ante_objective_v29",
        "bucket_counts": {str(k): int(v) for k, v in elite_df["bucket_10"].value_counts().items()},
    }
    return elite_df, funnel_stats


def _score_and_select_bucket_ex_ante(
    grp: pd.DataFrame,
    b_key: str,
    is_active: bool,
    need: int,
    seen_codes: set,
    seen_bases: set,
    subtracks: Optional[List[Tuple[str, Tuple[str, ...], int]]] = None,
) -> List[pd.Series]:
    """
    严格事前客观入池打分与分层抽样（物理禁绝历史业绩排名与机构星级选美）：
      - 指数/被动/固收/黄金/海外桶：低运作费率 + 高申购限额流动性 + 更早成立/长历任期与规模 + 赛道均衡配额；
      - 主动型桶：客观成熟度门槛 + 老牌管理人去重覆盖 + 费率与规模中枢分层均匀抽样（保留回撤期老牌旗舰）。
    """
    work = grp.copy()

    def _pct_rank(s: pd.Series) -> pd.Series:
        return s.rank(pct=True, na_option="bottom").fillna(0.5)

    fee_s = 1.0 - _pct_rank(work["est_total_operating_fee"])
    liq_s = np.clip(np.log10(np.maximum(work["daily_limit_amount"].astype(float), 1000.0)) / 10.0, 0.0, 1.0)
    tenure_s = np.clip(work["mgr_career_days"].astype(float) / 2500.0, 0.0, 1.0)
    aum_s = _pct_rank(work["mgr_total_aum_yi"])
    # 基金代码越早（数值越小）通常成立越早，作为客观历史完整度弱先验
    code_num = pd.to_numeric(work["fund_code"], errors="coerce").fillna(999999.0)
    vintage_s = 1.0 - _pct_rank(code_num)

    picked_rows: List[pd.Series] = []
    if is_active:
        mature = work[(work["mgr_career_days"] >= 540.0) & (work["mgr_total_aum_yi"] >= 2.0)]
        if len(mature) >= min(need, 12):
            work = mature.copy()
            fee_s = 1.0 - _pct_rank(work["est_total_operating_fee"])
            liq_s = np.clip(np.log10(np.maximum(work["daily_limit_amount"].astype(float), 1000.0)) / 10.0, 0.0, 1.0)
            tenure_s = np.clip(work["mgr_career_days"].astype(float) / 2500.0, 0.0, 1.0)
            aum_s = _pct_rank(work["mgr_total_aum_yi"])
            code_num = pd.to_numeric(work["fund_code"], errors="coerce").fillna(999999.0)
            vintage_s = 1.0 - _pct_rank(code_num)

        work["screen_score"] = (0.30 * fee_s + 0.25 * tenure_s + 0.25 * aum_s + 0.10 * liq_s + 0.10 * vintage_s) * 100.0
        # 按规模 4 分位分层均匀轮转抽样 + 限制单基金公司过度集中，确保老牌旗舰无论近 3 年涨跌均客观留存
        work["_aum_q"] = pd.qcut(work["mgr_total_aum_yi"].rank(method="first"), q=min(4, max(1, len(work))), labels=False)
        buckets_q = [
            work[work["_aum_q"] == q].sort_values(["est_total_operating_fee", "mgr_career_days"], ascending=[True, False])
            for q in sorted(work["_aum_q"].dropna().unique())
        ]
        company_cnt: Dict[str, int] = {}
        iters = [df_q.iterrows() for df_q in buckets_q]
        exhausted = 0
        while len(picked_rows) < need and exhausted < len(iters):
            exhausted = 0
            for it in iters:
                if len(picked_rows) >= need:
                    break
                got = False
                for _, row in it:
                    c = str(row["fund_code"])
                    bn = str(row["_base_name"])
                    comp = str(row.get("company") or "")
                    if c in seen_codes or bn in seen_bases:
                        continue
                    if comp and company_cnt.get(comp, 0) >= 3 and len(work) > need * 2:
                        continue
                    seen_codes.add(c)
                    seen_bases.add(bn)
                    if comp:
                        company_cnt[comp] = company_cnt.get(comp, 0) + 1
                    picked_rows.append(row)
                    got = True
                    break
                if not got:
                    exhausted += 1
        # 若公司上限略严导致未填满，再按客观综合分补齐
        if len(picked_rows) < need:
            for _, row in work.sort_values("screen_score", ascending=False).iterrows():
                if len(picked_rows) >= need:
                    break
                c = str(row["fund_code"])
                bn = str(row["_base_name"])
                if c in seen_codes or bn in seen_bases:
                    continue
                seen_codes.add(c)
                seen_bases.add(bn)
                picked_rows.append(row)
        return picked_rows

    # 指数/纯债/短债/黄金/QDII：严格按低运作费率 + 高申购流动性 + 成立历史完整度 + 规模排序
    work["screen_score"] = (0.40 * fee_s + 0.25 * liq_s + 0.20 * vintage_s + 0.15 * aum_s) * 100.0
    work = work.sort_values(["screen_score", "est_total_operating_fee"], ascending=[False, True])

    if subtracks:
        for _, kws, t_quota in subtracks:
            if len(picked_rows) >= need:
                break
            pat = "|".join(re.escape(k) for k in kws)
            sub_df = work[work["fund_name"].astype(str).str.contains(pat, case=False, na=False)]
            sub_taken = 0
            for _, row in sub_df.iterrows():
                if len(picked_rows) >= need or sub_taken >= t_quota:
                    break
                c = str(row["fund_code"])
                bn = str(row["_base_name"])
                if c in seen_codes or bn in seen_bases:
                    continue
                seen_codes.add(c)
                seen_bases.add(bn)
                picked_rows.append(row)
                sub_taken += 1

    for _, row in work.iterrows():
        if len(picked_rows) >= need:
            break
        c = str(row["fund_code"])
        bn = str(row["_base_name"])
        if c in seen_codes or bn in seen_bases:
            continue
        seen_codes.add(c)
        seen_bases.add(bn)
        picked_rows.append(row)
    return picked_rows


def _fetch_pingzhongdata_adjusted_nav(code: str, timeout: int = 10) -> Dict[str, Any]:
    """
    通过东财静态 CDN `pingzhongdata/{code}.js` 单次请求提取：
      1. 真实红利再投资复权净值序列（基于 Data_netWorthTrend.equityReturn 累乘，绝不使用未复权 ACWorthTrend）；
      2. 官方最新季报真实单基净资产规模（Data_fluctuationScale，单位：亿元）；
      3. 成立首日与最新净值日期。
    """
    url = f"https://fund.eastmoney.com/pingzhongdata/{code}.js"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": runtime_paths.DEFAULT_HTTP_USER_AGENT,
            "Referer": "https://fundf10.eastmoney.com/",
        },
    )
    raw = urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", errors="ignore")

    # 1. 解析 Data_netWorthTrend 并构造真实复权净值
    m_nw = re.search(r"var Data_netWorthTrend\s*=\s*(\[.*?\]);", raw, re.S)
    if not m_nw:
        raise ValueError(f"{code}: missing Data_netWorthTrend")
    nw_list = json.loads(m_nw.group(1))
    if not nw_list or len(nw_list) < 30:
        raise ValueError(f"{code}: insufficient nav history ({len(nw_list)})")

    dates: List[pd.Timestamp] = []
    unit_navs: List[float] = []
    eq_rets: List[float] = []
    for item in nw_list:
        ts_ms = item.get("x")
        y_val = item.get("y")
        if ts_ms is None or y_val is None:
            continue
        dt = pd.to_datetime(int(ts_ms), unit="ms", utc=True).tz_convert("Asia/Shanghai").tz_localize(None).normalize()
        dates.append(dt)
        unit_navs.append(float(y_val))
        er = item.get("equityReturn")
        try:
            er_f = float(er) if er not in (None, "", "--") else np.nan
        except Exception:
            er_f = np.nan
        eq_rets.append(er_f)

    if len(dates) < 30:
        raise ValueError(f"{code}: insufficient parsed dates ({len(dates)})")

    df_s = pd.DataFrame({"date": dates, "unit_nav": unit_navs, "eq_ret": eq_rets})
    df_s = df_s.drop_duplicates(subset=["date"], keep="last").sort_values("date").reset_index(drop=True)

    # 逐日复权涨跌幅（缺失项用单位净值日变化安全兜底，且做 [-20%, +25%] 异常保护防坏点）
    fallback_ret = df_s["unit_nav"].pct_change().fillna(0.0) * 100.0
    clean_ret_pct = df_s["eq_ret"].combine_first(fallback_ret).fillna(0.0).clip(-22.0, 28.0)
    clean_ret_pct.iloc[0] = 0.0
    adj_nav = np.cumprod(1.0 + clean_ret_pct.to_numpy(dtype=np.float64) / 100.0)
    df_s["adj_nav"] = adj_nav

    # 2. 解析真实单基金净资产规模 Data_fluctuationScale（单位：亿元）
    real_scale_yi: Optional[float] = None
    m_sc = re.search(r"var Data_fluctuationScale\s*=\s*(\{.*?\});", raw, re.S)
    if m_sc:
        try:
            sc_obj = json.loads(m_sc.group(1))
            ser = sc_obj.get("series") or []
            if ser:
                last_y = ser[-1].get("y")
                if last_y is not None:
                    real_scale_yi = round(float(last_y), 2)
        except Exception:
            real_scale_yi = None

    return {
        "fund_code": code,
        "df": df_s[["date", "adj_nav", "unit_nav"]],
        "real_scale_yi": real_scale_yi,
        "inception_date": str(df_s["date"].iloc[0])[:10],
        "latest_nav_date": str(df_s["date"].iloc[-1])[:10],
        "nav_rows": int(len(df_s)),
    }


def sync_elite_nav_lakehouse(
    target_total: int = 360,
    workers: int = 2,
    jitter_range: Tuple[float, float] = (0.25, 0.55),
    resume: bool = True,
    force_refetch: bool = False,
    start_date: str = "2018-01-01",
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Any]:
    """
    第 2 层：防封禁离线建库（静态 CDN 单次请求 + 2 并发随机抖动 + 单基断点续传 + 403/429 熔断退避）。
    构建并落盘：
      - data/processed/market_elite_nav_matrix.parquet（A 股交易日轴对齐的真实复权净值矩阵）
      - data/processed/market_elite_meta.parquet（含真实单基规模、官方类型、10 桶标签、评级、经理、费率）
      - data/processed/market_elite_sync_status.json（湖仓状态元数据）
    """
    t0 = time.monotonic()
    CACHE_ELITE_DIR.mkdir(parents=True, exist_ok=True)
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

    cand_df, funnel_stats = build_local_five_table_screened_candidates(target_total=target_total, require_3y=True)
    codes = cand_df["fund_code"].tolist()
    total = len(codes)

    meta_cache_path = CACHE_ELITE_DIR / "_scale_meta_cache.json"
    scale_cache: Dict[str, Dict[str, Any]] = {}
    if meta_cache_path.exists():
        try:
            scale_cache = json.loads(meta_cache_path.read_text(encoding="utf-8"))
        except Exception:
            scale_cache = {}

    to_fetch: List[str] = []
    cached_hits = 0
    for c in codes:
        fp = CACHE_ELITE_DIR / f"{c}.parquet"
        if resume and (not force_refetch) and fp.exists() and c in scale_cache:
            cached_hits += 1
        else:
            to_fetch.append(c)

    if progress_cb:
        progress_cb(cached_hits, total, f"命中断点续传缓存 {cached_hits}/{total} 只，待礼貌采集 {len(to_fetch)} 只...")

    # 防封禁熔断器状态
    cb_lock = threading.Lock()
    state = {"consecutive_blocks": 0, "aborted": False, "fetched": 0, "failed": 0}

    def _polite_worker(code: str) -> Optional[Dict[str, Any]]:
        with cb_lock:
            if state["aborted"]:
                return None
        # 随机抖动降低 QPS 峰值
        time.sleep(random.uniform(jitter_range[0], jitter_range[1]))
        for attempt in range(2):
            with cb_lock:
                if state["aborted"]:
                    return None
            try:
                res = _fetch_pingzhongdata_adjusted_nav(code, timeout=10)
                with cb_lock:
                    state["consecutive_blocks"] = 0
                return res
            except urllib.error.HTTPError as he:
                if he.code in (403, 429):
                    with cb_lock:
                        state["consecutive_blocks"] += 1
                        if state["consecutive_blocks"] >= 3:
                            state["aborted"] = True
                            return None
                    time.sleep(3.0 * (attempt + 1))
                else:
                    return None
            except Exception:
                if attempt == 0:
                    time.sleep(0.8)
                else:
                    return None
        return None

    done_count = cached_hits
    if to_fetch:
        with ThreadPoolExecutor(max_workers=max(1, min(3, int(workers)))) as pool:
            futs = {pool.submit(_polite_worker, c): c for c in to_fetch}
            for fut in as_completed(futs):
                code = futs[fut]
                res = None
                try:
                    res = fut.result()
                except Exception:
                    res = None
                done_count += 1
                if res is not None:
                    try:
                        atomic_write_parquet(res["df"], CACHE_ELITE_DIR / f"{code}.parquet", index=False)
                        scale_cache[code] = {
                            "real_scale_yi": res["real_scale_yi"],
                            "inception_date": res["inception_date"],
                            "latest_nav_date": res["latest_nav_date"],
                            "nav_rows": res["nav_rows"],
                        }
                        state["fetched"] += 1
                    except Exception:
                        state["failed"] += 1
                else:
                    state["failed"] += 1

                if done_count % 25 == 0 or done_count == total:
                    try:
                        meta_cache_path.write_text(json.dumps(scale_cache, ensure_ascii=False, indent=2), encoding="utf-8")
                    except Exception:
                        pass
                    if progress_cb:
                        progress_cb(done_count, total, f"已同步 {done_count}/{total} 只（新增 {state['fetched']}，失败 {state['failed']}）")

        try:
            meta_cache_path.write_text(json.dumps(scale_cache, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    # 3. 汇总构建对齐后的真实复权净值矩阵（统一对齐至 A 股交易日轴并 ffill(limit=5) 处理 QDII T+2 滞后）
    return _assemble_lakehouse_parquet(
        cand_df=cand_df,
        scale_cache=scale_cache,
        funnel_stats=funnel_stats,
        start_date=start_date,
        elapsed_sec=round(time.monotonic() - t0, 2),
        aborted_by_circuit_breaker=state["aborted"],
        fetched_new=state["fetched"],
        failed_count=state["failed"],
    )


def _assemble_lakehouse_parquet(
    cand_df: pd.DataFrame,
    scale_cache: Dict[str, Dict[str, Any]],
    funnel_stats: Dict[str, Any],
    start_date: str = "2018-01-01",
    elapsed_sec: float = 0.0,
    aborted_by_circuit_breaker: bool = False,
    fetched_new: int = 0,
    failed_count: int = 0,
) -> Dict[str, Any]:
    """将单基断点缓存组装为对齐的统一 Parquet 湖仓，并落实真实单基规模过滤（主动 ≥5 亿 / 被动 ≥2 亿）。"""
    # 读取 A 股官方交易日轴（以 aligned_matrix_total_return.parquet 为主干，再并入最新交易日）
    ref_dates: List[pd.Timestamp] = []
    mat_p = PROCESSED_DIR / "aligned_matrix_total_return.parquet"
    if mat_p.exists():
        try:
            ref_df = pd.read_parquet(mat_p, columns=["date"])
            ref_dates = pd.to_datetime(ref_df["date"]).dt.normalize().tolist()
        except Exception:
            ref_dates = []

    series_map: Dict[str, pd.Series] = {}
    meta_rows: List[Dict[str, Any]] = []
    start_ts = pd.Timestamp(start_date)
    all_dates_set = set(ref_dates)

    for _, row in cand_df.iterrows():
        code = str(row["fund_code"])
        fp = CACHE_ELITE_DIR / f"{code}.parquet"
        if not fp.exists():
            continue
        try:
            df_f = pd.read_parquet(fp)
            if df_f.empty or "date" not in df_f.columns or "adj_nav" not in df_f.columns:
                continue
            df_f["date"] = pd.to_datetime(df_f["date"]).dt.normalize()
            df_f = df_f[df_f["date"] >= start_ts].drop_duplicates(subset=["date"], keep="last").sort_values("date")
            if len(df_f) < 480:  # 至少约 2 年有效交易日历史
                continue
        except Exception:
            continue

        sc_info = scale_cache.get(code) or {}
        real_scale = sc_info.get("real_scale_yi")
        b10 = str(row["bucket_10"])
        fn_str = str(row.get("fund_name", ""))
        is_anchor = code in _ANCHOR_SEED_CODES
        min_scale = float(BUCKET_10_CONFIG.get(b10, {}).get("min_scale_yi", 2.0))
        if "发起" in fn_str:
            min_scale = max(min_scale, 5.0)

        # 落实真实单基规模硬门槛（排除百亿经理挂名下的迷你基与发起式清盘雷！核心标杆种子放行）
        if (not is_anchor) and (real_scale is not None) and float(real_scale) < min_scale:
            continue

        s = df_f.set_index("date")["adj_nav"].astype(float)
        # 归一化起点为 1.0（保留真实收益比例与每只基金真实的起始 NaN，不提前填充未成立日期！）
        if float(s.iloc[0]) > 0:
            s = s / float(s.iloc[0])
        series_map[code] = s
        all_dates_set.update(s.index.tolist())

        rec = row.to_dict()
        rec["real_scale_yi"] = real_scale
        rec["inception_date"] = sc_info.get("inception_date", str(df_f["date"].iloc[0])[:10])
        rec["latest_nav_date"] = sc_info.get("latest_nav_date", str(df_f["date"].iloc[-1])[:10])
        rec["valid_trading_days"] = int(len(df_f))
        rec["data_source"] = "eastmoney_pingzhongdata_adj"
        meta_rows.append(rec)

    if not series_map:
        raise RuntimeError("未能组装有效基金净值矩阵，请检查网络连接或断点缓存目录")

    # 仅保留真实有交易的日期（过滤周末）
    cal_index = pd.DatetimeIndex(sorted(d for d in all_dates_set if d >= start_ts and d.weekday() < 5))
    aligned_cols: Dict[str, pd.Series] = {}
    for code, s in series_map.items():
        reindexed = s.reindex(cal_index)
        # 只在基金真实成立日之后做最多 5 个交易日 ffill（解决 QDII T+2 与节假日错位），成立日前严格保持 NaN！
        first_valid = reindexed.first_valid_index()
        if first_valid is not None:
            reindexed.loc[first_valid:] = reindexed.loc[first_valid:].ffill(limit=5)
        aligned_cols[code] = reindexed
    nav_mat = pd.DataFrame(aligned_cols, index=cal_index)

    nav_out = _write_processed_path("market_elite_nav_matrix.parquet")
    meta_out = _write_processed_path("market_elite_meta.parquet")
    status_out = _write_processed_path("market_elite_sync_status.json")

    nav_mat.index.name = "date"
    atomic_write_parquet(nav_mat, nav_out)

    meta_df = pd.DataFrame(meta_rows).drop_duplicates(subset=["fund_code"]).reset_index(drop=True)
    meta_df["pool_selection_policy"] = "ex_ante_objective_v29"
    atomic_write_parquet(meta_df, meta_out, index=False)

    status = {
        "status": "ready",
        "synced_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "latest_date": str(nav_mat.index[-1])[:10],
        "start_date": str(nav_mat.index[0])[:10],
        "trading_days": int(len(nav_mat)),
        "elite_fund_count": int(len(meta_df)),
        "active_fund_count": int(meta_df["is_active_fund"].sum()) if "is_active_fund" in meta_df.columns else 0,
        "index_eligible_count": int(meta_df["is_index_eligible"].sum()) if "is_index_eligible" in meta_df.columns else 0,
        "bucket_counts": {str(k): int(v) for k, v in meta_df["bucket_10"].value_counts().items()},
        "funnel_stats": {
            **funnel_stats,
            "elite_lakehouse_funds": int(len(meta_df)),
        },
        "pool_selection_policy": "ex_ante_objective_v29",
        "fetched_new": int(fetched_new),
        "failed_count": int(failed_count),
        "aborted_by_circuit_breaker": bool(aborted_by_circuit_breaker),
        "elapsed_sec": elapsed_sec,
        "daily_sync_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    status_out.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")

    # 失效内存缓存
    with _LAKEHOUSE_MEM_LOCK:
        _LAKEHOUSE_MEM_CACHE["mtime"] = 0.0
        _LAKEHOUSE_MEM_CACHE["nav"] = None
        _LAKEHOUSE_MEM_CACHE["meta"] = None

    return status


def incremental_daily_sync(cooldown_minutes: int = 30, data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """
    防封禁盘后增量日更（360 只仅需 7~8 次 FundMNFInfo 批量 HTTP 请求，< 2 秒）：
    基于官方披露的 PDATE 与 NAVCHGRT 累乘复权追加最新交易日，绝不触发封禁、绝不引入分红伪回撤。
    支持传入自定义 data_dir（供沙盒测试与无人值守定时脚本显式指定路径）。
    """
    if data_dir is not None:
        proc_dir = Path(data_dir).resolve() / "processed"
        nav_in = proc_dir / "market_elite_nav_matrix.parquet"
        meta_in = proc_dir / "market_elite_meta.parquet"
        nav_out = nav_in
        status_out = proc_dir / "market_elite_sync_status.json"
    else:
        nav_in = _read_elite_nav_path()
        meta_in = _read_elite_meta_path()
        nav_out = _write_processed_path("market_elite_nav_matrix.parquet")
        status_out = _write_processed_path("market_elite_sync_status.json")
    if not nav_in.exists() or not meta_in.exists():
        return {"status": "not_initialized", "message": "精英净值湖仓尚未初始化，请先运行首次建库脚本。"}

    if data_dir is not None and status_out.exists():
        try:
            status_old = json.loads(status_out.read_text(encoding="utf-8"))
        except Exception:
            status_old = {}
    else:
        status_old = get_lakehouse_status()
    last_sync_s = status_old.get("daily_sync_at")
    if last_sync_s and cooldown_minutes > 0:
        try:
            last_dt = datetime.datetime.strptime(last_sync_s, "%Y-%m-%d %H:%M:%S")
            if (datetime.datetime.now() - last_dt).total_seconds() < cooldown_minutes * 60:
                return {
                    "status": "cooldown",
                    "message": f"距离上次日更不足 {cooldown_minutes} 分钟，已沿用最新湖仓快照（{status_old.get('latest_date')}）。",
                    "lakehouse": status_old,
                }
        except Exception:
            pass

    t0 = time.monotonic()
    nav_mat = pd.read_parquet(nav_in).sort_index()
    nav_mat.index = pd.to_datetime(nav_mat.index).normalize()
    meta_df = pd.read_parquet(meta_in)
    codes = [str(c) for c in nav_mat.columns]

    # 构建分资产跳变阈值映射（纯债/短债 3%、黄金 12%、权益/QDII 22%）
    code_jump_limit_pct: Dict[str, float] = {}
    if "fund_code" in meta_df.columns:
        for _, r in meta_df.iterrows():
            fc_m = str(r.get("fund_code", "")).strip().zfill(6)
            b10_m = str(r.get("bucket_10", "")).strip().lower()
            ac_m = str(r.get("asset_class", "equity")).strip().lower()
            if b10_m in ("pure_bond", "short_bond"):
                lim = ASSET_MAX_DAILY_JUMP["pure_bond"] * 100.0
            elif ac_m == "bond":
                lim = ASSET_MAX_DAILY_JUMP["bond"] * 100.0
            elif ac_m == "gold" or b10_m == "commodity_gold":
                lim = ASSET_MAX_DAILY_JUMP["gold"] * 100.0
            else:
                lim = ASSET_MAX_DAILY_JUMP["equity"] * 100.0
            code_jump_limit_pct[fc_m] = lim

    updates_by_date: Dict[pd.Timestamp, Dict[str, float]] = {}
    latest_pdate_by_code: Dict[str, pd.Timestamp] = {}
    buy_state_by_code: Dict[str, bool] = {}
    batch_size = 50
    requests_sent = 0
    total_batches = 0
    failed_batches = 0
    total_datas_rows = 0
    matched_datas_rows = 0
    max_pdate_seen = ""
    batch_errors: List[str] = []
    mnf_circuit_broken = False

    for i in range(0, len(codes), batch_size):
        total_batches += 1
        batch = codes[i : i + batch_size]
        batch_set = set(batch)
        url = (
            "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNFInfo"
            f"?pageIndex=1&pageSize={batch_size + 10}&plat=Android&appType=ttjj&product=EFund&Version=1&deviceid=agy2"
            f"&Fcodes={','.join(batch)}"
        )
        batch_ok = False
        last_err = ""
        err_code_nonzero = False
        for attempt, backoff in enumerate((0.0, 0.4), start=1):
            if backoff > 0:
                time.sleep(backoff)
            req = urllib.request.Request(url, headers={"User-Agent": runtime_paths.DEFAULT_HTTP_USER_AGENT})
            try:
                raw = urllib.request.urlopen(req, timeout=8).read().decode("utf-8", errors="ignore")
                requests_sent += 1
                payload = json.loads(raw) or {}
                err_code = payload.get("ErrCode")
                datas = payload.get("Datas") or []
                total_datas_rows += len(datas)
                if err_code not in (None, 0, "0"):
                    err_code_nonzero = True
                if not datas:
                    last_err = f"batch_{total_batches}_attempt_{attempt}: empty Datas (errCode={err_code})"
                    continue
                batch_matched = 0
                for d in datas:
                    fc = str(d.get("FCODE") or "").strip().zfill(6)
                    if not fc or fc not in batch_set or fc not in nav_mat.columns:
                        continue
                    batch_matched += 1
                    matched_datas_rows += 1
                    is_buy_s = str(d.get("ISBUY") or "").strip()
                    if is_buy_s in ("0", "1", "2", "4", "8", "9"):
                        buy_state_by_code[fc] = is_buy_s not in ("0", "4")
                    pdate = str(d.get("PDATE") or "").strip()[:10]
                    if len(pdate) == 10 and pdate > max_pdate_seen:
                        max_pdate_seen = pdate
                    chg_raw = d.get("NAVCHGRT")
                    if len(pdate) != 10 or chg_raw in (None, "", "--"):
                        continue
                    try:
                        dt = pd.Timestamp(pdate).normalize()
                        chg_pct = float(chg_raw)
                    except Exception:
                        continue
                    lim_pct = code_jump_limit_pct.get(fc, 22.0)
                    if -lim_pct <= chg_pct <= lim_pct:
                        updates_by_date.setdefault(dt, {})[fc] = chg_pct
                        latest_pdate_by_code[fc] = dt
                if batch_matched == 0:
                    last_err = f"batch_{total_batches}_attempt_{attempt}: mismatched Datas (got={len(datas)}, matched=0, errCode={err_code})"
                    continue
                batch_ok = True
                break
            except Exception as exc:
                last_err = f"batch_{total_batches}_attempt_{attempt}: {type(exc).__name__}: {str(exc)[:120]}"
                continue
        if not batch_ok:
            failed_batches += 1
            if last_err:
                batch_errors.append(last_err)
            if total_batches == 1 and (err_code_nonzero or matched_datas_rows == 0):
                mnf_circuit_broken = True
                break
        time.sleep(0.15)

    # 若主源失败、命中率不足 50% 或零有效匹配行，启用 pingzhongdata 并发通道补齐（避免单一接口退化/风控拖停）
    pingzhong_fallback_used = False
    pz_updated_codes = 0
    latest_completed_td = ""
    try:
        import remote_bundle_sync as _rbs
        latest_completed_td = str(_rbs._resolve_latest_completed_trade_date() or "").strip()[:10]
    except Exception:
        latest_completed_td = ""

    last_existing_s = str(pd.Timestamp(nav_mat.index[-1]).normalize())[:10]
    min_healthy_matches = max(1, int(len(codes) * 0.5))
    need_pz_fallback = (
        (total_batches > 0 and (failed_batches > 0 or matched_datas_rows < min_healthy_matches))
        or (bool(latest_completed_td) and last_existing_s < latest_completed_td and max_pdate_seen <= last_existing_s)
    )
    if need_pz_fallback and len(codes) > 0:
        pingzhong_fallback_used = True
        pz_deadline = time.monotonic() + 60.0
        pz_rows: Dict[pd.Timestamp, Dict[str, float]] = {}
        target_pz_codes = (
            codes
            if matched_datas_rows == 0
            else [
                fc for fc in codes
                if fc not in latest_pdate_by_code
                or (latest_completed_td and str(latest_pdate_by_code[fc])[:10] < latest_completed_td)
            ]
        )
        if not target_pz_codes:
            target_pz_codes = list(codes)

        def _fetch_one_pz(fc_item: str):
            if time.monotonic() >= pz_deadline:
                return fc_item, None
            try:
                pz = _fetch_pingzhongdata_adjusted_nav(fc_item, timeout=6)
                df_pz = pz.get("df")
                if df_pz is None or df_pz.empty:
                    return fc_item, None
                df_pz = df_pz.copy()
                df_pz["date"] = pd.to_datetime(df_pz["date"]).dt.normalize()
                df_pz = df_pz.drop_duplicates(subset=["date"], keep="last").set_index("date").sort_index()
                return fc_item, df_pz
            except Exception:
                return fc_item, None

        from concurrent.futures import ThreadPoolExecutor as _TPE, as_completed as _as_comp
        with _TPE(max_workers=12) as _pool:
            futs = [_pool.submit(_fetch_one_pz, fc) for fc in target_pz_codes]
            for fut in _as_comp(futs):
                fc_i, df_pz = fut.result()
                if df_pz is None or df_pz.empty:
                    continue
                last_ok = nav_mat[fc_i].last_valid_index()
                if last_ok is None:
                    continue
                last_ok_ts = pd.Timestamp(last_ok).normalize()
                if last_ok_ts not in df_pz.index:
                    continue
                base_adj = float(df_pz.at[last_ok_ts, "adj_nav"])
                base_mat = float(nav_mat.at[last_ok_ts, fc_i])
                if base_adj <= 0 or base_mat <= 0:
                    continue
                newer_df = df_pz.loc[df_pz.index > last_ok_ts]
                if newer_df.empty:
                    continue
                prev_adj = base_adj
                fc_had_update = False
                for dt_n, row_n in newer_df.iterrows():
                    cur_adj = float(row_n.get("adj_nav", 0.0) or 0.0)
                    if cur_adj <= 0 or prev_adj <= 0:
                        continue
                    chg_pct = (cur_adj / prev_adj - 1.0) * 100.0
                    prev_adj = cur_adj
                    lim_pct = code_jump_limit_pct.get(fc_i, 22.0)
                    if -lim_pct <= chg_pct <= lim_pct:
                        pz_rows.setdefault(pd.Timestamp(dt_n).normalize(), {})[fc_i] = chg_pct
                        fc_had_update = True
                        dt_s = str(pd.Timestamp(dt_n).normalize())[:10]
                        if dt_s > max_pdate_seen:
                            max_pdate_seen = dt_s
                if fc_had_update:
                    pz_updated_codes += 1

        for dt_p, fc_map in pz_rows.items():
            updates_by_date.setdefault(dt_p, {})
            for fc_k, chg_v in fc_map.items():
                updates_by_date[dt_p].setdefault(fc_k, chg_v)

    # 若主源无有效匹配且兜底亦无任何更新，严禁伪装成 ok/partial 静默过关！
    if total_batches > 0 and matched_datas_rows == 0 and not updates_by_date:
        return {
            "status": "error",
            "sync_channel": "pingzhongdata_concurrent" if pingzhong_fallback_used else "eastmoney_mnf",
            "error": f"EastMoney FundMNFInfo returned 0 matched rows ({failed_batches}/{total_batches} failed, raw_rows={total_datas_rows}, circuit_broken={mnf_circuit_broken}) and pingzhongdata fallback yielded no updates",
            "requests_sent": requests_sent,
            "failed_batches": failed_batches,
            "total_batches": total_batches,
            "total_datas_rows": total_datas_rows,
            "matched_datas_rows": matched_datas_rows,
            "max_pdate_seen": max_pdate_seen,
            "batch_errors": batch_errors[:5],
            "pingzhong_fallback_used": pingzhong_fallback_used,
            "pz_updated_codes": pz_updated_codes,
            "appended_days": 0,
            "updated_cells": 0,
            "elapsed_ms": int(round((time.monotonic() - t0) * 1000)),
            "lakehouse": status_old,
        }

    appended_days = 0
    updated_cells = 0
    backfilled_holes = 0
    last_existing = pd.Timestamp(nav_mat.index[-1]).normalize()
    recent_window_start = pd.Timestamp(nav_mat.index[-min(5, len(nav_mat))]).normalize()

    for dt in sorted(updates_by_date.keys()):
        if dt > last_existing:
            prev_row = nav_mat.iloc[-1].copy()
            # 新日期对尚未公布当日官方净值的晚出/QDII基金保持 NaN（而非静默 ffill），便于次日空洞回填！
            new_row = pd.Series(np.nan, index=nav_mat.columns, dtype=float)
            for fc, chg_pct in updates_by_date[dt].items():
                prev_val = prev_row.get(fc)
                if pd.isna(prev_val):
                    s_valid = nav_mat[fc].dropna()
                    prev_val = float(s_valid.iloc[-1]) if not s_valid.empty else np.nan
                if pd.notna(prev_val) and float(prev_val) > 0:
                    new_row[fc] = float(prev_val) * (1.0 + chg_pct / 100.0)
                    updated_cells += 1
            nav_mat.loc[dt] = new_row
            appended_days += 1
        elif dt >= recent_window_start:
            # 允许在最近 5 个交易日内补填晚出净值 / QDII 空洞（根治单调过滤永久丢天漏洞）
            if dt not in nav_mat.index:
                continue
            pos = int(nav_mat.index.get_loc(dt))
            if pos <= 0:
                continue
            for fc, chg_pct in updates_by_date[dt].items():
                cur_cell = nav_mat.at[dt, fc]
                prev_col = nav_mat[fc].iloc[:pos].dropna()
                if prev_col.empty:
                    continue
                prev_val = float(prev_col.iloc[-1])
                if prev_val <= 0:
                    continue
                # 若当日单元格为空洞 (NaN) 或此前仅被动平盘前向填充，予以真实官方涨跌幅回补
                if pd.isna(cur_cell) or abs(float(cur_cell) - prev_val) < 1e-12:
                    nav_mat.at[dt, fc] = prev_val * (1.0 + chg_pct / 100.0)
                    updated_cells += 1
                    backfilled_holes += 1

    # 对滞后 >= 2 个交易日的晚出/QDII基金触发轻量 pingzhongdata 补洞（每次最多回补 12 只控耗时）
    pingzhong_backfilled = 0
    if len(nav_mat) >= 3:
        lag_cutoff = pd.Timestamp(nav_mat.index[-3]).normalize()
        lagging_codes = [
            fc for fc in codes
            if nav_mat[fc].last_valid_index() is not None
            and pd.Timestamp(nav_mat[fc].last_valid_index()).normalize() <= lag_cutoff
        ]
        for fc in lagging_codes[:12]:
            try:
                pz = _fetch_pingzhongdata_adjusted_nav(fc, timeout=6)
                df_pz = pz.get("df")
                if df_pz is None or df_pz.empty:
                    continue
                df_pz["date"] = pd.to_datetime(df_pz["date"]).dt.normalize()
                df_pz = df_pz.drop_duplicates(subset=["date"], keep="last").set_index("date").sort_index()
                last_ok = pd.Timestamp(nav_mat[fc].last_valid_index()).normalize()
                if last_ok in df_pz.index and float(df_pz.at[last_ok, "adj_nav"]) > 0:
                    scale_ratio = float(nav_mat.at[last_ok, fc]) / float(df_pz.at[last_ok, "adj_nav"])
                    for dt_idx in nav_mat.index[nav_mat.index > last_ok]:
                        if dt_idx in df_pz.index and pd.isna(nav_mat.at[dt_idx, fc]):
                            nav_mat.at[dt_idx, fc] = float(df_pz.at[dt_idx, "adj_nav"]) * scale_ratio
                            updated_cells += 1
                            backfilled_holes += 1
                    pingzhong_backfilled += 1
            except Exception:
                continue

    if appended_days > 0 or backfilled_holes > 0:
        nav_mat = nav_mat.sort_index()
        nav_mat.index.name = "date"
        atomic_write_parquet(nav_mat, nav_out)
        with _LAKEHOUSE_MEM_LOCK:
            _LAKEHOUSE_MEM_CACHE["mtime"] = 0.0

    # 同步刷新湖仓元数据中的申购开关与最新 fund_trading_rules 限额（0 额外网络请求，防止停申基金继续被推荐）
    meta_rules_updated = 0
    try:
        merged_meta = _merge_latest_trading_rules_into_meta(meta_df.copy())
        if buy_state_by_code and "fund_code" in merged_meta.columns:
            for idx_m, row_m in merged_meta.iterrows():
                fc_chk = str(row_m.get("fund_code", "")).strip().zfill(6)
                if fc_chk in buy_state_by_code and buy_state_by_code[fc_chk] is False:
                    if bool(row_m.get("is_purchase_allowed", True)) is not False or "暂停" not in str(row_m.get("purchase_status", "")):
                        merged_meta.at[idx_m, "is_purchase_allowed"] = False
                        merged_meta.at[idx_m, "purchase_status"] = "暂停申购"
                        meta_rules_updated += 1
        meta_out = meta_in if data_dir is not None else _write_processed_path("market_elite_meta.parquet")
        if meta_rules_updated > 0 or appended_days > 0:
            atomic_write_parquet(merged_meta, meta_out, index=False)
            with _LAKEHOUSE_MEM_LOCK:
                _LAKEHOUSE_MEM_CACHE["mtime"] = 0.0
    except Exception:
        pass

    latest_nav_after_sync = str(nav_mat.index[-1])[:10]
    pz_recovered = bool(
        pingzhong_fallback_used
        and (appended_days > 0 or backfilled_holes > 0 or (latest_completed_td and latest_nav_after_sync >= latest_completed_td))
    )
    if (failed_batches == 0 and matched_datas_rows >= min_healthy_matches) or pz_recovered:
        final_status = "ok"
    elif matched_datas_rows == 0 and appended_days == 0 and backfilled_holes == 0:
        final_status = "error"
    else:
        final_status = "partial"

    if pingzhong_fallback_used and matched_datas_rows == 0:
        sync_channel = "pingzhongdata_concurrent"
    elif pingzhong_fallback_used:
        sync_channel = "eastmoney_mnf+pingzhongdata"
    else:
        sync_channel = "eastmoney_mnf"

    status_old["latest_date"] = latest_nav_after_sync
    status_old["trading_days"] = int(len(nav_mat))
    status_old["daily_sync_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    status_old["sync_channel"] = sync_channel
    status_old["last_daily_requests"] = requests_sent
    status_old["last_daily_appended_days"] = appended_days
    status_old["last_daily_backfilled_holes"] = backfilled_holes
    status_old["last_daily_failed_batches"] = failed_batches
    status_old["last_daily_total_datas_rows"] = total_datas_rows
    status_old["last_daily_matched_datas_rows"] = matched_datas_rows
    status_old["last_daily_max_pdate_seen"] = max_pdate_seen
    status_old["last_daily_pingzhong_fallback_used"] = pingzhong_fallback_used
    status_old["last_daily_pz_updated_codes"] = pz_updated_codes
    if final_status == "ok":
        status_old.pop("last_daily_batch_errors", None)
    elif batch_errors:
        status_old["last_daily_batch_errors"] = batch_errors[:5]
    status_out.parent.mkdir(parents=True, exist_ok=True)
    status_out.write_text(
        json.dumps(status_old, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    return {
        "status": final_status,
        "sync_channel": sync_channel,
        "requests_sent": requests_sent,
        "total_batches": total_batches,
        "failed_batches": failed_batches,
        "total_datas_rows": total_datas_rows,
        "matched_datas_rows": matched_datas_rows,
        "max_pdate_seen": max_pdate_seen,
        "batch_errors": [] if final_status == "ok" else batch_errors[:5],
        "pingzhong_fallback_used": pingzhong_fallback_used,
        "pz_updated_codes": pz_updated_codes,
        "appended_days": appended_days,
        "updated_cells": updated_cells,
        "backfilled_holes": backfilled_holes,
        "pingzhong_backfilled": pingzhong_backfilled,
        "elapsed_ms": int(round((time.monotonic() - t0) * 1000)),
        "lakehouse": status_old,
    }


def load_elite_lakehouse() -> Tuple[Optional[pd.DataFrame], Optional[pd.DataFrame], Dict[str, Any]]:
    """高速内存缓存读取本地全市场精英复权净值矩阵与元数据表（< 5ms 热读，全面响应 AGY2_DATA_DIR / AGY2_SEED_DIR）。"""
    nav_p = _read_elite_nav_path()
    meta_p = _read_elite_meta_path()
    if not nav_p.exists() or not meta_p.exists():
        return None, None, {"status": "not_initialized"}

    cache_key = f"{nav_p}|{meta_p}"
    mtime = nav_p.stat().st_mtime + meta_p.stat().st_mtime
    with _LAKEHOUSE_MEM_LOCK:
        if (
            _LAKEHOUSE_MEM_CACHE["nav"] is not None
            and _LAKEHOUSE_MEM_CACHE.get("key") == cache_key
            and abs(_LAKEHOUSE_MEM_CACHE["mtime"] - mtime) < 1e-6
        ):
            return _LAKEHOUSE_MEM_CACHE["nav"], _LAKEHOUSE_MEM_CACHE["meta"], get_lakehouse_status()

    nav_df = pd.read_parquet(nav_p)
    nav_df.index = pd.to_datetime(nav_df.index)
    meta_df = pd.read_parquet(meta_p)
    meta_df["fund_code"] = meta_df["fund_code"].astype(str).str.strip().str.zfill(6)

    with _LAKEHOUSE_MEM_LOCK:
        _LAKEHOUSE_MEM_CACHE["key"] = cache_key
        _LAKEHOUSE_MEM_CACHE["mtime"] = mtime
        _LAKEHOUSE_MEM_CACHE["nav"] = nav_df
        _LAKEHOUSE_MEM_CACHE["meta"] = meta_df

    return nav_df, meta_df, get_lakehouse_status()


def get_lakehouse_status() -> Dict[str, Any]:
    status_p = _read_elite_status_path()
    if status_p.exists():
        try:
            return json.loads(status_p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"status": "not_initialized", "elite_fund_count": 0}


def import_wind_nav_file(input_path: Path) -> Dict[str, Any]:
    """
    Wind 离线导数可选导入适配器：
    接受长表 CSV/Parquet（列：date, fund_code, adj_nav [, real_scale_yi]）或宽表（index=date, columns=fund_code），
    标准化合入本地 market_elite_nav_matrix.parquet，零强依赖 WindPy 运行时。
    """
    p = Path(input_path)
    if not p.exists():
        raise FileNotFoundError(f"Wind 导出文件不存在: {p}")
    df_in = pd.read_parquet(p) if p.suffix.lower() == ".parquet" else pd.read_csv(p)
    if {"date", "fund_code", "adj_nav"}.issubset(df_in.columns):
        df_in["date"] = pd.to_datetime(df_in["date"]).dt.normalize()
        df_in["fund_code"] = df_in["fund_code"].astype(str).str.replace(".OF", "", regex=False).str.strip().str.zfill(6)
        wide = df_in.pivot_table(index="date", columns="fund_code", values="adj_nav", aggfunc="last").sort_index()
    else:
        date_col = "date" if "date" in df_in.columns else df_in.columns[0]
        df_in[date_col] = pd.to_datetime(df_in[date_col]).dt.normalize()
        wide = df_in.set_index(date_col).sort_index()
        wide.columns = [str(c).replace(".OF", "").strip().zfill(6) for c in wide.columns]

    # 归一化各列起点为 1.0 并合入现有精英矩阵
    for c in wide.columns:
        s = pd.to_numeric(wide[c], errors="coerce")
        fv = s.first_valid_index()
        if fv is not None and float(s.loc[fv]) > 0:
            s.loc[fv:] = s.loc[fv:].ffill(limit=5) / float(s.loc[fv])
        wide[c] = s

    nav_in = _read_elite_nav_path()
    if nav_in.exists():
        old = pd.read_parquet(nav_in)
        old.index = pd.to_datetime(old.index)
        merged = old.combine_first(wide)
        for c in wide.columns:
            merged[c] = wide[c].combine_first(merged[c]) if c in merged.columns else wide[c]
    else:
        merged = wide

    merged = merged.sort_index()
    atomic_write_parquet(merged, _write_processed_path("market_elite_nav_matrix.parquet"))
    with _LAKEHOUSE_MEM_LOCK:
        _LAKEHOUSE_MEM_CACHE["mtime"] = 0.0
    return {"status": "imported", "imported_funds": int(wide.shape[1]), "total_lakehouse_funds": int(merged.shape[1]), "rows": int(len(merged))}


def _merge_latest_trading_rules_into_meta(meta_df: pd.DataFrame) -> pd.DataFrame:
    """将本地最新 master/fund_trading_rules.parquet 的申购状态、单日限额与费率合入湖仓元数据。"""
    rul_p = runtime_paths.resolve_data_file("master/fund_trading_rules.parquet")
    if not rul_p.exists():
        return meta_df
    try:
        rul = pd.read_parquet(rul_p)
        rul["fund_code"] = rul["symbol"].astype(str).str.strip().str.zfill(6)
        keep_cols = [
            c for c in ("fund_code", "is_purchase_allowed", "daily_limit_amount", "est_total_operating_fee", "purchase_status")
            if c in rul.columns
        ]
        rul_sub = rul[keep_cols].drop_duplicates(subset=["fund_code"]).set_index("fund_code")
        out = meta_df.copy()
        out["fund_code"] = out["fund_code"].astype(str).str.strip().str.zfill(6)
        for col in keep_cols:
            if col == "fund_code":
                continue
            mapped = out["fund_code"].map(rul_sub[col])
            if col in out.columns:
                out[col] = mapped.combine_first(out[col])
            else:
                out[col] = mapped
        return out
    except Exception:
        return meta_df


def reclassify_and_clean_existing_lakehouse(prune_mini_sponsor: bool = False) -> Dict[str, Any]:
    """
    原位重分类并净化已有本地真净值湖仓（0 全量重爬，< 0.5 秒）：
      1. 合入最新 master/fund_trading_rules.parquet 的申购状态、单日限额与费率；
      2. 全量重跑 classify_fund_bucket_10 / is_index_style_fund（消灭假海外、假黄金、高费油气 FOF 进指数池）；
      3. 物理清除全部锁定期/滚动持有/外币份额/纯场内 ETF 列（从 nav_matrix 与 meta 同步移除）；
      4. 同步更新 market_elite_sync_status.json 并失效内存缓存。
    """
    nav_in = _read_elite_nav_path()
    meta_in = _read_elite_meta_path()
    if not nav_in.exists() or not meta_in.exists():
        return {"status": "not_initialized", "removed_count": 0, "remaining_count": 0}

    nav_df = pd.read_parquet(nav_in)
    nav_df.index = pd.to_datetime(nav_df.index)
    meta_df = pd.read_parquet(meta_in)
    meta_df["fund_code"] = meta_df["fund_code"].astype(str).str.strip().str.zfill(6)
    meta_df = _merge_latest_trading_rules_into_meta(meta_df)

    removed_codes: List[str] = []
    keep_rows: List[Dict[str, Any]] = []
    for _, row in meta_df.iterrows():
        rec = row.to_dict()
        fc = str(rec.get("fund_code", "")).strip().zfill(6)
        fn = str(rec.get("fund_name", "")).strip()
        ft = str(rec.get("fund_type", "")).strip()
        ps = str(rec.get("purchase_status", "")).strip()
        fee = rec.get("est_total_operating_fee", 0.6)
        try:
            fee_f = float(fee) if fee is not None and pd.notna(fee) else 0.6
        except Exception:
            fee_f = 0.6

        if fc not in nav_df.columns:
            removed_codes.append(fc)
            continue
        if is_lockup_or_banned_fund(fn, fc, ps):
            removed_codes.append(fc)
            continue

        b10 = classify_fund_bucket_10(ft, fn, fc, ps)
        if b10 in ("EXCLUDE_MONEY", "EXCLUDE_EXCHANGE_ONLY"):
            removed_codes.append(fc)
            continue

        if prune_mini_sponsor and ("发起" in fn) and (fc not in _ANCHOR_SEED_CODES):
            sc = rec.get("real_scale_yi")
            if sc is not None and pd.notna(sc) and float(sc) < 5.0:
                removed_codes.append(fc)
                continue

        cfg = BUCKET_10_CONFIG.get(b10, {})
        rec["bucket_10"] = b10
        rec["bucket_label"] = str(cfg.get("label", "核心配置"))
        rec["asset_class"] = str(cfg.get("asset_class", "equity"))
        rec["is_active_fund"] = bool(cfg.get("is_active", False)) or (b10 == "overseas_qdii" and not is_index_style_fund(ft, fn, b10, fee_f))
        rec["is_index_eligible"] = bool(is_index_style_fund(ft, fn, b10, fee_f))
        keep_rows.append(rec)

    clean_meta = pd.DataFrame(keep_rows).drop_duplicates(subset=["fund_code"]).reset_index(drop=True)
    keep_codes = [c for c in clean_meta["fund_code"].tolist() if c in nav_df.columns]
    clean_nav = nav_df[keep_codes].sort_index()
    clean_nav.index.name = "date"

    atomic_write_parquet(clean_nav, _write_processed_path("market_elite_nav_matrix.parquet"))
    atomic_write_parquet(clean_meta, _write_processed_path("market_elite_meta.parquet"), index=False)

    status_old = get_lakehouse_status()
    status_old["status"] = "ready"
    status_old["latest_date"] = str(clean_nav.index[-1])[:10] if len(clean_nav) else ""
    status_old["start_date"] = str(clean_nav.index[0])[:10] if len(clean_nav) else ""
    status_old["trading_days"] = int(len(clean_nav))
    status_old["elite_fund_count"] = int(len(clean_meta))
    status_old["active_fund_count"] = int(clean_meta["is_active_fund"].sum()) if "is_active_fund" in clean_meta.columns else 0
    status_old["index_eligible_count"] = int(clean_meta["is_index_eligible"].sum()) if "is_index_eligible" in clean_meta.columns else 0
    status_old["bucket_counts"] = {str(k): int(v) for k, v in clean_meta["bucket_10"].value_counts().items()}
    status_old["reclassified_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _write_processed_path("market_elite_sync_status.json").write_text(
        json.dumps(status_old, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    with _LAKEHOUSE_MEM_LOCK:
        _LAKEHOUSE_MEM_CACHE["mtime"] = 0.0
        _LAKEHOUSE_MEM_CACHE["nav"] = None
        _LAKEHOUSE_MEM_CACHE["meta"] = None

    return {
        "status": "cleaned",
        "removed_count": len(removed_codes),
        "removed_codes": removed_codes,
        "remaining_count": int(len(clean_meta)),
        "bucket_counts": status_old["bucket_counts"],
    }


def topup_targeted_lakehouse_funds(
    extra_codes: Optional[List[str]] = None,
    workers: int = 3,
    min_days: int = 360,
) -> Dict[str, Any]:
    """
    轻量定向补强本地精英湖仓（默认补齐 ~12 只高流动性大厂开放中短债 + ~6 只高限额开申大厂全球 QDII，耗时 < 8 秒）：
    通过静态 CDN pingzhongdata 拉取红利再投资复权净值并合入现有矩阵，随后自动执行一次原位重分类清洗。
    """
    nav_in = _read_elite_nav_path()
    meta_in = _read_elite_meta_path()
    if not nav_in.exists() or not meta_in.exists():
        return {"status": "not_initialized", "added": []}

    nav_df = pd.read_parquet(nav_in)
    nav_df.index = pd.to_datetime(nav_df.index)
    meta_df = pd.read_parquet(meta_in)
    meta_df["fund_code"] = meta_df["fund_code"].astype(str).str.strip().str.zfill(6)
    existing = set(nav_df.columns.astype(str).tolist())

    targets = [str(c).strip().zfill(6) for c in (extra_codes or _DEFAULT_TOPUP_CODES)]
    to_fetch = [c for c in dict.fromkeys(targets) if c not in existing]
    if not to_fetch:
        clean_res = reclassify_and_clean_existing_lakehouse()
        return {"status": "ok", "added": [], "failed": [], "clean": clean_res}

    # 从全市场目录表和规则表查静态元数据
    cat_map: Dict[str, Dict[str, Any]] = {}
    cat_p = runtime_paths.resolve_data_file("master/fund_catalog.parquet")
    if cat_p.exists():
        cat = pd.read_parquet(cat_p)
        cat["fund_code"] = cat["symbol"].astype(str).str.strip().str.zfill(6)
        cat_map = {r["fund_code"]: r.to_dict() for _, r in cat.drop_duplicates("fund_code").iterrows()}

    rul_map: Dict[str, Dict[str, Any]] = {}
    rul_p = runtime_paths.resolve_data_file("master/fund_trading_rules.parquet")
    if rul_p.exists():
        rul = pd.read_parquet(rul_p)
        rul["fund_code"] = rul["symbol"].astype(str).str.strip().str.zfill(6)
        rul_map = {r["fund_code"]: r.to_dict() for _, r in rul.drop_duplicates("fund_code").iterrows()}

    added_codes: List[str] = []
    failed_codes: List[str] = []
    new_meta_rows: List[Dict[str, Any]] = []
    cal_index = nav_df.index

    def _fetch_one(code: str) -> Tuple[str, Optional[Dict[str, Any]]]:
        time.sleep(random.uniform(0.15, 0.35))
        try:
            return code, _fetch_pingzhongdata_adjusted_nav(code, timeout=10)
        except Exception:
            return code, None

    with ThreadPoolExecutor(max_workers=max(1, min(3, int(workers)))) as pool:
        results = list(pool.map(_fetch_one, to_fetch))

    for code, res in results:
        if res is None:
            failed_codes.append(code)
            continue
        df_f = res["df"]
        if len(df_f) < min_days:
            failed_codes.append(code)
            continue
        c_info = cat_map.get(code) or {}
        r_info = rul_map.get(code) or {}
        fn = str(r_info.get("fund_name") or c_info.get("fund_name") or code)
        ft = str(r_info.get("fund_type") or c_info.get("fund_type") or "")
        ps = str(r_info.get("purchase_status") or "开放申购")
        if is_lockup_or_banned_fund(fn, code, ps):
            failed_codes.append(code)
            continue

        s = df_f.set_index("date")["adj_nav"].astype(float)
        s = s[s.index >= cal_index[0]]
        if len(s) < min_days or float(s.iloc[0]) <= 0:
            failed_codes.append(code)
            continue
        s = s / float(s.iloc[0])
        reindexed = s.reindex(cal_index)
        fv = reindexed.first_valid_index()
        if fv is not None:
            reindexed.loc[fv:] = reindexed.loc[fv:].ffill(limit=5)
        nav_df[code] = reindexed

        fee_v = float(r_info.get("est_total_operating_fee") if pd.notna(r_info.get("est_total_operating_fee")) else 0.4)
        b10 = classify_fund_bucket_10(ft, fn, code, ps)
        cfg = BUCKET_10_CONFIG.get(b10, {})
        new_meta_rows.append({
            "fund_code": code,
            "fund_name": fn,
            "fund_type": ft,
            "bucket_10": b10,
            "bucket_label": str(cfg.get("label", "核心配置")),
            "asset_class": str(cfg.get("asset_class", "bond")),
            "is_active_fund": bool(cfg.get("is_active", False)),
            "is_index_eligible": bool(is_index_style_fund(ft, fn, b10, fee_v)),
            "is_purchase_allowed": bool(r_info.get("is_purchase_allowed", True)),
            "daily_limit_amount": float(r_info.get("daily_limit_amount") if pd.notna(r_info.get("daily_limit_amount")) else 1e10),
            "est_total_operating_fee": fee_v,
            "purchase_status": ps,
            "real_scale_yi": res.get("real_scale_yi"),
            "inception_date": res.get("inception_date", ""),
            "latest_nav_date": res.get("latest_nav_date", ""),
            "valid_trading_days": int(len(df_f)),
            "data_source": "eastmoney_pingzhongdata_adj",
        })
        added_codes.append(code)

    if new_meta_rows:
        meta_df = pd.concat([meta_df, pd.DataFrame(new_meta_rows)], ignore_index=True).drop_duplicates(subset=["fund_code"], keep="last")
        nav_df.index.name = "date"
        atomic_write_parquet(nav_df, _write_processed_path("market_elite_nav_matrix.parquet"))
        atomic_write_parquet(meta_df, _write_processed_path("market_elite_meta.parquet"), index=False)

    clean_res = reclassify_and_clean_existing_lakehouse()
    return {"status": "ok", "added": added_codes, "failed": failed_codes, "clean": clean_res}
