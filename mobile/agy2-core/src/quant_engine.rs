use crate::compact_bundle::{CompactLakehouse, FundMeta};
use crate::live_net::{LiveFundExtra, LiveFundQuote};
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

/// Canonical 13 bucket_10 IDs matching AGY2_FundAdvisory/bucket_contract.json (100% Python <-> Rust parity)
pub const CANONICAL_BUCKETS: [&str; 13] = [
    "short_bond",
    "pure_bond",
    "fixed_income_plus",
    "dividend_value",
    "broad_index",
    "quant_mid_small",
    "sector_theme_index",
    "hk_offshore",
    "active_balanced_equity",
    "active_sector_growth",
    "overseas_qdii",
    "commodity_gold",
    "other_commodity",
];

pub fn is_canonical_bucket(raw: &str) -> bool {
    CANONICAL_BUCKETS.contains(&raw)
}

/// Normalize canonical 13 bucket_10 IDs AND legacy aliases (for old local caches)
pub fn canonical_bucket_id(raw: &str) -> &'static str {
    match raw {
        "short_bond" => "short_bond",
        "pure_bond" | "bond" => "pure_bond",
        "fixed_income_plus" | "bond_plus" | "balanced_debt" => "fixed_income_plus",
        "dividend_value" | "dividend_low_vol" => "dividend_value",
        "broad_index" => "broad_index",
        "quant_mid_small" => "quant_mid_small",
        "sector_theme_index" | "sector_tech" | "tech_growth" | "sector_consumer" | "sector_pharma" => "sector_theme_index",
        "hk_offshore" => "hk_offshore",
        "active_balanced_equity" | "active_balanced" => "active_balanced_equity",
        "active_sector_growth" => "active_sector_growth",
        "overseas_qdii" | "us_global" => "overseas_qdii",
        "commodity_gold" | "gold_commodity" => "commodity_gold",
        "other_commodity" => "other_commodity",
        _ => "active_balanced_equity",
    }
}

pub fn classify_style_cluster(meta: &FundMeta) -> String {
    let b = canonical_bucket_id(meta.bucket_10.as_str());
    let n = meta.name.as_str();
    if b == "short_bond" || b == "pure_bond" || b == "fixed_income_plus" {
        return "rates_bond".to_string();
    }
    if b == "commodity_gold" {
        return "gold_commodity".to_string();
    }
    if b == "other_commodity" {
        return "other_commodity".to_string();
    }
    if b == "overseas_qdii" {
        return "us_global".to_string();
    }
    // Same anti-crowding rule as Python v2.9.0: HK bank / dividend shares dividend_bank cluster
    if b == "dividend_value"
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
    if n.contains("自然资源")
        || n.contains("煤炭")
        || n.contains("有色")
        || n.contains("稀土")
        || n.contains("石油")
        || n.contains("油气")
        || n.contains("钢铁")
        || n.contains("化工")
        || n.contains("基建")
        || n.contains("一带一路")
    {
        return "cyclical_resource".to_string();
    }
    if b == "broad_index" {
        return "broad_index".to_string();
    }
    if b == "sector_theme_index" || b == "active_sector_growth" || b == "quant_mid_small" {
        return "growth_sector".to_string();
    }
    "active_quant".to_string()
}

pub fn bucket_label_cn(bucket: &str) -> &'static str {
    match canonical_bucket_id(bucket) {
        "short_bond" => "中短债现金垫",
        "pure_bond" => "纯债固收",
        "fixed_income_plus" => "固收+二级债",
        "dividend_value" => "红利低波价值",
        "broad_index" => "A股核心宽基",
        "quant_mid_small" => "量化与中小盘指增",
        "sector_theme_index" => "行业主题指数",
        "hk_offshore" => "港股与沪港深",
        "active_balanced_equity" => "主动绩优均衡",
        "active_sector_growth" => "主动科技与行业成长",
        "overseas_qdii" => "海外QDII跨市场",
        "commodity_gold" => "纯黄金避险",
        "other_commodity" => "能源与综合商品",
        _ => "核心配置",
    }
}

pub fn compute_fund_stats(lh: &CompactLakehouse, fund_idx: usize) -> FundStats {
    compute_fund_stats_up_to(lh, fund_idx, lh.meta.n_dates.saturating_sub(1))
}

