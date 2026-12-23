# -*- coding: utf-8 -*-
"""
AGY2 长期实盘赚钱能力自动体检报告生成器 (scripts/generate_live_verdict_report.py)
================================================================================
基于密码学 SHA256 哈希链保护的 `forward_oos_ledger.jsonl` 与本地真实复权净值湖仓，
全自动、只读生成大白话《实盘赚钱能力体检报告》（Markdown + JSON 结构化摘要）：

  1. 密码学防篡改前置核验：篡改任意 1 字节直接拒绝生成报告并抛错；
  2. 赚钱与风险匹配超额：C1~C5 真实扣费收益 vs 风险匹配股债基准 + 区块自助法 90% 置信区间
     （拒绝短期涨跌二元拍脑袋，不满 60 交易日禁止虚标年化）；
  3. 反事实躺平对照（Buy & Hold Shadow）：对比“策略实际调仓净值”与“首日买入躺平不动净值”，
     直接量化调仓是正贡献还是白交手续费；
  4. 持基体感与风控兑现：最大回撤 vs 档位承诺红线、当前/最长水下套牢天数；
  5. 大脑信号事后回检与实盘可买度 + 按 strategy_version 自动分段对照。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
AGY_DIR = ROOT_DIR / "AGY2_FundAdvisory"
SCRIPTS_DIR = ROOT_DIR / "scripts"
for _p in (str(ROOT_DIR), str(AGY_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import paper_trading_verifier as ptv
from run_daily_forward_tracker import (
    DEFAULT_TIERS,
    TIER_DD_REDLINE_PCT,
    _compute_mdd_pct,
    _compute_underwater_stats,
    load_jsonl_records,
    verify_oos_ledger_chain,
)


def classify_sample_maturity(n_days: int) -> Tuple[str, str]:
    if n_days < 20:
        return (
            "seed_pipeline_check",
            f"🌱 极早期管道观察期（累计 {n_days} 交易日 < 20 日：仅核验记账零断更与哈希链防伪，严禁凭几天涨跌下策略结论）",
        )
    if n_days < 60:
        return (
            "monthly_early_watch",
            f"🔍 月度初步跟踪期（累计 {n_days} 交易日：重点观察回撤红线与实盘可买度，超额收益仍受短期噪音主导）",
        )
    if n_days < 250:
        return (
            "quarterly_observation",
            f"📊 季度/半年度观察期（累计 {n_days} 交易日：可初步评估风险阶梯与换手摩擦净贡献）",
        )
    return (
        "annual_verdict_ready",
        f"🏆 完整年度大考期（累计 {n_days} 交易日 >= 250 日：具备统计显著性裁决效力）",
    )


def compute_block_bootstrap_excess_ci(
    daily_excess_pct: List[float],
    block_size: int = 5,
    n_boot: int = 1000,
    seed: int = 20260901,
) -> Optional[Tuple[float, float]]:
    """对日度超额收益率序列（单位：%）执行 Circular Block Bootstrap，返回累计超额 90% 置信区间 [p05, p95]。"""
    n = len(daily_excess_pct)
    min_samples = max(10, 2 * max(1, int(block_size)))
    if n < min_samples:
        return None
    arr = np.asarray(daily_excess_pct, dtype=np.float64) / 100.0
    b_len = max(1, min(int(block_size), n))
    n_blocks = int(np.ceil(n / b_len))
    rng = np.random.default_rng(seed)
    starts = rng.integers(0, n, size=(n_boot, n_blocks))
    offsets = np.arange(b_len)[None, None, :]
    idx = (starts[:, :, None] + offsets) % n
    sampled = arr[idx.reshape(n_boot, -1)[:, :n]]
    cum_excess_pct = (np.prod(1.0 + sampled, axis=1) - 1.0) * 100.0
    p05 = round(float(np.percentile(cum_excess_pct, 5.0)), 2)
    p95 = round(float(np.percentile(cum_excess_pct, 95.0)), 2)
    return (p05, p95)


def compute_buy_and_hold_shadow(
    records: List[Dict[str, Any]],
    tier: str,
    nav_df: Optional[pd.DataFrame],
) -> Optional[Dict[str, float]]:
    """
    计算反事实「首日建仓后躺平不动（0 换手、0 后续申赎费）」影子组合累计收益（%），
    用于客观检验后续调仓究竟是正贡献还是白交手续费。
    """
    if len(records) < 2 or nav_df is None or nav_df.empty:
        return None
    first_t = ((records[0].get("tiers") or {}).get(tier)) or {}
    init_w_raw = first_t.get("current_weights") or first_t.get("frozen_next_day_weights") or {}
    if not init_w_raw:
        return None
    init_w = {str(k).strip().zfill(6): float(v) for k, v in init_w_raw.items() if float(v) > 1e-6}
    valid_codes = [c for c in init_w if c in nav_df.columns]
    if not valid_codes:
        return None
    tot_w = sum(init_w[c] for c in valid_codes)
    if tot_w <= 0:
        return None
    norm_w = {c: init_w[c] / tot_w for c in valid_codes}

    nav_work = nav_df[valid_codes].copy()
    nav_work.index = pd.to_datetime(nav_work.index).strftime("%Y-%m-%d")
    nav_work = nav_work.sort_index().ffill(limit=5)

    start_dt = str(records[0].get("trade_date") or "")[:10]
    end_dt = str(records[-1].get("trade_date") or "")[:10]
    sub_start = nav_work.loc[nav_work.index <= start_dt]
    sub_end = nav_work.loc[nav_work.index <= end_dt]
    if sub_start.empty or sub_end.empty:
        return None
    p0 = sub_start.iloc[-1]
    p1 = sub_end.iloc[-1]
    hold_mult = 0.0
    covered_w = 0.0
    for c, w in norm_w.items():
        v0 = p0.get(c)
        v1 = p1.get(c)
        if pd.notna(v0) and pd.notna(v1) and float(v0) > 0:
            hold_mult += w * (float(v1) / float(v0))
            covered_w += w
    if covered_w < 0.80:
        return None
    bh_nav = hold_mult / covered_w
    bh_ret_pct = round((bh_nav - 1.0) * 100.0, 2)
    return {"buy_and_hold_nav": round(bh_nav, 6), "buy_and_hold_return_pct": bh_ret_pct}


def evaluate_signal_hit_rate(records: List[Dict[str, Any]], horizon_days: int = 20) -> Dict[str, Any]:
    """统计已满 horizon_days 的投顾大脑市场定调事后方向一致性。"""
    n = len(records)
    if n <= horizon_days:
        return {
            "horizon_days": horizon_days,
            "evaluated_samples": 0,
            "hit_rate_pct": None,
            "note": f"当前样本 {n} 日，待满 {horizon_days + 1} 交易日后自动解锁事后命中率统计",
        }
    hits = 0
    total = 0
    for idx in range(0, n - horizon_days):
        r0 = records[idx]
        r1 = records[idx + horizon_days]
        sig = r0.get("market_signal") or {}
        tilt = float(sig.get("equity_tilt_pct", 0.0) or 0.0)
        state_code = str(sig.get("market_state_code") or "NEUTRAL").upper()
        nav0 = float((r0.get("benchmarks") or {}).get("hs300_nav", 1.0))
        nav1 = float((r1.get("benchmarks") or {}).get("hs300_nav", 1.0))
        if nav0 <= 0:
            continue
        fwd_ret = nav1 / nav0 - 1.0
        if tilt > 0.5 or "BULL" in state_code or "BOTTOM" in state_code:
            total += 1
            if fwd_ret > 0:
                hits += 1
        elif tilt < -0.5 or "BEAR" in state_code or "RISK" in state_code:
            total += 1
            if fwd_ret <= 0:
                hits += 1
    if total == 0:
        return {
            "horizon_days": horizon_days,
            "evaluated_samples": 0,
            "hit_rate_pct": None,
            "note": "样本期内全为中性均衡定调（无激进多空偏离信号）",
        }
    return {
        "horizon_days": horizon_days,
        "evaluated_samples": total,
        "hit_rate_pct": round(hits / total * 100.0, 1),
        "note": f"已回检 {total} 次非中性定调",
    }


def summarize_version_segments(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按 strategy_version 自动切分实盘阶段，确保策略迭代前后成绩互不污染。"""
    if not records:
        return []
    segments: List[List[Dict[str, Any]]] = []
    for r in records:
        ver = str(r.get("strategy_version") or "unknown")
        if not segments or str(segments[-1][-1].get("strategy_version") or "unknown") != ver:
            segments.append([r])
        else:
            segments[-1].append(r)

    out: List[Dict[str, Any]] = []
    for seg in segments:
        ver = str(seg[0].get("strategy_version") or "unknown")
        sha = str(seg[-1].get("git_sha") or "unknown")
        d0 = str(seg[0].get("trade_date") or "")
        d1 = str(seg[-1].get("trade_date") or "")
        tier_rets: Dict[str, float] = {}
        for t in DEFAULT_TIERS:
            t_navs = [float((x.get("tiers") or {}).get(t, {}).get("nav", 1.0)) for x in seg if t in (x.get("tiers") or {})]
            if t_navs and t_navs[0] > 0:
                tier_rets[t] = round((t_navs[-1] / t_navs[0] - 1.0) * 100.0, 2)
        out.append({
            "strategy_version": ver,
            "git_sha": sha,
            "start_date": d0,
            "end_date": d1,
            "days": len(seg),
            "tier_returns_pct": tier_rets,
        })
    return out


