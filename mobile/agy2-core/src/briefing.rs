use crate::ledger_store::LedgerRecord;
use crate::live_net::LiveFundQuote;
use crate::news_feed::{
    classify_region_and_lang, fetch_em_kuaixun_col, fetch_l1_holding_notices,
    fetch_overnight_live_snapshot, fetch_track_b_global_intel, fetch_wscn_macro_surprises,
    fetch_wscn_red_lives, tag_news_text, HoldingNotice, NewsEntry, OvernightItem,
    AUTHORITY_KEYWORDS, MICRO_NOISE_PATTERNS, NEWS_BLACKLIST,
};
use crate::trade_calendar::TradeCalendar;
use chrono::{Duration, FixedOffset, Utc};
use regex::Regex;
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};

pub const VALID_SLOTS: [&str; 3] = ["pre_market", "midday", "pre_close"];

fn slot_label(slot: &str) -> &'static str {
    match slot {
        "pre_market" => "盘前隔夜简报",
        "midday" => "午休半日复盘",
        "pre_close" => "尾盘操作定调",
        _ => "智投简报",
    }
}

fn now_cst() -> chrono::DateTime<FixedOffset> {
    let cst = FixedOffset::east_opt(8 * 3600).unwrap();
    Utc::now().with_timezone(&cst)
}

fn briefings_dir(data_dir: &Path) -> PathBuf {
    let dir = data_dir.join("briefings");
    let _ = std::fs::create_dir_all(&dir);
    dir
}

fn atomic_write_json(path: &Path, val: &Value) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|e| format!("mkdir failed: {e}"))?;
    }
    let tmp = path.with_extension("json.tmp");
    let txt = serde_json::to_string_pretty(val).map_err(|e| format!("json serialize: {e}"))?;
    std::fs::write(&tmp, txt).map_err(|e| format!("write tmp: {e}"))?;
    std::fs::rename(&tmp, path).map_err(|e| format!("rename tmp: {e}"))?;
    Ok(())
}

fn read_json_or(path: &Path, default_val: Value) -> Value {
    match std::fs::read_to_string(path) {
        Ok(s) => serde_json::from_str(&s).unwrap_or(default_val),
        Err(_) => default_val,
    }
}

pub fn default_preferences() -> Value {
    json!({
        "enabled": true,
        "mask_amounts_in_notification": true,
        "empty_ledger_market_fallback": true,
        "enable_global_intel_pack": true,
        "browser_notification_enabled": false,
        "english_source_mode": "summary_fold",
        "auto_prepare_on_open": true,
        "slots": {
            "pre_market": { "enabled": true, "time": "08:45" },
            "midday": { "enabled": true, "time": "11:35" },
            "pre_close": { "enabled": true, "time": "14:30" }
        }
    })
}

fn validate_hhmm(raw: &str, lo: &str, hi: &str, field: &str) -> Result<String, String> {
    let s = raw.trim();
    let re = Regex::new(r"^\d{2}:\d{2}$").unwrap();
    if !re.is_match(s) {
        return Err(format!("{field} 时间格式无效，需为 HH:MM（如 14:30）"));
    }
    let hh: u32 = s[0..2].parse().unwrap_or(99);
    let mm: u32 = s[3..5].parse().unwrap_or(99);
    if hh > 23 || mm > 59 {
        return Err(format!("{field} 时间越界: {s}"));
    }
    if s < lo || s > hi {
        return Err(format!("{field} 必须在 {lo}~{hi} 范围内（当前: {s}）"));
    }
    Ok(s.to_string())
}

pub fn load_preferences(data_dir: &Path) -> Value {
    let mut cur = default_preferences();
    let saved = read_json_or(&briefings_dir(data_dir).join("preferences.json"), json!({}));
    if let Some(obj) = saved.as_object() {
        for k in [
            "enabled",
            "mask_amounts_in_notification",
            "empty_ledger_market_fallback",
            "enable_global_intel_pack",
            "browser_notification_enabled",
            "auto_prepare_on_open",
        ] {
            if let Some(b) = obj.get(k).and_then(|v| v.as_bool()) {
                cur[k] = json!(b);
            }
        }
        if let Some(m) = obj.get("english_source_mode").and_then(|v| v.as_str()) {
            if matches!(m, "summary_fold" | "inline" | "zh_only") {
                cur["english_source_mode"] = json!(m);
            }
        }
        if let Some(slots) = obj.get("slots").and_then(|v| v.as_object()) {
            for slot in VALID_SLOTS {
                if let Some(sc) = slots.get(slot).and_then(|v| v.as_object()) {
                    if let Some(b) = sc.get("enabled").and_then(|v| v.as_bool()) {
                        cur["slots"][slot]["enabled"] = json!(b);
                    }
                    if let Some(t) = sc.get("time").and_then(|v| v.as_str()) {
                        cur["slots"][slot]["time"] = json!(t.trim());
                    }
                }
            }
        }
    }
    cur
}

pub fn save_preferences(data_dir: &Path, patch: &Value) -> Result<Value, String> {
    let mut cur = load_preferences(data_dir);
    let Some(obj) = patch.as_object() else {
        return Err("preferences payload must be a JSON object".to_string());
    };
    for k in [
        "enabled",
        "mask_amounts_in_notification",
        "empty_ledger_market_fallback",
        "enable_global_intel_pack",
        "browser_notification_enabled",
        "auto_prepare_on_open",
    ] {
        if let Some(b) = obj.get(k).and_then(|v| v.as_bool()) {
            cur[k] = json!(b);
        }
    }
    if let Some(m) = obj.get("english_source_mode").and_then(|v| v.as_str()) {
        if !matches!(m, "summary_fold" | "inline" | "zh_only") {
            return Err("english_source_mode must be 'summary_fold', 'inline', or 'zh_only'".to_string());
        }
        cur["english_source_mode"] = json!(m);
    }
    let bounds = [
        ("pre_market", "07:00", "09:20"),
        ("midday", "11:30", "12:45"),
        ("pre_close", "14:30", "14:50"),
    ];
    if let Some(slots) = obj.get("slots").and_then(|v| v.as_object()) {
        for (slot, lo, hi) in bounds {
            if let Some(sc) = slots.get(slot).and_then(|v| v.as_object()) {
                if let Some(b) = sc.get("enabled").and_then(|v| v.as_bool()) {
                    cur["slots"][slot]["enabled"] = json!(b);
                }
                if let Some(t) = sc.get("time").and_then(|v| v.as_str()) {
                    let valid = validate_hhmm(t, lo, hi, &format!("slots.{slot}.time"))?;
                    cur["slots"][slot]["time"] = json!(valid);
                }
            }
        }
    }
    atomic_write_json(&briefings_dir(data_dir).join("preferences.json"), &cur)?;
    Ok(cur)
}

