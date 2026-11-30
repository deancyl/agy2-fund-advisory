use crate::compact_bundle::CompactLakehouse;
use crate::live_net::{self, LiveFundQuote};
use crate::quant_engine::{evaluate_weights_goal_analysis, round1, round2, round4};
use chrono::{Datelike, FixedOffset, Local, NaiveDate, Timelike, Utc};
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

    fn shadow_path(&self) -> PathBuf {
        self.data_dir.join("shadow_baselines.json")
    }

    fn audit_log_path(&self) -> PathBuf {
        self.data_dir.join("forward_audit_logs.json")
    }

    pub fn freeze_shadow_baseline(&self, ledger_id: &str, baseline_name: &str, total_equity: f64, holdings: &[Value]) -> Value {
        let today = Local::now().format("%Y-%m-%d").to_string();
        let mut all = self.load_shadow_map();
        all.insert(
            ledger_id.to_string(),
            json!({
                "baseline_name": baseline_name,
                "frozen_date": today,
                "frozen_equity": round2(total_equity),
                "holding_count": holdings.len(),
                "frozen_codes": holdings.iter().filter_map(|h| h["fund_code"].as_str().map(|s| s.to_string())).collect::<Vec<_>>()
            }),
        );
        let _ = fs::write(self.shadow_path(), serde_json::to_string_pretty(&all).unwrap_or_default());
        json!({"frozen": true, "baseline_name": baseline_name, "frozen_date": today})
    }

    pub fn load_shadow_map(&self) -> serde_json::Map<String, Value> {
        let raw = fs::read_to_string(self.shadow_path()).unwrap_or_default();
        serde_json::from_str::<Value>(&raw)
            .ok()
            .and_then(|v| v.as_object().cloned())
            .unwrap_or_default()
    }

    pub fn append_forward_audit(&self, entry: Value) {
        let mut logs = self.load_forward_audit();
        logs.insert(0, entry);
        logs.truncate(30);
        let _ = fs::write(self.audit_log_path(), serde_json::to_string_pretty(&logs).unwrap_or_default());
    }

    pub fn load_forward_audit(&self) -> Vec<Value> {
        let raw = fs::read_to_string(self.audit_log_path()).unwrap_or_default();
        serde_json::from_str(&raw).unwrap_or_default()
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
    live_quotes: &HashMap<String, LiveFundQuote>,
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
        let (lh_nav, lh_chg, bucket, asset_class, lh_peak) =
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
                let infer_cls = if h.fund_name.contains("债") || h.fund_name.contains("货币") {
                    "bond"
                } else if h.fund_name.contains("黄金") {
                    "gold"
                } else if h.fund_name.contains("纳斯达克") || h.fund_name.contains("标普") || h.fund_name.contains("恒生") || h.fund_name.contains("QDII") {
                    "global"
                } else {
                    "equity"
                };
                (h.current_nav.max(0.0001), 0.0, "", infer_cls, h.current_nav.max(0.0001))
            };

        // Overlay authentic live EastMoney FundMNFInfo quote (covers ALL 28,000+ funds!)
        let (nav, day_chg_pct, is_official) = if let Some(lq) = live_quotes.get(&h.fund_code) {
            (lq.nav.max(0.0001), lq.chg_pct, lq.is_official_nav)
        } else {
            (lh_nav, lh_chg, true)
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
            "is_official_nav": is_official,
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

pub fn parse_smart_text_holdings(lh: &CompactLakehouse, text: &str, allow_network: bool) -> Vec<Value> {
    let code_re = Regex::new(r"\b(\d{6})\b").unwrap();
    let wan_re = Regex::new(r"(\d+(?:\.\d+)?)\s*万").unwrap();
    let pnl_re = Regex::new(r"(盈利|盈|赚|亏损|亏|浮亏|浮盈)\s*([+-]?\d+(?:,\d{3})*(?:\.\d+)?)").unwrap();
    let num_re = Regex::new(r"(\d+(?:,\d{3})*(?:\.\d+)?)").unwrap();

    struct Draft {
        code: String,
        name: String,
        mv: f64,
        pnl: Option<f64>,
        explicit_cost: Option<f64>,
    }

    let mut drafts: Vec<Draft> = Vec::new();
    let mut seen_codes = std::collections::HashSet::new();

    for line in text.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        // 1. Identify fund code (explicit 6-digit code OR Chinese name match in lakehouse / EastMoney)
        let (code, name_hint, rest_for_nums) = if let Some(cap) = code_re.captures(trimmed) {
            let c = cap[1].to_string();
            let n = lh
                .code_to_idx
                .get(&c)
                .map(|&i| lh.meta.funds[i].name.clone())
                .unwrap_or_else(|| format!("基金 {c}"));
            (c.clone(), n, trimmed.replace(&c, " "))
        } else {
            // Extract Chinese/English fund name prefix before first number
            let name_part: String = trimmed
                .chars()
                .take_while(|ch| !ch.is_ascii_digit() && *ch != '¥' && *ch != '￥')
                .collect::<String>()
                .trim()
                .to_string();
            if name_part.chars().count() < 2 {
                continue;
            }
            if let Some(f) = lh.meta.funds.iter().find(|f| f.name.contains(&name_part)) {
                (f.code.clone(), f.name.clone(), trimmed.replacen(&name_part, " ", 1))
            } else if allow_network {
                let hits = live_net::search_eastmoney_funds(&name_part, 1);
                if let Some(first) = hits.first() {
                    let c = first["code"].as_str().unwrap_or("").to_string();
                    let n = first["name"].as_str().unwrap_or(&name_part).to_string();
                    if c.len() == 6 {
                        (c, n, trimmed.replacen(&name_part, " ", 1))
                    } else {
                        continue;
                    }
                } else {
                    continue;
                }
            } else {
                continue;
            }
        };

        if !seen_codes.insert(code.clone()) {
            continue;
        }

        let mut pnl: Option<f64> = None;
        let mut clean_rest = rest_for_nums.clone();
        if let Some(pc) = pnl_re.captures(&rest_for_nums) {
            let tag = &pc[1];
            if let Ok(v) = pc[2].replace(',', "").parse::<f64>() {
                let signed = if tag.contains('亏') { -v.abs() } else { v.abs() };
                pnl = Some(signed);
            }
            clean_rest = pnl_re.replace(&rest_for_nums, " ").to_string();
        }

        let mv = if let Some(wc) = wan_re.captures(&clean_rest) {
            wc[1].parse::<f64>().unwrap_or(1.0) * 10000.0
        } else {
            num_re
                .captures_iter(&clean_rest)
                .filter_map(|m| m[1].replace(',', "").parse::<f64>().ok())
                .find(|&v| v > 0.0)
                .unwrap_or(1000.0)
        };

        let nums: Vec<f64> = num_re
            .captures_iter(&clean_rest)
            .filter_map(|m| m[1].replace(',', "").parse::<f64>().ok())
            .filter(|v| *v > 0.0)
            .collect();
        let explicit_cost = nums.get(1).copied().filter(|&v| v > 0.1 && v < 20.0);

        drafts.push(Draft {
            code,
            name: name_hint,
            mv,
            pnl,
            explicit_cost,
        });
    }

    // Batch fetch live quotes for all parsed codes so non-lakehouse funds get real NAV & official name!
    let live_map = if allow_network && !drafts.is_empty() {
        let codes: Vec<String> = drafts.iter().map(|d| d.code.clone()).collect();
        live_net::fetch_batch_fund_quotes(&codes)
    } else {
        HashMap::new()
    };

    drafts
        .into_iter()
        .map(|d| {
            let (name, latest_nav) = if let Some(lq) = live_map.get(&d.code) {
                (lq.name.clone(), lq.nav)
            } else if let Some(&idx) = lh.code_to_idx.get(&d.code) {
                (lh.meta.funds[idx].name.clone(), lh.latest_nav_and_chg(idx).0)
            } else {
                (d.name, 1.0)
            };
            let shares = round4(d.mv / latest_nav.max(0.0001));
            let cost_price = if let Some(p) = d.pnl {
                let cost_basis = (d.mv - p).max(1.0);
                round4(cost_basis / shares.max(0.0001))
            } else {
                round4(d.explicit_cost.unwrap_or(latest_nav))
            };
            json!({
                "fund_code": d.code,
                "fund_name": name,
                "market_value": round2(d.mv),
                "shares": shares,
                "cost_price": cost_price,
                "current_nav": round4(latest_nav)
            })
        })
        .collect()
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
    lh: &CompactLakehouse,
    ledger: &LedgerRecord,
    holding_items: &[Value],
    blueprint: &Value,
    total_equity: f64,
    target_source: &str,
    target_return_pct: f64,
    horizon_months: usize,
) -> Value {
    let mut tail_items = Vec::new();
    let mut c_replace_items = Vec::new();
    let mut core_items = Vec::new();
    let mut hold_items = Vec::new();
    let mut quota_splits = Vec::new();
    let mut recovered_cash = 0.0_f64;

    let mut target_map: HashMap<String, (String, f64, f64)> = HashMap::new();
    let mut after_weights: Vec<(String, f64)> = Vec::new();
    if let Some(arr) = blueprint["items"].as_array() {
        for it in arr {
            let c = it["fund_code"].as_str().unwrap_or("").to_string();
            let n = it["fund_name"].as_str().unwrap_or(&c).to_string();
            let wp = it["weight_pct"].as_f64().unwrap_or(0.0);
            let lim = it["daily_limit"].as_f64().unwrap_or(1e10);
            after_weights.push((c.clone(), wp));
            target_map.insert(c, (n, wp, lim));
        }
    }

    let mut cur_map: HashMap<String, (String, f64, f64, i64, String)> = HashMap::new();
    let mut before_weights: Vec<(String, f64)> = Vec::new();
    for h in holding_items {
        let c = h["fund_code"].as_str().unwrap_or("").to_string();
        let n = h["fund_name"].as_str().unwrap_or(&c).to_string();
        let mv = h["market_value"].as_f64().unwrap_or(0.0);
        let wp = h["weight_pct"].as_f64().unwrap_or(0.0);
        let days = h["holding_days"].as_i64().unwrap_or(30);
        let sc = h["share_class"].as_str().unwrap_or("A").to_string();
        before_weights.push((c.clone(), wp));
        cur_map.insert(c, (n, mv, wp, days, sc));
    }

    let push_quota_split = |splits: &mut Vec<Value>, code: &str, name: &str, amt: f64, lim: f64| {
        if lim > 0.0 && lim < 1e7 && amt > lim {
            let days = (amt / lim).ceil() as usize;
            let mut sched = Vec::new();
            let mut rem = amt;
            let today = Local::now().date_naive();
            for d in 0..days.min(10) {
                let slice = rem.min(lim);
                rem -= slice;
                sched.push(json!({
                    "day_index": d + 1,
                    "date": (today + chrono::Duration::days(d as i64)).format("%Y-%m-%d").to_string(),
                    "amount": round2(slice)
                }));
            }
            splits.push(json!({
                "fund_code": code,
                "fund_name": name,
                "needs_split": true,
                "total_amount": round2(amt),
                "days_needed": days,
                "daily_limit": round2(lim),
                "schedule": sched,
                "settlement": {
                    "t_plus": "T+1",
                    "description": format!("触发单日限购 ¥{:.0}，建议拆分为 {} 个交易日分批申购", lim, days)
                }
            }));
        }
    };

    // Tail sweep (< 200 RMB & >= 7d) + C->A zero-fee replacement (>= 30d) + core trades
    for (code, (name, mv, cur_w, days, sc)) in &cur_map {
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
        if sc == "C" && *days >= 30 && *mv >= 500.0 {
            c_replace_items.push(json!({
                "fund_code": code,
                "fund_name": name,
                "action": "🔄 C转A零费率置换",
                "diff_amount": round2(-mv),
                "amount": round2(*mv),
                "current_weight": cur_w,
                "target_weight": cur_w,
                "reason": format!("已持有 {} 天（满 30 天 C 类 0 赎回费），长期持有转同标的 A 类可省约 0.30%~0.40%/年销售服务费", days),
                "fee_note": "C 类满 30 天免赎回费"
            }));
        }

        let (tgt_w, lim) = target_map
            .get(code)
            .map(|x| (x.1, x.2))
            .unwrap_or((*cur_w, 1e10));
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
            push_quota_split(&mut quota_splits, code, name, diff_amt, lim);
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
        for (code, (name, tgt_w, lim)) in &target_map {
            if !cur_map.contains_key(code) {
                let buy_amt = round2(total_equity * tgt_w / 100.0);
                if buy_amt >= 200.0 {
                    push_quota_split(&mut quota_splits, code, name, buy_amt, *lim);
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

    // Real Before vs After Goal Comparison (on lakehouse NAV matrix)
    let tier_str = blueprint["risk_level"].as_str().unwrap_or("C3");
    let model_str = blueprint["model"].as_str().unwrap_or("all_weather");
    let goal_comparison = match (
        evaluate_weights_goal_analysis(lh, &before_weights, target_return_pct, horizon_months, tier_str, model_str),
        evaluate_weights_goal_analysis(lh, &after_weights, target_return_pct, horizon_months, tier_str, model_str),
    ) {
        (Some(before_g), Some(after_g)) => {
            let hit_delta = round1(
                after_g["historical_hit_rate_pct"].as_f64().unwrap_or(0.0)
                    - before_g["historical_hit_rate_pct"].as_f64().unwrap_or(0.0),
            );
            let p05_delta = round1(
                after_g["p05_worst_return_pct"].as_f64().unwrap_or(0.0)
                    - before_g["p05_worst_return_pct"].as_f64().unwrap_or(0.0),
            );
            Some(json!({
                "target_return_pct": target_return_pct,
                "horizon_months": horizon_months,
                "tier": tier_str,
                "before": before_g,
                "after": after_g,
                "hit_rate_delta_pct": hit_delta,
                "worst_return_delta_pct": p05_delta
            }))
        }
        _ => None,
    };

    let mut lines = vec![format!("【AGY2 调仓清单｜账本：{}】", ledger.name)];
    for it in tail_items.iter().chain(c_replace_items.iter()).chain(core_items.iter()) {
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
        "target_summary": "Rust 量化引擎三阶调仓与目标对齐",
        "plan_mode": "balanced",
        "is_empty": ledger.holdings.is_empty() && ledger.available_cash <= 0.0,
        "goal_comparison": goal_comparison,
        "tail_sweep": {
            "title": "一阶 · 碎片尾仓清扫",
            "count": tail_items.len(),
            "recovered_cash": round2(recovered_cash),
            "items": tail_items
        },
        "c_replace": {
            "title": "二阶 · C类转A类省费置换",
            "count": c_replace_items.len(),
            "c_sell_count": c_replace_items.len(),
            "items": c_replace_items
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
        "quota_split_plans": quota_splits,
        "cheat_sheet_lines": lines,
        "cheat_sheet_text": lines.join("\n")
    })
}

/// Dynamic holding-based stress test (0 hardcoded impact numbers — reacts 100% to actual weights & asset mix)
pub fn compute_dynamic_stress_test(holding_items: &[Value], available_cash: f64, total_equity: f64) -> Value {
    let mut eq_w = 0.0_f64;
    let mut tech_w = 0.0_f64;
    let mut bond_w = 0.0_f64;
    let mut gold_w = 0.0_f64;
    let mut global_w = 0.0_f64;

    if total_equity > 0.0 {
        for h in holding_items {
            let w = h["weight_pct"].as_f64().unwrap_or(0.0) / 100.0;
            let cls = h["asset_class"].as_str().unwrap_or("equity");
            let name = h["fund_name"].as_str().unwrap_or("");
            match cls {
                "bond" => bond_w += w,
                "gold" => gold_w += w,
                "global" => global_w += w,
                _ => {
                    if name.contains("科创") || name.contains("芯片") || name.contains("科技") || name.contains("创业板") {
                        tech_w += w;
                    } else {
                        eq_w += w;
                    }
                }
            }
        }
    }
    let cash_w = if total_equity > 0.0 {
        (available_cash / total_equity).clamp(0.0, 1.0)
    } else {
        1.0
    };

    // Asset-class stress shocks derived from historical shock vectors (A-share, Tech, Bond, Gold, Global, Cash)
    let shock = |a: f64, t: f64, b: f64, g: f64, gl: f64| -> (f64, f64) {
        let pct = round2(eq_w * a + tech_w * t + bond_w * b + gold_w * g + global_w * gl + cash_w * 0.0);
        let rmb = round2(total_equity * pct / 100.0);
        (pct, rmb)
    };

    let (p1, r1) = shock(-5.0, -7.5, 0.25, 1.2, -2.5);
    let (p2, r2) = shock(-22.0, -34.0, 2.8, 6.5, -18.0);
    let (p3, r3) = shock(-2.5, -4.5, -1.8, -3.0, -8.5);
    let (p4, r4) = shock(-12.0, -16.0, 1.2, 8.0, -10.0);

    json!({
        "status": "ok",
        "exposure_weights_pct": {
            "equity_broad": round1(eq_w * 100.0),
            "equity_tech": round1(tech_w * 100.0),
            "bond": round1(bond_w * 100.0),
            "gold": round1(gold_w * 100.0),
            "global": round1(global_w * 100.0),
            "cash": round1(cash_w * 100.0)
        },
        "scenarios": [
            {"name": "A股单日急跌 -5% 流动性冲击", "est_impact_pct": p1, "est_impact_rmb": r1},
            {"name": "2022 级别股债双熊/估值收缩压力", "est_impact_pct": p2, "est_impact_rmb": r2},
            {"name": "海外美债飙升与跨境回撤冲击", "est_impact_pct": p3, "est_impact_rmb": r3},
            {"name": "地缘避险升温（股跌金涨债稳）", "est_impact_pct": p4, "est_impact_rmb": r4}
        ]
    })
}

// =========================================================================
// Direction 1: 60-Day Intraday vs Official NAV Calibration & Attribution (Rust)
// =========================================================================

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ValDayPair {
    #[serde(default)]
    pub est_chg_pct: Option<f64>,
    #[serde(default)]
    pub official_chg_pct: Option<f64>,
    #[serde(default)]
    pub est_captured_at: Option<String>,
}

fn beijing_now() -> chrono::DateTime<FixedOffset> {
    let tz = FixedOffset::east_opt(8 * 3600).unwrap();
    Utc::now().with_timezone(&tz)
}

fn is_hhmm_in_capture_window(hh: u32, mm: u32) -> bool {
    let mins = hh * 60 + mm;
    (14 * 60 + 45..=15 * 60).contains(&mins)
}

fn captured_at_in_window(ts: Option<&str>) -> bool {
    let Some(s) = ts else { return false };
    let s = s.trim();
    if s.len() < 16 {
        return false;
    }
    let time_part = &s[11..16];
    let mut parts = time_part.split(':');
    let (Some(h_s), Some(m_s)) = (parts.next(), parts.next()) else {
        return false;
    };
    if let (Ok(h), Ok(m)) = (h_s.parse::<u32>(), m_s.parse::<u32>()) {
        is_hhmm_in_capture_window(h, m)
    } else {
        false
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ValFundLedger {
    #[serde(default)]
    pub fund_name: String,
    #[serde(default)]
    pub days: HashMap<String, ValDayPair>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ValErrorBook {
    #[serde(default = "default_one_u32")]
    pub version: u32,
    #[serde(default)]
    pub funds: HashMap<String, ValFundLedger>,
}

fn default_one_u32() -> u32 {
    1
}

impl LocalLedgerStore {
    fn valuation_error_path(&self) -> PathBuf {
        self.data_dir.join("valuation_error_ledger.json")
    }

    pub fn load_valuation_error_book(&self) -> ValErrorBook {
        let raw = fs::read_to_string(self.valuation_error_path()).unwrap_or_default();
        serde_json::from_str(&raw).unwrap_or_default()
    }

    pub fn save_valuation_error_book(&self, book: &ValErrorBook) {
        if let Ok(body) = serde_json::to_string_pretty(book) {
            let tmp = self.valuation_error_path().with_extension("json.tmp");
            if fs::write(&tmp, body).is_ok() {
                let _ = fs::rename(&tmp, self.valuation_error_path());
            }
        }
    }

    pub fn ingest_valuation_quotes(&self, quotes: &HashMap<String, LiveFundQuote>) {
        let now_bj = beijing_now();
        self.ingest_valuation_quotes_at(quotes, now_bj);
    }

    pub fn ingest_valuation_quotes_at(
        &self,
        quotes: &HashMap<String, LiveFundQuote>,
        now_bj: chrono::DateTime<FixedOffset>,
    ) {
        if quotes.is_empty() {
            return;
        }
        let mut book = self.load_valuation_error_book();
        let today = now_bj.format("%Y-%m-%d").to_string();
        let cap_ts = now_bj.format("%Y-%m-%d %H:%M:%S").to_string();
        let in_win = is_hhmm_in_capture_window(now_bj.hour(), now_bj.minute());
        let mut touched = false;
        for (code, q) in quotes {
            let dt = if q.nav_date.len() >= 10 {
                q.nav_date[..10].to_string()
            } else {
                today.clone()
            };
            let entry = book.funds.entry(code.clone()).or_insert_with(|| ValFundLedger {
                fund_name: q.name.clone(),
                days: HashMap::new(),
            });
            if !q.name.is_empty() {
                entry.fund_name = q.name.clone();
            }
            let day = entry.days.entry(dt.clone()).or_default();
            if q.is_official_nav {
                day.official_chg_pct = Some(round4(q.chg_pct));
                touched = true;
            } else if in_win && dt == today {
                day.est_chg_pct = Some(round4(q.chg_pct));
                day.est_captured_at = Some(cap_ts.clone());
                touched = true;
            }
            if entry.days.len() > 60 {
                let mut ks: Vec<String> = entry.days.keys().cloned().collect();
                ks.sort();
                let drop_n = ks.len().saturating_sub(60);
                for k in ks.into_iter().take(drop_n) {
                    entry.days.remove(&k);
                }
            }
        }
        if touched {
            self.save_valuation_error_book(&book);
        }
    }

    pub fn evaluate_fund_val_health(
        book: &ValErrorBook,
        code: &str,
        fund_name: &str,
        cur_est: Option<f64>,
        is_official_nav: bool,
    ) -> Value {
        let mut paired_all: Vec<(String, f64, f64)> = Vec::new();
        if let Some(fe) = book.funds.get(code) {
            let mut ks: Vec<&String> = fe.days.keys().collect();
            ks.sort();
            for k in ks {
                if let Some(d) = fe.days.get(k) {
                    if let (Some(e), Some(o)) = (d.est_chg_pct, d.official_chg_pct) {
                        if captured_at_in_window(d.est_captured_at.as_deref()) {
                            paired_all.push((k.clone(), e, o));
                        }
                    }
                }
            }
        }
        let start = paired_all.len().saturating_sub(20);
        let window_slice = &paired_all[start..];

        // MAD outlier filtering when sufficient samples exist
        let recent: Vec<(String, f64, f64)> = if window_slice.len() >= 5 {
            let mut errs: Vec<f64> = window_slice.iter().map(|x| x.2 - x.1).collect();
            errs.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
            let med = errs[errs.len() / 2];
            let mut abs_devs: Vec<f64> = errs.iter().map(|x| (x - med).abs()).collect();
            abs_devs.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
            let mad = abs_devs[abs_devs.len() / 2];
            let thresh = 3.0 * 1.4826 * mad;
            if mad > 1e-6 {
                window_slice
                    .iter()
                    .filter(|x| ((x.2 - x.1) - med).abs() <= thresh)
                    .cloned()
                    .collect()
            } else {
                window_slice.to_vec()
            }
        } else {
            window_slice.to_vec()
        };

        let n = recent.len();
        if n < 3 {
            return json!({
                "fund_code": code,
                "fund_name": fund_name,
                "sample_days": n,
                "mae_pct": Value::Null,
                "rmse_pct": Value::Null,
                "mean_bias_pct": 0.0,
                "scale_factor": 1.0,
                "corr": Value::Null,
                "stars": 4,
                "trust_level": "collecting",
                "attribution_code": "COLLECTING",
                "attribution_label": format!("误差采样中 ({n}/10日，仅采集 14:45–15:00 快照)"),
                "self_repair_applied": false,
                "calibrated_chg_pct": cur_est.map(round2),
                "action_advice": "系统正在自动累计 14:45–15:00 盘中估值与盘后官方净值配对样本，满 10 个交易日后开启动态自校准。",
                "recent_pairs": recent.iter().rev().take(5).rev().map(|(d, e, o)| json!({
                    "date": d, "est_chg_pct": round4(*e), "official_chg_pct": round4(*o),
                    "err_pct": round4(*o - *e), "abs_err_pct": round4((*o - *e).abs())
                })).collect::<Vec<_>>()
            });
        }

        let nf = n as f64;
        let mean_e = recent.iter().map(|x| x.1).sum::<f64>() / nf;
        let mean_o = recent.iter().map(|x| x.2).sum::<f64>() / nf;
        let mae = recent.iter().map(|x| (x.2 - x.1).abs()).sum::<f64>() / nf;
        let rmse = (recent.iter().map(|x| (x.2 - x.1).powi(2)).sum::<f64>() / nf).sqrt();
        let mut sorted_errs: Vec<f64> = recent.iter().map(|x| x.2 - x.1).collect();
        sorted_errs.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        let mean_bias = if sorted_errs.len() % 2 == 1 {
            sorted_errs[sorted_errs.len() / 2]
        } else {
            let m = sorted_errs.len() / 2;
            0.5 * (sorted_errs[m - 1] + sorted_errs[m])
        };

        let var_e = recent.iter().map(|x| (x.1 - mean_e).powi(2)).sum::<f64>() / nf;
        let var_o = recent.iter().map(|x| (x.2 - mean_o).powi(2)).sum::<f64>() / nf;
        let (scale_factor, corr) = if var_e > 1e-6 {
            let cov = recent
                .iter()
                .map(|x| (x.1 - mean_e) * (x.2 - mean_o))
                .sum::<f64>()
                / nf;
            let c = if var_o > 1e-6 {
                (cov / (var_e * var_o).sqrt()).clamp(-1.0, 1.0)
            } else {
                1.0
            };
            (cov / var_e, c)
        } else {
            (1.0, 1.0)
        };
        let scale_clamped = scale_factor.clamp(0.65, 1.25);
        let bias_clamped = mean_bias.clamp(-0.35, 0.35);

        let fn_up = fund_name.to_uppercase();
        let is_qdii = ["QDII", "纳斯达克", "纳指", "标普", "美股", "全球", "恒生", "港股"]
            .iter()
            .any(|k| fn_up.contains(k));

        let (attr_code, attr_label, stars, trust, advice) = if mae <= 0.20 {
            ("HIGH_ACCURACY", format!("高可信 · 均差±{mae:.2}%"), 5, "high", "历史盘中估值与盘后官方净值高度一致，14:30 申赎决策可直接信赖。")
        } else if is_qdii && mae > 0.40 {
            let st = if mae <= 0.80 { 3 } else { 2 };
            let tr = if mae <= 0.80 { "medium" } else { "low" };
            ("QDII_FX_LAG", format!("海外时差/汇率错配 · ±{mae:.2}%"), st, tr, "海外 QDII 受隔夜外盘与离岸汇率折算影响较大，建议分批定投为主。")
        } else if corr >= 0.82 && (scale_factor - 1.0).abs() >= 0.12 {
            let st = if mae <= 0.40 { 4 } else { 3 };
            ("POSITION_DRIFT", format!("仓位/Beta漂移 · 系数{scale_factor:.2}"), st, "medium", "基金实际仓位与估算基准存在比例差异，系统已自动应用动态仓位系数纠偏。")
        } else if corr < 0.72 && mae > 0.35 {
            ("STYLE_DRIFT", format!("风格漂移/重仓失效 · ±{mae:.2}%"), 2, "low", "近 20 日估值与官方净值相关性偏低，疑似大幅调仓，14:30 操作慎用盘中估值。")
        } else if mean_bias.abs() >= 0.15 {
            ("SYSTEMATIC_BIAS", format!("系统偏置 {mean_bias:+.2}%"), 4, "medium", "估值存在稳定单向偏置，系统已启用去偏置校准。")
        } else {
            let st = if mae <= 0.35 { 4 } else { 3 };
            ("NORMAL_NOISE", format!("常规波动 · 均差±{mae:.2}%"), st, "medium", "盘中估值误差处于正常波动范围，可作为 14:30 仓位管理参考。")
        };

        let can_repair = !is_official_nav
            && n >= 10
            && corr >= 0.72
            && (attr_code == "POSITION_DRIFT" || attr_code == "SYSTEMATIC_BIAS" || mae > 0.20);
        let calibrated = cur_est.map(|e| {
            if can_repair {
                round2(e * scale_clamped + bias_clamped)
            } else {
                round2(e)
            }
        });

        json!({
            "fund_code": code,
            "fund_name": fund_name,
            "sample_days": n,
            "mae_pct": (mae * 1000.0).round() / 1000.0,
            "rmse_pct": (rmse * 1000.0).round() / 1000.0,
            "mean_bias_pct": (mean_bias * 1000.0).round() / 1000.0,
            "scale_factor": (scale_clamped * 1000.0).round() / 1000.0,
            "corr": (corr * 1000.0).round() / 1000.0,
            "stars": stars,
            "trust_level": trust,
            "attribution_code": attr_code,
            "attribution_label": attr_label,
            "self_repair_applied": can_repair,
            "calibrated_chg_pct": calibrated,
            "action_advice": advice,
            "recent_pairs": recent.iter().rev().take(5).rev().map(|(d, e, o)| json!({
                "date": d, "est_chg_pct": round4(*e), "official_chg_pct": round4(*o),
                "err_pct": round4(*o - *e), "abs_err_pct": round4((*o - *e).abs())
            })).collect::<Vec<_>>()
        })
    }

    pub fn summarize_valuation_calibration(
        &self,
        ledger: &LedgerRecord,
        quotes: &HashMap<String, LiveFundQuote>,
    ) -> Value {
        let book = self.load_valuation_error_book();
        let mut items: Vec<Value> = Vec::new();
        let mut maes: Vec<f64> = Vec::new();
        let mut repaired = 0usize;
        let mut drift_alerts: Vec<Value> = Vec::new();

        for (code, h) in &ledger.holdings {
            let q = quotes.get(code);
            let cur_est = q.map(|x| x.chg_pct);
            let is_off = q.map(|x| x.is_official_nav).unwrap_or(false);
            let diag = Self::evaluate_fund_val_health(&book, code, &h.fund_name, cur_est, is_off);
            if let Some(m) = diag["mae_pct"].as_f64() {
                maes.push(m);
            }
            if diag["self_repair_applied"].as_bool().unwrap_or(false) {
                repaired += 1;
            }
            let ac = diag["attribution_code"].as_str().unwrap_or("");
            if matches!(ac, "STYLE_DRIFT" | "POSITION_DRIFT" | "QDII_FX_LAG") {
                drift_alerts.push(json!({
                    "fund_code": code,
                    "fund_name": h.fund_name,
                    "attribution_code": ac,
                    "attribution_label": diag["attribution_label"],
                    "mae_pct": diag["mae_pct"],
                    "advice": diag["action_advice"]
                }));
            }
            items.push(diag);
        }
        let avg_mae = if maes.is_empty() {
            Value::Null
        } else {
            json!(((maes.iter().sum::<f64>() / maes.len() as f64) * 1000.0).round() / 1000.0)
        };
        json!({
            "ledger_id": ledger.id,
            "total_funds": items.len(),
            "calibrated_funds": maes.len(),
            "self_repaired_count": repaired,
            "portfolio_avg_mae_pct": avg_mae,
            "drift_alert_count": drift_alerts.len(),
            "drift_alerts": drift_alerts,
            "items": items
        })
    }
}

// =========================================================================
// Direction 2: Local Structured Event Risk Sentry (Rust)
// =========================================================================

pub fn evaluate_structured_events_local(lh: &CompactLakehouse, ledger: &LedgerRecord) -> Value {
    let mut alerts: Vec<Value> = Vec::new();
    let mut holdings_quality: Vec<Value> = Vec::new();

    for (code, h) in &ledger.holdings {
        let nav = if h.current_nav > 0.0 { h.current_nav } else { 1.0 };
        let mv = round2(h.shares * nav);
        if mv < 200.0 {
            continue;
        }
        let fm = lh.code_to_idx.get(code).and_then(|&i| lh.meta.funds.get(i));
        let scale = fm.and_then(|m| m.real_scale_yi);
        let fee = fm.map(|m| m.est_total_operating_fee);
        let dlim = fm.map(|m| m.daily_limit_amount);
        let pstat = fm.map(|m| m.purchase_status.as_str()).unwrap_or("");
        let mut badges: Vec<&str> = Vec::new();

        if let Some(sc) = scale {
            if sc > 0.0 && sc < 0.5 {
                alerts.push(json!({
                    "fund_code": code,
                    "fund_name": h.fund_name,
                    "event_type": "MINI_FUND_LIQUIDATION_RISK",
                    "severity": "high",
                    "title": format!("清盘预警 · 规模仅 {sc:.2} 亿"),
                    "detail": "基金规模低于 0.5 亿元清盘红线，存在清盘或转型风险，建议切换至百亿宽基或主流标的。"
                }));
                badges.push("清盘红线");
            } else if sc > 0.0 && sc < 1.0 {
                alerts.push(json!({
                    "fund_code": code,
                    "fund_name": h.fund_name,
                    "event_type": "SMALL_SCALE_CAUTION",
                    "severity": "medium",
                    "title": format!("迷你基关注 · 规模 {sc:.2} 亿"),
                    "detail": "规模偏小（<1亿元），大额申赎易造成净值波动，建议控制单基仓位。"
                }));
                badges.push("迷你基");
            }
        }
        if pstat.contains("暂停") || pstat.contains("封闭") {
            alerts.push(json!({
                "fund_code": code,
                "fund_name": h.fund_name,
                "event_type": "PURCHASE_SUSPENDED",
                "severity": "medium",
                "title": format!("申购受限 · {pstat}"),
                "detail": "当前暂停申购或处于封闭期，定投补仓需提前准备替代标的。"
            }));
            badges.push("暂停申购");
        } else if let Some(dl) = dlim {
            if dl <= 1000.0 {
                alerts.push(json!({
                    "fund_code": code,
                    "fund_name": h.fund_name,
                    "event_type": "DAILY_QUOTA_SHOCK",
                    "severity": "medium",
                    "title": format!("严格限购 · 单日上限 ¥{dl:.0}"),
                    "detail": "单日申购限额极低，大额调仓需拆单多日或启用同指数平替标的。"
                }));
                badges.push("严限购");
            }
        }
        if let Some(f) = fee {
            if f >= 1.70 {
                alerts.push(json!({
                    "fund_code": code,
                    "fund_name": h.fund_name,
                    "event_type": "HIGH_FEE_DRAG",
                    "severity": "low",
                    "title": format!("高费率提示 · 综合运作费 {f:.2}%/年"),
                    "detail": "长期复利损耗明显，若无稳定超额建议考虑低费指数替代。"
                }));
                badges.push("高费率");
            }
        }
        holdings_quality.push(json!({
            "fund_code": code,
            "fund_name": h.fund_name,
            "market_value": mv,
            "scale_yi": scale,
            "est_total_operating_fee": fee,
            "risk_badges": badges
        }));
    }

    let high_cnt = alerts
        .iter()
        .filter(|a| a["severity"].as_str() == Some("high"))
        .count();
    json!({
        "inspected_holdings": holdings_quality.len(),
        "alert_count": alerts.len(),
        "high_risk_count": high_cnt,
        "overlap_pairs": [],
        "alerts": alerts,
        "holdings_quality": holdings_quality
    })
}

// =========================================================================
// Direction 3: Exact 3-Way Return Attribution (β + α + Timing == Total)
// =========================================================================

pub fn compute_three_way_attribution_local(
    lh: &CompactLakehouse,
    ledger: &LedgerRecord,
    live_q: &HashMap<String, LiveFundQuote>,
) -> Value {
    if ledger.holdings.is_empty() {
        return json!({
            "has_holdings": false,
            "total_cost": 0.0,
            "total_market_value": 0.0,
            "total_return_pct": 0.0,
            "market_beta_pct": 0.0,
            "selection_alpha_pct": 0.0,
            "timing_discipline_pct": 0.0,
            "identity_residual_pct": 0.0,
            "verdict": "当前账本暂无持仓，导入实盘持仓后即可自动拆解收益来源。",
            "fund_breakdown": []
        });
    }

    // Helper: compute trailing window return from lakehouse fund column
    let fund_window_ret = |code: &str, days: i64| -> Option<f64> {
        let &col = lh.code_to_idx.get(code)?;
        let n_dates = lh.meta.n_dates;
        let n_funds = lh.meta.n_funds;
        if n_dates < 2 {
            return None;
        }
        let mut last_idx: Option<usize> = None;
        for t in (0..n_dates).rev() {
            let v = lh.nav_f32[t * n_funds + col];
            if v.is_finite() && v > 0.0 {
                last_idx = Some(t);
                break;
            }
        }
        let t1 = last_idx?;
        let lb = ((days.clamp(1, 750) as f64) * 0.68).round().max(1.0) as usize;
        let mut t0 = t1.saturating_sub(lb);
        while t0 < t1 {
            let v0 = lh.nav_f32[t0 * n_funds + col];
            if v0.is_finite() && v0 > 0.0 {
                let v1 = lh.nav_f32[t1 * n_funds + col];
                return Some(((v1 as f64) / (v0 as f64) - 1.0) * 100.0);
            }
            t0 += 1;
        }
        None
    };

    // Representative lakehouse proxy codes per asset class for beta estimation
    let find_proxy = |bucket: &str| -> Option<String> {
        lh.meta
            .funds
            .iter()
            .find(|f| f.bucket_10 == bucket)
            .map(|f| f.code.clone())
    };
    let p_broad = find_proxy("broad_index");
    let p_div = find_proxy("dividend_value");
    let p_gold = find_proxy("commodity_gold");
    let p_qdii = find_proxy("overseas_qdii");
    let p_bond = find_proxy("pure_bond").or_else(|| find_proxy("short_bond"));

    let mut total_cost = 0.0_f64;
    let mut total_mv = 0.0_f64;
    let mut w_beta = 0.0_f64;
    let mut w_alpha = 0.0_f64;
    let mut breakdown: Vec<Value> = Vec::new();

    for (code, h) in &ledger.holdings {
        let nav = live_q
            .get(code)
            .map(|q| q.nav)
            .filter(|v| *v > 0.0)
            .unwrap_or(h.current_nav.max(0.0001));
        let mv = h.shares * nav;
        let cb = h.shares * h.cost_price;
        if cb <= 0.0 {
            continue;
        }
        total_cost += cb;
        total_mv += mv;
        let actual_ret = (mv / cb - 1.0) * 100.0;

        let proxy_code = if h.fund_name.contains("黄金") {
            p_gold.as_deref()
        } else if h.fund_name.contains("纳斯达克") || h.fund_name.contains("纳指") || h.fund_name.contains("标普") || h.fund_name.contains("QDII") {
            p_qdii.as_deref()
        } else if h.fund_name.contains("债") {
            p_bond.as_deref()
        } else if h.fund_name.contains("红利") || h.fund_name.contains("低波") {
            p_div.as_deref()
        } else {
            p_broad.as_deref()
        };
        let beta_pct = proxy_code
            .and_then(|pc| fund_window_ret(pc, h.holding_days))
            .unwrap_or_else(|| {
                if h.fund_name.contains("债") {
                    3.2 * (h.holding_days.clamp(1, 750) as f64 / 252.0)
                } else {
                    0.0
                }
            });
        let (alpha_pct, timing_pct) = if let Some(bh) = fund_window_ret(code, h.holding_days) {
            (bh - beta_pct, actual_ret - bh)
        } else {
            (actual_ret - beta_pct, 0.0)
        };
        w_beta += cb * beta_pct;
        w_alpha += cb * alpha_pct;
        breakdown.push(json!({
            "fund_code": code,
            "fund_name": h.fund_name,
            "holding_days": h.holding_days,
            "cost_basis": round2(cb),
            "market_value": round2(mv),
            "total_return_pct": round2(actual_ret),
            "market_beta_pct": round2(beta_pct),
            "selection_alpha_pct": round2(alpha_pct),
            "timing_discipline_pct": round2(timing_pct)
        }));
    }

    let (tot_ret, p_beta, p_alpha) = if total_cost > 0.0 {
        (
            round2((total_mv / total_cost - 1.0) * 100.0),
            round2(w_beta / total_cost),
            round2(w_alpha / total_cost),
        )
    } else {
        (0.0, 0.0, 0.0)
    };
    let p_timing = round2(tot_ret - p_beta - p_alpha);
    let residual = round4((p_beta + p_alpha + p_timing) - tot_ret);

    let verdict = if p_alpha > 0.5 && p_timing >= -0.3 {
        format!("选基超额 (+{p_alpha:.2}%) 与交易纪律 ({p_timing:+.2}%) 均为正贡献，超越对应市场基准。")
    } else if p_timing < -1.0 {
        format!("择时/加减仓损耗 ({p_timing:+.2}%) 拖累了总收益，建议减少情绪化追涨杀跌，严守分批调仓纪律。")
    } else if p_alpha < -1.0 {
        format!("所选基金整体跑输对应资产基准 ({p_alpha:+.2}%)，建议对照量化实验室替换低性价比标的。")
    } else {
        format!("组合收益主要由市场 Beta ({p_beta:+.2}%) 驱动，选基 Alpha ({p_alpha:+.2}%) 与纪律 ({p_timing:+.2}%) 保持平稳。")
    };

    json!({
        "has_holdings": true,
        "total_cost": round2(total_cost),
        "total_market_value": round2(total_mv),
        "total_return_pct": tot_ret,
        "market_beta_pct": p_beta,
        "selection_alpha_pct": p_alpha,
        "timing_discipline_pct": p_timing,
        "identity_residual_pct": residual,
        "verdict": verdict,
        "fund_breakdown": breakdown
    })
}
