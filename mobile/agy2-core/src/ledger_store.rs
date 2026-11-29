use crate::compact_bundle::CompactLakehouse;
use crate::quant_engine::{round2, round4};
use chrono::{Datelike, Local, NaiveDate, Timelike};
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::fs;
use std::path::PathBuf;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HoldingEntry {
    pub fund_code: String,
    pub fund_name: String,
    pub shares: f64,
    pub cost_price: f64,
    #[serde(default = "default_one")]
    pub current_nav: f64,
    #[serde(default = "default_days")]
    pub holding_days: i64,
    #[serde(default)]
    pub first_buy_date: Option<String>,
}

fn default_one() -> f64 {
    1.0
}
fn default_days() -> i64 {
    30
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LedgerRecord {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub is_demo: bool,
    #[serde(default)]
    pub available_cash: f64,
    #[serde(default)]
    pub holdings: HashMap<String, HoldingEntry>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LedgerBook {
    pub active_ledger_id: String,
    pub ledgers: Vec<LedgerRecord>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CashflowEntry {
    pub id: String,
    pub date: String,
    pub tx_type: String,
    pub amount: f64,
    pub signed_cashflow: f64,
    #[serde(default)]
    pub fund_code: String,
    #[serde(default)]
    pub fund_name: String,
    #[serde(default)]
    pub note: String,
    #[serde(default)]
    pub created_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WatchlistItem {
    pub code: String,
    pub name: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct HwmRecord {
    pub peak_nav: f64,
    pub updated_at: String,
}

#[derive(Debug, Clone)]
pub struct LocalLedgerStore {
    pub data_dir: PathBuf,
}

impl LocalLedgerStore {
    pub fn new(data_dir: PathBuf) -> Result<Self, String> {
        fs::create_dir_all(&data_dir)
            .map_err(|e| format!("Failed to create app data dir {}: {e}", data_dir.display()))?;
        let store = Self { data_dir };
        store.ensure_initialized()?;
        Ok(store)
    }

    fn ledgers_path(&self) -> PathBuf {
        self.data_dir.join("ledgers_mobile.json")
    }

    fn hwm_path(&self) -> PathBuf {
        self.data_dir.join("holding_hwm_cache.json")
    }

    fn watchlist_path(&self) -> PathBuf {
        self.data_dir.join("watchlist.json")
    }

    fn checkin_path(&self) -> PathBuf {
        self.data_dir.join("rebalance_checkin.json")
    }

    fn cashflow_path(&self, ledger_id: &str) -> PathBuf {
        let safe: String = ledger_id
            .chars()
            .filter(|c| c.is_ascii_alphanumeric() || *c == '_' || *c == '-')
            .collect();
        let name = if safe.is_empty() { "default" } else { &safe };
        self.data_dir.join(format!("cashflows_{name}.json"))
    }

    fn backups_dir(&self) -> PathBuf {
        self.data_dir.join("backups")
    }

    fn ensure_initialized(&self) -> Result<(), String> {
        if !self.ledgers_path().exists() {
            let book = LedgerBook {
                active_ledger_id: "my_ledger".to_string(),
                ledgers: vec![LedgerRecord {
                    id: "my_ledger".to_string(),
                    name: "我的实盘账本".to_string(),
                    description: "100% 仅保存在本机，支持文本粘贴与手工核对".to_string(),
                    is_demo: false,
                    available_cash: 0.0,
                    holdings: HashMap::new(),
                }],
            };
            self.save_book(&book, None)?;
        }
        Ok(())
    }

    pub fn load_book(&self) -> LedgerBook {
        let raw = fs::read_to_string(self.ledgers_path()).unwrap_or_default();
        serde_json::from_str(&raw).unwrap_or_else(|_| LedgerBook {
            active_ledger_id: "my_ledger".to_string(),
            ledgers: vec![LedgerRecord {
                id: "my_ledger".to_string(),
                name: "我的实盘账本".to_string(),
                description: "100% 本地私有账本".to_string(),
                is_demo: false,
                available_cash: 0.0,
                holdings: HashMap::new(),
            }],
        })
    }

    pub fn save_book(&self, book: &LedgerBook, backup_reason: Option<&str>) -> Result<(), String> {
        if let Some(reason) = backup_reason {
            if self.ledgers_path().exists() {
                let _ = self.create_backup(reason);
            }
        }
        let body = serde_json::to_string_pretty(book)
            .map_err(|e| format!("Failed to serialize ledger book: {e}"))?;
        let tmp = self.ledgers_path().with_extension("json.tmp");
        fs::write(&tmp, body).map_err(|e| format!("Failed to write ledger tmp: {e}"))?;
        fs::rename(&tmp, self.ledgers_path())
            .map_err(|e| format!("Failed to commit ledger book: {e}"))?;
        Ok(())
    }

    pub fn create_backup(&self, reason: &str) -> Result<String, String> {
        let dir = self.backups_dir();
        fs::create_dir_all(&dir).map_err(|e| format!("Failed to create backups dir: {e}"))?;
        let ts = Local::now().format("%Y%m%d_%H%M%S").to_string();
        let id = format!("snap_{ts}");
        let snap = json!({
            "snapshot_id": id,
            "created_at": Local::now().format("%Y-%m-%d %H:%M:%S").to_string(),
            "reason": reason,
            "book": self.load_book()
        });
        let p = dir.join(format!("{id}.json"));
        fs::write(&p, serde_json::to_string_pretty(&snap).unwrap_or_default())
            .map_err(|e| format!("Failed to write backup: {e}"))?;
        Ok(id)
    }

    pub fn list_backups(&self) -> Vec<Value> {
        let dir = self.backups_dir();
        let Ok(rd) = fs::read_dir(&dir) else {
            return Vec::new();
        };
        let mut out = Vec::new();
        for ent in rd.flatten() {
            let p = ent.path();
            if p.extension().and_then(|s| s.to_str()) == Some("json") {
                if let Ok(raw) = fs::read_to_string(&p) {
                    if let Ok(v) = serde_json::from_str::<Value>(&raw) {
                        out.push(json!({
                            "snapshot_id": v["snapshot_id"].as_str().unwrap_or(""),
                            "created_at": v["created_at"].as_str().unwrap_or(""),
                            "reason": v["reason"].as_str().unwrap_or("自动冷备")
                        }));
                    }
                }
            }
        }
        out.sort_by(|a, b| b["created_at"].as_str().cmp(&a["created_at"].as_str()));
        out.truncate(20);
        out
    }

    pub fn restore_backup(&self, snapshot_id: &str) -> Result<bool, String> {
        let safe: String = snapshot_id
            .chars()
            .filter(|c| c.is_ascii_alphanumeric() || *c == '_' || *c == '-')
            .collect();
        let p = self.backups_dir().join(format!("{safe}.json"));
        let raw = fs::read_to_string(&p).map_err(|_| "快照不存在".to_string())?;
        let v: Value = serde_json::from_str(&raw).map_err(|e| format!("快照损坏: {e}"))?;
        let book: LedgerBook =
            serde_json::from_value(v["book"].clone()).map_err(|e| format!("账本格式异常: {e}"))?;
        self.save_book(&book, None)?;
        Ok(true)
    }

    pub fn resolve_ledger<'a>(&self, book: &'a LedgerBook, req_id: Option<&str>) -> &'a LedgerRecord {
        let target = req_id
            .filter(|s| !s.trim().is_empty())
            .unwrap_or(book.active_ledger_id.as_str());
        book.ledgers
            .iter()
            .find(|l| l.id == target)
            .unwrap_or(&book.ledgers[0])
    }

    pub fn resolve_ledger_mut<'a>(&self, book: &'a mut LedgerBook, req_id: Option<&str>) -> &'a mut LedgerRecord {
        let target = req_id
            .filter(|s| !s.trim().is_empty())
            .map(|s| s.to_string())
            .unwrap_or_else(|| book.active_ledger_id.clone());
        let idx = book
            .ledgers
            .iter()
            .position(|l| l.id == target)
            .unwrap_or(0);
        &mut book.ledgers[idx]
    }

    pub fn load_hwm(&self) -> HashMap<String, HashMap<String, HwmRecord>> {
        let raw = fs::read_to_string(self.hwm_path()).unwrap_or_default();
        serde_json::from_str(&raw).unwrap_or_default()
    }

    pub fn save_hwm(&self, map: &HashMap<String, HashMap<String, HwmRecord>>) {
        if let Ok(s) = serde_json::to_string_pretty(map) {
            let _ = fs::write(self.hwm_path(), s);
        }
    }

    pub fn load_cashflows(&self, ledger_id: &str) -> Vec<CashflowEntry> {
        let raw = fs::read_to_string(self.cashflow_path(ledger_id)).unwrap_or_default();
        serde_json::from_str(&raw).unwrap_or_default()
    }

    pub fn save_cashflows(&self, ledger_id: &str, items: &[CashflowEntry]) -> Result<(), String> {
        let body = serde_json::to_string_pretty(items)
            .map_err(|e| format!("Failed to serialize cashflows: {e}"))?;
        fs::write(self.cashflow_path(ledger_id), body)
            .map_err(|e| format!("Failed to write cashflows: {e}"))
    }

    pub fn load_watchlist(&self) -> Vec<WatchlistItem> {
        let raw = fs::read_to_string(self.watchlist_path()).unwrap_or_default();
        serde_json::from_str(&raw).unwrap_or_default()
    }

    pub fn save_watchlist(&self, items: &[WatchlistItem]) {
        if let Ok(s) = serde_json::to_string_pretty(items) {
            let _ = fs::write(self.watchlist_path(), s);
        }
    }

    pub fn load_checkin(&self) -> Value {
        let today = Local::now().format("%Y-%m-%d").to_string();
        let raw = fs::read_to_string(self.checkin_path()).unwrap_or_default();
        if let Ok(v) = serde_json::from_str::<Value>(&raw) {
            if v["date"].as_str() == Some(today.as_str()) {
                return v;
            }
        }
        json!({"date": today, "checked_codes": {}})
    }

    pub fn save_checkin_item(&self, code: &str, action: &str, amount: f64, checked: bool) -> Value {
        let mut cur = self.load_checkin();
        let ts = Local::now().format("%H:%M:%S").to_string();
        if let Some(obj) = cur["checked_codes"].as_object_mut() {
            obj.insert(
                code.to_string(),
                json!({"checked": checked, "action": action, "amount": amount, "ts": ts}),
            );
        }
        let _ = fs::write(self.checkin_path(), serde_json::to_string_pretty(&cur).unwrap_or_default());
        cur
    }
}

/// 4-tier asset-class adaptive take-profit thresholds (100% parity with Python v2.5.0)
pub fn adaptive_take_profit_profile(fund_name: &str, bucket_10: &str) -> (f64, f64, &'static str) {
    let n = fund_name;
    if bucket_10 == "short_bond" || bucket_10 == "bond" || n.contains("短债") || n.contains("纯债") || n.contains("国债") {
        return (6.0, 1.5, "纯债底仓");
    }
    if bucket_10 == "bond_plus" || n.contains("固收") || n.contains("二级债") || n.contains("双债") || n.contains("裕祥") {
        return (10.0, 3.0, "固收+增强");
    }
    if bucket_10 == "sector_tech"
        || bucket_10 == "tech_growth"
        || bucket_10 == "hk_offshore"
        || n.contains("科技")
        || n.contains("芯片")
        || n.contains("人工智能")
        || n.contains("半导体")
        || n.contains("科创")
        || n.contains("创业板")
        || n.contains("恒生科技")
        || n.contains("纳斯达克")
    {
        return (22.0, 7.5, "高波成长/科技");
    }
    (15.0, 5.0, "宽基/红利/均衡")
}

pub fn evaluate_holdings_and_radar(
    store: &LocalLedgerStore,
    lh: &CompactLakehouse,
    ledger: &LedgerRecord,
) -> (Vec<Value>, Value, f64, f64, f64) {
    let mut hwm_all = store.load_hwm();
    let hwm_ledger = hwm_all.entry(ledger.id.clone()).or_default();
    let today_str = Local::now().format("%Y-%m-%d").to_string();

    let mut total_mv = 0.0_f64;
    let mut total_cost = 0.0_f64;
    let mut total_day_pnl = 0.0_f64;
    let mut raw_rows = Vec::new();

    let mut lock_cnt = 0usize;
    let mut watch_cnt = 0usize;
    let mut penalty_cnt = 0usize;
    let mut deep_val_cnt = 0usize;

    for h in ledger.holdings.values() {
        let (nav, day_chg_pct, bucket, asset_class, lh_peak) =
            if let Some(&idx) = lh.code_to_idx.get(&h.fund_code) {
                let (n, c, _) = lh.latest_nav_and_chg(idx);
                let ser = lh.fund_valid_series(idx);
                let lookback = (h.holding_days.max(5) as usize).min(ser.len());
                let pk = ser[ser.len().saturating_sub(lookback)..]
                    .iter()
                    .map(|x| x.1)
                    .fold(n, f64::max);
                let meta = &lh.meta.funds[idx];
                (n, c, meta.bucket_10.as_str(), meta.asset_class.as_str(), pk)
            } else {
                (h.current_nav.max(0.0001), 0.0, "", "equity", h.current_nav.max(0.0001))
            };

        let cost_p = h.cost_price.max(0.0001);
        let mv = h.shares * nav;
        let cost_amt = h.shares * cost_p;
        let pnl = mv - cost_amt;
        let pnl_pct = if cost_amt > 0.0 { pnl / cost_amt * 100.0 } else { 0.0 };
        let day_pnl = mv * day_chg_pct / (100.0 + day_chg_pct);

        total_mv += mv;
        total_cost += cost_amt;
        total_day_pnl += day_pnl;

        // Persistent HWM update (eliminates non-lakehouse take-profit blind spot)
        let entry = hwm_ledger.entry(h.fund_code.clone()).or_insert(HwmRecord {
            peak_nav: nav.max(cost_p),
            updated_at: today_str.clone(),
        });
        let peak_nav = entry.peak_nav.max(lh_peak).max(nav).max(cost_p);
        entry.peak_nav = round4(peak_nav);
        entry.updated_at = today_str.clone();

        let peak_pnl_pct = (peak_nav / cost_p - 1.0) * 100.0;
        let dd_from_peak_pct = if peak_nav > 0.0 {
            (nav / peak_nav - 1.0) * 100.0
        } else {
            0.0
        };

        let (tgt_pct, dd_th, _prof_label) = adaptive_take_profit_profile(&h.fund_name, bucket);

        // Exact v2.5.0 fixed trailing take-profit logic: check peak_pnl_pct >= tgt AND dd >= dd_th AND pnl_pct > 0
        let (tp_status, tp_label, tp_tone, redeem_ratio, tip) = if h.holding_days < 7 {
            penalty_cnt += 1;
            (
                "HOLD_PENALTY",
                "7天锁定期",
                "danger",
                0.0,
                format!("仅持有 {} 天，赎回将触发 1.5% 惩罚性费用，请耐心持有满 7 天。", h.holding_days),
            )
        } else if peak_pnl_pct >= tgt_pct && dd_from_peak_pct.abs() >= dd_th && pnl_pct > 0.0 {
            lock_cnt += 1;
            (
                "LOCK_PARTIAL",
                "触发移动锁盈",
                "profit_lock",
                0.35,
                format!(
                    "曾达峰值浮盈 +{:.1}%，现自高点回撤 {:.1}%（触发 -{:.1}% 警戒线），建议分批落袋 35% 守住收益。",
                    peak_pnl_pct,
                    dd_from_peak_pct.abs(),
                    dd_th
                ),
            )
        } else if pnl_pct >= tgt_pct {
            watch_cnt += 1;
            (
                "TARGET_REACHED",
                "浮盈达标观察",
                "profit_watch",
                0.0,
                format!(
                    "当前浮盈 +{:.1}% 已达目标 +{:.0}%，高点回撤仅 {:.1}%（警戒线 -{:.1}%），继续持有让利润奔跑。",
                    pnl_pct,
                    tgt_pct,
                    dd_from_peak_pct.abs(),
                    dd_th
                ),
            )
        } else if pnl_pct <= -10.0 {
            deep_val_cnt += 1;
            (
                "DEEP_VALUE_ZONE",
                "深跌观察区",
                "caution",
                0.0,
                format!("当前浮亏 {:.1}%，切忌恐慌割肉，可按分批纪律耐心摊薄成本。", pnl_pct),
            )
        } else {
            (
                "NORMAL",
                "安心持有",
                "neutral",
                0.0,
                format!("距目标止盈 +{:.0}% 仍有空间，按既定仓位持有即可。", tgt_pct),
            )
        };

        let share_cls = if h.fund_name.ends_with('C') || h.fund_name.contains("C类") {
            "C"
        } else {
            "A"
        };

        raw_rows.push((mv, json!({
            "fund_code": h.fund_code,
            "fund_name": h.fund_name,
            "asset_class": asset_class,
            "share_class": share_cls,
            "shares": round4(h.shares),
            "cost_price": round4(cost_p),
            "current_nav": round4(nav),
            "market_value": round2(mv),
            "holding_days": h.holding_days,
            "est_chg_pct": round2(day_chg_pct),
            "official_chg_pct": round2(day_chg_pct),
            "floating_pnl": round2(pnl),
            "floating_pnl_pct": round2(pnl_pct),
            "is_official_nav": true,
            "redemption_fee_status": if h.holding_days < 7 {
                json!({"fee_rate_pct": 1.5, "status_code": "PENALTY", "label": "1.5%惩罚期"})
            } else {
                json!({"fee_rate_pct": 0.0, "status_code": "FREE", "label": "满7天免罚"})
            },
            "take_profit": {
                "status": tp_status,
                "label": tp_label,
                "tone": tp_tone,
                "floating_pnl_pct": round2(pnl_pct),
                "peak_nav": round4(peak_nav),
                "drawdown_from_peak_pct": round2(dd_from_peak_pct),
                "target_profit_pct": tgt_pct,
                "trailing_dd_pct": dd_th,
                "suggested_redeem_ratio": redeem_ratio,
                "action_tip": tip
            },
            "risk_tags": if h.holding_days < 7 { json!(["未满7天"]) } else { json!([]) }
        })));
    }

    store.save_hwm(&hwm_all);

    let total_eq = total_mv + ledger.available_cash;
    raw_rows.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));
    let items: Vec<Value> = raw_rows
        .into_iter()
        .map(|(mv, mut obj)| {
            let wp = if total_eq > 0.0 { round2(mv / total_eq * 100.0) } else { 0.0 };
            obj["weight_pct"] = json!(wp);
            obj
        })
        .collect();

    let summary = json!({
        "lock_count": lock_cnt,
        "watch_count": watch_cnt,
        "penalty_count": penalty_cnt,
        "deep_value_count": deep_val_cnt
    });

    (items, summary, round2(total_mv), round2(total_cost), round2(total_day_pnl))
}

