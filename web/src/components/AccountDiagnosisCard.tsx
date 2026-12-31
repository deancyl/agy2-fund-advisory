import React, { useEffect, useState } from 'react';
import {
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  Compass,
  HeartHandshake,
  Home,
  Info,
  ShieldAlert,
  Sparkles,
} from 'lucide-react';
import type { AccountDiagnosis, CareVariant, DiagnosisPillar } from '../api/client';
import {
  type CareToneMode,
  getCareToneMode,
  isHumanisticCareEnabled,
  setCareToneMode,
  subscribeCareToneMode,
  subscribeHumanisticCare,
} from '../utils/humanisticCare';

export interface AccountDiagnosisCardProps {
  diagnosis?: AccountDiagnosis | null;
  scopeLabel?: string;
  compact?: boolean;
  className?: string;
}

const SIGNAL_STYLES: Record<string, { badge: string; label: string }> = {
  bullish: {
    badge: 'bg-emerald-50 border-emerald-200 text-emerald-700',
    label: '积极',
  },
  cautious: {
    badge: 'bg-amber-50 border-amber-200 text-amber-800',
    label: '谨慎',
  },
  degraded: {
    badge: 'bg-slate-100 border-slate-200 text-slate-600',
    label: '降级',
  },
  neutral: {
    badge: 'bg-blue-50/70 border-blue-200/80 text-blue-700',
    label: '中性',
  },
};

const OFFLINE_ITEM_LABELS: Record<string, string> = {
  top10_stock_overlap: '前十大重仓穿透',
  manager_tenure: '基金经理任期/风格漂移',
  macro_rates: '宏观国债利率快照',
  macro_rates_snapshot: '宏观国债利率快照',
  hybrid_covariance_prior_fill: '混合协方差先验补全',
};

const TONE_OPTIONS: Array<{ mode: CareToneMode; label: string }> = [
  { mode: 'auto', label: '情境自适应' },
  { mode: 'rational', label: '冷静剖析 80/20' },
  { mode: 'empathic', label: '深度情绪缓冲' },
];

function formatNum(val: number | undefined | null, digits = 1, suffix = ''): string {
  if (typeof val !== 'number' || !Number.isFinite(val)) return '—';
  return `${val.toFixed(digits)}${suffix}`;
}

function getSignalMeta(signal?: string) {
  if (signal && SIGNAL_STYLES[signal]) return SIGNAL_STYLES[signal];
  return SIGNAL_STYLES.neutral;
}

function resolveCareVariant(
  diagnosis: AccountDiagnosis,
  mode: CareToneMode,
): { activeTone: 'rational' | 'empathic'; variant: CareVariant | null } {
  const bd = diagnosis.behavioral_diagnosis;
  const recommended: 'rational' | 'empathic' =
    bd?.recommended_tone === 'empathic' ? 'empathic' : 'rational';
  const activeTone: 'rational' | 'empathic' = mode === 'auto' ? recommended : mode;
  const variants = bd?.care_variants;
  const variant =
    variants?.[activeTone] ||
    variants?.[recommended] ||
    variants?.rational ||
    variants?.empathic ||
    null;
  return { activeTone, variant };
}

