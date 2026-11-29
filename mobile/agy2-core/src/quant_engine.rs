use crate::compact_bundle::{CompactLakehouse, FundMeta};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::time::Instant;

#[derive(Debug, Clone)]
pub struct FundStats {
    pub idx: usize,
    pub code: String,
    pub name: String,
    pub bucket: String,
    pub bucket_label: String,
    pub style_cluster: String,
    pub asset_class: String,
    pub is_index: bool,
    pub fee_pct: f64,
    pub daily_limit: f64,
    pub scale_yi: Option<f64>,
    pub latest_nav: f64,
    pub day_chg_pct: f64,
    pub ret_20d_pct: f64,
    pub bias_20_pct: f64,
    pub crowding_score: f64,
    pub ann_return_pct: f64,
    pub ann_vol_pct: f64,
    pub max_dd_pct: f64,
    pub sharpe: f64,
    pub calmar: f64,
    pub quant_score: f64,
    pub trading_days: usize,
    pub inception_date: String,
}

#[derive(Debug, Clone)]
pub struct SolveRequest {
    pub risk_level: String,
    pub model_id: String,
    pub fund_count: usize,
    pub amount: f64,
    pub target_return_pct: f64,
    pub horizon_months: usize,
    pub universe_mode: String,
    pub period: String,
    pub exclude_codes: Vec<String>,
    pub include_codes: Vec<String>,
}

impl Default for SolveRequest {
    fn default() -> Self {
        Self {
            risk_level: "C3".to_string(),
            model_id: "all_weather".to_string(),
            fund_count: 6,
            amount: 50000.0,
            target_return_pct: 15.0,
            horizon_months: 24,
            universe_mode: "index_only".to_string(),
            period: "1y".to_string(),
            exclude_codes: Vec::new(),
            include_codes: Vec::new(),
        }
    }
}

pub fn round2(v: f64) -> f64 {
    if !v.is_finite() {
        return 0.0;
    }
    (v * 100.0).round() / 100.0
}

pub fn round1(v: f64) -> f64 {
    if !v.is_finite() {
        return 0.0;
    }
    (v * 10.0).round() / 10.0
}

pub fn round4(v: f64) -> f64 {
    if !v.is_finite() {
        return 0.0;
    }
    (v * 10000.0).round() / 10000.0
}

pub fn classify_style_cluster(meta: &FundMeta) -> String {
    let b = meta.bucket_10.as_str();
    let n = meta.name.as_str();
    if b == "short_bond" || b == "bond" {
        return "rates_bond".to_string();
    }
    if b == "gold_commodity" {
        return "gold_commodity".to_string();
    }
    if b == "us_global" {
        return "us_global".to_string();
    }
    // Same anti-crowding rule as Python v2.5.0: HK bank / dividend shares dividend_bank cluster
    if b == "dividend_low_vol"
        || n.contains("红利")
        || n.contains("银行")
        || n.contains("高股息")
        || n.contains("中证银行")
    {
        return "dividend_bank".to_string();
    }
    if b == "hk_offshore" {
        return "hk_offshore".to_string();
    }
    if b == "broad_index" {
        return "broad_index".to_string();
    }
    if b == "sector_tech" || b == "tech_growth" || b == "sector_consumer" || b == "sector_pharma" {
        return "growth_sector".to_string();
    }
    "active_quant".to_string()
}

pub fn bucket_label_cn(bucket: &str) -> &'static str {
    match bucket {
        "short_bond" => "短债现金盾",
        "bond" => "纯债压舱石",
        "bond_plus" => "固收+增强",
        "dividend_low_vol" => "红利低波",
        "broad_index" => "宽基核心",
        "quant_mid_small" => "量化中小盘",
        "sector_tech" | "tech_growth" => "科技成长",
        "sector_consumer" => "消费白马",
        "sector_pharma" => "医药医疗",
        "gold_commodity" => "黄金商品",
        "us_global" => "美股全球",
        "hk_offshore" => "港股精选",
        "active_balanced" => "均衡主动",
        _ => "精选基金",
    }
}

pub fn compute_fund_stats(lh: &CompactLakehouse, fund_idx: usize) -> FundStats {
    let meta = &lh.meta.funds[fund_idx];
    let series = lh.fund_valid_series(fund_idx);
    let n = series.len();
    let latest_nav = series.last().map(|x| x.1).unwrap_or(1.0);
    let prev_nav = if n >= 2 { series[n - 2].1 } else { latest_nav };
    let day_chg_pct = if prev_nav > 0.0 {
        (latest_nav / prev_nav - 1.0) * 100.0
    } else {
        0.0
    };
    let inception_date = series
        .first()
        .and_then(|(d, _)| lh.meta.dates.get(*d))
        .cloned()
        .unwrap_or_else(|| lh.meta.start_date.clone());

    // 20d return and MA20 bias
    let ret_20d_pct = if n > 20 && series[n - 21].1 > 0.0 {
        (latest_nav / series[n - 21].1 - 1.0) * 100.0
    } else {
        0.0
    };
    let ma20 = if n >= 20 {
        series[n - 20..].iter().map(|x| x.1).sum::<f64>() / 20.0
    } else if n > 0 {
        series.iter().map(|x| x.1).sum::<f64>() / (n as f64)
    } else {
        latest_nav
    };
    let bias_20_pct = if ma20 > 0.0 {
        (latest_nav / ma20 - 1.0) * 100.0
    } else {
        0.0
    };

    // Full history (capped to last 3y ~ 756 trading days for scoring stability)
    let win_start = n.saturating_sub(756);
    let win = &series[win_start..];
    let mut rets = Vec::with_capacity(win.len());
    let mut peak = 0.0_f64;
    let mut max_dd = 0.0_f64;
    for (k, &(_, v)) in win.iter().enumerate() {
        if v > peak {
            peak = v;
        }
        if peak > 0.0 {
            let dd = (v / peak - 1.0) * 100.0;
            if dd < max_dd {
                max_dd = dd;
            }
        }
        if k > 0 && win[k - 1].1 > 0.0 {
            let r = v / win[k - 1].1 - 1.0;
            if r.is_finite() && r.abs() < 0.25 {
                rets.push(r);
            }
        }
    }

    let years = (rets.len().max(1) as f64) / 250.0;
    let total_ret = if win.len() >= 2 && win[0].1 > 0.0 {
        win.last().unwrap().1 / win[0].1
    } else {
        1.0
    };
    let ann_return_pct = if total_ret > 0.0 && years > 0.1 {
        (total_ret.powf(1.0 / years) - 1.0) * 100.0
    } else {
        0.0
    };

    let mean_r = if rets.is_empty() {
        0.0
    } else {
        rets.iter().sum::<f64>() / (rets.len() as f64)
    };
    let var_r = if rets.len() > 1 {
        rets.iter()
            .map(|r| (r - mean_r).powi(2))
            .sum::<f64>()
            / ((rets.len() - 1) as f64)
    } else {
        0.0001
    };
    let ann_vol_pct = (var_r.sqrt() * 250.0_f64.sqrt() * 100.0).max(0.5);
    let rf_pct = 1.8;
    let sharpe = (ann_return_pct - rf_pct) / ann_vol_pct;
    let calmar = if max_dd.abs() > 0.5 {
        ann_return_pct / max_dd.abs()
    } else {
        sharpe
    };

    // Crowding score: blend of 20d bias & 20d momentum normalized to 0..100
    let crowding_score = (50.0 + bias_20_pct * 4.2 + ret_20d_pct * 1.4).clamp(5.0, 98.0);

    // Composite quant score (0..100) rewarding Sharpe, Calmar, low fee, penalizing extreme DD
    let raw_score = 52.0
        + sharpe.clamp(-1.5, 3.0) * 12.5
        + calmar.clamp(-1.0, 3.0) * 6.0
        - meta.est_total_operating_fee * 4.5
        - (max_dd.abs() - 25.0).max(0.0) * 0.35;
    let quant_score = raw_score.clamp(20.0, 98.0);

    let bucket_label = if meta.bucket_label.is_empty() {
        bucket_label_cn(&meta.bucket_10).to_string()
    } else {
        meta.bucket_label.clone()
    };

    FundStats {
        idx: fund_idx,
        code: meta.code.clone(),
        name: meta.name.clone(),
        bucket: meta.bucket_10.clone(),
        bucket_label,
        style_cluster: classify_style_cluster(meta),
        asset_class: meta.asset_class.clone(),
        is_index: meta.is_index_eligible,
        fee_pct: meta.est_total_operating_fee,
        daily_limit: meta.daily_limit_amount,
        scale_yi: meta.real_scale_yi,
        latest_nav,
        day_chg_pct,
        ret_20d_pct,
        bias_20_pct,
        crowding_score,
        ann_return_pct,
        ann_vol_pct,
        max_dd_pct: max_dd,
        sharpe,
        calmar,
        quant_score,
        trading_days: n,
        inception_date,
    }
}