/// Exact XIRR via Newton-Raphson + Bisection fallback (parity with Python phase2_workflow_engine.py)
pub fn compute_xirr(flows: &[(NaiveDate, f64)]) -> Option<f64> {
    if flows.len() < 2 {
        return None;
    }
    let has_pos = flows.iter().any(|(_, v)| *v > 0.0);
    let has_neg = flows.iter().any(|(_, v)| *v < 0.0);
    if !has_pos || !has_neg {
        return None;
    }
    let d0 = flows.iter().map(|(d, _)| *d).min()?;
    let d_max = flows.iter().map(|(d, _)| *d).max()?;
    if (d_max - d0).num_days() < 3 {
        return None;
    }

    let npv = |rate: f64| -> f64 {
        let mut s = 0.0;
        for &(d, cf) in flows {
            let t = (d - d0).num_days() as f64 / 365.0;
            s += cf / (1.0 + rate).powf(t);
        }
        s
    };
    let dnpv = |rate: f64| -> f64 {
        let mut s = 0.0;
        for &(d, cf) in flows {
            let t = (d - d0).num_days() as f64 / 365.0;
            if t != 0.0 {
                s += -t * cf / (1.0 + rate).powf(t + 1.0);
            }
        }
        s
    };

    let mut r = 0.10_f64;
    for _ in 0..60 {
        let f = npv(r);
        if f.abs() < 1e-6 {
            return Some(round2(r * 100.0));
        }
        let df = dnpv(r);
        if df.abs() < 1e-12 {
            break;
        }
        let next = (r - f / df).clamp(-0.95, 10.0);
        if (next - r).abs() < 1e-8 {
            return Some(round2(next * 100.0));
        }
        r = next;
    }

    // Bisection fallback on [-0.95, 5.0]
    let mut lo = -0.95_f64;
    let mut hi = 5.0_f64;
    let mut f_lo = npv(lo);
    let f_hi = npv(hi);
    if f_lo * f_hi > 0.0 {
        return None;
    }
    for _ in 0..80 {
        let mid = 0.5 * (lo + hi);
        let f_mid = npv(mid);
        if f_mid.abs() < 1e-6 || (hi - lo) < 1e-8 {
            return Some(round2(mid * 100.0));
        }
        if f_lo * f_mid <= 0.0 {
            hi = mid;
        } else {
            lo = mid;
            f_lo = f_mid;
        }
    }
    Some(round2(0.5 * (lo + hi) * 100.0))
}

