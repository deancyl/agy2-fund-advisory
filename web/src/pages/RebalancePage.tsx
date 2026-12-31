import { useEffect, useMemo, useState } from 'react';
import { Copy, Check, RefreshCw, ChevronDown, ChevronRight, CalendarClock, Coins, Calculator, Clock, ShieldCheck, Share2, Lock, HeartHandshake, Compass } from 'lucide-react';
import { api, type CutoffQuickBriefResponse, type DividendAdviceResponse, type RebalanceItem, type RebalanceResponse } from '../api/client';
import { useWorkbench } from '../context/WorkbenchContext';
import { HumanisticQuote } from '../components/HumanisticQuote';
import { AccountDiagnosisCard } from '../components/AccountDiagnosisCard';
import { isHumanisticCareEnabled, subscribeHumanisticCare } from '../utils/humanisticCare';
import { NumericInput } from '../components/NumericInput';
import { BulkHoldingDaysModal } from '../components/BulkHoldingDaysModal';
import { shareTextNativeOrCopy, triggerNativeHaptic } from '../utils/androidNative';

export function RebalancePage() {
  const {
    activeLedgerId,
    currentLedger,
    refreshTick,
    targetReturnPct,
    horizonMonths,
    setGoal,
    setActiveTab,
    solvedContext,
    openDataCenter,
    openInspector,
    notifyDataMutated,
    pushToast,
  } = useWorkbench();

  const [data, setData] = useState<RebalanceResponse | null>(null);
  const [cutoffBrief, setCutoffBrief] = useState<CutoffQuickBriefResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [targetSource, setTargetSource] = useState<'ledger_smooth' | 'full_market_solved'>('ledger_smooth');
  const [checkedSet, setCheckedSet] = useState<Set<string>>(new Set());
  const [saveStatus, setSaveStatus] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle');
  const [lastSavedTime, setLastSavedTime] = useState('');
  const [copied, setCopied] = useState(false);
  const [showHold, setShowHold] = useState(false);
  const [showTails, setShowTails] = useState(false);
  const [careEnabled, setCareEnabled] = useState<boolean>(() => isHumanisticCareEnabled());

  useEffect(() => subscribeHumanisticCare(setCareEnabled), []);
  const [bulkDaysOpen, setBulkDaysOpen] = useState(false);
  const [quickCalibrating, setQuickCalibrating] = useState(false);

  // 增量定投（DCA）
  const [dcaAmount, setDcaAmount] = useState(3000);
  const [dcaSummary, setDcaSummary] = useState('');
  const [dcaLoading, setDcaLoading] = useState(false);
  const [dcaItems, setDcaItems] = useState<Array<{ fund_code: string; fund_name: string; amount: number; weight_pct?: number; reason?: string }>>([]);
  const [divAdvice, setDivAdvice] = useState<DividendAdviceResponse | null>(null);

  // A/C 类份额费率精算器（从原 ProAnalysisDrawer 正式归位至调仓执行台）
  const [acAmount, setAcAmount] = useState(50000);
  const [acDays, setAcDays] = useState(180);
  const [acSubFee, setAcSubFee] = useState(0.15);
  const [acSalesFee, setAcSalesFee] = useState(0.4);

  const effTier = solvedContext.riskLevel || 'C3';
  const effModel = solvedContext.modelId || 'all_weather';
  const effFundCount = solvedContext.fundCount || 6;
  const effUniverse = solvedContext.universeMode || 'index_only';
  const exKey = (solvedContext.excludeCodes || []).join(',');
  const inKey = (solvedContext.includeCodes || []).join(',');

  useEffect(() => {
    if (!activeLedgerId) return;
    let alive = true;
    setLoading(true);
    Promise.all([
      api.getRebalance(activeLedgerId, targetReturnPct, horizonMonths, {
        tier: effTier,
        targetSource,
        model: effModel,
        fundCount: effFundCount,
        universeMode: effUniverse,
        excludeCodes: exKey ? exKey.split(',') : undefined,
        includeCodes: inKey ? inKey.split(',') : undefined,
      }),
      api.getCheckin(),
      api.getDividendAdvice(activeLedgerId).catch(() => null),
      api.getCutoffBrief(activeLedgerId, targetReturnPct).catch(() => null),
    ])
      .then(([reb, chk, divRes, briefRes]) => {
        if (!alive) return;
        setData(reb);
        if (divRes) setDivAdvice(divRes);
        if (briefRes) setCutoffBrief(briefRes);
        const codes = new Set<string>();
        const rawMap = chk?.checked_codes || {};
        for (const [k, v] of Object.entries(rawMap)) {
          if (v === true || (typeof v === 'object' && v !== null && v.checked !== false)) {
            codes.add(k);
          }
        }
        setCheckedSet(codes);
      })
      .catch(() => {})
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [activeLedgerId, refreshTick, targetReturnPct, horizonMonths, effTier, targetSource, effModel, effFundCount, effUniverse, exKey, inKey]);

  useEffect(() => {
    if (!activeLedgerId) return;
    let alive = true;
    const t = setTimeout(() => {
      setDcaLoading(true);
      api
        .planCashflow(Math.max(500, dcaAmount || 3000), activeLedgerId)
        .then((res) => {
          if (!alive) return;
          const raw = (res.dca_plan || {}) as Record<string, unknown>;
          setDcaSummary(String(raw.summary_text || raw.advice_summary || ''));
          const list = (raw.allocations || raw.monthly_allocations || raw.items || []) as Array<Record<string, unknown>>;
          setDcaItems(
            list.slice(0, 6).map((x) => {
              const code = String(x.fund_code || x['基金代码'] || x.code || '');
              const name = String(x.fund_name || x['基金名称'] || x.name || code);
              const amt = Number(x.monthly_amount ?? x['每月定投金额(元)'] ?? x.amount ?? x.suggested_amount ?? x.buy_amount ?? 0);
              const pctRaw = x.target_weight_pct ?? x['目标配置占比'] ?? x.weight_pct;
              const pct = pctRaw !== undefined ? Number(String(pctRaw).replace('%', '')) : undefined;
              return {
                fund_code: code,
                fund_name: name,
                amount: amt,
                weight_pct: Number.isFinite(pct) ? pct : undefined,
                reason: String(x.reason || x.note || '优先补齐低配核心底仓'),
              };
            })
          );
        })
        .catch(() => {})
        .finally(() => {
          if (alive) setDcaLoading(false);
        });
    }, 180);
    return () => {
      alive = false;
      clearTimeout(t);
    };
  }, [dcaAmount, activeLedgerId, refreshTick]);

  const actionableList = useMemo(() => {
    if (!data) return [];
    const out: Array<{ group: string; item: RebalanceItem; code: string; name: string; amount: number }> = [];
    const pushGroup = (gName: string, items: RebalanceItem[]) => {
      for (const it of items || []) {
        const code = String(it.fund_code || it.code || '');
        const name = String(it.fund_name || it.name || code);
        const amt = Number(it.diff_amount ?? it.amount ?? 0);
        out.push({ group: gName, item: it, code, name, amount: amt });
      }
    };
    pushGroup('清理尾仓', data.tail_sweep?.items || []);
    pushGroup('C转A省费', data.c_replace?.items || []);
    pushGroup('核心调仓', data.core_trades?.items || []);
    // 严格按先卖后买排序（卖出/转出优先，再执行买入），与 cheat_sheet_text 保持一致
    out.sort((a, b) => {
      const aBuy = a.amount > 0 ? 1 : 0;
      const bBuy = b.amount > 0 ? 1 : 0;
      if (aBuy !== bBuy) return aBuy - bBuy;
      return Math.abs(b.amount) - Math.abs(a.amount);
    });
    return out;
  }, [data]);

  const toggleCheck = async (code: string, amount: number) => {
    const prev = new Set(checkedSet);
    const next = new Set(checkedSet);
    const nextChecked = !next.has(code);
    if (nextChecked) next.add(code);
    else next.delete(code);
    setCheckedSet(next);
    setSaveStatus('saving');
    try {
      const action = amount > 0 ? 'BUY' : 'SELL';
      await api.saveCheckinItem(code, action, Math.abs(amount), nextChecked);
      const nowStr = new Date().toLocaleTimeString('zh-CN', { hour12: false });
      setLastSavedTime(nowStr);
      setSaveStatus('saved');
      pushToast(nextChecked ? `已勾选 ${code} 并保存至本机（${nowStr}）` : `已取消勾选 ${code}`, 'success');
    } catch (e) {
      setCheckedSet(prev);
      setSaveStatus('error');
      pushToast(e instanceof Error ? `保存失败：${e.message}` : '保存勾选状态失败', 'error');
    }
  };

  const handleCopy = async () => {
    const text = data?.cheat_sheet_text || '今日无需买卖操作。';
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      pushToast('已复制调仓参考清单到剪贴板', 'success');
      setTimeout(() => setCopied(false), 2000);
    } catch {
      pushToast('复制失败，请手动选中复制', 'warning');
    }
  };

  const handleQuickCalibrateOneYear = async () => {
    if (!activeLedgerId || quickCalibrating) return;
    setQuickCalibrating(true);
    try {
      const res = await api.bulkUpdateHoldingDays({
        ledger_id: activeLedgerId,
        apply_all_live: false,
        only_under_days: 7,
        holding_days: 365,
      });
      if (res.updated_count > 0) {
        await notifyDataMutated(
          `已将 ${res.updated_count} 只未满7天标的校准为 365 天，正在重新测算调仓建议`
        );
      } else {
        pushToast('当前账本暂无未满7天待校准持仓', 'default');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '校准持有天数失败', 'error');
    } finally {
      setQuickCalibrating(false);
    }
  };

  if (loading) {
    return (
      <div className="inst-panel rounded-lg p-10 text-center text-xs text-slate-400 space-y-2.5">
        <div>正在测算调仓参考方案...</div>
        <HumanisticQuote context="loading" compact />
      </div>
    );
  }

  if (data?.is_empty || (currentLedger && currentLedger.holding_count === 0)) {
    return (
      <div className="inst-panel rounded-lg p-8 sm:p-10 text-center space-y-4 fade-in" data-testid="rebalance-empty-state">
        <div className="space-y-1.5 max-w-md mx-auto">
          <h2 className="text-sm font-bold text-slate-900">
            当前账本「{currentLedger?.name || activeLedgerId}」暂无实盘持仓
          </h2>
          <p className="text-xs text-slate-500 leading-relaxed">
            调仓执行台需要基于您当前的真实持仓测算偏差、清理碎片尾仓与 C 转 A 省费。请先导入已有持仓，或直接前往量化实验室生成新资金配置蓝图。
          </p>
        </div>
        <div className="flex flex-wrap items-center justify-center gap-2.5">
          <button
            type="button"
            onClick={() => openDataCenter('import')}
            className="h-8 px-4 rounded-md text-xs font-semibold bg-[#0A1628] text-white hover:bg-slate-800 cursor-pointer"
          >
            导入实盘持仓（文本 / 截图 OCR）
          </button>
          <button
            type="button"
            onClick={() => setActiveTab('quant_lab')}
            className="h-8 px-4 rounded-md text-xs font-semibold bg-white border border-slate-300 text-slate-700 hover:bg-slate-50 cursor-pointer"
          >
            前往量化实验室建仓
          </button>
        </div>
      </div>
    );
  }

  const tailCount = data?.tail_sweep?.count || 0;
  const tailCash = data?.tail_sweep?.recovered_cash || 0;
  const cCount = data?.c_replace?.count || 0;
  const coreCount = data?.core_trades?.count || 0;
  const holdCount = data?.buffer_hold?.count || 0;
  const doneCount = actionableList.filter((x) => checkedSet.has(x.code)).length;
  const ageAdvisory = data?.holding_age_advisory || null;
  const showAgeAdvisory = Boolean(ageAdvisory && ageAdvisory.under_7d_count > 0);
  const isStrongAgeLock = Boolean(
    ageAdvisory &&
      (ageAdvisory.all_under_7d_placeholder ||
        ageAdvisory.blocked_sell_count > 0 ||
        actionableList.length === 0)
  );

  const breakEvenDays = acSalesFee > 0 ? Math.round((acSubFee / acSalesFee) * 365) : 365;
  const costA = (acAmount * acSubFee) / 100;
  const costC = (acAmount * (acSalesFee / 100) * acDays) / 365;
  const recommendA = acDays >= breakEvenDays;

  return (
    <div className="space-y-4 fade-in" data-testid="rebalance-page">
      {/* 0. 14:30 尾盘实盘速决条（单行极简，复用 TradingClock 15:00 申赎生死线 + Top 3 动作） */}
      {cutoffBrief && (
        <section
          data-testid="cutoff-quick-brief-bar"
          className={`inst-panel rounded-xl px-4 py-3 border-l-4 flex flex-col lg:flex-row lg:items-center justify-between gap-3 text-xs ${
            cutoffBrief.is_golden_window
              ? 'border-l-amber-500 bg-amber-50/40'
              : cutoffBrief.is_after_market || !cutoffBrief.is_trade_day
              ? 'border-l-slate-400'
              : 'border-l-blue-600'
          }`}
        >
          <div className="flex flex-wrap items-center gap-2.5 min-w-0">
            <span
              className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-[11px] font-bold shrink-0 ${
                cutoffBrief.is_golden_window
                  ? 'bg-amber-500 text-[#0B192C]'
                  : cutoffBrief.is_after_market || !cutoffBrief.is_trade_day
                  ? 'bg-slate-800 text-white'
                  : 'bg-[#0B192C] text-white'
              }`}
            >
              <Clock className="w-3.5 h-3.5" />
              <span>{cutoffBrief.window_label}</span>
              {cutoffBrief.countdown_str && cutoffBrief.countdown_str !== '00:00' && cutoffBrief.countdown_str !== '--:--' && (
                <span className="font-mono ml-1 opacity-90">距15:00 {cutoffBrief.countdown_str}</span>
              )}
            </span>
            <span className="text-slate-700 leading-snug">
              生效成交日 <strong className="font-mono text-slate-900">{cutoffBrief.effective_trade_date}</strong> · {cutoffBrief.message}
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-1.5 shrink-0">
            {cutoffBrief.priority_actions.length === 0 ? (
              <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-emerald-50 border border-emerald-200 text-emerald-800 text-[11px] font-semibold">
                <ShieldCheck className="w-3.5 h-3.5" />
                今日无紧急动作，安心持有
              </span>
            ) : (
              cutoffBrief.priority_actions.map((act, idx) => (
                <button
                  key={`${act.tag}-${idx}`}
                  type="button"
                  onClick={() => act.fund_code && openInspector(act.fund_code)}
                  title={act.summary}
                  className={`px-2 py-1 rounded-md text-[11px] font-semibold border cursor-pointer transition-colors ${
                    act.tone === 'profit_lock'
                      ? 'bg-amber-50 border-amber-300 text-amber-900 hover:bg-amber-100'
                      : act.tone === 'buy'
                      ? 'bg-red-50 border-red-200 text-[#C81E1E] hover:bg-red-100'
                      : act.tone === 'sell'
                      ? 'bg-emerald-50 border-emerald-200 text-[#047857] hover:bg-emerald-100'
                      : 'bg-blue-50 border-blue-200 text-blue-800 hover:bg-blue-100'
                  }`}
                >
                  {act.tag}：{act.fund_name}
                </button>
              ))
            )}
          </div>
        </section>
      )}

      {/* 1. 顶部目标基准切换 + 一键复制 + 次日同步 */}
      {data?.funding_summary && (data.funding_summary.funding_gap > 1 || !data.funding_summary.funding_balanced) && (
        <div
          data-testid="rebalance-funding-gap-banner"
          className="rounded-xl border border-amber-300 bg-amber-50 px-4 py-2.5 text-xs text-amber-900"
        >
          <span className="font-bold">资金闭环保护已生效：</span>
          当前可用现金 + 可执行卖出回笼仅 ¥{data.funding_summary.available_funding_pool.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
          ，理想买入 ¥{data.funding_summary.ideal_buy_amount.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
          ，资金缺口 ¥{data.funding_summary.funding_gap.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
          ，已自动暂缓/裁剪无源买单（请先确认老仓持有天数、补充现金或待解锁后再执行）。
        </div>
      )}

      {(() => {
        const gc = data?.goal_comparison;
        const gcVerdict: 'improved' | 'maintenance_only' | 'risk_tradeoff' | 'degraded' | 'neutral' | null = gc
          ? (gc.verdict ?? (
              gc.utility_gate?.triggered
                ? 'maintenance_only'
                : (gc.hit_rate_delta_pct >= 0 ? 'improved' : (gc.worst_return_delta_pct > 0 ? 'risk_tradeoff' : 'degraded'))
            ))
          : null;
        const demoteCopyBtn = gcVerdict === 'degraded' || gcVerdict === 'risk_tradeoff';
        return (
      <section className="inst-panel rounded-xl px-4 py-3.5 flex flex-col lg:flex-row lg:items-center justify-between gap-3">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-bold text-slate-900">调仓目标组合来源</span>
            <span className="px-1.5 py-0.5 rounded bg-slate-100 border border-slate-200 text-[10px] font-semibold text-slate-600">
              纯量化参考 · 本地不连券商
            </span>
          </div>
          <p className="text-xs text-slate-500">
            {data?.target_summary || '默认采用稳健低换手模式保护存量核心基金；可一键切换对齐量化实验室最新全市场方案。'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5 w-full sm:w-auto sm:shrink-0">
          <div className="grid grid-cols-2 sm:inline-flex items-center gap-0.5 bg-slate-100 p-0.5 rounded-md border border-slate-200 w-full sm:w-auto" role="group" aria-label="调仓目标来源">
            <button
              type="button"
              onClick={() => setTargetSource('ledger_smooth')}
              className={`min-h-[36px] px-2.5 py-1.5 rounded text-xs font-semibold cursor-pointer text-center ${
                targetSource === 'ledger_smooth' ? 'bg-[#0A1628] text-white' : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              <span className="hidden sm:inline">稳健低换手（平滑调优·默认）</span>
              <span className="sm:hidden">稳健低换手</span>
            </button>
            <button
              type="button"
              onClick={() => setTargetSource('full_market_solved')}
              data-testid="btn-rebalance-align-fullmarket"
              className={`min-h-[36px] px-2.5 py-1.5 rounded text-xs font-semibold cursor-pointer text-center ${
                targetSource === 'full_market_solved' ? 'bg-blue-700 text-white' : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              <span className="hidden sm:inline">对齐实验室方案（{effTier}·{effFundCount}只）</span>
              <span className="sm:hidden">对齐实验室 ({effTier})</span>
            </button>
          </div>

          <span className="hidden sm:block h-6 w-px bg-slate-200" aria-hidden="true" />

          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => void handleCopy()}
              className={
                demoteCopyBtn
                  ? 'h-8 px-3 rounded-md text-xs font-semibold bg-white border border-slate-300 text-slate-700 hover:bg-slate-50 inline-flex items-center gap-1.5 cursor-pointer'
                  : 'h-8 px-3 rounded-md text-xs font-semibold bg-amber-500 text-[#0A1628] hover:bg-amber-400 inline-flex items-center gap-1.5 cursor-pointer'
              }
            >
              {copied ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
              <span>{copied ? '已复制清单' : '复制清单'}</span>
            </button>
            <button
              type="button"
              onClick={() => {
                const txt = data?.cheat_sheet_text || '';
                if (!txt) return;
                triggerNativeHaptic('confirm');
                void shareTextNativeOrCopy('AGY2 智投 · 调仓参考清单', txt).then((m) => {
                  if (m === 'copied') pushToast('已复制调仓参考清单至剪贴板', 'success');
                });
              }}
              data-testid="btn-share-rebalance-list"
              className="h-8 px-2.5 rounded-md text-xs font-medium bg-white border border-slate-300 text-slate-700 hover:bg-slate-50 inline-flex items-center gap-1.5 cursor-pointer"
            >
              <Share2 className="w-3.5 h-3.5" />
              <span>分享</span>
            </button>
            <button
              type="button"
              onClick={() => openDataCenter('import')}
              className="h-8 px-3 rounded-md text-xs font-medium bg-white border border-slate-300 text-slate-700 hover:bg-slate-50 inline-flex items-center gap-1.5 cursor-pointer"
            >
              <RefreshCw className="w-3.5 h-3.5" />
              <span>更新持仓</span>
            </button>
          </div>
        </div>
      </section>
        );
      })()}

      {/* 2. 目标收益达成概率改善对比 + 3 步重构摘要（统一纯白硬边分栏） */}
      {data?.goal_comparison && (() => {
        const gc = data.goal_comparison;
        const verdict = gc.verdict ?? (
          gc.utility_gate?.triggered
            ? 'maintenance_only'
            : (gc.hit_rate_delta_pct >= 0 ? 'improved' : (gc.worst_return_delta_pct > 0 ? 'risk_tradeoff' : 'degraded'))
        );
        const verdictMeta: Record<string, { label: string; valueCls: string; bgCls: string }> = {
          improved: { label: '达标率提升', valueCls: 'text-red-600', bgCls: 'bg-slate-50/40' },
          maintenance_only: { label: '效用门控 · 低摩擦维护', valueCls: 'text-slate-800', bgCls: 'bg-emerald-50/40' },
          risk_tradeoff: { label: '收益-底线取舍', valueCls: 'text-amber-700', bgCls: 'bg-amber-50/30' },
          degraded: { label: '暂不建议核心调仓', valueCls: 'text-rose-700', bgCls: 'bg-rose-50/40' },
          neutral: { label: '达标率变化', valueCls: 'text-slate-700', bgCls: 'bg-slate-50/40' },
        };
        const vm = verdictMeta[verdict] || verdictMeta.neutral;
        return (
        <section className="inst-panel rounded-lg overflow-hidden">
          <div className="px-4 py-3 border-b border-slate-200 bg-slate-50/70 flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-bold text-slate-900">
                目标达成概率对比（调仓前 vs 调仓后 · {effTier} 档）
              </span>
              {gc.evaluation_basis === 'executable_orders' && (
                <span className="px-1.5 py-0.5 rounded bg-blue-50 border border-blue-200 text-[10px] font-semibold text-blue-700">
                  按可执行落地权重测算
                </span>
              )}
            </div>
            <div className="flex items-center gap-2 text-xs">
              <select
                value={horizonMonths}
                onChange={(e) => setGoal(targetReturnPct, Number(e.target.value))}
                aria-label="调仓目标周期"
                className="h-7 px-2 rounded bg-white border border-slate-300 font-semibold text-slate-700"
              >
                <option value={6}>6 个月</option>
                <option value={12}>1 年</option>
                <option value={24}>2 年</option>
                <option value={36}>3 年</option>
              </select>
              <label className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-white border border-slate-300 font-semibold text-slate-700">
                <span>目标</span>
                <NumericInput
                  min={2}
                  max={60}
                  fallback={10}
                  allowDecimal={false}
                  value={targetReturnPct}
                  onChange={(v) => setGoal(v, horizonMonths)}
                  aria-label="调仓目标收益率百分比"
                  className="w-12 h-5 text-center font-bold text-blue-700 tabular-nums focus:outline-none"
                />
                <span>%</span>
              </label>
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 divide-y sm:divide-y-0 sm:divide-x divide-slate-200 text-xs tabular-nums">
            <div className="p-4">
              <div className="text-[11px] text-slate-500">调仓前 · 历史达标概率</div>
              <div className="text-xl font-extrabold text-slate-800 mt-1">
                {gc.before.historical_hit_rate_pct.toFixed(1)}%
              </div>
              <div className="text-[11px] text-slate-400 mt-0.5">
                极差情景 (前5%分位)：{gc.before.p05_worst_return_pct.toFixed(2)}%
              </div>
            </div>
            <div className="p-4">
              <div className="text-[11px] text-slate-500">调仓后 · 历史达标概率</div>
              <div className="text-xl font-extrabold text-blue-700 mt-1">
                {gc.after.historical_hit_rate_pct.toFixed(1)}%
              </div>
              <div className="text-[11px] text-slate-500 mt-0.5">
                极差情景 (前5%分位)：{gc.after.p05_worst_return_pct.toFixed(2)}%
              </div>
            </div>
            <div className={`p-4 ${vm.bgCls}`}>
              <div className="text-[11px] font-semibold text-slate-600">{vm.label}</div>
              <div className={`text-xl font-extrabold mt-1 ${vm.valueCls}`}>
                {gc.hit_rate_delta_pct >= 0 ? '+' : ''}
                {gc.hit_rate_delta_pct.toFixed(1)}%
              </div>
              <div className="text-[11px] text-slate-500 mt-0.5">
                {gc.utility_gate?.triggered
                  ? `已保护核心仓位（原机械降权 ${gc.utility_gate.raw_hit_rate_delta_pct.toFixed(1)}%）`
                  : `底线变化 ${gc.worst_return_delta_pct >= 0 ? '+' : ''}${gc.worst_return_delta_pct.toFixed(2)}%`}
              </div>
            </div>
          </div>

          {gc.utility_gate?.triggered && (
            <div
              data-testid="rebalance-utility-gate-note"
              className="px-4 py-2.5 border-t border-slate-200 bg-emerald-50/60 flex flex-wrap items-center justify-between gap-2 text-[11px] text-emerald-950"
            >
              <span>
                <strong>效用门控已生效：</strong>
                {gc.utility_gate.reason}
              </span>
              {targetSource === 'ledger_smooth' && (
                <button
                  type="button"
                  onClick={() => setTargetSource('full_market_solved')}
                  className="px-2.5 py-1 rounded bg-white border border-emerald-300 text-emerald-800 font-semibold hover:bg-emerald-100 shrink-0 cursor-pointer"
                >
                  对比量化实验室方案
                </button>
              )}
            </div>
          )}

          {!gc.utility_gate?.triggered && gc.hit_rate_delta_pct < 0 && (
            <div
              data-testid="rebalance-tradeoff-note"
              className={`px-4 py-2.5 border-t border-slate-200 flex flex-wrap items-center justify-between gap-2 text-[11px] ${
                verdict === 'degraded' ? 'bg-rose-50/70 text-rose-950' : 'bg-amber-50/50 text-amber-950'
              }`}
            >
              <span>
                <strong>{verdict === 'degraded' ? '风控提示：' : '取舍说明：'}</strong>
                {verdict === 'degraded'
                  ? '本次目标方案在历史滚动回测中达标率与极差底线均未占优，建议暂缓执行核心调仓或调整目标/模式后再核对。'
                  : targetSource === 'ledger_smooth'
                    ? '当前方案以修复负向回撤底线（P05 改善）为优先约束，因此历史达标率小幅收敛属风控取舍；若追求更高达标率，可切换对比量化实验室全市场方案。'
                    : '新目标方案以风控均衡与回撤底线为优先约束，降低了高波动单一赛道的弹性暴露，历史达标率小幅收敛属风控取舍。'}
              </span>
              {targetSource === 'ledger_smooth' && (
                <button
                  type="button"
                  onClick={() => setTargetSource('full_market_solved')}
                  className="px-2.5 py-1 rounded bg-blue-700 text-white font-semibold hover:bg-blue-800 shrink-0 cursor-pointer"
                >
                  切换对齐实验室方案
                </button>
              )}
            </div>
          )}
          {(gc.before.proxy_extrapolated_warning || gc.after.proxy_extrapolated_warning) && (
            <div
              data-testid="rebalance-proxy-warning"
              className="px-4 py-2 border-t border-slate-200 bg-slate-50 text-[11px] text-slate-600"
            >
              <strong>回测代理外推提示：</strong>
              {gc.before.proxy_extrapolated_warning || gc.after.proxy_extrapolated_warning}
            </div>
          )}
        </section>
        );
      })()}

      {/* 3 步重构摘要条 */}
      <section className="inst-panel rounded-lg grid grid-cols-1 md:grid-cols-3 divide-y md:divide-y-0 md:divide-x divide-slate-200 tabular-nums">
        <div className="p-4">
          <div className="flex items-center justify-between text-[11px] text-slate-500">
            <span className="font-bold text-slate-700">STEP 01 · 清理碎片尾仓</span>
            <span className="font-mono font-semibold">{tailCount} 只</span>
          </div>
          <div className="text-base font-extrabold text-slate-900 mt-1">
            {tailCount > 0 ? `回收 ¥${tailCash.toLocaleString('zh-CN', { minimumFractionDigits: 2 })}` : '暂无碎片尾仓'}
          </div>
          <p className="text-[11px] text-slate-500 mt-0.5">
            {tailCount > 0 ? '单只不足 ¥200 且满免赎期，清仓归拢' : '持仓精简整洁，无需清理'}
          </p>
        </div>

        <div className="p-4">
          <div className="flex items-center justify-between text-[11px] text-slate-500">
            <span className="font-bold text-slate-700">STEP 02 · C 转 A 省管理费</span>
            <span className="font-mono font-semibold">{cCount} 笔</span>
          </div>
          <div className="text-base font-extrabold text-slate-900 mt-1">
            {cCount > 0 ? '年省 0.40% 服务费' : '暂无高费 C 类置换'}
          </div>
          <p className="text-[11px] text-slate-500 mt-0.5">
            {cCount > 0 ? '满 30 天免赎回费置换同款 A 类' : '当前份额类别结构合理'}
          </p>
        </div>

        <div className="p-4">
          <div className="flex items-center justify-between text-[11px] text-slate-500">
            <span className="font-bold text-slate-700">STEP 03 · 核心仓位再平衡</span>
            <span className="font-mono font-semibold">{coreCount} 笔</span>
          </div>
          <div className="text-base font-extrabold text-slate-900 mt-1">
            {coreCount > 0 ? '对齐今日目标仓位' : '核心仓位在安全缓冲内'}
          </div>
          <p className="text-[11px] text-slate-500 mt-0.5">
            {coreCount > 0 ? '高抛超配、低吸欠配，控制偏离' : `其余 ${holdCount} 只核心标的安心持有`}
          </p>
        </div>
      </section>

      {data?.c_to_a_opportunities && data.c_to_a_opportunities.length > 0 && (
        <div
          data-testid="rebalance-c-to-a-opportunities"
          className="rounded-xl border border-blue-200 bg-blue-50/70 px-4 py-3 text-xs text-blue-950 space-y-2"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-bold">C→A 省费与真实费率诊断（{data.c_to_a_opportunities.length} 组）</span>
            <span className="text-[11px] text-blue-800/80">
              招行等银行渠道常见非 1 折费率，且先赎后买存在 T+1~T+3 在途踏空风险，下单前请核实实际费率
            </span>
          </div>
          <div className="space-y-1.5">
            {data.c_to_a_opportunities.slice(0, 6).map((op, idx) => {
              const cCode = String(op.c_code || op.from_code || op.fund_code || '');
              const aCode = String(op.a_code || op.to_code || op.sibling_a_code || '');
              const blocked = Boolean(op.auto_switch_blocked);
              const tip = String(
                op.loss_caution_tip ||
                  op.auto_switch_blocked_reason ||
                  op.reason ||
                  op.status ||
                  op.action_hint ||
                  ''
              );
              return (
                <div
                  key={`${cCode}-${aCode}-${idx}`}
                  className="flex flex-wrap items-baseline gap-1.5 text-[11.5px] leading-relaxed"
                >
                  <span
                    className={`px-1.5 py-0.5 rounded text-[10px] font-semibold shrink-0 ${
                      blocked
                        ? 'bg-amber-100 text-amber-900 border border-amber-300'
                        : 'bg-emerald-100 text-emerald-900 border border-emerald-300'
                    }`}
                  >
                    {blocked ? '已拦截' : '可参考'}
                  </span>
                  <span className="font-mono font-semibold text-slate-900">
                    {cCode}
                    {aCode ? `→${aCode}` : ''}
                  </span>
                  {tip && <span className="text-slate-700">{tip}</span>}
                </div>
              );
            })}
            {data.c_to_a_opportunities.length > 6 && (
              <div className="text-[11px] text-blue-800/80">
                等共 {data.c_to_a_opportunities.length} 组 C→A 诊断记录。
              </div>
            )}
          </div>
        </div>
      )}

      {/* 2.8 统一多维调仓诊断（含双语域切换与 6 维精准证据，兼容保留旧版 advisory_narrative / operation_care_quote 回退） */}
      {(data?.account_diagnosis || data?.advisory_narrative?.account_diagnosis) ? (
        <div className="space-y-2.5" data-testid="rebalance-account-diagnosis-wrapper">
          <AccountDiagnosisCard
            diagnosis={data?.account_diagnosis || data?.advisory_narrative?.account_diagnosis}
            scopeLabel="首席投顾多维调仓诊断"
          />
          {data?.advisory_narrative?.valuation_data_warning && (
            <div className="rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2 text-[11px] text-amber-900 leading-relaxed">
              {data.advisory_narrative.valuation_data_warning}
            </div>
          )}
          {data?.advisory_narrative?.account_profile?.tier_mismatch && (
            <div className="rounded-lg border border-amber-200 bg-amber-50/55 px-3 py-2 text-[11px] text-amber-900 flex flex-wrap items-center justify-between gap-2">
              <span>
                风险等级参考：当前 {data.advisory_narrative.account_profile.current_tier} · 建议对比参考{' '}
                <strong>{data.advisory_narrative.account_profile.recommended_reference_tier}</strong>（只读未改动）
              </span>
              {data.advisory_narrative.account_profile.tier_tip && (
                <span className="text-amber-800/90">{data.advisory_narrative.account_profile.tier_tip}</span>
              )}
            </div>
          )}
        </div>
      ) : data?.advisory_narrative ? (
        <section
          data-testid="rebalance-advisory-narrative"
          className="inst-panel rounded-xl overflow-hidden text-xs"
        >
          <div className="px-4 py-3 border-b border-slate-200 bg-slate-50/70 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 font-bold text-slate-900">
              <Compass className="w-4 h-4 text-blue-700" />
              <span>首席投顾多维调仓研判</span>
              {data.advisory_narrative.account_profile?.mandate && (
                <span className="px-2 py-0.5 rounded bg-blue-50 border border-blue-200 text-blue-800 text-[10px] font-semibold">
                  {data.advisory_narrative.account_profile.mandate}
                </span>
              )}
            </div>
            {data.advisory_narrative.account_profile?.tier_mismatch && (
              <span className="text-[11px] text-amber-800 bg-amber-50 border border-amber-200 px-2 py-0.5 rounded font-medium">
                当前 {data.advisory_narrative.account_profile.current_tier} · 建议对比参考{' '}
                {data.advisory_narrative.account_profile.recommended_reference_tier}（只读未改动）
              </span>
            )}
          </div>

          <div className="p-4 space-y-3">
            <p className="text-xs font-semibold text-slate-800 leading-relaxed">
              {data.advisory_narrative.executive_summary}
            </p>

            {data.advisory_narrative.valuation_data_warning && (
              <div className="rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2 text-[11px] text-amber-900 leading-relaxed">
                {data.advisory_narrative.valuation_data_warning}
              </div>
            )}

            <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
              {(data.advisory_narrative.pillars || []).map((p) => (
                <div
                  key={p.key}
                  className="rounded-lg border border-slate-200 bg-slate-50/50 p-3 space-y-1"
                >
                  <div className="text-[11px] font-bold text-slate-900">{p.title}</div>
                  <p className="text-[11.5px] text-slate-600 leading-relaxed">{p.content}</p>
                </div>
              ))}
            </div>

            {careEnabled &&
              (data.operation_care_quote || data.humanistic_care || data.advisory_narrative.humanistic_care) && (
                <div
                  data-testid="rebalance-operation-humanistic-care"
                  className="rounded-lg border border-amber-200/80 bg-amber-50/55 px-3.5 py-2.5 flex items-start gap-2.5"
                >
                  <HeartHandshake className="w-4 h-4 text-amber-700 shrink-0 mt-0.5" />
                  <div className="text-[12px] text-amber-950/90 leading-relaxed">
                    <span className="inline-block mr-1.5 px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 text-[10px] font-semibold align-middle">
                      {(data.operation_care_quote || data.humanistic_care || data.advisory_narrative.humanistic_care)?.tag}
                    </span>
                    <span>
                      {(data.operation_care_quote || data.humanistic_care || data.advisory_narrative.humanistic_care)?.quote}
                    </span>
                  </div>
                </div>
              )}
          </div>
        </section>
      ) : null}
      {!(data?.account_diagnosis || data?.advisory_narrative?.account_diagnosis) &&
        !data?.advisory_narrative &&
        actionableList.length > 0 &&
        careEnabled && (
          <div className="px-1">
            <HumanisticQuote context="operation_rebalance" allowRefresh />
          </div>
        )}

      {/* 2.9 7天持有期拦截诊断引导卡（紧贴执行清单上方，一键校准解锁真实调仓建议） */}
      {showAgeAdvisory && ageAdvisory && (
        <section
          data-testid="rebalance-holding-age-advisory"
          className={`inst-panel rounded-xl p-4 border-l-4 space-y-2.5 text-xs ${
            isStrongAgeLock
              ? 'border-l-amber-500 bg-amber-50/55'
              : 'border-l-blue-600 bg-blue-50/40'
          }`}
        >
          <div className="flex flex-col md:flex-row md:items-center justify-between gap-3">
            <div className="space-y-1 min-w-0">
              <div className="flex flex-wrap items-center gap-1.5 font-bold text-slate-900">
                <Lock className={`w-4 h-4 shrink-0 ${isStrongAgeLock ? 'text-amber-700' : 'text-blue-700'}`} />
                <span>
                  {ageAdvisory.all_under_7d_placeholder
                    ? `卖出建议因 7 天惩罚保护被整体锁住（${ageAdvisory.under_7d_count} / ${ageAdvisory.total_holdings} 只均显示未满 7 天）`
                    : ageAdvisory.blocked_sell_count > 0
                    ? `有 ${ageAdvisory.blocked_sell_count} 笔建议卖出因持有未满 7 天被暂缓（共 ${ageAdvisory.under_7d_count} 只未满 7 天）`
                    : `当前账本存在 ${ageAdvisory.under_7d_count} / ${ageAdvisory.total_holdings} 只持有未满 7 天的基金`}
                </span>
              </div>
              <p className="text-[11.5px] text-slate-700 leading-relaxed">
                {ageAdvisory.suggested_action ||
                  '截图导入不含买入日期，默认按未满 7 天处理以防触发 1.5% 短期惩罚赎回费，从而导致卖单被拦截、回笼资金为 0。若实际为存量老仓，请校准持有天数以立即解锁真实调仓清单。'}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={() => setBulkDaysOpen(true)}
                data-testid="btn-rebalance-calibrate-days"
                className="min-h-[38px] md:min-h-0 md:h-8 px-3.5 rounded-md text-xs font-semibold bg-[#0A1628] text-white hover:bg-slate-800 inline-flex items-center gap-1.5 cursor-pointer"
              >
                <Clock className="w-3.5 h-3.5" />
                <span>校准持有天数解锁建议</span>
              </button>
              <button
                type="button"
                disabled={quickCalibrating}
                onClick={() => void handleQuickCalibrateOneYear()}
                data-testid="btn-rebalance-quick-365d"
                className="min-h-[38px] md:min-h-0 md:h-8 px-3 rounded-md text-xs font-semibold bg-white border border-amber-400 text-amber-950 hover:bg-amber-100/70 disabled:opacity-50 inline-flex items-center gap-1.5 cursor-pointer"
              >
                <Check className="w-3.5 h-3.5" />
                <span>{quickCalibrating ? '校准中…' : '按已持满1年校准'}</span>
              </button>
            </div>
          </div>
        </section>
      )}

      {/* 3. 执行清单主表（带本地勾选持久化） */}
      <section className="inst-panel rounded-lg overflow-hidden">
        <div className="px-4 py-3 border-b border-slate-200 bg-slate-50/70 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-xs font-bold text-slate-900">建议调整执行清单（按先卖后买排序 · 勾选记录已完成笔数）</h2>
          </div>
          <div className="flex items-center gap-2 text-xs">
            {saveStatus === 'saving' && <span className="text-slate-500">正在保存...</span>}
            {saveStatus === 'saved' && (
              <span className="text-[11px] font-semibold px-2 py-0.5 rounded bg-emerald-50 text-emerald-700 border border-emerald-200 inline-flex items-center gap-1">
                <Check className="w-3 h-3" />
                已保存至本机 {lastSavedTime}
              </span>
            )}
            {saveStatus === 'error' && (
              <span className="text-[11px] font-semibold px-2 py-0.5 rounded bg-red-50 text-red-700 border border-red-200">
                保存失败
              </span>
            )}
            <span className="text-[11px] font-mono font-semibold px-2.5 py-0.5 rounded bg-white border border-slate-200 text-slate-700 tabular-nums">
              已打卡 {doneCount} / {actionableList.length}
            </span>
          </div>
        </div>

        {actionableList.length === 0 ? (
          <div className="p-8 text-center text-xs text-slate-500 space-y-2.5">
            <div>
              {showAgeAdvisory && ageAdvisory && (ageAdvisory.all_under_7d_placeholder || ageAdvisory.blocked_sell_count > 0)
                ? '当前可执行买卖清单为空，原因是未满 7 天惩罚拦截锁住了卖出回笼资金。请点击上方「校准持有天数解锁建议」还原老仓真实持有天数。'
                : '当前组合处于目标安全缓冲区内，今日无需买卖操作。'}
            </div>
            <HumanisticQuote context="idle_hold" allowRefresh />
          </div>
        ) : (
          <div className="divide-y divide-slate-100">
            {actionableList
              .filter((x) => x.group !== '清理尾仓')
              .map(({ group, item, code, name, amount }) => {
                const isBuy = amount > 0;
                const isCReplace = group === 'C转A省费';
                const done = checkedSet.has(code);
                const rawCurW = item.current_weight ?? item.current_weight_pct;
                const rawTgtW = item.target_weight ?? item.target_weight_pct;
                const curW = typeof rawCurW === 'number' ? rawCurW : undefined;
                const tgtW = typeof rawTgtW === 'number' ? rawTgtW : undefined;
                return (
                  <label
                    key={`${group}-${code}`}
                    className={`px-4 py-3 flex items-start gap-3 cursor-pointer hover:bg-blue-50/30 transition-colors ${
                      done ? 'opacity-55 bg-slate-50/60' : ''
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={done}
                      onChange={() => void toggleCheck(code, amount)}
                      className="mt-0.5 w-4 h-4 accent-[#0A1628] shrink-0"
                    />
                    <div className="flex-1 min-w-0 space-y-1.5">
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0 space-y-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-slate-100 text-slate-600">{group}</span>
                            <span
                              className={`px-1.5 py-0.5 rounded text-[10px] font-bold border ${
                                isCReplace
                                  ? 'bg-blue-50 text-blue-700 border-blue-200'
                                  : isBuy
                                  ? 'bg-red-50 text-red-700 border-red-200'
                                  : 'bg-emerald-50 text-emerald-700 border-emerald-200'
                              }`}
                            >
                              {isCReplace ? '同标的置换省费' : isBuy ? '买入增配' : '卖出减仓'}
                            </span>
                            {curW !== undefined && tgtW !== undefined && (
                              <span className="px-1.5 py-0.5 rounded text-[10px] font-mono bg-slate-50 border border-slate-200 text-slate-600 tabular-nums">
                                {curW.toFixed(1)}% → {tgtW.toFixed(1)}%
                              </span>
                            )}
                            {Number(item.lock_period_days ?? 0) > 0 && (
                              <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-amber-50 border border-amber-300 text-amber-800">
                                {item.lock_period_label || `锁定期 ${Number(item.lock_period_days)}天`}
                              </span>
                            )}
                            {item.safety_warning && (
                              <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-rose-50 border border-rose-200 text-rose-800">
                                {item.safety_warning}
                              </span>
                            )}
                          </div>
                          <div>
                            <button
                              type="button"
                              onClick={(e) => {
                                e.preventDefault();
                                openInspector(code);
                              }}
                              className={`font-bold text-xs text-slate-900 hover:text-blue-700 hover:underline cursor-pointer text-left ${done ? 'line-through' : ''}`}
                            >
                              {name} <span className="font-mono text-[11px] text-slate-400">({code})</span>
                            </button>
                          </div>
                        </div>
                        <span className="font-extrabold text-sm text-slate-900 tabular-nums shrink-0">
                          ¥{Math.abs(amount).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                        </span>
                      </div>
                      <p className="text-[11px] text-slate-500 leading-relaxed">
                        {item.reason || (isBuy ? '当前权重低于量化目标，建议补齐' : '当前权重偏高或风格重叠，建议适度减配')}
                      </p>
                    </div>
                  </label>
                );
              })}

            {tailCount > 0 && (
              <div>
                <button
                  type="button"
                  onClick={() => setShowTails(!showTails)}
                  className="w-full px-4 py-2.5 flex items-center justify-between gap-2 text-xs font-semibold text-amber-900 bg-amber-50/40 hover:bg-amber-50 cursor-pointer"
                >
                  <span className="inline-flex items-center gap-1.5 text-left">
                    {showTails ? <ChevronDown className="w-3.5 h-3.5 shrink-0" /> : <ChevronRight className="w-3.5 h-3.5 shrink-0" />}
                    展开 {tailCount} 只碎片尾仓清理清单（回收 ¥{tailCash.toLocaleString('zh-CN', { minimumFractionDigits: 2 })}）
                  </span>
                  <span className="text-[11px] text-amber-800 whitespace-nowrap shrink-0">满 7 天免罚费</span>
                </button>
                {showTails && (
                  <div className="divide-y divide-slate-100 bg-slate-50/40">
                    {actionableList
                      .filter((x) => x.group === '清理尾仓')
                      .map(({ code, name, amount }) => {
                        const done = checkedSet.has(code);
                        return (
                          <label
                            key={`tail-${code}`}
                            className={`px-4 py-2 flex items-center justify-between gap-3 cursor-pointer text-xs hover:bg-slate-100/70 ${
                              done ? 'opacity-50 line-through' : ''
                            }`}
                          >
                            <span className="flex items-center gap-2.5">
                              <input
                                type="checkbox"
                                checked={done}
                                onChange={() => void toggleCheck(code, amount)}
                                className="w-3.5 h-3.5 accent-[#0A1628]"
                              />
                              <span className="font-medium text-slate-800">{name}</span>
                              <span className="font-mono text-[11px] text-slate-400">{code}</span>
                            </span>
                            <span className="font-mono font-semibold text-emerald-700 tabular-nums">
                              卖出 ¥{Math.abs(amount).toFixed(2)}
                            </span>
                          </label>
                        );
                      })}
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {holdCount > 0 && (
          <div className="border-t border-slate-200">
            <button
              type="button"
              onClick={() => setShowHold(!showHold)}
              className="w-full px-4 py-2.5 flex items-center justify-between text-xs text-slate-500 hover:bg-slate-50 cursor-pointer"
            >
              <span className="inline-flex items-center gap-1.5">
                {showHold ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
                维持不动的核心持仓（{holdCount} 只，偏差在安全缓冲内）
              </span>
            </button>
            {showHold && (
              <div className="px-4 pb-3 flex flex-wrap gap-1.5">
                {(data?.buffer_hold?.items || []).map((it, idx) => (
                  <button
                    key={idx}
                    type="button"
                    onClick={() => openInspector(String(it.fund_code || it.code || ''))}
                    className="px-2 py-1 rounded bg-slate-100 hover:bg-blue-50 text-xs text-slate-700 cursor-pointer"
                  >
                    {it.fund_name || it.name} <span className="font-mono text-slate-400">{it.fund_code || it.code}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
      </section>

      {/* 4. 增量新钱定投方案（DCA） */}
      <section className="inst-panel rounded-lg p-4 sm:p-5 space-y-3.5">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2.5">
          <div>
            <h2 className="text-xs font-bold text-slate-900">增量新钱补齐偏离（不卖老基金 · 智能定投）</h2>
            <p className="text-[11px] text-slate-500 mt-0.5">{dcaSummary || '输入本月新增资金，自动优先分配至低配核心底仓'}</p>
          </div>
          <label className="flex items-center gap-2 text-xs font-medium text-slate-600 shrink-0">
            <span>本月新增资金 (¥)</span>
            <NumericInput
              min={500}
              fallback={3000}
              allowDecimal={false}
              value={dcaAmount}
              onChange={(v) => setDcaAmount(v)}
              aria-label="本月新增定投金额"
              className="w-28 h-8 px-2.5 rounded-md bg-white border border-slate-300 text-slate-900 font-bold tabular-nums text-xs focus:border-blue-600 focus:outline-none"
            />
          </label>
        </div>

        {dcaLoading && dcaItems.length === 0 ? (
          <div className="text-xs text-slate-400 py-2">正在计算增量定投分配方案...</div>
        ) : (
          <>
            {/* 手机端 (<640px) 增量定投紧凑卡片视图 */}
            <div className="sm:hidden divide-y divide-slate-200 border border-slate-200 rounded-lg bg-white" data-testid="dca-mobile-cards">
              {dcaItems.map((d) => (
                <button
                  key={`m-${d.fund_code}`}
                  type="button"
                  onClick={() => openInspector(d.fund_code)}
                  className="w-full text-left p-3 space-y-1.5 hover:bg-blue-50/30 cursor-pointer tabular-nums"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="text-xs font-bold text-slate-900 truncate">{d.fund_name}</div>
                      <div className="text-[11px] font-mono text-slate-400">{d.fund_code}</div>
                    </div>
                    <div className="text-right shrink-0">
                      <div className="text-sm font-extrabold font-mono text-slate-900">
                        ¥{d.amount.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                      </div>
                      <div className="text-[11px] font-semibold text-blue-700">
                        目标 {d.weight_pct !== undefined ? `${d.weight_pct.toFixed(1)}%` : '--'}
                      </div>
                    </div>
                  </div>
                  <p className="text-[11px] text-slate-500 leading-relaxed">{d.reason}</p>
                </button>
              ))}
            </div>
            <div
              tabIndex={0}
              role="region"
              aria-label="增量定投分配方案表"
              className="hidden sm:block overflow-x-auto border border-slate-200 rounded-md"
            >
              <table className="w-full text-xs text-left tabular-nums">
                <thead>
                  <tr className="border-b border-slate-200 bg-slate-50 text-slate-500">
                    <th className="py-2 px-3 font-semibold">补齐标的</th>
                    <th className="py-2 px-3 font-semibold text-right">建议定投金额</th>
                    <th className="py-2 px-3 font-semibold text-right">目标占比</th>
                    <th className="py-2 px-3 font-semibold">分配理由</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {dcaItems.map((d) => (
                    <tr
                      key={d.fund_code}
                      onClick={() => openInspector(d.fund_code)}
                      className="hover:bg-blue-50/30 cursor-pointer"
                    >
                      <td className="py-2 px-3">
                        <span className="font-semibold text-slate-900 hover:text-blue-700">{d.fund_name}</span>{' '}
                        <span className="font-mono text-[11px] text-slate-400">{d.fund_code}</span>
                      </td>
                      <td className="py-2 px-3 text-right font-bold text-slate-900">
                        ¥{d.amount.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                      </td>
                      <td className="py-2 px-3 text-right text-blue-700 font-semibold">
                        {d.weight_pct !== undefined ? `${d.weight_pct.toFixed(1)}%` : '--'}
                      </td>
                      <td className="py-2 px-3 text-slate-500">{d.reason}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>

      {/* 5. 交易摩擦三合一：大额限购拆单 + 分红方式 + A/C 类份额费率精算器 */}
      <section className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        {/* 大额限购拆单 */}
        <div className="inst-panel rounded-lg p-4 space-y-2.5">
          <div className="flex items-center gap-1.5">
            <CalendarClock className="w-4 h-4 text-slate-700" />
            <h2 className="text-xs font-bold text-slate-900">大额限购分批买入计划</h2>
          </div>
          {(data?.quota_split_plans || []).length === 0 ? (
            <p className="text-xs text-slate-500">当前买入清单暂无限购拆单需求，可单日完成配置。</p>
          ) : (
            <div className="space-y-2 text-xs">
              {(data?.quota_split_plans || []).map((q) => (
                <div key={q.fund_code} className="p-2.5 rounded bg-slate-50 border border-slate-200 space-y-1">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-bold text-slate-900 truncate">{q.fund_name}</span>
                    <span
                      className={`px-1.5 py-0.5 rounded text-[10px] font-semibold shrink-0 ${
                        q.needs_split ? 'bg-amber-50 text-amber-800 border border-amber-200' : 'bg-emerald-50 text-emerald-700'
                      }`}
                    >
                      {q.needs_split ? `分 ${q.days_needed} 日` : '单日买完'}
                    </span>
                  </div>
                  <div className="text-[11px] text-slate-500 tabular-nums">
                    ¥{Number(q.total_amount || 0).toLocaleString()}
                    {q.daily_limit ? ` · 限额 ¥${Number(q.daily_limit).toLocaleString()}` : ''}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* 宏观分红方式建议 */}
        <div className="inst-panel rounded-lg p-4 space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5">
              <Coins className="w-4 h-4 text-slate-700" />
              <h2 className="text-xs font-bold text-slate-900">基金分红方式建议</h2>
            </div>
            {divAdvice && (
              <span className="px-2 py-0.5 rounded text-[10px] font-semibold bg-amber-50 text-amber-800 border border-amber-200">
                {divAdvice.recommended_label}
              </span>
            )}
          </div>
          <p className="text-xs text-slate-600 leading-relaxed">
            {divAdvice?.summary || '低估区间优先选择「红利再投资」免申购费滚份额，高估区间选择「现金分红」落袋为安。'}
          </p>
        </div>

        {/* A/C 类份额费率精算器（原抽屉归位） */}
        <div className="inst-panel rounded-lg p-4 space-y-2.5 text-xs">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5">
              <Calculator className="w-4 h-4 text-blue-700" />
              <h2 className="text-xs font-bold text-slate-900">A / C 类份额费率对比器</h2>
            </div>
            <span className="text-[10px] font-mono text-slate-500">盈亏平衡点 {breakEvenDays} 天</span>
          </div>
          <div className="grid grid-cols-2 gap-2 tabular-nums">
            <label className="space-y-0.5">
              <span className="text-[10px] text-slate-500">投入金额 (¥)</span>
              <NumericInput
                value={acAmount}
                min={1000}
                fallback={10000}
                allowDecimal={false}
                onChange={(v) => setAcAmount(v)}
                aria-label="A/C类对比投入金额"
                className="w-full h-7 px-2 rounded bg-slate-50 border border-slate-200 text-xs font-semibold"
              />
            </label>
            <label className="space-y-0.5">
              <span className="text-[10px] text-slate-500">预计持有 (天)</span>
              <NumericInput
                value={acDays}
                min={7}
                fallback={30}
                allowDecimal={false}
                onChange={(v) => setAcDays(v)}
                aria-label="预计持有天数"
                className="w-full h-7 px-2 rounded bg-slate-50 border border-slate-200 text-xs font-semibold"
              />
            </label>
            <label className="space-y-0.5">
              <span className="text-[10px] text-slate-500">A类申购费 (%)</span>
              <NumericInput
                value={acSubFee}
                min={0}
                max={2}
                fallback={0.15}
                onChange={(v) => setAcSubFee(v)}
                aria-label="A类申购费率"
                className="w-full h-7 px-2 rounded bg-slate-50 border border-slate-200 text-xs font-semibold"
              />
            </label>
            <label className="space-y-0.5">
              <span className="text-[10px] text-slate-500">C类年服务费 (%)</span>
              <NumericInput
                value={acSalesFee}
                min={0}
                max={2}
                fallback={0.4}
                onChange={(v) => setAcSalesFee(v)}
                aria-label="C类年销售服务费率"
                className="w-full h-7 px-2 rounded bg-slate-50 border border-slate-200 text-xs font-semibold"
              />
            </label>
          </div>
          <div className="p-2 rounded bg-slate-50 border border-slate-200 flex items-center justify-between tabular-nums">
            <span className="text-slate-600">
              A类 <strong>¥{costA.toFixed(1)}</strong> vs C类 <strong>¥{costC.toFixed(1)}</strong>
            </span>
            <span className="font-bold text-blue-700">
              {recommendA ? `优选 A类（省 ¥${(costC - costA).toFixed(1)}）` : `优选 C类（省 ¥${(costA - costC).toFixed(1)}）`}
            </span>
          </div>
        </div>
      </section>

      <BulkHoldingDaysModal
        open={bulkDaysOpen}
        onClose={() => setBulkDaysOpen(false)}
        ledgerId={activeLedgerId}
        ledgerName={currentLedger?.name || activeLedgerId}
        under7dCount={ageAdvisory?.under_7d_count}
        totalHoldings={ageAdvisory?.total_holdings ?? currentLedger?.holding_count}
      />
    </div>
  );
}
