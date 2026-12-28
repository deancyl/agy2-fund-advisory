import { useEffect, useId, useRef, useState } from 'react';
import {
  X,
  Upload,
  FileText,
  PenLine,
  CheckCircle2,
  AlertCircle,
  RotateCcw,
  FolderPlus,
  Database,
  RefreshCw,
  Trash2,
  Download,
  Shield,
  Bell,
  Pencil,
  Copy,
  Lock,
  Save,
  Check,
} from 'lucide-react';
import {
  api,
  type BriefingDiagnosticsResponse,
  type BriefingPreferences,
  type BriefingSlot,
  type EnglishSourceMode,
  type OcrCandidate,
} from '../api/client';
import { useWorkbench, type DataCenterTab, type MainTab } from '../context/WorkbenchContext';
import { NumericInput } from './NumericInput';
import {
  exportJsonNativeOrWeb,
  getNativeBiometricLock,
  getNativeNotificationReadiness,
  getNativePrivacyShield,
  isAndroidNativeBridgeAvailable,
  openNativeNotificationSettings,
  requestNativeNotificationPermission,
  sendNativeSystemNotification,
  setNativeBiometricLock,
  setNativeBriefingSchedule,
  setNativePrivacyShield,
  subscribeAndroidNativeReady,
  triggerNativeHaptic,
  type AndroidNotificationReadiness,
} from '../utils/androidNative';
import {
  getBrowserNotificationPermission,
  getLocalWebNotifOptIn,
  getNotificationHostEnvironment,
  isBrowserNotificationSupported,
  requestBrowserNotificationPermission,
  setLocalWebNotifOptIn,
  showBrowserNotification,
} from '../utils/browserNotification';

interface EditableImportRow {
  uid: string;
  selected: boolean;
  fund_code: string;
  fund_name: string;
  share_class: string;
  market_value: number;
  floating_pnl: number | null;
  shares: number;
  cost_price: number;
  current_nav: number;
  holding_days: number;
  match_score: number | null;
  is_questionable: boolean;
  candidates: OcrCandidate[];
  raw_line: string;
  raw: Record<string, unknown>;
}

interface EditableOcrGroup {
  gid: string;
  account_name: string;
  declared_total_mv: number | null;
  declared_cash: number | null;
  available_cash: number;
  in_transit_notes: string[];
  rows: EditableImportRow[];
  elapsed_ms?: number;
}

function inferShareClass(name: string, explicit?: unknown): string {
  const s = String(explicit ?? '').trim().toUpperCase();
  if (s === 'A' || s === 'C') return s;
  if (/(?:[（(]C类?[）)]|C(?:类|份额)?)$/i.test(name)) return 'C';
  return 'A';
}

const IMPORT_HOLDING_DAY_PRESETS: Array<{ days: number; label: string }> = [
  { days: 1, label: '1天·新买' },
  { days: 30, label: '30天·满月' },
  { days: 180, label: '180天·半年' },
  { days: 365, label: '365天·满1年' },
];

