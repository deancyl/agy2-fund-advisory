# -*- coding: utf-8 -*-
"""
针对体检发现的 4 类调仓核心问题 + 多维文字分析建议与操作级人文关怀的回归测试。
所有测试严格只读或使用 AGY2_DATA_DIR / 内存对象隔离，严禁修改任何真实实盘账本文件。
"""
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "AGY2_FundAdvisory"
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from strategy_bridge import StrategyBridge
from rebalance_narrative import build_rebalance_advisory_narrative, pick_operation_humanistic_care
import api_server


def _mk_holding(code: str, name: str, mv: float, days: int = 120, share_class: str = "A", pnl: float = 0.0, pnl_pct: float = 0.0):
    return SimpleNamespace(
        fund_code=code,
        fund_name=name,
        market_value=mv,
        holding_days=days,
        share_class=share_class,
        floating_pnl=pnl,
        floating_pnl_pct=pnl_pct,
        batches=[],
    )


def test_c_to_a_reads_real_trading_rules_and_blocks_high_fee_014287():
    """017366 -> 014287 (实测申购费率 1.50%，回本 45.0 个月 > 12 个月) 必须被真实费率规则拦截并附银行/在途提示。"""
    holdings = {
        "017366": _mk_holding("017366", "泰康新锐成长混合C", 5000.0, days=180, share_class="C"),
    }
    opps = StrategyBridge.detect_c_to_a_opportunities(holdings)
    assert len(opps) == 1
    op = opps[0]
    assert op["c_code"] == "017366"
    assert op["a_code"] == "014287"
    assert op["fee_source"] == "fund_trading_rules"
    assert op["discounted_fee_rate_pct"] >= 1.49
    assert op["payback_months_discounted"] > 12.0
    assert op["auto_switch_blocked"] is True
    assert "1.50%" in op["auto_switch_blocked_reason"] or "回本" in op["auto_switch_blocked_reason"]
    assert "招行" in op["channel_fee_warning"] or "银行" in op["channel_fee_warning"]
    assert "在途" in op["transit_risk_tip"]


def test_suspended_bond_018757_detected_from_trading_rules():
    """018757 暂停申购必须被 _inspect_fund_quota_and_aum 稳定识别，不得被当作可加仓债基。"""
    sec = StrategyBridge._inspect_fund_quota_and_aum("018757", "睿远稳益增强30天持有债券C")
    assert sec["is_suspended"] is True
    assert StrategyBridge._is_eligible_open_bond_candidate("018757", "睿远稳益增强30天持有债券C") is False


def test_funding_deadzone_between_1_and_10_yuan_is_eliminated():
    """(¥1.00, ¥10.00] 资金缺口死区必须触发等比裁剪，确保 funding_balanced=True 且总买额 <= 可用资金池。"""
    holdings = {
        "005561": _mk_holding("005561", "创金合信中证红利低波动指数A", 20000.0, days=200, share_class="A"),
        "006668": _mk_holding("006668", "华夏中短债债券A", 10000.0, days=200, share_class="A"),
    }
    # 卖出 005561 后扣除小额赎回费，令可用资金池比理想买额恰好少 ~¥5-¥9（落在旧 (1, 10] 死区）
    tw = {"005561": 0.40, "006668": 0.60}
    res = StrategyBridge.generate_ai_rebalance_orders(
        current_holdings=holdings,
        available_cash=0.0,
        target_weights_funds=tw,
        mode="gentle",
        min_buffer_pct=3.0,
    )
    fs = res["funding_summary"]
    assert fs["funding_balanced"] is True, f"funding_balanced should be True, got {fs}"
    assert fs["executable_buy_amount"] <= fs["available_funding_pool"] + 1.0