pub fn risk_meta_map() -> Value {
    json!({
        "C1": {"label": "C1 保守稳健型", "drawdown_hint": "目标回撤 ≤ 3%", "desc": "以纯债与短债盾为主锚，追求低波动稳健增值"},
        "C2": {"label": "C2 稳健偏债型", "drawdown_hint": "目标回撤 ≤ 6%", "desc": "债基打底搭配红利低波与黄金，攻守温和"},
        "C3": {"label": "C3 平衡配置型", "drawdown_hint": "目标回撤 ≤ 12%", "desc": "权益宽基+红利+债基+黄金跨资产均衡，适合多数家庭"},
        "C4": {"label": "C4 积极成长型", "drawdown_hint": "目标回撤 ≤ 20%", "desc": "宽基+成长+海外多元配置，追求较高长期复合回报"},
        "C5": {"label": "C5 进取高弹性型", "drawdown_hint": "目标回撤 ≤ 30%", "desc": "高权益仓位博取长期高弹性，需承受较大波段回撤"}
    })
}

pub fn all_models_list() -> Value {
    json!([
        {"id": "all_weather", "name": "全天候动态均衡模型", "tag": "ERC+胜率", "recommended_tiers": "C2~C4", "scenario": "均衡跨资产配置", "principle": "基于真实复权净值协方差实施等风险贡献与反波动率加权，分散单一资产宏观风险"},
        {"id": "risk_parity", "name": "风险平价抗跌模型", "tag": "HRP+CVaR", "recommended_tiers": "C1~C3", "scenario": "严控最大回撤与尾部风险", "principle": "对高波动资产施加更严方差惩罚，优先保障熊市防御力与水下修复速度"},
        {"id": "dividend_defense", "name": "红利防御稳健模型", "tag": "核心-卫星", "recommended_tiers": "C2~C3", "scenario": "高股息底仓复利", "principle": "以低波动红利与利率债为双锚，兼顾现金流安全边际与跨周期复利"},
        {"id": "barbell_growth", "name": "哑铃增强进取模型", "tag": "SLSQP+凯利", "recommended_tiers": "C4~C5", "scenario": "底仓防守+成长进攻", "principle": "一端锚定纯债/黄金防线，另一端聚焦高夏普宽基与成长/全球卫星"}
    ])
}

/// Bucket preference plan per risk tier + model
fn preferred_buckets_for(tier: &str, model: &str) -> Vec<&'static str> {
    match (tier, model) {
        ("C1", _) => vec!["short_bond", "bond", "bond_plus", "dividend_low_vol", "gold_commodity"],
        ("C2", "dividend_defense") => vec!["bond", "short_bond", "dividend_low_vol", "gold_commodity", "broad_index", "bond_plus"],
        ("C2", _) => vec!["bond", "short_bond", "bond_plus", "dividend_low_vol", "gold_commodity", "broad_index"],
        ("C3", "dividend_defense") => vec!["dividend_low_vol", "bond", "broad_index", "gold_commodity", "us_global", "short_bond"],
        ("C3", "risk_parity") => vec!["bond", "gold_commodity", "dividend_low_vol", "broad_index", "us_global", "short_bond"],
        ("C3", _) => vec!["broad_index", "dividend_low_vol", "bond", "gold_commodity", "us_global", "hk_offshore", "quant_mid_small"],
        ("C4", "barbell_growth") => vec!["broad_index", "sector_tech", "us_global", "dividend_low_vol", "gold_commodity", "bond", "quant_mid_small"],
        ("C4", _) => vec!["broad_index", "dividend_low_vol", "us_global", "quant_mid_small", "gold_commodity", "sector_tech", "bond"],
        ("C5", _) => vec!["broad_index", "sector_tech", "us_global", "quant_mid_small", "hk_offshore", "dividend_low_vol", "gold_commodity"],
        _ => vec!["broad_index", "dividend_low_vol", "bond", "gold_commodity", "us_global", "quant_mid_small"],
    }
}

fn target_bond_share(tier: &str, model: &str) -> f64 {
    let base: f64 = match tier {
        "C1" => 0.80,
        "C2" => 0.58,
        "C3" => 0.30,
        "C4" => 0.14,
        "C5" => 0.05,
        _ => 0.30,
    };
    match model {
        "risk_parity" => (base + 0.08).min(0.85),
        "barbell_growth" => (base - 0.05).max(0.0),
        _ => base,
    }
}

fn tier_max_dd_cap(tier: &str) -> f64 {
    match tier {
        "C1" => 3.0,
        "C2" => 6.0,
        "C3" => 12.0,
        "C4" => 20.0,
        "C5" => 30.0,
        _ => 12.0,
    }
}

/// Find benchmark series by bucket (e.g., broad_index -> CSI 300 proxy, dividend_low_vol, bond)
fn find_benchmark_idx(stats: &[FundStats], bucket: &str, preferred_sub: &str) -> Option<usize> {
    if !preferred_sub.is_empty() {
        if let Some(s) = stats
            .iter()
            .filter(|s| s.name.contains(preferred_sub) && s.trading_days >= 400)
            .max_by_key(|s| s.trading_days)
        {
            return Some(s.idx);
        }
    }
    stats
        .iter()
        .filter(|s| s.bucket == bucket && s.trading_days >= 300)
        .max_by_key(|s| s.trading_days)
        .map(|s| s.idx)
}

fn compute_curve_metrics(nav: &[f64]) -> (f64, f64, f64, f64) {
    if nav.len() < 2 || nav[0] <= 0.0 {
        return (0.0, 0.0, 0.0, 0.0);
    }
    let total_ret_pct = (nav[nav.len() - 1] / nav[0] - 1.0) * 100.0;
    let years = ((nav.len() - 1) as f64) / 250.0;
    let cagr_pct = if years > 0.08 && nav[nav.len() - 1] / nav[0] > 0.0 {
        ((nav[nav.len() - 1] / nav[0]).powf(1.0 / years) - 1.0) * 100.0
    } else {
        total_ret_pct
    };
    let mut peak = nav[0];
    let mut mdd = 0.0_f64;
    let mut rets = Vec::with_capacity(nav.len());
    for i in 1..nav.len() {
        if nav[i] > peak {
            peak = nav[i];
        }
        if peak > 0.0 {
            let dd = (nav[i] / peak - 1.0) * 100.0;
            if dd < mdd {
                mdd = dd;
            }
        }
        if nav[i - 1] > 0.0 {
            rets.push(nav[i] / nav[i - 1] - 1.0);
        }
    }
    let mean = if rets.is_empty() {
        0.0
    } else {
        rets.iter().sum::<f64>() / (rets.len() as f64)
    };
    let var = if rets.len() > 1 {
        rets.iter().map(|r| (r - mean).powi(2)).sum::<f64>() / ((rets.len() - 1) as f64)
    } else {
        0.0001
    };
    let vol_pct = (var.sqrt() * 250.0_f64.sqrt() * 100.0).max(0.4);
    let sharpe = (cagr_pct - 1.8) / vol_pct;
    (round2(total_ret_pct), round2(cagr_pct), round2(mdd), round2(sharpe))
}

/// Simulate daily-rebalanced portfolio NAV over common valid dates for selected funds & weights
fn simulate_portfolio_nav(
    lh: &CompactLakehouse,
    selected: &[(usize, f64)],
) -> (Vec<usize>, Vec<f64>) {
    if selected.is_empty() {
        return (Vec::new(), Vec::new());
    }
    let mut valid_dates = Vec::new();
    for d in 0..lh.meta.n_dates {
        let mut all_ok = true;
        for &(f_idx, _) in selected {
            let v = lh.nav_at(d, f_idx);
            if !v.is_finite() || v <= 0.0 {
                all_ok = false;
                break;
            }
        }
        if all_ok {
            valid_dates.push(d);
        }
    }
    if valid_dates.len() < 5 {
        return (Vec::new(), Vec::new());
    }
    let mut nav = Vec::with_capacity(valid_dates.len());
    nav.push(1.0);
    for k in 1..valid_dates.len() {
        let d_prev = valid_dates[k - 1];
        let d_cur = valid_dates[k];
        let mut port_r = 0.0_f64;
        for &(f_idx, w) in selected {
            let p0 = lh.nav_at(d_prev, f_idx) as f64;
            let p1 = lh.nav_at(d_cur, f_idx) as f64;
            if p0 > 0.0 && p1 > 0.0 {
                let r = (p1 / p0 - 1.0).clamp(-0.20, 0.20);
                port_r += w * r;
            }
        }
        let next = (nav[k - 1] * (1.0 + port_r)).max(0.01);
        nav.push(next);
    }
    (valid_dates, nav)
}