pub fn summarize_cashflows(
    store: &LocalLedgerStore,
    ledger: &LedgerRecord,
    total_equity: f64,
    total_cost: f64,
) -> Value {
    let records = store.load_cashflows(&ledger.id);
    let today = Local::now().date_naive();

    let mut total_invested = 0.0_f64;
    let mut total_withdrawn = 0.0_f64;
    let mut flows: Vec<(NaiveDate, f64)> = Vec::new();

    for r in &records {
        if r.signed_cashflow < 0.0 {
            total_invested += -r.signed_cashflow;
        } else {
            total_withdrawn += r.signed_cashflow;
        }
        if let Ok(dt) = NaiveDate::parse_from_str(&r.date, "%Y-%m-%d") {
            flows.push((dt, r.signed_cashflow));
        }
    }

    let net_invested = total_invested - total_withdrawn;
    let est_principal = total_cost + ledger.available_cash;

    // Same v2.5.0 missing opening principal guard!
    let (missing_opening, gap, warning) = if !records.is_empty() && est_principal > 500.0 && total_invested < est_principal * 0.55 {
        let g = round2((est_principal - total_invested).max(0.0));
        (
            true,
            g,
            format!(
                "检测到流水累计投入 ¥{:.0} 明显低于当前持仓成本 ¥{:.0}（缺口约 ¥{:.0}），请点击「一键补录期初本金」校准真实 XIRR。",
                total_invested, est_principal, g
            ),
        )
    } else {
        (false, 0.0, String::new())
    };

    let (xirr_pct, is_estimated, source_label) = if !records.is_empty() && total_equity > 0.0 {
        flows.push((today, total_equity));
        let x = compute_xirr(&flows);
        (x, false, "真实资金流水精确 XIRR")
    } else {
        let simple = if est_principal > 0.0 {
            round2((total_equity - est_principal) / est_principal * 100.0)
        } else {
            0.0
        };
        (Some(simple), true, "尚无流水（按持仓成本估算）")
    };

    let base = if !records.is_empty() && net_invested > 0.0 {
        net_invested
    } else {
        est_principal
    };
    let net_profit = round2(total_equity - base);
    let simple_ret = if base > 0.0 { round2(net_profit / base * 100.0) } else { 0.0 };

    json!({
        "ledger_id": ledger.id,
        "xirr_pct": xirr_pct,
        "simple_return_pct": simple_ret,
        "total_invested": round2(total_invested),
        "total_withdrawn": round2(total_withdrawn),
        "net_invested": round2(net_invested),
        "current_equity": round2(total_equity),
        "net_profit": net_profit,
        "is_estimated": is_estimated,
        "missing_opening_principal": missing_opening,
        "opening_principal_gap": gap,
        "opening_balance_warning": warning,
        "source_label": source_label,
        "record_count": records.len(),
        "records": records
    })
}