def test_sell_before_buy_execution_order_in_strategy_bridge():
    """generate_ai_rebalance_orders 输出的 items 必须严格满足先卖后买再维持。"""
    holdings = {
        "005561": _mk_holding("005561", "创金合信中证红利低波动指数A", 15000.0, days=200, share_class="A"),
        "110020": _mk_holding("110020", "易方达沪深300ETF联接A", 15000.0, days=200, share_class="A"),
    }
    tw = {"005561": 0.25, "110020": 0.25, "006668": 0.25, "003407": 0.25}
    res = StrategyBridge.generate_ai_rebalance_orders(
        current_holdings=holdings,
        available_cash=0.0,
        target_weights_funds=tw,
        mode="gentle",
        min_buffer_pct=3.0,
    )
    actions = [it["action"] for it in res["items"] if it["action"] in ("SELL", "BUY")]
    assert "SELL" in actions and "BUY" in actions
    last_sell_idx = max(i for i, a in enumerate(actions) if a == "SELL")
    first_buy_idx = min(i for i, a in enumerate(actions) if a == "BUY")
    assert last_sell_idx < first_buy_idx, f"BUY appeared before SELL: {actions}"


def test_diversified_bond_anchors_and_tier_differentiation_for_thematic_account():
    """主题/AI专户在 C2/C3/C4/C5 必须产生区分度，C5 不强灌国内债基，C2/C3 补债分散至纯债/中短债而非单押 002351。"""
    pm = SimpleNamespace(
        available_cash=0.0,
        holdings={
            "013841": _mk_holding("013841", "银华集成电路混合C", 15000.0, days=180, share_class="C"),
            "011613": _mk_holding("011613", "华夏国证半导体芯片ETF联接C", 8000.0, days=180, share_class="C"),
            "008021": _mk_holding("008021", "永赢科技智选混合发起C", 7000.0, days=180, share_class="C"),
        },
    )
    snap = {}
    tw_c2 = api_server._target_weights_for_ledger("test_ai", snap, pm=pm, tier="C2")
    tw_c3 = api_server._target_weights_for_ledger("test_ai", snap, pm=pm, tier="C3")
    tw_c4 = api_server._target_weights_for_ledger("test_ai", snap, pm=pm, tier="C4")
    tw_c5 = api_server._target_weights_for_ledger("test_ai", snap, pm=pm, tier="C5")

    eq_codes = {"013841", "011613", "008021"}
    eq_c2 = sum(tw_c2.get(c, 0.0) for c in eq_codes)
    eq_c3 = sum(tw_c3.get(c, 0.0) for c in eq_codes)
    eq_c4 = sum(tw_c4.get(c, 0.0) for c in eq_codes)
    eq_c5 = sum(tw_c5.get(c, 0.0) for c in eq_codes)

    assert eq_c2 < eq_c3 < eq_c4 < eq_c5, f"Expected monotonic equity weights across tiers, got C2={eq_c2}, C3={eq_c3}, C4={eq_c4}, C5={eq_c5}"
    # C5 不应被强灌国内债基
    assert eq_c5 >= 0.99, f"C5 thematic account should not be force-fed domestic bonds: {tw_c5}"
    # C2/C3 补债应分散至开放纯债/中短债，而非单押 002351
    bond_keys_c3 = [k for k in tw_c3 if k not in eq_codes]
    assert "002351" not in bond_keys_c3
    assert len(bond_keys_c3) >= 2, f"Expected diversified pure/short-medium bond anchors in C3, got {tw_c3}"


