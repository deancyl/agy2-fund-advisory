# -*- coding: utf-8 -*-
"""
AGY2 每日三时段简报后台调度器与长轮询唤醒器 (AGY2_FundAdvisory/briefing_scheduler.py)
================================================================================
- 零盘中高频刷网：每 30 秒纯本地内存比对北京时间与交易日历，仅在锚点补发窗内按需触发 1 次；
- 优雅退出与单测隔离：由 FastAPI `_lifespan` 启动与关闭（`threading.Event`），单测中支持 `tick(now_dt)` 确定性驱动；
- 长轮询瞬时唤醒：`wait_for_pending(channel, wait_sec)` 挂起在 `threading.Condition` 上，
  定时简报落盘或用户点击「发送测试通知」时 `< 100ms` 立即唤醒桌面端弹出原生 Windows Toast。
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from briefing_engine import (
    CST,
    VALID_SLOTS,
    _now_cst,
    get_pending_briefings_for_channel,
    load_briefing_preferences,
    load_daily_archive,
)
from trading_calendar import CalendarParser

logger = logging.getLogger("agy2.briefing_scheduler")

# 各时段补发截止边界（绝不超过 15:00 申赎红线）
CATCHUP_END_HHMM: Dict[str, str] = {
    "pre_market": "09:25",
    "midday": "12:35",
    "pre_close": "14:55",
}


class BriefingScheduler:
    def __init__(
        self,
        generator_fn: Callable[[str], Dict[str, Any]],
        active_ledger_fn: Callable[[], str],
        data_dir: Optional[Path] = None,
        check_interval_sec: float = 30.0,
    ) -> None:
        self._generator_fn = generator_fn
        self._active_ledger_fn = active_ledger_fn
        self._data_dir = data_dir
        self._check_interval_sec = max(1.0, float(check_interval_sec))
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._cond = threading.Condition()
        self._ephemeral_test_queue: Dict[str, List[Dict[str, Any]]] = {"desktop": [], "web": []}
        self._retry_tracker: Dict[str, Tuple[int, float]] = {}  # key -> (attempts, next_retry_ts)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="agy2-briefing-scheduler",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        with self._cond:
            self._cond.notify_all()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._thread = None

    def notify_new_briefing(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def enqueue_test_notification(self, channel: str, title: str, body: str) -> Dict[str, Any]:
        ch = str(channel or "desktop").strip().lower()
        item = {
            "briefing_id": f"test:{int(time.time() * 1000)}:{ch}",
            "slot": "pre_close",
            "slot_label": "测试通知",
            "ledger_id": self._active_ledger_fn(),
            "trade_date": _now_cst().strftime("%Y-%m-%d"),
            "title": title,
            "body": body,
            "action_verdict": "INFO_ONLY",
            "is_test": True,
        }
        with self._cond:
            q = self._ephemeral_test_queue.setdefault(ch, [])
            q.append(item)
            if len(q) > 5:
                del q[:-5]
            self._cond.notify_all()
        return item

    def pop_pending(
        self,
        channel: str,
        ledger_id: Optional[str] = None,
        wait_sec: float = 0.0,
        now_dt: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        ch = str(channel or "web").strip().lower()
        lid = str(ledger_id or "").strip() or self._active_ledger_fn()
        wait_clamped = max(0.0, min(25.0, float(wait_sec or 0.0)))
        deadline = time.monotonic() + wait_clamped

        with self._cond:
            while True:
                items: List[Dict[str, Any]] = []
                # 1. 优先消费内存临时测试通知（不污染归档）
                test_q = self._ephemeral_test_queue.get(ch)
                if test_q:
                    items.extend(test_q)
                    test_q.clear()
                # 2. 当日未送达真实简报
                real_items = get_pending_briefings_for_channel(
                    channel=ch,
                    ledger_id=lid,
                    now_dt=now_dt,
                    data_dir=self._data_dir,
                )
                items.extend(real_items)
                if items or self._stop_event.is_set():
                    return items
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return []
                self._cond.wait(timeout=min(rem, 1.0))

    def tick(self, now_dt: Optional[datetime] = None, is_trade_day_override: Optional[bool] = None) -> List[str]:
        """单次调度检查（返回本次成功生成的 slot 列表，供后台循环与单测复用）。"""
        now_c = _now_cst(now_dt)
        today_s = now_c.strftime("%Y-%m-%d")
        prefs = load_briefing_preferences(self._data_dir)
        if not prefs.get("enabled", True):
            return []

        if is_trade_day_override is None:
            cal = CalendarParser()
            if not cal.is_trade_day(today_s):
                return []
        elif not is_trade_day_override:
            return []

        lid = self._active_ledger_fn()
        arch = load_daily_archive(today_s, self._data_dir)
        existing_slots = ((arch.get("ledgers") or {}).get(lid) or {}).get("slots") or {}
        hhmm = now_c.strftime("%H:%M")
        now_ts = now_c.timestamp()
        triggered: List[str] = []

        for slot in VALID_SLOTS:
            sc = (prefs.get("slots") or {}).get(slot) or {}
            if not sc.get("enabled", True):
                continue
            target_hhmm = str(sc.get("time") or "23:59")
            catchup_end = CATCHUP_END_HHMM[slot]
            if not (target_hhmm <= hhmm <= catchup_end):
                continue

            # 若已有非离线降级卡片，则今日不再重复触发
            prev_card = existing_slots.get(slot)
            retry_key = f"{today_s}:{slot}:{lid}"
            if isinstance(prev_card, dict):
                if prev_card.get("data_quality") != "degraded_offline":
                    continue
                attempts, next_ts = self._retry_tracker.get(retry_key, (1, 0.0))
                if attempts >= 2 or now_ts < next_ts:
                    continue

            try:
                card = self._generator_fn(slot)
                if isinstance(card, dict) and card.get("data_quality") == "degraded_offline":
                    attempts = self._retry_tracker.get(retry_key, (0, 0.0))[0] + 1
                    self._retry_tracker[retry_key] = (attempts, now_ts + 90.0)
                else:
                    self._retry_tracker.pop(retry_key, None)
                triggered.append(slot)
                self.notify_new_briefing()
            except Exception as exc:
                logger.warning("BriefingScheduler slot=%s failed: %s", slot, exc)
                attempts = self._retry_tracker.get(retry_key, (0, 0.0))[0] + 1
                self._retry_tracker[retry_key] = (attempts, now_ts + 90.0)

        return triggered

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.tick()
            except Exception as exc:
                logger.warning("BriefingScheduler tick exception: %s", exc)
            self._stop_event.wait(timeout=self._check_interval_sec)
