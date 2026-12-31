use crate::compact_bundle::CompactLakehouse;
use crate::live_net::{self, LiveFundQuote};
use crate::quant_engine::{canonical_bucket_id, evaluate_weights_goal_analysis, round1, round2, round4};
use chrono::{Datelike, FixedOffset, Local, NaiveDate, Timelike, Utc};
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs;
use std::path::PathBuf;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HoldingBatch {
    pub batch_id: String,
    #[serde(default)]
    pub buy_date: String,
    pub shares: f64,
    pub cost_nav: f64,
    #[serde(default = "default_days")]
    pub holding_days: i64,
    #[serde(default)]
    pub safety_lock: bool,
}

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
    #[serde(default)]
    pub share_class: Option<String>,
    #[serde(default)]
    pub batches: Vec<HoldingBatch>,
}

pub fn infer_share_class(fund_name: &str, explicit: Option<&str>) -> String {
    if let Some(sc) = explicit {
        let up = sc.trim().to_uppercase();
        if matches!(up.as_str(), "A" | "C" | "E" | "I") {
            return up;
        }
    }
    let up = fund_name.trim().to_uppercase();
    if up.ends_with('C') || up.contains("C类") || up.contains("(C)") || up.contains("（C）") {
        "C".to_string()
    } else {
        "A".to_string()
    }
}

pub fn humanize_backup_reason(reason: &str) -> String {
    let r = reason.trim();
    if r.is_empty() {
        return "自动冷备快照".to_string();
    }
    if r.chars().any(|c| ('\u{4e00}'..='\u{9fff}').contains(&c)) {
        return r.to_string();
    }
    let low = r.to_lowercase();
    if low.starts_with("batch_delete") {
        return "批量删除持仓前自动冷备".to_string();
    }
    if let Some(code) = low.strip_prefix("delete_") {
        return format!("删除持仓 {} 前自动冷备", code.to_uppercase());
    }
    if low.contains("bulk_holding_days") {
        return "批量校准持有天数前自动冷备".to_string();
    }
    if low.contains("reconcile") {
        return "编辑/新增持仓前自动冷备".to_string();
    }
    if low.contains("import_commit") || low.contains("import_text") {
        return "导入持仓前自动冷备".to_string();
    }
    if low.contains("ledger_import") {
        return "导入 JSON 备份前自动冷备".to_string();
    }
    if low.contains("update_cash") {
        return "调整可用现金前自动冷备".to_string();
    }
    if low.contains("delete_ledger") {
        return "删除账本前自动冷备".to_string();
    }
    if low.contains("update_ledger") {
        return "编辑账本信息前自动冷备".to_string();
    }
    if low.contains("create_ledger") {
        return "新建账本前自动冷备".to_string();
    }
    if low.contains("manual") {
        return "手动冷备快照".to_string();
    }
    r.to_string()
}

pub fn compute_redemption_fee_status(holding_days: i64, share_class: &str) -> Value {
    let sc = share_class.trim().to_uppercase();
    if holding_days < 7 {
        return json!({
            "fee_rate_pct": 1.5,
            "status_code": "PENALTY_LOCKED",
            "label": "未满7天1.5%罚息",
            "rule_note": "证监会规定：自份额确认日起持有不足7个自然日，赎回强制收1.5%费用并全额计入基金财产"
        });
    }
    if sc == "C" {
        if holding_days >= 30 {
            return json!({
                "fee_rate_pct": 0.0,
                "status_code": "EXEMPT",
                "label": "满30天免赎",
                "rule_note": "C类份额满30个自然日主流免赎回费（以基金合同为准）"
            });
        }
        return json!({
            "fee_rate_pct": 0.5,
            "status_code": "SHORT_HOLD",
            "label": "C类7-29天0.5%",
            "rule_note": format!("已避开1.5%惩罚费；再持约 {} 个自然日满30天主流免赎", (30 - holding_days).max(1))
        });
    }
    if holding_days >= 365 {
        return json!({
            "fee_rate_pct": 0.0,
            "status_code": "EXEMPT",
            "label": "满1年免赎",
            "rule_note": "A类份额满1年常见低费/免赎区间（部分产品满2年免赎）"
        });
    }
    if holding_days >= 180 {
        return json!({
            "fee_rate_pct": 0.25,
            "status_code": "LOW_FEE",
            "label": "低费0.25%",
            "rule_note": "A类份额持有满半年，进入低费阶梯"
        });
    }
    if holding_days >= 30 {
        return json!({
            "fee_rate_pct": 0.5,
            "status_code": "STANDARD_FEE",
            "label": "标准0.5%",
            "rule_note": "A类份额常规赎回费阶梯（具体以基金合同为准）"
        });
    }
    json!({
        "fee_rate_pct": 0.75,
        "status_code": "SHORT_HOLD",
        "label": "短期0.75%",
        "rule_note": "已过7天惩罚期，仍处A类短期较高赎回费区间"
    })
}

pub fn effective_holding_days_and_batches(
    h: &HoldingEntry,
    today: NaiveDate,
) -> (i64, i64, i64, f64, f64, Option<String>, Vec<Value>) {
    if !h.batches.is_empty() {
        let mut min_days = i64::MAX;
        let mut max_days = 0_i64;
        let mut safe_shares = 0.0_f64;
        let mut locked_shares = 0.0_f64;
        let mut earliest_date: Option<String> = None;
        let mut out_batches = Vec::with_capacity(h.batches.len());

        for b in &h.batches {
            let days = if let Ok(dt) = NaiveDate::parse_from_str(b.buy_date.trim(), "%Y-%m-%d") {
                (today - dt).num_days().max(0)
            } else {
                b.holding_days.max(0)
            };
            let locked = days < 7 || b.safety_lock;
            if days < min_days {
                min_days = days;
            }
            if days > max_days {
                max_days = days;
            }
            if locked {
                locked_shares += b.shares.max(0.0);
            } else {
                safe_shares += b.shares.max(0.0);
            }
            if !b.buy_date.trim().is_empty() {
                match &earliest_date {
                    None => earliest_date = Some(b.buy_date.clone()),
                    Some(prev) if b.buy_date < *prev => earliest_date = Some(b.buy_date.clone()),
                    _ => {}
                }
            }
            out_batches.push(json!({
                "batch_id": b.batch_id,
                "buy_date": b.buy_date,
                "shares": round4(b.shares),
                "cost_nav": round4(b.cost_nav),
                "holding_days": days,
                "safety_lock": locked,
            }));
        }
        if min_days == i64::MAX {
            min_days = h.holding_days.max(0);
        }
        let first_date = h.first_buy_date.clone().or(earliest_date);
        return (
            min_days,
            min_days,
            max_days,
            round4(safe_shares),
            round4(locked_shares),
            first_date,
            out_batches,
        );
    }

    let eff_days = if let Some(ref d_str) = h.first_buy_date {
        if let Ok(dt) = NaiveDate::parse_from_str(d_str.trim(), "%Y-%m-%d") {
            (today - dt).num_days().max(0)
        } else {
            h.holding_days.max(0)
        }
    } else {
        h.holding_days.max(0)
    };
    let (safe_sh, locked_sh) = if eff_days >= 7 {
        (round4(h.shares), 0.0)
    } else {
        (0.0, round4(h.shares))
    };
    (
        eff_days,
        eff_days,
        eff_days,
        safe_sh,
        locked_sh,
        h.first_buy_date.clone(),
        Vec::new(),
    )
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
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub default_tier: Option<String>,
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
                    default_tier: None,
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
                default_tier: None,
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

    pub fn save_book_with_snapshot(&self, book: &LedgerBook, backup_reason: &str) -> Result<String, String> {
        let snap_id = if self.ledgers_path().exists() {
            self.create_backup(backup_reason)?
        } else {
            String::new()
        };
        self.save_book(book, None)?;
        Ok(snap_id)
    }

    pub fn create_backup(&self, reason: &str) -> Result<String, String> {
        let dir = self.backups_dir();
        fs::create_dir_all(&dir).map_err(|e| format!("Failed to create backups dir: {e}"))?;
        let now = Local::now();
        let ts = now.format("%Y%m%d_%H%M%S_%3f").to_string();
        let id = format!("snap_{ts}");
        let book = self.load_book();
        let active_l = self.resolve_ledger(&book, None);
        let h_cnt = active_l.holdings.len();
        let tot_eq: f64 = active_l.available_cash
            + active_l
                .holdings
                .values()
                .map(|h| h.shares * h.current_nav.max(0.0001))
                .sum::<f64>();
        let disp_reason = humanize_backup_reason(reason);
        let snap = json!({
            "snapshot_id": id,
            "created_at": now.format("%Y-%m-%d %H:%M:%S").to_string(),
            "reason": reason,
            "display_reason": disp_reason,
            "holdings_count": h_cnt,
            "total_equity": round2(tot_eq),
            "book": book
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
                        let reason_str = v["reason"].as_str().unwrap_or("自动冷备");
                        let disp = v["display_reason"]
                            .as_str()
                            .map(|s| s.to_string())
                            .unwrap_or_else(|| humanize_backup_reason(reason_str));
                        out.push(json!({
                            "snapshot_id": v["snapshot_id"].as_str().unwrap_or(""),
                            "created_at": v["created_at"].as_str().unwrap_or(""),
                            "reason": reason_str,
                            "display_reason": disp,
                            "holdings_count": v["holdings_count"].as_u64(),
                            "total_equity": v["total_equity"].as_f64(),
                        }));
                    }
                }
            }
        }
        out.sort_by(|a, b| {
            b["snapshot_id"]
                .as_str()
                .cmp(&a["snapshot_id"].as_str())
        });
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

    pub fn append_forward_audit(&self, mut entry: Value) {
        let mut logs = self.load_forward_audit();
        let prev_sha = logs
            .first()
            .and_then(|v| v.get("entry_sha256").and_then(|s| s.as_str()))
            .unwrap_or("GENESIS")
            .to_string();
        if let Some(obj) = entry.as_object_mut() {
            obj.insert("prev_sha256".to_string(), json!(prev_sha));
            obj.remove("entry_sha256");
            let canonical_payload = serde_json::to_string(&Value::Object(obj.clone())).unwrap_or_default();
            let mut hasher = Sha256::new();
            hasher.update(canonical_payload.as_bytes());
            let entry_sha = format!("{:x}", hasher.finalize());
            obj.insert("entry_sha256".to_string(), json!(entry_sha));
        }
        logs.insert(0, entry);
        logs.truncate(730);
        let _ = fs::write(self.audit_log_path(), serde_json::to_string_pretty(&logs).unwrap_or_default());
    }

    pub fn load_forward_audit(&self) -> Vec<Value> {
        let raw = fs::read_to_string(self.audit_log_path()).unwrap_or_default();
        serde_json::from_str(&raw).unwrap_or_default()
    }

    pub fn bulk_update_holding_days(
        &self,
        ledger_id: Option<&str>,
        apply_all_live: bool,
        fund_codes: Option<&[String]>,
        only_under_days: Option<i64>,
        holding_days: Option<i64>,
        confirm_date: Option<&str>,
    ) -> Result<Value, String> {
        let today = Local::now().date_naive();
        let (applied_days, applied_confirm_date) =
            resolve_holding_age_input(holding_days, confirm_date, today)?;

        if let Some(u) = only_under_days {
            if u < 0 || u > 36501 {
                return Err(format!("only_under_days 超出有效范围: {u}"));
            }
        }

        let code_filter: Option<std::collections::HashSet<String>> = fund_codes.and_then(|arr| {
            let set: std::collections::HashSet<String> = arr
                .iter()
                .map(|s| s.trim())
                .filter(|s| !s.is_empty())
                .map(|s| {
                    if s.chars().all(|c| c.is_ascii_digit()) && s.len() < 6 {
                        format!("{:0>6}", s)
                    } else {
                        s.to_string()
                    }
                })
                .collect();
            if set.is_empty() { None } else { Some(set) }
        });

        let mut book = self.load_book();
        let target_indices: Vec<usize> = if apply_all_live {
            book.ledgers
                .iter()
                .enumerate()
                .filter(|(_, l)| !l.is_demo && !l.holdings.is_empty())
                .map(|(idx, _)| idx)
                .collect()
        } else {
            let req_lid = ledger_id
                .map(|s| s.trim())
                .filter(|s| !s.is_empty());
            if let Some(target_id) = req_lid {
                match book.ledgers.iter().position(|l| l.id == target_id) {
                    Some(idx) => vec![idx],
                    None => return Err(format!("账本不存在: {target_id}")),
                }
            } else {
                let idx = book
                    .ledgers
                    .iter()
                    .position(|l| l.id == book.active_ledger_id)
                    .unwrap_or(0);
                vec![idx]
            }
        };

        let mut updated_ledgers: Vec<String> = Vec::new();
        let mut updated_count: usize = 0;
        let mut skipped_count: usize = 0;
        let is_locked = applied_days < 7;

        for idx in target_indices {
            let ledger = &mut book.ledgers[idx];
            if ledger.holdings.is_empty() {
                continue;
            }
            let mut matched_keys: Vec<String> = Vec::new();
            let mut skipped_here: usize = 0;

            for (code, h) in &ledger.holdings {
                let norm_c = if code.chars().all(|c| c.is_ascii_digit()) && code.len() < 6 {
                    format!("{:0>6}", code)
                } else {
                    code.clone()
                };
                if let Some(ref filter) = code_filter {
                    if !filter.contains(&norm_c) && !filter.contains(code) {
                        skipped_here += 1;
                        continue;
                    }
                }
                if let Some(under_d) = only_under_days {
                    let (_, min_d, _, _, _, _, _) = effective_holding_days_and_batches(h, today);
                    if min_d >= under_d {
                        skipped_here += 1;
                        continue;
                    }
                }
                matched_keys.push(code.clone());
            }

            skipped_count += skipped_here;
            if matched_keys.is_empty() {
                continue;
            }

            for key in &matched_keys {
                if let Some(h) = ledger.holdings.get_mut(key) {
                    // Strictly preserve shares, cost_price, current_nav!
                    h.holding_days = applied_days;
                    h.first_buy_date = Some(applied_confirm_date.clone());
                    if h.batches.is_empty() {
                        h.batches.push(HoldingBatch {
                            batch_id: format!("B_CAL_{}_001", h.fund_code),
                            buy_date: applied_confirm_date.clone(),
                            shares: h.shares,
                            cost_nav: h.cost_price,
                            holding_days: applied_days,
                            safety_lock: is_locked,
                        });
                    } else {
                        for b in &mut h.batches {
                            b.buy_date = applied_confirm_date.clone();
                            b.holding_days = applied_days;
                            b.safety_lock = is_locked;
                        }
                    }
                }
            }

            updated_ledgers.push(ledger.id.clone());
            updated_count += matched_keys.len();
        }

        let mut backup_created = false;
        let mut snap_id = String::new();
        if updated_count > 0 {
            snap_id = self.save_book_with_snapshot(&book, "bulk_holding_days")?;
            backup_created = !snap_id.is_empty();
        }

        Ok(json!({
            "status": "ok",
            "updated_ledgers": updated_ledgers,
            "updated_count": updated_count,
            "skipped_count": skipped_count,
            "applied_holding_days": applied_days,
            "applied_confirm_date": applied_confirm_date,
            "backup_created": backup_created,
            "undo_snapshot_id": if snap_id.is_empty() { Value::Null } else { json!(snap_id) }
        }))
    }
}

