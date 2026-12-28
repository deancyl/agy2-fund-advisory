import { useEffect, useId, useRef, useState } from 'react';
import { Calendar, Check, Clock, ShieldCheck, X } from 'lucide-react';
import { api, type BulkHoldingDaysResponse } from '../api/client';
import { useWorkbench } from '../context/WorkbenchContext';
import { NumericInput } from './NumericInput';

export type BulkCalibrationScope = 'under_7d' | 'current_ledger' | 'all_live';

export interface BulkHoldingDaysModalProps {
  open: boolean;
  onClose: () => void;
  ledgerId?: string;
  ledgerName?: string;
  under7dCount?: number;
  totalHoldings?: number;
  defaultDays?: number;
  defaultScope?: BulkCalibrationScope;
  onSuccess?: (res: BulkHoldingDaysResponse) => void;
}

const DAY_PRESETS: Array<{ days: number; label: string; sub: string }> = [
  { days: 1, label: '刚买入 (1天)', sub: '触发1.5%短期赎回保护' },
  { days: 30, label: '满1月 (30天·免C类赎回费)', sub: '常规C类免赎回费' },
  { days: 180, label: '满半年 (180天)', sub: 'A类降至低费档' },
  { days: 365, label: '满1年 (365天·常规免赎)', sub: '老仓解锁正常调仓' },
];

function isoDateDaysAgo(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() - Math.max(0, Math.round(days)));
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

function daysBetweenIsoAndToday(iso: string): number {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso.trim());
  if (!m) return 365;
  const target = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  return Math.max(0, Math.round((today.getTime() - target.getTime()) / 86400000));
}

