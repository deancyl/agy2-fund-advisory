use crate::briefing;
use crate::compact_bundle::CompactLakehouse;
use crate::ledger_store::{
    build_consolidated_ledgers_summary, build_cutoff_brief, build_rebalance_plan,
    compute_dynamic_stress_test, compute_ledger_holding_age_stats,
    compute_three_way_attribution_local, effective_holding_days_and_batches,
    evaluate_holdings_and_radar, evaluate_structured_events_local, humanize_backup_reason,
    infer_share_class, parse_smart_text_holdings, seed_opening_cashflow, summarize_cashflows,
    CashflowEntry, HoldingBatch, HoldingEntry, LedgerRecord, LocalLedgerStore, WatchlistItem,
};
use crate::live_net::{self, LiveFundQuote, RemoteSyncOutcome};
use crate::quant_engine::{
    build_fund_detail, build_staged_entry_plan, compute_fund_stats, round1, round2, round4,
    solve_portfolio_and_curves, SolveRequest,
};
use crate::trade_calendar::TradeCalendar;
use chrono::{Duration as ChronoDuration, Local, NaiveDate};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::path::PathBuf;
use std::sync::Mutex;
use std::time::{Duration, Instant};
use url::Url;

pub struct Agy2Engine {
    pub lakehouse: Mutex<CompactLakehouse>,
    pub store: LocalLedgerStore,
    jobs: Mutex<HashMap<String, Value>>,
    quote_cache: Mutex<(Option<Instant>, HashMap<String, LiveFundQuote>)>,
    allow_network: bool,
}

impl Agy2Engine {
    pub fn from_tar_gz_bytes(raw: &[u8], data_dir: PathBuf) -> Result<Self, String> {
        let store = LocalLedgerStore::new(data_dir.clone())?;
        let user_bundle = data_dir.join("agy2-mobile-compact-v1.tar.gz");
        let lh = if user_bundle.exists() {
            CompactLakehouse::from_tar_gz_path(&user_bundle)
                .or_else(|_| CompactLakehouse::from_tar_gz_bytes(raw))?
        } else {
            CompactLakehouse::from_tar_gz_bytes(raw)?
        };
        let cal = TradeCalendar::from_dates(&lh.meta.trade_calendar);
        cal.persist_to_data_dir(&data_dir);
        Ok(Self {
            lakehouse: Mutex::new(lh),
            store,
            jobs: Mutex::new(HashMap::new()),
            quote_cache: Mutex::new((None, HashMap::new())),
            allow_network: true,
        })
    }

    pub fn with_network(mut self, enabled: bool) -> Self {
        self.allow_network = enabled;
        self
    }

    fn get_live_quotes_for(&self, codes: &[String], force: bool) -> HashMap<String, LiveFundQuote> {
        if !self.allow_network || codes.is_empty() {
            return HashMap::new();
        }
        let ttl = Duration::from_secs(90);
        if !force {
            if let Ok(guard) = self.quote_cache.lock() {
                if let Some(ts) = guard.0 {
                    if ts.elapsed() < ttl && codes.iter().all(|c| guard.1.contains_key(c)) {
                        return guard.1.clone();
                    }
                }
            }
        }
        let cutoff = self
            .lakehouse
            .lock()
            .ok()
            .map(|lh| TradeCalendar::from_dates(&lh.meta.trade_calendar).current_cn_completed_trade_date())
            .unwrap_or_else(|| TradeCalendar::from_dates(&[]).current_cn_completed_trade_date());
        let fetched = live_net::fetch_batch_fund_quotes_with_cutoff(codes, &cutoff);
        if !fetched.is_empty() {
            self.store.ingest_valuation_quotes(&fetched);
            if let Ok(mut guard) = self.quote_cache.lock() {
                for (k, v) in &fetched {
                    guard.1.insert(k.clone(), v.clone());
                }
                guard.0 = Some(Instant::now());
                return guard.1.clone();
            }
        }
        self.quote_cache
            .lock()
            .map(|g| g.1.clone())
            .unwrap_or_default()
    }

    fn quotes_for_ledger(&self, ledger: &LedgerRecord, force: bool) -> HashMap<String, LiveFundQuote> {
        let codes: Vec<String> = ledger.holdings.keys().cloned().collect();
        self.get_live_quotes_for(&codes, force)
    }

    pub fn update_bundle_bytes(&self, raw: &[u8], expected_sha256: Option<&str>) -> Result<Value, String> {
        let new_lh = CompactLakehouse::from_tar_gz_bytes(raw)?;
        if let Some(exp) = expected_sha256 {
            let exp_clean = exp.trim().to_ascii_lowercase();
            if !exp_clean.is_empty() && new_lh.sha256_hex != exp_clean {
                return Err(format!(
                    "SHA256 校验失败: got {}, expected {}",
                    new_lh.sha256_hex, exp_clean
                ));
            }
        }
        let target = self.store.data_dir.join("agy2-mobile-compact-v1.tar.gz");
        let tmp = self.store.data_dir.join("agy2-mobile-compact-v1.tar.gz.tmp");
        std::fs::write(&tmp, raw).map_err(|e| format!("Failed to write bundle tmp: {e}"))?;
        std::fs::rename(&tmp, &target).map_err(|e| format!("Failed to commit bundle: {e}"))?;

        let latest_date = new_lh.meta.end_date.clone();
        let n_funds = new_lh.meta.n_funds;
        let cal = TradeCalendar::from_dates(&new_lh.meta.trade_calendar);
        cal.persist_to_data_dir(&self.store.data_dir);
        let mut guard = self.lakehouse.lock().map_err(|_| "Lakehouse lock poisoned")?;
        *guard = new_lh;

        Ok(json!({
            "status": "updated",
            "sync_channel": "mobile_compact_tar_gz",
            "latest_date": latest_date,
            "fund_count": n_funds
        }))
    }

