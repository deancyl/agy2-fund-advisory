import { useEffect, useId, useMemo, useState } from 'react';
import {
  Trash2,
  Plus,
  ArrowRight,
  Search,
  AlertTriangle,
  Download,
  Pencil,
  Check,
  X,
  Scale,
  ShieldAlert,
  Layers,
  ArrowUpDown,
  ReceiptText,
  FileCheck2,
  Upload,
  CheckSquare,
  Square,
  Clock,
  Database,
  RefreshCw,
} from 'lucide-react';
import {
  api,
  type CashflowSummaryResponse,
  type ConsolidatedLedgersResponse,
  type ExposureResponse,
  type HoldingRow,
  type RiskCheckResponse,
  type TakeProfitSummary,
  type ThreeWayAttribution,
  type ValuationCalibrationSummary,
} from '../api/client';
import { useWorkbench } from '../context/WorkbenchContext';
import { ExposureCharts } from '../components/charts/ExposureCharts';
import { MetricTooltip } from '../components/MetricTooltip';
import { CashflowModal } from '../components/CashflowModal';
import { QuickAddHoldingModal } from '../components/QuickAddHoldingModal';
import { BulkHoldingDaysModal } from '../components/BulkHoldingDaysModal';
import { NumericInput } from '../components/NumericInput';
import { HumanisticQuote } from '../components/HumanisticQuote';
import { AccountDiagnosisCard } from '../components/AccountDiagnosisCard';
import { PrivateFourDimAuditCard } from '../components/PrivateFourDimAuditCard';
import { exportFileNativeOrWeb } from '../utils/androidNative';

type HoldingSubTab = 'list' | 'exposure' | 'stress' | 'audit' | 'consolidated';
type SortField = 'market_value' | 'day_chg' | 'floating_pnl_pct' | 'holding_days';

