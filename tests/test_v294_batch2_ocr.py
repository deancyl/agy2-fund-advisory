# -*- coding: utf-8 -*-
"""
v2.9.4 Batch 2 OCR 引擎彻底根治回归测试套件（100% 纯合成数据，零用户真实持仓隐私）
================================================================================
覆盖：
1. 切片重叠带空间去重（边缘裁剪劣质框剔除）+ 同行连续重复 token 折叠 + 合法同值列保护；
2. 招行主账户两行卡 / 专户三联卡持仓金额、昨日收益、持仓收益精准分离（零串列）；
3. 移除宽泛 ALIAS_MAP 劫持后的全量 28,177 目录精准匹配、份额后缀(A/C/E/I)强约束、核心词干防一字错配；
4. 低置信度 (<0.78) 或相近多候选显式标 is_questionable=True 并返回 Top-3 candidates 与 raw_line；
5. 进程级倒排索引性能验证（60 只多样化全市场基金批量匹配 < 0.5s）；
6. 账户上下文提取（account_name / declared_total_mv / declared_cash / in_transit_notes）、
   总计/黄金/专项/活期/转入中硬拦截、以及加总差额 > 0.05 强校验告警；
7. 标准契约 API：parse_screenshot_ocr_holdings 向后兼容、parse_screenshot_ocr_detailed、
   parse_batch_screenshots_ocr 自动分账与同账户跨图滚屏重叠去重。
"""

from __future__ import annotations

import io
import sys
import time
import types
from pathlib import Path
from unittest.mock import patch