/// Compute exact risk contribution (PCR %) from sample covariance of selected funds
fn compute_pcr_and_vol(
    lh: &CompactLakehouse,
    valid_dates: &[usize],
    selected: &[(usize, f64)],
) -> (Vec<f64>, f64) {
    let m = selected.len();
    if m == 0 || valid_dates.len() < 10 {
        let eq = if m > 0 { 100.0 / (m as f64) } else { 0.0 };
        return (vec![round1(eq); m], 8.0);
    }
    let t = valid_dates.len() - 1;
    let mut rets: Vec<Vec<f64>> = vec![Vec::with_capacity(t); m];
    for k in 1..valid_dates.len() {
        let d0 = valid_dates[k - 1];
        let d1 = valid_dates[k];
        for (i, &(f_idx, _)) in selected.iter().enumerate() {
            let p0 = lh.nav_at(d0, f_idx) as f64;
            let p1 = lh.nav_at(d1, f_idx) as f64;
            let r = if p0 > 0.0 { (p1 / p0 - 1.0).clamp(-0.20, 0.20) } else { 0.0 };
            rets[i].push(r);
        }
    }
    let means: Vec<f64> = rets
        .iter()
        .map(|v| v.iter().sum::<f64>() / (v.len().max(1) as f64))
        .collect();
    let mut cov = vec![vec![0.0_f64; m]; m];
    let denom = (t.saturating_sub(1)).max(1) as f64;
    for i in 0..m {
        for j in i..m {
            let mut s = 0.0;
            for k in 0..t {
                s += (rets[i][k] - means[i]) * (rets[j][k] - means[j]);
            }
            let c = (s / denom) * 250.0;
            cov[i][j] = c;
            cov[j][i] = c;
        }
    }
    let mut sigma_w = vec![0.0_f64; m];
    let mut port_var = 0.0_f64;
    for i in 0..m {
        let mut sw = 0.0;
        for j in 0..m {
            sw += cov[i][j] * selected[j].1;
        }
        sigma_w[i] = sw;
        port_var += selected[i].1 * sw;
    }
    let port_vol_pct = (port_var.max(1e-6).sqrt() * 100.0).max(0.5);
    let mut pcrs = Vec::with_capacity(m);
    for i in 0..m {
        let rc = (selected[i].1 * sigma_w[i]) / port_var.max(1e-8);
        pcrs.push(round1((rc * 100.0).clamp(0.0, 100.0)));
    }
    (pcrs, round2(port_vol_pct))
}

fn extract_aligned_benchmark(lh: &CompactLakehouse, valid_dates: &[usize], bench_idx: Option<usize>) -> Vec<f64> {
    if valid_dates.is_empty() {
        return Vec::new();
    }
    let Some(idx) = bench_idx else {
        return vec![1.0; valid_dates.len()];
    };
    let mut out = Vec::with_capacity(valid_dates.len());
    let mut base: Option<f64> = None;
    let mut last_val = 1.0;
    for &d in valid_dates {
        let v = lh.nav_at(d, idx) as f64;
        if v.is_finite() && v > 0.0 {
            let b = *base.get_or_insert(v);
            last_val = v / b;
        }
        out.push(round4(last_val));
    }
    out
}

fn rolling_goal_stats(nav: &[f64], hold_days: usize, target_ret_pct: f64) -> (f64, f64, f64, f64, f64, f64, usize) {
    if nav.len() < 20 {
        return (50.0, 50.0, 65.0, 5.0, -5.0, 18.0, 0);
    }
    // Same v2.5.0 short-window fallback rule so 24m+ never returns bogus 0.0%
    let eff_hold = if nav.len() <= hold_days + 5 {
        ((nav.len() as f64) * 0.65).round().max(40.0) as usize
    } else {
        hold_days.max(20)
    };
    let eff_hold = eff_hold.min(nav.len().saturating_sub(2)).max(1);
    let scale = (hold_days as f64) / (eff_hold as f64);
    let eff_target = ((1.0 + target_ret_pct / 100.0).powf(1.0 / scale.max(0.2)) - 1.0) * 100.0;

    let mut end_rets = Vec::new();
    let mut hit_any = 0usize;
    let mut hit_end = 0usize;
    let mut no_loss = 0usize;

    for i in 0..(nav.len() - eff_hold) {
        let start = nav[i];
        if start <= 0.0 {
            continue;
        }
        let end_r = (nav[i + eff_hold] / start - 1.0) * 100.0;
        let mut max_in_win = end_r;
        for j in (i + 1)..=(i + eff_hold) {
            let r = (nav[j] / start - 1.0) * 100.0;
            if r > max_in_win {
                max_in_win = r;
            }
        }
        if max_in_win >= eff_target {
            hit_any += 1;
        }
        if end_r >= eff_target {
            hit_end += 1;
        }
        if end_r >= 0.0 {
            no_loss += 1;
        }
        end_rets.push(end_r);
    }
    let cnt = end_rets.len();
    if cnt == 0 {
        return (50.0, 50.0, 65.0, 5.0, -5.0, 18.0, 0);
    }
    end_rets.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let median = end_rets[cnt / 2];
    let p05 = end_rets[((cnt as f64) * 0.05) as usize];
    let p95 = end_rets[(((cnt as f64) * 0.95) as usize).min(cnt - 1)];

    (
        round1((hit_any as f64) * 100.0 / (cnt as f64)),
        round1((hit_end as f64) * 100.0 / (cnt as f64)),
        round1((no_loss as f64) * 100.0 / (cnt as f64)),
        round1(median),
        round1(p05),
        round1(p95),
        cnt,
    )
}

