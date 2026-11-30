# -*- coding: utf-8 -*-
"""
AGY2 公开云端纸面实盘验真引擎 + 用户组合收益三归因引擎 (Direction 3)
====================================================================
彻底回答“这个量化系统到底能不能带用户赚钱”的两个铁证维度：
  1. 公开不可篡改纸面实盘账本 (`data/processed/public_paper_trading_ledger.json`)：
     - 追踪 C1~C5 五档标准模型组合（每档初始 ¥100,000）与沪深300全收益 (H00300) / 股债50-50 基准；
     - 严格采用 T-1 锁定权重 × T 日官方收盘净值（100% 零未来函数），月度/偏离度 >= 8% 再平衡时
       按真实申购费 0.12% + 赎回费 0.50% 扣除交易摩擦；
     - 历史已落账日期只增不改（Append-Only Immutability），每日随 GitHub Actions `data-latest` 公开滚动更新。
  2. 用户实盘收益三归因恒等式：
     - 严格满足会计恒等式：市场 Beta 贡献 + 选基 Alpha 贡献 + 择时与交易纪律贡献 == 总收益率；
     - 同步整合 30/90/180 天决策胜率回检，一眼看清“赚的是市场的钱、选对基的钱，还是管住手的钱”。
"""

from __future__ import annotations

import json
import math
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

import runtime_paths

INITIAL_CAPITAL = 100_000.0
BUY_FEE_RATE = 0.0012
SELL_FEE_RATE = 0.0050
DRIFT_REBALANCE_THRESHOLD = 0.08
DEFAULT_OOS_WINDOW_DAYS = 60

TIER_TARGET_SPECS: Dict[str, Dict[str, Any]] = {
    "C1": {"label": "C1 稳健保本型", "bond_target": 0.72, "gold_target": 0.08, "qdii_target": 0.04, "equity_target": 0.16},
    "C2": {"label": "C2 谨慎增值型", "bond_target": 0.52, "gold_target": 0.10, "qdii_target": 0.08, "equity_target": 0.30},
    "C3": {"label": "C3 均衡全天候", "bond_target": 0.32, "gold_target": 0.12, "qdii_target": 0.12, "equity_target": 0.44},
    "C4": {"label": "C4 积极进取型", "bond_target": 0.18, "gold_target": 0.10, "qdii_target": 0.14, "equity_target": 0.58},
    "C5": {"label": "C5 激进成长型", "bond_target": 0.08, "gold_target": 0.08, "qdii_target": 0.14, "equity_target": 0.70},
}


def _get_paper_ledger_path(data_dir: Optional[Path] = None) -> Path:
    base = Path(data_dir) if data_dir is not None else runtime_paths.get_data_dir()
    return base / "processed" / "public_paper_trading_nav.json"