pub fn seed_opening_cashflow(
    store: &LocalLedgerStore,
    ledger: &LedgerRecord,
    total_cost: f64,
) -> Result<Option<CashflowEntry>, String> {
    let mut records = store.load_cashflows(&ledger.id);
    let existing_in: f64 = records
        .iter()
        .filter(|r| r.signed_cashflow < 0.0)
        .map(|r| -r.signed_cashflow)
        .sum();
    let est_principal = total_cost + ledger.available_cash;
    let gap = round2((est_principal - existing_in).max(0.0));
    if gap < 10.0 {
        return Ok(None);
    }
    let earliest_date = ledger
        .holdings
        .values()
        .filter_map(|h| h.first_buy_date.clone())
        .min()
        .unwrap_or_else(|| {
            let max_days = ledger
                .holdings
                .values()
                .map(|h| h.holding_days)
                .max()
                .unwrap_or(90)
                .clamp(7, 1000);
            (Local::now().date_naive() - chrono::Duration::days(max_days))
                .format("%Y-%m-%d")
                .to_string()
        });

    let entry = CashflowEntry {
        id: format!("cf_open_{}", Local::now().timestamp_millis()),
        date: earliest_date,
        tx_type: "DEPOSIT".to_string(),
        amount: gap,
        signed_cashflow: -gap,
        fund_code: String::new(),
        fund_name: "期初存量本金补录".to_string(),
        note: "系统依据当前持仓成本与现金一键补录".to_string(),
        created_at: Local::now().format("%Y-%m-%d %H:%M:%S").to_string(),
    };
    records.push(entry.clone());
    records.sort_by(|a, b| a.date.cmp(&b.date));
    store.save_cashflows(&ledger.id, &records)?;
    Ok(Some(entry))
}

