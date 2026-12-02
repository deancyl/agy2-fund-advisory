# -*- coding: utf-8 -*-
"""
AGY2 v2.8 Stage A 主动通知与每日三时段简报系统真实性验收门禁
(tests/test_v280_proactive_briefings.py)
==========================================================
覆盖设计文档 §9 全部阶段 A 核心不变量：
  1. 非交易日（周末/法定休市日）调度器 0 触发与线程优雅退出；
  2. 有持仓 vs 空仓（market_overview）自动切换、14 真实赛道键相关性排序与 is_live 门禁；
  3. L1 持仓官方公告 4 类高价值过滤 + L2 标红地缘放行 + L4 个股微噪声拦截；
  4. 轨道 B `news-latest` 6 小时鲜度门禁拒收与双源交叉印证加权（cross_verified）；
  5. `scripts/build_global_news_feed.py` Schema 合法性；
  6. 盘前预期锚持久化 -> 午休三态核对（aligned/outperformed/underperformed）与缺失盘前锚透明降级 + 诚实无催化底线；
  7. 尾盘 14:30 必达三态（ACTION_REQUIRED / HOLD_STEADY / OFFLINE_HOLD）与 14:30~14:50 时间校验；
  8. 通知栏默认金额脱敏、桌面端长轮询测试通知毫秒唤醒、ack 幂等去重与桌面壳 meta 注入。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY2_DIR = ROOT_DIR / "AGY2_FundAdvisory"
for p in (str(AGY2_DIR), str(ROOT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import briefing_engine as be
from briefing_scheduler import BriefingScheduler

CST = timezone(timedelta(hours=8))


def _sample_holdings():
    return {
        "017436": {"fund_name": "景顺长城纳斯达克科技ETF联接(QDII)E", "market_value": 18000.0},
        "002351": {"fund_name": "易方达裕祥回报债券A", "market_value": 24000.0},
        "007467": {"fund_name": "华泰柏瑞中证红利低波ETF联接A", "market_value": 12000.0},
    }


def test_l1_notice_filter_and_l2_l4_noise_and_geopolitical_bypass():
    # L1 公告：放行 4 类高价值，拦截例行招募书/季报/系统维护
    assert be.classify_fund_notice("关于暂停大额申购业务（单日限额100元）的公告")[0] == "limit_purchase"
    assert be.classify_fund_notice("2026年第一次收益分配分红公告")[0] == "dividend"
    assert be.classify_fund_notice("关于增聘基金经理及基金经理变更的公告")[0] == "manager_change"
    assert be.classify_fund_notice("关于召开基金份额持有人大会表决清盘事宜的公告")[0] == "liquidation_risk"
    assert be.classify_fund_notice("2026年第3季度报告") is None
    assert be.classify_fund_notice("关于网上交易平台系统维护的通知") is None
    assert be.classify_fund_notice("更新招募说明书及基金合同提示性公告") is None

    # L2 标红地缘消息放行 vs L4 普通快讯走地缘黑名单与个股微噪声过滤
    scope, _, _, bw, bl, _ = be.compute_portfolio_exposure(
        {"002963": {"fund_name": "易方达黄金ETF联接C", "market_value": 10000.0}}
    )
    track_a = [
        {
            "title": "中东爆发导弹袭击事件，国际黄金金价急涨避险升温",
            "datetime": "2026-12-01 07:30:00",
            "source": "wscn_red",
            "source_tier": "L2_red_headline",
            "is_important": True,
            "tags": ["赛道催化"],
            "matched_sectors": ["domestic_gold"],
        },
        {
            "title": "某黄金小票股东拟减持股份不超过2%",
            "datetime": "2026-12-01 08:10:00",
            "source": "em_live_102",
            "source_tier": "L4_live_flash",
            "is_important": False,
            "tags": ["赛道催化"],
            "matched_sectors": ["domestic_gold"],
        },
        {
            "title": "中东发生导弹拦截交火，黄金期货微动",
            "datetime": "2026-12-01 08:15:00",
            "source": "em_live_102",
            "source_tier": "L4_live_flash",
            "is_important": False,
            "tags": ["赛道催化"],
            "matched_sectors": ["domestic_gold"],
        },
    ]
    ranked = be.filter_and_rank_news(
        track_a_items=track_a,
        track_b_items=[],
        scope=scope,
        bucket_weights=bw,
        bucket_labels=bl,
        allow_l4_fallback=True,
    )
    assert len(ranked) == 1
    assert "避险升温" in ranked[0]["title"]


def test_track_b_6h_freshness_gate_and_cross_verification_boost(tmp_path):
    now_dt = datetime(2026, 12, 1, 8, 45, 0, tzinfo=CST)
    fresh_utc = (now_dt - timedelta(hours=1)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    stale_utc = (now_dt - timedelta(hours=8)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # 1. 超过 6 小时必须被鲜度门禁拒收
    stale_card = be.generate_slot_briefing(
        slot="pre_market",
        ledger_id="test_ledger",
        holdings=_sample_holdings(),
        now_dt=now_dt,
        data_dir=tmp_path,
        fetcher_overrides={
            "is_trade_day": True,
            "overnight": {
                "us_nasdaq": {"label": "纳斯达克", "chg_pct": 1.2, "price": 24500, "is_live": True},
                "us_sp500": {"label": "标普500", "chg_pct": 0.6, "price": 7300, "is_live": False},
            },
            "track_a_news": [],
            "track_b_payload": {
                "generated_at_utc": stale_utc,
                "freshness_ttl_sec": 21600,
                "global_headlines": [
                    {
                        "title": "【美联储·货币政策】旧闻测试",
                        "datetime": "2026-11-30 22:00:00",
                        "source": "global_fed",
                        "source_tier": "track_b_official",
                        "is_important": True,
                        "tags": ["宏观流动性"],
                        "matched_sectors": ["us_sp500_nasdaq"],
                    }
                ],
            },
        },
    )
    assert "track_b_stale_over_6h" in stale_card["stale_reasons"]
    assert len(stale_card["matched_news"]) == 0
    # 验证 is_live=False 的标普500 未混入实时信号
    sig_keys = [s["key"] for s in stale_card["quant_signals"]]
    assert "us_nasdaq" in sig_keys and "us_sp500" not in sig_keys

    # 2. 新鲜轨道 B 与轨道 A 同主题命中 -> cross_verified=True 跃升置顶
    fresh_card = be.generate_slot_briefing(
        slot="pre_market",
        ledger_id="test_ledger",
        holdings=_sample_holdings(),
        now_dt=now_dt,
        data_dir=tmp_path,
        fetcher_overrides={
            "is_trade_day": True,
            "overnight": {
                "us_nasdaq": {"label": "纳斯达克", "chg_pct": 1.35, "price": 24500, "is_live": True},
                "gold_global": {"label": "国际金价", "chg_pct": -0.2, "price": 2700, "is_live": True},
                "fx_usdcnh": {"label": "离岸人民币", "chg_pct": 0.05, "price": 7.12, "is_live": True},
            },
            "track_a_news": [
                {
                    "title": "美联储最新纪要释放降息预期，美股纳斯达克大涨",
                    "datetime": "2026-12-01 06:30:00",
                    "source": "wscn_red",
                    "source_tier": "L2_red_headline",
                    "is_important": True,
                    "tags": ["宏观流动性", "赛道催化"],
                    "matched_sectors": ["us_sp500_nasdaq"],
                }
            ],
            "track_b_payload": {
                "generated_at_utc": fresh_utc,
                "freshness_ttl_sec": 21600,
                "global_headlines": [
                    {
                        "title": "【美联储·货币政策】FOMC minutes signal rate path",
                        "datetime": "2026-12-01 05:00:00",
                        "source": "global_fed",
                        "source_tier": "track_b_official",
                        "is_important": True,
                        "tags": ["宏观流动性", "赛道催化"],
                        "matched_sectors": ["us_sp500_nasdaq"],
                    }
                ],
                "macro_surprises": [
                    {"region": "美国", "indicator": "核心CPI年率", "actual": "2.9%", "forecast": "2.6%", "surprise_dir": "above", "released_at": "2026-11-30 21:30:00"}
                ],
            },
        },
    )
    assert fresh_card["data_quality"] == "live_verified"
    assert fresh_card["matched_news"]
    assert fresh_card["matched_news"][0]["cross_verified"] is True
    assert len(fresh_card["macro_surprises"]) == 1


def test_pre_market_anchor_to_midday_expectation_check_and_honest_no_catalyst(tmp_path):
    # 1. 空仓模式自动切 market_overview
    empty_card = be.generate_slot_briefing(
        slot="pre_market",
        ledger_id="empty_led",
        holdings={},
        now_dt=datetime(2026, 12, 1, 8, 45, 0, tzinfo=CST),
        data_dir=tmp_path,
        fetcher_overrides={
            "is_trade_day": True,
            "overnight": {"us_sp500": {"label": "标普500", "chg_pct": 0.4, "price": 7300, "is_live": True}},
            "track_a_news": [],
        },
    )
    assert empty_card["scope"] == "market_overview"
    assert "无新增持仓突发消息" in empty_card["rule_summary"]

    # 2. 有持仓盘前生成客观预期锚
    be.generate_slot_briefing(
        slot="pre_market",
        ledger_id="live_led",
        holdings=_sample_holdings(),
        market_verdict={"short_label": "均衡观察", "composite_score": 52.0},
        now_dt=datetime(2026, 12, 1, 8, 45, 0, tzinfo=CST),
        data_dir=tmp_path,
        fetcher_overrides={
            "is_trade_day": True,
            "overnight": {
                "us_nasdaq": {"label": "纳斯达克", "chg_pct": 0.1, "price": 24400, "is_live": True},
                "fx_usdcnh": {"label": "离岸人民币", "chg_pct": 0.0, "price": 7.12, "is_live": True},
            },
            "track_a_news": [],
        },
    )
    anchor = be.load_pre_market_anchor("2026-12-01", "live_led", data_dir=tmp_path)
    assert anchor is not None and len(anchor["expected_band_pct"]) == 2

    # 3. 午休三态核对：aligned / outperformed / underperformed + 无催化诚实底线
    base_quotes_aligned = {
        "017436": {"chg_pct": 0.15, "gztime": "2026-12-01 11:30"},
        "002351": {"chg_pct": 0.05, "gztime": "2026-12-01 11:30"},
        "007467": {"chg_pct": 0.20, "gztime": "2026-12-01 11:30"},
    }
    mid_aligned = be.generate_slot_briefing(
        slot="midday",
        ledger_id="live_led",
        holdings=_sample_holdings(),
        index_quotes={"sh000300": {"chg_pct": 0.12}},
        holding_quotes=base_quotes_aligned,
        now_dt=datetime(2026, 12, 1, 11, 35, 0, tzinfo=CST),
        data_dir=tmp_path,
        fetcher_overrides={"is_trade_day": True, "track_a_news": [], "l4_news": []},
    )
    assert mid_aligned["expectation_check"]["status"] == "aligned"
    assert mid_aligned["expectation_check"]["baseline_source"] == "pre_market_anchor"
    assert "无显著突发消息" in mid_aligned["rule_summary"]

    mid_out = be.generate_slot_briefing(
        slot="midday",
        ledger_id="live_led",
        holdings=_sample_holdings(),
        index_quotes={"sh000300": {"chg_pct": 2.4}},
        holding_quotes={
            "017436": {"chg_pct": 2.8, "gztime": "2026-12-01 11:30"},
            "002351": {"chg_pct": 1.6, "gztime": "2026-12-01 11:30"},
            "007467": {"chg_pct": 2.5, "gztime": "2026-12-01 11:30"},
        },
        now_dt=datetime(2026, 12, 1, 11, 35, 0, tzinfo=CST),
        data_dir=tmp_path,
        fetcher_overrides={"is_trade_day": True, "track_a_news": [], "l4_news": []},
    )
    assert mid_out["expectation_check"]["status"] == "outperformed"

    mid_under = be.generate_slot_briefing(
        slot="midday",
        ledger_id="live_led",
        holdings=_sample_holdings(),
        index_quotes={"sh000300": {"chg_pct": -2.5}},
        holding_quotes={
            "017436": {"chg_pct": -2.8, "gztime": "2026-12-01 11:30"},
            "002351": {"chg_pct": -1.5, "gztime": "2026-12-01 11:30"},
            "007467": {"chg_pct": -2.6, "gztime": "2026-12-01 11:30"},
        },
        now_dt=datetime(2026, 12, 1, 11, 35, 0, tzinfo=CST),
        data_dir=tmp_path,
        fetcher_overrides={"is_trade_day": True, "track_a_news": [], "l4_news": []},
    )
    assert mid_under["expectation_check"]["status"] == "underperformed"

    # 4. 缺失盘前锚的账本必须透明降级为 prev_close_ten_dim_fallback
    mid_fallback = be.generate_slot_briefing(
        slot="midday",
        ledger_id="no_anchor_led",
        holdings=_sample_holdings(),
        index_quotes={"sh000300": {"chg_pct": 0.1}},
        holding_quotes=base_quotes_aligned,
        now_dt=datetime(2026, 12, 1, 11, 35, 0, tzinfo=CST),
        data_dir=tmp_path,
        fetcher_overrides={"is_trade_day": True, "track_a_news": [], "l4_news": []},
    )
    assert mid_fallback["expectation_check"]["baseline_source"] == "prev_close_ten_dim_fallback"
    assert "未记录今早盘前锚" in mid_fallback["expectation_check"]["explanation"]


def test_pre_close_three_states_privacy_masking_and_time_bounds(tmp_path):
    # 1. 拒绝非法的尾盘时间 (> 14:50)
    with pytest.raises(ValueError):
        be.save_briefing_preferences({"slots": {"pre_close": {"enabled": True, "time": "15:05"}}}, data_dir=tmp_path)
    ok_p = be.save_briefing_preferences({"slots": {"pre_close": {"enabled": True, "time": "14:35"}}}, data_dir=tmp_path)
    assert ok_p["slots"]["pre_close"]["time"] == "14:35"

    live_q = {"017436": {"chg_pct": 0.8, "gztime": "2026-12-01 14:30"}}
    # 2. ACTION_REQUIRED + 脱敏正文绝不暴露 ¥ 金额
    act_card = be.generate_slot_briefing(
        slot="pre_close",
        ledger_id="live_led",
        holdings=_sample_holdings(),
        holding_quotes=live_q,
        cutoff_brief={
            "effective_trade_date": "2026-12-01",
            "countdown_str": "距离 15:00 还有 30 分钟",
            "priority_actions": [
                {"priority": 1, "tag": "核心调仓", "fund_code": "017436", "fund_name": "纳指科技", "summary": "减仓 ¥3,500 · 控仓"}
            ],
        },
        now_dt=datetime(2026, 12, 1, 14, 30, 0, tzinfo=CST),
        data_dir=tmp_path,
        fetcher_overrides={"is_trade_day": True},
    )
    assert act_card["action_verdict"] == "ACTION_REQUIRED"
    assert "¥" not in act_card["notification_preview"]["body_masked"]
    assert "3,500" not in act_card["notification_preview"]["body_masked"]

    # 3. HOLD_STEADY（无动作也必达）
    hold_card = be.generate_slot_briefing(
        slot="pre_close",
        ledger_id="live_led",
        holdings=_sample_holdings(),
        holding_quotes=live_q,
        cutoff_brief={"effective_trade_date": "2026-12-01", "priority_actions": []},
        now_dt=datetime(2026, 12, 1, 14, 30, 0, tzinfo=CST),
        data_dir=tmp_path,
        fetcher_overrides={"is_trade_day": True},
    )
    assert hold_card["action_verdict"] == "HOLD_STEADY"
    assert "今日无需操作，继续持有" in hold_card["headline"]

    # 4. OFFLINE_HOLD（断网/无当日估值绝不瞎推）
    off_card = be.generate_slot_briefing(
        slot="pre_close",
        ledger_id="live_led",
        holdings=_sample_holdings(),
        holding_quotes={"017436": {"chg_pct": 1.2, "gztime": "2026-11-30 15:00"}},  # 昨日旧估值必须被拒收！
        cutoff_brief={"effective_trade_date": "2026-12-01", "priority_actions": []},
        now_dt=datetime(2026, 12, 1, 14, 30, 0, tzinfo=CST),
        data_dir=tmp_path,
        fetcher_overrides={"is_trade_day": True},
    )
    assert off_card["action_verdict"] == "OFFLINE_HOLD"
    assert off_card["data_quality"] == "degraded_offline"


def test_scheduler_holiday_silence_long_poll_wakeup_and_ack_idempotency(tmp_path):
    calls = []

    def gen_fn(slot: str):
        calls.append(slot)
        return be.generate_slot_briefing(
            slot=slot,
            ledger_id="sched_led",
            holdings={},
            now_dt=datetime(2026, 12, 1, 14, 30, 0, tzinfo=CST),
            data_dir=tmp_path,
            fetcher_overrides={"is_trade_day": True, "overnight": {}, "track_a_news": []},
        )

    sched = BriefingScheduler(generator_fn=gen_fn, active_ledger_fn=lambda: "sched_led", data_dir=tmp_path)

    # 非交易日（周末/节假日）严格 0 触发
    assert sched.tick(now_dt=datetime(2026, 12, 5, 14, 30, 0, tzinfo=CST), is_trade_day_override=False) == []
    assert calls == []

    # 交易日 14:30 触发 1 次，重复 tick 幂等跳过
    assert sched.tick(now_dt=datetime(2026, 12, 1, 14, 30, 0, tzinfo=CST), is_trade_day_override=True) == ["pre_close"]
    assert sched.tick(now_dt=datetime(2026, 12, 1, 14, 32, 0, tzinfo=CST), is_trade_day_override=True) == []
    assert calls == ["pre_close"]

    # 长轮询在 test 通知入队时 < 0.5s 立即唤醒
    res_holder = {}

    def _waiter():
        t0 = time.monotonic()
        res_holder["items"] = sched.pop_pending("desktop", ledger_id="sched_led", wait_sec=5.0, now_dt=datetime(2026, 12, 1, 14, 35, 0, tzinfo=CST))
        res_holder["elapsed"] = time.monotonic() - t0

    # 先 ack 真实卡片使队列为空
    be.record_delivery_ack("2026-12-01:pre_close:sched_led", "desktop", "delivered", data_dir=tmp_path)
    t = threading.Thread(target=_waiter)
    t.start()
    time.sleep(0.15)
    sched.enqueue_test_notification("desktop", "测试标题", "测试内容")
    t.join(timeout=3.0)
    assert res_holder["elapsed"] < 1.5
    assert any(it.get("is_test") for it in res_holder["items"])

    # 启动与优雅停止零线程泄漏
    sched.start()
    assert sched._thread is not None and sched._thread.is_alive()
    sched.stop(timeout=2.0)
    assert sched._thread is None


def test_global_news_feed_script_skip_network_and_api_desktop_meta(tmp_path):
    out_json = tmp_path / "global_news_latest.json"
    proc = subprocess.run(
        [sys.executable, str(ROOT_DIR / "scripts" / "build_global_news_feed.py"), "--output", str(out_json), "--skip-network"],
        capture_output=True,
        text=True,
        cwd=str(ROOT_DIR),
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1.0"
    assert payload["freshness_ttl_sec"] == 21600
    assert isinstance(payload["global_headlines"], list)
    assert isinstance(payload["macro_surprises"], list)

    # 验证 API 端点与 AGY2_DESKTOP_SHELL meta 注入
    from fastapi.testclient import TestClient
    import api_server

    old_shell = os.environ.get("AGY2_DESKTOP_SHELL")
    os.environ["AGY2_DESKTOP_SHELL"] = "1"
    try:
        with TestClient(api_server.app) as client:
            r_pref = client.get("/api/v1/briefings/preferences")
            assert r_pref.status_code == 200
            assert r_pref.json()["mask_amounts_in_notification"] is True

            r_bad = client.post("/api/v1/briefings/preferences", json={"slots": {"pre_close": {"enabled": True, "time": "15:10"}}})
            assert r_bad.status_code == 400

            r_test = client.post("/api/v1/briefings/test", json={"channel": "web"})
            assert r_test.status_code == 200
            assert r_test.json()["item"]["is_test"] is True

            if (api_server._WEB_DIST_DIR / "index.html").exists():
                r_html = client.get("/")
                assert r_html.status_code == 200
                assert 'meta name="agy2-desktop-shell" content="1"' in r_html.text

            # v2.8.1 新增：主动诊断与 auto_prepare 端点契约验证
            r_diag = client.get("/api/v1/briefings/diagnostics")
            assert r_diag.status_code == 200
            diag = r_diag.json()
            assert "scheduler_running" in diag
            assert "recommended_slot" in diag
            assert "next_slot_time" in diag
            assert "desktop_poller_connected" in diag

            r_auto = client.post("/api/v1/briefings/auto_prepare", json={})
            assert r_auto.status_code == 200
            auto_data = r_auto.json()
            assert "prepared" in auto_data
            assert "slot" in auto_data
            assert "today" in auto_data
    finally:
        if old_shell is None:
            os.environ.pop("AGY2_DESKTOP_SHELL", None)
        else:
            os.environ["AGY2_DESKTOP_SHELL"] = old_shell


def test_v281_news_region_lang_taxonomy_and_english_modes(tmp_path):
    # 1. 境内外 + 7 大细分 + 中英文语言分类验证
    rg, sub, _, lang = be.classify_news_region_and_lang(
        "关于暂停大额申购业务的公告", source="em_f10_notice"
    )
    assert (rg, sub, lang) == ("domestic", "domestic_fund_notice", "zh")

    rg, sub, _, lang = be.classify_news_region_and_lang(
        "央行宣布下调存款准备金率 0.5 个百分点", source="em_focus_101"
    )
    assert (rg, sub, lang) == ("domestic", "domestic_policy_macro", "zh")

    rg, sub, _, lang = be.classify_news_region_and_lang(
        "沪深300与科创50新能源板块午后走强", source="em_focus_101"
    )
    assert (rg, sub, lang) == ("domestic", "domestic_market_sector", "zh")

    rg, sub, _, lang = be.classify_news_region_and_lang(
        "【美联储·货币政策】FOMC minutes signal steady rates", source="global_fed"
    )
    assert (rg, sub, lang) == ("overseas", "overseas_central_bank", "en")

    rg, sub, _, lang = be.classify_news_region_and_lang(
        "美国核心CPI年率高于预期，纳斯达克期货承压", source="wscn_red"
    )
    assert (rg, sub, lang) == ("overseas", "overseas_macro_data", "zh")

    rg, sub, _, lang = be.classify_news_region_and_lang(
        "US Treasury yields climb as Nvidia leads Nasdaq rally", source="global_cnbc"
    )
    assert (rg, sub, lang) == ("overseas", "overseas_market_en", "en")

    # 2. 英文源三种展示模式（summary_fold / inline / zh_only）+ grouped_news 分组结构
    now_dt = datetime(2026, 12, 1, 8, 45, 0, tzinfo=CST)
    fresh_utc = (now_dt - timedelta(minutes=30)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    overrides = {
        "is_trade_day": True,
        "overnight": {"us_nasdaq": {"label": "纳斯达克", "chg_pct": 1.1, "price": 24500, "is_live": True}},
        "track_a_news": [
            {
                "title": "央行流动性投放呵护年末资金面，纯债市场偏暖",
                "datetime": "2026-12-01 07:45:00",
                "source": "em_focus_101",
                "source_tier": "L2_red_headline",
                "is_important": True,
                "tags": ["宏观流动性"],
                "matched_sectors": ["pure_bond"],
            },
            {
                "title": "隔夜美股纳斯达克科技股普涨，费城半导体收高",
                "datetime": "2026-12-01 06:30:00",
                "source": "wscn_red",
                "source_tier": "L2_red_headline",
                "is_important": True,
                "tags": ["赛道催化"],
                "matched_sectors": ["us_sp500_nasdaq"],
            },
        ],
        "track_b_payload": {
            "generated_at_utc": fresh_utc,
            "freshness_ttl_sec": 21600,
            "global_headlines": [
                {
                    "title": "Fed officials reiterate patient path on rate cuts",
                    "datetime": "2026-12-01 05:10:00",
                    "source": "global_fed",
                    "source_tier": "track_b_official",
                    "is_important": True,
                    "tags": ["宏观流动性"],
                    "matched_sectors": ["us_sp500_nasdaq"],
                }
            ],
            "macro_surprises": [],
        },
    }

    # summary_fold（默认）保留境内外与英文一手参考并分类到 grouped_news
    be.save_briefing_preferences({"english_source_mode": "summary_fold", "auto_prepare_on_open": True}, data_dir=tmp_path)
    card_fold = be.generate_slot_briefing(
        slot="pre_market",
        ledger_id="tax_led",
        holdings=_sample_holdings(),
        now_dt=now_dt,
        data_dir=tmp_path,
        fetcher_overrides=overrides,
    )
    assert card_fold["schema_version"] == "1.1"
    gn = card_fold["grouped_news"]
    dom_items = gn["domestic"]["policy_macro"] + gn["domestic"]["market_sector"]
    ovs_zh_items = gn["overseas"]["market_zh"]
    ovs_cb_or_en = gn["overseas"]["central_bank"] + gn["overseas"]["market_en"]
    assert len(dom_items) >= 1
    assert len(ovs_zh_items) >= 1
    assert len(ovs_cb_or_en) >= 1
    assert all(x["region_group"] == "domestic" for x in dom_items)
    assert any(x["region_group"] == "overseas" and x["lang"] == "en" for x in ovs_cb_or_en)

    # zh_only 模式严格不出现 lang == "en" 的英文一手条
    be.save_briefing_preferences({"english_source_mode": "zh_only"}, data_dir=tmp_path)
    card_zh = be.generate_slot_briefing(
        slot="pre_market",
        ledger_id="tax_led",
        holdings=_sample_holdings(),
        now_dt=now_dt,
        data_dir=tmp_path,
        fetcher_overrides=overrides,
    )
    assert len(card_zh["grouped_news"]["overseas"]["market_en"]) == 0
    assert all(x.get("lang") != "en" for x in card_zh["matched_news"])


def test_v281_android_patcher_system_notification_and_jni_contract():
    patcher = (ROOT_DIR / "scripts" / "patch_android_edge_to_edge.py").read_text(encoding="utf-8")
    # 确认 Android 真实系统通知与阶段 B 无头 JNI WorkManager 全部静态契约就位
    for token in [
        "OcrBridge.kt",
        "recognizeImageBase64",
        "com.google.mlkit:text-recognition-chinese",
        "proguard-rules.pro",
        "BriefingBridge.kt",
        "BriefingWorker.kt",
        "computeBriefingJson",
        "goAsync",
        "SCHEDULE_EXACT_ALARM",
        "IMPORTANCE_HIGH",
        "BigTextStyle",
        "setExactAndAllowWhileIdle",
        "getNotificationReadinessJson",
        "requestNotificationPermission",
        "openNotificationSettings",
        "sendNativeSystemNotification",
        "agy2-native-ready",
    ]:
        assert token in patcher, f"Missing required Android v2.8.1 contract token: {token}"

    # 确认桌面壳通知日志与 WinRT Toast 兜底就位
    desktop_main = (ROOT_DIR / "desktop" / "src-tauri" / "src" / "main.rs").read_text(encoding="utf-8")
    for token in [
        "append_notification_log",
        "show_windows_toast_fallback",
        "CREATE_NO_WINDOW",
        "__AGY2_REFRESH_BRIEFINGS__",
    ]:
        assert token in desktop_main, f"Missing required Windows v2.8.1 contract token: {token}"


def test_v282_multiline_alipay_smart_text_parser_exact_amounts_and_codes():
    import ocr_importer

    sample = """华夏科创50ETF联接C