def generate_live_verdict_report(
    ledger_path: Path,
    data_dir: Optional[Path] = None,
    output_md_path: Optional[Path] = None,
    output_json_path: Optional[Path] = None,
) -> Dict[str, Any]:
    records = load_jsonl_records(ledger_path)
    chain = verify_oos_ledger_chain(records)
    if not chain.get("valid"):
        raise RuntimeError(f"Refusing to build verdict report on CORRUPTED OOS hash chain: {chain}")

    nav_df: Optional[pd.DataFrame] = None
    if data_dir is not None:
        nav_p = Path(data_dir) / "processed" / "market_elite_nav_matrix.parquet"
        if nav_p.is_file():
            try:
                nav_df = pd.read_parquet(nav_p)
            except Exception:
                nav_df = None

    n_days = len(records)
    stage_code, stage_banner = classify_sample_maturity(n_days)
    now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    if not records:
        md = f"# AGY2 实盘赚钱能力自动体检报告\n\n- 生成时间：`{now_str}`\n- 状态：尚无实盘前瞻记录。\n"
        summary = {"status": "empty", "live_forward_days": 0, "chain_verified": True, "markdown": md}
        if output_md_path:
            output_md_path.parent.mkdir(parents=True, exist_ok=True)
            output_md_path.write_text(md, encoding="utf-8")
        if output_json_path:
            output_json_path.parent.mkdir(parents=True, exist_ok=True)
            output_json_path.write_text(json.dumps({k: v for k, v in summary.items() if k != "markdown"}, ensure_ascii=False, indent=2), encoding="utf-8")
        return summary

    first = records[0]
    last = records[-1]
    hs_navs = [float((r.get("benchmarks") or {}).get("hs300_nav", 1.0)) for r in records]
    bond_navs = [float((r.get("benchmarks") or {}).get("bond_nav", 1.0)) for r in records]
    b3070_navs = [float((r.get("benchmarks") or {}).get("bench_30_70_nav", 1.0)) for r in records]
    eqw_navs = [float((r.get("benchmarks") or {}).get("equal_weight_nav", 1.0)) for r in records]

    hs_tot = round((hs_navs[-1] / max(hs_navs[0], 1e-9) - 1.0) * 100.0, 2)
    bond_tot = round((bond_navs[-1] / max(bond_navs[0], 1e-9) - 1.0) * 100.0, 2)
    b3070_tot = round((b3070_navs[-1] / max(b3070_navs[0], 1e-9) - 1.0) * 100.0, 2)
    eqw_tot = round((eqw_navs[-1] / max(eqw_navs[0], 1e-9) - 1.0) * 100.0, 2)

    tier_reports: Dict[str, Any] = {}
    for tier in DEFAULT_TIERS:
        t_navs: List[float] = []
        t_daily_rets: List[float] = []
        bm_daily_rets: List[float] = []
        last_t: Dict[str, Any] = {}
        eq_w = float((getattr(ptv, "TIER_TARGET_SPECS", {}).get(tier) or {}).get("equity_target", 0.44))

        for idx, r in enumerate(records):
            t_obj = (r.get("tiers") or {}).get(tier)
            if not isinstance(t_obj, dict):
                continue
            t_navs.append(float(t_obj.get("nav", 1.0)))
            last_t = t_obj
            if idx > 0:
                d_ret = float(t_obj.get("daily_ret_pct", 0.0))
                b_obj = r.get("benchmarks") or {}
                b_hs = float(b_obj.get("hs300_daily_ret_pct", 0.0))
                b_bd = float(b_obj.get("bond_daily_ret_pct", 0.0))
                t_daily_rets.append(d_ret)
                bm_daily_rets.append(eq_w * b_hs + (1.0 - eq_w) * b_bd)

        if not t_navs:
            continue

        tot_ret = round((t_navs[-1] / max(t_navs[0], 1e-9) - 1.0) * 100.0, 2)
        ann_ret = (
            round(((t_navs[-1] / max(t_navs[0], 1e-9)) ** (250.0 / max(len(t_navs) - 1, 1)) - 1.0) * 100.0, 2)
            if len(t_navs) >= 60
            else None
        )
        risk_bm_ret = round(eq_w * hs_tot + (1.0 - eq_w) * bond_tot, 2)
        excess_risk_bm = round(tot_ret - risk_bm_ret, 2)
        daily_exc = [a - b for a, b in zip(t_daily_rets, bm_daily_rets)]
        ci_90 = compute_block_bootstrap_excess_ci(daily_exc)

        if n_days < 60 or ci_90 is None or (ci_90[0] <= 0.0 <= ci_90[1]):
            stat_verdict = "⏳ 尚无法区分本事与运气"
        elif ci_90[0] > 0.0:
            stat_verdict = "✅ 统计显著跑赢同风险基准"
        else:
            stat_verdict = "⚠️ 统计显著跑输同风险基准"

        mdd = _compute_mdd_pct(t_navs)
        redline = TIER_DD_REDLINE_PCT.get(tier, -18.0)
        breached = bool(mdd < redline - 1e-6)
        cur_uw, max_uw = _compute_underwater_stats(t_navs)

        bh = compute_buy_and_hold_shadow(records, tier, nav_df)
        bh_ret = bh["buy_and_hold_return_pct"] if bh else None
        rebal_cnt = int(last_t.get("rebalance_count", 0))
        cum_fee_pct = round(float(last_t.get("cumulative_fee_pct", 0.0)), 4)
        nav_backfill_drift_pct: Optional[float] = None
        if bh_ret is not None:
            raw_gap = round(tot_ret - bh_ret, 2)
            # 当期 0 次调仓且 0 手续费时，调仓净贡献严格为 0.00%；差额仅来自 QDII T+1 净值回填时差
            if rebal_cnt == 0 and abs(cum_fee_pct) < 1e-6:
                rebal_alpha = 0.0
                nav_backfill_drift_pct = raw_gap if abs(raw_gap) >= 0.01 else 0.0
            else:
                rebal_alpha = raw_gap
        else:
            rebal_alpha = None

        exec_info = last_t.get("executability") or {}
        tier_reports[tier] = {
            "latest_nav": round(t_navs[-1], 6),
            "total_return_pct": tot_ret,
            "annualized_return_pct": ann_ret,
            "risk_matched_bench_ret_pct": risk_bm_ret,
            "excess_vs_risk_matched_pct": excess_risk_bm,
            "excess_ci90_pct": list(ci_90) if ci_90 else None,
            "statistical_verdict": stat_verdict,
            "buy_and_hold_return_pct": bh_ret,
            "rebalance_net_contribution_pct": rebal_alpha,
            "nav_backfill_drift_pct": nav_backfill_drift_pct,
            "rebalance_count": rebal_cnt,
            "cumulative_fee_pct": cum_fee_pct,
            "max_drawdown_pct": mdd,
            "dd_redline_pct": redline,
            "dd_cap_breached": breached,
            "current_underwater_days": cur_uw,
            "max_underwater_days": max_uw,
            "restricted_weight_pct": float(exec_info.get("restricted_weight_pct", 0.0)),
            "restricted_codes": exec_info.get("restricted_codes", []),
        }

    sig_20 = evaluate_signal_hit_rate(records, 20)
    sig_60 = evaluate_signal_hit_rate(records, 60)
    segments = summarize_version_segments(records)

    lines = [
        "# AGY2 实盘赚钱能力自动体检报告（防篡改前瞻账本直出）",
        "",
        f"- **生成时间**：`{now_str}`",
        f"- **实盘区间**：`{first.get('trade_date')} ~ {last.get('trade_date')}`（累计 **{n_days}** 个交易日）",
        f"- **当前策略版本**：`v{last.get('strategy_version')}`（`git_sha: {last.get('git_sha')}`，选基池：`{last.get('universe_mode')}`）",
        f"- **密码学哈希链校验**：`✅ 通过（head_sha256: {str(chain.get('head_sha256') or '')[:16]}...）`",
        f"- **样本成熟度评级**：{stage_banner}",
        "",
        "---",
        "",
        "## 一、核心灵魂拷问：到底帮用户赚到钱了吗？",
        "",
        f"> 同期市场参考：沪深300全收益 `{hs_tot:+.2f}%` ｜ 股债 30/70 `{b3070_tot:+.2f}%` ｜ 六大资产指数等权 `{eqw_tot:+.2f}%`",
        "",
        "| 档位 | 真实扣费净值 | 累计收益 | 折合年化 | 同风险股债基准 | 风险匹配超额 | 90% 置信区间 | 客观统计裁决 |",
        "| :-: | :-: | :-: | :-: | :-: | :-: | :-: | :--- |",
    ]
    for tier, tr in tier_reports.items():
        ann_str = f"{tr['annualized_return_pct']:+.2f}%" if tr["annualized_return_pct"] is not None else "样本<60日不折算"
        ci_str = f"[{tr['excess_ci90_pct'][0]:+.2f}%, {tr['excess_ci90_pct'][1]:+.2f}%]" if tr["excess_ci90_pct"] else "样本<10日待累积"
        lines.append(
            f"| **{tier}** | `{tr['latest_nav']:.4f}` | `{tr['total_return_pct']:+.2f}%` | {ann_str} | "
            f"`{tr['risk_matched_bench_ret_pct']:+.2f}%` | `{tr['excess_vs_risk_matched_pct']:+.2f}%` | {ci_str} | {tr['statistical_verdict']} |"
        )

    lines.extend([
        "",
        "## 二、调仓折腾值不值？（反事实：实际策略 vs 首日买完躺平不动）",
        "",
        "| 档位 | 实际累计收益 | 首日买入躺平收益 | 调仓净贡献 | 累计调仓次数 | 累计申赎摩擦费 |",
        "| :-: | :-: | :-: | :-: | :-: | :-: |",
    ])
    for tier, tr in tier_reports.items():
        bh_s = f"`{tr['buy_and_hold_return_pct']:+.2f}%`" if tr["buy_and_hold_return_pct"] is not None else "待湖仓对齐"
        ra_s = f"`{tr['rebalance_net_contribution_pct']:+.2f}%`" if tr["rebalance_net_contribution_pct"] is not None else "--"
        lines.append(
            f"| **{tier}** | `{tr['total_return_pct']:+.2f}%` | {bh_s} | {ra_s} | "
            f"{tr['rebalance_count']} 次 | `{tr['cumulative_fee_pct']:.3f}%` |"
        )
    if any((tr.get("nav_backfill_drift_pct") or 0.0) != 0.0 for tr in tier_reports.values()):
        drift_parts = [
            f"{t}:{tr['nav_backfill_drift_pct']:+.2f}%"
            for t, tr in tier_reports.items()
            if (tr.get("nav_backfill_drift_pct") or 0.0) != 0.0
        ]
        lines.append("")
        lines.append(f"> 说明：部分档位当前 0 次调仓，实际净值与回填后躺平净值存在时差（{' / '.join(drift_parts)}），属 QDII 等 T+1 基金事后补齐净值所致，非调仓盈亏。")

    lines.extend([
        "",
        "## 三、普通人拿得住吗？（回撤红线兑现 & 水下套牢天数 & 可买度）",
        "",
        "| 档位 | 实盘最大回撤 | 档位承诺红线 | 风控履约状态 | 当前水下天数 | 最长水下天数 | 限购/停申受限权重 |",
        "| :-: | :-: | :-: | :-: | :-: | :-: | :-: |",
    ])
    for tier, tr in tier_reports.items():
        dd_ok = "❌ 击穿红线" if tr["dd_cap_breached"] else "✅ 严守红线"
        res_s = f"{tr['restricted_weight_pct']:.1f}%" + (f" ({','.join(tr['restricted_codes'])})" if tr["restricted_codes"] else "")
        lines.append(
            f"| **{tier}** | `{tr['max_drawdown_pct']:.2f}%` | `{tr['dd_redline_pct']:.1f}%` | {dd_ok} | "
            f"{tr['current_underwater_days']} 日 | {tr['max_underwater_days']} 日 | {res_s} |"
        )

    lines.extend([
        "",
        "## 四、投顾大脑市场信号事后回检",
        "",
        f"- **20 交易日方向回检**：{sig_20['note']}" + (f"，事后一致率 **`{sig_20['hit_rate_pct']:.1f}%`**" if sig_20["hit_rate_pct"] is not None else ""),
        f"- **60 交易日方向回检**：{sig_60['note']}" + (f"，事后一致率 **`{sig_60['hit_rate_pct']:.1f}%`**" if sig_60["hit_rate_pct"] is not None else ""),
        "",
        "## 五、策略版本分段留痕（零涂改历史对照）",
        "",
        "| 策略版本 | Git SHA | 运行区间 | 交易日数 | 各档区间真实收益 |",
        "| :-: | :-: | :-: | :-: | :--- |",
    ])
    for seg in segments:
        t_str = " / ".join(f"{k}:{v:+.2f}%" for k, v in seg["tier_returns_pct"].items())
        lines.append(f"| `v{seg['strategy_version']}` | `{seg['git_sha']}` | `{seg['start_date']} ~ {seg['end_date']}` | {seg['days']} | {t_str} |")

    md_text = "\n".join(lines) + "\n"
    payload = {
        "status": "ok",
        "generated_at": now_str,
        "live_forward_days": n_days,
        "maturity_stage": stage_code,
        "maturity_banner": stage_banner,
        "chain_verified": True,
        "head_sha256": chain.get("head_sha256"),
        "benchmarks_return_pct": {"hs300": hs_tot, "bond": bond_tot, "bench_30_70": b3070_tot, "equal_weight": eqw_tot},
        "tiers": tier_reports,
        "signal_hit_20d": sig_20,
        "signal_hit_60d": sig_60,
        "version_segments": segments,
        "markdown": md_text,
    }

    if output_md_path is not None:
        output_md_path.parent.mkdir(parents=True, exist_ok=True)
        output_md_path.write_text(md_text, encoding="utf-8")
    if output_json_path is not None:
        output_json_path.parent.mkdir(parents=True, exist_ok=True)
        clean_json = {k: v for k, v in payload.items() if k != "markdown"}
        output_json_path.write_text(json.dumps(clean_json, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Generate AGY2 Live Profitability Verdict Report from SHA256 OOS Ledger")
    parser.add_argument("--data-dir", type=str, default=str(ROOT_DIR / "data"))
    parser.add_argument("--ledger-path", type=str, default="")
    parser.add_argument("--output-md", type=str, default="")
    parser.add_argument("--output-json", type=str, default="")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir).resolve()
    ledger_path = Path(args.ledger_path).resolve() if args.ledger_path else (data_dir / "processed" / "forward_oos_ledger.jsonl")
    out_md = Path(args.output_md).resolve() if args.output_md else (data_dir / "reports" / "live_verdict_report.md")
    out_json = Path(args.output_json).resolve() if args.output_json else (data_dir / "reports" / "live_verdict_report.json")

    res = generate_live_verdict_report(
        ledger_path=ledger_path,
        data_dir=data_dir,
        output_md_path=out_md,
        output_json_path=out_json,
    )
    print(json.dumps({k: v for k, v in res.items() if k != "markdown"}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
