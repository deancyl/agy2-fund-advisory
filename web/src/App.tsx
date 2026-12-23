import { Suspense, lazy, useEffect, useState } from 'react';
import { WorkbenchProvider, useWorkbench, type MainTab } from './context/WorkbenchContext';
import { TopBar } from './components/TopBar';
import { QuantLabPage } from './pages/QuantLabPage';
import { FundInspectorDrawer } from './components/FundInspectorDrawer';
import { BriefingDrawer } from './components/BriefingDrawer';
import { ProactiveBriefingBanner } from './components/ProactiveBriefingBanner';
import { CommandPalette } from './components/CommandPalette';
import { ConfirmDialog } from './components/ConfirmDialog';
import { MobileBottomNav } from './components/MobileBottomNav';
import { HumanisticQuote } from './components/HumanisticQuote';

const MarketSignalPage = lazy(() =>
  import('./pages/MarketSignalPage').then((m) => ({ default: m.MarketSignalPage })),
);
const HoldingsPage = lazy(() =>
  import('./pages/HoldingsPage').then((m) => ({ default: m.HoldingsPage })),
);
const RebalancePage = lazy(() =>
  import('./pages/RebalancePage').then((m) => ({ default: m.RebalancePage })),
);
const FundDetailPage = lazy(() =>
  import('./pages/FundDetailPage').then((m) => ({ default: m.FundDetailPage })),
);
const DataCenterModal = lazy(() =>
  import('./components/DataCenterModal').then((m) => ({ default: m.DataCenterModal })),
);

function LazyPanelFallback() {
  return (
    <div className="py-16 text-center text-xs text-slate-400 animate-pulse">
      模块加载中…
    </div>
  );
}

