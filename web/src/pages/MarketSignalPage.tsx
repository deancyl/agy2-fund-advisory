import { useEffect, useState } from 'react';
import { Plus, Trash2, Radio, Activity, Eye, ShieldCheck, Trophy } from 'lucide-react';
import {
  api,
  type CrowdingPoint,
  type EtfPremiumItem,
  type MacroFundamentalResponse,
  type PaperTradingResponse,
} from '../api/client';
import { useWorkbench } from '../context/WorkbenchContext';
import { CrowdingQuadrantChart } from '../components/charts/CrowdingQuadrantChart';
import { HumanisticQuote } from '../components/HumanisticQuote';
import { MetricTooltip } from '../components/MetricTooltip';

function localizeSignal(raw: unknown): { label: string; tone: 'bull' | 'bear' | 'neutral' } {
  const s = String(raw || '').toUpperCase().trim();
  if (s.includes('BULL') || s.includes('偏多') || s.includes('进攻') || s.includes('低估') || s === 'BUY') {
    return { label: '偏多进攻', tone: 'bull' };
  }
  if (s.includes('BEAR') || s.includes('偏空') || s.includes('防守') || s.includes('高估') || s === 'SELL') {
    return { label: '偏空防守', tone: 'bear' };
  }
  return { label: '中性观望', tone: 'neutral' };
}