pub fn load_delivery_state(data_dir: &Path) -> Value {
    let mut v = read_json_or(
        &briefings_dir(data_dir).join("delivery_state.json"),
        json!({"items": {}}),
    );
    if !v["items"].is_object() {
        v = json!({"items": {}});
    }
    v
}

pub fn record_ack(data_dir: &Path, briefing_id: &str, channel: &str, action: &str) -> Result<Value, String> {
    let bid = briefing_id.trim();
    if bid.is_empty() {
        return Err("briefing_id is required".to_string());
    }
    if bid.starts_with("test:") {
        return Ok(json!({"status": "ok", "briefing_id": bid, "is_test": true}));
    }
    let ch = channel.trim().to_ascii_lowercase();
    let act = action.trim().to_ascii_lowercase();
    if act != "delivered" && act != "read" {
        return Err("action must be 'delivered' or 'read'".to_string());
    }
    let mut st = load_delivery_state(data_dir);
    let items = st["items"].as_object_mut().unwrap();
    let entry = items.entry(bid.to_string()).or_insert_with(|| {
        json!({"delivered_channels": [], "read": false, "updated_at": ""})
    });
    if let Some(arr) = entry["delivered_channels"].as_array_mut() {
        if !arr.iter().any(|x| x.as_str() == Some(ch.as_str())) {
            arr.push(json!(ch));
        }
    }
    if act == "read" {
        entry["read"] = json!(true);
    }
    entry["updated_at"] = json!(now_cst().format("%Y-%m-%dT%H:%M:%S+08:00").to_string());
    let state_clone = entry.clone();
    atomic_write_json(&briefings_dir(data_dir).join("delivery_state.json"), &st)?;
    Ok(json!({"status": "ok", "briefing_id": bid, "channel": ch, "action": act, "state": state_clone}))
}

fn daily_archive_path(data_dir: &Path, trade_date: &str) -> PathBuf {
    let safe: String = trade_date
        .chars()
        .filter(|c| c.is_ascii_digit() || *c == '-')
        .take(10)
        .collect();
    briefings_dir(data_dir).join(format!("{safe}.json"))
}

pub fn load_daily_archive(data_dir: &Path, trade_date: &str) -> Value {
    let mut v = read_json_or(
        &daily_archive_path(data_dir, trade_date),
        json!({"trade_date": trade_date, "ledgers": {}}),
    );
    if !v["ledgers"].is_object() {
        v["ledgers"] = json!({});
    }
    v
}

pub fn save_card(data_dir: &Path, card: &Value, pre_market_anchor: Option<&Value>) -> Result<(), String> {
    let td = card["trade_date"].as_str().unwrap_or("");
    let lid = card["ledger_id"].as_str().unwrap_or("");
    let slot = card["slot"].as_str().unwrap_or("");
    let mut arch = load_daily_archive(data_dir, td);
    let ledgers = arch["ledgers"].as_object_mut().unwrap();
    let l_entry = ledgers
        .entry(lid.to_string())
        .or_insert_with(|| json!({"slots": {}, "pre_market_anchor": null}));
    if !l_entry["slots"].is_object() {
        l_entry["slots"] = json!({});
    }
    l_entry["slots"][slot] = card.clone();
    if let Some(anc) = pre_market_anchor {
        l_entry["pre_market_anchor"] = anc.clone();
    }
    arch["updated_at"] = json!(now_cst().format("%Y-%m-%dT%H:%M:%S+08:00").to_string());
    atomic_write_json(&daily_archive_path(data_dir, td), &arch)
}

pub fn list_history(data_dir: &Path, ledger_id: &str, days: usize) -> Vec<Value> {
    let dir = briefings_dir(data_dir);
    let mut files: Vec<PathBuf> = std::fs::read_dir(&dir)
        .ok()
        .into_iter()
        .flatten()
        .filter_map(|e| e.ok().map(|x| x.path()))
        .filter(|p| {
            p.file_name()
                .and_then(|n| n.to_str())
                .map(|s| s.len() == 15 && s.ends_with(".json") && s.chars().next().map(|c| c.is_ascii_digit()).unwrap_or(false))
                .unwrap_or(false)
        })
        .collect();
    files.sort();
    files.reverse();

    let lim = days.clamp(1, 30);
    let mut out = Vec::new();
    for fp in files {
        let arch = read_json_or(&fp, json!({}));
        let Some(led) = arch["ledgers"].get(ledger_id) else {
            continue;
        };
        let Some(slots_obj) = led.get("slots").and_then(|v| v.as_object()) else {
            continue;
        };
        if slots_obj.is_empty() {
            continue;
        }
        out.push(json!({
            "trade_date": arch["trade_date"].as_str().unwrap_or(""),
            "slots": led["slots"],
            "pre_market_anchor": led["pre_market_anchor"],
        }));
        if out.len() >= lim {
            break;
        }
    }
    out
}