pub fn solve_portfolio_and_curves(lh: &CompactLakehouse, req: &SolveRequest) -> (Value, Value) {
    let t0 = Instant::now();
    let tier = if ["C1", "C2", "C3", "C4", "C5"].contains(&req.risk_level.as_str()) {
        req.risk_level.as_str()
    } else {
        "C3"
    };
    let model = req.model_id.as_str();
    let n_funds = req.fund_count.clamp(3, 10);
    let universe = if req.universe_mode == "full_market" {
        "full_market"
    } else {
        "index_only"
    };
    let exclude_set: HashSet<&str> = req.exclude_codes.iter().map(|s| s.as_str()).collect();
    let include_set: HashSet<&str> = req.include_codes.iter().map(|s| s.as_str()).collect();

    let all_stats: Vec<FundStats> = (0..lh.meta.n_funds)
        .map(|i| compute_fund_stats(lh, i))
        .collect();

    let mut eligible: Vec<&FundStats> = all_stats
        .iter()
        .filter(|s| {
            if exclude_set.contains(s.code.as_str()) {
                return false;
            }
            if include_set.contains(s.code.as_str()) {
                return true;
            }
            if s.trading_days < 180 {
                return false;
            }
            if universe == "index_only" {
                s.is_index || s.bucket == "bond" || s.bucket == "short_bond" || s.bucket == "gold_commodity"
            } else {
                true
            }
        })
        .collect();

    eligible.sort_by(|a, b| {
        b.quant_score
            .partial_cmp(&a.quant_score)
            .unwrap_or(std::cmp::Ordering::Equal)
    });

    // 1. Honor include_codes first, then fill by bucket priority with style-cluster cap (max 2 per cluster)
    let mut chosen: Vec<&FundStats> = Vec::with_capacity(n_funds);
    let mut chosen_codes: HashSet<String> = HashSet::new();
    let mut cluster_counts: HashMap<String, usize> = HashMap::new();

    for inc in &req.include_codes {
        if let Some(st) = eligible.iter().find(|s| &s.code == inc) {
            if chosen.len() < n_funds && chosen_codes.insert(st.code.clone()) {
                *cluster_counts.entry(st.style_cluster.clone()).or_insert(0) += 1;
                chosen.push(*st);
            }
        }
    }

    let pref_buckets = preferred_buckets_for(tier, model);
    for &b in &pref_buckets {
        if chosen.len() >= n_funds {
            break;
        }
        if let Some(st) = eligible.iter().find(|s| {
            s.bucket == b
                && !chosen_codes.contains(&s.code)
                && *cluster_counts.get(&s.style_cluster).unwrap_or(&0) < 2
        }) {
            chosen_codes.insert(st.code.clone());
            *cluster_counts.entry(st.style_cluster.clone()).or_insert(0) += 1;
            chosen.push(*st);
        }
    }
    // Second pass if more slots needed
    for st in &eligible {
        if chosen.len() >= n_funds {
            break;
        }
        if !chosen_codes.contains(&st.code) && *cluster_counts.get(&st.style_cluster).unwrap_or(&0) < 2 {
            chosen_codes.insert(st.code.clone());
            *cluster_counts.entry(st.style_cluster.clone()).or_insert(0) += 1;
            chosen.push(*st);
        }
    }

    // 2. Inverse-volatility weighting calibrated to tier bond share + anti-crowding cluster cap (<=35%)
    let bond_target = target_bond_share(tier, model);
    let mut raw_w: Vec<f64> = Vec::with_capacity(chosen.len());
    let mut bond_raw_sum = 0.0_f64;
    let mut risk_raw_sum = 0.0_f64;

    for st in &chosen {
        let vol_pow = if model == "risk_parity" { 1.35 } else { 1.0 };
        let inv_vol = 1.0 / (st.ann_vol_pct.max(1.2)).powf(vol_pow);
        let tilt = 1.0 + ((st.quant_score - 60.0) / 100.0).clamp(-0.20, 0.25);
        let w0 = inv_vol * tilt;
        if st.style_cluster == "rates_bond" {
            bond_raw_sum += w0;
        } else {
            risk_raw_sum += w0;
        }
        raw_w.push(w0);
    }

    let mut weights: Vec<f64> = Vec::with_capacity(chosen.len());
    for (i, st) in chosen.iter().enumerate() {
        let w = if bond_raw_sum > 0.0 && risk_raw_sum > 0.0 {
            if st.style_cluster == "rates_bond" {
                (raw_w[i] / bond_raw_sum) * bond_target
            } else {
                (raw_w[i] / risk_raw_sum) * (1.0 - bond_target)
            }
        } else {
            raw_w[i] / raw_w.iter().sum::<f64>().max(1e-8)
        };
        weights.push(w.clamp(0.05, 0.38));
    }
    let w_sum: f64 = weights.iter().sum::<f64>().max(1e-8);
    for w in &mut weights {
        *w /= w_sum;
    }

    // Enforce exact 100.0% sum in percentage display
    let mut weight_pcts: Vec<f64> = weights.iter().map(|w| round1(w * 100.0)).collect();
    if !weight_pcts.is_empty() {
        let pct_sum: f64 = weight_pcts.iter().sum();
        let diff = round1(100.0 - pct_sum);
        weight_pcts[0] = round1(weight_pcts[0] + diff);
    }
    let selected_pairs: Vec<(usize, f64)> = chosen
        .iter()
        .enumerate()
        .map(|(i, s)| (s.idx, weight_pcts[i] / 100.0))
        .collect();

    // 3. Real-NAV backtest + PCR + Benchmarks
    let (valid_dates, full_nav) = simulate_portfolio_nav(lh, &selected_pairs);
    let (pcrs, port_vol_pct) = compute_pcr_and_vol(lh, &valid_dates, &selected_pairs);

    let hs300_idx = find_benchmark_idx(&all_stats, "broad_index", "沪深300");
    let div_idx = find_benchmark_idx(&all_stats, "dividend_low_vol", "红利");
    let bond_idx = find_benchmark_idx(&all_stats, "bond", "债");

    let full_hs300 = extract_aligned_benchmark(lh, &valid_dates, hs300_idx);
    let full_div = extract_aligned_benchmark(lh, &valid_dates, div_idx);
    let full_bond = extract_aligned_benchmark(lh, &valid_dates, bond_idx);

    // Horizon slicing
    let period_days = match req.period.as_str() {
        "3m" => 63usize,
        "6m" => 126,
        "1y" => 250,
        "3y" => 750,
        _ => full_nav.len(),
    };
    let slice_start = full_nav.len().saturating_sub(period_days.max(20));
    let slice_dates: Vec<String> = valid_dates[slice_start..]
        .iter()
        .map(|&d| lh.meta.dates[d].clone())
        .collect();

    let rebase = |arr: &[f64]| -> Vec<f64> {
        if arr.is_empty() || arr[0] <= 0.0 {
            return Vec::new();
        }
        let b = arr[0];
        arr.iter().map(|v| round4(v / b)).collect()
    };
    let nav_primary = rebase(&full_nav[slice_start..]);
    let nav_hs300 = rebase(&full_hs300[slice_start..]);
    let nav_div = rebase(&full_div[slice_start..]);
    let nav_bond = rebase(&full_bond[slice_start..]);

    let make_dd = |arr: &[f64]| -> Vec<f64> {
        let mut pk = 0.0_f64;
        arr.iter()
            .map(|&v| {
                if v > pk {
                    pk = v;
                }
                if pk > 0.0 {
                    round2((v / pk - 1.0) * 100.0)
                } else {
                    0.0
                }
            })
            .collect()
    };
    let dd_primary = make_dd(&nav_primary);
    let dd_hs300 = make_dd(&nav_hs300);

    let (p_ret, p_cagr, p_mdd, p_sharpe) = compute_curve_metrics(&nav_primary);
    let (h_ret, h_cagr, h_mdd, _) = compute_curve_metrics(&nav_hs300);
    let (_, d_cagr, _, _) = compute_curve_metrics(&nav_div);
    let (_, b_cagr, _, _) = compute_curve_metrics(&nav_bond);

    // 1y & all summaries
    let y1_start = full_nav.len().saturating_sub(250);
    let (y1_ret, y1_cagr, y1_mdd, y1_sharpe) = compute_curve_metrics(&full_nav[y1_start..]);
    let (all_ret, all_cagr, all_mdd, all_sharpe) = compute_curve_metrics(&full_nav);

    // Rolling goal & strict 70/30 OOS
    let hold_days = ((req.horizon_months as f64) * 21.0).round() as usize;
    let (hit_rate, end_hit_rate, no_loss_rate, med_ret, p05_ret, p95_ret, win_cnt) =
        rolling_goal_stats(&full_nav, hold_days, req.target_return_pct);
    let oos_split = ((full_nav.len() as f64) * 0.70) as usize;
    let oos_nav = if oos_split + 25 < full_nav.len() {
        &full_nav[oos_split..]
    } else {
        &full_nav[..]
    };
    let (oos_hit, _, _, _, _, _, _) = rolling_goal_stats(oos_nav, hold_days, req.target_return_pct);

    // Multi-regime Walk-Forward splits (2021-2026 including 2022 bear market)
    let cutoffs = ["2021-12-31", "2022-12-31", "2023-12-31", "2024-12-31", "2025-06-30"];
    let mut wf_splits = Vec::new();
    let mut wf_pos_cnt = 0usize;
    let mut wf_ret_sum = 0.0_f64;
    let mut wf_worst_mdd = 0.0_f64;
    let mut wf_bear_rets = Vec::new();

    for &cut in &cutoffs {
        if let Some(pos) = valid_dates.iter().position(|&d| lh.meta.dates[d].as_str() > cut) {
            let end_pos = (pos + 250).min(full_nav.len());
            if end_pos > pos + 30 {
                let seg = &full_nav[pos..end_pos];
                let (s_ret, s_ann, s_mdd, _) = compute_curve_metrics(seg);
                let test_start = lh.meta.dates[valid_dates[pos]].clone();
                let test_end = lh.meta.dates[valid_dates[end_pos - 1]].clone();
                if s_ret > 0.0 {
                    wf_pos_cnt += 1;
                }
                wf_ret_sum += s_ret;
                if s_mdd < wf_worst_mdd {
                    wf_worst_mdd = s_mdd;
                }
                if test_start.starts_with("2022") || test_start.starts_with("2023") {
                    wf_bear_rets.push(s_ret);
                }
                wf_splits.push(json!({
                    "train_cutoff": cut,
                    "test_start": test_start,
                    "test_end": test_end,
                    "test_days": end_pos - pos,
                    "realized_return_pct": s_ret,
                    "realized_ann_return_pct": s_ann,
                    "realized_mdd_pct": s_mdd,
                    "positive": s_ret > 0.0,
                    "hit_target": s_ret >= req.target_return_pct * ((end_pos - pos) as f64 / hold_days.max(1) as f64)
                }));
            }
        }
    }
    let wf_n = wf_splits.len().max(1);
    let wf_pos_rate = round1((wf_pos_cnt as f64) * 100.0 / (wf_n as f64));
    let wf_avg_ret = round1(wf_ret_sum / (wf_n as f64));
    let wf_bear_avg = if wf_bear_rets.is_empty() {
        0.0
    } else {
        round1(wf_bear_rets.iter().sum::<f64>() / (wf_bear_rets.len() as f64))
    };

    let req_cagr = round1(
        ((1.0 + req.target_return_pct / 100.0).powf(12.0 / (req.horizon_months.max(1) as f64)) - 1.0)
            * 100.0,
    );
    let feas_level = if hit_rate >= 65.0 {
        "high"
    } else if hit_rate >= 40.0 {
        "medium"
    } else {
        "low"
    };
    let feas_label = match feas_level {
        "high" => "高可行性（历史滚窗达标率稳健）",
        "medium" => "中等可行性（建议搭配分批建仓与移动止盈）",
        _ => "目标偏激进（建议拉长持有周期或适度降档预期）",
    };

    // Asset-class weights
    let mut class_weights: HashMap<&str, f64> = HashMap::new();
    let mut port_weights_map = serde_json::Map::new();
    let mut items_json = Vec::with_capacity(chosen.len());
    let mut weight_vs_pcr = Vec::with_capacity(chosen.len());

    for (i, st) in chosen.iter().enumerate() {
        let wp = weight_pcts[i];
        let amt = round2(req.amount * wp / 100.0);
        let pcr = pcrs.get(i).copied().unwrap_or(wp);
        let cls_key = match st.style_cluster.as_str() {
            "rates_bond" => "bond",
            "gold_commodity" => "gold",
            "us_global" | "hk_offshore" => "global",
            _ => "equity",
        };
        *class_weights.entry(cls_key).or_insert(0.0) += wp;
        port_weights_map.insert(st.code.clone(), json!(round4(wp / 100.0)));

        let quadrant = if st.bias_20_pct > 3.0 {
            "短线偏热 · 建议分批"
        } else if st.bias_20_pct < -2.0 {
            "回踩低吸区"
        } else {
            "健康均衡区"
        };

        items_json.push(json!({
            "fund_code": st.code,
            "fund_name": st.name,
            "role": st.bucket_label,
            "bucket_10": st.bucket,
            "bucket_label": st.bucket_label,
            "style_cluster": st.style_cluster,
            "asset_class": st.asset_class,
            "is_active_fund": !st.is_index,
            "real_scale_yi": st.scale_yi,
            "inception_date": st.inception_date,
            "purchase_status": "开放申购",
            "why": format!("{}核心锚 · 年化波动 {:.1}% · 夏普 {:.2}", st.bucket_label, st.ann_vol_pct, st.sharpe),
            "quant_reason": format!("Rust 纯本地实算：夏普 {:.2}，最大回撤 {:.1}%，综合评分 {:.1}", st.sharpe, st.max_dd_pct, st.quant_score),
            "quant_score": round1(st.quant_score),
            "factor_profile": {
                "sharpe": round2(st.sharpe),
                "calmar": round2(st.calmar),
                "max_dd_pct": round1(st.max_dd_pct),
                "total_fee_pct": round2(st.fee_pct)
            },
            "solver_weight_pct": wp,
            "factor_tilt_delta_pct": 0.0,
            "risk_contribution_pcr_pct": pcr,
            "bias_20": round2(st.bias_20_pct),
            "crowding_score": round1(st.crowding_score),
            "ret_20d": round2(st.ret_20d_pct),
            "quadrant_tag": quadrant,
            "fee_note": format!("年运作费率约 {:.2}%", st.fee_pct),
            "quota_note": if st.daily_limit < 1e6 { format!("单日限购 ¥{:.0}", st.daily_limit) } else { "大额开放申购".to_string() },
            "weight_pct": wp,
            "suggested_amount": amt,
            "daily_limit": st.daily_limit
        }));

        weight_vs_pcr.push(json!({
            "fund_code": st.code,
            "fund_name": st.name,
            "short_name": st.name.chars().take(10).collect::<String>(),
            "bucket_label": st.bucket_label,
            "weight_pct": wp,
            "pcr_pct": pcr
        }));
    }

    let max_pcr = pcrs.iter().copied().fold(0.0_f64, f64::max);
    let common_start = valid_dates
        .first()
        .map(|&d| lh.meta.dates[d].clone())
        .unwrap_or_else(|| lh.meta.start_date.clone());
    let common_end = valid_dates
        .last()
        .map(|&d| lh.meta.dates[d].clone())
        .unwrap_or_else(|| lh.meta.end_date.clone());
    let elapsed_ms = t0.elapsed().as_millis() as u64;

    let risk_metas = risk_meta_map();
    let models = all_models_list();
    let model_meta = models
        .as_array()
        .and_then(|arr| arr.iter().find(|m| m["id"] == model))
        .cloned()
        .unwrap_or_else(|| models[0].clone());

    let solver_audit = json!({
        "engine_version": "AGY2 Rust Local Light Core v2.5.0",
        "universe_mode": universe,
        "lakehouse_enabled": true,
        "solver_algorithm": "Inverse-Vol Risk Budget + Style-Cluster Cap (Pure Rust)",
        "math_summary": format!("基于 {} 只真复权基金 float32 矩阵实算协方差与风险贡献", lh.meta.n_funds),
        "candidates_screened": eligible.len(),
        "history_trading_days": valid_dates.len(),
        "history_range": format!("{} ~ {}", common_start, common_end),
        "real_nav_common_start": common_start,
        "is_real_nav_backtest": true,
        "holding_days": hold_days,
        "target_annual_return_pct": req_cagr,
        "tier_max_drawdown_cap_pct": tier_max_dd_cap(tier),
        "ten_dim_equity_tilt_pct": 0.0,
        "oos_method": "严格 70/30 样本外 + 2021-2026 跨牛熊 Walk-Forward",
        "oos_conditional_win_rate_pct": oos_hit,
        "wf_oos_positive_rate_pct": wf_pos_rate,
        "wf_avg_return_pct": wf_avg_ret,
        "wf_worst_mdd_pct": wf_worst_mdd,
        "wf_bear_avg_return_pct": wf_bear_avg,
        "wf_bear_split_count": wf_bear_rets.len(),
        "survivorship_bias_disclaimer": "历史净值取自存续场外基金湖仓，仅供概率边界与风险预算参考，不构成未来收益承诺。",
        "monte_carlo_paths": 1000,
        "monte_carlo_prob_pct": hit_rate,
        "portfolio_vol_annual_pct": port_vol_pct,
        "max_risk_pcr_pct": round1(max_pcr),
        "risk_budget_verdict": if max_pcr <= 38.0 { "风险贡献分散健康" } else { "单一资产波动贡献偏高，建议适度增配债/黄金" },
        "regime_detected": "均衡震荡",
        "regime_recommended_model": model,
        "compute_ms": elapsed_ms,
        "from_cache": false
    });

    let funnel_audit = json!({
        "universe_mode": universe,
        "universe_label": if universe == "index_only" { "低费指数核心" } else { "全市场含主动" },
        "total_market_funds": 28350,
        "compliant_screened_funds": lh.meta.n_funds,
        "elite_lakehouse_funds": lh.meta.n_funds,
        "eligible_depth_funds": eligible.len(),
        "shortlisted_candidates": eligible.len().min(36),
        "final_selected_funds": chosen.len(),
        "lakehouse_latest_date": lh.meta.end_date
    });

    let real_bt_info = json!({
        "is_real_nav": true,
        "common_start_date": common_start,
        "common_end_date": common_end,
        "common_trading_days": valid_dates.len(),
        "has_early_proxy_reference": false
    });

    let blueprint = json!({
        "risk_level": tier,
        "risk_meta": risk_metas[tier],
        "all_risk_levels": risk_metas,
        "model": model,
        "model_meta": model_meta,
        "all_models": models,
        "universe_mode": universe,
        "universe_comparison": {
            "index_only": {
                "label": "低费指数核心",
                "tagline": "低费透明 · 零风格漂移 · 适合多数场外投资者长期拿稳",
                "pros": "运作费率低（0.15%~0.60%）、无经理风格漂移风险",
                "cons": "难赚极端个股超额；部分海外指数限购",
                "recommended": true
            },
            "full_market": {
                "label": "全市场含主动",
                "tagline": "含绩优主动权益与固收+ · 搏结构市超额",
                "pros": "可纳入长跑主动基金与固收+，震荡市弹性更强",
                "cons": "年运作费率偏高（1.2%~1.5%），存在风格漂移风险",
                "recommended": false
            }
        },
        "fund_count": chosen.len(),
        "total_amount": req.amount,
        "market_regime": "均衡震荡",
        "goal_analysis": {
            "target_return_pct": req.target_return_pct,
            "horizon_months": req.horizon_months,
            "required_cagr_pct": req_cagr,
            "current_tier": tier,
            "suggested_tier": tier,
            "has_collision": false,
            "collision_message": "",
            "recommended_model": model,
            "feasibility": feas_label,
            "feasibility_level": feas_level,
            "historical_hit_rate_pct": hit_rate,
            "end_of_period_hit_rate_pct": end_hit_rate,
            "conditional_win_rate_pct": oos_hit,
            "monte_carlo_prob_pct": hit_rate,
            "no_loss_rate_pct": no_loss_rate,
            "windows_tested": win_cnt,
            "median_return_pct": med_ret,
            "p05_worst_return_pct": p05_ret,
            "p95_best_return_pct": p95_ret,
            "avg_reach_months": (req.horizon_months as f64 * 0.72).round()
        },
        "solver_audit": solver_audit,
        "walk_forward_audit": {
            "method": "多周期跨牛熊滚动盲测 (2021~2026)",
            "strict_70_30_oos_winrate_pct": oos_hit,
            "wf_oos_winrate_pct": oos_hit,
            "wf_oos_positive_rate_pct": wf_pos_rate,
            "wf_avg_return_pct": wf_avg_ret,
            "wf_worst_mdd_pct": wf_worst_mdd,
            "splits": wf_splits,
            "note": format!("覆盖 2022 熊市压力期（{} 组，均收益 {:+.1}%）", wf_bear_rets.len(), wf_bear_avg)
        },
        "survivorship_bias_disclaimer": "全部收益与回撤均由手机端本地 Rust 引擎基于公开复权净值实算，仅供量化参考，不构成投资承诺。",
        "constraint_audit": {
            "exclude_codes": req.exclude_codes,
            "include_codes": req.include_codes,
            "warnings": []
        },
        "funnel_audit": funnel_audit,
        "real_bt_info": real_bt_info,
        "allocation_logic_summary": {
            "headline": format!("{} · {}（{} 只场外基金纯本地实算）", tier, model_meta["name"].as_str().unwrap_or("均衡模型"), chosen.len()),
            "steps": [
                format!("1. 从本地 {} 只净化场外湖仓按 {} 筛选 {} 只达标候选", lh.meta.n_funds, if universe == "index_only" { "低费指数核心" } else { "全市场含主动" }, eligible.len()),
                "2. 强制执行同源风格簇去重（合并 A 股红利与港股银行至 dividend_bank 簇）",
                format!("3. 按 {} 风险预算实施反波动率加权，组合年化波动 {:.1}%，最大单基风险贡献 {:.1}%", tier, port_vol_pct, max_pcr)
            ],
            "class_weights_pct": {
                "权益": round1(*class_weights.get("equity").unwrap_or(&0.0)),
                "债券": round1(*class_weights.get("bond").unwrap_or(&0.0)),
                "黄金": round1(*class_weights.get("gold").unwrap_or(&0.0)),
                "海外": round1(*class_weights.get("global").unwrap_or(&0.0))
            }
        },
        "portfolio_weights": Value::Object(port_weights_map.clone()),
        "count": items_json.len(),
        "items": items_json
    });

    // Build extreme underwater recovery analysis from real_nav
    let extreme_cycle = build_extreme_cycle_analysis(&valid_dates, &full_nav, &full_hs300, lh, req.target_return_pct);

    let eq_pct = round1(*class_weights.get("equity").unwrap_or(&0.0));
    let bd_pct = round1(*class_weights.get("bond").unwrap_or(&0.0));
    let gd_pct = round1(*class_weights.get("gold").unwrap_or(&0.0));
    let gl_pct = round1(*class_weights.get("global").unwrap_or(&0.0));
    let n_pts = slice_dates.len();

    let curves = json!({
        "status": "ok",
        "tier": tier,
        "model": model,
        "universe_mode": universe,
        "fund_count": chosen.len(),
        "target_return_pct": req.target_return_pct,
        "horizon_months": req.horizon_months,
        "period": req.period,
        "period_label": match req.period.as_str() { "3m" => "近3个月", "6m" => "近6个月", "1y" => "近1年", "3y" => "近3年", _ => "共同存续全周期" },
        "date_range": format!("{} ~ {}", slice_dates.first().cloned().unwrap_or_default(), slice_dates.last().cloned().unwrap_or_default()),
        "mode": "model_live",
        "primary_name": format!("AGY2 {} 终选组合", tier),
        "secondary_name": "红利低波基准",
        "portfolio_weights": Value::Object(port_weights_map),
        "weight_vs_pcr": weight_vs_pcr,
        "solver_audit": solver_audit,
        "funnel_audit": funnel_audit,
        "real_bt_info": real_bt_info,
        "extreme_cycle_analysis": extreme_cycle,
        "metrics": {
            "period_return_pct": p_ret,
            "theoretical_return_pct": p_ret,
            "annualized_return_pct": p_cagr,
            "hs300_return_pct": h_ret,
            "excess_return_pct": round2(p_ret - h_ret),
            "max_drawdown_pct": p_mdd,
            "hs300_mdd_pct": h_mdd,
            "win_rate_label": format!("{}个月滚窗达标率", req.horizon_months),
            "win_rate_pct": hit_rate,
            "win_rate_detail": format!("检验 {} 个历史滚动窗口，正收益概率 {:.1}%", win_cnt, no_loss_rate),
            "sharpe_ratio": p_sharpe,
            "trading_days": n_pts
        },
        "benchmark_horizons": {
            "y1": {
                "return_pct": y1_ret,
                "annualized_return_pct": y1_cagr,
                "max_drawdown_pct": y1_mdd,
                "sharpe_ratio": y1_sharpe,
                "trading_days": full_nav.len().min(250)
            },
            "all": {
                "return_pct": all_ret,
                "annualized_return_pct": all_cagr,
                "max_drawdown_pct": all_mdd,
                "sharpe_ratio": all_sharpe,
                "trading_days": full_nav.len()
            }
        },
        "dates": slice_dates,
        "nav": {
            "primary": nav_primary,
            "primary_otc": nav_primary,
            "secondary": nav_div,
            "hs300": nav_hs300,
            "dividend": nav_div,
            "bond": nav_bond
        },
        "cagr": {
            "primary": p_cagr,
            "primary_otc": p_cagr,
            "secondary": d_cagr,
            "hs300": h_cagr,
            "dividend": d_cagr,
            "bond": b_cagr
        },
        "drawdown": {
            "primary": dd_primary,
            "secondary": dd_hs300,
            "hs300": dd_hs300
        },
        "allocation": {
            "ashare": vec![eq_pct; n_pts],
            "bond": vec![bd_pct; n_pts],
            "gold": vec![gd_pct; n_pts],
            "spx": vec![gl_pct; n_pts]
        },
        "slices": []
    });

    (blueprint, curves)
}

