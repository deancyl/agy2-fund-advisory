import { useCallback, useEffect, useState } from 'react';
import {
  X,
  RefreshCw,
  Settings2,
  Bell,
  Clock,
  ShieldAlert,
  CheckCircle2,
  TrendingUp,
  TrendingDown,
  Minus,
  ChevronDown,
  ChevronUp,
  ArrowRight,
  Globe,
  Megaphone,
  ExternalLink,
} from 'lucide-react';
import {
  api,
  type BriefingSlot,
  type DailyBriefingCard,
  type TodayBriefingsResponse,
} from '../api/client';
import { useWorkbench } from '../context/WorkbenchContext';
import { getNotificationHostEnvironment } from '../utils/browserNotification';

const SLOT_META: Array<{ id: BriefingSlot; label: string; defaultTime: string }> = [
  { id: 'pre_market', label: '盘前隔夜', defaultTime: '08:45' },
  { id: 'midday', label: '午休复盘', defaultTime: '11:35' },
  { id: 'pre_close', label: '尾盘定调', defaultTime: '14:30' },
];

function sourceBadge(item: { source: string; source_tier: string; cross_verified: boolean }) {
  if (item.cross_verified) {
    return { text: '双源印证', cls: 'bg-blue-50 text-blue-700 border-blue-200' };
  }
  if (item.source_tier === 'track_b_official') {
    return { text: '海外官宣', cls: 'bg-indigo-50 text-indigo-700 border-indigo-200' };
  }
  if (item.source_tier === 'track_b_global') {
    return { text: '全球情报', cls: 'bg-slate-100 text-slate-700 border-slate-200' };
  }
  if (item.source_tier === 'L2_red_headline') {
    return { text: '标红要闻', cls: 'bg-amber-50 text-amber-800 border-amber-200' };
  }
  return { text: '盘中快讯', cls: 'bg-slate-50 text-slate-600 border-slate-200' };
}

function qualityBadge(q: DailyBriefingCard['data_quality']) {
  if (q === 'live_verified') {
    return { text: '实时校验', cls: 'bg-emerald-50 text-emerald-700 border-emerald-200' };
  }
  if (q === 'partial_live') {
    return { text: '部分实盘', cls: 'bg-amber-50 text-amber-800 border-amber-200' };
  }
  return { text: '离线降级', cls: 'bg-rose-50 text-rose-700 border-rose-200' };
}