pub fn get_today_overview(data_dir: &Path, calendar: &TradeCalendar, ledger_id: &str) -> Value {
    let now_c = now_cst();
    let today_s = now_c.format("%Y-%m-%d").to_string();
    let is_trade_day = calendar.is_trade_day(&today_s);
    let prefs = load_preferences(data_dir);
    let arch = load_daily_archive(data_dir, &today_s);
    let delivery = load_delivery_state(data_dir);

    let mut out_slots = serde_json::Map::new();
    let mut unread_count = 0usize;
    let mut latest_unread_card = Value::Null;
    for s in VALID_SLOTS {
        let c = arch["ledgers"][ledger_id]["slots"][s].clone();
        if c.is_object() {
            if let Some(bid) = c["briefing_id"].as_str() {
                let is_read = delivery["items"][bid]["read"].as_bool().unwrap_or(false);
                if !is_read {
                    unread_count += 1;
                    latest_unread_card = c.clone();
                }
            }
            out_slots.insert(s.to_string(), c);
        } else {
            out_slots.insert(s.to_string(), Value::Null);
        }
    }

    let recommended_slot = resolve_current_proactive_slot(&prefs);
    let hhmm = now_c.format("%H:%M").to_string();
    let mut next_slot: Option<&str> = None;
    let mut next_slot_time: Option<String> = None;
    for s in VALID_SLOTS {
        let en = prefs["slots"][s]["enabled"].as_bool().unwrap_or(true);
        let t = prefs["slots"][s]["time"].as_str().unwrap_or("23:59");
        if en && hhmm.as_str() < t {
            next_slot = Some(s);
            next_slot_time = Some(t.to_string());
            break;
        }
    }

    let latest_archive = if !is_trade_day && out_slots.values().all(|v| v.is_null()) {
        list_history(data_dir, ledger_id, 1).into_iter().next()
    } else {
        None
    };

    json!({
        "trade_date": today_s,
        "is_trade_day": is_trade_day,
        "ledger_id": ledger_id,
        "recommended_slot": recommended_slot,
        "next_slot": next_slot,
        "next_slot_time": next_slot_time,
        "unread_count": unread_count,
        "latest_unread_card": latest_unread_card,
        "slots": Value::Object(out_slots),
        "latest_archive": latest_archive,
        "preferences": prefs,
    })
}

pub fn get_pending_for_channel(data_dir: &Path, channel: &str, ledger_id: &str) -> Vec<Value> {
    let prefs = load_preferences(data_dir);
    if !prefs["enabled"].as_bool().unwrap_or(true) {
        return Vec::new();
    }
    let today_s = now_cst().format("%Y-%m-%d").to_string();
    let arch = load_daily_archive(data_dir, &today_s);
    let delivery = load_delivery_state(data_dir);
    let ch = channel.trim().to_ascii_lowercase();
    let mask = prefs["mask_amounts_in_notification"].as_bool().unwrap_or(true);

    let mut out = Vec::new();
    for s in VALID_SLOTS {
        let card = &arch["ledgers"][ledger_id]["slots"][s];
        if !card.is_object() {
            continue;
        }
        let bid = card["briefing_id"].as_str().unwrap_or("");
        if bid.is_empty() {
            continue;
        }
        let st = &delivery["items"][bid];
        let delivered = st["delivered_channels"]
            .as_array()
            .map(|a| a.iter().any(|x| x.as_str() == Some(ch.as_str())))
            .unwrap_or(false);
        if delivered || st["read"].as_bool().unwrap_or(false) {
            continue;
        }
        let title = card["notification_preview"]["title"]
            .as_str()
            .unwrap_or("AGY2 智投简报");
        let body = if mask {
            card["notification_preview"]["body_masked"].as_str()
        } else {
            card["notification_preview"]["body_full"].as_str()
        }
        .or_else(|| card["headline"].as_str())
        .unwrap_or("");
        out.push(json!({
            "briefing_id": bid,
            "slot": s,
            "slot_label": card["slot_label"].as_str().unwrap_or(slot_label(s)),
            "ledger_id": ledger_id,
            "trade_date": today_s,
            "title": title,
            "body": body,
            "action_verdict": card["action_verdict"],
            "is_test": false,
        }));
    }
    out
}

fn infer_bucket(name: &str) -> &'static str {
    if name.contains("黄金") || name.contains("贵金属") || name.contains("白银") {
        "gold_commodity"
    } else if name.contains("纳斯达克") || name.contains("纳指") || name.contains("标普500") || name.contains("美股") {
        "us_global"
    } else if name.contains("恒生") || name.contains("港股") || name.contains("香港") || name.contains("中概") {
        "hk_offshore"
    } else if (name.contains("债") || name.contains("裕祥") || name.contains("裕丰") || name.contains("同业存单"))
        && !name.contains("可转债")
    {
        "bond"
    } else if name.contains("红利") || name.contains("高股息") || name.contains("央企") || name.contains("银行") {
        "dividend_low_vol"
    } else if name.contains("科创") || name.contains("芯片") || name.contains("半导体") || name.contains("科技") || name.contains("AI") || name.contains("创业板") {
        "tech_growth"
    } else if name.contains("消费") || name.contains("白酒") || name.contains("医药") || name.contains("创新药") {
        "consumer_med"
    } else {
        "csi_300"
    }
}

fn bucket_sectors(bucket: &str) -> &'static [&'static str] {
    match bucket {
        "csi_300" => &["csi_300", "csi_500", "csi_1000"],
        "dividend_low_vol" => &["dividend_low_vol", "csi_dividend", "banking_dividend"],
        "tech_growth" => &["star_50", "semiconductor"],
        "us_global" => &["us_sp500_nasdaq"],
        "hk_offshore" => &["hstech"],
        "gold_commodity" => &["domestic_gold"],
        "bond" => &["pure_bond"],
        "consumer_med" => &["consumer_liquor", "pharma_health"],
        _ => &["csi_300"],
    }
}