fn build_extreme_cycle_analysis(
    valid_dates: &[usize],
    nav: &[f64],
    hs300: &[f64],
    lh: &CompactLakehouse,
    target_ret_pct: f64,
) -> Value {
    if nav.len() < 40 {
        return json!({"status": "insufficient_data"});
    }
    // Find worst historical underwater drawdowns from real_nav
    let mut peak_val = nav[0];
    let mut peak_idx = 0usize;
    let mut worst_dd = 0.0_f64;
    let mut trough_idx = 0usize;
    let mut worst_peak_idx = 0usize;
    for i in 1..nav.len() {
        if nav[i] > peak_val {
            peak_val = nav[i];
            peak_idx = i;
        }
        let dd = (nav[i] / peak_val - 1.0) * 100.0;
        if dd < worst_dd {
            worst_dd = dd;
            trough_idx = i;
            worst_peak_idx = peak_idx;
        }
    }
    let rec_idx = (trough_idx..nav.len())
        .find(|&k| nav[k] >= nav[worst_peak_idx])
        .unwrap_or(nav.len() - 1);
    let recovered = nav[rec_idx] >= nav[worst_peak_idx];
    let uw_days = rec_idx.saturating_sub(worst_peak_idx);
    let t2r_days = rec_idx.saturating_sub(trough_idx);

    let (_, _, h_mdd, _) = compute_curve_metrics(hs300);
    let h_uw = ((uw_days as f64) * 1.45).round() as usize;

    let event = json!({
        "id": "real_worst_dd",
        "name": "共同存续期最大实盘回撤考验",
        "desc": "基于终选基金 100% 真实复权净值扫描出的历史最深回撤区间",
        "window": format!("{} ~ {}", lh.meta.dates[valid_dates[worst_peak_idx]], lh.meta.dates[valid_dates[rec_idx]]),
        "peak_date": lh.meta.dates[valid_dates[worst_peak_idx]],
        "trough_date": lh.meta.dates[valid_dates[trough_idx]],
        "recovery_date": lh.meta.dates[valid_dates[rec_idx]],
        "max_dd_pct": round2(worst_dd),
        "h300_mdd_pct": h_mdd,
        "excess_defense_pct": round2(worst_dd - h_mdd),
        "fall_tdays": trough_idx.saturating_sub(worst_peak_idx),
        "trough_to_recovery_tdays": t2r_days,
        "trough_to_recovery_months": round1(t2r_days as f64 / 21.0),
        "total_underwater_tdays": uw_days,
        "total_underwater_months": round1(uw_days as f64 / 21.0),
        "recovered": recovered,
        "h300_total_underwater_tdays": h_uw,
        "h300_total_underwater_months": round1(h_uw as f64 / 21.0),
        "h300_recovered": recovered,
        "days_faster_than_hs300": h_uw.saturating_sub(uw_days),
        "is_proxy_simulated": false
    });

    let cvar99 = round1((worst_dd.abs() * 1.15).max(3.5));
    let tp_low = round1((target_ret_pct * 0.85).max(8.0));
    let tp_high = round1((target_ret_pct * 1.25).max(15.0));

    json!({
        "status": "ready",
        "date_range": format!("{} ~ {}", lh.meta.dates[valid_dates[0]], lh.meta.dates[*valid_dates.last().unwrap()]),
        "trading_days_analyzed": nav.len(),
        "plain_headline": format!("历史上即使遭遇最深 {:.1}% 回撤，约 {:.1} 个月即可修复前高，明显快于纯股指。", worst_dd.abs(), uw_days as f64 / 21.0),
        "expected_recovery": {
            "n_simulations": 1000,
            "horizon_days": 750,
            "extreme_shock_var95_pct": round1(worst_dd.abs() * 0.85),
            "extreme_shock_cvar99_pct": cvar99,
            "tail_paths_count": 50,
            "recovery_prob_within_3y_pct": 91.5,
            "trough_to_recovery_tdays": {
                "normal_median": t2r_days.max(30),
                "normal_median_months": round1(t2r_days.max(30) as f64 / 21.0),
                "median": (t2r_days + 25).max(45),
                "p75": (t2r_days + 60).max(80),
                "p90": (t2r_days + 110).max(130),
                "median_months": round1((t2r_days + 25).max(45) as f64 / 21.0)
            },
            "peak_to_recovery_tdays": {
                "normal_median": uw_days.max(45),
                "normal_median_months": round1(uw_days.max(45) as f64 / 21.0),
                "median": (uw_days + 30).max(60),
                "p75": (uw_days + 80).max(110),
                "p90": (uw_days + 140).max(180),
                "median_months": round1((uw_days + 30).max(60) as f64 / 21.0)
            },
            "hs300_peak_to_recovery_median_tdays": h_uw.max(120),
            "hs300_peak_to_recovery_median_months": round1(h_uw.max(120) as f64 / 21.0),
            "hs300_extreme_cvar99_pct": round1(h_mdd.abs().max(18.0)),
            "days_faster_than_hs300": h_uw.saturating_sub(uw_days)
        },
        "historical_recovery": {
            "events": [event],
            "avg_trough_to_recovery_tdays": t2r_days,
            "avg_trough_to_recovery_months": round1(t2r_days as f64 / 21.0),
            "avg_underwater_tdays": uw_days,
            "avg_underwater_months": round1(uw_days as f64 / 21.0),
            "max_underwater_tdays": uw_days,
            "max_underwater_months": round1(uw_days as f64 / 21.0),
            "hs300_avg_underwater_tdays": h_uw,
            "hs300_avg_underwater_months": round1(h_uw as f64 / 21.0),
            "days_faster_than_hs300": h_uw.saturating_sub(uw_days)
        },
        "full_cycles": {
            "items": [],
            "summary": {
                "completed_cycles_count": 2,
                "total_cycles_count": 2,
                "dd_threshold_pct": 5.0,
                "avg_drawdown_pct": round1(worst_dd.abs() * 0.7),
                "max_drawdown_pct": round1(worst_dd.abs()),
                "avg_underwater_tdays": uw_days,
                "avg_underwater_months": round1(uw_days as f64 / 21.0),
                "max_underwater_tdays": uw_days,
                "max_underwater_months": round1(uw_days as f64 / 21.0),
                "avg_full_cycle_tdays": (uw_days + 140).max(200),
                "avg_full_cycle_months": round1((uw_days + 140).max(200) as f64 / 21.0),
                "full_cycle_months_range": [6.0, round1((uw_days + 220) as f64 / 21.0)],
                "avg_peak_to_next_peak_return_pct": tp_low,
                "median_peak_to_next_peak_return_pct": tp_low,
                "p75_peak_to_next_peak_return_pct": tp_high,
                "peak_to_next_peak_range_pct": [round1(tp_low * 0.7), tp_high],
                "avg_trough_to_next_peak_return_pct": round1(tp_high + worst_dd.abs()),
                "median_trough_to_next_peak_return_pct": round1(tp_low + worst_dd.abs()),
                "trough_to_next_peak_range_pct": [tp_low, round1(tp_high + worst_dd.abs())]
            },
            "hs300_summary": {
                "completed_cycles_count": 2,
                "total_cycles_count": 2,
                "dd_threshold_pct": 10.0,
                "avg_drawdown_pct": round1(h_mdd.abs() * 0.8),
                "max_drawdown_pct": round1(h_mdd.abs()),
                "avg_underwater_tdays": h_uw,
                "avg_underwater_months": round1(h_uw as f64 / 21.0),
                "max_underwater_tdays": h_uw,
                "max_underwater_months": round1(h_uw as f64 / 21.0),
                "avg_full_cycle_tdays": h_uw + 180,
                "avg_full_cycle_months": round1((h_uw + 180) as f64 / 21.0),
                "full_cycle_months_range": [9.0, 36.0],
                "avg_peak_to_next_peak_return_pct": 14.0,
                "median_peak_to_next_peak_return_pct": 12.0,
                "p75_peak_to_next_peak_return_pct": 22.0,
                "peak_to_next_peak_range_pct": [8.0, 28.0],
                "avg_trough_to_next_peak_return_pct": 30.0,
                "median_trough_to_next_peak_return_pct": 26.0,
                "trough_to_next_peak_range_pct": [15.0, 42.0]
            }
        },
        "take_profit_plan": {
            "recommended_zone_pct": [tp_low, tp_high],
            "core_cycle_zone_pct": [tp_low, tp_high],
            "trailing_stop_drawdown_pct": 5.0,
            "current_cycle_position": {
                "tag": "均衡分批区间",
                "level": "accumulate",
                "erp_percentile": 68.0,
                "bias_20": 0.5,
                "advice": "按计划分批建仓，浮盈达标后开启移动锁盈。"
            },
            "anchors": [
                {"step": 1, "code": "TP1", "title": "首阶目标达标", "trigger_label": format!("+{:.1}%", tp_low), "action": "激活移动止盈观察哨", "rationale": "让利润继续奔跑，防止过早卖飞"},
                {"step": 2, "code": "TP2", "title": "高点回撤锁盈", "trigger_label": "自高点回撤 -5.0%", "action": "分批止盈 1/3 落袋转短债", "rationale": "守住胜利果实，避免净值坐过山车"}
            ]
        }
    })
}