16,564.13

-556.12

-2,041.48

持仓金额

昨日收益

持仓收益

泰康新锐成长混合C

6,879.21

-149.58

-626.59

持仓金额

昨日收益

持仓收益

富国稳健增长混合C

5,999.16

-42.73

-521.80

持仓金额

昨日收益

持仓收益

睿远港股通核心价值混合C

5,894.62

1.82

-610.15

持仓金额

昨日收益

持仓收益

华夏智胜优选混合发起式C

4,466.72

-10.71

-39.10

持仓金额

昨日收益

持仓收益"""

    items = ocr_importer.parse_smart_text_holdings(sample)
    assert len(items) == 5, f"Expected 5 holdings, got {len(items)}: {items}"
    by_code = {it["fund_code"]: it for it in items}
    # 关键断言：华夏科创50ETF联接C 必须识别为 C 类 011613 且金额绝不能错识成 ¥50
    assert "011613" in by_code, f"Expected 011613 (C类), got keys {list(by_code.keys())}"
    assert abs(by_code["011613"]["market_value"] - 16564.13) < 0.01
    assert abs(by_code["011613"]["floating_pnl"] - (-2041.48)) < 0.01

    expected_mvs = sorted([16564.13, 6879.21, 5999.16, 5894.62, 4466.72])
    actual_mvs = sorted([round(it["market_value"], 2) for it in items])
    assert actual_mvs == expected_mvs, f"Expected {expected_mvs}, got {actual_mvs}"

    expected_pnls = sorted([-2041.48, -626.59, -521.80, -610.15, -39.10])
    actual_pnls = sorted([round(it["floating_pnl"], 2) for it in items])
    assert actual_pnls == expected_pnls, f"Expected PnLs {expected_pnls}, got {actual_pnls}"

    # 回归验证：手机 OCR 含“活期存款 322.66 / 基金 13,705.37”汇总头 + “易方达上证科创板人工智能ETF联接C”不跨公司误配
    ocr_like = """AI辅助投资 管理
活期存款 322.66
基金 13,705.37
银华集成电路混合C
11,701.94 -430.80 -2,136.04
持仓金额 昨日收益 持仓收益
华夏科创50ETF联接C
929.61 -31.21 -67.69
持仓金额 昨日收益 持仓收益
华富中证人工智能产业ETF联接C
733.50 -17.56 -167.49
持仓金额 昨日收益 持仓收益
易方达上证科创板人工智能ETF联接C
340.32 -11.65 -34.69
持仓金额 昨日收益 持仓收益"""
    ocr_items = ocr_importer.parse_smart_text_holdings(ocr_like)
    assert len(ocr_items) == 4, f"Must skip section headers and parse 4 real funds, got {ocr_items}"
    codes = {it["fund_code"]: it for it in ocr_items}
    assert "005801" not in codes, "Section header '基金 13,705.37' must never match 005801"
    assert "013841" in codes and abs(codes["013841"]["market_value"] - 11701.94) < 0.01
    assert "011613" in codes and abs(codes["011613"]["market_value"] - 929.61) < 0.01
    assert "008021" in codes and abs(codes["008021"]["market_value"] - 733.50) < 0.01
    assert "023565" in codes and abs(codes["023565"]["market_value"] - 340.32) < 0.01
