import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  DEFAULT_L1_COOLDOWN_MS,
  DEFAULT_L3_COOLDOWN_MS,
  evaluateProactiveRefreshAction,
  getBeijingClockParts,
  type RefreshLevel,
} from '../utils/refreshStateMachine';
import {
  api,
  type BacktestCurvesResponse,
  type BenchmarkHorizonSummary,
  type BlueprintItem,
  type BlueprintResponse,
  type BriefingSlot,
  type DailyBriefingCard,
  type LakehouseStatus,
  type LedgerMeta,
  type OverviewResponse,
  type SolvedPortfolioContext,
  type UniverseMode,
} from '../api/client';
import type { ConfirmModalConfig } from '../components/ConfirmDialog';
import {
  consumeNativePendingBriefingSlot,
  getNativeNotificationReadiness,
  setNativeBriefingSchedule,
  subscribeAndroidNativeReady,
} from '../utils/androidNative';
import {
  getBrowserNotificationPermission,
  getLocalWebNotifOptIn,
  getNotificationHostEnvironment,
  isBrowserNotificationSupported,
  showBrowserNotification,
} from '../utils/browserNotification';

export type MainTab = 'quant_lab' | 'market' | 'holdings' | 'rebalance';
export type DataCenterTab = 'import' | 'ledgers' | 'backups' | 'lakehouse' | 'settings';

export interface AppliedSolveParams {
  riskLevel: string;
  modelId: string;
  fundCount: number;
  targetReturnPct: number;
  horizonMonths: number;
  universeMode: UniverseMode;
  excludeCodes: string[];
  includeCodes: string[];
}

export interface SavedSnapshot {
  id: string;
  label: string;
  savedAt: string;
  lakehouseDate: string;
  params: AppliedSolveParams;
  modelName: string;
  commonStartDate: string;
  y1: BenchmarkHorizonSummary | null;
  all: BenchmarkHorizonSummary | null;
  goalHitRatePct: number;
  condWinRatePct: number;
  mcProbPct: number;
  oosWinRatePct: number;
  portfolioVolPct: number;
  maxPcrPct: number;
  items: Array<{
    fund_code: string;
    fund_name: string;
    bucket_label: string;
    weight_pct: number;
    pcr_pct: number;
    quant_score: number;
  }>;
}

export interface ToastMessage {
  id: number;
  text: string;
  tone?: 'default' | 'success' | 'warning' | 'error';
  undoSnapshotId?: string;
}

const SNAPSHOT_STORAGE_KEY = 'agy2_saved_snapshots_v1';
const MOBILE_DEFAULT_TAB_KEY = 'agy2_mobile_default_tab';
const VALID_MAIN_TABS: MainTab[] = ['market', 'holdings', 'rebalance', 'quant_lab'];

function loadMobileDefaultTab(): MainTab {
  try {
    const raw = window.localStorage.getItem(MOBILE_DEFAULT_TAB_KEY) as MainTab | null;
    if (raw && VALID_MAIN_TABS.includes(raw)) return raw;
  } catch {
    // ignore storage errors
  }
  return 'market';
}

// 贴合低利率环境（10Y 国债 ~1.6%）的各风险档位务实默认目标，用户在未手动改目标时切换档位自动联动
const TIER_PRAGMATIC_GOALS: Record<string, { ret: number; mon: number }> = {
  C1: { ret: 3, mon: 12 },
  C2: { ret: 5, mon: 12 },
  C3: { ret: 15, mon: 24 },
  C4: { ret: 24, mon: 24 },
  C5: { ret: 45, mon: 36 },
};