function WorkbenchShell() {
  const {
    activeTab,
    setActiveTab,
    mobileDefaultTab,
    fullDetailFundCode,
    closeFullDetail,
    inspectorFundCode,
    closeInspector,
    dataCenterTab,
    closeDataCenter,
    commandOpen,
    setCommandOpen,
    briefingOpen,
    closeBriefingDrawer,
    confirmModal,
    closeConfirm,
    toasts,
    undoSnapshot,
  } = useWorkbench();

  // Android 原生返回手势/物理返回键桥接：优先关闭弹窗/抽屉/详情页，其次回退到手机默认首页，最后由系统提示“再按一次退出”
  useEffect(() => {
    const w = window as unknown as { __AGY2_HANDLE_BACK__?: () => boolean };
    w.__AGY2_HANDLE_BACK__ = () => {
      if (confirmModal) {
        closeConfirm();
        return true;
      }
      if (commandOpen) {
        setCommandOpen(false);
        return true;
      }
      if (briefingOpen) {
        closeBriefingDrawer();
        return true;
      }
      if (dataCenterTab) {
        closeDataCenter();
        return true;
      }
      if (inspectorFundCode) {
        closeInspector();
        return true;
      }
      if (fullDetailFundCode) {
        closeFullDetail();
        return true;
      }
      if (activeTab !== mobileDefaultTab) {
        setActiveTab(mobileDefaultTab);
        return true;
      }
      return false;
    };
    return () => {
      delete w.__AGY2_HANDLE_BACK__;
    };
  }, [
    confirmModal,
    closeConfirm,
    commandOpen,
    setCommandOpen,
    briefingOpen,
    closeBriefingDrawer,
    dataCenterTab,
    closeDataCenter,
    inspectorFundCode,
    closeInspector,
    fullDetailFundCode,
    closeFullDetail,
    activeTab,
    mobileDefaultTab,
    setActiveTab,
  ]);

  // 懒加载 + 保活：首次进入某个工作区后保持挂载，切 Tab 零重载、后台求解零中断
  const [visited, setVisited] = useState<Record<MainTab, boolean>>(() => ({
    quant_lab: activeTab === 'quant_lab',
    market: activeTab === 'market',
    holdings: activeTab === 'holdings',
    rebalance: activeTab === 'rebalance',
  }));

  useEffect(() => {
    setVisited((prev) => (prev[activeTab] ? prev : { ...prev, [activeTab]: true }));
    // 切换可见面板后通知 ECharts 重算容器尺寸，避免从 hidden 恢复时坍缩
    const t = setTimeout(() => window.dispatchEvent(new Event('resize')), 40);
    return () => clearTimeout(t);
  }, [activeTab]);

  return (
    <div className="min-h-screen flex flex-col bg-[#F4F7FB]">
      <TopBar />

      <main className="flex-1 max-w-[1480px] w-full mx-auto px-3 sm:px-5 py-3.5 sm:py-5 pb-[calc(5.25rem+env(safe-area-inset-bottom,0px))] lg:pb-5">
        <ProactiveBriefingBanner />
        <Suspense fallback={<LazyPanelFallback />}>
          {fullDetailFundCode ? (
            <FundDetailPage fundCode={fullDetailFundCode} onBack={closeFullDetail} />
          ) : (
            <>
              {visited.quant_lab && (
                <div className={activeTab === 'quant_lab' ? '' : 'hidden'}>
                  <QuantLabPage />
                </div>
              )}
              {visited.market && (
                <div className={activeTab === 'market' ? '' : 'hidden'}>
                  <MarketSignalPage />
                </div>
              )}
              {visited.holdings && (
                <div className={activeTab === 'holdings' ? '' : 'hidden'}>
                  <HoldingsPage />
                </div>
              )}
              {visited.rebalance && (
                <div className={activeTab === 'rebalance' ? '' : 'hidden'}>
                  <RebalancePage />
                </div>
              )}
            </>
          )}
        </Suspense>
      </main>

      <footer className="border-t border-slate-200 bg-white py-3 px-3 pb-[calc(5.5rem+env(safe-area-inset-bottom,0px))] lg:pb-3 text-center text-[11px] text-slate-400 space-y-1">
        <div>AGY2 智投 · 机构级纯本地量化投研与调仓参考工作台（不连接任何券商交易接口，数据仅存于本机）</div>
        <HumanisticQuote context="loading" compact allowRefresh />
      </footer>

      <MobileBottomNav />
      <FundInspectorDrawer />
      <BriefingDrawer />
      {dataCenterTab && (
        <Suspense fallback={null}>
          <DataCenterModal />
        </Suspense>
      )}
      <CommandPalette />
      <ConfirmDialog config={confirmModal} onClose={closeConfirm} />

      {/* 栈式 Toast（移动端自动抬升避开底部导航栏） */}
      {toasts.length > 0 && (
        <div
          role="status"
          aria-live="polite"
          className="fixed bottom-[calc(5rem+env(safe-area-inset-bottom,0px))] lg:bottom-4 left-1/2 -translate-x-1/2 z-50 flex flex-col items-center gap-2 w-[calc(100vw-1.5rem)] sm:w-auto max-w-md pointer-events-none"
        >
          {toasts.map((t) => (
            <div
              key={t.id}
              className={`pointer-events-auto flex items-center gap-2.5 px-3.5 py-2.5 rounded-lg text-xs font-medium shadow-xl border fade-in ${
                t.tone === 'error'
                  ? 'bg-red-700 text-white border-red-800'
                  : t.tone === 'warning'
                  ? 'bg-amber-900 text-amber-50 border-amber-700'
                  : 'bg-[#0A1628] text-white border-slate-700'
              }`}
            >
              <span className="leading-snug">{t.text}</span>
              {t.undoSnapshotId && (
                <button
                  type="button"
                  onClick={() => void undoSnapshot(t.undoSnapshotId!, t.id)}
                  data-testid="btn-toast-undo"
                  className="shrink-0 min-h-[36px] md:min-h-0 px-3 md:px-2.5 py-1.5 md:py-1 rounded-md text-[11px] font-semibold bg-amber-400 text-[#0A1628] hover:bg-amber-300 transition-colors cursor-pointer"
                >
                  撤销
                </button>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function App() {
  return (
    <WorkbenchProvider>
      <WorkbenchShell />
    </WorkbenchProvider>
  );
}

export default App;
