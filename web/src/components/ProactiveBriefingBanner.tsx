import { ArrowRight, Bell, Check, TrendingDown, TrendingUp, Minus } from 'lucide-react';
import { useWorkbench } from '../context/WorkbenchContext';

export function ProactiveBriefingBanner() {
  const {
    activeTab,
    latestUnreadBriefing,
    openBriefingDrawer,
    dismissUnreadBriefing,
  } = useWorkbench();

  if (!latestUnreadBriefing) return null;

  const isUrgent =
    latestUnreadBriefing.slot === 'pre_close' &&
    latestUnreadBriefing.action_verdict === 'ACTION_REQUIRED';

  // 在调仓执行台抑制非紧急播报横幅，防止顶部横幅层叠掩盖核心交易清单
  if (activeTab === 'rebalance' && !isUrgent) return null;

  return (
    <div
      data-testid="proactive-briefing-banner"
      className={`mb-3 rounded-xl border px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2 shadow-2xs transition-all ${
        isUrgent
          ? 'bg-amber-50/90 border-amber-300 text-slate-900'
          : 'bg-white border-blue-200/80 text-slate-900'
      }`}
    >
      <div className="flex items-center gap-2.5 min-w-0 flex-1">
        <span
          className={`w-7 h-7 rounded-lg flex items-center justify-center shrink-0 ${
            isUrgent
              ? 'bg-amber-500 text-white'
              : 'bg-[#0B192C] text-amber-300'
          }`}
        >
          <Bell className="w-3.5 h-3.5" aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5 flex-wrap">
            <span className="text-[10px] font-bold px-1.5 py-0.5 rounded bg-slate-900 text-white shrink-0">
              {latestUnreadBriefing.slot_label}
            </span>
            {latestUnreadBriefing.expectation_check && (
              <span
                className={`text-[10px] font-semibold px-1.5 py-0.5 rounded inline-flex items-center gap-0.5 shrink-0 ${
                  latestUnreadBriefing.expectation_check.status === 'outperformed'
                    ? 'bg-emerald-100 text-emerald-800'
                    : latestUnreadBriefing.expectation_check.status === 'underperformed'
                      ? 'bg-rose-100 text-rose-800'
                      : 'bg-blue-100 text-blue-800'
                }`}
              >
                {latestUnreadBriefing.expectation_check.status === 'outperformed' ? (
                  <TrendingUp className="w-2.5 h-2.5" />
                ) : latestUnreadBriefing.expectation_check.status === 'underperformed' ? (
                  <TrendingDown className="w-2.5 h-2.5" />
                ) : (
                  <Minus className="w-2.5 h-2.5" />
                )}
                <span>{latestUnreadBriefing.expectation_check.status_label}</span>
              </span>
            )}
            <span className="text-xs font-bold text-slate-900 truncate">
              {latestUnreadBriefing.headline}
            </span>
          </div>
          <p className="text-[11px] text-slate-600 line-clamp-1 mt-0.5">
            {latestUnreadBriefing.rule_summary}
          </p>
        </div>
      </div>

      <div className="flex items-center gap-1.5 shrink-0 w-full sm:w-auto justify-end">
        <button
          type="button"
          data-testid="btn-banner-open-briefing"
          onClick={() => openBriefingDrawer(latestUnreadBriefing.slot)}
          className="min-h-[40px] sm:min-h-0 sm:h-7 px-3 sm:px-2.5 rounded-md bg-[#0B192C] hover:bg-slate-800 text-white text-xs sm:text-[11px] font-semibold inline-flex items-center gap-1 cursor-pointer"
        >
          <span>查看简报</span>
          <ArrowRight className="w-3 h-3" aria-hidden="true" />
        </button>
        <button
          type="button"
          data-testid="btn-banner-dismiss-briefing"
          onClick={() => void dismissUnreadBriefing(latestUnreadBriefing)}
          title="标记已知晓并收起"
          aria-label="标记已知晓并收起"
          className="min-h-[40px] min-w-[40px] sm:min-h-0 sm:min-w-0 sm:h-7 px-2.5 sm:px-2 rounded-md border border-slate-200 bg-white hover:bg-slate-100 text-slate-600 text-xs sm:text-[11px] inline-flex items-center justify-center gap-1 cursor-pointer"
        >
          <Check className="w-3.5 h-3.5 sm:w-3 sm:h-3" aria-hidden="true" />
          <span className="hidden sm:inline">已知晓</span>
        </button>
      </div>
    </div>
  );
}