fn mask_currency_amounts(text: &str) -> String {
    let re1 = Regex::new(r"[¥￥]\s*[\d,]+(?:\.\d+)?\s*(?:万?元)?").unwrap();
    let s1 = re1.replace_all(text, "若干金额");
    let re2 = Regex::new(r"[\d,]+(?:\.\d+)?\s*(?:万元|元)").unwrap();
    re2.replace_all(&s1, "相关仓位").to_string()
}

fn rank_news(
    track_a: &[NewsEntry],
    track_b: &[NewsEntry],
    scope: &str,
    bucket_weights: &HashMap<String, f64>,
    bucket_labels: &HashMap<String, Vec<String>>,
    macro_surprises: &[Value],
    min_score: i64,
    english_source_mode: &str,
) -> Vec<Value> {
    let mut a_topics: HashSet<String> = HashSet::new();
    let mut b_topics: HashSet<String> = HashSet::new();
    for it in track_a {
        for s in &it.matched_sectors {
            a_topics.insert(s.clone());
        }
        if it.tags.iter().any(|t| t == "宏观流动性") {
            a_topics.insert("__macro__".to_string());
        }
    }
    for it in track_b {
        for s in &it.matched_sectors {
            b_topics.insert(s.clone());
        }
        if it.tags.iter().any(|t| t == "宏观流动性") {
            b_topics.insert("__macro__".to_string());
        }
    }
    let has_macro_surprise = macro_surprises.iter().any(|m| {
        matches!(m["surprise_dir"].as_str(), Some("above") | Some("below"))
    });

    let mut sec_w: HashMap<&str, f64> = HashMap::new();
    let mut sec_h: HashMap<&str, Vec<String>> = HashMap::new();
    for (bk, &w) in bucket_weights {
        for &sec in bucket_sectors(bk) {
            *sec_w.entry(sec).or_insert(0.0) += w;
            if let Some(lbls) = bucket_labels.get(bk) {
                sec_h.entry(sec).or_default().extend(lbls.iter().take(2).cloned());
            }
        }
    }

    let mut scored: Vec<(i64, bool, String, Value)> = Vec::new();
    for it in track_a.iter().chain(track_b.iter()) {
        if it.title.trim().is_empty() {
            continue;
        }
        let is_imp = it.is_important || it.source_tier == "L2_red_headline" || it.source_tier == "track_b_official";
        if !is_imp {
            if NEWS_BLACKLIST.iter().any(|bk| it.title.contains(bk)) {
                continue;
            }
            if MICRO_NOISE_PATTERNS.iter().any(|mn| it.title.contains(mn)) {
                continue;
            }
        } else if ["减持", "大宗交易", "问询函", "监管函", "龙虎榜", "早报", "午评", "晚评"]
            .iter()
            .any(|mn| it.title.contains(mn))
        {
            continue;
        }

        let (tags, secs) = if it.tags.is_empty() && it.matched_sectors.is_empty() {
            tag_news_text(&it.title)
        } else {
            (it.tags.clone(), it.matched_sectors.clone())
        };
        let is_macro = tags.iter().any(|t| t == "宏观流动性");
        let is_auth = AUTHORITY_KEYWORDS.iter().any(|ak| it.title.contains(ak));
        let cv = secs.iter().any(|s| a_topics.contains(s) && b_topics.contains(s))
            || (is_macro && ((a_topics.contains("__macro__") && b_topics.contains("__macro__")) || has_macro_surprise));

        let mut mw = 0.0;
        let mut rel_h: Vec<String> = Vec::new();
        for s in &secs {
            if let Some(&w) = sec_w.get(s.as_str()) {
                mw += w;
                if let Some(lbls) = sec_h.get(s.as_str()) {
                    for l in lbls {
                        if !rel_h.contains(l) && rel_h.len() < 3 {
                            rel_h.push(l.clone());
                        }
                    }
                }
            }
        }
        mw = mw.min(1.0);

        let score = if scope == "portfolio_focused" {
            let mut sc = (mw * 80.0).round() as i64
                + if is_macro { 25 } else { 0 }
                + if is_imp || is_auth { 15 } else { 0 }
                + if cv { 20 } else { 0 };
            if mw <= 0.0 && !(is_macro && (is_imp || is_auth)) {
                sc = sc.min(15);
            }
            sc.min(100)
        } else {
            let has_core = secs.iter().any(|s| {
                matches!(
                    s.as_str(),
                    "csi_300" | "dividend_low_vol" | "us_sp500_nasdaq" | "star_50" | "hstech" | "domestic_gold" | "pure_bond"
                )
            });
            ((if is_macro { 40 } else { 0 })
                + (if is_imp || is_auth { 25 } else { 0 })
                + (if cv { 20 } else { 0 })
                + (if has_core { 15 } else { 0 }))
            .min(100)
        };

        if score < min_score {
            continue;
        }
        let (reg_group, sub_cat, sub_lbl, lang) = classify_region_and_lang(
            &it.title,
            &it.source,
            &tags,
            &secs,
            &it.region_group,
            &it.sub_category,
            &it.lang,
        );
        if english_source_mode == "zh_only" && lang == "en" {
            continue;
        }
        scored.push((
            score,
            cv,
            it.datetime.clone(),
            json!({
                "title": it.title,
                "time": it.time,
                "datetime": it.datetime,
                "source": it.source,
                "source_tier": it.source_tier,
                "region_group": reg_group,
                "sub_category": sub_cat,
                "sub_category_label": sub_lbl,
                "lang": lang,
                "cross_verified": cv,
                "tags": tags,
                "matched_sectors": secs,
                "related_holdings": rel_h,
                "relevance_score": score,
                "url": it.url,
            }),
        ));
    }

    scored.sort_by(|a, b| b.0.cmp(&a.0).then(b.1.cmp(&a.1)).then(b.2.cmp(&a.2)));
    let mut seen: HashSet<String> = HashSet::new();
    let mut zh_dom = Vec::new();
    let mut zh_ovs = Vec::new();
    let mut en_ovs = Vec::new();
    let mut inline_out = Vec::new();
    for (_, _, _, v) in scored {
        let key: String = v["title"]
            .as_str()
            .unwrap_or("")
            .chars()
            .filter(|c| !c.is_whitespace())
            .take(12)
            .collect();
        if key.is_empty() || !seen.insert(key) {
            continue;
        }
        if english_source_mode == "inline" {
            inline_out.push(v);
            if inline_out.len() >= 6 {
                break;
            }
        } else if v["lang"].as_str() == Some("en") {
            if en_ovs.len() < 3 {
                en_ovs.push(v);
            }
        } else if v["region_group"].as_str() == Some("domestic") {
            if zh_dom.len() < 4 {
                zh_dom.push(v);
            }
        } else if zh_ovs.len() < 4 {
            zh_ovs.push(v);
        }
    }
    if english_source_mode == "inline" {
        return inline_out;
    }
    let mut primary = zh_dom;
    primary.extend(zh_ovs);
    primary.truncate(6);
    if english_source_mode == "summary_fold" {
        primary.extend(en_ovs);
    }
    primary
}

