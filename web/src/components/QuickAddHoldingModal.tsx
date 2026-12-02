import { useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, Calendar, Check, Info, Plus, Search, X } from 'lucide-react';
import { api, type HoldingRow } from '../api/client';
import { useWorkbench } from '../context/WorkbenchContext';
import { NumericInput } from './NumericInput';

interface QuickAddHoldingModalProps {
  open: boolean;
  onClose: () => void;
  existingHoldings: HoldingRow[];
}

interface SearchHit {
  code: string;
  name: string;
  asset_type?: string;
  sector?: string;
}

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
  if (!m) return 30;
  const target = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  return Math.max(0, Math.round((today.getTime() - target.getTime()) / 86400000));
}

function inferClassFromName(name: string): 'A' | 'C' {
  const up = name.trim().toUpperCase();
  return up.endsWith('C') || up.includes('C类') || up.includes('(C)') || up.includes('（C）') ? 'C' : 'A';
}

function describeFeeHint(days: number, shareClass: 'A' | 'C'): { text: string; tone: 'danger' | 'warn' | 'ok' } {
  if (days < 7) {
    return {
      text: `未满7个自然日：按证监会规定赎回将收 1.5% 惩罚费（全额计入基金财产），建议至少持有满7天`,
      tone: 'danger',
    };
  }
  if (shareClass === 'C') {
    if (days >= 30) {
      return { text: `C类份额已满30个自然日：主流规则免赎回费（以基金合同为准）`, tone: 'ok' };
    }
    return {
      text: `C类份额已过7天罚息期；再持约 ${Math.max(1, 30 - days)} 天满30天主流免赎`,
      tone: 'warn',
    };
  }
  if (days >= 365) {
    return { text: `A类份额已满1年：进入低费/免赎区间（部分产品满2年免赎）`, tone: 'ok' };
  }
  if (days >= 180) {
    return { text: `A类份额满半年：常见赎回费约 0.25%`, tone: 'ok' };
  }
  return { text: `A类份额已过7天罚息期：常规赎回费约 0.50%~0.75%`, tone: 'warn' };
}