    pub fn dispatch(&self, method: &str, raw_url: &str, body_str: Option<&str>) -> Result<Value, String> {
        let full = if raw_url.starts_with("http://") || raw_url.starts_with("https://") {
            raw_url.to_string()
        } else {
            format!("http://local.agy2{}", if raw_url.starts_with('/') { raw_url.to_string() } else { format!("/{raw_url}") })
        };
        let parsed = Url::parse(&full).map_err(|e| format!("Invalid route URL {raw_url}: {e}"))?;
        let path = parsed.path().trim_end_matches('/');
        let params: HashMap<String, String> = parsed
            .query_pairs()
            .map(|(k, v)| (k.into_owned(), v.into_owned()))
            .collect();
        let body: Value = match body_str {
            Some(s) if !s.trim().is_empty() => serde_json::from_str(s).unwrap_or(Value::Null),
            _ => Value::Null,
        };
        let m = method.to_ascii_uppercase();

        // Handle sync_daily before taking lakehouse read lock so we can hot-reload on update!
        if m == "POST" && path == "/api/v1/lakehouse/sync_daily" {
            let (cur_date, cur_sha, cur_n_funds) = {
                let lh = self.lakehouse.lock().map_err(|_| "Lakehouse lock poisoned")?;
                (lh.meta.end_date.clone(), lh.sha256_hex.clone(), lh.meta.n_funds)
            };
            if !self.allow_network {
                return Ok(json!({
                    "status": "up_to_date",
                    "sync_channel": "offline_local_bundle",
                    "source": "agy2-mobile-compact-v1.tar.gz",
                    "updated_dates": 0,
                    "latest_date": cur_date,
                    "message": format!("离线模式保留本地数据包（{} 只基金，截至 {}）", cur_n_funds, cur_date),
                    "requests_used": 0
                }));
            }
            return match live_net::fetch_remote_compact_bundle(&cur_date, &cur_sha) {
                Ok(RemoteSyncOutcome::UpToDate { latest_trade_date, mirror }) => Ok(json!({
                    "status": "up_to_date",
                    "sync_channel": format!("data-latest ({mirror})"),
                    "source": "agy2-mobile-compact-v1.tar.gz",
                    "updated_dates": 0,
                    "latest_date": latest_trade_date,
                    "message": format!("本地湖仓已是最新（截至 {}，校验源 {}）", latest_trade_date, mirror),
                    "requests_used": 1
                })),
                Ok(RemoteSyncOutcome::Downloaded { bytes, expected_sha256, latest_trade_date, mirror }) => {
                    let res = self.update_bundle_bytes(&bytes, expected_sha256.as_deref())?;
                    Ok(json!({
                        "status": "updated",
                        "sync_channel": format!("data-latest ({mirror})"),
                        "source": "agy2-mobile-compact-v1.tar.gz",
                        "updated_dates": 1,
                        "latest_date": res["latest_date"].as_str().unwrap_or(&latest_trade_date),
                        "message": format!("已通过 {} 完成云端热更新与 SHA256 校验（最新净值 {}）", mirror, res["latest_date"].as_str().unwrap_or(&latest_trade_date)),
                        "requests_used": 2
                    }))
                }
                Err(err_msg) => Ok(json!({
                    "status": "fallback_local",
                    "sync_channel": "local_bundle",
                    "source": "agy2-mobile-compact-v1.tar.gz",
                    "updated_dates": 0,
                    "latest_date": cur_date,
                    "message": err_msg,
                    "requests_used": 0
                })),
            };
        }

        let lh = self.lakehouse.lock().map_err(|_| "Lakehouse lock poisoned")?;

        match (m.as_str(), path) {
            ("GET", "/api/v1/health") => Ok(json!({
                "status": "ok",
                "version": "2.9.7",
                "engine": "rust_full_quant_core",
                "fund_count": lh.meta.n_funds,
                "latest_date": lh.meta.end_date,
                "web_dist_ready": true
            })),

            ("GET", "/api/v1/lakehouse/status") => {
                let active_cnt = lh.meta.funds.iter().filter(|f| !f.is_index_eligible).count();
                let idx_cnt = lh.meta.funds.iter().filter(|f| f.is_index_eligible).count();
                let completed_td = TradeCalendar::from_dates(&lh.meta.trade_calendar)
                    .current_cn_completed_trade_date();
                let needs_sync = !lh.meta.end_date.is_empty()
                    && !completed_td.is_empty()
                    && lh.meta.end_date.as_str() < completed_td.as_str();
                Ok(json!({
                    "status": "ready",
                    "synced_at": lh.meta.end_date,
                    "latest_date": lh.meta.end_date,
                    "latest_completed_trade_date": completed_td,
                    "needs_sync": needs_sync,
                    "start_date": lh.meta.start_date,
                    "trading_days": lh.meta.n_dates,
                    "elite_fund_count": lh.meta.n_funds,
                    "active_fund_count": active_cnt,
                    "index_eligible_count": idx_cnt,
                    "daily_sync_at": lh.meta.end_date,
                    "bucket_counts": lh.bucket_counts()
                }))
            }

            ("GET", "/api/v1/ledgers") => {
                let book = self.store.load_book();
                let all_codes: Vec<String> = book
                    .ledgers
                    .iter()
                    .flat_map(|l| l.holdings.keys().cloned())
                    .collect();
                let live_q = self.get_live_quotes_for(&all_codes, false);
                let items: Vec<Value> = book
                    .ledgers
                    .iter()
                    .map(|l| {
                        let (_, _, mv, _, _) = evaluate_holdings_and_radar(&self.store, &lh, l, &live_q);
                        json!({
                            "id": l.id,
                            "name": l.name,
                            "description": l.description,
                            "is_demo": l.is_demo,
                            "is_protected": l.id == "my_ledger" || l.is_demo,
                            "holding_count": l.holdings.len(),
                            "available_cash": round2(l.available_cash),
                            "total_equity": round2(mv + l.available_cash),
                            "is_active": l.id == book.active_ledger_id
                        })
                    })
                    .collect();
                Ok(json!({
                    "active_ledger_id": book.active_ledger_id,
                    "count": items.len(),
                    "items": items
                }))
            }

            ("GET", "/api/v1/ledgers/consolidated") => {
                let ids: Option<Vec<String>> = params.get("ledger_ids").map(|raw| {
                    raw.split(',')
                        .map(|s| s.trim().to_string())
                        .filter(|s| !s.is_empty())
                        .collect()
                });
                let book = self.store.load_book();
                let mut all_quotes: HashMap<String, LiveFundQuote> = HashMap::new();
                for l in &book.ledgers {
                    if let Some(ref fids) = ids {
                        if !fids.is_empty() && !fids.contains(&l.id) {
                            continue;
                        }
                    }
                    for (k, v) in self.quotes_for_ledger(l, false) {
                        all_quotes.insert(k, v);
                    }
                }
                Ok(build_consolidated_ledgers_summary(
                    &self.store,
                    &lh,
                    ids.as_deref(),
                    &all_quotes,
                ))
            }

            ("POST", "/api/v1/ledgers/active") => {
                let target = body["ledger_id"].as_str().unwrap_or("").to_string();
                let mut book = self.store.load_book();
                if book.ledgers.iter().any(|l| l.id == target) {
                    book.active_ledger_id = target.clone();
                    self.store.save_book(&book, None)?;
                    Ok(json!({"active_ledger_id": target, "switched": true}))
                } else {
                    Err("指定账本不存在".to_string())
                }
            }

            ("POST", "/api/v1/ledgers") => {
                let name = body["name"].as_str().unwrap_or("新账本").trim().to_string();
                if name.is_empty() {
                    return Err("账本名称不能为空".to_string());
                }
                let desc = body["description"]
                    .as_str()
                    .filter(|s| !s.trim().is_empty())
                    .unwrap_or("本地新建私有账本")
                    .to_string();
                let cash = round2(body["initial_cash"].as_f64().unwrap_or(0.0).max(0.0));
                let mut book = self.store.load_book();
                let mut ts = Local::now().timestamp_millis();
                let mut id = format!("ledger_{ts}");
                while book.ledgers.iter().any(|l| l.id == id) {
                    ts += 1;
                    id = format!("ledger_{ts}");
                }
                book.ledgers.push(LedgerRecord {
                    id: id.clone(),
                    name: name.clone(),
                    description: desc,
                    is_demo: false,
                    default_tier: None,
                    available_cash: cash,
                    holdings: HashMap::new(),
                });
                book.active_ledger_id = id.clone();
                let snap_id = self.store.save_book_with_snapshot(&book, "create_ledger")?;
                Ok(json!({
                    "ledger_id": id,
                    "name": name,
                    "available_cash": cash,
                    "created": true,
                    "undo_snapshot_id": snap_id
                }))
            }

            ("PATCH", p) if p.starts_with("/api/v1/ledgers/") => {
                let lid = p.trim_start_matches("/api/v1/ledgers/").trim().to_string();
                let mut book = self.store.load_book();
                let Some(target) = book.ledgers.iter_mut().find(|l| l.id == lid) else {
                    return Err(format!("账本不存在: {lid}"));
                };
                if let Some(n) = body["name"].as_str().map(|s| s.trim()).filter(|s| !s.is_empty()) {
                    target.name = n.to_string();
                }
                if let Some(d) = body["description"].as_str() {
                    target.description = d.trim().to_string();
                }
                if let Some(c) = body["available_cash"].as_f64() {
                    target.available_cash = round2(c.max(0.0));
                }
                let updated_name = target.name.clone();
                let updated_desc = target.description.clone();
                let snap_id = self.store.save_book_with_snapshot(&book, &format!("update_ledger_{lid}"))?;
                Ok(json!({
                    "ledger_id": lid,
                    "name": updated_name,
                    "description": updated_desc,
                    "updated": true,
                    "undo_snapshot_id": snap_id,
                    "undo_summary": format!("已更新账本「{}」", updated_name)
                }))
            }

            ("DELETE", p) if p.starts_with("/api/v1/ledgers/") => {
                let lid = p.trim_start_matches("/api/v1/ledgers/").trim().to_string();
                let mut book = self.store.load_book();
                if lid == "my_ledger" || book.ledgers.len() <= 1 {
                    return Err("主实盘账本受物理保护，禁止删除".to_string());
                }
                let Some(pos) = book.ledgers.iter().position(|l| l.id == lid) else {
                    return Err(format!("账本不存在: {lid}"));
                };
                if book.ledgers[pos].is_demo {
                    return Err("演示账本受保护，禁止删除".to_string());
                }
                let del_name = book.ledgers[pos].name.clone();
                book.ledgers.remove(pos);
                if book.active_ledger_id == lid {
                    book.active_ledger_id = book.ledgers[0].id.clone();
                }
                let new_active = book.active_ledger_id.clone();
                let snap_id = self.store.save_book_with_snapshot(&book, &format!("delete_ledger_{lid}"))?;
                Ok(json!({
                    "ledger_id": lid,
                    "deleted": true,
                    "active_ledger_id": new_active,
                    "undo_snapshot_id": snap_id,
                    "undo_summary": format!("已删除账本「{}」", del_name)
                }))
            }

            ("POST", p) if p.starts_with("/api/v1/ledgers/") && p.ends_with("/clone") => {
                let lid = p
                    .trim_start_matches("/api/v1/ledgers/")
                    .trim_end_matches("/clone")
                    .trim()
                    .to_string();
                let mut book = self.store.load_book();
                let Some(src) = book.ledgers.iter().find(|l| l.id == lid).cloned() else {
                    return Err(format!("源账本不存在: {lid}"));
                };
                let target_name = body["target_name"]
                    .as_str()
                    .map(|s| s.trim())
                    .filter(|s| !s.is_empty())
                    .map(|s| s.to_string())
                    .unwrap_or_else(|| format!("{} (副本)", src.name));
                let mut ts = Local::now().timestamp_millis();
                let mut new_id = format!("ledger_{ts}");
                while book.ledgers.iter().any(|l| l.id == new_id) {
                    ts += 1;
                    new_id = format!("ledger_{ts}");
                }
                book.ledgers.push(LedgerRecord {
                    id: new_id.clone(),
                    name: target_name.clone(),
                    description: format!("克隆自「{}」", src.name),
                    is_demo: false,
                    default_tier: src.default_tier.clone(),
                    available_cash: src.available_cash,
                    holdings: src.holdings,
                });
                book.active_ledger_id = new_id.clone();
                self.store.save_book(&book, Some("clone_ledger"))?;
                Ok(json!({"ledger_id": new_id, "name": target_name, "cloned": true}))
            }

            ("GET", "/api/v1/overview") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let force = params.get("force").map(|s| s == "true").unwrap_or(false);
                let live_q = self.quotes_for_ledger(ledger, force);
                let (h_items, tp_sum, mv, cost, day_pnl) = evaluate_holdings_and_radar(&self.store, &lh, ledger, &live_q);
                let total_eq = round2(mv + ledger.available_cash);
                let cum_pnl = round2(mv - cost);
                let cum_pnl_pct = if cost > 0.0 { round2(cum_pnl / cost * 100.0) } else { 0.0 };
                let prev_mv = mv - day_pnl;
                let day_pnl_pct = if prev_mv > 0.01 { round2(day_pnl / prev_mv * 100.0) } else { 0.0 };

                let mut idx_map = self.compute_proxy_indices(&lh);
                let mut live_indices_ok = false;
                if self.allow_network {
                    let live_idx = live_net::fetch_live_index_quotes();
                    if !live_idx.is_empty() {
                        live_indices_ok = true;
                        if let Some(obj) = idx_map.as_object_mut() {
                            for (k, v) in live_idx {
                                obj.insert(k, v);
                            }
                        }
                    }
                }
                let (_votes, bull_c, neut_c, bear_c, valid_c, breadth_pct) = self.compute_ten_dim_votes(&lh);
                let top_alert = h_items.iter().find_map(|h| {
                    let st = h["take_profit"]["status"].as_str().unwrap_or("");
                    if st == "LOCK_PARTIAL" {
                        Some(json!({
                            "level": "high",
                            "dimension": "移动止盈雷达",
                            "title": format!("{} 触发移动锁盈", h["fund_name"].as_str().unwrap_or("")),
                            "action": h["take_profit"]["action_tip"].as_str().unwrap_or("")
                        }))
                    } else if st == "HOLD_PENALTY" {
                        Some(json!({
                            "level": "medium",
                            "dimension": "7天免罚守卫",
                            "title": format!("{} 持有未满 7 天", h["fund_name"].as_str().unwrap_or("")),
                            "action": "避免短期赎回触发 1.5% 惩罚性费率"
                        }))
                    } else {
                        None
                    }
                });

                let all_holdings_official = !h_items.is_empty()
                    && h_items.iter().all(|h| h["is_official_nav"].as_bool().unwrap_or(false));
                let bull_ratio = if valid_c > 0 { bull_c as f64 / valid_c as f64 } else { 0.0 };
                let bear_ratio = if valid_c > 0 { bear_c as f64 / valid_c as f64 } else { 0.0 };
                let lock_c = tp_sum["lock_count"].as_u64().unwrap_or(0);
                let (verdict_label, action_tag, regime_label, detail_expl) = if lock_c > 0 {
                    (
                        "持仓触发移动锁盈 · 逢高分批兑现",
                        "分批止盈",
                        "锁盈防守",
                        format!(
                            "量化信号 {} 多 / {} 中 / {} 空（有效 {}/10 维，全市场宽度 {:.0}%），您有 {} 只持仓已触发移动锁盈线，建议优先分批落袋守住收益。",
                            bull_c, neut_c, bear_c, valid_c, breadth_pct, lock_c
                        ),
                    )
                } else if valid_c == 0 {
                    (
                        "数据不足 · 暂不计票",
                        "观望等待",
                        "数据不足",
                        "有效宏观与市场维度不足，暂不给出仓位方向倾斜建议。".to_string(),
                    )
                } else if bull_ratio >= 0.6 {
                    (
                        "多头共振占优 · 均衡分批布局",
                        "逢低分批",
                        "偏多进攻",
                        format!(
                            "量化宏观投票显著偏多（{} 多 / {} 中 / {} 空，有效 {}/10 维，全市场宽度 {:.0}%），建议按目标风险档位分批建仓，搭配红利与短债控制波动。",
                            bull_c, neut_c, bear_c, valid_c, breadth_pct
                        ),
                    )
                } else if bear_ratio >= 0.5 {
                    (
                        "风控防御优先 · 严控回撤守底仓",
                        "防守减波",
                        "偏空防守",
                        format!(
                            "量化宏观投票偏谨慎（{} 多 / {} 中 / {} 空，有效 {}/10 维，全市场宽度 {:.0}%），建议提高纯债/红利防御比例，切忌单笔重仓追高。",
                            bull_c, neut_c, bear_c, valid_c, breadth_pct
                        ),
                    )
                } else {
                    (
                        "震荡结构分歧 · 纪律定投控回撤",
                        "均衡分批",
                        "均衡震荡",
                        format!(
                            "量化宏观投票呈结构分歧（{} 多 / {} 中 / {} 空，有效 {}/10 维，全市场宽度 {:.0}%），建议坚守宽基+红利+纯债均衡配置，不追短期热点。",
                            bull_c, neut_c, bear_c, valid_c, breadth_pct
                        ),
                    )
                };

                let today_d = Local::now().date_naive();
                let lh_end = NaiveDate::parse_from_str(lh.meta.end_date.trim(), "%Y-%m-%d").ok();
                let lag_trade_days: i64 = match lh_end {
                    Some(d) => ((today_d - d).num_days() * 5 / 7).max(0),
                    None => 0,
                };
                let lh_cov_pct: Option<f64> = if !ledger.holdings.is_empty() {
                    let hits = ledger
                        .holdings
                        .keys()
                        .filter(|c| lh.code_to_idx.contains_key(c.as_str()))
                        .count();
                    Some(round1(hits as f64 / ledger.holdings.len() as f64 * 100.0))
                } else {
                    None
                };
                let mut missing_nav_codes: Vec<String> = ledger
                    .holdings
                    .keys()
                    .filter(|c| !lh.code_to_idx.contains_key(c.as_str()))
                    .cloned()
                    .collect();
                missing_nav_codes.sort();
                let (_, under_7d_count, all_under_7d_placeholder) =
                    compute_ledger_holding_age_stats(ledger, today_d);
                let mut degraded_reasons: Vec<String> = Vec::new();
                if lag_trade_days > 3 {
                    degraded_reasons.push(format!(
                        "离线湖仓数据滞后约 {} 个交易日（截至 {}）",
                        lag_trade_days, lh.meta.end_date
                    ));
                }
                if valid_c < 4 {
                    degraded_reasons.push(format!("十维投票仅 {}/10 有效维度", valid_c));
                }
                let is_degraded = !degraded_reasons.is_empty();

                let hh_ctx = crate::advisory_diagnosis::build_household_context(
                    &self.store,
                    &lh,
                    &book,
                    &ledger.id,
                    total_eq,
                    &live_q,
                );
                let diag_holdings = crate::advisory_diagnosis::extract_diag_holdings(&h_items);
                let account_diagnosis = crate::advisory_diagnosis::build_account_diagnosis(
                    &lh,
                    &crate::advisory_diagnosis::DiagnosisInput {
                        scope: "sub_account".to_string(),
                        ledger_id: ledger.id.clone(),
                        ledger_name: ledger.name.clone(),
                        as_of_date: today_d.format("%Y-%m-%d").to_string(),
                        total_equity: total_eq,
                        available_cash: ledger.available_cash,
                        floating_pnl_pct: cum_pnl_pct,
                        holdings: diag_holdings,
                        household_context: Some(hh_ctx),
                        under_7d_count,
                        lock_partial_count: lock_c as usize,
                        duplicate_count: 0,
                        ac_dual_count: 0,
                        ac_fee_waste_yuan: 0.0,
                        funding_gap: 0.0,
                        tail_count: 0,
                        bull_votes: bull_c,
                        neut_votes: neut_c,
                        bear_votes: bear_c,
                        valid_votes: valid_c,
                        lag_trade_days,
                    },
                );

                Ok(json!({
                    "ledger_id": ledger.id,
                    "total_equity": total_eq,
                    "available_cash": round2(ledger.available_cash),
                    "in_transit_cash": 0.0,
                    "holding_count": ledger.holdings.len(),
                    "today_est_pnl": day_pnl,
                    "today_est_pnl_pct": day_pnl_pct,
                    "cumulative_pnl": cum_pnl,
                    "cumulative_pnl_pct": cum_pnl_pct,
                    "is_official_nav": all_holdings_official,
                    "index_feed_status": if live_indices_ok { "live" } else { "offline" },
                    "market_verdict": {
                        "short_label": verdict_label,
                        "action_tag": action_tag,
                        "regime": regime_label,
                        "plan_mode": "balanced",
                        "detail_explanation": detail_expl,
                        "degraded": is_degraded,
                        "degraded_reasons": degraded_reasons,
                        "data_safety_note": if live_indices_ok {
                            format!("指数已联网更新 · 数据截至 {} 收盘 · 覆盖 {} 只基金", lh.meta.end_date, lh.meta.n_funds)
                        } else {
                            format!("数据截至 {} 收盘 · 覆盖 {} 只基金", lh.meta.end_date, lh.meta.n_funds)
                        }
                    },
                    "data_freshness": {
                        "snapshot_date": lh.meta.end_date,
                        "lakehouse_latest_date": lh.meta.end_date,
                        "latest_completed_trade_date": lh.meta.end_date,
                        "lag_trade_days": lag_trade_days,
                        "lakehouse_coverage_pct": lh_cov_pct,
                        "ten_dim_valid_count": valid_c
                    },
                    "indices": idx_map,
                    "data_health": {
                        "lakehouse_coverage_pct": lh_cov_pct,
                        "elite_coverage_pct": lh_cov_pct,
                        "user_holdings_nav_count": 0,
                        "missing_nav_codes": missing_nav_codes,
                        "under_7d_count": under_7d_count,
                        "all_under_7d_placeholder": all_under_7d_placeholder
                    },
                    "top_risk_alert": top_alert,
                    "account_diagnosis": account_diagnosis
                }))
            }

            ("POST", "/api/v1/quant/solve") => {
                let req = parse_solve_body(&body);
                let (blueprint, curves) = solve_portfolio_and_curves(&lh, &req);
                let job_id = format!("rust_job_{}", Local::now().timestamp_millis());
                let resp = json!({
                    "job_id": job_id,
                    "status": "done",
                    "progress_pct": 100,
                    "stage_text": "Rust 本地轻核求解完成",
                    "elapsed_ms": blueprint["solver_audit"]["compute_ms"],
                    "error": null,
                    "result": {
                        "blueprint": blueprint,
                        "backtest_curves": curves
                    }
                });
                if let Ok(mut jm) = self.jobs.lock() {
                    jm.insert(job_id.clone(), resp.clone());
                }
                let mut tw_map = serde_json::Map::new();
                if let Some(arr) = blueprint["items"].as_array() {
                    for it in arr {
                        if let Some(c) = it["fund_code"].as_str() {
                            tw_map.insert(c.to_string(), json!(round4(it["weight_pct"].as_f64().unwrap_or(0.0) / 100.0)));
                        }
                    }
                }
                let (_, bull_c, _, bear_c, valid_c, _) = self.compute_ten_dim_votes(&lh);
                let regime_lbl = if valid_c >= 5 && bull_c > bear_c + 1 {
                    "偏多进攻"
                } else if valid_c >= 5 && bear_c > bull_c + 1 {
                    "偏空防守"
                } else {
                    "均衡震荡"
                };
                self.store.append_forward_audit(json!({
                    "date": Local::now().format("%Y-%m-%d").to_string(),
                    "timestamp": Local::now().format("%Y-%m-%d %H:%M:%S").to_string(),
                    "market_regime": format!("{} · {}", req.risk_level, regime_lbl),
                    "verdict_action": req.model_id,
                    "hs300_point": Value::Null,
                    "target_weights": Value::Object(tw_map),
                    "tier": req.risk_level,
                    "model": req.model_id,
                    "universe_mode": req.universe_mode,
                    "target_return_pct": req.target_return_pct,
                    "horizon_months": req.horizon_months,
                    "fund_codes": blueprint["items"].as_array().map(|a| a.iter().filter_map(|x| x["fund_code"].as_str().map(|s| s.to_string())).collect::<Vec<_>>()).unwrap_or_default()
                }));
                Ok(resp)
            }

            ("GET", p) if p.starts_with("/api/v1/quant/solve/") => {
                let job_id = p.trim_start_matches("/api/v1/quant/solve/");
                if let Ok(jm) = self.jobs.lock() {
                    if let Some(v) = jm.get(job_id) {
                        return Ok(v.clone());
                    }
                }
                Err("求解任务已过期".to_string())
            }

            ("GET", "/api/v1/recommend/blueprint") => {
                let req = parse_solve_query(&params);
                let (blueprint, _) = solve_portfolio_and_curves(&lh, &req);
                Ok(blueprint)
            }

            ("GET", "/api/v1/charts/backtest_curves") => {
                let req = parse_solve_query(&params);
                let (_, curves) = solve_portfolio_and_curves(&lh, &req);
                Ok(curves)
            }

            ("GET", "/api/v1/charts/scenario_backtest") => {
                let req = parse_solve_query(&params);
                let (bp, curves) = solve_portfolio_and_curves(&lh, &req);
                let dates = curves["dates"].clone();
                let strat = curves["nav"]["primary"].clone();
                let h300 = curves["nav"]["hs300"].clone();
                let bal = curves["nav"]["dividend"].clone();
                let m = &curves["metrics"];
                let kpi = json!({
                    "days": m["trading_days"],
                    "net_return_pct": m["period_return_pct"],
                    "h300_return_pct": m["hs300_return_pct"],
                    "alpha_vs_h300": m["excess_return_pct"],
                    "mdd_pct": m["max_drawdown_pct"],
                    "h300_mdd_pct": m["hs300_mdd_pct"],
                    "verdict": "本地真复权净值实算"
                });
                Ok(json!({
                    "start_date": params.get("start_date").cloned().unwrap_or_else(|| lh.meta.start_date.clone()),
                    "tier": req.risk_level,
                    "portfolio_name": curves["primary_name"],
                    "used_proxy_early": false,
                    "portfolio_weights": bp["portfolio_weights"],
                    "dynamic_rebalance": true,
                    "kpis": {"y1": kpi, "all": kpi},
                    "dates": dates,
                    "strategy_nav": strat,
                    "hs300_nav": h300,
                    "balanced_nav": bal
                }))
            }

            ("GET", "/api/v1/charts/crowding_quadrant") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let mut codes: Vec<String> = params
                    .get("codes")
                    .map(|s| s.split(',').filter(|x| !x.is_empty()).map(|x| x.to_string()).collect())
                    .unwrap_or_default();
                if codes.is_empty() {
                    codes = ledger.holdings.keys().cloned().collect();
                }
                if codes.is_empty() {
                    codes = lh.meta.funds.iter().take(12).map(|f| f.code.clone()).collect();
                }
                let mut points = Vec::new();
                for c in codes {
                    if let Some(&idx) = lh.code_to_idx.get(&c) {
                        let st = compute_fund_stats(&lh, idx);
                        let quad = if st.bias_20_pct > 3.0 {
                            "短线偏热区"
                        } else if st.bias_20_pct < -2.0 {
                            "回踩低吸区"
                        } else {
                            "健康均衡区"
                        };
                        points.push(json!({
                            "fund_code": st.code,
                            "fund_name": st.name,
                            "short_name": st.name.chars().take(8).collect::<String>(),
                            "bias_20": round2(st.bias_20_pct),
                            "crowding_score": round1(st.crowding_score),
                            "ret_20d": round2(st.ret_20d_pct),
                            "quadrant": quad,
                            "advisory_tip": if st.bias_20_pct > 3.0 { "远离均线，切忌单笔追高" } else { "乖离健康，可按分批节奏执行" },
                            "in_holdings": ledger.holdings.contains_key(&st.code)
                        }));
                    }
                }
                Ok(json!({
                    "ledger_id": ledger.id,
                    "scope_mode": "rust_local",
                    "count": points.len(),
                    "points": points
                }))
            }