fn build_grouped_news(
    matched_news: &[Value],
    holding_notices: &[HoldingNotice],
    macro_surprises: &[Value],
) -> Value {
    let mut dom_pol = Vec::new();
    let mut dom_sec = Vec::new();
    let mut ovs_cb = Vec::new();
    let mut ovs_zh = Vec::new();
    let mut ovs_en = Vec::new();
    for it in matched_news {
        let reg = it["region_group"].as_str().unwrap_or("domestic");
        let sub = it["sub_category"].as_str().unwrap_or("");
        let lang = it["lang"].as_str().unwrap_or("zh");
        if reg == "domestic" {
            if sub == "domestic_policy_macro" {
                dom_pol.push(it.clone());
            } else {
                dom_sec.push(it.clone());
            }
        } else if sub == "overseas_central_bank" {
            ovs_cb.push(it.clone());
        } else if lang == "en" || sub == "overseas_market_en" {
            ovs_en.push(it.clone());
        } else {
            ovs_zh.push(it.clone());
        }
    }
    let dom_m: Vec<Value> = macro_surprises
        .iter()
        .filter(|m| m["region_group"].as_str() == Some("domestic"))
        .cloned()
        .collect();
    let ovs_m: Vec<Value> = macro_surprises
        .iter()
        .filter(|m| m["region_group"].as_str() != Some("domestic"))
        .cloned()
        .collect();
    let dom_cnt = holding_notices.len() + dom_pol.len() + dom_sec.len();
    let ovs_cnt = ovs_cb.len() + ovs_zh.len() + ovs_en.len();
    json!({
        "domestic": {
            "label": "境内资讯",
            "fund_notices": holding_notices,
            "policy_macro": dom_pol,
            "market_sector": dom_sec,
            "macro_data": dom_m,
            "count": dom_cnt,
        },
        "overseas": {
            "label": "境外资讯",
            "central_bank": ovs_cb,
            "market_zh": ovs_zh,
            "market_en": ovs_en,
            "macro_data": ovs_m,
            "count": ovs_cnt,
        },
    })
}

pub fn resolve_current_proactive_slot(prefs: &Value) -> &'static str {
    let hhmm = now_cst().format("%H:%M").to_string();
    let t_mid = prefs["slots"]["midday"]["time"].as_str().unwrap_or("11:35");
    let t_close = prefs["slots"]["pre_close"]["time"].as_str().unwrap_or("14:30");
    if hhmm.as_str() < t_mid {
        "pre_market"
    } else if hhmm.as_str() < t_close {
        "midday"
    } else {
        "pre_close"
    }
}