export function QuickAddHoldingModal({ open, onClose, existingHoldings }: QuickAddHoldingModalProps) {
  const { activeLedgerId, notifyDataMutated, pushToast } = useWorkbench();
  const dialogRef = useRef<HTMLDialogElement | null>(null);

  const [query, setQuery] = useState('');
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [searching, setSearching] = useState(false);

  const [selectedCode, setSelectedCode] = useState('');
  const [selectedName, setSelectedName] = useState('');
  const [navLoading, setNavLoading] = useState(false);

  const [writeMode, setWriteMode] = useState<'append' | 'overwrite'>('append');
  const [inputMode, setInputMode] = useState<'amount' | 'shares'>('amount');

  const [marketValue, setMarketValue] = useState<number>(1000);
  const [floatingPnl, setFloatingPnl] = useState<number>(0);
  const [shares, setShares] = useState<number>(1000);
  const [costPrice, setCostPrice] = useState<number>(1.0);
  const [currentNav, setCurrentNav] = useState<number>(1.0);

  const [holdingDays, setHoldingDays] = useState<number>(30);
  const [confirmDate, setConfirmDate] = useState<string>(() => isoDateDaysAgo(30));
  const [submitting, setSubmitting] = useState(false);

  const existingMatch = useMemo(() => {
    const c = selectedCode.trim().padStart(6, '0');
    if (!/^\d{6}$/.test(c)) return null;
    return existingHoldings.find((h) => h.fund_code === c) || null;
  }, [existingHoldings, selectedCode]);

  useEffect(() => {
    const dlg = dialogRef.current;
    if (!dlg) return;
    if (open) {
      if (!dlg.open) dlg.showModal();
      setQuery('');
      setHits([]);
      setSelectedCode('');
      setSelectedName('');
      setInputMode('amount');
      setWriteMode('append');
      setMarketValue(1000);
      setFloatingPnl(0);
      setShares(1000);
      setCostPrice(1.0);
      setCurrentNav(1.0);
      setHoldingDays(30);
      setConfirmDate(isoDateDaysAgo(30));
    } else if (dlg.open) {
      dlg.close();
    }
  }, [open]);

  // 防抖检索基金名称/拼音/代码
  useEffect(() => {
    if (!open) return;
    const q = query.trim();
    if (!q) {
      setHits([]);
      return;
    }
    const timer = window.setTimeout(async () => {
      setSearching(true);
      try {
        const res = await api.searchFunds(q, 10);
        setHits(res.items || []);
      } catch {
        setHits([]);
      } finally {
        setSearching(false);
      }
    }, 220);
    return () => window.clearTimeout(timer);
  }, [open, query]);

  const selectFund = async (code: string, name?: string) => {
    const c6 = code.trim().padStart(6, '0');
    setSelectedCode(c6);
    setSelectedName(name || c6);
    setHits([]);

    const exist = existingHoldings.find((h) => h.fund_code === c6);
    if (exist) {
      setWriteMode('append');
      setCurrentNav(Number(exist.current_nav || 1.0));
      setCostPrice(Number(exist.cost_price || exist.current_nav || 1.0));
      setHoldingDays(0);
      setConfirmDate(isoDateDaysAgo(0));
    } else {
      setWriteMode('overwrite');
      setHoldingDays(30);
      setConfirmDate(isoDateDaysAgo(30));
    }

    setNavLoading(true);
    try {
      const detail = await api.getFundDetail(c6);
      const navVal = Number(detail.latest_nav || 0);
      if (detail.fund_name && !detail.fund_name.startsWith('基金 ')) {
        setSelectedName(detail.fund_name);
      }
      if (navVal > 0.0001) {
        const rounded = Number(navVal.toFixed(4));
        setCurrentNav(rounded);
        if (!exist) {
          setCostPrice(rounded);
          setShares(Number((marketValue / rounded).toFixed(2)));
        }
      }
    } catch {
      // 离线或冷门基金允许保留手填净值
    } finally {
      setNavLoading(false);
    }
  };

  const handleModeSwitchOnDuplicate = (nextMode: 'append' | 'overwrite') => {
    setWriteMode(nextMode);
    if (!existingMatch) return;
    if (nextMode === 'overwrite') {
      setMarketValue(Number(existingMatch.market_value.toFixed(2)));
      setFloatingPnl(Number((existingMatch.floating_pnl || 0).toFixed(2)));
      setShares(Number(existingMatch.shares.toFixed(4)));
      setCostPrice(Number(existingMatch.cost_price.toFixed(4)));
      setCurrentNav(Number(existingMatch.current_nav.toFixed(4)));
      const d = Number(existingMatch.holding_days ?? 30);
      setHoldingDays(d);
      setConfirmDate(existingMatch.first_buy_date || isoDateDaysAgo(d));
    } else {
      setMarketValue(1000);
      setFloatingPnl(0);
      setHoldingDays(0);
      setConfirmDate(isoDateDaysAgo(0));
    }
  };

  const applyQuickDays = (days: number) => {
    setHoldingDays(days);
    setConfirmDate(isoDateDaysAgo(days));
  };

  const shareClass = inferClassFromName(selectedName || selectedCode);
  const feeHint = describeFeeHint(holdingDays, shareClass);

  const computedPreview = useMemo(() => {
    const nav = Math.max(0.0001, Number(currentNav || 1.0));
    if (inputMode === 'amount') {
      const mv = Math.max(0, Number(marketValue || 0));
      const pnl = Number(floatingPnl || 0);
      const sh = mv / nav;
      const costBasis = Math.max(0.01, mv - pnl);
      const cp = sh > 0 ? costBasis / sh : nav;
      return {
        shares: sh,
        costPrice: cp,
        marketValue: mv,
        floatingPnl: pnl,
      };
    }
    const sh = Math.max(0, Number(shares || 0));
    const cp = Math.max(0.0001, Number(costPrice || nav));
    const mv = sh * nav;
    const pnl = mv - sh * cp;
    return {
      shares: sh,
      costPrice: cp,
      marketValue: mv,
      floatingPnl: pnl,
    };
  }, [costPrice, currentNav, floatingPnl, inputMode, marketValue, shares]);

  const handleSubmit = async () => {
    const rawCode = selectedCode.trim() || query.trim();
    const c6 = /^\d{6}$/.test(rawCode) ? rawCode : '';
    if (!c6) {
      pushToast('请先搜索选择基金，或输入 6 位基金代码', 'warning');
      return;
    }
    if (inputMode === 'amount' && marketValue <= 0) {
      pushToast('持有金额必须大于 0', 'warning');
      return;
    }
    if (inputMode === 'shares' && shares <= 0) {
      pushToast('持有份额必须大于 0', 'warning');
      return;
    }
    setSubmitting(true);
    try {
      const effectiveMode: 'append' | 'overwrite' = existingMatch ? writeMode : 'overwrite';
      const payload =
        inputMode === 'amount'
          ? {
              fund_code: c6,
              fund_name: selectedName || c6,
              mode: effectiveMode,
              input_mode: 'amount' as const,
              market_value: Number(marketValue.toFixed(2)),
              floating_pnl: Number(floatingPnl.toFixed(2)),
              current_nav: Math.max(0.0001, Number(currentNav || 1.0)),
              holding_days: Math.max(0, Math.round(holdingDays)),
              confirm_date: confirmDate,
            }
          : {
              fund_code: c6,
              fund_name: selectedName || c6,
              mode: effectiveMode,
              input_mode: 'shares' as const,
              shares: Number(shares.toFixed(4)),
              cost_price: Math.max(0.0001, Number(costPrice || 1.0)),
              current_nav: Math.max(0.0001, Number(currentNav || costPrice || 1.0)),
              holding_days: Math.max(0, Math.round(holdingDays)),
              confirm_date: confirmDate,
            };

      const res = await api.reconcileManual([payload], activeLedgerId);
      const actionLabel = existingMatch
        ? effectiveMode === 'append'
          ? `已追加买入 ${selectedName || c6}（新 FIFO 批次，持有 ${holdingDays} 天）`
          : `已覆盖校准 ${selectedName || c6}`
        : `已新增持仓 ${selectedName || c6}（${c6}）`;
      await notifyDataMutated(actionLabel, res.undo_snapshot_id);
      onClose();
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '保存持仓失败', 'error');
    } finally {
      setSubmitting(false);
    }
  };

  if (!open) return null;

  return (
    <dialog
      ref={dialogRef}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      onClick={(e) => {
        if (e.target === dialogRef.current) onClose();
      }}
      data-testid="quick-add-holding-modal"
      className="mobile-bottom-sheet w-full sm:w-[540px] max-w-full sm:max-w-[96vw] rounded-t-2xl sm:rounded-2xl p-0 border border-slate-200 shadow-2xl bg-white overflow-hidden"
    >
      {/* 顶栏 */}
      <div className="bg-[#0A1628] text-white px-4 sm:px-5 py-3.5 flex items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold flex items-center gap-1.5">
            <Plus className="w-4 h-4 text-amber-400" />
            <span>快捷新增 / 追加持仓</span>
          </h2>
          <p className="text-[11px] text-slate-400 mt-0.5">
            搜基金名称/代码自动带净值 · 支持按金额或份额双模录入 · 自动冷备可撤销
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="关闭新增持仓弹窗"
          className="w-9 h-9 rounded-lg hover:bg-white/10 flex items-center justify-center text-slate-300 cursor-pointer shrink-0"
        >
          <X className="w-4 h-4" />
        </button>
      </div>

      {/* 主体 */}
      <div className="p-4 sm:p-5 space-y-4 max-h-[78dvh] overflow-y-auto">
        {/* 1. 基金搜索/选择 */}
        <div className="space-y-1.5">
          <label className="text-xs font-semibold text-slate-700 block">
            1. 搜索基金名称、拼音或 6 位代码
          </label>
          <div className="relative">
            <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={query}
              onChange={(e) => {
                const v = e.target.value;
                setQuery(v);
                if (/^\d{6}$/.test(v.trim())) {
                  void selectFund(v.trim());
                }
              }}
              placeholder="例：沪深300 / 科创50 / 红利低波 / 011613"
              data-testid="quick-add-search-input"
              className="w-full h-10 pl-9 pr-3 text-sm rounded-lg border border-slate-300 focus:outline-none focus:border-blue-500"
            />
          </div>

          {searching && <div className="text-[11px] text-slate-400 px-1">正在检索全市场基金…</div>}

          {hits.length > 0 && (
            <div className="border border-slate-200 rounded-lg divide-y divide-slate-100 max-h-44 overflow-y-auto bg-white shadow-sm">
              {hits.map((h) => {
                const already = existingHoldings.some((x) => x.fund_code === h.code);
                return (
                  <button
                    key={h.code}
                    type="button"
                    onClick={() => void selectFund(h.code, h.name)}
                    className="w-full px-3 py-2 text-left hover:bg-blue-50 flex items-center justify-between gap-2 text-xs cursor-pointer"
                  >
                    <div className="min-w-0">
                      <div className="font-medium text-slate-800 truncate">{h.name}</div>
                      <div className="text-[11px] text-slate-500 font-mono">
                        {h.code}
                        {h.sector ? ` · ${h.sector}` : ''}
                      </div>
                    </div>
                    {already && (
                      <span className="text-[10px] px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 shrink-0 font-medium">
                        已持有
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
          )}

          {selectedCode && (
            <div className="flex items-center justify-between gap-2 px-3 py-2 rounded-lg bg-slate-50 border border-slate-200 text-xs">
              <div className="min-w-0">
                <span className="font-semibold text-slate-900">{selectedName}</span>
                <span className="ml-1.5 font-mono text-slate-500">{selectedCode}</span>
                <span className="ml-1.5 px-1.5 py-0.5 rounded text-[10px] bg-blue-100 text-blue-800 font-medium">
                  {shareClass}类
                </span>
              </div>
              <div className="text-[11px] text-slate-500 shrink-0">
                {navLoading ? '获取净值…' : `参考净值 ${currentNav.toFixed(4)}`}
              </div>
            </div>
          )}
        </div>

        {/* 若账本已持有同代码基金：防误覆盖智能切换 */}
        {existingMatch && (
          <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 space-y-2">
            <div className="flex items-start gap-2 text-xs text-amber-900">
              <AlertTriangle className="w-4 h-4 text-amber-600 shrink-0 mt-0.5" />
              <div>
                <div className="font-semibold">
                  当前账本已持有该基金（¥{existingMatch.market_value.toLocaleString('zh-CN')} · 已持 {existingMatch.holding_days} 天）
                </div>
                <div className="text-[11px] text-amber-800 mt-0.5">
                  请选择「追加买入」保留老份额免罚期，或「覆盖校准」按最新总持仓更新：
                </div>
              </div>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <button
                type="button"
                onClick={() => handleModeSwitchOnDuplicate('append')}
                className={`min-h-[38px] px-2.5 py-1.5 rounded-lg text-xs font-medium border cursor-pointer ${
                  writeMode === 'append'
                    ? 'bg-amber-600 text-white border-amber-600'
                    : 'bg-white text-slate-700 border-amber-200'
                }`}
              >
                追加买入（FIFO 新批次）
              </button>
              <button
                type="button"
                onClick={() => handleModeSwitchOnDuplicate('overwrite')}
                className={`min-h-[38px] px-2.5 py-1.5 rounded-lg text-xs font-medium border cursor-pointer ${
                  writeMode === 'overwrite'
                    ? 'bg-[#0A1628] text-white border-[#0A1628]'
                    : 'bg-white text-slate-700 border-amber-200'
                }`}
              >
                覆盖校准（更新总额）
              </button>
            </div>
          </div>
        )}

        {/* 2. 双模输入：按金额+盈亏 vs 按份额+成本 */}
        <div className="space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold text-slate-700">2. 录入方式</span>
            <div className="inline-flex rounded-lg bg-slate-100 p-0.5 text-xs">
              <button
                type="button"
                onClick={() => setInputMode('amount')}
                className={`px-2.5 py-1 rounded-md font-medium cursor-pointer ${
                  inputMode === 'amount' ? 'bg-white text-slate-900 shadow-xs' : 'text-slate-600'
                }`}
              >
                按金额 + 盈亏（推荐）
              </button>
              <button
                type="button"
                onClick={() => setInputMode('shares')}
                className={`px-2.5 py-1 rounded-md font-medium cursor-pointer ${
                  inputMode === 'shares' ? 'bg-white text-slate-900 shadow-xs' : 'text-slate-600'
                }`}
              >
                按份额 + 成本净值
              </button>
            </div>
          </div>

          {inputMode === 'amount' ? (
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
              <label className="block">
                <span className="text-[11px] text-slate-500">
                  {existingMatch && writeMode === 'append' ? '本次买入金额 (¥) *' : '持有金额 (¥) *'}
                </span>
                <NumericInput
                  value={marketValue}
                  onChange={setMarketValue}
                  min={0}
                  step="100"
                  placeholder="例：5000"
                  data-testid="quick-add-amount-input"
                  className="mt-1 w-full h-10 px-2.5 text-sm font-mono rounded-lg border border-slate-300"
                />
              </label>
              <label className="block">
                <span className="text-[11px] text-slate-500">持仓收益/盈亏 (¥，选填)</span>
                <NumericInput
                  value={floatingPnl}
                  onChange={setFloatingPnl}
                  step="10"
                  placeholder="盈利填正，亏损填负"
                  className="mt-1 w-full h-10 px-2.5 text-sm font-mono rounded-lg border border-slate-300"
                />
              </label>
              <label className="block">
                <span className="text-[11px] text-slate-500">当前参考净值</span>
                <NumericInput
                  value={currentNav}
                  onChange={setCurrentNav}
                  min={0.0001}
                  step="0.0001"
                  className="mt-1 w-full h-10 px-2.5 text-sm font-mono rounded-lg border border-slate-300"
                />
              </label>
            </div>
          ) : (
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
              <label className="block">
                <span className="text-[11px] text-slate-500">持有份额 *</span>
                <NumericInput
                  value={shares}
                  onChange={setShares}
                  min={0}
                  step="10"
                  placeholder="例：2500"
                  className="mt-1 w-full h-10 px-2.5 text-sm font-mono rounded-lg border border-slate-300"
                />
              </label>
              <label className="block">
                <span className="text-[11px] text-slate-500">持仓成本净值 *</span>
                <NumericInput
                  value={costPrice}
                  onChange={setCostPrice}
                  min={0.0001}
                  step="0.0001"
                  className="mt-1 w-full h-10 px-2.5 text-sm font-mono rounded-lg border border-slate-300"
                />
              </label>
              <label className="block">
                <span className="text-[11px] text-slate-500">当前参考净值</span>
                <NumericInput
                  value={currentNav}
                  onChange={setCurrentNav}
                  min={0.0001}
                  step="0.0001"
                  className="mt-1 w-full h-10 px-2.5 text-sm font-mono rounded-lg border border-slate-300"
                />
              </label>
            </div>
          )}

          <div className="text-[11px] text-slate-500 bg-slate-50 border border-slate-200/80 rounded-lg px-3 py-1.5 flex flex-wrap gap-x-4 gap-y-1 font-mono">
            <span>折算份额：{computedPreview.shares.toFixed(2)} 份</span>
            <span>成本净值：{computedPreview.costPrice.toFixed(4)}</span>
            <span>
              参考市值：¥{computedPreview.marketValue.toLocaleString('zh-CN', { maximumFractionDigits: 2 })}
            </span>
          </div>
        </div>

        {/* 3. 持有天数 / 份额确认日 */}
        <div className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold text-slate-700">
              3. 持有天数 / 份额确认日（证监会自然日规范）
            </span>
          </div>

          <div className="flex flex-wrap gap-1.5">
            {[
              { label: '刚买 (1天)', days: 1 },
              { label: '满7天 (10天)', days: 10 },
              { label: '满30天 (35天)', days: 35 },
              { label: '满1年 (370天)', days: 370 },
            ].map((chip) => (
              <button
                key={chip.days}
                type="button"
                onClick={() => applyQuickDays(chip.days)}
                className={`px-2.5 py-1.5 rounded-lg text-xs border cursor-pointer transition-colors ${
                  holdingDays === chip.days
                    ? 'bg-blue-600 text-white border-blue-600 font-medium'
                    : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-50'
                }`}
              >
                {chip.label}
              </button>
            ))}
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            <label className="block">
              <span className="text-[11px] text-slate-500">已持有自然日 (天)</span>
              <NumericInput
                value={holdingDays}
                onChange={(val) => {
                  const d = Math.max(0, Math.round(val));
                  setHoldingDays(d);
                  setConfirmDate(isoDateDaysAgo(d));
                }}
                min={0}
                step="1"
                data-testid="quick-add-days-input"
                className="mt-1 w-full h-10 px-2.5 text-sm font-mono rounded-lg border border-slate-300"
              />
            </label>
            <label className="block">
              <span className="text-[11px] text-slate-500 flex items-center gap-1">
                <Calendar className="w-3 h-3" />
                <span>份额确认日（通常 T+1）</span>
              </span>
              <input
                type="date"
                value={confirmDate}
                onChange={(e) => {
                  setConfirmDate(e.target.value);
                  setHoldingDays(daysBetweenIsoAndToday(e.target.value));
                }}
                className="mt-1 w-full h-10 px-2.5 text-xs font-mono rounded-lg border border-slate-300"
              />
            </label>
          </div>

          <div
            className={`text-[11px] rounded-lg px-3 py-2 flex items-start gap-1.5 border ${
              feeHint.tone === 'danger'
                ? 'bg-red-50 text-red-700 border-red-200'
                : feeHint.tone === 'warn'
                ? 'bg-amber-50 text-amber-800 border-amber-200'
                : 'bg-emerald-50 text-emerald-800 border-emerald-200'
            }`}
          >
            <Info className="w-3.5 h-3.5 shrink-0 mt-0.5" />
            <span>{feeHint.text}</span>
          </div>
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
          data-testid="btn-quick-add-submit"
          className="h-10 px-5 rounded-lg text-xs font-semibold bg-[#0A1628] text-white hover:bg-slate-800 disabled:opacity-50 inline-flex items-center gap-1.5 cursor-pointer"
        >
          <Check className="w-3.5 h-3.5" />
          <span>{submitting ? '保存中…' : existingMatch && writeMode === 'append' ? '确认追加买入' : '确认写入账本'}</span>
        </button>
      </div>
    </dialog>
  );
}