            ("GET", "/api/v1/backtest/summary") => {
                let req = SolveRequest::default();
                let (_, curves) = solve_portfolio_and_curves(&lh, &req);
                let all = &curves["benchmark_horizons"]["all"];
                Ok(json!({
                    "annualized_return_pct": all["annualized_return_pct"],
                    "live_calibrated_cagr_pct": all["annualized_return_pct"],
                    "max_drawdown_pct": all["max_drawdown_pct"],
                    "sharpe_ratio": all["sharpe_ratio"],
                    "win_rate_pct": curves["metrics"]["win_rate_pct"],
                    "monthly_win_rate_pct": curves["metrics"]["monthly_win_rate_pct"],
                    "oos_sample_count": all["trading_days"],
                    "oos_excess_alpha_pct": curves["metrics"]["excess_return_pct"]
                }))
            }

            ("GET", "/api/v1/holdings") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let live_q = self.quotes_for_ledger(ledger, false);
                let (mut items, tp_sum, _, _, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger, &live_q);
                let cal_sum = self.store.summarize_valuation_calibration(ledger, &live_q);
                let mut health_map: HashMap<String, Value> = HashMap::new();
                if let Some(arr) = cal_sum["items"].as_array() {
                    for it in arr {
                        if let Some(fc) = it["fund_code"].as_str() {
                            health_map.insert(fc.to_string(), it.clone());
                        }
                    }
                }
                for row in &mut items {
                    if let Some(fc) = row["fund_code"].as_str().map(|s| s.to_string()) {
                        if let Some(vh) = health_map.get(&fc) {
                            row["valuation_health"] = vh.clone();
                        }
                    }
                }
                Ok(json!({
                    "ledger_id": ledger.id,
                    "count": items.len(),
                    "take_profit_summary": tp_sum,
                    "valuation_calibration_summary": {
                        "total_funds": cal_sum["total_funds"],
                        "calibrated_funds": cal_sum["calibrated_funds"],
                        "self_repaired_count": cal_sum["self_repaired_count"],
                        "portfolio_avg_mae_pct": cal_sum["portfolio_avg_mae_pct"],
                        "drift_alert_count": cal_sum["drift_alert_count"],
                        "drift_alerts": cal_sum["drift_alerts"]
                    },
                    "items": items
                }))
            }

            ("GET", "/api/v1/valuation/calibration") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let live_q = self.quotes_for_ledger(ledger, false);
                Ok(self.store.summarize_valuation_calibration(ledger, &live_q))
            }

            ("GET", "/api/v1/diagnose/macro_fundamental") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let macro_credit = lh.meta.macro_credit.clone().unwrap_or_else(|| {
                    let ms = lh.meta.macro_snapshot.as_ref();
                    let erp = ms.and_then(|m| m.erp_pct);
                    let spread = ms.and_then(|m| m.cn_us_spread_bp);
                    let score = erp.map(|e| (25.0 + (e - 2.0) * 15.0).clamp(15.0, 92.0)).unwrap_or(55.0);
                    json!({
                        "macro_date": ms.map(|m| m.macro_date.clone()).unwrap_or_default(),
                        "macro_credit_score": round1(score),
                        "regime_label": if score >= 62.0 { "高赔率·估值占优" } else { "中性均衡配置" },
                        "equity_tilt_pct": round1(((score - 50.0) * 0.22).clamp(-8.0, 8.0)),
                        "is_fallback": false,
                        "partial_fallback": true,
                        "metrics": {
                            "erp_pct": erp,
                            "cn_us_spread_bp": spread,
                            "hs300_pe_ttm": ms.and_then(|m| m.hs300_pe_ttm)
                        },
                        "dimensions": [
                            {
                                "key": "erp",
                                "name": "股债性价比 (ERP)",
                                "value_str": erp.map(|e| format!("{e:.2}%")).unwrap_or_else(|| "--".to_string()),
                                "signal": if erp.unwrap_or(4.5) >= 5.2 { "偏多进攻" } else { "中性均衡" },
                                "score": round1(score),
                                "is_fallback": erp.is_none(),
                                "note": "本地数据包内嵌动态实算 ERP"
                            }
                        ]
                    })
                });
                let events = evaluate_structured_events_local(&lh, ledger);
                Ok(json!({
                    "ledger_id": ledger.id,
                    "macro_credit": macro_credit,
                    "portfolio_events": events
                }))
            }

            ("GET", "/api/v1/audit/paper_trading") => {
                Ok(lh.meta.paper_trading.clone().unwrap_or_else(|| json!({
                    "inception_date": lh.meta.start_date,
                    "updated_at": lh.meta.end_date,
                    "initial_capital": 100000.0,
                    "tiers": []
                })))
            }

            ("DELETE", p) if p.starts_with("/api/v1/holdings/") => {
                let code = p.trim_start_matches("/api/v1/holdings/");
                let mut book = self.store.load_book();
                let ledger = self.store.resolve_ledger_mut(&mut book, params.get("ledger_id").map(|s| s.as_str()));
                let removed_entry = ledger.holdings.remove(code);
                let removed = removed_entry.is_some();
                let mut snap_id = String::new();
                let mut summary = String::new();
                if let Some(ent) = removed_entry {
                    summary = format!("已删除 {} ({})", ent.fund_name, code);
                    snap_id = self.store.save_book_with_snapshot(&book, &format!("delete_{code}"))?;
                }
                Ok(json!({
                    "deleted": removed,
                    "fund_code": code,
                    "undo_snapshot_id": if snap_id.is_empty() { Value::Null } else { json!(snap_id) },
                    "undo_summary": if summary.is_empty() { Value::Null } else { json!(summary) }
                }))
            }

            ("POST", "/api/v1/holdings/batch_delete") => {
                let raw_codes = body["fund_codes"].as_array().cloned().unwrap_or_default();
                let mut targets: Vec<String> = Vec::new();
                for v in raw_codes {
                    if let Some(s) = v.as_str() {
                        let c = s.trim().to_string();
                        if !c.is_empty() && !targets.contains(&c) {
                            targets.push(c);
                        }
                    }
                }
                if targets.is_empty() {
                    return Err("请至少选择 1 只待删除基金".to_string());
                }
                let mut book = self.store.load_book();
                let ledger = self.store.resolve_ledger_mut(&mut book, body["ledger_id"].as_str());
                let mut deleted_codes = Vec::new();
                for c in &targets {
                    if ledger.holdings.remove(c).is_some() {
                        deleted_codes.push(c.clone());
                    }
                }
                if deleted_codes.is_empty() {
                    return Err("所选基金不在当前账本中".to_string());
                }
                let reason = body["reason"]
                    .as_str()
                    .filter(|s| !s.trim().is_empty())
                    .map(|s| s.to_string())
                    .unwrap_or_else(|| format!("batch_delete_{}", deleted_codes.len()));
                let snap_id = self.store.save_book_with_snapshot(&book, &reason)?;
                let del_cnt = deleted_codes.len();
                Ok(json!({
                    "deleted": true,
                    "deleted_count": del_cnt,
                    "deleted_codes": deleted_codes,
                    "undo_snapshot_id": snap_id,
                    "undo_summary": format!("已批量删除 {} 只持仓", del_cnt)
                }))
            }

            ("POST", "/api/v1/holdings/cash") => {
                let cash = round2(body["available_cash"].as_f64().unwrap_or(0.0).max(0.0));
                let mut book = self.store.load_book();
                let ledger = self.store.resolve_ledger_mut(&mut book, body["ledger_id"].as_str());
                ledger.available_cash = cash;
                let snap_id = self.store.save_book_with_snapshot(&book, "update_cash")?;
                Ok(json!({
                    "available_cash": cash,
                    "updated": true,
                    "undo_snapshot_id": snap_id,
                    "undo_summary": format!("已更新可用现金为 ¥{:.2}", cash)
                }))
            }

            ("POST", "/api/v1/holdings/bulk_holding_days") => {
                let ledger_id_opt = body["ledger_id"].as_str();
                let apply_all_live = body["apply_all_live"].as_bool().unwrap_or(false);
                let fund_codes_vec: Option<Vec<String>> = body["fund_codes"].as_array().map(|arr| {
                    arr.iter()
                        .filter_map(|v| v.as_str().map(|s| s.to_string()))
                        .collect()
                });
                let only_under_days = if body["only_under_days"].is_null() {
                    None
                } else if let Some(v) = body["only_under_days"].as_i64() {
                    Some(v)
                } else {
                    return Err("only_under_days 必须为整数".to_string());
                };
                let holding_days = if body["holding_days"].is_null() {
                    None
                } else if body["holding_days"].is_boolean() {
                    return Err("holding_days 必须为整数，不能为布尔值".to_string());
                } else if let Some(v) = body["holding_days"].as_i64() {
                    Some(v)
                } else if let Some(f) = body["holding_days"].as_f64() {
                    if f.fract().abs() < 1e-9 && f.is_finite() {
                        Some(f as i64)
                    } else {
                        return Err(format!("holding_days 必须为整数: {f}"));
                    }
                } else {
                    return Err("holding_days 必须为整数".to_string());
                };
                let confirm_date = body["confirm_date"].as_str();
                self.store.bulk_update_holding_days(
                    ledger_id_opt,
                    apply_all_live,
                    fund_codes_vec.as_deref(),
                    only_under_days,
                    holding_days,
                    confirm_date,
                )
            }

            ("POST", "/api/v1/lakehouse/sync_holdings_nav") => {
                let book = self.store.load_book();
                let all_live = body["all_live_ledgers"].as_bool().unwrap_or(false);
                let mut ledger_ids: Vec<String> = Vec::new();
                let mut codes_seen: HashSet<String> = HashSet::new();
                let mut codes_ordered: Vec<String> = Vec::new();
                let mut add_code = |raw: &str| {
                    let s = raw.trim();
                    if s.is_empty() {
                        return;
                    }
                    let norm = if s.chars().all(|c| c.is_ascii_digit()) && s.len() < 6 {
                        format!("{:0>6}", s)
                    } else {
                        s.to_string()
                    };
                    if codes_seen.insert(norm.clone()) {
                        codes_ordered.push(norm);
                    }
                };
                if let Some(arr) = body["fund_codes"].as_array().filter(|a| !a.is_empty()) {
                    for v in arr {
                        if let Some(s) = v.as_str() {
                            add_code(s);
                        }
                    }
                    if let Some(lid) = body["ledger_id"].as_str().filter(|s| !s.trim().is_empty()) {
                        ledger_ids.push(lid.trim().to_string());
                    }
                } else if all_live {
                    for l in &book.ledgers {
                        if l.is_demo || l.holdings.is_empty() {
                            continue;
                        }
                        ledger_ids.push(l.id.clone());
                        for c in l.holdings.keys() {
                            add_code(c);
                        }
                    }
                } else {
                    let ledger = self.store.resolve_ledger(&book, body["ledger_id"].as_str());
                    ledger_ids.push(ledger.id.clone());
                    for c in ledger.holdings.keys() {
                        add_code(c);
                    }
                }
                let requested_count = codes_ordered.len();
                let mut elite_hits = 0usize;
                let mut missing: Vec<String> = Vec::new();
                for c in &codes_ordered {
                    if lh.code_to_idx.contains_key(c.as_str()) {
                        elite_hits += 1;
                    } else {
                        missing.push(c.clone());
                    }
                }
                let cov_pct = if requested_count > 0 {
                    round1(elite_hits as f64 / requested_count as f64 * 100.0)
                } else {
                    100.0
                };
                let status = if missing.is_empty() {
                    "up_to_date"
                } else {
                    "unsupported_on_mobile_core"
                };
                Ok(json!({
                    "status": status,
                    "requested_count": requested_count,
                    "already_in_elite_count": elite_hits,
                    "synced_count": 0,
                    "failed_codes": missing,
                    "coverage_before_pct": cov_pct,
                    "coverage_after_pct": cov_pct,
                    "elite_coverage_pct": cov_pct,
                    "latest_date": lh.meta.end_date,
                    "elapsed_sec": 0.0,
                    "ledger_ids": ledger_ids,
                    "message": "移动端轻量 Rust 内核仅内置 269 只精选基金紧凑数据包；完整持仓全市场 Parquet 历史净值回补请由桌面端或 NAS Python 后端执行。"
                }))
            }

            ("POST", "/api/v1/holdings/reconcile") => {
                let mut book = self.store.load_book();
                let ledger = self.store.resolve_ledger_mut(&mut book, body["ledger_id"].as_str());
                let updates = body["updates"].as_array().cloned().unwrap_or_default();
                let today_date = Local::now().date_naive();
                let mut count = 0usize;
                for u in updates {
                    let code = u["fund_code"].as_str().unwrap_or("").trim().to_string();
                    if code.is_empty() {
                        continue;
                    }
                    let mode = u["mode"].as_str().unwrap_or("overwrite").trim().to_lowercase();
                    let is_append = mode == "append" || u["append_batch"].as_bool().unwrap_or(false);
                    let existing_opt = ledger.holdings.get(&code).cloned();

                    let default_name = existing_opt
                        .as_ref()
                        .map(|e| e.fund_name.clone())
                        .or_else(|| lh.code_to_idx.get(&code).map(|&i| lh.meta.funds[i].name.clone()))
                        .unwrap_or_else(|| format!("基金 {code}"));
                    let name = u["fund_name"]
                        .as_str()
                        .filter(|s| !s.trim().is_empty())
                        .map(|s| s.to_string())
                        .unwrap_or(default_name);

                    let existing_nav = existing_opt.as_ref().map(|e| e.current_nav).unwrap_or(1.0).max(0.0001);
                    let nav = u["current_nav"]
                        .as_f64()
                        .filter(|&v| v > 0.0)
                        .unwrap_or(existing_nav)
                        .max(0.0001);

                    let mv_in = u["market_value"].as_f64().or_else(|| u["amount"].as_f64());
                    let sh_in = u["shares"].as_f64();
                    let cp_in = u["cost_price"].as_f64();
                    let pnl_in = u["floating_pnl"].as_f64();
                    let input_mode = u["input_mode"].as_str().unwrap_or("").to_lowercase();

                    let (shares_val, cost_val) = if let Some(mv) = mv_in.filter(|&v| v > 0.0) {
                        if sh_in.is_none() || input_mode == "amount" {
                            let sh = round4(mv / nav);
                            let cp = if let Some(pnl) = pnl_in {
                                let cost_basis = (mv - pnl).max(0.01);
                                round4(cost_basis / sh.max(0.0001))
                            } else if let Some(c) = cp_in.filter(|&v| v > 0.0) {
                                round4(c)
                            } else if let Some(ref ex) = existing_opt {
                                if !is_append { ex.cost_price } else { nav }
                            } else {
                                nav
                            };
                            (sh, cp.max(0.0001))
                        } else {
                            let sh = round4(sh_in.unwrap_or(0.0).max(0.0));
                            let cp = cp_in.filter(|&v| v > 0.0).unwrap_or(nav);
                            (sh, round4(cp).max(0.0001))
                        }
                    } else {
                        let sh = round4(
                            sh_in
                                .or_else(|| existing_opt.as_ref().map(|e| e.shares))
                                .unwrap_or(0.0)
                                .max(0.0),
                        );
                        let cp = if let Some(c) = cp_in.filter(|&v| v > 0.0) {
                            c
                        } else if let Some(pnl) = pnl_in {
                            let cost_basis = (sh * nav - pnl).max(0.01);
                            cost_basis / sh.max(0.0001)
                        } else if let Some(ref ex) = existing_opt {
                            ex.cost_price
                        } else {
                            nav
                        };
                        (sh, round4(cp).max(0.0001))
                    };

                    // Parse confirm_date / first_buy_date / holding_days (CSRC natural days)
                    let confirm_str = u["confirm_date"]
                        .as_str()
                        .or_else(|| u["first_buy_date"].as_str())
                        .map(|s| s.trim())
                        .filter(|s| !s.is_empty());
                    let mut parsed_days: Option<i64> = None;
                    let mut parsed_bdate: Option<String> = None;
                    if let Some(cs) = confirm_str {
                        let prefix: String = cs.chars().take(10).collect();
                        if let Ok(dt) = NaiveDate::parse_from_str(&prefix, "%Y-%m-%d") {
                            parsed_days = Some((today_date - dt).num_days().max(0));
                            parsed_bdate = Some(dt.format("%Y-%m-%d").to_string());
                        }
                    }
                    if parsed_days.is_none() {
                        if let Some(d) = u["holding_days"].as_i64().or_else(|| u["holding_days"].as_f64().map(|f| f.round() as i64)) {
                            let clamped = d.max(0);
                            parsed_days = Some(clamped);
                            parsed_bdate = Some((today_date - ChronoDuration::days(clamped)).format("%Y-%m-%d").to_string());
                        } else if let Some(d) = body["default_holding_days"].as_i64() {
                            let clamped = d.max(0);
                            parsed_days = Some(clamped);
                            parsed_bdate = Some((today_date - ChronoDuration::days(clamped)).format("%Y-%m-%d").to_string());
                        }
                    }

                    let share_cls = infer_share_class(&name, u["share_class"].as_str());

                    if is_append {
                        if let Some(existing) = ledger.holdings.get_mut(&code) {
                            let eff_new_days = parsed_days.unwrap_or(0);
                            let eff_new_bdate = parsed_bdate.unwrap_or_else(|| {
                                (today_date - ChronoDuration::days(eff_new_days)).format("%Y-%m-%d").to_string()
                            });
                            if existing.batches.is_empty() && existing.shares > 0.0 {
                                let old_days = existing.holding_days.max(0);
                                let old_bdate = existing.first_buy_date.clone().unwrap_or_else(|| {
                                    (today_date - ChronoDuration::days(old_days)).format("%Y-%m-%d").to_string()
                                });
                                existing.batches.push(HoldingBatch {
                                    batch_id: format!("B_INIT_{}_001", code),
                                    buy_date: old_bdate,
                                    shares: round4(existing.shares),
                                    cost_nav: round4(existing.cost_price),
                                    holding_days: old_days,
                                    safety_lock: old_days < 7,
                                });
                            }
                            let seq = existing.batches.len() + 1;
                            existing.batches.push(HoldingBatch {
                                batch_id: format!("B_ADD_{}_{:03}", code, seq),
                                buy_date: eff_new_bdate,
                                shares: shares_val,
                                cost_nav: cost_val,
                                holding_days: eff_new_days,
                                safety_lock: eff_new_days < 7,
                            });
                            let tot_sh: f64 = existing.batches.iter().map(|b| b.shares).sum();
                            let w_cost = if tot_sh > 0.0 {
                                existing.batches.iter().map(|b| b.shares * b.cost_nav).sum::<f64>() / tot_sh
                            } else {
                                cost_val
                            };
                            existing.fund_name = name;
                            existing.shares = round4(tot_sh);
                            existing.cost_price = round4(w_cost);
                            existing.current_nav = nav;
                            existing.share_class = Some(share_cls);
                            let (min_d, _, _, _, _, fbd, _) = effective_holding_days_and_batches(existing, today_date);
                            existing.holding_days = min_d;
                            if existing.first_buy_date.is_none() {
                                existing.first_buy_date = fbd;
                            }
                            count += 1;
                            continue;
                        }
                    }

                    // New holding OR overwrite calibration
                    let eff_days = parsed_days
                        .or_else(|| existing_opt.as_ref().map(|e| e.holding_days))
                        .unwrap_or(30);
                    let eff_bdate = parsed_bdate
                        .or_else(|| existing_opt.as_ref().and_then(|e| e.first_buy_date.clone()))
                        .unwrap_or_else(|| (today_date - ChronoDuration::days(eff_days)).format("%Y-%m-%d").to_string());

                    let batches = if let Some(ref ex) = existing_opt {
                        if parsed_days.is_none() && ex.batches.len() > 1 && ex.shares > 0.0001 && shares_val > 0.0 {
                            let ratio = shares_val / ex.shares;
                            ex.batches
                                .iter()
                                .map(|b| HoldingBatch {
                                    batch_id: b.batch_id.clone(),
                                    buy_date: b.buy_date.clone(),
                                    shares: round4(b.shares * ratio),
                                    cost_nav: cost_val,
                                    holding_days: b.holding_days,
                                    safety_lock: b.safety_lock,
                                })
                                .collect()
                        } else {
                            vec![HoldingBatch {
                                batch_id: format!("B_MANUAL_{}_001", code),
                                buy_date: eff_bdate.clone(),
                                shares: shares_val,
                                cost_nav: cost_val,
                                holding_days: eff_days,
                                safety_lock: eff_days < 7,
                            }]
                        }
                    } else {
                        vec![HoldingBatch {
                            batch_id: format!("B_MANUAL_{}_001", code),
                            buy_date: eff_bdate.clone(),
                            shares: shares_val,
                            cost_nav: cost_val,
                            holding_days: eff_days,
                            safety_lock: eff_days < 7,
                        }]
                    };

                    ledger.holdings.insert(
                        code.clone(),
                        HoldingEntry {
                            fund_code: code,
                            fund_name: name,
                            shares: shares_val,
                            cost_price: cost_val,
                            current_nav: nav,
                            holding_days: eff_days,
                            first_buy_date: Some(eff_bdate),
                            share_class: Some(share_cls),
                            batches,
                        },
                    );
                    count += 1;
                }
                let snap_id = self.store.save_book_with_snapshot(&book, "reconcile_manual")?;
                Ok(json!({
                    "applied": true,
                    "modified_count": count,
                    "undo_snapshot_id": snap_id,
                    "undo_summary": format!("已更新 {} 只持仓", count)
                }))
            }

            ("POST", "/api/v1/import/text") => {
                let text = body["text"].as_str().unwrap_or("");
                let mode = body["mode"].as_str().unwrap_or("preview");
                let parsed_items = parse_smart_text_holdings(&lh, text, self.allow_network);
                let applied = mode == "merge" || mode == "overwrite";
                let mut snap_id = String::new();
                if applied {
                    let today_date = Local::now().date_naive();
                    let mut book = self.store.load_book();
                    let ledger = self.store.resolve_ledger_mut(&mut book, body["ledger_id"].as_str());
                    if mode == "overwrite" {
                        ledger.holdings.clear();
                    }
                    for it in &parsed_items {
                        let code = it["fund_code"].as_str().unwrap_or("").to_string();
                        let name = it["fund_name"].as_str().unwrap_or("").to_string();
                        let shares = it["shares"].as_f64().unwrap_or(0.0);
                        let cost = it["cost_price"].as_f64().unwrap_or(1.0).max(0.0001);
                        let nav = it["current_nav"].as_f64().unwrap_or(1.0).max(0.0001);
                        let h_days = it["holding_days"].as_i64().unwrap_or(30).max(0);
                        let bdate = (today_date - ChronoDuration::days(h_days)).format("%Y-%m-%d").to_string();
                        let share_cls = infer_share_class(&name, it["share_class"].as_str());
                        ledger.holdings.insert(
                            code.clone(),
                            HoldingEntry {
                                fund_code: code.clone(),
                                fund_name: name,
                                shares,
                                cost_price: cost,
                                current_nav: nav,
                                holding_days: h_days,
                                first_buy_date: Some(bdate.clone()),
                                share_class: Some(share_cls),
                                batches: vec![HoldingBatch {
                                    batch_id: format!("B_IMP_{}_001", code),
                                    buy_date: bdate,
                                    shares,
                                    cost_nav: cost,
                                    holding_days: h_days,
                                    safety_lock: h_days < 7,
                                }],
                            },
                        );
                    }
                    snap_id = self.store.save_book_with_snapshot(&book, "import_text")?;
                }
                Ok(json!({
                    "parsed_count": parsed_items.len(),
                    "applied": applied,
                    "items": parsed_items,
                    "undo_snapshot_id": if snap_id.is_empty() { Value::Null } else { json!(snap_id) },
                    "undo_summary": if applied { json!(format!("已导入 {} 只持仓", parsed_items.len())) } else { Value::Null }
                }))
            }

            ("POST", "/api/v1/import/commit") => {
                let mode = body["mode"].as_str().unwrap_or("merge");
                let items = body["items"].as_array().cloned().unwrap_or_default();
                let today_date = Local::now().date_naive();
                let mut book = self.store.load_book();
                let ledger = self.store.resolve_ledger_mut(&mut book, body["ledger_id"].as_str());
                if mode == "overwrite" {
                    ledger.holdings.clear();
                }
                if let Some(cash) = body["available_cash"].as_f64() {
                    ledger.available_cash = round2(cash.max(0.0));
                }
                let fallback_hd: Option<i64> = body["default_holding_days"]
                    .as_i64()
                    .map(|v| v.max(0))
                    .or_else(|| if body["assume_over_7d"].as_bool().unwrap_or(false) { Some(30) } else { None });
                let mut count = 0usize;
                for it in items {
                    let code = it["fund_code"].as_str().unwrap_or("").trim().to_string();
                    if code.is_empty() {
                        continue;
                    }
                    // Prefer passed unit NAV (already fetched from live EastMoney quote during preview) over adjusted lakehouse NAV
                    let nav = it["current_nav"]
                        .as_f64()
                        .filter(|&v| v > 0.0001)
                        .unwrap_or_else(|| {
                            lh.code_to_idx
                                .get(&code)
                                .map(|&i| lh.latest_nav_and_chg(i).0)
                                .unwrap_or(1.0)
                        })
                        .max(0.0001);
                    let cost = it["cost_price"].as_f64().filter(|&v| v > 0.0).unwrap_or(nav).max(0.0001);
                    let mv = it["market_value"].as_f64().unwrap_or(0.0);
                    let shares = it["shares"]
                        .as_f64()
                        .filter(|&v| v > 0.0)
                        .unwrap_or_else(|| if mv > 0.0 { round4(mv / nav) } else { 0.0 });
                    let name = it["fund_name"]
                        .as_str()
                        .filter(|s| !s.trim().is_empty())
                        .map(|s| s.to_string())
                        .unwrap_or_else(|| format!("基金 {code}"));
                    let is_est = it["holding_days_estimated"].as_bool().unwrap_or(false);
                    let row_hd = it["holding_days"].as_i64().map(|v| v.max(0));
                    let h_days = if is_est && fallback_hd.is_some() {
                        fallback_hd.unwrap()
                    } else {
                        row_hd.or(fallback_hd).unwrap_or(30)
                    };
                    let bdate = it["first_buy_date"]
                        .as_str()
                        .filter(|s| !s.trim().is_empty())
                        .map(|s| s.trim().to_string())
                        .unwrap_or_else(|| (today_date - ChronoDuration::days(h_days)).format("%Y-%m-%d").to_string());
                    let share_cls = infer_share_class(&name, it["share_class"].as_str());
                    ledger.holdings.insert(
                        code.clone(),
                        HoldingEntry {
                            fund_code: code.clone(),
                            fund_name: name,
                            shares,
                            cost_price: cost,
                            current_nav: nav,
                            holding_days: h_days,
                            first_buy_date: Some(bdate.clone()),
                            share_class: Some(share_cls),
                            batches: vec![HoldingBatch {
                                batch_id: format!("B_IMP_{}_001", code),
                                buy_date: bdate,
                                shares,
                                cost_nav: cost,
                                holding_days: h_days,
                                safety_lock: h_days < 7,
                            }],
                        },
                    );
                    count += 1;
                }
                let snap_id = self.store.save_book_with_snapshot(&book, "import_commit")?;
                let mode_cn = if mode == "overwrite" { "全量覆盖" } else { "合并写入" };
                Ok(json!({
                    "applied": true,
                    "committed_count": count,
                    "mode": mode,
                    "undo_snapshot_id": snap_id,
                    "undo_summary": format!("已{} {} 只持仓", mode_cn, count)
                }))
            }

            ("GET", "/api/v1/ledger/export") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let today_date = Local::now().date_naive();
                let mut holdings_map = serde_json::Map::new();
                let mut tot_mv = 0.0_f64;
                for (code, h) in &ledger.holdings {
                    let (eff_days, _, _, _, _, first_bdate, batches_json) =
                        effective_holding_days_and_batches(h, today_date);
                    let mv = round2(h.shares * h.current_nav.max(0.0001));
                    tot_mv += mv;
                    holdings_map.insert(
                        code.clone(),
                        json!({
                            "fund_code": h.fund_code,
                            "fund_name": h.fund_name,
                            "shares": round4(h.shares),
                            "cost_price": round4(h.cost_price),
                            "current_nav": round4(h.current_nav),
                            "market_value": mv,
                            "share_class": infer_share_class(&h.fund_name, h.share_class.as_deref()),
                            "holding_days": eff_days,
                            "first_buy_date": first_bdate,
                            "batches": batches_json,
                        }),
                    );
                }
                Ok(json!({
                    "ledger_id": ledger.id,
                    "exported_at": Local::now().format("%Y-%m-%d %H:%M:%S").to_string(),
                    "total_equity": round2(tot_mv + ledger.available_cash),
                    "available_cash": round2(ledger.available_cash),
                    "holdings": Value::Object(holdings_map),
                    "cashflows": self.store.load_cashflows(&ledger.id),
                }))
            }

            ("POST", "/api/v1/ledger/import") => {
                let replace_existing = body["replace_existing"].as_bool().unwrap_or(true);
                let today_date = Local::now().date_naive();
                let mut book = self.store.load_book();
                let ledger = self.store.resolve_ledger_mut(&mut book, body["ledger_id"].as_str());
                if replace_existing {
                    ledger.holdings.clear();
                }
                let raw_list: Vec<Value> = if let Some(arr) = body["holdings"].as_array() {
                    arr.clone()
                } else if let Some(obj) = body["holdings"].as_object() {
                    obj.values().cloned().collect()
                } else {
                    Vec::new()
                };
                let mut imported_cnt = 0usize;
                for it in raw_list {
                    let code = it["fund_code"]
                        .as_str()
                        .or_else(|| it["code"].as_str())
                        .unwrap_or("")
                        .trim()
                        .to_string();
                    if code.is_empty() {
                        continue;
                    }
                    let name = it["fund_name"]
                        .as_str()
                        .or_else(|| it["name"].as_str())
                        .unwrap_or(&code)
                        .to_string();
                    let nav = it["current_nav"]
                        .as_f64()
                        .or_else(|| it["nav"].as_f64())
                        .filter(|&v| v > 0.0)
                        .unwrap_or(1.0);
                    let cost = it["cost_price"]
                        .as_f64()
                        .or_else(|| it["cost"].as_f64())
                        .filter(|&v| v > 0.0)
                        .unwrap_or(nav);
                    let shares = it["shares"]
                        .as_f64()
                        .filter(|&v| v > 0.0)
                        .unwrap_or_else(|| {
                            let mv = it["market_value"].as_f64().unwrap_or(0.0);
                            if mv > 0.0 { round4(mv / nav) } else { 0.0 }
                        });
                    if shares <= 0.0 {
                        continue;
                    }
                    let h_days = it["holding_days"].as_i64().unwrap_or(30).max(0);
                    let first_bdate = it["first_buy_date"]
                        .as_str()
                        .filter(|s| !s.trim().is_empty())
                        .map(|s| s.to_string())
                        .unwrap_or_else(|| (today_date - ChronoDuration::days(h_days)).format("%Y-%m-%d").to_string());
                    let share_cls = infer_share_class(&name, it["share_class"].as_str());
                    let mut batches: Vec<HoldingBatch> = Vec::new();
                    if let Some(arr) = it["batches"].as_array() {
                        for (idx_b, rb) in arr.iter().enumerate() {
                            let b_sh = rb["shares"].as_f64().unwrap_or(0.0);
                            if b_sh <= 0.0 {
                                continue;
                            }
                            let b_days = rb["holding_days"].as_i64().unwrap_or(h_days).max(0);
                            let b_date = rb["buy_date"]
                                .as_str()
                                .filter(|s| !s.trim().is_empty())
                                .map(|s| s.to_string())
                                .unwrap_or_else(|| (today_date - ChronoDuration::days(b_days)).format("%Y-%m-%d").to_string());
                            batches.push(HoldingBatch {
                                batch_id: rb["batch_id"]
                                    .as_str()
                                    .map(|s| s.to_string())
                                    .unwrap_or_else(|| format!("B_IMP_{}_{:03}", code, idx_b + 1)),
                                buy_date: b_date,
                                shares: round4(b_sh),
                                cost_nav: round4(rb["cost_nav"].as_f64().filter(|&v| v > 0.0).unwrap_or(cost)),
                                holding_days: b_days,
                                safety_lock: rb["safety_lock"].as_bool().unwrap_or(b_days < 7),
                            });
                        }
                    }
                    if batches.is_empty() {
                        batches.push(HoldingBatch {
                            batch_id: format!("B_IMP_{}_001", code),
                            buy_date: first_bdate.clone(),
                            shares: round4(shares),
                            cost_nav: round4(cost),
                            holding_days: h_days,
                            safety_lock: h_days < 7,
                        });
                    }
                    ledger.holdings.insert(
                        code.clone(),
                        HoldingEntry {
                            fund_code: code,
                            fund_name: name,
                            shares: round4(shares),
                            cost_price: round4(cost),
                            current_nav: round4(nav),
                            holding_days: h_days,
                            first_buy_date: Some(first_bdate),
                            share_class: Some(share_cls),
                            batches,
                        },
                    );
                    imported_cnt += 1;
                }
                if let Some(c) = body["available_cash"].as_f64() {
                    ledger.available_cash = round2(c.max(0.0));
                }
                let final_cnt = ledger.holdings.len();
                let lid_out = ledger.id.clone();
                let snap_id = self.store.save_book_with_snapshot(&book, "ledger_import")?;
                Ok(json!({
                    "status": "ok",
                    "ledger_id": lid_out,
                    "holdings_count": final_cnt,
                    "imported_count": imported_cnt,
                    "undo_snapshot_id": snap_id,
                    "undo_summary": format!("已导入 JSON 备份（{} 只持仓）", imported_cnt)
                }))
            }

            ("GET", "/api/v1/trading/cutoff_brief") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let live_q = self.quotes_for_ledger(ledger, false);
                let (items, tp_sum, _, _, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger, &live_q);
                Ok(build_cutoff_brief(ledger, &items, &tp_sum, &lh.meta.end_date))
            }

            ("GET", "/api/v1/briefings/today") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let cal = TradeCalendar::from_dates(&lh.meta.trade_calendar);
                Ok(briefing::get_today_overview(&self.store.data_dir, &cal, &ledger.id))
            }

            ("POST", "/api/v1/briefings/generate") => {
                let slot = body["slot"].as_str().unwrap_or("pre_close").trim();
                let force = body["force_refresh"].as_bool().unwrap_or(false);
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, body["ledger_id"].as_str());
                let cal = TradeCalendar::from_dates(&lh.meta.trade_calendar);
                let live_q = if slot == "midday" || slot == "pre_close" {
                    self.quotes_for_ledger(ledger, force)
                } else {
                    HashMap::new()
                };
                let mut idx_chgs: HashMap<String, f64> = HashMap::new();
                if self.allow_network && slot == "midday" {
                    for (k, v) in live_net::fetch_live_index_quotes() {
                        if let Some(c) = v["change_pct"].as_f64() {
                            idx_chgs.insert(k, c);
                        }
                    }
                }
                let cutoff_opt = if slot == "pre_close" {
                    let (items, tp_sum, _, _, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger, &live_q);
                    Some(build_cutoff_brief(ledger, &items, &tp_sum, &lh.meta.end_date))
                } else {
                    None
                };
                let (_, bull, _, bear, valid, _) = self.compute_ten_dim_votes(&lh);
                let verdict_lbl = if valid >= 5 && bull > bear + 1 {
                    "偏多进攻"
                } else if valid >= 5 && bear > bull + 1 {
                    "偏空防御"
                } else {
                    "均衡观察"
                };
                briefing::generate_slot_briefing(
                    &self.store.data_dir,
                    &cal,
                    slot,
                    ledger,
                    verdict_lbl,
                    None,
                    &live_q,
                    &idx_chgs,
                    cutoff_opt.as_ref(),
                    self.allow_network,
                    force,
                )
            }

            ("GET", "/api/v1/briefings/history") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let days = params.get("days").and_then(|s| s.parse::<usize>().ok()).unwrap_or(7);
                let items = briefing::list_history(&self.store.data_dir, &ledger.id, days);
                Ok(json!({"ledger_id": ledger.id, "days": items.len(), "items": items}))
            }

            ("GET", "/api/v1/briefings/preferences") => {
                Ok(briefing::load_preferences(&self.store.data_dir))
            }

            ("POST", "/api/v1/briefings/preferences") => {
                briefing::save_preferences(&self.store.data_dir, &body)
            }

            ("GET", "/api/v1/briefings/pending") => {
                let ch = params.get("channel").map(|s| s.as_str()).unwrap_or("web");
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let items = briefing::get_pending_for_channel(&self.store.data_dir, ch, &ledger.id);
                Ok(json!({"channel": ch, "ledger_id": ledger.id, "items": items}))
            }

            ("POST", "/api/v1/briefings/ack") => {
                let bid = body["briefing_id"].as_str().unwrap_or("");
                let ch = body["channel"].as_str().unwrap_or("android");
                let act = body["action"].as_str().unwrap_or("delivered");
                briefing::record_ack(&self.store.data_dir, bid, ch, act)
            }

            ("POST", "/api/v1/briefings/test") => {
                let ch = body["channel"].as_str().unwrap_or("android");
                Ok(json!({
                    "status": "ready",
                    "channel": ch,
                    "item": {
                        "briefing_id": format!("test:android:{ch}"),
                        "title": "AGY2 主动简报 · 系统通知测试",
                        "body": "Android 系统通知通道工作正常：交易日盘前、午休、尾盘将按时在后台实算并送达。",
                        "is_test": true
                    }
                }))
            }

            ("POST", "/api/v1/briefings/auto_prepare") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, body["ledger_id"].as_str());
                let cal = TradeCalendar::from_dates(&lh.meta.trade_calendar);
                let prefs = briefing::load_preferences(&self.store.data_dir);
                let slot = briefing::resolve_current_proactive_slot(&prefs);
                let mut today = briefing::get_today_overview(&self.store.data_dir, &cal, &ledger.id);
                let existing = today["slots"][slot].clone();
                let mut prepared = false;
                let mut card = existing.clone();
                let need_gen = existing.is_null() || existing["data_quality"].as_str() == Some("degraded_offline");
                if prefs["enabled"].as_bool().unwrap_or(true)
                    && prefs["auto_prepare_on_open"].as_bool().unwrap_or(true)
                    && need_gen
                {
                    let live_q = if slot == "midday" || slot == "pre_close" {
                        self.quotes_for_ledger(ledger, false)
                    } else {
                        HashMap::new()
                    };
                    let mut idx_chgs: HashMap<String, f64> = HashMap::new();
                    if self.allow_network && slot == "midday" {
                        for (k, v) in live_net::fetch_live_index_quotes() {
                            if let Some(c) = v["change_pct"].as_f64() {
                                idx_chgs.insert(k, c);
                            }
                        }
                    }
                    let cutoff_opt = if slot == "pre_close" {
                        let (items, tp_sum, _, _, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger, &live_q);
                        Some(build_cutoff_brief(ledger, &items, &tp_sum, &lh.meta.end_date))
                    } else {
                        None
                    };
                    let (_, bull, _, bear, valid, _) = self.compute_ten_dim_votes(&lh);
                    let verdict_lbl = if valid >= 5 && bull > bear + 1 {
                        "偏多进攻"
                    } else if valid >= 5 && bear > bull + 1 {
                        "偏空防御"
                    } else {
                        "均衡观察"
                    };
                    if let Ok(gen_c) = briefing::generate_slot_briefing(
                        &self.store.data_dir,
                        &cal,
                        slot,
                        ledger,
                        verdict_lbl,
                        None,
                        &live_q,
                        &idx_chgs,
                        cutoff_opt.as_ref(),
                        self.allow_network,
                        false,
                    ) {
                        card = gen_c;
                        prepared = true;
                        today = briefing::get_today_overview(&self.store.data_dir, &cal, &ledger.id);
                    }
                }
                Ok(json!({
                    "prepared": prepared,
                    "slot": slot,
                    "card": card,
                    "today": today,
                }))
            }

            ("GET", "/api/v1/briefings/diagnostics") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let cal = TradeCalendar::from_dates(&lh.meta.trade_calendar);
                let today = briefing::get_today_overview(&self.store.data_dir, &cal, &ledger.id);
                Ok(json!({
                    "ledger_id": ledger.id,
                    "is_trade_day": today["is_trade_day"],
                    "recommended_slot": today["recommended_slot"],
                    "next_slot": today["next_slot"],
                    "next_slot_time": today["next_slot_time"],
                    "scheduler_running": true,
                    "desktop_poller_connected": false,
                    "web_poller_connected": false,
                }))
            }

            ("POST", "/api/v1/plan/staged_entry") => Ok(build_staged_entry_plan(&body)),

            ("GET", "/api/v1/ledger/cashflows") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let live_q = self.quotes_for_ledger(ledger, false);
                let (_, _, mv, cost, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger, &live_q);
                Ok(summarize_cashflows(&self.store, ledger, mv + ledger.available_cash, cost))
            }

            ("POST", "/api/v1/ledger/cashflows") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, body["ledger_id"].as_str());
                let tx_type = body["tx_type"].as_str().unwrap_or("BUY").to_ascii_uppercase();
                let amount = body["amount"].as_f64().unwrap_or(0.0).abs();
                if amount <= 0.0 {
                    return Err("金额必须大于 0".to_string());
                }
                let signed = if tx_type == "BUY" || tx_type == "DEPOSIT" {
                    -amount
                } else {
                    amount
                };
                let entry = CashflowEntry {
                    id: format!("cf_{}", Local::now().timestamp_millis()),
                    date: body["date"]
                        .as_str()
                        .map(|s| s.to_string())
                        .unwrap_or_else(|| Local::now().format("%Y-%m-%d").to_string()),
                    tx_type,
                    amount: round2(amount),
                    signed_cashflow: round2(signed),
                    fund_code: body["fund_code"].as_str().unwrap_or("").to_string(),
                    fund_name: body["fund_name"].as_str().unwrap_or("").to_string(),
                    note: body["note"].as_str().unwrap_or("").to_string(),
                    created_at: Local::now().format("%Y-%m-%d %H:%M:%S").to_string(),
                };
                let mut records = self.store.load_cashflows(&ledger.id);
                records.push(entry.clone());
                records.sort_by(|a, b| a.date.cmp(&b.date));
                self.store.save_cashflows(&ledger.id, &records)?;
                let live_q = self.quotes_for_ledger(ledger, false);
                let (_, _, mv, cost, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger, &live_q);
                let summary = summarize_cashflows(&self.store, ledger, mv + ledger.available_cash, cost);
                Ok(json!({"added": entry, "summary": summary}))
            }

            ("POST", "/api/v1/ledger/cashflows/seed_opening") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let live_q = self.quotes_for_ledger(ledger, false);
                let (_, _, mv, cost, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger, &live_q);
                let seeded = seed_opening_cashflow(&self.store, ledger, cost)?;
                let summary = summarize_cashflows(&self.store, ledger, mv + ledger.available_cash, cost);
                Ok(json!({
                    "seeded": seeded.is_some(),
                    "record": seeded,
                    "summary": summary
                }))
            }

            ("DELETE", p) if p.starts_with("/api/v1/ledger/cashflows/") => {
                let rec_id = p.trim_start_matches("/api/v1/ledger/cashflows/");
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let mut records = self.store.load_cashflows(&ledger.id);
                let before = records.len();
                records.retain(|r| r.id != rec_id);
                let deleted = records.len() < before;
                self.store.save_cashflows(&ledger.id, &records)?;
                let live_q = self.quotes_for_ledger(ledger, false);
                let (_, _, mv, cost, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger, &live_q);
                let summary = summarize_cashflows(&self.store, ledger, mv + ledger.available_cash, cost);
                Ok(json!({"deleted": deleted, "record_id": rec_id, "summary": summary}))
            }

            ("GET", "/api/v1/rebalance") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let live_q = self.quotes_for_ledger(ledger, false);
                let (items, _, mv, _, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger, &live_q);
                let req = parse_solve_query(&params);
                let (bp, _) = solve_portfolio_and_curves(&lh, &req);
                let target_source = params
                    .get("target_source")
                    .map(|s| s.as_str())
                    .unwrap_or("ledger_smooth");
                Ok(build_rebalance_plan(
                    &lh,
                    ledger,
                    &items,
                    &bp,
                    mv + ledger.available_cash,
                    target_source,
                    req.target_return_pct,
                    req.horizon_months,
                ))
            }

            ("GET", "/api/v1/rebalance/checkin") => Ok(self.store.load_checkin()),

            ("POST", "/api/v1/rebalance/checkin") => {
                let code = body["fund_code"].as_str().unwrap_or("");
                let action = body["action"].as_str().unwrap_or("");
                let amt = body["amount"].as_f64().unwrap_or(0.0);
                let checked = body["checked"].as_bool().unwrap_or(false);
                Ok(self.store.save_checkin_item(code, action, amt, checked))
            }

            ("POST", "/api/v1/cashflow/plan") => {
                let monthly = body["monthly_new_cash"].as_f64().unwrap_or(2000.0).max(100.0);
                let req = SolveRequest {
                    amount: monthly,
                    ..SolveRequest::default()
                };
                let (bp, _) = solve_portfolio_and_curves(&lh, &req);
                let allocs: Vec<Value> = bp["items"]
                    .as_array()
                    .cloned()
                    .unwrap_or_default()
                    .into_iter()
                    .map(|mut it| {
                        let wp = it["weight_pct"].as_f64().unwrap_or(0.0);
                        let amt = it["suggested_amount"]
                            .as_f64()
                            .filter(|&v| v > 0.0)
                            .unwrap_or_else(|| round2(monthly * wp / 100.0));
                        if let Some(obj) = it.as_object_mut() {
                            obj.insert("monthly_amount".to_string(), json!(amt));
                            obj.insert("amount".to_string(), json!(amt));
                            obj.insert("target_weight_pct".to_string(), json!(wp));
                            obj.insert("reason".to_string(), json!("优先补齐低配核心底仓"));
                        }
                        it
                    })
                    .collect();
                Ok(json!({
                    "dca_plan": {
                        "monthly_budget": monthly,
                        "summary_text": format!("按本月新增 ¥{:.0} 自动按目标风险预算分配至低配核心底仓（不卖老基金）", monthly),
                        "allocations": allocs
                    }
                }))
            }

            ("GET", "/api/v1/funds/search") => {
                let raw_q = params.get("q").map(|s| s.trim()).unwrap_or("");
                let q = raw_q.to_ascii_lowercase();
                let limit = params
                    .get("limit")
                    .and_then(|s| s.parse::<usize>().ok())
                    .unwrap_or(10)
                    .min(30);
                let mut items: Vec<Value> = lh
                    .meta
                    .funds
                    .iter()
                    .filter(|f| {
                        q.is_empty()
                            || f.code.contains(&q)
                            || f.name.to_ascii_lowercase().contains(&q)
                            || f.bucket_label.to_ascii_lowercase().contains(&q)
                    })
                    .take(limit)
                    .map(|f| {
                        json!({
                            "code": f.code,
                            "name": f.name,
                            "asset_type": f.asset_class,
                            "sector": f.bucket_label
                        })
                    })
                    .collect();

                // Merge live 28,000+ EastMoney search (supports pinyin initials like `hldb`!)
                if self.allow_network && !raw_q.is_empty() && items.len() < limit {
                    let mut seen: HashSet<String> = items
                        .iter()
                        .filter_map(|x| x["code"].as_str().map(|s| s.to_string()))
                        .collect();
                    for hit in live_net::search_eastmoney_funds(raw_q, limit) {
                        let c = hit["code"].as_str().unwrap_or("").to_string();
                        if !c.is_empty() && seen.insert(c) {
                            items.push(hit);
                            if items.len() >= limit {
                                break;
                            }
                        }
                    }
                }
                Ok(json!({"items": items}))
            }

            ("GET", p) if p.starts_with("/api/v1/funds/") && p.ends_with("/detail") => {
                let code = p
                    .trim_start_matches("/api/v1/funds/")
                    .trim_end_matches("/detail");
                let dca = params
                    .get("dca_monthly")
                    .and_then(|s| s.parse::<f64>().ok())
                    .unwrap_or(1000.0);
                let live_q = self.get_live_quotes_for(&[code.to_string()], false);
                let extra = if self.allow_network {
                    Some(live_net::fetch_live_fund_extra(code))
                } else {
                    None
                };
                Ok(build_fund_detail(&lh, code, dca, live_q.get(code), extra.as_ref()))
            }

            ("GET", "/api/v1/diagnose/exposure") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let live_q = self.quotes_for_ledger(ledger, false);
                let (items, _, mv, _, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger, &live_q);
                let total_eq = mv + ledger.available_cash;
                let mut cls: HashMap<&str, f64> = HashMap::new();
                for h in &items {
                    let c = match h["asset_class"].as_str().unwrap_or("equity") {
                        "bond" => "固收债券",
                        "gold" => "黄金商品",
                        "global" => "海外权益",
                        _ => "A股权益",
                    };
                    // Convert 0..100 weight_pct to 0..1 fraction (matches Python API & ExposureCharts * 100)
                    *cls.entry(c).or_insert(0.0) += h["weight_pct"].as_f64().unwrap_or(0.0) / 100.0;
                }
                if ledger.available_cash > 0.0 && total_eq > 0.0 {
                    *cls.entry("可用现金").or_insert(0.0) += ledger.available_cash / total_eq;
                }
                let cls_clean: HashMap<&str, f64> = cls.into_iter().map(|(k, v)| (k, round4(v))).collect();
                let target_classes = json!({
                    "A股权益": 0.45,
                    "固收债券": 0.35,
                    "海外权益": 0.12,
                    "黄金商品": 0.08
                });
                Ok(json!({
                    "status": if items.is_empty() && ledger.available_cash <= 0.0 { "empty" } else { "ok" },
                    "holdings_count": items.len(),
                    "total_equity": round2(total_eq),
                    "asset_classes": cls_clean,
                    "target_classes": target_classes,
                    "top_industries": {}
                }))
            }

            ("GET", "/api/v1/diagnose/risk_check") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let live_q = self.quotes_for_ledger(ledger, false);
                let (items, _, _, _, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger, &live_q);
                let mut alerts = Vec::new();
                for h in &items {
                    let st = h["take_profit"]["status"].as_str().unwrap_or("");
                    if st == "LOCK_PARTIAL" || st == "HOLD_PENALTY" {
                        alerts.push(json!({
                            "level": if st == "LOCK_PARTIAL" { "high" } else { "medium" },
                            "dimension": h["take_profit"]["label"],
                            "title": format!("{} ({})", h["fund_name"].as_str().unwrap_or(""), h["fund_code"].as_str().unwrap_or("")),
                            "message": h["take_profit"]["action_tip"],
                            "action": h["take_profit"]["action_tip"]
                        }));
                    }
                }
                Ok(json!({
                    "active_sentry": {
                        "alert_count": alerts.len(),
                        "alerts": alerts
                    }
                }))
            }

            ("GET", "/api/v1/diagnose/ten_dim_votes") => {
                let (votes, bull_c, _neut_c, bear_c, valid_c, _breadth) = self.compute_ten_dim_votes(&lh);
                let overall = if valid_c == 0 {
                    "数据不足（0维实算）".to_string()
                } else if (bull_c as f64) / (valid_c as f64) >= 0.6 {
                    format!("偏多进攻（{valid_c}维实算）")
                } else if (bear_c as f64) / (valid_c as f64) >= 0.5 {
                    format!("偏空防守（{valid_c}维实算）")
                } else {
                    format!("均衡震荡（{valid_c}维实算）")
                };
                Ok(json!({
                    "overall_regime": overall,
                    "valid_count": valid_c,
                    "votes": votes
                }))
            }

            ("GET", "/api/v1/diagnose/overlap") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let eq_codes: Vec<String> = ledger
                    .holdings
                    .values()
                    .filter(|h| !h.fund_name.contains("债") && !h.fund_name.contains("货币"))
                    .map(|h| h.fund_code.clone())
                    .collect();
                let mut overlap_pairs = Vec::new();
                if self.allow_network && eq_codes.len() >= 2 {
                    let pos_map = live_net::fetch_top_stocks_for_codes(&eq_codes);
                    let keys: Vec<&String> = pos_map.keys().collect();
                    for i in 0..keys.len() {
                        for j in (i + 1)..keys.len() {
                            let c1 = keys[i];
                            let c2 = keys[j];
                            let s1: HashMap<&str, &str> = pos_map[c1].iter().map(|(sc, sn, _)| (sc.as_str(), sn.as_str())).collect();
                            let shared: Vec<String> = pos_map[c2]
                                .iter()
                                .filter(|(sc, _, _)| s1.contains_key(sc.as_str()))
                                .map(|(sc, sn, _)| format!("{sn}({sc})"))
                                .collect();
                            if !shared.is_empty() {
                                let n1 = ledger.holdings.get(c1).map(|h| h.fund_name.as_str()).unwrap_or(c1);
                                let n2 = ledger.holdings.get(c2).map(|h| h.fund_name.as_str()).unwrap_or(c2);
                                let denom = (pos_map[c1].len().min(pos_map[c2].len())).max(1) as f64;
                                let ov_pct = round2(((shared.len() as f64) / denom * 100.0).min(100.0));
                                let shared_preview = shared.iter().take(3).cloned().collect::<Vec<_>>().join("、");
                                overlap_pairs.push(json!({
                                    "pair_name": format!("{n1} × {n2}"),
                                    "stock_name": format!("共同重仓 {} 只：{}", shared.len(), shared_preview),
                                    "overlap_pct": ov_pct,
                                    "funds": vec![format!("{n1} ({c1})"), format!("{n2} ({c2})")],
                                    "fund_a": format!("{n1} ({c1})"),
                                    "fund_b": format!("{n2} ({c2})"),
                                    "overlap_count": shared.len(),
                                    "shared_stocks": shared
                                }));
                            }
                        }
                    }
                    overlap_pairs.sort_by(|a, b| b["overlap_count"].as_u64().cmp(&a["overlap_count"].as_u64()));
                }
                Ok(json!({
                    "status": "ok",
                    "funds_scanned": eq_codes.len(),
                    "overlap_pairs": overlap_pairs,
                    "message": if overlap_pairs.is_empty() {
                        "当前持仓权益基金前十大重仓股无显著扎堆重叠。"
                    } else {
                        "已基于最新季报前十大重仓股穿透计算两两重合度。"
                    }
                }))
            }

            ("GET", "/api/v1/diagnose/stress_test") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let live_q = self.quotes_for_ledger(ledger, false);
                let (items, _, mv, _, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger, &live_q);
                Ok(compute_dynamic_stress_test(&items, ledger.available_cash, mv + ledger.available_cash))
            }

            ("GET", "/api/v1/watchlist") => {
                let items: Vec<Value> = self
                    .store
                    .load_watchlist()
                    .into_iter()
                    .map(|w| {
                        let chg = lh
                            .code_to_idx
                            .get(&w.code)
                            .map(|&i| round2(lh.latest_nav_and_chg(i).1))
                            .unwrap_or(0.0);
                        json!({"code": w.code, "name": w.name, "asset_type": "fund", "change_pct": chg})
                    })
                    .collect();
                Ok(json!({"items": items}))
            }

            ("POST", "/api/v1/watchlist") => {
                let action = body["action"].as_str().unwrap_or("add").trim().to_lowercase();
                let code = body["code"].as_str().unwrap_or("").trim().to_string();
                let name = body["name"].as_str().unwrap_or(&code).trim().to_string();
                let mut list = self.store.load_watchlist();
                if action == "reset" {
                    list.clear();
                    self.store.save_watchlist(&list);
                } else if action == "remove" {
                    list.retain(|x| x.code != code);
                    self.store.save_watchlist(&list);
                } else if !code.is_empty() && !list.iter().any(|x| x.code == code) {
                    list.push(WatchlistItem { code, name });
                    self.store.save_watchlist(&list);
                }
                let items: Vec<Value> = list
                    .into_iter()
                    .map(|w| {
                        let chg = lh
                            .code_to_idx
                            .get(&w.code)
                            .map(|&i| round2(lh.latest_nav_and_chg(i).1))
                            .unwrap_or(0.0);
                        json!({"code": w.code, "name": w.name, "asset_type": "fund", "change_pct": chg})
                    })
                    .collect();
                Ok(json!({"items": items}))
            }

            ("DELETE", p) if p.starts_with("/api/v1/watchlist/") => {
                let code = p.trim_start_matches("/api/v1/watchlist/");
                let mut list = self.store.load_watchlist();
                list.retain(|x| x.code != code);
                self.store.save_watchlist(&list);
                let items: Vec<Value> = list
                    .into_iter()
                    .map(|w| json!({"code": w.code, "name": w.name, "asset_type": "fund", "change_pct": 0.0}))
                    .collect();
                Ok(json!({"items": items}))
            }

            ("GET", "/api/v1/tools/etf_premiums") => {
                if self.allow_network {
                    if let Ok(items) = live_net::fetch_live_etf_premiums() {
                        let alert_cnt = items
                            .iter()
                            .filter(|x| x["premium_pct"].as_f64().unwrap_or(0.0) >= 1.5)
                            .count();
                        return Ok(json!({
                            "alert_count": alert_cnt,
                            "is_offline_snapshot": false,
                            "snapshot_timestamp": Local::now().format("%Y-%m-%d %H:%M:%S").to_string(),
                            "source_label": "东方财富实时现价 vs IOPV（跨境/黄金ETF）",
                            "items": items
                        }));
                    }
                }
                Ok(json!({
                    "alert_count": 0,
                    "is_offline_snapshot": true,
                    "snapshot_timestamp": lh.meta.end_date,
                    "source_label": "当前离线（联网后自动刷新实时场内 ETF 溢价）",
                    "items": []
                }))
            }

            ("GET", "/api/v1/tools/dividend_advice") => {
                let erp_val = lh
                    .meta
                    .macro_snapshot
                    .as_ref()
                    .and_then(|m| m.erp_pct)
                    .unwrap_or(5.5);
                let erp_pctile = round1(((erp_val - 2.0) / 5.5 * 100.0).clamp(15.0, 95.0));
                let reinvest = erp_pctile >= 50.0;
                Ok(json!({
                    "ledger_id": params.get("ledger_id").cloned().unwrap_or_else(|| "my_ledger".to_string()),
                    "erp_percentile": erp_pctile,
                    "recommended_mode": if reinvest { "reinvest" } else { "cash" },
                    "recommended_label": if reinvest { "建议红利再投资（免申购费低位复利）" } else { "建议现金分红（高位落袋降波）" },
                    "summary": format!("当前股债性价比 ERP 约 {:.2}%（历史分位约 {:.0}%），{}。", erp_val, erp_pctile, if reinvest { "适合红利再投资免申购费滚雪球" } else { "适合现金分红落袋为安" })
                }))
            }

            ("GET", "/api/v1/audit/trackers") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let live_q = self.quotes_for_ledger(ledger, false);
                let (_, _, mv, _, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger, &live_q);
                let cur_eq = round2(mv + ledger.available_cash);
                let shadows = self.store.load_shadow_map();
                let shadow_tracker = if let Some(b) = shadows.get(&ledger.id) {
                    let base_eq = b["frozen_equity"].as_f64().unwrap_or(cur_eq).max(1.0);
                    let ret_pct = round2((cur_eq / base_eq - 1.0) * 100.0);
                    json!({
                        "status": "active",
                        "baseline_name": b["baseline_name"],
                        "frozen_date": b["frozen_date"],
                        "frozen_equity": base_eq,
                        "current_equity": cur_eq,
                        "since_frozen_return_pct": ret_pct
                    })
                } else {
                    json!({"status": "not_frozen", "message": "点击冻结当前组合基线，开启实盘 vs 影子组合对照"})
                };
                let logs = self.store.load_forward_audit();
                let three_way = compute_three_way_attribution_local(&lh, ledger, &live_q);
                let paper_summary = lh.meta.paper_trading.clone().unwrap_or_else(|| json!({
                    "inception_date": lh.meta.start_date,
                    "updated_at": lh.meta.end_date,
                    "initial_capital": 100000.0,
                    "tiers": []
                }));
                Ok(json!({
                    "ledger_id": ledger.id,
                    "shadow_tracker": shadow_tracker,
                    "forward_audit": {"status": "ready", "records_count": logs.len()},
                    "three_way_attribution": three_way,
                    "public_paper_trading": paper_summary,
                    "recent_logs_count": logs.len(),
                    "recent_logs": logs
                }))
            }

            ("POST", "/api/v1/shadow/freeze") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, body["ledger_id"].as_str());
                let live_q = self.quotes_for_ledger(ledger, false);
                let (items, _, mv, _, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger, &live_q);
                let bname = body["baseline_name"].as_str().unwrap_or("实盘快照基线");
                Ok(self.store.freeze_shadow_baseline(&ledger.id, bname, mv + ledger.available_cash, &items))
            }

            ("GET", "/api/v1/backups") => {
                let snaps = self.store.list_backups();
                Ok(json!({"count": snaps.len(), "snapshots": snaps}))
            }

            ("POST", "/api/v1/backups") => {
                let reason = body["reason"]
                    .as_str()
                    .filter(|s| !s.trim().is_empty())
                    .unwrap_or("手动冷备快照");
                let sid = self.store.create_backup(reason)?;
                Ok(json!({
                    "created": true,
                    "snapshot_id": sid,
                    "reason": reason,
                    "display_reason": humanize_backup_reason(reason)
                }))
            }

            ("POST", "/api/v1/backups/restore") => {
                let sid = body["snapshot_id"].as_str().unwrap_or("");
                let ok = self.store.restore_backup(sid)?;
                Ok(json!({"restored": ok, "snapshot_id": sid}))
            }

            _ => Err(format!("Unsupported local route: {m} {path}")),
        }
    }

    fn compute_proxy_indices(&self, lh: &CompactLakehouse) -> Value {
        let resolve = |sym: &str, default_label: &str| -> Value {
            if let Some(snap) = lh.meta.indices.get(sym) {
                if let Some(pt) = snap.point {
                    if pt > 0.0 {
                        return json!({
                            "name": if snap.name.is_empty() { default_label } else { snap.name.as_str() },
                            "point": round2(pt),
                            "change_pct": snap.change_pct.map(round2),
                            "is_fallback": snap.is_fallback
                        });
                    }
                }
            }
            json!({
                "name": default_label,
                "point": Value::Null,
                "change_pct": Value::Null,
                "is_fallback": true,
                "unavailable_reason": "offline"
            })
        };
        json!({
            "sh000300": resolve("sh000300", "沪深300"),
            "sh000688": resolve("sh000688", "科创50"),
            "sh000922": resolve("sh000922", "中证红利")
        })
    }

    /// Compute 10 real quantitative macro & market dimensions dynamically from nav_f32.bin + macro_snapshot
    fn compute_ten_dim_votes(&self, lh: &CompactLakehouse) -> (Vec<Value>, usize, usize, usize, usize, f64) {
        let avg_bucket = |target_canon: &str, kw: &str| -> (f64, f64, usize) {
            let mut sum_ret = 0.0_f64;
            let mut sum_bias = 0.0_f64;
            let mut cnt = 0usize;
            for (i, f) in lh.meta.funds.iter().enumerate() {
                let canon = crate::quant_engine::canonical_bucket_id(&f.bucket_10);
                let matched = canon == target_canon
                    || (target_canon == "pure_bond" && canon == "short_bond")
                    || (target_canon == "sector_theme_index" && (canon == "active_sector_growth" || canon == "quant_mid_small"))
                    || (!kw.is_empty() && f.name.contains(kw));
                if matched {
                    let st = compute_fund_stats(lh, i);
                    sum_ret += st.ret_20d_pct;
                    sum_bias += st.bias_20_pct;
                    cnt += 1;
                }
            }
            if cnt == 0 {
                (0.0, 0.0, 0)
            } else {
                (sum_ret / cnt as f64, sum_bias / cnt as f64, cnt)
            }
        };

        let (r_broad, b_broad, c_broad) = avg_bucket("broad_index", "沪深300");
        let (r_tech, b_tech, c_tech) = avg_bucket("sector_theme_index", "科创");
        let (r_div, _, c_div) = avg_bucket("dividend_value", "红利");
        let (r_bond, b_bond, c_bond) = avg_bucket("pure_bond", "纯债");
        let (r_gold, b_gold, c_gold) = avg_bucket("commodity_gold", "黄金");
        let (r_us, b_us, c_us) = avg_bucket("overseas_qdii", "纳斯达克");
        let (r_hk, _, c_hk) = avg_bucket("hk_offshore", "恒生");

        // Real market breadth & overheating across full lakehouse
        let mut above_ma20 = 0usize;
        let mut hot_cnt = 0usize;
        let total_f = lh.meta.n_funds.max(1);
        for i in 0..lh.meta.n_funds {
            let st = compute_fund_stats(lh, i);
            if st.bias_20_pct >= 0.0 {
                above_ma20 += 1;
            }
            if st.bias_20_pct > 3.5 {
                hot_cnt += 1;
            }
        }
        let breadth_pct = (above_ma20 as f64) * 100.0 / (total_f as f64);
        let hot_pct = (hot_cnt as f64) * 100.0 / (total_f as f64);

        let macro_s = lh.meta.macro_snapshot.as_ref();
        let cn10 = macro_s.and_then(|m| m.cn_yield_10y);
        let us10 = macro_s.and_then(|m| m.us_yield_10y);
        let spread_bp = macro_s.and_then(|m| m.cn_us_spread_bp);
        let erp_pct = macro_s.and_then(|m| m.erp_pct);
        let pe300 = macro_s.and_then(|m| m.hs300_pe_ttm);

        let mut rows: Vec<(&str, &str, String, &str)> = Vec::with_capacity(10);

        // 1. 沪深300 趋势动量
        if c_broad == 0 {
            rows.push(("沪深300大盘趋势", "数据缺失", "湖仓缺少沪深300样本，本维不参与计票".to_string(), "missing"));
        } else {
            let s1 = if b_broad > 0.5 && r_broad > 0.0 { "偏多" } else if b_broad < -2.0 { "偏空" } else { "中性" };
            rows.push(("沪深300大盘趋势", s1, format!("20日动量 {:+.2}%，MA20乖离 {:+.2}%（阈值 >+0.5%/<-2.0%）", r_broad, b_broad), "ok"));
        }

        // 2. 科创成长弹性
        if c_tech == 0 {
            rows.push(("科创成长弹性", "数据缺失", "湖仓缺少科技成长样本，本维不参与计票".to_string(), "missing"));
        } else {
            let s2 = if r_tech > 2.0 && b_tech > 0.0 { "偏多" } else if r_tech < -4.0 { "偏空" } else { "中性" };
            rows.push(("科创成长弹性", s2, format!("20日均涨跌 {:+.2}%，乖离 {:+.2}%（阈值 >+2.0%/<-4.0%）", r_tech, b_tech), "ok"));
        }

        // 3. 中证红利防御比
        if c_div == 0 {
            rows.push(("红利低波防御锚", "数据缺失", "湖仓缺少红利样本，本维不参与计票".to_string(), "missing"));
        } else {
            let div_spread = r_div - r_broad;
            let s3 = if r_div > 0.5 { "偏多" } else if r_div < -2.5 { "偏空" } else { "中性" };
            rows.push(("红利低波防御锚", s3, format!("红利池20日 {:+.2}%，相对宽基 {:+.2}%（阈值 >+0.5%/<-2.5%）", r_div, div_spread), "ok"));
        }

        // 4. 中债10Y与股债性价比 (ERP)
        let (s4, d4, st4) = match (erp_pct, cn10, pe300) {
            (Some(erp), Some(c10), Some(pe)) => {
                let sig = if erp >= 5.0 { "偏多" } else if erp <= 3.0 { "偏空" } else { "中性" };
                (sig, format!("沪深300 PE {:.1}x，中债10Y {:.2}%，ERP {:.2}%（>=5.0%偏多/<=3.0%偏空）", pe, c10, erp), "ok")
            }
            _ => ("数据缺失", "离线数据包未含 ERP/中债10Y/PE 快照，本维不参与计票".to_string(), "missing"),
        };
        rows.push(("股债性价比(ERP)", s4, d4, st4));

        // 5. 中美10Y利差与汇率压力
        let (s5, d5, st5) = match (spread_bp, cn10, us10) {
            (Some(sp), Some(c10), Some(u10)) => {
                let sig = if sp > -180.0 { "偏多" } else if sp < -280.0 { "偏空" } else { "中性" };
                (sig, format!("中债10Y {:.2}% vs 美债10Y {:.2}%，利差 {:+.1}bp（>-180偏多/<-280偏空）", c10, u10, sp), "ok")
            }
            _ => ("数据缺失", "离线数据包未含实时美债快照，本维不参与计票".to_string(), "missing"),
        };
        rows.push(("中美10Y利差", s5, d5, st5));

        // 6. 利率债避险趋势
        if c_bond == 0 {
            rows.push(("利率债底仓趋势", "数据缺失", "湖仓缺少纯债样本，本维不参与计票".to_string(), "missing"));
        } else {
            let s6 = if r_bond >= 0.0 && b_bond >= -0.2 { "偏多" } else if r_bond < -0.6 { "偏空" } else { "中性" };
            rows.push(("利率债底仓趋势", s6, format!("纯债池20日 {:+.2}%，MA20乖离 {:+.2}%（<-0.6%转空）", r_bond, b_bond), "ok"));
        }

        // 7. 黄金避险锚
        if c_gold == 0 {
            rows.push(("黄金商品避险", "数据缺失", "湖仓缺少黄金样本，本维不参与计票".to_string(), "missing"));
        } else {
            let s7 = if b_gold > 0.3 && r_gold > 0.0 { "偏多" } else if b_gold < -2.5 { "偏空" } else { "中性" };
            rows.push(("黄金商品避险", s7, format!("黄金池20日 {:+.2}%，MA20乖离 {:+.2}%（>+0.3%/<-2.5%）", r_gold, b_gold), "ok"));
        }

        // 8. 美股全球联动
        if c_us == 0 {
            rows.push(("美股全球联动", "数据缺失", "湖仓缺少美股QDII样本，本维不参与计票".to_string(), "missing"));
        } else {
            let s8 = if r_us > 1.0 && b_us > 0.0 { "偏多" } else if r_us < -3.0 { "偏空" } else { "中性" };
            rows.push(("美股全球联动", s8, format!("海外美股池20日 {:+.2}%，MA20乖离 {:+.2}%（>+1.0%/<-3.0%）", r_us, b_us), "ok"));
        }

        // 9. 全市场赚钱宽度 (MA20 站上率)
        let s9 = if breadth_pct >= 55.0 { "偏多" } else if breadth_pct <= 35.0 { "偏空" } else { "中性" };
        rows.push((
            "全市场宽度(MA20)",
            s9,
            format!("{}/{} 只基金站上MA20，宽度 {:.1}%（>=55%偏多/<=35%偏空）", above_ma20, total_f, breadth_pct),
            "ok",
        ));

        // 10. 拥挤度与港股情绪共振
        let s10 = if hot_pct > 30.0 { "偏空" } else if c_hk > 0 && r_hk > 1.0 && hot_pct < 20.0 { "偏多" } else { "中性" };
        rows.push((
            "拥挤度与港股情绪",
            s10,
            format!("偏热占比 {:.1}%（>30%转空），港股池20日 {:+.2}%", hot_pct, r_hk),
            "ok",
        ));

        let mut bull = 0usize;
        let mut neut = 0usize;
        let mut bear = 0usize;
        let mut valid = 0usize;
        let votes: Vec<Value> = rows
            .into_iter()
            .map(|(dim, sig, detail, status)| {
                if status == "ok" {
                    valid += 1;
                    match sig {
                        "偏多" => bull += 1,
                        "偏空" => bear += 1,
                        _ => neut += 1,
                    }
                }
                json!({"dimension": dim, "signal": sig, "detail": detail, "data_status": status})
            })
            .collect();

        (votes, bull, neut, bear, valid, breadth_pct)
    }
}

