import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import {
  ArrowRight,
  ArrowUpRight,
  Calculator,
  CalendarClock,
  Check,
  ChevronRight,
  Clock,
  Coins,
  Compass,
  Copy,
  HeartHandshake,
  Lock,
  RefreshCw,
  Share2,
  ShieldCheck,
  Sparkles,
} from 'lucide-react';
import {
  api,
  type CutoffQuickBriefResponse,
  type DividendAdviceResponse,
  type QuotaSplitPlan,
  type RebalanceItem,
  type RebalanceResponse,
} from '../api/client';
import { useWorkbench } from '../context/WorkbenchContext';
import { HumanisticQuote } from '../components/HumanisticQuote';
import { AccountDiagnosisCard } from '../components/AccountDiagnosisCard';
import { isHumanisticCareEnabled, subscribeHumanisticCare } from '../utils/humanisticCare';
import { NumericInput } from '../components/NumericInput';
import { BulkHoldingDaysModal } from '../components/BulkHoldingDaysModal';
import { shareTextNativeOrCopy, triggerNativeHaptic } from '../utils/androidNative';

type WorkspaceTab = 'execute' | 'diagnosis' | 'tools';

const WORKSPACE_TAB_ORDER: WorkspaceTab[] = ['execute', 'diagnosis', 'tools'];

