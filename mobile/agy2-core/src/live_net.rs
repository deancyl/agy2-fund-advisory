use crate::quant_engine::{round2, round4};
use chrono::Local;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::Read;
use std::time::Duration;

const DATA_LATEST_MIRRORS: &[(&str, &str)] = &[
    (
        "gh-proxy",
        "https://gh-proxy.com/https://github.com/deancyl/agy2-fund-advisory/releases/download/data-latest/",
    ),
    (
        "ghfast",
        "https://ghfast.top/https://github.com/deancyl/agy2-fund-advisory/releases/download/data-latest/",
    ),
    (
        "github-direct",
        "https://github.com/deancyl/agy2-fund-advisory/releases/download/data-latest/",
    ),
];

fn make_agent(timeout_secs: u64) -> ureq::Agent {
    ureq::AgentBuilder::new()
        .timeout_connect(Duration::from_secs(timeout_secs.min(6)))
        .timeout(Duration::from_secs(timeout_secs))
        .user_agent("Mozilla/5.0 (Linux; Android 14) AGY2-FundAdvisory/2.8.6")
        .build()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LiveFundQuote {
    pub code: String,
    pub name: String,
    pub nav: f64,
    pub chg_pct: f64,
    pub nav_date: String,
    pub is_official_nav: bool,
}

#[derive(Debug, Clone)]
pub enum RemoteSyncOutcome {
    UpToDate {
        latest_trade_date: String,
        mirror: String,
    },
    Downloaded {
        bytes: Vec<u8>,
        expected_sha256: Option<String>,
        latest_trade_date: String,
        mirror: String,
    },
}

/// Download latest `manifest.json` + `agy2-mobile-compact-v1.tar.gz` from GitHub `data-latest` Release
/// with domestic proxy mirror fallback and SHA256 expectation.
pub fn fetch_remote_compact_bundle(
    cur_date: &str,
    cur_sha256: &str,
) -> Result<RemoteSyncOutcome, String> {
    let agent = make_agent(10);
    let dl_agent = make_agent(30);
    let mut last_err = String::from("未尝试任何数据源");

    for &(mirror_name, base_url) in DATA_LATEST_MIRRORS {
        let manifest_url = format!("{base_url}manifest.json");
        let resp = match agent.get(&manifest_url).call() {
            Ok(r) => r,
            Err(e) => {
                last_err = format!("{mirror_name}: {e}");
                continue;
            }
        };
        let manifest: Value = match resp.into_json() {
            Ok(v) => v,
            Err(e) => {
                last_err = format!("{mirror_name} manifest parse: {e}");
                continue;
            }
        };
        let latest_date = manifest["latest_trade_date"]
            .as_str()
            .unwrap_or("")
            .trim()
            .to_string();
        let file_name = manifest["mobile_compact_file"]
            .as_str()
            .unwrap_or("agy2-mobile-compact-v1.tar.gz")
            .trim()
            .to_string();
        let expected_sha = manifest["mobile_compact_sha256"]
            .as_str()
            .map(|s| s.trim().to_ascii_lowercase())
            .filter(|s| !s.is_empty());

        if let Some(ref exp) = expected_sha {
            if exp == cur_sha256 && !latest_date.is_empty() && latest_date.as_str() <= cur_date {
                return Ok(RemoteSyncOutcome::UpToDate {
                    latest_trade_date: latest_date,
                    mirror: mirror_name.to_string(),
                });
            }
        }

        let tar_url = format!("{base_url}{file_name}");
        match dl_agent.get(&tar_url).call() {
            Ok(tar_resp) => {
                let mut buf = Vec::with_capacity(2 * 1024 * 1024);
                if tar_resp
                    .into_reader()
                    .take(15 * 1024 * 1024)
                    .read_to_end(&mut buf)
                    .is_ok()
                    && buf.len() > 1024
                {
                    return Ok(RemoteSyncOutcome::Downloaded {
                        bytes: buf,
                        expected_sha256: expected_sha,
                        latest_trade_date: latest_date,
                        mirror: mirror_name.to_string(),
                    });
                }
                last_err = format!("{mirror_name}: compact tar truncated");
            }
            Err(e) => {
                last_err = format!("{mirror_name} tar download: {e}");
            }
        }
    }

    Err(format!("云端同步失败（保留本地数据包）：{last_err}"))
}

/// Parse one EastMoney `FundMNFInfo` item with strict Official NAV Supremacy (Constitution Core Rule #2):
/// 1. Only when `PDATE >= latest_completed_trade_date` can `is_official_nav = true` be asserted.
/// 2. Otherwise, if today's intraday `GSZ/GSZZL` is present, return authentic intraday valuation (`is_official_nav = false`).
/// 3. Otherwise (e.g. 15:00-21:00 before today's NAV is published and without intraday GSZ), keep latest NAV as base
///    with `chg_pct = 0.0` and `is_official_nav = false` so yesterday's `NAVCHGRT` is NEVER disguised as today's official NAV.
pub fn parse_fund_mnf_quote(
    item: &Value,
    today_str: &str,
    latest_completed_trade_date: &str,
) -> Option<LiveFundQuote> {
    let code = item["FCODE"].as_str().unwrap_or("").trim().to_string();
    if code.is_empty() {
        return None;
    }
    let name = item["SHORTNAME"].as_str().unwrap_or(&code).trim().to_string();
    let pdate = item["PDATE"].as_str().unwrap_or("").trim().to_string();
    let nav_official = parse_f64_field(&item["NAV"]);
    let chg_official = parse_f64_field(&item["NAVCHGRT"]);
    let gsz = parse_f64_field(&item["GSZ"]);
    let gszzl = parse_f64_field(&item["GSZZL"]);
    let gztime = item["GZTIME"].as_str().unwrap_or("").trim().to_string();

    let cutoff = if latest_completed_trade_date.trim().is_empty() {
        today_str
    } else {
        latest_completed_trade_date.trim()
    };
    let official_is_completed = !pdate.is_empty() && pdate.as_str() >= cutoff;
    let est_is_today = !gztime.is_empty() && gztime.starts_with(today_str);

    let (nav, chg, dt, is_off) = if official_is_completed && nav_official.is_some() {
        (
            nav_official.unwrap_or(1.0),
            chg_official.unwrap_or(0.0),
            pdate,
            true,
        )
    } else if est_is_today && gsz.is_some() && gszzl.is_some() {
        (gsz.unwrap(), gszzl.unwrap(), today_str.to_string(), false)
    } else if let Some(n) = nav_official {
        (n, 0.0, pdate, false)
    } else {
        return None;
    };

    if nav > 0.0 && nav.is_finite() {
        Some(LiveFundQuote {
            code,
            name,
            nav: round4(nav),
            chg_pct: round2(chg),
            nav_date: dt,
            is_official_nav: is_off,
        })
    } else {
        None
    }
}

/// Single HTTP batch request to EastMoney `FundMNFInfo` for ALL held funds (28,000+ OTC universe)
/// Strictly obeys Official NAV Supremacy (Constitution Core Rule #2).
pub fn fetch_batch_fund_quotes(codes: &[String]) -> HashMap<String, LiveFundQuote> {
    let default_cal = crate::trade_calendar::TradeCalendar::from_dates(&[]);
    let cutoff = default_cal.current_cn_completed_trade_date();
    fetch_batch_fund_quotes_with_cutoff(codes, &cutoff)
}

pub fn fetch_batch_fund_quotes_with_cutoff(
    codes: &[String],
    latest_completed_trade_date: &str,
) -> HashMap<String, LiveFundQuote> {
    let mut out = HashMap::new();
    let clean_codes: Vec<String> = codes
        .iter()
        .map(|c| c.trim().to_string())
        .filter(|c| c.len() == 6 && c.chars().all(|ch| ch.is_ascii_digit()))
        .collect();
    if clean_codes.is_empty() {
        return out;
    }

    let agent = make_agent(5);
    let today_str = (chrono::Utc::now() + chrono::Duration::hours(8))
        .format("%Y-%m-%d")
        .to_string();

    for chunk in clean_codes.chunks(50) {
        let fcodes = chunk.join(",");
        let url = format!(
            "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNFInfo?pageIndex=1&pageSize=60&plat=Android&appType=ttjj&product=EFund&Version=1&deviceid=agy2&Fcodes={fcodes}"
        );
        let Ok(resp) = agent.get(&url).call() else {
            continue;
        };
        let Ok(v) = resp.into_json::<Value>() else {
            continue;
        };
        let Some(datas) = v["Datas"].as_array() else {
            continue;
        };
        for item in datas {
            if let Some(q) = parse_fund_mnf_quote(item, &today_str, latest_completed_trade_date) {
                out.insert(q.code.clone(), q);
            }
        }
    }
    out
}

/// Live A-share benchmark index quotes (`sh000300`, `sh000688`, `sh000922`) from EastMoney push2
pub fn fetch_live_index_quotes() -> HashMap<String, Value> {
    let mut out = HashMap::new();
    let agent = make_agent(4);
    let url = "https://push2.eastmoney.com/api/qt/ulist.np/get?fltt=2&fields=f2,f3,f12,f14&secids=1.000300,1.000688,1.000922";
    let Ok(resp) = agent.get(url).call() else {
        return out;
    };
    let Ok(v) = resp.into_json::<Value>() else {
        return out;
    };
    let Some(diff) = v["data"]["diff"].as_array() else {
        return out;
    };
    for row in diff {
        let code = row["f12"].as_str().unwrap_or("").trim();
        let pt = parse_f64_field(&row["f2"]);
        let chg = parse_f64_field(&row["f3"]);
        let name = row["f14"].as_str().unwrap_or(code).to_string();
        if !code.is_empty() && pt.map(|p| p > 0.0).unwrap_or(false) {
            out.insert(
                format!("sh{code}"),
                json!({
                    "name": name,
                    "point": round2(pt.unwrap()),
                    "change_pct": chg.map(round2),
                    "is_fallback": false
                }),
            );
        }
    }
    out
}

/// Search across ALL 28,000+ China OTC funds (supports Chinese name, 6-digit code & pinyin initials like `hldb`)
pub fn search_eastmoney_funds(keyword: &str, limit: usize) -> Vec<Value> {
    let kw = keyword.trim();
    if kw.is_empty() {
        return Vec::new();
    }
    let agent = make_agent(4);
    let encoded = url::form_urlencoded::byte_serialize(kw.as_bytes()).collect::<String>();
    let url = format!(
        "https://fundsuggest.eastmoney.com/FundSearch/api/FundSearchAPI.ashx?m=1&key={encoded}"
    );
    let Ok(resp) = agent.get(&url).call() else {
        return Vec::new();
    };
    let Ok(v) = resp.into_json::<Value>() else {
        return Vec::new();
    };
    let Some(datas) = v["Datas"].as_array() else {
        return Vec::new();
    };
    let mut out = Vec::new();
    for item in datas {
        let code = item["CODE"].as_str().unwrap_or("").trim().to_string();
        let name = item["NAME"].as_str().unwrap_or("").trim().to_string();
        let cat = item["CATEGORY"].as_i64().unwrap_or(700);
        // Category 700 = public mutual funds
        if code.len() == 6 && !name.is_empty() && cat == 700 {
            let ftype = item["FundBaseInfo"]["FTYPE"]
                .as_str()
                .unwrap_or("场外公募")
                .to_string();
            out.push(json!({
                "code": code,
                "name": name,
                "asset_type": if ftype.contains("债") { "bond" } else { "equity" },
                "sector": ftype
            }));
            if out.len() >= limit {
                break;
            }
        }
    }
    out
}

/// Live cross-border & gold ETF spot price vs real-time IOPV premium monitor
pub fn fetch_live_etf_premiums() -> Result<Vec<Value>, String> {
    let agent = make_agent(5);
    let url = "https://push2.eastmoney.com/api/qt/ulist.np/get?fltt=2&fields=f2,f3,f12,f14,f441&secids=1.513100,1.513500,0.159941,1.513050,1.513180,1.518880,1.513300,1.513060";
    let resp = agent
        .get(url)
        .call()
        .map_err(|e| format!("ETF 实时溢价接口不可达: {e}"))?;
    let v: Value = resp
        .into_json()
        .map_err(|e| format!("ETF 溢价解析失败: {e}"))?;
    let Some(diff) = v["data"]["diff"].as_array() else {
        return Ok(Vec::new());
    };
    let ts = Local::now().format("%Y-%m-%d %H:%M:%S").to_string();
    let mut items = Vec::new();
    for row in diff {
        let code = row["f12"].as_str().unwrap_or("").trim();
        let name = row["f14"].as_str().unwrap_or(code).trim();
        let price = parse_f64_field(&row["f2"]).unwrap_or(0.0);
        let mut iopv = parse_f64_field(&row["f441"]).unwrap_or(0.0);
        if price <= 0.0 || iopv <= 0.0 {
            continue;
        }
        if iopv > price * 50.0 {
            iopv /= 1000.0;
        }
        let prem = round2((price / iopv - 1.0) * 100.0);
        let advice = if prem >= 5.0 {
            "严重高溢价！严禁场内追高，优先走场外联接或等待溢价回落"
        } else if prem >= 1.5 {
            "明显溢价：场内买入存在溢价回落风险，建议关注场外联接基金"
        } else if prem <= -0.5 {
            "轻度折价：交易价格具折价安全边际"
        } else {
            "平价健康区：折溢价处于正常摩擦范围"
        };
        items.push(json!({
            "code": code,
            "name": name,
            "price": round4(price),
            "iopv": round4(iopv),
            "premium_pct": prem,
            "advice": advice,
            "is_offline_snapshot": false,
            "timestamp": ts,
            "source_label": "东方财富实时现价 vs IOPV"
        }));
    }
    items.sort_by(|a, b| {
        b["premium_pct"]
            .as_f64()
            .unwrap_or(0.0)
            .partial_cmp(&a["premium_pct"].as_f64().unwrap_or(0.0))
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    Ok(items)
}

#[derive(Debug, Clone, Default)]
pub struct LiveFundExtra {
    pub full_name: Option<String>,
    pub short_name: Option<String>,
    pub fund_type: Option<String>,
    pub establish_date: Option<String>,
    pub scale_yi: Option<f64>,
    pub company: Option<String>,
    pub custodian: Option<String>,
    pub benchmark: Option<String>,
    pub risk_level: Option<String>,
    pub mgmt_fee: Option<String>,
    pub custody_fee: Option<String>,
    pub service_fee: Option<String>,
    pub purchase_status: Option<String>,
    pub managers: Vec<Value>,
    pub quarter_label: String,
    pub top_stocks: Vec<Value>,
    pub industry_distribution: Vec<Value>,
}

/// Fetch real fund profile, managers, and quarterly top-10 stock holdings from EastMoney mobile APIs
pub fn fetch_live_fund_extra(fund_code: &str) -> LiveFundExtra {
    let mut extra = LiveFundExtra {
        quarter_label: "最新季报".to_string(),
        ..Default::default()
    };
    let agent = make_agent(4);

    // 1. Fund profile & fees
    let detail_url = format!(
        "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNDetailInformation?FCODE={fund_code}&deviceid=agy2&plat=Android&product=EFund&version=6.5.5"
    );
    if let Ok(resp) = agent.get(&detail_url).call() {
        if let Ok(v) = resp.into_json::<Value>() {
            let d = &v["Datas"];
            if d.is_object() {
                extra.full_name = non_empty_str(&d["FULLNAME"]);
                extra.short_name = non_empty_str(&d["SHORTNAME"]);
                extra.fund_type = non_empty_str(&d["FTYPE"]);
                extra.establish_date = non_empty_str(&d["ESTABDATE"]);
                extra.scale_yi = parse_f64_field(&d["ENDNAV"]).map(|x| round2(x / 1e8));
                extra.company = non_empty_str(&d["JJGS"]);
                extra.custodian = non_empty_str(&d["TGYH"]);
                extra.benchmark = non_empty_str(&d["BENCH"]);
                extra.mgmt_fee = non_empty_str(&d["MGREXP"]);
                extra.custody_fee = non_empty_str(&d["TRUSTEXP"]);
                extra.service_fee = non_empty_str(&d["SALESEXP"]);
                extra.purchase_status = non_empty_str(&d["SGZT"]);
                if let Some(rl) = non_empty_str(&d["RISKLEVEL"]) {
                    extra.risk_level = Some(
                        match rl.as_str() {
                            "1" => "低风险",
                            "2" => "中低风险",
                            "3" => "中风险",
                            "4" => "中高风险",
                            "5" => "高风险",
                            _ => "中风险",
                        }
                        .to_string(),
                    );
                }
            }
        }
    }

    // 2. Top-10 stock holdings & industry aggregation
    let pos_url = format!(
        "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNInverstPosition?FCODE={fund_code}&deviceid=agy2&plat=Android&product=EFund&version=6.5.5"
    );
    if let Ok(resp) = agent.get(&pos_url).call() {
        if let Ok(v) = resp.into_json::<Value>() {
            if let Some(q) = non_empty_str(&v["Expansion"]) {
                extra.quarter_label = q;
            }
            if let Some(stocks) = v["Datas"]["fundStocks"].as_array() {
                let mut ind_map: HashMap<String, f64> = HashMap::new();
                for s in stocks.iter().take(10) {
                    let sc = s["GPDM"].as_str().unwrap_or("").trim().to_string();
                    let sn = s["GPJC"].as_str().unwrap_or("").trim().to_string();
                    let wp = parse_f64_field(&s["JZBL"]).unwrap_or(0.0);
                    let ind = s["INDEXNAME"].as_str().unwrap_or("其他").trim().to_string();
                    if !sc.is_empty() && !sn.is_empty() {
                        *ind_map.entry(ind).or_insert(0.0) += wp;
                        extra.top_stocks.push(json!({
                            "stock_code": sc,
                            "stock_name": sn,
                            "weight_pct": round2(wp),
                            "shares_wan": "--",
                            "value_wan": "--"
                        }));
                    }
                }
                let mut inds: Vec<(String, f64)> = ind_map.into_iter().collect();
                inds.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal));
                extra.industry_distribution = inds
                    .into_iter()
                    .map(|(k, w)| json!({"industry": k, "weight_pct": round2(w)}))
                    .collect();
            }
        }
    }

    // 3. Fund managers
    let mgr_url = format!(
        "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNMangerList?FCODE={fund_code}&deviceid=agy2&plat=Android&product=EFund&version=6.5.5"
    );
    if let Ok(resp) = agent.get(&mgr_url).call() {
        if let Ok(v) = resp.into_json::<Value>() {
            if let Some(arr) = v["Datas"].as_array() {
                for m in arr.iter().take(6) {
                    let name = m["MGRNAME"].as_str().unwrap_or("--").to_string();
                    let start = m["FEMPDATE"].as_str().unwrap_or("--").to_string();
                    let end = m["LEMPDATE"].as_str().unwrap_or("至今").to_string();
                    let days = parse_f64_field(&m["DAYS"]).unwrap_or(0.0) as i64;
                    let ret = parse_f64_field(&m["PENAVGROWTH"]).map(round2);
                    let is_cur = end == "--" || end == "至今" || m["ISINOFFICE"].as_str().unwrap_or("").contains('1');
                    let years = days as f64 / 365.0;
                    extra.managers.push(json!({
                        "name": name,
                        "start_date": start,
                        "end_date": if is_cur { "至今".to_string() } else { end },
                        "is_current": is_cur,
                        "days": days,
                        "return_pct": ret,
                        "work_time": format!("{:.1}年", years),
                        "fund_size": extra.scale_yi.map(|s| format!("{:.2}亿", s)).unwrap_or_else(|| "--".to_string())
                    }));
                }
            }
        }
    }

    extra
}

/// Fetch top-10 stock holdings map for pairwise overlap diagnostics
pub fn fetch_top_stocks_for_codes(codes: &[String]) -> HashMap<String, Vec<(String, String, f64)>> {
    let mut out = HashMap::new();
    let agent = make_agent(4);
    for code in codes.iter().take(8) {
        let pos_url = format!(
            "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNInverstPosition?FCODE={code}&deviceid=agy2&plat=Android&product=EFund&version=6.5.5"
        );
        if let Ok(resp) = agent.get(&pos_url).call() {
            if let Ok(v) = resp.into_json::<Value>() {
                if let Some(stocks) = v["Datas"]["fundStocks"].as_array() {
                    let list: Vec<(String, String, f64)> = stocks
                        .iter()
                        .take(10)
                        .filter_map(|s| {
                            let sc = s["GPDM"].as_str()?.trim().to_string();
                            let sn = s["GPJC"].as_str()?.trim().to_string();
                            let wp = parse_f64_field(&s["JZBL"]).unwrap_or(0.0);
                            if sc.is_empty() || sn.is_empty() {
                                None
                            } else {
                                Some((sc, sn, wp))
                            }
                        })
                        .collect();
                    if !list.is_empty() {
                        out.insert(code.clone(), list);
                    }
                }
            }
        }
    }
    out
}

fn non_empty_str(v: &Value) -> Option<String> {
    v.as_str()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty() && s != "--")
}

fn parse_f64_field(v: &Value) -> Option<f64> {
    if let Some(n) = v.as_f64() {
        return if n.is_finite() { Some(n) } else { None };
    }
    if let Some(s) = v.as_str() {
        let t = s.trim().trim_end_matches('%');
        if t.is_empty() || t == "--" {
            return None;
        }
        return t.parse::<f64>().ok().filter(|n| n.is_finite());
    }
    None
}