def test_advisory_narrative_multi_dimensional_and_erp_guard_and_care():
    """多维文字分析必须包含 4 大维度、估值异常防呆（若本地 PE>25）、账户定位与操作级人文关怀语录。"""
    holdings = {
        "017436": _mk_holding("017436", "华安纳斯达克100ETF联接A", 18000.0, days=200, share_class="A"),
        "017641": _mk_holding("017641", "摩根标普500指数(QDII)人民币A", 12000.0, days=200, share_class="A"),
    }
    grouped = {
        "is_empty": False,
        "tail_items": [],
        "c_items": [],
        "core_items": [
            {"fund_code": "017436", "fund_name": "华安纳斯达克100ETF联接A", "diff_amount": -4000.0},
            {"fund_code": "006668", "fund_name": "华夏中短债债券A", "diff_amount": 2000.0},
            {"fund_code": "003407", "fund_name": "景顺长城景泰丰利纯债债券A", "diff_amount": 2000.0},
        ],
        "hold_items": [],
    }
    nar = build_rebalance_advisory_narrative(
        ledger_id="test_overseas",
        ledger_name="测试_海外投资专户",
        tier="C3",
        target_source="ledger_smooth",
        holdings=holdings,
        pm=None,
        snap={"cgb_10y_yield": 1.54},
        grouped=grouped,
        funding_summary={"available_funding_pool": 4000.0, "funding_gap": 0.0, "funding_balanced": True},
        c_to_a_opportunities=[],
    )
    assert nar["executive_summary"]
    assert nar["account_profile"]["mandate"] == "海外跨境专户"
    assert nar["account_profile"]["recommended_reference_tier"] == "C4"
    assert nar["account_profile"]["tier_mismatch"] is True
    assert len(nar["pillars"]) == 4
    assert {p["key"] for p in nar["pillars"]} == {"macro_rates", "quant_risk", "holdings_friction", "market_execution"}
    assert nar["humanistic_care"]["tag"] and nar["humanistic_care"]["quote"]

    idle_care = pick_operation_humanistic_care(
        is_empty=True,
        sell_count=0,
        buy_count=0,
        tail_count=0,
        c_to_a_blocked_count=0,
        has_bond_add=False,
        overseas_pct=0.0,
        funding_gap=0.0,
        top1_weight_pct=20.0,
    )
    assert idle_care["context"] == "idle_hold"

    loss_care = pick_operation_humanistic_care(
        is_empty=False,
        sell_count=1,
        buy_count=1,
        tail_count=0,
        c_to_a_blocked_count=0,
        has_bond_add=False,
        overseas_pct=0.0,
        funding_gap=0.0,
        top1_weight_pct=25.0,
        has_loss_sell=True,
    )
    assert loss_care["context"] == "loss_de_risk"
    assert loss_care["tag"] == "浮亏降险"

    c2a_care = pick_operation_humanistic_care(
        is_empty=False,
        sell_count=1,
        buy_count=1,
        tail_count=0,
        c_to_a_blocked_count=0,
        has_bond_add=False,
        overseas_pct=0.0,
        funding_gap=0.0,
        top1_weight_pct=25.0,
        has_c_to_a_switch=True,
    )
    assert c2a_care["context"] == "c_to_a_switch"
    assert c2a_care["tag"] == "C转A省费"


def test_002351_not_mislabeled_as_pure_bond_and_rebalance_endpoint_appends_care_to_cheat_sheet(monkeypatch, tmp_path):
    """002351 不应再被误标为“百亿纯债旗舰”，且 /api/v1/rebalance 返回 operation_care_quote 并附在 cheat_sheet_text 末尾。"""
    import strategy_bridge as sb
    c1_bond = sb.SECTOR_FUND_SELECTION_BY_TIER["C1"]["BOND_SHIELD_1"]
    assert "纯债旗舰" not in c1_bond["champion_reason"]
    assert "二级债基" in c1_bond["champion_reason"]

    # 使用内存桩隔离调用 api_v1_rebalance，不触碰任何本地实盘账本
    fake_pm = SimpleNamespace(
        available_cash=0.0,
        holdings={
            "005561": _mk_holding("005561", "创金合信中证红利低波动指数A", 20000.0, days=200, share_class="A", pnl=1500.0, pnl_pct=8.0),
            "110020": _mk_holding("110020", "易方达沪深300ETF联接A", 10000.0, days=200, share_class="A", pnl=500.0, pnl_pct=5.0),
        },
        classify_fund_asset_class=lambda c, n="": "纯债固收" if "债" in n else "权益",
        is_qdii_fund=lambda c, n="": False,
    )
    fake_mlm = SimpleNamespace(list_ledgers=lambda: [{"id": "mock_iso", "name": "隔离测试账本", "default_tier": "C3"}])
    monkeypatch.setattr(api_server, "_get_active_context", lambda lid=None: (fake_mlm, "mock_iso", fake_pm, {"cgb_10y_yield": 1.54}))
    monkeypatch.setattr(api_server.MultiLedgerManager, "get_instance", classmethod(lambda cls: fake_mlm))

    payload = api_server.api_v1_rebalance(ledger_id="mock_iso", tier="C3", target_source="ledger_smooth")
    assert payload.get("advisory_narrative") is not None
    assert payload.get("operation_care_quote") is not None
    quote = payload["operation_care_quote"]["quote"]
    assert quote and quote in payload["cheat_sheet_text"]
    assert f"\n\n【{payload['operation_care_quote']['tag']}】{quote}" in payload["cheat_sheet_text"]
    # 验证 cheat_sheet_text 中全局先卖后买
    lines = payload.get("cheat_sheet_lines") or []
    sell_idxs = [i for i, ln in enumerate(lines) if " 卖出 " in ln]
    buy_idxs = [i for i, ln in enumerate(lines) if " 买入 " in ln]
    if sell_idxs and buy_idxs:
        assert max(sell_idxs) < min(buy_idxs), f"BUY appeared before SELL in cheat_sheet_lines: {lines}"