function formatYuan(value: number): string {
  return value.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function hasDistinctFundName(name: string, code: string): boolean {
  const n = (name || '').trim();
  const c = (code || '').trim();
  return Boolean(n && n !== c);
}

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
  const [workspaceTab, setWorkspaceTab] = useState<WorkspaceTab>('execute');
  const [checkedSet, setCheckedSet] = useState<Set<string>>(new Set());
  const [saveStatus, setSaveStatus] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle');
  const [lastSavedTime, setLastSavedTime] = useState('');
  const [copied, setCopied] = useState(false);
  const [showHold, setShowHold] = useState(false);
  const [showTails, setShowTails] = useState(false);
  const [showCToA, setShowCToA] = useState(false);
  const [careEnabled, setCareEnabled] = useState<boolean>(() => isHumanisticCareEnabled());
  const [bulkDaysOpen, setBulkDaysOpen] = useState(false);
  const [quickCalibrating, setQuickCalibrating] = useState(false);

  // 增量定投（DCA）
  const [dcaAmount, setDcaAmount] = useState(3000);
  const [dcaSummary, setDcaSummary] = useState('');
  const [dcaLoading, setDcaLoading] = useState(false);
  const [dcaItems, setDcaItems] = useState<
    Array<{ fund_code: string; fund_name: string; amount: number; weight_pct?: number; reason?: string }>
  >([]);
  const [divAdvice, setDivAdvice] = useState<DividendAdviceResponse | null>(null);

  // A/C 类份额费率精算器
  const [acAmount, setAcAmount] = useState(50000);
  const [acDays, setAcDays] = useState(180);
  const [acSubFee, setAcSubFee] = useState(0.15);
  const [acSalesFee, setAcSalesFee] = useState(0.4);

  const tailDetailsRef = useRef<HTMLDetailsElement | null>(null);
  const cToADetailsRef = useRef<HTMLDetailsElement | null>(null);
  const executionCardRef = useRef<HTMLElement | null>(null);

  useEffect(() => subscribeHumanisticCare(setCareEnabled), []);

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
      api
        .getCutoffBrief(activeLedgerId, targetReturnPct, {
          targetSource,
          tier: effTier,
          model: effModel,
          fundCount: effFundCount,
          universeMode: effUniverse,
          horizonMonths,
        })
        .catch(() => null),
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
  }, [
    activeLedgerId,
    refreshTick,
    targetReturnPct,
    horizonMonths,
    effTier,
    targetSource,
    effModel,
    effFundCount,
    effUniverse,
    exKey,
    inKey,
  ]);

  // 当新数据到达时，若无可执行 C→A 机会则自动收起 C→A 诊断区，避免历史展开态造成干扰
  useEffect(() => {
    const ops = data?.c_to_a_opportunities || [];
    const openOps = ops.filter((op) => !op.auto_switch_blocked).length;
    if (openOps === 0 || (data?.c_replace?.count || 0) === 0) {
      setShowCToA(false);
    }
  }, [data]);

  // 增量定投（DCA）严格同步当前 targetSource / 模型 / 档位 / 目标收益与约束，消除同页上下矛盾
  useEffect(() => {
    if (!activeLedgerId) return;
    let alive = true;
    const t = setTimeout(() => {
      setDcaLoading(true);
      api
        .planCashflow(Math.max(500, dcaAmount || 3000), activeLedgerId, {
          targetSource,
          tier: effTier,
          model: effModel,
          fundCount: effFundCount,
          universeMode: effUniverse,
          targetReturnPct,
          horizonMonths,
          excludeCodes: exKey ? exKey.split(',') : undefined,
          includeCodes: inKey ? inKey.split(',') : undefined,
        })
        .then((res) => {
          if (!alive) return;
          const raw = (res.dca_plan || {}) as Record<string, unknown>;
          setDcaSummary(String(raw.summary_text || raw.advice_summary || ''));
          const list = (raw.allocations || raw.monthly_allocations || raw.items || []) as Array<
            Record<string, unknown>
          >;
          setDcaItems(
            list.slice(0, 6).map((x) => {
              const code = String(x.fund_code || x['基金代码'] || x.code || '').trim();
              const rawName = String(x.fund_name || x['基金名称'] || x.name || '').trim();
              const name = rawName && rawName !== code ? rawName : code;
              const amt = Number(
                x.monthly_amount ?? x['每月定投金额(元)'] ?? x.amount ?? x.suggested_amount ?? x.buy_amount ?? 0
              );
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
  }, [
    dcaAmount,
    activeLedgerId,
    refreshTick,
    targetSource,
    effTier,
    effModel,
    effFundCount,
    effUniverse,
    targetReturnPct,
    horizonMonths,
    exKey,
    inKey,
  ]);

  const actionableList = useMemo(() => {
    if (!data) return [];
    const out: Array<{ group: string; item: RebalanceItem; code: string; name: string; amount: number }> = [];
    const pushGroup = (gName: string, items: RebalanceItem[]) => {
      for (const it of items || []) {
        const code = String(it.fund_code || it.code || '').trim();
        const name = String(it.fund_name || it.name || code).trim();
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

  const quotaSplitMap = useMemo(() => {
    const m = new Map<string, QuotaSplitPlan>();
    for (const q of data?.quota_split_plans || []) {
      if (q.fund_code) m.set(String(q.fund_code).trim(), q);
    }
    return m;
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

  const handleTabKeyDown = (e: KeyboardEvent<HTMLButtonElement>, idx: number) => {
    let nextIdx: number | null = null;
    if (e.key === 'ArrowRight') nextIdx = (idx + 1) % WORKSPACE_TAB_ORDER.length;
    else if (e.key === 'ArrowLeft') nextIdx = (idx - 1 + WORKSPACE_TAB_ORDER.length) % WORKSPACE_TAB_ORDER.length;
    else if (e.key === 'Home') nextIdx = 0;
    else if (e.key === 'End') nextIdx = WORKSPACE_TAB_ORDER.length - 1;
    if (nextIdx !== null) {
      e.preventDefault();
      const targetTab = WORKSPACE_TAB_ORDER[nextIdx];
      setWorkspaceTab(targetTab);
      const btn = document.getElementById(`rebalance-tab-${targetTab}`);
      btn?.focus();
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
      <div
        className="inst-panel rounded-lg p-8 sm:p-10 text-center space-y-4 fade-in"
        data-testid="rebalance-empty-state"
      >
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

  const tailItems = actionableList.filter((x) => x.group === '清理尾仓');
  const nonTailItems = actionableList.filter((x) => x.group !== '清理尾仓');
  const phase1SellItems = nonTailItems.filter((x) => x.amount <= 0);
  const phase2BuyItems = nonTailItems.filter((x) => x.amount > 0);
  const coreSellCount = nonTailItems.filter((x) => x.group === '核心调仓' && x.amount <= 0).length;
  const coreBuyCount = nonTailItems.filter((x) => x.group === '核心调仓' && x.amount > 0).length;
  const phase1SellSubtotal = phase1SellItems.reduce((sum, x) => sum + Math.abs(x.amount), 0);
  const phase2BuySubtotal = phase2BuyItems.reduce((sum, x) => sum + Math.abs(x.amount), 0);

  const tailCount = data?.tail_sweep?.count || tailItems.length;
  const tailCash =
    data?.tail_sweep?.recovered_cash ?? tailItems.reduce((sum, x) => sum + Math.abs(x.amount), 0);
  const totalSellRecovery = phase1SellSubtotal + tailCash;
  const cCount = data?.c_replace?.count || 0;
  const coreCount = data?.core_trades?.count || 0;
  const holdCount = data?.buffer_hold?.count || 0;
  const doneCount = actionableList.filter((x) => checkedSet.has(x.code)).length;

  const cToAOpportunities = data?.c_to_a_opportunities || [];
  const cToABlockedCount = cToAOpportunities.filter((op) => Boolean(op.auto_switch_blocked)).length;
  const cToAOpenCount = cToAOpportunities.length - cToABlockedCount;

  const quotaPlans = data?.quota_split_plans || [];
  const splitNeededPlans = quotaPlans.filter((q) => q.needs_split);
  const singleDayPlans = quotaPlans.filter((q) => !q.needs_split);
  const buySplitCount = phase2BuyItems.filter((x) => quotaSplitMap.get(x.code)?.needs_split).length;

  const ageAdvisory = data?.holding_age_advisory || null;
  const showAgeAdvisory = Boolean(ageAdvisory && ageAdvisory.under_7d_count > 0);
  const isStrongAgeLock = Boolean(
    ageAdvisory &&
      (ageAdvisory.all_under_7d_placeholder ||
        ageAdvisory.blocked_sell_count > 0 ||
        actionableList.length === 0)
  );

  const gc = data?.goal_comparison || null;
  const gcVerdict: 'improved' | 'maintenance_only' | 'risk_tradeoff' | 'degraded' | 'neutral' | null = gc
    ? gc.verdict ??
      (gc.utility_gate?.triggered
        ? 'maintenance_only'
        : gc.hit_rate_delta_pct >= 0
          ? 'improved'
          : gc.worst_return_delta_pct > 0
            ? 'risk_tradeoff'
            : 'degraded')
    : null;
  const demoteCopyBtn = gcVerdict === 'degraded' || gcVerdict === 'risk_tradeoff';

  const verdictBadgeMeta: Record<string, { label: string; pillCls: string }> = {
    improved: {
      label: '达标率提升',
      pillCls: 'bg-red-50 border-red-200 text-[#C81E1E]',
    },
    maintenance_only: {
      label: '低摩擦维护',
      pillCls: 'bg-emerald-50 border-emerald-200 text-emerald-800',
    },
    risk_tradeoff: {
      label: '收益-底线取舍',
      pillCls: 'bg-amber-50 border-amber-300 text-amber-900',
    },
    degraded: {
      label: '暂不建议调仓',
      pillCls: 'bg-rose-50 border-rose-300 text-rose-800',
    },
    neutral: {
      label: '达标率变化',
      pillCls: 'bg-slate-100 border-slate-200 text-slate-700',
    },
  };
  const activeVerdictMeta = verdictBadgeMeta[gcVerdict || 'neutral'] || verdictBadgeMeta.neutral;

  const fundingSummary = data?.funding_summary || null;
  const hasFundingGap = Boolean(
    fundingSummary && (fundingSummary.funding_gap > 1 || !fundingSummary.funding_balanced)
  );

  const activeDiagnosis = data?.account_diagnosis || data?.advisory_narrative?.account_diagnosis || null;
  const diagnosisBadgeText =
    activeDiagnosis?.behavioral_diagnosis?.primary_label ||
    activeDiagnosis?.profile?.objective_role ||
    '6 维实算';
  const companionSummaryText =
    activeDiagnosis?.executive_summary ||
    data?.advisory_narrative?.executive_summary ||
    (careEnabled
      ? (data?.operation_care_quote || data?.humanistic_care || data?.advisory_narrative?.humanistic_care)?.quote
      : '') ||
    '查看 6 维量化风控实算、核心矛盾仲裁与行为纪律陪伴。';

  // Layer 1 下方至多展示 1 条高优条件预警条，杜绝多层横幅堆叠
  const hasUtilityGate = Boolean(gc?.utility_gate?.triggered);
  const hasTradeoffNote = Boolean(gc && !gc.utility_gate?.triggered && gc.hit_rate_delta_pct < 0);
  const primaryCalloutKind: 'age_lock' | 'utility_gate' | 'tradeoff' | 'age_soft' | null =
    showAgeAdvisory && isStrongAgeLock
      ? 'age_lock'
      : hasUtilityGate
        ? 'utility_gate'
        : hasTradeoffNote
          ? 'tradeoff'
          : showAgeAdvisory
            ? 'age_soft'
            : null;

  const breakEvenDays = acSalesFee > 0 ? Math.round((acSubFee / acSalesFee) * 365) : 365;
  const costA = (acAmount * acSubFee) / 100;
  const costC = (acAmount * (acSalesFee / 100) * acDays) / 365;
  const recommendA = acDays >= breakEvenDays;

  const renderUtilityGateBanner = (keySuffix = '') => {
    if (!gc?.utility_gate?.triggered) return null;
    return (
      <div
        key={`utility-gate${keySuffix}`}
        data-testid={keySuffix ? undefined : 'rebalance-utility-gate-note'}
        className="rounded-xl border border-emerald-200 bg-emerald-50/75 px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs text-emerald-950"
      >
        <span className="leading-relaxed">
          <strong>效用门控已生效：</strong>
          {gc.utility_gate.reason}
        </span>
        {targetSource === 'ledger_smooth' && (
          <button
            type="button"
            onClick={() => setTargetSource('full_market_solved')}
            className="px-2.5 py-1 rounded-md bg-white border border-emerald-300 text-emerald-800 text-[11px] font-semibold hover:bg-emerald-100 shrink-0 cursor-pointer"
          >
            对比量化实验室方案
          </button>
        )}
      </div>
    );
  };

  const renderTradeoffBanner = (keySuffix = '') => {
    if (!gc || gc.utility_gate?.triggered || gc.hit_rate_delta_pct >= 0) return null;
    return (
      <div
        key={`tradeoff${keySuffix}`}
        data-testid={keySuffix ? undefined : 'rebalance-tradeoff-note'}
        className={`rounded-xl border px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs ${
          gcVerdict === 'degraded'
            ? 'border-rose-200 bg-rose-50/80 text-rose-950'
            : 'border-amber-200 bg-amber-50/70 text-amber-950'
        }`}
      >
        <span className="leading-relaxed">
          <strong>{gcVerdict === 'degraded' ? '风控提示：' : '取舍说明：'}</strong>
          {gcVerdict === 'degraded'
            ? '本次目标方案在历史滚动回测中达标率与极差底线均未占优，建议暂缓执行核心调仓或调整目标/模式后再核对。'
            : targetSource === 'ledger_smooth'
              ? '当前方案以修复负向回撤底线（P05 改善）为优先约束，历史达标率小幅收敛属风控取舍；如需更高达标率可对比实验室全市场方案。'
              : '新目标方案以风控均衡与回撤底线为优先约束，降低了高波动单一赛道的弹性暴露，历史达标率小幅收敛属风控取舍。'}
        </span>
        {targetSource === 'ledger_smooth' && (
          <button
            type="button"
            onClick={() => setTargetSource('full_market_solved')}
            className="px-2.5 py-1 rounded-md bg-blue-700 text-white text-[11px] font-semibold hover:bg-blue-800 shrink-0 cursor-pointer"
          >
            切换对齐实验室方案
          </button>
        )}
      </div>
    );
  };

  const renderAgeAdvisoryBanner = () => {
    if (!showAgeAdvisory || !ageAdvisory) return null;
    return (
      <section
        data-testid="rebalance-holding-age-advisory"
        className={`inst-panel rounded-xl px-4 py-3 border-l-4 flex flex-col md:flex-row md:items-center justify-between gap-2.5 text-xs ${
          isStrongAgeLock
            ? 'border-l-amber-500 bg-amber-50/60'
            : 'border-l-blue-600 bg-blue-50/40'
        }`}
      >
        <div className="space-y-0.5 min-w-0">
          <div className="flex flex-wrap items-center gap-1.5 font-bold text-slate-900">
            <Lock className={`w-3.5 h-3.5 shrink-0 ${isStrongAgeLock ? 'text-amber-700' : 'text-blue-700'}`} />
            <span>
              {ageAdvisory.all_under_7d_placeholder
                ? `卖出建议因 7 天惩罚保护被整体锁住（${ageAdvisory.under_7d_count}/${ageAdvisory.total_holdings} 只均显示未满 7 天）`
                : ageAdvisory.blocked_sell_count > 0
                  ? `有 ${ageAdvisory.blocked_sell_count} 笔建议卖出因持有未满 7 天被暂缓（共 ${ageAdvisory.under_7d_count} 只未满 7 天）`
                  : `当前账本存在 ${ageAdvisory.under_7d_count}/${ageAdvisory.total_holdings} 只持有未满 7 天的基金`}
            </span>
          </div>
          <p className="text-[11px] text-slate-600 leading-relaxed">
            {ageAdvisory.suggested_action ||
              '截图导入默认按未满 7 天处理以防触发 1.5% 短期惩罚赎回费；若实际为存量老仓，校准持有天数即可立即解锁真实调仓清单。'}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <button
            type="button"
            onClick={() => setBulkDaysOpen(true)}
            data-testid="btn-rebalance-calibrate-days"
            className="min-h-[34px] px-3 rounded-md text-xs font-semibold bg-[#0A1628] text-white hover:bg-slate-800 inline-flex items-center gap-1.5 cursor-pointer"
          >
            <Clock className="w-3.5 h-3.5" />
            <span>校准持有天数解锁</span>
          </button>
          <button
            type="button"
            disabled={quickCalibrating}
            onClick={() => void handleQuickCalibrateOneYear()}
            data-testid="btn-rebalance-quick-365d"
            className="min-h-[34px] px-2.5 rounded-md text-xs font-semibold bg-white border border-amber-400 text-amber-950 hover:bg-amber-100/70 disabled:opacity-50 inline-flex items-center gap-1 cursor-pointer"
          >
            <Check className="w-3.5 h-3.5" />
            <span>{quickCalibrating ? '校准中…' : '按满1年校准'}</span>
          </button>
        </div>
      </section>
    );
  };

  const renderExecutionRow = (
    entry: { group: string; item: RebalanceItem; code: string; name: string; amount: number },
    phase: 'sell' | 'buy'
  ) => {
    const { group, item, code, name, amount } = entry;
    const isBuy = phase === 'buy';
    const isCReplace = group === 'C转A省费';
    const done = checkedSet.has(code);
    const rawCurW = item.current_weight ?? item.current_weight_pct;
    const rawTgtW = item.target_weight ?? item.target_weight_pct;
    const curW = typeof rawCurW === 'number' ? rawCurW : undefined;
    const tgtW = typeof rawTgtW === 'number' ? rawTgtW : undefined;
    const splitPlan = isBuy ? quotaSplitMap.get(code) : undefined;
    const reasonText =
      item.reason || (isBuy ? '当前权重低于量化目标，建议补齐' : '当前权重偏高或风格重叠，建议适度减配');
    const showName = hasDistinctFundName(name, code);

    return (
      <label
        key={`${group}-${phase}-${code}`}
        className={`px-4 py-2.5 flex items-center justify-between gap-3 cursor-pointer hover:bg-blue-50/30 transition-colors ${
          done ? 'opacity-55 bg-slate-50/70' : ''
        }`}
      >
        <div className="flex items-start gap-2.5 min-w-0 flex-1">
          <input
            type="checkbox"
            checked={done}
            onChange={() => void toggleCheck(code, amount)}
            className="mt-1 w-4 h-4 accent-[#0A1628] shrink-0"
          />
          <div className="min-w-0 flex-1 space-y-1">
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                onClick={(e) => {
                  e.preventDefault();
                  openInspector(code);
                }}
                className={`font-bold text-[12.5px] text-slate-900 hover:text-blue-700 hover:underline cursor-pointer text-left ${
                  done ? 'line-through' : ''
                }`}
              >
                {showName ? (
                  <>
                    {name} <span className="font-mono text-[11px] font-medium text-slate-400">({code})</span>
                  </>
                ) : (
                  <span className="font-mono">{code}</span>
                )}
              </button>

              {isCReplace && (
                <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-blue-50 border border-blue-200 text-blue-700">
                  C转A省费
                </span>
              )}

              {curW !== undefined && tgtW !== undefined && (
                <span className="px-1.5 py-0.5 rounded text-[10px] font-mono bg-slate-100 border border-slate-200/80 text-slate-600 tabular-nums">
                  {curW.toFixed(1)}% → {tgtW.toFixed(1)}%
                </span>
              )}

              {splitPlan?.needs_split && (
                <span
                  data-testid={`rebalance-split-badge-${code}`}
                  title={
                    splitPlan.daily_limit
                      ? `单日限购 ¥${Number(splitPlan.daily_limit).toLocaleString()}，需分 ${splitPlan.days_needed} 个交易日买入`
                      : `大额限购，需分 ${splitPlan.days_needed} 日买入`
                  }
                  className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-amber-50 border border-amber-300 text-amber-900"
                >
                  限购分 {splitPlan.days_needed} 日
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

            <p className="text-[11px] text-slate-500 line-clamp-1 leading-snug" title={reasonText}>
              {reasonText}
            </p>
          </div>
        </div>

        <div className="text-right shrink-0 pl-2 tabular-nums">
          <div
            className={`font-extrabold text-[13.5px] leading-tight ${
              isCReplace ? 'text-blue-700' : isBuy ? 'text-[#C81E1E]' : 'text-[#047857]'
            }`}
          >
            ¥{formatYuan(Math.abs(amount))}
          </div>
          <div
            className={`text-[10.5px] font-semibold mt-0.5 ${
              isCReplace ? 'text-blue-600' : isBuy ? 'text-red-700/80' : 'text-emerald-700/80'
            }`}
          >
            {isCReplace ? (isBuy ? '置换转入 A类' : '置换转出 C类') : isBuy ? '买入增配' : '卖出减仓'}
          </div>
        </div>
      </label>
    );
  };

  const renderCToAListBody = () => (
    <div className="px-4 py-3 border-t border-slate-200 bg-slate-50/40 space-y-2 text-xs">
      <div className="text-[11px] text-slate-500">
        银行渠道常见非 1 折费率且先赎后买存在 T+1~T+3 在途踏空风险，下单前请核实所在渠道实际申赎费率。
      </div>
      <div className="space-y-1.5">
        {cToAOpportunities.map((op, idx) => {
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
              {tip && <span className="text-slate-600">{tip}</span>}
            </div>
          );
        })}
      </div>
    </div>
  );

  return (
    <div className="space-y-3 fade-in" data-testid="rebalance-page">
      {/* ==================== Layer 1：单卡紧凑决策头 + 核心 KPI 条（首屏直达重点） ==================== */}
      <section className="inst-panel rounded-xl overflow-hidden">
        {/* 1A. 合并后的交易时钟状态条（取代原独立冲突横幅） */}
        {cutoffBrief && (
          <div
            data-testid="cutoff-quick-brief-bar"
            className={`px-4 py-2 border-b border-slate-200/80 flex flex-wrap items-center justify-between gap-2 text-[11.5px] ${
              cutoffBrief.is_golden_window
                ? 'bg-amber-50/75'
                : cutoffBrief.is_after_market || !cutoffBrief.is_trade_day
                  ? 'bg-slate-50/95'
                  : 'bg-blue-50/35'
            }`}
          >
            <div className="flex flex-wrap items-center gap-2 min-w-0">
              <span
                className={`inline-flex items-center gap-1 px-2 py-0.5 rounded text-[10.5px] font-bold shrink-0 ${
                  cutoffBrief.is_golden_window
                    ? 'bg-amber-500 text-[#0B192C]'
                    : cutoffBrief.is_after_market || !cutoffBrief.is_trade_day
                      ? 'bg-slate-800 text-white'
                      : 'bg-[#0B192C] text-white'
                }`}
              >
                <Clock className="w-3 h-3" />
                <span>{cutoffBrief.window_label}</span>
                {cutoffBrief.countdown_str &&
                  cutoffBrief.countdown_str !== '00:00' &&
                  cutoffBrief.countdown_str !== '--:--' && (
                    <span className="font-mono ml-0.5 opacity-95">距15:00 {cutoffBrief.countdown_str}</span>
                  )}
              </span>
              <span className="text-slate-700 truncate">
                生效成交日 <strong className="font-mono text-slate-900">{cutoffBrief.effective_trade_date}</strong>
                {cutoffBrief.message ? (
                  <span className="hidden md:inline text-slate-500"> · {cutoffBrief.message}</span>
                ) : null}
              </span>
            </div>

            <div className="flex flex-wrap items-center gap-1.5 shrink-0">
              {cutoffBrief.profit_lock_count > 0 && (
                <span className="px-2 py-0.5 rounded bg-amber-100/80 border border-amber-300 text-amber-900 text-[10px] font-semibold">
                  移动止盈触发 {cutoffBrief.profit_lock_count} 只
                </span>
              )}
              {cutoffBrief.priority_actions.length === 0 && (
                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-emerald-50 border border-emerald-200 text-emerald-800 text-[10px] font-semibold">
                  <ShieldCheck className="w-3 h-3" />
                  <span>今日无紧急动作</span>
                </span>
              )}
              <span className="hidden sm:inline px-1.5 py-0.5 rounded bg-white/80 border border-slate-200 text-[10px] font-medium text-slate-500">
                纯量化参考 · 本地不连券商
              </span>
            </div>
          </div>
        )}

        {/* 1B. 模式切换（稳健低换手 / 对齐实验室） + 视觉分隔线 + 快捷动作 */}
        <div className="px-4 py-3 flex flex-col lg:flex-row lg:items-center justify-between gap-2.5">
          <div className="min-w-0 space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <div
                className="grid grid-cols-2 sm:inline-flex items-center gap-0.5 bg-slate-100 p-0.5 rounded-md border border-slate-200 w-full sm:w-auto"
                role="group"
                aria-label="调仓目标来源"
              >
                <button
                  type="button"
                  onClick={() => setTargetSource('ledger_smooth')}
                  className={`min-h-[34px] px-2.5 py-1 rounded text-xs font-semibold cursor-pointer text-center transition-colors ${
                    targetSource === 'ledger_smooth'
                      ? 'bg-[#0A1628] text-white'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  <span className="hidden sm:inline">稳健低换手（平滑调优）</span>
                  <span className="sm:hidden">稳健低换手</span>
                </button>
                <button
                  type="button"
                  onClick={() => setTargetSource('full_market_solved')}
                  data-testid="btn-rebalance-align-fullmarket"
                  className={`min-h-[34px] px-2.5 py-1 rounded text-xs font-semibold cursor-pointer text-center transition-colors ${
                    targetSource === 'full_market_solved'
                      ? 'bg-blue-700 text-white'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  <span className="hidden sm:inline">对齐实验室方案（{effTier}·{effFundCount}只）</span>
                  <span className="sm:hidden">对齐实验室 ({effTier})</span>
                </button>
              </div>
              {!cutoffBrief && (
                <span className="px-1.5 py-0.5 rounded bg-slate-100 border border-slate-200 text-[10px] font-semibold text-slate-500">
                  纯量化参考 · 本地不连券商
                </span>
              )}
            </div>
            <p
              className="text-[11px] text-slate-500 line-clamp-1"
              title={data?.target_summary || undefined}
            >
              {data?.target_summary ||
                '默认采用稳健低换手模式保护存量核心基金；可一键切换对齐量化实验室最新全市场方案。'}
            </p>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <span className="hidden lg:block h-6 w-px bg-slate-200 mr-1" aria-hidden="true" />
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

        {/* 1C. 紧凑决策 KPI 条：左=目标达成概率对比 + 内联参数，右=资金闭环摘要（单行零重复） */}
        {(gc || fundingSummary) && (
          <div className="px-4 py-2.5 border-t border-slate-200/80 bg-slate-50/60 space-y-2">
            <div className="flex flex-col xl:flex-row xl:items-center justify-between gap-2.5 text-xs tabular-nums">
              {gc ? (
                <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5 min-w-0">
                  <div className="inline-flex items-center gap-1.5">
                    <span className="text-[11px] font-semibold text-slate-500">调仓前</span>
                    <span className="text-sm font-extrabold text-slate-800">
                      {gc.before.historical_hit_rate_pct.toFixed(1)}%
                    </span>
                    <ArrowRight className="w-3.5 h-3.5 text-slate-400" aria-hidden="true" />
                    <span className="text-[11px] font-semibold text-slate-500">调仓后</span>
                    <span className="text-sm font-extrabold text-blue-700">
                      {gc.after.historical_hit_rate_pct.toFixed(1)}%
                    </span>
                  </div>

                  <span
                    className={`inline-flex items-center gap-1 px-2 py-0.5 rounded border text-[11px] font-bold ${activeVerdictMeta.pillCls}`}
                  >
                    <span>{activeVerdictMeta.label}</span>
                    <span>
                      {gc.hit_rate_delta_pct >= 0 ? '+' : ''}
                      {gc.hit_rate_delta_pct.toFixed(1)}%
                    </span>
                  </span>

                  <span className="text-[11px] text-slate-500">
                    极差底线 {gc.before.p05_worst_return_pct.toFixed(1)}% →{' '}
                    <strong className="text-slate-700">{gc.after.p05_worst_return_pct.toFixed(1)}%</strong>
                  </span>

                  <div className="inline-flex items-center gap-1.5">
                    <select
                      value={horizonMonths}
                      onChange={(e) => setGoal(targetReturnPct, Number(e.target.value))}
                      aria-label="调仓目标周期"
                      className="h-6 px-1.5 rounded bg-white border border-slate-300 text-[11px] font-semibold text-slate-700"
                    >
                      <option value={6}>6个月</option>
                      <option value={12}>1年</option>
                      <option value={24}>2年</option>
                      <option value={36}>3年</option>
                    </select>
                    <label className="inline-flex items-center gap-0.5 h-6 px-1.5 rounded bg-white border border-slate-300 text-[11px] font-semibold text-slate-700">
                      <span>目标</span>
                      <NumericInput
                        min={2}
                        max={60}
                        fallback={10}
                        allowDecimal={false}
                        value={targetReturnPct}
                        onChange={(v) => setGoal(v, horizonMonths)}
                        aria-label="调仓目标收益率百分比"
                        className="w-9 h-4 text-center font-bold text-blue-700 tabular-nums focus:outline-none"
                      />
                      <span>%</span>
                    </label>
                    {gc.evaluation_basis === 'executable_orders' && (
                      <span className="px-1.5 py-0.5 rounded bg-blue-50 border border-blue-200 text-[10px] font-semibold text-blue-700">
                        按可执行落地权重测算
                      </span>
                    )}
                  </div>
                </div>
              ) : (
                <div className="text-[11px] text-slate-500">按 {effTier} 风险档位测算</div>
              )}

              {fundingSummary && (
                <div className="flex items-center shrink-0">
                  {hasFundingGap ? (
                    <div
                      data-testid="rebalance-funding-gap-banner"
                      className="inline-flex flex-wrap items-center gap-x-1.5 gap-y-0.5 px-2.5 py-1 rounded-md border border-amber-300 bg-amber-50 text-[11px] text-amber-950"
                    >
                      <span className="font-bold">可用资金池 ¥{formatYuan(fundingSummary.available_funding_pool)}</span>
                      <span className="text-amber-700/70">·</span>
                      <span>计划买入 ¥{formatYuan(fundingSummary.ideal_buy_amount)}</span>
                      <span className="text-amber-700/70">·</span>
                      <span className="font-bold text-amber-900">
                        缺口 ¥{formatYuan(fundingSummary.funding_gap)} 已裁剪
                      </span>
                    </div>
                  ) : (
                    <div className="inline-flex flex-wrap items-center gap-x-1.5 px-2.5 py-1 rounded-md border border-emerald-200/90 bg-emerald-50/70 text-[11px] text-emerald-900">
                      <span className="font-bold">资金闭环已平衡</span>
                      <span className="text-emerald-700/60">·</span>
                      <span>可用资金池 ¥{formatYuan(fundingSummary.available_funding_pool)}</span>
                      <span className="text-emerald-700/60">·</span>
                      <span>计划买入 ¥{formatYuan(fundingSummary.executable_buy_amount)}</span>
                    </div>
                  )}
                </div>
              )}
            </div>

            {gc && (gc.before.proxy_extrapolated_warning || gc.after.proxy_extrapolated_warning) && (
              <div
                data-testid="rebalance-proxy-warning"
                className="text-[11px] text-slate-500 pt-1 border-t border-slate-200/70"
              >
                <strong className="text-slate-600">回测代理外推提示：</strong>
                {gc.before.proxy_extrapolated_warning || gc.after.proxy_extrapolated_warning}
              </div>
            )}
          </div>
        )}
      </section>

      {/* 至多 1 条条件高优提醒条（效用门控 / 取舍降级 / 7天持有期锁仓） */}
      {primaryCalloutKind === 'age_lock' && renderAgeAdvisoryBanner()}
      {primaryCalloutKind === 'utility_gate' && renderUtilityGateBanner()}
      {primaryCalloutKind === 'tradeoff' && renderTradeoffBanner()}
      {primaryCalloutKind === 'age_soft' && renderAgeAdvisoryBanner()}

      {/* ==================== Layer 2：行动优先三页签工作区 ==================== */}
      <div
        data-testid="rebalance-workspace-tabs"
        className="inst-panel rounded-xl px-4 flex items-center justify-between gap-3 border-b border-slate-200"
      >
        <div
          className="flex items-center gap-5 overflow-x-auto no-scrollbar"
          role="tablist"
          aria-label="调仓工作区视图"
        >
          {[
            {
              id: 'execute' as WorkspaceTab,
              label: '今日执行清单',
              badge: actionableList.length > 0 ? `${actionableList.length} 笔` : '今日无需操作',
              badgeCls:
                actionableList.length > 0
                  ? 'bg-[#0B192C] text-white'
                  : 'bg-emerald-50 text-emerald-700 border border-emerald-200',
            },
            {
              id: 'diagnosis' as WorkspaceTab,
              label: '深度诊断与劝诫',
              badge: diagnosisBadgeText,
              badgeCls:
                activeDiagnosis?.top_conflicts && activeDiagnosis.top_conflicts.length > 0
                  ? 'bg-rose-50 text-rose-800 border border-rose-200'
                  : 'bg-slate-100 text-slate-600 border border-slate-200',
            },
            {
              id: 'tools' as WorkspaceTab,
              label: '新钱定投 & 费率工具',
              badge: splitNeededPlans.length > 0 ? `DCA · ${splitNeededPlans.length}只限购` : 'DCA · 限购 · A/C',
              badgeCls:
                splitNeededPlans.length > 0
                  ? 'bg-amber-50 text-amber-900 border border-amber-300'
                  : 'bg-slate-100 text-slate-600 border border-slate-200',
            },
          ].map((tab, idx) => {
            const active = workspaceTab === tab.id;
            return (
              <button
                key={tab.id}
                id={`rebalance-tab-${tab.id}`}
                data-testid={`rebalance-tab-${tab.id}`}
                type="button"
                role="tab"
                aria-selected={active}
                aria-controls={`rebalance-panel-${tab.id}`}
                tabIndex={active ? 0 : -1}
                data-active={active}
                onClick={() => setWorkspaceTab(tab.id)}
                onKeyDown={(e) => handleTabKeyDown(e, idx)}
                className="inst-subtab inline-flex items-center gap-1.5"
              >
                <span>{tab.label}</span>
                <span className={`px-1.5 py-0.2 rounded text-[10px] font-semibold tabular-nums ${tab.badgeCls}`}>
                  {tab.badge}
                </span>
              </button>
            );
          })}
        </div>

        <div className="hidden md:flex items-center gap-2 text-[11px] shrink-0 tabular-nums">
          {saveStatus === 'saving' && <span className="text-slate-400">正在保存...</span>}
          {saveStatus === 'saved' && (
            <span className="font-semibold text-emerald-700 inline-flex items-center gap-1">
              <Check className="w-3 h-3" />
              已存本机 {lastSavedTime}
            </span>
          )}
          {saveStatus === 'error' && <span className="font-semibold text-red-600">保存失败</span>}
          <span className="font-mono font-semibold px-2 py-0.5 rounded bg-slate-100 text-slate-700">
            已打卡 {doneCount}/{actionableList.length}
          </span>
        </div>
      </div>

      {/* ==================== Tab 1：今日执行清单（默认首屏） ==================== */}
      <div
        id="rebalance-panel-execute"
        role="tabpanel"
        aria-labelledby="rebalance-tab-execute"
        hidden={workspaceTab !== 'execute'}
        className={workspaceTab === 'execute' ? 'space-y-3 fade-in' : 'hidden'}
      >
        {/* 紧凑单行 3 步摘要胶囊条 */}
        <div className="flex flex-wrap items-center justify-between gap-2 text-[11.5px] tabular-nums">
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => {
                if (tailCount > 0) {
                  setShowTails(true);
                  setTimeout(() => tailDetailsRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 30);
                }
              }}
              className={`px-2.5 py-1 rounded-lg border text-left inline-flex items-center gap-1.5 transition-colors ${
                tailCount > 0
                  ? 'bg-amber-50/70 border-amber-200 text-amber-950 hover:bg-amber-100/70 cursor-pointer'
                  : 'bg-white border-slate-200 text-slate-500 cursor-default'
              }`}
            >
              <span className="font-mono text-[10px] font-bold text-slate-500">STEP 01</span>
              <span className="font-semibold">清理尾仓 {tailCount} 只</span>
              {tailCount > 0 && <span className="text-amber-800">· ¥{formatYuan(tailCash)}</span>}
            </button>

            <button
              type="button"
              onClick={() => {
                if (cToAOpportunities.length > 0) {
                  setShowCToA(true);
                  setTimeout(() => cToADetailsRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 30);
                }
              }}
              className={`px-2.5 py-1 rounded-lg border text-left inline-flex items-center gap-1.5 transition-colors ${
                cCount > 0
                  ? 'bg-blue-50 border-blue-200 text-blue-900 hover:bg-blue-100/70 cursor-pointer'
                  : cToAOpportunities.length > 0
                    ? 'bg-white border-slate-200 text-slate-700 hover:bg-slate-50 cursor-pointer'
                    : 'bg-white border-slate-200 text-slate-500 cursor-default'
              }`}
            >
              <span className="font-mono text-[10px] font-bold text-slate-500">STEP 02</span>
              <span className="font-semibold">C转A {cCount} 笔</span>
              {cCount === 0 && cToABlockedCount > 0 && (
                <span className="text-[10.5px] text-slate-400">({cToABlockedCount}组已拦截)</span>
              )}
            </button>

            <button
              type="button"
              onClick={() => executionCardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })}
              className={`px-2.5 py-1 rounded-lg border text-left inline-flex items-center gap-1.5 transition-colors cursor-pointer ${
                coreCount > 0
                  ? 'bg-white border-slate-300 text-slate-900 hover:bg-slate-50'
                  : 'bg-white border-slate-200 text-slate-500'
              }`}
            >
              <span className="font-mono text-[10px] font-bold text-slate-500">STEP 03</span>
              <span className="font-semibold">核心调仓 {coreCount} 笔</span>
              {coreCount > 0 && (
                <span className="text-[10.5px] text-slate-500">
                  (卖 {coreSellCount} / 买 {coreBuyCount})
                </span>
              )}
            </button>
          </div>

          <div className="flex md:hidden items-center gap-2 text-[11px]">
            {saveStatus === 'saved' && <span className="text-emerald-700 font-semibold">已存 {lastSavedTime}</span>}
            <span className="font-mono font-semibold px-2 py-0.5 rounded bg-white border border-slate-200 text-slate-700">
              已打卡 {doneCount}/{actionableList.length}
            </span>
          </div>
        </div>

        {/* 主执行清单卡片：先卖回笼 → 再买配置 */}
        <section ref={executionCardRef} className="inst-panel rounded-xl overflow-hidden">
          {/* 现金闭环速览头 */}
          <div className="px-4 py-2.5 border-b border-slate-200 bg-slate-50/80 flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="font-bold text-slate-900">
              今日建议执行清单
              <span className="ml-2 text-[11px] font-normal text-slate-500">
                按先卖后买排序 · 勾选即保存至本机
              </span>
            </div>
            {(phase1SellItems.length > 0 || phase2BuyItems.length > 0 || tailCount > 0) && (
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] tabular-nums">
                {totalSellRecovery > 0 && (
                  <span className="text-emerald-700 font-semibold">
                    卖出回笼 ¥{formatYuan(totalSellRecovery)}
                  </span>
                )}
                {fundingSummary && fundingSummary.available_cash > 0 && (
                  <>
                    {totalSellRecovery > 0 && <span className="text-slate-300">+</span>}
                    <span className="text-slate-600">现金 ¥{formatYuan(fundingSummary.available_cash)}</span>
                  </>
                )}
                {(totalSellRecovery > 0 || (fundingSummary && fundingSummary.available_cash > 0)) && (
                  <ArrowRight className="w-3 h-3 text-slate-400" aria-hidden="true" />
                )}
                <span className="text-[#C81E1E] font-semibold">计划买入 ¥{formatYuan(phase2BuySubtotal)}</span>
              </div>
            )}
          </div>

          {actionableList.length === 0 ? (
            <div className="p-8 text-center text-xs text-slate-500 space-y-2.5">
              <div>
                {showAgeAdvisory &&
                ageAdvisory &&
                (ageAdvisory.all_under_7d_placeholder || ageAdvisory.blocked_sell_count > 0)
                  ? '当前可执行买卖清单为空，原因是未满 7 天惩罚拦截锁住了卖出回笼资金。请点击上方「校准持有天数解锁」还原老仓真实持有天数。'
                  : '当前组合处于目标安全缓冲区内，今日无需买卖操作。'}
              </div>
              <HumanisticQuote context="idle_hold" allowRefresh />
            </div>
          ) : (
            <div>
              {nonTailItems.length === 0 && tailCount > 0 && (
                <div className="px-4 py-3 text-xs text-slate-600 bg-slate-50/40 border-b border-slate-100">
                  核心仓位均在安全缓冲区间内，今日仅需按下方「碎片尾仓清理」归拢零散尾仓。
                </div>
              )}

              {/* Phase 1：先卖出回笼 */}
              {phase1SellItems.length > 0 && (
                <div data-testid="rebalance-phase-sell">
                  <div className="px-4 py-2 bg-emerald-50/60 border-y border-emerald-200/70 border-l-4 border-l-emerald-600 flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex items-center gap-2">
                      <span className="font-bold text-emerald-950">Phase 1 · 先卖出回笼</span>
                      <span className="px-1.5 py-0.5 rounded bg-emerald-100 text-emerald-800 text-[10.5px] font-bold tabular-nums">
                        {phase1SellItems.length} 笔
                      </span>
                      <span className="hidden sm:inline text-[11px] text-emerald-800/80">
                        建议 15:00 前提交赎回以锁定当日净值
                      </span>
                    </div>
                    <div className="tabular-nums text-right">
                      <span className="font-extrabold text-emerald-800">
                        预计回笼 ¥{formatYuan(phase1SellSubtotal)}
                      </span>
                      {tailCount > 0 && (
                        <span className="ml-2 text-[11px] text-emerald-700/80">
                          (另含尾仓 ¥{formatYuan(tailCash)})
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="divide-y divide-slate-100">
                    {phase1SellItems.map((entry) => renderExecutionRow(entry, 'sell'))}
                  </div>
                </div>
              )}

              {/* Phase 2：再买入配置 */}
              {phase2BuyItems.length > 0 && (
                <div data-testid="rebalance-phase-buy">
                  <div className="px-4 py-2 bg-rose-50/55 border-y border-rose-200/70 border-l-4 border-l-[#C81E1E] flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex items-center gap-2">
                      <span className="font-bold text-rose-950">Phase 2 · 再买入配置</span>
                      <span className="px-1.5 py-0.5 rounded bg-rose-100 text-[#C81E1E] text-[10.5px] font-bold tabular-nums">
                        {phase2BuyItems.length} 笔
                      </span>
                      {buySplitCount > 0 && (
                        <span className="px-1.5 py-0.5 rounded bg-amber-100 border border-amber-300 text-amber-900 text-[10.5px] font-semibold">
                          含 {buySplitCount} 只限购分批
                        </span>
                      )}
                    </div>
                    <div className="tabular-nums font-extrabold text-[#C81E1E]">
                      计划买入 ¥{formatYuan(phase2BuySubtotal)}
                    </div>
                  </div>
                  <div className="divide-y divide-slate-100">
                    {phase2BuyItems.map((entry) => renderExecutionRow(entry, 'buy'))}
                  </div>
                </div>
              )}
            </div>
          )}

          {/* 渐进式披露 1：碎片尾仓清理（默认收起） */}
          {tailCount > 0 && (
            <details
              ref={tailDetailsRef}
              open={showTails}
              onToggle={(e) => setShowTails(e.currentTarget.open)}
              className="border-t border-slate-200 group"
            >
              <summary className="list-none [&::-webkit-details-marker]:hidden px-4 py-2.5 flex items-center justify-between gap-2 text-xs font-semibold text-amber-950 bg-amber-50/45 hover:bg-amber-50 cursor-pointer select-none">
                <span className="inline-flex items-center gap-1.5">
                  <ChevronRight className="w-3.5 h-3.5 shrink-0 transition-transform group-open:rotate-90" />
                  <span>
                    碎片尾仓清理（{tailCount} 只 · 回收 ¥{formatYuan(tailCash)}）
                  </span>
                </span>
                <span className="text-[11px] text-amber-800 whitespace-nowrap shrink-0">满 7 天免罚费</span>
              </summary>
              <div className="divide-y divide-slate-100 bg-slate-50/40 border-t border-slate-200/70">
                {tailItems.map(({ code, name, amount }) => {
                  const done = checkedSet.has(code);
                  const showName = hasDistinctFundName(name, code);
                  return (
                    <label
                      key={`tail-${code}`}
                      className={`px-4 py-2 flex items-center justify-between gap-3 cursor-pointer text-xs hover:bg-slate-100/70 ${
                        done ? 'opacity-50 line-through' : ''
                      }`}
                    >
                      <span className="flex items-center gap-2.5 min-w-0">
                        <input
                          type="checkbox"
                          checked={done}
                          onChange={() => void toggleCheck(code, amount)}
                          className="w-3.5 h-3.5 accent-[#0A1628] shrink-0"
                        />
                        <button
                          type="button"
                          onClick={(e) => {
                            e.preventDefault();
                            openInspector(code);
                          }}
                          className="font-medium text-slate-800 hover:text-blue-700 hover:underline truncate cursor-pointer text-left"
                        >
                          {showName ? name : code}
                        </button>
                        {showName && <span className="font-mono text-[11px] text-slate-400 shrink-0">{code}</span>}
                      </span>
                      <span className="font-mono font-semibold text-emerald-700 tabular-nums shrink-0">
                        卖出 ¥{Math.abs(amount).toFixed(2)}
                      </span>
                    </label>
                  );
                })}
              </div>
            </details>
          )}

          {/* 渐进式披露 2：维持不动的核心持仓（默认收起） */}
          {holdCount > 0 && (
            <details
              open={showHold}
              onToggle={(e) => setShowHold(e.currentTarget.open)}
              className="border-t border-slate-200 group"
            >
              <summary className="list-none [&::-webkit-details-marker]:hidden px-4 py-2.5 flex items-center justify-between text-xs text-slate-600 hover:bg-slate-50 cursor-pointer select-none">
                <span className="inline-flex items-center gap-1.5">
                  <ChevronRight className="w-3.5 h-3.5 shrink-0 transition-transform group-open:rotate-90" />
                  <span>维持不动的核心持仓（{holdCount} 只，偏差在安全缓冲内）</span>
                </span>
                <span className="text-[11px] text-slate-400">点击展开</span>
              </summary>
              <div className="px-4 py-3 border-t border-slate-100 flex flex-wrap gap-1.5 bg-slate-50/30">
                {(data?.buffer_hold?.items || []).map((it, idx) => {
                  const code = String(it.fund_code || it.code || '');
                  const name = String(it.fund_name || it.name || code);
                  const showName = hasDistinctFundName(name, code);
                  return (
                    <button
                      key={`${code}-${idx}`}
                      type="button"
                      onClick={() => openInspector(code)}
                      className="px-2 py-1 rounded bg-white border border-slate-200 hover:border-blue-300 hover:bg-blue-50/50 text-xs text-slate-700 cursor-pointer"
                    >
                      {showName ? (
                        <>
                          {name} <span className="font-mono text-slate-400">{code}</span>
                        </>
                      ) : (
                        <span className="font-mono">{code}</span>
                      )}
                    </button>
                  );
                })}
              </div>
            </details>
          )}

          {/* 渐进式披露 3：C→A 省费诊断（0 笔可执行 / 全部拦截时默认折叠） */}
          {cToAOpportunities.length > 0 && (
            <details
              ref={cToADetailsRef}
              data-testid="rebalance-c-to-a-opportunities"
              open={showCToA}
              onToggle={(e) => setShowCToA(e.currentTarget.open)}
              className="border-t border-slate-200 group"
            >
              <summary className="list-none [&::-webkit-details-marker]:hidden px-4 py-2.5 flex items-center justify-between gap-2 text-xs text-blue-950 bg-blue-50/40 hover:bg-blue-50/80 cursor-pointer select-none">
                <span className="inline-flex items-center gap-1.5 font-semibold">
                  <ChevronRight className="w-3.5 h-3.5 shrink-0 transition-transform group-open:rotate-90" />
                  <span>
                    C→A 费率诊断（{cToAOpportunities.length} 组
                    {cToABlockedCount > 0 ? ` · ${cToABlockedCount} 组已拦截` : ''}
                    {cToAOpenCount > 0 ? ` · ${cToAOpenCount} 组可参考` : ''}，点击展开）
                  </span>
                </span>
                <span className="text-[11px] text-blue-700/80 whitespace-nowrap shrink-0">
                  {cCount > 0 ? `可执行 ${cCount} 笔` : '当前 0 笔需换仓'}
                </span>
              </summary>
              {renderCToAListBody()}
            </details>
          )}
        </section>

        {/* 底部单行陪伴与诊断摘要条（点击一键直达 Tab 2 完整 6 维诊断） */}
        {(activeDiagnosis || data?.advisory_narrative) && (
          <div
            data-testid="rebalance-companion-bar"
            className="inst-panel rounded-xl px-4 py-2.5 flex flex-col sm:flex-row sm:items-center justify-between gap-2.5 text-xs bg-slate-50/70"
          >
            <div className="flex items-center gap-2 min-w-0 flex-1">
              {activeDiagnosis?.behavioral_diagnosis?.recommended_tone === 'empathic' ? (
                <HeartHandshake className="w-4 h-4 text-amber-700 shrink-0" />
              ) : (
                <Sparkles className="w-4 h-4 text-blue-700 shrink-0" />
              )}
              <span className="px-2 py-0.5 rounded bg-white border border-slate-200 text-[10.5px] font-semibold text-slate-800 shrink-0">
                {diagnosisBadgeText}
              </span>
              <span className="text-slate-600 truncate" title={companionSummaryText}>
                {companionSummaryText}
              </span>
            </div>
            <button
              type="button"
              onClick={() => setWorkspaceTab('diagnosis')}
              className="inline-flex items-center gap-1 text-blue-700 hover:text-blue-800 font-semibold text-[11.5px] shrink-0 cursor-pointer self-end sm:self-auto"
            >
              <span>查看完整 6 维诊断与劝诫</span>
              <ArrowUpRight className="w-3.5 h-3.5" />
            </button>
          </div>
        )}
      </div>

      {/* ==================== Tab 2：深度诊断与劝诫 ==================== */}
      <div
        id="rebalance-panel-diagnosis"
        role="tabpanel"
        aria-labelledby="rebalance-tab-diagnosis"
        hidden={workspaceTab !== 'diagnosis'}
        className={workspaceTab === 'diagnosis' ? 'space-y-3 fade-in' : 'hidden'}
      >
        {/* 若 Layer 1 的单一预警位已被强 7 天锁仓占用，则在此处补显效用门控 / 取舍说明确保无遗漏 */}
        {primaryCalloutKind === 'age_lock' && hasUtilityGate && renderUtilityGateBanner('-diag')}
        {primaryCalloutKind === 'age_lock' && hasTradeoffNote && renderTradeoffBanner('-diag')}

        {activeDiagnosis ? (
          <div className="space-y-2.5" data-testid="rebalance-account-diagnosis-wrapper">
            <AccountDiagnosisCard diagnosis={activeDiagnosis} scopeLabel="首席投顾多维调仓诊断" />
            {data?.advisory_narrative?.valuation_data_warning && (
              <div className="rounded-lg border border-amber-200 bg-amber-50/70 px-3.5 py-2 text-[11.5px] text-amber-900 leading-relaxed">
                {data.advisory_narrative.valuation_data_warning}
              </div>
            )}
            {data?.advisory_narrative?.account_profile?.tier_mismatch && (
              <div className="rounded-lg border border-amber-200 bg-amber-50/55 px-3.5 py-2 text-[11.5px] text-amber-900 flex flex-wrap items-center justify-between gap-2">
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
                        {
                          (data.operation_care_quote || data.humanistic_care || data.advisory_narrative.humanistic_care)
                            ?.tag
                        }
                      </span>
                      <span>
                        {
                          (data.operation_care_quote || data.humanistic_care || data.advisory_narrative.humanistic_care)
                            ?.quote
                        }
                      </span>
                    </div>
                  </div>
                )}
            </div>
          </section>
        ) : (
          <div className="inst-panel rounded-xl p-6 text-center text-xs text-slate-500 space-y-2">
            <div>当前账户暂无可展示的 6 维深度诊断记录。</div>
            {careEnabled && <HumanisticQuote context="operation_rebalance" allowRefresh />}
          </div>
        )}

        {/* 完整 C→A 费率诊断参考 */}
        {cToAOpportunities.length > 0 && (
          <section className="inst-panel rounded-xl overflow-hidden">
            <div className="px-4 py-2.5 bg-blue-50/60 border-b border-slate-200 flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="font-bold text-blue-950">
                C→A 省费与真实费率诊断参考（{cToAOpportunities.length} 组）
              </span>
              <span className="text-[11px] text-blue-800">
                可参考 {cToAOpenCount} 组 · 已拦截 {cToABlockedCount} 组
              </span>
            </div>
            {renderCToAListBody()}
          </section>
        )}
      </div>

      {/* ==================== Tab 3：新钱定投 & 费率工具 ==================== */}
      <div
        id="rebalance-panel-tools"
        role="tabpanel"
        aria-labelledby="rebalance-tab-tools"
        hidden={workspaceTab !== 'tools'}
        className={workspaceTab === 'tools' ? 'space-y-4 fade-in' : 'hidden'}
      >
        {/* 增量新钱定投方案（DCA · 严格与 Tab 1 目标来源同频） */}
        <section className="inst-panel rounded-xl p-4 sm:p-5 space-y-3.5">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2.5">
            <div className="space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-xs font-bold text-slate-900">增量新钱补齐偏离（不卖老基金 · 智能定投）</h2>
                <span className="px-2 py-0.5 rounded bg-blue-50 border border-blue-200 text-[10px] font-semibold text-blue-800">
                  已对齐：
                  {targetSource === 'full_market_solved'
                    ? `实验室方案（${effTier}·${effFundCount}只）`
                    : `稳健低换手（${effTier}）`}
                </span>
              </div>
              <p className="text-[11px] text-slate-500">
                {dcaSummary || '输入本月新增资金，自动按当前选定目标组合优先补齐低配核心底仓'}
              </p>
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
          ) : dcaItems.length === 0 ? (
            <div className="text-xs text-slate-500 py-2">当前暂无需要补齐的新钱分配建议。</div>
          ) : (
            <>
              {/* 手机端 (<640px) 增量定投紧凑卡片视图 */}
              <div
                className="sm:hidden divide-y divide-slate-200 border border-slate-200 rounded-lg bg-white"
                data-testid="dca-mobile-cards"
              >
                {dcaItems.map((d) => {
                  const showName = hasDistinctFundName(d.fund_name, d.fund_code);
                  return (
                    <button
                      key={`m-${d.fund_code}`}
                      type="button"
                      onClick={() => openInspector(d.fund_code)}
                      className="w-full text-left p-3 space-y-1.5 hover:bg-blue-50/30 cursor-pointer tabular-nums"
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          {showName ? (
                            <>
                              <div className="text-xs font-bold text-slate-900 truncate">{d.fund_name}</div>
                              <div className="text-[11px] font-mono text-slate-400">{d.fund_code}</div>
                            </>
                          ) : (
                            <div className="text-xs font-bold font-mono text-slate-900">{d.fund_code}</div>
                          )}
                        </div>
                        <div className="text-right shrink-0">
                          <div className="text-sm font-extrabold font-mono text-slate-900">
                            ¥{formatYuan(d.amount)}
                          </div>
                          <div className="text-[11px] font-semibold text-blue-700">
                            目标 {d.weight_pct !== undefined ? `${d.weight_pct.toFixed(1)}%` : '--'}
                          </div>
                        </div>
                      </div>
                      <p className="text-[11px] text-slate-500 leading-relaxed">{d.reason}</p>
                    </button>
                  );
                })}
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
                    {dcaItems.map((d) => {
                      const showName = hasDistinctFundName(d.fund_name, d.fund_code);
                      return (
                        <tr
                          key={d.fund_code}
                          onClick={() => openInspector(d.fund_code)}
                          className="hover:bg-blue-50/30 cursor-pointer"
                        >
                          <td className="py-2 px-3">
                            {showName ? (
                              <>
                                <span className="font-semibold text-slate-900 hover:text-blue-700">
                                  {d.fund_name}
                                </span>{' '}
                                <span className="font-mono text-[11px] text-slate-400">{d.fund_code}</span>
                              </>
                            ) : (
                              <span className="font-mono font-semibold text-slate-900 hover:text-blue-700">
                                {d.fund_code}
                              </span>
                            )}
                          </td>
                          <td className="py-2 px-3 text-right font-bold text-slate-900">
                            ¥{formatYuan(d.amount)}
                          </td>
                          <td className="py-2 px-3 text-right text-blue-700 font-semibold">
                            {d.weight_pct !== undefined ? `${d.weight_pct.toFixed(1)}%` : '--'}
                          </td>
                          <td className="py-2 px-3 text-slate-500">{d.reason}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </section>

        {/* 交易摩擦三合一工具区 */}
        <section className="grid grid-cols-1 lg:grid-cols-3 gap-4">
          {/* 1. 大额限购拆单（高亮需拆单标的，将单日买完标的折叠汇总为 1 行） */}
          <div className="inst-panel rounded-xl p-4 space-y-2.5">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <CalendarClock className="w-4 h-4 text-slate-700" />
                <h2 className="text-xs font-bold text-slate-900">大额限购分批买入计划</h2>
              </div>
              {splitNeededPlans.length > 0 && (
                <span className="px-1.5 py-0.5 rounded bg-amber-100 border border-amber-300 text-[10px] font-bold text-amber-900">
                  {splitNeededPlans.length} 只限购
                </span>
              )}
            </div>

            {quotaPlans.length === 0 ? (
              <p className="text-xs text-slate-500">当前买入清单暂无限购拆单需求，可单日完成配置。</p>
            ) : (
              <div className="space-y-2 text-xs">
                {splitNeededPlans.length > 0 ? (
                  splitNeededPlans.map((q) => (
                    <div
                      key={q.fund_code}
                      className="p-2.5 rounded-lg bg-amber-50/65 border border-amber-200 space-y-1"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <button
                          type="button"
                          onClick={() => openInspector(q.fund_code)}
                          className="font-bold text-slate-900 hover:text-blue-700 truncate cursor-pointer text-left"
                        >
                          {hasDistinctFundName(q.fund_name, q.fund_code) ? q.fund_name : q.fund_code}
                        </button>
                        <span className="px-1.5 py-0.5 rounded text-[10px] font-bold bg-amber-100 text-amber-900 border border-amber-300 shrink-0">
                          分 {q.days_needed} 日
                        </span>
                      </div>
                      <div className="text-[11px] text-amber-950/80 tabular-nums">
                        计划买入 ¥{Number(q.total_amount || 0).toLocaleString()}
                        {q.daily_limit ? ` · 日限 ¥${Number(q.daily_limit).toLocaleString()}` : ''}
                      </div>
                    </div>
                  ))
                ) : (
                  <div className="rounded-lg border border-emerald-200 bg-emerald-50/60 px-3 py-2 text-[11.5px] text-emerald-900 flex items-center gap-1.5">
                    <ShieldCheck className="w-3.5 h-3.5 text-emerald-700 shrink-0" />
                    <span>全部 {singleDayPlans.length} 只买入标的均可单日买完，无需分批拆单。</span>
                  </div>
                )}

                {singleDayPlans.length > 0 && (
                  <details className="rounded-lg border border-slate-200 bg-slate-50/60 group">
                    <summary className="list-none [&::-webkit-details-marker]:hidden px-2.5 py-1.5 flex items-center justify-between text-[11px] text-slate-600 cursor-pointer select-none">
                      <span className="inline-flex items-center gap-1">
                        <ChevronRight className="w-3 h-3 transition-transform group-open:rotate-90" />
                        <span>
                          {splitNeededPlans.length > 0
                            ? `其余 ${singleDayPlans.length} 只均可单日买完`
                            : `查看 ${singleDayPlans.length} 只单日买完明细`}
                        </span>
                      </span>
                      <span className="text-[10px] text-emerald-700 font-semibold">无限购</span>
                    </summary>
                    <div className="px-2.5 pb-2 pt-1 border-t border-slate-200/70 space-y-1 text-[11px] tabular-nums">
                      {singleDayPlans.map((q) => (
                        <div key={q.fund_code} className="flex items-center justify-between gap-2 text-slate-600">
                          <span className="truncate">
                            {hasDistinctFundName(q.fund_name, q.fund_code) ? q.fund_name : q.fund_code}
                          </span>
                          <span className="font-mono shrink-0 text-slate-800">
                            ¥{Number(q.total_amount || 0).toLocaleString()}
                          </span>
                        </div>
                      ))}
                    </div>
                  </details>
                )}
              </div>
            )}
          </div>

          {/* 2. 宏观分红方式建议 */}
          <div className="inst-panel rounded-xl p-4 space-y-2.5">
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
              {divAdvice?.summary ||
                '低估区间优先选择「红利再投资」免申购费滚份额，高估区间选择「现金分红」落袋为安。'}
            </p>
          </div>

          {/* 3. A/C 类份额费率精算器 */}
          <div className="inst-panel rounded-xl p-4 space-y-2.5 text-xs">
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
                {recommendA
                  ? `优选 A类（省 ¥${(costC - costA).toFixed(1)}）`
                  : `优选 C类（省 ¥${(costA - costC).toFixed(1)}）`}
              </span>
            </div>
          </div>
        </section>
      </div>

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