export const AccountDiagnosisCard: React.FC<AccountDiagnosisCardProps> = ({
  diagnosis,
  scopeLabel,
  compact = false,
  className = '',
}) => {
  const [careEnabled, setCareEnabled] = useState<boolean>(() => isHumanisticCareEnabled());
  const [toneMode, setToneMode] = useState<CareToneMode>(() => getCareToneMode());
  const [detailsExpanded, setDetailsExpanded] = useState<boolean>(!compact);

  useEffect(() => subscribeHumanisticCare(setCareEnabled), []);
  useEffect(() => subscribeCareToneMode(setToneMode), []);

  if (!diagnosis) return null;

  const profile = diagnosis.profile;
  const household = diagnosis.household_context;
  const risk = diagnosis.risk_metrics;
  const pillars: DiagnosisPillar[] = Array.isArray(diagnosis.six_pillars)
    ? diagnosis.six_pillars
    : [];
  const conflicts = Array.isArray(diagnosis.top_conflicts)
    ? diagnosis.top_conflicts.slice(0, 2)
    : [];
  const behavioral = diagnosis.behavioral_diagnosis;
  const degradedItems = Array.isArray(diagnosis.offline_degraded_items)
    ? diagnosis.offline_degraded_items.filter(
        (item) => Boolean(item) && !(risk?.is_fallback && item === 'hybrid_covariance_prior_fill'),
      )
    : [];
  const degradedLabels = Array.from(
    new Set(degradedItems.map((item) => OFFLINE_ITEM_LABELS[item] || item)),
  );

  const titleText =
    scopeLabel ||
    (diagnosis.scope === 'consolidated' ? '家庭总账户全局诊断' : '当前分账户深度诊断');

  const { activeTone, variant } = resolveCareVariant(diagnosis, toneMode);
  const hasFourParts = Boolean(
    variant?.empathy || variant?.data_anchor || variant?.micro_discipline || variant?.life_grounding,
  );
  const hasCareContent = Boolean(variant && (hasFourParts || variant.full_text));

  const handleToneChange = (mode: CareToneMode) => {
    setToneMode(mode);
    setCareToneMode(mode);
  };

  return (
    <section
      data-testid={`account-diagnosis-card-${diagnosis.scope || 'default'}`}
      className={`inst-panel rounded-xl overflow-hidden text-xs ${className}`}
    >
      {/* 顶栏：标题 + 客观持仓定位徽章 + 日期 + 展开切换 */}
      <div className="px-4 py-3 border-b border-slate-200 bg-slate-50/80 flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          <div className="flex items-center gap-1.5 font-bold text-slate-900">
            <Compass className="w-4 h-4 text-blue-700 shrink-0" />
            <span>{titleText}</span>
          </div>

          {profile?.objective_role && (
            <span
              data-testid="diagnosis-objective-role"
              className="px-2 py-0.5 rounded bg-blue-50 border border-blue-200 text-blue-800 text-[10.5px] font-semibold"
            >
              {profile.objective_role}
            </span>
          )}

          {profile?.name_reality_mismatch && (
            <span
              data-testid="diagnosis-name-mismatch-badge"
              className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-amber-100 border border-amber-300 text-amber-900 text-[10.5px] font-semibold"
            >
              <AlertTriangle className="w-3 h-3 shrink-0" />
              <span>名实背离</span>
            </span>
          )}
        </div>

        <div className="flex items-center gap-2.5 shrink-0">
          {diagnosis.as_of_date && (
            <span className="text-[10.5px] text-slate-400 tabular-nums">
              截至 {diagnosis.as_of_date}
            </span>
          )}
          <button
            type="button"
            onClick={() => setDetailsExpanded((prev) => !prev)}
            data-testid="diagnosis-toggle-details"
            className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-slate-200 bg-white text-[11px] font-medium text-slate-700 hover:bg-slate-100 transition-colors cursor-pointer"
          >
            <span>{detailsExpanded ? '收起量化详情' : '展开风险指标'}</span>
            {detailsExpanded ? (
              <ChevronUp className="w-3.5 h-3.5" />
            ) : (
              <ChevronDown className="w-3.5 h-3.5" />
            )}
          </button>
        </div>
      </div>

      {/* 主体：精准量化层（始终显示，不受人文开关影响） */}
      <div className="p-4 space-y-3">
        {/* 名实背离高亮说明 */}
        {profile?.name_reality_mismatch && (
          <div
            data-testid="diagnosis-name-mismatch-alert"
            className="rounded-lg border border-amber-200 bg-amber-50/75 px-3 py-2 flex items-start gap-2 text-[11.5px] text-amber-950 leading-relaxed"
          >
            <AlertTriangle className="w-4 h-4 text-amber-700 shrink-0 mt-0.5" />
            <div className="min-w-0">
              <span className="font-semibold">
                持仓名实背离提醒
                {profile.declared_hint ? `（名称暗示「${profile.declared_hint}」）` : ''}：
              </span>
              <span>
                {profile.mismatch_explanation ||
                  '当前实际持仓风险暴露与账户名称定位存在偏差，建议以客观资产结构为准。'}
              </span>
            </div>
          </div>
        )}

        {/* 家庭总盘子跨层视角条 */}
        {household?.available && household.cross_layer_note && (
          <div
            data-testid="diagnosis-household-context"
            className="rounded-lg border border-indigo-200/80 bg-indigo-50/50 px-3 py-2 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-[11.5px] text-indigo-950"
          >
            <div className="flex items-start gap-2 min-w-0">
              <Home className="w-3.5 h-3.5 text-indigo-700 shrink-0 mt-0.5" />
              <span className="leading-relaxed">{household.cross_layer_note}</span>
            </div>
            <div className="flex flex-wrap items-center gap-1.5 shrink-0 tabular-nums text-[10.5px]">
              {typeof household.account_share_of_total_pct === 'number' && (
                <span className="px-1.5 py-0.5 rounded bg-white/80 border border-indigo-200/80 text-indigo-800 font-medium">
                  占总户 {household.account_share_of_total_pct.toFixed(1)}%
                </span>
              )}
              {typeof household.household_defense_pad_pct === 'number' && (
                <span className="px-1.5 py-0.5 rounded bg-white/80 border border-indigo-200/80 text-indigo-800 font-medium">
                  全局防守垫 {household.household_defense_pad_pct.toFixed(1)}%
                </span>
              )}
            </div>
          </div>
        )}

        {/* 核心总判 */}
        {diagnosis.executive_summary && (
          <p
            data-testid="diagnosis-executive-summary"
            className="text-[12.5px] font-semibold text-slate-800 leading-relaxed"
          >
            {diagnosis.executive_summary}
          </p>
        )}

        {/* 资产暴露速览（紧凑条） */}
        {profile &&
          (typeof profile.equity_pct === 'number' ||
            typeof profile.bond_pct === 'number' ||
            typeof profile.gold_pct === 'number' ||
            typeof profile.overseas_pct === 'number' ||
            typeof profile.cash_pct === 'number') && (
            <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-600 tabular-nums">
              <span className="text-slate-400">客观结构</span>
              {typeof profile.equity_pct === 'number' && (
                <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-700">
                  权益 {profile.equity_pct.toFixed(1)}%
                </span>
              )}
              {typeof profile.bond_pct === 'number' && (
                <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-700">
                  纯债 {profile.bond_pct.toFixed(1)}%
                </span>
              )}
              {typeof profile.gold_pct === 'number' && profile.gold_pct > 0 && (
                <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-700">
                  黄金 {profile.gold_pct.toFixed(1)}%
                </span>
              )}
              {typeof profile.overseas_pct === 'number' && profile.overseas_pct > 0 && (
                <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-700">
                  跨境 {profile.overseas_pct.toFixed(1)}%
                </span>
              )}
              {typeof profile.cash_pct === 'number' && (
                <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-700">
                  现金 {profile.cash_pct.toFixed(1)}%
                </span>
              )}
            </div>
          )}

        {/* Top 2 核心矛盾仲裁 */}
        {conflicts.length > 0 && (
          <div data-testid="diagnosis-top-conflicts" className="space-y-2">
            {conflicts.map((c, idx) => (
              <div
                key={c.code || `conflict-${idx}`}
                className="rounded-lg border border-rose-200/80 bg-rose-50/45 px-3 py-2 flex items-start gap-2"
              >
                <ShieldAlert className="w-4 h-4 text-rose-700 shrink-0 mt-0.5" />
                <div className="min-w-0 space-y-0.5">
                  <div className="flex flex-wrap items-center gap-1.5">
                    {typeof c.priority === 'number' && (
                      <span className="px-1.5 py-0.2 rounded bg-rose-100 text-rose-800 text-[10px] font-bold">
                        L{c.priority}
                      </span>
                    )}
                    <span className="font-semibold text-slate-900 text-[11.5px]">
                      {c.headline || c.code}
                    </span>
                  </div>
                  {c.action_verdict && (
                    <p className="text-[11px] text-slate-700 leading-relaxed">{c.action_verdict}</p>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}

        {/* 6 维量化证据网格 */}
        {pillars.length > 0 && (
          <div
            data-testid="diagnosis-six-pillars"
            className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2.5"
          >
            {pillars.map((p) => {
              const sig = getSignalMeta(p.signal);
              return (
                <div
                  key={p.key}
                  className="rounded-lg border border-slate-200 bg-slate-50/55 p-2.5 space-y-1"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[11px] font-bold text-slate-900 truncate">{p.title}</span>
                    <span
                      className={`px-1.5 py-0.2 rounded border text-[10px] font-semibold shrink-0 ${sig.badge}`}
                    >
                      {sig.label}
                    </span>
                  </div>
                  {p.summary && (
                    <p
                      className={`text-[11px] text-slate-600 leading-relaxed ${
                        detailsExpanded ? '' : 'line-clamp-2'
                      }`}
                    >
                      {p.summary}
                    </p>
                  )}
                </div>
              );
            })}
          </div>
        )}

        {/* 展开态：风险平价量化指标 + is_fallback 诚实提示 + 离线降级说明 */}
        {detailsExpanded && (risk || degradedLabels.length > 0) && (
          <div
            data-testid="diagnosis-risk-metrics"
            className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 space-y-2.5"
          >
            {risk && (
              <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2 tabular-nums">
                <div className="rounded-md bg-white border border-slate-200/80 px-2.5 py-1.5">
                  <div className="text-[10px] text-slate-500">组合年化波动</div>
                  <div className="text-[12.5px] font-bold text-slate-900 mt-0.5">
                    {formatNum(risk.portfolio_vol_annual, 2, '%')}
                  </div>
                </div>
                <div className="rounded-md bg-white border border-slate-200/80 px-2.5 py-1.5">
                  <div className="text-[10px] text-slate-500">最大风险贡献 (PCR)</div>
                  <div className="text-[12.5px] font-bold text-slate-900 mt-0.5">
                    {formatNum(risk.max_risk_pcr, 1, '%')}
                    {risk.max_risk_asset && (
                      <span className="ml-1 text-[10px] font-normal text-slate-400">
                        ({risk.max_risk_asset})
                      </span>
                    )}
                  </div>
                </div>
                <div className="rounded-md bg-white border border-slate-200/80 px-2.5 py-1.5">
                  <div className="text-[10px] text-slate-500">分散化比率 (DR)</div>
                  <div className="text-[12.5px] font-bold text-slate-900 mt-0.5">
                    {formatNum(risk.diversification_ratio, 2, 'x')}
                  </div>
                </div>
                <div className="rounded-md bg-white border border-slate-200/80 px-2.5 py-1.5">
                  <div className="text-[10px] text-slate-500">有效持仓数 (Neff)</div>
                  <div className="text-[12.5px] font-bold text-slate-900 mt-0.5">
                    {formatNum(risk.effective_n, 2)}
                  </div>
                </div>
                <div className="rounded-md bg-white border border-slate-200/80 px-2.5 py-1.5">
                  <div className="text-[10px] text-slate-500">协方差实测覆盖</div>
                  <div className="text-[12.5px] font-bold text-slate-900 mt-0.5">
                    {formatNum(risk.cov_coverage_pct, 1, '%')}
                  </div>
                </div>
              </div>
            )}

            {risk?.is_fallback && (
              <div className="flex items-start gap-1.5 text-[11px] text-amber-800 bg-amber-50/80 border border-amber-200/80 rounded-md px-2.5 py-1.5">
                <Info className="w-3.5 h-3.5 text-amber-700 shrink-0 mt-0.5" />
                <span>
                  部分持仓缺少足够历史日收益，已采用资产类先验波动率与混合协方差补全（实测覆盖{' '}
                  {formatNum(risk.cov_coverage_pct, 1, '%')}，未伪造全样本精度）。
                </span>
              </div>
            )}

            {degradedLabels.length > 0 && (
              <div
                data-testid="diagnosis-offline-degraded"
                className="flex items-start gap-1.5 text-[11px] text-slate-600 bg-white border border-slate-200 rounded-md px-2.5 py-1.5"
              >
                <Info className="w-3.5 h-3.5 text-slate-500 shrink-0 mt-0.5" />
                <span>
                  离线模式降级说明（已诚实跳过未同步维度）：
                  {degradedLabels.join('、')}
                </span>
              </div>
            )}
          </div>
        )}

        {/* 人性化劝诫层（受 isHumanisticCareEnabled() 控制） */}
        {careEnabled && behavioral && hasCareContent && (
          <div
            data-testid="diagnosis-behavioral-care"
            className={`rounded-xl border px-3.5 py-3 space-y-2.5 ${
              activeTone === 'empathic'
                ? 'border-amber-200/90 bg-amber-50/55'
                : 'border-slate-200/90 bg-slate-50/70'
            }`}
          >
            {/* 头部：心理状态徽章 + 双语域切换胶囊 */}
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                {activeTone === 'empathic' ? (
                  <HeartHandshake className="w-4 h-4 text-amber-700 shrink-0" />
                ) : (
                  <Sparkles className="w-4 h-4 text-blue-700 shrink-0" />
                )}
                <span className="font-bold text-slate-900 text-[11.5px]">
                  行为洞察与纪律陪伴
                </span>
                {behavioral.primary_label && (
                  <span
                    data-testid="diagnosis-behavioral-label"
                    className={`px-2 py-0.5 rounded text-[10.5px] font-semibold border ${
                      activeTone === 'empathic'
                        ? 'bg-amber-100/90 border-amber-300/80 text-amber-900'
                        : 'bg-blue-50 border-blue-200 text-blue-800'
                    }`}
                  >
                    {behavioral.primary_label}
                  </span>
                )}
                {variant?.tag && (
                  <span className="px-1.5 py-0.5 rounded bg-white/80 border border-slate-200 text-slate-600 text-[10px] font-medium">
                    {variant.tag}
                  </span>
                )}
              </div>

              {/* 语域切换胶囊 */}
              <div
                role="group"
                aria-label="劝诫语域切换"
                className="inline-flex items-center rounded-lg border border-slate-200 bg-white p-0.5 gap-0.5"
              >
                {TONE_OPTIONS.map((opt) => {
                  const selected = toneMode === opt.mode;
                  return (
                    <button
                      key={opt.mode}
                      type="button"
                      onClick={() => handleToneChange(opt.mode)}
                      data-testid={`care-tone-btn-${opt.mode}`}
                      aria-pressed={selected}
                      className={`px-2 py-1 rounded-md text-[10.5px] font-medium transition-colors cursor-pointer ${
                        selected
                          ? 'bg-[#0A1628] text-white'
                          : 'text-slate-600 hover:bg-slate-100'
                      }`}
                    >
                      {opt.label}
                    </button>
                  );
                })}
              </div>
            </div>

            {/* auto 模式推荐理由小注 */}
            {toneMode === 'auto' && behavioral.tone_reason && (
              <div
                data-testid="diagnosis-tone-reason"
                className="text-[11px] text-slate-500 leading-relaxed"
              >
                情境自适应已切换为
                <strong className="text-slate-700 mx-1">
                  {activeTone === 'empathic' ? '深度情绪缓冲' : '冷静剖析 80/20'}
                </strong>
                ：{behavioral.tone_reason}
              </div>
            )}

            {/* 四段式数据锚定劝诫 */}
            {hasFourParts ? (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-2 text-[11.5px] leading-relaxed">
                {variant?.empathy && (
                  <div className="rounded-lg bg-white/85 border border-slate-200/70 px-3 py-2">
                    <div className="text-[10px] font-semibold text-amber-800 mb-0.5">
                      情绪共情
                    </div>
                    <p className="text-slate-700">{variant.empathy}</p>
                  </div>
                )}
                {variant?.data_anchor && (
                  <div className="rounded-lg bg-white/85 border border-slate-200/70 px-3 py-2">
                    <div className="text-[10px] font-semibold text-blue-800 mb-0.5">
                      数据破执
                    </div>
                    <p className="text-slate-700">{variant.data_anchor}</p>
                  </div>
                )}
                {variant?.micro_discipline && (
                  <div className="rounded-lg bg-white/85 border border-slate-200/70 px-3 py-2">
                    <div className="text-[10px] font-semibold text-emerald-800 mb-0.5">
                      最小纪律
                    </div>
                    <p className="text-slate-700">{variant.micro_discipline}</p>
                  </div>
                )}
                {variant?.life_grounding && (
                  <div className="rounded-lg bg-white/85 border border-slate-200/70 px-3 py-2">
                    <div className="text-[10px] font-semibold text-slate-600 mb-0.5">
                      生活温度
                    </div>
                    <p className="text-slate-700">{variant.life_grounding}</p>
                  </div>
                )}
              </div>
            ) : (
              variant?.full_text && (
                <p className="text-[12px] text-slate-800 leading-relaxed whitespace-pre-line">
                  {variant.full_text}
                </p>
              )
            )}
          </div>
        )}
      </div>
    </section>
  );
};