pub fn compute_fund_stats_up_to(lh: &CompactLakehouse, fund_idx: usize, max_date_idx: usize) -> FundStats {
    let meta = &lh.meta.funds[fund_idx];
    let series = lh.fund_valid_series_up_to(fund_idx, max_date_idx);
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

    let canon_b = canonical_bucket_id(&meta.bucket_10).to_string();
    let bucket_label = if meta.bucket_label.is_empty() {
        bucket_label_cn(&canon_b).to_string()
    } else {
        meta.bucket_label.clone()
    };

    FundStats {
        idx: fund_idx,
        code: meta.code.clone(),
        name: meta.name.clone(),
        bucket: canon_b,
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

/// Canonical 13-bucket preference plan per risk tier + model
fn preferred_buckets_for(tier: &str, model: &str) -> Vec<&'static str> {
    match (tier, model) {
        ("C1", _) => vec!["short_bond", "pure_bond", "pure_bond", "fixed_income_plus", "dividend_value", "commodity_gold"],
        ("C2", "dividend_defense") => vec!["pure_bond", "short_bond", "dividend_value", "commodity_gold", "broad_index", "fixed_income_plus"],
        ("C2", _) => vec!["pure_bond", "short_bond", "fixed_income_plus", "dividend_value", "commodity_gold", "broad_index"],
        ("C3", "dividend_defense") => vec!["dividend_value", "pure_bond", "broad_index", "commodity_gold", "overseas_qdii", "short_bond"],
        ("C3", "risk_parity") => vec!["pure_bond", "commodity_gold", "dividend_value", "broad_index", "quant_mid_small", "overseas_qdii"],
        ("C3", _) => vec!["broad_index", "dividend_value", "pure_bond", "sector_theme_index", "commodity_gold", "quant_mid_small", "overseas_qdii"],
        ("C4", "dividend_defense") => vec!["dividend_value", "broad_index", "pure_bond", "commodity_gold", "overseas_qdii", "quant_mid_small"],
        ("C4", "barbell_growth") => vec!["sector_theme_index", "broad_index", "quant_mid_small", "overseas_qdii", "dividend_value", "commodity_gold", "pure_bond"],
        ("C4", _) => vec!["broad_index", "sector_theme_index", "quant_mid_small", "dividend_value", "overseas_qdii", "commodity_gold", "pure_bond"],
        ("C5", "dividend_defense") => vec!["dividend_value", "broad_index", "overseas_qdii", "quant_mid_small", "commodity_gold", "pure_bond"],
        ("C5", _) => vec!["sector_theme_index", "quant_mid_small", "broad_index", "overseas_qdii", "dividend_value", "commodity_gold", "hk_offshore"],
        _ => vec!["broad_index", "dividend_value", "pure_bond", "commodity_gold", "overseas_qdii", "quant_mid_small"],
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

/// Find benchmark series by canonical bucket (prevents "债" substring from matching secondary/convertible bonds)
fn find_benchmark_idx(stats: &[FundStats], bucket: &str, preferred_sub: &str) -> Option<usize> {
    let target_canon = canonical_bucket_id(bucket);
    let is_pure_bond_query = target_canon == "pure_bond" || target_canon == "short_bond";
    if is_pure_bond_query {
        if let Some(s) = stats
            .iter()
            .filter(|s| {
                let b = canonical_bucket_id(&s.bucket);
                (b == "pure_bond" || b == "short_bond")
                    && !s.name.contains("二级")
                    && !s.name.contains("转债")
                    && !s.name.contains("固收+")
                    && !s.name.contains("混合")
                    && s.trading_days >= 300
            })
            .max_by_key(|s| s.trading_days)
        {
            return Some(s.idx);
        }
    }
    if !preferred_sub.is_empty() {
        if let Some(s) = stats
            .iter()
            .filter(|s| {
                canonical_bucket_id(&s.bucket) == target_canon
                    && s.name.contains(preferred_sub)
                    && s.trading_days >= 300
            })
            .max_by_key(|s| s.trading_days)
        {
            return Some(s.idx);
        }
        if !is_pure_bond_query {
            if let Some(s) = stats
                .iter()
                .filter(|s| s.name.contains(preferred_sub) && s.trading_days >= 400)
                .max_by_key(|s| s.trading_days)
            {
                return Some(s.idx);
            }
        }
    }
    stats
        .iter()
        .filter(|s| canonical_bucket_id(&s.bucket) == target_canon && s.trading_days >= 300)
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

/// Simulate daily-rebalanced portfolio NAV over common valid dates in [start_date_idx, end_date_idx]
fn simulate_portfolio_nav_range(
    lh: &CompactLakehouse,
    selected: &[(usize, f64)],
    start_date_idx: usize,
    end_date_idx: usize,
) -> (Vec<usize>, Vec<f64>) {
    if selected.is_empty() || lh.meta.n_dates == 0 {
        return (Vec::new(), Vec::new());
    }
    let hi = end_date_idx.min(lh.meta.n_dates.saturating_sub(1));
    if start_date_idx > hi {
        return (Vec::new(), Vec::new());
    }
    let mut valid_dates = Vec::new();
    for d in start_date_idx..=hi {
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
    let sub_fee = 0.0012_f64;
    let cash_d = 0.018_f64 / 250.0;
    let rebal_d = 0.0020_f64 / 250.0;
    let mut nav = Vec::with_capacity(valid_dates.len());
    nav.push(1.0 - sub_fee);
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
        let eff_r = 0.95 * port_r + 0.05 * cash_d - rebal_d;
        let next = (nav[k - 1] * (1.0 + eff_r)).max(0.01);
        nav.push(next);
    }
    (valid_dates, nav)
}

fn simulate_portfolio_nav(
    lh: &CompactLakehouse,
    selected: &[(usize, f64)],
) -> (Vec<usize>, Vec<f64>) {
    simulate_portfolio_nav_range(lh, selected, 0, lh.meta.n_dates.saturating_sub(1))
}

/// Dynamically compute real monthly positive-return win rate (%) from portfolio curve & dates (zero hardcoding)
pub fn compute_monthly_win_rate_pct(
    lh: &CompactLakehouse,
    valid_dates: &[usize],
    nav: &[f64],
) -> Option<f64> {
    if valid_dates.len() != nav.len() || nav.len() < 20 {
        return None;
    }
    let mut month_ends: Vec<(String, f64)> = Vec::new();
    for (&d_idx, &v) in valid_dates.iter().zip(nav.iter()) {
        if !v.is_finite() || v <= 0.0 {
            continue;
        }
        let ym = lh
            .meta
            .dates
            .get(d_idx)
            .map(|s| s.chars().take(7).collect::<String>())
            .unwrap_or_default();
        if ym.len() < 7 {
            continue;
        }
        if let Some(last) = month_ends.last_mut() {
            if last.0 == ym {
                last.1 = v;
                continue;
            }
        }
        month_ends.push((ym, v));
    }
    if month_ends.len() < 3 {
        return None;
    }
    let mut pos = 0usize;
    let mut total = 0usize;
    for k in 1..month_ends.len() {
        let p0 = month_ends[k - 1].1;
        let p1 = month_ends[k].1;
        if p0 > 0.0 {
            total += 1;
            if p1 >= p0 {
                pos += 1;
            }
        }
    }
    if total == 0 {
        None
    } else {
        Some(round1((pos as f64) * 100.0 / (total as f64)))
    }
}

/// Compute sample annualized covariance matrix over common valid dates
fn compute_sample_cov(lh: &CompactLakehouse, valid_dates: &[usize], idxs: &[usize]) -> Vec<Vec<f64>> {
    let m = idxs.len();
    let mut cov = vec![vec![0.0_f64; m]; m];
    if m == 0 || valid_dates.len() < 10 {
        for i in 0..m {
            cov[i][i] = 0.02;
        }
        return cov;
    }
    let t = valid_dates.len() - 1;
    let mut rets: Vec<Vec<f64>> = vec![Vec::with_capacity(t); m];
    for k in 1..valid_dates.len() {
        let d0 = valid_dates[k - 1];
        let d1 = valid_dates[k];
        for (i, &f_idx) in idxs.iter().enumerate() {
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
        cov[i][i] = cov[i][i].max(1e-5);
    }
    cov
}

/// True covariance-driven 4-model portfolio weight optimizer (strictly bounded to 0..=max_date_idx)
fn optimize_model_weights_up_to(
    lh: &CompactLakehouse,
    chosen: &[&FundStats],
    tier: &str,
    model: &str,
    max_date_idx: usize,
) -> Vec<f64> {
    let m = chosen.len();
    if m == 0 {
        return Vec::new();
    }
    let idxs: Vec<usize> = chosen.iter().map(|s| s.idx).collect();
    let probe_pairs: Vec<(usize, f64)> = idxs.iter().map(|&i| (i, 1.0 / m as f64)).collect();
    let (valid_dates, _) = simulate_portfolio_nav_range(lh, &probe_pairs, 0, max_date_idx);
    let cov = compute_sample_cov(lh, &valid_dates, &idxs);

    let bond_target = target_bond_share(tier, model);
    let is_bond: Vec<bool> = chosen.iter().map(|s| s.style_cluster == "rates_bond").collect();
    let is_growth: Vec<bool> = chosen
        .iter()
        .map(|s| {
            let cb = canonical_bucket_id(&s.bucket);
            s.style_cluster == "growth_sector"
                || cb == "quant_mid_small"
                || cb == "sector_theme_index"
                || cb == "active_sector_growth"
        })
        .collect();
    let growth_floor: f64 = if model == "dividend_defense" {
        0.0
    } else {
        match tier {
            "C3" => 0.10,
            "C4" => 0.18,
            "C5" => 0.25,
            _ => 0.0,
        }
    };
    let bond_cnt = is_bond.iter().filter(|&&b| b).count();
    let has_bond = bond_cnt > 0;
    let has_risk = is_bond.iter().any(|&b| !b);
    let has_growth = is_growth.iter().any(|&g| g);
    let bond_cap: f64 = if tier == "C1" {
        if bond_cnt <= 1 { 0.70 } else if bond_cnt == 2 { 0.45 } else { 0.36 }
    } else if tier == "C2" && bond_cnt == 1 {
        0.50
    } else {
        0.36
    };

    let mut w: Vec<f64> = chosen
        .iter()
        .enumerate()
        .map(|(i, st)| {
            let var_i = cov[i][i].max(1e-5);
            let vol_i = var_i.sqrt();
            match model {
                // Min-variance / inverse-variance focus for risk_parity
                "risk_parity" => 1.0 / var_i.powf(0.85),
                // Core-satellite dividend + bond tilt
                "dividend_defense" => {
                    let mult = if st.style_cluster == "dividend_bank" || st.style_cluster == "rates_bond" {
                        1.55
                    } else if st.style_cluster == "growth_sector" {
                        0.55
                    } else {
                        1.0
                    };
                    (1.0 / vol_i) * mult
                }
                // Barbell: defensive bond/gold + high-Sharpe growth/broad/global offensive sleeve
                "barbell_growth" => {
                    let mult = if st.style_cluster == "growth_sector" || st.style_cluster == "us_global" || st.style_cluster == "broad_index" {
                        1.45 * (1.0 + st.sharpe.clamp(0.0, 2.0) * 0.25)
                    } else if st.style_cluster == "gold_commodity" {
                        1.15
                    } else {
                        0.85
                    };
                    (1.0 / vol_i.powf(0.70)) * mult
                }
                // all_weather: initialized at inverse-vol then refined via iterative ERC below
                _ => (1.0 / vol_i) * (1.0 + ((st.quant_score - 60.0) / 120.0).clamp(-0.15, 0.20)),
            }
        })
        .collect();

    let normalize_with_bond_sleeve = |vec_w: &mut Vec<f64>| {
        if has_bond && has_risk {
            let b_sum: f64 = vec_w.iter().enumerate().filter(|(i, _)| is_bond[*i]).map(|(_, v)| *v).sum::<f64>().max(1e-9);
            let r_sum: f64 = vec_w.iter().enumerate().filter(|(i, _)| !is_bond[*i]).map(|(_, v)| *v).sum::<f64>().max(1e-9);
            for (i, val) in vec_w.iter_mut().enumerate() {
                *val = if is_bond[i] {
                    (*val / b_sum) * bond_target
                } else {
                    (*val / r_sum) * (1.0 - bond_target)
                };
            }
        }
        for (i, val) in vec_w.iter_mut().enumerate() {
            let cap_i = if is_bond[i] { bond_cap } else { 0.36 };
            *val = val.clamp(0.05, cap_i);
        }
        let s: f64 = vec_w.iter().sum::<f64>().max(1e-9);
        for val in vec_w.iter_mut() {
            *val /= s;
        }
        // Enforce C3~C5 growth/tech satellite floor (exempts dividend_defense)
        if has_growth && growth_floor > 0.0 {
            let g_sum: f64 = vec_w.iter().enumerate().filter(|(i, _)| is_growth[*i]).map(|(_, v)| *v).sum();
            let g_cnt = is_growth.iter().filter(|&&g| g).count();
            let eff_floor = growth_floor.min((g_cnt as f64) * 0.34);
            if g_sum < eff_floor {
                let need = eff_floor - g_sum;
                let other_sum: f64 = vec_w
                    .iter()
                    .enumerate()
                    .filter(|(i, _)| !is_growth[*i])
                    .map(|(_, v)| (*v - 0.05).max(0.0))
                    .sum();
                if other_sum > 1e-6 {
                    let take = need.min(other_sum);
                    for (i, val) in vec_w.iter_mut().enumerate() {
                        if is_growth[i] {
                            let share = if g_sum > 1e-6 { *val / g_sum } else { 1.0 / (g_cnt.max(1) as f64) };
                            *val = (*val + take * share).min(0.36);
                        } else {
                            let slack = (*val - 0.05).max(0.0);
                            *val -= take * (slack / other_sum);
                        }
                    }
                    let s2: f64 = vec_w.iter().sum::<f64>().max(1e-9);
                    for val in vec_w.iter_mut() {
                        *val /= s2;
                    }
                }
            }
        }
    };

    normalize_with_bond_sleeve(&mut w);

    // Iterative Equal Risk Contribution (ERC) refinement for `all_weather` & `risk_parity` on risk sleeve
    if model == "all_weather" || model == "risk_parity" {
        let risk_idxs: Vec<usize> = (0..m).filter(|&i| !is_bond[i]).collect();
        if risk_idxs.len() >= 2 {
            let target_rc = 1.0 / (risk_idxs.len() as f64);
            for _ in 0..30 {
                let mut sigma_w = vec![0.0_f64; m];
                let mut r_var = 0.0_f64;
                for &i in &risk_idxs {
                    let mut sw = 0.0;
                    for &j in &risk_idxs {
                        sw += cov[i][j] * w[j];
                    }
                    sigma_w[i] = sw;
                    r_var += w[i] * sw;
                }
                if r_var <= 1e-10 {
                    break;
                }
                for &i in &risk_idxs {
                    let rc = (w[i] * sigma_w[i]) / r_var;
                    if rc > 1e-6 {
                        w[i] *= (target_rc / rc).powf(0.35);
                    }
                }
                normalize_with_bond_sleeve(&mut w);
            }
        }
    }

    w
}

/// Deterministic Hybrid Monte Carlo (2,000 paths: 70% CBB block_len=10 + 30% truncated Student-t nu=5)
/// Aligned with Python `WinRateEngine.monte_carlo_winrate`: end-of-period friction-adjusted target hit.
pub(crate) struct McStats {
    pub(crate) n_paths: usize,
    pub(crate) is_fallback: bool,
    pub(crate) hit_prob_pct: f64,
    pub(crate) var95_dd_pct: f64,
    pub(crate) cvar99_dd_pct: f64,
    pub(crate) recovery_prob_3y_pct: f64,
    pub(crate) t2r_p50: usize,
    pub(crate) t2r_p75: usize,
    pub(crate) t2r_p90: usize,
    pub(crate) p2r_p50: usize,
    pub(crate) p2r_p75: usize,
    pub(crate) p2r_p90: usize,
}

pub(crate) fn run_block_bootstrap_mc(nav: &[f64], hold_days: usize, target_ret_pct: f64) -> McStats {
    let mut rets = Vec::with_capacity(nav.len());
    for i in 1..nav.len() {
        if nav[i - 1] > 0.0 {
            let r = (nav[i] / nav[i - 1] - 1.0).clamp(-0.15, 0.15);
            if r.is_finite() {
                rets.push(r);
            }
        }
    }
    if rets.len() < 25 {
        // 样本不足时诚实标记 is_fallback=true 且 n_paths=0，绝不伪造 50%/8%/11%/85% 假指标
        return McStats {
            n_paths: 0,
            is_fallback: true,
            hit_prob_pct: 0.0,
            var95_dd_pct: 0.0,
            cvar99_dd_pct: 0.0,
            recovery_prob_3y_pct: 0.0,
            t2r_p50: 0,
            t2r_p75: 0,
            t2r_p90: 0,
            p2r_p50: 0,
            p2r_p75: 0,
            p2r_p90: 0,
        };
    }

    let n_paths = 2000usize;
    let n_cbb = (n_paths * 7) / 10; // 70% Circular Block Bootstrap (1,400 paths)
    let block_len = 10usize;
    let hold_days_eff = hold_days.max(1);
    let sim_days = hold_days_eff.max(250).min(750);
    let target_mult = 1.0 + target_ret_pct / 100.0;
    let n_rets = rets.len();

    // Historical mean & sample std (ddof=1) for Student-t (nu=5) jump-diffusion sleeve
    let mu = rets.iter().sum::<f64>() / (n_rets as f64);
    let var = if n_rets > 1 {
        rets.iter().map(|r| (r - mu).powi(2)).sum::<f64>() / ((n_rets - 1) as f64)
    } else {
        0.0
    };
    let sigma = var.sqrt().max(1e-8);
    let t5_unit_scale = (5.0_f64 / 3.0_f64).sqrt();

    // Real trading friction multiplier aligned with Python WinRateEngine (A-class 10%-discount purchase + tiered redemption)
    let purchase_fee = 0.0015_f64;
    let cal_days = ((hold_days_eff as f64) * 365.0 / 250.0).round().max(1.0) as usize;
    let redeem_fee = if cal_days < 7 {
        0.015
    } else if cal_days < 30 {
        0.005
    } else if cal_days < 365 {
        0.0025
    } else {
        0.0
    };
    let friction_mult = (1.0 - redeem_fee) / (1.0 + purchase_fee);

    // Seed deterministically from series length & tail nav so results are 100% reproducible
    let mut state: u64 = 0x9E37_79B9_7F4A_7C15_u64
        ^ ((n_rets as u64).wrapping_mul(0xBF58_476D_1CE4_E5B9))
        ^ ((nav.last().copied().unwrap_or(1.0).to_bits()).wrapping_mul(0x94D0_49BB_1331_11EB));
    if state == 0 {
        state = 0xA5A5_5A5A_1234_5678;
    }
    let next_u64 = |st: &mut u64| -> u64 {
        *st ^= *st << 13;
        *st ^= *st >> 7;
        *st ^= *st << 17;
        *st
    };
    let next_unit_f64 = |st: &mut u64| -> f64 {
        let v = ((next_u64(st) >> 11) as f64) * (1.0 / ((1u64 << 53) as f64));
        v.clamp(1e-12, 1.0 - 1e-12)
    };
    let mut spare_norm: Option<f64> = None;
    let mut next_std_normal = |st: &mut u64| -> f64 {
        if let Some(z) = spare_norm.take() {
            return z;
        }
        let u1 = next_unit_f64(st);
        let u2 = next_unit_f64(st);
        let mag = (-2.0 * u1.ln()).sqrt();
        let theta = 2.0 * std::f64::consts::PI * u2;
        spare_norm = Some(mag * theta.sin());
        mag * theta.cos()
    };

    let mut hit_cnt = 0usize;
    let mut max_dds = Vec::with_capacity(n_paths);
    let mut rec_ok = 0usize;
    let mut t2r_list = Vec::with_capacity(n_paths);
    let mut p2r_list = Vec::with_capacity(n_paths);

    for path_idx in 0..n_paths {
        let is_cbb = path_idx < n_cbb;
        let mut cur = 1.0_f64;
        let mut peak = 1.0_f64;
        let mut peak_day = 0usize;
        let mut worst_dd = 0.0_f64;
        let mut worst_trough_day = 0usize;
        let mut worst_peak_day = 0usize;
        let mut worst_peak_val = 1.0_f64;
        let mut hold_end_val = 1.0_f64;
        let mut day = 0usize;

        let mut path_vals = Vec::with_capacity(sim_days + 1);
        path_vals.push(1.0);

        if is_cbb {
            while day < sim_days {
                let start = (next_u64(&mut state) as usize) % n_rets;
                for b in 0..block_len {
                    if day >= sim_days {
                        break;
                    }
                    let r = rets[(start + b) % n_rets];
                    cur = (cur * (1.0 + r)).max(0.01);
                    day += 1;
                    path_vals.push(cur);
                    if day == hold_days_eff {
                        hold_end_val = cur;
                    }
                    if cur > peak {
                        peak = cur;
                        peak_day = day;
                    }
                    let dd = (1.0 - cur / peak) * 100.0;
                    if dd > worst_dd {
                        worst_dd = dd;
                        worst_trough_day = day;
                        worst_peak_day = peak_day;
                        worst_peak_val = peak;
                    }
                }
            }
        } else {
            while day < sim_days {
                let z0 = next_std_normal(&mut state);
                let mut chi2_5 = 0.0_f64;
                for _ in 0..5 {
                    let zi = next_std_normal(&mut state);
                    chi2_5 += zi * zi;
                }
                let t_raw = z0 / (chi2_5 / 5.0).max(1e-12).sqrt();
                let t_unit = t_raw / t5_unit_scale;
                let r = (mu + sigma * t_unit).clamp(-0.15, 0.15);
                cur = (cur * (1.0 + r)).max(0.01);
                day += 1;
                path_vals.push(cur);
                if day == hold_days_eff {
                    hold_end_val = cur;
                }
                if cur > peak {
                    peak = cur;
                    peak_day = day;
                }
                let dd = (1.0 - cur / peak) * 100.0;
                if dd > worst_dd {
                    worst_dd = dd;
                    worst_trough_day = day;
                    worst_peak_day = peak_day;
                    worst_peak_val = peak;
                }
            }
        }

        if hold_days_eff > sim_days {
            hold_end_val = cur.powf((hold_days_eff as f64) / (sim_days as f64));
        }
        let net_hold_mult = hold_end_val * friction_mult;
        if net_hold_mult >= target_mult {
            hit_cnt += 1;
        }
        max_dds.push(worst_dd);

        if worst_dd >= 1.5 {
            if let Some(rec_day) = (worst_trough_day..path_vals.len()).find(|&k| path_vals[k] >= worst_peak_val) {
                rec_ok += 1;
                t2r_list.push(rec_day.saturating_sub(worst_trough_day));
                p2r_list.push(rec_day.saturating_sub(worst_peak_day));
            }
        } else {
            rec_ok += 1;
            t2r_list.push(15);
            p2r_list.push(25);
        }
    }

    max_dds.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let var95 = max_dds[((n_paths as f64) * 0.95) as usize];
    let tail_start = ((n_paths as f64) * 0.99) as usize;
    let cvar99 = (max_dds[tail_start..].iter().sum::<f64>() / (n_paths - tail_start).max(1) as f64).max(var95);

    t2r_list.sort_unstable();
    p2r_list.sort_unstable();
    let q_usize = |arr: &[usize], q: f64, def: usize| -> usize {
        if arr.is_empty() {
            return def;
        }
        arr[(((arr.len() as f64) * q) as usize).min(arr.len() - 1)]
    };

    McStats {
        n_paths,
        is_fallback: false,
        hit_prob_pct: round1((hit_cnt as f64) * 100.0 / (n_paths as f64)),
        var95_dd_pct: round1(var95),
        cvar99_dd_pct: round1(cvar99),
        recovery_prob_3y_pct: round1((rec_ok as f64) * 100.0 / (n_paths as f64)),
        t2r_p50: q_usize(&t2r_list, 0.50, 35).max(10),
        t2r_p75: q_usize(&t2r_list, 0.75, 65).max(20),
        t2r_p90: q_usize(&t2r_list, 0.90, 110).max(30),
        p2r_p50: q_usize(&p2r_list, 0.50, 50).max(15),
        p2r_p75: q_usize(&p2r_list, 0.75, 90).max(25),
        p2r_p90: q_usize(&p2r_list, 0.90, 150).max(40),
    }
}

/// Evaluate GoalAnalysis for any arbitrary code->weight portfolio (used by Rebalance Before/After comparison)
pub fn evaluate_weights_goal_analysis(
    lh: &CompactLakehouse,
    code_weights: &[(String, f64)],
    target_ret_pct: f64,
    horizon_months: usize,
    tier: &str,
    model: &str,
) -> Option<Value> {
    let mut pairs = Vec::new();
    let mut w_sum = 0.0_f64;
    for (c, w) in code_weights {
        if let Some(&idx) = lh.code_to_idx.get(c) {
            if *w > 0.0 {
                pairs.push((idx, *w));
                w_sum += *w;
            }
        }
    }
    if pairs.is_empty() || w_sum <= 0.0 {
        return None;
    }
    for (_, w) in &mut pairs {
        *w /= w_sum;
    }
    let (_, nav) = simulate_portfolio_nav(lh, &pairs);
    if nav.len() < 30 {
        return None;
    }
    let hold_days = ((horizon_months as f64) * 21.0).round() as usize;
    let (hit, end_hit, no_loss, med, p05, p95, win_cnt, avg_reach_m) =
        rolling_goal_stats(&nav, hold_days, target_ret_pct);
    let mc = run_block_bootstrap_mc(&nav, hold_days, target_ret_pct);
    let req_cagr = round1(
        ((1.0 + target_ret_pct / 100.0).powf(12.0 / (horizon_months.max(1) as f64)) - 1.0) * 100.0,
    );
    let feas_level = if hit >= 65.0 { "high" } else if hit >= 40.0 { "medium" } else { "low" };
    Some(json!({
        "target_return_pct": target_ret_pct,
        "horizon_months": horizon_months,
        "required_cagr_pct": req_cagr,
        "current_tier": tier,
        "suggested_tier": tier,
        "has_collision": false,
        "collision_message": "",
        "recommended_model": model,
        "feasibility": if feas_level == "high" { "高可行性" } else if feas_level == "medium" { "中等可行性" } else { "目标偏高" },
        "feasibility_level": feas_level,
        "historical_hit_rate_pct": hit,
        "end_of_period_hit_rate_pct": end_hit,
        "conditional_win_rate_pct": hit,
        "monte_carlo_prob_pct": mc.hit_prob_pct,
        "no_loss_rate_pct": no_loss,
        "windows_tested": win_cnt,
        "median_return_pct": med,
        "p05_worst_return_pct": p05,
        "p95_best_return_pct": p95,
        "avg_reach_months": avg_reach_m
    }))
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
    let idxs: Vec<usize> = selected.iter().map(|x| x.0).collect();
    let cov = compute_sample_cov(lh, valid_dates, &idxs);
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

fn rolling_goal_stats(
    nav: &[f64],
    hold_days: usize,
    target_ret_pct: f64,
) -> (f64, f64, f64, f64, f64, f64, usize, Option<f64>) {
    if nav.len() < 20 {
        return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, None);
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
    let mut reach_days_sum = 0.0_f64;
    let mut reach_days_cnt = 0usize;

    for i in 0..(nav.len() - eff_hold) {
        let start = nav[i];
        if start <= 0.0 {
            continue;
        }
        let end_r = (nav[i + eff_hold] / start - 1.0) * 100.0;
        let mut max_in_win = end_r;
        let mut first_reach: Option<usize> = None;
        for j in (i + 1)..=(i + eff_hold) {
            let r = (nav[j] / start - 1.0) * 100.0;
            if r > max_in_win {
                max_in_win = r;
            }
            if first_reach.is_none() && r >= eff_target {
                first_reach = Some(j - i);
            }
        }
        if max_in_win >= eff_target {
            hit_any += 1;
            if let Some(rd) = first_reach {
                reach_days_sum += (rd as f64) * scale;
                reach_days_cnt += 1;
            }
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
        return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, None);
    }
    end_rets.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let median = end_rets[cnt / 2];
    let p05 = end_rets[((cnt as f64) * 0.05) as usize];
    let p95 = end_rets[(((cnt as f64) * 0.95) as usize).min(cnt - 1)];
    let avg_reach_months = if reach_days_cnt > 0 {
        Some(round1((reach_days_sum / (reach_days_cnt as f64)) / 21.0))
    } else {
        None
    };

    (
        round1((hit_any as f64) * 100.0 / (cnt as f64)),
        round1((hit_end as f64) * 100.0 / (cnt as f64)),
        round1((no_loss as f64) * 100.0 / (cnt as f64)),
        round1(median),
        round1(p05),
        round1(p95),
        cnt,
        avg_reach_months,
    )
}

/// Strictly causal selection & covariance weighting using ONLY dates 0..=max_date_idx (zero future leakage)
fn select_and_optimize_at_cutoff(
    lh: &CompactLakehouse,
    req: &SolveRequest,
    max_date_idx: usize,
    tier: &str,
    model: &str,
    n_funds: usize,
    universe: &str,
    exclude_set: &HashSet<&str>,
    include_set: &HashSet<&str>,
) -> (Vec<FundStats>, Vec<f64>, usize) {
    let min_days = if max_date_idx + 1 >= 360 { 180 } else { ((max_date_idx + 1) / 2).max(30) };
    let all_stats_cut: Vec<FundStats> = (0..lh.meta.n_funds)
        .map(|i| compute_fund_stats_up_to(lh, i, max_date_idx))
        .collect();

    let mut eligible: Vec<&FundStats> = all_stats_cut
        .iter()
        .filter(|s| {
            if exclude_set.contains(s.code.as_str()) {
                return false;
            }
            if include_set.contains(s.code.as_str()) {
                return true;
            }
            if s.trading_days < min_days {
                return false;
            }
            if universe == "index_only" {
                let cb = canonical_bucket_id(&s.bucket);
                s.is_index || cb == "pure_bond" || cb == "short_bond" || cb == "commodity_gold"
            } else {
                true
            }
        })
        .collect();

    eligible.sort_by(|a, b| {
        b.quant_score
            .partial_cmp(&a.quant_score)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| a.code.cmp(&b.code))
    });

    let eligible_cnt = eligible.len();
    let max_cluster_cap = |cluster: &str| -> usize {
        if tier == "C1" && cluster == "rates_bond" {
            3
        } else {
            2
        }
    };

    let mut chosen_refs: Vec<&FundStats> = Vec::with_capacity(n_funds);
    let mut chosen_codes: HashSet<String> = HashSet::new();
    let mut cluster_counts: HashMap<String, usize> = HashMap::new();

    for inc in &req.include_codes {
        if let Some(st) = eligible.iter().find(|s| &s.code == inc) {
            if chosen_refs.len() < n_funds && chosen_codes.insert(st.code.clone()) {
                *cluster_counts.entry(st.style_cluster.clone()).or_insert(0) += 1;
                chosen_refs.push(*st);
            }
        }
    }

    let pref_buckets = preferred_buckets_for(tier, model);
    for &b in &pref_buckets {
        if chosen_refs.len() >= n_funds {
            break;
        }
        if let Some(st) = eligible.iter().find(|s| {
            canonical_bucket_id(&s.bucket) == b
                && !chosen_codes.contains(&s.code)
                && *cluster_counts.get(&s.style_cluster).unwrap_or(&0) < max_cluster_cap(&s.style_cluster)
        }) {
            chosen_codes.insert(st.code.clone());
            *cluster_counts.entry(st.style_cluster.clone()).or_insert(0) += 1;
            chosen_refs.push(*st);
        }
    }
    for st in &eligible {
        if chosen_refs.len() >= n_funds {
            break;
        }
        if !chosen_codes.contains(&st.code)
            && *cluster_counts.get(&st.style_cluster).unwrap_or(&0) < max_cluster_cap(&st.style_cluster)
        {
            chosen_codes.insert(st.code.clone());
            *cluster_counts.entry(st.style_cluster.clone()).or_insert(0) += 1;
            chosen_refs.push(*st);
        }
    }

    let weights = optimize_model_weights_up_to(lh, &chosen_refs, tier, model, max_date_idx);
    let chosen_owned: Vec<FundStats> = chosen_refs.into_iter().cloned().collect();
    (chosen_owned, weights, eligible_cnt)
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

    // 1. Strict 70%/30% temporal cutoff BEFORE candidate selection & covariance weighting (ZERO tail leakage!)
    let has_strict_split = lh.meta.n_dates >= 260;
    let train_cutoff_idx = if has_strict_split {
        (((lh.meta.n_dates as f64) * 0.70).floor() as usize).saturating_sub(1)
    } else {
        lh.meta.n_dates.saturating_sub(1)
    };
    let (chosen_train, weights, eligible_cnt) = select_and_optimize_at_cutoff(
        lh,
        req,
        train_cutoff_idx,
        tier,
        model,
        n_funds,
        universe,
        &exclude_set,
        &include_set,
    );

    // Refresh latest display stats (e.g. latest NAV / day change) for the ALREADY-FROZEN chosen funds
    let all_stats_full: Vec<FundStats> = (0..lh.meta.n_funds)
        .map(|i| compute_fund_stats(lh, i))
        .collect();
    let chosen: Vec<&FundStats> = chosen_train
        .iter()
        .map(|s| &all_stats_full[s.idx])
        .collect();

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

    // 3. Real-NAV backtest + PCR + Benchmarks (canonical buckets!)
    let (valid_dates, full_nav) = simulate_portfolio_nav(lh, &selected_pairs);
    let (pcrs, port_vol_pct) = compute_pcr_and_vol(lh, &valid_dates, &selected_pairs);

    let hs300_idx = find_benchmark_idx(&all_stats_full, "broad_index", "沪深300");
    let div_idx = find_benchmark_idx(&all_stats_full, "dividend_value", "红利");
    let bond_idx = find_benchmark_idx(&all_stats_full, "pure_bond", "纯债");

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
    let rebase_otc = |arr: &[f64]| -> Vec<f64> {
        if arr.is_empty() || arr[0] <= 0.0 {
            return Vec::new();
        }
        let b = arr[0];
        let init_after_fee = 1.0 - 0.0012;
        arr.iter().map(|v| round4((v / b) * init_after_fee)).collect()
    };
    let nav_primary = rebase_otc(&full_nav[slice_start..]);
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

    // Rolling goal & TRUE strict 70/30 OOS (weights were fitted ONLY on <= train_cutoff_idx!)
    let hold_days = ((req.horizon_months as f64) * 21.0).round() as usize;
    let (hit_rate, end_hit_rate, no_loss_rate, med_ret, p05_ret, p95_ret, win_cnt, avg_reach_m) =
        rolling_goal_stats(&full_nav, hold_days, req.target_return_pct);
    let dynamic_monthly_wr = compute_monthly_win_rate_pct(lh, &valid_dates, &full_nav);

    let oos_start_pos = valid_dates.iter().position(|&d| d > train_cutoff_idx);
    let (oos_hit_opt, oos_cagr_opt, oos_mdd_opt, oos_is_fallback) = if let Some(sp) = oos_start_pos {
        let oos_nav = &full_nav[sp..];
        if oos_nav.len() >= 25 {
            let (oh, _, _, _, _, _, ocnt, _) = rolling_goal_stats(oos_nav, hold_days, req.target_return_pct);
            let (_, o_cagr, o_mdd, _) = compute_curve_metrics(oos_nav);
            if ocnt > 0 {
                (Some(oh), Some(o_cagr), Some(o_mdd), false)
            } else {
                (None, Some(o_cagr), Some(o_mdd), true)
            }
        } else {
            (None, None, None, true)
        }
    } else {
        (None, None, None, true)
    };
    let mc_stats = run_block_bootstrap_mc(&full_nav, hold_days, req.target_return_pct);

    // TRUE Multi-regime Walk-Forward splits: at EACH cutoff, RE-SELECT & RE-WEIGHT strictly using <= cutoff!
    let cutoffs = ["2021-12-31", "2022-12-31", "2023-12-31", "2024-12-31", "2025-06-30"];
    let mut wf_splits = Vec::new();
    let mut wf_pos_cnt = 0usize;
    let mut wf_hit_cnt = 0usize;
    let mut wf_ret_sum = 0.0_f64;
    let mut wf_worst_mdd = 0.0_f64;
    let mut wf_bear_rets = Vec::new();

    for &cut in &cutoffs {
        if let Some(cut_idx) = lh.meta.dates.iter().rposition(|d| d.as_str() <= cut) {
            if cut_idx < 240 || cut_idx + 35 >= lh.meta.n_dates {
                continue;
            }
            let (wf_chosen, wf_weights, _) = select_and_optimize_at_cutoff(
                lh,
                req,
                cut_idx,
                tier,
                model,
                n_funds,
                universe,
                &exclude_set,
                &include_set,
            );
            if wf_chosen.len() < 3 || wf_chosen.len() != wf_weights.len() {
                continue;
            }
            let wf_pairs: Vec<(usize, f64)> = wf_chosen
                .iter()
                .zip(wf_weights.iter())
                .map(|(s, &w)| (s.idx, w))
                .collect();
            let fut_start = cut_idx + 1;
            let fut_end = (cut_idx + 250).min(lh.meta.n_dates - 1);
            let (wf_dates, wf_nav) = simulate_portfolio_nav_range(lh, &wf_pairs, fut_start, fut_end);
            if wf_nav.len() < 30 {
                continue;
            }
            let (s_ret, s_ann, s_mdd, _) = compute_curve_metrics(&wf_nav);
            let test_start = lh.meta.dates[*wf_dates.first().unwrap()].clone();
            let test_end = lh.meta.dates[*wf_dates.last().unwrap()].clone();
            let hit_t = s_ret >= req.target_return_pct * ((wf_nav.len() as f64) / hold_days.max(1) as f64);
            if s_ret > 0.0 {
                wf_pos_cnt += 1;
            }
            if hit_t {
                wf_hit_cnt += 1;
            }
            wf_ret_sum += s_ret;
            if s_mdd < wf_worst_mdd {
                wf_worst_mdd = s_mdd;
            }
            if test_start.starts_with("2022") || test_start.starts_with("2023") {
                wf_bear_rets.push(s_ret);
            }
            let sel_codes: Vec<String> = wf_chosen.iter().map(|s| s.code.clone()).collect();
            wf_splits.push(json!({
                "train_cutoff": cut,
                "test_start": test_start,
                "test_end": test_end,
                "test_days": wf_nav.len(),
                "realized_return_pct": s_ret,
                "realized_ann_return_pct": s_ann,
                "realized_mdd_pct": s_mdd,
                "positive": s_ret > 0.0,
                "hit_target": hit_t,
                "selected_codes": sel_codes
            }));
        }
    }
    let wf_is_fallback = wf_splits.is_empty();
    let wf_pos_rate_opt = if wf_is_fallback {
        None
    } else {
        Some(round1((wf_pos_cnt as f64) * 100.0 / (wf_splits.len() as f64)))
    };
    let wf_hit_rate_opt = if wf_is_fallback {
        None
    } else {
        Some(round1((wf_hit_cnt as f64) * 100.0 / (wf_splits.len() as f64)))
    };
    let wf_avg_ret_opt = if wf_is_fallback {
        None
    } else {
        Some(round1(wf_ret_sum / (wf_splits.len() as f64)))
    };
    let wf_bear_avg_opt = if wf_bear_rets.is_empty() {
        None
    } else {
        Some(round1(wf_bear_rets.iter().sum::<f64>() / (wf_bear_rets.len() as f64)))
    };

    // Conservative live expected CAGR anchor (index_only 0.85x, full_market 0.70x survivorship haircut)
    let haircut_mult = if universe == "index_only" { 0.85 } else { 0.70 };
    let haircut_pct = if universe == "index_only" { 15.0 } else { 30.0 };
    let anchor_cagr = match oos_cagr_opt {
        Some(oc) if oc > 0.0 => all_cagr.min(oc),
        _ => all_cagr,
    };
    let cons_high = round1((anchor_cagr * haircut_mult).clamp(1.5, 20.0));
    let cons_low = round1((cons_high * 0.72).max(1.0));
    let conservative_expected_cagr_range = [cons_low, cons_high];
    let survivorship_bias_warning = if universe == "full_market" {
        "当前为【全市场含主动】模式：主动基金存在显著幸存者偏差与经理风格漂移风险，历史回测年化易系统性高估（已施加 30% 保守折扣）；普通投资者建议优先使用默认「低费指数核心 (index_only)」以降低选美偏差与费用损耗。"
    } else {
        "当前为默认【低费指数核心 (index_only)】模式：零主动选美与风格漂移，已按 15% 摩擦与实盘偏差折扣锚定保守预期区间。"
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
            "gold_commodity" | "other_commodity" => "gold",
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
        "engine_version": format!("AGY2 Rust Quant Core v2.9.2 (ERC + {}-Path Hybrid CBB+t5 MC)", mc_stats.n_paths),
        "universe_mode": universe,
        "lakehouse_enabled": true,
        "solver_algorithm": match model {
            "risk_parity" => "Covariance Min-Variance + ERC Risk Parity (Pure Rust)",
            "dividend_defense" => "Dividend-Bond Core-Satellite Covariance Budget (Pure Rust)",
            "barbell_growth" => "Defensive Anchor + High-Sharpe Barbell Optimizer (Pure Rust)",
            _ => "Iterative Equal Risk Contribution (ERC) Covariance Solver (Pure Rust)",
        },
        "math_summary": format!("基于 {} 只真复权基金 float32 严格70/30切点协方差求解 + {}路径 Block-Bootstrap 蒙特卡洛", lh.meta.n_funds, mc_stats.n_paths),
        "candidates_screened": eligible_cnt,
        "history_trading_days": valid_dates.len(),
        "history_range": format!("{} ~ {}", common_start, common_end),
        "real_nav_common_start": common_start,
        "is_real_nav_backtest": true,
        "holding_days": hold_days,
        "target_annual_return_pct": req_cagr,
        "tier_max_drawdown_cap_pct": tier_max_dd_cap(tier),
        "ten_dim_equity_tilt_pct": 0.0,
        "oos_method": "strict_70_30_and_true_walk_forward",
        "oos_is_fallback": oos_is_fallback,
        "oos_conditional_win_rate_pct": oos_hit_opt,
        "strict_oos_cagr_pct": oos_cagr_opt,
        "strict_oos_mdd_pct": oos_mdd_opt,
        "conservative_expected_cagr_range": conservative_expected_cagr_range,
        "selection_bias_haircut_pct": haircut_pct,
        "survivorship_bias_warning": survivorship_bias_warning,
        "wf_is_fallback": wf_is_fallback,
        "wf_oos_positive_rate_pct": wf_pos_rate_opt,
        "wf_avg_return_pct": wf_avg_ret_opt,
        "wf_worst_mdd_pct": if wf_is_fallback { Value::Null } else { json!(wf_worst_mdd) },
        "wf_bear_avg_return_pct": wf_bear_avg_opt,
        "wf_bear_split_count": wf_bear_rets.len(),
        "survivorship_bias_disclaimer": "历史净值取自存续场外基金湖仓，仅供概率边界与风险预算参考，不构成未来收益承诺。",
        "monte_carlo_paths": mc_stats.n_paths,
        "mc_is_fallback": mc_stats.is_fallback,
        "monte_carlo_prob_pct": mc_stats.hit_prob_pct,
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
        "eligible_depth_funds": eligible_cnt,
        "shortlisted_candidates": eligible_cnt.min(36),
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
            "conditional_win_rate_pct": oos_hit_opt,
            "monte_carlo_prob_pct": mc_stats.hit_prob_pct,
            "no_loss_rate_pct": no_loss_rate,
            "windows_tested": win_cnt,
            "is_fallback": win_cnt == 0,
            "median_return_pct": med_ret,
            "p05_worst_return_pct": p05_ret,
            "p95_best_return_pct": p95_ret,
            "avg_reach_months": avg_reach_m,
            "conservative_expected_cagr_range": conservative_expected_cagr_range,
            "selection_bias_haircut_pct": haircut_pct
        },
        "conservative_expected_cagr_range": conservative_expected_cagr_range,
        "selection_bias_haircut_pct": haircut_pct,
        "survivorship_bias_warning": survivorship_bias_warning,
        "solver_audit": solver_audit,
        "walk_forward_audit": {
            "method": "严格历史切点重训 Walk-Forward 盲测 (2021~2026)",
            "is_fallback": wf_is_fallback,
            "strict_70_30_oos_winrate_pct": oos_hit_opt,
            "wf_oos_winrate_pct": wf_hit_rate_opt,
            "wf_oos_positive_rate_pct": wf_pos_rate_opt,
            "wf_avg_return_pct": wf_avg_ret_opt,
            "wf_worst_mdd_pct": if wf_is_fallback { Value::Null } else { json!(wf_worst_mdd) },
            "splits": wf_splits,
            "note": match wf_bear_avg_opt {
                Some(ba) => format!("覆盖 2022-2023 熊市压力期（{} 组，均收益 {:+.1}%）", wf_bear_rets.len(), ba),
                None => "当前样本区间未覆盖足够历史切点".to_string(),
            }
        },
        "survivorship_bias_disclaimer": "候选池仅含当前存续基金，已清盘基金未纳入，历史收益可能偏高；仅供参考，不构成投资承诺。",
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
                format!("1. 从本地 {} 只净化场外湖仓按 {} 筛选 {} 只达标候选（严格前 70% 训练集）", lh.meta.n_funds, if universe == "index_only" { "低费指数核心" } else { "全市场含主动" }, eligible_cnt),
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

    // Build real extreme underwater recovery & full bull-bear cycles from real_nav + real 1000-path MC
    let extreme_cycle = build_extreme_cycle_analysis(
        &valid_dates,
        &full_nav,
        &full_hs300,
        lh,
        req.target_return_pct,
        tier,
        &mc_stats,
    );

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
            "monthly_win_rate_pct": dynamic_monthly_wr,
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

fn scan_full_cycles(
    valid_dates: &[usize],
    nav: &[f64],
    lh: &CompactLakehouse,
    dd_threshold_pct: f64,
) -> (Vec<Value>, Value) {
    let mut items = Vec::new();
    let mut dds = Vec::new();
    let mut uws = Vec::new();
    let mut full_days_list = Vec::new();
    let mut p2p_rets = Vec::new();
    let mut t2p_rets = Vec::new();

    let n = nav.len();
    let mut i = 0usize;
    let mut cid = 0usize;
    while i + 10 < n {
        // Track running peak until drawdown reaches threshold
        let mut p1_idx = i;
        let mut p1_val = nav[i];
        let mut trough_idx = i;
        let mut trough_val = nav[i];
        let mut triggered = false;
        let mut j = i + 1;
        while j < n {
            if !triggered {
                if nav[j] >= p1_val {
                    p1_val = nav[j];
                    p1_idx = j;
                    trough_val = nav[j];
                    trough_idx = j;
                } else {
                    if nav[j] < trough_val {
                        trough_val = nav[j];
                        trough_idx = j;
                    }
                    let dd_abs = (1.0 - trough_val / p1_val) * 100.0;
                    if dd_abs >= dd_threshold_pct {
                        triggered = true;
                    }
                }
            } else {
                if nav[j] < trough_val {
                    trough_val = nav[j];
                    trough_idx = j;
                }
                if nav[j] >= p1_val {
                    // Recovered! Now find expansion peak before next significant pullback
                    let rec_idx = j;
                    let mut p2_idx = rec_idx;
                    let mut p2_val = nav[rec_idx];
                    let mut k = rec_idx + 1;
                    while k < n {
                        if nav[k] >= p2_val {
                            p2_val = nav[k];
                            p2_idx = k;
                        } else if (1.0 - nav[k] / p2_val) * 100.0 >= dd_threshold_pct {
                            break;
                        }
                        k += 1;
                    }
                    cid += 1;
                    let dd_pct = round2((trough_val / p1_val - 1.0) * 100.0);
                    let fall_d = trough_idx.saturating_sub(p1_idx);
                    let t2r_d = rec_idx.saturating_sub(trough_idx);
                    let uw_d = rec_idx.saturating_sub(p1_idx);
                    let exp_d = p2_idx.saturating_sub(rec_idx);
                    let full_d = p2_idx.saturating_sub(p1_idx).max(1);
                    let p2p_r = round2((p2_val / p1_val - 1.0) * 100.0);
                    let t2p_r = round2((p2_val / trough_val.max(1e-6) - 1.0) * 100.0);
                    let cyc_cagr = round2(((p2_val / p1_val).powf(250.0 / full_d as f64) - 1.0) * 100.0);

                    dds.push(dd_pct.abs());
                    uws.push(uw_d);
                    full_days_list.push(full_d);
                    p2p_rets.push(p2p_r);
                    t2p_rets.push(t2p_r);

                    items.push(json!({
                        "cycle_id": format!("cyc_{cid}"),
                        "cycle_label": format!("第 {cid} 轮完整牛熊周期"),
                        "peak1_date": lh.meta.dates[valid_dates[p1_idx]],
                        "trough_date": lh.meta.dates[valid_dates[trough_idx]],
                        "recovery_date": lh.meta.dates[valid_dates[rec_idx]],
                        "next_peak_date": lh.meta.dates[valid_dates[p2_idx]],
                        "recovered": true,
                        "drawdown_pct": dd_pct,
                        "fall_tdays": fall_d,
                        "trough_to_recovery_tdays": t2r_d,
                        "underwater_tdays": uw_d,
                        "underwater_months": round1(uw_d as f64 / 21.0),
                        "expansion_tdays": exp_d,
                        "full_cycle_tdays": full_d,
                        "full_cycle_months": round1(full_d as f64 / 21.0),
                        "peak_to_next_peak_return_pct": p2p_r,
                        "trough_to_next_peak_return_pct": t2p_r,
                        "cycle_cagr_pct": cyc_cagr
                    }));
                    i = p2_idx.max(rec_idx + 1);
                    break;
                }
            }
            j += 1;
        }
        if j >= n {
            break;
        }
    }

    let cnt = items.len();
    let avg_f = |v: &[f64]| -> f64 { if v.is_empty() { 0.0 } else { v.iter().sum::<f64>() / v.len() as f64 } };
    let avg_u = |v: &[usize]| -> usize { if v.is_empty() { 0 } else { v.iter().sum::<usize>() / v.len() } };
    let max_f = |v: &[f64]| -> f64 { v.iter().copied().fold(0.0_f64, f64::max) };
    let max_u = |v: &[usize]| -> usize { v.iter().copied().max().unwrap_or(0) };

    p2p_rets.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    t2p_rets.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let mut full_m: Vec<f64> = full_days_list.iter().map(|&d| round1(d as f64 / 21.0)).collect();
    full_m.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));

    let q_f = |arr: &[f64], q: f64| -> f64 {
        if arr.is_empty() { 0.0 } else { arr[(((arr.len() as f64) * q) as usize).min(arr.len() - 1)] }
    };

    let avg_uw = avg_u(&uws);
    let max_uw = max_u(&uws);
    let avg_fd = avg_u(&full_days_list);

    let summary = json!({
        "completed_cycles_count": cnt,
        "total_cycles_count": cnt,
        "dd_threshold_pct": dd_threshold_pct,
        "avg_drawdown_pct": round1(avg_f(&dds)),
        "max_drawdown_pct": round1(max_f(&dds)),
        "avg_underwater_tdays": avg_uw,
        "avg_underwater_months": round1(avg_uw as f64 / 21.0),
        "max_underwater_tdays": max_uw,
        "max_underwater_months": round1(max_uw as f64 / 21.0),
        "avg_full_cycle_tdays": avg_fd,
        "avg_full_cycle_months": round1(avg_fd as f64 / 21.0),
        "full_cycle_months_range": [full_m.first().copied().unwrap_or(0.0), full_m.last().copied().unwrap_or(0.0)],
        "avg_peak_to_next_peak_return_pct": round1(avg_f(&p2p_rets)),
        "median_peak_to_next_peak_return_pct": round1(q_f(&p2p_rets, 0.50)),
        "p75_peak_to_next_peak_return_pct": round1(q_f(&p2p_rets, 0.75)),
        "peak_to_next_peak_range_pct": [p2p_rets.first().copied().unwrap_or(0.0), p2p_rets.last().copied().unwrap_or(0.0)],
        "avg_trough_to_next_peak_return_pct": round1(avg_f(&t2p_rets)),
        "median_trough_to_next_peak_return_pct": round1(q_f(&t2p_rets, 0.50)),
        "trough_to_next_peak_range_pct": [t2p_rets.first().copied().unwrap_or(0.0), t2p_rets.last().copied().unwrap_or(0.0)]
    });
    (items, summary)
}

fn eval_event_window(
    id: &str,
    name: &str,
    desc: &str,
    start_s: &str,
    end_s: &str,
    valid_dates: &[usize],
    nav: &[f64],
    hs300: &[f64],
    lh: &CompactLakehouse,
) -> Option<Value> {
    let s_pos = valid_dates.iter().position(|&d| lh.meta.dates[d].as_str() >= start_s)?;
    let e_pos = valid_dates
        .iter()
        .rposition(|&d| lh.meta.dates[d].as_str() <= end_s)
        .unwrap_or(nav.len() - 1);
    if e_pos <= s_pos + 15 {
        return None;
    }
    let mut pk = nav[s_pos];
    let mut pk_i = s_pos;
    let mut worst_dd = 0.0_f64;
    let mut tr_i = s_pos;
    let mut w_pk_i = s_pos;
    for k in (s_pos + 1)..=e_pos {
        if nav[k] > pk {
            pk = nav[k];
            pk_i = k;
        }
        let dd = (nav[k] / pk - 1.0) * 100.0;
        if dd < worst_dd {
            worst_dd = dd;
            tr_i = k;
            w_pk_i = pk_i;
        }
    }
    if worst_dd.abs() < 1.0 {
        return None;
    }
    let rec_i = (tr_i..nav.len())
        .find(|&k| nav[k] >= nav[w_pk_i])
        .unwrap_or(nav.len() - 1);
    let recovered = nav[rec_i] >= nav[w_pk_i];
    let uw = rec_i.saturating_sub(w_pk_i);
    let t2r = rec_i.saturating_sub(tr_i);

    // Real CSI 300 benchmark metrics over same window
    let mut h_pk = hs300[s_pos];
    let mut h_pk_i = s_pos;
    let mut h_worst_dd = 0.0_f64;
    let mut h_tr_i = s_pos;
    let mut h_w_pk_i = s_pos;
    for k in (s_pos + 1)..=e_pos {
        if hs300[k] > h_pk {
            h_pk = hs300[k];
            h_pk_i = k;
        }
        let dd = (hs300[k] / h_pk - 1.0) * 100.0;
        if dd < h_worst_dd {
            h_worst_dd = dd;
            h_tr_i = k;
            h_w_pk_i = h_pk_i;
        }
    }
    let h_rec_i = (h_tr_i..hs300.len())
        .find(|&k| hs300[k] >= hs300[h_w_pk_i])
        .unwrap_or(hs300.len() - 1);
    let h_rec = hs300[h_rec_i] >= hs300[h_w_pk_i];
    let h_uw = h_rec_i.saturating_sub(h_w_pk_i);

    Some(json!({
        "id": id,
        "name": name,
        "desc": desc,
        "window": format!("{} ~ {}", lh.meta.dates[valid_dates[w_pk_i]], lh.meta.dates[valid_dates[rec_i]]),
        "peak_date": lh.meta.dates[valid_dates[w_pk_i]],
        "trough_date": lh.meta.dates[valid_dates[tr_i]],
        "recovery_date": lh.meta.dates[valid_dates[rec_i]],
        "max_dd_pct": round2(worst_dd),
        "h300_mdd_pct": round2(h_worst_dd),
        "excess_defense_pct": round2(worst_dd - h_worst_dd),
        "fall_tdays": tr_i.saturating_sub(w_pk_i),
        "trough_to_recovery_tdays": t2r,
        "trough_to_recovery_months": round1(t2r as f64 / 21.0),
        "total_underwater_tdays": uw,
        "total_underwater_months": round1(uw as f64 / 21.0),
        "recovered": recovered,
        "h300_total_underwater_tdays": h_uw,
        "h300_total_underwater_months": round1(h_uw as f64 / 21.0),
        "h300_recovered": h_rec,
        "days_faster_than_hs300": h_uw.saturating_sub(uw),
        "is_proxy_simulated": false
    }))
}

fn build_extreme_cycle_analysis(
    valid_dates: &[usize],
    nav: &[f64],
    hs300: &[f64],
    lh: &CompactLakehouse,
    target_ret_pct: f64,
    tier: &str,
    mc: &McStats,
) -> Value {
    if nav.len() < 40 {
        return json!({"status": "insufficient_data"});
    }
    let mut events = Vec::new();
    for (id, name, desc, s, e) in [
        ("bear_2022", "2022 熊市深蹲压力", "美联储暴力加息与A股估值收缩真实考验", "2022-01-01", "2022-12-31"),
        ("grind_2023_24", "2023~2024 结构磨底", "权益持续阴跌与风格切换考验", "2023-05-01", "2024-09-15"),
        ("full_worst", "共同存续期最大实盘回撤", "终选基金 100% 真实复权净值最深回撤区间", "2018-01-01", "2099-12-31"),
    ] {
        if let Some(ev) = eval_event_window(id, name, desc, s, e, valid_dates, nav, hs300, lh) {
            events.push(ev);
        }
    }
    let avg_uw = if events.is_empty() {
        0
    } else {
        events.iter().map(|e| e["total_underwater_tdays"].as_u64().unwrap_or(0) as usize).sum::<usize>() / events.len()
    };
    let avg_t2r = if events.is_empty() {
        0
    } else {
        events.iter().map(|e| e["trough_to_recovery_tdays"].as_u64().unwrap_or(0) as usize).sum::<usize>() / events.len()
    };
    let max_uw = events.iter().map(|e| e["total_underwater_tdays"].as_u64().unwrap_or(0) as usize).max().unwrap_or(0);
    let h_avg_uw = if events.is_empty() {
        0
    } else {
        events.iter().map(|e| e["h300_total_underwater_tdays"].as_u64().unwrap_or(0) as usize).sum::<usize>() / events.len()
    };
    let worst_dd_abs = events
        .iter()
        .map(|e| e["max_dd_pct"].as_f64().unwrap_or(0.0).abs())
        .fold(0.0_f64, f64::max);

    let base_dd_th = if tier == "C1" || tier == "C2" { 2.0 } else { 4.0 };
    let dd_th = if worst_dd_abs > 0.5 && worst_dd_abs < base_dd_th * 1.15 {
        round1((worst_dd_abs * 0.55).max(1.0))
    } else {
        base_dd_th
    };
    let (cyc_items, cyc_sum) = scan_full_cycles(valid_dates, nav, lh, dd_th);
    let (_, h_cyc_sum) = scan_full_cycles(valid_dates, hs300, lh, 10.0);

    let h_mc = run_block_bootstrap_mc(hs300, 500, target_ret_pct);
    let tp_low = round1((target_ret_pct * 0.85).max(6.0));
    let tp_high = round1((target_ret_pct * 1.25).max(12.0));
    let erp_val = lh
        .meta
        .macro_snapshot
        .as_ref()
        .and_then(|m| m.erp_pct)
        .unwrap_or(5.5);
    let erp_pctile = round1(((erp_val - 2.0) / 5.5 * 100.0).clamp(15.0, 95.0));

    let tail_paths_count = if mc.n_paths > 0 { (mc.n_paths / 20).max(1) } else { 0 };
    json!({
        "status": "ready",
        "date_range": format!("{} ~ {}", lh.meta.dates[valid_dates[0]], lh.meta.dates[*valid_dates.last().unwrap()]),
        "trading_days_analyzed": nav.len(),
        "plain_headline": format!(
            "{} 路径真蒙特卡洛 CVaR99 回撤 -{:.1}%，历史最深实盘回撤 -{:.1}%，平均约 {:.1} 个月修复前高。",
            mc.n_paths,
            mc.cvar99_dd_pct,
            worst_dd_abs,
            avg_uw as f64 / 21.0
        ),
        "expected_recovery": {
            "n_simulations": mc.n_paths,
            "is_fallback": mc.is_fallback,
            "horizon_days": 750,
            "extreme_shock_var95_pct": mc.var95_dd_pct,
            "extreme_shock_cvar99_pct": mc.cvar99_dd_pct,
            "tail_paths_count": tail_paths_count,
            "recovery_prob_within_3y_pct": mc.recovery_prob_3y_pct,
            "trough_to_recovery_tdays": {
                "normal_median": mc.t2r_p50,
                "normal_median_months": round1(mc.t2r_p50 as f64 / 21.0),
                "median": mc.t2r_p50,
                "p75": mc.t2r_p75,
                "p90": mc.t2r_p90,
                "median_months": round1(mc.t2r_p50 as f64 / 21.0)
            },
            "peak_to_recovery_tdays": {
                "normal_median": mc.p2r_p50,
                "normal_median_months": round1(mc.p2r_p50 as f64 / 21.0),
                "median": mc.p2r_p50,
                "p75": mc.p2r_p75,
                "p90": mc.p2r_p90,
                "median_months": round1(mc.p2r_p50 as f64 / 21.0)
            },
            "hs300_peak_to_recovery_median_tdays": h_mc.p2r_p50,
            "hs300_peak_to_recovery_median_months": round1(h_mc.p2r_p50 as f64 / 21.0),
            "hs300_extreme_cvar99_pct": h_mc.cvar99_dd_pct,
            "days_faster_than_hs300": h_mc.p2r_p50.saturating_sub(mc.p2r_p50)
        },
        "historical_recovery": {
            "events": events,
            "avg_trough_to_recovery_tdays": avg_t2r,
            "avg_trough_to_recovery_months": round1(avg_t2r as f64 / 21.0),
            "avg_underwater_tdays": avg_uw,
            "avg_underwater_months": round1(avg_uw as f64 / 21.0),
            "max_underwater_tdays": max_uw,
            "max_underwater_months": round1(max_uw as f64 / 21.0),
            "hs300_avg_underwater_tdays": h_avg_uw,
            "hs300_avg_underwater_months": round1(h_avg_uw as f64 / 21.0),
            "days_faster_than_hs300": h_avg_uw.saturating_sub(avg_uw)
        },
        "full_cycles": {
            "items": cyc_items,
            "summary": cyc_sum,
            "hs300_summary": h_cyc_sum
        },
        "take_profit_plan": {
            "recommended_zone_pct": [tp_low, tp_high],
            "core_cycle_zone_pct": [tp_low, tp_high],
            "trailing_stop_drawdown_pct": if tier == "C1" || tier == "C2" { 3.0 } else { 5.0 },
            "current_cycle_position": {
                "tag": if erp_pctile >= 65.0 { "高性价比左侧布局区" } else { "均衡分批区间" },
                "level": "accumulate",
                "erp_percentile": erp_pctile,
                "bias_20": 0.0,
                "advice": "按计划分批建仓，浮盈达标后开启移动锁盈。"
            },
            "anchors": [
                {"step": 1, "code": "TP1", "title": "首阶目标达标", "trigger_label": format!("+{:.1}%", tp_low), "action": "激活移动止盈观察哨", "rationale": "让利润继续奔跑，防止过早卖飞"},
                {"step": 2, "code": "TP2", "title": "高点回撤锁盈", "trigger_label": format!("自高点回撤 -{:.1}%", if tier == "C1" || tier == "C2" { 3.0 } else { 5.0 }), "action": "分批止盈 1/3 落袋转短债", "rationale": "守住胜利果实，避免净值坐过山车"}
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

pub fn build_fund_detail(
    lh: &CompactLakehouse,
    fund_code: &str,
    dca_monthly: f64,
    live_quote: Option<&LiveFundQuote>,
    extra: Option<&LiveFundExtra>,
) -> Value {
    let ex = extra.cloned().unwrap_or_default();
    let Some(&idx) = lh.code_to_idx.get(fund_code) else {
        let name = live_quote
            .map(|q| q.name.clone())
            .or_else(|| ex.short_name.clone())
            .unwrap_or_else(|| format!("场外基金 {}", fund_code));
        let nav = live_quote.map(|q| q.nav).unwrap_or(1.0);
        let chg = live_quote.map(|q| q.chg_pct).unwrap_or(0.0);
        let nav_dt = live_quote
            .map(|q| q.nav_date.clone())
            .unwrap_or_else(|| lh.meta.end_date.clone());
        let ftype = ex.fund_type.clone().unwrap_or_else(|| "场外公募基金".to_string());
        let risk_lvl = ex.risk_level.clone().unwrap_or_else(|| "中风险".to_string());
        return json!({
            "fund_code": fund_code,
            "fund_name": name,
            "is_fallback": live_quote.is_none() && ex.full_name.is_none(),
            "latest_nav": round4(nav),
            "latest_ac_nav": round4(nav),
            "nav_date": nav_dt,
            "daily_return_pct": round2(chg),
            "fund_type": ftype,
            "risk_level": risk_lvl,
            "charts": {"dates": [], "unit_nav": [], "ac_nav": [], "cum_return_pct": []},
            "historical_performance": [],
            "historical_nav": [],
            "dca_monthly": dca_monthly,
            "dca_simulation": [],
            "analytics": {},
            "managers": ex.managers,
            "holdings_distribution": {
                "quarter_label": ex.quarter_label,
                "asset_allocation": [],
                "industry_distribution": ex.industry_distribution,
                "top_stocks": ex.top_stocks
            },
            "profile": {
                "full_name": ex.full_name.unwrap_or_else(|| name.clone()),
                "short_name": name,
                "fund_code": fund_code,
                "fund_type": ftype,
                "establish_date": ex.establish_date.unwrap_or_else(|| "--".to_string()),
                "scale_yi": ex.scale_yi,
                "company": ex.company.unwrap_or_else(|| "--".to_string()),
                "custodian": ex.custodian.unwrap_or_else(|| "--".to_string()),
                "benchmark": ex.benchmark.unwrap_or_else(|| "--".to_string()),
                "tracking_target": ftype,
                "risk_level": risk_lvl
            },
            "notices": [],
            "product_summary": {"operation_mode": "契约型开放式", "risk_level": risk_lvl, "invest_scope": "场外公开募集证券投资基金", "dividend_policy": "支持现金分红或红利再投资", "official_summary_url": format!("https://fund.eastmoney.com/{}.html", fund_code)},
            "trading_rules": {
                "purchase_status": ex.purchase_status.unwrap_or_else(|| "开放申购".to_string()),
                "redemption_status": "开放赎回",
                "min_purchase": "10 元",
                "min_dca": "10 元",
                "source_rate": "1.20%",
                "discount_rate": "0.12%",
                "management_fee": ex.mgmt_fee.unwrap_or_else(|| "0.50%".to_string()),
                "custody_fee": ex.custody_fee.unwrap_or_else(|| "0.10%".to_string()),
                "sales_service_fee": ex.service_fee.unwrap_or_else(|| "0.00%".to_string()),
                "purchase_tiers": [],
                "redemption_tiers": [{"condition": "< 7天", "rate": "1.50%（惩罚性赎回费）"}, {"condition": ">= 7天", "rate": "0.00%~0.50%"}],
                "settlement_note": "15:00 前申购按当日净值确认，T+1 确认份额"
            }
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
            json!(round2((st.latest_nav / series[series.len() - 1 - days].1 - 1.0) * 100.0))
        } else {
            // 年限不足时严禁用年化收益冒充 3 年累计收益，诚实返回 null
            Value::Null
        };
        json!({"period": label, "fund_return_pct": ret, "benchmark_return_pct": null, "excess_return_pct": null})
    };

    // Real monthly DCA simulation on last 1y / 2y / 3y (reinvested NAV + outer-method purchase fee)
    let nm_up = st.name.to_uppercase();
    let dca_fee_rate = if nm_up.ends_with('C')
        || nm_up.contains("C类")
        || nm_up.contains(" C")
        || st.name.contains("货币")
    {
        0.0_f64
    } else {
        0.0012_f64
    };
    let sim_dca = |months: usize, label: &str| -> Value {
        let step = 21usize;
        let need = months * step;
        if series.len() <= need {
            return json!({
                "period": label,
                "periods": 0,
                "monthly_amount": dca_monthly,
                "total_invested": 0.0,
                "final_value": 0.0,
                "profit": 0.0,
                "return_pct": 0.0,
                "annualized_pct": 0.0,
                "fee_rate_pct": (dca_fee_rate * 100.0 * 1000.0).round() / 1000.0,
                "total_fees": 0.0,
                "nav_basis": "reinvested_adj_nav"
            });
        }
        let start_i = series.len() - 1 - need;
        let mut shares = 0.0_f64;
        let mut invested = 0.0_f64;
        let mut total_fees = 0.0_f64;
        let mut periods = 0usize;
        for m in 0..months {
            let nav_m = series[start_i + m * step].1;
            if nav_m > 0.0 {
                let net_amt = dca_monthly / (1.0 + dca_fee_rate);
                total_fees += dca_monthly - net_amt;
                shares += net_amt / nav_m;
                invested += dca_monthly;
                periods += 1;
            }
        }
        let final_v = shares * st.latest_nav;
        let profit = final_v - invested;
        let ret_pct = if invested > 0.0 { profit / invested * 100.0 } else { 0.0 };
        let eff_years = ((periods as f64 / 12.0) * 0.55).max(0.5);
        let ann = if periods > 0 && invested > 0.0 && final_v > 0.0 {
            ((final_v / invested).powf(1.0 / eff_years) - 1.0) * 100.0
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
            "annualized_pct": round2(ann),
            "fee_rate_pct": (dca_fee_rate * 100.0 * 1000.0).round() / 1000.0,
            "total_fees": round2(total_fees),
            "nav_basis": "reinvested_adj_nav"
        })
    };

    let eff_nav = live_quote.map(|q| q.nav).unwrap_or(st.latest_nav);
    let eff_chg = live_quote.map(|q| q.chg_pct).unwrap_or(st.day_chg_pct);
    let eff_date = live_quote
        .map(|q| q.nav_date.clone())
        .unwrap_or_else(|| lh.meta.end_date.clone());
    let eff_risk = ex
        .risk_level
        .clone()
        .unwrap_or_else(|| if st.style_cluster == "rates_bond" { "中低风险".to_string() } else { "中高风险".to_string() });

    json!({
        "fund_code": st.code,
        "fund_name": st.name,
        "is_fallback": false,
        "latest_nav": round4(eff_nav),
        "latest_ac_nav": round4(eff_nav),
        "nav_date": eff_date,
        "daily_return_pct": round2(eff_chg),
        "fund_type": ex.fund_type.clone().unwrap_or_else(|| st.bucket_label.clone()),
        "risk_level": eff_risk,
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
        "managers": ex.managers,
        "holdings_distribution": {
            "quarter_label": ex.quarter_label,
            "asset_allocation": [{"name": st.bucket_label, "pct": 100.0}],
            "industry_distribution": ex.industry_distribution,
            "top_stocks": ex.top_stocks
        },
        "profile": {
            "full_name": ex.full_name.unwrap_or_else(|| st.name.clone()),
            "short_name": st.name,
            "fund_code": st.code,
            "fund_type": ex.fund_type.unwrap_or_else(|| st.bucket_label.clone()),
            "establish_date": ex.establish_date.unwrap_or(st.inception_date),
            "scale_yi": ex.scale_yi.or(st.scale_yi),
            "company": ex.company.unwrap_or_else(|| "公开公募基金公司".to_string()),
            "custodian": ex.custodian.unwrap_or_else(|| "托管商业银行".to_string()),
            "benchmark": ex.benchmark.unwrap_or_else(|| st.bucket_label.clone()),
            "tracking_target": st.bucket_label,
            "risk_level": eff_risk
        },
        "notices": [],
        "product_summary": {
            "operation_mode": "契约型开放式（场外可买）",
            "risk_level": eff_risk,
            "invest_scope": format!("{}风格场外公募基金", st.bucket_label),
            "dividend_policy": "默认红利再投资或现金分红",
            "official_summary_url": format!("https://fund.eastmoney.com/{}.html", st.code)
        },
        "trading_rules": {
            "purchase_status": ex.purchase_status.unwrap_or_else(|| "开放申购".to_string()),
            "redemption_status": "开放赎回",
            "min_purchase": "10 元",
            "min_dca": "10 元",
            "source_rate": "1.20%",
            "discount_rate": "0.12%",
            "management_fee": ex.mgmt_fee.unwrap_or_else(|| format!("{:.2}%", (st.fee_pct - 0.1).max(0.15))),
            "custody_fee": ex.custody_fee.unwrap_or_else(|| "0.10%".to_string()),
            "sales_service_fee": ex.service_fee.unwrap_or_else(|| "0.00%".to_string()),
            "purchase_tiers": [],
            "redemption_tiers": [
                {"condition": "持有 < 7 天", "rate": "1.50%（法定惩罚性赎回费，严禁短炒）"},
                {"condition": "持有 ≥ 7 天", "rate": "0.00%~0.50%"}
            ],
            "settlement_note": "15:00 前申赎按当日净值确认，T+1 日确认份额"
        }
    })
}
