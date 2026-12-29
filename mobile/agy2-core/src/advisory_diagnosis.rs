use crate::compact_bundle::CompactLakehouse;
use crate::ledger_store::{LedgerBook, LedgerRecord, LocalLedgerStore};
use crate::live_net::LiveFundQuote;
use crate::quant_engine::{round1, round2};
use chrono::Local;
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::sync::OnceLock;

static RULES_RAW: &str = include_str!("../../../AGY2_FundAdvisory/advisory_rules_v1.json");
static RULES_CACHE: OnceLock<AdvisoryRules> = OnceLock::new();

#[derive(Debug, Clone, Deserialize)]
pub struct AdvisoryRules {
    pub schema_version: String,
    pub asset_vol_priors: HashMap<String, f64>,
    #[serde(default)]
    pub asset_class_to_bucket: HashMap<String, String>,
    pub bucket_to_broad_group: HashMap<String, String>,
    pub asset_corr_matrix: HashMap<String, f64>,
    pub profile_clustering: ProfileClusteringRules,
    pub conflict_priority: ConflictPriorityRules,
    pub behavioral_states: Vec<BehavioralStateRule>,
    pub care_templates: HashMap<String, CareTemplateGroup>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ProfileClusteringRules {
    pub roles: Vec<ProfileRoleRule>,
    pub declared_hint_rules: Vec<DeclaredHintRule>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ProfileRoleRule {
    pub key: String,
    pub label: String,
    #[serde(default)]
    pub min_defense_pct: Option<f64>,
    #[serde(default)]
    pub max_equity_pct: Option<f64>,
    #[serde(default)]
    pub min_overseas_pct: Option<f64>,
    #[serde(default)]
    pub min_equity_pct: Option<f64>,
    #[serde(default)]
    pub min_pcr_or_vol_trigger: Option<ThemeTriggerRule>,
    #[serde(default)]
    pub description: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ThemeTriggerRule {
    #[serde(default = "default_40")]
    pub max_risk_pcr: f64,
    #[serde(default = "default_20")]
    pub portfolio_vol_annual: f64,
    #[serde(default = "default_35")]
    pub top1_weight_pct: f64,
}

fn default_40() -> f64 {
    40.0
}
fn default_20() -> f64 {
    20.0
}
fn default_35() -> f64 {
    35.0
}

#[derive(Debug, Clone, Deserialize)]
pub struct DeclaredHintRule {
    pub keywords: Vec<String>,
    pub declared_hint: String,
    #[serde(default)]
    pub max_allowed_equity_pct: Option<f64>,
    #[serde(default)]
    pub max_allowed_vol_pct: Option<f64>,
    #[serde(default)]
    pub min_expected_overseas_pct: Option<f64>,
    #[serde(default)]
    pub min_expected_equity_pct: Option<f64>,
    pub mismatch_template: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ConflictPriorityRules {
    #[serde(default = "default_max_conflicts")]
    pub max_conflicts: usize,
}

fn default_max_conflicts() -> usize {
    2
}

#[derive(Debug, Clone, Deserialize)]
pub struct BehavioralStateRule {
    pub code: String,
    pub label: String,
    pub priority: usize,
    pub default_tone: String,
    pub tone_reason: String,
    #[serde(default)]
    pub thresholds: HashMap<String, f64>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct CareTemplateGroup {
    #[serde(default)]
    pub rational: Vec<CareTemplateItem>,
    #[serde(default)]
    pub empathic: Vec<CareTemplateItem>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct CareTemplateItem {
    pub tag: String,
    pub empathy: String,
    pub data_anchor: String,
    pub micro_discipline: String,
    pub life_grounding: String,
}

pub fn load_rules() -> &'static AdvisoryRules {
    RULES_CACHE.get_or_init(|| {
        serde_json::from_str::<AdvisoryRules>(RULES_RAW)
            .expect("Embedded advisory_rules_v1.json must be valid JSON")
    })
}

#[derive(Debug, Clone)]
pub struct DiagHolding {
    pub code: String,
    pub name: String,
    pub asset_class: String,
    pub market_value: f64,
    pub floating_pnl_pct: f64,
    pub holding_days: i64,
    pub is_lock_partial: bool,
}

#[derive(Debug, Clone, Default)]
pub struct HouseholdContextInput {
    pub available: bool,
    pub account_share_of_total_pct: f64,
    pub household_defense_pad_pct: f64,
    pub household_equity_pct: f64,
    pub cross_layer_note: String,
}

#[derive(Debug, Clone)]
pub struct DiagnosisInput {
    pub scope: String, // "sub_account" | "consolidated"
    pub ledger_id: String,
    pub ledger_name: String,
    pub as_of_date: String,
    pub total_equity: f64,
    pub available_cash: f64,
    pub floating_pnl_pct: f64,
    pub holdings: Vec<DiagHolding>,
    pub household_context: Option<HouseholdContextInput>,
    pub under_7d_count: usize,
    pub lock_partial_count: usize,
    pub duplicate_count: usize,
    pub ac_dual_count: usize,
    pub ac_fee_waste_yuan: f64,
    pub funding_gap: f64,
    pub tail_count: usize,
    pub bull_votes: usize,
    pub neut_votes: usize,
    pub bear_votes: usize,
    pub valid_votes: usize,
    pub lag_trade_days: i64,
}

#[derive(Debug, Clone)]
pub struct RiskMetricsOut {
    pub portfolio_vol_annual: f64,
    pub max_risk_asset: String,
    pub max_risk_pcr: f64,
    pub diversification_ratio: f64,
    pub effective_n: f64,
    pub vol_drag_annual_pct: f64,
    pub cov_coverage_pct: f64,
    pub is_fallback: bool,
    pub pcr_map: HashMap<String, f64>,
}

/// Infer granular volatility bucket without ever misclassifying pure bond funds as high-vol equity.
pub fn infer_vol_bucket(lh: &CompactLakehouse, code: &str, name: &str, asset_class: &str) -> &'static str {
    let name_up = name.to_uppercase();
    let cls_low = asset_class.trim().to_lowercase();

    // 1. Check CompactLakehouse FundMeta bucket_10 first when present
    if let Some(&idx) = lh.code_to_idx.get(code) {
        let meta = &lh.meta.funds[idx];
        match meta.bucket_10.as_str() {
            "money" | "cash" => return "money",
            "short_bond" => return "short_bond",
            "pure_bond" => return "pure_bond",
            "fixed_income_plus" | "bond_plus" => return "fixed_income_plus",
            "commodity_gold" | "gold" => return "gold",
            "dividend_value" => return "equity_dividend",
            "broad_index" => return "equity_broad",
            "sector_theme_index" => return "equity_tech_theme",
            "overseas_qdii" | "hk_offshore" => return "overseas_equity",
            "commodity" => return "commodity",
            _ => {}
        }
    }

    // 2. Name-based precise classification (critical for non-lakehouse bond/money/QDII funds)
    if name.contains("货币") || name.contains("同业存单") || name.contains("现金") {
        return "money";
    }
    if name.contains("超短债") || name.contains("短债") || name.contains("中短债") {
        return "short_bond";
    }
    let is_fixed_plus_name = name.contains("固收+")
        || name.contains("二级债")
        || name.contains("可转债")
        || name.contains("双债")
        || name.contains("增强债")
        || (name_up.contains("FOF")
            && (name.contains("稳健")
                || name.contains("安")
                || name.contains("盈")
                || name.contains("裕")
                || name.contains("债")));
    if is_fixed_plus_name {
        return "fixed_income_plus";
    }
    if name.contains("纯债")
        || name.contains("利率债")
        || name.contains("政金债")
        || name.contains("国债")
        || name.contains("国开债")
        || name.contains("债")
        || name.contains("固收")
        || cls_low == "bond"
        || cls_low == "pure_bond"
        || cls_low == "fixed_income"
    {
        return "pure_bond";
    }
    if name.contains("黄金") || name.contains("金ETF") || cls_low == "gold" {
        return "gold";
    }
    let is_domestic_sp = !name_up.contains("QDII")
        && !name.contains("美国")
        && !name.contains("美股")
        && !name.contains("标普500")
        && (name.contains("标普中国")
            || name.contains("标普A股")
            || name.contains("中国A股")
            || name.contains("标普红利")
            || (name.contains("标普") && name.contains("红利低波")));
    if !is_domestic_sp
        && (name_up.contains("QDII")
            || name.contains("纳斯达克")
            || name.contains("标普500")
            || name.contains("恒生")
            || name.contains("美股")
            || name.contains("港股")
            || name.contains("海外")
            || name.contains("全球")
            || name.contains("日经")
            || name.contains("德国")
            || name.contains("印度")
            || name.contains("越南")
            || cls_low == "qdii"
            || cls_low == "global"
            || cls_low == "hk_equity"
            || cls_low == "overseas")
    {
        return "overseas_equity";
    }
    if name.contains("红利") || name.contains("高股息") || name.contains("低波") {
        return "equity_dividend";
    }
    if name.contains("商品") || name.contains("有色") || name.contains("油气") || name.contains("煤炭") || name.contains("资源") {
        return "commodity";
    }
    if name.contains("科技")
        || name.contains("芯片")
        || name.contains("半导体")
        || name.contains("科创")
        || name.contains("创业板")
        || name.contains("算力")
        || name_up.contains("AI")
        || name.contains("人工智能")
        || name.contains("新能源")
        || name.contains("医药")
        || name.contains("军工")
        || name.contains("传媒")
        || name.contains("机器人")
        || name.contains("主题")
    {
        return "equity_tech_theme";
    }
    "equity_broad"
}

fn prior_corr(rules: &AdvisoryRules, b1: &str, b2: &str) -> f64 {
    if b1 == b2 {
        return rules
            .asset_corr_matrix
            .get("same_broad_group")
            .copied()
            .unwrap_or(0.65);
    }
    let g1 = rules
        .bucket_to_broad_group
        .get(b1)
        .map(|s| s.as_str())
        .unwrap_or("equity");
    let g2 = rules
        .bucket_to_broad_group
        .get(b2)
        .map(|s| s.as_str())
        .unwrap_or("equity");
    if g1 == g2 {
        return rules
            .asset_corr_matrix
            .get("same_broad_group")
            .copied()
            .unwrap_or(0.65);
    }
    let pair = if g1 < g2 { (g1, g2) } else { (g2, g1) };
    let key = match pair {
        ("bond", "equity") => "equity_bond",
        ("equity", "gold") => "equity_gold",
        ("bond", "gold") => "bond_gold",
        ("equity", "overseas") => "equity_overseas",
        ("bond", "overseas") => "overseas_bond",
        ("gold", "overseas") => "overseas_gold",
        _ => "default_cross",
    };
    rules
        .asset_corr_matrix
        .get(key)
        .or_else(|| rules.asset_corr_matrix.get("default_cross"))
        .copied()
        .unwrap_or(0.25)
}

/// Jacobi eigenvalue PSD projection for symmetric N x N matrix (clamps eigenvalues >= min_eig).
fn project_psd(mat: &mut [Vec<f64>], min_eig: f64) {
    let n = mat.len();
    if n == 0 {
        return;
    }
    // Symmetrize first
    for i in 0..n {
        for j in (i + 1)..n {
            let avg = 0.5 * (mat[i][j] + mat[j][i]);
            mat[i][j] = avg;
            mat[j][i] = avg;
        }
        if !mat[i][i].is_finite() || mat[i][i] < min_eig {
            mat[i][i] = min_eig;
        }
    }
    if n == 1 {
        return;
    }
    // For large portfolios (> 48 holdings), use diagonal shrinkage fallback to keep latency < 2ms
    if n > 48 {
        for i in 0..n {
            mat[i][i] = mat[i][i].max(min_eig);
            for j in (i + 1)..n {
                let bound = (mat[i][i] * mat[j][j]).sqrt() * 0.98;
                let clamped = mat[i][j].clamp(-bound, bound);
                mat[i][j] = clamped;
                mat[j][i] = clamped;
            }
        }
        return;
    }

    let mut a = mat.to_vec();
    let mut v = vec![vec![0.0_f64; n]; n];
    for i in 0..n {
        v[i][i] = 1.0;
    }

    let max_iter = (n * n * 8).clamp(40, 800);
    for _ in 0..max_iter {
        let mut p = 0usize;
        let mut q = 1usize;
        let mut max_off = 0.0_f64;
        for i in 0..n {
            for j in (i + 1)..n {
                let val = a[i][j].abs();
                if val > max_off {
                    max_off = val;
                    p = i;
                    q = j;
                }
            }
        }
        if max_off < 1e-12 {
            break;
        }
        let app = a[p][p];
        let aqq = a[q][q];
        let apq = a[p][q];
        let tau = (aqq - app) / (2.0 * apq);
        let t = if tau >= 0.0 {
            1.0 / (tau + (1.0 + tau * tau).sqrt())
        } else {
            -1.0 / (-tau + (1.0 + tau * tau).sqrt())
        };
        let c = 1.0 / (1.0 + t * t).sqrt();
        let s = t * c;

        a[p][p] = app - t * apq;
        a[q][q] = aqq + t * apq;
        a[p][q] = 0.0;
        a[q][p] = 0.0;

        for r in 0..n {
            if r != p && r != q {
                let arp = a[r][p];
                let arq = a[r][q];
                a[r][p] = c * arp - s * arq;
                a[p][r] = a[r][p];
                a[r][q] = s * arp + c * arq;
                a[q][r] = a[r][q];
            }
        }
        for r in 0..n {
            let vrp = v[r][p];
            let vrq = v[r][q];
            v[r][p] = c * vrp - s * vrq;
            v[r][q] = s * vrp + c * vrq;
        }
    }

    let mut needs_rebuild = false;
    let mut eigs = vec![0.0_f64; n];
    for i in 0..n {
        if !a[i][i].is_finite() || a[i][i] < min_eig {
            eigs[i] = min_eig;
            needs_rebuild = true;
        } else {
            eigs[i] = a[i][i];
        }
    }
    if needs_rebuild {
        for i in 0..n {
            for j in i..n {
                let mut sum = 0.0_f64;
                for k in 0..n {
                    sum += v[i][k] * eigs[k] * v[j][k];
                }
                mat[i][j] = sum;
                mat[j][i] = sum;
            }
        }
    }
}

/// Hybrid covariance risk contribution calculator (empirical NAV returns + asset-class prior fallback + PSD projection).
pub fn compute_hybrid_risk_metrics(
    lh: &CompactLakehouse,
    holdings: &[DiagHolding],
    rules: &AdvisoryRules,
) -> RiskMetricsOut {
    let valid_h: Vec<&DiagHolding> = holdings.iter().filter(|h| h.market_value > 1e-6).collect();
    if valid_h.is_empty() {
        return RiskMetricsOut {
            portfolio_vol_annual: 0.0,
            max_risk_asset: String::new(),
            max_risk_pcr: 0.0,
            diversification_ratio: 1.0,
            effective_n: 0.0,
            vol_drag_annual_pct: 0.0,
            cov_coverage_pct: 0.0,
            is_fallback: true,
            pcr_map: HashMap::new(),
        };
    }

    let total_mv: f64 = valid_h.iter().map(|h| h.market_value).sum();
    let n = valid_h.len();
    let weights: Vec<f64> = valid_h.iter().map(|h| h.market_value / total_mv).collect();

    // Extract daily return maps (up to latest 252 trading observations) for each holding
    let mut ret_maps: Vec<Option<HashMap<usize, f64>>> = Vec::with_capacity(n);
    let mut emp_vols: Vec<Option<f64>> = Vec::with_capacity(n);
    let mut buckets: Vec<&'static str> = Vec::with_capacity(n);
    let mut sigmas: Vec<f64> = Vec::with_capacity(n);

    let mut covered_weight = 0.0_f64;

    for (i, h) in valid_h.iter().enumerate() {
        let bucket = infer_vol_bucket(lh, &h.code, &h.name, &h.asset_class);
        buckets.push(bucket);
        let prior_vol = rules.asset_vol_priors.get(bucket).copied().unwrap_or(0.20);

        let mut emp_map: Option<HashMap<usize, f64>> = None;
        let mut emp_vol_opt: Option<f64> = None;

        if let Some(&f_idx) = lh.code_to_idx.get(&h.code) {
            let ser = lh.fund_valid_series(f_idx);
            if ser.len() >= 6 {
                let start = ser.len().saturating_sub(253);
                let slice = &ser[start..];
                let mut r_map = HashMap::with_capacity(slice.len());
                let mut r_vals = Vec::with_capacity(slice.len());
                for win in slice.windows(2) {
                    let prev_v = win[0].1;
                    let cur_v = win[1].1;
                    if prev_v > 1e-8 && cur_v.is_finite() {
                        let r = cur_v / prev_v - 1.0;
                        if r.is_finite() && r.abs() < 0.5 {
                            r_map.insert(win[1].0, r);
                            r_vals.push(r);
                        }
                    }
                }
                if r_vals.len() >= 5 {
                    let mean = r_vals.iter().sum::<f64>() / r_vals.len() as f64;
                    let var_daily = r_vals
                        .iter()
                        .map(|r| (r - mean).powi(2))
                        .sum::<f64>()
                        / (r_vals.len() - 1) as f64;
                    if var_daily.is_finite() && var_daily > 1e-12 {
                        emp_vol_opt = Some((var_daily * 252.0).sqrt());
                        emp_map = Some(r_map);
                        covered_weight += weights[i];
                    }
                }
            }
        }

        sigmas.push(emp_vol_opt.unwrap_or(prior_vol));
        emp_vols.push(emp_vol_opt);
        ret_maps.push(emp_map);
    }

    let cov_coverage_pct = round1((covered_weight * 100.0).clamp(0.0, 100.0));
    let is_fallback = cov_coverage_pct < 99.9;

    // Assemble N x N annualized covariance matrix
    let mut cov = vec![vec![0.0_f64; n]; n];
    for i in 0..n {
        cov[i][i] = (sigmas[i] * sigmas[i]).max(1e-8);
        for j in (i + 1)..n {
            let mut val: Option<f64> = None;
            if let (Some(ref mi), Some(ref mj)) = (&ret_maps[i], &ret_maps[j]) {
                let mut pairs: Vec<(f64, f64)> = Vec::new();
                for (d, &ri) in mi {
                    if let Some(&rj) = mj.get(d) {
                        pairs.push((ri, rj));
                    }
                }
                if pairs.len() >= 5 {
                    let k = pairs.len() as f64;
                    let mean_i = pairs.iter().map(|p| p.0).sum::<f64>() / k;
                    let mean_j = pairs.iter().map(|p| p.1).sum::<f64>() / k;
                    let c_ij = pairs
                        .iter()
                        .map(|p| (p.0 - mean_i) * (p.1 - mean_j))
                        .sum::<f64>()
                        / (k - 1.0)
                        * 252.0;
                    if c_ij.is_finite() {
                        val = Some(c_ij);
                    }
                }
            }
            let entry = val.unwrap_or_else(|| prior_corr(rules, buckets[i], buckets[j]) * sigmas[i] * sigmas[j]);
            cov[i][j] = entry;
            cov[j][i] = entry;
        }
    }

    project_psd(&mut cov, 1e-8);

    // Compute portfolio variance, PCR, DR, HHI / effective_n, vol_drag
    let mut m_vec = vec![0.0_f64; n];
    for i in 0..n {
        let mut s = 0.0_f64;
        for j in 0..n {
            s += cov[i][j] * weights[j];
        }
        m_vec[i] = s;
    }
    let port_var: f64 = weights
        .iter()
        .zip(m_vec.iter())
        .map(|(w, m)| w * m)
        .sum::<f64>()
        .max(1e-10);
    let port_vol = port_var.sqrt();

    let mut raw_pcr: Vec<f64> = Vec::with_capacity(n);
    for i in 0..n {
        raw_pcr.push((weights[i] * m_vec[i] / port_var * 100.0).max(0.0));
    }
    let pcr_sum: f64 = raw_pcr.iter().sum();
    let mut pcr_map = HashMap::with_capacity(n);
    let mut max_risk_asset = String::new();
    let mut max_risk_pcr = -1.0_f64;

    for i in 0..n {
        let norm_pcr = if pcr_sum > 1e-9 {
            raw_pcr[i] / pcr_sum * 100.0
        } else {
            weights[i] * 100.0
        };
        let r_pcr = round2(norm_pcr);
        pcr_map.insert(valid_h[i].code.clone(), r_pcr);
        if r_pcr > max_risk_pcr {
            max_risk_pcr = r_pcr;
            max_risk_asset = valid_h[i].code.clone();
        }
    }

    let weighted_vol_sum: f64 = weights
        .iter()
        .enumerate()
        .map(|(i, &w)| w * cov[i][i].max(1e-10).sqrt())
        .sum();
    let diversification_ratio = round2((weighted_vol_sum / port_vol).max(1.0));
    let hhi: f64 = weights.iter().map(|w| w * w).sum();
    let effective_n = if hhi > 1e-9 { round2(1.0 / hhi) } else { 0.0 };
    let vol_drag_annual_pct = round2(0.5 * port_var * 100.0);

    RiskMetricsOut {
        portfolio_vol_annual: round2(port_vol * 100.0),
        max_risk_asset,
        max_risk_pcr: round1(max_risk_pcr.max(0.0)),
        diversification_ratio,
        effective_n,
        vol_drag_annual_pct,
        cov_coverage_pct,
        is_fallback,
        pcr_map,
    }
}

fn is_non_live_ledger(l: &LedgerRecord) -> bool {
    if l.is_demo {
        return true;
    }
    let id_l = l.id.to_lowercase();
    let name_l = l.name.to_lowercase();
    id_l.contains("demo")
        || id_l.contains("sandbox")
        || id_l.contains("test")
        || id_l.contains("combat_29_funds")
        || name_l.contains("演示")
        || name_l.contains("沙盒")
}

/// Lightweight read-only household context aggregation across live local ledgers (never writes disk or touches network).
pub fn build_household_context(
    store: &LocalLedgerStore,
    lh: &CompactLakehouse,
    book: &LedgerBook,
    active_ledger_id: &str,
    active_ledger_equity: f64,
    live_quotes: &HashMap<String, LiveFundQuote>,
) -> HouseholdContextInput {
    let mut live_ledgers: Vec<&LedgerRecord> = book
        .ledgers
        .iter()
        .filter(|l| !is_non_live_ledger(l))
        .collect();
    if live_ledgers.is_empty() {
        if let Some(active) = book.ledgers.iter().find(|l| l.id == active_ledger_id) {
            live_ledgers.push(active);
        } else {
            return HouseholdContextInput::default();
        }
    }

    let mut total_eq = 0.0_f64;
    let mut total_defense = 0.0_f64;
    let mut total_equity_exp = 0.0_f64;
    let mut active_eq_seen = active_ledger_equity.max(0.0);

    for l in &live_ledgers {
        let mut l_mv = 0.0_f64;
        for h in l.holdings.values() {
            let nav = if let Some(q) = live_quotes.get(&h.fund_code) {
                q.nav.max(0.0001)
            } else if h.current_nav > 0.0001 {
                h.current_nav
            } else if let Some(&idx) = lh.code_to_idx.get(&h.fund_code) {
                lh.latest_nav_and_chg(idx).0
            } else {
                h.cost_price.max(0.0001)
            };
            let mv = (h.shares * nav).max(0.0);
            l_mv += mv;
            let b = infer_vol_bucket(lh, &h.fund_code, &h.fund_name, "");
            match b {
                "money" | "short_bond" | "pure_bond" | "fixed_income_plus" | "gold" => {
                    total_defense += mv;
                }
                _ => {
                    total_equity_exp += mv;
                }
            }
        }
        let cash = l.available_cash.max(0.0);
        total_defense += cash;
        let l_eq = l_mv + cash;
        total_eq += l_eq;
        if l.id == active_ledger_id && l_eq > 0.0 {
            active_eq_seen = l_eq;
        }
    }

    // Touch store read-only reference check suppressed intentionally (kept in signature for parity)
    let _ = store;

    if total_eq <= 1e-6 {
        return HouseholdContextInput::default();
    }

    let share_pct = round1((active_eq_seen / total_eq * 100.0).clamp(0.0, 100.0));
    let defense_pct = round1((total_defense / total_eq * 100.0).clamp(0.0, 100.0));
    let eq_pct = round1((total_equity_exp / total_eq * 100.0).clamp(0.0, 100.0));
    let note = if live_ledgers.len() <= 1 {
        format!(
            "当前为单一实盘账户（占家庭实盘 100.0%），全局防守安全垫（纯债+黄金+现金）占 {:.1}%，权益暴露 {:.1}%。",
            defense_pct, eq_pct
        )
    } else {
        format!(
            "本户占家庭实盘总资产 {:.1}%，家庭全局防守安全垫（纯债+黄金+现金）达 {:.1}%，全局权益占比 {:.1}%，可结合总盘子统筹控险。",
            share_pct, defense_pct, eq_pct
        )
    };

    HouseholdContextInput {
        available: true,
        account_share_of_total_pct: share_pct,
        household_defense_pad_pct: defense_pct,
        household_equity_pct: eq_pct,
        cross_layer_note: note,
    }
}

/// Convert evaluated holding_items JSON slice (from evaluate_holdings_and_radar or consolidated) into DiagHolding vec.
pub fn extract_diag_holdings(items: &[Value]) -> Vec<DiagHolding> {
    items
        .iter()
        .map(|h| {
            let code = h["fund_code"].as_str().unwrap_or("").to_string();
            let name = h["fund_name"].as_str().unwrap_or(&code).to_string();
            let asset_class = h["asset_class"].as_str().unwrap_or("equity").to_string();
            let mv = h["market_value"].as_f64().unwrap_or(0.0).max(0.0);
            let pnl_pct = h["floating_pnl_pct"].as_f64().unwrap_or(0.0);
            let days = h["holding_days"].as_i64().unwrap_or(30);
            let is_lock = h["take_profit"]["status"].as_str().unwrap_or("") == "LOCK_PARTIAL";
            DiagHolding {
                code,
                name,
                asset_class,
                market_value: mv,
                floating_pnl_pct: pnl_pct,
                holding_days: days,
                is_lock_partial: is_lock,
            }
        })
        .collect()
}

fn fill_placeholders(tpl: &str, vars: &HashMap<&str, String>) -> String {
    let mut out = tpl.to_string();
    for (k, v) in vars {
        let needle = format!("{{{}}}", k);
        if out.contains(&needle) {
            out = out.replace(&needle, v);
        }
    }
    out
}

fn deterministic_index(seed: &str, len: usize) -> usize {
    if len <= 1 {
        return 0;
    }
    let mut hasher = Sha256::new();
    hasher.update(seed.as_bytes());
    let digest = hasher.finalize();
    let n = u64::from_be_bytes([
        digest[0], digest[1], digest[2], digest[3], digest[4], digest[5], digest[6], digest[7],
    ]);
    (n as usize) % len
}

/// Main unified deterministic AccountDiagnosis engine (offline Rust parity with Python account_diagnosis_engine.py).
pub fn build_account_diagnosis(lh: &CompactLakehouse, input: &DiagnosisInput) -> Value {
    let rules = load_rules();
    let risk = compute_hybrid_risk_metrics(lh, &input.holdings, rules);

    let fund_mv: f64 = input.holdings.iter().map(|h| h.market_value.max(0.0)).sum();
    let total_eq = if input.total_equity > 1e-6 {
        input.total_equity
    } else {
        fund_mv + input.available_cash.max(0.0)
    };
    let denom = total_eq.max(1e-6);

    let mut equity_mv = 0.0_f64;
    let mut bond_mv = 0.0_f64;
    let mut gold_mv = 0.0_f64;
    let mut overseas_mv = 0.0_f64;
    let mut top1_mv = 0.0_f64;
    let mut max_single_gain_pct = f64::NEG_INFINITY;
    let mut min_single_loss_pct = f64::INFINITY;

    for h in &input.holdings {
        let mv = h.market_value.max(0.0);
        if mv > top1_mv {
            top1_mv = mv;
        }
        if h.floating_pnl_pct > max_single_gain_pct {
            max_single_gain_pct = h.floating_pnl_pct;
        }
        if h.floating_pnl_pct < min_single_loss_pct {
            min_single_loss_pct = h.floating_pnl_pct;
        }
        let b = infer_vol_bucket(lh, &h.code, &h.name, &h.asset_class);
        match b {
            "money" | "short_bond" | "pure_bond" | "fixed_income_plus" => bond_mv += mv,
            "gold" => gold_mv += mv,
            "overseas_equity" => {
                overseas_mv += mv;
                equity_mv += mv;
            }
            _ => equity_mv += mv,
        }
    }
    if input.holdings.is_empty() {
        max_single_gain_pct = 0.0;
        min_single_loss_pct = 0.0;
    }

    let equity_pct = round1((equity_mv / denom * 100.0).clamp(0.0, 100.0));
    let bond_pct = round1((bond_mv / denom * 100.0).clamp(0.0, 100.0));
    let gold_pct = round1((gold_mv / denom * 100.0).clamp(0.0, 100.0));
    let overseas_pct = round1((overseas_mv / denom * 100.0).clamp(0.0, 100.0));
    let cash_pct = round1((input.available_cash.max(0.0) / denom * 100.0).clamp(0.0, 100.0));
    let defense_pct = round1((bond_pct + gold_pct + cash_pct).clamp(0.0, 100.0));
    let top1_weight_pct = round1((top1_mv / denom * 100.0).clamp(0.0, 100.0));

    // 1. Objective profile clustering + name-reality mismatch
    let mut objective_role = "均衡核心".to_string();
    for role in &rules.profile_clustering.roles {
        match role.key.as_str() {
            "defensive_core" => {
                let min_def = role.min_defense_pct.unwrap_or(65.0);
                let max_eq = role.max_equity_pct.unwrap_or(25.0);
                if defense_pct >= min_def && equity_pct <= max_eq {
                    objective_role = role.label.clone();
                    break;
                }
            }
            "overseas_hedge" => {
                let min_ov = role.min_overseas_pct.unwrap_or(50.0);
                if overseas_pct >= min_ov {
                    objective_role = role.label.clone();
                    break;
                }
            }
            "theme_aggressive" => {
                let min_eq = role.min_equity_pct.unwrap_or(70.0);
                let trig = role.min_pcr_or_vol_trigger.as_ref();
                let pcr_th = trig.map(|t| t.max_risk_pcr).unwrap_or(40.0);
                let vol_th = trig.map(|t| t.portfolio_vol_annual).unwrap_or(20.0);
                let w1_th = trig.map(|t| t.top1_weight_pct).unwrap_or(35.0);
                if equity_pct >= min_eq
                    && (risk.max_risk_pcr >= pcr_th
                        || risk.portfolio_vol_annual >= vol_th
                        || top1_weight_pct >= w1_th)
                {
                    objective_role = role.label.clone();
                    break;
                }
            }
            "growth_satellite" => {
                let min_eq = role.min_equity_pct.unwrap_or(65.0);
                if equity_pct >= min_eq {
                    objective_role = role.label.clone();
                    break;
                }
            }
            _ => {
                objective_role = role.label.clone();
                break;
            }
        }
    }

    let mut declared_hint = String::new();
    let mut name_reality_mismatch = false;
    let mut mismatch_explanation = String::new();
    let lname_up = input.ledger_name.to_uppercase();

    for rule in &rules.profile_clustering.declared_hint_rules {
        let matched = rule
            .keywords
            .iter()
            .any(|kw| lname_up.contains(&kw.to_uppercase()));
        if matched {
            declared_hint = rule.declared_hint.clone();
            let mut violated = false;
            if let Some(max_eq) = rule.max_allowed_equity_pct {
                if equity_pct > max_eq {
                    violated = true;
                }
            }
            if let Some(max_vol) = rule.max_allowed_vol_pct {
                if risk.portfolio_vol_annual > max_vol {
                    violated = true;
                }
            }
            if let Some(min_ov) = rule.min_expected_overseas_pct {
                if overseas_pct < min_ov {
                    violated = true;
                }
            }
            if let Some(min_eq) = rule.min_expected_equity_pct {
                if equity_pct < min_eq {
                    violated = true;
                }
            }
            if violated {
                name_reality_mismatch = true;
                let mut mvars = HashMap::new();
                mvars.insert("equity_pct", format!("{:.1}", equity_pct));
                mvars.insert("portfolio_vol", format!("{:.1}", risk.portfolio_vol_annual));
                mvars.insert("overseas_pct", format!("{:.1}", overseas_pct));
                mismatch_explanation = fill_placeholders(&rule.mismatch_template, &mvars);
            }
            break;
        }
    }

    // 2. Household context
    let hh = if input.scope == "consolidated" {
        HouseholdContextInput {
            available: true,
            account_share_of_total_pct: 100.0,
            household_defense_pad_pct: defense_pct,
            household_equity_pct: equity_pct,
            cross_layer_note: format!(
                "家庭合并总账户视角（占家庭实盘 100.0%）：全局防守安全垫（纯债+黄金+现金）占 {:.1}%，全局权益敞口 {:.1}%。",
                defense_pct, equity_pct
            ),
        }
    } else if let Some(ref ctx) = input.household_context {
        ctx.clone()
    } else {
        HouseholdContextInput {
            available: false,
            account_share_of_total_pct: 100.0,
            household_defense_pad_pct: defense_pct,
            household_equity_pct: equity_pct,
            cross_layer_note: String::new(),
        }
    };

    // 3. Six Pillars (honest fallback, zero fabricated interest rates)
    let macro_snap = lh.meta.macro_snapshot.as_ref();
    let cn_10y = macro_snap.and_then(|m| m.cn_yield_10y);
    let us_10y = macro_snap.and_then(|m| m.us_yield_10y);
    let hs300_pe = macro_snap.and_then(|m| m.hs300_pe_ttm);
    let erp_pct = macro_snap.and_then(|m| m.erp_pct);
    let macro_fallback = cn_10y.is_none() && us_10y.is_none() && erp_pct.is_none();

    let (macro_signal, macro_summary) = if macro_fallback {
        (
            "degraded",
            "离线紧凑包未含最新宏观利率/ERP 快照，暂不编造静态利率基准，建议联网同步后复核宏观周期。".to_string(),
        )
    } else {
        let sig = match erp_pct {
            Some(erp) if erp >= 5.5 => "bullish",
            Some(erp) if erp <= 3.0 => "cautious",
            _ => "neutral",
        };
        let mut parts = Vec::new();
        if let Some(v) = cn_10y {
            parts.push(format!("中债10Y {:.2}%", v));
        }
        if let Some(v) = us_10y {
            parts.push(format!("美债10Y {:.2}%", v));
        }
        if let Some(v) = hs300_pe {
            parts.push(format!("沪深300 PE {:.1}x", v));
        }
        if let Some(v) = erp_pct {
            parts.push(format!("ERP {:.2}%", v));
        }
        (
            sig,
            format!(
                "宏观估值实测：{}（宏观十维投票 {} 多 / {} 中 / {} 空）。",
                parts.join(" · "),
                input.bull_votes,
                input.neut_votes,
                input.bear_votes
            ),
        )
    };

    let mpt_signal = if risk.max_risk_pcr > 35.0 || risk.portfolio_vol_annual >= 22.0 {
        "cautious"
    } else if risk.diversification_ratio >= 1.25 {
        "bullish"
    } else {
        "neutral"
    };
    let mpt_summary = format!(
        "估算年化波动 {:.1}%，最大风险贡献 {}（PCR {:.1}%），分散化比率 DR={:.2}，有效持仓 {:.1} 只，年化波动率拖累约 {:.2}%。",
        risk.portfolio_vol_annual,
        if risk.max_risk_asset.is_empty() { "无" } else { &risk.max_risk_asset },
        risk.max_risk_pcr,
        risk.diversification_ratio,
        risk.effective_n,
        risk.vol_drag_annual_pct
    );

    let tech_signal = if input.lock_partial_count > 0 || input.floating_pnl_pct >= 18.0 {
        "cautious"
    } else if input.valid_votes >= 5 && input.bull_votes > input.bear_votes + 1 {
        "bullish"
    } else if input.valid_votes >= 5 && input.bear_votes > input.bull_votes + 1 {
        "cautious"
    } else {
        "neutral"
    };
    let tech_summary = if input.lock_partial_count > 0 {
        format!(
            "有 {} 只持仓触发移动锁盈警戒，当前整体浮盈亏 {:.1}%，建议优先分批兑现超配浮盈。",
            input.lock_partial_count, input.floating_pnl_pct
        )
    } else {
        format!(
            "当前整体浮盈亏 {:.1}%，十维市场投票 {}/10 有效（{}多/{}中/{}空），暂未触发极端拥挤警报。",
            input.floating_pnl_pct, input.valid_votes, input.bull_votes, input.neut_votes, input.bear_votes
        )
    };

    let friction_signal = if input.under_7d_count > 0 || input.ac_dual_count > 0 || input.duplicate_count >= 2 {
        "cautious"
    } else {
        "bullish"
    };
    let friction_summary = format!(
        "未满7天锁定 {} 只，跨户重复 {} 只，A+C 双持 {} 对（年化约白交 ¥{:.0}）；离线端重仓股重叠与基金经理任期已诚实降级。",
        input.under_7d_count, input.duplicate_count, input.ac_dual_count, input.ac_fee_waste_yuan
    );

    let est_stress_dd_pct = round1((risk.portfolio_vol_annual * 1.65).min(65.0));
    let est_recovery_months = if risk.portfolio_vol_annual <= 4.0 {
        3
    } else if risk.portfolio_vol_annual <= 12.0 {
        8
    } else if risk.portfolio_vol_annual <= 18.0 {
        14
    } else {
        22
    };
    let tail_signal = if est_stress_dd_pct >= 28.0 || input.floating_pnl_pct <= -8.0 {
        "cautious"
    } else if est_stress_dd_pct <= 12.0 {
        "bullish"
    } else {
        "neutral"
    };
    let tail_summary = format!(
        "按当前波动结构估算极端尾部回撤约 -{:.1}%，历史同类波动修复周期约 {} 个月，防守安全垫占 {:.1}%。",
        est_stress_dd_pct, est_recovery_months, defense_pct
    );

    let trust_signal = if risk.is_fallback || input.lag_trade_days > 3 {
        "degraded"
    } else {
        "bullish"
    };
    let trust_summary = format!(
        "实测协方差权重覆盖率 {:.1}%（{}），离线湖仓截至 {}（滞后约 {} 个交易日），离线降级项：重仓股穿透、基金经理任期。",
        risk.cov_coverage_pct,
        if risk.is_fallback { "缺失标的已按资产类先验与经验相关系数补齐" } else { "全量实测净值驱动" },
        lh.meta.end_date,
        input.lag_trade_days
    );

    let six_pillars = json!([
        {
            "key": "macro_valuation",
            "title": "宏观与估值周期",
            "signal": macro_signal,
            "summary": macro_summary,
            "metrics": {
                "cn_yield_10y": cn_10y,
                "us_yield_10y": us_10y,
                "hs300_pe_ttm": hs300_pe,
                "erp_pct": erp_pct,
                "macro_data_fallback": macro_fallback
            }
        },
        {
            "key": "mpt_risk_parity",
            "title": "组合风险平价 (MPT)",
            "signal": mpt_signal,
            "summary": mpt_summary,
            "metrics": {
                "portfolio_vol_annual": risk.portfolio_vol_annual,
                "max_risk_asset": risk.max_risk_asset,
                "max_risk_pcr": risk.max_risk_pcr,
                "diversification_ratio": risk.diversification_ratio,
                "effective_n": risk.effective_n,
                "vol_drag_annual_pct": risk.vol_drag_annual_pct
            }
        },
        {
            "key": "tech_crowding",
            "title": "技术面与筹码拥挤",
            "signal": tech_signal,
            "summary": tech_summary,
            "metrics": {
                "floating_pnl_pct": round2(input.floating_pnl_pct),
                "lock_partial_count": input.lock_partial_count,
                "bull_votes": input.bull_votes,
                "bear_votes": input.bear_votes,
                "valid_votes": input.valid_votes
            }
        },
        {
            "key": "fundamental_friction",
            "title": "穿透排雷与微观摩擦",
            "signal": friction_signal,
            "summary": friction_summary,
            "metrics": {
                "under_7d_count": input.under_7d_count,
                "duplicate_count": input.duplicate_count,
                "ac_dual_count": input.ac_dual_count,
                "ac_fee_waste_yuan": round2(input.ac_fee_waste_yuan),
                "tail_count": input.tail_count
            }
        },
        {
            "key": "tail_recovery",
            "title": "极端尾部与修复周期",
            "signal": tail_signal,
            "summary": tail_summary,
            "metrics": {
                "est_stress_drawdown_pct": est_stress_dd_pct,
                "est_recovery_months": est_recovery_months,
                "defense_pad_pct": defense_pct
            }
        },
        {
            "key": "empirical_trust",
            "title": "数据透明度与实证背书",
            "signal": trust_signal,
            "summary": trust_summary,
            "metrics": {
                "cov_coverage_pct": risk.cov_coverage_pct,
                "is_fallback": risk.is_fallback,
                "lakehouse_end_date": lh.meta.end_date,
                "lag_trade_days": input.lag_trade_days
            }
        }
    ]);

    // 4. 4-level Conflict Arbitration (max_conflicts = 2)
    let mut conflicts: Vec<(usize, Value)> = Vec::new();
    if input.under_7d_count > 0 {
        conflicts.push((
            1,
            json!({
                "priority": 1,
                "code": "L1_SURVIVAL_COMPLIANCE",
                "headline": format!("{} 只持仓未满 7 天，存在 1.5% 惩罚性赎回费红线", input.under_7d_count),
                "action_verdict": "严禁短期赎回未满 7 天筹码，待满期后再统一再平衡。"
            }),
        ));
    }
    if input.funding_gap > 1.0 {
        conflicts.push((
            1,
            json!({
                "priority": 1,
                "code": "L1_SURVIVAL_COMPLIANCE",
                "headline": format!("调仓买入资金存在 ¥{:.0} 缺口", input.funding_gap),
                "action_verdict": "按可用现金与赎回回款闭环执行，切勿透支或盲目追买。"
            }),
        ));
    }
    if name_reality_mismatch {
        conflicts.push((
            2,
            json!({
                "priority": 2,
                "code": "L2_TAIL_RISK_CONTROL",
                "headline": format!("账户「名实背离」：名义{} vs 实际{}", declared_hint, objective_role),
                "action_verdict": "以客观持仓风险为准绳，及时降波对齐或修正账户定位。"
            }),
        ));
    }
    if risk.max_risk_pcr > 35.0 && !risk.max_risk_asset.is_empty() {
        conflicts.push((
            2,
            json!({
                "priority": 2,
                "code": "L2_TAIL_RISK_CONTROL",
                "headline": format!("单基 {} 风险贡献达 {:.1}%（超 35% 护栏）", risk.max_risk_asset, risk.max_risk_pcr),
                "action_verdict": "分批压降最大风险源权重，补足低相关纯债或黄金拉升分散度。"
            }),
        ));
    }
    if input.floating_pnl_pct <= -8.0 {
        conflicts.push((
            2,
            json!({
                "priority": 2,
                "code": "L2_TAIL_RISK_CONTROL",
                "headline": format!("当前账户整体浮亏 {:.1}%，进入情绪承压区间", input.floating_pnl_pct),
                "action_verdict": "先稳心态防地板割肉，核对风险预算后再按纪律小步校准。"
            }),
        ));
    }
    if input.floating_pnl_pct >= 18.0 || (equity_pct >= 80.0 && risk.portfolio_vol_annual >= 20.0) {
        conflicts.push((
            3,
            json!({
                "priority": 3,
                "code": "L3_CYCLE_DISCIPLINE",
                "headline": format!("权益暴露 {:.1}% / 浮盈 {:.1}%，警惕高位 FOMO 与回撤", equity_pct, input.floating_pnl_pct),
                "action_verdict": "逢高分批落袋超配浮盈，切忌在高位临时追高加仓。"
            }),
        ));
    }
    if cash_pct >= 45.0 {
        conflicts.push((
            3,
            json!({
                "priority": 3,
                "code": "L3_CYCLE_DISCIPLINE",
                "headline": format!("闲置现金占比达 {:.1}%，存在长期复利拖累", cash_pct),
                "action_verdict": "留足备用金后按 3~6 期定投分批建仓，以纪律替代择时犹豫。"
            }),
        ));
    }
    if input.ac_dual_count > 0 || input.duplicate_count >= 2 {
        conflicts.push((
            4,
            json!({
                "priority": 4,
                "code": "L4_FEE_HYGIENE",
                "headline": format!("跨户重复 {} 只 / A+C 双持 {} 对（年化约白交 ¥{:.0}）", input.duplicate_count, input.ac_dual_count, input.ac_fee_waste_yuan),
                "action_verdict": "待满 7 天免罚后逐步归并高费率 C 类重复持仓，减少无效摩擦。"
            }),
        ));
    }

    conflicts.sort_by_key(|(p, _)| *p);
    let max_c = rules.conflict_priority.max_conflicts.max(1);
    let top_conflicts: Vec<Value> = conflicts.into_iter().take(max_c).map(|(_, v)| v).collect();

    // 5. 8 Behavioral Finance State Machine
    let mut states_sorted = rules.behavioral_states.clone();
    states_sorted.sort_by_key(|s| s.priority);

    let mut triggered_states: Vec<String> = Vec::new();
    let mut primary_rule: Option<BehavioralStateRule> = None;

    for st in &states_sorted {
        let th = &st.thresholds;
        let hit = match st.code.as_str() {
            "loss_aversion_panic" => {
                let pnl_th = th.get("floating_pnl_pct_lte").copied().unwrap_or(-8.0);
                let single_th = th.get("min_single_loss_pct_lte").copied().unwrap_or(-15.0);
                input.floating_pnl_pct <= pnl_th
                    || (!input.holdings.is_empty() && min_single_loss_pct <= single_th)
            }
            "myopic_loss_aversion" => {
                let c_th = th.get("under_7d_count_gte").copied().unwrap_or(1.0) as usize;
                input.under_7d_count >= c_th
            }
            "disposition_effect" => {
                let g_th = th.get("max_single_gain_pct_gte").copied().unwrap_or(15.0);
                let l_th = th.get("min_single_loss_pct_lte").copied().unwrap_or(-10.0);
                input.holdings.len() >= 2
                    && max_single_gain_pct >= g_th
                    && min_single_loss_pct <= l_th
            }
            "fomo_overconfidence" => {
                let pnl_th = th.get("floating_pnl_pct_gte").copied().unwrap_or(18.0);
                let eq_th = th.get("high_equity_pct_gte").copied().unwrap_or(80.0);
                let vol_th = th.get("high_vol_annual_gte").copied().unwrap_or(20.0);
                input.floating_pnl_pct >= pnl_th
                    || (equity_pct >= eq_th && risk.portfolio_vol_annual >= vol_th)
            }
            "qdii_timezone_anxiety" => {
                let ov_th = th.get("overseas_pct_gte").copied().unwrap_or(40.0);
                overseas_pct >= ov_th
            }
            "mental_accounting_silo" => {
                let ac_th = th.get("ac_dual_pairs_gte").copied().unwrap_or(1.0) as usize;
                let dup_th = th.get("duplicate_funds_gte").copied().unwrap_or(2.0) as usize;
                input.ac_dual_count >= ac_th
                    || input.duplicate_count >= dup_th
                    || name_reality_mismatch
            }
            "pseudo_diversification" => {
                let min_cnt = th.get("min_holding_count").copied().unwrap_or(4.0) as usize;
                let max_dr = th.get("max_diversification_ratio").copied().unwrap_or(1.18);
                let pcr_th = th.get("max_risk_pcr_gte").copied().unwrap_or(38.0);
                input.holdings.len() >= min_cnt
                    && (risk.diversification_ratio <= max_dr || risk.max_risk_pcr >= pcr_th)
            }
            "cash_drag_paralysis" => {
                let cash_th = th.get("cash_pct_gte").copied().unwrap_or(45.0);
                cash_pct >= cash_th
            }
            _ => false,
        };
        if hit {
            triggered_states.push(st.code.clone());
            if primary_rule.is_none() {
                primary_rule = Some(st.clone());
            }
        }
    }

    let (primary_state, primary_label, recommended_tone, tone_reason) = match primary_rule {
        Some(r) => (r.code, r.label, r.default_tone, r.tone_reason),
        None => (
            "disciplined_equilibrium".to_string(),
            "纪律稳态与均衡持仓期".to_string(),
            "rational".to_string(),
            "当前账户结构均衡、未触发显著行为偏差，采用冷静精准视角维持纪律即可。".to_string(),
        ),
    };

    // 6. Dual-tone 4-segment personal data-anchored care text (deterministic daily hash)
    let account_label = if input.scope == "consolidated" {
        "家庭总账户".to_string()
    } else if input.ledger_name.trim().is_empty() {
        "当前账户".to_string()
    } else {
        format!("「{}」", input.ledger_name.trim())
    };
    let mut vars: HashMap<&str, String> = HashMap::new();
    vars.insert("account_label", account_label.clone());
    vars.insert("floating_pnl_pct", format!("{:.1}", input.floating_pnl_pct));
    vars.insert("portfolio_vol", format!("{:.1}", risk.portfolio_vol_annual));
    vars.insert(
        "max_risk_asset",
        if risk.max_risk_asset.is_empty() {
            "暂无".to_string()
        } else {
            risk.max_risk_asset.clone()
        },
    );
    vars.insert("max_risk_pcr", format!("{:.1}", risk.max_risk_pcr));
    vars.insert("household_defense_pct", format!("{:.1}", hh.household_defense_pad_pct));
    vars.insert("household_share_pct", format!("{:.1}", hh.account_share_of_total_pct));
    vars.insert("equity_pct", format!("{:.1}", equity_pct));
    vars.insert("bond_pct", format!("{:.1}", bond_pct));
    vars.insert("gold_pct", format!("{:.1}", gold_pct));
    vars.insert("overseas_pct", format!("{:.1}", overseas_pct));
    vars.insert("cash_pct", format!("{:.1}", cash_pct));
    vars.insert("diversification_ratio", format!("{:.2}", risk.diversification_ratio));
    vars.insert("effective_n", format!("{:.1}", risk.effective_n));
    vars.insert("under_7d_count", input.under_7d_count.to_string());
    vars.insert("top1_weight_pct", format!("{:.1}", top1_weight_pct));
    vars.insert("duplicate_count", input.duplicate_count.to_string());
    vars.insert("ac_fee_waste_yuan", format!("{:.0}", input.ac_fee_waste_yuan));

    let tpl_group = rules
        .care_templates
        .get(&primary_state)
        .or_else(|| rules.care_templates.get("disciplined_equilibrium"));

    let seed = format!("{}|{}|{}", input.as_of_date, input.ledger_id, primary_state);

    let render_variant = |list: Option<&Vec<CareTemplateItem>>, fallback_tag: &str| -> Value {
        if let Some(items) = list {
            if !items.is_empty() {
                let idx = deterministic_index(&seed, items.len());
                let item = &items[idx];
                let empathy = fill_placeholders(&item.empathy, &vars);
                let data_anchor = fill_placeholders(&item.data_anchor, &vars);
                let micro_discipline = fill_placeholders(&item.micro_discipline, &vars);
                let life_grounding = fill_placeholders(&item.life_grounding, &vars);
                let full_text = format!("{}\n{}\n{}\n{}", empathy, data_anchor, micro_discipline, life_grounding);
                return json!({
                    "tag": item.tag,
                    "empathy": empathy,
                    "data_anchor": data_anchor,
                    "micro_discipline": micro_discipline,
                    "life_grounding": life_grounding,
                    "full_text": full_text
                });
            }
        }
        let emp = format!("{} 当前风险结构稳定。", account_label);
        let anc = format!(
            "权益 {:.1}% / 纯债 {:.1}% / 估算年化波动 {:.1}%。",
            equity_pct, bond_pct, risk.portfolio_vol_annual
        );
        let disc = "按既定再平衡纪律定期复盘即可。".to_string();
        let life = "保持平静心态，把时间留给生活。".to_string();
        let full = format!("{}\n{}\n{}\n{}", emp, anc, disc, life);
        json!({
            "tag": fallback_tag,
            "empathy": emp,
            "data_anchor": anc,
            "micro_discipline": disc,
            "life_grounding": life,
            "full_text": full
        })
    };

    let rational_variant = render_variant(tpl_group.map(|g| &g.rational), "理性剖析");
    let empathic_variant = render_variant(tpl_group.map(|g| &g.empathic), "温和护航");

    // 7. Executive summary
    let executive_summary = if let Some(first_c) = top_conflicts.first() {
        format!(
            "{}客观定位「{}」（权益 {:.1}% · 纯债 {:.1}% · 估算年化波动 {:.1}%）；首要关注：{}。",
            account_label,
            objective_role,
            equity_pct,
            bond_pct,
            risk.portfolio_vol_annual,
            first_c["headline"].as_str().unwrap_or("")
        )
    } else {
        format!(
            "{}客观定位「{}」（权益 {:.1}% · 纯债 {:.1}% · 估算年化波动 {:.1}% · DR={:.2}），整体结构均衡、无显著风险红线。",
            account_label,
            objective_role,
            equity_pct,
            bond_pct,
            risk.portfolio_vol_annual,
            risk.diversification_ratio
        )
    };

    let as_of_date = if input.as_of_date.trim().is_empty() {
        Local::now().format("%Y-%m-%d").to_string()
    } else {
        input.as_of_date.clone()
    };

    json!({
        "schema_version": rules.schema_version,
        "scope": input.scope,
        "as_of_date": as_of_date,
        "profile": {
            "objective_role": objective_role,
            "declared_hint": declared_hint,
            "name_reality_mismatch": name_reality_mismatch,
            "mismatch_explanation": mismatch_explanation,
            "equity_pct": equity_pct,
            "bond_pct": bond_pct,
            "gold_pct": gold_pct,
            "overseas_pct": overseas_pct,
            "cash_pct": cash_pct
        },
        "household_context": {
            "available": hh.available,
            "account_share_of_total_pct": hh.account_share_of_total_pct,
            "household_defense_pad_pct": hh.household_defense_pad_pct,
            "household_equity_pct": hh.household_equity_pct,
            "cross_layer_note": hh.cross_layer_note
        },
        "risk_metrics": {
            "portfolio_vol_annual": risk.portfolio_vol_annual,
            "max_risk_asset": risk.max_risk_asset,
            "max_risk_pcr": risk.max_risk_pcr,
            "diversification_ratio": risk.diversification_ratio,
            "effective_n": risk.effective_n,
            "vol_drag_annual_pct": risk.vol_drag_annual_pct,
            "cov_coverage_pct": risk.cov_coverage_pct,
            "is_fallback": risk.is_fallback
        },
        "six_pillars": six_pillars,
        "top_conflicts": top_conflicts,
        "behavioral_diagnosis": {
            "primary_state": primary_state,
            "primary_label": primary_label,
            "triggered_states": triggered_states,
            "recommended_tone": recommended_tone,
            "tone_reason": tone_reason,
            "care_variants": {
                "rational": rational_variant,
                "empathic": empathic_variant
            }
        },
        "executive_summary": executive_summary,
        "offline_degraded_items": ["top10_stock_overlap", "manager_tenure"]
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::compact_bundle::{BundleMeta, CompactLakehouse, FundMeta, MacroSnapshot};

    fn mock_lakehouse() -> CompactLakehouse {
        let n_dates = 40usize;
        let funds = vec![
            FundMeta {
                code: "110020".to_string(),
                name: "易方达沪深300ETF联接A".to_string(),
                bucket_10: "broad_index".to_string(),
                bucket_label: "A股核心宽基".to_string(),
                asset_class: "equity".to_string(),
                is_index_eligible: true,
                est_total_operating_fee: 0.2,
                daily_limit_amount: 1e10,
                purchase_status: "开放申购".to_string(),
                real_scale_yi: Some(50.0),
            },
            FundMeta {
                code: "000171".to_string(),
                name: "易方达裕丰回报债券A".to_string(),
                bucket_10: "pure_bond".to_string(),
                bucket_label: "纯债固收".to_string(),
                asset_class: "bond".to_string(),
                is_index_eligible: true,
                est_total_operating_fee: 0.4,
                daily_limit_amount: 1e10,
                purchase_status: "开放申购".to_string(),
                real_scale_yi: Some(30.0),
            },
            FundMeta {
                code: "002963".to_string(),
                name: "易方达黄金ETF联接C".to_string(),
                bucket_10: "commodity_gold".to_string(),
                bucket_label: "纯黄金避险".to_string(),
                asset_class: "gold".to_string(),
                is_index_eligible: true,
                est_total_operating_fee: 0.5,
                daily_limit_amount: 1e10,
                purchase_status: "开放申购".to_string(),
                real_scale_yi: Some(20.0),
            },
        ];
        let n_funds = funds.len();
        let mut nav_f32 = Vec::with_capacity(n_dates * n_funds);
        let mut dates = Vec::with_capacity(n_dates);
        for d in 0..n_dates {
            dates.push(format!("2026-01-{:02}", (d % 28) + 1));
            let t = d as f64;
            let eq = (1.0 + 0.001 * t + 0.04 * (t / 3.0).sin()) as f32;
            let bd = (1.0 + 0.00012 * t + 0.001 * (t / 4.0).cos()) as f32;
            let gd = (1.0 + 0.0005 * t + 0.015 * (t / 5.0).sin()) as f32;
            nav_f32.push(eq);
            nav_f32.push(bd);
            nav_f32.push(gd);
        }
        let mut code_to_idx = HashMap::new();
        for (i, f) in funds.iter().enumerate() {
            code_to_idx.insert(f.code.clone(), i);
        }
        CompactLakehouse {
            meta: BundleMeta {
                schema_version: "1.0".to_string(),
                dtype: "float32_le".to_string(),
                layout: "row_major_dates_x_funds".to_string(),
                n_dates,
                n_funds,
                start_date: "2026-01-01".to_string(),
                end_date: "2026-02-20".to_string(),
                dates,
                funds,
                indices: HashMap::new(),
                macro_snapshot: Some(MacroSnapshot {
                    macro_date: "2026-02-20".to_string(),
                    cn_yield_10y: Some(1.72),
                    us_yield_10y: Some(4.35),
                    cn_us_spread_bp: Some(-263.0),
                    hs300_pe_ttm: Some(12.4),
                    hs300_close: Some(3920.0),
                    erp_pct: Some(6.34),
                }),
                macro_credit: None,
                paper_trading: None,
                trade_calendar: Vec::new(),
            },
            nav_f32,
            code_to_idx,
            sha256_hex: "test".to_string(),
        }
    }

    fn base_input() -> DiagnosisInput {
        DiagnosisInput {
            scope: "sub_account".to_string(),
            ledger_id: "test_sub".to_string(),
            ledger_name: "核心均衡户".to_string(),
            as_of_date: "2026-12-29".to_string(),
            total_equity: 100000.0,
            available_cash: 5000.0,
            floating_pnl_pct: 2.5,
            holdings: vec![
                DiagHolding {
                    code: "110020".to_string(),
                    name: "易方达沪深300ETF联接A".to_string(),
                    asset_class: "equity".to_string(),
                    market_value: 50000.0,
                    floating_pnl_pct: 3.0,
                    holding_days: 120,
                    is_lock_partial: false,
                },
                DiagHolding {
                    code: "000171".to_string(),
                    name: "易方达裕丰回报债券A".to_string(),
                    asset_class: "bond".to_string(),
                    market_value: 30000.0,
                    floating_pnl_pct: 1.5,
                    holding_days: 180,
                    is_lock_partial: false,
                },
                DiagHolding {
                    code: "002963".to_string(),
                    name: "易方达黄金ETF联接C".to_string(),
                    asset_class: "gold".to_string(),
                    market_value: 15000.0,
                    floating_pnl_pct: 4.0,
                    holding_days: 90,
                    is_lock_partial: false,
                },
            ],
            household_context: Some(HouseholdContextInput {
                available: true,
                account_share_of_total_pct: 40.0,
                household_defense_pad_pct: 45.0,
                household_equity_pct: 55.0,
                cross_layer_note: "本户占家庭实盘 40.0%。".to_string(),
            }),
            under_7d_count: 0,
            lock_partial_count: 0,
            duplicate_count: 0,
            ac_dual_count: 0,
            ac_fee_waste_yuan: 0.0,
            funding_gap: 0.0,
            tail_count: 0,
            bull_votes: 5,
            neut_votes: 3,
            bear_votes: 2,
            valid_votes: 10,
            lag_trade_days: 0,
        }
    }

    #[test]
    fn test_rules_json_loads_and_schema_complete() {
        let rules = load_rules();
        assert_eq!(rules.schema_version, "1.0");
        assert_eq!(rules.behavioral_states.len(), 8);
        assert!(rules.asset_vol_priors.get("pure_bond").copied().unwrap_or(1.0) < 0.05);

        let lh = mock_lakehouse();
        let diag = build_account_diagnosis(&lh, &base_input());
        assert_eq!(diag["schema_version"], "1.0");
        assert_eq!(diag["scope"], "sub_account");
        assert_eq!(diag["six_pillars"].as_array().unwrap().len(), 6);
        assert!(diag["top_conflicts"].as_array().unwrap().len() <= 2);
        assert_eq!(
            diag["offline_degraded_items"],
            json!(["top10_stock_overlap", "manager_tenure"])
        );
        assert!(diag["behavioral_diagnosis"]["care_variants"]["rational"]["full_text"]
            .as_str()
            .unwrap()
            .contains("%"));
        assert!(diag["behavioral_diagnosis"]["care_variants"]["empathic"]["full_text"]
            .as_str()
            .unwrap()
            .contains("%"));
    }

    #[test]
    fn test_pure_bond_not_misclassified_as_high_vol_equity() {
        let lh = mock_lakehouse();
        let mut inp = base_input();
        inp.ledger_name = "纯债稳健户".to_string();
        inp.holdings = vec![
            DiagHolding {
                code: "006668".to_string(), // Not in lakehouse! Must use pure_bond prior (2.8%), NOT 18% equity!
                name: "某纯债债券A".to_string(),
                asset_class: "bond".to_string(),
                market_value: 60000.0,
                floating_pnl_pct: 1.2,
                holding_days: 200,
                is_lock_partial: false,
            },
            DiagHolding {
                code: "016717".to_string(), // Not in lakehouse! Short bond prior (1.2%)
                name: "某中短债债券C".to_string(),
                asset_class: "bond".to_string(),
                market_value: 35000.0,
                floating_pnl_pct: 0.8,
                holding_days: 150,
                is_lock_partial: false,
            },
        ];
        let diag = build_account_diagnosis(&lh, &inp);
        let vol = diag["risk_metrics"]["portfolio_vol_annual"].as_f64().unwrap();
        assert!(vol < 5.0, "Pure bond portfolio vol should be < 5%, got {vol}");
        assert_eq!(diag["risk_metrics"]["is_fallback"], true);
        assert_eq!(diag["risk_metrics"]["cov_coverage_pct"], 0.0);
        assert_eq!(diag["profile"]["objective_role"], "防守底仓");
        assert_eq!(diag["profile"]["name_reality_mismatch"], false);
    }

    #[test]
    fn test_name_reality_mismatch_and_consolidated_scope() {
        let lh = mock_lakehouse();
        let mut inp = base_input();
        inp.ledger_name = "稳健养老底仓".to_string();
        inp.available_cash = 0.0;
        inp.holdings = vec![DiagHolding {
            code: "110020".to_string(),
            name: "易方达沪深300ETF联接A".to_string(),
            asset_class: "equity".to_string(),
            market_value: 100000.0,
            floating_pnl_pct: 5.0,
            holding_days: 100,
            is_lock_partial: false,
        }];
        let sub_diag = build_account_diagnosis(&lh, &inp);
        assert_eq!(sub_diag["profile"]["name_reality_mismatch"], true);
        assert!(!sub_diag["profile"]["mismatch_explanation"].as_str().unwrap().is_empty());

        inp.scope = "consolidated".to_string();
        let cons_diag = build_account_diagnosis(&lh, &inp);
        assert_eq!(cons_diag["scope"], "consolidated");
        assert_eq!(cons_diag["household_context"]["account_share_of_total_pct"], 100.0);
        assert_eq!(cons_diag["six_pillars"].as_array().unwrap().len(), 6);
    }

    #[test]
    fn test_all_eight_behavioral_states_trigger() {
        let lh = mock_lakehouse();

        // 1. loss_aversion_panic -> empathic
        let mut inp = base_input();
        inp.floating_pnl_pct = -10.5;
        let d1 = build_account_diagnosis(&lh, &inp);
        assert_eq!(d1["behavioral_diagnosis"]["primary_state"], "loss_aversion_panic");
        assert_eq!(d1["behavioral_diagnosis"]["recommended_tone"], "empathic");

        // 2. myopic_loss_aversion -> empathic
        let mut inp = base_input();
        inp.under_7d_count = 2;
        let d2 = build_account_diagnosis(&lh, &inp);
        assert_eq!(d2["behavioral_diagnosis"]["primary_state"], "myopic_loss_aversion");
        assert_eq!(d2["behavioral_diagnosis"]["recommended_tone"], "empathic");

        // 3. disposition_effect -> rational
        let mut inp = base_input();
        inp.holdings[0].floating_pnl_pct = 22.0;
        inp.holdings[1].floating_pnl_pct = -12.0;
        let d3 = build_account_diagnosis(&lh, &inp);
        assert_eq!(d3["behavioral_diagnosis"]["primary_state"], "disposition_effect");
        assert_eq!(d3["behavioral_diagnosis"]["recommended_tone"], "rational");

        // 4. fomo_overconfidence -> rational
        let mut inp = base_input();
        inp.floating_pnl_pct = 24.0;
        let d4 = build_account_diagnosis(&lh, &inp);
        assert_eq!(d4["behavioral_diagnosis"]["primary_state"], "fomo_overconfidence");
        assert_eq!(d4["behavioral_diagnosis"]["recommended_tone"], "rational");

        // 5. qdii_timezone_anxiety -> empathic (60% QDII + 40% bond/cash, avoids fomo_overconfidence >= 80% equity)
        let mut inp = base_input();
        inp.holdings = vec![
            DiagHolding {
                code: "000055".to_string(),
                name: "广发纳斯达克100ETF联接A(QDII)".to_string(),
                asset_class: "qdii".to_string(),
                market_value: 60000.0,
                floating_pnl_pct: 5.0,
                holding_days: 90,
                is_lock_partial: false,
            },
            DiagHolding {
                code: "000171".to_string(),
                name: "易方达裕丰回报债券A".to_string(),
                asset_class: "bond".to_string(),
                market_value: 30000.0,
                floating_pnl_pct: 1.0,
                holding_days: 90,
                is_lock_partial: false,
            },
        ];
        inp.available_cash = 10000.0;
        let d5 = build_account_diagnosis(&lh, &inp);
        assert_eq!(d5["behavioral_diagnosis"]["primary_state"], "qdii_timezone_anxiety");
        assert_eq!(d5["behavioral_diagnosis"]["recommended_tone"], "empathic");

        // 6. mental_accounting_silo -> rational
        let mut inp = base_input();
        inp.ac_dual_count = 1;
        inp.ac_fee_waste_yuan = 320.0;
        let d6 = build_account_diagnosis(&lh, &inp);
        assert_eq!(d6["behavioral_diagnosis"]["primary_state"], "mental_accounting_silo");
        assert_eq!(d6["behavioral_diagnosis"]["recommended_tone"], "rational");

        // 7. pseudo_diversification -> rational (4 holdings, 65% concentrated in tech + 35% bond so equity < 80% but max_pcr > 38%)
        let mut inp = base_input();
        inp.available_cash = 5000.0;
        inp.holdings = vec![
            DiagHolding { code: "011001".to_string(), name: "科技成长A".to_string(), asset_class: "equity".to_string(), market_value: 40000.0, floating_pnl_pct: 1.0, holding_days: 60, is_lock_partial: false },
            DiagHolding { code: "011002".to_string(), name: "芯片主题A".to_string(), asset_class: "equity".to_string(), market_value: 15000.0, floating_pnl_pct: 1.0, holding_days: 60, is_lock_partial: false },
            DiagHolding { code: "011003".to_string(), name: "半导体指数A".to_string(), asset_class: "equity".to_string(), market_value: 10000.0, floating_pnl_pct: 1.0, holding_days: 60, is_lock_partial: false },
            DiagHolding { code: "000171".to_string(), name: "易方达裕丰回报债券A".to_string(), asset_class: "bond".to_string(), market_value: 30000.0, floating_pnl_pct: 1.0, holding_days: 60, is_lock_partial: false },
        ];
        let d7 = build_account_diagnosis(&lh, &inp);
        assert_eq!(d7["behavioral_diagnosis"]["primary_state"], "pseudo_diversification");
        assert_eq!(d7["behavioral_diagnosis"]["recommended_tone"], "rational");

        // 8. cash_drag_paralysis -> rational
        let mut inp = base_input();
        inp.available_cash = 60000.0;
        inp.total_equity = 100000.0;
        inp.holdings = vec![DiagHolding {
            code: "000171".to_string(),
            name: "易方达裕丰回报债券A".to_string(),
            asset_class: "bond".to_string(),
            market_value: 40000.0,
            floating_pnl_pct: 1.0,
            holding_days: 90,
            is_lock_partial: false,
        }];
        let d8 = build_account_diagnosis(&lh, &inp);
        assert_eq!(d8["behavioral_diagnosis"]["primary_state"], "cash_drag_paralysis");
        assert_eq!(d8["behavioral_diagnosis"]["recommended_tone"], "rational");
    }
}