pub fn parse_smart_text_holdings(lh: &CompactLakehouse, text: &str) -> Vec<Value> {
    let code_re = Regex::new(r"\b(\d{6})\b").unwrap();
    let num_re = Regex::new(r"(\d+(?:,\d{3})*(?:\.\d+)?)").unwrap();
    let mut out = Vec::new();
    let mut seen = HashMap::new();

    for line in text.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        if let Some(cap) = code_re.captures(trimmed) {
            let code = cap[1].to_string();
            let rest = trimmed.replace(&code, " ");
            let nums: Vec<f64> = num_re
                .captures_iter(&rest)
                .filter_map(|m| m[1].replace(',', "").parse::<f64>().ok())
                .filter(|v| *v > 0.0)
                .collect();

            let (name, latest_nav) = if let Some(&idx) = lh.code_to_idx.get(&code) {
                let (n, _, _) = lh.latest_nav_and_chg(idx);
                (lh.meta.funds[idx].name.clone(), n)
            } else {
                (format!("基金 {code}"), 1.0)
            };

            let mv = nums.first().copied().unwrap_or(1000.0);
            let cost_price = nums.get(1).copied().filter(|&v| v > 0.1 && v < 20.0).unwrap_or(latest_nav);
            let shares = round4(mv / latest_nav.max(0.0001));

            let item = json!({
                "fund_code": code,
                "fund_name": name,
                "market_value": round2(mv),
                "shares": shares,
                "cost_price": round4(cost_price),
                "current_nav": round4(latest_nav)
            });
            seen.insert(code, item);
        }
    }
    for (_, v) in seen {
        out.push(v);
    }
    out
}