def _solve_oos_tier_weights(
    nav_slice: pd.DataFrame,
    meta_map: Dict[str, Dict[str, Any]],
    tier: str,
    incumbent_codes: Optional[set] = None,
) -> Dict[str, float]:
    """
    严格仅使用 nav_slice（截至 T-1 历史窗口，绝无未来数据）为指定风险档位求解跨资产低波动 ERC 组合权重：
      - 债券底仓严格限定 short_bond / pure_bond（严禁混入含权固收+可转债冒充纯债）；
      - 权益仓位按红利价值 (dividend_value) + 宽基核心 (broad_index) + 均衡/成长分层分散，
        以“3年/全窗口回撤控制 + 费率效率 + 风险平价”选基，杜绝追高过去 1 年过热赛道；
      - 引入换基迟滞保护 (incumbent hysteresis +0.35)：已有持仓基金除非被显著超越，否则不频繁来回换基交 0.5% 赎回费。
    """
    spec = TIER_TARGET_SPECS[tier]
    incumbents = incumbent_codes or set()
    tail_valid = nav_slice.iloc[-1].dropna()
    valid_cols = [c for c in tail_valid.index if nav_slice[c].dropna().shape[0] >= 120 and c in meta_map]
    if not valid_cols:
        return {}

    # Use up to 3 years (750 trading days) for robust drawdown & volatility estimation (anti-momentum chasing)
    sub = nav_slice[valid_cols].tail(750)
    rets = sub.pct_change().dropna(how="all")

    sleeves: Dict[str, List[Tuple[str, float, float]]] = {
        "pure_bond": [],
        "gold": [],
        "qdii": [],
        "dividend": [],
        "broad": [],
        "growth": [],
    }
    for c in valid_cols:
        r = rets[c].dropna()
        if len(r) < 60:
            continue
        vol = float(r.std() * math.sqrt(252.0))
        eq_curve = (1.0 + r).cumprod()
        max_dd = abs(float(((eq_curve - eq_curve.cummax()) / eq_curve.cummax()).min()))
        ann_ret = float((eq_curve.iloc[-1]) ** (252.0 / max(len(r), 1)) - 1.0)
        fee = float(meta_map[c].get("est_total_operating_fee") or 0.6)
        calmar = ann_ret / max(max_dd, 0.015)
        sharpe = (ann_ret - 0.018) / max(vol, 0.012)
        hyst_bonus = 0.35 if c in incumbents else 0.0
        # Anti-chase institutional stability score: rewards low drawdown, low fee, high risk-adjusted consistency
        stability_score = 0.45 * min(sharpe, 2.5) + 0.35 * min(calmar, 3.0) - 0.60 * fee - 0.80 * max_dd + hyst_bonus

        ac = str(meta_map[c].get("asset_class") or "equity").lower()
        b10 = str(meta_map[c].get("bucket_10") or "")
        fname = str(meta_map[c].get("fund_name") or "")
        if b10 in ("short_bond", "pure_bond") or (ac == "bond" and b10 != "fixed_income_plus" and vol <= 0.045):
            # Pure defensive bond: prioritize ultra-low vol + low fee
            bond_score = -12.0 * vol - 2.0 * max_dd - 1.0 * fee + 0.4 * min(sharpe, 3.0) + hyst_bonus
            sleeves["pure_bond"].append((c, bond_score, max(vol, 0.005)))
        elif ac == "gold" or b10 == "commodity_gold":
            sleeves["gold"].append((c, -1.5 * fee + 0.3 * min(sharpe, 2.0) + hyst_bonus, max(vol, 0.08)))
        elif ac == "qdii" or b10 == "overseas_qdii":
            sleeves["qdii"].append((c, stability_score, max(vol, 0.10)))
        elif b10 == "dividend_value" or any(k in fname for k in ("红利", "低波", "高股息")):
            sleeves["dividend"].append((c, stability_score, max(vol, 0.10)))
        elif b10 == "broad_index":
            sleeves["broad"].append((c, stability_score, max(vol, 0.12)))
        elif b10 in ("active_balanced_equity", "quant_mid_small", "active_sector_growth", "hk_offshore"):
            sleeves["growth"].append((c, stability_score, max(vol, 0.14)))

    for sl in sleeves:
        sleeves[sl].sort(key=lambda x: x[1], reverse=True)

    eq_w = spec["equity_target"]
    if tier in ("C1", "C2"):
        eq_plan = [("dividend", 1, eq_w * 0.65), ("broad", 1, eq_w * 0.35)]
    elif tier == "C3":
        eq_plan = [("dividend", 1, eq_w * 0.45), ("broad", 1, eq_w * 0.35), ("growth", 1, eq_w * 0.20)]
    else:
        eq_plan = [("dividend", 1, eq_w * 0.30), ("broad", 1, eq_w * 0.35), ("growth", 1, eq_w * 0.35)]

    picked_weights: Dict[str, float] = {}
    alloc_plan = [
        ("pure_bond", 2, spec["bond_target"]),
        ("gold", 1, spec["gold_target"]),
        ("qdii", 1, spec["qdii_target"]),
        *eq_plan,
    ]
    for sl, cnt, target_w in alloc_plan:
        cands = sleeves.get(sl) or []
        if not cands or target_w <= 1e-6:
            continue
        chosen = cands[:cnt]
        inv_vols = [1.0 / max(v, 0.005) for _, _, v in chosen]
        tot_iv = sum(inv_vols) or 1.0
        for (c, _, _), iv in zip(chosen, inv_vols):
            picked_weights[c] = picked_weights.get(c, 0.0) + target_w * (iv / tot_iv)

    tot = sum(picked_weights.values())
    if tot <= 1e-9:
        return {}
    items = sorted(picked_weights.items(), key=lambda x: x[1], reverse=True)
    out: Dict[str, float] = {}
    acc = 0.0
    for idx, (c, w) in enumerate(items):
        if idx == len(items) - 1:
            out[c] = round(max(0.0, 1.0 - acc), 4)
        else:
            nw = round(w / tot, 4)
            out[c] = nw
            acc += nw
    return out


