"""
AGY2 v2.8.8 Regression & Anti-Redline Gate:
1. Static AST/regex redline gate across AGY2_FundAdvisory/*.py:
   - Zero look-ahead `shift(-...)` calls
   - Zero unbounded `.bfill()` calls (any `.bfill(...)` must explicitly specify `limit=N` with N <= 5)
2. Reinvested dividend-adjusted NAV & outer-method purchase fee deduction in `fund_detail_service.py`
3. Frontend honest Y-axis utility (`web/src/utils/honestAxis.ts`) wired into all 4 chart components
"""

from pathlib import Path
import re
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
PKG_DIR = ROOT / "AGY2_FundAdvisory"
if str(PKG_DIR) not in sys.path:
    sys.path.insert(0, str(PKG_DIR))


def test_static_zero_lookahead_shift_and_zero_unbounded_bfill():
    """Enforce zero shift(-...) and zero unbounded .bfill() across production Python modules."""
    shift_neg_re = re.compile(r"\.shift\(\s*-")
    bfill_call_re = re.compile(r"\.bfill\(([^)]*)\)")
    limit_re = re.compile(r"limit\s*=\s*(\d+)")

    violations = []
    for py_file in sorted(PKG_DIR.glob("*.py")):
        text = py_file.read_text(encoding="utf-8", errors="ignore")
        for lineno, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if shift_neg_re.search(line):
                violations.append(f"{py_file.name}:{lineno}: forbidden shift(-...): {stripped}")
            for m in bfill_call_re.finditer(line):
                args = m.group(1).strip()
                lm = limit_re.search(args)
                if not lm or int(lm.group(1)) > 5:
                    violations.append(
                        f"{py_file.name}:{lineno}: unbounded/oversized .bfill({args}): {stripped}"
                    )

    assert not violations, "Quant look-ahead / bfill redline violations:\n" + "\n".join(violations)


def test_reinvested_adj_nav_handles_large_dividend_split_honestly():
    """Verify _build_reinvested_adj_navs preserves positive compound return through -20% ex-dividend drop."""
    from fund_detail_service import _build_reinvested_adj_navs, compute_dca_simulation

    # 260 trading days (~1 year): daily true return +0.05% every day, with a -20% ex-dividend unit NAV drop at day 130
    n = 260
    dates = [f"2025-{(i // 22) + 1:02d}-{(i % 22) + 1:02d}" for i in range(n)]
    unit_navs = []
    ac_navs = []
    day_rets = []
    u = 1.0
    div_cum = 0.0
    for i in range(n):
        r = 0.05  # +0.05% per trading day
        u = u * (1.0 + r / 100.0)
        if i == 130:
            # Big 20% dividend payout: unit NAV drops 20%, cum dividend increases
            div = u * 0.20
            u -= div
            div_cum += div
        unit_navs.append(round(u, 4))
        ac_navs.append(round(u + div_cum, 4))
        day_rets.append(r)

    adj_navs = _build_reinvested_adj_navs(unit_navs, ac_navs, day_rets)
    assert len(adj_navs) == n
    # Unit NAV ended below start due to 20% cash dividend payout, while true reinvested NAV rose ~13.8%
    assert unit_navs[-1] < unit_navs[0]
    assert adj_navs[-1] > adj_navs[0] * 1.12

    dca_rows = compute_dca_simulation(dates, adj_navs, monthly_amount=1000.0, purchase_fee_rate=0.0012)
    assert dca_rows, "Expected at least 1y DCA simulation row"
    r1 = dca_rows[0]
    assert r1["return_pct"] > 4.0, f"Expected positive DCA return on reinvested NAV, got {r1}"
    assert r1["nav_basis"] == "reinvested_adj_nav"


def test_dca_simulation_deducts_purchase_fee_never_rebates():
    """Verify outer-method purchase fee strictly reduces final value and matches formula."""
    from fund_detail_service import _resolve_purchase_fee_rate, compute_dca_simulation

    assert _resolve_purchase_fee_rate("华夏科创50ETF联接C", "0.00%", "联接基金") == 0.0
    assert _resolve_purchase_fee_rate("易方达天天理财货币A", "0.00%", "货币型") == 0.0
    assert _resolve_purchase_fee_rate("南方标普中国A股大盘红利低波50ETF联接A", "0.12%", "指数型") == pytest.approx(0.0012)
    assert _resolve_purchase_fee_rate("易方达沪深300ETF联接A", "--", "指数型") == pytest.approx(0.0012)

    n = 260
    dates = [f"2025-{(i // 22) + 1:02d}-{(i % 22) + 1:02d}" for i in range(n)]
    navs = [1.0 + 0.0004 * i for i in range(n)]

    zero_fee = compute_dca_simulation(dates, navs, monthly_amount=1000.0, purchase_fee_rate=0.0)[0]
    with_fee = compute_dca_simulation(dates, navs, monthly_amount=1000.0, purchase_fee_rate=0.0015)[0]

    assert with_fee["final_value"] < zero_fee["final_value"]
    assert with_fee["fee_rate_pct"] == pytest.approx(0.15)
    expected_fees = round(with_fee["periods"] * (1000.0 - 1000.0 / 1.0015), 2)
    assert with_fee["total_fees"] == pytest.approx(expected_fees, abs=0.05)


def test_frontend_honest_axis_utility_wired_in_all_chart_views():
    """Verify honestAxis.ts exists and is wired into all 4 NAV/return chart components."""
    util_p = ROOT / "web" / "src" / "utils" / "honestAxis.ts"
    assert util_p.exists()
    util_txt = util_p.read_text(encoding="utf-8")
    assert "computeHonestYAxis" in util_txt
    assert "isSpanClamped" in util_txt

    targets = [
        ROOT / "web" / "src" / "components" / "charts" / "BacktestCharts.tsx",
        ROOT / "web" / "src" / "components" / "charts" / "ScenarioBacktestPanel.tsx",
        ROOT / "web" / "src" / "pages" / "FundDetailPage.tsx",
        ROOT / "web" / "src" / "components" / "FundInspectorDrawer.tsx",
    ]
    for p in targets:
        txt = p.read_text(encoding="utf-8")
        assert "computeHonestYAxis" in txt, f"Missing computeHonestYAxis in {p.name}"
