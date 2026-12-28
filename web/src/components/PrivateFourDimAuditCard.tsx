import { useCallback, useEffect, useState } from 'react';
import {
  ShieldCheck,
  ShieldAlert,
  Camera,
  Layers,
  RefreshCw,
  CheckCircle2,
  AlertTriangle,
  TrendingUp,
  Activity,
  Target,
  Compass,
  Clock,
  Database,
} from 'lucide-react';
import {
  api,
  type PrivateFourDimAuditResponse,
  type PrivateAuditHorizonStat,
} from '../api/client';

interface PrivateFourDimAuditCardProps {
  ledgerId: string;
  ledgerName?: string;
  tier?: string;
  refreshTick?: number;
  onSynced?: (msg: string) => void | Promise<void>;
  onNotify?: (msg: string, tone?: 'default' | 'success' | 'warning' | 'error') => void;
}

const MATURITY_LABELS: Record<string, string> = {
  // 新版后端枚举
  UNINITIALIZED: '尚无快照 · 待首日留痕',
  DEGRADED_OBSERVATION: '降级观察 · 待数据追平',
  EARLY_STAGE: '早期观察 (<5日)',
  SHORT_TERM_T5: '短期积累 (5~19日)',
  MATURE_T20: '统计成熟 (≥20日)',
  // 旧版枚举兼容
  EMPTY: '尚无快照 · 待首日留痕',
  SEEDED: '首日已锚定 · 待前瞻成熟',
  EARLY: '早期观察 (<5日)',
  DEVELOPING: '积累期 (5~19日)',
  MATURE: '统计成熟 (≥20日)',
  MOBILE_LOCAL_UNSUPPORTED: '移动端离线只读',
};

function fmtPct(v: unknown, digits = 2, showSign = false): string {
  const n = Number(v);
  if (!Number.isFinite(n)) return '—';
  const sign = showSign && n > 0 ? '+' : '';
  return `${sign}${n.toFixed(digits)}%`;
}