function loadSnapshotsFromStorage(): SavedSnapshot[] {
  try {
    const raw = window.localStorage.getItem(SNAPSHOT_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed.slice(0, 4) : [];
  } catch {
    return [];
  }
}

function sameList(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false;
  const sa = [...a].sort();
  const sb = [...b].sort();
  return sa.every((v, idx) => v === sb[idx]);
}

interface WorkbenchContextValue {
  // 导航与壳状态
  activeTab: MainTab;
  setActiveTab: (tab: MainTab) => void;
  mobileDefaultTab: MainTab;
  setMobileDefaultTab: (tab: MainTab) => void;
  sidebarCollapsed: boolean;
  setSidebarCollapsed: (v: boolean | ((p: boolean) => boolean)) => void;

  // 账本与宏观/湖仓状态
  ledgers: LedgerMeta[];
  activeLedgerId: string;
  currentLedger?: LedgerMeta;
  overview: OverviewResponse | null;
  overviewError: string;
  lakehouse: LakehouseStatus | null;
  refreshLevel: RefreshLevel;
  lakehouseOutdatedHint: string;
  refreshing: boolean;
  refreshTick: number;
  syncingDaily: boolean;
  switchLedger: (id: string) => Promise<void>;
  createLedger: (name: string, initialCash?: number, description?: string) => Promise<void>;
  updateLedger: (ledgerId: string, payload: { name?: string; description?: string; available_cash?: number }) => Promise<void>;
  deleteLedger: (ledgerId: string) => Promise<void>;
  cloneLedger: (ledgerId: string, targetName?: string) => Promise<void>;
  undoSnapshot: (snapshotId: string, toastId?: number) => Promise<void>;
  refreshAll: () => Promise<void>;
  notifyDataMutated: (msg: string, undoSnapshotId?: string | null) => Promise<void>;
  syncLakehouseDaily: () => Promise<void>;

  // 量化实验室核心状态（切 Tab 保活，后台求解不中断）
  riskLevel: string;
  setRiskLevel: (v: string) => void;
  modelId: string;
  setModelId: (v: string) => void;
  fundCount: number;
  setFundCount: (v: number) => void;
  amount: number;
  setAmount: (v: number) => void;
  targetReturnPct: number;
  horizonMonths: number;
  setGoal: (ret: number, mon: number) => void;
  universeMode: UniverseMode;
  setUniverseMode: (v: UniverseMode) => void;
  period: string;
  setPeriod: (p: string) => void;
  excludeCodes: string[];
  includeCodes: string[];
  toggleExcludeCode: (code: string, autoSolve?: boolean) => void;
  toggleIncludeCode: (code: string, autoSolve?: boolean) => void;
  clearConstraints: (autoSolve?: boolean) => void;

  blueprint: BlueprintResponse | null;
  curves: BacktestCurvesResponse | null;
  curvesLoading: boolean;
  appliedParams: AppliedSolveParams | null;
  solvedContext: SolvedPortfolioContext;
  isDirty: boolean;
  staleHint: string;
  solving: boolean;
  solveProgress: number;
  solveStage: string;
  solveElapsedMs: number;
  solveError: string;
  runAsyncQuantSolve: (overrides?: Partial<AppliedSolveParams>, force?: boolean) => Promise<void>;

  // A/B 方案对比快照
  snapshots: SavedSnapshot[];
  saveCurrentSnapshot: (customLabel?: string) => void;
  removeSnapshot: (id: string) => void;
  applySnapshotToLab: (snap: SavedSnapshot, autoSolve?: boolean) => void;
  refreshSnapshot: (id: string) => Promise<void>;

  // 全局检查器 / 弹窗 / 命令面板 / Toast
  inspectorFundCode: string | null;
  inspectorFundMeta: BlueprintItem | null;
  openInspector: (code: string) => void;
  closeInspector: () => void;
  fullDetailFundCode: string | null;
  openFullDetail: (code: string) => void;
  closeFullDetail: () => void;
  dataCenterTab: DataCenterTab | null;
  openDataCenter: (tab?: DataCenterTab) => void;
  closeDataCenter: () => void;
  commandOpen: boolean;
  setCommandOpen: (v: boolean | ((p: boolean) => boolean)) => void;
  briefingOpen: boolean;
  briefingSlot: BriefingSlot;
  setBriefingSlot: (s: BriefingSlot) => void;
  briefingUnreadCount: number;
  latestUnreadBriefing: DailyBriefingCard | null;
  openBriefingDrawer: (slot?: BriefingSlot) => void;
  closeBriefingDrawer: () => void;
  dismissUnreadBriefing: (card: DailyBriefingCard) => Promise<void>;
  refreshBriefingsOverview: () => Promise<void>;
  confirmModal: ConfirmModalConfig | null;
  openConfirm: (cfg: ConfirmModalConfig) => void;
  closeConfirm: () => void;
  toasts: ToastMessage[];
  pushToast: (text: string, tone?: ToastMessage['tone'], undoSnapshotId?: string | null) => void;
}

const WorkbenchContext = createContext<WorkbenchContextValue | null>(null);

export function WorkbenchProvider({ children }: { children: ReactNode }) {
  const [mobileDefaultTab, setMobileDefaultTabState] = useState<MainTab>(() =>
    typeof window !== 'undefined' ? loadMobileDefaultTab() : 'market'
  );
  const [activeTab, setActiveTabState] = useState<MainTab>(() => {
    if (typeof window !== 'undefined' && window.innerWidth < 768) {
      return loadMobileDefaultTab();
    }
    return 'quant_lab';
  });
  const setMobileDefaultTab = useCallback((tab: MainTab) => {
    setMobileDefaultTabState(tab);
    try {
      window.localStorage.setItem(MOBILE_DEFAULT_TAB_KEY, tab);
    } catch {
      // ignore storage errors
    }
  }, []);
  const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(() =>
    typeof window !== 'undefined' ? window.innerWidth < 1360 : false
  );

  // 账本、总览、湖仓（初始为空，等待 /api/v1/ledgers 返回本机真实活动账本，避免干净部署盲查固定 ID）
  const [ledgers, setLedgers] = useState<LedgerMeta[]>([]);
  const [activeLedgerId, setActiveLedgerId] = useState<string>('');
  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [overviewError, setOverviewError] = useState<string>('');
  const [lakehouse, setLakehouse] = useState<LakehouseStatus | null>(null);
  const [refreshLevel, setRefreshLevel] = useState<RefreshLevel>('L1');
  const [lakehouseOutdatedHint, setLakehouseOutdatedHint] = useState('');
  const [refreshing, setRefreshing] = useState(false);
  const [refreshTick, setRefreshTick] = useState(0);
  const [syncingDaily, setSyncingDaily] = useState(false);
  const syncingDailyRef = useRef(false);
  const lastL1AtRef = useRef<number>(Date.now());
  const lastL2DateRef = useRef<string>('');
  const lastL3AtRef = useRef<number>(0);

  // 量化求解器参数（顶层常驻保活；前端首屏默认低费指数核心 + C3 2年+15% 务实目标）
  const [riskLevel, setRiskLevelState] = useState('C3');
  const [modelId, setModelId] = useState('all_weather');
  const [fundCount, setFundCount] = useState(6);
  const [amount, setAmount] = useState(50000);
  const [targetReturnPct, setTargetReturnPct] = useState(15);
  const [horizonMonths, setHorizonMonths] = useState(24);
  const [universeMode, setUniverseMode] = useState<UniverseMode>('index_only');
  const goalManuallyEditedRef = useRef(false);
  const [period, setPeriodState] = useState('1y');
  const [excludeCodes, setExcludeCodes] = useState<string[]>([]);
  const [includeCodes, setIncludeCodes] = useState<string[]>([]);

  const [blueprint, setBlueprint] = useState<BlueprintResponse | null>(null);
  const [curves, setCurves] = useState<BacktestCurvesResponse | null>(null);
  const [curvesLoading, setCurvesLoading] = useState(false);
  const [appliedParams, setAppliedParams] = useState<AppliedSolveParams | null>(null);
  const [solving, setSolving] = useState(false);
  const [solveProgress, setSolveProgress] = useState(0);
  const [solveStage, setSolveStage] = useState('');
  const [solveElapsedMs, setSolveElapsedMs] = useState(0);
  const [solveError, setSolveError] = useState('');
  const solveSeqRef = useRef(0);
  const mountedRef = useRef(true);

  // A/B 快照
  const [snapshots, setSnapshots] = useState<SavedSnapshot[]>(loadSnapshotsFromStorage);

  // 全局浮层与确认框
  const [inspectorFundCode, setInspectorFundCode] = useState<string | null>(null);
  const [fullDetailFundCode, setFullDetailFundCode] = useState<string | null>(null);
  const [dataCenterTab, setDataCenterTab] = useState<DataCenterTab | null>(null);
  const [commandOpen, setCommandOpen] = useState(false);
  const [confirmModal, setConfirmModal] = useState<ConfirmModalConfig | null>(null);
  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  const toastSeqRef = useRef(0);

  const pushToast = useCallback(
    (text: string, tone: ToastMessage['tone'] = 'default', undoSnapshotId?: string | null) => {
      const id = ++toastSeqRef.current;
      const snapId = undoSnapshotId && String(undoSnapshotId).trim() ? String(undoSnapshotId).trim() : undefined;
      setToasts((prev) => [...prev.slice(-2), { id, text, tone, undoSnapshotId: snapId }]);
      setTimeout(
        () => {
          setToasts((prev) => prev.filter((t) => t.id !== id));
        },
        snapId ? 8500 : 3400
      );
    },
    []
  );

  useEffect(() => {
    try {
      window.localStorage.setItem(SNAPSHOT_STORAGE_KEY, JSON.stringify(snapshots));
    } catch {
      // ignore quota error
    }
  }, [snapshots]);

  // Ctrl+K / Cmd+K 全局命令面板快捷键
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setCommandOpen((v) => !v);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      solveSeqRef.current += 1;
    };
  }, []);

  const loadCore = useCallback(
    async (targetLedger?: string, force = false) => {
      setRefreshing(true);
      try {
        const lRes = await api.getLedgers();
        if (!mountedRef.current) return;
        const items = lRes.items || [];
        setLedgers(items);
        const lid = targetLedger || lRes.active_ledger_id || items[0]?.id || '';
        setActiveLedgerId(lid);
        const ov = await api.getOverview(lid || undefined, force);
        if (mountedRef.current) {
          setOverview(ov);
          setOverviewError('');
        }
      } catch (e) {
        const msg = e instanceof Error ? e.message : '后端连接失败，请确认 api_server 已启动';
        if (mountedRef.current) {
          setOverviewError(msg);
          setRefreshLevel('L4');
        }
        pushToast(msg, 'error');
      } finally {
        if (mountedRef.current) setRefreshing(false);
      }
    },
    [pushToast]
  );

  useEffect(() => {
    void loadCore();
    api
      .getLakehouseStatus()
      .then((st) => {
        if (mountedRef.current) setLakehouse(st);
      })
      .catch(() => {});
  }, [loadCore]);

  const setActiveTab = useCallback((tab: MainTab) => {
    setFullDetailFundCode(null);
    setActiveTabState(tab);
  }, []);

  const setRiskLevel = useCallback((v: string) => {
    setRiskLevelState(v);
    if (!goalManuallyEditedRef.current) {
      const preset = TIER_PRAGMATIC_GOALS[v];
      if (preset) {
        setTargetReturnPct(preset.ret);
        setHorizonMonths(preset.mon);
      }
    }
  }, []);

  const setGoal = useCallback((ret: number, mon: number) => {
    goalManuallyEditedRef.current = true;
    setTargetReturnPct(Math.max(2, Math.min(60, Math.round(ret) || 10)));
    setHorizonMonths(mon);
  }, []);

  const runAsyncQuantSolve = useCallback(
    async (overrides?: Partial<AppliedSolveParams>, force = false) => {
      const seq = ++solveSeqRef.current;
      const eff: AppliedSolveParams = {
        riskLevel: overrides?.riskLevel ?? riskLevel,
        modelId: overrides?.modelId ?? modelId,
        fundCount: overrides?.fundCount ?? fundCount,
        targetReturnPct: overrides?.targetReturnPct ?? targetReturnPct,
        horizonMonths: overrides?.horizonMonths ?? horizonMonths,
        universeMode: overrides?.universeMode ?? universeMode,
        excludeCodes: overrides?.excludeCodes ?? excludeCodes,
        includeCodes: overrides?.includeCodes ?? includeCodes,
      };
      const cap = Math.max(1000, amount || 50000);

      setSolving(true);
      setSolveProgress(6);
      setSolveStage('正在启动全市场量化求解任务...');
      setSolveElapsedMs(0);
      setSolveError('');

      try {
        const startRes = await api.startQuantSolve({
          risk_level: eff.riskLevel,
          amount: cap,
          fund_count: eff.fundCount,
          model: eff.modelId,
          target_return_pct: eff.targetReturnPct,
          horizon_months: eff.horizonMonths,
          universe_mode: eff.universeMode,
          period,
          force,
          exclude_codes: eff.excludeCodes,
          include_codes: eff.includeCodes,
        });

        if (!mountedRef.current || solveSeqRef.current !== seq) return;
        setSolveProgress(Math.max(8, startRes.progress_pct || 8));
        if (startRes.stage_text) setSolveStage(startRes.stage_text);

        const jobId = startRes.job_id;
        for (let i = 0; i < 240; i++) {
          await new Promise((r) => setTimeout(r, 320));
          if (!mountedRef.current || solveSeqRef.current !== seq) return;
          const st = await api.pollQuantSolve(jobId);
          if (!mountedRef.current || solveSeqRef.current !== seq) return;

          setSolveProgress(st.progress_pct ?? 50);
          if (st.stage_text) setSolveStage(st.stage_text);
          if (st.elapsed_ms !== undefined) setSolveElapsedMs(st.elapsed_ms);

          if (st.status === 'done' && st.result) {
            const bp = st.result.blueprint;
            const bt = st.result.backtest_curves;
            setBlueprint(bp);
            setCurves(bt);
            // 若后端因 index_only 自动解绑了主动基金锁定，保持前端约束列表与生效列表同步
            const effInc = bp.constraint_audit?.include_codes ?? eff.includeCodes;
            const effEx = bp.constraint_audit?.exclude_codes ?? eff.excludeCodes;
            if (!sameList(effInc, eff.includeCodes)) {
              setIncludeCodes(effInc);
            }
            setAppliedParams({ ...eff, excludeCodes: effEx, includeCodes: effInc });
            setSolveProgress(100);
            setSolving(false);
            if (bp.constraint_audit?.warnings?.length) {
              pushToast(bp.constraint_audit.warnings[0], 'warning');
            }
            return;
          }
          if (st.status === 'error') {
            setSolveError(st.error || st.stage_text || '量化求解异常，请重试');
            setSolving(false);
            return;
          }
        }
        setSolveError('量化求解耗时超限，请稍后重试');
        setSolving(false);
      } catch (err) {
        if (!mountedRef.current || solveSeqRef.current !== seq) return;
        setSolveError(err instanceof Error ? err.message : '求解请求失败');
        setSolving(false);
      }
    },
    [riskLevel, modelId, fundCount, targetReturnPct, horizonMonths, universeMode, excludeCodes, includeCodes, amount, period, pushToast]
  );

  // 首次启动执行一次默认全市场量化求解（此后参数变动由用户显式点击 CTA 或快捷排除/锁定触发）
  const initSolvedRef = useRef(false);
  useEffect(() => {
    if (initSolvedRef.current) return;
    initSolvedRef.current = true;
    void runAsyncQuantSolve(undefined, false);
  }, [runAsyncQuantSolve]);

  // 切换回测统计周期（3m/6m/1y/2y/all）直接复用已求解参数缓存秒级切片
  const setPeriod = useCallback(
    (nextPeriod: string) => {
      setPeriodState(nextPeriod);
      if (!appliedParams) return;
      setCurvesLoading(true);
      api
        .getBacktestCurves(
          appliedParams.riskLevel,
          appliedParams.modelId,
          appliedParams.fundCount,
          nextPeriod,
          'model_live',
          appliedParams.targetReturnPct,
          appliedParams.horizonMonths,
          false,
          appliedParams.universeMode,
          appliedParams.excludeCodes,
          appliedParams.includeCodes
        )
        .then((res) => {
          if (mountedRef.current) setCurves(res);
        })
        .catch(() => {})
        .finally(() => {
          if (mountedRef.current) setCurvesLoading(false);
        });
    },
    [appliedParams]
  );

  const toggleExcludeCode = useCallback(
    (code: string, autoSolve = false) => {
      const nextInc = includeCodes.filter((c) => c !== code);
      const exists = excludeCodes.includes(code);
      const nextEx = exists ? excludeCodes.filter((c) => c !== code) : [...excludeCodes, code];
      setIncludeCodes(nextInc);
      setExcludeCodes(nextEx);
      pushToast(exists ? `已取消排除 ${code}` : `已将 ${code} 加入排除清单`, 'default');
      if (autoSolve) {
        void runAsyncQuantSolve({ excludeCodes: nextEx, includeCodes: nextInc }, false);
      }
    },
    [excludeCodes, includeCodes, pushToast, runAsyncQuantSolve]
  );

  const toggleIncludeCode = useCallback(
    (code: string, autoSolve = false) => {
      const nextEx = excludeCodes.filter((c) => c !== code);
      const exists = includeCodes.includes(code);
      const nextInc = exists ? includeCodes.filter((c) => c !== code) : [...includeCodes, code];
      setExcludeCodes(nextEx);
      setIncludeCodes(nextInc);
      pushToast(exists ? `已解除锁定 ${code}` : `已锁定 ${code} 必选参与组合`, 'default');
      if (autoSolve) {
        void runAsyncQuantSolve({ excludeCodes: nextEx, includeCodes: nextInc }, false);
      }
    },
    [excludeCodes, includeCodes, pushToast, runAsyncQuantSolve]
  );

  const clearConstraints = useCallback(
    (autoSolve = false) => {
      setExcludeCodes([]);
      setIncludeCodes([]);
      pushToast('已清空所有排除与锁定约束', 'default');
      if (autoSolve) {
        void runAsyncQuantSolve({ excludeCodes: [], includeCodes: [] }, false);
      }
    },
    [pushToast, runAsyncQuantSolve]
  );

  const switchLedger = useCallback(
    async (id: string) => {
      try {
        await api.setActiveLedger(id);
        setActiveLedgerId(id);
        await loadCore(id, false);
        setRefreshTick((t) => t + 1);
        const found = ledgers.find((l) => l.id === id);
        pushToast(`已切换账本：${found?.name || id}`, 'success');
      } catch (e) {
        pushToast(e instanceof Error ? e.message : '切换账本失败', 'error');
      }
    },
    [ledgers, loadCore, pushToast]
  );

  const createLedger = useCallback(
    async (name: string, initialCash = 0, description?: string) => {
      const res = await api.createLedger(name.trim(), initialCash, description);
      await loadCore(res.ledger_id, true);
      setRefreshTick((t) => t + 1);
      setActiveTab('holdings');
      pushToast(`已新建账本「${res.name}」`, 'success');
    },
    [loadCore, pushToast, setActiveTab]
  );

  const updateLedger = useCallback(
    async (ledgerId: string, payload: { name?: string; description?: string; available_cash?: number }) => {
      const res = await api.updateLedger(ledgerId, payload);
      await loadCore(activeLedgerId || ledgerId, true);
      setRefreshTick((t) => t + 1);
      pushToast(res.undo_summary || `已更新账本「${res.name}」`, 'success', res.undo_snapshot_id);
    },
    [activeLedgerId, loadCore, pushToast]
  );

  const deleteLedger = useCallback(
    async (ledgerId: string) => {
      const res = await api.deleteLedger(ledgerId);
      const nextId = res.active_ledger_id || '';
      setActiveLedgerId(nextId);
      await loadCore(nextId || undefined, true);
      setRefreshTick((t) => t + 1);
      pushToast(res.undo_summary || '已删除账本', 'success', res.undo_snapshot_id);
    },
    [loadCore, pushToast]
  );

  const cloneLedger = useCallback(
    async (ledgerId: string, targetName?: string) => {
      const res = await api.cloneLedger(ledgerId, targetName);
      await loadCore(res.ledger_id, true);
      setRefreshTick((t) => t + 1);
      pushToast(`已复制为新账本「${res.name}」`, 'success');
    },
    [loadCore, pushToast]
  );

  const undoSnapshot = useCallback(
    async (snapshotId: string, toastId?: number) => {
      try {
        if (toastId !== undefined) {
          setToasts((prev) => prev.filter((t) => t.id !== toastId));
        }
        await api.restoreBackup(snapshotId);
        await loadCore(undefined, true);
        setRefreshTick((t) => t + 1);
        pushToast('已撤销上一步操作并还原账本', 'success');
      } catch (e) {
        pushToast(e instanceof Error ? e.message : '撤销失败，请前往冷备快照还原', 'error');
      }
    },
    [loadCore, pushToast]
  );

  const refreshAll = useCallback(async () => {
    await loadCore(activeLedgerId, true);
    setRefreshTick((t) => t + 1);
    pushToast('已同步最新行情与持仓估值', 'success');
  }, [activeLedgerId, loadCore, pushToast]);

  const notifyDataMutated = useCallback(
    async (msg: string, undoSnapshotId?: string | null) => {
      await loadCore(activeLedgerId, true);
      setRefreshTick((t) => t + 1);
      pushToast(msg, 'success', undoSnapshotId);
    },
    [activeLedgerId, loadCore, pushToast]
  );

  const runLakehouseDailySync = useCallback(async (silent: boolean) => {
    if (syncingDailyRef.current) return;
    syncingDailyRef.current = true;
    setSyncingDaily(true);
    setRefreshLevel('L3');
    lastL3AtRef.current = Date.now();
    try {
      const res = await api.syncLakehouseDaily(30);
      if (!mountedRef.current) return;
      if (res.status === 'cooldown' || res.status === 'cooldown_skipped') {
        if (!silent) pushToast(res.message || '冷却期内无需重复同步', 'default');
      } else if (res.status === 'up_to_date') {
        const ch = res.sync_channel === 'remote_bundle_manifest' ? 'GitHub 云端包' : '本地湖仓';
        if (!silent) {
          pushToast(`${ch}已是最新交易日（${res.latest_date || lakehouse?.latest_date || ''}）`, 'success');
        }
        const st = await api.getLakehouseStatus().catch(() => null);
        if (mountedRef.current && st) setLakehouse(st);
      } else if (res.status === 'updated') {
        const ch =
          res.sync_channel === 'remote_bundle'
            ? '云端包 data-latest'
            : `本机直连东财（${res.requests_used || 6} 次批量请求）`;
        const latestLabel = res.latest_date || '';
        pushToast(`湖仓已更新至 ${latestLabel} · 来源：${ch}，已自动联动刷新估值`, 'success');
        const st = await api.getLakehouseStatus().catch(() => null);
        if (mountedRef.current && st) setLakehouse(st);
        if (mountedRef.current) {
          setLakehouseOutdatedHint(
            latestLabel ? `湖仓已更新至 ${latestLabel}，建议在量化实验室重算最新方案` : '湖仓已更新，建议重算方案'
          );
          setRefreshTick((t) => t + 1);
        }
        await loadCore(activeLedgerId || undefined, true);
      } else if (!silent) {
        pushToast(res.message || '同步状态已刷新', 'default');
      }
      if (mountedRef.current) setRefreshLevel('L1');
    } catch (e) {
      if (mountedRef.current) setRefreshLevel('L4');
      if (!silent) {
        pushToast(e instanceof Error ? e.message : '盘后安全日更失败', 'error');
      }
    } finally {
      syncingDailyRef.current = false;
      if (mountedRef.current) setSyncingDaily(false);
    }
  }, [activeLedgerId, lakehouse, loadCore, pushToast]);

  const syncLakehouseDaily = useCallback(async () => {
    await runLakehouseDailySync(false);
  }, [runLakehouseDailySync]);

  // 4 级主动刷新与盘后自动湖仓静默同步调度（页面隐藏自动暂停，断网降级 L4）
  useEffect(() => {
    const runTick = () => {
      if (!mountedRef.current) return;
      const isOnline = typeof navigator === 'undefined' ? true : navigator.onLine !== false;
      const documentHidden = typeof document !== 'undefined' && document.hidden;
      const decision = evaluateProactiveRefreshAction({
        now: new Date(),
        documentHidden,
        isOnline,
        lakehouse,
        lastL1AtMs: lastL1AtRef.current,
        lastL2Date: lastL2DateRef.current,
        lastL3AtMs: lastL3AtRef.current,
        hasUnofficialHoldings: Boolean(overview && !overview.is_official_nav),
        l1CooldownMs: DEFAULT_L1_COOLDOWN_MS,
        l3CooldownMs: DEFAULT_L3_COOLDOWN_MS,
      });

      if (decision.level === 'L4') {
        setRefreshLevel('L4');
        return;
      }
      if (decision.level === 'L3') {
        void runLakehouseDailySync(true);
      } else if (decision.level === 'L2') {
        lastL2DateRef.current = getBeijingClockParts().ymd;
        setRefreshLevel('L2');
        void loadCore(activeLedgerId || undefined, true).then(() => {
          if (mountedRef.current) {
            setRefreshTick((t) => t + 1);
            setRefreshLevel('L1');
          }
        });
      } else if (decision.level === 'L1') {
        lastL1AtRef.current = Date.now();
        setRefreshLevel('L1');
        void loadCore(activeLedgerId || undefined, true);
      }
    };

    const bootTimer = window.setTimeout(runTick, 1800);
    const intervalId = window.setInterval(runTick, 60 * 1000);
    const onOnline = () => {
      if (mountedRef.current) {
        setRefreshLevel('L1');
        runTick();
      }
    };
    const onOffline = () => {
      if (mountedRef.current) setRefreshLevel('L4');
    };
    window.addEventListener('online', onOnline);
    window.addEventListener('offline', onOffline);
    return () => {
      window.clearTimeout(bootTimer);
      window.clearInterval(intervalId);
      window.removeEventListener('online', onOnline);
      window.removeEventListener('offline', onOffline);
    };
  }, [activeLedgerId, lakehouse, loadCore, overview, runLakehouseDailySync]);

  // A/B 快照管理（强绑定湖仓截止日与固定双口径指标）
  const saveCurrentSnapshot = useCallback(
    (customLabel?: string) => {
      if (!blueprint || !appliedParams) {
        pushToast('当前尚无已求解方案可保存', 'warning');
        return;
      }
      const nextIdx = snapshots.length + 1;
      const uTag = appliedParams.universeMode === 'full_market' ? '全市场' : '仅指数';
      const defaultLbl = `方案 ${String.fromCharCode(64 + ((nextIdx - 1) % 4) + 1)} · ${appliedParams.riskLevel} ${blueprint.model_meta?.name?.slice(0, 4) || appliedParams.modelId} (${uTag})`;
      const snap: SavedSnapshot = {
        id: `snap_${Date.now()}`,
        label: customLabel?.trim() || defaultLbl,
        savedAt: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
        lakehouseDate: lakehouse?.latest_date || blueprint.funnel_audit?.lakehouse_latest_date || '',
        params: { ...appliedParams },
        modelName: blueprint.model_meta?.name || appliedParams.modelId,
        commonStartDate: blueprint.real_bt_info?.common_start_date || curves?.real_bt_info?.common_start_date || '',
        y1: curves?.benchmark_horizons?.y1 ?? null,
        all: curves?.benchmark_horizons?.all ?? null,
        goalHitRatePct: blueprint.goal_analysis?.historical_hit_rate_pct ?? 0,
        condWinRatePct: blueprint.goal_analysis?.conditional_win_rate_pct ?? 0,
        mcProbPct: blueprint.goal_analysis?.monte_carlo_prob_pct ?? 0,
        oosWinRatePct: blueprint.solver_audit?.oos_conditional_win_rate_pct ?? 0,
        portfolioVolPct: blueprint.solver_audit?.portfolio_vol_annual_pct ?? 0,
        maxPcrPct: blueprint.solver_audit?.max_risk_pcr_pct ?? 0,
        items: (blueprint.items || []).map((it) => ({
          fund_code: it.fund_code,
          fund_name: it.fund_name,
          bucket_label: it.bucket_label || it.role,
          weight_pct: it.weight_pct,
          pcr_pct: it.risk_contribution_pcr_pct ?? it.weight_pct,
          quant_score: it.quant_score ?? 0,
        })),
      };
      setSnapshots((prev) => [snap, ...prev].slice(0, 4));
      pushToast(`已保存至对比槽：${snap.label}`, 'success');
    },
    [blueprint, appliedParams, curves, lakehouse, snapshots.length, pushToast]
  );

  const removeSnapshot = useCallback((id: string) => {
    setSnapshots((prev) => prev.filter((s) => s.id !== id));
  }, []);

  const applySnapshotToLab = useCallback(
    (snap: SavedSnapshot, autoSolve = true) => {
      setRiskLevel(snap.params.riskLevel);
      setModelId(snap.params.modelId);
      setFundCount(snap.params.fundCount);
      setTargetReturnPct(snap.params.targetReturnPct);
      setHorizonMonths(snap.params.horizonMonths);
      setUniverseMode(snap.params.universeMode);
      setExcludeCodes(snap.params.excludeCodes || []);
      setIncludeCodes(snap.params.includeCodes || []);
      setActiveTab('quant_lab');
      if (autoSolve) {
        void runAsyncQuantSolve(snap.params, false);
      }
    },
    [runAsyncQuantSolve, setActiveTab]
  );

  const refreshSnapshot = useCallback(
    async (id: string) => {
      const target = snapshots.find((s) => s.id === id);
      if (!target) return;
      try {
        const [bp, bt] = await Promise.all([
          api.getBlueprint(
            target.params.riskLevel,
            amount,
            target.params.fundCount,
            target.params.modelId,
            target.params.targetReturnPct,
            target.params.horizonMonths,
            false,
            target.params.universeMode,
            target.params.excludeCodes,
            target.params.includeCodes
          ),
          api.getBacktestCurves(
            target.params.riskLevel,
            target.params.modelId,
            target.params.fundCount,
            '1y',
            'model_live',
            target.params.targetReturnPct,
            target.params.horizonMonths,
            false,
            target.params.universeMode,
            target.params.excludeCodes,
            target.params.includeCodes
          ),
        ]);
        const updated: SavedSnapshot = {
          ...target,
          savedAt: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
          lakehouseDate: lakehouse?.latest_date || bp.funnel_audit?.lakehouse_latest_date || target.lakehouseDate,
          commonStartDate: bp.real_bt_info?.common_start_date || target.commonStartDate,
          y1: bt.benchmark_horizons?.y1 ?? null,
          all: bt.benchmark_horizons?.all ?? null,
          goalHitRatePct: bp.goal_analysis?.historical_hit_rate_pct ?? 0,
          condWinRatePct: bp.goal_analysis?.conditional_win_rate_pct ?? 0,
          mcProbPct: bp.goal_analysis?.monte_carlo_prob_pct ?? 0,
          oosWinRatePct: bp.solver_audit?.oos_conditional_win_rate_pct ?? 0,
          portfolioVolPct: bp.solver_audit?.portfolio_vol_annual_pct ?? 0,
          maxPcrPct: bp.solver_audit?.max_risk_pcr_pct ?? 0,
          items: (bp.items || []).map((it) => ({
            fund_code: it.fund_code,
            fund_name: it.fund_name,
            bucket_label: it.bucket_label || it.role,
            weight_pct: it.weight_pct,
            pcr_pct: it.risk_contribution_pcr_pct ?? it.weight_pct,
            quant_score: it.quant_score ?? 0,
          })),
        };
        setSnapshots((prev) => prev.map((s) => (s.id === id ? updated : s)));
        pushToast(`已按最新湖仓日期刷新快照：${target.label}`, 'success');
      } catch (e) {
        pushToast(e instanceof Error ? e.message : '刷新快照失败', 'error');
      }
    },
    [amount, lakehouse, pushToast, snapshots]
  );

  const isDirty = useMemo(() => {
    if (!appliedParams) return false;
    return (
      appliedParams.riskLevel !== riskLevel ||
      appliedParams.modelId !== modelId ||
      appliedParams.fundCount !== fundCount ||
      appliedParams.targetReturnPct !== targetReturnPct ||
      appliedParams.horizonMonths !== horizonMonths ||
      appliedParams.universeMode !== universeMode ||
      !sameList(appliedParams.excludeCodes || [], excludeCodes) ||
      !sameList(appliedParams.includeCodes || [], includeCodes)
    );
  }, [appliedParams, riskLevel, modelId, fundCount, targetReturnPct, horizonMonths, universeMode, excludeCodes, includeCodes]);

  const staleHint = useMemo(() => {
    if (!isDirty || !appliedParams) return '';
    const uTxt = appliedParams.universeMode === 'full_market' ? '全市场' : '仅指数';
    return `参数或约束已变更，下方仍展示上次已求解结果（${appliedParams.riskLevel} · ${appliedParams.horizonMonths}月+${appliedParams.targetReturnPct}% · ${uTxt} · ${appliedParams.fundCount}只），点击「启动全市场量化求解」同步更新。`;
  }, [isDirty, appliedParams]);

  const solvedContext: SolvedPortfolioContext = useMemo(() => {
    const src = appliedParams || {
      riskLevel,
      modelId,
      fundCount,
      targetReturnPct,
      horizonMonths,
      universeMode,
      excludeCodes,
      includeCodes,
    };
    return {
      ...src,
      fundCodes: (blueprint?.items || []).map((it) => it.fund_code),
    };
  }, [appliedParams, blueprint, riskLevel, modelId, fundCount, targetReturnPct, horizonMonths, universeMode, excludeCodes, includeCodes]);

  const inspectorFundMeta = useMemo(() => {
    if (!inspectorFundCode || !blueprint?.items) return null;
    return blueprint.items.find((it) => it.fund_code === inspectorFundCode) || null;
  }, [inspectorFundCode, blueprint]);

  const [briefingOpen, setBriefingOpen] = useState(false);
  const [briefingSlot, setBriefingSlot] = useState<BriefingSlot>(() => {
    const h = new Date().getHours();
    if (h < 11) return 'pre_market';
    if (h < 14) return 'midday';
    return 'pre_close';
  });
  const [briefingUnreadCount, setBriefingUnreadCount] = useState(0);
  const [latestUnreadBriefing, setLatestUnreadBriefing] = useState<DailyBriefingCard | null>(null);
  const autoPreparedLedgerRef = useRef<string>('');

  const openBriefingDrawer = useCallback((slot?: BriefingSlot) => {
    if (slot === 'pre_market' || slot === 'midday' || slot === 'pre_close') {
      setBriefingSlot(slot);
    }
    setBriefingOpen(true);
  }, []);

  const closeBriefingDrawer = useCallback(() => {
    setBriefingOpen(false);
  }, []);

  const refreshBriefingsOverview = useCallback(async () => {
    if (!activeLedgerId) return;
    try {
      const res = await api.getTodayBriefings(activeLedgerId);
      setBriefingUnreadCount(Number(res.unread_count || 0));
      setLatestUnreadBriefing(res.latest_unread_card || null);
    } catch {
      // ignore transient errors
    }
  }, [activeLedgerId]);

  const dismissUnreadBriefing = useCallback(
    async (card: DailyBriefingCard) => {
      setLatestUnreadBriefing(null);
      setBriefingUnreadCount((c) => Math.max(0, c - 1));
      try {
        await api.ackBriefing(card.briefing_id, getNotificationHostEnvironment(), 'read');
        await refreshBriefingsOverview();
      } catch {
        // ignore
      }
    },
    [refreshBriefingsOverview]
  );

  // 打开工作台时主动静默准备当前时段简报（无需用户手动点“立即生成”）
  useEffect(() => {
    if (!activeLedgerId) return;
    if (autoPreparedLedgerRef.current === activeLedgerId) return;
    autoPreparedLedgerRef.current = activeLedgerId;
    let alive = true;
    api
      .autoPrepareBriefing(activeLedgerId)
      .then((res) => {
        if (!alive) return;
        const t = res.today;
        setBriefingUnreadCount(Number(t?.unread_count || 0));
        setLatestUnreadBriefing(t?.latest_unread_card || null);
        if (res.slot) setBriefingSlot(res.slot);
        if (
          res.prepared &&
          res.card &&
          getNotificationHostEnvironment() === 'web' &&
          getLocalWebNotifOptIn() &&
          getBrowserNotificationPermission() === 'granted'
        ) {
          const title = res.card.notification_preview?.title || res.card.headline || 'AGY2 智投简报';
          const body = res.card.notification_preview?.body_masked || res.card.rule_summary || '';
          if (
            showBrowserNotification({
              title,
              body,
              briefingId: res.card.briefing_id,
              onClick: () => openBriefingDrawer(res.slot),
            })
          ) {
            void api.ackBriefing(res.card.briefing_id, 'web', 'delivered');
          }
        }
      })
      .catch(() => {
        if (alive) void refreshBriefingsOverview();
      });
    return () => {
      alive = false;
    };
  }, [activeLedgerId, refreshBriefingsOverview]);

  // Android 原生桥就绪后自动把已授权的三时段偏好同步到系统 AlarmManager
  useEffect(() => {
    const syncAndroidAlarmsIfGranted = () => {
      const readiness = getNativeNotificationReadiness();
      if (!readiness || !readiness.notifications_enabled || !readiness.post_permission_granted) return;
      api
        .getBriefingPreferences()
        .then((p) => {
          if (p.enabled) {
            setNativeBriefingSchedule({ enabled: p.enabled, slots: p.slots });
          }
        })
        .catch(() => {});
    };
    syncAndroidAlarmsIfGranted();
    return subscribeAndroidNativeReady(syncAndroidAlarmsIfGranted);
  }, []);

  // 托盘/Android 通知点击桥接 + 窗口聚焦刷新未读数
  useEffect(() => {
    const w = window as unknown as {
      __AGY2_OPEN_BRIEFING__?: (slot?: string) => void;
      __AGY2_REFRESH_BRIEFINGS__?: () => void;
      __AGY2_PENDING_BRIEFING_SLOT__?: string;
    };
    w.__AGY2_OPEN_BRIEFING__ = (slot?: string) => {
      if (slot === 'pre_market' || slot === 'midday' || slot === 'pre_close') {
        openBriefingDrawer(slot);
      } else {
        openBriefingDrawer();
      }
    };
    w.__AGY2_REFRESH_BRIEFINGS__ = () => {
      void refreshBriefingsOverview();
    };
    const pendingFromNative = w.__AGY2_PENDING_BRIEFING_SLOT__ || consumeNativePendingBriefingSlot();
    if (pendingFromNative) {
      delete w.__AGY2_PENDING_BRIEFING_SLOT__;
      w.__AGY2_OPEN_BRIEFING__(pendingFromNative);
    }
    const onFocus = () => {
      void refreshBriefingsOverview();
    };
    window.addEventListener('focus', onFocus);
    return () => {
      delete w.__AGY2_OPEN_BRIEFING__;
      delete w.__AGY2_REFRESH_BRIEFINGS__;
      window.removeEventListener('focus', onFocus);
    };
  }, [openBriefingDrawer, refreshBriefingsOverview]);

  // 纯 Web 浏览器版本：当用户主动开启浏览器通知后，每 30 秒轮询 /api/v1/briefings/pending?channel=web 并去重弹窗
  useEffect(() => {
    if (!activeLedgerId) return;
    if (!isBrowserNotificationSupported()) return;
    let disposed = false;
    const pollOnce = async () => {
      if (disposed) return;
      if (!getLocalWebNotifOptIn() || getBrowserNotificationPermission() !== 'granted') return;
      try {
        const res = await api.getPendingBriefings('web', activeLedgerId);
        for (const item of res.items || []) {
          const shown = showBrowserNotification({
            briefingId: item.briefing_id,
            title: item.title,
            body: item.body,
            onClick: () => openBriefingDrawer(item.slot),
          });
          if (shown) {
            await api.ackBriefing(item.briefing_id, 'web', 'delivered').catch(() => {});
          }
        }
        if ((res.items || []).length > 0) {
          await refreshBriefingsOverview();
        }
      } catch {
        // ignore network hiccup
      }
    };
    const timer = window.setInterval(() => void pollOnce(), 30_000);
    return () => {
      disposed = true;
      window.clearInterval(timer);
    };
  }, [activeLedgerId, openBriefingDrawer, refreshBriefingsOverview]);

  const currentLedger = useMemo(() => ledgers.find((l) => l.id === activeLedgerId), [ledgers, activeLedgerId]);

  const value: WorkbenchContextValue = {
    activeTab,
    setActiveTab,
    mobileDefaultTab,
    setMobileDefaultTab,
    sidebarCollapsed,
    setSidebarCollapsed,
    ledgers,
    activeLedgerId,
    currentLedger,
    overview,
    overviewError,
    lakehouse,
    refreshLevel,
    lakehouseOutdatedHint,
    refreshing,
    refreshTick,
    syncingDaily,
    switchLedger,
    createLedger,
    updateLedger,
    deleteLedger,
    cloneLedger,
    undoSnapshot,
    refreshAll,
    notifyDataMutated,
    syncLakehouseDaily,
    riskLevel,
    setRiskLevel,
    modelId,
    setModelId,
    fundCount,
    setFundCount,
    amount,
    setAmount,
    targetReturnPct,
    horizonMonths,
    setGoal,
    universeMode,
    setUniverseMode,
    period,
    setPeriod,
    excludeCodes,
    includeCodes,
    toggleExcludeCode,
    toggleIncludeCode,
    clearConstraints,
    blueprint,
    curves,
    curvesLoading,
    appliedParams,
    solvedContext,
    isDirty,
    staleHint,
    solving,
    solveProgress,
    solveStage,
    solveElapsedMs,
    solveError,
    runAsyncQuantSolve,
    snapshots,
    saveCurrentSnapshot,
    removeSnapshot,
    applySnapshotToLab,
    refreshSnapshot,
    inspectorFundCode,
    inspectorFundMeta,
    openInspector: (code: string) => setInspectorFundCode(code),
    closeInspector: () => setInspectorFundCode(null),
    fullDetailFundCode,
    openFullDetail: (code: string) => {
      setInspectorFundCode(null);
      setFullDetailFundCode(code);
      window.scrollTo({ top: 0, behavior: 'smooth' });
    },
    closeFullDetail: () => setFullDetailFundCode(null),
    dataCenterTab,
    openDataCenter: (tab: DataCenterTab = 'import') => setDataCenterTab(tab),
    closeDataCenter: () => setDataCenterTab(null),
    commandOpen,
    setCommandOpen,
    briefingOpen,
    briefingSlot,
    setBriefingSlot,
    briefingUnreadCount,
    latestUnreadBriefing,
    openBriefingDrawer,
    closeBriefingDrawer,
    dismissUnreadBriefing,
    refreshBriefingsOverview,
    confirmModal,
    openConfirm: (cfg) => setConfirmModal(cfg),
    closeConfirm: () => setConfirmModal(null),
    toasts,
    pushToast,
  };

  return <WorkbenchContext.Provider value={value}>{children}</WorkbenchContext.Provider>;
}

export function useWorkbench() {
  const ctx = useContext(WorkbenchContext);
  if (!ctx) throw new Error('useWorkbench must be used inside WorkbenchProvider');
  return ctx;
}