fn parse_csv(s: Option<&String>) -> Vec<String> {
    s.map(|v| {
        v.split(',')
            .map(|x| x.trim().to_string())
            .filter(|x| !x.is_empty())
            .collect()
    })
    .unwrap_or_default()
}

fn parse_solve_query(params: &HashMap<String, String>) -> SolveRequest {
    let mut r = SolveRequest::default();
    if let Some(v) = params.get("risk_level").or_else(|| params.get("tier")) {
        r.risk_level = v.clone();
    }
    if let Some(v) = params.get("model") {
        r.model_id = v.clone();
    }
    if let Some(v) = params.get("fund_count").and_then(|x| x.parse::<usize>().ok()) {
        r.fund_count = v;
    }
    if let Some(v) = params.get("amount").and_then(|x| x.parse::<f64>().ok()) {
        r.amount = v;
    }
    if let Some(v) = params.get("target_return_pct").and_then(|x| x.parse::<f64>().ok()) {
        r.target_return_pct = v;
    }
    if let Some(v) = params.get("horizon_months").and_then(|x| x.parse::<usize>().ok()) {
        r.horizon_months = v;
    }
    if let Some(v) = params.get("universe_mode") {
        r.universe_mode = v.clone();
    }
    if let Some(v) = params.get("period") {
        r.period = v.clone();
    }
    r.exclude_codes = parse_csv(params.get("exclude_codes"));
    r.include_codes = parse_csv(params.get("include_codes"));
    r
}

fn parse_solve_body(body: &Value) -> SolveRequest {
    let mut r = SolveRequest::default();
    if let Some(v) = body["risk_level"].as_str() {
        r.risk_level = v.to_string();
    }
    if let Some(v) = body["model"].as_str() {
        r.model_id = v.to_string();
    }
    if let Some(v) = body["fund_count"].as_u64() {
        r.fund_count = v as usize;
    }
    if let Some(v) = body["amount"].as_f64() {
        r.amount = v;
    }
    if let Some(v) = body["target_return_pct"].as_f64() {
        r.target_return_pct = v;
    }
    if let Some(v) = body["horizon_months"].as_u64() {
        r.horizon_months = v as usize;
    }
    if let Some(v) = body["universe_mode"].as_str() {
        r.universe_mode = v.to_string();
    }
    if let Some(v) = body["period"].as_str() {
        r.period = v.to_string();
    }
    if let Some(arr) = body["exclude_codes"].as_array() {
        r.exclude_codes = arr.iter().filter_map(|x| x.as_str().map(|s| s.to_string())).collect();
    }
    if let Some(arr) = body["include_codes"].as_array() {
        r.include_codes = arr.iter().filter_map(|x| x.as_str().map(|s| s.to_string())).collect();
    }
    r
}