pub fn build_cutoff_brief(
    ledger: &LedgerRecord,
    holding_items: &[Value],
    tp_summary: &Value,
    lh_end_date: &str,
) -> Value {
    let now = Local::now();
    let wd = now.weekday().number_from_monday();
    let is_trade_day = wd <= 5;
    let hm = now.hour() * 60 + now.minute();
    let close_hm = 15 * 60;
    let is_golden = is_trade_day && hm >= (14 * 60) && hm < close_hm;
    let is_after = !is_trade_day || hm >= close_hm;
    let sec_to_close = if is_trade_day && hm < close_hm {
        ((close_hm - hm) * 60).saturating_sub(now.second())
    } else {
        0
    };

    let (w_type, w_label, msg) = if is_golden {
        ("GOLDEN_1430", "14:30 黄金截单窗", "距离 15:00 当日净值申赎截单不足 1 小时，请优先核对止盈与加仓动作。")
    } else if !is_after {
        ("INTRADAY", "盘中观察时段", "建议待 14:30 走势明朗后再集中处理申赎，避免盘中情绪化追涨杀跌。")
    } else {
        ("AFTER_HOURS", "盘后复盘时段", "今日 15:00 申赎已截单，此刻提交的订单将按下一交易日净值确认。")
    };

    let mut actions = Vec::new();
    for h in holding_items {
        let st = h["take_profit"]["status"].as_str().unwrap_or("NORMAL");
        if st == "LOCK_PARTIAL" {
            actions.push(json!({
                "priority": 1,
                "tag": "移动锁盈",
                "tone": "profit_lock",
                "fund_code": h["fund_code"],
                "fund_name": h["fund_name"],
                "summary": h["take_profit"]["action_tip"]
            }));
        } else if st == "HOLD_PENALTY" {
            actions.push(json!({
                "priority": 2,
                "tag": "7天防误赎",
                "tone": "danger",
                "fund_code": h["fund_code"],
                "fund_name": h["fund_name"],
                "summary": h["take_profit"]["action_tip"]
            }));
        }
    }
    actions.truncate(5);

    json!({
        "ledger_id": ledger.id,
        "window_type": w_type,
        "window_label": w_label,
        "message": msg,
        "is_trade_day": is_trade_day,
        "is_golden_window": is_golden,
        "is_after_market": is_after,
        "current_time_str": now.format("%H:%M").to_string(),
        "seconds_to_close": sec_to_close,
        "countdown_str": format!("{}分", sec_to_close / 60),
        "effective_trade_date": lh_end_date,
        "market_verdict_label": "本地离线轻核 · 纪律均衡",
        "profit_lock_count": tp_summary["lock_count"].as_u64().unwrap_or(0),
        "penalty_lock_count": tp_summary["penalty_count"].as_u64().unwrap_or(0),
        "priority_actions": actions
    })
}

