# -*- coding: utf-8 -*-
"""
AGY2 v2.8.7 Regression Gate:
1. Domestic S&P/Dow-branded A-share funds (e.g. 008163 标普中国A股红利低波50, 501029) MUST NOT be misclassified as QDII / gb_inx
2. True US QDII funds (050025 标普500, 017436 纳指100) MUST remain classified as QDII
3. Paper trading _solve_oos_tier_weights isolates HK bank (006809) into dividend sleeve and allocates true growth/tech sleeve to C3/C4/C5
4. goal_driven_selector _enforce_exact_fund_bounds enforces C3>=10% / C4>=18% / C5>=25% growth floor (exempting dividend_defense)
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "AGY2_FundAdvisory"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def test_domestic_sp_a_share_never_misclassified_as_qdii():
    from portfolio_manager import PortfolioManager
    import paper_trading_verifier as ptv
    import valuation_engine as ve

    # Domestic A-share funds branded with S&P / Dow / MSCI
    domestic_cases = [
        ("008163", "南方标普中国A股大盘红利低波50ETF联接A"),
        ("008164", "南方标普红利低波50ETF联接C"),
        ("501029", "华宝标普中国A股红利机会LOF A"),
    ]
    for code, name in domestic_cases:
        assert PortfolioManager.is_domestic_branded_a_share(name) is True
        assert PortfolioManager.is_qdii_fund(code, name) is False
        assert PortfolioManager.get_fund_valuation_reliability_tag(code, name) == "指数高准度"
        assert ptv._is_qdii_asset(code, {code: {"asset_class": "equity", "bucket_10": "dividend_value", "fund_name": name}}) is False
        assert ve.FEEDER_AND_STANDARD_INDEX_MAPPING.get(code) == "H30269"

    # True US QDII funds MUST remain QDII
    qdii_cases = [
        ("050025", "博时标普500ETF联接A"),
        ("017436", "华安纳斯达克100ETF联接A"),
        ("012920", "易方达全球成长精选混合(QDII)人民币A"),
    ]
    for code, name in qdii_cases:
        assert PortfolioManager.is_domestic_branded_a_share(name) is False
        assert PortfolioManager.is_qdii_fund(code, name) is True
        assert ptv._is_qdii_asset(code, {code: {"asset_class": "qdii", "bucket_10": "overseas_qdii", "fund_name": name}}) is True


def test_paper_trading_oos_weights_isolate_hk_bank_and_allocate_growth_sleeve():
    import paper_trading_verifier as ptv

    dates = pd.bdate_range("2024-01-02", periods=260)
    rng = np.random.default_rng(7)
    nav_df = pd.DataFrame(
        {
            "006210": np.cumprod(1.0 + rng.normal(0.00015, 0.0008, len(dates))),
            "400030": np.cumprod(1.0 + rng.normal(0.00012, 0.0007, len(dates))),
            "009033": np.cumprod(1.0 + rng.normal(0.0003, 0.008, len(dates))),
            "012920": np.cumprod(1.0 + rng.normal(0.0004, 0.011, len(dates))),
            "006809": np.cumprod(1.0 + rng.normal(0.00035, 0.007, len(dates))),  # HK Bank: low vol high div
            "008163": np.cumprod(1.0 + rng.normal(0.00025, 0.0075, len(dates))),  # S&P China A Dividend
            "010736": np.cumprod(1.0 + rng.normal(0.0002, 0.010, len(dates))),   # CSI 300
            "011612": np.cumprod(1.0 + rng.normal(0.0006, 0.017, len(dates))),   # STAR50 tech growth
            "008326": np.cumprod(1.0 + rng.normal(0.00055, 0.016, len(dates))),  # Telecom tech growth
        },
        index=dates.strftime("%Y-%m-%d"),
    )
    meta_map = {
        "006210": {"asset_class": "bond", "bucket_10": "pure_bond", "fund_name": "东方臻宝纯债A", "est_total_operating_fee": 0.4},
        "400030": {"asset_class": "bond", "bucket_10": "pure_bond", "fund_name": "东方添益债券", "est_total_operating_fee": 0.4},
        "009033": {"asset_class": "gold", "bucket_10": "commodity_gold", "fund_name": "建信上海金ETF联接A", "est_total_operating_fee": 0.6},
        "012920": {"asset_class": "qdii", "bucket_10": "overseas_qdii", "fund_name": "易方达全球成长(QDII)", "est_total_operating_fee": 1.2},
        "006809": {"asset_class": "hk_equity", "bucket_10": "hk_offshore", "fund_name": "泰康香港银行指数A", "est_total_operating_fee": 0.6},
        "008163": {"asset_class": "equity", "bucket_10": "dividend_value", "fund_name": "南方标普红利低波50ETF联接A", "est_total_operating_fee": 0.6},
        "010736": {"asset_class": "equity", "bucket_10": "broad_index", "fund_name": "易方达沪深300指数增强A", "est_total_operating_fee": 0.8},
        "011612": {"asset_class": "equity", "bucket_10": "sector_theme_index", "fund_name": "华夏科创50ETF联接A", "est_total_operating_fee": 0.6},
        "008326": {"asset_class": "equity", "bucket_10": "sector_theme_index", "fund_name": "东财通信A", "est_total_operating_fee": 0.6},
    }

    w_c1 = ptv._solve_oos_tier_weights(nav_df, meta_map, "C1")
    w_c3 = ptv._solve_oos_tier_weights(nav_df, meta_map, "C3")
    w_c4 = ptv._solve_oos_tier_weights(nav_df, meta_map, "C4")
    w_c5 = ptv._solve_oos_tier_weights(nav_df, meta_map, "C5")

    growth_set = {"011612", "008326"}
    assert sum(w_c1.get(c, 0.0) for c in growth_set) == 0.0
    assert sum(w_c3.get(c, 0.0) for c in growth_set) >= 0.10
    assert sum(w_c4.get(c, 0.0) for c in growth_set) >= 0.20
    assert sum(w_c5.get(c, 0.0) for c in growth_set) >= 0.30
    # HK bank must NOT be double-counted as both dividend and growth
    assert w_c4.get("006809", 0.0) <= 0.20


def test_goal_driven_bounds_enforce_growth_floor_and_exempt_dividend_defense():
    from goal_driven_selector import _enforce_exact_fund_bounds

    codes = ["006210", "008163", "010736", "009033", "011612"]
    meta_map = {
        "006210": {"asset_class": "bond", "bucket_10": "pure_bond", "fund_name": "东方臻宝纯债A"},
        "008163": {"asset_class": "equity", "bucket_10": "dividend_value", "fund_name": "南方标普红利低波50ETF联接A"},
        "010736": {"asset_class": "equity", "bucket_10": "broad_index", "fund_name": "易方达沪深300指数增强A"},
        "009033": {"asset_class": "gold", "bucket_10": "commodity_gold", "fund_name": "建信上海金ETF联接A"},
        "011612": {"asset_class": "equity", "bucket_10": "sector_theme_index", "fund_name": "华夏科创50ETF联接A"},
    }
    raw_low_growth = {"006210": 0.30, "008163": 0.30, "010736": 0.25, "009033": 0.12, "011612": 0.03}

    w_c4_aw = _enforce_exact_fund_bounds(raw_low_growth, codes, meta_map=meta_map, tier="C4", model_id="all_weather")
    assert w_c4_aw["011612"] >= 0.179, f"Expected C4 all_weather growth floor >=18%, got {w_c4_aw}"
    assert abs(sum(w_c4_aw.values()) - 1.0) <= 1e-4

    w_c4_dd = _enforce_exact_fund_bounds(raw_low_growth, codes, meta_map=meta_map, tier="C4", model_id="dividend_defense")
    assert w_c4_dd["011612"] < 0.12, f"Expected dividend_defense to exempt growth floor, got {w_c4_dd}"
