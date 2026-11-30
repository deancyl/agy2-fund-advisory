import { Activity, ClipboardCheck, FlaskConical, PieChart } from 'lucide-react';
import { useWorkbench, type MainTab } from '../context/WorkbenchContext';
import { triggerNativeHaptic } from '../utils/androidNative';

const MOBILE_TABS: Array<{ id: MainTab; label: string; icon: typeof Activity }> = [
  { id: 'market', label: '市场信号', icon: Activity },
  { id: 'holdings', label: '持仓风控', icon: PieChart },
  { id: 'rebalance', label: '调仓执行', icon: ClipboardCheck },
  { id: 'quant_lab', label: '量化方案', icon: FlaskConical },
];

/**
 * Android / 移动端专属拇指热区底部导航栏（仅 <1024px 展示）：
 * 严格满足 >= 48dp 触控高度与 env(safe-area-inset-bottom) 全面屏手势区适配，
 * 命名与桌面端 100% 统一为「市场信号 / 持仓风控 / 调仓执行 / 量化方案」。
 */
export function MobileBottomNav() {
  const { activeTab, setActiveTab } = useWorkbench();

  return (
    <nav
      data-testid="mobile-bottom-nav"
      aria-label="移动端底部主导航"
      className="lg:hidden fixed bottom-0 inset-x-0 z-30 bg-white/95 backdrop-blur-md border-t border-slate-200/90 shadow-[0_-4px_16px_rgba(10,22,40,0.06)] safe-bottom-bar"
    >
      <div className="grid grid-cols-4 gap-1 px-2 pt-1">
        {MOBILE_TABS.map(({ id, label, icon: Icon }) => {
          const active = activeTab === id;
          return (
            <button
              key={id}
              type="button"
              onClick={() => {
                triggerNativeHaptic('tap');
                setActiveTab(id);
              }}
              aria-current={active ? 'page' : undefined}
              className={`min-h-[50px] py-1.5 rounded-lg flex flex-col items-center justify-center gap-0.5 transition-colors cursor-pointer ${
                active
                  ? 'text-[#0B192C] bg-blue-50/90 font-bold'
                  : 'text-slate-500 hover:text-slate-800 font-medium'
              }`}
            >
              <Icon
                className={`w-4.5 h-4.5 ${active ? 'text-blue-700' : 'text-slate-400'}`}
                aria-hidden="true"
              />
              <span className="text-[11px] leading-tight whitespace-nowrap">{label}</span>
            </button>
          );
        })}
      </div>
    </nav>
  );
}