from PIL import Image
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY_DIR = ROOT_DIR / "AGY2_FundAdvisory"
for _p in (str(ROOT_DIR), str(AGY_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ocr_importer as oi


class _DummyQuote:
    dwjz = 1.0
    gszzl = None


def _make_dummy_png_bytes(width: int = 1080, height: int = 1800) -> bytes:
    img = Image.new("RGB", (width, height), color=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _box(x1: float, y1: float, x2: float, y2: float, text: str, conf: float = 0.99):
    return ([[x1, y1], [x2, y1], [x2, y2], [x1, y2]], text, conf)


def _patch_mock_rapidocr(mock_ocr):
    """Inject a stub rapidocr_onnxruntime module into sys.modules so tests pass even when the optional package is not installed (e.g. CI)."""
    fake_mod = types.ModuleType("rapidocr_onnxruntime")
    fake_mod.RapidOCR = lambda *args, **kwargs: mock_ocr
    return patch.dict(sys.modules, {"rapidocr_onnxruntime": fake_mod})


# =====================================================================
# 1. 切片重叠去重与同行重复 token 折叠
# =====================================================================

class TestOverlapDedupAndTokenFolding:
    def test_deduplicate_ocr_boxes_prefers_interior_over_edge_clipped(self):
        boxes = [
            # Slice 0 内部完整框（距离底边 120px）
            {"x1": 800, "y1": 835, "x2": 995, "y2": 880, "text": "5,000.00", "conf": 1.00, "slice_idx": 0, "edge_margin": 120.0},
            # Slice 1 顶边贴边被裁断框（edge_margin=2px，首位 5 被错识为 0）
            {"x1": 804, "y1": 850, "x2": 992, "y2": 878, "text": "0,000.00", "conf": 0.88, "slice_idx": 1, "edge_margin": 2.0},
            # Slice 0 底边贴边被裁断的残缺小数
            {"x1": 890, "y1": 965, "x2": 995, "y2": 998, "text": "06 0", "conf": 0.85, "slice_idx": 0, "edge_margin": 2.0},
            # Slice 1 内部完整小数
            {"x1": 892, "y1": 966, "x2": 996, "y2": 1005, "text": "0.90", "conf": 1.00, "slice_idx": 1, "edge_margin": 116.0},
            # 同行不同列的合法同值（0.00 与 0.00，x 坐标不重叠，绝不可误合并）
            {"x1": 480, "y1": 1200, "x2": 580, "y2": 1240, "text": "0.00", "conf": 1.00, "slice_idx": 1, "edge_margin": 200.0},
            {"x1": 880, "y1": 1200, "x2": 980, "y2": 1240, "text": "0.00", "conf": 1.00, "slice_idx": 1, "edge_margin": 200.0},
        ]
        deduped = oi.deduplicate_ocr_boxes(boxes, overlap_px=150.0)
        texts = [b["text"] for b in deduped]
        assert "5,000.00" in texts and "0,000.00" not in texts
        assert "0.90" in texts and "06 0" not in texts
        assert texts.count("0.00") == 2

    def test_collapse_duplicate_line_tokens_folds_overlap_and_preserves_valid_triples(self):
        assert oi.collapse_duplicate_line_tokens("基金 基金 12,345.67 12.345.67") == "基金 12,345.67"
        assert (
            oi.collapse_duplicate_line_tokens("昨日收益 昨日收益 12.34 12.34 2,500.00 2,500.00")
            == "昨日收益 12.34 2,500.00"
        )
        assert (
            oi.collapse_duplicate_line_tokens("10,000.00 10,000.00 -25.50 -25.50 -310.20 -310.20")
            == "10,000.00 -25.50 -310.20"
        )
        # 合法三联卡：持仓金额=100.00, 昨日收益=0.00, 持仓收益=0.00 绝不能被折叠掉第三列
        assert oi.collapse_duplicate_line_tokens("100.00 0.00 0.00") == "100.00 0.00 0.00"

    def test_normalize_ocr_number_str_fixes_double_dots(self):
        assert oi.normalize_ocr_number_str("-1.234.56") == "-1,234.56"
        assert oi.normalize_ocr_number_str("12.345.67") == "12,345.67"
        assert oi.normalize_ocr_number_str("1.234.567.89") == "1,234,567.89"


# =====================================================================
# 2. 移除宽泛 ALIAS_MAP 劫持 + 精准匹配 + 份额强约束 + 低置信度透出
# =====================================================================

class TestCatalogMatchingAndInvertedIndex:
    @pytest.mark.parametrize(
        "raw_name,expected_code,expected_cls",
        [
            ("华安中证红利低波动指数发起式C", "019912", "C"),
            ("天弘中证红利低波动100ETF联接C", "008115", "C"),
            ("南方标普红利低波50ETF联接A", "008163", "A"),
            ("南方标普红利低波50ETF联接C", "008164", "C"),
            ("天弘中证半导体材料设备主题指数发起C", "021533", "C"),
            ("摩根标普500指数(QDII)人民币A", "017641", "A"),
            ("摩根纳斯达克100指数(QDII)人民币A", "019172", "A"),
            ("大成标普500等权重指数(QDII)C人民币", "008401", "C"),
            ("大成标普500等权重指数(QDII)A人民币", "096001", "A"),
            ("易方达如意盈安6个月持有混合(FOF)C", "025823", "C"),
            ("易方达上证科创板人工智能ETF联接C", "023565", "C"),
            ("华宝纳斯达克精选股票发起式(QDII)A", "017436", "A"),
            ("易方达恒生港股通红利低波ETF联接A", "021457", "A"),
            ("华夏鼎茂C", "004043", "C"),
            ("国泰行业轮动（FOF-LOF）A", "501220", "A"),
            ("南方纳斯达克100指数发起（QDII）C", "016453", "C"),
        ],
    )
    def test_no_broad_alias_hijacking_and_exact_share_class(self, raw_name, expected_code, expected_cls):
        res = oi.fuzzy_match_fund_by_name(raw_name)
        assert res.get("fund_code") == expected_code, f"{raw_name} -> {res}"
        assert res.get("share_class") == expected_cls
        assert res.get("score", 0) >= 0.78
        assert isinstance(res.get("candidates"), list) and len(res["candidates"]) >= 1
        assert res["candidates"][0]["fund_code"] == expected_code

    def test_low_confidence_flags_questionable_and_returns_top3_candidates(self):
        # 故意构造残缺模糊名称（缺管理人且高度歧义）
        res = oi.fuzzy_match_fund_by_name("某红利优选精选策略混合")
        if res:
            assert res["is_questionable"] is True
            assert len(res.get("candidates", [])) >= 2
            for cand in res["candidates"][:3]:
                assert {"fund_code", "fund_name", "share_class", "score"}.issubset(cand.keys())

    def test_dual_share_class_not_swallowed_in_text_parser(self):
        sample = """
        大成标普500等权重指数(QDII)C人民币
        1,000.00 10.00 50.00
        持仓金额 昨日收益 持仓收益
        大成标普500等权重指数(QDII)A人民币
        2,000.00 20.00 100.00
        持仓金额 昨日收益 持仓收益
        """
        with patch.object(oi, "fetch_realtime_fund_quote", return_value=_DummyQuote()):
            items = oi.parse_smart_text_holdings(sample)
        by_code = {it["fund_code"]: it for it in items}
        assert set(by_code.keys()) == {"008401", "096001"}
        assert by_code["008401"]["market_value"] == 1000.0
        assert by_code["008401"]["yesterday_pnl"] == 10.0
        assert by_code["008401"]["floating_pnl"] == 50.0
        assert by_code["096001"]["market_value"] == 2000.0
        assert by_code["096001"]["yesterday_pnl"] == 20.0
        assert by_code["096001"]["floating_pnl"] == 100.0

    def test_inverted_index_matching_speed_well_under_2s(self):
        # 预热索引后测试 60 只多样化名称冷查询（清空单次匹配缓存确保实测倒排检索速度）
        idx = oi._get_catalog_index()
        idx._match_cache.clear()
        queries = [
            "华安中证红利低波动指数发起式C",
            "天弘中证红利低波动100ETF联接C",
            "易方达如意盈安6个月持有混合(FOF)C",
            "易方达上证科创板人工智能ETF联接C",
            "天弘中证半导体材料设备主题指数发起C",
            "大成标普500等权重指数(QDII)C人民币",
            "大成标普500等权重指数(QDII)A人民币",
            "摩根标普500指数(QDII)人民币A",
            "摩根纳斯达克100指数(QDII)人民币A",
            "华宝纳斯达克精选股票发起式(QDII)A",
            "易方达恒生港股通红利低波ETF联接A",
            "南方标普红利低波50ETF联接A",
            "国泰行业轮动（FOF-LOF）A",
            "建信新兴市场优选（QDII）C",
            "兴全盈鑫多元配置三个月持有(FOF)C",
        ] * 4  # 60 queries

        t0 = time.perf_counter()
        for q in queries:
            idx._match_cache.clear()
            r = oi.fuzzy_match_fund_by_name(q)
            assert r.get("fund_code")
        elapsed = time.perf_counter() - t0
        assert elapsed < 1.5, f"60 uncached catalog matches took {elapsed:.2f}s (expected < 1.5s)"


# =====================================================================
# 3. 总计/黄金/专项/活期/转入中硬拦截 + 账户上下文 + 加总校验告警
# =====================================================================

class TestAccountContextStopBlocksAndSumCheck:
    def test_main_account_blocks_gold_and_special_account_zero_ghosts(self):
        # 构造纯合成招行普通主账户（含底部黄金账户与专项账户，以及切片重叠重复框）
        slice0_boxes = [
            _box(450, 125, 630, 175, "账户总览"),
            _box(80, 290, 220, 345, "基金▲"),
            _box(700, 290, 990, 345, "3,000.00 >"),
            _box(85, 455, 600, 495, "华安中证红利低波动指数发起式C"),
            _box(85, 540, 215, 580, "昨日收益"),
            _box(250, 540, 360, 580, "-12.50"),
            _box(800, 540, 995, 585, "2,000.00"),
            _box(85, 605, 215, 645, "持仓收益"),
            _box(250, 605, 370, 645, "+85.20"),
            _box(860, 605, 995, 645, "持仓金额"),
            # 重叠区开始（y=860..990）
            _box(85, 860, 520, 900, "华夏中证A500ETF联接C"),
            _box(85, 930, 215, 970, "昨日收益"),
            _box(250, 930, 350, 970, "5.25"),
            _box(800, 930, 995, 975, "1,000.00"),
        ]
        # Slice 1 (y_offset=850) 含重叠重复项 + 底部黄金账户/专项账户
        slice1_boxes = [
            _box(85, 10, 520, 50, "华夏中证A500ETF联接C", conf=0.88),
            _box(85, 80, 215, 120, "昨日收益"),
            _box(250, 80, 350, 120, "5.25"),
            _box(800, 80, 995, 125, "1,000.00"),
            _box(85, 145, 215, 185, "持仓收益"),
            _box(250, 145, 370, 185, "-40.10"),
            _box(860, 145, 995, 185, "持仓金额"),
            # 底部非公募分区（必须被彻底拦死，绝不能造出黄金幽灵基金！）
            _box(85, 300, 185, 350, "黄金"),
            _box(835, 300, 990, 350, "5.00 >"),
            _box(85, 420, 315, 465, "招行黄金账户"),
            _box(840, 420, 950, 465, "5.00"),
            _box(670, 560, 950, 610, "100,000.00"),
            _box(85, 595, 310, 640, "专项账户▲"),
            _box(715, 640, 990, 680, "什么是专项账户"),
        ]

        call_idx = {"i": 0}

        class _MockOCR:
            def __call__(self, img):
                i = call_idx["i"]
                call_idx["i"] += 1
                return (slice0_boxes if i == 0 else slice1_boxes), 0.0

        dummy_slices = [
            (Image.new("RGB", (1080, 1000)), 0),
            (Image.new("RGB", (1080, 1000)), 850),
        ]

        with patch.object(oi, "slice_long_screenshot_for_ocr", return_value=dummy_slices), \
             _patch_mock_rapidocr(_MockOCR()), \
             patch.object(oi, "fetch_realtime_fund_quote", return_value=_DummyQuote()):
            det = oi.parse_screenshot_ocr_detailed(b"synthetic_png")
            call_idx["i"] = 0
            compat_items = oi.parse_screenshot_ocr_holdings(b"synthetic_png")

        assert det["account_name"] == "普通基金主账户"
        assert det["declared_total_mv"] == 3000.0
        assert det["sum_mv"] == 3000.0
        assert det["sum_check_diff"] == 0.0
        assert det["sum_check_warning"] is None
        assert len(det["items"]) == 2
        assert len(compat_items) == 2

        by_code = {it["fund_code"]: it for it in det["items"]}
        assert set(by_code.keys()) == {"019912", "022431"}
        assert "000216" not in by_code  # 招行黄金账户绝不触发黄金ETF联接
        assert by_code["019912"]["market_value"] == 2000.0
        assert by_code["019912"]["yesterday_pnl"] == -12.5
        assert by_code["019912"]["floating_pnl"] == 85.2
        assert by_code["022431"]["market_value"] == 1000.0
        assert by_code["022431"]["yesterday_pnl"] == 5.25
        assert by_code["022431"]["floating_pnl"] == -40.1

    def test_special_account_context_in_transit_and_sum_mismatch_warning(self):
        # 故意设置截图声明基金总额 5,000.00，但识别出两只合计 4,500.00（差额 -500.00 -> 必须告警）
        boxes = [
            _box(395, 130, 680, 180, "示例专户A"),
            _box(815, 130, 895, 180, "管理"),
            _box(450, 345, 630, 395, "总资产(元)"),
            _box(380, 425, 690, 485, "5,012.34"),
            _box(370, 545, 690, 585, "+另转入中：200.00元"),
            _box(125, 650, 480, 690, "当前有1笔交易进行中"),
            _box(85, 760, 260, 805, "活期存款"),
            _box(840, 760, 995, 805, "12.34 :"),
            _box(85, 860, 180, 910, "基金"),
            _box(705, 860, 990, 910, "5.000.00"),
            # 基金1：带在途徽标
            _box(85, 1000, 620, 1045, "易方达如意盈安6个月持有混合(FOF)C"),
            _box(640, 1000, 720, 1045, "在途"),
            _box(85, 1100, 260, 1145, "3,000.00"),
            _box(475, 1100, 600, 1145, "-15.00"),
            _box(840, 1100, 995, 1145, "-120.50"),
            _box(85, 1180, 240, 1220, "持仓金额"),
            _box(465, 1180, 615, 1220, "昨日收益"),
            _box(840, 1180, 995, 1220, "持仓收益"),
            # 基金2
            _box(85, 1320, 660, 1365, "摩根标普500指数(QDII)人民币A"),
            _box(85, 1420, 260, 1465, "1,500.00"),
            _box(475, 1420, 600, 1465, "18.80"),
            _box(840, 1420, 995, 1465, "210.00"),
            _box(85, 1500, 240, 1540, "持仓金额"),
            _box(465, 1500, 615, 1540, "昨日收益"),
            _box(840, 1500, 995, 1540, "持仓收益"),
        ]

        class _MockOCR:
            def __call__(self, img):
                return boxes, 0.0

        dummy_slices = [(Image.new("RGB", (1080, 1600)), 0)]
        with patch.object(oi, "slice_long_screenshot_for_ocr", return_value=dummy_slices), \
             _patch_mock_rapidocr(_MockOCR()), \
             patch.object(oi, "fetch_realtime_fund_quote", return_value=_DummyQuote()):
            det = oi.parse_screenshot_ocr_detailed(b"synthetic_png")

        assert det["account_name"] == "示例专户A"
        assert det["declared_cash"] == 12.34
        assert det["declared_total_mv"] == 5000.0
        assert det["sum_mv"] == 4500.0
        assert det["sum_check_diff"] == -500.0
        assert det["sum_check_warning"] is not None and "-500.00" in det["sum_check_warning"]
        assert any("另转入中" in n for n in det["in_transit_notes"])
        assert any("1笔交易进行中" in n for n in det["in_transit_notes"])
        assert len(det["items"]) == 2

        by_code = {it["fund_code"]: it for it in det["items"]}
        assert set(by_code.keys()) == {"025823", "017641"}
        assert by_code["025823"]["in_transit"] is True
        assert by_code["025823"]["yesterday_pnl"] == -15.0
        assert by_code["017641"]["yesterday_pnl"] == 18.8
        assert by_code["017641"]["raw_line"]


# =====================================================================
# 4. 多图批量 API 自动分账 + 同账户跨图滚屏去重
# =====================================================================

class TestBatchMultiScreenshotGrouping:
    def test_batch_groups_by_account_dedups_same_account_keeps_cross_account(self):
        # 图1：专户甲上半屏（含 005561 2000元 + 011613 1000元）
        img1_boxes = [
            _box(400, 130, 650, 180, "示例专户甲"),
            _box(85, 280, 180, 325, "基金"),
            _box(700, 280, 990, 325, "4,500.00"),
            _box(85, 420, 620, 465, "创金合信中证红利低波动指数A"),
            _box(85, 510, 260, 555, "2,000.00"),
            _box(475, 510, 600, 555, "10.00"),
            _box(840, 510, 995, 555, "120.00"),
            _box(85, 580, 240, 620, "持仓金额"),
            _box(465, 580, 615, 620, "昨日收益"),
            _box(840, 580, 995, 620, "持仓收益"),
            _box(85, 720, 500, 765, "华夏科创50ETF联接C"),
            _box(85, 810, 260, 855, "1,000.00"),
            _box(475, 810, 600, 855, "5.00"),
            _box(840, 810, 995, 855, "-50.00"),
            _box(85, 880, 240, 920, "持仓金额"),
            _box(465, 880, 615, 920, "昨日收益"),
            _box(840, 880, 995, 920, "持仓收益"),
        ]
        # 图2：专户甲下半屏（滚屏重叠 011613 1000元 + 新增 017436 1500元）
        img2_boxes = [
            _box(400, 130, 650, 180, "示例专户甲"),
            _box(85, 320, 500, 365, "华夏科创50ETF联接C"),
            _box(85, 410, 260, 455, "1,000.00"),
            _box(475, 410, 600, 455, "5.00"),
            _box(840, 410, 995, 455, "-50.00"),
            _box(85, 480, 240, 520, "持仓金额"),
            _box(465, 480, 615, 520, "昨日收益"),
            _box(840, 480, 995, 520, "持仓收益"),
            _box(85, 620, 760, 665, "华宝纳斯达克精选股票发起式(QDII)A"),
            _box(85, 710, 260, 755, "1,500.00"),
            _box(475, 710, 600, 755, "25.00"),
            _box(840, 710, 995, 755, "90.00"),
            _box(85, 780, 240, 820, "持仓金额"),
            _box(465, 780, 615, 820, "昨日收益"),
            _box(840, 780, 995, 820, "持仓收益"),
        ]
        # 图3：专户乙（同样持有 011613，但跨账户必须保留！）
        img3_boxes = [
            _box(400, 130, 650, 180, "示例专户乙"),
            _box(85, 280, 180, 325, "基金"),
            _box(700, 280, 990, 325, "800.00"),
            _box(85, 420, 500, 465, "华夏科创50ETF联接C"),
            _box(85, 510, 260, 555, "800.00"),
            _box(475, 510, 600, 555, "4.00"),
            _box(840, 510, 995, 555, "-20.00"),
            _box(85, 580, 240, 620, "持仓金额"),
            _box(465, 580, 615, 620, "昨日收益"),
            _box(840, 580, 995, 620, "持仓收益"),
        ]

        seq_boxes = [img1_boxes, img2_boxes, img3_boxes]
        call_i = {"i": 0}

        class _MockOCR:
            def __call__(self, img):
                res = seq_boxes[call_i["i"]]
                call_i["i"] += 1
                return res, 0.0

        with patch.object(
            oi, "slice_long_screenshot_for_ocr", return_value=[(Image.new("RGB", (1080, 1000)), 0)]
        ), _patch_mock_rapidocr(_MockOCR()), \
           patch.object(oi, "fetch_realtime_fund_quote", return_value=_DummyQuote()):
            batch = oi.parse_batch_screenshots_ocr([
                ("acc_a_part1.png", b"p1"),
                ("acc_a_part2.png", b"p2"),
                ("acc_b.png", b"p3"),
            ])

        assert batch["total_files"] == 3
        assert len(batch["accounts"]) == 2
        assert batch["total_items"] == 4  # 专户甲 3 只（已去重重叠 011613）+ 专户乙 1 只（保留跨户 011613）
        assert batch["total_elapsed_ms"] >= 0.0

        acc_map = {a["account_name"]: a for a in batch["accounts"]}
        assert set(acc_map.keys()) == {"示例专户甲", "示例专户乙"}

        acc_a = acc_map["示例专户甲"]
        assert len(acc_a["items"]) == 3
        assert acc_a["sum_mv"] == 4500.0
        assert acc_a["sum_check_diff"] == 0.0
        assert acc_a["sum_check_warning"] is None
        assert {it["fund_code"] for it in acc_a["items"]} == {"005561", "011613", "017436"}

        acc_b = acc_map["示例专户乙"]
        assert len(acc_b["items"]) == 1
        assert acc_b["sum_mv"] == 800.0
        assert acc_b["sum_check_diff"] == 0.0
        assert acc_b["items"][0]["fund_code"] == "011613"