function normalizePreviewRows(items: Array<Record<string, unknown>>, defaultDays = 30): EditableImportRow[] {
  const safeDefault = Math.max(0, Math.round(defaultDays));
  return (items || []).map((it, idx) => {
    const code = String(it.fund_code || it.code || '').trim();
    const name = String(it.fund_name || it.name || code).trim();
    const mv = Number(it.market_value ?? it.amount ?? 0);
    const sh = Number(it.shares ?? 0);
    const nav = Number(it.current_nav ?? (sh > 0 && mv > 0 ? mv / sh : it.cost_price ?? 1));
    const safeNav = Number.isFinite(nav) && nav > 0 ? nav : 1;
    const cp = Number(it.cost_price ?? safeNav);
    const pnlRaw = it.floating_pnl ?? it.pnl;
    const pnl = pnlRaw !== undefined && pnlRaw !== null && Number.isFinite(Number(pnlRaw)) ? Number(pnlRaw) : null;
    const parsedDays = it.holding_days !== undefined && it.holding_days !== null ? Number(it.holding_days) : NaN;
    // 截图/文本解析若无真实买入日或仅给默认占位值(<=3天)，直接套用用户选定的默认持有天数预设
    const hd = Number.isFinite(parsedDays) && parsedDays > 3 ? Math.round(parsedDays) : safeDefault;
    const scoreRaw = it.match_score;
    const score = scoreRaw !== undefined && scoreRaw !== null && Number.isFinite(Number(scoreRaw)) ? Number(scoreRaw) : null;
    const candidates = Array.isArray(it.candidates) ? (it.candidates as OcrCandidate[]).slice(0, 3) : [];
    return {
      uid: `${code}_${idx}_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
      selected: true,
      fund_code: code,
      fund_name: name,
      share_class: inferShareClass(name, it.share_class),
      market_value: Number.isFinite(mv) ? mv : 0,
      floating_pnl: pnl,
      shares: Number.isFinite(sh) && sh > 0 ? sh : safeNav > 0 ? Number((mv / safeNav).toFixed(4)) : 0,
      cost_price: Number.isFinite(cp) && cp > 0 ? cp : safeNav,
      current_nav: safeNav,
      holding_days: hd,
      match_score: score,
      is_questionable: Boolean(it.is_questionable) || (score !== null && score < 0.78),
      candidates,
      raw_line: String(it.raw_line || ''),
      raw: it,
    };
  });
}

function recalcRowForMarketValue(row: EditableImportRow, nextMvRaw: number): EditableImportRow {
  const nextMv = Math.max(0, nextMvRaw);
  const unitNav =
    row.current_nav > 0
      ? row.current_nav
      : row.shares > 0 && row.market_value > 0
      ? row.market_value / row.shares
      : row.cost_price > 0
      ? row.cost_price
      : 1;
  const nextShares = unitNav > 0 ? Number((nextMv / unitNav).toFixed(4)) : 0;
  let nextCost = row.cost_price;
  if (row.floating_pnl !== null && nextShares > 0) {
    const costBasis = nextMv - row.floating_pnl;
    if (costBasis > 0) {
      nextCost = Number((costBasis / nextShares).toFixed(6));
    }
  }
  return {
    ...row,
    market_value: nextMv,
    shares: nextShares,
    current_nav: unitNav,
    cost_price: nextCost,
  };
}

export function DataCenterModal() {
  const {
    dataCenterTab,
    openDataCenter,
    closeDataCenter,
    activeLedgerId,
    ledgers,
    switchLedger,
    createLedger,
    updateLedger,
    deleteLedger,
    cloneLedger,
    notifyDataMutated,
    lakehouse,
    syncingDaily,
    syncLakehouseDaily,
    mobileDefaultTab,
    setMobileDefaultTab,
    openConfirm,
    pushToast,
  } = useWorkbench();

  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const titleId = useId();
  const isOpen = dataCenterTab !== null;
  const activeTab: DataCenterTab = dataCenterTab || 'import';

  // 导入子状态（100% 所见即所写：文本 & OCR 均先 preview 核对再 commit）
  const [importMethod, setImportMethod] = useState<'text' | 'ocr' | 'manual'>('text');
  const [writeMode, setWriteMode] = useState<'merge' | 'overwrite'>('merge');
  const [importDefaultDays, setImportDefaultDays] = useState<number>(30);
  const [syncingHoldingsNav, setSyncingHoldingsNav] = useState(false);
  const [rawText, setRawText] = useState('');
  const [ocrFiles, setOcrFiles] = useState<File[]>([]);
  const [ocrGroups, setOcrGroups] = useState<EditableOcrGroup[]>([]);
  const [previewRows, setPreviewRows] = useState<EditableImportRow[]>([]);
  const [importCashInput, setImportCashInput] = useState('');
  const [manualCode, setManualCode] = useState('');
  const [manualName, setManualName] = useState('');
  const [manualAmount, setManualAmount] = useState('');
  const [manualPnl, setManualPnl] = useState('');
  const [manualCost, setManualCost] = useState('1.0');
  const [manualDays, setManualDays] = useState(30);
  const [manualSearchResults, setManualSearchResults] = useState<Array<{ fund_code: string; fund_name: string }>>([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');

  // 新建 & 编辑账本子表单（零 window.prompt）
  const [newLedgerName, setNewLedgerName] = useState('');
  const [newLedgerCash, setNewLedgerCash] = useState('0');
  const [creatingLedger, setCreatingLedger] = useState(false);
  const [editingLedgerId, setEditingLedgerId] = useState<string | null>(null);
  const [editLedgerName, setEditLedgerName] = useState('');
  const [editLedgerCash, setEditLedgerCash] = useState<number>(0);
  const [savingLedger, setSavingLedger] = useState(false);

  // 冷备快照 & JSON 备份回导
  const [backups, setBackups] = useState<
    Array<{
      snapshot_id: string;
      timestamp?: string;
      created_at?: string;
      reason?: string;
      display_reason?: string;
      holdings_count?: number;
      total_equity?: number;
    }>
  >([]);
  const [loadingBackups, setLoadingBackups] = useState(false);
  const [creatingBackup, setCreatingBackup] = useState(false);
  const [importingJson, setImportingJson] = useState(false);
  const jsonImportRef = useRef<HTMLInputElement | null>(null);

  // Android 原生隐私与提醒设置（监听异步桥就绪，杜绝误判）
  const [nativeReadyTick, setNativeReadyTick] = useState(0);
  const hasAndroidNative = isAndroidNativeBridgeAvailable();
  const [privacyShield, setPrivacyShieldState] = useState<boolean>(() => getNativePrivacyShield());
  const [biometricLock, setBiometricLockState] = useState<boolean>(() => getNativeBiometricLock());
  const [androidReadiness, setAndroidReadiness] = useState<AndroidNotificationReadiness | null>(() =>
    getNativeNotificationReadiness()
  );
  const [exportingLedger, setExportingLedger] = useState(false);

  // 主动三时段简报与通知设置
  const hostEnv = getNotificationHostEnvironment();
  const [briefingPrefs, setBriefingPrefs] = useState<BriefingPreferences | null>(null);
  const [briefingDiag, setBriefingDiag] = useState<BriefingDiagnosticsResponse | null>(null);
  const [savingBriefingPrefs, setSavingBriefingPrefs] = useState(false);
  const [webNotifPerm, setWebNotifPerm] = useState<NotificationPermission | 'unsupported'>(() =>
    getBrowserNotificationPermission()
  );
  const [webNotifOptIn, setWebNotifOptInState] = useState<boolean>(() => getLocalWebNotifOptIn());

  useEffect(() => {
    return subscribeAndroidNativeReady(() => {
      setNativeReadyTick((t) => t + 1);
      setPrivacyShieldState(getNativePrivacyShield());
      setBiometricLockState(getNativeBiometricLock());
      setAndroidReadiness(getNativeNotificationReadiness());
    });
  }, []);

  useEffect(() => {
    if (!isOpen || (activeTab !== 'lakehouse' && activeTab !== 'settings')) return;
    let alive = true;
    setWebNotifPerm(getBrowserNotificationPermission());
    setWebNotifOptInState(getLocalWebNotifOptIn());
    setAndroidReadiness(getNativeNotificationReadiness());
    api
      .getBriefingPreferences()
      .then((p) => {
        if (alive) setBriefingPrefs(p);
      })
      .catch(() => {});
    api
      .getBriefingDiagnostics(activeLedgerId)
      .then((d) => {
        if (alive) setBriefingDiag(d);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [isOpen, activeTab, activeLedgerId, nativeReadyTick]);

  const updateBriefingPrefs = async (patch: Partial<BriefingPreferences>) => {
    setSavingBriefingPrefs(true);
    try {
      const saved = await api.saveBriefingPreferences(patch);
      setBriefingPrefs(saved);
      if (isAndroidNativeBridgeAvailable()) {
        setNativeBriefingSchedule({
          enabled: saved.enabled,
          slots: saved.slots,
        });
        setAndroidReadiness(getNativeNotificationReadiness());
      }
      pushToast('主动简报与通知偏好已保存', 'success');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '保存通知偏好失败', 'error');
    } finally {
      setSavingBriefingPrefs(false);
    }
  };

  const handleToggleBrowserNotification = async () => {
    if (!isBrowserNotificationSupported()) {
      pushToast('当前浏览器环境或非安全连接不支持原生通知（需使用 localhost 或 HTTPS）', 'warning');
      return;
    }
    if (webNotifOptIn && webNotifPerm === 'granted') {
      setLocalWebNotifOptIn(false);
      setWebNotifOptInState(false);
      await updateBriefingPrefs({ browser_notification_enabled: false });
      return;
    }
    const perm = await requestBrowserNotificationPermission();
    setWebNotifPerm(perm);
    if (perm === 'granted') {
      setLocalWebNotifOptIn(true);
      setWebNotifOptInState(true);
      await updateBriefingPrefs({ browser_notification_enabled: true });
      pushToast('已开启浏览器原生通知（保持页面开启时将在三时段准时弹出）', 'success');
    } else if (perm === 'denied') {
      pushToast('浏览器已拦截通知权限，请点击地址栏左侧锁形图标手动放行', 'warning');
    }
  };

  const handleSendTestNotification = async () => {
    if (hostEnv === 'android') {
      const ok = sendNativeSystemNotification(
        'AGY2 主动简报 · Android 系统通知测试',
        'Android 系统通知通道与无头后台简报已接通，交易日盘前/午休/14:30 将准时在状态栏送达。',
        'test'
      );
      setAndroidReadiness(getNativeNotificationReadiness());
      pushToast(
        ok ? '已发送 Android 系统顶部通知，请查看手机状态栏' : '请先授予 Android 系统通知权限后再试',
        ok ? 'success' : 'warning'
      );
      return;
    }
    if (hostEnv === 'desktop') {
      try {
        await api.testBriefingNotification('desktop');
        pushToast('已发送 Windows 系统通知，请留意屏幕右下角与通知中心', 'success');
      } catch (e) {
        pushToast(e instanceof Error ? e.message : '发送桌面测试通知失败', 'error');
      }
      return;
    }
    if (hostEnv === 'web') {
      if (getBrowserNotificationPermission() !== 'granted') {
        const perm = await requestBrowserNotificationPermission();
        setWebNotifPerm(perm);
        if (perm !== 'granted') {
          pushToast('请先允许浏览器通知权限后再测试', 'warning');
          return;
        }
        setLocalWebNotifOptIn(true);
        setWebNotifOptInState(true);
      }
      const res = await api.testBriefingNotification('web').catch(() => null);
      const item = res?.item;
      const ok = showBrowserNotification({
        briefingId: item?.briefing_id || `test:${Date.now()}`,
        title: item?.title || 'AGY2 主动简报 · 浏览器通知测试',
        body: item?.body || '浏览器通知通道工作正常（默认隐藏具体金额防旁窥）。',
      });
      pushToast(ok ? '已弹出浏览器系统测试通知' : '浏览器拦截了弹窗，请检查系统专注助手或网站权限', ok ? 'success' : 'warning');
    }
  };

  const handleExportCurrentLedger = async () => {
    setExportingLedger(true);
    try {
      const payload = await api.exportLedgerJson(activeLedgerId).catch(async () => {
        const hRes = await api.getHoldings(activeLedgerId);
        const cfRes = await api.getLedgerCashflows(activeLedgerId).catch(() => null);
        return {
          exported_at: new Date().toISOString(),
          ledger_id: activeLedgerId,
          holdings: hRes.items || [],
          cashflows: cfRes?.records || [],
        };
      });
      const fname = `agy2_${activeLedgerId}_${new Date().toISOString().slice(0, 10)}.json`;
      const mode = exportJsonNativeOrWeb(fname, payload);
      triggerNativeHaptic('confirm');
      pushToast(
        mode === 'native_saf' ? '已调起系统文件选择器，请选择保存目录' : `已导出账本备份 ${fname}`,
        'success'
      );
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '导出账本备份失败', 'error');
    } finally {
      setExportingLedger(false);
    }
  };

  const handleImportJsonBackup = async (file: File) => {
    setImportingJson(true);
    try {
      const text = await file.text();
      const parsed = JSON.parse(text) as Record<string, unknown>;
      const holdings = parsed.holdings;
      if (!holdings || (Array.isArray(holdings) && holdings.length === 0) || (typeof holdings === 'object' && Object.keys(holdings).length === 0)) {
        throw new Error('JSON 文件中未找到有效的 holdings 持仓记录');
      }
      const availCash = typeof parsed.available_cash === 'number' ? parsed.available_cash : undefined;
      const res = await api.importLedgerJson({
        ledger_id: activeLedgerId,
        holdings,
        available_cash: availCash,
        replace_existing: true,
      });
      await notifyDataMutated(
        res.undo_summary || `已从 JSON 备份恢复 ${res.holdings_count} 只持仓`,
        res.undo_snapshot_id
      );
      dialogRef.current?.close();
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '导入 JSON 备份失败，请确认文件格式', 'error');
    } finally {
      setImportingJson(false);
      if (jsonImportRef.current) jsonImportRef.current.value = '';
    }
  };

  const handleManualCreateBackup = async () => {
    setCreatingBackup(true);
    try {
      await api.createBackup('手动冷备快照');
      const res = await api.getBackups();
      setBackups((res.snapshots || []).slice(0, 20));
      pushToast('已创建手动冷备快照', 'success');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '创建快照失败', 'error');
    } finally {
      setCreatingBackup(false);
    }
  };

  useEffect(() => {
    const dlg = dialogRef.current;
    if (!dlg) return;
    if (isOpen && !dlg.open) {
      setErr('');
      dlg.showModal();
    } else if (!isOpen && dlg.open) {
      dlg.close();
    }
  }, [isOpen]);

  useEffect(() => {
    const dlg = dialogRef.current;
    if (!dlg) return;
    const onNativeClose = () => {
      dlg.returnValue = '';
      closeDataCenter();
    };
    dlg.addEventListener('close', onNativeClose);
    return () => dlg.removeEventListener('close', onNativeClose);
  }, [closeDataCenter]);

  useEffect(() => {
    if (!isOpen || activeTab !== 'backups') return;
    let alive = true;
    setLoadingBackups(true);
    api
      .getBackups()
      .then((res) => {
        if (alive) setBackups((res.snapshots || []).slice(0, 12));
      })
      .catch(() => {})
      .finally(() => {
        if (alive) setLoadingBackups(false);
      });
    return () => {
      alive = false;
    };
  }, [isOpen, activeTab]);

  const applyImportDefaultDays = (days: number) => {
    const safeDays = Math.max(0, Math.min(36500, Math.round(days)));
    setImportDefaultDays(safeDays);
    setPreviewRows((prev) => prev.map((r) => ({ ...r, holding_days: safeDays })));
    setOcrGroups((prev) =>
      prev.map((g) => ({
        ...g,
        rows: g.rows.map((r) => ({ ...r, holding_days: safeDays })),
      }))
    );
  };

  const handleSyncAllHoldingsNav = async () => {
    if (syncingHoldingsNav) return;
    setSyncingHoldingsNav(true);
    try {
      const res = await api.syncHoldingsNav({ all_live_ledgers: true });
      const beforeStr = `${Number(res.coverage_before_pct ?? 0).toFixed(1)}%`;
      const afterStr = `${Number(res.coverage_after_pct ?? 0).toFixed(1)}%`;
      const msg =
        res.status === 'up_to_date' || res.status === 'no_missing'
          ? `全部实盘持仓历史净值已最新（覆盖率 ${afterStr}）`
          : `已补齐 ${res.synced_count} 只实盘持仓历史净值（覆盖率 ${beforeStr} → ${afterStr}${res.failed_codes?.length ? `，${res.failed_codes.length} 只暂未获取到` : ''}）`;
      await notifyDataMutated(msg);
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '补齐持仓历史净值失败', 'error');
    } finally {
      setSyncingHoldingsNav(false);
    }
  };

  const handleParsePreview = async () => {
    setBusy(true);
    setErr('');
    try {
      if (importMethod === 'text') {
        if (!rawText.trim()) throw new Error('请先粘贴基金持仓文本，例如：005561 8000');
        const res = await api.importText(rawText, 'preview', activeLedgerId);
        const rows = normalizePreviewRows(res.items || [], importDefaultDays);
        setPreviewRows(rows);
        if (!rows.length) throw new Error('未识别出有效 6 位基金代码与金额，请检查格式');
      } else if (importMethod === 'ocr') {
        if (!ocrFiles.length) throw new Error('请先选择一张或多张支付宝 / 天天基金持仓截图');
        if (ocrFiles.length === 1) {
          const res = await api.importOcr(ocrFiles[0], 'preview', activeLedgerId);
          const rows = normalizePreviewRows(res.items || [], importDefaultDays);
          const cashVal = typeof res.declared_cash === 'number' && Number.isFinite(res.declared_cash) ? res.declared_cash : 0;
          setOcrGroups([
            {
              gid: `grp_0_${Date.now()}`,
              account_name: String(res.account_name || ocrFiles[0].name.replace(/\.[^.]+$/, '') || '导入账户'),
              declared_total_mv: typeof res.declared_total_mv === 'number' ? res.declared_total_mv : null,
              declared_cash: typeof res.declared_cash === 'number' ? res.declared_cash : null,
              available_cash: cashVal,
              in_transit_notes: Array.isArray(res.in_transit_notes) ? res.in_transit_notes : [],
              rows,
            },
          ]);
          setPreviewRows(rows);
          if (!rows.length) throw new Error('截图未识别出有效基金记录，请更换清晰截图或改用文本粘贴');
        } else {
          const res = await api.parseOcrBatch(ocrFiles);
          const groups: EditableOcrGroup[] = (res.accounts || []).map((acc, idx) => {
            const cashVal = typeof acc.declared_cash === 'number' && Number.isFinite(acc.declared_cash) ? acc.declared_cash : 0;
            return {
              gid: `grp_${idx}_${Date.now()}`,
              account_name: String(acc.account_name || `导入账户 ${idx + 1}`),
              declared_total_mv: typeof acc.declared_total_mv === 'number' ? acc.declared_total_mv : null,
              declared_cash: typeof acc.declared_cash === 'number' ? acc.declared_cash : null,
              available_cash: cashVal,
              in_transit_notes: Array.isArray(acc.in_transit_notes) ? acc.in_transit_notes : [],
              rows: normalizePreviewRows((acc.items || []) as Array<Record<string, unknown>>, importDefaultDays),
              elapsed_ms: acc.elapsed_ms,
            };
          });
          setOcrGroups(groups);
          setPreviewRows(groups.flatMap((g) => g.rows));
          if (!groups.some((g) => g.rows.length > 0)) {
            throw new Error('批量截图未识别出有效基金记录，请更换清晰截图或改用文本粘贴');
          }
        }
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : '解析预览失败');
    } finally {
      setBusy(false);
    }
  };

  const handleManualFuzzySearch = async (keyword: string) => {
    const q = keyword.trim();
    if (q.length < 2) {
      setManualSearchResults([]);
      return;
    }
    try {
      const res = await api.searchFunds(q, 6);
      setManualSearchResults(
        (res.items || []).map((it) => ({
          fund_code: String(it.code || ''),
          fund_name: String(it.name || ''),
        }))
      );
    } catch {
      setManualSearchResults([]);
    }
  };

  const handleCommitImport = async () => {
    setBusy(true);
    setErr('');
    try {
      if (importMethod === 'manual') {
        const code = manualCode.trim();
        const amt = Number(manualAmount);
        const nav = Math.max(0.01, Number(manualCost) || 1.0);
        if (!/^\d{6}$/.test(code)) throw new Error('请输入 6 位数字基金代码');
        if (!amt || amt <= 0) throw new Error('请输入大于 0 的持有金额');
        const pnlNum = manualPnl.trim() !== '' ? Number(manualPnl) : null;
        const shares = Number((amt / nav).toFixed(4));
        const costPrice =
          pnlNum !== null && Number.isFinite(pnlNum) && shares > 0 && amt - pnlNum > 0
            ? Number(((amt - pnlNum) / shares).toFixed(6))
            : nav;
        const safeDays = Math.max(0, Math.round(manualDays || 0));
        const res = await api.reconcileManual(
          [
            {
              fund_code: code,
              fund_name: manualName.trim() || code,
              shares,
              cost_price: costPrice,
              current_nav: nav,
              market_value: amt,
              floating_pnl: pnlNum !== null && Number.isFinite(pnlNum) ? pnlNum : undefined,
              holding_days: safeDays,
            },
          ],
          activeLedgerId
        );
        await notifyDataMutated(`已录入基金 ${code}（¥${amt.toLocaleString()}，持有 ${safeDays} 天）`, res.undo_snapshot_id);
        setManualCode('');
        setManualName('');
        setManualAmount('');
        setManualPnl('');
        setManualSearchResults([]);
        setManualDays(30);
        dialogRef.current?.close();
        return;
      }

      // 批量多账户 OCR 核对提交
      if (importMethod === 'ocr' && ocrGroups.length > 0) {
        const defaultDays = Math.max(0, Math.round(importDefaultDays));
        const accountsPayload = ocrGroups
          .map((g) => {
            const validRows = g.rows.filter(
              (r) => r.selected && /^\d{6}$/.test(r.fund_code) && (r.market_value > 0 || r.shares > 0)
            );
            return {
              account_name: g.account_name.trim() || '导入账户',
              ledger_id: ocrGroups.length === 1 ? activeLedgerId : undefined,
              mode: writeMode,
              available_cash: Number.isFinite(g.available_cash) ? Math.max(0, g.available_cash) : undefined,
              default_holding_days: defaultDays,
              assume_over_7d: defaultDays >= 7,
              items: validRows.map((r) => ({
                ...r.raw,
                fund_code: r.fund_code,
                fund_name: r.fund_name || r.fund_code,
                share_class: r.share_class,
                market_value: r.market_value,
                shares: r.shares,
                cost_price: r.cost_price,
                current_nav: r.current_nav,
                floating_pnl: r.floating_pnl ?? undefined,
                holding_days: r.holding_days,
              })),
            };
          })
          .filter((a) => a.items.length > 0);

        if (!accountsPayload.length) throw new Error('请至少保留 1 条有效的基金记录');

        if (accountsPayload.length === 1 && !(accountsPayload[0].account_name || '').trim()) {
          const only = accountsPayload[0];
          const res = await api.commitImport(
            only.items,
            writeMode,
            activeLedgerId,
            only.available_cash,
            defaultDays
          );
          if (!res.applied) throw new Error('写入账本失败');
          await notifyDataMutated(
            res.undo_summary || `已按核对表精确写入 ${res.committed_count} 只基金（自动冷备）`,
            res.undo_snapshot_id
          );
        } else {
          const res = await api.commitBatchAccounts({
            accounts: accountsPayload,
            mode: writeMode,
            default_holding_days: defaultDays,
            assume_over_7d: defaultDays >= 7,
          });
          if (!res.applied) throw new Error('分账写入失败');
          await notifyDataMutated(
            res.undo_summary || `已分账写入 ${res.committed_accounts} 个账户共 ${res.total_committed_items} 只持仓`,
            res.undo_snapshot_id
          );
        }
        setOcrGroups([]);
        setPreviewRows([]);
        setOcrFiles([]);
        dialogRef.current?.close();
        return;
      }

      // 若尚未预览，先自动执行预览让用户核对后再落盘（杜绝盲写）
      if (previewRows.length === 0) {
        await handleParsePreview();
        return;
      }

      const selected = previewRows.filter((r) => r.selected && /^\d{6}$/.test(r.fund_code) && (r.market_value > 0 || r.shares > 0));
      if (!selected.length) throw new Error('请至少保留 1 条有效的基金记录');

      const commitItems = selected.map((r) => ({
        ...r.raw,
        fund_code: r.fund_code,
        fund_name: r.fund_name || r.fund_code,
        share_class: r.share_class,
        market_value: r.market_value,
        shares: r.shares,
        cost_price: r.cost_price,
        current_nav: r.current_nav,
        floating_pnl: r.floating_pnl ?? undefined,
        holding_days: r.holding_days,
      }));
      const defaultDays = Math.max(0, Math.round(importDefaultDays));
      const parsedCash = importCashInput.trim() !== '' ? Number(importCashInput) : undefined;
      const res = await api.commitImport(
        commitItems,
        writeMode,
        activeLedgerId,
        parsedCash !== undefined && Number.isFinite(parsedCash) ? Math.max(0, parsedCash) : undefined,
        defaultDays
      );
      if (!res.applied) throw new Error('写入账本失败');
      await notifyDataMutated(
        res.undo_summary || `已按核对表精确写入 ${res.committed_count} 只基金（自动冷备）`,
        res.undo_snapshot_id
      );
      setPreviewRows([]);
      setRawText('');
      setImportCashInput('');
      setOcrFiles([]);
      setOcrGroups([]);
      dialogRef.current?.close();
    } catch (e) {
      setErr(e instanceof Error ? e.message : '导入失败');
    } finally {
      setBusy(false);
    }
  };

  const handleCreateLedgerSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newLedgerName.trim()) {
      setErr('请输入新账本名称');
      return;
    }
    setCreatingLedger(true);
    setErr('');
    try {
      await createLedger(newLedgerName.trim(), Math.max(0, Number(newLedgerCash) || 0));
      setNewLedgerName('');
      setNewLedgerCash('0');
      dialogRef.current?.close();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : '新建账本失败');
    } finally {
      setCreatingLedger(false);
    }
  };

  const handleRestoreSnapshot = (snapshotId: string) => {
    dialogRef.current?.close();
    openConfirm({
      title: '还原账本冷备快照',
      description: `确认将账本还原至快照 ${snapshotId}？\n当前状态将在还原前自动备份，安全可逆。`,
      confirmLabel: '确认还原',
      tone: 'danger',
      onConfirm: async () => {
        await api.restoreBackup(snapshotId);
        await notifyDataMutated(`账本已成功还原至快照 ${snapshotId}`);
      },
    });
  };

  const selectedCount =
    ocrGroups.length > 0
      ? ocrGroups.reduce(
          (sum, g) => sum + g.rows.filter((r) => r.selected && /^\d{6}$/.test(r.fund_code) && (r.market_value > 0 || r.shares > 0)).length,
          0
        )
      : previewRows.filter((r) => r.selected).length;

  return (
    <dialog ref={dialogRef} aria-labelledby={titleId} className="mobile-bottom-sheet rounded-t-2xl md:rounded-lg shadow-2xl" data-testid="data-center-modal">
      <div className="bg-white border border-slate-200 rounded-t-2xl md:rounded-lg overflow-hidden">
        {/* 头部 */}
        <div className="px-4 md:px-5 py-3.5 topbar-navy text-white flex items-center justify-between gap-2">
          <div className="min-w-0">
            <h1 id={titleId} className="font-bold text-sm">
              数据与账本中心
            </h1>
            <p className="text-[11px] text-slate-300 mt-0.5 line-clamp-1 md:line-clamp-none">
              持仓导入核对（所见即所写）、多账本管理、冷备快照还原与通知隐私
            </p>
          </div>
          <button
            type="button"
            onClick={() => dialogRef.current?.close()}
            aria-label="关闭数据中心弹窗"
            className="w-10 h-10 md:w-7 md:h-7 rounded-lg md:rounded flex items-center justify-center text-slate-300 hover:text-white hover:bg-white/15 cursor-pointer shrink-0"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* 统一下划线标签栏：手机端 5 项等宽完整可见零截断，桌面端保持原横向排布 */}
        <div className="px-1.5 md:px-5 border-b border-slate-200 bg-slate-50/70 grid grid-cols-5 md:flex md:items-center md:gap-5 overflow-x-auto no-scrollbar" role="tablist" aria-label="数据与账本中心页签">
          {[
            { id: 'import', label: '导入持仓与核对', shortLabel: '导入核对' },
            { id: 'ledgers', label: `账本管理 (${ledgers.length})`, shortLabel: `账本(${ledgers.length})` },
            { id: 'backups', label: '冷备快照还原', shortLabel: '冷备还原' },
            { id: 'lakehouse', label: '本地真净值湖仓', shortLabel: '净值湖仓' },
            { id: 'settings', label: '通知与隐私', shortLabel: '通知隐私' },
          ].map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={activeTab === t.id}
              data-active={activeTab === t.id}
              data-testid={`dc-tab-${t.id}`}
              onClick={() => {
                setErr('');
                openDataCenter(t.id as DataCenterTab);
              }}
              className="inst-subtab text-center md:text-left px-1 md:px-0.5 text-[11px] md:text-xs"
            >
              <span className="md:hidden">{t.shortLabel}</span>
              <span className="hidden md:inline">{t.label}</span>
            </button>
          ))}
        </div>

        <div className="p-4 md:p-5 pb-[calc(1.25rem+env(safe-area-inset-bottom,0px))] md:pb-5 max-h-[75dvh] md:max-h-[72vh] overflow-y-auto space-y-4 text-xs">
          {/* ==================== Tab 1：导入与核对 ==================== */}
          {activeTab === 'import' && (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="inline-flex items-center gap-1 bg-slate-100 p-0.5 rounded-md border border-slate-200">
                  {[
                    { id: 'text', label: '粘贴文本', icon: FileText },
                    { id: 'ocr', label: '截图离线 OCR', icon: Upload },
                    { id: 'manual', label: '手动单笔', icon: PenLine },
                  ].map(({ id, label, icon: Icon }) => (
                    <button
                      key={id}
                      type="button"
                      onClick={() => {
                        setImportMethod(id as 'text' | 'ocr' | 'manual');
                        setPreviewRows([]);
                        setOcrGroups([]);
                        setErr('');
                      }}
                      className={`px-3 py-1.5 rounded text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer ${
                        importMethod === id ? 'bg-white text-slate-900 shadow-2xs' : 'text-slate-500 hover:text-slate-800'
                      }`}
                    >
                      <Icon className="w-3.5 h-3.5" />
                      <span>{label}</span>
                    </button>
                  ))}
                </div>

                {importMethod !== 'manual' && (
                  <div className="inline-flex items-center gap-2 text-[11px] text-slate-600">
                    <label className="inline-flex items-center gap-1 cursor-pointer">
                      <input
                        type="radio"
                        name="dcWriteMode"
                        checked={writeMode === 'merge'}
                        onChange={() => setWriteMode('merge')}
                        className="accent-blue-700"
                      />
                      <span>合并更新</span>
                    </label>
                    <label className="inline-flex items-center gap-1 cursor-pointer">
                      <input
                        type="radio"
                        name="dcWriteMode"
                        checked={writeMode === 'overwrite'}
                        onChange={() => setWriteMode('overwrite')}
                        className="accent-blue-700"
                      />
                      <span>全量覆盖</span>
                    </label>
                  </div>
                )}
              </div>

              {/* 4 档默认持有天数分段器 + 自定义天数（同时应用于单表预览与多账户批量 OCR 分组） */}
              {importMethod !== 'manual' && (
                <div
                  data-testid="import-holding-days-preset-bar"
                  className="rounded-md bg-slate-50 border border-slate-200 p-2.5 space-y-2"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-[11px] font-bold text-slate-800">默认持有天数预设</span>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <div className="grid grid-cols-2 sm:inline-flex items-center gap-0.5 bg-slate-200/70 p-0.5 rounded-md">
                        {IMPORT_HOLDING_DAY_PRESETS.map((p) => {
                          const active = importDefaultDays === p.days;
                          return (
                            <button
                              key={p.days}
                              type="button"
                              onClick={() => applyImportDefaultDays(p.days)}
                              data-testid={`import-days-preset-${p.days}`}
                              className={`px-2 py-1 rounded text-[11px] font-semibold cursor-pointer transition-colors whitespace-nowrap ${
                                active
                                  ? 'bg-[#0A1628] text-white shadow-2xs'
                                  : 'text-slate-600 hover:text-slate-900'
                              }`}
                            >
                              {p.label}
                            </button>
                          );
                        })}
                      </div>
                      <label className="inline-flex items-center gap-1 text-[11px] text-slate-600">
                        <span>自定义</span>
                        <NumericInput
                          min={0}
                          max={36500}
                          fallback={30}
                          allowDecimal={false}
                          value={importDefaultDays}
                          onChange={(val) => applyImportDefaultDays(val)}
                          aria-label="导入默认持有天数"
                          data-testid="import-days-custom-input"
                          className="w-16 h-7 px-1.5 rounded border border-slate-300 bg-white text-right font-mono font-semibold text-slate-900 tabular-nums"
                        />
                        <span>天</span>
                      </label>
                    </div>
                  </div>
                  <p className="text-[10.5px] text-slate-500 leading-relaxed">
                    持仓截图与复制文本不含买入日期，系统将按上述天数批量写入（满7天免1.5%短期惩罚费、满30天免C类赎回费、满1年常规免赎）；若其中有刚买入不足7天的新仓，可在下方预览表中单独改回真实天数。
                  </p>
                </div>
              )}

              {importMethod === 'text' && (
                <div className="space-y-2">
                  <textarea
                    rows={4}
                    value={rawText}
                    onChange={(e) => {
                      setRawText(e.target.value);
                      if (previewRows.length) setPreviewRows([]);
                    }}
                    placeholder={'每行一只，支持“6位代码 金额”或基金 App 复制文本，例如：\n005561 8000\n110020 5000'}
                    className="w-full p-3 rounded-md bg-slate-50 border border-slate-200 focus:border-blue-600 focus:bg-white focus:outline-none font-mono text-xs"
                  />
                  <div className="flex items-center justify-between">
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleParsePreview()}
                      className="px-3 py-1.5 rounded-md bg-slate-100 hover:bg-slate-200 text-slate-800 font-semibold cursor-pointer"
                    >
                      {busy ? '解析中...' : '解析并生成核对表'}
                    </button>
                    {previewRows.length > 0 && (
                      <span className="inline-flex items-center gap-1 text-emerald-700 font-semibold">
                        <CheckCircle2 className="w-3.5 h-3.5" />
                        已识别 {previewRows.length} 条（可直接在下方改金额或删误识别行）
                      </span>
                    )}
                  </div>
                </div>
              )}

              {importMethod === 'ocr' && (
                <div className="space-y-2.5">
                  <label className="block border border-dashed border-slate-300 hover:border-blue-600 rounded-md p-4 text-center cursor-pointer bg-slate-50 transition-colors">
                    <Upload className="w-5 h-5 text-slate-400 mx-auto mb-1" />
                    <div className="font-semibold text-slate-700">
                      {ocrFiles.length > 0
                        ? `已选 ${ocrFiles.length} 张截图（可继续点击追加，不清空已有）`
                        : '选择支付宝 / 天天基金 / 招行持仓截图（支持多图批量）'}
                    </div>
                    <div className="text-[11px] text-slate-400 mt-0.5">纯本机离线 OCR · 自动按账户分组核对 · 确认无误再落盘</div>
                    <input
                      type="file"
                      accept="image/*"
                      multiple
                      className="hidden"
                      onChange={(e) => {
                        const incoming = Array.from(e.target.files || []);
                        if (incoming.length > 0) {
                          setOcrFiles((prev) => [...prev, ...incoming]);
                        }
                        e.currentTarget.value = '';
                      }}
                    />
                  </label>
                  {ocrFiles.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5">
                      {ocrFiles.map((f, idx) => (
                        <span
                          key={`${f.name}_${idx}`}
                          className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-slate-100 border border-slate-200 text-[11px] text-slate-700"
                        >
                          <span className="max-w-[140px] truncate">{f.name}</span>
                          <button
                            type="button"
                            onClick={() => setOcrFiles((prev) => prev.filter((_, i) => i !== idx))}
                            className="text-slate-400 hover:text-red-600 cursor-pointer"
                            aria-label={`移除截图 ${f.name}`}
                          >
                            <X className="w-3 h-3" />
                          </button>
                        </span>
                      ))}
                      <button
                        type="button"
                        onClick={() => {
                          setOcrFiles([]);
                          setOcrGroups([]);
                          setPreviewRows([]);
                        }}
                        className="text-[11px] text-slate-500 hover:text-red-600 underline cursor-pointer ml-1"
                      >
                        清空列表
                      </button>
                    </div>
                  )}
                  {ocrFiles.length > 0 && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleParsePreview()}
                      className="px-3 py-1.5 rounded-md bg-slate-100 hover:bg-slate-200 text-slate-800 font-semibold cursor-pointer"
                    >
                      {busy ? '离线 OCR 识别中...' : `开始批量离线 OCR 识别预览（${ocrFiles.length} 张）`}
                    </button>
                  )}

                  {/* 按账户分组核对视图 + 申报总额校验告警条 */}
                  {ocrGroups.map((grp) => {
                    const grpSelected = grp.rows.filter((r) => r.selected);
                    const sumMv = grpSelected.reduce((acc, r) => acc + r.market_value, 0);
                    const diff = grp.declared_total_mv !== null ? Number((sumMv - grp.declared_total_mv).toFixed(2)) : null;
                    const hasDiffWarn = diff !== null && Math.abs(diff) > 0.05;
                    return (
                      <div key={grp.gid} className="border border-slate-200 rounded-md overflow-hidden" data-testid="ocr-account-group">
                        <div className="px-3 py-2 bg-slate-50 border-b border-slate-200 flex flex-wrap items-center justify-between gap-2 text-[11px]">
                          <div className="flex items-center gap-2">
                            <span className="font-bold text-slate-600">账户名</span>
                            <input
                              type="text"
                              value={grp.account_name}
                              onChange={(e) =>
                                setOcrGroups((prev) =>
                                  prev.map((x) => (x.gid === grp.gid ? { ...x, account_name: e.target.value } : x))
                                )
                              }
                              className="h-6 px-2 rounded border border-slate-300 bg-white font-semibold text-slate-900 w-36"
                            />
                            <span className="text-slate-500">活期现金(¥)</span>
                            <NumericInput
                              min={0}
                              fallback={0}
                              value={grp.available_cash}
                              onChange={(val) =>
                                setOcrGroups((prev) =>
                                  prev.map((x) => (x.gid === grp.gid ? { ...x, available_cash: Math.max(0, val) } : x))
                                )
                              }
                              aria-label={`${grp.account_name} 活期现金`}
                              className="w-24 h-6 px-1.5 rounded border border-slate-300 bg-white text-right tabular-nums"
                            />
                          </div>
                          <span className="text-slate-500 tabular-nums">
                            识别 {grpSelected.length}/{grp.rows.length} 只 · 合计 ¥{sumMv.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                          </span>
                        </div>
                        {grp.declared_total_mv !== null && (
                          <div
                            className={`px-3 py-1.5 border-b text-[11px] flex flex-wrap items-center justify-between gap-1 tabular-nums ${
                              hasDiffWarn
                                ? 'bg-amber-50 border-amber-200 text-amber-900 font-semibold'
                                : 'bg-emerald-50 border-emerald-200 text-emerald-800'
                            }`}
                          >
                            <span>
                              {hasDiffWarn ? '⚠ ' : '✓ '}
                              截图声明总额 ¥{grp.declared_total_mv.toLocaleString('zh-CN', { minimumFractionDigits: 2 })} vs 识别合计 ¥
                              {sumMv.toLocaleString('zh-CN', { minimumFractionDigits: 2 })}
                            </span>
                            <span>误差 {diff !== null ? `${diff >= 0 ? '+' : ''}¥${diff.toFixed(2)}` : '¥0.00'}</span>
                          </div>
                        )}
                        {grp.in_transit_notes.length > 0 && (
                          <div className="px-3 py-1 bg-blue-50 border-b border-blue-100 text-[10px] text-blue-800">
                            在途/隔离提示：{grp.in_transit_notes.join('；')}
                          </div>
                        )}
                        <div className="max-h-56 overflow-y-auto overflow-x-auto">
                          <table className="w-full text-xs text-left tabular-nums">
                            <thead>
                              <tr className="border-b border-slate-100 text-slate-500 bg-white">
                                <th className="py-1.5 px-2 w-7">选</th>
                                <th className="py-1.5 px-2">代码 / 份额</th>
                                <th className="py-1.5 px-2">基金名称 / 候选切换</th>
                                <th className="py-1.5 px-2 text-right">持有收益</th>
                                <th className="py-1.5 px-2 text-right">持有天</th>
                                <th className="py-1.5 px-2 text-right">金额 (¥)</th>
                                <th className="py-1.5 px-2 text-right w-7">删</th>
                              </tr>
                            </thead>
                            <tbody className="divide-y divide-slate-100">
                              {grp.rows.map((row) => (
                                <tr
                                  key={row.uid}
                                  title={row.raw_line ? `OCR 原文：${row.raw_line}` : undefined}
                                  className={
                                    !row.selected
                                      ? 'opacity-45 bg-slate-50'
                                      : row.is_questionable
                                      ? 'bg-amber-50/70'
                                      : ''
                                  }
                                >
                                  <td className="py-1.5 px-2">
                                    <input
                                      type="checkbox"
                                      checked={row.selected}
                                      onChange={(e) =>
                                        setOcrGroups((prev) =>
                                          prev.map((g) =>
                                            g.gid !== grp.gid
                                              ? g
                                              : {
                                                  ...g,
                                                  rows: g.rows.map((x) =>
                                                    x.uid === row.uid ? { ...x, selected: e.target.checked } : x
                                                  ),
                                                }
                                          )
                                        )
                                      }
                                      className="accent-blue-700"
                                    />
                                  </td>
                                  <td className="py-1.5 px-2 whitespace-nowrap">
                                    <span className="font-mono text-slate-700">{row.fund_code}</span>
                                    <span
                                      className={`ml-1 px-1 py-0.2 rounded text-[9px] font-bold ${
                                        row.share_class === 'C'
                                          ? 'bg-amber-100 text-amber-800'
                                          : 'bg-blue-100 text-blue-800'
                                      }`}
                                    >
                                      {row.share_class}
                                    </span>
                                  </td>
                                  <td className="py-1.5 px-2 max-w-[180px]">
                                    <div className="text-slate-900 font-medium truncate">
                                      {row.is_questionable && <span className="text-amber-700 mr-1" title="低置信度识别，请人工复核">?</span>}
                                      {row.fund_name}
                                    </div>
                                    {row.candidates.length > 0 && (
                                      <select
                                        value={row.fund_code}
                                        onChange={(e) => {
                                          const picked = row.candidates.find((c) => c.fund_code === e.target.value);
                                          if (!picked) return;
                                          setOcrGroups((prev) =>
                                            prev.map((g) =>
                                              g.gid !== grp.gid
                                                ? g
                                                : {
                                                    ...g,
                                                    rows: g.rows.map((x) =>
                                                      x.uid === row.uid
                                                        ? {
                                                            ...x,
                                                            fund_code: picked.fund_code,
                                                            fund_name: picked.fund_name,
                                                            share_class: inferShareClass(picked.fund_name, picked.share_class),
                                                            is_questionable: false,
                                                          }
                                                        : x
                                                    ),
                                                  }
                                            )
                                          );
                                        }}
                                        className="mt-0.5 w-full h-5 px-1 rounded border border-amber-300 bg-white text-[10px] text-slate-700"
                                      >
                                        {row.candidates.map((c) => (
                                          <option key={c.fund_code} value={c.fund_code}>
                                            {c.fund_code} {c.fund_name}
                                          </option>
                                        ))}
                                      </select>
                                    )}
                                  </td>
                                  <td
                                    className={`py-1.5 px-2 text-right whitespace-nowrap ${
                                      row.floating_pnl === null
                                        ? 'text-slate-400'
                                        : row.floating_pnl >= 0
                                        ? 'text-[#C81E1E]'
                                        : 'text-[#047857]'
                                    }`}
                                  >
                                    {row.floating_pnl === null ? '--' : `${row.floating_pnl >= 0 ? '+' : ''}${row.floating_pnl.toFixed(2)}`}
                                  </td>
                                  <td className="py-1.5 px-2 text-right">
                                    <NumericInput
                                      min={0}
                                      fallback={30}
                                      value={row.holding_days}
                                      onChange={(val) =>
                                        setOcrGroups((prev) =>
                                          prev.map((g) =>
                                            g.gid !== grp.gid
                                              ? g
                                              : {
                                                  ...g,
                                                  rows: g.rows.map((x) =>
                                                    x.uid === row.uid ? { ...x, holding_days: Math.max(0, Math.round(val)) } : x
                                                  ),
                                                }
                                          )
                                        )
                                      }
                                      className="w-14 h-6 px-1 rounded border border-slate-300 text-right tabular-nums"
                                    />
                                  </td>
                                  <td className="py-1.5 px-2 text-right">
                                    <NumericInput
                                      min={0}
                                      fallback={0}
                                      value={row.market_value}
                                      onChange={(val) =>
                                        setOcrGroups((prev) =>
                                          prev.map((g) =>
                                            g.gid !== grp.gid
                                              ? g
                                              : {
                                                  ...g,
                                                  rows: g.rows.map((x) =>
                                                    x.uid === row.uid ? recalcRowForMarketValue(x, val) : x
                                                  ),
                                                }
                                          )
                                        )
                                      }
                                      aria-label={`编辑 ${row.fund_code} 金额`}
                                      className="w-24 h-6 px-1.5 rounded border border-slate-300 text-right font-semibold tabular-nums"
                                    />
                                  </td>
                                  <td className="py-1.5 px-2 text-right">
                                    <button
                                      type="button"
                                      onClick={() =>
                                        setOcrGroups((prev) =>
                                          prev.map((g) =>
                                            g.gid !== grp.gid ? g : { ...g, rows: g.rows.filter((x) => x.uid !== row.uid) }
                                          )
                                        )
                                      }
                                      className="text-slate-400 hover:text-red-600 cursor-pointer"
                                      aria-label={`移除预览行 ${row.fund_code}`}
                                    >
                                      <Trash2 className="w-3.5 h-3.5" />
                                    </button>
                                  </td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}

              {importMethod === 'manual' && (
                <div className="grid grid-cols-2 gap-3">
                  <div className="space-y-1 sm:col-span-2 relative">
                    <span className="font-semibold text-slate-600">模糊搜索基金（名称 / 6 位代码）</span>
                    <input
                      type="text"
                      value={manualName}
                      onChange={(e) => {
                        const v = e.target.value;
                        setManualName(v);
                        void handleManualFuzzySearch(v);
                      }}
                      placeholder="输入关键词或代码自动检索，例如：沪深300 / 005561"
                      className="w-full h-8 px-2.5 rounded-md bg-slate-50 border border-slate-200 focus:border-blue-600 focus:bg-white focus:outline-none"
                    />
                    {manualSearchResults.length > 0 && (
                      <div className="mt-1 border border-slate-200 rounded-md bg-white shadow-sm divide-y divide-slate-100 max-h-36 overflow-y-auto">
                        {manualSearchResults.map((hit) => (
                          <button
                            key={hit.fund_code}
                            type="button"
                            onClick={() => {
                              setManualCode(hit.fund_code);
                              setManualName(hit.fund_name);
                              setManualSearchResults([]);
                            }}
                            className="w-full px-2.5 py-1.5 text-left hover:bg-blue-50 flex items-center justify-between gap-2 cursor-pointer"
                          >
                            <span className="truncate font-medium text-slate-800">{hit.fund_name}</span>
                            <span className="font-mono text-[11px] text-slate-500 shrink-0">{hit.fund_code}</span>
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                  <label className="space-y-1">
                    <span className="font-semibold text-slate-600">6 位基金代码 *</span>
                    <input
                      type="text"
                      maxLength={6}
                      value={manualCode}
                      onChange={(e) => setManualCode(e.target.value)}
                      placeholder="如 005561"
                      className="w-full h-8 px-2.5 rounded-md bg-slate-50 border border-slate-200 focus:border-blue-600 focus:bg-white focus:outline-none font-mono"
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="font-semibold text-slate-600">持有金额 (¥) *</span>
                    <input
                      type="number"
                      min={1}
                      value={manualAmount}
                      onChange={(e) => setManualAmount(e.target.value)}
                      placeholder="如 5000"
                      className="w-full h-8 px-2.5 rounded-md bg-slate-50 border border-slate-200 focus:border-blue-600 focus:bg-white focus:outline-none tabular-nums"
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="font-semibold text-slate-600">持有收益 (¥，选填反算成本)</span>
                    <input
                      type="number"
                      step="0.01"
                      value={manualPnl}
                      onChange={(e) => setManualPnl(e.target.value)}
                      placeholder="如 +260 或 -120"
                      className="w-full h-8 px-2.5 rounded-md bg-slate-50 border border-slate-200 focus:border-blue-600 focus:bg-white focus:outline-none tabular-nums"
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="font-semibold text-slate-600">当前参考净值</span>
                    <input
                      type="number"
                      step="0.0001"
                      value={manualCost}
                      onChange={(e) => setManualCost(e.target.value)}
                      className="w-full h-8 px-2.5 rounded-md bg-slate-50 border border-slate-200 focus:border-blue-600 focus:bg-white focus:outline-none tabular-nums"
                    />
                  </label>
                  <label className="space-y-1 sm:col-span-2">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-slate-600">已持有天数（自然日，满7天免1.5%罚息）</span>
                      <div className="flex items-center gap-1">
                        {[
                          { label: '1天', d: 1 },
                          { label: '30天', d: 30 },
                          { label: '180天', d: 180 },
                          { label: '365天', d: 365 },
                        ].map((c) => (
                          <button
                            key={c.d}
                            type="button"
                            onClick={() => setManualDays(c.d)}
                            className={`px-2 py-0.5 rounded text-[10px] border cursor-pointer ${
                              manualDays === c.d ? 'bg-blue-600 text-white border-blue-600' : 'bg-white text-slate-600 border-slate-200'
                            }`}
                          >
                            {c.label}
                          </button>
                        ))}
                      </div>
                    </div>
                    <NumericInput
                      value={manualDays}
                      onChange={(v) => setManualDays(Math.max(0, Math.round(v)))}
                      min={0}
                      step="1"
                      className="w-full h-8 px-2.5 rounded-md bg-slate-50 border border-slate-200 focus:border-blue-600 focus:bg-white focus:outline-none tabular-nums"
                    />
                  </label>
                </div>
              )}

              {/* 文本导入预览核对表（所见即所写：支持 available_cash 与联动重算 shares） */}
              {previewRows.length > 0 && importMethod === 'text' && (
                <div className="border border-slate-200 rounded-md overflow-hidden" data-testid="import-preview-table">
                  <div className="px-3 py-2 bg-slate-50 border-b border-slate-200 flex flex-wrap items-center justify-between gap-2 text-[11px]">
                    <span className="font-bold text-slate-800">解析核对表（勾选 {selectedCount} / {previewRows.length} 条写入）</span>
                    <div className="flex items-center gap-1.5">
                      <span className="text-slate-500">可用现金(¥)</span>
                      <input
                        type="number"
                        min={0}
                        step="0.01"
                        value={importCashInput}
                        onChange={(e) => setImportCashInput(e.target.value)}
                        placeholder="留空不改"
                        className="w-24 h-6 px-1.5 rounded border border-slate-300 bg-white text-right tabular-nums"
                      />
                    </div>
                  </div>
                  {/* 移动端紧凑双行卡片 */}
                  <div className="sm:hidden max-h-60 overflow-y-auto divide-y divide-slate-100">
                    {previewRows.map((row) => (
                      <div key={row.uid} className={`p-2.5 space-y-1.5 ${row.selected ? (row.is_questionable ? 'bg-amber-50/70' : 'bg-white') : 'opacity-45 bg-slate-50'}`}>
                        <div className="flex items-start justify-between gap-2">
                          <label className="flex items-start gap-2 min-w-0 cursor-pointer">
                            <input
                              type="checkbox"
                              checked={row.selected}
                              onChange={(e) =>
                                setPreviewRows((prev) =>
                                  prev.map((x) => (x.uid === row.uid ? { ...x, selected: e.target.checked } : x))
                                )
                              }
                              className="mt-0.5 accent-blue-700 shrink-0"
                            />
                            <div className="min-w-0">
                              <div className="text-xs font-semibold text-slate-900 leading-snug break-all">{row.fund_name}</div>
                              <div className="text-[11px] font-mono text-slate-400">
                                {row.fund_code} · {row.share_class}类
                              </div>
                            </div>
                          </label>
                          <button
                            type="button"
                            onClick={() => setPreviewRows((prev) => prev.filter((x) => x.uid !== row.uid))}
                            className="p-1 text-slate-400 hover:text-red-600 shrink-0 cursor-pointer"
                            aria-label={`移除预览行 ${row.fund_code}`}
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </div>
                        <div className="flex items-center justify-between gap-2 pl-5">
                          <button
                            type="button"
                            onClick={() =>
                              setPreviewRows((prev) =>
                                prev.map((x) =>
                                  x.uid === row.uid
                                    ? {
                                        ...x,
                                        holding_days:
                                          x.holding_days < 30
                                            ? 30
                                            : x.holding_days < 180
                                            ? 180
                                            : x.holding_days < 365
                                            ? 365
                                            : 1,
                                      }
                                    : x
                                )
                              )
                            }
                            className={`px-1.5 py-0.5 rounded text-[10px] border cursor-pointer ${
                              row.holding_days < 7
                                ? 'bg-red-50 text-red-700 border-red-200'
                                : 'bg-slate-50 text-slate-600 border-slate-200'
                            }`}
                          >
                            {row.holding_days}天 ↻
                          </button>
                          <NumericInput
                            min={0}
                            fallback={0}
                            value={row.market_value}
                            onChange={(val) =>
                              setPreviewRows((prev) =>
                                prev.map((x) =>
                                  x.uid === row.uid ? recalcRowForMarketValue(x, val) : x
                                )
                              )
                            }
                            aria-label={`编辑 ${row.fund_code} 金额`}
                            className="w-28 h-7 px-2 rounded border border-slate-300 text-right text-xs font-bold tabular-nums"
                          />
                        </div>
                      </div>
                    ))}
                  </div>
                  {/* 桌面端核对表 */}
                  <div className="hidden sm:block max-h-52 overflow-y-auto overflow-x-auto">
                    <table className="w-full text-xs text-left tabular-nums">
                      <thead>
                        <tr className="border-b border-slate-100 text-slate-500 bg-white">
                          <th className="py-1.5 px-2.5 w-8">选</th>
                          <th className="py-1.5 px-2">代码 / 份额</th>
                          <th className="py-1.5 px-2">基金名称</th>
                          <th className="py-1.5 px-2 text-right">持有天数</th>
                          <th className="py-1.5 px-2 text-right">金额 (¥)</th>
                          <th className="py-1.5 px-2 text-right">删</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {previewRows.map((row) => (
                          <tr key={row.uid} title={row.raw_line ? `原文：${row.raw_line}` : undefined} className={row.selected ? (row.is_questionable ? 'bg-amber-50/70' : '') : 'opacity-45 bg-slate-50'}>
                            <td className="py-1.5 px-2.5">
                              <input
                                type="checkbox"
                                checked={row.selected}
                                onChange={(e) =>
                                  setPreviewRows((prev) =>
                                    prev.map((x) => (x.uid === row.uid ? { ...x, selected: e.target.checked } : x))
                                  )
                                }
                                className="accent-blue-700"
                              />
                            </td>
                            <td className="py-1.5 px-2 font-mono text-slate-700 whitespace-nowrap">
                              {row.fund_code}
                              <span className={`ml-1 px-1 rounded text-[9px] font-bold ${row.share_class === 'C' ? 'bg-amber-100 text-amber-800' : 'bg-blue-100 text-blue-800'}`}>
                                {row.share_class}
                              </span>
                            </td>
                            <td className="py-1.5 px-2 text-slate-900 font-medium truncate max-w-[160px]">{row.fund_name}</td>
                            <td className="py-1.5 px-2 text-right">
                              <NumericInput
                                min={0}
                                fallback={30}
                                value={row.holding_days}
                                onChange={(val) =>
                                  setPreviewRows((prev) =>
                                    prev.map((x) =>
                                      x.uid === row.uid ? { ...x, holding_days: Math.max(0, Math.round(val)) } : x
                                    )
                                  )
                                }
                                aria-label={`编辑 ${row.fund_code} 持有天数`}
                                className="w-16 h-6 px-1.5 rounded border border-slate-300 text-right tabular-nums"
                              />
                            </td>
                            <td className="py-1.5 px-2 text-right">
                              <NumericInput
                                min={0}
                                fallback={0}
                                value={row.market_value}
                                onChange={(val) =>
                                  setPreviewRows((prev) =>
                                    prev.map((x) =>
                                      x.uid === row.uid ? recalcRowForMarketValue(x, val) : x
                                    )
                                  )
                                }
                                aria-label={`编辑 ${row.fund_code} 金额`}
                                className="w-24 h-6 px-1.5 rounded border border-slate-300 text-right font-semibold tabular-nums"
                              />
                            </td>
                            <td className="py-1.5 px-2 text-right">
                              <button
                                type="button"
                                onClick={() => setPreviewRows((prev) => prev.filter((x) => x.uid !== row.uid))}
                                className="text-slate-400 hover:text-red-600 cursor-pointer"
                                aria-label={`移除预览行 ${row.fund_code}`}
                              >
                                <Trash2 className="w-3.5 h-3.5" />
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {err && (
                <div className="p-2.5 rounded-md bg-red-50 border border-red-200 text-red-700 flex items-center gap-1.5">
                  <AlertCircle className="w-4 h-4 shrink-0" />
                  <span>{err}</span>
                </div>
              )}

              <div className="flex items-center justify-end gap-2 pt-2 border-t border-slate-100">
                <button
                  type="button"
                  onClick={() => dialogRef.current?.close()}
                  className="px-3.5 py-1.5 rounded-md border border-slate-300 text-slate-700 hover:bg-slate-50 cursor-pointer"
                >
                  取消
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleCommitImport()}
                  className="px-4 py-1.5 rounded-md bg-[#0A1628] text-white font-semibold hover:bg-slate-800 cursor-pointer disabled:opacity-50"
                >
                  {busy
                    ? '处理中...'
                    : importMethod === 'manual'
                    ? '确认录入（自动冷备）'
                    : previewRows.length === 0
                    ? '下一步：解析预览'
                    : `确认写入 ${selectedCount} 只（自动冷备）`}
                </button>
              </div>
            </div>
          )}

          {/* ==================== Tab 2：账本管理 ==================== */}
          {activeTab === 'ledgers' && (
            <div className="space-y-4">
              <div className="divide-y divide-slate-100 border border-slate-200 rounded-md overflow-hidden">
                {ledgers.map((l) => {
                  const active = l.id === activeLedgerId;
                  const isProtected = Boolean(l.is_protected || l.is_demo || l.id === 'main_live' || l.id === 'my_ledger');
                  const isEditingThis = editingLedgerId === l.id;
                  return (
                    <div
                      key={l.id}
                      className={`px-3.5 py-2.5 space-y-2 ${active ? 'bg-blue-50/50' : 'bg-white'}`}
                    >
                      {isEditingThis ? (
                        <div className="space-y-2">
                          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                            <label className="sm:col-span-2 block">
                              <span className="text-[10px] text-slate-500">账本名称</span>
                              <input
                                type="text"
                                value={editLedgerName}
                                onChange={(e) => setEditLedgerName(e.target.value)}
                                className="mt-0.5 w-full h-8 px-2.5 rounded-md bg-white border border-blue-400 text-xs focus:outline-none"
                              />
                            </label>
                            <label className="block">
                              <span className="text-[10px] text-slate-500">可用现金 (¥)</span>
                              <NumericInput
                                value={editLedgerCash}
                                onChange={setEditLedgerCash}
                                min={0}
                                step="100"
                                className="mt-0.5 w-full h-8 px-2 rounded-md bg-white border border-blue-400 text-xs font-mono"
                              />
                            </label>
                          </div>
                          <div className="flex items-center justify-end gap-1.5">
                            <button
                              type="button"
                              onClick={() => setEditingLedgerId(null)}
                              className="h-7 px-2.5 rounded border border-slate-300 bg-white text-slate-600 text-xs cursor-pointer"
                            >
                              取消
                            </button>
                            <button
                              type="button"
                              disabled={savingLedger}
                              onClick={async () => {
                                if (!editLedgerName.trim()) {
                                  pushToast('账本名称不能为空', 'warning');
                                  return;
                                }
                                setSavingLedger(true);
                                try {
                                  await updateLedger(l.id, {
                                    name: editLedgerName.trim(),
                                    available_cash: Math.max(0, editLedgerCash || 0),
                                  });
                                  setEditingLedgerId(null);
                                } catch (ex) {
                                  pushToast(ex instanceof Error ? ex.message : '保存失败', 'error');
                                } finally {
                                  setSavingLedger(false);
                                }
                              }}
                              className="h-7 px-3 rounded bg-blue-700 text-white text-xs font-semibold inline-flex items-center gap-1 cursor-pointer disabled:opacity-50"
                            >
                              <Check className="w-3 h-3" />
                              <span>{savingLedger ? '保存中…' : '保存'}</span>
                            </button>
                          </div>
                        </div>
                      ) : (
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="min-w-0 flex-1">
                            <div className="font-bold text-slate-900 flex items-center gap-1.5">
                              <span className="truncate">{l.name}</span>
                              {l.is_demo && (
                                <span className="px-1.5 py-0.2 rounded bg-slate-100 text-slate-500 text-[10px]">示例</span>
                              )}
                              {isProtected && !l.is_demo && (
                                <span title="受物理保护账本，不可删除" className="text-slate-400">
                                  <Lock className="w-3 h-3" />
                                </span>
                              )}
                              {active && (
                                <span className="px-1.5 py-0.2 rounded bg-blue-700 text-white text-[10px]">当前激活</span>
                              )}
                            </div>
                            <div className="text-[11px] text-slate-400 tabular-nums mt-0.5">
                              {l.holding_count} 只基金 · 总资产 ¥{Number(l.total_equity || 0).toLocaleString('zh-CN', { minimumFractionDigits: 2 })}
                              {typeof l.available_cash === 'number' ? ` · 现金 ¥${l.available_cash.toLocaleString('zh-CN', { minimumFractionDigits: 2 })}` : ''}
                            </div>
                          </div>
                          <div className="flex items-center gap-1.5 shrink-0">
                            {!active && (
                              <button
                                type="button"
                                onClick={() => {
                                  void switchLedger(l.id);
                                  dialogRef.current?.close();
                                }}
                                className="min-h-[30px] px-2.5 py-1 rounded border border-slate-300 text-slate-700 font-semibold hover:bg-slate-50 cursor-pointer"
                              >
                                切换
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => {
                                setEditingLedgerId(l.id);
                                setEditLedgerName(l.name);
                                setEditLedgerCash(Number(l.available_cash ?? 0));
                              }}
                              title="重命名或修改现金"
                              data-testid={`btn-edit-ledger-${l.id}`}
                              className="min-h-[30px] px-2 py-1 rounded border border-slate-200 bg-white text-slate-600 hover:text-blue-700 hover:border-blue-300 inline-flex items-center gap-1 cursor-pointer"
                            >
                              <Pencil className="w-3 h-3" />
                              <span className="hidden sm:inline">重命名</span>
                            </button>
                            <button
                              type="button"
                              onClick={() => void cloneLedger(l.id)}
                              title="复制为独立副本"
                              className="min-h-[30px] px-2 py-1 rounded border border-slate-200 bg-white text-slate-600 hover:text-blue-700 hover:border-blue-300 inline-flex items-center gap-1 cursor-pointer"
                            >
                              <Copy className="w-3 h-3" />
                              <span className="hidden sm:inline">复制</span>
                            </button>
                            {!isProtected && (
                              <button
                                type="button"
                                data-testid={`btn-delete-ledger-${l.id}`}
                                onClick={() => {
                                  dialogRef.current?.close();
                                  openConfirm({
                                    title: `删除账本：${l.name}`,
                                    description: `确认永久删除账本「${l.name}」（含 ${l.holding_count} 只基金）？\n系统会在删除前自动冷备，删除后可通过底部「撤销」按钮恢复。`,
                                    confirmLabel: '确认删除账本',
                                    tone: 'danger',
                                    onConfirm: async () => {
                                      await deleteLedger(l.id);
                                    },
                                  });
                                }}
                                title="删除此账本"
                                className="min-h-[30px] px-2 py-1 rounded border border-red-200 bg-white text-red-600 hover:bg-red-50 inline-flex items-center gap-1 cursor-pointer"
                              >
                                <Trash2 className="w-3 h-3" />
                                <span className="hidden sm:inline">删除</span>
                              </button>
                            )}
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>

              <form onSubmit={handleCreateLedgerSubmit} className="p-3.5 rounded-md bg-slate-50 border border-slate-200 space-y-3">
                <div className="flex items-center gap-1.5 font-bold text-slate-900">
                  <FolderPlus className="w-4 h-4 text-blue-700" />
                  <span>新建个人空白账本</span>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                  <input
                    type="text"
                    value={newLedgerName}
                    onChange={(e) => setNewLedgerName(e.target.value)}
                    placeholder="账本名称（如：2026实盘主仓）"
                    className="sm:col-span-2 h-8 px-2.5 rounded-md bg-white border border-slate-300 focus:border-blue-600 focus:outline-none"
                  />
                  <input
                    type="number"
                    min={0}
                    step={1000}
                    value={newLedgerCash}
                    onChange={(e) => setNewLedgerCash(e.target.value)}
                    placeholder="初始现金 (¥)"
                    className="h-8 px-2.5 rounded-md bg-white border border-slate-300 tabular-nums focus:border-blue-600 focus:outline-none"
                  />
                </div>
                {err && <div className="text-red-600 font-medium">{err}</div>}
                <button
                  type="submit"
                  disabled={creatingLedger}
                  className="px-3.5 py-1.5 rounded-md bg-[#0A1628] text-white font-semibold hover:bg-slate-800 cursor-pointer disabled:opacity-50"
                >
                  {creatingLedger ? '创建中...' : '创建并切换至新账本'}
                </button>
              </form>
            </div>
          )}

          {/* ==================== Tab 3：冷备快照还原 ==================== */}
          {activeTab === 'backups' && (
            <div className="space-y-3">
              <div className="space-y-2">
                <p className="text-slate-500">每次导入、编辑或删除持仓前系统都会自动留存不可变冷备快照，可随时一键还原、手动快照或导入/导出 JSON 备份。</p>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={creatingBackup}
                    onClick={() => void handleManualCreateBackup()}
                    data-testid="btn-manual-create-backup"
                    className="min-h-[34px] px-3 py-1.5 rounded-md border border-blue-300 bg-blue-50 text-blue-800 font-semibold hover:bg-blue-100 inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                  >
                    <Save className="w-3.5 h-3.5" />
                    <span>{creatingBackup ? '备份中…' : '立即手动备份'}</span>
                  </button>
                  <button
                    type="button"
                    disabled={exportingLedger}
                    onClick={() => void handleExportCurrentLedger()}
                    data-testid="btn-export-ledger-backup"
                    className="min-h-[34px] px-3 py-1.5 rounded-md bg-[#0A1628] text-white font-semibold hover:bg-slate-800 inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                  >
                    <Download className="w-3.5 h-3.5" />
                    <span>{exportingLedger ? '导出中...' : '导出 JSON 备份'}</span>
                  </button>
                  <button
                    type="button"
                    disabled={importingJson}
                    onClick={() => jsonImportRef.current?.click()}
                    data-testid="btn-import-ledger-backup"
                    className="min-h-[34px] px-3 py-1.5 rounded-md border border-slate-300 bg-white text-slate-700 font-semibold hover:bg-slate-50 inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                  >
                    <Upload className="w-3.5 h-3.5" />
                    <span>{importingJson ? '导入中…' : '导入 JSON 备份'}</span>
                  </button>
                  <input
                    ref={jsonImportRef}
                    type="file"
                    accept="application/json,.json"
                    className="hidden"
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f) void handleImportJsonBackup(f);
                    }}
                  />
                </div>
              </div>
              {loadingBackups ? (
                <div className="py-8 text-center text-slate-400">正在加载本机冷备快照...</div>
              ) : backups.length === 0 ? (
                <div className="py-8 text-center text-slate-400 border border-dashed border-slate-200 rounded-md">暂无历史快照</div>
              ) : (
                <div className="divide-y divide-slate-100 border border-slate-200 rounded-md overflow-hidden">
                  {backups.map((b) => (
                    <div key={b.snapshot_id} className="px-3.5 py-2.5 flex items-center justify-between gap-2 bg-white">
                      <div className="min-w-0">
                        <div className="font-semibold text-slate-900 truncate">
                          {b.display_reason || b.reason || '自动冷备快照'}
                        </div>
                        <div className="text-[11px] text-slate-400 font-mono truncate">
                          {b.created_at || b.timestamp || ''}
                          {typeof b.holdings_count === 'number' ? ` · ${b.holdings_count}只` : ''}
                          {typeof b.total_equity === 'number' ? ` · ¥${b.total_equity.toLocaleString('zh-CN', { maximumFractionDigits: 0 })}` : ''}
                          {' · '}
                          {b.snapshot_id}
                        </div>
                      </div>
                      <button
                        type="button"
                        onClick={() => handleRestoreSnapshot(b.snapshot_id)}
                        className="min-h-[32px] px-2.5 py-1 rounded border border-slate-300 text-slate-700 hover:border-red-500 hover:text-red-600 font-semibold inline-flex items-center gap-1 cursor-pointer shrink-0"
                      >
                        <RotateCcw className="w-3 h-3" />
                        <span>还原</span>
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* ==================== Tab 4：本地真净值湖仓 ==================== */}
          {activeTab === 'lakehouse' && (
            <div className="space-y-4">
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 sm:gap-0 sm:border sm:border-slate-200 sm:rounded-md sm:divide-x sm:divide-slate-200 tabular-nums">
                <div className="p-3 rounded-lg border border-slate-200 bg-white sm:rounded-none sm:border-0 sm:bg-transparent">
                  <div className="text-[10px] text-slate-400">湖仓总基金数</div>
                  <div className="text-lg font-extrabold text-slate-900 mt-0.5">{lakehouse?.elite_fund_count ?? '--'}</div>
                </div>
                <div className="p-3 rounded-lg border border-slate-200 bg-white sm:rounded-none sm:border-0 sm:bg-transparent">
                  <div className="text-[10px] text-slate-400">主动 / 低费指数</div>
                  <div className="text-lg font-extrabold text-slate-900 mt-0.5">
                    {lakehouse?.active_fund_count ?? '--'} / {lakehouse?.index_eligible_count ?? '--'}
                  </div>
                </div>
                <div className="p-3 rounded-lg border border-slate-200 bg-white sm:rounded-none sm:border-0 sm:bg-transparent">
                  <div className="text-[10px] text-slate-400">最新净值日期</div>
                  <div className="text-sm font-mono font-bold text-slate-900 mt-1">{lakehouse?.latest_date || '--'}</div>
                </div>
                <div className="p-3 rounded-lg border border-slate-200 bg-white sm:rounded-none sm:border-0 sm:bg-transparent">
                  <div className="text-[10px] text-slate-400">覆盖交易日</div>
                  <div className="text-lg font-extrabold text-slate-900 mt-0.5">{lakehouse?.trading_days ?? '--'}</div>
                </div>
              </div>

              <div className="p-3.5 rounded-md bg-slate-50 border border-slate-200 flex flex-wrap items-center justify-between gap-3">
                <div className="space-y-0.5">
                  <div className="font-bold text-slate-900 flex items-center gap-1.5">
                    <Database className="w-4 h-4 text-blue-700" />
                    <span>防封禁盘后增量安全日更</span>
                  </div>
                  <p className="text-[11px] text-slate-500">
                    通过东方财富批量清算接口（50 只/批，总计约 6~8 次 GET，30 分钟冷却锁）追加最新收盘官方复权净值。
                  </p>
                </div>
                <button
                  type="button"
                  disabled={syncingDaily}
                  onClick={() => {
                    void syncLakehouseDaily();
                    pushToast('已发起本地湖仓安全日更检测', 'default');
                  }}
                  className="min-h-[40px] md:min-h-0 px-3.5 py-2 md:py-1.5 rounded-md bg-[#0A1628] text-white font-semibold hover:bg-slate-800 inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50 shrink-0"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${syncingDaily ? 'animate-spin' : ''}`} />
                  <span>{syncingDaily ? '同步中...' : '立即安全日更'}</span>
                </button>
              </div>

              <div className="p-3.5 rounded-md bg-slate-50 border border-slate-200 flex flex-wrap items-center justify-between gap-3">
                <div className="space-y-0.5">
                  <div className="font-bold text-slate-900 flex items-center gap-1.5">
                    <Database className="w-4 h-4 text-emerald-700" />
                    <span>私有持仓历史净值扩展湖仓补齐</span>
                  </div>
                  <p className="text-[11px] text-slate-500">
                    为个人实盘持有但不在 269 只精英池内的基金补拉真实历史复权净值（仅存于本机），提升回撤测算与四维实证覆盖率。
                  </p>
                </div>
                <button
                  type="button"
                  disabled={syncingHoldingsNav}
                  onClick={() => void handleSyncAllHoldingsNav()}
                  data-testid="btn-dc-sync-holdings-nav"
                  className="min-h-[40px] md:min-h-0 px-3.5 py-2 md:py-1.5 rounded-md bg-blue-700 text-white font-semibold hover:bg-blue-800 inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50 shrink-0"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${syncingHoldingsNav ? 'animate-spin' : ''}`} />
                  <span>{syncingHoldingsNav ? '补齐中...' : '一键补齐全部实盘历史净值'}</span>
                </button>
              </div>

              <div className="p-3.5 rounded-md bg-white border border-slate-200 flex flex-wrap items-center justify-between gap-2.5">
                <div className="space-y-0.5">
                  <div className="font-bold text-slate-900 flex items-center gap-1.5">
                    <Bell className="w-4 h-4 text-blue-700" />
                    <span>三时段简报、手机首屏与隐私安全</span>
                  </div>
                  <p className="text-[11px] text-slate-500">已独立拆分至「通知与隐私」页签，便于快捷配置与权限自检。</p>
                </div>
                <button
                  type="button"
                  onClick={() => openDataCenter('settings')}
                  className="min-h-[40px] md:min-h-0 px-3 py-1.5 rounded-md border border-slate-300 bg-slate-50 hover:bg-slate-100 text-slate-800 font-semibold cursor-pointer shrink-0"
                >
                  前往通知与隐私 →
                </button>
              </div>
            </div>
          )}

          {/* ==================== Tab 5：通知与隐私设置（独立快捷入口） ==================== */}
          {activeTab === 'settings' && (
            <div className="space-y-4">
              <div className="p-3.5 rounded-md bg-white border border-slate-200 space-y-3" data-testid="proactive-briefing-settings">
                <div className="flex items-center justify-between gap-2">
                  <div className="font-bold text-slate-900 inline-flex items-center gap-1.5">
                    <Bell className="w-4 h-4 text-blue-700" />
                    <span>主动简报与三时段通知设置</span>
                  </div>
                  <span className="px-1.5 py-0.5 rounded bg-blue-50 text-blue-700 text-[10px] font-semibold">
                    {hostEnv === 'desktop'
                      ? 'Windows 托盘原生通道'
                      : hostEnv === 'android'
                        ? 'Android 交易日历闹钟'
                        : 'Web 浏览器通道'}
                  </span>
                </div>

                {briefingPrefs && (
                  <div className="space-y-2.5 text-[11px]">
                    <div className="flex items-center justify-between gap-3 py-1.5 border-b border-slate-100">
                      <div>
                        <div className="font-semibold text-slate-800">启用交易日三时段主动简报</div>
                        <div className="text-slate-500">按中国 A 股真实交易日历执行，周末及法定节假日 100% 静默</div>
                      </div>
                      <button
                        type="button"
                        disabled={savingBriefingPrefs}
                        onClick={() => void updateBriefingPrefs({ enabled: !briefingPrefs.enabled })}
                        className={`px-2.5 py-1 rounded text-[11px] font-semibold border shrink-0 cursor-pointer ${
                          briefingPrefs.enabled
                            ? 'bg-[#0A1628] text-white border-[#0A1628]'
                            : 'bg-slate-50 text-slate-600 border-slate-200'
                        }`}
                      >
                        {briefingPrefs.enabled ? '已开启' : '已关闭'}
                      </button>
                    </div>

                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                      {(
                        [
                          { id: 'pre_market', label: '盘前隔夜', hint: '07:00~09:20' },
                          { id: 'midday', label: '午休复盘', hint: '11:30~12:45' },
                          { id: 'pre_close', label: '尾盘必达', hint: '14:30~14:50' },
                        ] as Array<{ id: BriefingSlot; label: string; hint: string }>
                      ).map((s) => {
                        const cfg = briefingPrefs.slots[s.id];
                        return (
                          <div key={s.id} className="rounded-md border border-slate-200 bg-slate-50/70 p-2 space-y-1.5">
                            <div className="flex items-center justify-between">
                              <span className="font-semibold text-slate-800">{s.label}</span>
                              <input
                                type="checkbox"
                                aria-label={`启用${s.label}简报`}
                                checked={cfg.enabled}
                                disabled={!briefingPrefs.enabled || savingBriefingPrefs}
                                onChange={(e) =>
                                  void updateBriefingPrefs({
                                    slots: {
                                      ...briefingPrefs.slots,
                                      [s.id]: { ...cfg, enabled: e.target.checked },
                                    },
                                  })
                                }
                                className="cursor-pointer accent-[#0A1628]"
                              />
                            </div>
                            <input
                              type="time"
                              aria-label={`${s.label}推送时间`}
                              value={cfg.time}
                              disabled={!briefingPrefs.enabled || !cfg.enabled || savingBriefingPrefs}
                              onChange={(e) => {
                                const val = e.target.value;
                                if (/^\d{2}:\d{2}$/.test(val)) {
                                  void updateBriefingPrefs({
                                    slots: {
                                      ...briefingPrefs.slots,
                                      [s.id]: { ...cfg, time: val },
                                    },
                                  });
                                }
                              }}
                              className="w-full px-2 py-1 rounded border border-slate-200 bg-white font-mono text-xs text-slate-900"
                            />
                            <div className="text-[10px] text-slate-400">允许范围 {s.hint}</div>
                          </div>
                        );
                      })}
                    </div>

                    <div className="divide-y divide-slate-100">
                      <div className="py-2 flex items-center justify-between gap-3">
                        <div>
                          <div className="font-semibold text-slate-800">通知栏隐藏具体金额与盈亏（防旁窥）</div>
                          <div className="text-slate-500">默认开启；弹窗仅展示涨跌幅与操作方向，不暴露持仓元数</div>
                        </div>
                        <button
                          type="button"
                          disabled={savingBriefingPrefs}
                          onClick={() =>
                            void updateBriefingPrefs({
                              mask_amounts_in_notification: !briefingPrefs.mask_amounts_in_notification,
                            })
                          }
                          className={`px-2.5 py-1 rounded text-[11px] font-semibold border shrink-0 cursor-pointer ${
                            briefingPrefs.mask_amounts_in_notification
                              ? 'bg-[#0A1628] text-white border-[#0A1628]'
                              : 'bg-slate-50 text-slate-600 border-slate-200'
                          }`}
                        >
                          {briefingPrefs.mask_amounts_in_notification ? '已脱敏' : '显示全文'}
                        </button>
                      </div>

                      <div className="py-2 flex items-center justify-between gap-3">
                        <div>
                          <div className="font-semibold text-slate-800">启用全球权威情报包（免代理镜像加速）</div>
                          <div className="text-slate-500">经国内镜像拉取 GitHub 云端聚合的央行/全球宏观数据，超时自动无缝回退国内源</div>
                        </div>
                        <button
                          type="button"
                          disabled={savingBriefingPrefs}
                          onClick={() =>
                            void updateBriefingPrefs({
                              enable_global_intel_pack: !briefingPrefs.enable_global_intel_pack,
                            })
                          }
                          className={`px-2.5 py-1 rounded text-[11px] font-semibold border shrink-0 cursor-pointer ${
                            briefingPrefs.enable_global_intel_pack
                              ? 'bg-[#0A1628] text-white border-[#0A1628]'
                              : 'bg-slate-50 text-slate-600 border-slate-200'
                          }`}
                        >
                          {briefingPrefs.enable_global_intel_pack ? '已开启' : '仅国内源'}
                        </button>
                      </div>

                      <div className="py-2 flex items-center justify-between gap-3">
                        <div>
                          <div className="font-semibold text-slate-800">打开工作台自动就绪当前时段简报</div>
                          <div className="text-slate-500">开启后进入页面自动准备最新时段卡片并在顶部呈现速递条，无需手动点刷新</div>
                        </div>
                        <button
                          type="button"
                          disabled={savingBriefingPrefs}
                          onClick={() =>
                            void updateBriefingPrefs({
                              auto_prepare_on_open: !(briefingPrefs.auto_prepare_on_open ?? true),
                            })
                          }
                          className={`px-2.5 py-1 rounded text-[11px] font-semibold border shrink-0 cursor-pointer ${
                            (briefingPrefs.auto_prepare_on_open ?? true)
                              ? 'bg-[#0A1628] text-white border-[#0A1628]'
                              : 'bg-slate-50 text-slate-600 border-slate-200'
                          }`}
                        >
                          {(briefingPrefs.auto_prepare_on_open ?? true) ? '自动就绪' : '仅手动'}
                        </button>
                      </div>

                      <div className="py-2 space-y-1.5">
                        <div>
                          <div className="font-semibold text-slate-800">境外英文一手源展示策略</div>
                          <div className="text-slate-500">境内与境外已独立分栏，按习惯选择英文原题的呈现方式</div>
                        </div>
                        <div className="grid grid-cols-3 gap-1.5" data-testid="english-source-mode-group">
                          {(
                            [
                              { id: 'summary_fold', label: '英文折叠参考（默认）' },
                              { id: 'inline', label: '中英按相关度并列' },
                              { id: 'zh_only', label: '仅看中文源' },
                            ] as Array<{ id: EnglishSourceMode; label: string }>
                          ).map((opt) => {
                            const active = (briefingPrefs.english_source_mode || 'summary_fold') === opt.id;
                            return (
                              <button
                                key={opt.id}
                                type="button"
                                disabled={savingBriefingPrefs}
                                onClick={() => void updateBriefingPrefs({ english_source_mode: opt.id })}
                                className={`py-1.5 px-2 rounded text-[10px] font-semibold border cursor-pointer ${
                                  active
                                    ? 'bg-[#0A1628] text-white border-[#0A1628]'
                                    : 'bg-slate-50 text-slate-700 border-slate-200 hover:bg-slate-100'
                                }`}
                              >
                                {opt.label}
                              </button>
                            );
                          })}
                        </div>
                      </div>
                    </div>

                    {/* 环境自适应送达通道与系统通知自检卡片 */}
                    <div className="rounded-md bg-slate-50 border border-slate-200 p-2.5 space-y-2">
                      {hostEnv === 'desktop' ? (
                        <div className="space-y-1.5">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div>
                              <div className="font-semibold text-slate-800">
                                Windows 系统托盘原生通知 ·{' '}
                                {briefingDiag?.desktop_poller_connected ? '长轮询已连接' : '等待托盘握手'}
                              </div>
                              <div className="text-slate-500">
                                关闭窗口隐藏到托盘后仍准点弹系统 Toast（内置 WinRT 兜底）；
                                {briefingDiag?.next_slot_time
                                  ? `下次主动推送 ${briefingDiag.next_slot_time}`
                                  : '今日交易时段已结束'}
                              </div>
                            </div>
                            <button
                              type="button"
                              data-testid="btn-test-desktop-notification"
                              onClick={() => void handleSendTestNotification()}
                              className="px-3 py-1.5 rounded bg-[#0A1628] text-white font-semibold hover:bg-slate-800 cursor-pointer shrink-0"
                            >
                              发送系统测试通知
                            </button>
                          </div>
                        </div>
                      ) : hostEnv === 'web' ? (
                        <div className="space-y-1.5">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div>
                              <div className="font-semibold text-slate-800">
                                浏览器系统通知（
                                {webNotifPerm === 'granted' && webNotifOptIn
                                  ? '已开启'
                                  : webNotifPerm === 'denied'
                                    ? '已被浏览器拦截'
                                    : webNotifPerm === 'unsupported'
                                      ? '当前环境不支持'
                                      : '未开启'}
                                ）
                              </div>
                              <div className="text-slate-500">
                                需保持至少一个 AGY2 页面标签开启；
                                {briefingDiag?.next_slot_time ? `下次主动推送 ${briefingDiag.next_slot_time}` : '关闭后可随时于顶部「简报」补看'}
                              </div>
                            </div>
                            <div className="flex items-center gap-1.5 shrink-0">
                              <button
                                type="button"
                                data-testid="btn-toggle-browser-notification"
                                onClick={() => void handleToggleBrowserNotification()}
                                className={`px-2.5 py-1.5 rounded font-semibold border cursor-pointer ${
                                  webNotifOptIn && webNotifPerm === 'granted'
                                    ? 'bg-[#0A1628] text-white border-[#0A1628]'
                                    : 'bg-white text-slate-700 border-slate-300 hover:bg-slate-100'
                                }`}
                              >
                                {webNotifOptIn && webNotifPerm === 'granted' ? '关闭浏览器通知' : '开启浏览器通知'}
                              </button>
                              <button
                                type="button"
                                data-testid="btn-test-web-notification"
                                onClick={() => void handleSendTestNotification()}
                                className="px-2.5 py-1.5 rounded bg-blue-600 text-white font-semibold hover:bg-blue-700 cursor-pointer"
                              >
                                测试弹窗
                              </button>
                            </div>
                          </div>
                        </div>
                      ) : (
                        <div className="space-y-2" data-testid="android-system-notification-panel">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div>
                              <div className="font-semibold text-slate-800">
                                Android 系统级通知与无头后台简报（WorkManager + JNI）
                              </div>
                              <div className="text-slate-500">
                                到点无需打开界面即可在后台实算并弹出高优先级系统通知（锁屏可见、默认隐藏金额）
                              </div>
                            </div>
                            <div className="flex items-center gap-1.5 shrink-0">
                              <button
                                type="button"
                                data-testid="btn-android-sync-alarms"
                                onClick={() => {
                                  const ok = setNativeBriefingSchedule({
                                    enabled: briefingPrefs.enabled,
                                    slots: briefingPrefs.slots,
                                  });
                                  setAndroidReadiness(getNativeNotificationReadiness());
                                  pushToast(
                                    ok ? '已同步三时段精确闹钟到 Android 系统' : '请先授予系统通知权限',
                                    ok ? 'success' : 'warning'
                                  );
                                }}
                                className="px-2.5 py-1.5 rounded border border-slate-300 bg-white text-slate-700 font-semibold cursor-pointer"
                              >
                                同步闹钟
                              </button>
                              <button
                                type="button"
                                data-testid="btn-test-android-notification"
                                onClick={() => void handleSendTestNotification()}
                                className="px-2.5 py-1.5 rounded bg-[#0A1628] text-white font-semibold cursor-pointer"
                              >
                                发送系统测试通知
                              </button>
                            </div>
                          </div>

                          <div className="grid grid-cols-1 sm:grid-cols-3 gap-1.5 text-[10px]">
                            <div className="rounded bg-white border border-slate-200 px-2 py-1.5 flex items-center justify-between gap-1">
                              <span>
                                系统通知：
                                <b className={androidReadiness?.notifications_enabled && androidReadiness?.post_permission_granted ? 'text-emerald-700' : 'text-rose-600'}>
                                  {androidReadiness?.notifications_enabled && androidReadiness?.post_permission_granted ? '已放行' : '未开启'}
                                </b>
                              </span>
                              <button
                                type="button"
                                onClick={() => {
                                  requestNativeNotificationPermission();
                                  setTimeout(() => setAndroidReadiness(getNativeNotificationReadiness()), 400);
                                }}
                                className="text-blue-600 font-semibold cursor-pointer"
                              >
                                去开启
                              </button>
                            </div>
                            <div className="rounded bg-white border border-slate-200 px-2 py-1.5 flex items-center justify-between gap-1">
                              <span>
                                精确闹钟：
                                <b className={androidReadiness?.can_schedule_exact_alarms ? 'text-emerald-700' : 'text-amber-700'}>
                                  {androidReadiness?.can_schedule_exact_alarms ? '准点' : '省电延迟'}
                                </b>
                              </span>
                              <button
                                type="button"
                                onClick={() => openNativeNotificationSettings('exact_alarm')}
                                className="text-blue-600 font-semibold cursor-pointer"
                              >
                                去授权
                              </button>
                            </div>
                            <div className="rounded bg-white border border-slate-200 px-2 py-1.5 flex items-center justify-between gap-1">
                              <span>
                                省电白名单：
                                <b className={androidReadiness?.ignoring_battery_optimizations ? 'text-emerald-700' : 'text-amber-700'}>
                                  {androidReadiness?.ignoring_battery_optimizations ? '已加白' : '建议开启'}
                                </b>
                              </span>
                              <button
                                type="button"
                                onClick={() => openNativeNotificationSettings('battery')}
                                className="text-blue-600 font-semibold cursor-pointer"
                              >
                                去设置
                              </button>
                            </div>
                          </div>
                        </div>
                      )}
                    </div>
                  </div>
                )}
              </div>

              <div className="p-3.5 rounded-md bg-white border border-slate-200 space-y-2.5" data-testid="mobile-default-tab-setting">
                <div className="space-y-0.5">
                  <div className="font-bold text-slate-900">手机端默认首屏（可自定义）</div>
                  <p className="text-[11px] text-slate-500">
                    在手机或 Android 端（窄屏 &lt;768px）打开应用时优先展示的工作台；桌面端仍默认进入「量化方案」。
                  </p>
                </div>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-1.5">
                  {(
                    [
                      { id: 'market', label: '市场信号（默认）' },
                      { id: 'holdings', label: '持仓风控' },
                      { id: 'rebalance', label: '调仓执行' },
                      { id: 'quant_lab', label: '量化方案' },
                    ] as Array<{ id: MainTab; label: string }>
                  ).map((opt) => (
                    <button
                      key={opt.id}
                      type="button"
                      onClick={() => {
                        setMobileDefaultTab(opt.id);
                        triggerNativeHaptic('tap');
                        pushToast(`手机端默认首屏已设为「${opt.label}」`, 'success');
                      }}
                      className={`py-2 px-2 rounded-md text-[11px] font-semibold border transition-colors cursor-pointer ${
                        mobileDefaultTab === opt.id
                          ? 'bg-[#0A1628] text-white border-[#0A1628]'
                          : 'bg-slate-50 text-slate-700 border-slate-200 hover:bg-slate-100'
                      }`}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="p-3.5 rounded-md bg-white border border-slate-200 space-y-2.5" data-testid="android-native-settings">
                <div className="flex items-center justify-between gap-2">
                  <div className="font-bold text-slate-900 inline-flex items-center gap-1.5">
                    <Shield className="w-4 h-4 text-blue-700" />
                    <span>Android 客户端隐私与原生提醒</span>
                  </div>
                  <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-500 text-[10px] font-semibold">
                    {hasAndroidNative ? '原生通道已连接' : '仅 Android 安装包生效'}
                  </span>
                </div>
                <div className="divide-y divide-slate-100 text-[11px]">
                  <div className="py-2 flex items-center justify-between gap-3">
                    <div>
                      <div className="font-semibold text-slate-800">防截屏与切后台遮蔽（FLAG_SECURE）</div>
                      <div className="text-slate-500">默认关闭；开启后切至多任务视图自动隐藏持仓画面并禁止截屏</div>
                    </div>
                    <button
                      type="button"
                      disabled={!hasAndroidNative}
                      onClick={() => {
                        const next = setNativePrivacyShield(!privacyShield);
                        setPrivacyShieldState(next);
                        triggerNativeHaptic('confirm');
                        pushToast(next ? '已开启防截屏与后台隐私遮蔽' : '已关闭防截屏遮蔽', 'default');
                      }}
                      className={`min-h-[40px] md:min-h-0 px-3 md:px-2.5 py-1.5 md:py-1 rounded text-[11px] font-semibold border shrink-0 cursor-pointer disabled:opacity-45 ${
                        privacyShield
                          ? 'bg-[#0A1628] text-white border-[#0A1628]'
                          : 'bg-slate-50 text-slate-600 border-slate-200'
                      }`}
                    >
                      {privacyShield ? '已开启' : '已关闭'}
                    </button>
                  </div>
                  <div className="py-2 flex items-center justify-between gap-3">
                    <div>
                      <div className="font-semibold text-slate-800">指纹 / 锁屏身份验证</div>
                      <div className="text-slate-500">默认关闭；开启后冷启动或切回后台超 3 分钟需系统验证解锁</div>
                    </div>
                    <button
                      type="button"
                      disabled={!hasAndroidNative}
                      onClick={() => {
                        const next = setNativeBiometricLock(!biometricLock);
                        setBiometricLockState(next);
                        triggerNativeHaptic('confirm');
                        pushToast(next ? '已开启本地账本身份锁' : '已关闭本地账本身份锁', 'default');
                      }}
                      className={`min-h-[40px] md:min-h-0 px-3 md:px-2.5 py-1.5 md:py-1 rounded text-[11px] font-semibold border shrink-0 cursor-pointer disabled:opacity-45 ${
                        biometricLock
                          ? 'bg-[#0A1628] text-white border-[#0A1628]'
                          : 'bg-slate-50 text-slate-600 border-slate-200'
                      }`}
                    >
                      {biometricLock ? '已开启' : '已关闭'}
                    </button>
                  </div>
                  <div className="py-2 flex items-center justify-between gap-3 text-slate-500">
                    <div>
                      <div className="font-semibold text-slate-700">尾盘交易截止提醒已合并至三时段简报</div>
                      <div>为防止旧版单点开关覆盖盘前/午休/尾盘三闹钟，请统一在上方「尾盘必达」设置时间与开关。</div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          )}
        </div>
      </div>
    </dialog>
  );
}
