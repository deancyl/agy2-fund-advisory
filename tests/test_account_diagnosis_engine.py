# -*- coding: utf-8 -*-
"""
脱离 LLM 的分账户/总账户精准量化诊断与双语域劝诫回归测试套件（纯合成隔离数据，零私有账本引用）。
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import numpy as np
import pandas as pd
import pytest

_ROOT = Path(__file__).resolve().parent.parent
_PKG = _ROOT / "AGY2_FundAdvisory"
for _p in (str(_PKG), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from portfolio_optimizer import calculate_portfolio_risk_contributions
from consolidated_service import (
    build_consolidated_portfolio_summary,
    build_household_context,
)
from account_diagnosis_engine import build_account_diagnosis
from rebalance_narrative import build_rebalance_advisory_narrative


class _MockLedgerManager:
    """纯内存只读多账本测试桩（绝不触碰任何真实账本或磁盘）。"""

    def __init__(self, metas: List[Dict[str, Any]], pms: Dict[str, Any], populate_cache: bool = True):
        self._metas = metas
        self._pms = pms
        self._pm_cache = dict(pms) if populate_cache else {}

    def list_ledgers(self) -> List[Dict[str, Any]]:
        return list(self._metas)

    def get_pm(self, lid: str) -> Any:
        return self._pms[lid]


def _make_holding(
    code: str,
    name: str,
    mv: float,
    cost: float,
    share_class: str = "A",
    holding_days: float = 30.0,
) -> SimpleNamespace:
    pnl = round(mv - cost, 2)
    pnl_pct = round((pnl / cost) * 100.0, 2) if cost > 0 else 0.0
    return SimpleNamespace(
        fund_code=code,
        fund_name=name,
        market_value=mv,
        shares=round(mv / 1.0, 4),
        cost_price=1.0,
        cost_basis=cost,
        floating_pnl=pnl,
        floating_pnl_pct=pnl_pct,
        share_class=share_class,
        holding_days=holding_days,
    )


def test_pcr_hybrid_covariance_pure_bond_not_misclassified_and_edge_branches():
    """验证混合协方差：纯债绝不被误判为 18% 权益，部分缺失不整体退化，空权重/0方差早退字段完整。"""
    # 1. 纯债 + 权益无 returns_df，验证纯债 006668 / 016717 波动率远低于权益，不会得到 ~50% PCR
    res_bond_eq = calculate_portfolio_risk_contributions(
        {"006668": 0.50, "011612": 0.50},
        asset_classes={"006668": "纯债固收", "011612": "科技成长进攻"},
    )
    assert abs(sum(res_bond_eq["pcr"].values()) - 100.0) < 1e-4
    assert res_bond_eq["pcr"]["006668"] < 10.0, f"纯债 PCR 过高: {res_bond_eq['pcr']}"
    assert res_bond_eq["pcr"]["011612"] > 90.0
    assert res_bond_eq["cov_coverage_pct"] == 0.0
    assert res_bond_eq["is_fallback"] is True
    assert res_bond_eq["diversification_ratio"] >= 1.0
    assert res_bond_eq["effective_n"] == 2.0
    assert res_bond_eq["vol_drag_annual_pct"] >= 0.0

    # 2. 部分基金有实测日收益 (>= 5 天)，部分缺失（含全 NaN / 0 方差），验证混合协方差与覆盖率
    rng = np.random.default_rng(42)
    dates = pd.date_range("2026-01-01", periods=30, freq="B")
    ret_df = pd.DataFrame(
        {
            "110020": rng.normal(0.0005, 0.012, size=30),
            "006668": np.zeros(30),  # 0 方差视为缺失走先验
            "016717": [np.nan] * 30,  # 全 NaN 视为缺失走先验
        },
        index=dates,
    )
    res_hybrid = calculate_portfolio_risk_contributions(
        {"110020": 0.60, "006668": 0.25, "016717": 0.15},
        returns_df=ret_df,
        asset_classes={"110020": "核心蓝筹", "006668": "纯债固收", "016717": "纯债固收"},
    )
    assert abs(sum(res_hybrid["pcr"].values()) - 100.0) < 1e-4
    assert abs(res_hybrid["cov_coverage_pct"] - 60.0) < 0.1
    assert res_hybrid["is_fallback"] is True
    assert res_hybrid["pcr"]["110020"] > 85.0
    assert res_hybrid["portfolio_vol_annual"] > 0.0

    # 3. 空权重早退分支契约完整
    res_empty = calculate_portfolio_risk_contributions({})
    for k in ("cov_coverage_pct", "is_fallback", "diversification_ratio", "effective_n", "vol_drag_annual_pct"):
        assert k in res_empty


def test_objective_profile_clustering_and_name_reality_mismatch():
    """名为「稳健」却重仓高波科技权益时，必须触发名实背离告警与 L2 冲突。"""
    holdings = {
        "011612": _make_holding("011612", "合成半导体科技A", 70000.0, 68000.0),
        "001618": _make_holding("001618", "合成人工智能算力A", 20000.0, 19000.0),
        "006668": _make_holding("006668", "合成纯债A", 10000.0, 10000.0),
    }
    diag = build_account_diagnosis(
        scope="sub_account",
        ledger_id="synth_stable_mismatch",
        ledger_name="家庭稳健养老底仓",
        holdings=holdings,
        available_cash=0.0,
        macro_snapshot={"metrics": {"cn_yield_10y": 1.85, "us_yield_10y": 4.20, "pmi": 50.4}},
        as_of_date="2026-12-29",
    )
    assert diag["profile"]["objective_role"] in ("主题博弈", "成长卫星")
    assert diag["profile"]["name_reality_mismatch"] is True
    assert "稳健防守" in diag["profile"]["mismatch_explanation"]
    assert any(c["code"] == "L2_NAME_REALITY_MISMATCH" for c in diag["top_conflicts"])


def test_all_eight_behavioral_states_and_conflict_priority_arbitration():
    """逐一验证 8 大行为金融学状态机触发 + 冲突仲裁 L1 压过 L4 且最多 2 条。"""
    macro_ok = {"metrics": {"cn_yield_10y": 1.90, "us_yield_10y": 4.10, "erp_pct": 5.2}}

    # 1. loss_aversion_panic (深亏 <= -8%) -> 自动主推 empathic
    d_panic = build_account_diagnosis(
        scope="sub_account",
        ledger_id="s1",
        ledger_name="成长仓",
        holdings={"110020": _make_holding("110020", "合成沪深300A", 88000.0, 100000.0)},
        macro_snapshot=macro_ok,
        as_of_date="2026-12-29",
    )
    assert d_panic["behavioral_diagnosis"]["primary_state"] == "loss_aversion_panic"
    assert d_panic["behavioral_diagnosis"]["recommended_tone"] == "empathic"

    # 2. myopic_loss_aversion (未满7天筹码) -> 自动主推 empathic + L1 冲突排第1
    d_myopic = build_account_diagnosis(
        scope="sub_account",
        ledger_id="s2",
        ledger_name="均衡仓",
        holdings={"110020": _make_holding("110020", "合成沪深300A", 50000.0, 50000.0, holding_days=3.0)},
        holding_age_advisory={"under_7d_count": 1},
        consolidated_summary={"ac_dual_pairs": [{"base_name": "X"}], "ac_dual_annual_fee_waste_yuan": 40.0, "duplicate_funds": [{"fund_code": "110020"}]},
        macro_snapshot=macro_ok,
        as_of_date="2026-12-29",
    )
    assert d_myopic["behavioral_diagnosis"]["primary_state"] == "myopic_loss_aversion"
    assert d_myopic["behavioral_diagnosis"]["recommended_tone"] == "empathic"
    assert len(d_myopic["top_conflicts"]) <= 2
    assert d_myopic["top_conflicts"][0]["priority"] == 1
    assert d_myopic["top_conflicts"][0]["code"] == "L1_UNDER_7D_PENALTY"

    # 3. disposition_effect (大盈 + 大亏并存) -> rational
    d_disp = build_account_diagnosis(
        scope="sub_account",
        ledger_id="s3",
        ledger_name="核心仓",
        holdings={
            "110020": _make_holding("110020", "合成蓝筹A", 60000.0, 48000.0),  # +25%
            "000478": _make_holding("000478", "合成中证500A", 44000.0, 50000.0),  # -12%
        },
        macro_snapshot=macro_ok,
        as_of_date="2026-12-29",
    )
    assert d_disp["behavioral_diagnosis"]["primary_state"] == "disposition_effect"
    assert d_disp["behavioral_diagnosis"]["recommended_tone"] == "rational"

    # 4. fomo_overconfidence (浮盈 >= 18%) -> rational
    d_fomo = build_account_diagnosis(
        scope="sub_account",
        ledger_id="s4",
        ledger_name="进攻仓",
        holdings={"011612": _make_holding("011612", "合成科技成长A", 125000.0, 100000.0)},
        macro_snapshot=macro_ok,
        as_of_date="2026-12-29",
    )
    assert d_fomo["behavioral_diagnosis"]["primary_state"] == "fomo_overconfidence"
    assert d_fomo["behavioral_diagnosis"]["recommended_tone"] == "rational"

    # 5. qdii_timezone_anxiety (海外 >= 40%) -> empathic
    d_qdii = build_account_diagnosis(
        scope="sub_account",
        ledger_id="s5",
        ledger_name="海外专户",
        holdings={
            "050025": _make_holding("050025", "合成标普500QDII", 60000.0, 58000.0),
            "006668": _make_holding("006668", "合成纯债A", 40000.0, 39500.0),
        },
        macro_snapshot=macro_ok,
        as_of_date="2026-12-29",
    )
    assert d_qdii["behavioral_diagnosis"]["primary_state"] == "qdii_timezone_anxiety"
    assert d_qdii["behavioral_diagnosis"]["recommended_tone"] == "empathic"

    # 6. mental_accounting_silo (A+C 双持) -> rational
    d_silo = build_account_diagnosis(
        scope="consolidated",
        ledger_id="consolidated",
        consolidated_summary={
            "ledger_count": 2,
            "holdings": [
                {"fund_code": "110020", "fund_name": "合成宽基A", "market_value": 50000.0, "cost_basis": 49000.0, "floating_pnl": 1000.0, "asset_class": "核心蓝筹"},
                {"fund_code": "006668", "fund_name": "合成纯债A", "market_value": 50000.0, "cost_basis": 49500.0, "floating_pnl": 500.0, "asset_class": "纯债固收"},
            ],
            "total_available_cash": 5000.0,
            "total_in_transit_cash": 0.0,
            "duplicate_funds": [],
            "ac_dual_pairs": [{"base_name": "合成宽基", "annual_fee_waste_yuan": 80.0}],
            "ac_dual_annual_fee_waste_yuan": 80.0,
            "ac_dual_fee_estimated": True,
        },
        macro_snapshot=macro_ok,
        as_of_date="2026-12-29",
    )
    assert d_silo["behavioral_diagnosis"]["primary_state"] == "mental_accounting_silo"
    assert d_silo["behavioral_diagnosis"]["recommended_tone"] == "rational"

    # 7. pseudo_diversification (4+ 同质权益基 DR 低) -> rational
    d_pseudo = build_account_diagnosis(
        scope="sub_account",
        ledger_id="s7",
        ledger_name="综合仓",
        holdings={
            "110020": _make_holding("110020", "合成沪深300A", 25000.0, 24500.0),
            "000311": _make_holding("000311", "合成大盘蓝筹A", 25000.0, 24500.0),
            "000478": _make_holding("000478", "合成中证500A", 25000.0, 24500.0),
            "001071": _make_holding("001071", "合成主动权益A", 25000.0, 24500.0),
        },
        macro_snapshot=macro_ok,
        as_of_date="2026-12-29",
    )
    assert d_pseudo["behavioral_diagnosis"]["primary_state"] == "pseudo_diversification"
    assert d_pseudo["behavioral_diagnosis"]["recommended_tone"] == "rational"

    # 8. cash_drag_paralysis (现金 >= 45%) -> rational
    d_cash = build_account_diagnosis(
        scope="sub_account",
        ledger_id="s8",
        ledger_name="综合仓",
        holdings={
            "110020": _make_holding("110020", "合成沪深300A", 20000.0, 19800.0),
            "006668": _make_holding("006668", "合成纯债A", 20000.0, 19900.0),
        },
        available_cash=60000.0,
        macro_snapshot=macro_ok,
        as_of_date="2026-12-29",
    )
    assert d_cash["behavioral_diagnosis"]["primary_state"] == "cash_drag_paralysis"
    assert d_cash["behavioral_diagnosis"]["recommended_tone"] == "rational"


def test_dual_tone_personal_anchors_and_daily_deterministic_hash():
    """验证 rational & empathic 双语域文本均含个人真实数据锚点且当日哈希稳定。"""
    holdings = {
        "110020": _make_holding("110020", "合成沪深300A", 42000.0, 50000.0),
        "006668": _make_holding("006668", "合成纯债A", 18000.0, 18000.0),
    }
    hh_ctx = {
        "available": True,
        "account_share_of_total_pct": 22.5,
        "household_defense_pad_pct": 48.0,
        "household_equity_pct": 52.0,
        "cross_layer_note": "卫星仓位测试上下文",
    }
    d1 = build_account_diagnosis(
        scope="sub_account",
        ledger_id="ledger_anchor_1",
        ledger_name="成长卫星户",
        holdings=holdings,
        household_context=hh_ctx,
        as_of_date="2026-12-29",
    )
    d2 = build_account_diagnosis(
        scope="sub_account",
        ledger_id="ledger_anchor_1",
        ledger_name="成长卫星户",
        holdings=holdings,
        household_context=hh_ctx,
        as_of_date="2026-12-29",
    )
    assert d1["behavioral_diagnosis"]["care_variants"] == d2["behavioral_diagnosis"]["care_variants"]
    rat = d1["behavioral_diagnosis"]["care_variants"]["rational"]
    emp = d1["behavioral_diagnosis"]["care_variants"]["empathic"]
    assert rat["full_text"] != emp["full_text"]
    assert "{" not in rat["full_text"] and "{" not in emp["full_text"]
    assert "48.0" in emp["full_text"] or "22.5" in emp["full_text"]
    assert len(d1["six_pillars"]) == 6


def test_consolidated_service_and_household_context_filters_non_live():
    """验证跨户重复/A+C年化白交费估算、过滤 sandbox/demo/test 及 household_context 跨层联动。"""
    pm_core = SimpleNamespace(
        holdings={
            "110020": _make_holding("110020", "合成沪深300A", 60000.0, 55000.0, share_class="A"),
            "006668": _make_holding("006668", "合成纯债A", 40000.0, 39000.0, share_class="A"),
        },
        available_cash=10000.0,
        in_transit_cash=0.0,
    )
    pm_sat = SimpleNamespace(
        holdings={
            "110020": _make_holding("110020", "合成沪深300A", 20000.0, 19000.0, share_class="A"),
            "110021": _make_holding("110021", "合成沪深300C", 30000.0, 29000.0, share_class="C"),
        },
        available_cash=0.0,
        in_transit_cash=0.0,
    )
    pm_demo = SimpleNamespace(
        holdings={"000001": _make_holding("000001", "演示基金A", 999999.0, 999999.0)},
        available_cash=0.0,
        in_transit_cash=0.0,
    )
    mlm = _MockLedgerManager(
        metas=[
            {"id": "live_core", "name": "核心主户", "type": "live"},
            {"id": "live_sat", "name": "卫星辅户", "type": "live"},
            {"id": "demo_acc", "name": "演示户", "type": "demo"},
            {"id": "combat_29_funds", "name": "历史沙箱", "type": "live"},
        ],
        pms={"live_core": pm_core, "live_sat": pm_sat, "demo_acc": pm_demo, "combat_29_funds": pm_demo},
    )

    summary = build_consolidated_portfolio_summary(mlm)
    assert summary["ledger_count"] == 2
    assert summary["total_equity"] == 160000.0
    assert len(summary["duplicate_funds"]) == 1
    assert summary["duplicate_funds"][0]["fund_code"] == "110020"
    assert len(summary["ac_dual_pairs"]) == 1
    assert summary["ac_dual_annual_fee_waste_yuan"] > 0.0
    assert summary["ac_dual_pairs"][0]["annual_fee_waste_yuan"] > 0.0

    hh = build_household_context(mlm, active_ledger_id="live_sat", active_ledger_equity=50000.0)
    assert hh["available"] is True
    assert hh["live_ledger_count"] == 2
    assert abs(hh["account_share_of_total_pct"] - 31.2) <= 0.2
    assert hh["household_defense_pad_pct"] > 30.0


def test_missing_macro_snapshot_honest_degradation_no_silent_constants(monkeypatch):
    """验证宏观快照缺失时绝不静默编造 1.54 / 4.50，且标 macro_data_fallback=True / degraded。"""
    import rebalance_narrative as rn

    monkeypatch.setattr(rn, "_load_macro_snapshot", lambda: {})
    monkeypatch.setattr(rn, "_load_hs300_pe_from_parquet", lambda: None)

    holdings = {"006668": _make_holding("006668", "合成纯债A", 50000.0, 49500.0)}
    nar = build_rebalance_advisory_narrative(
        ledger_id="synth_no_macro",
        ledger_name="稳健户",
        tier="C2",
        target_source="default",
        holdings=holdings,
        pm=None,
        snap={},
        grouped={"is_empty": True, "tail_items": [], "c_items": [], "core_items": []},
        funding_summary={"funding_balanced": True, "funding_gap": 0.0, "available_funding_pool": 1000.0},
        c_to_a_opportunities=[],
    )
    assert nar["macro_data_fallback"] is True
    macro_pillar = next(p for p in nar["pillars"] if p["key"] == "macro_rates")
    assert "1.54" not in macro_pillar["content"]
    assert "4.50" not in macro_pillar["content"]
    assert nar["account_diagnosis"] is not None
    p1 = next(p for p in nar["account_diagnosis"]["six_pillars"] if p["key"] == "macro_valuation")
    assert p1["signal"] == "degraded"
    assert p1["metrics"]["cn_yield_10y"] is None
    assert p1["metrics"]["us_yield_10y"] is None
    degraded = nar["account_diagnosis"]["offline_degraded_items"]
    assert "macro_rates" in degraded
    assert "macro_rates_snapshot" not in degraded
    assert "hybrid_covariance_prior_fill" not in degraded


def test_offline_degraded_items_excludes_hybrid_cov_and_uses_canonical_macro_key():
    """在线有宏观数据时即使风险模型触发先验填充（is_fallback=True），offline_degraded_items 也不得泄漏 hybrid_covariance_prior_fill。"""
    holdings = {
        "006668": _make_holding("006668", "合成纯债A", 50000.0, 49500.0),
        "110020": _make_holding("110020", "合成沪深300A", 50000.0, 49000.0),
    }
    diag = build_account_diagnosis(
        scope="sub_account",
        ledger_id="synth_online_fallback_cov",
        ledger_name="稳健户",
        holdings=holdings,
        returns_df=None,
        macro_snapshot={"metrics": {"cn_yield_10y": 1.85, "us_yield_10y": 4.20, "erp_pct": 5.1}},
        as_of_date="2026-12-30",
    )
    assert diag["risk_metrics"]["is_fallback"] is True
    assert "hybrid_covariance_prior_fill" not in diag["offline_degraded_items"]
    assert "macro_rates_snapshot" not in diag["offline_degraded_items"]
    assert diag["offline_degraded_items"] == []

