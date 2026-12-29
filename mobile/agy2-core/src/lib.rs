pub mod advisory_diagnosis;
pub mod briefing;
pub mod compact_bundle;
pub mod ledger_store;
pub mod live_net;
pub mod news_feed;
pub mod quant_engine;
pub mod router;
pub mod trade_calendar;

pub use compact_bundle::CompactLakehouse;
pub use router::Agy2Engine;

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ledger_store::{adaptive_take_profit_profile, compute_xirr};
    use chrono::NaiveDate;
    use flate2::write::GzEncoder;
    use flate2::Compression;
    use serde_json::json;
    use tar::Builder;

    fn build_synthetic_compact_bundle() -> Vec<u8> {
        let n_dates = 600usize;
        let funds = vec![
            ("110020", "易方达沪深300ETF联接A", "broad_index", "A股核心宽基", "equity", true, 0.20),
            ("007467", "华泰柏瑞中证红利低波ETF联接A", "dividend_value", "红利低波价值", "equity", true, 0.50),
            ("501025", "鹏华中证香港银行投资指数(LOF)A", "hk_offshore", "港股与沪港深", "hk_equity", true, 0.60),
            ("000171", "易方达裕丰回报债券A", "pure_bond", "纯债固收", "bond", true, 0.40),
            ("002963", "易方达黄金ETF联接C", "commodity_gold", "纯黄金避险", "gold", true, 0.50),
            ("000055", "广发纳斯达克100ETF联接A", "overseas_qdii", "海外QDII跨市场", "qdii", true, 0.60),
            ("011612", "华夏科创50ETF联接A", "sector_theme_index", "行业主题指数", "equity", true, 0.50),
        ];
        let n_funds = funds.len();
        let start = NaiveDate::from_ymd_opt(2021, 6, 1).unwrap();
        let dates: Vec<String> = (0..n_dates)
            .map(|i| (start + chrono::Duration::days((i as i64) * 2)).format("%Y-%m-%d").to_string())
            .collect();

        let mut nav_bytes = Vec::with_capacity(n_dates * n_funds * 4);
        for d in 0..n_dates {
            let t = d as f64;
            let vals = [
                1.0 + 0.0004 * t + 0.08 * (t / 25.0).sin(),
                1.0 + 0.0005 * t + 0.04 * (t / 30.0).cos(),
                1.0 + 0.00045 * t + 0.05 * (t / 28.0).cos(),
                1.0 + 0.00018 * t + 0.004 * (t / 20.0).sin(),
                1.0 + 0.00035 * t + 0.03 * (t / 35.0).sin(),
                1.0 + 0.00065 * t + 0.09 * (t / 22.0).sin(),
                1.0 + 0.00055 * t + 0.14 * (t / 18.0).cos(),
            ];
            for v in vals {
                nav_bytes.extend_from_slice(&(v as f32).to_le_bytes());
            }
        }

        let funds_json: Vec<serde_json::Value> = funds
            .iter()
            .map(|(c, n, b, bl, ac, idx, fee)| {
                json!({
                    "code": c,
                    "name": n,
                    "bucket_10": b,
                    "bucket_label": bl,
                    "asset_class": ac,
                    "is_index_eligible": idx,
                    "est_total_operating_fee": fee,
                    "daily_limit_amount": 1e10,
                    "purchase_status": "开放申购",
                    "real_scale_yi": 25.0
                })
            })
            .collect();

        let meta_str = serde_json::to_string(&json!({
            "schema_version": "1.0",
            "dtype": "float32_le",
            "layout": "row_major_dates_x_funds",
            "n_dates": n_dates,
            "n_funds": n_funds,
            "start_date": dates.first().unwrap(),
            "end_date": dates.last().unwrap(),
            "dates": dates,
            "funds": funds_json
        }))
        .unwrap();

        let mut tar_gz = Vec::new();
        {
            let enc = GzEncoder::new(&mut tar_gz, Compression::default());
            let mut builder = Builder::new(enc);

            let mut h1 = tar::Header::new_gnu();
            h1.set_size(meta_str.len() as u64);
            h1.set_cksum();
            builder.append_data(&mut h1, "bundle_meta.json", meta_str.as_bytes()).unwrap();

            let mut h2 = tar::Header::new_gnu();
            h2.set_size(nav_bytes.len() as u64);
            h2.set_cksum();
            builder.append_data(&mut h2, "nav_f32.bin", nav_bytes.as_slice()).unwrap();

            builder.finish().unwrap();
        }
        tar_gz
    }

    #[test]
    fn test_quant_solve_weights_sum_to_100_and_anti_crowding() {
        let raw = build_synthetic_compact_bundle();
        let td = tempfile::tempdir().unwrap();
        let engine = Agy2Engine::from_tar_gz_bytes(&raw, td.path().to_path_buf()).unwrap().with_network(false);

        let resp = engine
            .dispatch(
                "POST",
                "/api/v1/quant/solve",
                Some(r#"{"risk_level":"C3","model":"all_weather","fund_count":5,"amount":50000,"target_return_pct":15,"horizon_months":24,"universe_mode":"index_only","period":"1y"}"#),
            )
            .unwrap();
        assert_eq!(resp["status"], "done");
        let bp = &resp["result"]["blueprint"];
        let items = bp["items"].as_array().unwrap();
        assert_eq!(items.len(), 5);
        let w_sum: f64 = items.iter().map(|it| it["weight_pct"].as_f64().unwrap()).sum();
        assert!((w_sum - 100.0).abs() < 0.15, "Weights must sum to 100%, got {w_sum}");

        // Verify HK Bank fund shares dividend_bank style cluster
        let lh = engine.lakehouse.lock().unwrap();
        let hk_bank = lh.meta.funds.iter().find(|f| f.code == "501025").unwrap();
        assert_eq!(crate::quant_engine::classify_style_cluster(hk_bank), "dividend_bank");
    }

    #[test]
    fn test_xirr_precision_opening_guard_and_hwm_take_profit() {
        let raw = build_synthetic_compact_bundle();
        let td = tempfile::tempdir().unwrap();
        let engine = Agy2Engine::from_tar_gz_bytes(&raw, td.path().to_path_buf()).unwrap().with_network(false);

        // 1. Exact XIRR check: -10000 on 2025-01-01 -> +11000 on 2026-01-01 => ~10.0%
        let x = compute_xirr(&[
            (NaiveDate::from_ymd_opt(2025, 1, 1).unwrap(), -10000.0),
            (NaiveDate::from_ymd_opt(2026, 1, 1).unwrap(), 11000.0),
        ])
        .unwrap();
        assert!((x - 10.0).abs() < 0.2, "Expected ~10% XIRR, got {x}");

        // 2. Adaptive profile parity
        assert_eq!(adaptive_take_profit_profile("测试人工智能芯片联接A", "sector_tech").0, 22.0);
        assert_eq!(adaptive_take_profit_profile("测试固收+二级债基A", "bond_plus").0, 10.0);

        // 3. Reconcile non-lakehouse holding + HWM peak rally -> pullback triggers LOCK_PARTIAL
        engine
            .dispatch(
                "POST",
                "/api/v1/holdings/reconcile",
                Some(r#"{"updates":[{"fund_code":"999777","fund_name":"测试固收+二级债基A","shares":10000,"cost_price":1.0,"current_nav":1.12}]}"#),
            )
            .unwrap();
        let h1 = engine.dispatch("GET", "/api/v1/holdings", None).unwrap();
        assert_eq!(h1["items"][0]["take_profit"]["status"], "TARGET_REACHED");

        engine
            .dispatch(
                "POST",
                "/api/v1/holdings/reconcile",
                Some(r#"{"updates":[{"fund_code":"999777","fund_name":"测试固收+二级债基A","shares":10000,"cost_price":1.0,"current_nav":1.08}]}"#),
            )
            .unwrap();
        let h2 = engine.dispatch("GET", "/api/v1/holdings", None).unwrap();
        assert_eq!(h2["items"][0]["take_profit"]["status"], "LOCK_PARTIAL");

        // 4. Small cashflow triggers missing_opening_principal guard -> seed resolves it
        engine
            .dispatch(
                "POST",
                "/api/v1/ledger/cashflows",
                Some(r#"{"date":"2026-10-01","tx_type":"BUY","amount":500,"fund_code":"999777"}"#),
            )
            .unwrap();
        let cf1 = engine.dispatch("GET", "/api/v1/ledger/cashflows", None).unwrap();
        assert_eq!(cf1["missing_opening_principal"], true);

        let seeded = engine
            .dispatch("POST", "/api/v1/ledger/cashflows/seed_opening", None)
            .unwrap();
        assert_eq!(seeded["seeded"], true);
        assert_eq!(seeded["summary"]["missing_opening_principal"], false);
    }

    #[test]
    fn test_all_core_routes_dispatch_cleanly() {
        let raw = build_synthetic_compact_bundle();
        let td = tempfile::tempdir().unwrap();
        let engine = Agy2Engine::from_tar_gz_bytes(&raw, td.path().to_path_buf()).unwrap().with_network(false);

        for (m, u) in [
            ("GET", "/api/v1/health"),
            ("GET", "/api/v1/lakehouse/status"),
            ("GET", "/api/v1/ledgers"),
            ("GET", "/api/v1/overview"),
            ("GET", "/api/v1/holdings"),
            ("GET", "/api/v1/trading/cutoff_brief"),
            ("GET", "/api/v1/rebalance?tier=C3"),
            ("GET", "/api/v1/charts/crowding_quadrant"),
            ("GET", "/api/v1/funds/search?q=300"),
            ("GET", "/api/v1/funds/110020/detail"),
            ("GET", "/api/v1/diagnose/exposure"),
            ("GET", "/api/v1/diagnose/risk_check"),
            ("GET", "/api/v1/diagnose/ten_dim_votes"),
            ("GET", "/api/v1/backups"),
        ] {
            let res = engine.dispatch(m, u, None);
            assert!(res.is_ok(), "Route {m} {u} failed: {:?}", res.err());
        }

        // Verify exact overview.indices keys expected by TopBar & MarketSignalPage
        let ov = engine.dispatch("GET", "/api/v1/overview", None).unwrap();
        for k in ["sh000300", "sh000688", "sh000922"] {
            assert!(ov["indices"][k].is_object(), "Missing index key {k}");
            assert!(ov["indices"][k]["point"].is_null(), "Offline index {k} must not fabricate fund NAV");
        }
        // Verify full 10-dimension real votes
        let tdv = engine.dispatch("GET", "/api/v1/diagnose/ten_dim_votes", None).unwrap();
        assert_eq!(tdv["votes"].as_array().unwrap().len(), 10);
    }

    #[test]
    fn test_real_269_fund_compact_bundle_when_present() {
        let p = std::env::var("AGY2_TEST_COMPACT_BUNDLE")
            .ok()
            .filter(|s| !s.trim().is_empty())
            .map(std::path::PathBuf::from)
            .unwrap_or_else(|| {
                std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
                    .join("../src-tauri/resources/agy2-mobile-compact-v1.tar.gz")
            });
        assert!(
            p.is_file(),
            "Real compact bundle missing at {} (set AGY2_TEST_COMPACT_BUNDLE or run scripts/build_daily_public_bundle.py --skip-network); silent skip is prohibited.",
            p.display()
        );
        let raw = std::fs::read(&p).unwrap();
        let td = tempfile::tempdir().unwrap();
        let engine = Agy2Engine::from_tar_gz_bytes(&raw, td.path().to_path_buf()).unwrap().with_network(false);
        let st = engine.dispatch("GET", "/api/v1/lakehouse/status", None).unwrap();
        assert!(st["elite_fund_count"].as_u64().unwrap() >= 200);
        let solve = engine
            .dispatch(
                "POST",
                "/api/v1/quant/solve",
                Some(r#"{"risk_level":"C3","model":"all_weather","fund_count":6,"amount":50000,"target_return_pct":15,"horizon_months":24,"universe_mode":"index_only","period":"1y"}"#),
            )
            .unwrap();
        assert_eq!(solve["status"], "done");
        let items = solve["result"]["blueprint"]["items"].as_array().unwrap();
        assert_eq!(items.len(), 6);
        let w_sum: f64 = items.iter().map(|x| x["weight_pct"].as_f64().unwrap()).sum();
        assert!((w_sum - 100.0).abs() < 0.15);
        let splits = solve["result"]["blueprint"]["walk_forward_audit"]["splits"]
            .as_array()
            .unwrap();
        assert!(splits.len() >= 4, "Expected >=4 multi-regime splits on real lakehouse, got {}", splits.len());

        // Verify real MC CVaR99 >= VaR95 invariant & dynamic full_cycles scan
        let ec = &solve["result"]["backtest_curves"]["extreme_cycle_analysis"];
        let var95 = ec["expected_recovery"]["extreme_shock_var95_pct"].as_f64().unwrap();
        let cvar99 = ec["expected_recovery"]["extreme_shock_cvar99_pct"].as_f64().unwrap();
        assert!(cvar99 >= var95 && var95 > 0.0, "CVaR99 ({cvar99}) must be >= VaR95 ({var95})");
        assert!(ec["full_cycles"]["items"].as_array().unwrap().len() >= 1);
    }

    #[test]
    fn test_v26_full_parity_dynamic_stress_4models_c_replace_and_shadow() {
        let raw = build_synthetic_compact_bundle();
        let td = tempfile::tempdir().unwrap();
        let engine = Agy2Engine::from_tar_gz_bytes(&raw, td.path().to_path_buf())
            .unwrap()
            .with_network(false);

        // 1. Different models (risk_parity vs barbell_growth) produce distinct weights
        let r_rp = engine
            .dispatch("POST", "/api/v1/quant/solve", Some(r#"{"risk_level":"C3","model":"risk_parity","fund_count":5,"amount":50000}"#))
            .unwrap();
        let r_bg = engine
            .dispatch("POST", "/api/v1/quant/solve", Some(r#"{"risk_level":"C3","model":"barbell_growth","fund_count":5,"amount":50000}"#))
            .unwrap();
        assert_ne!(
            r_rp["result"]["blueprint"]["portfolio_weights"],
            r_bg["result"]["blueprint"]["portfolio_weights"],
            "risk_parity and barbell_growth must produce distinct covariance weights"
        );

        // 2. Dynamic stress test reacts to pure bond vs high-tech equity (0 hardcoded -3.1% / -11.5%)
        engine
            .dispatch("POST", "/api/v1/holdings/reconcile", Some(r#"{"updates":[{"fund_code":"000171","fund_name":"易方达裕丰回报债券A","shares":10000,"cost_price":1.0,"current_nav":1.05}]}"#))
            .unwrap();
        let st_bond = engine.dispatch("GET", "/api/v1/diagnose/stress_test", None).unwrap();
        let bond_shock = st_bond["scenarios"][0]["est_impact_pct"].as_f64().unwrap();

        engine
            .dispatch("POST", "/api/v1/import/commit", Some(r#"{"mode":"overwrite","items":[{"fund_code":"011612","fund_name":"华夏科创50ETF联接C","shares":10000,"cost_price":1.0,"current_nav":1.10}]}"#))
            .unwrap();
        let st_tech = engine.dispatch("GET", "/api/v1/diagnose/stress_test", None).unwrap();
        let tech_shock = st_tech["scenarios"][0]["est_impact_pct"].as_f64().unwrap();
        assert!(tech_shock < bond_shock - 3.0, "Tech shock ({tech_shock}) must be much deeper than bond shock ({bond_shock})");

        // 3. Rebalance detects C->A replacement & computes real Before/After goal_comparison
        let reb = engine.dispatch("GET", "/api/v1/rebalance?tier=C3&target_return_pct=12&horizon_months=24", None).unwrap();
        assert_eq!(reb["c_replace"]["count"].as_u64().unwrap(), 1);
        assert!(reb["goal_comparison"].is_object());

        // 4. Shadow baseline freezes & persists in audit/trackers
        let frz = engine.dispatch("POST", "/api/v1/shadow/freeze", Some(r#"{"baseline_name":"测试基线"}"#)).unwrap();
        assert_eq!(frz["frozen"], true);
        let trk = engine.dispatch("GET", "/api/v1/audit/trackers", None).unwrap();
        assert_eq!(trk["shadow_tracker"]["status"], "active");
        assert!(trk["recent_logs_count"].as_u64().unwrap() >= 2);
    }

    #[test]
    fn test_v27_three_pillars_calibration_macro_and_attribution() {
        let raw = build_synthetic_compact_bundle();
        let td = tempfile::tempdir().unwrap();
        let engine = Agy2Engine::from_tar_gz_bytes(&raw, td.path().to_path_buf())
            .unwrap()
            .with_network(false);

        // Seed 2 holdings
        engine
            .dispatch(
                "POST",
                "/api/v1/import/commit",
                Some(r#"{"mode":"overwrite","items":[{"fund_code":"000171","fund_name":"易方达裕丰回报债券A","shares":5000,"cost_price":1.0,"current_nav":1.05},{"fund_code":"110020","fund_name":"易方达沪深300ETF联接A","shares":3000,"cost_price":1.20,"current_nav":1.32}]}"#),
            )
            .unwrap();

        // 1. Direction 1: Record 10 paired intraday vs official days with 0.80 scale drift -> verify OLS & self-repair
        let mut book = engine.store.load_valuation_error_book();
        let mut days = std::collections::HashMap::new();
        for (i, e) in [1.2_f64, -0.9, 2.0, -1.5, 0.8, 1.6, -1.1, 1.4, -0.6, 1.8].iter().enumerate() {
            days.insert(
                format!("2026-10-{:02}", i + 10),
                ledger_store::ValDayPair {
                    est_chg_pct: Some(*e),
                    official_chg_pct: Some((*e) * 0.80),
                    est_captured_at: Some(format!("2026-10-{:02} 14:52:00", i + 10)),
                },
            );
        }
        book.funds.insert(
            "110020".to_string(),
            ledger_store::ValFundLedger {
                fund_name: "易方达沪深300ETF联接A".to_string(),
                days,
            },
        );
        engine.store.save_valuation_error_book(&book);

        let cal = engine.dispatch("GET", "/api/v1/valuation/calibration", None).unwrap();
        assert_eq!(cal["calibrated_funds"].as_u64().unwrap(), 1);
        let item_300 = cal["items"]
            .as_array()
            .unwrap()
            .iter()
            .find(|x| x["fund_code"] == "110020")
            .unwrap();
        assert_eq!(item_300["attribution_code"], "POSITION_DRIFT");
        assert!((item_300["scale_factor"].as_f64().unwrap() - 0.80).abs() < 0.03);

        // 2. Direction 2: Macro fundamental & structured event sentry route
        let mf = engine.dispatch("GET", "/api/v1/diagnose/macro_fundamental", None).unwrap();
        assert!(mf["macro_credit"]["macro_credit_score"].as_f64().unwrap() > 0.0);
        assert!(mf["portfolio_events"]["inspected_holdings"].as_u64().unwrap() == 2);

        // 3. Direction 3: Paper trading route & exact 3-way return attribution identity (β + α + timing == total)
        let pt = engine.dispatch("GET", "/api/v1/audit/paper_trading", None).unwrap();
        assert!(pt["tiers"].is_array());
        let trk = engine.dispatch("GET", "/api/v1/audit/trackers", None).unwrap();
        let attr = &trk["three_way_attribution"];
        assert_eq!(attr["has_holdings"], true);
        let beta = attr["market_beta_pct"].as_f64().unwrap();
        let alpha = attr["selection_alpha_pct"].as_f64().unwrap();
        let timing = attr["timing_discipline_pct"].as_f64().unwrap();
        let total = attr["total_return_pct"].as_f64().unwrap();
        assert!(((beta + alpha + timing) - total).abs() <= 0.02, "3-way identity failed: {beta}+{alpha}+{timing} != {total}");
    }

    #[test]
    #[ignore = "Live network parity probe against EastMoney & GitHub data-latest"]
    fn test_live_network_parity_probe() {
        let q = live_net::fetch_batch_fund_quotes(&["110020".into(), "002351".into(), "000058".into()]);
        assert!(q.len() >= 2, "Expected >=2 live quotes, got {:?}", q);
        let search = live_net::search_eastmoney_funds("hldb", 5);
        assert!(!search.is_empty(), "Expected pinyin search hits for hldb");
        let etfs = live_net::fetch_live_etf_premiums().unwrap();
        assert!(etfs.len() >= 3, "Expected >=3 live ETF premiums, got {}", etfs.len());
        let extra = live_net::fetch_live_fund_extra("110020");
        assert!(!extra.managers.is_empty(), "Expected live managers for 110020");
        assert!(!extra.top_stocks.is_empty(), "Expected live top_stocks for 110020");
        println!(
            "[LIVE OK] quotes={} search={} etfs={} managers={} top_stocks={}",
            q.len(),
            search.len(),
            etfs.len(),
            extra.managers.len(),
            extra.top_stocks.len()
        );
    }

    #[test]
    fn test_v273_rust_correctness_invariants() {
        let raw = build_synthetic_compact_bundle();
        let td = tempfile::tempdir().unwrap();
        let engine = Agy2Engine::from_tar_gz_bytes(&raw, td.path().to_path_buf())
            .unwrap()
            .with_network(false);

        // 1. Offline 0 holdings: indices must NOT fabricate fund NAV as index point; is_official_nav must be false
        let ov = engine.dispatch("GET", "/api/v1/overview", None).unwrap();
        assert_eq!(ov["holding_count"].as_u64().unwrap(), 0);
        assert_eq!(ov["is_official_nav"].as_bool().unwrap(), false);
        assert_eq!(ov["index_feed_status"], "offline");
        for sym in ["sh000300", "sh000688", "sh000922"] {
            assert!(ov["indices"][sym]["point"].is_null(), "index {sym} point must be null when offline");
            assert_eq!(ov["indices"][sym]["unavailable_reason"], "offline");
        }

        // 2. ERP & spread missing in synthetic bundle: dimensions 4 & 5 must have data_status=="missing"
        let votes = engine.dispatch("GET", "/api/v1/diagnose/ten_dim_votes", None).unwrap();
        let arr = votes["votes"].as_array().unwrap();
        let d4 = arr.iter().find(|v| v["dimension"] == "股债性价比(ERP)").unwrap();
        let d5 = arr.iter().find(|v| v["dimension"] == "中美10Y利差").unwrap();
        assert_eq!(d4["data_status"], "missing");
        assert_eq!(d5["data_status"], "missing");
        assert_eq!(d4["signal"], "数据缺失");
        assert_eq!(votes["valid_count"].as_u64().unwrap(), 8);

        // 3. Valuation capture window filter: 10:30 AM write ignored, 14:50 write recorded
        use chrono::{FixedOffset, TimeZone};
        let tz = FixedOffset::east_opt(8 * 3600).unwrap();
        let mut qmap = std::collections::HashMap::new();
        qmap.insert(
            "110020".to_string(),
            live_net::LiveFundQuote {
                code: "110020".into(),
                name: "易方达沪深300ETF联接A".into(),
                nav: 1.32,
                chg_pct: 1.5,
                nav_date: "2026-11-30".into(),
                is_official_nav: false,
            },
        );
        engine.store.ingest_valuation_quotes_at(&qmap, tz.with_ymd_and_hms(2026, 11, 30, 10, 30, 0).unwrap());
        let b1 = engine.store.load_valuation_error_book();
        assert!(b1.funds.get("110020").is_none());

        engine.store.ingest_valuation_quotes_at(&qmap, tz.with_ymd_and_hms(2026, 11, 30, 14, 50, 0).unwrap());
        let b2 = engine.store.load_valuation_error_book();
        let pair = &b2.funds["110020"].days["2026-11-30"];
        assert!(pair.est_chg_pct.is_some());
        assert!(pair.est_captured_at.as_deref().unwrap().contains("14:50"));
    }

    #[test]
    fn test_v280_briefings_calendar_and_news_parity() {
        let bytes = build_synthetic_compact_bundle();
        let tmp = tempfile::tempdir().unwrap();
        let engine = Agy2Engine::from_tar_gz_bytes(&bytes, tmp.path().to_path_buf())
            .unwrap()
            .with_network(false);

        // 1. TradeCalendar persisted to <app_data_dir>/briefings/trade_calendar.json
        assert!(tmp.path().join("briefings").join("trade_calendar.json").exists());
        let cal = trade_calendar::TradeCalendar::from_dates(&[]);
        assert!(!cal.is_trade_day("2026-10-01")); // National Day holiday
        assert!(!cal.is_trade_day("2026-02-18")); // Spring Festival holiday
        assert!(!cal.is_trade_day("2026-12-05")); // Saturday
        assert!(cal.is_trade_day("2026-12-01"));  // Tuesday trading day

        // 2. 14 real sector tags & L1 notice classifier
        let (tags, secs) = news_feed::tag_news_text("央行降息利好纯债与红利高股息板块");
        assert!(tags.iter().any(|t| t == "宏观流动性"));
        assert!(secs.iter().any(|s| s == "pure_bond"));
        assert!(secs.iter().any(|s| s == "dividend_low_vol"));
        assert!(news_feed::classify_fund_notice("关于暂停大额申购业务的公告").is_some());
        assert!(news_feed::classify_fund_notice("2026年第3季度报告及招募说明书更新").is_none());

        // 3. Track B 6h freshness gate
        let now_utc = chrono::Utc::now();
        let fresh_payload = serde_json::json!({
            "generated_at_utc": now_utc.format("%Y-%m-%dT%H:%M:%SZ").to_string(),
            "freshness_ttl_sec": 21600,
            "global_headlines": []
        });
        assert!(news_feed::is_track_b_fresh(&fresh_payload, now_utc));
        let stale_payload = serde_json::json!({
            "generated_at_utc": (now_utc - chrono::Duration::hours(8)).format("%Y-%m-%dT%H:%M:%SZ").to_string(),
            "freshness_ttl_sec": 21600,
            "global_headlines": []
        });
        assert!(!news_feed::is_track_b_fresh(&stale_payload, now_utc));

        // 4. Preferences validation (reject pre_close outside 14:30~14:50)
        let bad_pref = engine.dispatch(
            "POST",
            "/api/v1/briefings/preferences",
            Some(r#"{"slots":{"pre_close":{"enabled":true,"time":"15:05"}}}"#),
        );
        assert!(bad_pref.is_err());
        let ok_pref = engine
            .dispatch(
                "POST",
                "/api/v1/briefings/preferences",
                Some(r#"{"mask_amounts_in_notification":true,"slots":{"pre_close":{"enabled":true,"time":"14:35"}}}"#),
            )
            .unwrap();
        assert_eq!(ok_pref["slots"]["pre_close"]["time"], "14:35");

        // 5. Generate pre_close briefing (empty ledger -> market_overview + HOLD_STEADY) & ack idempotency
        let card = engine
            .dispatch(
                "POST",
                "/api/v1/briefings/generate",
                Some(r#"{"slot":"pre_close","force_refresh":true}"#),
            )
            .unwrap();
        assert_eq!(card["slot"], "pre_close");
        assert_eq!(card["scope"], "market_overview");
        assert_eq!(card["action_verdict"], "HOLD_STEADY");
        let bid = card["briefing_id"].as_str().unwrap().to_string();
        assert!(bid.ends_with(":my_ledger"));

        let pending_before = engine.dispatch("GET", "/api/v1/briefings/pending?channel=android", None).unwrap();
        assert_eq!(pending_before["items"].as_array().unwrap().len(), 1);
        engine
            .dispatch(
                "POST",
                "/api/v1/briefings/ack",
                Some(&serde_json::json!({"briefing_id": bid, "channel": "android", "action": "delivered"}).to_string()),
            )
            .unwrap();
        let pending_after = engine.dispatch("GET", "/api/v1/briefings/pending?channel=android", None).unwrap();
        assert_eq!(pending_after["items"].as_array().unwrap().len(), 0);

        let today = engine.dispatch("GET", "/api/v1/briefings/today", None).unwrap();
        assert!(today["slots"]["pre_close"].is_object());
        assert!(today["recommended_slot"].is_string());
        assert!(today.get("next_slot_time").is_some());
        let hist = engine.dispatch("GET", "/api/v1/briefings/history?days=7", None).unwrap();
        assert!(hist["items"].as_array().unwrap().len() >= 1);

        // 6. v2.8.1 region/lang taxonomy, grouped_news, auto_prepare & diagnostics parity
        let (r1, s1, _, l1) = news_feed::classify_region_and_lang(
            "关于暂停大额申购业务的公告",
            "em_f10_notice",
            &[],
            &[],
            "",
            "",
            "",
        );
        assert_eq!((r1.as_str(), s1.as_str(), l1.as_str()), ("domestic", "domestic_fund_notice", "zh"));

        let (r2, s2, _, l2) = news_feed::classify_region_and_lang(
            "Fed FOMC minutes keep rates steady",
            "global_fed",
            &[],
            &[],
            "",
            "",
            "",
        );
        assert_eq!((r2.as_str(), s2.as_str(), l2.as_str()), ("overseas", "overseas_central_bank", "en"));

        let (r3, s3, _, l3) = news_feed::classify_region_and_lang(
            "美国核心CPI超预期，美股纳斯达克回调",
            "wscn_red",
            &[],
            &[],
            "",
            "",
            "",
        );
        assert_eq!((r3.as_str(), s3.as_str(), l3.as_str()), ("overseas", "overseas_macro_data", "zh"));
        assert_eq!(card["schema_version"], "1.1");
        assert!(card["grouped_news"]["domestic"]["policy_macro"].is_array());
        assert!(card["grouped_news"]["overseas"]["market_zh"].is_array());
        assert!(card["grouped_news"]["overseas"]["market_en"].is_array());

        let pref_zh = engine
            .dispatch(
                "POST",
                "/api/v1/briefings/preferences",
                Some(r#"{"english_source_mode":"zh_only","auto_prepare_on_open":true}"#),
            )
            .unwrap();
        assert_eq!(pref_zh["english_source_mode"], "zh_only");
        assert_eq!(pref_zh["auto_prepare_on_open"], true);

        let diag = engine.dispatch("GET", "/api/v1/briefings/diagnostics", None).unwrap();
        assert!(diag.get("next_slot_time").is_some());
        assert!(diag["recommended_slot"].is_string());

        let auto_prep = engine.dispatch("POST", "/api/v1/briefings/auto_prepare", Some("{}")).unwrap();
        assert!(auto_prep["prepared"].is_boolean());
    }

    #[test]
    fn test_v282_multiline_parser_smooth_rebalance_dca_and_exposure() {
        let bytes = build_synthetic_compact_bundle();
        let tmp = tempfile::tempdir().unwrap();
        let engine = Agy2Engine::from_tar_gz_bytes(&bytes, tmp.path().to_path_buf())
            .unwrap()
            .with_network(false);

        // 1. Multi-line Alipay card paste + OCR section headers ("活期存款 322.66", "基金 13,705.37") must be ignored
        let pasted = "AI辅助投资 管理\n活期存款 322.66\n基金 13,705.37\n华夏科创50ETF联接C\n\n16,564.13\n\n-556.12\n\n-2,041.48\n\n持仓金额\n\n昨日收益\n\n持仓收益\n\n易方达沪深300ETF联接A\n\n6,879.21\n\n-149.58\n\n-626.59\n\n持仓金额\n\n昨日收益\n\n持仓收益";
        let res = engine
            .dispatch("POST", "/api/v1/import/text", Some(&serde_json::json!({"text": pasted, "mode": "preview"}).to_string()))
            .unwrap();
        let items = res["items"].as_array().unwrap();
        assert_eq!(items.len(), 2, "Expected 2 parsed items, got {items:?}");
        assert!((items[0]["market_value"].as_f64().unwrap() - 16564.13).abs() < 0.02);
        assert!((items[0]["floating_pnl"].as_f64().unwrap() - (-2041.48)).abs() < 0.02);
        assert!((items[1]["market_value"].as_f64().unwrap() - 6879.21).abs() < 0.02);
        assert!((items[1]["floating_pnl"].as_f64().unwrap() - (-626.59)).abs() < 0.02);

        // 2. Commit 3 equity-heavy holdings -> verify ledger_smooth preserves core funds, doesn't dump everything
        engine
            .dispatch(
                "POST",
                "/api/v1/import/commit",
                Some(r#"{"mode":"overwrite","items":[
                    {"fund_code":"011612","fund_name":"华夏科创50ETF联接C","shares":16564.13,"cost_price":1.12,"current_nav":1.0},
                    {"fund_code":"110020","fund_name":"易方达沪深300ETF联接A","shares":6879.21,"cost_price":1.09,"current_nav":1.0},
                    {"fund_code":"005561","fund_name":"创金合信红利低波A","shares":6000.0,"cost_price":1.05,"current_nav":1.0}
                ]}"#),
            )
            .unwrap();

        let reb = engine.dispatch("GET", "/api/v1/rebalance?tier=C3&target_source=ledger_smooth", None).unwrap();
        let core_trades = reb["core_trades"]["items"].as_array().unwrap();
        let buys: Vec<_> = core_trades.iter().filter(|x| x["diff_amount"].as_f64().unwrap_or(0.0) > 0.0).collect();
        let sells: Vec<_> = core_trades.iter().filter(|x| x["diff_amount"].as_f64().unwrap_or(0.0) < 0.0).collect();
        // Smooth mode introduces at most 1-2 defensive anchors funded by trims, NEVER 6 random new funds
        assert!(buys.len() <= 2, "ledger_smooth must not dump into 6 unrelated funds: {buys:?}");
        assert!(!sells.is_empty(), "100% equity C3 portfolio should trim concentration/equity excess");
        let sell_sum: f64 = sells.iter().map(|x| x["amount"].as_f64().unwrap_or(0.0)).sum();
        let buy_sum: f64 = buys.iter().map(|x| x["amount"].as_f64().unwrap_or(0.0)).sum();
        assert!((sell_sum - buy_sum).abs() < 5.0, "Buy ({buy_sum}) must be funded by Sell ({sell_sum})");

        // 3. Verify DCA plan returns positive monthly_amount (never ¥0.00)
        let dca = engine
            .dispatch("POST", "/api/v1/cashflow/plan", Some(r#"{"monthly_new_cash":3000}"#))
            .unwrap();
        let allocs = dca["dca_plan"]["allocations"].as_array().unwrap();
        assert!(!allocs.is_empty());
        assert!(allocs.iter().all(|a| a["monthly_amount"].as_f64().unwrap_or(0.0) > 0.0));

        // 4. Verify Exposure returns 0..=1.0 fraction (never 9999.0%)
        let exp = engine.dispatch("GET", "/api/v1/diagnose/exposure", None).unwrap();
        for (_k, v) in exp["asset_classes"].as_object().unwrap() {
            let f = v.as_f64().unwrap();
            assert!((0.0..=1.01).contains(&f), "asset_classes must be 0..1 fraction, got {f}");
        }
    }

    #[test]
    fn test_v284_ledger_lifecycle_holding_days_fifo_batch_delete_json_sync_and_undo() {
        let raw = build_synthetic_compact_bundle();
        let td = tempfile::tempdir().unwrap();
        let engine = Agy2Engine::from_tar_gz_bytes(&raw, td.path().to_path_buf())
            .unwrap()
            .with_network(false);

        // 1. Ledger CRUD: create (¥0), rename + cash, clone, protected delete rejected, custom delete + undo
        let created = engine
            .dispatch("POST", "/api/v1/ledgers", Some(r#"{"name":"我的2026实盘","initial_cash":0}"#))
            .unwrap();
        let lid = created["ledger_id"].as_str().unwrap().to_string();
        assert_eq!(created["available_cash"].as_f64().unwrap(), 0.0);

        let patched = engine
            .dispatch(
                "PATCH",
                &format!("/api/v1/ledgers/{lid}"),
                Some(r#"{"name":"2026核心仓","available_cash":2500.5}"#),
            )
            .unwrap();
        assert_eq!(patched["name"], "2026核心仓");
        assert!(patched["undo_snapshot_id"].as_str().unwrap().starts_with("snap_"));

        let cloned = engine
            .dispatch("POST", &format!("/api/v1/ledgers/{lid}/clone"), Some(r#"{"target_name":"模拟演练"}"#))
            .unwrap();
        let clone_id = cloned["ledger_id"].as_str().unwrap().to_string();
        assert_ne!(clone_id, lid);

        // Protected my_ledger cannot be deleted
        assert!(engine.dispatch("DELETE", "/api/v1/ledgers/my_ledger", None).is_err());

        // Custom ledger can be deleted
        let del_l = engine.dispatch("DELETE", &format!("/api/v1/ledgers/{clone_id}"), None).unwrap();
        assert_eq!(del_l["deleted"], true);

        // Switch back to lid
        engine
            .dispatch("POST", "/api/v1/ledgers/active", Some(&format!(r#"{{"ledger_id":"{lid}"}}"#)))
            .unwrap();

        // 2. Dual-mode reconcile (amount + pnl + holding_days=35), then FIFO append (holding_days=2)
        let r1 = engine
            .dispatch(
                "POST",
                "/api/v1/holdings/reconcile",
                Some(&format!(
                    r#"{{"ledger_id":"{lid}","updates":[{{"fund_code":"011613","fund_name":"华夏科创50ETF联接C","mode":"overwrite","input_mode":"amount","market_value":5000,"floating_pnl":500,"current_nav":2.0,"holding_days":35}}]}}"#
                )),
            )
            .unwrap();
        assert_eq!(r1["applied"], true);
        assert!(r1["undo_snapshot_id"].as_str().unwrap().starts_with("snap_"));

        let h1 = engine.dispatch("GET", &format!("/api/v1/holdings?ledger_id={lid}"), None).unwrap();
        let item1 = &h1["items"][0];
        assert!((item1["shares"].as_f64().unwrap() - 2500.0).abs() < 0.01);
        assert!((item1["cost_price"].as_f64().unwrap() - 1.8).abs() < 0.001);
        assert_eq!(item1["holding_days"].as_i64().unwrap(), 35);
        assert_eq!(item1["redemption_fee_status"]["fee_rate_pct"].as_f64().unwrap(), 0.0);

        engine
            .dispatch(
                "POST",
                "/api/v1/holdings/reconcile",
                Some(&format!(
                    r#"{{"ledger_id":"{lid}","updates":[{{"fund_code":"011613","fund_name":"华夏科创50ETF联接C","mode":"append","input_mode":"amount","market_value":1000,"current_nav":2.0,"holding_days":2}}]}}"#
                )),
            )
            .unwrap();
        let h2 = engine.dispatch("GET", &format!("/api/v1/holdings?ledger_id={lid}"), None).unwrap();
        let item2 = &h2["items"][0];
        assert_eq!(item2["batches_count"].as_u64().unwrap(), 2);
        assert!((item2["safe_shares"].as_f64().unwrap() - 2500.0).abs() < 0.01);
        assert!((item2["locked_shares"].as_f64().unwrap() - 500.0).abs() < 0.01);
        assert_eq!(item2["min_holding_days"].as_i64().unwrap(), 2);
        assert_eq!(item2["max_holding_days"].as_i64().unwrap(), 35);
        assert_eq!(item2["redemption_fee_status"]["fee_rate_pct"].as_f64().unwrap(), 1.5);

        // 3. Add 2 tail holdings, export JSON, batch delete & undo rollback
        engine
            .dispatch(
                "POST",
                "/api/v1/holdings/reconcile",
                Some(&format!(
                    r#"{{"ledger_id":"{lid}","updates":[
                        {{"fund_code":"000058","fund_name":"华夏中小板ETF联接A","input_mode":"amount","market_value":120,"current_nav":1.2,"holding_days":45}},
                        {{"fund_code":"005561","fund_name":"创金合信红利低波A","input_mode":"amount","market_value":150,"current_nav":2.0,"holding_days":60}}
                    ]}}"#
                )),
            )
            .unwrap();

        let exported = engine.dispatch("GET", &format!("/api/v1/ledger/export?ledger_id={lid}"), None).unwrap();
        assert_eq!(exported["holdings"].as_object().unwrap().len(), 3);

        let bdel = engine
            .dispatch(
                "POST",
                "/api/v1/holdings/batch_delete",
                Some(&format!(r#"{{"ledger_id":"{lid}","fund_codes":["000058","005561"]}}"#)),
            )
            .unwrap();
        assert_eq!(bdel["deleted_count"].as_u64().unwrap(), 2);
        let undo_id = bdel["undo_snapshot_id"].as_str().unwrap().to_string();
        assert_eq!(
            engine.dispatch("GET", &format!("/api/v1/holdings?ledger_id={lid}"), None).unwrap()["items"]
                .as_array()
                .unwrap()
                .len(),
            1
        );

        // Undo restores all 3 holdings!
        engine
            .dispatch("POST", "/api/v1/backups/restore", Some(&format!(r#"{{"snapshot_id":"{undo_id}"}}"#)))
            .unwrap();
        assert_eq!(
            engine.dispatch("GET", &format!("/api/v1/holdings?ledger_id={lid}"), None).unwrap()["items"]
                .as_array()
                .unwrap()
                .len(),
            3
        );

        // 4. Manual backup + JSON import into new ledger + Watchlist remove/reset parity
        let mb = engine.dispatch("POST", "/api/v1/backups", Some(r#"{"reason":"手动备份测试"}"#)).unwrap();
        assert_eq!(mb["created"], true);
        let lid2 = engine
            .dispatch("POST", "/api/v1/ledgers", Some(r#"{"name":"JSON导入验证","initial_cash":0}"#))
            .unwrap()["ledger_id"]
            .as_str()
            .unwrap()
            .to_string();
        let imp_body = serde_json::json!({
            "ledger_id": lid2,
            "holdings": exported["holdings"],
            "available_cash": exported["available_cash"],
            "replace_existing": true
        });
        let imp_res = engine
            .dispatch("POST", "/api/v1/ledger/import", Some(&imp_body.to_string()))
            .unwrap();
        assert_eq!(imp_res["holdings_count"].as_u64().unwrap(), 3);

        // Watchlist add + remove parity
        engine
            .dispatch("POST", "/api/v1/watchlist", Some(r#"{"action":"add","code":"110020","name":"沪深300"}"#))
            .unwrap();
        let wl_rm = engine
            .dispatch("POST", "/api/v1/watchlist", Some(r#"{"action":"remove","code":"110020"}"#))
            .unwrap();
        assert!(wl_rm["items"].as_array().unwrap().is_empty());
    }

    #[test]
    fn test_v286_mc_parity_official_nav_and_lakehouse_sync() {
        // 1. TradeCalendar latest_completed_trade_date (before/after 15:00 & weekend)
        let cal = crate::trade_calendar::TradeCalendar::from_dates(&[]);
        assert_eq!(cal.latest_completed_trade_date("2026-12-08", true), "2026-12-08");
        assert_eq!(cal.latest_completed_trade_date("2026-12-08", false), "2026-12-07");
        // Saturday 2026-12-05 -> Friday 2026-12-04
        assert_eq!(cal.latest_completed_trade_date("2026-12-05", true), "2026-12-04");

        // 2. Official NAV Supremacy (Constitution Core Rule #2):
        // Case A: 15:05 on trade day 2026-12-08, official PDATE is still yesterday (2026-12-07) and no GSZ
        // MUST NOT mark is_official_nav=true and MUST NOT disguise yesterday's NAVCHGRT as today's return.
        let stale_item = serde_json::json!({
            "FCODE": "110020",
            "SHORTNAME": "易方达沪深300ETF联接A",
            "PDATE": "2026-12-07",
            "NAV": "1.5000",
            "NAVCHGRT": "-1.85",
            "GSZ": "--",
            "GSZZL": "--",
            "GZTIME": ""
        });
        let q_stale = live_net::parse_fund_mnf_quote(&stale_item, "2026-12-08", "2026-12-08").unwrap();
        assert!(!q_stale.is_official_nav, "T-1 NAV after today's close must NOT be marked official");
        assert_eq!(q_stale.chg_pct, 0.0, "T-1 NAVCHGRT must NOT be reused as today's change");

        // Case B: Weekend (cutoff=2026-12-04), PDATE=2026-12-04 -> valid official NAV
        let weekend_item = serde_json::json!({
            "FCODE": "110020",
            "SHORTNAME": "易方达沪深300ETF联接A",
            "PDATE": "2026-12-04",
            "NAV": "1.5000",
            "NAVCHGRT": "0.65",
            "GSZ": "--",
            "GSZZL": "--",
            "GZTIME": ""
        });
        let q_wknd = live_net::parse_fund_mnf_quote(&weekend_item, "2026-12-05", "2026-12-04").unwrap();
        assert!(q_wknd.is_official_nav);
        assert_eq!(q_wknd.chg_pct, 0.65);

        // Case C: Intraday GSZ valid for today while PDATE is T-1 -> authentic intraday valuation
        let intraday_item = serde_json::json!({
            "FCODE": "110020",
            "SHORTNAME": "易方达沪深300ETF联接A",
            "PDATE": "2026-12-07",
            "NAV": "1.5000",
            "NAVCHGRT": "-1.85",
            "GSZ": "1.5210",
            "GSZZL": "1.40",
            "GZTIME": "2026-12-08 14:30"
        });
        let q_live = live_net::parse_fund_mnf_quote(&intraday_item, "2026-12-08", "2026-12-08").unwrap();
        assert!(!q_live.is_official_nav);
        assert_eq!(q_live.chg_pct, 1.40);

        // 3. Hybrid 2,000-path MC (70% CBB block=10 + 30% Student-t nu=5) with end-of-period friction
        let mut nav = Vec::with_capacity(300);
        let mut cur = 1.0_f64;
        for i in 0..300 {
            let r = if i % 7 == 0 { -0.008 } else { 0.0018 };
            cur *= 1.0 + r;
            nav.push(cur);
        }
        let t0 = std::time::Instant::now();
        let mc1 = crate::quant_engine::run_block_bootstrap_mc(&nav, 250, 8.0);
        let elapsed_ms = t0.elapsed().as_millis();
        let mc2 = crate::quant_engine::run_block_bootstrap_mc(&nav, 250, 8.0);
        assert_eq!(mc1.hit_prob_pct, mc2.hit_prob_pct, "MC must be deterministic");
        assert!(mc1.cvar99_dd_pct >= mc1.var95_dd_pct, "CVaR99 must be >= VaR95");
        assert!(mc1.hit_prob_pct >= 0.0 && mc1.hit_prob_pct <= 100.0);
        println!("[v2.8.6 MC BENCH] 2000 paths hybrid CBB+Student-t elapsed={}ms hit={}% var95={}% cvar99={}%",
            elapsed_ms, mc1.hit_prob_pct, mc1.var95_dd_pct, mc1.cvar99_dd_pct);

        // 4. Lakehouse status exposes latest_completed_trade_date & needs_sync
        let raw = build_synthetic_compact_bundle();
        let td = tempfile::tempdir().unwrap();
        let engine = Agy2Engine::from_tar_gz_bytes(&raw, td.path().to_path_buf())
            .unwrap()
            .with_network(false);
        let st = engine.dispatch("GET", "/api/v1/lakehouse/status", None).unwrap();
        assert!(st["latest_completed_trade_date"].as_str().is_some());
        assert!(st["needs_sync"].is_boolean());
    }

    #[test]
    fn test_v287_domestic_sp_and_growth_satellite_floor() {
        let raw = build_synthetic_compact_bundle();
        let td = tempfile::tempdir().unwrap();
        let engine = Agy2Engine::from_tar_gz_bytes(&raw, td.path().to_path_buf())
            .unwrap()
            .with_network(false);

        // 1. Add an out-of-lakehouse domestic S&P A-share dividend fund (008163) and verify it is NOT classified as global QDII
        let lid = engine
            .dispatch("POST", "/api/v1/ledgers", Some(r#"{"name":"v287分类验证","initial_cash":0}"#))
            .unwrap()["ledger_id"]
            .as_str()
            .unwrap()
            .to_string();
        let imp = serde_json::json!({
            "ledger_id": lid,
            "holdings": [
                {"fund_code": "008163", "fund_name": "南方标普中国A股大盘红利低波50ETF联接A", "shares": 1000.0, "cost_price": 1.1, "current_nav": 1.12, "holding_days": 60}
            ],
            "available_cash": 0.0,
            "replace_existing": true
        });
        engine.dispatch("POST", "/api/v1/ledger/import", Some(&imp.to_string())).unwrap();
        let holdings = engine.dispatch("GET", &format!("/api/v1/holdings?ledger_id={lid}"), None).unwrap();
        let items = holdings["items"].as_array().unwrap();
        let h008163 = items.iter().find(|x| x["fund_code"] == "008163").unwrap();
        assert_ne!(h008163["asset_class"].as_str().unwrap_or(""), "global", "008163 must NOT be classified as global QDII");

        // 2. C4 all_weather solve must allocate growth/tech satellite weight >= 18% when tech/growth funds exist
        let c4 = engine
            .dispatch(
                "POST",
                "/api/v1/quant/solve",
                Some(r#"{"risk_level":"C4","model":"all_weather","fund_count":5,"amount":50000}"#),
            )
            .unwrap();
        let bp = c4["result"]["blueprint"]["items"].as_array().unwrap();
        let growth_pct: f64 = bp
            .iter()
            .filter(|it| {
                let b = it["bucket"].as_str().unwrap_or("");
                let sc = it["style_cluster"].as_str().unwrap_or("");
                b == "sector_tech" || b == "tech_growth" || b == "quant_mid_small" || sc == "growth_sector"
            })
            .map(|it| it["weight_pct"].as_f64().unwrap_or(0.0))
            .sum();
        assert!(growth_pct >= 17.5, "Expected C4 all_weather growth satellite >= 18%, got {growth_pct}%");
    }

    #[test]
    fn test_v288_rust_fee_deduction_and_dca_honesty() {
        let raw = build_synthetic_compact_bundle();
        let td = tempfile::tempdir().unwrap();
        let engine = Agy2Engine::from_tar_gz_bytes(&raw, td.path().to_path_buf())
            .unwrap()
            .with_network(false);

        // 1. Portfolio backtest primary NAV must deduct 0.12% initial purchase fee (starts at 0.9988, not 1.0000)
        let solved = engine
            .dispatch("GET", "/api/v1/charts/backtest_curves?risk_level=C3&period=1y", None)
            .unwrap();
        let nav_pri = solved["nav"]["primary"].as_array().unwrap();
        assert!(!nav_pri.is_empty());
        let first_nav = nav_pri[0].as_f64().unwrap();
        assert!(
            (first_nav - 0.9988).abs() < 1e-4,
            "Expected OTC initial NAV 0.9988 after 0.12% purchase fee, got {first_nav}"
        );

        // 2. Single-fund DCA simulation deducts 0.12% fee on A-class fund (110020) and 0.00% on C-class (002963)
        let detail_a = engine
            .dispatch("GET", "/api/v1/funds/110020/detail?dca_monthly=1000", None)
            .unwrap();
        let dca_a = detail_a["dca_simulation"].as_array().unwrap();
        assert!(!dca_a.is_empty());
        let first_row = &dca_a[0];
        assert_eq!(first_row["nav_basis"].as_str().unwrap_or(""), "reinvested_adj_nav");
        let fee_pct = first_row["fee_rate_pct"].as_f64().unwrap_or(-1.0);
        assert!((fee_pct - 0.12).abs() < 1e-4, "Expected A-class DCA fee 0.12%, got {fee_pct}");
        assert!(first_row["periods"].as_u64().unwrap_or(0) >= 12);
        assert!(first_row["total_fees"].as_f64().unwrap_or(0.0) > 0.0);

        let detail_c = engine
            .dispatch("GET", "/api/v1/funds/002963/detail?dca_monthly=1000", None)
            .unwrap();
        let dca_c = detail_c["dca_simulation"].as_array().unwrap();
        assert!(!dca_c.is_empty());
        assert!((dca_c[0]["fee_rate_pct"].as_f64().unwrap_or(-1.0) - 0.0).abs() < 1e-6);
        assert!((dca_c[0]["total_fees"].as_f64().unwrap_or(-1.0) - 0.0).abs() < 1e-6);
    }

    #[test]
    fn test_v290_real_compact_bundle_contract_oos_and_honesty() {
        use crate::quant_engine::{
            classify_style_cluster, is_canonical_bucket, solve_portfolio_and_curves, SolveRequest,
        };

        let bundle_env = std::env::var("AGY2_TEST_COMPACT_BUNDLE").ok().filter(|s| !s.trim().is_empty());
        let require_real = std::env::var("AGY2_REQUIRE_REAL_BUNDLE").ok().as_deref() == Some("1");
        if require_real && bundle_env.is_none() {
            panic!("AGY2_REQUIRE_REAL_BUNDLE=1 but AGY2_TEST_COMPACT_BUNDLE is not set!");
        }

        let (lh_orig, raw_bytes, is_real) = if let Some(path_str) = bundle_env {
            let p = std::path::Path::new(&path_str);
            assert!(
                p.is_file(),
                "AGY2_TEST_COMPACT_BUNDLE points to non-existent file: {}",
                p.display()
            );
            let bytes = std::fs::read(p).expect("read real compact bundle");
            let lh = CompactLakehouse::from_tar_gz_bytes(&bytes).expect("parse real compact bundle");
            (lh, bytes, true)
        } else {
            let bytes = build_synthetic_compact_bundle();
            let lh = CompactLakehouse::from_tar_gz_bytes(&bytes).expect("parse synthetic bundle");
            (lh, bytes, false)
        };

        // 1. 100% canonical bucket_10 hit rate (zero 77.7% fallback-to-active_quant mismatch!)
        let mut hit_cnt = 0usize;
        for f in &lh_orig.meta.funds {
            assert!(
                is_canonical_bucket(&f.bucket_10),
                "Non-canonical bucket_10 '{}' on fund {} {}",
                f.bucket_10,
                f.code,
                f.name
            );
            hit_cnt += 1;
            let cl = classify_style_cluster(f);
            match f.bucket_10.as_str() {
                "short_bond" | "pure_bond" | "fixed_income_plus" => {
                    assert_eq!(cl, "rates_bond", "Bond fund {} misclassified as {}", f.code, cl);
                }
                "commodity_gold" => {
                    assert_eq!(cl, "gold_commodity", "Gold fund {} misclassified as {}", f.code, cl);
                }
                "overseas_qdii" => {
                    assert_eq!(cl, "us_global", "QDII fund {} misclassified as {}", f.code, cl);
                }
                _ => {}
            }
        }
        assert_eq!(hit_cnt, lh_orig.meta.n_funds, "Expected 100% canonical bucket hit rate");
        if is_real {
            assert!(lh_orig.meta.n_funds >= 200, "Real compact bundle should have >= 200 funds, got {}", lh_orig.meta.n_funds);
        }

        // 2. C1 conservative bond floor >= 60%
        let req_c1 = SolveRequest {
            risk_level: "C1".to_string(),
            model_id: "risk_parity".to_string(),
            fund_count: 6.min(lh_orig.meta.n_funds),
            universe_mode: "index_only".to_string(),
            ..SolveRequest::default()
        };
        let (bp_c1, _) = solve_portfolio_and_curves(&lh_orig, &req_c1);
        let c1_bond_pct: f64 = bp_c1["items"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|it| it["style_cluster"].as_str() == Some("rates_bond"))
            .map(|it| it["weight_pct"].as_f64().unwrap_or(0.0))
            .sum();
        assert!(
            c1_bond_pct >= 60.0,
            "C1 bond floor violated! Expected >= 60.0%, got {:.2}% (items={})",
            c1_bond_pct,
            bp_c1["items"]
        );

        // 3. Violent tail-30% perturbation MUST yield BIT-IDENTICAL selected codes & weights (zero future leakage!)
        let req_c3 = SolveRequest {
            risk_level: "C3".to_string(),
            model_id: "all_weather".to_string(),
            fund_count: 6.min(lh_orig.meta.n_funds),
            universe_mode: "index_only".to_string(),
            ..SolveRequest::default()
        };
        let (bp_clean, curves_clean) = solve_portfolio_and_curves(&lh_orig, &req_c3);

        let mut lh_perturbed = lh_orig.clone();
        let split_idx = ((lh_perturbed.meta.n_dates as f64) * 0.70).floor() as usize;
        let nf = lh_perturbed.meta.n_funds;
        for d in split_idx..lh_perturbed.meta.n_dates {
            for f_i in 0..nf {
                let pos = d * nf + f_i;
                let mult: f32 = if f_i % 2 == 0 { 10.0 } else { 0.1 };
                if lh_perturbed.nav_f32[pos].is_finite() && lh_perturbed.nav_f32[pos] > 0.0 {
                    lh_perturbed.nav_f32[pos] *= mult;
                }
            }
        }
        let (bp_pert, _) = solve_portfolio_and_curves(&lh_perturbed, &req_c3);
        assert_eq!(
            bp_clean["portfolio_weights"], bp_pert["portfolio_weights"],
            "Rust 70/30 future leakage! Tail-30% perturbation changed portfolio_weights!"
        );

        // 4. Dynamic MC path count (2000, not hardcoded 1000/50) & dynamic monthly_win_rate_pct (not hardcoded 62.5)
        assert_eq!(bp_clean["solver_audit"]["monte_carlo_paths"].as_u64(), Some(2000));
        assert_eq!(
            curves_clean["extreme_cycle_analysis"]["expected_recovery"]["n_simulations"].as_u64(),
            Some(2000)
        );
        assert_eq!(
            curves_clean["extreme_cycle_analysis"]["expected_recovery"]["tail_paths_count"].as_u64(),
            Some(100)
        );

        let td = tempfile::tempdir().unwrap();
        let engine = Agy2Engine::from_tar_gz_bytes(&raw_bytes, td.path().to_path_buf())
            .unwrap()
            .with_network(false);
        let summary = engine.dispatch("GET", "/api/v1/backtest/summary", None).unwrap();
        let mwr = summary["monthly_win_rate_pct"].as_f64();
        assert!(mwr.is_some(), "monthly_win_rate_pct should be computed dynamically on multi-year history");
        assert_eq!(
            summary["monthly_win_rate_pct"],
            curves_clean["metrics"]["monthly_win_rate_pct"]
        );

        // 4b. full_market mode remains supported & carries honest survivorship_bias_warning + 30% haircut
        let req_fm = SolveRequest {
            risk_level: "C3".to_string(),
            model_id: "all_weather".to_string(),
            fund_count: 6.min(lh_orig.meta.n_funds),
            universe_mode: "full_market".to_string(),
            ..SolveRequest::default()
        };
        let (bp_fm, _) = solve_portfolio_and_curves(&lh_orig, &req_fm);
        assert_eq!(bp_fm["universe_mode"].as_str(), Some("full_market"));
        assert_eq!(bp_fm["selection_bias_haircut_pct"].as_f64(), Some(30.0));
        assert!(
            bp_fm["survivorship_bias_warning"]
                .as_str()
                .map(|s| s.contains("幸存者偏差"))
                .unwrap_or(false),
            "Rust full_market blueprint must emit survivorship_bias_warning"
        );

        // 5. Forward audit store retains > 30 entries & maintains SHA256 hash chain
        let store = crate::ledger_store::LocalLedgerStore::new(td.path().to_path_buf()).unwrap();
        for i in 0..35 {
            store.append_forward_audit(json!({"date": format!("2026-01-{:02}", (i % 28) + 1), "seq": i}));
        }
        let logs = store.load_forward_audit();
        assert_eq!(logs.len(), 35, "Expected >=35 retained forward audit entries (truncate raised to 730)");
        assert!(logs[0]["entry_sha256"].as_str().map(|s| s.len() == 64).unwrap_or(false));
        assert_eq!(
            logs[0]["prev_sha256"].as_str(),
            logs[1]["entry_sha256"].as_str(),
            "SHA256 hash chain broken in Rust ledger_store"
        );

        println!(
            "[v2.9.0 RUST GATE PASS] real_bundle={} funds={} hit={}/{} c1_bond={:.1}% monthly_wr={:?}%",
            is_real, lh_orig.meta.n_funds, hit_cnt, lh_orig.meta.n_funds, c1_bond_pct, mwr
        );
    }

    #[test]
    fn test_v295_bulk_holding_days_overview_health_rebalance_advisory_and_sync_nav() {
        let raw = build_synthetic_compact_bundle();
        let td = tempfile::tempdir().unwrap();
        let engine = Agy2Engine::from_tar_gz_bytes(&raw, td.path().to_path_buf())
            .unwrap()
            .with_network(false);

        // 1. Import 2 holdings with OCR placeholder holding_days=1 & holding_days_estimated=true,
        //    plus verify default_holding_days overrides placeholder when supplied!
        let imp_override = engine
            .dispatch(
                "POST",
                "/api/v1/import/commit",
                Some(
                    r#"{
                        "mode": "overwrite",
                        "default_holding_days": 180,
                        "items": [
                            {"fund_code": "110020", "fund_name": "易方达沪深300ETF联接A", "shares": 5000.0, "cost_price": 1.0, "current_nav": 1.2, "holding_days": 1, "holding_days_estimated": true},
                            {"fund_code": "999888", "fund_name": "测试外部非湖仓成长A", "shares": 4000.0, "cost_price": 1.0, "current_nav": 1.5, "holding_days": 2, "holding_days_estimated": false}
                        ]
                    }"#,
                ),
            )
            .unwrap();
        assert_eq!(imp_override["applied"], true);
        let h_after_imp = engine.dispatch("GET", "/api/v1/holdings", None).unwrap();
        let by_code: std::collections::HashMap<String, &serde_json::Value> = h_after_imp["items"]
            .as_array()
            .unwrap()
            .iter()
            .map(|r| (r["fund_code"].as_str().unwrap().to_string(), r))
            .collect();
        assert_eq!(by_code["110020"]["holding_days"].as_i64(), Some(180));
        assert_eq!(by_code["999888"]["holding_days"].as_i64(), Some(2));

        // 2. Set all holdings to 2 days (simulating screenshot import without purchase date)
        let set_short = engine
            .dispatch(
                "POST",
                "/api/v1/holdings/bulk_holding_days",
                Some(r#"{"holding_days": 2}"#),
            )
            .unwrap();
        assert_eq!(set_short["status"], "ok");
        assert_eq!(set_short["updated_count"], 2);
        assert_eq!(set_short["applied_holding_days"], 2);
        assert_eq!(set_short["backup_created"], true);

        // 3. Overview data_health exposes coverage + missing_nav_codes + under_7d_count + all_under_7d_placeholder
        let ov_before = engine.dispatch("GET", "/api/v1/overview", None).unwrap();
        let dh = &ov_before["data_health"];
        assert_eq!(dh["lakehouse_coverage_pct"].as_f64(), Some(50.0));
        assert_eq!(dh["elite_coverage_pct"].as_f64(), Some(50.0));
        assert_eq!(dh["user_holdings_nav_count"].as_u64(), Some(0));
        assert_eq!(dh["missing_nav_codes"], json!(["999888"]));
        assert_eq!(dh["under_7d_count"].as_u64(), Some(2));
        assert_eq!(dh["all_under_7d_placeholder"], json!(true));

        // 4. Rebalance emits holding_age_advisory and blocks sells while <7d
        let reb_before = engine
            .dispatch("GET", "/api/v1/rebalance?tier=C3&target_source=ledger_smooth", None)
            .unwrap();
        let adv = &reb_before["holding_age_advisory"];
        assert_eq!(adv["under_7d_count"].as_u64(), Some(2));
        assert_eq!(adv["total_holdings"].as_u64(), Some(2));
        assert_eq!(adv["all_under_7d_placeholder"], json!(true));
        assert!(adv["blocked_sell_count"].as_u64().unwrap_or(0) >= 1);
        assert!(adv["suggested_action"].as_str().unwrap_or("").contains("校准"));

        // 5. Create a second live ledger with 1 holding (holding_days=3) to verify apply_all_live + only_under_days
        let l2 = engine
            .dispatch("POST", "/api/v1/ledgers", Some(r#"{"name":"实盘二号","initial_cash":0}"#))
            .unwrap();
        let l2_id = l2["ledger_id"].as_str().unwrap().to_string();
        engine
            .dispatch(
                "POST",
                "/api/v1/holdings/reconcile",
                Some(&format!(
                    r#"{{"ledger_id":"{l2_id}","updates":[{{"fund_code":"011612","fund_name":"华夏科创50ETF联接A","shares":2000.0,"cost_price":1.1,"current_nav":1.3,"holding_days":3}},{{"fund_code":"000171","fund_name":"易方达裕丰回报债券A","shares":1000.0,"cost_price":1.0,"current_nav":1.05,"holding_days":90}}]}}"#
                )),
            )
            .unwrap();

        // Calibrate only_under_days=7 across all live ledgers to 365 days
        let bulk_all = engine
            .dispatch(
                "POST",
                "/api/v1/holdings/bulk_holding_days",
                Some(r#"{"apply_all_live": true, "only_under_days": 7, "holding_days": 365}"#),
            )
            .unwrap();
        assert_eq!(bulk_all["status"], "ok");
        assert_eq!(bulk_all["updated_count"], 3); // 2 in my_ledger + 1 in l2
        assert_eq!(bulk_all["skipped_count"], 1); // 000171 (90d) skipped!
        assert_eq!(bulk_all["applied_holding_days"], 365);
        assert_eq!(bulk_all["backup_created"], true);
        assert_eq!(bulk_all["updated_ledgers"].as_array().unwrap().len(), 2);

        // Verify zero mutation of shares/cost_price and 90d untouched
        let h_my = engine.dispatch("GET", "/api/v1/holdings?ledger_id=my_ledger", None).unwrap();
        for it in h_my["items"].as_array().unwrap() {
            assert_eq!(it["holding_days"].as_i64(), Some(365));
            if it["fund_code"] == "110020" {
                assert!((it["shares"].as_f64().unwrap() - 5000.0).abs() < 1e-6);
                assert!((it["cost_price"].as_f64().unwrap() - 1.0).abs() < 1e-6);
            }
        }
        let h_l2 = engine.dispatch("GET", &format!("/api/v1/holdings?ledger_id={l2_id}"), None).unwrap();
        for it in h_l2["items"].as_array().unwrap() {
            if it["fund_code"] == "000171" {
                assert_eq!(it["holding_days"].as_i64(), Some(90));
            } else {
                assert_eq!(it["holding_days"].as_i64(), Some(365));
            }
        }

        // Verify overview & rebalance unlocked after calibration
        let ov_after = engine.dispatch("GET", "/api/v1/overview?ledger_id=my_ledger", None).unwrap();
        assert_eq!(ov_after["data_health"]["under_7d_count"].as_u64(), Some(0));
        assert_eq!(ov_after["data_health"]["all_under_7d_placeholder"], json!(false));

        let reb_after = engine
            .dispatch("GET", "/api/v1/rebalance?ledger_id=my_ledger&tier=C3&target_source=ledger_smooth", None)
            .unwrap();
        assert!(reb_after["holding_age_advisory"].is_null());
        assert!(
            reb_after["core_trades"]["items"]
                .as_array()
                .unwrap()
                .iter()
                .any(|it| it["diff_amount"].as_f64().unwrap_or(0.0) < -200.0),
            "Expected real sell trades unlocked after calibrating to 365 days"
        );

        // 6. confirm_date validation & invalid holding_days rejection
        let by_cd = engine
            .dispatch(
                "POST",
                "/api/v1/holdings/bulk_holding_days",
                Some(r#"{"ledger_id":"my_ledger","fund_codes":["110020"],"confirm_date":"2024-01-15"}"#),
            )
            .unwrap();
        assert_eq!(by_cd["updated_count"], 1);
        assert_eq!(by_cd["skipped_count"], 1);
        assert_eq!(by_cd["applied_confirm_date"], "2024-01-15");

        assert!(engine
            .dispatch("POST", "/api/v1/holdings/bulk_holding_days", Some(r#"{"holding_days": -5}"#))
            .is_err());
        assert!(engine
            .dispatch("POST", "/api/v1/holdings/bulk_holding_days", Some(r#"{"holding_days": 50000}"#))
            .is_err());

        // 7. POST /api/v1/lakehouse/sync_holdings_nav returns honest 200 contract response
        let sync_resp = engine
            .dispatch(
                "POST",
                "/api/v1/lakehouse/sync_holdings_nav",
                Some(r#"{"ledger_id":"my_ledger"}"#),
            )
            .unwrap();
        assert_eq!(sync_resp["status"], "unsupported_on_mobile_core");
        assert_eq!(sync_resp["requested_count"], 2);
        assert_eq!(sync_resp["already_in_elite_count"], 1);
        assert_eq!(sync_resp["synced_count"], 0);
        assert_eq!(sync_resp["failed_codes"], json!(["999888"]));
        assert_eq!(sync_resp["ledger_ids"], json!(["my_ledger"]));
    }
}