export function BriefingDrawer() {
  const {
    briefingOpen,
    briefingSlot,
    setBriefingSlot,
    closeBriefingDrawer,
    activeLedgerId,
    setActiveTab,
    openDataCenter,
    refreshBriefingsOverview,
    pushToast,
  } = useWorkbench();

  const [todayData, setTodayData] = useState<TodayBriefingsResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [generatingSlot, setGeneratingSlot] = useState<BriefingSlot | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [historyItems, setHistoryItems] = useState<
    Array<{ trade_date: string; slots: Partial<Record<BriefingSlot, DailyBriefingCard>> }>
  >([]);

  const loadToday = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.getTodayBriefings(activeLedgerId);
      setTodayData(res);
    } catch (e) {
      pushToast(`加载今日简报失败：${e instanceof Error ? e.message : String(e)}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [activeLedgerId, pushToast]);

  useEffect(() => {
    if (!briefingOpen) return;
    void loadToday();
  }, [briefingOpen, loadToday]);

  const activeCard: DailyBriefingCard | null = todayData?.slots?.[briefingSlot] ?? null;

  // 打开某时段卡片时自动标记已读
  useEffect(() => {
    if (!briefingOpen || !activeCard?.briefing_id) return;
    const ch = getNotificationHostEnvironment();
    void api
      .ackBriefing(activeCard.briefing_id, ch, 'read')
      .then(() => refreshBriefingsOverview())
      .catch(() => {});
  }, [briefingOpen, activeCard?.briefing_id, refreshBriefingsOverview]);

  const handleGenerate = async (slot: BriefingSlot, force = true) => {
    setGeneratingSlot(slot);
    try {
      const card = await api.generateBriefing(slot, activeLedgerId, force);
      setTodayData((prev) =>
        prev
          ? {
              ...prev,
              slots: { ...prev.slots, [slot]: card },
            }
          : prev
      );
      await refreshBriefingsOverview();
      pushToast(`已更新「${card.slot_label}」最新事实卡片`, 'success');
    } catch (e) {
      pushToast(`生成简报失败：${e instanceof Error ? e.message : String(e)}`, 'error');
    } finally {
      setGeneratingSlot(null);
    }
  };

  const toggleHistory = async () => {
    const next = !historyOpen;
    setHistoryOpen(next);
    if (next && historyItems.length === 0) {
      try {
        const res = await api.getBriefingHistory(activeLedgerId, 7);
        setHistoryItems(res.items || []);
      } catch {
        // ignore
      }
    }
  };

  if (!briefingOpen) return null;

  const prefSlots = todayData?.preferences?.slots;

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-slate-950/45 backdrop-blur-[1px]"
      role="dialog"
      aria-modal="true"
      aria-label="今日三时段简报中心"
      data-testid="briefing-drawer"
      onClick={(e) => {
        if (e.target === e.currentTarget) closeBriefingDrawer();
      }}
    >
      <div className="relative w-full max-w-xl h-full bg-[#F8FAFC] shadow-2xl flex flex-col border-l border-slate-200 overflow-hidden">
        {/* 顶栏 */}
        <div className="bg-[#0B192C] text-white px-4 py-3.5 flex items-center justify-between gap-2 shrink-0">
          <div className="flex items-center gap-2.5 min-w-0">
            <span className="w-7 h-7 rounded-lg bg-amber-400/20 border border-amber-400/40 text-amber-300 flex items-center justify-center shrink-0">
              <Bell className="w-3.5 h-3.5" aria-hidden="true" />
            </span>
            <div className="min-w-0">
              <div className="text-sm font-bold tracking-tight flex items-center gap-1.5 flex-nowrap">
                <span className="whitespace-nowrap">今日三时段简报</span>
                {todayData && (
                  <span className="text-[10px] font-medium px-1.5 py-0.5 rounded bg-white/10 text-slate-200 whitespace-nowrap shrink-0">
                    {todayData.trade_date.slice(5)} · {todayData.is_trade_day ? '交易日' : '休市'}
                  </span>
                )}
              </div>
              <p className="text-[11px] text-slate-300 truncate">
                纯本地量化事实卡 · 无显著催化不编造理由
              </p>
            </div>
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            <button
              type="button"
              onClick={() => {
                closeBriefingDrawer();
                openDataCenter('lakehouse');
              }}
              title="通知与简报设置"
              aria-label="打开通知与简报设置"
              className="h-8 px-2.5 rounded-md bg-white/10 hover:bg-white/20 text-slate-100 text-xs inline-flex items-center gap-1 cursor-pointer"
            >
              <Settings2 className="w-3.5 h-3.5" aria-hidden="true" />
              <span className="hidden sm:inline">通知设置</span>
            </button>
            <button
              type="button"
              onClick={closeBriefingDrawer}
              aria-label="关闭简报抽屉"
              className="h-8 w-8 rounded-md bg-white/10 hover:bg-white/20 text-slate-100 flex items-center justify-center cursor-pointer"
            >
              <X className="w-4 h-4" aria-hidden="true" />
            </button>
          </div>
        </div>

        {/* 三时段切换胶囊 */}
        <div className="bg-white border-b border-slate-200 px-4 py-2.5 flex items-center justify-between gap-2 shrink-0">
          <div className="grid grid-cols-3 gap-1.5 flex-1">
            {SLOT_META.map((s) => {
              const selected = briefingSlot === s.id;
              const hasCard = Boolean(todayData?.slots?.[s.id]);
              const timeTxt = prefSlots?.[s.id]?.time || s.defaultTime;
              return (
                <button
                  key={s.id}
                  type="button"
                  data-testid={`briefing-slot-tab-${s.id}`}
                  onClick={() => setBriefingSlot(s.id)}
                  className={`px-2 py-1.5 rounded-lg text-xs border transition-all cursor-pointer flex flex-col items-center ${
                    selected
                      ? 'bg-[#0B192C] text-white border-[#0B192C] font-bold shadow-xs'
                      : 'bg-slate-50 text-slate-700 border-slate-200 hover:bg-slate-100'
                  }`}
                >
                  <span className="flex items-center gap-1">
                    <span>{s.label}</span>
                    {hasCard && (
                      <span
                        className={`w-1.5 h-1.5 rounded-full ${
                          selected ? 'bg-amber-400' : 'bg-emerald-500'
                        }`}
                      />
                    )}
                  </span>
                  <span className={`text-[10px] font-mono ${selected ? 'text-slate-300' : 'text-slate-400'}`}>
                    {timeTxt}
                  </span>
                </button>
              );
            })}
          </div>
          <button
            type="button"
            disabled={generatingSlot !== null}
            onClick={() => void handleGenerate(briefingSlot, true)}
            data-testid="btn-generate-briefing"
            className="h-10 px-3 rounded-lg bg-blue-600 hover:bg-blue-700 disabled:opacity-50 text-white text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer shrink-0"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${generatingSlot === briefingSlot ? 'animate-spin' : ''}`} />
            <span>{activeCard ? '刷新' : '立即生成'}</span>
          </button>
        </div>

        {/* 主内容滚动区 */}
        <div className="flex-1 overflow-y-auto p-4 space-y-3.5">
          {todayData && !todayData.is_trade_day && (
            <div className="rounded-lg bg-slate-100 border border-slate-200 px-3.5 py-2.5 text-xs text-slate-600 flex items-center gap-2">
              <Clock className="w-4 h-4 text-slate-500 shrink-0" />
              <span>今日为 A 股非交易日，主动通知自动静默；你仍可手动刷新查看当前外盘/持仓状态或翻阅历史归档。</span>
            </div>
          )}

          {loading && !activeCard ? (
            <div className="py-12 text-center text-xs text-slate-500">正在读取当日简报归档...</div>
          ) : !activeCard ? (
            <div className="rounded-xl bg-white border border-slate-200 p-6 text-center space-y-3">
              <div className="text-sm font-bold text-slate-800">本时段简报尚未生成</div>
              <p className="text-xs text-slate-500 leading-relaxed">
                系统将在交易日设定时间点自动按需拉取并推送，你也可以点击上方「立即生成」手动获取此刻的纯本地事实卡片。
              </p>
              <button
                type="button"
                disabled={generatingSlot !== null}
                onClick={() => void handleGenerate(briefingSlot, true)}
                className="px-4 py-2 rounded-lg bg-[#0B192C] text-white text-xs font-semibold hover:bg-slate-800 cursor-pointer disabled:opacity-50"
              >
                {generatingSlot === briefingSlot ? '正在实算拉取...' : '立即生成本时段事实卡片'}
              </button>
            </div>
          ) : (
            <>
              {/* 顶部定调条 */}
              <div className="rounded-xl bg-white border border-slate-200 p-4 space-y-2.5 shadow-2xs" data-testid="briefing-card-verdict">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <span className={`px-2 py-0.5 rounded-full text-[10px] font-semibold border ${qualityBadge(activeCard.data_quality).cls}`}>
                      {qualityBadge(activeCard.data_quality).text}
                    </span>
                    <span className="px-2 py-0.5 rounded-full text-[10px] font-medium bg-slate-100 text-slate-600">
                      {activeCard.scope === 'portfolio_focused' ? '持仓定制' : '全市场模式（空仓）'}
                    </span>
                    {activeCard.expectation_check && (
                      <span
                        className={`px-2 py-0.5 rounded-full text-[10px] font-bold border inline-flex items-center gap-1 ${
                          activeCard.expectation_check.status === 'outperformed'
                            ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                            : activeCard.expectation_check.status === 'underperformed'
                              ? 'bg-rose-50 text-rose-700 border-rose-200'
                              : 'bg-blue-50 text-blue-700 border-blue-200'
                        }`}
                      >
                        {activeCard.expectation_check.status === 'outperformed' ? (
                          <TrendingUp className="w-3 h-3" />
                        ) : activeCard.expectation_check.status === 'underperformed' ? (
                          <TrendingDown className="w-3 h-3" />
                        ) : (
                          <Minus className="w-3 h-3" />
                        )}
                        <span>{activeCard.expectation_check.status_label}</span>
                      </span>
                    )}
                  </div>
                  <span className="text-[10px] font-mono text-slate-400">
                    {activeCard.generated_at.slice(11, 19)}
                  </span>
                </div>

                <h3 className="text-sm font-extrabold text-slate-900 leading-snug">
                  {activeCard.headline}
                </h3>

                {/* 区块三结论前置高亮 */}
                <p className="text-xs text-slate-700 leading-relaxed bg-slate-50 rounded-lg p-2.5 border border-slate-100">
                  {activeCard.rule_summary}
                </p>

                {activeCard.priority_actions && activeCard.priority_actions.length > 0 && (
                  <div className="pt-1 space-y-1.5">
                    {activeCard.priority_actions.map((act, idx) => (
                      <div
                        key={`${act.fund_code}_${idx}`}
                        className="rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2 text-xs flex items-start justify-between gap-2"
                      >
                        <div className="space-y-0.5 min-w-0">
                          <div className="font-bold text-slate-900">
                            <span className="text-amber-800 mr-1.5">[{act.tag}]</span>
                            <span>{act.fund_name}</span>
                          </div>
                          <div className="text-[11px] text-slate-600">{act.summary}</div>
                        </div>
                      </div>
                    ))}
                    <button
                      type="button"
                      onClick={() => {
                        closeBriefingDrawer();
                        setActiveTab('rebalance');
                      }}
                      className="w-full mt-1 py-2 rounded-lg bg-[#0B192C] hover:bg-slate-800 text-white text-xs font-semibold inline-flex items-center justify-center gap-1.5 cursor-pointer"
                    >
                      <span>前往「调仓执行」核对明细与费用</span>
                      <ArrowRight className="w-3.5 h-3.5" />
                    </button>
                  </div>
                )}

                {activeCard.slot === 'pre_close' && activeCard.action_verdict === 'HOLD_STEADY' && (
                  <div className="rounded-lg bg-emerald-50/70 border border-emerald-200 px-3 py-2 text-xs text-emerald-800 flex items-center gap-2">
                    <CheckCircle2 className="w-4 h-4 shrink-0" />
                    <span>尾盘必达确认：今日无需操作，继续持有即可。</span>
                  </div>
                )}
              </div>

              {/* 区块一：量化模型硬信号 */}
              {activeCard.quant_signals.length > 0 && (
                <section className="rounded-xl bg-white border border-slate-200 p-3.5 space-y-2.5">
                  <div className="text-xs font-bold text-slate-800 flex items-center justify-between">
                    <span>一、量化模型结构化信号</span>
                    <span className="text-[10px] font-normal text-slate-400">实算硬数据 · 零情绪造假</span>
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    {activeCard.quant_signals.map((sig) => (
                      <div
                        key={sig.key}
                        className="rounded-lg bg-slate-50 border border-slate-100 p-2.5 space-y-0.5"
                      >
                        <div className="text-[11px] text-slate-500">{sig.label}</div>
                        <div
                          className={`text-sm font-extrabold font-mono ${
                            sig.tone === 'positive'
                              ? 'text-rose-600'
                              : sig.tone === 'negative'
                                ? 'text-emerald-600'
                                : 'text-slate-900'
                          }`}
                        >
                          {sig.value_text}
                        </div>
                        <div className="text-[10px] text-slate-400 truncate" title={sig.impact_note}>
                          {sig.impact_note}
                        </div>
                      </div>
                    ))}
                  </div>
                </section>
              )}

              {/* 全球宏观公布值（预期 vs 实际） */}
              {activeCard.macro_surprises && activeCard.macro_surprises.length > 0 && (
                <section className="rounded-xl bg-white border border-slate-200 p-3.5 space-y-2">
                  <div className="text-xs font-bold text-slate-800 flex items-center gap-1.5">
                    <Globe className="w-3.5 h-3.5 text-blue-600" />
                    <span>全球高星级宏观数据（预期 vs 公布）</span>
                  </div>
                  <div className="divide-y divide-slate-100 text-[11px]">
                    {activeCard.macro_surprises.slice(0, 4).map((m, i) => (
                      <div key={`${m.region}_${m.indicator}_${i}`} className="py-1.5 flex items-center justify-between gap-2">
                        <div className="min-w-0">
                          <span className="font-semibold text-slate-700 mr-1">[{m.region}]</span>
                          <span className="text-slate-800">{m.indicator}</span>
                        </div>
                        <div className="shrink-0 font-mono text-right">
                          <span className="font-bold text-slate-900">实 {m.actual}</span>
                          <span className="text-slate-400 ml-1.5">预 {m.forecast}</span>
                        </div>
                      </div>
                    ))}
                  </div>
                </section>
              )}

              {/* 区块二：L1 持仓官方公告 + 双轨匹配要闻原条 */}
              <section className="rounded-xl bg-white border border-slate-200 p-3.5 space-y-2.5">
                <div className="text-xs font-bold text-slate-800 flex items-center justify-between">
                  <span>二、持仓官方公告与双轨要闻原条</span>
                  <span className="text-[10px] font-normal text-slate-400">国内直连 + 全球情报轨</span>
                </div>

                {activeCard.holding_notices && activeCard.holding_notices.length > 0 && (
                  <div className="space-y-1.5">
                    {activeCard.holding_notices.map((n, idx) => (
                      <div
                        key={`${n.fund_code}_${idx}`}
                        className="rounded-lg bg-amber-50/80 border border-amber-200 px-3 py-2 text-xs space-y-0.5"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="inline-flex items-center gap-1 font-bold text-amber-900">
                            <Megaphone className="w-3 h-3" />
                            <span>官方公告 · {n.notice_label}</span>
                          </span>
                          <span className="text-[10px] font-mono text-amber-700">{n.date}</span>
                        </div>
                        <div className="text-[11px] font-semibold text-slate-800">
                          {n.fund_code} {n.fund_name}
                        </div>
                        <div className="text-[11px] text-slate-700">{n.title}</div>
                      </div>
                    ))}
                  </div>
                )}

                {activeCard.matched_news.length === 0 ? (
                  <div className="rounded-lg bg-slate-50 border border-slate-100 px-3 py-2.5 text-xs text-slate-500 flex items-center gap-2">
                    <ShieldAlert className="w-3.5 h-3.5 text-slate-400 shrink-0" />
                    <span>本时段未检出与持仓高度相关的突发要闻（坚守诚实底线，不凑无关新闻）。</span>
                  </div>
                ) : (
                  <div className="space-y-2">
                    {activeCard.matched_news.map((item, idx) => {
                      const b = sourceBadge(item);
                      return (
                        <div
                          key={`${item.title.slice(0, 16)}_${idx}`}
                          className="rounded-lg border border-slate-150 bg-slate-50/70 p-2.5 space-y-1.5"
                        >
                          <div className="flex items-center justify-between gap-2 text-[10px]">
                            <span className={`px-1.5 py-0.5 rounded border font-semibold ${b.cls}`}>
                              {b.text}
                            </span>
                            <span className="font-mono text-slate-400">{item.time}</span>
                          </div>
                          <div className="text-xs font-medium text-slate-900 leading-snug flex items-start justify-between gap-1.5">
                            <span>{item.title}</span>
                            {item.url && item.url.startsWith('http') && (
                              <a
                                href={item.url}
                                target="_blank"
                                rel="noreferrer"
                                aria-label="查看新闻来源"
                                className="text-slate-400 hover:text-blue-600 shrink-0 mt-0.5"
                              >
                                <ExternalLink className="w-3 h-3" />
                              </a>
                            )}
                          </div>
                          {item.related_holdings && item.related_holdings.length > 0 && (
                            <div className="flex flex-wrap gap-1">
                              {item.related_holdings.map((h) => (
                                <span
                                  key={h}
                                  className="px-1.5 py-0.5 rounded bg-white border border-slate-200 text-[10px] text-slate-600"
                                >
                                  {h}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </section>
            </>
          )}

          {/* 历史归档折叠区 */}
          <div className="rounded-xl bg-white border border-slate-200 overflow-hidden">
            <button
              type="button"
              onClick={() => void toggleHistory()}
              className="w-full px-3.5 py-2.5 text-xs font-bold text-slate-700 hover:bg-slate-50 flex items-center justify-between cursor-pointer"
            >
              <span>近 7 个交易日简报归档（核对午休预期准度）</span>
              {historyOpen ? <ChevronUp className="w-4 h-4" /> : <ChevronDown className="w-4 h-4" />}
            </button>
            {historyOpen && (
              <div className="border-t border-slate-100 divide-y divide-slate-100 px-3.5 py-2 text-xs">
                {historyItems.length === 0 ? (
                  <div className="py-3 text-slate-400 text-center">暂无历史交易日归档</div>
                ) : (
                  historyItems.map((day) => (
                    <div key={day.trade_date} className="py-2 space-y-1">
                      <div className="font-mono font-bold text-slate-800">{day.trade_date}</div>
                      {SLOT_META.map((s) => {
                        const c = day.slots?.[s.id];
                        if (!c) return null;
                        return (
                          <div key={s.id} className="text-[11px] text-slate-600 flex items-start gap-1.5">
                            <span className="shrink-0 font-semibold text-slate-500">[{s.label}]</span>
                            <span className="line-clamp-1">{c.headline}</span>
                          </div>
                        );
                      })}
                    </div>
                  ))
                )}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