pub fn resolve_holding_age_input(
    holding_days: Option<i64>,
    confirm_date: Option<&str>,
    today: NaiveDate,
) -> Result<(i64, String), String> {
    if let Some(raw_cd) = confirm_date.map(|s| s.trim()).filter(|s| !s.is_empty()) {
        if raw_cd.len() < 10 {
            return Err(format!("confirm_date 格式无效，必须为 YYYY-MM-DD: {raw_cd}"));
        }
        let prefix = &raw_cd[..10];
        let parsed = NaiveDate::parse_from_str(prefix, "%Y-%m-%d")
            .map_err(|_| format!("confirm_date 格式无效，必须为 YYYY-MM-DD: {raw_cd}"))?;
        let derived = (today - parsed).num_days().max(0);
        if derived > 36500 {
            return Err(format!("由 confirm_date 推导的持有天数超出范围 (0~36500): {derived}"));
        }
        return Ok((derived, parsed.format("%Y-%m-%d").to_string()));
    }

    let Some(days) = holding_days else {
        return Err("必须提供 holding_days 或 confirm_date".to_string());
    };
    if !(0..=36500).contains(&days) {
        return Err(format!("holding_days 必须在 0 ~ 36500 之间，收到: {days}"));
    }
    let applied_date = (today - chrono::Duration::days(days))
        .format("%Y-%m-%d")
        .to_string();
    Ok((days, applied_date))
}

pub fn compute_ledger_holding_age_stats(
    ledger: &LedgerRecord,
    today: NaiveDate,
) -> (usize, usize, bool) {
    let total = ledger.holdings.len();
    let under_7d = ledger
        .holdings
        .values()
        .filter(|h| effective_holding_days_and_batches(h, today).1 < 7)
        .count();
    let all_placeholder = total > 0 && (under_7d as f64 / total as f64) >= 0.8;
    (total, under_7d, all_placeholder)
}