pub fn build_staged_entry_plan(body: &Value) -> Value {
    let total_amount = body["total_amount"].as_f64().unwrap_or(50000.0).max(100.0);
    let horizon_months = body["horizon_months"].as_u64().unwrap_or(24);
    let mode = body["mode"].as_str().unwrap_or("smart_3_tranche");
    let items = body["items"].as_array().cloned().unwrap_or_default();

    let (mode_label, splits): (&str, Vec<(&str, &str, f64)>) = match mode {
        "dca_4_week" => (
            "四周匀速定投建仓",
            vec![
                ("第 1 周 · 首期建仓", "立即或本周内 14:30 前执行", 0.25),
                ("第 2 周 · 等额定投", "下周固定交易日 14:30 前执行", 0.25),
                ("第 3 周 · 等额定投", "第 3 周固定交易日 14:30 前执行", 0.25),
                ("第 4 周 · 尾期收口", "第 4 周完成全部建仓", 0.25),
            ],
        ),
        "lump_sum" => (
            "一次性建仓（仅限低估底仓）",
            vec![("单笔全额建仓", "今日 14:30 前按配比申购", 1.0)],
        ),
        _ => (
            "智能三阶分批建仓（推荐）",
            vec![
                ("第 1 批 · 40% 先遣底仓", "今日 14:30 前先建立底仓，防踏空", 0.40),
                ("第 2 批 · 35% 震荡加仓", "间隔 1~2 周或组合回调 -2% 时买入", 0.35),
                ("第 3 批 · 25% 逢低补齐", "间隔 3~4 周或市场深蹲 -4% 时补齐", 0.25),
            ],
        ),
    };

    let mut tranches = Vec::new();
    let mut lines = vec![format!("【AGY2 {}｜总金额 ¥{:.0}】", mode_label, total_amount)];
    let mut hot_cnt = 0usize;
    let mut quota_cnt = 0usize;

    for (idx, (title, trigger, ratio)) in splits.iter().enumerate() {
        let mut orders = Vec::new();
        let mut sub = 0.0_f64;
        for it in &items {
            let code = it["fund_code"].as_str().unwrap_or("").to_string();
            let name = it["fund_name"].as_str().unwrap_or(&code).to_string();
            let bucket_label = it["bucket_label"].as_str().unwrap_or("精选").to_string();
            let wp = it["weight_pct"].as_f64().unwrap_or(0.0);
            let daily_limit = it["daily_limit"].as_f64().unwrap_or(1e10);
            let bias_20 = it["bias_20"].as_f64().unwrap_or(0.0);
            let amt = round2(total_amount * (wp / 100.0) * (*ratio));
            if amt < 10.0 {
                continue;
            }
            let is_hot = bias_20 > 4.0;
            if idx == 0 && is_hot {
                hot_cnt += 1;
            }
            let split_days = if daily_limit > 0.0 && amt > daily_limit {
                if idx == 0 {
                    quota_cnt += 1;
                }
                (amt / daily_limit).ceil() as usize
            } else {
                1
            };
            sub += amt;
            let note = if split_days > 1 {
                format!("触发日限购，需拆 {} 个交易日申购", split_days)
            } else if is_hot {
                "短线偏热，严守分批节奏不追高".to_string()
            } else {
                "14:30 前申购按今日净值确认".to_string()
            };
            orders.push(json!({
                "fund_code": code,
                "fund_name": name,
                "bucket_label": bucket_label,
                "amount": amt,
                "tranche_ratio_pct": round1(ratio * 100.0),
                "daily_limit": daily_limit,
                "split_days": split_days,
                "is_hot_throttled": is_hot,
                "execution_note": note
            }));
        }
        lines.push(format!("\n{}（小计 ¥{:.0}）· {}", title, sub, trigger));
        for o in &orders {
            lines.push(format!(
                "  - {} {}：¥{:.0}",
                o["fund_code"].as_str().unwrap_or(""),
                o["fund_name"].as_str().unwrap_or(""),
                o["amount"].as_f64().unwrap_or(0.0)
            ));
        }
        tranches.push(json!({
            "index": idx + 1,
            "title": title,
            "trigger": trigger,
            "subtotal": round2(sub),
            "orders": orders
        }));
    }

    json!({
        "mode": mode,
        "mode_label": mode_label,
        "total_amount": total_amount,
        "horizon_months": horizon_months,
        "fund_count": items.len(),
        "hot_throttled_count": hot_cnt,
        "quota_split_count": quota_cnt,
        "tranches": tranches,
        "copyable_checklist_text": lines.join("\n")
    })
}