pub fn build_rebalance_plan(
    ledger: &LedgerRecord,
    holding_items: &[Value],
    blueprint: &Value,
    total_equity: f64,
    target_source: &str,
) -> Value {
    let mut tail_items = Vec::new();
    let mut core_items = Vec::new();
    let mut hold_items = Vec::new();
    let mut recovered_cash = 0.0_f64;

    let mut target_map: HashMap<String, (String, f64)> = HashMap::new();
    if let Some(arr) = blueprint["items"].as_array() {
        for it in arr {
            let c = it["fund_code"].as_str().unwrap_or("").to_string();
            let n = it["fund_name"].as_str().unwrap_or(&c).to_string();
            let wp = it["weight_pct"].as_f64().unwrap_or(0.0);
            target_map.insert(c, (n, wp));
        }
    }

    let mut cur_map: HashMap<String, (String, f64, f64, i64)> = HashMap::new();
    for h in holding_items {
        let c = h["fund_code"].as_str().unwrap_or("").to_string();
        let n = h["fund_name"].as_str().unwrap_or(&c).to_string();
        let mv = h["market_value"].as_f64().unwrap_or(0.0);
        let wp = h["weight_pct"].as_f64().unwrap_or(0.0);
        let days = h["holding_days"].as_i64().unwrap_or(30);
        cur_map.insert(c, (n, mv, wp, days));
    }

    // Tail sweep (< 200 RMB & >= 7 days) + diff existing holdings
    for (code, (name, mv, cur_w, days)) in &cur_map {
        if *mv < 200.0 && *days >= 7 {
            recovered_cash += *mv;
            tail_items.push(json!({
                "fund_code": code,
                "fund_name": name,
                "action": "🧹 建议清仓归拢",
                "diff_amount": round2(-mv),
                "amount": round2(*mv),
                "current_weight": cur_w,
                "target_weight": 0.0,
                "reason": "市值 < ¥200 且已满 7 天免罚期，清扫碎片尾仓归拢核心组合",
                "fee_note": "满 7 天免惩罚费"
            }));
            continue;
        }
        let tgt_w = target_map.get(code).map(|x| x.1).unwrap_or(*cur_w);
        let diff_amt = round2(total_equity * (tgt_w - cur_w) / 100.0);
        if diff_amt.abs() < 200.0 || (*days < 7 && diff_amt < 0.0) {
            hold_items.push(json!({
                "fund_code": code,
                "fund_name": name,
                "action": "☕ 建议不动",
                "diff_amount": 0.0,
                "current_weight": cur_w,
                "target_weight": tgt_w,
                "reason": if *days < 7 { "持有未满 7 天，锁定防 1.5% 惩罚费" } else { "偏离度在免折腾缓冲区内" }
            }));
        } else if diff_amt < 0.0 {
            core_items.push(json!({
                "fund_code": code,
                "fund_name": name,
                "action": "➖ 建议减仓",
                "diff_amount": diff_amt,
                "amount": diff_amt.abs(),
                "current_weight": cur_w,
                "target_weight": tgt_w,
                "reason": "超配回落至目标风险预算"
            }));
        } else {
            core_items.push(json!({
                "fund_code": code,
                "fund_name": name,
                "action": "➕ 建议加仓",
                "diff_amount": diff_amt,
                "amount": diff_amt,
                "current_weight": cur_w,
                "target_weight": tgt_w,
                "reason": "补足核心目标权重"
            }));
        }
    }

    // Target funds not yet held
    if total_equity > 100.0 {
        for (code, (name, tgt_w)) in &target_map {
            if !cur_map.contains_key(code) {
                let buy_amt = round2(total_equity * tgt_w / 100.0);
                if buy_amt >= 200.0 {
                    core_items.push(json!({
                        "fund_code": code,
                        "fund_name": name,
                        "action": "➕ 建议建仓",
                        "diff_amount": buy_amt,
                        "amount": buy_amt,
                        "current_weight": 0.0,
                        "target_weight": tgt_w,
                        "reason": "按实验室量化目标分批引入核心标的"
                    }));
                }
            }
        }
    }

    let mut lines = vec![format!("【AGY2 调仓清单｜账本：{}】", ledger.name)];
    for it in tail_items.iter().chain(core_items.iter()) {
        lines.push(format!(
            "- {} {} ({})：¥{:.0}",
            it["action"].as_str().unwrap_or(""),
            it["fund_name"].as_str().unwrap_or(""),
            it["fund_code"].as_str().unwrap_or(""),
            it["amount"].as_f64().unwrap_or(0.0)
        ));
    }

    json!({
        "ledger_id": ledger.id,
        "tier": blueprint["risk_level"],
        "target_source": target_source,
        "target_summary": "纯本地 Rust 量化轻核调仓对齐",
        "plan_mode": "balanced",
        "is_empty": ledger.holdings.is_empty() && ledger.available_cash <= 0.0,
        "goal_comparison": null,
        "tail_sweep": {
            "title": "一阶 · 碎片尾仓清扫",
            "count": tail_items.len(),
            "recovered_cash": round2(recovered_cash),
            "items": tail_items
        },
        "c_replace": {
            "title": "二阶 · C类转A类省费置换",
            "count": 0,
            "c_sell_count": 0,
            "items": []
        },
        "core_trades": {
            "title": "三阶 · 核心仓位加减对齐",
            "count": core_items.len(),
            "items": core_items
        },
        "buffer_hold": {
            "title": "免折腾缓冲区（持有不动）",
            "count": hold_items.len(),
            "items": hold_items
        },
        "quota_split_plans": [],
        "cheat_sheet_lines": lines,
        "cheat_sheet_text": lines.join("\n")
    })
}