export function HoldingsPage() {
  const {
    overview,
    activeLedgerId,
    currentLedger,
    refreshTick,
    openDataCenter,
    setActiveTab,
    notifyDataMutated,
    openInspector,
    openConfirm,
    pushToast,
  } = useWorkbench();

  const isDemoLedger = Boolean(currentLedger?.is_demo);
  const ledgerName = currentLedger?.name || activeLedgerId;
  const tableCaptionId = useId();

  const [subTab, setSubTab] = useState<HoldingSubTab>('list');
  const [holdings, setHoldings] = useState<HoldingRow[]>([]);
  const [tpSummary, setTpSummary] = useState<TakeProfitSummary | null>(null);
  const [cashflowSummary, setCashflowSummary] = useState<CashflowSummaryResponse | null>(null);
  const [cashflowModalOpen, setCashflowModalOpen] = useState(false);
  const [loading, setLoading] = useState(true);
  const [exposure, setExposure] = useState<ExposureResponse | null>(null);
  const [expLoading, setExpLoading] = useState(true);
  const [riskCheck, setRiskCheck] = useState<RiskCheckResponse | null>(null);
  const [overlap, setOverlap] = useState<Record<string, unknown>>({});
  const [stress, setStress] = useState<Record<string, unknown>>({});
  const [shadowComp, setShadowComp] = useState<Record<string, unknown>>({});
  const [forwardAudit, setForwardAudit] = useState<Record<string, unknown>>({});
  const [threeWayAttr, setThreeWayAttr] = useState<ThreeWayAttribution | null>(null);
  const [valCalSummary, setValCalSummary] = useState<ValuationCalibrationSummary | null>(null);
  const [recentAuditLogs, setRecentAuditLogs] = useState<Array<Record<string, unknown>>>([]);
  const [freezing, setFreezing] = useState(false);
  const [consolidated, setConsolidated] = useState<ConsolidatedLedgersResponse | null>(null);
  const [loadingConsolidated, setLoadingConsolidated] = useState(false);

  const [tableView, setTableView] = useState<'holdings' | 'reconcile'>('holdings');
  const [query, setQuery] = useState('');
  const [tierFilter, setTierFilter] = useState<'all' | 'core' | 'tail'>('all');
  const [sortField, setSortField] = useState<SortField>('market_value');
  const [sortAsc, setSortAsc] = useState(false);

  // 快捷新增 & 批量管理 & 持有天数校准 / 历史净值补齐状态
  const [quickAddOpen, setQuickAddOpen] = useState(false);
  const [bulkDaysOpen, setBulkDaysOpen] = useState(false);
  const [quickCalibrating, setQuickCalibrating] = useState(false);
  const [syncingNav, setSyncingNav] = useState(false);
  const [batchMode, setBatchMode] = useState(false);
  const [selectedCodes, setSelectedCodes] = useState<string[]>([]);
  const [batchDeleting, setBatchDeleting] = useState(false);

  // 双模行内编辑状态（支持「按金额+盈亏」与「按份额+成本」+ 持有天数）
  const [editingCode, setEditingCode] = useState<string | null>(null);
  const [editMode, setEditMode] = useState<'amount' | 'shares'>('amount');
  const [editAmount, setEditAmount] = useState<number>(0);
  const [editPnl, setEditPnl] = useState<number>(0);
  const [editShares, setEditShares] = useState<number>(0);
  const [editCost, setEditCost] = useState<number>(1);
  const [editDays, setEditDays] = useState<number>(30);
  const [savingEdit, setSavingEdit] = useState(false);

  useEffect(() => {
    if (!activeLedgerId) return;
    let alive = true;
    setLoading(true);
    setExpLoading(true);
    api
      .getHoldings(activeLedgerId)
      .then((res) => {
        if (alive) {
          setHoldings(res.items || []);
          setTpSummary(res.take_profit_summary || null);
          setValCalSummary(res.valuation_calibration_summary || null);
        }
      })
      .catch(() => {})
      .finally(() => {
        if (alive) setLoading(false);
      });
    api
      .getLedgerCashflows(activeLedgerId)
      .then((res) => {
        if (alive) setCashflowSummary(res);
      })
      .catch(() => {});
    api
      .getDiagnoseExposure(activeLedgerId)
      .then((res) => {
        if (alive) setExposure(res);
      })
      .catch(() => {})
      .finally(() => {
        if (alive) setExpLoading(false);
      });
    api
      .getDiagnoseRiskCheck(activeLedgerId)
      .then((res) => {
        if (alive) setRiskCheck(res);
      })
      .catch(() => {});
    api
      .getDiagnoseOverlap(activeLedgerId)
      .then((res) => {
        if (alive) setOverlap(res || {});
      })
      .catch(() => {});
    api
      .getDiagnoseStress(activeLedgerId)
      .then((res) => {
        if (alive) setStress(res || {});
      })
      .catch(() => {});
    api
      .getAuditTrackers(activeLedgerId)
      .then((res) => {
        if (alive) {
          setShadowComp((res?.shadow_tracker || {}) as Record<string, unknown>);
          setForwardAudit((res?.forward_audit || {}) as Record<string, unknown>);
          setThreeWayAttr(res?.three_way_attribution || null);
          setRecentAuditLogs(Array.isArray(res?.recent_logs) ? res.recent_logs : []);
        }
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [activeLedgerId, refreshTick]);

  useEffect(() => {
    if (subTab !== 'consolidated') return;
    let alive = true;
    setLoadingConsolidated(true);
    api
      .getConsolidatedLedgers()
      .then((res) => {
        if (alive) setConsolidated(res);
      })
      .catch(() => {})
      .finally(() => {
        if (alive) setLoadingConsolidated(false);
      });
    return () => {
      alive = false;
    };
  }, [subTab, refreshTick]);

  const tailCount = useMemo(() => holdings.filter((h) => Number(h.market_value ?? 0) < 200).length, [holdings]);

  const dataHealth = overview?.data_health;
  const under7dCount = useMemo(() => {
    if (typeof dataHealth?.under_7d_count === 'number') return dataHealth.under_7d_count;
    return holdings.filter((h) => Number(h.holding_days ?? 0) < 7).length;
  }, [dataHealth?.under_7d_count, holdings]);

  const allUnder7dPlaceholder = useMemo(() => {
    if (typeof dataHealth?.all_under_7d_placeholder === 'boolean') return dataHealth.all_under_7d_placeholder;
    return holdings.length > 0 && under7dCount / holdings.length >= 0.8;
  }, [dataHealth?.all_under_7d_placeholder, holdings.length, under7dCount]);

  const lakehouseCoveragePct =
    typeof dataHealth?.lakehouse_coverage_pct === 'number'
      ? dataHealth.lakehouse_coverage_pct
      : typeof overview?.data_freshness?.lakehouse_coverage_pct === 'number'
      ? overview.data_freshness.lakehouse_coverage_pct
      : null;
  const missingNavCodes = dataHealth?.missing_nav_codes || [];
  const needsNavBackfill =
    holdings.length > 0 &&
    (missingNavCodes.length > 0 || (lakehouseCoveragePct !== null && lakehouseCoveragePct < 99.9));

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
          `已一键将 ${res.updated_count} 只未满7天持仓校准为 365 天（已自动冷备）`
        );
      } else {
        pushToast('当前账本暂无未满7天待校准持仓', 'default');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '一键校准持有天数失败', 'error');
    } finally {
      setQuickCalibrating(false);
    }
  };

  const handleSyncHoldingsNav = async () => {
    if (!activeLedgerId || syncingNav) return;
    setSyncingNav(true);
    try {
      const res = await api.syncHoldingsNav({
        ledger_id: activeLedgerId,
        all_live_ledgers: false,
      });
      const beforeStr = `${Number(res.coverage_before_pct ?? 0).toFixed(1)}%`;
      const afterStr = `${Number(res.coverage_after_pct ?? 0).toFixed(1)}%`;
      const msg =
        res.status === 'up_to_date' || res.status === 'no_missing'
          ? `当前账本持仓历史净值已最新（覆盖率 ${afterStr}）`
          : `已补齐 ${res.synced_count} 只持仓历史净值（覆盖率 ${beforeStr} → ${afterStr}${res.failed_codes?.length ? `，${res.failed_codes.length} 只暂未获取到` : ''}）`;
      await notifyDataMutated(msg);
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '补齐持仓历史净值失败', 'error');
    } finally {
      setSyncingNav(false);
    }
  };

  const getDayChg = (h: HoldingRow) =>
    Number(
      h.is_official_nav && h.official_chg_pct !== null && h.official_chg_pct !== undefined
        ? h.official_chg_pct
        : (h.est_chg_pct ?? 0)
    );

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = holdings.filter((h) => {
      const mv = Number(h.market_value ?? 0);
      if (tierFilter === 'core' && mv < 500) return false;
      if (tierFilter === 'tail' && mv >= 200) return false;
      if (q && !h.fund_code.toLowerCase().includes(q) && !h.fund_name.toLowerCase().includes(q)) return false;
      return true;
    });
    return [...list].sort((a, b) => {
      let av = 0;
      let bv = 0;
      if (sortField === 'market_value') {
        av = Number(a.market_value ?? 0);
        bv = Number(b.market_value ?? 0);
      } else if (sortField === 'day_chg') {
        av = getDayChg(a);
        bv = getDayChg(b);
      } else if (sortField === 'floating_pnl_pct') {
        av = Number(a.floating_pnl_pct ?? 0);
        bv = Number(b.floating_pnl_pct ?? 0);
      } else {
        av = Number(a.holding_days ?? 0);
        bv = Number(b.holding_days ?? 0);
      }
      return sortAsc ? av - bv : bv - av;
    });
  }, [holdings, query, tierFilter, sortField, sortAsc]);

  const toggleSort = (f: SortField) => {
    if (sortField === f) setSortAsc((v) => !v);
    else {
      setSortField(f);
      setSortAsc(false);
    }
  };

  const handleEditCash = () => {
    const cur = overview?.available_cash ?? 0;
    openConfirm({
      title: '更新账本可用现金',
      description: `当前账本【${ledgerName}】每次变更都会自动生成不可变冷备快照，随时可在数据中心还原。`,
      confirmLabel: '保存现金金额',
      input: {
        label: '可用现金金额 (¥)',
        type: 'number',
        min: 0,
        step: 100,
        defaultValue: String(cur),
        placeholder: '例如 10000',
      },
      onConfirm: async (rawVal) => {
        const val = Number(rawVal);
        if (Number.isNaN(val) || val < 0) throw new Error('请输入大于等于 0 的有效金额');
        const res = await api.updateCash(val, activeLedgerId);
        await notifyDataMutated(`可用现金已更新为 ¥${val.toLocaleString()}（已自动冷备）`, res.undo_snapshot_id);
      },
    });
  };

  const handleStartEdit = (h: HoldingRow) => {
    setEditingCode(h.fund_code);
    setEditMode('amount');
    setEditAmount(Number((h.market_value ?? 0).toFixed(2)));
    setEditPnl(Number((h.floating_pnl ?? 0).toFixed(2)));
    setEditShares(Number((h.shares ?? 0).toFixed(4)));
    setEditCost(Number((h.cost_price ?? 1).toFixed(4)));
    setEditDays(Math.max(0, Math.round(h.holding_days ?? 30)));
  };

  const handleSaveEdit = async (h: HoldingRow) => {
    if (editMode === 'amount') {
      if (Number.isNaN(editAmount) || editAmount < 0) {
        pushToast('请输入有效的持有金额', 'warning');
        return;
      }
    } else if (Number.isNaN(editShares) || editShares < 0 || Number.isNaN(editCost) || editCost <= 0) {
      pushToast('请输入有效的份额与持仓成本净值', 'warning');
      return;
    }
    const safeDays = Math.max(0, Math.round(editDays || 0));
    setSavingEdit(true);
    try {
      const payload =
        editMode === 'amount'
          ? {
              fund_code: h.fund_code,
              fund_name: h.fund_name,
              mode: 'overwrite' as const,
              input_mode: 'amount' as const,
              market_value: Number(editAmount.toFixed(2)),
              floating_pnl: Number((editPnl || 0).toFixed(2)),
              current_nav: h.current_nav,
              holding_days: safeDays,
            }
          : {
              fund_code: h.fund_code,
              fund_name: h.fund_name,
              mode: 'overwrite' as const,
              input_mode: 'shares' as const,
              shares: Number(editShares.toFixed(4)),
              cost_price: Number(editCost.toFixed(4)),
              current_nav: h.current_nav,
              holding_days: safeDays,
            };
      const res = await api.reconcileManual([payload], activeLedgerId);
      setEditingCode(null);
      await notifyDataMutated(`已更新 ${h.fund_name} (${h.fund_code}) 持仓与持有天数（${safeDays}天）`, res.undo_snapshot_id);
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '保存失败', 'error');
    } finally {
      setSavingEdit(false);
    }
  };

  const handleDelete = (h: HoldingRow) => {
    openConfirm({
      title: `删除持仓：${h.fund_name}`,
      description: `确认从当前账本【${ledgerName}】删除 ${h.fund_name} (${h.fund_code})？\n系统会在删除前自动生成冷备快照，删除后可点击底部「撤销」按钮一键还原。`,
      confirmLabel: '确认删除',
      tone: 'danger',
      onConfirm: async () => {
        const res = await api.deleteHolding(h.fund_code, activeLedgerId);
        await notifyDataMutated(`已删除 ${h.fund_name} (${h.fund_code})`, res.undo_snapshot_id);
      },
    });
  };

  const toggleSelectCode = (code: string) => {
    setSelectedCodes((prev) => (prev.includes(code) ? prev.filter((c) => c !== code) : [...prev, code]));
  };

  const handleSelectTailHoldings = () => {
    const tailCodes = holdings
      .filter((h) => Number(h.market_value ?? 0) < 200 && Number(h.holding_days ?? 0) >= 7)
      .map((h) => h.fund_code);
    if (tailCodes.length === 0) {
      pushToast('当前账本暂无可免罚清理的 <¥200 尾仓', 'default');
      return;
    }
    setSelectedCodes(tailCodes);
    pushToast(`已勾选 ${tailCodes.length} 只 <¥200 满7天免罚尾仓`, 'success');
  };

  const handleBatchDelete = () => {
    if (selectedCodes.length === 0) {
      pushToast('请先勾选至少 1 只待删除基金', 'warning');
      return;
    }
    const targetCodes = [...selectedCodes];
    openConfirm({
      title: `批量删除 ${targetCodes.length} 只持仓`,
      description: `确认从账本【${ledgerName}】一次性删除所选 ${targetCodes.length} 只基金？\n系统仅生成 1 份完整冷备快照，删除后 8 秒内可直接点击底部「撤销」一键恢复。`,
      confirmLabel: `确认删除 (${targetCodes.length}只)`,
      tone: 'danger',
      onConfirm: async () => {
        setBatchDeleting(true);
        try {
          const res = await api.batchDeleteHoldings(targetCodes, activeLedgerId);
          setSelectedCodes([]);
          setBatchMode(false);
          await notifyDataMutated(res.undo_summary || `已批量删除 ${res.deleted_count} 只持仓`, res.undo_snapshot_id);
        } finally {
          setBatchDeleting(false);
        }
      },
    });
  };

  const handleExportCsv = () => {
    const header = ['基金代码', '基金名称', '资产大类', '持有份额', '成本净值', '最新净值', '当前市值', '今日涨跌(%)', '累计盈亏(%)', '持有天数', '赎回费状态'];
    const lines = [header.join(',')];
    for (const h of holdings) {
      lines.push(
        [
          `"${h.fund_code}"`,
          `"${(h.fund_name || '').replace(/"/g, '""')}"`,
          `"${h.asset_class || ''}"`,
          Number(h.shares ?? 0).toFixed(4),
          Number(h.cost_price ?? 0).toFixed(4),
          Number(h.current_nav ?? 0).toFixed(4),
          Number(h.market_value ?? 0).toFixed(2),
          getDayChg(h).toFixed(2),
          Number(h.floating_pnl_pct ?? 0).toFixed(2),
          h.holding_days ?? 0,
          `"${h.redemption_fee_status?.label || ''}"`,
        ].join(',')
      );
    }
    const fname = `agy2_holdings_${activeLedgerId}_${new Date().toISOString().slice(0, 10)}.csv`;
    const mode = exportFileNativeOrWeb(fname, 'text/csv;charset=utf-8;', '\uFEFF' + lines.join('\n'));
    pushToast(mode === 'native_saf' ? '已调起系统保存持仓 CSV' : '持仓明细 CSV 已导出', 'success');
  };

  const handleFreezeShadow = async () => {
    setFreezing(true);
    try {
      const res = await api.freezeShadowBaseline(activeLedgerId, `${ledgerName} 调整前基准`);
      await notifyDataMutated(`已冻结「${res.baseline_name}」（${res.frozen_date}），后续持续跟踪调仓超额`);
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '冻结基准失败', 'error');
    } finally {
      setFreezing(false);
    }
  };

  if (!loading && holdings.length === 0) {
    return (
      <>
        <section className="inst-panel rounded-lg p-8 sm:p-12 text-center space-y-4 fade-in">
          <div className="w-12 h-12 rounded-lg bg-slate-100 border border-slate-200 text-slate-700 mx-auto flex items-center justify-center">
            <Plus className="w-6 h-6" />
          </div>
          <div className="space-y-1 max-w-md mx-auto">
            <h1 className="text-base font-bold text-slate-900">当前账本【{ledgerName}】尚无持仓记录</h1>
            <p className="text-xs text-slate-500 leading-relaxed">
              支持搜名称 1 步新增单只持仓，或通过截图离线 OCR / 文本粘贴批量导入；导入后自动执行持仓体检、止盈雷达与调仓诊断。
            </p>
          </div>
          <div className="flex flex-wrap items-center justify-center gap-2.5">
            <button
              type="button"
              onClick={() => setQuickAddOpen(true)}
              data-testid="btn-empty-quick-add"
              className="min-h-[40px] px-4 py-2 rounded-lg text-xs font-semibold bg-[#0A1628] text-white hover:bg-slate-800 inline-flex items-center gap-1.5 cursor-pointer"
            >
              <Plus className="w-4 h-4" />
              <span>新增持仓</span>
            </button>
            <button
              type="button"
              onClick={() => openDataCenter('import')}
              className="min-h-[40px] px-4 py-2 rounded-lg text-xs font-semibold bg-amber-500 text-[#0A1628] hover:bg-amber-400 inline-flex items-center gap-1.5 cursor-pointer"
            >
              <Upload className="w-4 h-4" />
              <span>截图 OCR / 粘贴导入</span>
            </button>
          </div>
        </section>
        <QuickAddHoldingModal
          open={quickAddOpen}
          onClose={() => setQuickAddOpen(false)}
          existingHoldings={holdings}
        />
      </>
    );
  }

  const alerts = riskCheck?.active_sentry?.alerts || [];
  const hasShadow = Boolean(shadowComp.has_baseline);
  const shadowExcessPct = Number(shadowComp.excess_return_pct ?? 0);
  const stressModel = (stress.stress_model || {}) as Record<string, unknown>;
  const cvar = (stress.cvar_bootstrap || {}) as Record<string, unknown>;
  const totalEq = Number(overview?.total_equity ?? 0);

  const rawScenarios = Array.isArray(cvar.scenarios) ? (cvar.scenarios as Array<Record<string, unknown>>) : [];
  const portBeta = Number(stressModel.portfolio_weighted_beta ?? stressModel.portfolio_beta ?? 0.6);
  const hs300Beta = stressModel.hs300_beta !== undefined && stressModel.hs300_beta !== null ? Number(stressModel.hs300_beta) : null;
  const crossMarketBeta = stressModel.cross_market_beta !== undefined && stressModel.cross_market_beta !== null ? Number(stressModel.cross_market_beta) : null;
  const overseasWeightPct = stressModel.overseas_weight_pct !== undefined && stressModel.overseas_weight_pct !== null ? Number(stressModel.overseas_weight_pct) : null;
  const safetyMarginSummary = (stressModel.safety_margin_summary || null) as Record<string, unknown> | null;
  const lockedHoldingsSummary = (stressModel.locked_holdings_summary || null) as Record<string, unknown> | null;
  const dualAcHoldings = Array.isArray(stressModel.dual_ac_holdings)
    ? (stressModel.dual_ac_holdings as Array<Record<string, unknown>>)
    : [];
  const stressScenarios =
    rawScenarios.length > 0
      ? rawScenarios.slice(0, 4).map((sc) => ({
          name: String(sc.name || '历史极端情景'),
          period: String(sc.period || ''),
          estDrop: -Math.abs(Number(sc.predicted_mdd_pct ?? 0)),
          estLoss: Math.abs(Number(sc.predicted_loss_amount ?? 0)),
        }))
      : [
          { name: '2018 去杠杆熊市情景', period: '2018', estDrop: -(25.3 * Math.min(1.1, Math.max(0.25, portBeta))), estLoss: (totalEq * 25.3 * Math.min(1.1, Math.max(0.25, portBeta))) / 100 },
          { name: '2020 流动性冲击情景', period: '2020', estDrop: -(16.1 * Math.min(1.1, Math.max(0.25, portBeta))), estLoss: (totalEq * 16.1 * Math.min(1.1, Math.max(0.25, portBeta))) / 100 },
          { name: '2022 全球加息杀估值情景', period: '2022', estDrop: -(21.6 * Math.min(1.1, Math.max(0.25, portBeta))), estLoss: (totalEq * 21.6 * Math.min(1.1, Math.max(0.25, portBeta))) / 100 },
        ];
  const cvar99 = cvar.overall_cvar_99 !== undefined ? Number(cvar.overall_cvar_99) : null;
  const overlapPairs = Array.isArray(overlap.overlap_pairs)
    ? (overlap.overlap_pairs as Array<Record<string, unknown>>)
    : Array.isArray(overlap.top_overlapping_stocks)
    ? (overlap.top_overlapping_stocks as Array<Record<string, unknown>>)
    : [];

  return (
    <div className="space-y-4 fade-in" data-testid="holdings-page">
      {isDemoLedger && (
        <div className="inst-panel rounded-lg px-4 py-2 border-l-4 border-l-blue-600 flex flex-wrap items-center justify-between gap-2 text-xs">
          <span className="text-slate-700">
            当前正在查看 <strong className="text-slate-900">示例账本 · {ledgerName}</strong>，可在右上角「数据与账本」新建个人空白账本并导入真实持仓。
          </span>
          <button
            type="button"
            onClick={() => openDataCenter('ledgers')}
            className="text-blue-700 font-semibold hover:underline cursor-pointer"
          >
            管理账本 / 导入持仓 →
          </button>
        </div>
      )}

      {/* 顶部 4 列无彩虹底机构级资产 KPI 带（移动端独立 2x2 圆角卡片，桌面端维持一体条） */}
      <section className="grid grid-cols-2 gap-2.5 lg:gap-0 lg:grid-cols-4 lg:divide-x lg:divide-slate-200 lg:rounded-xl lg:bg-white lg:border lg:border-slate-200 lg:shadow-[var(--shadow-card)] tabular-nums">
        <div className="p-3.5 lg:p-4 rounded-xl bg-white border border-slate-200 shadow-[var(--shadow-card)] lg:rounded-none lg:border-0 lg:shadow-none lg:bg-transparent">
          <div className="flex items-center justify-between text-[11px] font-medium text-slate-500">
            <span>组合总资产（含现金）</span>
            <button type="button" onClick={handleEditCash} className="text-blue-700 font-semibold hover:underline cursor-pointer">
              改现金
            </button>
          </div>
          <div className="inst-kpi-val text-slate-900 mt-1.5">
            ¥{totalEq.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
          </div>
          <div className="text-[11px] text-slate-500 mt-1">
            可用现金 ¥{(overview?.available_cash ?? 0).toLocaleString('zh-CN', { minimumFractionDigits: 2 })}
          </div>
        </div>

        <div className="p-3.5 lg:p-4 rounded-xl bg-white border border-slate-200 shadow-[var(--shadow-card)] lg:rounded-none lg:border-0 lg:shadow-none lg:bg-transparent">
          <div className="text-[11px] font-medium text-slate-500">今日估算盈亏</div>
          <div
            className={`inst-kpi-val mt-1.5 ${
              (overview?.today_est_pnl ?? 0) >= 0 ? 'text-[#C81E1E]' : 'text-[#047857]'
            }`}
          >
            {(overview?.today_est_pnl ?? 0) >= 0 ? '+' : '-'}¥
            {Math.abs(overview?.today_est_pnl ?? 0).toLocaleString('zh-CN', { minimumFractionDigits: 2 })}
          </div>
          <div className="text-[11px] text-slate-500 mt-1">
            当日 {(overview?.today_est_pnl_pct ?? 0) >= 0 ? '+' : ''}
            {(overview?.today_est_pnl_pct ?? 0).toFixed(2)}% · {overview?.is_official_nav ? '官方净值' : '盘中估值'}
          </div>
        </div>

        <div className="p-3.5 lg:p-4 rounded-xl bg-white border border-slate-200 shadow-[var(--shadow-card)] lg:rounded-none lg:border-0 lg:shadow-none lg:bg-transparent">
          <div className="flex items-center justify-between text-[11px] font-medium text-slate-500">
            <span className="inline-flex items-center">
              累计盈亏 / 资金加权年化 (XIRR)
              <MetricTooltip specKey="xirr" />
            </span>
            <button
              type="button"
              onClick={() => setCashflowModalOpen(true)}
              data-testid="btn-open-cashflow-modal"
              className="text-blue-700 font-semibold hover:underline inline-flex items-center gap-0.5 cursor-pointer"
            >
              <ReceiptText className="w-3 h-3 shrink-0" />
              <span className="whitespace-nowrap">记流水</span>
            </button>
          </div>
          <div
            className={`inst-kpi-val mt-1.5 ${
              (overview?.cumulative_pnl ?? 0) >= 0 ? 'text-[#C81E1E]' : 'text-[#047857]'
            }`}
          >
            {(overview?.cumulative_pnl ?? 0) >= 0 ? '+' : '-'}¥
            {Math.abs(overview?.cumulative_pnl ?? 0).toLocaleString('zh-CN', { minimumFractionDigits: 2 })}
          </div>
          <div className="text-[11px] text-slate-500 mt-1 flex flex-wrap items-center gap-x-1.5">
            <span>
              简单 {(overview?.cumulative_pnl_pct ?? 0) >= 0 ? '+' : ''}
              {(overview?.cumulative_pnl_pct ?? 0).toFixed(2)}%
            </span>
            <span className="text-slate-300">·</span>
            <span
              title={cashflowSummary?.source_label || '资金加权年化收益率'}
              className={`font-semibold ${
                cashflowSummary?.xirr_pct === null || cashflowSummary?.xirr_pct === undefined
                  ? 'text-slate-400'
                  : cashflowSummary.xirr_pct >= 0
                  ? 'text-[#C81E1E]'
                  : 'text-[#047857]'
              }`}
            >
              XIRR{' '}
              {cashflowSummary?.xirr_pct !== null && cashflowSummary?.xirr_pct !== undefined
                ? `${cashflowSummary.xirr_pct >= 0 ? '+' : ''}${cashflowSummary.xirr_pct.toFixed(1)}%`
                : '--'}
            </span>
          </div>
        </div>

        <div className="p-3.5 lg:p-4 rounded-xl bg-white border border-slate-200 shadow-[var(--shadow-card)] lg:rounded-none lg:border-0 lg:shadow-none lg:bg-transparent">
          <div className="text-[11px] font-medium text-slate-500">
            极端风险底线 (CVaR 99%)
            <MetricTooltip specKey="cvar99" align="right" />
          </div>
          <div className="inst-kpi-val text-slate-900 mt-1.5">
            {cvar99 !== null ? <span className="text-[#047857]">-{Math.abs(cvar99).toFixed(1)}%</span> : `${alerts.length} 预警`}
          </div>
          <div className="text-[11px] text-slate-500 mt-1 flex items-center justify-between gap-2">
            <span>
              {tpSummary && tpSummary.lock_count > 0
                ? `${tpSummary.lock_count} 只触发移动止盈`
                : tailCount > 0
                ? `含 ${tailCount} 只 <¥200 尾仓`
                : '无碎片尾仓'}
            </span>
            <button
              type="button"
              onClick={() => setActiveTab('rebalance')}
              className="text-blue-700 font-semibold hover:underline inline-flex items-center gap-0.5 cursor-pointer"
            >
              去调仓 <ArrowRight className="w-3 h-3" />
            </button>
          </div>
        </div>
      </section>

      {/* 统一下划线子视图切换（彻底避免 4 屏混排） */}
      <div className="inst-panel rounded-lg px-4 flex flex-wrap items-center justify-between gap-2 border-b border-slate-200">
        <div className="flex items-center gap-5 overflow-x-auto no-scrollbar" role="tablist" aria-label="实盘与风控子视图">
          {[
            { id: 'list', label: `持仓明细与对账 (${holdings.length})` },
            { id: 'exposure', label: '资产配比 · 行业穿透 · 重仓重叠' },
            { id: 'stress', label: '收益归因与压力测试' },
            { id: 'audit', label: '四维实证回检' },
            { id: 'consolidated', label: '多账本合并总览' },
          ].map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={subTab === t.id}
              data-active={subTab === t.id}
              onClick={() => setSubTab(t.id as HoldingSubTab)}
              className="inst-subtab"
            >
              {t.label}
            </button>
          ))}
        </div>

        <span className="text-[11px] text-slate-400 py-1.5">
          发现 <strong className="text-slate-700">{alerts.length + (tailCount > 0 ? 1 : 0)}</strong> 项风控关注点
        </span>
      </div>

      {/* ==================== 子视图 1：持仓明细与净值对账 ==================== */}
      {subTab === 'list' && (
        <div className="space-y-4 fade-in">
          {/* 低谷期人文温情守护（仅当日大跌 <= -2% 或累计深亏 <= -8% 时条件浮现，平稳/红盘日零干扰） */}
          {((overview?.today_est_pnl_pct ?? 0) <= -2.0 || (overview?.cumulative_pnl_pct ?? 0) <= -8.0) && (
            <HumanisticQuote context="drawdown_empathy" allowRefresh />
          )}

          {/* 分账户深度诊断（复用已有 overview 状态，不额外发起请求） */}
          {overview?.account_diagnosis && (
            <AccountDiagnosisCard
              diagnosis={overview.account_diagnosis}
              scopeLabel="当前分账户深度诊断"
              compact
            />
          )}

          {/* 未满7天持有天数快捷校准引导条（解决截图导入无买入日导致的批量锁仓痛点） */}
          {(allUnder7dPlaceholder || under7dCount > 0) && (
            <section
              data-testid="holdings-age-calibration-banner"
              className="inst-panel rounded-lg p-3.5 border-l-4 border-l-blue-600 bg-blue-50/40 flex flex-col md:flex-row md:items-center justify-between gap-3 text-xs"
            >
              <div className="space-y-1 min-w-0">
                <div className="flex flex-wrap items-center gap-1.5 font-bold text-slate-900">
                  <Clock className="w-3.5 h-3.5 text-blue-700 shrink-0" />
                  <span>
                    {allUnder7dPlaceholder
                      ? `检测到 ${under7dCount} / ${holdings.length} 只持仓均未满 7 天（疑似截图导入默认占位）`
                      : `当前账本有 ${under7dCount} 只基金显示持有未满 7 天`}
                  </span>
                </div>
                <p className="text-[11px] text-slate-600 leading-relaxed">
                  未满 7 天将触发 1.5% 短期惩罚赎回拦截并锁住调仓卖单。若为存量老持仓，可安全校准持有天数（绝不改动份额、市值与成本）。
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2 shrink-0">
                <button
                  type="button"
                  disabled={quickCalibrating}
                  onClick={() => void handleQuickCalibrateOneYear()}
                  data-testid="btn-holdings-quick-365d"
                  className="min-h-[38px] md:min-h-0 md:h-8 px-3 rounded-md text-xs font-semibold bg-[#0A1628] text-white hover:bg-slate-800 disabled:opacity-50 inline-flex items-center gap-1.5 cursor-pointer"
                >
                  <Check className="w-3.5 h-3.5" />
                  <span>{quickCalibrating ? '校准中…' : '一键设为已持满1年(365天)'}</span>
                </button>
                <button
                  type="button"
                  onClick={() => setBulkDaysOpen(true)}
                  data-testid="btn-holdings-banner-custom-days"
                  className="min-h-[38px] md:min-h-0 md:h-8 px-3 rounded-md text-xs font-semibold bg-white border border-blue-300 text-blue-800 hover:bg-blue-50 inline-flex items-center gap-1.5 cursor-pointer"
                >
                  <Clock className="w-3.5 h-3.5" />
                  <span>自定义批量校准</span>
                </button>
              </div>
            </section>
          )}

          {/* 精炼风险关注条 */}
          {(tailCount > 0 || alerts.length > 0) && (
            <section className="inst-panel rounded-lg p-3.5 border-l-4 border-l-amber-500 space-y-2 text-xs">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 font-bold text-slate-900">
                  <AlertTriangle className="w-3.5 h-3.5 text-amber-600" />
                  <span>持仓风控体检（{alerts.length + (tailCount > 0 ? 1 : 0)} 项）</span>
                </div>
                <button
                  type="button"
                  onClick={() => setActiveTab('rebalance')}
                  className="text-blue-700 font-semibold hover:underline cursor-pointer"
                >
                  前往调仓执行台处理 →
                </button>
              </div>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                {tailCount > 0 && (
                  <div className="px-3 py-2 rounded bg-slate-50 border border-slate-200 text-slate-700">
                    <span className="font-bold text-amber-800 mr-1.5">[碎片尾仓]</span>
                    持有 <strong>{tailCount} 只</strong>不足 ¥200 的尾仓，建议在调仓页一键清扫归拢。
                  </div>
                )}
                {alerts.slice(0, 3).map((a, idx) => (
                  <div key={idx} className="px-3 py-2 rounded bg-slate-50 border border-slate-200 text-slate-700">
                    <span className="font-bold text-red-700 mr-1.5">[{a.dimension || '风控'}]</span>
                    <span>{a.title || a.message}</span>
                  </div>
                ))}
              </div>
            </section>
          )}

          {/* 持仓明细 / 净值对账高密度表 */}
          <section className="inst-panel rounded-lg overflow-hidden">
            <div className="px-4 py-3 border-b border-slate-200 bg-slate-50/70 flex flex-wrap items-center justify-between gap-2.5">
              <div className="flex flex-wrap items-center gap-3">
                <h2 id={tableCaptionId} className="text-xs font-bold text-slate-900">
                  {tableView === 'holdings' ? `持仓明细（${filtered.length} / ${holdings.length} 只）` : `净值估值对账（${filtered.length} 只）`}
                </h2>
                <div className="inline-flex items-center gap-0.5 bg-slate-200/70 p-0.5 rounded-md">
                  <button
                    type="button"
                    onClick={() => setTableView('holdings')}
                    className={`px-2.5 py-1 rounded text-[11px] font-semibold cursor-pointer ${
                      tableView === 'holdings' ? 'bg-white text-slate-900 shadow-2xs' : 'text-slate-600'
                    }`}
                  >
                    持仓明细
                  </button>
                  <button
                    type="button"
                    onClick={() => setTableView('reconcile')}
                    className={`px-2.5 py-1 rounded text-[11px] font-semibold cursor-pointer ${
                      tableView === 'reconcile' ? 'bg-white text-slate-900 shadow-2xs' : 'text-slate-600'
                    }`}
                  >
                    净值对账
                  </button>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-1.5 sm:gap-2">
                <button
                  type="button"
                  onClick={() => setQuickAddOpen(true)}
                  data-testid="btn-holdings-quick-add"
                  className="min-h-[40px] sm:min-h-0 sm:h-8 px-3 rounded-md text-xs font-semibold bg-[#0A1628] text-white hover:bg-slate-800 inline-flex items-center gap-1 cursor-pointer"
                >
                  <Plus className="w-3.5 h-3.5" />
                  <span>新增持仓</span>
                </button>
                <button
                  type="button"
                  onClick={() => openDataCenter('import')}
                  data-testid="btn-holdings-quick-import"
                  className="min-h-[40px] sm:min-h-0 sm:h-8 px-2.5 rounded-md text-xs font-semibold bg-amber-50 border border-amber-300 text-amber-900 hover:bg-amber-100 inline-flex items-center gap-1 cursor-pointer"
                >
                  <Upload className="w-3.5 h-3.5" />
                  <span>导入</span>
                </button>
                <button
                  type="button"
                  onClick={() => setBulkDaysOpen(true)}
                  data-testid="btn-holdings-bulk-days"
                  className={`min-h-[40px] sm:min-h-0 sm:h-8 px-2.5 rounded-md text-xs font-semibold border inline-flex items-center gap-1 cursor-pointer ${
                    under7dCount > 0
                      ? 'bg-blue-50 border-blue-300 text-blue-800 hover:bg-blue-100'
                      : 'bg-white border-slate-200 text-slate-700 hover:bg-slate-50'
                  }`}
                >
                  <Clock className="w-3.5 h-3.5" />
                  <span>批量校准持有天数</span>
                </button>
                {needsNavBackfill && (
                  <button
                    type="button"
                    disabled={syncingNav}
                    onClick={() => void handleSyncHoldingsNav()}
                    data-testid="btn-holdings-sync-nav"
                    title="拉取本账本缺失的历史复权净值到本地私有扩展湖仓"
                    className="min-h-[40px] sm:min-h-0 sm:h-8 px-2.5 rounded-md text-xs font-semibold bg-emerald-50 border border-emerald-300 text-emerald-800 hover:bg-emerald-100 disabled:opacity-50 inline-flex items-center gap-1 cursor-pointer"
                  >
                    {syncingNav ? (
                      <RefreshCw className="w-3.5 h-3.5 animate-spin" />
                    ) : (
                      <Database className="w-3.5 h-3.5" />
                    )}
                    <span>
                      {syncingNav
                        ? '补齐净值中…'
                        : missingNavCodes.length > 0
                        ? `补齐持仓历史净值 (${missingNavCodes.length})`
                        : '补齐持仓历史净值'}
                    </span>
                  </button>
                )}
                {tableView === 'holdings' && (
                  <button
                    type="button"
                    onClick={() => {
                      setBatchMode((v) => !v);
                      setSelectedCodes([]);
                    }}
                    data-testid="btn-holdings-batch-toggle"
                    className={`min-h-[40px] sm:min-h-0 sm:h-8 px-2.5 rounded-md text-xs font-medium border inline-flex items-center gap-1 cursor-pointer ${
                      batchMode
                        ? 'bg-red-50 border-red-300 text-red-700 font-semibold'
                        : 'bg-white border-slate-200 text-slate-700 hover:bg-slate-50'
                    }`}
                  >
                    <CheckSquare className="w-3.5 h-3.5" />
                    <span>{batchMode ? '退出批量' : '批量管理'}</span>
                  </button>
                )}
                <div className="relative">
                  <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
                  <input
                    type="search"
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    placeholder="搜索代码或名称..."
                    aria-label="搜索持仓基金"
                    className="h-10 sm:h-8 pl-8 pr-3 rounded-md text-xs bg-white border border-slate-200 focus:border-blue-600 focus:outline-none w-36 sm:w-40"
                  />
                </div>
                <select
                  value={tierFilter}
                  onChange={(e) => setTierFilter(e.target.value as 'all' | 'core' | 'tail')}
                  aria-label="按市值筛选持仓"
                  className="h-10 sm:h-8 px-2 rounded-md text-xs bg-white border border-slate-200 text-slate-700 cursor-pointer"
                >
                  <option value="all">全部持仓</option>
                  <option value="core">核心持仓 (≥¥500)</option>
                  <option value="tail">碎片尾仓 (&lt;¥200)</option>
                </select>
                <button
                  type="button"
                  onClick={handleExportCsv}
                  className="h-10 sm:h-8 px-2.5 rounded-md text-xs font-medium border border-slate-200 bg-white text-slate-700 hover:bg-slate-50 inline-flex items-center gap-1 cursor-pointer"
                >
                  <Download className="w-3.5 h-3.5" />
                  <span>导出 CSV</span>
                </button>
              </div>
            </div>

            {batchMode && tableView === 'holdings' && (
              <div
                data-testid="holdings-batch-bar"
                className="px-4 py-2.5 border-b border-red-200 bg-red-50/70 flex flex-wrap items-center justify-between gap-2 text-xs"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-slate-800">已勾选 {selectedCodes.length} / {filtered.length} 只</span>
                  <button
                    type="button"
                    onClick={() =>
                      setSelectedCodes(selectedCodes.length === filtered.length ? [] : filtered.map((x) => x.fund_code))
                    }
                    className="px-2.5 py-1 rounded-md border border-slate-300 bg-white text-slate-700 hover:bg-slate-50 cursor-pointer"
                  >
                    {selectedCodes.length === filtered.length ? '取消全选' : '全选当前'}
                  </button>
                  <button
                    type="button"
                    onClick={handleSelectTailHoldings}
                    data-testid="btn-select-tail-holdings"
                    className="px-2.5 py-1 rounded-md border border-amber-300 bg-amber-50 text-amber-900 font-medium hover:bg-amber-100 cursor-pointer"
                  >
                    一键勾选 &lt;¥200 免罚尾仓
                  </button>
                </div>
                <button
                  type="button"
                  disabled={selectedCodes.length === 0 || batchDeleting}
                  onClick={handleBatchDelete}
                  data-testid="btn-batch-delete-confirm"
                  className="min-h-[34px] px-3.5 py-1 rounded-md bg-red-600 text-white font-semibold hover:bg-red-700 disabled:opacity-40 inline-flex items-center gap-1 cursor-pointer"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  <span>{batchDeleting ? '删除中…' : `批量删除 (${selectedCodes.length})`}</span>
                </button>
              </div>
            )}

            {/* Android / 移动端持仓止盈卡片视图（<768px：直接外显完整自适应移动止盈建议，彻底消灭 hover-only 盲区） */}
            {tableView === 'holdings' && (
              <div className="md:hidden divide-y divide-slate-100" data-testid="holdings-mobile-cards">
                {loading ? (
                  <div className="py-10 px-4 text-center text-xs text-slate-400 space-y-2.5">
                    <div>正在加载持仓明细与实时估值...</div>
                    <HumanisticQuote context="loading" compact />
                  </div>
                ) : (
                  filtered.map((h) => {
                    const dayChg = getDayChg(h);
                    const cumPct = Number(h.floating_pnl_pct ?? 0);
                    const mv = Number(h.market_value ?? 0);
                    const tp = h.take_profit;
                    const tpToneCls =
                      tp?.tone === 'profit_lock'
                        ? 'bg-red-50 text-red-700 border-red-200'
                        : tp?.tone === 'profit_watch'
                        ? 'bg-amber-50 text-amber-800 border-amber-200'
                        : tp?.tone === 'danger'
                        ? 'bg-rose-50 text-rose-700 border-rose-200'
                        : tp?.tone === 'caution'
                        ? 'bg-sky-50 text-sky-800 border-sky-200'
                        : 'bg-slate-100 text-slate-600 border-slate-200';
                    return (
                      <div key={h.fund_code} className="p-3.5 bg-white space-y-2">
                        <div className="flex items-start justify-between gap-2">
                          {batchMode && (
                            <button
                              type="button"
                              onClick={() => toggleSelectCode(h.fund_code)}
                              aria-label={`选择 ${h.fund_name}`}
                              className="mt-0.5 text-slate-500 hover:text-blue-700 cursor-pointer shrink-0 p-1"
                            >
                              {selectedCodes.includes(h.fund_code) ? (
                                <CheckSquare className="w-4 h-4 text-blue-600" />
                              ) : (
                                <Square className="w-4 h-4" />
                              )}
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => (batchMode ? toggleSelectCode(h.fund_code) : openInspector(h.fund_code))}
                            className="text-left min-w-0 flex-1 cursor-pointer"
                          >
                            <div className="text-xs font-bold text-slate-900 leading-snug">{h.fund_name}</div>
                            <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[10.5px] text-slate-500">
                              <span className="font-mono">{h.fund_code}</span>
                              <span>持有 {h.holding_days ?? 0} 天</span>
                              {h.redemption_fee_status?.label && (
                                <span
                                  className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${
                                    (h.holding_days ?? 30) < 7
                                      ? 'bg-red-50 text-red-700 border border-red-200'
                                      : 'bg-slate-100 text-slate-600'
                                  }`}
                                >
                                  {h.redemption_fee_status.label}
                                </span>
                              )}
                              {(h.locked_shares ?? 0) > 0 && (h.safe_shares ?? 0) > 0 && (
                                <span className="px-1.5 py-0.5 rounded text-[10px] bg-amber-50 text-amber-800 border border-amber-200">
                                  FIFO混合批次
                                </span>
                              )}
                              {tp && (
                                <span className={`px-1.5 py-0.5 rounded border text-[10px] font-semibold ${tpToneCls}`}>
                                  {tp.label}
                                </span>
                              )}
                              {h.valuation_health && (
                                <span
                                  className={`px-1.5 py-0.5 rounded border text-[10px] font-medium ${
                                    h.valuation_health.attribution_code === 'STYLE_DRIFT'
                                      ? 'bg-red-50 text-red-700 border-red-200'
                                      : h.valuation_health.self_repair_applied
                                      ? 'bg-blue-50 text-blue-700 border-blue-200'
                                      : 'bg-slate-50 text-slate-500 border-slate-200'
                                  }`}
                                >
                                  {h.valuation_health.self_repair_applied && h.valuation_health.calibrated_chg_pct !== null
                                    ? `估值校准 ${h.valuation_health.calibrated_chg_pct >= 0 ? '+' : ''}${h.valuation_health.calibrated_chg_pct.toFixed(2)}%`
                                    : h.valuation_health.mae_pct !== null
                                    ? `估值★${h.valuation_health.stars} (±${h.valuation_health.mae_pct.toFixed(2)}%)`
                                    : h.valuation_health.attribution_label}
                                </span>
                              )}
                            </div>
                          </button>
                          <div className="text-right shrink-0 tabular-nums">
                            <div className="text-sm font-extrabold text-slate-900">
                              ¥{mv.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                            </div>
                            <div className="text-[11px] font-semibold space-x-2">
                              <span className={dayChg >= 0 ? 'text-red-600' : 'text-emerald-700'}>
                                日 {dayChg >= 0 ? '+' : ''}{dayChg.toFixed(2)}%
                              </span>
                              <span className={cumPct >= 0 ? 'text-red-600' : 'text-emerald-700'}>
                                累 {cumPct >= 0 ? '+' : ''}{cumPct.toFixed(1)}%
                              </span>
                            </div>
                          </div>
                        </div>

                        {tp?.action_tip && (
                          <div className="rounded-md bg-slate-50 border border-slate-200/80 px-2.5 py-1.5 text-[11px] text-slate-700 leading-relaxed">
                            {tp.action_tip}
                          </div>
                        )}

                        {editingCode === h.fund_code ? (
                          <div className="rounded-lg bg-blue-50/70 border border-blue-200 p-2.5 space-y-2.5" data-testid={`mobile-inline-edit-${h.fund_code}`}>
                            <div className="flex items-center justify-between gap-2">
                              <span className="text-[11px] font-semibold text-blue-900">编辑持仓</span>
                              <div className="inline-flex rounded-md bg-white border border-blue-200 p-0.5 text-[11px]">
                                <button
                                  type="button"
                                  onClick={() => setEditMode('amount')}
                                  className={`px-2 py-0.5 rounded cursor-pointer ${
                                    editMode === 'amount' ? 'bg-blue-600 text-white font-semibold' : 'text-slate-600'
                                  }`}
                                >
                                  按金额+盈亏
                                </button>
                                <button
                                  type="button"
                                  onClick={() => setEditMode('shares')}
                                  className={`px-2 py-0.5 rounded cursor-pointer ${
                                    editMode === 'shares' ? 'bg-blue-600 text-white font-semibold' : 'text-slate-600'
                                  }`}
                                >
                                  按份额+成本
                                </button>
                              </div>
                            </div>

                            {editMode === 'amount' ? (
                              <div className="grid grid-cols-2 gap-2">
                                <label className="space-y-1">
                                  <span className="block text-[10px] font-semibold text-slate-600">持有金额 (¥)</span>
                                  <NumericInput
                                    value={editAmount}
                                    onChange={setEditAmount}
                                    min={0}
                                    step="100"
                                    className="w-full h-9 px-2 rounded-md border border-blue-300 bg-white text-xs font-mono text-slate-900"
                                  />
                                </label>
                                <label className="space-y-1">
                                  <span className="block text-[10px] font-semibold text-slate-600">持仓盈亏 (¥)</span>
                                  <NumericInput
                                    value={editPnl}
                                    onChange={setEditPnl}
                                    step="10"
                                    className="w-full h-9 px-2 rounded-md border border-blue-300 bg-white text-xs font-mono text-slate-900"
                                  />
                                </label>
                              </div>
                            ) : (
                              <div className="grid grid-cols-2 gap-2">
                                <label className="space-y-1">
                                  <span className="block text-[10px] font-semibold text-slate-600">持仓份额</span>
                                  <NumericInput
                                    value={editShares}
                                    onChange={setEditShares}
                                    min={0}
                                    step="0.01"
                                    className="w-full h-9 px-2 rounded-md border border-blue-300 bg-white text-xs font-mono text-slate-900"
                                  />
                                </label>
                                <label className="space-y-1">
                                  <span className="block text-[10px] font-semibold text-slate-600">持仓成本净值</span>
                                  <NumericInput
                                    value={editCost}
                                    onChange={setEditCost}
                                    min={0.0001}
                                    step="0.0001"
                                    className="w-full h-9 px-2 rounded-md border border-blue-300 bg-white text-xs font-mono text-slate-900"
                                  />
                                </label>
                              </div>
                            )}

                            <div className="space-y-1">
                              <div className="flex items-center justify-between gap-2">
                                <span className="text-[10px] font-semibold text-slate-600">持有天数（自然日）</span>
                                <div className="flex items-center gap-1">
                                  {[
                                    { label: '1天', d: 1 },
                                    { label: '10天', d: 10 },
                                    { label: '35天', d: 35 },
                                  ].map((c) => (
                                    <button
                                      key={c.d}
                                      type="button"
                                      onClick={() => setEditDays(c.d)}
                                      className={`px-1.5 py-0.5 rounded text-[10px] border cursor-pointer ${
                                        editDays === c.d
                                          ? 'bg-blue-600 text-white border-blue-600'
                                          : 'bg-white text-slate-600 border-slate-200'
                                      }`}
                                    >
                                      {c.label}
                                    </button>
                                  ))}
                                </div>
                              </div>
                              <NumericInput
                                value={editDays}
                                onChange={(v) => setEditDays(Math.max(0, Math.round(v)))}
                                min={0}
                                step="1"
                                className="w-full h-9 px-2 rounded-md border border-blue-300 bg-white text-xs font-mono text-slate-900"
                              />
                            </div>

                            <div className="flex items-center justify-end gap-2">
                              <button
                                type="button"
                                disabled={savingEdit}
                                onClick={() => setEditingCode(null)}
                                className="min-h-[38px] px-3 rounded-md text-xs font-semibold bg-white border border-slate-200 text-slate-600 cursor-pointer"
                              >
                                取消
                              </button>
                              <button
                                type="button"
                                disabled={savingEdit}
                                onClick={() => void handleSaveEdit(h)}
                                className="min-h-[38px] px-3.5 rounded-md text-xs font-semibold bg-blue-700 text-white cursor-pointer disabled:opacity-50"
                              >
                                {savingEdit ? '保存中...' : '保存修改'}
                              </button>
                            </div>
                          </div>
                        ) : (
                          <div className="flex items-center justify-end gap-2">
                            <button
                              type="button"
                              onClick={() => openInspector(h.fund_code)}
                              className="min-h-[38px] px-3 rounded-md text-xs font-semibold bg-slate-100 text-slate-700 cursor-pointer"
                            >
                              基金档案
                            </button>
                            <button
                              type="button"
                              onClick={() => handleStartEdit(h)}
                              data-testid={`mobile-edit-btn-${h.fund_code}`}
                              className="min-h-[38px] px-3 rounded-md text-xs font-semibold bg-blue-50 border border-blue-200 text-blue-700 cursor-pointer"
                            >
                              编辑
                            </button>
                            <button
                              type="button"
                              onClick={() => handleDelete(h)}
                              className="min-h-[38px] px-3 rounded-md text-xs font-semibold bg-white border border-slate-200 text-slate-500 cursor-pointer"
                            >
                              删除
                            </button>
                          </div>
                        )}
                      </div>
                    );
                  })
                )}
              </div>
            )}

            {/* 移动端 (<768px) 净值对账紧凑卡片视图 */}
            {tableView === 'reconcile' && (
              <div className="md:hidden divide-y divide-slate-100" data-testid="reconcile-mobile-cards">
                {filtered.map((h) => {
                  const est = Number(h.est_chg_pct ?? 0);
                  const hasOff = h.is_official_nav && h.official_chg_pct !== null && h.official_chg_pct !== undefined;
                  const off = hasOff ? Number(h.official_chg_pct) : null;
                  const diff = off !== null ? est - off : null;
                  return (
                    <div key={`rec-m-${h.fund_code}`} className="p-3.5 space-y-2 tabular-nums">
                      <div className="flex items-start justify-between gap-2">
                        <button
                          type="button"
                          onClick={() => openInspector(h.fund_code)}
                          className="text-left min-w-0 cursor-pointer"
                        >
                          <div className="text-xs font-bold text-slate-900 truncate">{h.fund_name}</div>
                          <div className="text-[11px] font-mono text-slate-400">
                            {h.fund_code} · 净值 {Number(h.current_nav ?? 0).toFixed(4)}
                          </div>
                        </button>
                        <span
                          className={`shrink-0 px-2 py-0.5 rounded text-[10px] font-semibold ${
                            hasOff
                              ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                              : 'bg-blue-50 text-blue-700 border border-blue-200'
                          }`}
                        >
                          {hasOff ? '官方净值已更新' : '盘中实时估算'}
                        </span>
                      </div>
                      <div className="grid grid-cols-3 gap-2 rounded-lg bg-slate-50 border border-slate-100 px-2.5 py-2 text-[11px]">
                        <div>
                          <div className="text-[10px] text-slate-400">盘中估算</div>
                          <div className={`font-mono font-bold mt-0.5 ${est >= 0 ? 'text-red-600' : 'text-emerald-700'}`}>
                            {est >= 0 ? '+' : ''}{est.toFixed(2)}%
                          </div>
                        </div>
                        <div>
                          <div className="text-[10px] text-slate-400">官方公布</div>
                          <div className={`font-mono font-bold mt-0.5 ${off === null ? 'text-slate-400' : off >= 0 ? 'text-red-600' : 'text-emerald-700'}`}>
                            {off === null ? '待公布' : `${off >= 0 ? '+' : ''}${off.toFixed(2)}%`}
                          </div>
                        </div>
                        <div className="text-right">
                          <div className="text-[10px] text-slate-400">估值误差</div>
                          <div className="font-mono font-semibold text-slate-700 mt-0.5">
                            {diff === null ? '--' : `${diff >= 0 ? '+' : ''}${diff.toFixed(2)}%`}
                          </div>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            <div
              tabIndex={0}
              role="region"
              aria-labelledby={tableCaptionId}
              className="hidden md:block table-wrapper"
            >
              {tableView === 'holdings' ? (
                <table className="text-left text-xs tabular-nums">
                  <thead>
                    <tr className="border-b border-slate-200 text-slate-500 bg-white">
                      <th scope="col" className="py-2.5 px-4 font-semibold whitespace-nowrap">基金名称 / 代码</th>
                      <th scope="col" className="py-2.5 px-3 font-semibold whitespace-nowrap">资产大类</th>
                      <th scope="col" className="py-2.5 px-3 font-semibold text-right whitespace-nowrap">
                        <button type="button" onClick={() => toggleSort('market_value')} className="inline-flex items-center gap-1 hover:text-slate-900 cursor-pointer">
                          <span>市值 / 份额</span>
                          <ArrowUpDown className="w-3 h-3" />
                        </button>
                      </th>
                      <th scope="col" className="py-2.5 px-3 font-semibold text-right whitespace-nowrap">
                        <button type="button" onClick={() => toggleSort('day_chg')} className="inline-flex items-center gap-1 hover:text-slate-900 cursor-pointer">
                          <span>今日涨跌</span>
                          <ArrowUpDown className="w-3 h-3" />
                        </button>
                      </th>
                      <th scope="col" className="py-2.5 px-3 font-semibold text-right whitespace-nowrap">
                        <button type="button" onClick={() => toggleSort('floating_pnl_pct')} className="inline-flex items-center gap-1 hover:text-slate-900 cursor-pointer">
                          <span>累计盈亏</span>
                          <ArrowUpDown className="w-3 h-3" />
                        </button>
                      </th>
                      <th scope="col" className="py-2.5 px-3 font-semibold whitespace-nowrap">
                        <button type="button" onClick={() => toggleSort('holding_days')} className="inline-flex items-center gap-1 hover:text-slate-900 cursor-pointer">
                          <span>持有天数 / 止盈守果</span>
                          <ArrowUpDown className="w-3 h-3" />
                        </button>
                        <MetricTooltip specKey="trailing_tp" align="right" />
                      </th>
                      <th scope="col" className="py-2.5 px-4 font-semibold text-right whitespace-nowrap">操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {loading ? (
                      <tr>
                        <td colSpan={7} className="py-10 text-center text-slate-400">
                          <div className="space-y-2.5">
                            <div>正在加载持仓明细与实时估值...</div>
                            <HumanisticQuote context="loading" compact />
                          </div>
                        </td>
                      </tr>
                    ) : (
                      filtered.map((h) => {
                        const dayChg = getDayChg(h);
                        const cumPct = Number(h.floating_pnl_pct ?? 0);
                        const mv = Number(h.market_value ?? 0);
                        const isEditing = editingCode === h.fund_code;
                        const isPenalty = (h.holding_days ?? 0) < 7;

                        return (
                          <tr key={h.fund_code} data-testid="holding-row" className="hover:bg-blue-50/30 transition-colors">
                            <th scope="row" className="py-2.5 px-4 font-normal">
                              <div className="flex items-center gap-2">
                                {batchMode && (
                                  <button
                                    type="button"
                                    onClick={() => toggleSelectCode(h.fund_code)}
                                    aria-label={`选择 ${h.fund_name}`}
                                    className="text-slate-400 hover:text-blue-700 cursor-pointer"
                                  >
                                    {selectedCodes.includes(h.fund_code) ? (
                                      <CheckSquare className="w-4 h-4 text-blue-600" />
                                    ) : (
                                      <Square className="w-4 h-4" />
                                    )}
                                  </button>
                                )}
                                <button
                                  type="button"
                                  onClick={() => (batchMode ? toggleSelectCode(h.fund_code) : openInspector(h.fund_code))}
                                  className="text-left group cursor-pointer"
                                >
                                  <div className="font-semibold text-slate-900 group-hover:text-blue-700 group-hover:underline whitespace-nowrap">
                                    {h.fund_name}
                                  </div>
                                  <div className="text-slate-400 font-mono text-[11px]">{h.fund_code}</div>
                                </button>
                              </div>
                            </th>
                            <td className="py-2.5 px-3 whitespace-nowrap">
                              <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-600 text-[11px]">
                                {h.asset_class || `${h.share_class || 'A'}类`}
                              </span>
                            </td>
                            <td className="py-2.5 px-3 text-right whitespace-nowrap">
                              {isEditing ? (
                                <div className="space-y-1.5 text-left min-w-[210px]">
                                  <div className="inline-flex rounded bg-slate-100 p-0.5 text-[10px]">
                                    <button
                                      type="button"
                                      onClick={() => setEditMode('amount')}
                                      className={`px-1.5 py-0.5 rounded cursor-pointer ${
                                        editMode === 'amount' ? 'bg-white text-slate-900 font-semibold shadow-2xs' : 'text-slate-500'
                                      }`}
                                    >
                                      按金额+盈亏
                                    </button>
                                    <button
                                      type="button"
                                      onClick={() => setEditMode('shares')}
                                      className={`px-1.5 py-0.5 rounded cursor-pointer ${
                                        editMode === 'shares' ? 'bg-white text-slate-900 font-semibold shadow-2xs' : 'text-slate-500'
                                      }`}
                                    >
                                      按份额+成本
                                    </button>
                                  </div>
                                  {editMode === 'amount' ? (
                                    <div className="grid grid-cols-2 gap-1">
                                      <label className="block">
                                        <span className="text-[10px] text-slate-500">金额(¥)</span>
                                        <NumericInput
                                          value={editAmount}
                                          onChange={setEditAmount}
                                          min={0}
                                          step="100"
                                          aria-label="编辑持有金额"
                                          className="w-24 h-7 px-1.5 rounded border border-blue-500 text-right text-xs font-mono"
                                        />
                                      </label>
                                      <label className="block">
                                        <span className="text-[10px] text-slate-500">盈亏(¥)</span>
                                        <NumericInput
                                          value={editPnl}
                                          onChange={setEditPnl}
                                          step="10"
                                          aria-label="编辑持仓盈亏"
                                          className="w-24 h-7 px-1.5 rounded border border-blue-500 text-right text-xs font-mono"
                                        />
                                      </label>
                                    </div>
                                  ) : (
                                    <div className="grid grid-cols-2 gap-1">
                                      <label className="block">
                                        <span className="text-[10px] text-slate-500">份额</span>
                                        <NumericInput
                                          value={editShares}
                                          onChange={setEditShares}
                                          min={0}
                                          step="0.01"
                                          aria-label="编辑持有份额"
                                          className="w-24 h-7 px-1.5 rounded border border-blue-500 text-right text-xs font-mono"
                                        />
                                      </label>
                                      <label className="block">
                                        <span className="text-[10px] text-slate-500">成本净值</span>
                                        <NumericInput
                                          value={editCost}
                                          onChange={setEditCost}
                                          min={0.0001}
                                          step="0.0001"
                                          aria-label="编辑持仓成本"
                                          className="w-24 h-7 px-1.5 rounded border border-blue-500 text-right text-xs font-mono"
                                        />
                                      </label>
                                    </div>
                                  )}
                                </div>
                              ) : (
                                <>
                                  <div className="font-bold text-slate-900">
                                    ¥{mv.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                                  </div>
                                  <div className="text-[11px] text-slate-400">{Number(h.shares ?? 0).toFixed(2)} 份</div>
                                </>
                              )}
                            </td>
                            <td className={`py-2.5 px-3 text-right font-bold whitespace-nowrap ${dayChg >= 0 ? 'text-red-600' : 'text-emerald-700'}`}>
                              <div>
                                {dayChg >= 0 ? '+' : ''}
                                {dayChg.toFixed(2)}%
                              </div>
                              {h.valuation_health && (
                                <div
                                  title={h.valuation_health.action_advice}
                                  className={`text-[10px] font-medium mt-0.5 ${
                                    h.valuation_health.attribution_code === 'STYLE_DRIFT'
                                      ? 'text-red-600'
                                      : h.valuation_health.self_repair_applied
                                      ? 'text-blue-700'
                                      : 'text-slate-400'
                                  }`}
                                >
                                  {h.valuation_health.self_repair_applied && h.valuation_health.calibrated_chg_pct !== null
                                    ? `自校准参考 ${h.valuation_health.calibrated_chg_pct >= 0 ? '+' : ''}${h.valuation_health.calibrated_chg_pct.toFixed(2)}%`
                                    : h.valuation_health.mae_pct !== null
                                    ? `★${h.valuation_health.stars} · 均差±${h.valuation_health.mae_pct.toFixed(2)}%`
                                    : h.valuation_health.attribution_label}
                                </div>
                              )}
                            </td>
                            <td className={`py-2.5 px-3 text-right font-bold whitespace-nowrap ${cumPct >= 0 ? 'text-red-600' : 'text-emerald-700'}`}>
                              {cumPct >= 0 ? '+' : ''}
                              {cumPct.toFixed(2)}%
                            </td>
                            <td className="py-2.5 px-3 whitespace-nowrap">
                              {isEditing ? (
                                <div className="space-y-1">
                                  <label className="block">
                                    <span className="text-[10px] text-slate-500">持有天数(自然日)</span>
                                    <NumericInput
                                      value={editDays}
                                      onChange={(v) => setEditDays(Math.max(0, Math.round(v)))}
                                      min={0}
                                      step="1"
                                      aria-label="编辑持有天数"
                                      className="w-20 h-7 px-1.5 rounded border border-blue-500 text-right text-xs font-mono block"
                                    />
                                  </label>
                                  <div className="flex gap-1">
                                    {[1, 10, 35].map((d) => (
                                      <button
                                        key={d}
                                        type="button"
                                        onClick={() => setEditDays(d)}
                                        className="px-1 py-0.5 rounded text-[10px] bg-slate-100 hover:bg-blue-100 text-slate-600 cursor-pointer"
                                      >
                                        {d}天
                                      </button>
                                    ))}
                                  </div>
                                </div>
                              ) : (
                                <>
                                  <div className="flex items-center gap-1.5">
                                    <span className="font-medium text-slate-800">{h.holding_days ?? 0}天</span>
                                    <span
                                      title={h.redemption_fee_status?.rule_note}
                                      className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                                        isPenalty
                                          ? 'bg-red-50 text-red-700 border border-red-200'
                                          : mv < 200
                                          ? 'bg-amber-50 text-amber-800 border border-amber-200'
                                          : 'bg-slate-100 text-slate-600'
                                      }`}
                                    >
                                      {h.redemption_fee_status?.label || '正常'}
                                    </span>
                                  </div>
                                  {(h.locked_shares ?? 0) > 0 && (h.safe_shares ?? 0) > 0 && (
                                    <div className="text-[10px] text-amber-700 mt-0.5">
                                      FIFO: {Number(h.safe_shares).toFixed(0)}份免罚 / {Number(h.locked_shares).toFixed(0)}份未满7天
                                    </div>
                                  )}
                                </>
                              )}
                              {h.take_profit && h.take_profit.status !== 'NORMAL' && (
                                <div className="mt-1">
                                  <span
                                    title={h.take_profit.action_tip}
                                    className={`inline-block px-1.5 py-0.5 rounded text-[10px] font-semibold border ${
                                      h.take_profit.status === 'LOCK_PARTIAL'
                                        ? 'bg-amber-50 text-amber-900 border-amber-300'
                                        : h.take_profit.status === 'TARGET_REACHED'
                                        ? 'bg-red-50 text-[#C81E1E] border-red-200'
                                        : h.take_profit.status === 'HOLD_PENALTY'
                                        ? 'bg-red-50 text-red-700 border-red-200'
                                        : 'bg-blue-50 text-blue-800 border-blue-200'
                                    }`}
                                  >
                                    {h.take_profit.label}
                                    {h.take_profit.drawdown_from_peak_pct < -0.5 && h.take_profit.status !== 'HOLD_PENALTY'
                                      ? ` (高点${h.take_profit.drawdown_from_peak_pct.toFixed(1)}%)`
                                      : ''}
                                  </span>
                                </div>
                              )}
                            </td>
                            <td className="py-2.5 px-4 text-right whitespace-nowrap">
                              {isEditing ? (
                                <div className="inline-flex items-center gap-1">
                                  <button
                                    type="button"
                                    disabled={savingEdit}
                                    onClick={() => void handleSaveEdit(h)}
                                    className="p-1 rounded bg-blue-700 text-white hover:bg-blue-800 cursor-pointer"
                                    aria-label="保存修改"
                                  >
                                    <Check className="w-3.5 h-3.5" />
                                  </button>
                                  <button
                                    type="button"
                                    onClick={() => setEditingCode(null)}
                                    className="p-1 rounded bg-slate-200 text-slate-700 hover:bg-slate-300 cursor-pointer"
                                    aria-label="取消修改"
                                  >
                                    <X className="w-3.5 h-3.5" />
                                  </button>
                                </div>
                              ) : (
                                <div className="inline-flex items-center gap-2.5">
                                  <button
                                    type="button"
                                    onClick={() => handleStartEdit(h)}
                                    aria-label={`编辑基金 ${h.fund_name}`}
                                    className="inline-flex items-center gap-1 text-slate-500 hover:text-blue-700 font-medium cursor-pointer"
                                  >
                                    <Pencil className="w-3.5 h-3.5" />
                                    <span>编辑</span>
                                  </button>
                                  <button
                                    type="button"
                                    onClick={() => handleDelete(h)}
                                    aria-label={`删除基金 ${h.fund_name}`}
                                    className="inline-flex items-center gap-1 text-slate-400 hover:text-red-600 font-medium cursor-pointer"
                                  >
                                    <Trash2 className="w-3.5 h-3.5" />
                                    <span>删除</span>
                                  </button>
                                </div>
                              )}
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              ) : (
                <table className="text-left text-xs tabular-nums">
                  <thead>
                    <tr className="border-b border-slate-200 text-slate-500 bg-white">
                      <th scope="col" className="py-2.5 px-4 font-semibold whitespace-nowrap">基金名称 / 代码</th>
                      <th scope="col" className="py-2.5 px-3 font-semibold text-right whitespace-nowrap">最新单位净值</th>
                      <th scope="col" className="py-2.5 px-3 font-semibold text-right whitespace-nowrap">盘中估算涨跌</th>
                      <th scope="col" className="py-2.5 px-3 font-semibold text-right whitespace-nowrap">官方公布涨跌</th>
                      <th scope="col" className="py-2.5 px-3 font-semibold text-right whitespace-nowrap">估值误差</th>
                      <th scope="col" className="py-2.5 px-4 font-semibold whitespace-nowrap">数据状态</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {filtered.map((h) => {
                      const est = Number(h.est_chg_pct ?? 0);
                      const hasOff = h.is_official_nav && h.official_chg_pct !== null && h.official_chg_pct !== undefined;
                      const off = hasOff ? Number(h.official_chg_pct) : null;
                      const diff = off !== null ? est - off : null;
                      return (
                        <tr key={h.fund_code} className="hover:bg-slate-50/70">
                          <th scope="row" className="py-2.5 px-4 font-normal">
                            <button type="button" onClick={() => openInspector(h.fund_code)} className="text-left hover:text-blue-700 cursor-pointer">
                              <div className="font-semibold text-slate-900 whitespace-nowrap">{h.fund_name}</div>
                              <div className="text-slate-400 font-mono text-[11px]">{h.fund_code}</div>
                            </button>
                          </th>
                          <td className="py-2.5 px-3 text-right font-mono text-slate-800">{Number(h.current_nav ?? 0).toFixed(4)}</td>
                          <td className={`py-2.5 px-3 text-right font-semibold ${est >= 0 ? 'text-red-600' : 'text-emerald-700'}`}>
                            {est >= 0 ? '+' : ''}
                            {est.toFixed(2)}%
                          </td>
                          <td className={`py-2.5 px-3 text-right font-bold ${off === null ? 'text-slate-400' : off >= 0 ? 'text-red-600' : 'text-emerald-700'}`}>
                            {off === null ? '待公布' : `${off >= 0 ? '+' : ''}${off.toFixed(2)}%`}
                          </td>
                          <td className="py-2.5 px-3 text-right text-slate-600">
                            {diff === null ? '--' : `${diff >= 0 ? '+' : ''}${diff.toFixed(2)}%`}
                          </td>
                          <td className="py-2.5 px-4 whitespace-nowrap">
                            <span
                              className={`px-2 py-0.5 rounded text-[10px] font-semibold ${
                                hasOff ? 'bg-emerald-50 text-emerald-700 border border-emerald-200' : 'bg-blue-50 text-blue-700 border border-blue-200'
                              }`}
                            >
                              {hasOff ? '官方净值已更新' : '盘中实时估算'}
                            </span>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>
          </section>
        </div>
      )}

      {/* ==================== 子视图 2：大类缺口 + 行业穿透 + 重仓重叠（原抽屉归位） ==================== */}
      {subTab === 'exposure' && (
        <div className="space-y-4 fade-in">
          <ExposureCharts exposure={exposure} loading={expLoading} />

          <section className="inst-panel rounded-lg p-4 sm:p-5 space-y-3">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <Layers className="w-4 h-4 text-slate-700" />
                <h3 className="text-xs font-bold text-slate-900">底层重仓股交叉重叠穿透（防多基同买同一批重仓股）</h3>
              </div>
              <span className="text-[11px] text-slate-400">
                {String(overlap.summary || overlap.verdict || '季报前十大重仓穿透')}
              </span>
            </div>

            {overlapPairs.length === 0 ? (
              <div className="p-3 rounded-md bg-slate-50 border border-slate-200 text-xs text-slate-600">
                当前组合底层重仓股票交叉重叠度低，风格分散度良好。
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-xs text-left tabular-nums">
                  <thead>
                    <tr className="border-b border-slate-200 text-slate-500">
                      <th className="py-2 px-3 font-semibold">重仓股 / 基金对</th>
                      <th className="py-2 px-3 font-semibold text-right">重叠度 / 合计穿透占比</th>
                      <th className="py-2 px-3 font-semibold">涉及基金</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {overlapPairs.slice(0, 8).map((row, idx) => (
                      <tr key={idx} className="hover:bg-slate-50/70">
                        <td className="py-2 px-3 font-semibold text-slate-900">
                          {String(row.stock_name || row.pair_name || row.fund_a || `重叠项 ${idx + 1}`)}
                        </td>
                        <td className="py-2 px-3 text-right font-mono font-bold text-amber-700">
                          {Number(row.overlap_pct ?? row.total_weight_pct ?? row.similarity_pct ?? 0).toFixed(2)}%
                        </td>
                        <td className="py-2 px-3 text-slate-600">
                          {Array.isArray(row.funds) ? row.funds.join(' / ') : String(row.fund_b || row.detail || '--')}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </div>
      )}

      {/* ==================== 子视图 3：极端行情压力测试 + 收益三归因 + 估值自检 + 调仓影子追踪 ==================== */}
      {subTab === 'stress' && (
        <div className="space-y-4 fade-in">
          {/* 私行级专业双卡：收益归因拆解 + 盘中估值偏差监测 */}
          <section className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div className="inst-panel rounded-xl p-4 sm:p-5 space-y-3" data-testid="three-way-attribution-card">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5">
                    <Scale className="w-4 h-4 text-blue-700 shrink-0" />
                    <h3 className="text-[13px] font-bold text-slate-900">收益归因拆解</h3>
                    <MetricTooltip specKey="three_way" />
                  </div>
                  <p className="text-[11px] text-slate-500 mt-0.5">拆分市场行情、选基超额与择时操作三项贡献</p>
                </div>
                <span className="px-2 py-0.5 rounded bg-slate-100 text-[10px] font-mono font-semibold text-slate-500 shrink-0">
                  恒等式平账
                </span>
              </div>
              {threeWayAttr && threeWayAttr.has_holdings ? (
                <>
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 sm:gap-0 sm:border sm:border-slate-200 sm:rounded-lg sm:divide-x sm:divide-slate-200 text-xs tabular-nums">
                    <div className="p-3 rounded-lg border border-slate-200 bg-white sm:rounded-none sm:border-0 sm:bg-transparent">
                      <div className="text-[10.5px] text-slate-500">市场行情 (Beta)</div>
                      <div className={`text-sm font-bold font-mono mt-1 ${threeWayAttr.market_beta_pct >= 0 ? 'text-red-600' : 'text-emerald-700'}`}>
                        {threeWayAttr.market_beta_pct >= 0 ? '+' : ''}
                        {threeWayAttr.market_beta_pct.toFixed(2)}%
                      </div>
                    </div>
                    <div className="p-3 rounded-lg border border-slate-200 bg-white sm:rounded-none sm:border-0 sm:bg-transparent">
                      <div className="text-[10.5px] text-slate-500">选基超额 (Alpha)</div>
                      <div className={`text-sm font-bold font-mono mt-1 ${threeWayAttr.selection_alpha_pct >= 0 ? 'text-red-600' : 'text-emerald-700'}`}>
                        {threeWayAttr.selection_alpha_pct >= 0 ? '+' : ''}
                        {threeWayAttr.selection_alpha_pct.toFixed(2)}%
                      </div>
                    </div>
                    <div className="p-3 rounded-lg border border-slate-200 bg-white sm:rounded-none sm:border-0 sm:bg-transparent">
                      <div className="text-[10.5px] text-slate-500">择时与纪律</div>
                      <div className={`text-sm font-bold font-mono mt-1 ${threeWayAttr.timing_discipline_pct >= 0 ? 'text-red-600' : 'text-emerald-700'}`}>
                        {threeWayAttr.timing_discipline_pct >= 0 ? '+' : ''}
                        {threeWayAttr.timing_discipline_pct.toFixed(2)}%
                      </div>
                    </div>
                    <div className="p-3 rounded-lg border border-slate-200 bg-slate-50/80 sm:rounded-none sm:border-0">
                      <div className="text-[10.5px] text-slate-600 font-semibold">组合总收益</div>
                      <div className={`text-sm font-extrabold font-mono mt-1 ${threeWayAttr.total_return_pct >= 0 ? 'text-red-600' : 'text-emerald-700'}`}>
                        {threeWayAttr.total_return_pct >= 0 ? '+' : ''}
                        {threeWayAttr.total_return_pct.toFixed(2)}%
                      </div>
                    </div>
                  </div>
                  <p className="text-[11.5px] text-slate-600 leading-relaxed">{threeWayAttr.verdict}</p>
                </>
              ) : (
                <div className="p-3.5 rounded-lg bg-slate-50 border border-dashed border-slate-300 text-xs text-slate-500 leading-relaxed">
                  导入实盘持仓后，系统将按实际持有期自动拆解「市场行情 (Beta)」「选基超额 (Alpha)」与「择时及交易纪律」三项贡献。
                </div>
              )}
            </div>

            <div className="inst-panel rounded-xl p-4 sm:p-5 space-y-3" data-testid="valuation-calibration-card">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5">
                    <FileCheck2 className="w-4 h-4 text-emerald-700 shrink-0" />
                    <h3 className="text-[13px] font-bold text-slate-900">盘中估值偏差监测</h3>
                    <MetricTooltip specKey="val_calibration" align="right" />
                  </div>
                  <p className="text-[11px] text-slate-500 mt-0.5">近 60 日自动比对盘中估算与盘后官方净值</p>
                </div>
                <span className="px-2 py-0.5 rounded bg-slate-100 text-[10px] font-mono font-semibold text-slate-500 tabular-nums shrink-0">
                  {valCalSummary?.calibrated_funds ?? 0}/{valCalSummary?.total_funds ?? holdings.length} 已采样
                </span>
              </div>
              <div className="grid grid-cols-3 border border-slate-200 rounded-lg divide-x divide-slate-200 text-xs tabular-nums">
                <div className="p-3">
                  <div className="text-[10.5px] text-slate-500">平均误差 (MAE)</div>
                  <div className="text-sm font-bold font-mono text-slate-900 mt-1">
                    {valCalSummary?.portfolio_avg_mae_pct !== null && valCalSummary?.portfolio_avg_mae_pct !== undefined
                      ? `±${valCalSummary.portfolio_avg_mae_pct.toFixed(2)}%`
                      : '累计中'}
                  </div>
                </div>
                <div className="p-3">
                  <div className="text-[10.5px] text-slate-500">动态校准标的</div>
                  <div className="text-sm font-bold font-mono text-blue-700 mt-1">
                    {valCalSummary?.self_repaired_count ?? 0} 只
                  </div>
                </div>
                <div className="p-3">
                  <div className="text-[10.5px] text-slate-500">显著偏离预警</div>
                  <div className={`text-sm font-bold font-mono mt-1 ${(valCalSummary?.drift_alert_count ?? 0) > 0 ? 'text-amber-700' : 'text-emerald-700'}`}>
                    {valCalSummary?.drift_alert_count ?? 0} 只
                  </div>
                </div>
              </div>
              {valCalSummary && valCalSummary.drift_alerts && valCalSummary.drift_alerts.length > 0 ? (
                <div className="space-y-1.5">
                  {valCalSummary.drift_alerts.slice(0, 3).map((da) => (
                    <div key={da.fund_code} className="px-3 py-1.5 rounded-md bg-amber-50/70 border border-amber-200/80 text-[11px] text-amber-900 flex items-center justify-between gap-2">
                      <span className="font-semibold truncate">{da.fund_name} ({da.fund_code})</span>
                      <span className="shrink-0 font-mono text-[10px] font-bold">{da.attribution_label}</span>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-[11.5px] text-slate-500 leading-relaxed">
                  晚间官方净值原样展示绝不覆盖；配对样本满 5 个交易日后，自动识别仓位漂移、风格漂移与 QDII 汇率时差偏差。
                </p>
              )}
            </div>
          </section>

          <section className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          <div className="inst-panel rounded-xl p-4 sm:p-5 flex flex-col justify-between gap-4">
            <div className="space-y-1.5">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5">
                    <Scale className="w-4 h-4 text-blue-700 shrink-0" />
                    <h3 className="text-[13px] font-bold text-slate-900">调仓前后基准对照</h3>
                  </div>
                  <p className="text-[11px] text-slate-500 mt-0.5">冻结调仓前持仓快照，持续检验调仓真实超额收益</p>
                </div>
                <button
                  type="button"
                  disabled={freezing}
                  onClick={() => void handleFreezeShadow()}
                  className="px-2.5 py-1 rounded-md text-[11px] font-semibold bg-[#0A1628] text-white hover:bg-slate-800 cursor-pointer disabled:opacity-50 shrink-0"
                >
                  {hasShadow ? '更新对照基准' : '冻结调仓前基准'}
                </button>
              </div>
            </div>

            {hasShadow ? (
              <div className="grid grid-cols-3 border border-slate-200 rounded-lg divide-x divide-slate-200 text-xs tabular-nums">
                <div className="p-3">
                  <div className="text-[10.5px] text-slate-500">原持仓基准</div>
                  <div className="text-base font-bold font-mono text-slate-800 mt-1">
                    {Number(shadowComp.shadow_return_pct ?? 0) >= 0 ? '+' : ''}
                    {Number(shadowComp.shadow_return_pct ?? 0).toFixed(2)}%
                  </div>
                </div>
                <div className="p-3">
                  <div className="text-[10.5px] text-slate-500">当前实盘</div>
                  <div className="text-base font-bold font-mono text-slate-800 mt-1">
                    {Number(shadowComp.live_return_pct ?? 0) >= 0 ? '+' : ''}
                    {Number(shadowComp.live_return_pct ?? 0).toFixed(2)}%
                  </div>
                </div>
                <div className="p-3 bg-slate-50/70">
                  <div className="text-[10.5px] text-slate-600 font-semibold">调仓超额收益</div>
                  <div className={`text-base font-extrabold font-mono mt-1 ${shadowExcessPct >= 0 ? 'text-red-600' : 'text-emerald-700'}`}>
                    {shadowExcessPct >= 0 ? '+' : ''}
                    {shadowExcessPct.toFixed(2)}%
                  </div>
                </div>
              </div>
            ) : (
              <div className="p-3.5 rounded-lg bg-slate-50 border border-dashed border-slate-300 text-xs text-slate-500 leading-relaxed">
                尚未建立对照基准。建议在执行「调仓执行」前先冻结当前快照，后续系统将自动按日比对实盘与原持仓的收益差值。
              </div>
            )}
          </div>

          <div className="inst-panel rounded-xl p-4 sm:p-5 space-y-3">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <div className="flex items-center gap-1.5">
                  <ShieldAlert className="w-4 h-4 text-red-600 shrink-0" />
                  <h3 className="text-[13px] font-bold text-slate-900">极端情景压力测试</h3>
                  <MetricTooltip specKey="cvar99" align="right" />
                </div>
                <p className="text-[11px] text-slate-500 mt-0.5">基于历史危机区间测算组合潜在最大回撤</p>
              </div>
              {cvar99 !== null && (
                <span className="text-[11px] font-mono font-bold px-2 py-0.5 rounded-md bg-red-50 text-red-700 border border-red-200 tabular-nums shrink-0">
                  CVaR 99% -{Math.abs(cvar99).toFixed(1)}%
                </span>
              )}
            </div>
            {(crossMarketBeta !== null || hs300Beta !== null || safetyMarginSummary || lockedHoldingsSummary || dualAcHoldings.length > 0) && (
              <div className="flex flex-wrap items-center gap-2 text-[11px] tabular-nums">
                {crossMarketBeta !== null && (
                  <span className="px-2 py-0.5 rounded bg-indigo-50 text-indigo-800 border border-indigo-200 font-mono">
                    跨市场真实 Beta {crossMarketBeta.toFixed(2)}
                  </span>
                )}
                {hs300Beta !== null && (
                  <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-700 border border-slate-200 font-mono">
                    沪深300相关性 Beta {hs300Beta.toFixed(2)}
                  </span>
                )}
                {overseasWeightPct !== null && overseasWeightPct > 0.1 && (
                  <span className="px-2 py-0.5 rounded bg-blue-50 text-blue-700 border border-blue-200 font-mono">
                    海外占比 {overseasWeightPct.toFixed(1)}%
                  </span>
                )}
                {lockedHoldingsSummary && Number(lockedHoldingsSummary.locked_count ?? 0) > 0 && (
                  <span className="px-2 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-300 font-semibold">
                    封闭锁定期 {Number(lockedHoldingsSummary.locked_count ?? 0)} 只
                    {Number(lockedHoldingsSummary.locked_weight_pct ?? 0) > 0
                      ? `（占 ${Number(lockedHoldingsSummary.locked_weight_pct).toFixed(1)}%）`
                      : ''}
                  </span>
                )}
                {dualAcHoldings.length > 0 && (
                  <span className="px-2 py-0.5 rounded bg-orange-50 text-orange-800 border border-orange-200 font-semibold">
                    同基 A/C 双持 {dualAcHoldings.length} 组
                  </span>
                )}
              </div>
            )}
            {safetyMarginSummary && Boolean(safetyMarginSummary.is_in_loss || safetyMarginSummary.status_label || safetyMarginSummary.summary) && (
              <div className="rounded-md bg-rose-50/70 border border-rose-200 px-2.5 py-1.5 text-[11px] text-rose-900">
                <strong>安全垫实态：</strong>
                {String(safetyMarginSummary.status_label || safetyMarginSummary.summary || (safetyMarginSummary.is_in_loss ? '当前处于浮亏区，安全垫已穿透（0.00）' : '安全垫正常'))}
              </div>
            )}
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs tabular-nums">
                <thead>
                  <tr className="border-b border-slate-200 text-slate-500">
                    <th className="py-2 pr-2 font-semibold">历史极端情景</th>
                    <th className="py-2 px-2 text-right font-semibold">预估最大回撤</th>
                    <th className="py-2 pl-2 text-right font-semibold">预估最大浮亏</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {stressScenarios.map((sc) => (
                    <tr key={sc.name}>
                      <td className="py-2 pr-2">
                        <div className="font-semibold text-slate-800">{sc.name}</div>
                        {sc.period && <div className="text-[10px] text-slate-400">{sc.period}</div>}
                      </td>
                      <td className="py-2 px-2 text-right font-bold text-emerald-700">{sc.estDrop.toFixed(2)}%</td>
                      <td className="py-2 pl-2 text-right font-semibold text-slate-700">
                        -¥{Math.abs(sc.estLoss).toLocaleString('zh-CN', { maximumFractionDigits: 0 })}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
          </section>

          {/* 前瞻决策留档记录（每日只读冻结验真） */}
          <section className="inst-panel rounded-xl overflow-hidden" data-testid="forward-audit-card">
            <div className="px-4 py-3 inst-panel-header flex flex-wrap items-start justify-between gap-2">
              <div className="min-w-0">
                <div className="flex items-center gap-1.5">
                  <FileCheck2 className="w-4 h-4 text-blue-700 shrink-0" />
                  <h3 className="text-[13px] font-bold text-slate-900">前瞻决策留档记录</h3>
                </div>
                <p className="text-[11px] text-slate-500 mt-0.5">每日只读归档历史配置建议，满 30/90/180 日对照沪深 300 验真</p>
              </div>
              <span className="text-[11px] font-mono text-slate-500 tabular-nums shrink-0">
                已归档 {recentAuditLogs.length} 条
                {forwardAudit?.status ? ` · ${String(forwardAudit.status)}` : ''}
              </span>
            </div>
            {recentAuditLogs.length === 0 ? (
              <div className="p-4 text-xs text-slate-500 leading-relaxed">
                系统已自动启用前瞻审计（每个交易日最多留存 1 条不可篡改快照），后续将按 30/90/180 天自动对照基准检验胜率。
              </div>
            ) : (
              <>
                {/* 移动端 (<640px) 前瞻决策留档紧凑卡片视图 */}
                <div className="sm:hidden divide-y divide-slate-100" data-testid="forward-audit-mobile-cards">
                  {[...recentAuditLogs].reverse().slice(0, 8).map((lg, i) => {
                    const tw = (lg.target_weights || {}) as Record<string, unknown>;
                    const fundCodes = Array.isArray(lg.fund_codes) ? lg.fund_codes : [];
                    const fundCount = Object.keys(tw).length || fundCodes.length;
                    const pt = Number(lg.hs300_point ?? lg.c300_close ?? 0);
                    const dateLabel = String(lg.date || lg.trade_date || (typeof lg.timestamp === 'string' ? lg.timestamp.slice(0, 10) : '') || '--');
                    const regimeLabel = String(lg.market_regime || (lg.tier ? `${lg.tier} 量化方案` : 'NEUTRAL'));
                    const actionLabel = String(lg.verdict_action || lg.model || 'HOLD');
                    return (
                      <div key={`fa-m-${i}`} className="p-3.5 space-y-1.5 text-xs tabular-nums">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-mono font-bold text-slate-900">{dateLabel}</span>
                          <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-700 text-[11px] font-semibold">
                            {actionLabel}
                          </span>
                        </div>
                        <div className="flex items-center justify-between gap-2 text-[11px] text-slate-500">
                          <span className="truncate">{regimeLabel}</span>
                          <span className="font-mono shrink-0">
                            沪深300 {pt > 0 ? pt.toLocaleString('zh-CN', { maximumFractionDigits: 1 }) : '--'} · {fundCount} 只
                          </span>
                        </div>
                      </div>
                    );
                  })}
                </div>
                <div tabIndex={0} role="region" aria-label="前瞻决策留档记录表" className="hidden sm:block overflow-x-auto">
                  <table className="w-full text-xs text-left tabular-nums">
                    <thead>
                      <tr className="border-b border-slate-200 bg-white text-slate-500 text-[11px]">
                        <th className="py-2 px-4 font-semibold">冻结日期</th>
                        <th className="py-2 px-3 font-semibold">宏观状态</th>
                        <th className="py-2 px-3 font-semibold">定调动作</th>
                        <th className="py-2 px-3 font-semibold text-right">沪深300基准点位</th>
                        <th className="py-2 px-4 font-semibold text-right">跟踪基金数</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {[...recentAuditLogs].reverse().slice(0, 8).map((lg, i) => {
                        const tw = (lg.target_weights || {}) as Record<string, unknown>;
                        const fundCodes = Array.isArray(lg.fund_codes) ? lg.fund_codes : [];
                        const fundCount = Object.keys(tw).length || fundCodes.length;
                        const pt = Number(lg.hs300_point ?? lg.c300_close ?? 0);
                        const dateLabel = String(lg.date || lg.trade_date || (typeof lg.timestamp === 'string' ? lg.timestamp.slice(0, 10) : '') || '--');
                        const regimeLabel = String(lg.market_regime || (lg.tier ? `${lg.tier} 量化方案` : 'NEUTRAL'));
                        const actionLabel = String(lg.verdict_action || lg.model || 'HOLD');
                        return (
                          <tr key={i} className="hover:bg-slate-50/70">
                            <td className="py-2 px-4 font-mono text-slate-800 whitespace-nowrap">{dateLabel}</td>
                            <td className="py-2 px-3 font-medium text-slate-700 whitespace-nowrap">{regimeLabel}</td>
                            <td className="py-2 px-3">
                              <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-700 text-[11px] font-semibold whitespace-nowrap">
                                {actionLabel}
                              </span>
                            </td>
                            <td className="py-2 px-3 text-right font-mono text-slate-700">
                              {pt > 0 ? pt.toLocaleString('zh-CN', { maximumFractionDigits: 1 }) : '--'}
                            </td>
                            <td className="py-2 px-4 text-right font-mono text-slate-600 whitespace-nowrap">{fundCount} 只</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </>
            )}
          </section>
        </div>
      )}

      {/* ==================== 子视图 4：多账本合并总览（只读不落盘） ==================== */}
      {subTab === 'audit' && (
        <PrivateFourDimAuditCard
          ledgerId={activeLedgerId}
          ledgerName={ledgerName}
          tier="C3"
          refreshTick={refreshTick}
          onSynced={(msg) => notifyDataMutated(msg)}
          onNotify={pushToast}
        />
      )}

      {subTab === 'consolidated' && (
        <div className="space-y-4 fade-in" data-testid="consolidated-ledgers-panel">
          {loadingConsolidated && !consolidated ? (
            <div className="inst-panel rounded-lg p-6 text-center text-xs text-slate-500">
              正在穿透聚合所有非空实盘账本（严格只读）...
            </div>
          ) : !consolidated || consolidated.ledger_count === 0 ? (
            <div className="inst-panel rounded-lg p-6 text-center text-xs text-slate-500">
              暂无可聚合的非空实盘账本。可在「数据与账本」中创建或批量导入分账。
            </div>
          ) : (
            <>
              <section className="grid grid-cols-2 lg:grid-cols-4 gap-2.5 tabular-nums">
                <div className="inst-panel rounded-lg p-3.5">
                  <div className="text-[11px] text-slate-500">跨户总资产（含现金）</div>
                  <div className="text-lg font-bold text-slate-900 mt-1">
                    ¥{consolidated.total_equity.toLocaleString('zh-CN', { minimumFractionDigits: 2 })}
                  </div>
                  <div className="text-[11px] text-slate-400 mt-0.5">
                    {consolidated.ledger_count} 个实盘账本 · {consolidated.unique_fund_count} 只唯一基金
                  </div>
                </div>
                <div className="inst-panel rounded-lg p-3.5">
                  <div className="text-[11px] text-slate-500">合计浮动盈亏</div>
                  <div
                    className={`text-lg font-bold mt-1 ${
                      consolidated.total_floating_pnl >= 0 ? 'text-[#C81E1E]' : 'text-[#047857]'
                    }`}
                  >
                    {consolidated.total_floating_pnl >= 0 ? '+' : '-'}¥
                    {Math.abs(consolidated.total_floating_pnl).toLocaleString('zh-CN', { minimumFractionDigits: 2 })}
                  </div>
                  <div className="text-[11px] text-slate-400 mt-0.5">
                    收益率 {consolidated.total_floating_pnl_pct >= 0 ? '+' : ''}
                    {consolidated.total_floating_pnl_pct.toFixed(2)}%
                  </div>
                </div>
                <div className="inst-panel rounded-lg p-3.5">
                  <div className="text-[11px] text-slate-500">汇总活期现金</div>
                  <div className="text-lg font-bold text-slate-900 mt-1">
                    ¥{consolidated.total_available_cash.toLocaleString('zh-CN', { minimumFractionDigits: 2 })}
                  </div>
                  <div className="text-[11px] text-slate-400 mt-0.5">
                    在途资金 ¥{consolidated.total_in_transit_cash.toLocaleString('zh-CN', { minimumFractionDigits: 2 })}
                  </div>
                </div>
                <div className="inst-panel rounded-lg p-3.5">
                  <div className="text-[11px] text-slate-500">重复 / A+C 双持预警</div>
                  <div className="text-lg font-bold text-amber-700 mt-1">
                    {consolidated.duplicate_funds.length} / {consolidated.ac_dual_pairs.length}
                  </div>
                  <div className="text-[11px] text-slate-400 mt-0.5">跨户重复基金 / 同基 A+C 双持</div>
                </div>
              </section>

              {consolidated.account_diagnosis && (
                <AccountDiagnosisCard
                  diagnosis={consolidated.account_diagnosis}
                  scopeLabel="家庭总账户全局诊断"
                />
              )}

              <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                <section className="inst-panel rounded-lg overflow-hidden">
                  <div className="px-4 py-2.5 bg-slate-50 border-b border-slate-200 flex items-center justify-between text-xs">
                    <span className="font-bold text-slate-900">全户大类资产真实暴露</span>
                    <span className="text-[11px] text-slate-400">只读穿透</span>
                  </div>
                  <div className="divide-y divide-slate-100 text-xs tabular-nums">
                    {consolidated.asset_class_breakdown.map((ac) => (
                      <div key={ac.asset_class} className="px-4 py-2 flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <span className="font-medium text-slate-800 truncate">{ac.asset_class}</span>
                          {ac.fund_count > 0 && (
                            <span className="text-[10px] text-slate-400">{ac.fund_count} 只</span>
                          )}
                        </div>
                        <div className="flex items-center gap-3 shrink-0">
                          <span className="font-mono text-slate-600">{ac.weight_pct.toFixed(1)}%</span>
                          <span className="font-semibold text-slate-900 w-24 text-right">
                            ¥{ac.market_value.toLocaleString('zh-CN', { minimumFractionDigits: 2 })}
                          </span>
                        </div>
                      </div>
                    ))}
                  </div>
                </section>

                <section className="inst-panel rounded-lg overflow-hidden">
                  <div className="px-4 py-2.5 bg-slate-50 border-b border-slate-200 flex items-center justify-between text-xs">
                    <span className="font-bold text-slate-900">按账本拆分明细</span>
                    <span className="text-[11px] text-slate-400">{consolidated.ledger_breakdown.length} 个账本</span>
                  </div>
                  <div className="divide-y divide-slate-100 text-xs tabular-nums">
                    {consolidated.ledger_breakdown.map((lb) => (
                      <div key={lb.ledger_id} className="px-4 py-2 flex items-center justify-between gap-2">
                        <div className="min-w-0">
                          <div className="font-semibold text-slate-800 truncate">{lb.ledger_name}</div>
                          <div className="text-[10px] text-slate-400">
                            {lb.holding_count} 只 · 现金 ¥{lb.available_cash.toFixed(2)} · 占比 {lb.weight_pct.toFixed(1)}%
                          </div>
                        </div>
                        <div className="text-right shrink-0">
                          <div className="font-semibold text-slate-900">
                            ¥{lb.total_equity.toLocaleString('zh-CN', { minimumFractionDigits: 2 })}
                          </div>
                          <div className={`text-[10px] ${lb.floating_pnl >= 0 ? 'text-[#C81E1E]' : 'text-[#047857]'}`}>
                            {lb.floating_pnl >= 0 ? '+' : ''}¥{lb.floating_pnl.toFixed(2)}
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                </section>
              </div>

              {(consolidated.duplicate_funds.length > 0 || consolidated.ac_dual_pairs.length > 0) && (
                <section className="inst-panel rounded-lg p-3.5 border-l-4 border-l-amber-500 space-y-2.5 text-xs">
                  <div className="font-bold text-slate-900">跨户重复持有与同基 A+C 双持预警</div>
                  {consolidated.duplicate_funds.length > 0 && (
                    <div className="space-y-1">
                      <div className="text-[11px] font-semibold text-amber-800">
                        跨户重复持有的基金（{consolidated.duplicate_funds.length} 只）
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        {consolidated.duplicate_funds.map((df) => (
                          <span
                            key={df.fund_code}
                            className="px-2 py-0.5 rounded bg-amber-50 border border-amber-200 text-amber-900 text-[11px]"
                          >
                            {df.fund_code} {df.fund_name}（{df.account_count}户 · ¥{df.market_value.toLocaleString('zh-CN', { minimumFractionDigits: 2 })}）
                          </span>
                        ))}
                      </div>
                    </div>
                  )}
                  {consolidated.ac_dual_pairs.length > 0 && (
                    <div className="space-y-1">
                      <div className="text-[11px] font-semibold text-red-700">
                        同基 A+C 双持（{consolidated.ac_dual_pairs.length} 组）
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        {consolidated.ac_dual_pairs.map((p) => (
                          <span
                            key={p.base_name}
                            className="px-2 py-0.5 rounded bg-red-50 border border-red-200 text-red-800 text-[11px]"
                          >
                            {p.base_name}（A: {p.a_codes.join('/')} · C: {p.c_codes.join('/')} · 合计 ¥
                            {p.combined_market_value.toLocaleString('zh-CN', { minimumFractionDigits: 2 })}）
                          </span>
                        ))}
                      </div>
                    </div>
                  )}
                </section>
              )}
            </>
          )}
        </div>
      )}

      <CashflowModal
        open={cashflowModalOpen}
        ledgerId={activeLedgerId}
        ledgerName={ledgerName}
        summary={cashflowSummary}
        onUpdated={(next) => setCashflowSummary(next)}
        onClose={() => setCashflowModalOpen(false)}
        onNotify={pushToast}
      />

      <QuickAddHoldingModal
        open={quickAddOpen}
        onClose={() => setQuickAddOpen(false)}
        existingHoldings={holdings}
      />

      <BulkHoldingDaysModal
        open={bulkDaysOpen}
        onClose={() => setBulkDaysOpen(false)}
        ledgerId={activeLedgerId}
        ledgerName={ledgerName}
        under7dCount={under7dCount}
        totalHoldings={holdings.length}
      />
    </div>
  );
}
