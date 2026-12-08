/**
 * AGY2 4-Tier Proactive Refresh & Lakehouse Auto-Sync State Machine (v2.8.6)
 *
 * L1: 盘中极速估值 (09:30-15:00, 仅刷新 /api/v1/overview?force=true, 冷却防抖 + 页面隐藏暂停)
 * L2: 盘后官方净值与误差回检 (20:00-22:00 单次轻量刷新, 当存在非官方净值时触发)
 * L3: 自动湖仓静默同步 (盘后或本地湖仓滞后于最新已收盘交易日, 30 分钟冷却 + 镜像优先)
 * L4: 离线快照兜底 (断网/超时自动降级本地缓存, 绝不弹窗阻塞或死循环重试)
 */

import type { LakehouseStatus } from '../api/client';

export type RefreshLevel = 'L1' | 'L2' | 'L3' | 'L4';

export interface BeijingClockParts {
  ymd: string;
  weekday: number; // 0=Sun .. 6=Sat
  hour: number;
  minute: number;
  minutesOfDay: number;
}

export function getBeijingClockParts(now: Date = new Date()): BeijingClockParts {
  const bjMs = now.getTime() + 8 * 3600 * 1000;
  const bj = new Date(bjMs);
  const y = bj.getUTCFullYear();
  const m = String(bj.getUTCMonth() + 1).padStart(2, '0');
  const d = String(bj.getUTCDate()).padStart(2, '0');
  const hour = bj.getUTCHours();
  const minute = bj.getUTCMinutes();
  return {
    ymd: `${y}-${m}-${d}`,
    weekday: bj.getUTCDay(),
    hour,
    minute,
    minutesOfDay: hour * 60 + minute,
  };
}

export function isCnWeekday(now: Date = new Date()): boolean {
  const { weekday } = getBeijingClockParts(now);
  return weekday >= 1 && weekday <= 5;
}

/** A 股盘中连续竞价时段：周一至周五 09:30-11:30、13:00-15:00 (北京时间) */
export function isCnTradingSession(now: Date = new Date()): boolean {
  const { weekday, minutesOfDay } = getBeijingClockParts(now);
  if (weekday === 0 || weekday === 6) return false;
  const morning = minutesOfDay >= 9 * 60 + 30 && minutesOfDay <= 11 * 60 + 30;
  const afternoon = minutesOfDay >= 13 * 60 && minutesOfDay <= 15 * 60;
  return morning || afternoon;
}

/** 盘后官方净值集中公布窗口：周一至周五 20:00-22:00 (北京时间) */
export function isPostCloseOfficialWindow(now: Date = new Date()): boolean {
  const { weekday, minutesOfDay } = getBeijingClockParts(now);
  if (weekday === 0 || weekday === 6) return false;
  return minutesOfDay >= 20 * 60 && minutesOfDay <= 22 * 60;
}

/** 盘后/周末适合静默拉取 data-latest 湖仓包的窗口 */
export function isPostCloseSyncWindow(now: Date = new Date()): boolean {
  const { weekday, minutesOfDay } = getBeijingClockParts(now);
  if (weekday === 0 || weekday === 6) return true;
  return minutesOfDay >= 18 * 60 + 30;
}

export function isLakehouseBehind(lakehouse: LakehouseStatus | null | undefined): boolean {
  if (!lakehouse) return false;
  if (typeof lakehouse.needs_sync === 'boolean') {
    return lakehouse.needs_sync;
  }
  const latest = String(lakehouse.latest_date || '').trim().slice(0, 10);
  const completed = String(lakehouse.latest_completed_trade_date || '').trim().slice(0, 10);
  if (!latest || !completed) return false;
  return latest < completed;
}

export interface RefreshEvalInput {
  now?: Date;
  documentHidden: boolean;
  isOnline: boolean;
  lakehouse: LakehouseStatus | null | undefined;
  lastL1AtMs: number;
  lastL2Date: string;
  lastL3AtMs: number;
  hasUnofficialHoldings?: boolean;
  l1CooldownMs?: number;
  l3CooldownMs?: number;
}

export interface RefreshDecision {
  level: RefreshLevel | null;
  reason: string;
}

export const DEFAULT_L1_COOLDOWN_MS = 90 * 1000;
export const DEFAULT_L3_COOLDOWN_MS = 30 * 60 * 1000;

export function evaluateProactiveRefreshAction(input: RefreshEvalInput): RefreshDecision {
  const now = input.now ?? new Date();
  const nowMs = now.getTime();
  const l1Cd = input.l1CooldownMs ?? DEFAULT_L1_COOLDOWN_MS;
  const l3Cd = input.l3CooldownMs ?? DEFAULT_L3_COOLDOWN_MS;

  if (input.documentHidden) {
    return { level: null, reason: 'page_hidden' };
  }
  if (!input.isOnline) {
    return { level: 'L4', reason: 'offline_fallback' };
  }

  // L3: 湖仓滞后于最新已收盘交易日，且冷却已过（启动或盘后窗口均允许静默补齐）
  if (isLakehouseBehind(input.lakehouse)) {
    const l3Elapsed = nowMs - (input.lastL3AtMs || 0);
    if (l3Elapsed >= l3Cd) {
      return { level: 'L3', reason: 'lakehouse_behind_completed_trade_date' };
    }
  }

  // L2: 盘后官方净值集中披露窗口（20:00-22:00），当日仅自动执行一次
  const { ymd } = getBeijingClockParts(now);
  if (
    isPostCloseOfficialWindow(now) &&
    input.hasUnofficialHoldings &&
    input.lastL2Date !== ymd
  ) {
    return { level: 'L2', reason: 'post_close_official_nav_recheck' };
  }

  // L1: 盘中交易时段极速估值刷新（仅走 /api/v1/overview?force=true，<=1.5s）
  if (isCnTradingSession(now)) {
    const l1Elapsed = nowMs - (input.lastL1AtMs || 0);
    if (l1Elapsed >= l1Cd) {
      return { level: 'L1', reason: 'intraday_quote_refresh' };
    }
  }

  return { level: null, reason: 'idle' };
}
