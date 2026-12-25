import { useEffect, useRef, useState } from 'react';
import { RefreshCw, Database, Search, Activity, FlaskConical, PieChart, ClipboardCheck, HeartHandshake, MoreHorizontal, Bell, Settings2, AlertTriangle } from 'lucide-react';
import { useWorkbench, type MainTab } from '../context/WorkbenchContext';
import {
  isHumanisticCareEnabled,
  setHumanisticCareEnabled,
  subscribeHumanisticCare,
} from '../utils/humanisticCare';

const TABS: Array<{ id: MainTab; label: string; shortLabel: string; icon: typeof FlaskConical }> = [
  { id: 'quant_lab', label: '量化方案', shortLabel: '量化方案', icon: FlaskConical },
  { id: 'market', label: '市场信号', shortLabel: '市场信号', icon: Activity },
  { id: 'holdings', label: '持仓风控', shortLabel: '持仓风控', icon: PieChart },
  { id: 'rebalance', label: '调仓执行', shortLabel: '调仓执行', icon: ClipboardCheck },
];

export function TopBar() {
  const {
    activeTab,
    setActiveTab,
    ledgers,
    activeLedgerId,
    switchLedger,
    overview,
    overviewError,
    lakehouse,
    refreshing,
    refreshAll,
    syncingDaily,
    syncLakehouseDaily,
    openDataCenter,
    setCommandOpen,
    briefingUnreadCount,
    openBriefingDrawer,
    pushToast,
  } = useWorkbench();

  const [careEnabled, setCareEnabled] = useState<boolean>(() => isHumanisticCareEnabled());
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const mobileMenuRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => subscribeHumanisticCare(setCareEnabled), []);
  useEffect(() => {
    if (!mobileMenuOpen) return;
    const onDocClick = (e: MouseEvent) => {
      if (mobileMenuRef.current && !mobileMenuRef.current.contains(e.target as Node)) {
        setMobileMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', onDocClick);
    return () => document.removeEventListener('mousedown', onDocClick);
  }, [mobileMenuOpen]);

  const toggleCare = () => {
    const next = !careEnabled;
    setHumanisticCareEnabled(next);
    pushToast(next ? '已开启人文陪伴语录（加载与极端回撤时轻柔呈现）' : '已切换为极简静默模式（关闭人文语录）', 'default');
  };

  const verdict = overview?.market_verdict;
  const indices = overview?.indices || {};
  const tickerIndices = [
    { key: 'sh000300', name: '沪深300' },
    { key: 'sh000688', name: '科创50' },
    { key: 'sh000922', name: '中证红利' },
  ];

  return (
    <header className="sticky top-0 z-30 shadow-xs">
      {/* 第 1 层：极简私行风机构顶栏（内置安全区兜底，防止刘海屏/状态栏重叠） */}
      <div className="topbar-navy text-white border-b border-white/10 pt-[env(safe-area-inset-top,0px)]">
        <div className="max-w-[1480px] mx-auto px-3 sm:px-5 min-h-[3.25rem] py-1.5 flex items-center justify-between gap-2">
          {/* 左：品牌 + 4 个纯净一级工作区 */}
          <div className="flex items-center gap-2.5 lg:gap-4 shrink-0">
            <button
              type="button"
              onClick={() => setActiveTab('quant_lab')}
              aria-label="AGY2 智投首页"
              className="flex items-center gap-2 shrink-0 cursor-pointer group"
            >
              <span className="w-7 h-7 rounded-lg bg-gradient-to-br from-amber-400 to-amber-500 text-[#0B192C] flex items-center justify-center font-extrabold text-xs tracking-tight shadow-sm ring-1 ring-amber-300/40 group-hover:brightness-105 transition">
                A2
              </span>
              <span className="hidden sm:inline font-extrabold text-sm tracking-tight text-white">AGY2 智投</span>
              <span className="hidden 2xl:inline-block text-[11px] px-2 py-0.5 rounded-full bg-white/10 border border-white/10 text-slate-200 font-medium">
                场外基金纯量化 · 本地隐私
              </span>
            </button>

            <nav className="hidden lg:flex items-center gap-1" aria-label="主导航">
              {TABS.map(({ id, label, icon: Icon }) => {
                const active = activeTab === id;
                return (
                  <button
                    key={id}
                    type="button"
                    onClick={() => setActiveTab(id)}
                    aria-current={active ? 'page' : undefined}
                    className={`min-h-8 px-3.5 py-1.5 rounded-lg text-xs whitespace-nowrap inline-flex items-center gap-1.5 transition-all cursor-pointer ${
                      active
                        ? 'bg-white text-[#0B192C] font-bold shadow-sm'
                        : 'text-slate-300 hover:text-white hover:bg-white/10 font-medium'
                    }`}
                  >
                    <Icon className={`w-3.5 h-3.5 shrink-0 ${active ? 'text-blue-700' : ''}`} aria-hidden="true" />
                    <span>{label}</span>
                  </button>
                );
              })}
            </nav>
          </div>

          {/* 右：桌面端保留全局工具；移动端 (<768px) 收拢入「更多」菜单，为账本下拉留足宽度 */}
          <div className="flex items-center gap-1.5 min-w-0 flex-1 md:flex-none justify-end">
            <select
              value={activeLedgerId}
              onChange={(e) => {
                if (e.target.value === '__manage_ledgers__') {
                  openDataCenter('ledgers');
                  return;
                }
                void switchLedger(e.target.value);
              }}
              aria-label="切换当前账本"
              className="min-h-[40px] md:min-h-8 min-w-0 flex-1 md:flex-none max-w-full md:max-w-[230px] px-2 sm:px-2.5 rounded-lg text-xs bg-white/10 border border-white/15 text-slate-100 focus:outline-none focus:border-amber-400 hover:bg-white/15 cursor-pointer truncate"
            >
              {ledgers.map((l) => (
                <option key={l.id} value={l.id} className="text-slate-900">
                  {l.is_demo ? '示例 · ' : ''}
                  {l.name} ({l.holding_count}只)
                </option>
              ))}
              <option value="__manage_ledgers__" className="text-slate-900 font-semibold">
                + 新建 / 管理账本…
              </option>
            </select>

            <button
              type="button"
              onClick={() => openDataCenter('import')}
              data-testid="btn-open-data-center"
              className="hidden md:inline-flex h-8 px-3 rounded-md text-xs font-semibold bg-amber-500 text-[#0A1628] hover:bg-amber-400 transition-colors items-center gap-1.5 cursor-pointer shrink-0 whitespace-nowrap"
            >
              <Database className="w-3.5 h-3.5" aria-hidden="true" />
              <span>数据与账本</span>
            </button>

            <button
              type="button"
              onClick={() => setCommandOpen(true)}
              data-testid="btn-open-command-palette"
              title="全局检索基金与快捷命令 (Ctrl+K)"
              aria-label="打开全局命令与基金搜索"
              className="hidden md:inline-flex h-8 px-2.5 rounded-md text-xs bg-white/10 border border-white/15 text-slate-200 hover:bg-white/20 transition-colors items-center gap-1.5 cursor-pointer shrink-0"
            >
              <Search className="w-3.5 h-3.5" aria-hidden="true" />
              <span className="text-[11px] text-slate-300">检索</span>
              <kbd className="hidden xl:inline-block px-1 py-0.5 text-[10px] font-mono rounded bg-white/10 text-slate-300">
                ⌘K
              </kbd>
            </button>

            <button
              type="button"
              onClick={() => openBriefingDrawer()}
              data-testid="btn-open-briefings"
              title="今日三时段投顾简报（盘前 / 午休 / 14:30 尾盘）"
              aria-label="打开今日三时段简报"
              className="hidden md:flex relative h-8 px-2.5 rounded-md items-center gap-1.5 bg-white/10 border border-white/15 text-slate-200 hover:bg-white/20 transition-colors cursor-pointer shrink-0 text-xs"
            >
              <Bell className="w-3.5 h-3.5" aria-hidden="true" />
              <span className="text-[11px] text-slate-200">简报</span>
              {briefingUnreadCount > 0 && (
                <span
                  data-testid="briefing-unread-dot"
                  className="absolute top-1.5 right-1.5 w-1.5 h-1.5 rounded-full bg-amber-400"
                />
              )}
            </button>

            <button
              type="button"
              onClick={toggleCare}
              data-testid="btn-toggle-humanistic-care"
              title={careEnabled ? '人文陪伴语录已开启（点击切换静默模式）' : '人文陪伴语录已关闭（点击开启）'}
              aria-label="切换人文陪伴语录"
              aria-pressed={careEnabled}
              className={`hidden md:flex h-8 w-8 rounded-md items-center justify-center border transition-colors cursor-pointer shrink-0 ${
                careEnabled
                  ? 'bg-amber-400/15 border-amber-400/40 text-amber-300 hover:bg-amber-400/25'
                  : 'bg-white/10 border-white/15 text-slate-400 hover:bg-white/20'
              }`}
            >
              <HeartHandshake className="w-3.5 h-3.5" aria-hidden="true" />
            </button>

            {/* 移动端 (<768px) 显式简报铃铛按钮（带数字角标，不再只靠 6px 隐蔽小点） */}
            <button
              type="button"
              onClick={() => openBriefingDrawer()}
              data-testid="btn-mobile-top-briefings"
              title="今日三时段投顾简报"
              aria-label={briefingUnreadCount > 0 ? `今日三时段简报，${briefingUnreadCount} 条未读` : '今日三时段简报'}
              className="md:hidden relative h-10 w-10 rounded-lg flex items-center justify-center bg-white/10 border border-white/15 text-slate-100 hover:bg-white/20 transition-colors cursor-pointer shrink-0"
            >
              <Bell className="w-4 h-4" aria-hidden="true" />
              {briefingUnreadCount > 0 && (
                <span
                  data-testid="mobile-briefing-unread-badge"
                  className="absolute -top-1 -right-1 min-w-[18px] h-[18px] px-1 rounded-full bg-amber-400 text-[#0B192C] text-[10px] font-extrabold leading-none flex items-center justify-center shadow-sm ring-2 ring-[#0B192C]"
                >
                  {briefingUnreadCount > 9 ? '9+' : briefingUnreadCount}
                </span>
              )}
            </button>

            <button
              type="button"
              onClick={() => void refreshAll()}
              disabled={refreshing}
              title="同步最新行情与持仓估值"
              aria-label="同步最新行情与持仓估值"
              className="h-10 w-10 md:h-8 md:w-8 rounded-lg md:rounded-md flex items-center justify-center bg-white/10 border border-white/15 text-slate-200 hover:bg-white/20 disabled:opacity-50 transition-colors cursor-pointer shrink-0"
            >
              <RefreshCw className={`w-4 h-4 md:w-3.5 md:h-3.5 ${refreshing ? 'animate-spin' : ''}`} aria-hidden="true" />
            </button>

            {/* 移动端 (<768px) 「更多」功能弹出菜单 */}
            <div ref={mobileMenuRef} className="relative md:hidden shrink-0">
              <button
                type="button"
                onClick={() => setMobileMenuOpen((v) => !v)}
                data-testid="btn-mobile-more-menu"
                aria-label="更多功能菜单"
                aria-expanded={mobileMenuOpen}
                className="relative h-10 w-10 rounded-lg flex items-center justify-center bg-white/10 border border-white/15 text-slate-100 hover:bg-white/20 transition-colors cursor-pointer"
              >
                <MoreHorizontal className="w-4 h-4" aria-hidden="true" />
                {overviewError && !overview && (
                  <span className="absolute top-1.5 right-1.5 w-2 h-2 rounded-full bg-red-400" />
                )}
              </button>
              {mobileMenuOpen && (
                <div
                  data-testid="mobile-more-dropdown"
                  className="absolute right-0 mt-1.5 w-56 rounded-xl bg-white text-slate-800 shadow-xl border border-slate-200 py-1.5 z-50 text-xs"
                >
                  {overviewError && !overview && (
                    <button
                      type="button"
                      data-testid="btn-mobile-retry-overview"
                      onClick={() => {
                        setMobileMenuOpen(false);
                        void refreshAll();
                      }}
                      className="w-full min-h-[44px] px-3.5 py-2.5 text-left bg-amber-50 hover:bg-amber-100 flex items-center gap-2 font-semibold text-amber-900 border-b border-amber-200 cursor-pointer"
                    >
                      <AlertTriangle className="w-4 h-4 text-amber-600 shrink-0" aria-hidden="true" />
                      <span>行情总览异常（点击重试）</span>
                    </button>
                  )}
                  <button
                    type="button"
                    data-testid="btn-mobile-sync-daily"
                    disabled={syncingDaily}
                    onClick={() => {
                      setMobileMenuOpen(false);
                      void syncLakehouseDaily();
                    }}
                    className="w-full min-h-[44px] px-3.5 py-2.5 text-left hover:bg-slate-50 flex items-center justify-between gap-2 font-semibold text-slate-900 border-b border-slate-100 disabled:opacity-50 cursor-pointer"
                  >
                    <span className="inline-flex items-center gap-2 min-w-0">
                      <RefreshCw className={`w-3.5 h-3.5 text-blue-600 shrink-0 ${syncingDaily ? 'animate-spin' : ''}`} aria-hidden="true" />
                      <span className="truncate">{syncingDaily ? '盘后日更同步中…' : '盘后日更（净值湖仓）'}</span>
                    </span>
                    {lakehouse?.latest_date && (
                      <span className="text-[10px] font-mono text-slate-400 shrink-0">
                        {lakehouse.latest_date.slice(5)}
                      </span>
                    )}
                  </button>
                  <button
                    type="button"
                    data-testid="btn-mobile-open-briefings"
                    onClick={() => {
                      setMobileMenuOpen(false);
                      openBriefingDrawer();
                    }}
                    className="w-full min-h-[44px] px-3.5 py-2.5 text-left hover:bg-slate-50 flex items-center justify-between font-semibold text-slate-900 border-b border-slate-100 cursor-pointer"
                  >
                    <span className="inline-flex items-center gap-2">
                      <Bell className="w-3.5 h-3.5 text-blue-600" aria-hidden="true" />
                      <span>今日三时段简报</span>
                    </span>
                    {briefingUnreadCount > 0 && (
                      <span className="min-w-[18px] h-[18px] px-1 rounded-full bg-amber-400 text-[#0B192C] text-[10px] font-extrabold inline-flex items-center justify-center">
                        {briefingUnreadCount > 9 ? '9+' : briefingUnreadCount}
                      </span>
                    )}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setMobileMenuOpen(false);
                      openDataCenter('import');
                    }}
                    className="w-full min-h-[44px] px-3.5 py-2.5 text-left hover:bg-slate-50 flex items-center gap-2 font-semibold text-slate-900 cursor-pointer"
                  >
                    <Database className="w-3.5 h-3.5 text-amber-600" aria-hidden="true" />
                    <span>数据与账本（导入/管理）</span>
                  </button>
                  <button
                    type="button"
                    data-testid="btn-mobile-open-settings"
                    onClick={() => {
                      setMobileMenuOpen(false);
                      openDataCenter('settings');
                    }}
                    className="w-full min-h-[44px] px-3.5 py-2.5 text-left hover:bg-slate-50 flex items-center gap-2 text-slate-700 cursor-pointer"
                  >
                    <Settings2 className="w-3.5 h-3.5 text-slate-600" aria-hidden="true" />
                    <span>通知与隐私设置</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setMobileMenuOpen(false);
                      setCommandOpen(true);
                    }}
                    className="w-full min-h-[44px] px-3.5 py-2.5 text-left hover:bg-slate-50 flex items-center gap-2 text-slate-700 cursor-pointer"
                  >
                    <Search className="w-3.5 h-3.5 text-blue-600" aria-hidden="true" />
                    <span>全局检索基金</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setMobileMenuOpen(false);
                      toggleCare();
                    }}
                    className="w-full min-h-[44px] px-3.5 py-2.5 text-left hover:bg-slate-50 flex items-center justify-between text-slate-700 border-t border-slate-100 cursor-pointer"
                  >
                    <span className="inline-flex items-center gap-2">
                      <HeartHandshake className="w-3.5 h-3.5 text-amber-600" aria-hidden="true" />
                      <span>人文陪伴语录</span>
                    </span>
                    <span className="text-[10px] font-semibold text-slate-500">
                      {careEnabled ? '已开启' : '已关闭'}
                    </span>
                  </button>
                </div>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* 第 2 层：桌面端 34px 实盘状态 Ticker 带（移动端隐藏，避免与市场信号卡片重复） */}
      <div className="ticker-bar hidden md:block">
        <div className="max-w-[1480px] mx-auto px-3 sm:px-5 h-8.5 flex items-center justify-between gap-3 overflow-x-auto no-scrollbar text-[11px] tabular-nums whitespace-nowrap">
          <div className="flex items-center gap-3 shrink-0">
            {overviewError && !overview ? (
              <button
                type="button"
                onClick={() => void refreshAll()}
                className="inline-flex items-center gap-1.5 font-semibold text-amber-800 hover:text-red-700 cursor-pointer"
                title={overviewError}
              >
                <span className="w-1.5 h-1.5 rounded-full bg-amber-500" />
                <span>行情总览异常（点击重试）</span>
              </button>
            ) : (() => {
              const isDegradedVerdict = verdict?.degraded === true || verdict?.regime === 'DEGRADED';
              const freshness = overview?.data_freshness;
              const degradedReasonsText = (verdict?.degraded_reasons || []).join('；');
              const freshnessHint = freshness
                ? `滞后 ${freshness.lag_trade_days ?? 0} 交易日` +
                  (freshness.lakehouse_coverage_pct !== null && freshness.lakehouse_coverage_pct !== undefined
                    ? ` · 湖仓覆盖 ${Number(freshness.lakehouse_coverage_pct).toFixed(1)}%`
                    : '')
                : '';
              const verdictTitle = [
                verdict?.detail_explanation || '点击查看宏观十维量化投票与市场全景',
                degradedReasonsText ? `降级原因：${degradedReasonsText}` : '',
                freshnessHint,
              ]
                .filter(Boolean)
                .join('\n');
              return (
              <button
                type="button"
                onClick={() => setActiveTab('market')}
                className="inline-flex items-center gap-1.5 font-semibold text-slate-800 hover:text-blue-700 cursor-pointer"
                title={verdictTitle}
              >
                <span className={`w-1.5 h-1.5 rounded-full ${isDegradedVerdict ? 'bg-amber-500' : 'bg-blue-600'}`} />
                <span>{verdict?.short_label || '大势研判中'}</span>
                {verdict?.action_tag && (
                  <span
                    className={`px-1.5 py-0.2 rounded text-[10px] font-semibold border ${
                      isDegradedVerdict
                        ? 'bg-amber-50 border-amber-300 text-amber-800'
                        : 'bg-slate-100 border-slate-200 text-slate-700'
                    }`}
                  >
                    {verdict.action_tag}
                  </span>
                )}
              </button>
              );
            })()}

            <span className="text-slate-200">|</span>

            {tickerIndices.map(({ key, name }) => {
              const q = indices[key];
              const chg = q?.change_pct ?? null;
              const up = chg !== null && chg >= 0;
              return (
                <span key={key} className="inline-flex items-center gap-1.5 text-slate-600">
                  <span className="font-medium text-slate-700">{q?.name || name}</span>
                  <span className="font-mono text-slate-900 font-semibold">
                    {q?.point ? Number(q.point).toLocaleString('zh-CN', { maximumFractionDigits: 1 }) : '--'}
                  </span>
                  <span className={`font-mono font-bold ${chg === null ? 'text-slate-400' : up ? 'text-red-600' : 'text-emerald-600'}`}>
                    {chg === null ? '--' : `${up ? '+' : ''}${Number(chg).toFixed(2)}%`}
                  </span>
                </span>
              );
            })}
          </div>

          <div className="flex items-center gap-2.5 shrink-0 text-slate-500">
            <span className="hidden sm:inline">
              真净值湖仓 <strong className="text-slate-800">{lakehouse?.elite_fund_count ?? '--'}</strong> 只
              {lakehouse?.latest_date ? ` · 截至 ${lakehouse.latest_date}` : ''}
            </span>
            <button
              type="button"
              onClick={() => void syncLakehouseDaily()}
              disabled={syncingDaily}
              title="优先同步 GitHub Actions 每日校验数据包 (data-latest)，不可达时自动无感回退至本机东财增量日更"
              className="px-2 py-0.5 rounded bg-slate-100 hover:bg-blue-50 hover:text-blue-700 border border-slate-200 text-[10px] font-semibold text-slate-700 inline-flex items-center gap-1 cursor-pointer disabled:opacity-50"
            >
              <RefreshCw className={`w-2.5 h-2.5 ${syncingDaily ? 'animate-spin text-blue-600' : ''}`} />
              <span>{syncingDaily ? '日更中' : '盘后日更'}</span>
            </button>
          </div>
        </div>
      </div>
    </header>
  );
}