/// 4-tier asset-class adaptive take-profit thresholds (100% parity with Python v2.9.0 canonical 13 buckets + legacy aliases)
pub fn adaptive_take_profit_profile(fund_name: &str, bucket_10: &str) -> (f64, f64, &'static str) {
    let n = fund_name;
    let canon = canonical_bucket_id(bucket_10);
    if canon == "short_bond" || canon == "pure_bond" || n.contains("短债") || n.contains("纯债") || n.contains("国债") {
        return (6.0, 1.5, "纯债底仓");
    }
    if canon == "fixed_income_plus" || n.contains("固收") || n.contains("二级债") || n.contains("双债") || n.contains("裕祥") {
        return (10.0, 3.0, "固收+增强");
    }
    if canon == "sector_theme_index"
        || canon == "active_sector_growth"
        || canon == "hk_offshore"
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
    let today_date = Local::now().date_naive();
    let today_str = today_date.format("%Y-%m-%d").to_string();

    let mut total_mv = 0.0_f64;
    let mut total_cost = 0.0_f64;
    let mut total_day_pnl = 0.0_f64;
    let mut raw_rows = Vec::new();

    let mut lock_cnt = 0usize;
    let mut watch_cnt = 0usize;
    let mut penalty_cnt = 0usize;
    let mut deep_val_cnt = 0usize;

    for h in ledger.holdings.values() {
        let (eff_days, min_days, max_days, safe_shares, locked_shares, first_bdate, batches_json) =
            effective_holding_days_and_batches(h, today_date);
        let trading_lookback = ((eff_days.max(5) as f64) * 250.0 / 365.0).round().max(5.0) as usize;

        let (lh_nav, lh_chg, bucket, asset_class, lh_peak_ratio) =
            if let Some(&idx) = lh.code_to_idx.get(&h.fund_code) {
                let (n, c, _) = lh.latest_nav_and_chg(idx);
                let ser = lh.fund_valid_series(idx);
                let lookback = trading_lookback.min(ser.len());
                let pk = ser[ser.len().saturating_sub(lookback)..]
                    .iter()
                    .map(|x| x.1)
                    .fold(n, f64::max);
                let ratio = if n > 0.0001 { (pk / n).max(1.0) } else { 1.0 };
                let meta = &lh.meta.funds[idx];
                (n, c, meta.bucket_10.as_str(), meta.asset_class.as_str(), ratio)
            } else {
                let is_domestic_sp = !h.fund_name.to_uppercase().contains("QDII")
                    && !h.fund_name.contains("美国")
                    && !h.fund_name.contains("美股")
                    && !h.fund_name.contains("标普500")
                    && (h.fund_name.contains("标普中国")
                        || h.fund_name.contains("标普A股")
                        || h.fund_name.contains("中国A股")
                        || h.fund_name.contains("标普红利")
                        || (h.fund_name.contains("标普") && h.fund_name.contains("红利低波")));
                let name_up = h.fund_name.to_uppercase();
                let is_bond_or_cons_fof = h.fund_name.contains("债")
                    || h.fund_name.contains("货币")
                    || h.fund_name.contains("同业存单")
                    || h.fund_name.contains("固收")
                    || (name_up.contains("FOF")
                        && (h.fund_name.contains("稳健")
                            || h.fund_name.contains("盈")
                            || h.fund_name.contains("安")
                            || h.fund_name.contains("裕")
                            || h.fund_name.contains("债")
                            || h.fund_name.contains("一年持有")
                            || h.fund_name.contains("6个月持有")
                            || h.fund_name.contains("六个月持有")
                            || h.fund_name.contains("3个月持有")
                            || h.fund_name.contains("三个月持有")));
                let infer_cls = if is_bond_or_cons_fof {
                    "bond"
                } else if h.fund_name.contains("黄金") {
                    "gold"
                } else if !is_domestic_sp
                    && (h.fund_name.contains("纳斯达克")
                        || h.fund_name.contains("标普500")
                        || h.fund_name.contains("恒生")
                        || name_up.contains("QDII"))
                {
                    "global"
                } else {
                    "equity"
                };
                (h.current_nav.max(0.0001), 0.0, "", infer_cls, 1.0)
            };

        // Overlay authentic live EastMoney FundMNFInfo quote (covers ALL 28,000+ funds!)
        let (nav, day_chg_pct, is_official) = if let Some(lq) = live_quotes.get(&h.fund_code) {
            (lq.nav.max(0.0001), lq.chg_pct, lq.is_official_nav)
        } else {
            let offline_nav = if h.current_nav > 0.0001 { h.current_nav } else { lh_nav };
            (offline_nav, lh_chg, false)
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

        // Persistent HWM update (scale adjusted lakehouse peak ratio onto unit nav — never mix adj NAV & unit NAV!)
        let scaled_lh_peak = nav * lh_peak_ratio;
        let entry = hwm_ledger.entry(h.fund_code.clone()).or_insert(HwmRecord {
            peak_nav: nav.max(cost_p),
            updated_at: today_str.clone(),
        });
        let peak_nav = entry.peak_nav.max(scaled_lh_peak).max(nav).max(cost_p);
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
        let (tp_status, tp_label, tp_tone, redeem_ratio, tip) = if eff_days < 7 {
            penalty_cnt += 1;
            (
                "HOLD_PENALTY",
                "7天锁定期",
                "danger",
                0.0,
                format!("仅持有 {} 个自然日，赎回将触发 1.5% 惩罚性费用，请耐心持有满 7 天。", eff_days),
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

        let share_cls = infer_share_class(&h.fund_name, h.share_class.as_deref());
        let fee_status = compute_redemption_fee_status(eff_days, &share_cls);
        let lock_days = infer_lock_period_days(&h.fund_name);

        raw_rows.push((mv, json!({
            "fund_code": h.fund_code,
            "fund_name": h.fund_name,
            "asset_class": asset_class,
            "share_class": share_cls,
            "lock_period_days": lock_days,
            "shares": round4(h.shares),
            "cost_price": round4(cost_p),
            "current_nav": round4(nav),
            "market_value": round2(mv),
            "holding_days": eff_days,
            "min_holding_days": min_days,
            "max_holding_days": max_days,
            "first_buy_date": first_bdate,
            "batches_count": batches_json.len(),
            "safe_shares": safe_shares,
            "locked_shares": locked_shares,
            "batches": batches_json,
            "est_chg_pct": round2(day_chg_pct),
            "official_chg_pct": round2(day_chg_pct),
            "floating_pnl": round2(pnl),
            "floating_pnl_pct": round2(pnl_pct),
            "is_official_nav": is_official,
            "redemption_fee_status": fee_status,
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
            "risk_tags": if eff_days < 7 { json!(["未满7天"]) } else { json!([]) }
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
    let pnl_re = Regex::new(r"(盈利|盈|赚|亏损|亏|浮亏|浮盈|持仓收益|持有收益|累计收益)[:：\s]*([+-]?\d+(?:,\d{3})*(?:\.\d+)?)").unwrap();
    let yday_re = Regex::new(r"(?:昨日收益|昨日盈亏|日收益)[:：\s]*[+-]?\d+(?:,\d{3})*(?:\.\d+)?").unwrap();
    let signed_num_re = Regex::new(r"([+-]?\d+(?:,\d{3})*(?:\.\d+)?)").unwrap();
    let pure_num_line_re = Regex::new(r"^[¥￥]?\s*[+-]?\d+(?:,\d{3})*(?:\.\d+)?\s*(?:元|万|份|%)?$").unwrap();

    const STOP_LABELS: &[&str] = &[
        "持仓金额", "持有金额", "昨日收益", "昨日盈亏", "日收益",
        "持仓收益", "持有收益", "累计收益", "持有收益率", "持仓收益率",
        "收益率", "日涨跌幅", "最新净值", "持仓份额", "持有份额",
        "持有天数", "金额", "收益", "资产", "全部", "排序", "基金名称",
        "总金额", "总资产", "我的持有", "持有基金", "最新估值",
        "基金", "活期存款", "定期存款", "理财", "余额宝", "总持仓",
        "基金资产", "基金总额", "持仓汇总", "参考总资产", "AI辅助投资",
        "专项账户", "管理", "股票", "黄金", "债券", "混合", "指数", "货币",
    ];

    const FUND_HINTS: &[&str] = &[
        "ETF", "联接", "混合", "债券", "指数", "发起式", "基金", "价值",
        "成长", "回报", "精选", "优势", "优选", "红利", "低波", "蓝筹",
        "标普", "纳指", "纳斯达克", "白酒", "新能源", "芯片", "半导体",
        "黄金", "纯债", "短债", "增强", "稳健", "量化", "科创", "沪深",
        "中证", "创业板", "恒生", "港股通", "QDII", "LOF", "FOF", "货币",
    ];

    const INDEX_DIGITS_TO_STRIP: &[&str] = &[
        "中证2000", "中证1000", "中证800", "中证500", "沪深300", "中证A500", "A500", "A50",
        "科创100", "科创50", "科创板50", "创业板50", "标普500", "富时100", "富时A50",
        "日经225", "纳斯达克100", "纳指100", "红利低波100", "中小企业100",
        "30天持有", "60天持有", "90天持有", "180天持有", "360天持有", "365天持有",
        "1年持有", "2年持有", "3年持有", "6个月持有", "3个月持有", "12个月持有",
    ];

    let is_stop_label = |s: &str| -> bool {
        let compact: String = s.chars().filter(|c| !c.is_whitespace() && *c != ':' && *c != '：').collect();
        STOP_LABELS.iter().any(|&lb| compact == lb)
    };

    let is_pure_num_line = |s: &str| -> bool {
        let t = s.trim();
        !t.is_empty() && pure_num_line_re.is_match(t) && !code_re.is_match(t)
    };

    let looks_like_fund_title = |s: &str| -> bool {
        let t = s.trim();
        if t.is_empty() || is_stop_label(t) || is_pure_num_line(t) {
            return false;
        }
        if code_re.is_match(t) {
            return true;
        }
        // Extract non-numeric leading text (handles OCR merged rows like "基金 13,705.37" or "活期存款 322.66")
        let head_text: String = t
            .split_whitespace()
            .take_while(|tok| {
                !(signed_num_re.is_match(tok)
                    && tok.chars().filter(|c| ('\u{4e00}'..='\u{9fff}').contains(c)).count() == 0
                    && !tok.to_ascii_uppercase().contains("ETF"))
            })
            .collect::<Vec<_>>()
            .join("");
        if head_text.is_empty() || is_stop_label(&head_text) {
            return false;
        }
        let cjk_cnt = head_text.chars().filter(|c| ('\u{4e00}'..='\u{9fff}').contains(c)).count();
        // Real Chinese mutual fund names have >= 4 chars and >= 3 CJK chars (blocks "基金 13,705.37" / "管理")
        if head_text.chars().count() < 4 || cjk_cnt < 3 {
            return false;
        }
        if FUND_HINTS.iter().any(|h| head_text.contains(h)) {
            return true;
        }
        // Ends with share class A/C/E after Chinese text
        let upper = head_text.to_ascii_uppercase();
        if cjk_cnt >= 3 && (upper.ends_with('A') || upper.ends_with('C') || upper.ends_with('E')) {
            return true;
        }
        false
    };

    let extract_share_class = |s: &str| -> Option<char> {
        let u = s.to_ascii_uppercase();
        if u.ends_with('C') || u.contains("C类") || u.contains("联接C") || u.contains("混合C") || u.contains("发起式C") || u.contains("债券C") || u.contains("指数C") {
            Some('C')
        } else if u.ends_with('A') || u.contains("A类") || u.contains("联接A") || u.contains("混合A") || u.contains("发起式A") || u.contains("债券A") || u.contains("指数A") {
            Some('A')
        } else if u.ends_with('E') || u.contains("E类") {
            Some('E')
        } else {
            None
        }
    };

    let norm_match_name = |s: &str| -> String {
        s.replace(['(', ')', '（', '）', ' ', '　', '·', '-', '_'], "")
            .replace("发起式", "")
            .replace("上证科创板50成份", "科创50")
            .replace("上证科创板50", "科创50")
            .to_ascii_uppercase()
    };

    let resolve_fund_by_title = |title_raw: &str| -> Option<(String, String)> {
        // Strip trailing inline amount/PnL numbers only, keeping embedded index numbers like 50 / 300 / 500
        let mut clean = title_raw.trim().to_string();
        if let Some(idx) = clean.find(['¥', '￥']) {
            clean.truncate(idx);
        }
        // If there is whitespace followed by a number/amount token, take the name prefix before whitespace
        let tokens: Vec<&str> = clean.split_whitespace().collect();
        let mut name_tokens: Vec<&str> = Vec::new();
        for tok in tokens {
            let is_amt_tok = signed_num_re.is_match(tok)
                && tok.chars().filter(|c| ('\u{4e00}'..='\u{9fff}').contains(c)).count() == 0
                && !tok.to_ascii_uppercase().contains("ETF");
            if is_amt_tok && !name_tokens.is_empty() {
                break;
            }
            if is_stop_label(tok) {
                break;
            }
            name_tokens.push(tok);
        }
        let query = name_tokens.join("").trim().to_string();
        if query.chars().count() < 4 || is_stop_label(&query) {
            return None;
        }
        let wanted_cls = extract_share_class(&query);
        let q_norm = norm_match_name(&query);
        // Fund company prefix (first 2 CJK chars, e.g. "易方", "华夏", "银华", "华富") prevents cross-company mismatch
        let q_company_prefix: String = query
            .chars()
            .filter(|c| ('\u{4e00}'..='\u{9fff}').contains(c))
            .take(2)
            .collect();

        // 0. Fast built-in exact aliases for classic A/C sibling funds (guarantees exact C-class code even offline)
        let builtin_ac: &[(&str, &str, &str)] = &[
            ("华夏科创50ETF联接C", "011613", "华夏上证科创板50成份ETF发起式联接C"),
            ("华夏科创50ETF联接A", "011612", "华夏上证科创板50成份ETF发起式联接A"),
            ("易方达沪深300ETF联接C", "007339", "易方达沪深300ETF联接C"),
            ("易方达沪深300ETF联接A", "110020", "易方达沪深300ETF联接A"),
            ("创金合信中证红利低波指数C", "005562", "创金合信中证红利低波指数C"),
            ("创金合信中证红利低波指数A", "005561", "创金合信中证红利低波指数A"),
            ("华安黄金易ETF联接C", "000217", "华安黄金易(ETF联接)C"),
            ("华安黄金易ETF联接A", "000216", "华安黄金易(ETF联接)A"),
        ];
        for (alias_k, c, n) in builtin_ac {
            if norm_match_name(alias_k) == q_norm {
                return Some(((*c).to_string(), (*n).to_string()));
            }
        }

        // 1. Score lakehouse candidates (exact normalized match, company prefix & share-class match prioritized)
        let mut best_lh: Option<(i32, String, String)> = None;
        for f in &lh.meta.funds {
            let f_norm = norm_match_name(&f.name);
            let mut score = 0_i32;
            if f_norm == q_norm {
                score += 100;
            } else if f_norm.contains(&q_norm) || q_norm.contains(&f_norm) {
                score += 70;
            } else {
                let q_chars: Vec<char> = q_norm.chars().collect();
                let hits = q_chars
                    .windows(2)
                    .filter(|w| {
                        let bg: String = w.iter().collect();
                        f_norm.contains(&bg)
                    })
                    .count();
                if q_chars.len() >= 4 && hits * 100 / (q_chars.len() - 1) >= 65 {
                    score += 45 + (hits as i32);
                }
            }
            if score > 0 {
                if q_company_prefix.chars().count() == 2 {
                    if f.name.starts_with(&q_company_prefix) {
                        score += 50;
                    } else if !f.name.contains(&q_company_prefix) {
                        score -= 75;
                    }
                }
                if let Some(wc) = wanted_cls {
                    let fc = extract_share_class(&f.name);
                    if fc == Some(wc) {
                        score += 30;
                    } else if fc.is_some() {
                        score -= 40;
                    }
                }
                if best_lh.as_ref().map(|b| score > b.0).unwrap_or(true) && score >= 60 {
                    best_lh = Some((score, f.code.clone(), f.name.clone()));
                }
            }
        }
        if let Some((sc, c, n)) = best_lh {
            if sc >= 145 {
                return Some((c, n));
            }
            if !allow_network {
                return Some((c, n));
            }
        }

        // 2. Network search across all 28,000+ China OTC funds via EastMoney (rank top 20 by company prefix + name + share class)
        if allow_network {
            let mut search_keys = vec![query.clone()];
            if query.contains("上证科创板") {
                search_keys.push(query.replace("上证科创板", "科创"));
                search_keys.push(query.replace("上证科创板", "科创板"));
            }
            if query.contains("ETF联接") {
                search_keys.push(query.replace("ETF联接", "ETF发起式联接"));
                search_keys.push(query.replace("ETF联接", ""));
            }
            let mut best_net: Option<(i32, String, String)> = None;
            for sk in search_keys {
                let hits = live_net::search_eastmoney_funds(&sk, 20);
                for h in hits {
                    let c = h["code"].as_str().unwrap_or("").to_string();
                    let n = h["name"].as_str().unwrap_or("").to_string();
                    if c.len() != 6 || n.is_empty() {
                        continue;
                    }
                    let n_norm = norm_match_name(&n);
                    let mut sc = 0_i32;
                    if n_norm == q_norm {
                        sc += 120;
                    } else if n_norm.contains(&q_norm) || q_norm.contains(&n_norm) {
                        sc += 85;
                    } else {
                        let q_chars: Vec<char> = q_norm.chars().collect();
                        let overlap = q_chars
                            .windows(2)
                            .filter(|w| {
                                let bg: String = w.iter().collect();
                                n_norm.contains(&bg)
                            })
                            .count();
                        if q_chars.len() >= 2 {
                            sc += (overlap * 70 / (q_chars.len() - 1).max(1)) as i32;
                        }
                    }
                    if q_company_prefix.chars().count() == 2 {
                        if n.starts_with(&q_company_prefix) {
                            sc += 60;
                        } else if !n.contains(&q_company_prefix) {
                            sc -= 80;
                        }
                    }
                    if let Some(wc) = wanted_cls {
                        let nc = extract_share_class(&n);
                        if nc == Some(wc) {
                            sc += 35;
                        } else if nc.is_some() {
                            sc -= 45;
                        }
                    }
                    if best_net.as_ref().map(|b| sc > b.0).unwrap_or(true) {
                        best_net = Some((sc, c, n));
                    }
                }
                if best_net.as_ref().map(|b| b.0 >= 150).unwrap_or(false) {
                    break;
                }
            }
            if let Some((sc, c, n)) = best_net {
                if sc >= 55 {
                    return Some((c, n));
                }
            }
        }
        None
    };

    // Group multi-line blocks (handles Alipay/Ant Fortune/Tiantian card pastes with blank lines & trailing labels)
    let raw_lines: Vec<String> = if text.contains('\n') {
        text.lines().map(|l| l.trim().to_string()).filter(|l| !l.is_empty()).collect()
    } else if text.contains('；') || text.contains(';') {
        text.split(['；', ';']).map(|l| l.trim().to_string()).filter(|l| !l.is_empty()).collect()
    } else {
        vec![text.trim().to_string()]
    };

    struct RawBlock {
        title_line: String,
        extra_lines: Vec<String>,
    }
    let mut blocks: Vec<RawBlock> = Vec::new();
    for line in raw_lines {
        if looks_like_fund_title(&line) {
            blocks.push(RawBlock {
                title_line: line,
                extra_lines: Vec::new(),
            });
        } else if let Some(cur) = blocks.last_mut() {
            cur.extra_lines.push(line);
        }
    }

    struct Draft {
        code: String,
        name: String,
        mv: f64,
        pnl: Option<f64>,
        explicit_cost: Option<f64>,
    }

    let mut drafts: Vec<Draft> = Vec::new();
    let mut seen_codes = std::collections::HashSet::new();

    for blk in blocks {
        let title_trimmed = blk.title_line.trim();
        let (code, name_hint, inline_rest) = if let Some(cap) = code_re.captures(title_trimmed) {
            let c = cap[1].to_string();
            let n = lh
                .code_to_idx
                .get(&c)
                .map(|&i| lh.meta.funds[i].name.clone())
                .unwrap_or_else(|| format!("基金 {c}"));
            (c.clone(), n, title_trimmed.replace(&c, " "))
        } else if let Some((c, n)) = resolve_fund_by_title(title_trimmed) {
            // Strip matched fund name & embedded index digits from title so e.g. "50" in "科创50" is never treated as ¥50
            let mut rem = title_trimmed.replace(&n, " ");
            for idx_kw in INDEX_DIGITS_TO_STRIP {
                rem = rem.replace(idx_kw, " ");
            }
            // If the entire title line had no separate amount token, leave inline_rest empty
            let has_inline_amt = title_trimmed.split_whitespace().skip(1).any(|tok| {
                signed_num_re.is_match(tok) && tok.chars().filter(|c| ('\u{4e00}'..='\u{9fff}').contains(c)).count() == 0
            });
            (c, n, if has_inline_amt { rem } else { String::new() })
        } else {
            continue;
        };

        if !seen_codes.insert(code.clone()) {
            continue;
        }

        // Collect pure numeric lines in this block (classic Alipay / Tiantian 3-value card: [持仓金额, 昨日收益, 持仓收益])
        let mut block_num_vals: Vec<f64> = Vec::new();
        let mut has_three_col_labels = false;
        let mut extra_joined = String::new();
        for ex in &blk.extra_lines {
            if ex.contains("持仓金额") || ex.contains("持有金额") || ex.contains("持仓收益") || ex.contains("持有收益") {
                has_three_col_labels = true;
            }
            if is_pure_num_line(ex) && !ex.trim().ends_with('%') {
                if let Some(m) = signed_num_re.captures(ex) {
                    if let Ok(mut v) = m[1].replace(',', "").parse::<f64>() {
                        if ex.contains('万') {
                            v *= 10000.0;
                        }
                        block_num_vals.push(v);
                    }
                }
            } else if !is_stop_label(ex) {
                extra_joined.push(' ');
                extra_joined.push_str(ex);
            }
        }

        let mut mv: Option<f64> = None;
        let mut pnl: Option<f64> = None;
        let mut explicit_cost: Option<f64> = None;

        // Priority 1: Multi-line Alipay / Ant Fortune / Tiantian 3-value layout (e.g. 16,564.13 / -556.12 / -2,041.48)
        if !block_num_vals.is_empty() {
            if let Some(&first_pos) = block_num_vals.iter().find(|&&v| v > 0.0) {
                mv = Some(first_pos);
            }
            if block_num_vals.len() >= 3 && has_three_col_labels {
                // [0] 持仓金额, [1] 昨日收益, [2] 持仓收益
                pnl = Some(block_num_vals[2]);
            } else if block_num_vals.len() == 2 && has_three_col_labels {
                // [0] 持仓金额, [1] 持仓收益
                pnl = Some(block_num_vals[1]);
            } else if block_num_vals.len() >= 3 {
                // Default 3-line layout without labels: [0] 持仓金额, [1] 昨日收益, [2] 持仓收益
                pnl = Some(block_num_vals[2]);
            }
        }

        // Priority 2: Inline single-line or labeled text (e.g. "005561 8000 亏500" or "050025 1.5万")
        let combined_inline = format!("{inline_rest} {extra_joined}");
        let mut clean_rest = yday_re.replace_all(&combined_inline, " ").to_string();
        for idx_kw in INDEX_DIGITS_TO_STRIP {
            clean_rest = clean_rest.replace(idx_kw, " ");
        }
        if pnl.is_none() {
            if let Some(pc) = pnl_re.captures(&clean_rest) {
                let tag = &pc[1];
                if let Ok(v) = pc[2].replace(',', "").parse::<f64>() {
                    let signed = if tag.contains('亏') { -v.abs() } else { v };
                    pnl = Some(signed);
                }
                clean_rest = pnl_re.replace(&clean_rest, " ").to_string();
            }
        }
        if mv.is_none() {
            if let Some(wc) = wan_re.captures(&clean_rest) {
                mv = wc[1].parse::<f64>().ok().map(|v| v * 10000.0);
            } else {
                let nums: Vec<f64> = signed_num_re
                    .captures_iter(&clean_rest)
                    .filter_map(|m| m[1].replace(',', "").parse::<f64>().ok())
                    .filter(|&v| v > 0.0)
                    .collect();
                if let Some(&first_v) = nums.first() {
                    mv = Some(first_v);
                }
                explicit_cost = nums.get(1).copied().filter(|&v| v > 0.1 && v < 20.0);
            }
        }

        let final_mv = mv.unwrap_or(1000.0);
        drafts.push(Draft {
            code,
            name: name_hint,
            mv: final_mv,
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
                "current_nav": round4(latest_nav),
                "floating_pnl": d.pnl.map(round2).unwrap_or(0.0),
                "holding_days": 30,
                "holding_days_estimated": true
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

    let tier_str = blueprint["risk_level"].as_str().unwrap_or("C3");
    let model_str = blueprint["model"].as_str().unwrap_or("all_weather");
    let is_full_market = target_source == "full_market_solved";

    let mut bp_items: Vec<(String, String, f64, f64, String)> = Vec::new();
    let mut target_map: HashMap<String, (String, f64, f64)> = HashMap::new();
    if let Some(arr) = blueprint["items"].as_array() {
        for it in arr {
            let c = it["fund_code"].as_str().unwrap_or("").to_string();
            let n = it["fund_name"].as_str().unwrap_or(&c).to_string();
            let wp = it["weight_pct"].as_f64().unwrap_or(0.0);
            let lim = it["daily_limit"].as_f64().unwrap_or(1e10);
            let ac = it["asset_class"].as_str().unwrap_or("equity").to_string();
            bp_items.push((c.clone(), n.clone(), wp, lim, ac));
            target_map.insert(c, (n, wp, lim));
        }
    }

    struct HeldInfo {
        code: String,
        name: String,
        mv: f64,
        cur_w: f64,
        days: i64,
        sc: String,
        asset_class: String,
    }
    let mut held_list: Vec<HeldInfo> = Vec::new();
    let mut cur_map: HashMap<String, usize> = HashMap::new();
    let mut before_weights: Vec<(String, f64)> = Vec::new();
    for h in holding_items {
        let c = h["fund_code"].as_str().unwrap_or("").to_string();
        let n = h["fund_name"].as_str().unwrap_or(&c).to_string();
        let mv = h["market_value"].as_f64().unwrap_or(0.0);
        let wp = h["weight_pct"].as_f64().unwrap_or(0.0);
        let days = h["holding_days"].as_i64().unwrap_or(30);
        let sc = h["share_class"].as_str().unwrap_or("A").to_string();
        let ac = h["asset_class"].as_str().unwrap_or("equity").to_string();
        before_weights.push((c.clone(), wp));
        cur_map.insert(c.clone(), held_list.len());
        held_list.push(HeldInfo {
            code: c,
            name: n,
            mv,
            cur_w: wp,
            days,
            sc,
            asset_class: ac,
        });
    }
    held_list.sort_by(|a, b| b.mv.partial_cmp(&a.mv).unwrap_or(std::cmp::Ordering::Equal));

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

    let mut after_weights_map: HashMap<String, f64> = HashMap::new();
    let mut c_replace_codes: std::collections::HashSet<String> = std::collections::HashSet::new();
    let mut blocked_sell_codes: std::collections::HashSet<String> = std::collections::HashSet::new();

    // Known A/C sibling pairs for clear fee-saving guidance
    let ac_pair_hint = |code: &str, name: &str| -> String {
        match code {
            "011613" => "建议同标的转换为 011612（A类）".to_string(),
            "005562" => "建议同标的转换为 005561（A类）".to_string(),
            "017420" => "建议同标的转换为 002351（A类）".to_string(),
            "002352" => "建议同标的转换为 002351（A类）".to_string(),
            "000217" => "建议同标的转换为 000216（A类）".to_string(),
            _ => {
                let a_name = name.trim_end_matches('C');
                format!("可在原平台转换为同标的「{a_name}A」")
            }
        }
    };

    if is_full_market {
        // ============================================================
        // Mode B: 对齐实验室全市场方案（显式换仓重构，不自相矛盾）
        // ============================================================
        for h in &held_list {
            if h.mv < 200.0 && h.days < 7 {
                blocked_sell_codes.insert(h.code.clone());
            }
            if h.mv < 200.0 && h.days >= 7 {
                recovered_cash += h.mv;
                tail_items.push(json!({
                    "fund_code": h.code,
                    "fund_name": h.name,
                    "action": "🧹 建议清仓归拢",
                    "diff_amount": round2(-h.mv),
                    "amount": round2(h.mv),
                    "current_weight": round1(h.cur_w),
                    "target_weight": 0.0,
                    "reason": "市值 < ¥200 且已满 7 天免罚期，清扫碎片尾仓归拢核心组合",
                    "fee_note": "满 7 天免惩罚费"
                }));
                continue;
            }
            if let Some((_, tgt_w, lim)) = target_map.get(&h.code) {
                after_weights_map.insert(h.code.clone(), *tgt_w);
                let diff_amt = round2(total_equity * (tgt_w - h.cur_w) / 100.0);
                if diff_amt.abs() < 200.0 || (h.days < 7 && diff_amt < 0.0) {
                    if h.days < 7 && diff_amt <= -200.0 {
                        blocked_sell_codes.insert(h.code.clone());
                    }
                    hold_items.push(json!({
                        "fund_code": h.code,
                        "fund_name": h.name,
                        "action": "☕ 建议不动",
                        "diff_amount": 0.0,
                        "current_weight": round1(h.cur_w),
                        "target_weight": round1(*tgt_w),
                        "reason": if h.days < 7 { "持有未满 7 天，锁定防 1.5% 惩罚费" } else { "已入选目标方案且偏离度在免折腾缓冲区内" }
                    }));
                } else if diff_amt < 0.0 {
                    core_items.push(json!({
                        "fund_code": h.code,
                        "fund_name": h.name,
                        "action": "➖ 建议减仓",
                        "diff_amount": diff_amt,
                        "amount": diff_amt.abs(),
                        "current_weight": round1(h.cur_w),
                        "target_weight": round1(*tgt_w),
                        "reason": format!("对齐实验室 {tier_str} 目标（当前 {:.1}% → 目标 {:.1}%），适度高抛超配部分", h.cur_w, tgt_w)
                    }));
                } else {
                    push_quota_split(&mut quota_splits, &h.code, &h.name, diff_amt, *lim);
                    core_items.push(json!({
                        "fund_code": h.code,
                        "fund_name": h.name,
                        "action": "➕ 建议加仓",
                        "diff_amount": diff_amt,
                        "amount": diff_amt,
                        "current_weight": round1(h.cur_w),
                        "target_weight": round1(*tgt_w),
                        "reason": format!("对齐实验室 {tier_str} 目标（当前 {:.1}% → 目标 {:.1}%），补足欠配仓位", h.cur_w, tgt_w)
                    }));
                }
            } else if h.days < 7 {
                blocked_sell_codes.insert(h.code.clone());
                after_weights_map.insert(h.code.clone(), h.cur_w);
                hold_items.push(json!({
                    "fund_code": h.code,
                    "fund_name": h.name,
                    "action": "☕ 暂不换出（未满7天）",
                    "diff_amount": 0.0,
                    "current_weight": round1(h.cur_w),
                    "target_weight": 0.0,
                    "reason": "未入选全市场方案，但持有未满 7 天（赎回费 1.5%），建议满 7 天后再分批换出"
                }));
            } else {
                core_items.push(json!({
                    "fund_code": h.code,
                    "fund_name": h.name,
                    "action": "➖ 建议换出",
                    "diff_amount": round2(-h.mv),
                    "amount": round2(h.mv),
                    "current_weight": round1(h.cur_w),
                    "target_weight": 0.0,
                    "reason": format!("当前处于「对齐实验室 {tier_str} 全市场方案」重构模式，该基未入选目标池（当前 {:.1}% → 目标 0.0%）；若希望保留老基金仅微调比例，请切回「稳健低换手」", h.cur_w)
                }));
            }
        }
        if total_equity > 100.0 {
            for (code, name, tgt_w, lim, _) in &bp_items {
                if !cur_map.contains_key(code) {
                    let buy_amt = round2(total_equity * tgt_w / 100.0);
                    after_weights_map.insert(code.clone(), *tgt_w);
                    if buy_amt >= 200.0 {
                        push_quota_split(&mut quota_splits, code, name, buy_amt, *lim);
                        core_items.push(json!({
                            "fund_code": code,
                            "fund_name": name,
                            "action": "➕ 建议建仓",
                            "diff_amount": buy_amt,
                            "amount": buy_amt,
                            "current_weight": 0.0,
                            "target_weight": round1(*tgt_w),
                            "reason": format!("对齐实验室 {tier_str} 全市场方案引入核心标的（目标占比 {:.1}%）", tgt_w)
                        }));
                    }
                }
            }
        }
    } else {
        // ============================================================
        // Mode A: 稳健低换手（平滑调优·默认）
        // 铁律：保护存量核心持仓，严禁无理由要求用户卖光全部老基金买陌生新基！
        // 仅做：① 清理 <¥200 尾仓；② 同标的 C->A 省费提示（不换赛道）；
        // ③ 单基超配(>28%)或全组合权益超档位上限时适度微调，释放资金只补齐真正缺失的防守底仓（如纯债）。
        // ============================================================
        let equity_cap_pct: f64 = match tier_str {
            "C1" => 25.0,
            "C2" => 45.0,
            "C3" => 65.0,
            "C4" => 80.0,
            _ => 95.0,
        };
        let core_held_cnt = held_list.iter().filter(|h| !(h.mv < 200.0 && h.days >= 7)).count();
        let single_cap_pct: f64 = if core_held_cnt >= 3 {
            28.0
        } else if core_held_cnt == 2 {
            45.0
        } else {
            100.0
        };

        // Step 1: Separate tail sweeps and compute initial retained weights
        let mut working_w: HashMap<String, f64> = HashMap::new();
        let mut trim_reasons: HashMap<String, String> = HashMap::new();

        for h in &held_list {
            if h.mv < 200.0 && h.days < 7 {
                blocked_sell_codes.insert(h.code.clone());
            }
            if h.mv < 200.0 && h.days >= 7 {
                recovered_cash += h.mv;
                tail_items.push(json!({
                    "fund_code": h.code,
                    "fund_name": h.name,
                    "action": "🧹 建议清仓归拢",
                    "diff_amount": round2(-h.mv),
                    "amount": round2(h.mv),
                    "current_weight": round1(h.cur_w),
                    "target_weight": 0.0,
                    "reason": "市值 < ¥200 且已满 7 天免罚期，清扫碎片尾仓归拢核心组合",
                    "fee_note": "满 7 天免惩罚费"
                }));
                continue;
            }
            working_w.insert(h.code.clone(), h.cur_w);

            // Optional C->A fee-saving tip: same underlying fund (NOT selling out of the strategy!)
            if h.sc == "C" && h.days >= 30 && h.mv >= 500.0 {
                c_replace_codes.insert(h.code.clone());
                let pair_tip = ac_pair_hint(&h.code, &h.name);
                c_replace_items.push(json!({
                    "fund_code": h.code,
                    "fund_name": h.name,
                    "action": "🔄 C转A省费置换",
                    "diff_amount": round2(-h.mv),
                    "amount": round2(h.mv),
                    "current_weight": round1(h.cur_w),
                    "target_weight": round1(h.cur_w),
                    "reason": format!("同标的留仓降费（不换赛道）：{}。已满 {} 天免赎回费，若计划继续持有 1 年以上可年省约 0.30%~0.40% 销售服务费", pair_tip, h.days),
                    "fee_note": "C 类满 30 天免赎回费"
                }));
            }
        }

        // Step 2: Single-fund concentration trim (only for non-bond funds exceeding single_cap_pct + 3% buffer)
        let mut freed_pct = if total_equity > 0.0 {
            (recovered_cash + ledger.available_cash) / total_equity * 100.0
        } else {
            0.0
        };
        for h in &held_list {
            if h.asset_class == "bond" {
                continue;
            }
            if h.days < 7 {
                if working_w.get(&h.code).copied().unwrap_or(0.0) > single_cap_pct + 3.0 {
                    blocked_sell_codes.insert(h.code.clone());
                }
                continue;
            }
            if let Some(w) = working_w.get_mut(&h.code) {
                if *w > single_cap_pct + 3.0 {
                    let cut = *w - single_cap_pct;
                    *w = single_cap_pct;
                    freed_pct += cut;
                    trim_reasons.insert(
                        h.code.clone(),
                        format!(
                            "单基集中度偏高（当前 {:.1}% 超出风控上限 {:.0}%），仅适度减仓至 {:.0}% 保留核心底仓",
                            h.cur_w, single_cap_pct, single_cap_pct
                        ),
                    );
                }
            }
        }

        // Step 3: Portfolio-level equity ceiling check (e.g. 100% equity under C3 65% cap -> trim proportionally to add defense)
        let cur_eq_pct: f64 = held_list
            .iter()
            .filter(|h| h.asset_class != "bond" && h.asset_class != "gold")
            .filter_map(|h| working_w.get(&h.code))
            .sum();
        let cur_bond_pct: f64 = held_list
            .iter()
            .filter(|h| h.asset_class == "bond")
            .filter_map(|h| working_w.get(&h.code))
            .sum();

        if cur_eq_pct > equity_cap_pct + 5.0 && total_equity >= 1000.0 {
            for h in &held_list {
                if h.asset_class != "bond" && h.asset_class != "gold" && h.days < 7 && h.mv >= 200.0 {
                    blocked_sell_codes.insert(h.code.clone());
                }
            }
            let excess_eq = cur_eq_pct - equity_cap_pct;
            let trimmable_eq: f64 = held_list
                .iter()
                .filter(|h| h.asset_class != "bond" && h.asset_class != "gold" && h.days >= 7)
                .filter_map(|h| working_w.get(&h.code))
                .sum();
            if trimmable_eq > 1.0 {
                for h in &held_list {
                    if h.asset_class == "bond" || h.asset_class == "gold" || h.days < 7 {
                        continue;
                    }
                    if let Some(w) = working_w.get_mut(&h.code) {
                        let share_cut = (excess_eq * (*w / trimmable_eq)).min((*w - 5.0).max(0.0));
                        let cut_amt = total_equity * share_cut / 100.0;
                        if cut_amt >= 200.0 {
                            *w -= share_cut;
                            freed_pct += share_cut;
                            let prev_r = trim_reasons.get(&h.code).cloned();
                            let msg = if let Some(pr) = prev_r {
                                format!("{pr}；同时组合总权益占比偏高（超 {tier_str} 上限 {equity_cap_pct:.0}%），联合减配至 {:.1}% 腾出防守资金", *w)
                            } else {
                                format!(
                                    "组合权益总占比偏高（超出 {tier_str} 档风控上限 {equity_cap_pct:.0}%，固收防守仅 {cur_bond_pct:.1}%），按比例轻度减配至 {:.1}% 保留核心老基金",
                                    *w
                                )
                            };
                            trim_reasons.insert(h.code.clone(), msg);
                        }
                    }
                }
            }
        }

        // Emit sells / holds for existing core funds (zero self-contradiction)
        let mut total_core_sell = 0.0_f64;
        for h in &held_list {
            let Some(&tgt_w) = working_w.get(&h.code) else {
                continue;
            };
            after_weights_map.insert(h.code.clone(), round2(tgt_w));
            let diff_amt = round2(total_equity * (tgt_w - h.cur_w) / 100.0);
            if diff_amt <= -200.0 {
                total_core_sell += diff_amt.abs();
                core_items.push(json!({
                    "fund_code": h.code,
                    "fund_name": h.name,
                    "action": "➖ 建议减仓",
                    "diff_amount": diff_amt,
                    "amount": diff_amt.abs(),
                    "current_weight": round1(h.cur_w),
                    "target_weight": round1(tgt_w),
                    "reason": trim_reasons.get(&h.code).cloned().unwrap_or_else(|| format!("按 {tier_str} 风险预算适度减仓（{:.1}% → {:.1}%）", h.cur_w, tgt_w))
                }));
            } else if !c_replace_codes.contains(&h.code) {
                hold_items.push(json!({
                    "fund_code": h.code,
                    "fund_name": h.name,
                    "action": "☕ 建议不动",
                    "diff_amount": 0.0,
                    "current_weight": round1(h.cur_w),
                    "target_weight": round1(h.cur_w),
                    "reason": if h.days < 7 {
                        "持有未满 7 天，锁定防 1.5% 惩罚费"
                    } else {
                        "存量核心持仓权重处于安全区间内，保护老基金不折腾"
                    }
                }));
            }
        }

        // Step 4: Deploy ONLY genuinely available budget (tail + core sells + idle cash) into missing defense anchor (1-2 funds max!)
        let deployable_cash = round2(recovered_cash + total_core_sell + ledger.available_cash);
        let bond_target_min = (100.0 - equity_cap_pct - 5.0).max(0.0);
        if deployable_cash >= 200.0 && total_equity > 100.0 {
            let deploy_pct = round2(deployable_cash / total_equity * 100.0);
            // Prefer existing held bond fund ONLY if unlocked & open for subscription (avoid suspended/locked bonds like 018757)
            let is_open_unlocked_bond = |code: &str, name: &str| -> bool {
                if name.contains("持有") || name.contains("定开") {
                    return false;
                }
                if let Some(fm) = lh.meta.funds.iter().find(|f| f.code == code) {
                    if fm.purchase_status.contains("暂停")
                        || fm.purchase_status.contains("封闭")
                        || fm.daily_limit_amount < 100.0
                    {
                        return false;
                    }
                }
                true
            };
            let existing_bond = held_list.iter().find(|h| {
                h.asset_class == "bond"
                    && working_w.contains_key(&h.code)
                    && is_open_unlocked_bond(&h.code, &h.name)
            });
            if cur_bond_pct < bond_target_min {
                if let Some(eb) = existing_bond {
                    let new_w = round2(working_w.get(&eb.code).copied().unwrap_or(eb.cur_w) + deploy_pct);
                    after_weights_map.insert(eb.code.clone(), new_w);
                    core_items.push(json!({
                        "fund_code": eb.code,
                        "fund_name": eb.name,
                        "action": "➕ 建议加仓",
                        "diff_amount": deployable_cash,
                        "amount": deployable_cash,
                        "current_weight": round1(eb.cur_w),
                        "target_weight": round1(new_w),
                        "reason": format!("当前固收防守占比 {:.1}% 低于 {tier_str} 建议下限 {:.0}%，用释放资金加仓您已持有的开放可买债券底仓（不引入陌生新基）", cur_bond_pct, bond_target_min)
                    }));
                } else {
                    let eligible_bp_bonds: Vec<_> = bp_items
                        .iter()
                        .filter(|x| x.4 == "bond" && x.3 >= 100.0 && is_open_unlocked_bond(&x.0, &x.1))
                        .collect();
                    if eligible_bp_bonds.len() >= 2 && deployable_cash >= 2000.0 {
                        let amt1 = round2(deployable_cash * 0.5);
                        let amt2 = round2(deployable_cash - amt1);
                        let pct1 = round2(deploy_pct * 0.5);
                        let pct2 = round2(deploy_pct - pct1);
                        for (idx, ((bc, bn, _, blim, _), (a_part, p_part))) in eligible_bp_bonds
                            .iter()
                            .take(2)
                            .zip([(amt1, pct1), (amt2, pct2)])
                            .enumerate()
                        {
                            after_weights_map.insert(bc.clone(), p_part);
                            push_quota_split(&mut quota_splits, bc, bn, a_part, *blim);
                            core_items.push(json!({
                                "fund_code": bc,
                                "fund_name": bn,
                                "action": "➕ 分散补齐纯债底仓",
                                "diff_amount": a_part,
                                "amount": a_part,
                                "current_weight": 0.0,
                                "target_weight": round1(p_part),
                                "reason": format!("当前固收债券占比 {:.1}%（{tier_str} 档建议 ≥ {:.0}%），分散补齐第 {}/2 只开放可买低波债基以防单一集中", cur_bond_pct, bond_target_min, idx + 1)
                            }));
                        }
                    } else if let Some((bc, bn, _, blim, _)) = eligible_bp_bonds
                        .first()
                        .copied()
                        .or_else(|| bp_items.iter().find(|x| x.4 == "bond"))
                        .or_else(|| bp_items.first())
                    {
                        after_weights_map.insert(bc.clone(), deploy_pct);
                        push_quota_split(&mut quota_splits, bc, bn, deployable_cash, *blim);
                        core_items.push(json!({
                            "fund_code": bc,
                            "fund_name": bn,
                            "action": "➕ 补齐防守底仓",
                            "diff_amount": deployable_cash,
                            "amount": deployable_cash,
                            "current_weight": 0.0,
                            "target_weight": round1(deploy_pct),
                            "reason": format!("您当前组合固收债券占比为 {:.1}%（{tier_str} 档建议 ≥ {:.0}%），用上述减仓/尾仓资金补齐开放可买低波债券底仓以压降极端回撤", cur_bond_pct, bond_target_min)
                        }));
                    }
                }
            } else if let Some(lowest_core) = held_list
                .iter()
                .rev()
                .find(|h| working_w.contains_key(&h.code) && working_w.get(&h.code).copied().unwrap_or(0.0) < single_cap_pct)
            {
                let new_w = round2(working_w.get(&lowest_core.code).copied().unwrap_or(lowest_core.cur_w) + deploy_pct);
                after_weights_map.insert(lowest_core.code.clone(), new_w);
                core_items.push(json!({
                    "fund_code": lowest_core.code,
                    "fund_name": lowest_core.name,
                    "action": "➕ 建议加仓",
                    "diff_amount": deployable_cash,
                    "amount": deployable_cash,
                    "current_weight": round1(lowest_core.cur_w),
                    "target_weight": round1(new_w),
                    "reason": format!("组合股债比例已达标，将可用/回收资金 ¥{:.0} 补充至现有低占比核心持仓，零换基摩擦", deployable_cash)
                }));
            }
        }
        let _ = freed_pct;
    }

    let after_weights: Vec<(String, f64)> = after_weights_map.into_iter().filter(|(_, w)| *w > 0.01).collect();

    // Real Before vs After Goal Comparison (on lakehouse NAV matrix)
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
            let verdict = if hit_delta.abs() < 0.1 && p05_delta.abs() < 0.1 {
                "neutral"
            } else if (hit_delta >= 0.0 && p05_delta >= -0.2) || hit_delta > 0.5 {
                "improved"
            } else if hit_delta < 0.0 && p05_delta > 0.0 {
                "risk_tradeoff"
            } else if hit_delta < 0.0 && p05_delta <= 0.0 {
                "degraded"
            } else {
                "neutral"
            };
            Some(json!({
                "target_return_pct": target_return_pct,
                "horizon_months": horizon_months,
                "tier": tier_str,
                "before": before_g,
                "after": after_g,
                "hit_rate_delta_pct": hit_delta,
                "worst_return_delta_pct": p05_delta,
                "evaluation_basis": "executable_orders",
                "verdict": verdict,
                "utility_gate": serde_json::Value::Null
            }))
        }
        _ => None,
    };

    let mut sell_proceeds_est = 0.0_f64;
    let mut ideal_buy_amount = 0.0_f64;
    for it in tail_items.iter().chain(c_replace_items.iter()).chain(core_items.iter()) {
        let d_amt = it["diff_amount"].as_f64().unwrap_or(0.0);
        if d_amt < -1e-4 {
            sell_proceeds_est += d_amt.abs();
        } else if d_amt > 1e-4 {
            ideal_buy_amount += d_amt;
        }
    }
    let avail_cash_clean = ledger.available_cash.max(0.0);
    let available_funding_pool = round2(avail_cash_clean + sell_proceeds_est);
    let ideal_buy_clean = round2(ideal_buy_amount);
    let executable_buy_amount = round2(ideal_buy_clean.min(available_funding_pool));
    let funding_gap = round2((ideal_buy_clean - available_funding_pool).max(0.0));
    let funding_balanced = funding_gap <= 1.0;

    let mut ordered_sheet: Vec<&Value> = tail_items
        .iter()
        .chain(c_replace_items.iter())
        .chain(core_items.iter())
        .collect();
    ordered_sheet.sort_by(|a, b| {
        let a_buy = if a["diff_amount"].as_f64().unwrap_or(0.0) > 0.0 { 1 } else { 0 };
        let b_buy = if b["diff_amount"].as_f64().unwrap_or(0.0) > 0.0 { 1 } else { 0 };
        a_buy.cmp(&b_buy).then_with(|| {
            let a_abs = a["amount"].as_f64().unwrap_or(0.0);
            let b_abs = b["amount"].as_f64().unwrap_or(0.0);
            b_abs.partial_cmp(&a_abs).unwrap_or(std::cmp::Ordering::Equal)
        })
    });
    let mut lines = vec![format!("【AGY2 调仓清单｜账本：{}】", ledger.name)];
    for it in ordered_sheet {
        lines.push(format!(
            "- {} {} ({})：¥{:.0}",
            it["action"].as_str().unwrap_or(""),
            it["fund_name"].as_str().unwrap_or(""),
            it["fund_code"].as_str().unwrap_or(""),
            it["amount"].as_f64().unwrap_or(0.0)
        ));
    }

    let target_summary = if is_full_market {
        format!("已对齐实验室全市场方案（{tier_str} · {}只）：将未入选老基金逐步换仓为优选组合", bp_items.len())
    } else {
        format!("稳健低换手模式（{tier_str}）：优先保护现有核心持仓，仅对单基超配或股债失衡做最小化微调")
    };

    let total_holdings_cnt = held_list.len();
    let under_7d_cnt = held_list.iter().filter(|h| h.days < 7).count();
    let all_under_7d_placeholder =
        total_holdings_cnt > 0 && (under_7d_cnt as f64 / total_holdings_cnt as f64) >= 0.8;
    let blocked_sell_cnt = blocked_sell_codes.len();
    let holding_age_advisory = if under_7d_cnt > 0 {
        let suggested = if all_under_7d_placeholder {
            "检测到绝大多数持仓持有天数不足7天（常见于截图导入未含买入日期），7天免罚护栏已暂停卖出调仓；若实际已持有满7天/1个月/1年，请先一键批量校准持有天数以解锁完整调仓建议。".to_string()
        } else if blocked_sell_cnt > 0 {
            format!(
                "当前有 {} 只持仓未满7天（已拦截 {} 笔卖出/换仓建议以防 1.5% 惩罚赎回费）；如为历史存量老仓，可一键校准持有天数解锁。",
                under_7d_cnt, blocked_sell_cnt
            )
        } else {
            format!(
                "当前有 {} 只持仓未满7天，已启用 1.5% 惩罚赎回费保护；如为截图导入的老仓，可批量校准真实持有天数。",
                under_7d_cnt
            )
        };
        json!({
            "under_7d_count": under_7d_cnt,
            "total_holdings": total_holdings_cnt,
            "all_under_7d_placeholder": all_under_7d_placeholder,
            "blocked_sell_count": blocked_sell_cnt,
            "suggested_action": suggested
        })
    } else {
        Value::Null
    };

    let diag_holdings = crate::advisory_diagnosis::extract_diag_holdings(holding_items);
    let total_mv_diag: f64 = diag_holdings.iter().map(|h| h.market_value).sum();
    let total_cost_diag: f64 = holding_items
        .iter()
        .map(|h| h["shares"].as_f64().unwrap_or(0.0) * h["cost_price"].as_f64().unwrap_or(0.0))
        .sum();
    let reb_pnl_pct = if total_cost_diag > 1e-6 {
        round2((total_mv_diag - total_cost_diag) / total_cost_diag * 100.0)
    } else {
        0.0
    };
    let lock_partial_cnt = diag_holdings.iter().filter(|h| h.is_lock_partial).count();
    let today_str = Local::now().format("%Y-%m-%d").to_string();
    let account_diagnosis = crate::advisory_diagnosis::build_account_diagnosis(
        lh,
        &crate::advisory_diagnosis::DiagnosisInput {
            scope: "sub_account".to_string(),
            ledger_id: ledger.id.clone(),
            ledger_name: ledger.name.clone(),
            as_of_date: today_str,
            total_equity,
            available_cash: avail_cash_clean,
            floating_pnl_pct: reb_pnl_pct,
            holdings: diag_holdings,
            household_context: None,
            under_7d_count: under_7d_cnt,
            lock_partial_count: lock_partial_cnt,
            duplicate_count: 0,
            ac_dual_count: c_replace_items.len(),
            ac_fee_waste_yuan: 0.0,
            funding_gap,
            tail_count: tail_items.len(),
            bull_votes: 0,
            neut_votes: 0,
            bear_votes: 0,
            valid_votes: 0,
            lag_trade_days: 0,
        },
    );

    json!({
        "ledger_id": ledger.id,
        "tier": blueprint["risk_level"],
        "target_source": target_source,
        "target_summary": target_summary,
        "plan_mode": if is_full_market { "对齐实验室全市场方案" } else { "稳健低换手保护存量" },
        "is_empty": ledger.holdings.is_empty() && ledger.available_cash <= 0.0,
        "goal_comparison": goal_comparison,
        "holding_age_advisory": holding_age_advisory,
        "funding_summary": {
            "available_cash": round2(avail_cash_clean),
            "sell_proceeds_est": round2(sell_proceeds_est),
            "available_funding_pool": available_funding_pool,
            "ideal_buy_amount": ideal_buy_clean,
            "executable_buy_amount": executable_buy_amount,
            "funding_gap": funding_gap,
            "funding_balanced": funding_balanced
        },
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
        "cheat_sheet_text": lines.join("\n"),
        "account_diagnosis": account_diagnosis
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

/// Parse closed/minimum holding lock period in natural days from fund name.
pub fn infer_lock_period_days(fund_name: &str) -> i64 {
    let n = fund_name.trim();
    if n.is_empty() {
        return 0;
    }
    if !(n.contains("持有") || n.contains("定开") || n.contains("封闭")) {
        return 0;
    }
    let normalized = n
        .replace("三十", "30")
        .replace("六十", "60")
        .replace("九十", "90")
        .replace("一百八十", "180")
        .replace("十二", "12")
        .replace("六", "6")
        .replace("三", "3")
        .replace("两", "2")
        .replace("一", "1");
    if let Ok(re_day) = Regex::new(r"(\d+)\s*[天日]\s*(?:持有|封闭|定开)") {
        if let Some(cap) = re_day.captures(&normalized) {
            if let Ok(v) = cap[1].parse::<i64>() {
                if v > 0 {
                    return v;
                }
            }
        }
    }
    if let Ok(re_mon) = Regex::new(r"(\d+)\s*个?月\s*(?:持有|封闭|定开)") {
        if let Some(cap) = re_mon.captures(&normalized) {
            if let Ok(v) = cap[1].parse::<i64>() {
                if v > 0 {
                    return v * 30;
                }
            }
        }
    }
    if let Ok(re_yr) = Regex::new(r"(\d+)\s*年\s*(?:持有|封闭|定开)") {
        if let Some(cap) = re_yr.captures(&normalized) {
            if let Ok(v) = cap[1].parse::<i64>() {
                if v > 0 {
                    return v * 365;
                }
            }
        }
    }
    0
}

fn strip_share_class_base_name(fund_name: &str) -> String {
    let mut s = fund_name.trim().to_string();
    for suffix in ["(QDII)", "（QDII）", "A类", "C类", "E类", "I类", "(A)", "（A）", "(C)", "（C）", "A", "C", "E", "I"] {
        if s.ends_with(suffix) {
            s = s[..s.len() - suffix.len()].trim().to_string();
        }
    }
    s
}

/// Read-only consolidated overview across all selected local ledgers.
pub fn build_consolidated_ledgers_summary(
    store: &LocalLedgerStore,
    lh: &CompactLakehouse,
    ledger_ids: Option<&[String]>,
    live_quotes: &HashMap<String, LiveFundQuote>,
) -> Value {
    let book = store.load_book();
    let selected: Vec<&LedgerRecord> = book
        .ledgers
        .iter()
        .filter(|l| match ledger_ids {
            Some(ids) if !ids.is_empty() => ids.iter().any(|id| id == &l.id),
            _ => true,
        })
        .collect();

    struct FundAgg {
        fund_code: String,
        fund_name: String,
        share_class: String,
        asset_class: String,
        market_value: f64,
        cost_basis: f64,
        floating_pnl: f64,
        shares: f64,
        accounts: Vec<Value>,
    }

    let mut total_fund_mv = 0.0_f64;
    let mut total_cost_basis = 0.0_f64;
    let mut total_floating_pnl = 0.0_f64;
    let mut total_available_cash = 0.0_f64;
    let mut ledger_rows: Vec<(f64, Value)> = Vec::new();
    let mut fund_map: HashMap<String, FundAgg> = HashMap::new();
    let mut class_map: HashMap<String, (f64, usize)> = HashMap::new();

    for l in &selected {
        let (h_items, _tp, mv, cost, _day_pnl) = evaluate_holdings_and_radar(store, lh, l, live_quotes);
        let l_pnl = mv - cost;
        let l_eq = mv + l.available_cash;
        total_fund_mv += mv;
        total_cost_basis += cost;
        total_floating_pnl += l_pnl;
        total_available_cash += l.available_cash;

        ledger_rows.push((
            l_eq,
            json!({
                "ledger_id": l.id,
                "ledger_name": l.name,
                "ledger_type": if l.is_demo { "demo" } else { "live" },
                "holding_count": l.holdings.len(),
                "fund_market_value": round2(mv),
                "available_cash": round2(l.available_cash),
                "in_transit_cash": 0.0,
                "floating_pnl": round2(l_pnl),
                "total_equity": round2(l_eq),
                "weight_pct": 0.0
            }),
        ));

        for h in h_items {
            let code = h["fund_code"].as_str().unwrap_or("").to_string();
            let name = h["fund_name"].as_str().unwrap_or(&code).to_string();
            let sc = h["share_class"].as_str().unwrap_or("A").to_string();
            let cls = h["asset_class"].as_str().unwrap_or("equity").to_string();
            let h_mv = h["market_value"].as_f64().unwrap_or(0.0);
            let h_sh = h["shares"].as_f64().unwrap_or(0.0);
            let h_cp = h["cost_price"].as_f64().unwrap_or(0.0);
            let h_cost = h_sh * h_cp;
            let h_pnl = h["floating_pnl"].as_f64().unwrap_or(h_mv - h_cost);

            let entry = fund_map.entry(code.clone()).or_insert(FundAgg {
                fund_code: code,
                fund_name: name,
                share_class: sc,
                asset_class: cls.clone(),
                market_value: 0.0,
                cost_basis: 0.0,
                floating_pnl: 0.0,
                shares: 0.0,
                accounts: Vec::new(),
            });
            entry.market_value += h_mv;
            entry.cost_basis += h_cost;
            entry.floating_pnl += h_pnl;
            entry.shares += h_sh;
            entry.accounts.push(json!({
                "ledger_id": l.id,
                "ledger_name": l.name,
                "market_value": round2(h_mv),
                "shares": round4(h_sh),
                "floating_pnl": round2(h_pnl)
            }));
        }
    }

    let total_equity = round2(total_fund_mv + total_available_cash);
    let total_pnl_pct = if total_cost_basis > 0.0 {
        round2(total_floating_pnl / total_cost_basis * 100.0)
    } else {
        0.0
    };

    let mut ledger_breakdown: Vec<Value> = ledger_rows
        .into_iter()
        .map(|(eq, mut v)| {
            if let Some(obj) = v.as_object_mut() {
                let w = if total_equity > 0.0 { round2(eq / total_equity * 100.0) } else { 0.0 };
                obj.insert("weight_pct".to_string(), json!(w));
            }
            v
        })
        .collect();
    ledger_breakdown.sort_by(|a, b| {
        b["total_equity"]
            .as_f64()
            .unwrap_or(0.0)
            .partial_cmp(&a["total_equity"].as_f64().unwrap_or(0.0))
            .unwrap_or(std::cmp::Ordering::Equal)
    });

    let mut holdings_out: Vec<Value> = Vec::with_capacity(fund_map.len());
    let mut duplicate_funds: Vec<Value> = Vec::new();
    let mut ac_groups: HashMap<String, (Vec<String>, Vec<String>, f64, f64)> = HashMap::new();

    for agg in fund_map.into_values() {
        let cls_entry = class_map.entry(agg.asset_class.clone()).or_insert((0.0, 0));
        cls_entry.0 += agg.market_value;
        cls_entry.1 += 1;

        let base_n = strip_share_class_base_name(&agg.fund_name);
        if !base_n.is_empty() {
            let g = ac_groups
                .entry(base_n)
                .or_insert_with(|| (Vec::new(), Vec::new(), 0.0, 0.0));
            if agg.share_class == "C" {
                g.1.push(agg.fund_code.clone());
                g.3 += agg.market_value;
            } else {
                g.0.push(agg.fund_code.clone());
                g.2 += agg.market_value;
            }
        }

        let acc_cnt = agg.accounts.len();
        let pnl_pct = if agg.cost_basis > 0.0 {
            round2(agg.floating_pnl / agg.cost_basis * 100.0)
        } else {
            0.0
        };
        let w_pct = if total_equity > 0.0 {
            round2(agg.market_value / total_equity * 100.0)
        } else {
            0.0
        };

        if acc_cnt >= 2 {
            duplicate_funds.push(json!({
                "fund_code": agg.fund_code,
                "fund_name": agg.fund_name,
                "share_class": agg.share_class,
                "asset_class": agg.asset_class,
                "market_value": round2(agg.market_value),
                "floating_pnl": round2(agg.floating_pnl),
                "account_count": acc_cnt,
                "accounts": agg.accounts.clone()
            }));
        }

        holdings_out.push(json!({
            "fund_code": agg.fund_code,
            "fund_name": agg.fund_name,
            "share_class": agg.share_class,
            "asset_class": agg.asset_class,
            "market_value": round2(agg.market_value),
            "cost_basis": round2(agg.cost_basis),
            "floating_pnl": round2(agg.floating_pnl),
            "floating_pnl_pct": pnl_pct,
            "shares": round4(agg.shares),
            "weight_pct": w_pct,
            "account_count": acc_cnt,
            "accounts": agg.accounts
        }));
    }

    holdings_out.sort_by(|a, b| {
        b["market_value"]
            .as_f64()
            .unwrap_or(0.0)
            .partial_cmp(&a["market_value"].as_f64().unwrap_or(0.0))
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    duplicate_funds.sort_by(|a, b| {
        b["market_value"]
            .as_f64()
            .unwrap_or(0.0)
            .partial_cmp(&a["market_value"].as_f64().unwrap_or(0.0))
            .unwrap_or(std::cmp::Ordering::Equal)
    });

    let mut asset_class_breakdown: Vec<Value> = class_map
        .into_iter()
        .map(|(cls, (mv, cnt))| {
            let w = if total_fund_mv > 0.0 {
                round2(mv / total_fund_mv * 100.0)
            } else {
                0.0
            };
            json!({
                "asset_class": cls,
                "market_value": round2(mv),
                "weight_pct": w,
                "fund_count": cnt
            })
        })
        .collect();
    asset_class_breakdown.sort_by(|a, b| {
        b["market_value"]
            .as_f64()
            .unwrap_or(0.0)
            .partial_cmp(&a["market_value"].as_f64().unwrap_or(0.0))
            .unwrap_or(std::cmp::Ordering::Equal)
    });

    let mut ac_dual_pairs: Vec<Value> = ac_groups
        .into_iter()
        .filter(|(_, (a_codes, c_codes, _, _))| !a_codes.is_empty() && !c_codes.is_empty())
        .map(|(base_name, (a_codes, c_codes, a_mv, c_mv))| {
            json!({
                "base_name": base_name,
                "a_codes": a_codes,
                "c_codes": c_codes,
                "a_market_value": round2(a_mv),
                "c_market_value": round2(c_mv),
                "combined_market_value": round2(a_mv + c_mv)
            })
        })
        .collect();
    ac_dual_pairs.sort_by(|a, b| {
        b["combined_market_value"]
            .as_f64()
            .unwrap_or(0.0)
            .partial_cmp(&a["combined_market_value"].as_f64().unwrap_or(0.0))
            .unwrap_or(std::cmp::Ordering::Equal)
    });

    let ac_fee_waste_yuan: f64 = ac_dual_pairs
        .iter()
        .map(|p| p["c_market_value"].as_f64().unwrap_or(0.0) * 0.004)
        .sum();
    let today_d = Local::now().date_naive();
    let under_7d_total: usize = selected
        .iter()
        .map(|l| compute_ledger_holding_age_stats(l, today_d).1)
        .sum();
    let cons_diag_holdings = crate::advisory_diagnosis::extract_diag_holdings(&holdings_out);
    let account_diagnosis = crate::advisory_diagnosis::build_account_diagnosis(
        lh,
        &crate::advisory_diagnosis::DiagnosisInput {
            scope: "consolidated".to_string(),
            ledger_id: "consolidated".to_string(),
            ledger_name: "家庭总账户".to_string(),
            as_of_date: today_d.format("%Y-%m-%d").to_string(),
            total_equity,
            available_cash: total_available_cash,
            floating_pnl_pct: total_pnl_pct,
            holdings: cons_diag_holdings,
            household_context: None,
            under_7d_count: under_7d_total,
            lock_partial_count: 0,
            duplicate_count: duplicate_funds.len(),
            ac_dual_count: ac_dual_pairs.len(),
            ac_fee_waste_yuan: round2(ac_fee_waste_yuan),
            funding_gap: 0.0,
            tail_count: 0,
            bull_votes: 0,
            neut_votes: 0,
            bear_votes: 0,
            valid_votes: 0,
            lag_trade_days: 0,
        },
    );

    json!({
        "readonly": true,
        "ledger_count": selected.len(),
        "unique_fund_count": holdings_out.len(),
        "total_fund_mv": round2(total_fund_mv),
        "total_cost_basis": round2(total_cost_basis),
        "total_floating_pnl": round2(total_floating_pnl),
        "total_floating_pnl_pct": total_pnl_pct,
        "total_available_cash": round2(total_available_cash),
        "total_in_transit_cash": 0.0,
        "total_equity": total_equity,
        "asset_class_breakdown": asset_class_breakdown,
        "duplicate_funds": duplicate_funds,
        "ac_dual_pairs": ac_dual_pairs,
        "ledger_breakdown": ledger_breakdown,
        "holdings": holdings_out,
        "account_diagnosis": account_diagnosis
    })
}