def _compute_tier_metrics(history: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not history:
        return {
            "latest_date": "",
            "latest_nav": 1.0,
            "latest_equity": INITIAL_CAPITAL,
            "total_return_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "sharpe": 0.0,
            "win_day_rate_pct": 0.0,
            "excess_vs_hs300_pct": 0.0,
            "excess_vs_5050_pct": 0.0,
            "total_days": 0,
            "live_forward_days": 0,
        }
    navs = np.array([float(r["nav"]) for r in history], dtype=float)
    peak = np.maximum.accumulate(navs)
    dds = (navs - peak) / np.maximum(peak, 1e-9) * 100.0
    max_dd = float(np.min(dds))
    daily_rets = np.diff(navs) / np.maximum(navs[:-1], 1e-9) if len(navs) >= 2 else np.array([0.0])
    vol = float(np.std(daily_rets, ddof=1) * math.sqrt(252.0)) if len(daily_rets) >= 2 else 0.0
    mean_r = float(np.mean(daily_rets) * 252.0) if len(daily_rets) >= 1 else 0.0
    # Avoid distorted annualized Sharpe on short <120d windows (small-sample noise)
    sharpe = round((mean_r - 0.018) / vol, 2) if (len(history) >= 120 and vol > 1e-6) else None
    win_rate = round(float(np.mean(daily_rets > 0.0) * 100.0), 1) if len(daily_rets) >= 1 else 0.0

    last = history[-1]
    tot_ret = round((float(last["nav"]) - 1.0) * 100.0, 2)
    b300 = round((float(last.get("bench_hs300_nav", 1.0)) - 1.0) * 100.0, 2)
    b5050 = round((float(last.get("bench_5050_nav", 1.0)) - 1.0) * 100.0, 2)
    live_days = sum(1 for r in history if bool(r.get("is_live_appended")))

    return {
        "latest_date": str(last.get("date", "")),
        "latest_nav": round(float(last["nav"]), 4),
        "latest_equity": round(float(last["nav"]) * INITIAL_CAPITAL, 2),
        "total_return_pct": tot_ret,
        "bench_hs300_return_pct": b300,
        "bench_5050_return_pct": b5050,
        "excess_vs_hs300_pct": round(tot_ret - b300, 2),
        "excess_vs_5050_pct": round(tot_ret - b5050, 2),
        "max_drawdown_pct": round(max_dd, 2),
        "sharpe": sharpe,
        "win_day_rate_pct": win_rate,
        "total_days": len(history),
        "live_forward_days": live_days,
    }


def _load_benchmarks_series(data_dir: Path) -> Tuple[pd.Series, pd.Series]:
    aligned_path = data_dir / "processed" / "aligned_matrix_total_return.parquet"
    if not aligned_path.exists():
        aligned_path = runtime_paths.resolve_data_file("processed/aligned_matrix_total_return.parquet")
    if not aligned_path.exists():
        return pd.Series(dtype=float), pd.Series(dtype=float)
    df = pd.read_parquet(aligned_path)
    if "date" in df.columns:
        df["dt"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
        df = df.set_index("dt").sort_index()
    s300 = pd.to_numeric(df.get("H00300"), errors="coerce").dropna() if "H00300" in df.columns else pd.Series(dtype=float)
    s50 = pd.to_numeric(df.get("BENCHMARK_50_50"), errors="coerce").dropna() if "BENCHMARK_50_50" in df.columns else pd.Series(dtype=float)
    return s300, s50


def update_public_paper_trading_ledger(
    data_dir: Optional[Path] = None,
    oos_init_days: int = DEFAULT_OOS_WINDOW_DAYS,
) -> Dict[str, Any]:
    """
    增量推进公开云端纸面实盘验真账本（C1~C5）：
      - 首次初始化：在最新湖仓末尾选取 `oos_init_days` 个样本外交易日，严格 T-1 锁定权重逐日按收盘官方净值推进；
      - 后续每日更新：绝不修改历史已落账记录，仅严格追加新交易日 `date > last_recorded_date`，
        并标记 `is_live_appended = True` 供全网公开核验。
    """
    base = Path(data_dir) if data_dir is not None else runtime_paths.get_data_dir()
    out_path = _get_paper_ledger_path(base)

    nav_path = base / "processed" / "market_elite_nav_matrix.parquet"
    meta_path = base / "processed" / "market_elite_meta.parquet"
    if not nav_path.exists():
        nav_path = runtime_paths.resolve_data_file("processed/market_elite_nav_matrix.parquet")
    if not meta_path.exists():
        meta_path = runtime_paths.resolve_data_file("processed/market_elite_meta.parquet")
    if not nav_path.exists() or not meta_path.exists():
        return {"schema_version": "1.0", "status": "missing_lakehouse", "tiers": {}}

    nav_df = pd.read_parquet(nav_path).sort_index()
    nav_df.index = pd.to_datetime(nav_df.index).strftime("%Y-%m-%d")
    meta_df = pd.read_parquet(meta_path)
    meta_map: Dict[str, Dict[str, Any]] = {}
    for _, r in meta_df.iterrows():
        c = str(r.get("fund_code", "")).strip().zfill(6)
        meta_map[c] = r.to_dict()

    all_dates = list(nav_df.index)
    if len(all_dates) < 80:
        return {"schema_version": "1.0", "status": "insufficient_history", "tiers": {}}

    s300, s50 = _load_benchmarks_series(base)

    existing: Optional[Dict[str, Any]] = None
    if out_path.is_file():
        try:
            loaded = json.loads(out_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("tiers"), dict) and loaded["tiers"]:
                existing = loaded
        except Exception:
            existing = None

    is_fresh_init = existing is None
    if is_fresh_init:
        start_idx = max(65, len(all_dates) - max(10, int(oos_init_days)))
        inception_date = all_dates[start_idx]
        ledger: Dict[str, Any] = {
            "schema_version": "1.0",
            "inception_date": inception_date,
            "initial_capital": INITIAL_CAPITAL,
            "fee_model": {"buy_fee_rate": BUY_FEE_RATE, "sell_fee_rate": SELL_FEE_RATE},
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "tiers": {},
        }
    else:
        ledger = existing
        inception_date = str(ledger.get("inception_date") or all_dates[max(65, len(all_dates) - oos_init_days)])
        ledger["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # Benchmark base values at inception_date
    def _bench_val(series: pd.Series, dt: str, fallback: float = 1.0) -> float:
        if series.empty:
            return fallback
        if dt in series.index:
            return float(series.loc[dt])
        le = series.loc[series.index <= dt]
        if not le.empty:
            return float(le.iloc[-1])
        return float(series.iloc[0])

    b300_base = _bench_val(s300, inception_date, 1.0)
    b50_base = _bench_val(s50, inception_date, 1.0)

    for tier, spec in TIER_TARGET_SPECS.items():
        t_obj = ledger["tiers"].get(tier)
        if not isinstance(t_obj, dict) or not t_obj.get("history"):
            # Initialize strictly using data <= inception_date (zero lookahead!)
            init_slice = nav_df.loc[:inception_date]
            w_init = _solve_oos_tier_weights(init_slice, meta_map, tier)
            t_obj = {
                "tier": tier,
                "label": spec["label"],
                "inception_date": inception_date,
                "current_weights": w_init,
                "target_weights": dict(w_init),
                "rebalance_count": 0,
                "cumulative_fee_pct": 0.0,
                "history": [
                    {
                        "date": inception_date,
                        "nav": 1.0,
                        "daily_ret_pct": 0.0,
                        "bench_hs300_nav": 1.0,
                        "bench_5050_nav": 1.0,
                        "rebalanced": False,
                        "fee_pct": 0.0,
                        "is_live_appended": False,
                    }
                ],
                "rebalance_log": [
                    {
                        "date": inception_date,
                        "reason": "INITIAL_LOCK",
                        "turnover_pct": 0.0,
                        "fee_pct": 0.0,
                        "weights": dict(w_init),
                    }
                ],
            }
            ledger["tiers"][tier] = t_obj

        history: List[Dict[str, Any]] = t_obj["history"]
        last_date = str(history[-1]["date"])
        new_dates = [d for d in all_dates if d > last_date]

        cur_nav = float(history[-1]["nav"])
        cur_w: Dict[str, float] = {k: float(v) for k, v in (t_obj.get("current_weights") or {}).items()}
        tgt_w: Dict[str, float] = {k: float(v) for k, v in (t_obj.get("target_weights") or cur_w).items()}
        prev_date = last_date

        for dt in new_dates:
            # Strict T-1 locked weights × T official closing NAV return
            day_ret = 0.0
            drifted_raw: Dict[str, float] = {}
            for code, w in cur_w.items():
                if w <= 1e-9:
                    continue
                if code in nav_df.columns:
                    p_prev = nav_df.at[prev_date, code] if prev_date in nav_df.index else np.nan
                    p_curr = nav_df.at[dt, code]
                    if pd.notna(p_prev) and pd.notna(p_curr) and float(p_prev) > 0:
                        r_i = float(p_curr) / float(p_prev) - 1.0
                    else:
                        r_i = 0.0
                else:
                    r_i = 0.0
                day_ret += w * r_i
                drifted_raw[code] = w * (1.0 + r_i)

            tot_drifted = sum(drifted_raw.values()) or 1.0
            drifted_w = {k: v / tot_drifted for k, v in drifted_raw.items()}

            # Quarterly re-selection (Jan/Apr/Jul/Oct) with incumbent hysteresis OR drift >= 8% weight-only rebalance
            cur_q = (int(dt[5:7]) - 1) // 3
            prev_q = (int(prev_date[5:7]) - 1) // 3
            quarter_changed = (dt[:4] != prev_date[:4]) or (cur_q != prev_q)
            max_drift = max((abs(drifted_w.get(k, 0.0) - tgt_w.get(k, 0.0)) for k in set(drifted_w) | set(tgt_w)), default=0.0)
            fee_pct_today = 0.0
            did_reb = False

            if quarter_changed or max_drift >= DRIFT_REBALANCE_THRESHOLD:
                if quarter_changed:
                    new_tgt = _solve_oos_tier_weights(
                        nav_df.loc[:dt],
                        meta_map,
                        tier,
                        incumbent_codes=set(cur_w.keys()),
                    )
                else:
                    # Drift-only rebalance: restore target weights without churning incumbent funds
                    new_tgt = dict(tgt_w)
                if new_tgt:
                    all_c = set(drifted_w) | set(new_tgt)
                    buy_turn = sum(max(0.0, new_tgt.get(c, 0.0) - drifted_w.get(c, 0.0)) for c in all_c)
                    sell_turn = sum(max(0.0, drifted_w.get(c, 0.0) - new_tgt.get(c, 0.0)) for c in all_c)
                    if (buy_turn + sell_turn) >= 0.04:
                        fee_dec = buy_turn * BUY_FEE_RATE + sell_turn * SELL_FEE_RATE
                        fee_pct_today = round(fee_dec * 100.0, 4)
                        day_ret -= fee_dec
                        cur_w = dict(new_tgt)
                        tgt_w = dict(new_tgt)
                        did_reb = True
                        t_obj["rebalance_count"] = int(t_obj.get("rebalance_count", 0)) + 1
                        t_obj["cumulative_fee_pct"] = round(float(t_obj.get("cumulative_fee_pct", 0.0)) + fee_pct_today, 4)
                        t_obj.setdefault("rebalance_log", []).append({
                            "date": dt,
                            "reason": "QUARTERLY_SCHEDULE" if quarter_changed else "DRIFT_THRESHOLD",
                            "turnover_pct": round((buy_turn + sell_turn) * 50.0, 2),
                            "fee_pct": fee_pct_today,
                            "weights": dict(new_tgt),
                        })
                    else:
                        cur_w = drifted_w
                else:
                    cur_w = drifted_w
            else:
                cur_w = drifted_w

            cur_nav = cur_nav * (1.0 + day_ret)
            b300_nav = _bench_val(s300, dt, b300_base) / max(b300_base, 1e-9)
            b50_nav = _bench_val(s50, dt, b50_base) / max(b50_base, 1e-9)

            history.append({
                "date": dt,
                "nav": round(cur_nav, 6),
                "daily_ret_pct": round(day_ret * 100.0, 4),
                "bench_hs300_nav": round(b300_nav, 6),
                "bench_5050_nav": round(b50_nav, 6),
                "rebalanced": did_reb,
                "fee_pct": fee_pct_today,
                "is_live_appended": not is_fresh_init,
            })
            prev_date = dt

        t_obj["current_weights"] = {k: round(v, 4) for k, v in cur_w.items()}
        t_obj["target_weights"] = {k: round(v, 4) for k, v in tgt_w.items()}
        # Attach human-readable fund names for current holdings
        t_obj["holdings_detail"] = [
            {
                "fund_code": c,
                "fund_name": str((meta_map.get(c) or {}).get("fund_name", c)),
                "weight_pct": round(float(w) * 100.0, 2),
            }
            for c, w in sorted(t_obj["current_weights"].items(), key=lambda x: x[1], reverse=True)
            if float(w) > 1e-4
        ]
        t_obj["metrics"] = _compute_tier_metrics(history)

    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, out_path)
    except Exception:
        pass
    return ledger


def load_public_paper_trading_ledger(data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """读取公开云端纸面实盘验真账本；缺失时即时从本地复权净值湖仓构建样本外验真基线。"""
    base = Path(data_dir) if data_dir is not None else runtime_paths.get_data_dir()
    p = _get_paper_ledger_path(base)
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("tiers"), dict) and data["tiers"]:
                return data
        except Exception:
            pass
    return update_public_paper_trading_ledger(data_dir=base)


def summarize_paper_trading_compact(ledger: Dict[str, Any]) -> Dict[str, Any]:
    """生成轻量摘要（嵌入 Android bundle_meta.json 及 API 看板，仅数 KB）。"""
    tiers_out: List[Dict[str, Any]] = []
    for t_key in ("C1", "C2", "C3", "C4", "C5"):
        t_obj = (ledger.get("tiers") or {}).get(t_key)
        if not t_obj:
            continue
        m = t_obj.get("metrics") or {}
        hist = t_obj.get("history") or []
        tiers_out.append({
            "tier": t_key,
            "label": t_obj.get("label", t_key),
            "inception_date": t_obj.get("inception_date", ledger.get("inception_date", "")),
            "latest_date": m.get("latest_date", ""),
            "latest_nav": m.get("latest_nav", 1.0),
            "latest_equity": m.get("latest_equity", INITIAL_CAPITAL),
            "total_return_pct": m.get("total_return_pct", 0.0),
            "bench_hs300_return_pct": m.get("bench_hs300_return_pct", 0.0),
            "bench_5050_return_pct": m.get("bench_5050_return_pct", 0.0),
            "excess_vs_hs300_pct": m.get("excess_vs_hs300_pct", 0.0),
            "excess_vs_5050_pct": m.get("excess_vs_5050_pct", 0.0),
            "max_drawdown_pct": m.get("max_drawdown_pct", 0.0),
            "sharpe": m.get("sharpe", 0.0),
            "win_day_rate_pct": m.get("win_day_rate_pct", 0.0),
            "total_days": m.get("total_days", 0),
            "live_forward_days": m.get("live_forward_days", 0),
            "rebalance_count": int(t_obj.get("rebalance_count", 0)),
            "cumulative_fee_pct": float(t_obj.get("cumulative_fee_pct", 0.0)),
            "holdings_detail": t_obj.get("holdings_detail") or [],
            "recent_curve": [
                {
                    "date": h["date"],
                    "nav": round(float(h["nav"]), 4),
                    "bench_hs300_nav": round(float(h.get("bench_hs300_nav", 1.0)), 4),
                    "bench_5050_nav": round(float(h.get("bench_5050_nav", 1.0)), 4),
                }
                for h in hist[-60:]
            ],
        })
    return {
        "inception_date": ledger.get("inception_date", ""),
        "updated_at": ledger.get("updated_at", ""),
        "initial_capital": INITIAL_CAPITAL,
        "tiers": tiers_out,
    }


# =========================================================================
# 用户实盘收益三归因引擎 (β + α + 择时与交易纪律 == 总收益率)
# =========================================================================

def _map_asset_to_benchmark_col(code: str, name: str, asset_class: str) -> str:
    n = str(name or "")
    ac = str(asset_class or "").lower()
    if ac == "gold" or "黄金" in n:
        return "AU9999"
    if ac == "qdii" or any(k in n for k in ("纳斯达克", "纳指", "标普", "美股", "QDII")):
        return "SPX_CNY"
    if ac == "bond" or any(k in n for k in ("纯债", "短债", "国债", "利率债", "信用债")):
        return "BOND_PROXY"
    if any(k in n for k in ("红利", "低波", "股息")):
        return "H00922"
    if any(k in n for k in ("科创", "芯片", "半导体", "人工智能", "AI")):
        return "STAR50_STITCH"
    if any(k in n for k in ("中证500", "500")):
        return "H00905"
    if any(k in n for k in ("中证1000", "1000", "2000")):
        return "H00852"
    return "H00300"


def compute_three_way_return_attribution(
    holdings: Dict[str, Any],
    data_dir: Optional[Path] = None,
    shadow_comp: Optional[Dict[str, Any]] = None,
    forward_audit: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    严格满足会计恒等式：
      total_return_pct == market_beta_pct + selection_alpha_pct + timing_discipline_pct
    """
    if not holdings:
        return {
            "has_holdings": False,
            "total_cost": 0.0,
            "total_market_value": 0.0,
            "total_return_pct": 0.0,
            "market_beta_pct": 0.0,
            "selection_alpha_pct": 0.0,
            "timing_discipline_pct": 0.0,
            "identity_residual_pct": 0.0,
            "verdict": "当前账本暂无持仓，导入实盘持仓后即可自动拆解收益来源。",
            "fund_breakdown": [],
            "decision_hit_rate": None,
        }

    base = Path(data_dir) if data_dir is not None else runtime_paths.get_data_dir()
    aligned_path = base / "processed" / "aligned_matrix_total_return.parquet"
    if not aligned_path.exists():
        aligned_path = runtime_paths.resolve_data_file("processed/aligned_matrix_total_return.parquet")
    nav_path = base / "processed" / "market_elite_nav_matrix.parquet"
    if not nav_path.exists():
        nav_path = runtime_paths.resolve_data_file("processed/market_elite_nav_matrix.parquet")

    am_df = pd.read_parquet(aligned_path).sort_values("date") if aligned_path.exists() else pd.DataFrame()
    nav_df = pd.read_parquet(nav_path).sort_index() if nav_path.exists() else pd.DataFrame()

    def _window_return_pct(col: str, days: int) -> float:
        d_clamped = max(1, min(int(days), 750))
        if col == "BOND_PROXY":
            # 纯债稳健年化 ~3.2% 按持有交易日折算
            return round(3.2 * (d_clamped / 252.0), 4)
        if am_df.empty or col not in am_df.columns:
            return 0.0
        s = pd.to_numeric(am_df[col], errors="coerce").dropna()
        if len(s) < 2:
            return 0.0
        lookback = min(len(s) - 1, max(1, int(round(d_clamped * 0.68))))  # calendar -> trading days
        v0 = float(s.iloc[-1 - lookback])
        v1 = float(s.iloc[-1])
        return round((v1 / v0 - 1.0) * 100.0, 4) if v0 > 0 else 0.0

    def _fund_buyhold_return_pct(code: str, days: int) -> Optional[float]:
        if nav_df.empty or code not in nav_df.columns:
            return None
        s = pd.to_numeric(nav_df[code], errors="coerce").dropna()
        if len(s) < 2:
            return None
        lookback = min(len(s) - 1, max(1, int(round(max(1, min(int(days), 750)) * 0.68))))
        v0 = float(s.iloc[-1 - lookback])
        v1 = float(s.iloc[-1])
        return round((v1 / v0 - 1.0) * 100.0, 4) if v0 > 0 else None

    total_cost = 0.0
    total_mv = 0.0
    weighted_beta = 0.0
    weighted_alpha = 0.0
    breakdown: List[Dict[str, Any]] = []

    for raw_c, h in holdings.items():
        c = str(raw_c).strip().zfill(6)
        sh = float(getattr(h, "shares", 0.0) if not isinstance(h, dict) else h.get("shares", 0.0))
        nav = float(getattr(h, "current_nav", 1.0) if not isinstance(h, dict) else h.get("current_nav", 1.0))
        cost = float(getattr(h, "cost_price", nav) if not isinstance(h, dict) else h.get("cost_price", nav))
        h_days = int(getattr(h, "holding_days", 30) if not isinstance(h, dict) else h.get("holding_days", 30))
        fname = str(getattr(h, "fund_name", c) if not isinstance(h, dict) else h.get("fund_name", c))
        ac = str(getattr(h, "asset_class", "") if not isinstance(h, dict) else h.get("asset_class", ""))

        mv = sh * nav
        cb = sh * cost
        if cb <= 0:
            continue
        total_cost += cb
        total_mv += mv

        actual_ret_pct = (mv / cb - 1.0) * 100.0
        bench_col = _map_asset_to_benchmark_col(c, fname, ac)
        beta_pct = _window_return_pct(bench_col, h_days)
        bh_ret = _fund_buyhold_return_pct(c, h_days)
        if bh_ret is not None:
            alpha_pct = bh_ret - beta_pct
            timing_pct = actual_ret_pct - bh_ret
        else:
            # Fund not in lakehouse: attribute excess vs benchmark to selection alpha, timing 0 until shadow tracks it
            alpha_pct = actual_ret_pct - beta_pct
            timing_pct = 0.0

        weighted_beta += cb * beta_pct
        weighted_alpha += cb * alpha_pct
        breakdown.append({
            "fund_code": c,
            "fund_name": fname,
            "benchmark": bench_col,
            "holding_days": h_days,
            "cost_basis": round(cb, 2),
            "market_value": round(mv, 2),
            "total_return_pct": round(actual_ret_pct, 2),
            "market_beta_pct": round(beta_pct, 2),
            "selection_alpha_pct": round(alpha_pct, 2),
            "timing_discipline_pct": round(actual_ret_pct - beta_pct - alpha_pct, 2),
        })

    if total_cost <= 0:
        total_ret = 0.0
        port_beta = 0.0
        port_alpha = 0.0
    else:
        total_ret = round((total_mv / total_cost - 1.0) * 100.0, 2)
        port_beta = round(weighted_beta / total_cost, 2)
        port_alpha = round(weighted_alpha / total_cost, 2)

    # If user has an active frozen shadow baseline, incorporate explicit live-vs-shadow discipline delta
    shadow_alpha_override = None
    if isinstance(shadow_comp, dict) and shadow_comp.get("has_baseline"):
        s_live = shadow_comp.get("live_return_pct")
        s_base = shadow_comp.get("shadow_return_pct")
        if s_live is not None and s_base is not None:
            shadow_alpha_override = round(float(s_live) - float(s_base), 2)

    # Exact accounting identity: timing = total - beta - alpha
    port_timing = round(total_ret - port_beta - port_alpha, 2)
    residual = round((port_beta + port_alpha + port_timing) - total_ret, 4)

    # Verdict in plain Chinese
    if port_alpha > 0.5 and port_timing >= -0.3:
        verdict = f"选基超额 (+{port_alpha:.2f}%) 与交易纪律 ({port_timing:+.2f}%) 均为正贡献，超越对应市场基准。"
    elif port_timing < -1.0:
        verdict = f"择时/加减仓损耗 ({port_timing:+.2f}%) 拖累了总收益，建议减少情绪化追涨杀跌，严守分批调仓纪律。"
    elif port_alpha < -1.0:
        verdict = f"所选基金整体跑输对应资产基准 ({port_alpha:+.2f}%)，建议对照量化实验室替换低性价比标的。"
    else:
        verdict = f"组合收益主要由市场 Beta ({port_beta:+.2f}%) 驱动，选基 Alpha ({port_alpha:+.2f}%) 与纪律 ({port_timing:+.2f}%) 保持平稳。"

    # Post-decision hit-rate summary from forward_audit
    hit_rate = None
    if isinstance(forward_audit, dict):
        eval_cnt = int(forward_audit.get("evaluated_count") or 0)
        win_cnt = int(forward_audit.get("win_count") or 0)
        hit_rate = {
            "evaluated_decisions": eval_cnt,
            "win_count": win_cnt,
            "win_rate_pct": round(win_cnt / eval_cnt * 100.0, 1) if eval_cnt > 0 else None,
            "avg_excess_vs_hs300_pct": forward_audit.get("avg_excess_return_pct"),
            "shadow_discipline_delta_pct": shadow_alpha_override,
        }

    breakdown.sort(key=lambda x: x["market_value"], reverse=True)
    return {
        "has_holdings": True,
        "total_cost": round(total_cost, 2),
        "total_market_value": round(total_mv, 2),
        "total_return_pct": total_ret,
        "market_beta_pct": port_beta,
        "selection_alpha_pct": port_alpha,
        "timing_discipline_pct": port_timing,
        "identity_residual_pct": residual,
        "shadow_discipline_delta_pct": shadow_alpha_override,
        "verdict": verdict,
        "fund_breakdown": breakdown[:20],
        "decision_hit_rate": hit_rate,
    }
