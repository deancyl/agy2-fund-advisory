# -*- coding: utf-8 -*-
"""v2.8.5 移动端专属 (<768px) 布局、触控目标、安全区与卡片化回归测试。"""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent.parent
WEB_SRC = ROOT / "web" / "src"


def _read(rel: str) -> str:
    return (WEB_SRC / rel).read_text(encoding="utf-8")


def test_mobile_safe_area_and_scroll_padding_invariants():
    css = _read("index.css")
    app = _read("App.tsx")
    drawer = _read("components/BriefingDrawer.tsx")
    dc = _read("components/DataCenterModal.tsx")
    qa = _read("components/QuickAddHoldingModal.tsx")

    assert "scroll-padding-bottom: calc(5.25rem + env(safe-area-inset-bottom, 0px))" in css
    assert "dialog.mobile-bottom-sheet:modal" in css
    assert "pb-[calc(5.25rem+env(safe-area-inset-bottom,0px))]" in app
    assert "bottom-[calc(5rem+env(safe-area-inset-bottom,0px))]" in app
    assert "env(safe-area-inset-top,0px)" in drawer
    assert "env(safe-area-inset-bottom,0px)" in drawer
    assert "mobile-bottom-sheet" in dc
    assert "env(safe-area-inset-bottom,0px)" in dc
    assert "mobile-bottom-sheet" in qa
    assert "env(safe-area-inset-bottom,0px)" in qa


def test_no_broken_2x2_grid_divide_y_in_kpi_cards():
    pattern = re.compile(r"grid-cols-2\b[^>]*\bdivide-y\b")
    for rel in [
        "pages/HoldingsPage.tsx",
        "pages/QuantLabPage.tsx",
        "components/DataCenterModal.tsx",
        "components/CashflowModal.tsx",
        "components/charts/ExtremeCyclePanel.tsx",
        "components/charts/ScenarioBacktestPanel.tsx",
    ]:
        text = _read(rel)
        assert not pattern.search(text), f"{rel} 仍存在 grid-cols-2 + divide-y 错位分割线"


def test_topbar_mobile_entries_and_numeric_unread_badge():
    topbar = _read("components/TopBar.tsx")
    assert 'data-testid="btn-mobile-top-briefings"' in topbar
    assert 'data-testid="mobile-briefing-unread-badge"' in topbar
    assert 'data-testid="btn-mobile-sync-daily"' in topbar
    assert 'data-testid="btn-mobile-retry-overview"' in topbar
    assert 'data-testid="btn-mobile-open-settings"' in topbar


def test_datacenter_settings_split_and_legacy_1425_switch_removed():
    ctx = _read("context/WorkbenchContext.tsx")
    dc = _read("components/DataCenterModal.tsx")
    assert "'settings'" in ctx
    assert 'data-testid={`dc-tab-${t.id}`}' in dc
    assert "id: 'settings'" in dc
    assert "setNativeCutoffReminder" not in dc
    assert "getNativeCutoffReminder" not in dc
    assert "grid-cols-5 md:flex" in dc


def test_mobile_compact_cards_for_wide_tables_and_touch_targets():
    market = _read("pages/MarketSignalPage.tsx")
    holdings = _read("pages/HoldingsPage.tsx")
    rebalance = _read("pages/RebalancePage.tsx")
    banner = _read("components/ProactiveBriefingBanner.tsx")

    assert 'data-testid="etf-premium-mobile-cards"' in market
    assert "overflow-x-auto" in market
    assert 'data-testid="reconcile-mobile-cards"' in holdings
    assert 'data-testid="forward-audit-mobile-cards"' in holdings
    assert 'data-testid="dca-mobile-cards"' in rebalance
    assert "min-h-[40px]" in banner