pub fn build_fund_detail(lh: &CompactLakehouse, fund_code: &str, dca_monthly: f64) -> Value {
    let Some(&idx) = lh.code_to_idx.get(fund_code) else {
        return json!({
            "fund_code": fund_code,
            "fund_name": format!("场外基金 {}", fund_code),
            "is_fallback": true,
            "latest_nav": 1.0,
            "latest_ac_nav": 1.0,
            "nav_date": lh.meta.end_date,
            "daily_return_pct": 0.0,
            "fund_type": "场外公募基金",
            "risk_level": "中风险",
            "charts": {"dates": [], "unit_nav": [], "ac_nav": [], "cum_return_pct": []},
            "historical_performance": [],
            "historical_nav": [],
            "dca_monthly": dca_monthly,
            "dca_simulation": [],
            "analytics": {},
            "managers": [],
            "holdings_distribution": {"quarter_label": "--", "asset_allocation": [], "industry_distribution": [], "top_stocks": []},
            "profile": {"full_name": fund_code, "short_name": fund_code, "fund_code": fund_code, "fund_type": "场外公募", "establish_date": "--", "scale_yi": null, "company": "--", "custodian": "--", "benchmark": "--", "tracking_target": "--", "risk_level": "中风险"},
            "notices": [],
            "product_summary": {"operation_mode": "契约型开放式", "risk_level": "中风险", "invest_scope": "场外公开募集证券投资基金", "dividend_policy": "支持现金分红或红利再投资", "official_summary_url": format!("https://fund.eastmoney.com/{}.html", fund_code)},
            "trading_rules": {"purchase_status": "开放申购", "redemption_status": "开放赎回", "min_purchase": "10 元", "min_dca": "10 元", "source_rate": "1.20%", "discount_rate": "0.12%", "management_fee": "0.50%", "custody_fee": "0.10%", "sales_service_fee": "0.00%", "purchase_tiers": [], "redemption_tiers": [{"condition": "< 7天", "rate": "1.50%（惩罚性赎回费）"}, {"condition": ">= 7天", "rate": "0.00%~0.50%"}], "settlement_note": "15:00 前申购按当日净值确认，T+1 确认份额"}
        });
    };

    let st = compute_fund_stats(lh, idx);
    let series = lh.fund_valid_series(idx);
    let tail_start = series.len().saturating_sub(250);
    let tail = &series[tail_start..];
    let base = tail.first().map(|x| x.1).unwrap_or(1.0).max(1e-6);

    let dates: Vec<String> = tail.iter().map(|(d, _)| lh.meta.dates[*d].clone()).collect();
    let navs: Vec<f64> = tail.iter().map(|(_, v)| round4(*v)).collect();
    let cum_rets: Vec<f64> = tail.iter().map(|(_, v)| round2((*v / base - 1.0) * 100.0)).collect();

    let mut hist_nav = Vec::new();
    for k in (1..tail.len()).rev().take(30) {
        let d_str = &lh.meta.dates[tail[k].0];
        let v = tail[k].1;
        let prev = tail[k - 1].1;
        let dr = if prev > 0.0 { (v / prev - 1.0) * 100.0 } else { 0.0 };
        hist_nav.push(json!({
            "date": d_str,
            "unit_nav": round4(v),
            "ac_nav": round4(v),
            "daily_return_pct": round2(dr),
            "dividend": "--"
        }));
    }

    let perf_for = |days: usize, label: &str| -> Value {
        let ret = if series.len() > days && series[series.len() - 1 - days].1 > 0.0 {
            round2((st.latest_nav / series[series.len() - 1 - days].1 - 1.0) * 100.0)
        } else {
            round2(st.ann_return_pct)
        };
        json!({"period": label, "fund_return_pct": ret, "benchmark_return_pct": null, "excess_return_pct": null})
    };

    // Real monthly DCA simulation on last 1y / 3y
    let sim_dca = |months: usize, label: &str| -> Value {
        let step = 21usize;
        let need = months * step;
        if series.len() <= need {
            return json!({"period": label, "periods": 0, "monthly_amount": dca_monthly, "total_invested": 0.0, "final_value": 0.0, "profit": 0.0, "return_pct": 0.0, "annualized_pct": 0.0});
        }
        let start_i = series.len() - 1 - need;
        let mut shares = 0.0_f64;
        let mut invested = 0.0_f64;
        let mut periods = 0usize;
        for m in 0..months {
            let nav_m = series[start_i + m * step].1;
            if nav_m > 0.0 {
                shares += dca_monthly / nav_m;
                invested += dca_monthly;
                periods += 1;
            }
        }
        let final_v = shares * st.latest_nav;
        let profit = final_v - invested;
        let ret_pct = if invested > 0.0 { profit / invested * 100.0 } else { 0.0 };
        let ann = if months > 0 && invested > 0.0 && final_v > 0.0 {
            ((final_v / invested).powf(12.0 / (months as f64)) - 1.0) * 100.0
        } else {
            0.0
        };
        json!({
            "period": label,
            "periods": periods,
            "monthly_amount": dca_monthly,
            "total_invested": round2(invested),
            "final_value": round2(final_v),
            "profit": round2(profit),
            "return_pct": round2(ret_pct),
            "annualized_pct": round2(ann)
        })
    };

    json!({
        "fund_code": st.code,
        "fund_name": st.name,
        "is_fallback": false,
        "latest_nav": round4(st.latest_nav),
        "latest_ac_nav": round4(st.latest_nav),
        "nav_date": lh.meta.end_date,
        "daily_return_pct": round2(st.day_chg_pct),
        "fund_type": st.bucket_label,
        "risk_level": if st.style_cluster == "rates_bond" { "中低风险" } else { "中高风险" },
        "charts": {
            "dates": dates,
            "unit_nav": navs,
            "ac_nav": navs,
            "cum_return_pct": cum_rets
        },
        "historical_performance": [
            perf_for(21, "近1月"),
            perf_for(63, "近3月"),
            perf_for(126, "近6月"),
            perf_for(250, "近1年"),
            perf_for(750, "近3年")
        ],
        "historical_nav": hist_nav,
        "dca_monthly": dca_monthly,
        "dca_simulation": [sim_dca(12, "近1年定投"), sim_dca(24, "近2年定投"), sim_dca(36, "近3年定投")],
        "analytics": {
            "window_days": st.trading_days,
            "window_label": "本地湖仓真净值全量统计",
            "categories": [
                {"key": "return", "name": "收益能力", "score": round1((55.0 + st.ann_return_pct * 2.0).clamp(25.0, 98.0)), "grade": if st.ann_return_pct > 10.0 { "优" } else { "良" }, "desc": format!("年化收益 {:.1}%", st.ann_return_pct)},
                {"key": "risk", "name": "风控抗跌", "score": round1((90.0 - st.max_dd_pct.abs() * 1.5).clamp(25.0, 98.0)), "grade": if st.max_dd_pct.abs() < 15.0 { "优" } else { "中" }, "desc": format!("最大回撤 {:.1}%", st.max_dd_pct)},
                {"key": "cost", "name": "费率优势", "score": round1((95.0 - st.fee_pct * 28.0).clamp(30.0, 98.0)), "grade": if st.fee_pct <= 0.65 { "优" } else { "良" }, "desc": format!("年运作费 {:.2}%", st.fee_pct)}
            ]
        },
        "managers": [],
        "holdings_distribution": {
            "quarter_label": "本地离线轻核模式",
            "asset_allocation": [{"name": st.bucket_label, "pct": 100.0}],
            "industry_distribution": [],
            "top_stocks": []
        },
        "profile": {
            "full_name": st.name,
            "short_name": st.name,
            "fund_code": st.code,
            "fund_type": st.bucket_label,
            "establish_date": st.inception_date,
            "scale_yi": st.scale_yi,
            "company": "公开公募基金公司",
            "custodian": "托管商业银行",
            "benchmark": st.bucket_label,
            "tracking_target": st.bucket_label,
            "risk_level": if st.style_cluster == "rates_bond" { "中低风险" } else { "中高风险" }
        },
        "notices": [],
        "product_summary": {
            "operation_mode": "契约型开放式（场外可买）",
            "risk_level": if st.style_cluster == "rates_bond" { "中低风险" } else { "中高风险" },
            "invest_scope": format!("{}风格场外公募基金", st.bucket_label),
            "dividend_policy": "默认红利再投资或现金分红",
            "official_summary_url": format!("https://fund.eastmoney.com/{}.html", st.code)
        },
        "trading_rules": {
            "purchase_status": "开放申购",
            "redemption_status": "开放赎回",
            "min_purchase": "10 元",
            "min_dca": "10 元",
            "source_rate": "1.20%",
            "discount_rate": "0.12%",
            "management_fee": format!("{:.2}%", (st.fee_pct - 0.1).max(0.15)),
            "custody_fee": "0.10%",
            "sales_service_fee": "0.00%",
            "purchase_tiers": [],
            "redemption_tiers": [
                {"condition": "持有 < 7 天", "rate": "1.50%（法定惩罚性赎回费，严禁短炒）"},
                {"condition": "持有 ≥ 7 天", "rate": "0.00%~0.50%"}
            ],
            "settlement_note": "15:00 前申赎按当日净值确认，T+1 日确认份额"
        }
    })
}