def test_pure_overseas_account_c4_does_not_dump_into_domestic_bonds():
    """纯海外 QDII 专户在 C4 档位下优先在账户内海外标的中做单基集中度分散，不向国内债基倾倒；C3 档位仍按均衡逻辑补债。"""
    pm = SimpleNamespace(
        available_cash=0.0,
        holdings={
            "017436": _mk_holding("017436", "华安纳斯达克100ETF联接A", 16000.0, days=200, share_class="A"),
            "017641": _mk_holding("017641", "摩根标普500指数(QDII)人民币A", 12000.0, days=200, share_class="A"),
            "016453": _mk_holding("016453", "南方纳斯达克100指数发起(QDII)C", 5000.0, days=200, share_class="C"),
        },
        is_qdii_fund=lambda c, n="": True,
    )
    tw_c4 = api_server._target_weights_for_ledger("test_overseas_iso", {}, pm=pm, tier="C4")
    tw_c3 = api_server._target_weights_for_ledger("test_overseas_iso", {}, pm=pm, tier="C3")
    overseas_codes = {"017436", "017641", "016453"}
    assert set(tw_c4.keys()).issubset(overseas_codes), f"C4 pure overseas account should not add domestic bonds: {tw_c4}"
    assert tw_c4["016453"] > 5000.0 / 33000.0, f"Underweight overseas fund should receive redistributed weight: {tw_c4}"
    # C3 档位下仍应配置双核分散纯债
    bond_keys_c3 = [k for k in tw_c3 if k not in overseas_codes]
    assert len(bond_keys_c3) >= 2, f"C3 balanced view should still diversify into domestic bonds: {tw_c3}"


def test_enforce_exact_fund_bounds_never_breaks_non_bond_cluster_cap_on_tot_cap_expand():
    """复现 GitHub Actions 2026-12-30 失败场景：4 只 ai_semi_tech + 2 只其他基在 tot_cap < 1.02 扩容时严禁突破 0.46 硬红线。"""
    import goal_driven_selector as gds

    codes = ["001759", "005310", "002900", "217019", "002861", "400030"]
    meta_map = {
        "001759": {"asset_class": "bond", "bucket_10": "pure_bond", "fund_name": "测试纯债A"},
        "005310": {"asset_class": "equity", "bucket_10": "active_sector_growth", "fund_name": "测试人工智能芯片A"},
        "002900": {"asset_class": "equity", "bucket_10": "active_sector_growth", "fund_name": "测试半导体科技A"},
        "217019": {"asset_class": "equity", "bucket_10": "active_sector_growth", "fund_name": "测试电子算力A"},
        "002861": {"asset_class": "equity", "bucket_10": "active_sector_growth", "fund_name": "测试通信半导体A"},
        "400030": {"asset_class": "bond", "bucket_10": "short_bond", "fund_name": "测试中短债A"},
    }
    raw_w = {c: 1.0 / len(codes) for c in codes}
    bounded = gds._enforce_exact_fund_bounds(raw_w, codes, meta_map=meta_map, tier="C5", model_id="barbell_growth")
    ai_sum = sum(bounded[c] for c in ("005310", "002900", "217019", "002861"))
    assert abs(sum(bounded.values()) - 1.0) < 1e-3
    assert ai_sum <= 0.46, f"ai_semi_tech cluster cap breached: {ai_sum:.4f}, weights={bounded}"