export function MarketSignalPage() {
  const {
    overview,
    activeLedgerId,
    refreshTick,
    refreshing,
    refreshAll,
    solvedContext,
    openInspector,
    pushToast,
  } = useWorkbench();

  const [loading, setLoading] = useState(true);
  const [votes, setVotes] = useState<Array<Record<string, unknown>>>([]);
  const [validDimCount, setValidDimCount] = useState<number | null>(null);
  const [watchlist, setWatchlist] = useState<Array<{ code: string; name: string; change_pct: number }>>([]);
  const [etfPremiums, setEtfPremiums] = useState<EtfPremiumItem[]>([]);
  const [etfMeta, setEtfMeta] = useState<{ isOffline: boolean; timestamp: string; sourceLabel: string }>({
    isOffline: false,
    timestamp: '',
    sourceLabel: '',
  });
  const [searchQ, setSearchQ] = useState('');
  const [searchHits, setSearchHits] = useState<Array<{ code: string; name: string; sector: string }>>([]);

  const [crowdingScope, setCrowdingScope] = useState<'recommended' | 'holdings'>('recommended');
  const [crowding, setCrowding] = useState<CrowdingPoint[]>([]);
  const [crowdingLoading, setCrowdingLoading] = useState(true);
  const [macroFundamental, setMacroFundamental] = useState<MacroFundamentalResponse | null>(null);
  const [paperTrading, setPaperTrading] = useState<PaperTradingResponse | null>(null);

  useEffect(() => {
    if (!activeLedgerId) return;
    let alive = true;
    setLoading(true);
    Promise.allSettled([
      api.getTenDimVotes(activeLedgerId),
      api.getWatchlist(),
      api.getEtfPremiums(),
      api.getMacroFundamental(activeLedgerId),
      api.getPaperTrading(),
    ]).then(([v, w, ep, mf, pt]) => {
      if (!alive) return;
      if (v.status === 'fulfilled') {
        setVotes(v.value.votes || []);
        setValidDimCount(typeof v.value.valid_count === 'number' ? v.value.valid_count : null);
      }
      if (w.status === 'fulfilled') setWatchlist(w.value.items || []);
      if (ep.status === 'fulfilled') {
        setEtfPremiums(ep.value.items || []);
        setEtfMeta({
          isOffline: Boolean(ep.value.is_offline_snapshot),
          timestamp: String(ep.value.snapshot_timestamp || ''),
          sourceLabel: String(ep.value.source_label || ''),
        });
      }
      if (mf.status === 'fulfilled') setMacroFundamental(mf.value);
      if (pt.status === 'fulfilled') setPaperTrading(pt.value);
      setLoading(false);
    });
    return () => {
      alive = false;
    };
  }, [activeLedgerId, refreshTick]);

  const recCodesKey = (solvedContext.fundCodes || []).join(',');
  useEffect(() => {
    if (!activeLedgerId && !recCodesKey) return;
    let alive = true;
    const recCodes = recCodesKey ? recCodesKey.split(',').filter(Boolean) : [];
    const effScope = crowdingScope === 'recommended' && recCodes.length > 0 ? 'recommended' : 'holdings';
    setCrowdingLoading(true);
    api
      .getCrowdingQuadrant(activeLedgerId, effScope === 'recommended' ? recCodes : undefined)
      .then((res) => {
        if (alive) setCrowding(res.points || []);
      })
      .catch(() => {})
      .finally(() => {
        if (alive) setCrowdingLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [activeLedgerId, crowdingScope, recCodesKey]);

  useEffect(() => {
    const q = searchQ.trim();
    if (!q) {
      setSearchHits([]);
      return;
    }
    const t = setTimeout(() => {
      api
        .searchFunds(q, 6)
        .then((res) => setSearchHits(res.items || []))
        .catch(() => {});
    }, 220);
    return () => clearTimeout(t);
  }, [searchQ]);

  const handleAddWatch = async (code: string, name: string) => {
    try {
      const res = await api.addWatchlistItem(code, name);
      setWatchlist(res.items || []);
      setSearchQ('');
      setSearchHits([]);
      pushToast(`已将「${name} (${code})」加入自选观察`, 'success');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '添加自选失败', 'error');
    }
  };

  const handleRemoveWatch = async (code: string) => {
    try {
      const res = await api.removeWatchlistItem(code);
      setWatchlist(res.items || []);
      pushToast(`已移除自选 ${code}`, 'default');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '移除自选失败', 'error');
    }
  };

  const verdict = overview?.market_verdict;
  const indices = overview?.indices || {};
  const indexSpecs = [
    { key: 'sh000300', name: '沪深 300', role: 'A股核心大盘' },
    { key: 'sh000688', name: '科创 50', role: '硬核科技弹性' },
    { key: 'sh000922', name: '中证红利', role: '高股息底仓锚' },
  ];
  const allIndicesOffline =
    Boolean(overview) &&
    (overview?.index_feed_status === 'offline' ||
      indexSpecs.every(({ key }) => !indices[key]?.point || Number(indices[key]?.point) <= 0));

  const isVoteMissing = (v: Record<string, unknown>) =>
    v.data_status === 'missing' || v.data_status === 'stale' || String(v.signal ?? v.vote ?? '').includes('缺失');
  const activeVotes = votes.filter((v) => !isVoteMissing(v));
  const effectiveValidCount = validDimCount !== null ? validDimCount : activeVotes.length;
  const bullCount = activeVotes.filter((v) => localizeSignal(v.signal ?? v.vote).tone === 'bull').length;
  const bearCount = activeVotes.filter((v) => localizeSignal(v.signal ?? v.vote).tone === 'bear').length;
  const neutralCount = Math.max(0, activeVotes.length - bullCount - bearCount);
  const showActionTag = Boolean(verdict?.action_tag && !(verdict?.short_label || '').includes(verdict.action_tag));
  const hasHoldings = (overview?.holding_count ?? 0) > 0;

  return (
    <div className="space-y-4 fade-in" data-testid="market-signal-page">
      {/* 1. 顶部宏观定调与核心指数极简信息带（零大块广告牌） */}
      <section className="inst-panel rounded-xl overflow-hidden">
        <div className="px-4 sm:px-5 py-3.5 inst-panel-header flex flex-col lg:flex-row lg:items-center justify-between gap-3">
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="px-2.5 py-0.5 rounded-md bg-[#0B192C] text-white text-[11px] font-bold">
                {verdict?.short_label || '大势信号研判中'}
              </span>
              {showActionTag && (
                <span className="px-2 py-0.5 rounded-md bg-blue-50 text-blue-800 border border-blue-200 text-[11px] font-semibold">
                  {verdict?.action_tag}
                </span>
              )}
              <span className="text-[11px] text-slate-500">
                {!hasHoldings
                  ? verdict?.data_safety_note || '当前空仓 · 暂未同步持仓净值'
                  : verdict?.data_safety_note
                  ? verdict.data_safety_note
                  : overview?.is_official_nav
                  ? '已同步盘后官方净值'
                  : '盘中实时行情已连接'}
              </span>
            </div>
            <h1 className="text-sm sm:text-[15px] font-bold text-slate-900 leading-snug">
              {verdict?.detail_explanation || '正在根据十维量化投票与宏观估值水位汇总今日市场定调...'}
            </h1>
          </div>

          <div className="flex items-center gap-2 text-xs tabular-nums shrink-0">
            <div className="px-3 py-1.5 rounded-lg bg-red-50/70 border border-red-200/70 text-center min-w-[54px]">
              <div className="text-[10px] font-medium text-red-700">偏多</div>
              <div className="font-extrabold text-[#C81E1E] text-base leading-tight">{bullCount}</div>
            </div>
            <div className="px-3 py-1.5 rounded-lg bg-slate-100/80 border border-slate-200 text-center min-w-[54px]">
              <div className="text-[10px] font-medium text-slate-500">中性</div>
              <div className="font-extrabold text-slate-700 text-base leading-tight">{neutralCount}</div>
            </div>
            <div className="px-3 py-1.5 rounded-lg bg-emerald-50/70 border border-emerald-200/70 text-center min-w-[54px]">
              <div className="text-[10px] font-medium text-emerald-800">偏空</div>
              <div className="font-extrabold text-[#047857] text-base leading-tight">{bearCount}</div>
            </div>
          </div>
        </div>

        {allIndicesOffline ? (
          <div
            data-testid="index-offline-banner"
            className="px-4 sm:px-5 py-3 bg-slate-50/60 border-t border-slate-200 flex items-center justify-between gap-3 text-xs"
          >
            <span className="text-slate-500">指数行情暂不可用（离线或未授权联网）</span>
            <button
              type="button"
              onClick={() => void refreshAll()}
              disabled={refreshing}
              className="px-3 py-1 rounded-md border border-slate-300 bg-white text-slate-700 font-semibold hover:bg-slate-100 disabled:opacity-50 cursor-pointer shrink-0"
            >
              {refreshing ? '重试中...' : '重试'}
            </button>
          </div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-3 divide-y sm:divide-y-0 sm:divide-x divide-slate-200 bg-slate-50/40 tabular-nums">
            {indexSpecs.map(({ key, name, role }) => {
              const q = indices[key];
              const chg = q?.change_pct ?? null;
              const up = chg !== null && chg >= 0;
              return (
                <div key={key} className="px-4 sm:px-5 py-3 flex items-center justify-between gap-2">
                  <div>
                    <div className="text-xs font-bold text-slate-800">{q?.name || name}</div>
                    <div className="text-[11px] text-slate-400">{role}</div>
                  </div>
                  <div className="text-right">
                    <div className="text-sm font-extrabold font-mono text-slate-900">
                      {q?.point ? Number(q.point).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : '--'}
                    </div>
                    <div className={`text-xs font-bold font-mono ${chg === null ? 'text-slate-400' : up ? 'text-red-600' : 'text-emerald-600'}`}>
                      {chg === null ? '--' : `${up ? '+' : ''}${Number(chg).toFixed(2)}%`}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* 2. 主双栏：左十维量化投票矩阵 | 右自选观察 + 场内 ETF 溢价监控 */}
      <section className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
        {/* 左 7 列：十维量化投票矩阵 */}
        <div className="lg:col-span-7 inst-panel rounded-lg overflow-hidden">
          <div className="px-4 py-3 border-b border-slate-200 bg-slate-50/70 flex items-center justify-between gap-2">
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <Activity className="w-4 h-4 text-blue-700 shrink-0" />
                <h2 className="text-[13px] font-bold text-slate-900">十维量化市场监测</h2>
              </div>
              <p className="text-[11px] text-slate-500 mt-0.5">覆盖估值水位、利率利差、趋势动量与市场宽度（估值类合并计票）</p>
            </div>
            <span className="text-[11px] font-mono text-slate-500 tabular-nums whitespace-nowrap shrink-0">
              有效 {effectiveValidCount}/{votes.length || 10} 维
            </span>
          </div>

          {loading ? (
            <div className="p-8 text-center text-xs text-slate-400 space-y-2.5">
              <div>正在加载十维量化宏观投票...</div>
              <HumanisticQuote context="loading" compact />
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead>
                  <tr className="border-b border-slate-200 bg-white text-slate-500">
                    <th className="py-2 px-4 font-semibold whitespace-nowrap">量化维度</th>
                    <th className="py-2 px-3 font-semibold whitespace-nowrap">信号裁决</th>
                    <th className="py-2 px-4 font-semibold">量化观测依据</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {votes.map((v, idx) => {
                    const missingRow = isVoteMissing(v);
                    const staleRow = v.data_status === 'stale';
                    const sig = localizeSignal(v.signal ?? v.vote);
                    const name = String(v.dimension || v.name || `维度 ${idx + 1}`);
                    const reason = String(v.reason || v.detail || v.indicator || '--');
                    return (
                      <tr key={idx} className={missingRow ? 'bg-slate-50/70 opacity-60' : 'hover:bg-slate-50/70'}>
                        <td className={`py-2 px-4 font-semibold whitespace-nowrap ${missingRow ? 'text-slate-500' : 'text-slate-900'}`}>
                          {name}
                        </td>
                        <td className="py-2 px-3 whitespace-nowrap">
                          {missingRow ? (
                            <span className="px-2 py-0.5 rounded text-[11px] font-semibold bg-slate-100 text-slate-500 border border-slate-200">
                              {staleRow ? '数据陈旧' : '数据缺失'}
                            </span>
                          ) : (
                            <span
                              className={`px-2 py-0.5 rounded text-[11px] font-bold ${
                                sig.tone === 'bull'
                                  ? 'bg-red-50 text-red-700 border border-red-200'
                                  : sig.tone === 'bear'
                                  ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                                  : 'bg-slate-100 text-slate-600 border border-slate-200'
                              }`}
                            >
                              {sig.label}
                            </span>
                          )}
                        </td>
                        <td className={`py-2 px-4 leading-relaxed ${missingRow ? 'text-slate-400' : 'text-slate-600'}`}>{reason}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {/* 右 5 列：自选与行业观察 + 热门场内 ETF 溢价预警 */}
        <div className="lg:col-span-5 space-y-4">
          {/* 自选观察 */}
          <div className="inst-panel rounded-lg p-4 space-y-3">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <Eye className="w-4 h-4 text-slate-700" />
                <h2 className="text-xs font-bold text-slate-900">自选与行业板块监控</h2>
              </div>
              <span className="text-[11px] text-slate-400">支持拼音/代码添加</span>
            </div>

            <div className="relative">
              <input
                type="search"
                value={searchQ}
                onChange={(e) => setSearchQ(e.target.value)}
                placeholder="输入代码或拼音检索添加（如 hldb、红利低波、513100）"
                aria-label="搜索基金或行业添加自选"
                className="w-full h-8 px-3 rounded-md bg-slate-50 border border-slate-200 focus:border-blue-600 focus:bg-white focus:outline-none text-xs"
              />
              {searchHits.length > 0 && (
                <div className="mt-1 rounded-md border border-slate-200 bg-white shadow-md divide-y divide-slate-100 max-h-40 overflow-y-auto">
                  {searchHits.map((it) => (
                    <button
                      key={it.code}
                      type="button"
                      onClick={() => void handleAddWatch(it.code, it.name)}
                      className="w-full px-3 py-2 text-left hover:bg-blue-50 flex items-center justify-between gap-2 text-xs cursor-pointer"
                    >
                      <span className="truncate text-slate-800">
                        <strong>{it.name}</strong> <span className="font-mono text-slate-400">{it.code}</span>
                      </span>
                      <Plus className="w-3.5 h-3.5 text-blue-700 shrink-0" />
                    </button>
                  ))}
                </div>
              )}
            </div>

            <div className="divide-y divide-slate-100 text-xs tabular-nums">
              {watchlist.length === 0 ? (
                <div className="py-4 text-center text-slate-400">暂无自选标的</div>
              ) : (
                watchlist.map((w) => (
                  <div key={w.code} className="flex justify-between items-center py-2 gap-2">
                    <button
                      type="button"
                      onClick={() => openInspector(w.code)}
                      className="text-left truncate text-slate-800 hover:text-blue-700 cursor-pointer"
                    >
                      <span className="font-semibold">{w.name}</span>{' '}
                      <span className="font-mono text-[11px] text-slate-400">{w.code}</span>
                    </button>
                    <div className="flex items-center gap-2 shrink-0">
                      <span
                        className={`font-mono font-bold ${
                          w.change_pct > 0 ? 'text-red-600' : w.change_pct < 0 ? 'text-emerald-700' : 'text-slate-500'
                        }`}
                      >
                        {w.change_pct > 0 ? '+' : ''}
                        {Number(w.change_pct || 0).toFixed(2)}%
                      </span>
                      <button
                        type="button"
                        onClick={() => void handleRemoveWatch(w.code)}
                        aria-label={`移除自选 ${w.name}`}
                        className="text-slate-400 hover:text-red-600 cursor-pointer"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>

          {/* 热门场内 ETF 溢价预警（紧凑吸顶滚动表，杜绝长列表撑爆页面） */}
          <div className="inst-panel rounded-lg overflow-hidden">
            <div className="px-4 py-3 border-b border-slate-200 bg-slate-50/70 flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                <Radio className="w-4 h-4 text-red-600" />
                <h2 className="text-xs font-bold text-slate-900">热门场内 ETF 溢价预警（红线 0.8%）</h2>
                {etfMeta.isOffline && (
                  <span
                    data-testid="etf-offline-badge"
                    title={etfMeta.sourceLabel || '当前展示本地离线截面快照，非盘中实时行情'}
                    className="px-1.5 py-0.5 rounded bg-amber-50 border border-amber-300 text-amber-800 text-[10px] font-semibold"
                  >
                    离线快照{etfMeta.timestamp ? ` · ${etfMeta.timestamp}` : ''}
                  </span>
                )}
              </div>
              <span className="text-[11px] font-mono text-slate-500 tabular-nums">
                {etfPremiums.length} 只超红线
              </span>
            </div>
            {etfPremiums.length === 0 ? (
              <div className="p-4">
                <div className="px-3 py-2.5 rounded-md bg-emerald-50/70 border border-emerald-200 text-xs text-emerald-800">
                  当前监控的核心场内 ETF 溢价率均处于安全区间（≤ 0.8%），无高位接盘风险。
                </div>
              </div>
            ) : (
              <div>
                <div className="px-4 py-1.5 bg-amber-50/60 border-b border-amber-200/70 text-[11px] text-amber-900">
                  以下场内 ETF 溢价超 0.8% 安全线，建议优先用场外联接基金或等待溢价回落，防高位接盘。
                </div>
                {/* 手机端 (<640px) 紧凑卡片列表，消除窄屏横滚 */}
                <div className="sm:hidden max-h-[300px] overflow-y-auto divide-y divide-slate-100" data-testid="etf-premium-mobile-cards">
                  {[...etfPremiums]
                    .sort((a, b) => b.premium_pct - a.premium_pct)
                    .map((e) => (
                      <div key={`m-${e.code}`} className="px-3.5 py-2.5 flex items-center justify-between gap-2 tabular-nums">
                        <div className="min-w-0">
                          <div className="text-xs font-semibold text-slate-900 truncate">{e.name}</div>
                          <div className="text-[11px] font-mono text-slate-500 mt-0.5">
                            {e.code} · 现价 {e.price.toFixed(3)} / IOPV {e.iopv.toFixed(3)}
                          </div>
                        </div>
                        <span className="shrink-0 px-2 py-1 rounded-md bg-red-50 border border-red-200 font-mono text-xs font-bold text-red-600">
                          +{e.premium_pct.toFixed(2)}%
                        </span>
                      </div>
                    ))}
                </div>
                <div
                  tabIndex={0}
                  role="region"
                  aria-label="热门场内 ETF 溢价预警表"
                  className="hidden sm:block max-h-[260px] overflow-x-auto overflow-y-auto"
                >
                  <table className="w-full text-xs text-left tabular-nums">
                    <thead className="sticky top-0 bg-white border-b border-slate-200 text-slate-500 z-10">
                      <tr>
                        <th className="py-2 px-3 font-semibold">场内 ETF</th>
                        <th className="py-2 px-2 font-semibold text-right">现价 / 参考净值</th>
                        <th className="py-2 px-3 font-semibold text-right">溢价率</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {[...etfPremiums]
                        .sort((a, b) => b.premium_pct - a.premium_pct)
                        .map((e) => (
                          <tr key={e.code} className="hover:bg-slate-50/70">
                            <td className="py-1.5 px-3">
                              <div className="font-semibold text-slate-900 truncate max-w-[160px]" title={e.name}>
                                {e.name}
                              </div>
                              <div className="font-mono text-[10px] text-slate-400">{e.code}</div>
                            </td>
                            <td className="py-1.5 px-2 text-right font-mono text-[11px] text-slate-600">
                              {e.price.toFixed(3)} / {e.iopv.toFixed(3)}
                            </td>
                            <td className="py-1.5 px-3 text-right font-mono font-bold text-red-600">
                              +{e.premium_pct.toFixed(2)}%
                            </td>
                          </tr>
                        ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </div>
        </div>
      </section>

      {/* 2.5 私行级双栏：宏观景气与持仓排雷 + 模型组合实盘追踪 (C1~C5) */}
      <section className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
        {/* 左 6 列：宏观景气与持仓排雷 */}
        <div className="lg:col-span-6 inst-panel rounded-xl overflow-hidden" data-testid="macro-fundamental-card">
          <div className="px-4 py-3 border-b border-slate-200 bg-slate-50/70 flex flex-wrap items-start justify-between gap-2">
            <div className="min-w-0">
              <div className="flex items-center gap-1.5">
                <ShieldCheck className="w-4 h-4 text-emerald-700 shrink-0" />
                <h2 className="text-[13px] font-bold text-slate-900">宏观景气与持仓排雷</h2>
                <MetricTooltip specKey="macro_temp" />
              </div>
              <p className="text-[11px] text-slate-500 mt-0.5">官方宏观结构化指标与持仓清盘/限购/重叠扫描</p>
            </div>
            {macroFundamental?.macro_credit && (
              <span className="px-2 py-0.5 rounded-md bg-blue-50 text-blue-800 border border-blue-200 text-[11px] font-bold tabular-nums whitespace-nowrap shrink-0">
                景气评分 {macroFundamental.macro_credit.macro_credit_score.toFixed(1)} · {macroFundamental.macro_credit.regime_label}
              </span>
            )}
          </div>
          <div className="p-4 space-y-3">
            {(macroFundamental?.macro_credit?.dimensions || []).length > 0 ? (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                {macroFundamental!.macro_credit.dimensions.map((d) => (
                  <div key={d.key} className="p-3 rounded-lg border border-slate-200/80 bg-slate-50/40 space-y-1">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[11px] font-semibold text-slate-700 truncate">{d.name}</span>
                      <span className="px-1.5 py-0.5 rounded bg-white border border-slate-200 text-[10px] font-semibold text-slate-700 shrink-0">
                        {d.signal}
                      </span>
                    </div>
                    <div className="text-[13px] font-mono font-bold text-slate-900 tabular-nums">{d.value_str}</div>
                    <div className="text-[11px] text-slate-500 leading-relaxed">{d.note}</div>
                  </div>
                ))}
              </div>
            ) : (
              <div className="text-xs text-slate-400 py-4 text-center">正在加载宏观景气与持仓排雷指标...</div>
            )}

            {macroFundamental?.portfolio_events && macroFundamental.portfolio_events.alert_count > 0 ? (
              <div className="space-y-1.5 pt-2 border-t border-slate-100">
                <div className="text-[11px] font-bold text-amber-800">
                  持仓结构化风险提示（检出 {macroFundamental.portfolio_events.alert_count} 项）
                </div>
                {macroFundamental.portfolio_events.alerts.slice(0, 4).map((al, idx) => (
                  <div
                    key={`${al.fund_code}-${idx}`}
                    className={`px-3 py-1.5 rounded-md text-[11px] border ${
                      al.severity === 'high'
                        ? 'bg-red-50/70 border-red-200 text-red-800'
                        : 'bg-amber-50/70 border-amber-200 text-amber-900'
                    }`}
                  >
                    <span className="font-bold">{al.fund_name} ({al.fund_code})</span>：{al.title}
                  </div>
                ))}
              </div>
            ) : (
              <div className="px-3 py-2 rounded-md bg-emerald-50/60 border border-emerald-200/80 text-[11px] text-emerald-800">
                结构化排雷通过：当前持仓无迷你基清盘风险（&lt;0.5亿）、严限购或前十大重仓高度重叠预警。
              </div>
            )}
          </div>
        </div>

        {/* 右 6 列：双轨模型实盘追踪 (C1~C5) */}
        <div className="lg:col-span-6 inst-panel rounded-xl overflow-hidden" data-testid="paper-trading-card">
          <div className="px-4 py-3 border-b border-slate-200 bg-slate-50/70 flex flex-wrap items-start justify-between gap-2">
            <div className="min-w-0">
              <div className="flex items-center gap-1.5">
                <Trophy className="w-4 h-4 text-amber-600 shrink-0" />
                <h2 className="text-[13px] font-bold text-slate-900">模型组合双轨验真（C1~C5）</h2>
                <MetricTooltip specKey="paper_ledger" align="right" />
              </div>
              <p className="text-[11px] text-slate-500 mt-0.5">生产策略前向实盘跟踪 + 历史时点回测（含 90% 自助法置信区间）</p>
            </div>
            {paperTrading?.inception_date && (
              <span className="text-[10.5px] font-mono text-slate-500 tabular-nums whitespace-nowrap shrink-0">
                回测起点 {paperTrading.inception_date}
              </span>
            )}
          </div>

          {paperTrading ? (
            <div className="divide-y divide-slate-200">
              {/* 轨道 B：生产策略纯前向实盘 */}
              <div className="p-3.5 sm:px-4 space-y-2 bg-white" data-testid="paper-track-production">
                <div className="flex flex-wrap items-center justify-between gap-1.5">
                  <div className="text-xs font-bold text-slate-900">
                    生产策略实盘跟踪
                    <span className="ml-1.5 font-normal text-[11px] text-slate-500 tabular-nums">
                      （自 {paperTrading.production_live?.started_at || '今日'} ·{' '}
                      {paperTrading.production_live?.live_forward_days ?? 0} 个交易日）
                    </span>
                  </div>
                  <span className="px-1.5 py-0.5 rounded bg-blue-50 text-blue-800 border border-blue-200 text-[10px] font-semibold">
                    T+1 实盘前向
                  </span>
                </div>
                {paperTrading.production_live?.tiers && paperTrading.production_live.tiers.length > 0 ? (
                  <div className="overflow-x-auto">
                    <table className="w-full text-[11.5px] text-left tabular-nums">
                      <thead>
                        <tr className="border-b border-slate-100 text-slate-500 text-[10.5px]">
                          <th className="py-1.5 pr-2 font-semibold whitespace-nowrap">档位</th>
                          <th className="py-1.5 px-2 font-semibold text-right whitespace-nowrap">累计收益</th>
                          <th className="py-1.5 px-2 font-semibold text-right whitespace-nowrap">超额沪深300</th>
                          <th className="py-1.5 pl-2 font-semibold text-right whitespace-nowrap">90% 置信区间</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {paperTrading.production_live.tiers.map((t) => {
                          const ci = t.ci_vs_hs300;
                          return (
                            <tr key={`live-${t.tier}`}>
                              <td className="py-1.5 pr-2 font-semibold text-slate-900 whitespace-nowrap">{t.tier} · {t.latest_nav.toFixed(4)}</td>
                              <td className={`py-1.5 px-2 text-right font-mono font-bold ${t.total_return_pct >= 0 ? 'text-red-600' : 'text-emerald-700'}`}>
                                {t.total_return_pct >= 0 ? '+' : ''}
                                {t.total_return_pct.toFixed(2)}%
                              </td>
                              <td className={`py-1.5 px-2 text-right font-mono font-semibold ${t.excess_vs_hs300_pct >= 0 ? 'text-red-600' : 'text-emerald-700'}`}>
                                {t.excess_vs_hs300_pct >= 0 ? '+' : ''}
                                {t.excess_vs_hs300_pct.toFixed(2)}%
                              </td>
                              <td className="py-1.5 pl-2 text-right font-mono text-[10.5px] text-slate-500 whitespace-nowrap">
                                {!ci || ci.status === 'insufficient'
                                  ? `样本积累中 ${ci?.n_days ?? t.total_days}/20 日`
                                  : `[${Number(ci.ci90_low_pct).toFixed(1)}%, ${Number(ci.ci90_high_pct).toFixed(1)}%]`}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <div className="text-[11px] text-slate-500 py-1.5">
                    已就绪：每日收盘后生成 C1~C5 推荐并自下一交易日 T+1 起只增不改累计实盘样本。
                  </div>
                )}
              </div>

              {/* 轨道 A：历史时点回测（含残余幸存者偏差） */}
              <div data-testid="paper-track-backtest">
                <div className="px-4 py-2 bg-slate-50/70 border-b border-slate-100 flex items-center justify-between gap-2">
                  <span className="text-xs font-bold text-slate-800">历史时点回测（含残余幸存者偏差）</span>
                  <span className="text-[10.5px] font-mono text-slate-400">T-1 PIT 选池</span>
                </div>
                {paperTrading.tiers && paperTrading.tiers.length > 0 ? (
                  <>
                    <div className="overflow-x-auto">
                      <table className="w-full text-xs text-left tabular-nums">
                        <thead>
                          <tr className="border-b border-slate-200 bg-white text-slate-500 text-[11px]">
                            <th className="py-2 px-3.5 font-semibold whitespace-nowrap">风险档位</th>
                            <th className="py-2 px-2 font-semibold text-right whitespace-nowrap">区间收益</th>
                            <th className="py-2 px-2 font-semibold text-right whitespace-nowrap">超额 / 90% CI</th>
                            <th className="py-2 px-2 sm:px-3 font-semibold text-right whitespace-nowrap">最大回撤</th>
                            <th className="hidden sm:table-cell py-2 px-3.5 font-semibold text-right whitespace-nowrap">摩擦 / 调仓</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100">
                          {paperTrading.tiers.map((t) => {
                            const ci = t.ci_vs_hs300;
                            const ciNotSig = Boolean(ci && ci.status === 'ok' && ci.significant === false);
                            return (
                              <tr key={t.tier} className="hover:bg-slate-50/70">
                                <td className="py-2 px-3.5 whitespace-nowrap">
                                  <div className="font-bold text-slate-900">{t.label}</div>
                                  <div className="text-[10.5px] font-mono text-slate-400">
                                    净值 {t.latest_nav.toFixed(4)} · {t.total_days}日
                                  </div>
                                </td>
                                <td className={`py-2 px-2 text-right font-mono font-bold ${t.total_return_pct >= 0 ? 'text-red-600' : 'text-emerald-700'}`}>
                                  {t.total_return_pct >= 0 ? '+' : ''}
                                  {t.total_return_pct.toFixed(2)}%
                                </td>
                                <td className="py-2 px-2 text-right">
                                  <div className={`font-mono font-bold ${t.excess_vs_hs300_pct >= 0 ? 'text-red-600' : 'text-emerald-700'}`}>
                                    {t.excess_vs_hs300_pct >= 0 ? '+' : ''}
                                    {t.excess_vs_hs300_pct.toFixed(2)}%
                                  </div>
                                  {ci && ci.status === 'ok' && (
                                    <div className="text-[10px] font-mono text-slate-500">
                                      [{Number(ci.ci90_low_pct).toFixed(1)}%, {Number(ci.ci90_high_pct).toFixed(1)}%]
                                      {ciNotSig && <span className="ml-1 text-amber-700 font-sans">超额不显著</span>}
                                    </div>
                                  )}
                                </td>
                                <td className="py-2 px-2 sm:px-3 text-right font-mono text-slate-700">
                                  {t.max_drawdown_pct.toFixed(2)}%
                                </td>
                                <td className="hidden sm:table-cell py-2 px-3.5 text-right font-mono text-[11px] text-slate-500">
                                  -{t.cumulative_fee_pct.toFixed(2)}% / {t.rebalance_count}次
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                    <div className="px-4 py-2.5 bg-slate-50/70 border-t border-slate-100 text-[11px] text-slate-500 leading-relaxed space-y-1">
                      <div>
                        同期沪深300全收益：<strong className="font-mono text-slate-700">{paperTrading.tiers[0].bench_hs300_return_pct >= 0 ? '+' : ''}{paperTrading.tiers[0].bench_hs300_return_pct.toFixed(2)}%</strong> · 严格采用截至前一日 PIT 选池与 T-1 锁定权重，实扣申购 0.12% / 赎回 0.50%（&lt;7天 1.50%）及国内 T+1 / QDII T+3 在途空仓期。
                      </div>
                      {(paperTrading.survivorship_note || paperTrading.tiers[0].survivorship_note) && (
                        <div className="text-amber-800/90">
                          {paperTrading.survivorship_note || paperTrading.tiers[0].survivorship_note}
                        </div>
                      )}
                    </div>
                  </>
                ) : (
                  <div className="p-4 text-xs text-slate-400 text-center">历史时点回测数据加载中...</div>
                )}
              </div>
            </div>
          ) : (
            <div className="p-4 text-xs text-slate-400 text-center">模型组合实盘追踪数据加载中...</div>
          )}
        </div>
      </section>

      {/* 3. 全市场/组合交易拥挤度四象限全景 */}
      <CrowdingQuadrantChart
        points={crowding}
        loading={crowdingLoading}
        scopeMode={crowdingScope}
        onChangeScopeMode={setCrowdingScope}
        recommendedCount={(solvedContext.fundCodes || []).length}
      />
    </div>
  );
}