function fmtYuan(v: unknown, showSign = false): string {
  const n = Number(v);
  if (!Number.isFinite(n)) return '—';
  const sign = showSign && n > 0 ? '+' : n < 0 ? '-' : '';
  return `${sign}¥${Math.abs(n).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function shortHash(h?: string): string {
  const s = String(h || '').trim();
  if (!s) return '—';
  if (s.length <= 16) return s;
  return `${s.slice(0, 8)}…${s.slice(-6)}`;
}

function readHorizonHitRate(h?: PrivateAuditHorizonStat): string {
  if (!h) return '待成熟';
  const rate = h.win_rate_pct ?? h.net_hit_rate_pct ?? h.hit_rate_pct;
  if (rate === null || rate === undefined || Number.isNaN(Number(rate))) return '待成熟';
  return `${Number(rate).toFixed(1)}%`;
}

function readHorizonSamples(h?: PrivateAuditHorizonStat): string {
  if (!h) return '0 样本';
  const m = Number(h.evaluated_count ?? h.matured_samples ?? h.samples ?? 0);
  const p = Number(h.pending_count ?? 0);
  return p > 0 ? `${m} 样本 · ${p} 待成熟` : `${m} 样本`;
}

function readSubsetCount(sub?: Record<string, unknown>): number {
  if (!sub) return 0;
  return Number(sub.order_count ?? sub.evaluated_count ?? sub.count ?? sub.samples ?? 0);
}

export function PrivateFourDimAuditCard({
  ledgerId,
  ledgerName,
  tier = 'C3',
  refreshTick,
  onSynced,
  onNotify,
}: PrivateFourDimAuditCardProps) {
  const [data, setData] = useState<PrivateFourDimAuditResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [recordingOne, setRecordingOne] = useState(false);
  const [recordingAll, setRecordingAll] = useState(false);
  const [syncingNav, setSyncingNav] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadAudit = useCallback(async () => {
    if (!ledgerId) return;
    setLoading(true);
    setErrorMsg(null);
    try {
      const res = await api.getPrivateFourDimAudit(ledgerId, tier);
      setData(res);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : '加载四维实证回检失败');
    } finally {
      setLoading(false);
    }
  }, [ledgerId, tier]);

  useEffect(() => {
    void loadAudit();
  }, [loadAudit, refreshTick]);

  const handleSyncHoldingsNav = async () => {
    if (!ledgerId || syncingNav) return;
    setSyncingNav(true);
    try {
      const res = await api.syncHoldingsNav({
        ledger_id: ledgerId,
        all_live_ledgers: false,
      });
      const beforeStr = `${Number(res.coverage_before_pct ?? 0).toFixed(1)}%`;
      const afterStr = `${Number(res.coverage_after_pct ?? 0).toFixed(1)}%`;
      const msg =
        res.status === 'up_to_date' || res.status === 'no_missing'
          ? `持仓历史净值已最新（统一湖仓覆盖率 ${afterStr}）`
          : `已补齐 ${res.synced_count} 只持仓历史净值（覆盖率 ${beforeStr} → ${afterStr}${res.failed_codes?.length ? `，${res.failed_codes.length} 只暂未获取到` : ''}）`;
      if (onSynced) {
        await onSynced(msg);
      } else {
        onNotify?.(msg, res.failed_codes?.length ? 'warning' : 'success');
      }
      await loadAudit();
    } catch (err) {
      onNotify?.(err instanceof Error ? err.message : '补齐持仓历史净值失败', 'error');
    } finally {
      setSyncingNav(false);
    }
  };

  const handleRecordOne = async () => {
    if (!ledgerId || recordingOne || recordingAll) return;
    setRecordingOne(true);
    try {
      const res = await api.recordPrivateAuditSnapshot({
        ledger_id: ledgerId,
        tier,
        record_all_live: false,
        force_update_same_day: false,
      });
      onNotify?.(
        `已归档 ${ledgerName || ledgerId} 快照（门禁：${res.quality_gate || '—'}）`,
        res.quality_gate === 'VERIFIED' ? 'success' : 'warning'
      );
      await loadAudit();
    } catch (err) {
      onNotify?.(err instanceof Error ? err.message : '归档建议快照失败', 'error');
    } finally {
      setRecordingOne(false);
    }
  };

  const handleRecordAll = async () => {
    if (recordingOne || recordingAll) return;
    setRecordingAll(true);
    try {
      const res = await api.recordPrivateAuditSnapshot({
        tier,
        record_all_live: true,
        force_update_same_day: false,
      });
      onNotify?.(
        `已完成 ${res.recorded_count} 个实盘账本归档（门禁：${res.quality_gate || '—'}）`,
        res.quality_gate === 'VERIFIED' ? 'success' : 'warning'
      );
      await loadAudit();
    } catch (err) {
      onNotify?.(err instanceof Error ? err.message : '一键归档全部实盘账本失败', 'error');
    } finally {
      setRecordingAll(false);
    }
  };

  const chainVerified = Boolean(data?.chain_verified);
  const totalSnaps = Number(data?.total_snapshots ?? 0);
  const degradedSnaps = Number(data?.degraded_snapshots ?? 0);
  const verifiedSnaps = Number(data?.verified_snapshots ?? 0);
  const dimA = data?.dim_a_advice_accuracy;
  const dimB = data?.dim_b_prediction_boundary;
  const dimC = data?.dim_c_risk_defense;
  const dimD = data?.dim_d_money_making;
  const snapshots = data?.recent_snapshots || [];
  const overallGate = String(
    data?.quality_gate ||
      dimB?.latest_quality_gate ||
      (totalSnaps === 0
        ? 'PENDING'
        : verifiedSnaps > 0
          ? 'VERIFIED'
          : degradedSnaps > 0
            ? 'DEGRADED'
            : 'PENDING')
  ).toUpperCase();
  const maturityKey = String(data?.maturity_stage || (totalSnaps === 0 ? 'UNINITIALIZED' : 'EARLY_STAGE'));
  const maturityLabel = MATURITY_LABELS[maturityKey] || maturityKey;

  return (
    <div className="space-y-4 fade-in">
      {/* 顶部哈希链校验 + 质量门禁 + 操作栏 */}
      <section className="inst-panel rounded-lg p-4 space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1.5 min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-sm font-bold text-slate-900">私有持仓四维实证回检</h2>
              <span
                className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold border ${
                  totalSnaps === 0
                    ? 'bg-slate-100 text-slate-600 border-slate-200'
                    : chainVerified
                      ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                      : 'bg-amber-50 text-amber-800 border-amber-200'
                }`}
              >
                {totalSnaps === 0 ? (
                  <Clock className="w-3.5 h-3.5" />
                ) : chainVerified ? (
                  <ShieldCheck className="w-3.5 h-3.5" />
                ) : (
                  <ShieldAlert className="w-3.5 h-3.5" />
                )}
                {totalSnaps === 0 ? '尚未建档' : chainVerified ? 'SHA256 链已验真' : '哈希链待核验'}
              </span>
              <span
                className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold border ${
                  overallGate === 'VERIFIED'
                    ? 'bg-blue-50 text-blue-700 border-blue-200'
                    : overallGate === 'DEGRADED'
                      ? 'bg-amber-50 text-amber-800 border-amber-200'
                      : 'bg-slate-100 text-slate-600 border-slate-200'
                }`}
              >
                {overallGate === 'VERIFIED' ? (
                  <CheckCircle2 className="w-3 h-3" />
                ) : (
                  <AlertTriangle className="w-3 h-3" />
                )}
                门禁：{overallGate}
              </span>
              <span className="inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-medium bg-slate-100 text-slate-700 border border-slate-200">
                {maturityLabel}
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-slate-500 font-mono tabular-nums">
              <span>账本：{ledgerName || ledgerId}</span>
              <span>风险档：{tier}</span>
              <span>累计快照：{totalSnaps}（VERIFIED {verifiedSnaps} / DEGRADED {degradedSnaps}）</span>
              <span>最近日期：{data?.latest_snapshot_date || '—'}</span>
              <span title={data?.head_sha256 || ''}>链头：{shortHash(data?.head_sha256)}</span>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={() => void loadAudit()}
              disabled={loading}
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md text-xs font-medium bg-white text-slate-700 border border-slate-200 hover:bg-slate-50 disabled:opacity-50"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
              刷新
            </button>
            <button
              type="button"
              onClick={() => void handleRecordOne()}
              disabled={recordingOne || recordingAll}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-semibold bg-slate-900 text-white hover:bg-slate-800 disabled:opacity-50"
            >
              <Camera className="w-3.5 h-3.5" />
              {recordingOne ? '归档中…' : '记录今日建议快照'}
            </button>
            <button
              type="button"
              onClick={() => void handleRecordAll()}
              disabled={recordingOne || recordingAll}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50"
            >
              <Layers className="w-3.5 h-3.5" />
              {recordingAll ? '批量归档中…' : '一键归档全部实盘账本'}
            </button>
          </div>
        </div>

        {overallGate === 'DEGRADED' && (
          <div className="rounded-md bg-amber-50/90 border border-amber-200 px-3 py-2 text-[11px] text-amber-900 flex items-start gap-2">
            <AlertTriangle className="w-3.5 h-3.5 mt-0.5 shrink-0 text-amber-600" />
            <span>
              <strong>诚实降级提示：</strong>
              {dimB?.honest_boundary_note ||
                '当前部分快照处于数据滞后或降级窗口（DEGRADED），系统拒绝虚报胜率；仅对满足新鲜度与完整校验的窗口计入正式胜率统计。'}
            </span>
          </div>
        )}

        {errorMsg && (
          <div className="rounded-md bg-red-50 border border-red-200 px-3 py-2 text-xs text-red-700">
            {errorMsg}
          </div>
        )}
      </section>

      {/* 四维指标卡片网格 */}
      {loading && !data ? (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
          {[0, 1, 2, 3].map((k) => (
            <div key={k} className="inst-panel rounded-lg p-4 h-44 animate-pulse bg-slate-50" />
          ))}
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
          {/* (a) 每日建议正确性 */}
          <section className="inst-panel rounded-lg p-4 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <Target className="w-4 h-4 text-blue-600" />
                <h3 className="text-xs font-bold text-slate-900">A · 每日建议正确性</h3>
              </div>
              <span className="text-[11px] font-mono text-slate-500 tabular-nums">
                观望/降级占比 {fmtPct(dimA?.hold_or_degraded_ratio_pct ?? 0, 1)}
              </span>
            </div>

            <div className="grid grid-cols-3 gap-2 tabular-nums">
              {(['T+1', 'T+5', 'T+20'] as const).map((hz) => {
                const stat = dimA?.horizons?.[hz];
                return (
                  <div key={hz} className="rounded-md border border-slate-200 bg-slate-50/70 p-2.5 text-center">
                    <div className="text-[10px] font-semibold text-slate-500">{hz} 扣费净胜率</div>
                    <div className="text-base font-bold font-mono text-slate-900 mt-0.5">
                      {readHorizonHitRate(stat)}
                    </div>
                    <div className="text-[10px] text-slate-500 mt-0.5">{readHorizonSamples(stat)}</div>
                  </div>
                );
              })}
            </div>

            <div className="grid grid-cols-2 gap-2 text-[11px] tabular-nums">
              <div className="rounded border border-slate-100 bg-white px-2.5 py-1.5 flex items-center justify-between">
                <span className="text-slate-500">湖仓内子集</span>
                <span className="font-mono font-semibold text-slate-700">
                  {String(readSubsetCount(dimA?.lakehouse_subset))} 条
                </span>
              </div>
              <div className="rounded border border-slate-100 bg-white px-2.5 py-1.5 flex items-center justify-between">
                <span className="text-slate-500">湖仓外子集</span>
                <span className="font-mono font-semibold text-slate-700">
                  {String(readSubsetCount(dimA?.non_lakehouse_subset))} 条
                </span>
              </div>
            </div>

            <p className="text-[11px] text-slate-600 leading-relaxed">
              {dimA?.summary || '等待前瞻交易日推进后自动计算 T+1 / T+5 / T+20 扣费净胜率。'}
            </p>
          </section>

          {/* (b) 预测边界透明度 */}
          <section className="inst-panel rounded-lg p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <Compass className="w-4 h-4 text-indigo-600 shrink-0" />
                <h3 className="text-xs font-bold text-slate-900">B · 预测边界透明度</h3>
              </div>
              <span className="text-[11px] font-mono text-slate-500 tabular-nums">
                降级率 {fmtPct(dimB?.degraded_ratio_pct ?? 0, 1)}
              </span>
            </div>

            <div className="grid grid-cols-3 gap-2 tabular-nums">
              <div className="rounded-md border border-slate-200 bg-slate-50/70 p-2.5 text-center">
                <div className="text-[10px] font-semibold text-slate-500">数据滞后</div>
                <div
                  className={`text-base font-bold font-mono mt-0.5 ${
                    Number(dimB?.latest_lag_trade_days ?? 0) > 2 ? 'text-amber-700' : 'text-slate-900'
                  }`}
                >
                  {Number(dimB?.latest_lag_trade_days ?? 0)} 日
                </div>
                <div className="text-[10px] text-slate-500 mt-0.5">交易日差</div>
              </div>
              <div className="rounded-md border border-slate-200 bg-slate-50/70 p-2.5 text-center">
                <div className="text-[10px] font-semibold text-slate-500">历史净值覆盖率</div>
                <div
                  className={`text-base font-bold font-mono mt-0.5 ${
                    dimB?.lakehouse_coverage_pct !== null &&
                    dimB?.lakehouse_coverage_pct !== undefined &&
                    Number(dimB.lakehouse_coverage_pct) >= 80
                      ? 'text-emerald-700'
                      : Number(dimB?.lakehouse_coverage_pct ?? 0) < 50
                      ? 'text-amber-700'
                      : 'text-slate-900'
                  }`}
                >
                  {dimB?.lakehouse_coverage_pct !== null && dimB?.lakehouse_coverage_pct !== undefined
                    ? fmtPct(dimB.lakehouse_coverage_pct, 1)
                    : '—'}
                </div>
                <div className="text-[10px] text-slate-500 mt-0.5">统一湖仓</div>
              </div>
              <div className="rounded-md border border-slate-200 bg-slate-50/70 p-2.5 text-center">
                <div className="text-[10px] font-semibold text-slate-500">有效投票维数</div>
                <div className="text-base font-bold font-mono text-slate-900 mt-0.5">
                  {Number(dimB?.ten_dim_valid_count ?? 0)} / 10
                </div>
                <div className="text-[10px] text-slate-500 mt-0.5">十维择时</div>
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-[11px] tabular-nums">
              <div className="rounded border border-slate-100 bg-white px-2.5 py-1.5 flex items-center justify-between gap-2">
                <span className="text-slate-500">精英池重合率</span>
                <span className="font-mono font-semibold text-slate-700">
                  {dimB?.elite_lakehouse_coverage_pct !== null &&
                  dimB?.elite_lakehouse_coverage_pct !== undefined
                    ? fmtPct(dimB.elite_lakehouse_coverage_pct, 1)
                    : '—'}
                </span>
              </div>
              <div className="rounded border border-slate-100 bg-white px-2.5 py-1.5 flex items-center justify-between gap-2">
                <span className="text-slate-500">本地持仓历史净值补齐数</span>
                <span className="font-mono font-semibold text-blue-700">
                  {Number(dimB?.user_holdings_nav_coverage_count ?? 0)} 只
                </span>
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
              <p className="text-[11px] text-slate-600 leading-relaxed flex-1 min-w-[180px]">
                {dimB?.honest_boundary_note || '仅在覆盖率与新鲜度达标时展示强断言，其余如实披露不确定性边界。'}
              </p>
              <button
                type="button"
                disabled={syncingNav}
                onClick={() => void handleSyncHoldingsNav()}
                data-testid="btn-audit-sync-holdings-nav"
                className="min-h-[34px] px-3 py-1.5 rounded-md text-[11px] font-semibold bg-emerald-600 text-white hover:bg-emerald-700 disabled:opacity-50 inline-flex items-center gap-1.5 cursor-pointer shrink-0"
              >
                {syncingNav ? (
                  <RefreshCw className="w-3.5 h-3.5 animate-spin" />
                ) : (
                  <Database className="w-3.5 h-3.5" />
                )}
                <span>{syncingNav ? '补齐历史净值中…' : '一键补齐持仓历史净值'}</span>
              </button>
            </div>
          </section>

          {/* (c) 抗风险表现 */}
          <section className="inst-panel rounded-lg p-4 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <Activity className="w-4 h-4 text-emerald-600" />
                <h3 className="text-xs font-bold text-slate-900">C · 抗风险表现</h3>
              </div>
              <span className="text-[11px] font-mono text-slate-500 tabular-nums">
                少跌 {fmtPct(dimC?.drawdown_saved_pct ?? 0, 2, true)}
              </span>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 tabular-nums">
              <div className="rounded-md border border-slate-200 bg-slate-50/70 p-2 text-center">
                <div className="text-[10px] text-slate-500">实盘最大回撤</div>
                <div className="text-sm font-bold font-mono text-slate-900 mt-0.5">
                  {fmtPct(dimC?.live_max_drawdown_pct ?? 0, 2)}
                </div>
              </div>
              <div className="rounded-md border border-slate-200 bg-slate-50/70 p-2 text-center">
                <div className="text-[10px] text-slate-500">躺平最大回撤</div>
                <div className="text-sm font-bold font-mono text-slate-900 mt-0.5">
                  {fmtPct(dimC?.shadow_hold_max_drawdown_pct ?? 0, 2)}
                </div>
              </div>
              <div className="rounded-md border border-slate-200 bg-slate-50/70 p-2 text-center">
                <div className="text-[10px] text-slate-500">锁定期预警</div>
                <div className="text-sm font-bold font-mono text-amber-700 mt-0.5">
                  {Number(dimC?.lock_period_warnings_count ?? 0)} 次
                </div>
              </div>
              <div className="rounded-md border border-slate-200 bg-slate-50/70 p-2 text-center">
                <div className="text-[10px] text-slate-500">7天惩罚拦截</div>
                <div className="text-sm font-bold font-mono text-blue-700 mt-0.5">
                  {Number(dimC?.penalty_7d_blocks_count ?? 0)} 次
                </div>
              </div>
            </div>

            <p className="text-[11px] text-slate-600 leading-relaxed">
              {dimC?.summary || '对比实盘路径与原持仓躺平基线的最大回撤差值，并统计锁定期与 7 天免罚赎回保护次数。'}
            </p>
          </section>

          {/* (d) 赚钱能力（同分母同起点） */}
          <section className="inst-panel rounded-lg p-4 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <TrendingUp className="w-4 h-4 text-rose-600" />
                <h3 className="text-xs font-bold text-slate-900">D · 赚钱能力（同分母对照）</h3>
              </div>
              <span className="text-[11px] font-mono text-slate-500 tabular-nums">
                起点：{dimD?.baseline_date || '待冻结'}
              </span>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 tabular-nums">
              <div className="rounded-md border border-slate-200 bg-slate-50/70 p-2.5 text-center">
                <div className="text-[10px] text-slate-500">净超额金额</div>
                <div
                  className={`text-sm font-bold font-mono mt-0.5 ${
                    Number(dimD?.net_excess_yuan ?? 0) > 0
                      ? 'text-red-600'
                      : Number(dimD?.net_excess_yuan ?? 0) < 0
                        ? 'text-emerald-700'
                        : 'text-slate-900'
                  }`}
                >
                  {fmtYuan(dimD?.net_excess_yuan ?? 0, true)}
                </div>
                <div className="text-[10px] font-mono text-slate-500 mt-0.5">
                  {fmtPct(dimD?.net_excess_ret_pct ?? 0, 2, true)}
                </div>
              </div>
              <div className="rounded-md border border-slate-200 bg-slate-50/70 p-2.5 text-center">
                <div className="text-[10px] text-slate-500">听建议收益</div>
                <div className="text-sm font-bold font-mono text-slate-900 mt-0.5">
                  {fmtPct(dimD?.live_ret_pct ?? 0, 2, true)}
                </div>
                <div className="text-[10px] font-mono text-slate-500 mt-0.5">
                  {fmtYuan(dimD?.live_total_equity ?? 0)}
                </div>
              </div>
              <div className="rounded-md border border-slate-200 bg-slate-50/70 p-2.5 text-center col-span-2 sm:col-span-1">
                <div className="text-[10px] text-slate-500">躺平基准收益</div>
                <div className="text-sm font-bold font-mono text-slate-900 mt-0.5">
                  {fmtPct(dimD?.shadow_hold_ret_pct ?? 0, 2, true)}
                </div>
                <div className="text-[10px] font-mono text-slate-500 mt-0.5">
                  {fmtYuan(dimD?.shadow_hold_total_equity ?? 0)}
                </div>
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-600 tabular-nums">
              <span>累计摩擦成本：{fmtYuan(dimD?.cumulative_friction_yuan ?? 0)}</span>
              <span className="font-semibold text-slate-800">{dimD?.verdict || '待前瞻窗口积累'}</span>
            </div>
          </section>
        </div>
      )}

      {/* 最近快照归档时间线（脱敏轻量列表） */}
      <section className="inst-panel rounded-lg overflow-hidden">
        <div className="px-4 py-2.5 border-b border-slate-200 flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5">
            <Clock className="w-3.5 h-3.5 text-slate-500" />
            <h3 className="text-xs font-bold text-slate-900">最近快照归档时间线（脱敏）</h3>
          </div>
          <span className="text-[11px] font-mono text-slate-500 tabular-nums">
            共 {snapshots.length} 条展示
          </span>
        </div>

        {snapshots.length === 0 ? (
          <div className="px-4 py-8 text-center text-xs text-slate-500">
            暂无私有审计快照记录。点击右上角「记录今日建议快照」即可锚定首日 SHA256 哈希链与躺平基线。
          </div>
        ) : (
          <div className="divide-y divide-slate-100 text-xs tabular-nums">
            {snapshots.map((snap, idx) => {
              const dt = String(snap.trade_date || snap.snapshot_date || '—');
              const gate = String(snap.quality_gate || '—').toUpperCase();
              const hashVal = String(snap.entry_sha256 || snap.head_sha256 || snap.record_sha256 || '');
              const summaryText = String(snap.summary || snap.quality_gate || '');
              return (
                <div
                  key={`${dt}-${idx}`}
                  className="px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 hover:bg-slate-50/70"
                >
                  <div className="flex items-center gap-2.5 min-w-0">
                    <span className="font-mono font-semibold text-slate-900">{dt}</span>
                    <span
                      className={`px-1.5 py-0.5 rounded text-[10px] font-semibold border ${
                        gate === 'VERIFIED'
                          ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                          : gate === 'DEGRADED'
                            ? 'bg-amber-50 text-amber-800 border-amber-200'
                            : 'bg-slate-100 text-slate-600 border-slate-200'
                      }`}
                    >
                      {gate}
                    </span>
                    {snap.tier && <span className="text-[10px] text-slate-500 font-mono">{snap.tier}</span>}
                    {summaryText && summaryText !== gate && (
                      <span className="text-[11px] text-slate-600 truncate max-w-[320px]">{summaryText}</span>
                    )}
                  </div>
                  <div className="flex items-center gap-3 text-[11px] font-mono text-slate-500">
                    {snap.orders_count !== undefined && <span>建议 {snap.orders_count} 条</span>}
                    {snap.lag_trade_days !== undefined && <span>滞后 {snap.lag_trade_days} 日</span>}
                    <span title={hashVal}>{shortHash(hashVal)}</span>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