def test_executable_post_weights_and_utility_gate_maintenance_only(monkeypatch):
    """验证资金闭环落地权重测算及稳健低换手效用门控：原底线已为正却因机械降权导致达标率大跌时自动退回低摩擦维护。"""
    import goal_driven_selector as gds

    holdings = {
        "000001": _mk_holding("000001", "华夏成长混合", 30000.0, days=365, share_class="A"),
        "000002": _mk_holding("000002", "测试消费混合", 20000.0, days=365, share_class="A"),
        "000003": _mk_holding("000003", "测试碎片尾仓A", 120.0, days=365, share_class="A"),
    }
    # 1. 可执行落地权重：模拟买单被资金缺口裁剪，落地权重应严格反映实际可执行成交
    clipped_items = [
        {"fund_code": "000003", "diff_amount": -120.0},
        {"fund_code": "003156", "diff_amount": 120.0},  # 理想买入可能远大于 120，但仅执行 120
    ]
    exec_w, basis = api_server._compute_executable_post_weights(holdings, clipped_items, {"003156": 0.35, "000001": 0.65})
    assert basis == "executable_orders"
    assert "000003" not in exec_w
    assert exec_w["003156"] < 0.01, f"Executable post weight should reflect clipped buy ¥120, got {exec_w}"

    # 2. 效用门控：模拟原持仓 P05=+0.23%/达标率=70.8%，机械压权益后 P05=+2.51%/达标率=64.9% (-5.9%)
    fake_pm = SimpleNamespace(
        holdings=holdings,
        available_cash=0.0,
        total_equity=50120.0,
        is_qdii_fund=lambda c, n="": False,
        classify_fund_asset_class=lambda c, n="": "纯债固收" if "债" in n else "权益混合",
    )
    fake_mlm = SimpleNamespace(list_ledgers=lambda: [{"id": "mock_gate", "name": "门控测试账本", "default_tier": "C3"}])
    monkeypatch.setattr(api_server, "_get_active_context", lambda lid=None: (fake_mlm, "mock_gate", fake_pm, {"cgb_10y_yield": 1.54}))
    monkeypatch.setattr(api_server.MultiLedgerManager, "get_instance", classmethod(lambda cls: fake_mlm))

    def _fake_eval(weights, target_ret, h_m, tier, snap, bt_override=None):
        # 机械降权加入了大量纯债（非原持仓权益）时，模拟达标率 64.9% / P05 2.51%
        orig_eq_w = float(weights.get("000001", 0.0)) + float(weights.get("000002", 0.0))
        if orig_eq_w < 0.80:
            return {"historical_hit_rate_pct": 64.9, "p05_worst_return_pct": 2.51}
        return {"historical_hit_rate_pct": 70.8, "p05_worst_return_pct": 0.23}

    monkeypatch.setattr(gds, "evaluate_goal_achievement", _fake_eval)

    payload = api_server.api_v1_rebalance(ledger_id="mock_gate", tier="C3", target_source="ledger_smooth", target_return_pct=15.0, horizon_months=24)
    gc = payload.get("goal_comparison") or {}
    assert gc.get("evaluation_basis") == "executable_orders"
    assert gc.get("verdict") == "maintenance_only"
    assert (gc.get("utility_gate") or {}).get("triggered") is True
    assert (gc.get("utility_gate") or {}).get("raw_hit_rate_delta_pct") == -5.9
    assert gc.get("hit_rate_delta_pct") == 0.0
    assert "效用门控保护" in str(payload.get("target_summary") or "")
    # 核心卖单被抑制，尾仓清扫仍保留
    assert payload["tail_sweep"]["count"] >= 1
    assert payload["core_trades"]["count"] == 0