pub fn generate_slot_briefing(
    data_dir: &Path,
    calendar: &TradeCalendar,
    slot: &str,
    ledger: &LedgerRecord,
    verdict_label: &str,
    target_equity_pct: Option<f64>,
    live_quotes: &HashMap<String, LiveFundQuote>,
    index_chgs: &HashMap<String, f64>,
    cutoff_brief: Option<&Value>,
    allow_network: bool,
    force_refresh: bool,
) -> Result<Value, String> {
    if !VALID_SLOTS.contains(&slot) {
        return Err(format!("Unsupported briefing slot: {slot}"));
    }
    let now_c = now_cst();
    let trade_date = now_c.format("%Y-%m-%d").to_string();
    let lid = ledger.id.as_str();

    if !force_refresh {
        let arch = load_daily_archive(data_dir, &trade_date);
        let existing = &arch["ledgers"][lid]["slots"][slot];
        if existing.is_object() && existing["data_quality"].as_str() != Some("degraded_offline") {
            return Ok(existing.clone());
        }
    }

    let prefs = load_preferences(data_dir);
    let is_trade_day = calendar.is_trade_day(&trade_date);

    // 1. Portfolio exposure
    let mut rows: Vec<(String, String, f64, &'static str)> = Vec::new();
    let mut total_mv = 0.0;
    for (code, h) in &ledger.holdings {
        let nav = if h.current_nav > 0.0 { h.current_nav } else { h.cost_price };
        let mv = (h.shares * nav).max(0.0);
        if mv <= 0.01 {
            continue;
        }
        rows.push((code.clone(), h.fund_name.clone(), mv, infer_bucket(&h.fund_name)));
        total_mv += mv;
    }
    let scope = if total_mv >= 1.0 && !rows.is_empty() {
        "portfolio_focused"
    } else {
        "market_overview"
    };
    let core: Vec<_> = {
        let big: Vec<_> = rows.iter().filter(|r| r.2 >= 200.0).cloned().collect();
        if big.is_empty() { rows.clone() } else { big }
    };
    let mut b_mv: HashMap<String, f64> = HashMap::new();
    let mut b_lbl: HashMap<String, Vec<String>> = HashMap::new();
    for (c, n, mv, bk) in &core {
        *b_mv.entry((*bk).to_string()).or_insert(0.0) += *mv;
        b_lbl.entry((*bk).to_string()).or_default().push(format!("{c} {n}"));
    }
    let b_den: f64 = b_mv.values().sum::<f64>().max(1.0);
    let bucket_weights: HashMap<String, f64> = b_mv.into_iter().map(|(k, v)| (k, (v / b_den * 10000.0).round() / 10000.0)).collect();
    let equity_weight = if scope == "portfolio_focused" {
        (1.0 - bucket_weights.get("bond").copied().unwrap_or(0.0)).clamp(0.0, 1.0)
    } else {
        0.55
    };
    let holdings_meta: Vec<(String, String, f64)> = rows.iter().map(|r| (r.0.clone(), r.1.clone(), r.2)).collect();

    let ten_dim_bias = if verdict_label.contains("进攻") || verdict_label.contains("偏多") || verdict_label.contains("积极") {
        "bullish"
    } else if verdict_label.contains("防御") || verdict_label.contains("偏空") || verdict_label.contains("谨慎") {
        "bearish"
    } else {
        "neutral"
    };

    let mut stale_reasons: Vec<String> = Vec::new();
    let mut overnight: HashMap<String, OvernightItem> = HashMap::new();
    let mut l1_notices: Vec<HoldingNotice> = Vec::new();
    let mut track_a_news: Vec<NewsEntry> = Vec::new();
    let mut track_b_news: Vec<NewsEntry> = Vec::new();
    let mut macro_surprises: Vec<Value> = Vec::new();

    if allow_network && (slot == "pre_market" || slot == "midday") {
        overnight = fetch_overnight_live_snapshot();
        if slot == "pre_market" && !holdings_meta.is_empty() {
            let cutoff = (now_c - Duration::days(2)).format("%Y-%m-%d").to_string();
            l1_notices = fetch_l1_holding_notices(&holdings_meta, &cutoff);
        }
        track_a_news.extend(fetch_wscn_red_lives());
        track_a_news.extend(fetch_em_kuaixun_col("101", 1));
        if slot == "pre_market" {
            track_a_news.extend(fetch_em_kuaixun_col("101", 2));
        }
        macro_surprises = fetch_wscn_macro_surprises();
        let enable_tb = prefs["enable_global_intel_pack"].as_bool().unwrap_or(true);
        let (tb_opt, tb_err) = fetch_track_b_global_intel(enable_tb);
        if let Some(err) = tb_err {
            if err != "global_intel_disabled_by_user" {
                stale_reasons.push(err);
            }
        }
        if let Some(tb) = tb_opt {
            if let Some(arr) = tb["global_headlines"].as_array() {
                for item in arr {
                    if let Ok(ne) = serde_json::from_value::<NewsEntry>(item.clone()) {
                        track_b_news.push(ne);
                    }
                }
            }
            if macro_surprises.is_empty() {
                if let Some(arr) = tb["macro_surprises"].as_array() {
                    macro_surprises = arr.iter().take(6).cloned().collect();
                }
            }
        }
    }

    let mut quant_signals: Vec<Value> = Vec::new();
    let mut matched_news: Vec<Value> = Vec::new();
    let mut expectation_check: Value = Value::Null;
    let mut priority_actions: Vec<Value> = Vec::new();
    let mut pre_market_anchor: Option<Value> = None;
    let mut data_quality = "live_verified";
    let mut has_actionable = false;
    let mut action_verdict = "INFO_ONLY";
    let headline: String;
    let rule_summary: String;
    let body_masked: String;
    let body_full: String;

    if slot == "pre_market" {
        let live_cnt = overnight.values().filter(|v| v.is_live).count();
        if live_cnt == 0 && track_a_news.is_empty() && track_b_news.is_empty() {
            data_quality = "degraded_offline";
            stale_reasons.push("overnight_and_news_offline".to_string());
        } else if live_cnt < 3 {
            data_quality = "partial_live";
        }
        for (sk, b1) in [
            ("us_nasdaq", Some("us_global")),
            ("us_sp500", Some("us_global")),
            ("hk_hstech", Some("hk_offshore")),
            ("gold_global", Some("gold_commodity")),
            ("fx_usdcnh", None),
        ] {
            if let Some(info) = overnight.get(sk) {
                if info.is_live {
                    if let Some(chg) = info.chg_pct {
                        let w = b1.and_then(|k| bucket_weights.get(k)).copied().unwrap_or(0.0);
                        quant_signals.push(json!({
                            "key": sk,
                            "label": format!("隔夜{}", info.label),
                            "value_text": format!("{chg:+.2}%"),
                            "tone": if chg > 0.25 { "positive" } else if chg < -0.25 { "negative" } else { "neutral" },
                            "is_live": true,
                            "impact_note": if scope == "portfolio_focused" && w >= 0.05 { format!("关联持仓占比 {:.1}%", w * 100.0) } else { "全球跨市场晴雨表".to_string() },
                        }));
                    }
                }
            }
        }
        quant_signals.push(json!({
            "key": "ten_dim_verdict",
            "label": "十维宏观定调",
            "value_text": match target_equity_pct { Some(p) => format!("{verdict_label} ({p:.0}%)"), None => verdict_label.to_string() },
            "tone": if ten_dim_bias == "bullish" { "positive" } else if ten_dim_bias == "bearish" { "negative" } else { "neutral" },
            "is_live": true,
            "impact_note": "纯本地十维模型最新状态",
        }));

        let eng_mode = prefs["english_source_mode"].as_str().unwrap_or("summary_fold");
        matched_news = rank_news(&track_a_news, &track_b_news, scope, &bucket_weights, &b_lbl, &macro_surprises, 25, eng_mode);

        let ndx_chg = overnight.get("us_nasdaq").and_then(|x| if x.is_live { x.chg_pct } else { None }).unwrap_or(0.0);
        let proxy = (ndx_chg * bucket_weights.get("us_global").copied().unwrap_or(0.15)).clamp(-3.0, 3.0);
        let (bias, bias_lbl) = if proxy >= 0.45 || (ten_dim_bias == "bullish" && proxy >= -0.15) {
            ("bullish", "偏暖")
        } else if proxy <= -0.45 || (ten_dim_bias == "bearish" && proxy <= 0.15) {
            ("bearish", "偏谨慎")
        } else {
            ("neutral", "中性震荡")
        };
        let hw = (0.35 + 0.55 * equity_weight).clamp(0.35, 0.90);
        let lo = ((proxy - hw) * 100.0).round() / 100.0;
        let hi = ((proxy + hw) * 100.0).round() / 100.0;
        pre_market_anchor = Some(json!({
            "expected_bias": bias,
            "expected_bias_label": bias_lbl,
            "overnight_proxy_pct": (proxy * 100.0).round() / 100.0,
            "expected_band_pct": [lo, hi],
            "ten_dim_bias": ten_dim_bias,
            "equity_weight": equity_weight,
            "anchor_created_at": now_c.format("%Y-%m-%dT%H:%M:%S+08:00").to_string(),
        }));
        if !l1_notices.is_empty() {
            action_verdict = "RISK_WATCH";
            has_actionable = true;
        }
        if data_quality == "degraded_offline" {
            headline = "当前离线或上游超时，盘前数据未就绪".to_string();
            rule_summary = "当前网络不可用，未能拉取昨夜外盘与要闻数据，请联网后手动刷新，暂不构成判断依据。".to_string();
        } else if matched_news.is_empty() {
            headline = format!("盘前量化预期{bias_lbl}，隔夜无显著突发消息");
            rule_summary = format!("隔夜无新增持仓突发消息，属常规市场延续；盘前量化预期{bias_lbl}（区间 {lo:+.2}% ~ {hi:+.2}%）。");
        } else {
            headline = format!("盘前量化预期{bias_lbl}，命中 {} 条重点要闻", matched_news.len());
            rule_summary = format!("隔夜量化映射偏{bias_lbl}（基准区间 {lo:+.2}% ~ {hi:+.2}%），共命中 {} 条重点要闻，建议按既定仓位观察上午量能。", matched_news.len());
        }
        body_masked = headline.clone();
        body_full = headline.clone();
    } else if slot == "midday" {
        let hs300_chg = index_chgs.get("sh000300").copied();
        let mut w_sum = 0.0;
        let mut mv_sum = 0.0;
        let mut live_fc = 0usize;
        for (c, _, mv) in &holdings_meta {
            if let Some(q) = live_quotes.get(c) {
                if q.nav_date.is_empty() || q.nav_date.starts_with(&trade_date) {
                    w_sum += mv * q.chg_pct;
                    mv_sum += mv;
                    live_fc += 1;
                }
            }
        }
        let actual_opt = if scope == "portfolio_focused" && mv_sum > 0.0 {
            Some((w_sum / mv_sum * 100.0).round() / 100.0)
        } else {
            hs300_chg.map(|v| (v * 100.0).round() / 100.0)
        };
        if actual_opt.is_none() {
            data_quality = "degraded_offline";
            stale_reasons.push("midday_quotes_unavailable".to_string());
        }
        if let Some(act) = actual_opt {
            quant_signals.push(json!({
                "key": if scope == "portfolio_focused" { "portfolio_midday" } else { "hs300_midday" },
                "label": if scope == "portfolio_focused" { "组合上午实算估算" } else { "沪深300上午涨跌" },
                "value_text": format!("{act:+.2}%"),
                "tone": if act > 0.2 { "positive" } else if act < -0.2 { "negative" } else { "neutral" },
                "is_live": true,
                "impact_note": if scope == "portfolio_focused" { format!("已校验 {live_fc} 只当日实时估值") } else { "空仓大盘基准".to_string() },
            }));
            let arch = load_daily_archive(data_dir, &trade_date);
            let anc = &arch["ledgers"][lid]["pre_market_anchor"];
            let (lo, hi, bsrc) = if let (Some(a), Some(b)) = (
                anc["expected_band_pct"][0].as_f64(),
                anc["expected_band_pct"][1].as_f64(),
            ) {
                (a, b, "pre_market_anchor")
            } else {
                let hw = (0.35 + 0.55 * equity_weight).clamp(0.35, 0.90);
                let base = if ten_dim_bias == "bullish" { 0.25 } else if ten_dim_bias == "bearish" { -0.25 } else { 0.0 };
                (((base - hw) * 100.0).round() / 100.0, ((base + hw) * 100.0).round() / 100.0, "prev_close_ten_dim_fallback")
            };
            let (st, st_lbl) = if act > hi + 0.35 {
                ("outperformed", "强于预期")
            } else if act < lo - 0.35 {
                ("underperformed", "弱于预期")
            } else {
                ("aligned", "符合预期")
            };
            let delta = ((act - (lo + hi) / 2.0) * 100.0).round() / 100.0;
            let note = if bsrc == "pre_market_anchor" { "对照今早盘前量化预期锚" } else { "未记录今早盘前锚，已按昨日十维基线对照" };
            let expl = format!("{note}（预期区间 {lo:+.2}% ~ {hi:+.2}%），上午实算 {act:+.2}%，判定为【{st_lbl}】（相对中值 {delta:+.2}pp）。");
            expectation_check = json!({
                "status": st,
                "status_label": st_lbl,
                "expected_bias": anc["expected_bias"].as_str().unwrap_or(ten_dim_bias),
                "expected_band_pct": [lo, hi],
                "actual_pct": act,
                "delta_vs_mid_pct": delta,
                "baseline_source": bsrc,
                "explanation": expl,
            });
            let eng_mode = prefs["english_source_mode"].as_str().unwrap_or("summary_fold");
            matched_news = rank_news(&track_a_news, &track_b_news, scope, &bucket_weights, &b_lbl, &macro_surprises, 30, eng_mode);
            if matched_news.is_empty() {
                headline = format!("上午 {act:+.2}%（{st_lbl}），无显著突发消息");
                rule_summary = format!("{expl}无显著突发消息，属常规情绪/跟盘波动。");
            } else {
                headline = format!("上午 {act:+.2}%（{st_lbl}），命中盘中关联催化");
                rule_summary = format!("{expl}盘中同步出现相关要闻（见上方原条），具体持续性需待 14:30 尾盘确认。");
            }
            body_masked = headline.clone();
            body_full = headline.clone();
        } else {
            headline = "当前离线或行情超时，午休复盘数据未就绪".to_string();
            rule_summary = "未能获取当日上午有效实时估值与指数数据，暂不作涨跌归因，请联网后手动刷新。".to_string();
            body_masked = rule_summary.clone();
            body_full = rule_summary.clone();
        }
    } else {
        // pre_close (14:30 guaranteed verdict)
        let quotes_ok = if scope == "portfolio_focused" && allow_network {
            !live_quotes.is_empty() || holdings_meta.is_empty()
        } else {
            allow_network || scope == "market_overview"
        };
        if !quotes_ok {
            data_quality = "degraded_offline";
            action_verdict = "OFFLINE_HOLD";
            stale_reasons.push("pre_close_realtime_quotes_unavailable".to_string());
            headline = "当前离线，无法获取 14:30 实时估值，今日暂缓操作".to_string();
            rule_summary = "当前离线或行情拉取超时，无法校验 14:30 实时估值，暂不生成调仓指令，请联网后手动刷新核对。".to_string();
            body_masked = rule_summary.clone();
            body_full = rule_summary.clone();
        } else {
            if let Some(cb) = cutoff_brief {
                if let Some(arr) = cb["priority_actions"].as_array() {
                    priority_actions = arr.iter().take(3).cloned().collect();
                }
            }
            quant_signals.push(json!({
                "key": "ten_dim_verdict",
                "label": "尾盘量化定调",
                "value_text": match target_equity_pct { Some(p) => format!("{verdict_label} ({p:.0}%)"), None => verdict_label.to_string() },
                "tone": if ten_dim_bias == "bullish" { "positive" } else if ten_dim_bias == "bearish" { "negative" } else { "neutral" },
                "is_live": true,
                "impact_note": "15:00 前下单按当日净值确认",
            }));
            if scope == "market_overview" {
                action_verdict = "HOLD_STEADY";
                headline = format!("当前空仓 · 市场定调【{verdict_label}】");
                rule_summary = format!("当前账本尚未建仓；十维模型定调【{verdict_label}】，15:00 前可按需参考量化方案分批建仓。");
                body_masked = headline.clone();
                body_full = headline.clone();
            } else if !priority_actions.is_empty() {
                action_verdict = "ACTION_REQUIRED";
                has_actionable = true;
                headline = format!("今日 15:00 前建议执行 {} 项操作", priority_actions.len());
                rule_summary = format!("尾盘实时估值与风控校验完成，建议在 15:00 前核对处理 {} 项动作，明细请前往“调仓执行”查看。", priority_actions.len());
                body_masked = format!("15:00 前建议处理 {} 项操作，具体金额请在应用内查看。", priority_actions.len());
                body_full = rule_summary.clone();
            } else {
                action_verdict = "HOLD_STEADY";
                headline = "今日无需操作，继续持有".to_string();
                rule_summary = "今日无需操作，继续持有——当前组合与量化目标仓位偏差在滞回容忍范围内，无止盈或风控红灯触发。".to_string();
                body_masked = "今日无需操作，继续持有（仓位偏差在滞回容忍内，无止盈或风控红灯）。".to_string();
                body_full = body_masked.clone();
            }
        }
    }

    let mmdd = trade_date.get(5..10).unwrap_or(&trade_date);
    let notif_title = match slot {
        "pre_market" => format!("AGY2 盘前简报 · {mmdd}"),
        "midday" => format!("AGY2 午休复盘 · {mmdd}"),
        _ => format!("AGY2 尾盘定调 · {mmdd}"),
    };
    let macro_top: Vec<Value> = macro_surprises.into_iter().take(6).collect();
    let grouped_news = build_grouped_news(&matched_news, &l1_notices, &macro_top);
    let card = json!({
        "schema_version": "1.1",
        "briefing_id": format!("{trade_date}:{slot}:{lid}"),
        "trade_date": trade_date,
        "slot": slot,
        "slot_label": slot_label(slot),
        "ledger_id": lid,
        "scope": scope,
        "generated_at": now_c.format("%Y-%m-%dT%H:%M:%S+08:00").to_string(),
        "data_quality": data_quality,
        "is_trade_day": is_trade_day,
        "has_actionable_signal": has_actionable,
        "action_verdict": action_verdict,
        "headline": headline,
        "notification_preview": {
            "title": notif_title,
            "body_masked": mask_currency_amounts(&body_masked),
            "body_full": body_full,
        },
        "quant_signals": quant_signals,
        "expectation_check": expectation_check,
        "holding_notices": l1_notices,
        "macro_surprises": macro_top,
        "matched_news": matched_news,
        "grouped_news": grouped_news,
        "catalysts_found": !matched_news.is_empty() || !l1_notices.is_empty(),
        "rule_summary": rule_summary,
        "priority_actions": priority_actions,
        "stale_reasons": stale_reasons,
    });
    let _ = save_card(data_dir, &card, pre_market_anchor.as_ref());
    Ok(card)
}
