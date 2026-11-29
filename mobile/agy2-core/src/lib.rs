pub mod compact_bundle;
pub mod ledger_store;
pub mod quant_engine;
pub mod router;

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
            ("110020", "易方达沪深300ETF联接A", "broad_index", "宽基核心", "equity", true, 0.20),
            ("007467", "华泰柏瑞中证红利低波ETF联接A", "dividend_low_vol", "红利低波", "equity", true, 0.50),
            ("501025", "鹏华中证香港银行投资指数(LOF)A", "hk_offshore", "港股精选", "global", true, 0.60),
            ("000171", "易方达裕丰回报债券A", "bond", "纯债压舱石", "bond", true, 0.40),
            ("002963", "易方达黄金ETF联接C", "gold_commodity", "黄金商品", "gold", true, 0.50),
            ("000055", "广发纳斯达克100ETF联接A", "us_global", "美股全球", "global", true, 0.60),
            ("011612", "华夏科创50ETF联接A", "sector_tech", "科技成长", "equity", true, 0.50),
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
        let engine = Agy2Engine::from_tar_gz_bytes(&raw, td.path().to_path_buf()).unwrap();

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
        let engine = Agy2Engine::from_tar_gz_bytes(&raw, td.path().to_path_buf()).unwrap();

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
        let engine = Agy2Engine::from_tar_gz_bytes(&raw, td.path().to_path_buf()).unwrap();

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

        // Verify exact overview.indices keys expected by TopBar & MarketSignalPage (no '--'!)
        let ov = engine.dispatch("GET", "/api/v1/overview", None).unwrap();
        for k in ["sh000300", "sh000688", "sh000922"] {
            assert!(ov["indices"][k]["point"].as_f64().unwrap_or(0.0) > 0.0, "Missing index {k}");
        }
        // Verify full 10-dimension real votes
        let tdv = engine.dispatch("GET", "/api/v1/diagnose/ten_dim_votes", None).unwrap();
        assert_eq!(tdv["votes"].as_array().unwrap().len(), 10);
    }

    #[test]
    fn test_real_269_fund_compact_bundle_when_present() {
        let p = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../src-tauri/resources/agy2-mobile-compact-v1.tar.gz");
        if !p.is_file() {
            return;
        }
        let raw = std::fs::read(&p).unwrap();
        let td = tempfile::tempdir().unwrap();
        let engine = Agy2Engine::from_tar_gz_bytes(&raw, td.path().to_path_buf()).unwrap();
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
    }
}