def test_cashflow_plan_full_market_solved_alignment_and_bond_chinese_names(monkeypatch):
    """POST /api/v1/cashflow/plan 在 full_market_solved 模式下应与量化求解器目标权重对齐，且债基锚点解析为中文名。"""
    import goal_driven_selector as gds

    holdings = {
        "005561": _mk_holding("005561", "创金合信中证红利低波动指数A", 20000.0, days=200, share_class="A"),
    }
    fake_pm = SimpleNamespace(
        holdings=holdings,
        available_cash=5000.0,
        is_qdii_fund=lambda c, n="": False,
    )
    fake_mlm = SimpleNamespace(list_ledgers=lambda: [{"id": "mock_dca", "name": "定投对齐测试", "default_tier": "C3"}])
    monkeypatch.setattr(api_server, "_get_active_context", lambda lid=None: (fake_mlm, "mock_dca", fake_pm, {"cgb_10y_yield": 1.54}))
    monkeypatch.setattr(api_server, "prefetch_batch_fund_quotes", lambda codes: {})
    monkeypatch.setattr(api_server, "_safe_index_point", lambda snap: 3800.0)

    captured = {}

    def _fake_solve(**kwargs):
        captured.update(kwargs)
        return {
            "final_weights": {
                "008668": 0.25,
                "003407": 0.25,
                "003156": 0.25,
                "002351": 0.25,
            },
            "fund_cards_meta": {},  # 刻意置空，验证本地目录/交易规则兜底解析中文名
        }

    monkeypatch.setattr(gds, "solve_goal_driven_portfolio", _fake_solve)

    req = api_server.CashflowPlanRequest(
        ledger_id="mock_dca",
        monthly_new_cash=4000.0,
        plan_months=3,
        rigid_reserve=1000.0,
        target_source="full_market_solved",
        tier="C2",
        model="risk_parity",
        fund_count=4,
        universe_mode="full_market",
        target_return_pct=6.5,
        horizon_months=18,
    )
    res = api_server.api_v1_cashflow_plan(req)
    assert captured["risk_level"] == "C2"
    assert captured["model_id"] == "risk_parity"
    assert captured["fund_count"] == 4
    assert captured["universe_mode"] == "full_market"
    assert captured["target_return_pct"] == 6.5
    assert captured["horizon_months"] == 18
    assert res["target_source"] == "full_market_solved"
    assert res["tier"] == "C2"

    allocs = res["dca_plan"]["allocations"]
    by_code = {a["fund_code"]: a["fund_name"] for a in allocs}
    for code in ("008668", "003407", "003156", "002351"):
        assert code in by_code, f"Missing bond code {code} in DCA allocations: {by_code}"
        assert by_code[code] != code, f"Bare code leaked as fund_name for {code}"
        assert not by_code[code].startswith("公募基金_"), f"Placeholder leaked for {code}: {by_code[code]}"
        assert any("\u4e00" <= ch <= "\u9fff" for ch in by_code[code]), f"Expected Chinese name for {code}, got {by_code[code]}"


def test_cutoff_brief_forwards_target_source_and_tier(monkeypatch):
    """GET /api/v1/trading/cutoff_brief 应透传 target_source/tier/model/fund_count/universe_mode/horizon_months 至 api_v1_rebalance。"""
    import market_lakehouse as ml
    import phase2_workflow_engine as p2

    holdings = {
        "005561": _mk_holding("005561", "创金合信中证红利低波动指数A", 20000.0, days=200, share_class="A"),
    }
    fake_pm = SimpleNamespace(holdings=holdings, available_cash=0.0)
    fake_mlm = SimpleNamespace(list_ledgers=lambda: [{"id": "mock_cut", "name": "截止简报测试", "default_tier": "C3"}])
    monkeypatch.setattr(api_server, "_get_active_context", lambda lid=None: (fake_mlm, "mock_cut", fake_pm, {}))
    monkeypatch.setattr(ml, "load_elite_lakehouse", lambda: (None, None, {}))
    monkeypatch.setattr(p2, "evaluate_holding_take_profit_radar", lambda h, nav_matrix=None, ledger_id=None: {})
    monkeypatch.setattr(api_server, "_arbitrate_market_verdict", lambda snap: {})

    called = {}

    def _fake_rebalance(**kwargs):
        called.update(kwargs)
        return {"core_trades": {"items": []}, "tail_sweep": {"items": []}}

    monkeypatch.setattr(api_server, "api_v1_rebalance", _fake_rebalance)
    res = api_server.api_v1_trading_cutoff_brief(
        ledger_id="mock_cut",
        target_source="full_market_solved",
        tier="C4",
        model="barbell_growth",
        fund_count=5,
        universe_mode="full_market",
        horizon_months=36,
    )
    assert res["ledger_id"] == "mock_cut"
    assert called["ledger_id"] == "mock_cut"
    assert called["target_source"] == "full_market_solved"
    assert called["tier"] == "C4"
    assert called["model"] == "barbell_growth"
    assert called["fund_count"] == 5
    assert called["universe_mode"] == "full_market"
    assert called["horizon_months"] == 36