export function BulkHoldingDaysModal({
  open,
  onClose,
  ledgerId,
  ledgerName,
  under7dCount,
  totalHoldings,
  defaultDays = 365,
  defaultScope = 'under_7d',
  onSuccess,
}: BulkHoldingDaysModalProps) {
  const { activeLedgerId, currentLedger, notifyDataMutated, pushToast } = useWorkbench();
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const titleId = useId();

  const targetLedgerId = ledgerId || activeLedgerId;
  const targetLedgerName = ledgerName || currentLedger?.name || targetLedgerId;

  const [holdingDays, setHoldingDays] = useState<number>(defaultDays);
  const [confirmDate, setConfirmDate] = useState<string>(() => isoDateDaysAgo(defaultDays));
  const [useCustomMode, setUseCustomMode] = useState<boolean>(false);
  const [scope, setScope] = useState<BulkCalibrationScope>(defaultScope);
  const [allLiveOnlyUnder7d, setAllLiveOnlyUnder7d] = useState<boolean>(false);
  const [submitting, setSubmitting] = useState<boolean>(false);

  useEffect(() => {
    const dlg = dialogRef.current;
    if (!dlg) return;
    if (open) {
      if (!dlg.open) dlg.showModal();
      const safeDefault = Math.max(0, Math.round(defaultDays));
      setHoldingDays(safeDefault);
      setConfirmDate(isoDateDaysAgo(safeDefault));
      setUseCustomMode(!DAY_PRESETS.some((p) => p.days === safeDefault));
      setScope(defaultScope);
      setAllLiveOnlyUnder7d(false);
    } else if (dlg.open) {
      dlg.close();
    }
  }, [open, defaultDays, defaultScope]);

  const selectPreset = (days: number) => {
    setUseCustomMode(false);
    setHoldingDays(days);
    setConfirmDate(isoDateDaysAgo(days));
  };

  const handleDaysChange = (val: number) => {
    const safe = Math.max(0, Math.min(36500, Math.round(val)));
    setHoldingDays(safe);
    setConfirmDate(isoDateDaysAgo(safe));
    setUseCustomMode(!DAY_PRESETS.some((p) => p.days === safe));
  };

  const handleDateChange = (iso: string) => {
    setConfirmDate(iso);
    const days = daysBetweenIsoAndToday(iso);
    setHoldingDays(days);
    setUseCustomMode(true);
  };

  const handleSubmit = async () => {
    if (submitting) return;
    const safeDays = Math.max(0, Math.min(36500, Math.round(holdingDays)));
    setSubmitting(true);
    try {
      const payload = {
        ledger_id: scope === 'all_live' ? null : targetLedgerId || null,
        apply_all_live: scope === 'all_live',
        only_under_days:
          scope === 'under_7d'
            ? 7
            : scope === 'all_live' && allLiveOnlyUnder7d
            ? 7
            : null,
        holding_days: safeDays,
        confirm_date: useCustomMode && /^\d{4}-\d{2}-\d{2}$/.test(confirmDate) ? confirmDate : null,
      };
      const res = await api.bulkUpdateHoldingDays(payload);
      if (res.updated_count > 0) {
        const ledgerCount = res.updated_ledgers?.length || 1;
        const msg = `已批量校准 ${res.updated_count} 只持仓为 ${res.applied_holding_days} 天（${ledgerCount} 个账本${res.backup_created ? '，已自动冷备' : ''}）`;
        await notifyDataMutated(msg);
      } else {
        pushToast(
          `当前范围暂无需要校准的持仓（已跳过 ${res.skipped_count} 只）`,
          'default'
        );
      }
      onSuccess?.(res);
      onClose();
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '批量校准持有天数失败', 'error');
    } finally {
      setSubmitting(false);
    }
  };

  if (!open) return null;

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      onClick={(e) => {
        if (e.target === dialogRef.current) onClose();
      }}
      data-testid="bulk-holding-days-modal"
      className="mobile-bottom-sheet w-full sm:w-[540px] max-w-full sm:max-w-[96vw] rounded-t-2xl sm:rounded-2xl p-0 border border-slate-200 shadow-2xl bg-white overflow-hidden"
    >
      {/* 顶栏 */}
      <div className="bg-[#0A1628] text-white px-4 sm:px-5 py-3.5 flex items-center justify-between gap-2">
        <div className="min-w-0">
          <h2 id={titleId} className="text-sm font-bold flex items-center gap-1.5">
            <Clock className="w-4 h-4 text-amber-400 shrink-0" />
            <span>批量校准持有天数</span>
          </h2>
          <p className="text-[11px] text-slate-300 mt-0.5 line-clamp-1">
            修复截图导入无买入日期导致的 7 天惩罚锁，解锁正常调仓与费率测算
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="关闭批量校准弹窗"
          className="w-9 h-9 rounded-lg hover:bg-white/10 flex items-center justify-center text-slate-300 cursor-pointer shrink-0"
        >
          <X className="w-4 h-4" />
        </button>
      </div>

      {/* 主体 */}
      <div className="p-4 sm:p-5 space-y-4 max-h-[76dvh] overflow-y-auto text-xs">
        {/* 1. 目标持有天数预设 */}
        <div className="space-y-2">
          <div className="font-semibold text-slate-800">1. 选择目标持有天数</div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            {DAY_PRESETS.map((p) => {
              const active = !useCustomMode && holdingDays === p.days;
              return (
                <button
                  key={p.days}
                  type="button"
                  onClick={() => selectPreset(p.days)}
                  data-testid={`bulk-days-preset-${p.days}`}
                  className={`min-h-[44px] px-3 py-2 rounded-lg border text-left transition-colors cursor-pointer ${
                    active
                      ? 'bg-[#0A1628] text-white border-[#0A1628] shadow-xs'
                      : 'bg-white text-slate-700 border-slate-200 hover:bg-slate-50'
                  }`}
                >
                  <div className="font-semibold text-xs leading-snug">{p.label}</div>
                  <div className={`text-[10.5px] mt-0.5 ${active ? 'text-slate-300' : 'text-slate-400'}`}>
                    {p.sub}
                  </div>
                </button>
              );
            })}
            <button
              type="button"
              onClick={() => setUseCustomMode(true)}
              data-testid="bulk-days-preset-custom"
              className={`sm:col-span-2 min-h-[40px] px-3 py-2 rounded-lg border text-left transition-colors cursor-pointer flex items-center justify-between gap-2 ${
                useCustomMode
                  ? 'bg-blue-50 text-blue-900 border-blue-400 font-semibold'
                  : 'bg-slate-50 text-slate-600 border-slate-200 hover:bg-slate-100'
              }`}
            >
              <span>自定义天数 / 买入日期</span>
              <span className="font-mono text-[11px] tabular-nums">
                当前：{holdingDays} 天（确认日 {confirmDate}）
              </span>
            </button>
          </div>

          <div className="grid grid-cols-2 gap-2.5 pt-1">
            <label className="block">
              <span className="text-[11px] text-slate-500">已持有自然日 (天)</span>
              <NumericInput
                value={holdingDays}
                onChange={handleDaysChange}
                min={0}
                max={36500}
                step="1"
                allowDecimal={false}
                data-testid="bulk-days-numeric-input"
                className="mt-1 w-full h-10 px-2.5 text-sm font-mono rounded-lg border border-slate-300 bg-white text-slate-900"
              />
            </label>
            <label className="block">
              <span className="text-[11px] text-slate-500 flex items-center gap-1">
                <Calendar className="w-3 h-3" />
                <span>份额确认 / 买入日</span>
              </span>
              <input
                type="date"
                value={confirmDate}
                onChange={(e) => handleDateChange(e.target.value)}
                data-testid="bulk-days-date-input"
                className="mt-1 w-full h-10 px-2.5 text-xs font-mono rounded-lg border border-slate-300 bg-white text-slate-900"
              />
            </label>
          </div>
        </div>

        {/* 2. 校准范围 */}
        <div className="space-y-2">
          <div className="font-semibold text-slate-800">2. 选择校准范围</div>
          <div className="space-y-2" role="radiogroup" aria-label="持有天数校准范围">
            <label
              className={`flex items-start gap-2.5 p-3 rounded-lg border cursor-pointer transition-colors ${
                scope === 'under_7d'
                  ? 'bg-blue-50/70 border-blue-400'
                  : 'bg-white border-slate-200 hover:bg-slate-50'
              }`}
            >
              <input
                type="radio"
                name="bulkHoldingScope"
                checked={scope === 'under_7d'}
                onChange={() => setScope('under_7d')}
                data-testid="bulk-scope-under-7d"
                className="mt-0.5 accent-blue-700 shrink-0"
              />
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="font-semibold text-slate-900">仅校准当前未满7天标的</span>
                  <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-emerald-100 text-emerald-800">
                    推荐 · 安全默认
                  </span>
                  {typeof under7dCount === 'number' && (
                    <span className="text-[11px] font-mono text-slate-500">({under7dCount} 只)</span>
                  )}
                </div>
                <p className="text-[11px] text-slate-500 mt-0.5 leading-relaxed">
                  仅修改账本「{targetLedgerName}」中当前显示不足 7 天的基金，绝不覆盖已手动校准的老仓。
                </p>
              </div>
            </label>

            <label
              className={`flex items-start gap-2.5 p-3 rounded-lg border cursor-pointer transition-colors ${
                scope === 'current_ledger'
                  ? 'bg-blue-50/70 border-blue-400'
                  : 'bg-white border-slate-200 hover:bg-slate-50'
              }`}
            >
              <input
                type="radio"
                name="bulkHoldingScope"
                checked={scope === 'current_ledger'}
                onChange={() => setScope('current_ledger')}
                data-testid="bulk-scope-current-ledger"
                className="mt-0.5 accent-blue-700 shrink-0"
              />
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="font-semibold text-slate-900">当前账本全部基金</span>
                  {typeof totalHoldings === 'number' && (
                    <span className="text-[11px] font-mono text-slate-500">({totalHoldings} 只)</span>
                  )}
                </div>
                <p className="text-[11px] text-slate-500 mt-0.5 leading-relaxed">
                  将账本「{targetLedgerName}」内所有持仓统一校准为 {holdingDays} 天。
                </p>
              </div>
            </label>

            <label
              className={`flex items-start gap-2.5 p-3 rounded-lg border cursor-pointer transition-colors ${
                scope === 'all_live'
                  ? 'bg-blue-50/70 border-blue-400'
                  : 'bg-white border-slate-200 hover:bg-slate-50'
              }`}
            >
              <input
                type="radio"
                name="bulkHoldingScope"
                checked={scope === 'all_live'}
                onChange={() => setScope('all_live')}
                data-testid="bulk-scope-all-live"
                className="mt-0.5 accent-blue-700 shrink-0"
              />
              <div className="min-w-0 flex-1 space-y-1.5">
                <div className="font-semibold text-slate-900">全部实盘账本</div>
                <p className="text-[11px] text-slate-500 leading-relaxed">
                  同步校准本机所有非空实盘账本（跳过示例与沙盒账本），每个账本写入前自动冷备。
                </p>
                {scope === 'all_live' && (
                  <label className="inline-flex items-center gap-1.5 text-[11px] text-blue-900 font-medium pt-0.5 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={allLiveOnlyUnder7d}
                      onChange={(e) => setAllLiveOnlyUnder7d(e.target.checked)}
                      className="accent-blue-700"
                    />
                    <span>仅更新各实盘账本中未满 7 天的标的</span>
                  </label>
                )}
              </div>
            </label>
          </div>
        </div>

        {/* 诚实合规提示 */}
        <div className="rounded-lg bg-amber-50/80 border border-amber-200 px-3 py-2.5 flex items-start gap-2 text-[11px] text-amber-950 leading-relaxed">
          <ShieldCheck className="w-4 h-4 text-amber-700 shrink-0 mt-0.5" />
          <span>
            校准仅更新持有天数与免赎状态，绝不改动您的持仓份额、市值与成本；若某只基金确实刚买入不足7天，请在持仓页单独调回真实买入日以免触发1.5%惩罚赎回费。
          </span>
        </div>
      </div>

      {/* 底部操作栏 */}
      <div className="px-4 sm:px-5 py-3 pb-[calc(0.75rem+env(safe-area-inset-bottom,0px))] sm:pb-3 border-t border-slate-200 bg-slate-50 flex items-center justify-end gap-2">
        <button
          type="button"
          onClick={onClose}
          className="h-10 px-4 rounded-lg text-xs font-medium border border-slate-300 bg-white text-slate-700 hover:bg-slate-100 cursor-pointer"
        >
          取消
        </button>
        <button
          type="button"
          disabled={submitting}
          onClick={() => void handleSubmit()}
          data-testid="btn-bulk-days-submit"
          className="h-10 px-5 rounded-lg text-xs font-semibold bg-[#0A1628] text-white hover:bg-slate-800 disabled:opacity-50 inline-flex items-center gap-1.5 cursor-pointer"
        >
          <Check className="w-3.5 h-3.5" />
          <span>{submitting ? '正在校准…' : `确认校准为 ${holdingDays} 天`}</span>
        </button>
      </div>
    </dialog>
  );
}
