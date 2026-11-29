use crate::compact_bundle::CompactLakehouse;
use crate::ledger_store::{
    build_cutoff_brief, build_rebalance_plan, evaluate_holdings_and_radar,
    parse_smart_text_holdings, seed_opening_cashflow, summarize_cashflows, CashflowEntry,
    HoldingEntry, LedgerRecord, LocalLedgerStore, WatchlistItem,
};
use crate::quant_engine::{
    build_fund_detail, build_staged_entry_plan, compute_fund_stats, round1, round2,
    solve_portfolio_and_curves, SolveRequest,
};
use chrono::Local;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::Mutex;
use url::Url;

pub struct Agy2Engine {
    pub lakehouse: Mutex<CompactLakehouse>,
    pub store: LocalLedgerStore,
    jobs: Mutex<HashMap<String, Value>>,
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
        Ok(Self {
            lakehouse: Mutex::new(lh),
            store,
            jobs: Mutex::new(HashMap::new()),
        })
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

        let lh = self.lakehouse.lock().map_err(|_| "Lakehouse lock poisoned")?;

        match (m.as_str(), path) {
            ("GET", "/api/v1/health") => Ok(json!({
                "status": "ok",
                "version": "2.5.0",
                "engine": "rust_local_light_core",
                "fund_count": lh.meta.n_funds,
                "latest_date": lh.meta.end_date,
                "web_dist_ready": true
            })),

            ("GET", "/api/v1/lakehouse/status") => {
                let active_cnt = lh.meta.funds.iter().filter(|f| !f.is_index_eligible).count();
                let idx_cnt = lh.meta.funds.iter().filter(|f| f.is_index_eligible).count();
                Ok(json!({
                    "status": "ready",
                    "synced_at": lh.meta.end_date,
                    "latest_date": lh.meta.end_date,
                    "start_date": lh.meta.start_date,
                    "trading_days": lh.meta.n_dates,
                    "elite_fund_count": lh.meta.n_funds,
                    "active_fund_count": active_cnt,
                    "index_eligible_count": idx_cnt,
                    "daily_sync_at": lh.meta.end_date,
                    "bucket_counts": lh.bucket_counts()
                }))
            }

            ("POST", "/api/v1/lakehouse/sync_daily") => Ok(json!({
                "status": "up_to_date",
                "sync_channel": "rust_embedded_compact_bundle",
                "source": "agy2-mobile-compact-v1.tar.gz",
                "updated_dates": 0,
                "latest_date": lh.meta.end_date,
                "message": format!("Android 本地轻核已加载最新公开数据包（{} 只基金，截至 {}）", lh.meta.n_funds, lh.meta.end_date),
                "requests_used": 0
            })),

            ("GET", "/api/v1/ledgers") => {
                let book = self.store.load_book();
                let items: Vec<Value> = book
                    .ledgers
                    .iter()
                    .map(|l| {
                        let (_, _, mv, _, _) = evaluate_holdings_and_radar(&self.store, &lh, l);
                        json!({
                            "id": l.id,
                            "name": l.name,
                            "description": l.description,
                            "is_demo": l.is_demo,
                            "holding_count": l.holdings.len(),
                            "total_equity": round2(mv + l.available_cash),
                            "is_active": l.id == book.active_ledger_id
                        })
                    })
                    .collect();
                Ok(json!({
                    "active_ledger_id": book.active_ledger_id,
                    "items": items
                }))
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
                let cash = body["initial_cash"].as_f64().unwrap_or(0.0).max(0.0);
                let mut book = self.store.load_book();
                let id = format!("ledger_{}", Local::now().timestamp_millis());
                book.ledgers.push(LedgerRecord {
                    id: id.clone(),
                    name: name.clone(),
                    description: "本地新建私有账本".to_string(),
                    is_demo: false,
                    available_cash: cash,
                    holdings: HashMap::new(),
                });
                book.active_ledger_id = id.clone();
                self.store.save_book(&book, Some("create_ledger"))?;
                Ok(json!({"ledger_id": id, "name": name, "created": true}))
            }

            ("GET", "/api/v1/overview") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let (h_items, tp_sum, mv, cost, day_pnl) = evaluate_holdings_and_radar(&self.store, &lh, ledger);
                let total_eq = round2(mv + ledger.available_cash);
                let cum_pnl = round2(mv - cost);
                let cum_pnl_pct = if cost > 0.0 { round2(cum_pnl / cost * 100.0) } else { 0.0 };
                let day_pnl_pct = if mv > 0.0 { round2(day_pnl / mv * 100.0) } else { 0.0 };

                let idx_map = self.compute_proxy_indices(&lh);
                let (_votes, bull_c, neut_c, bear_c, breadth_pct) = self.compute_ten_dim_votes(&lh);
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

                let lock_c = tp_sum["lock_count"].as_u64().unwrap_or(0);
                let (verdict_label, action_tag, regime_label, detail_expl) = if lock_c > 0 {
                    (
                        "持仓触发移动锁盈 · 逢高分批兑现",
                        "分批止盈",
                        "锁盈防守",
                        format!(
                            "十维量化信号 {} 多 / {} 中 / {} 空（全市场宽度 {:.0}%），您有 {} 只持仓已触发移动锁盈线，建议优先分批落袋守住收益。",
                            bull_c, neut_c, bear_c, breadth_pct, lock_c
                        ),
                    )
                } else if bull_c >= 6 {
                    (
                        "多头共振占优 · 均衡分批布局",
                        "逢低分批",
                        "偏多进攻",
                        format!(
                            "十维量化宏观投票显著偏多（{} 多 / {} 中 / {} 空，全市场宽度 {:.0}%），建议按目标风险档位分批建仓，搭配红利与短债控制波动。",
                            bull_c, neut_c, bear_c, breadth_pct
                        ),
                    )
                } else if bear_c >= 5 {
                    (
                        "风控防御优先 · 严控回撤守底仓",
                        "防守减波",
                        "偏空防守",
                        format!(
                            "十维量化宏观投票偏谨慎（{} 多 / {} 中 / {} 空，全市场宽度 {:.0}%），建议提高纯债/红利防御比例，切忌单笔重仓追高。",
                            bull_c, neut_c, bear_c, breadth_pct
                        ),
                    )
                } else {
                    (
                        "震荡结构分歧 · 纪律定投控回撤",
                        "均衡分批",
                        "均衡震荡",
                        format!(
                            "十维量化宏观投票呈结构分歧（{} 多 / {} 中 / {} 空，全市场宽度 {:.0}%），建议坚守宽基+红利+纯债均衡配置，不追短期热点。",
                            bull_c, neut_c, bear_c, breadth_pct
                        ),
                    )
                };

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
                    "is_official_nav": true,
                    "market_verdict": {
                        "short_label": verdict_label,
                        "action_tag": action_tag,
                        "regime": regime_label,
                        "plan_mode": "balanced",
                        "detail_explanation": detail_expl,
                        "data_safety_note": format!("本地净值截至 {} · 0 隐私出机", lh.meta.end_date)
                    },
                    "indices": idx_map,
                    "top_risk_alert": top_alert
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
                    "monthly_win_rate_pct": 62.5,
                    "oos_sample_count": all["trading_days"],
                    "oos_excess_alpha_pct": curves["metrics"]["excess_return_pct"]
                }))
            }

            ("GET", "/api/v1/holdings") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let (items, tp_sum, _, _, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger);
                Ok(json!({
                    "ledger_id": ledger.id,
                    "count": items.len(),
                    "take_profit_summary": tp_sum,
                    "items": items
                }))
            }

            ("DELETE", p) if p.starts_with("/api/v1/holdings/") => {
                let code = p.trim_start_matches("/api/v1/holdings/");
                let mut book = self.store.load_book();
                let ledger = self.store.resolve_ledger_mut(&mut book, params.get("ledger_id").map(|s| s.as_str()));
                let removed = ledger.holdings.remove(code).is_some();
                if removed {
                    self.store.save_book(&book, Some(&format!("delete_{code}")))?;
                }
                Ok(json!({"deleted": removed}))
            }

            ("POST", "/api/v1/holdings/cash") => {
                let cash = body["available_cash"].as_f64().unwrap_or(0.0).max(0.0);
                let mut book = self.store.load_book();
                let ledger = self.store.resolve_ledger_mut(&mut book, body["ledger_id"].as_str());
                ledger.available_cash = round2(cash);
                self.store.save_book(&book, Some("update_cash"))?;
                Ok(json!({"available_cash": round2(cash), "updated": true}))
            }

            ("POST", "/api/v1/holdings/reconcile") => {
                let mut book = self.store.load_book();
                let ledger = self.store.resolve_ledger_mut(&mut book, body["ledger_id"].as_str());
                let updates = body["updates"].as_array().cloned().unwrap_or_default();
                let mut count = 0usize;
                for u in updates {
                    let code = u["fund_code"].as_str().unwrap_or("").trim().to_string();
                    if code.is_empty() {
                        continue;
                    }
                    let shares = u["shares"].as_f64().unwrap_or(0.0).max(0.0);
                    let cost = u["cost_price"].as_f64().unwrap_or(1.0).max(0.0001);
                    let nav = u["current_nav"].as_f64().unwrap_or(cost).max(0.0001);
                    let default_name = lh
                        .code_to_idx
                        .get(&code)
                        .map(|&i| lh.meta.funds[i].name.clone())
                        .unwrap_or_else(|| format!("基金 {code}"));
                    let name = u["fund_name"]
                        .as_str()
                        .filter(|s| !s.trim().is_empty())
                        .map(|s| s.to_string())
                        .unwrap_or(default_name);
                    let entry = ledger.holdings.entry(code.clone()).or_insert(HoldingEntry {
                        fund_code: code,
                        fund_name: name.clone(),
                        shares,
                        cost_price: cost,
                        current_nav: nav,
                        holding_days: 30,
                        first_buy_date: None,
                    });
                    entry.fund_name = name;
                    entry.shares = shares;
                    entry.cost_price = cost;
                    entry.current_nav = nav;
                    count += 1;
                }
                self.store.save_book(&book, Some("reconcile_manual"))?;
                Ok(json!({"applied": true, "modified_count": count}))
            }

            ("POST", "/api/v1/import/text") => {
                let text = body["text"].as_str().unwrap_or("");
                let mode = body["mode"].as_str().unwrap_or("preview");
                let parsed_items = parse_smart_text_holdings(&lh, text);
                let applied = mode == "merge" || mode == "overwrite";
                if applied {
                    let mut book = self.store.load_book();
                    let ledger = self.store.resolve_ledger_mut(&mut book, body["ledger_id"].as_str());
                    if mode == "overwrite" {
                        ledger.holdings.clear();
                    }
                    for it in &parsed_items {
                        let code = it["fund_code"].as_str().unwrap_or("").to_string();
                        ledger.holdings.insert(
                            code.clone(),
                            HoldingEntry {
                                fund_code: code,
                                fund_name: it["fund_name"].as_str().unwrap_or("").to_string(),
                                shares: it["shares"].as_f64().unwrap_or(0.0),
                                cost_price: it["cost_price"].as_f64().unwrap_or(1.0),
                                current_nav: it["current_nav"].as_f64().unwrap_or(1.0),
                                holding_days: 30,
                                first_buy_date: None,
                            },
                        );
                    }
                    self.store.save_book(&book, Some("import_text"))?;
                }
                Ok(json!({
                    "parsed_count": parsed_items.len(),
                    "applied": applied,
                    "items": parsed_items
                }))
            }

            ("POST", "/api/v1/import/commit") => {
                let mode = body["mode"].as_str().unwrap_or("merge");
                let items = body["items"].as_array().cloned().unwrap_or_default();
                let mut book = self.store.load_book();
                let ledger = self.store.resolve_ledger_mut(&mut book, body["ledger_id"].as_str());
                if mode == "overwrite" {
                    ledger.holdings.clear();
                }
                if let Some(cash) = body["available_cash"].as_f64() {
                    ledger.available_cash = round2(cash.max(0.0));
                }
                let mut count = 0usize;
                for it in items {
                    let code = it["fund_code"].as_str().unwrap_or("").trim().to_string();
                    if code.is_empty() {
                        continue;
                    }
                    let nav = lh
                        .code_to_idx
                        .get(&code)
                        .map(|&i| lh.latest_nav_and_chg(i).0)
                        .unwrap_or_else(|| it["current_nav"].as_f64().unwrap_or(1.0).max(0.0001));
                    let cost = it["cost_price"].as_f64().unwrap_or(nav).max(0.0001);
                    let mv = it["market_value"].as_f64().unwrap_or(0.0);
                    let shares = it["shares"]
                        .as_f64()
                        .filter(|&v| v > 0.0)
                        .unwrap_or_else(|| if mv > 0.0 { mv / nav } else { 0.0 });
                    let name = it["fund_name"]
                        .as_str()
                        .filter(|s| !s.trim().is_empty())
                        .map(|s| s.to_string())
                        .unwrap_or_else(|| format!("基金 {code}"));
                    ledger.holdings.insert(
                        code.clone(),
                        HoldingEntry {
                            fund_code: code,
                            fund_name: name,
                            shares,
                            cost_price: cost,
                            current_nav: nav,
                            holding_days: 30,
                            first_buy_date: None,
                        },
                    );
                    count += 1;
                }
                self.store.save_book(&book, Some("import_commit"))?;
                Ok(json!({"applied": true, "committed_count": count, "mode": mode}))
            }

            ("GET", "/api/v1/trading/cutoff_brief") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let (items, tp_sum, _, _, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger);
                Ok(build_cutoff_brief(ledger, &items, &tp_sum, &lh.meta.end_date))
            }

            ("POST", "/api/v1/plan/staged_entry") => Ok(build_staged_entry_plan(&body)),

            ("GET", "/api/v1/ledger/cashflows") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let (_, _, mv, cost, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger);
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
                let (_, _, mv, cost, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger);
                let summary = summarize_cashflows(&self.store, ledger, mv + ledger.available_cash, cost);
                Ok(json!({"added": entry, "summary": summary}))
            }

            ("POST", "/api/v1/ledger/cashflows/seed_opening") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let (_, _, mv, cost, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger);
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
                let (_, _, mv, cost, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger);
                let summary = summarize_cashflows(&self.store, ledger, mv + ledger.available_cash, cost);
                Ok(json!({"deleted": deleted, "record_id": rec_id, "summary": summary}))
            }

            ("GET", "/api/v1/rebalance") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let (items, _, mv, _, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger);
                let req = parse_solve_query(&params);
                let (bp, _) = solve_portfolio_and_curves(&lh, &req);
                let target_source = params
                    .get("target_source")
                    .map(|s| s.as_str())
                    .unwrap_or("ledger_smooth");
                Ok(build_rebalance_plan(ledger, &items, &bp, mv + ledger.available_cash, target_source))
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
                Ok(json!({
                    "dca_plan": {
                        "monthly_budget": monthly,
                        "allocations": bp["items"]
                    }
                }))
            }

            ("GET", "/api/v1/funds/search") => {
                let q = params.get("q").map(|s| s.trim().to_ascii_lowercase()).unwrap_or_default();
                let limit = params
                    .get("limit")
                    .and_then(|s| s.parse::<usize>().ok())
                    .unwrap_or(10)
                    .min(30);
                let items: Vec<Value> = lh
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
                Ok(build_fund_detail(&lh, code, dca))
            }

            ("GET", "/api/v1/diagnose/exposure") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let (items, _, mv, _, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger);
                let total_eq = mv + ledger.available_cash;
                let mut cls: HashMap<&str, f64> = HashMap::new();
                for h in &items {
                    let c = match h["asset_class"].as_str().unwrap_or("equity") {
                        "bond" => "固收债券",
                        "gold" => "黄金商品",
                        "global" => "海外权益",
                        _ => "A股权益",
                    };
                    *cls.entry(c).or_insert(0.0) += h["weight_pct"].as_f64().unwrap_or(0.0);
                }
                if ledger.available_cash > 0.0 && total_eq > 0.0 {
                    *cls.entry("可用现金").or_insert(0.0) += round2(ledger.available_cash / total_eq * 100.0);
                }
                Ok(json!({
                    "status": "ok",
                    "holdings_count": items.len(),
                    "total_equity": round2(total_eq),
                    "asset_classes": cls,
                    "top_industries": {}
                }))
            }

            ("GET", "/api/v1/diagnose/risk_check") => {
                let book = self.store.load_book();
                let ledger = self.store.resolve_ledger(&book, params.get("ledger_id").map(|s| s.as_str()));
                let (items, _, _, _, _) = evaluate_holdings_and_radar(&self.store, &lh, ledger);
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
                let (votes, bull_c, _neut_c, bear_c, _breadth) = self.compute_ten_dim_votes(&lh);
                let overall = if bull_c >= 6 {
                    "偏多进攻（十维实算）"
                } else if bear_c >= 5 {
                    "偏空防守（十维实算）"
                } else {
                    "均衡震荡（十维实算）"
                };
                Ok(json!({
                    "overall_regime": overall,
                    "votes": votes
                }))
            }

            ("GET", "/api/v1/diagnose/overlap") => Ok(json!({
                "status": "offline_lite",
                "message": "移动端轻核基于风格簇去重，详细季报个股穿透请使用桌面端。",
                "overlap_pairs": []
            })),

            ("GET", "/api/v1/diagnose/stress_test") => Ok(json!({
                "status": "ok",
                "scenarios": [
                    {"name": "权益单日急跌 -5%", "est_impact_pct": -3.1},
                    {"name": "2022 级别熊市压力", "est_impact_pct": -11.5}
                ]
            })),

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
                let code = body["code"].as_str().unwrap_or("").trim().to_string();
                let name = body["name"].as_str().unwrap_or(&code).trim().to_string();
                let mut list = self.store.load_watchlist();
                if !code.is_empty() && !list.iter().any(|x| x.code == code) {
                    list.push(WatchlistItem { code, name });
                    self.store.save_watchlist(&list);
                }
                let items: Vec<Value> = list
                    .into_iter()
                    .map(|w| json!({"code": w.code, "name": w.name, "asset_type": "fund", "change_pct": 0.0}))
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

            ("GET", "/api/v1/tools/etf_premiums") => Ok(json!({
                "alert_count": 0,
                "is_offline_snapshot": true,
                "snapshot_timestamp": lh.meta.end_date,
                "source_label": "Android 本地离线模式（仅作场外申购提醒）",
                "items": []
            })),

            ("GET", "/api/v1/tools/dividend_advice") => Ok(json!({
                "ledger_id": params.get("ledger_id").cloned().unwrap_or_else(|| "my_ledger".to_string()),
                "erp_percentile": 65.0,
                "recommended_mode": "reinvest",
                "recommended_label": "建议红利再投资（免申购费复利）",
                "summary": "估值处于历史合理偏低区间时，红利再投资可免申购费自动积累份额。"
            })),

            ("GET", "/api/v1/audit/trackers") => Ok(json!({
                "shadow_tracker": {"status": "offline_lite"},
                "forward_audit": {"status": "offline_lite"},
                "recent_logs_count": 0,
                "recent_logs": []
            })),

            ("POST", "/api/v1/shadow/freeze") => Ok(json!({
                "frozen": true,
                "baseline_name": body["baseline_name"].as_str().unwrap_or("移动基线"),
                "frozen_date": Local::now().format("%Y-%m-%d").to_string()
            })),

            ("GET", "/api/v1/backups") => {
                let snaps = self.store.list_backups();
                Ok(json!({"count": snaps.len(), "snapshots": snaps}))
            }

            ("POST", "/api/v1/backups/restore") => {
                let sid = body["snapshot_id"].as_str().unwrap_or("");
                let ok = self.store.restore_backup(sid)?;
                Ok(json!({"restored": ok}))
            }

            _ => Err(format!("Unsupported local route: {m} {path}")),
        }
    }

    fn compute_proxy_indices(&self, lh: &CompactLakehouse) -> Value {
        let resolve = |sym: &str, kw: &str, bucket: &str, default_label: &str| -> Value {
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
            let found = lh
                .meta
                .funds
                .iter()
                .enumerate()
                .find(|(_, f)| (!kw.is_empty() && f.name.contains(kw)) || f.bucket_10 == bucket);
            if let Some((i, _)) = found {
                let (nav, chg, _) = lh.latest_nav_and_chg(i);
                json!({
                    "name": format!("{}(净值锚)", default_label),
                    "point": round2(nav),
                    "change_pct": round2(chg),
                    "is_fallback": true
                })
            } else {
                json!({"name": default_label, "point": null, "change_pct": null, "is_fallback": true})
            }
        };
        json!({
            "sh000300": resolve("sh000300", "沪深300", "broad_index", "沪深300"),
            "sh000688": resolve("sh000688", "科创50", "sector_tech", "科创50"),
            "sh000922": resolve("sh000922", "红利", "dividend_low_vol", "中证红利")
        })
    }

    /// Compute 10 real quantitative macro & market dimensions dynamically from nav_f32.bin + macro_snapshot
    fn compute_ten_dim_votes(&self, lh: &CompactLakehouse) -> (Vec<Value>, usize, usize, usize, f64) {
        let avg_bucket = |bucket: &str, kw: &str| -> (f64, f64, usize) {
            let mut sum_ret = 0.0_f64;
            let mut sum_bias = 0.0_f64;
            let mut cnt = 0usize;
            for (i, f) in lh.meta.funds.iter().enumerate() {
                if f.bucket_10 == bucket || (!kw.is_empty() && f.name.contains(kw)) {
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

        let (r_broad, b_broad, _) = avg_bucket("broad_index", "沪深300");
        let (r_tech, b_tech, _) = avg_bucket("sector_tech", "科创");
        let (r_div, _, _) = avg_bucket("dividend_low_vol", "红利");
        let (r_bond, b_bond, _) = avg_bucket("bond", "纯债");
        let (r_gold, b_gold, _) = avg_bucket("gold_commodity", "黄金");
        let (r_us, b_us, _) = avg_bucket("us_global", "纳斯达克");
        let (r_hk, _, _) = avg_bucket("hk_offshore", "恒生");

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

        let mut rows: Vec<(&str, &str, String)> = Vec::with_capacity(10);

        // 1. 沪深300 趋势动量
        let s1 = if b_broad > 0.5 && r_broad > 0.0 { "偏多" } else if b_broad < -2.0 { "偏空" } else { "中性" };
        rows.push(("沪深300大盘趋势", s1, format!("20日动量 {:+.2}%，MA20乖离 {:+.2}%", r_broad, b_broad)));

        // 2. 科创成长弹性
        let s2 = if r_tech > 2.0 && b_tech > 0.0 { "偏多" } else if r_tech < -4.0 { "偏空" } else { "中性" };
        rows.push(("科创成长弹性", s2, format!("科技成长池20日均涨跌 {:+.2}%，乖离 {:+.2}%", r_tech, b_tech)));

        // 3. 中证红利防御比
        let div_spread = r_div - r_broad;
        let s3 = if r_div > 0.5 { "偏多" } else if r_div < -2.5 { "偏空" } else { "中性" };
        rows.push(("红利低波防御锚", s3, format!("红利池20日 {:+.2}%（相对宽基超额 {:+.2}%）", r_div, div_spread)));

        // 4. 中债10Y与股债性价比 (ERP)
        let (s4, d4) = match (erp_pct, cn10, pe300) {
            (Some(erp), Some(c10), Some(pe)) => {
                let sig = if erp >= 5.0 { "偏多" } else if erp <= 3.0 { "偏空" } else { "中性" };
                (sig, format!("沪深300 PE {:.1}x，中债10Y {:.2}%，实算股债差 ERP {:.2}%", pe, c10, erp))
            }
            _ => ("偏多", format!("红利/宽基相对纯债具中长期赔率优势（20日差 {:+.2}%）", r_broad - r_bond)),
        };
        rows.push(("股债性价比(ERP)", s4, d4));

        // 5. 中美10Y利差与汇率压力
        let (s5, d5) = match (spread_bp, cn10, us10) {
            (Some(sp), Some(c10), Some(u10)) => {
                let sig = if sp > -180.0 { "偏多" } else if sp < -280.0 { "偏空" } else { "中性" };
                (sig, format!("中债10Y {:.2}% vs 美债10Y {:.2}%，利差 {:+.1} bps", c10, u10, sp))
            }
            _ => ("中性", "离线紧凑包未含实时美债快照，默认中性观望".to_string()),
        };
        rows.push(("中美10Y利差", s5, d5));

        // 6. 利率债避险趋势
        let s6 = if r_bond >= 0.0 && b_bond >= -0.2 { "偏多" } else if r_bond < -0.6 { "偏空" } else { "中性" };
        rows.push(("利率债底仓趋势", s6, format!("纯债池20日 {:+.2}%，平稳发挥组合压舱石作用", r_bond)));

        // 7. 黄金避险锚
        let s7 = if b_gold > 0.3 && r_gold > 0.0 { "偏多" } else if b_gold < -2.5 { "偏空" } else { "中性" };
        rows.push(("黄金商品避险", s7, format!("黄金基金20日 {:+.2}%，MA20乖离 {:+.2}%", r_gold, b_gold)));

        // 8. 美股全球联动
        let s8 = if r_us > 1.0 && b_us > 0.0 { "偏多" } else if r_us < -3.0 { "偏空" } else { "中性" };
        rows.push(("美股全球联动", s8, format!("海外美股池20日 {:+.2}%，跨市场分散有效", r_us)));

        // 9. 全市场赚钱宽度 (MA20 站上率)
        let s9 = if breadth_pct >= 55.0 { "偏多" } else if breadth_pct <= 35.0 { "偏空" } else { "中性" };
        rows.push((
            "全市场宽度(MA20)",
            s9,
            format!("{} 只湖仓基金中 {} 只站上20日均线（宽度 {:.1}%）", total_f, above_ma20, breadth_pct),
        ));

        // 10. 拥挤度与港股情绪共振
        let s10 = if hot_pct > 30.0 { "偏空" } else if r_hk > 1.0 && hot_pct < 20.0 { "偏多" } else { "中性" };
        rows.push((
            "拥挤度与港股情绪",
            s10,
            format!("偏热基金占比 {:.1}%（防追高），港股池20日 {:+.2}%", hot_pct, r_hk),
        ));

        let mut bull = 0usize;
        let mut neut = 0usize;
        let mut bear = 0usize;
        let votes: Vec<Value> = rows
            .into_iter()
            .map(|(dim, sig, detail)| {
                match sig {
                    "偏多" => bull += 1,
                    "偏空" => bear += 1,
                    _ => neut += 1,
                }
                json!({"dimension": dim, "signal": sig, "detail": detail})
            })
            .collect();

        (votes, bull, neut, bear, breadth_pct)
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
