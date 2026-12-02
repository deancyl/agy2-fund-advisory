use chrono::{DateTime, FixedOffset, TimeZone, Utc};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::time::Duration;

const NEWS_RELEASE_MIRRORS: &[(&str, &str)] = &[
    (
        "gh-proxy",
        "https://gh-proxy.com/https://github.com/deancyl/agy2-fund-advisory/releases/download/news-latest/global_news_latest.json",
    ),
    (
        "ghfast",
        "https://ghfast.top/https://github.com/deancyl/agy2-fund-advisory/releases/download/news-latest/global_news_latest.json",
    ),
    (
        "gh-proxy-org",
        "https://gh-proxy.org/https://github.com/deancyl/agy2-fund-advisory/releases/download/news-latest/global_news_latest.json",
    ),
    (
        "github-direct",
        "https://github.com/deancyl/agy2-fund-advisory/releases/download/news-latest/global_news_latest.json",
    ),
];

/// 严格对齐 AGY2_FundAdvisory/data_loader.py 的 14 个真实赛道键
pub const SECTOR_KEYWORD_RULES: &[(&str, &[&str])] = &[
    ("dividend_low_vol", &["红利", "高股息", "分红", "股息率", "低波", "央企分红"]),
    ("csi_dividend", &["中证红利", "红利", "高股息", "分红", "股息率"]),
    ("csi_300", &["沪深300", "核心资产", "蓝筹", "大盘蓝筹"]),
    ("csi_500", &["中证500", "中盘"]),
    ("csi_1000", &["中证1000", "小盘股", "微盘股", "专精特新"]),
    ("star_50", &["科创50", "科创板", "硬科技"]),
    ("semiconductor", &["半导体", "芯片", "集成电路", "光刻机", "晶圆", "算力", "GPU", "AI芯片", "先进封装"]),
    ("pharma_health", &["医药", "医疗", "生物医药", "创新药", "医疗器械", "医保", "集采", "CXO"]),
    ("consumer_liquor", &["白酒", "消费", "茅台", "五粮液", "食品饮料", "内需", "促消费"]),
    ("banking_dividend", &["银行", "净息差", "国有大行", "特别国债", "存贷款"]),
    ("domestic_gold", &["黄金", "金价", "伦敦金", "黄金ETF", "央行购金", "避险"]),
    ("us_sp500_nasdaq", &["美股", "标普", "纳斯达克", "英伟达", "苹果", "非农", "CPI"]),
    ("hstech", &["恒生科技", "港股", "腾讯", "阿里", "美团", "互联网平台", "南向资金"]),
    ("pure_bond", &["纯债", "债券", "利率债", "信用债", "收益率曲线", "长债", "超长债"]),
];

pub const MACRO_KEYWORDS: &[&str] = &[
    "央行", "货币政策", "逆回购", "MLF", "LPR", "降准", "降息", "社融", "M2", "国债",
    "财政", "汇率", "人民币", "美联储", "鲍威尔", "流动性", "资金面",
];

pub const MARKET_KEYWORDS: &[&str] = &[
    "A股", "沪指", "深成指", "创业板", "科创50", "沪深300", "中证500", "中证1000",
    "两市成交", "北向资金", "证监会", "股票ETF",
];

pub const NEWS_BLACKLIST: &[&str] = &[
    "无人机", "拦截", "联军", "导弹", "武装", "袭击", "交火", "赛事", "娱乐",
];

pub const MICRO_NOISE_PATTERNS: &[&str] = &[
    "减持", "增持", "大宗交易", "问询函", "监管函", "龙虎榜", "停牌", "复牌",
    "早报", "午评", "晚评", "研报指出", "券商认为", "主力合约", "涨停", "跌停",
    "业绩快报", "股东拟", "回购股份", "质押", "解禁",
];

pub const AUTHORITY_KEYWORDS: &[&str] = &[
    "央行", "中国人民银行", "证监会", "财政部", "统计局", "发改委", "国务院", "外管局",
    "美联储", "鲍威尔", "FOMC", "欧洲央行", "香港金管局", "财政政策", "货币政策",
];

const NOTICE_EXCLUDE: &[&str] = &[
    "招募说明书", "产品资料概要", "系统维护", "网上交易", "季报", "年报", "年度报告",
    "中期报告", "销售机构", "代销", "费率优惠", "风险提示性公告", "基金合同", "托管协议",
];

const NOTICE_RULES: &[(&str, &str, &[&str])] = &[
    ("limit_purchase", "申购限额变动", &["暂停申购", "暂停大额", "限制申购", "大额申购", "恢复申购", "恢复大额", "限额"]),
    ("dividend", "基金分红公告", &["分红", "收益分配", "派息"]),
    ("manager_change", "基金经理变更", &["基金经理变更", "增聘基金经理", "解聘基金经理", "离任", "新任基金经理"]),
    ("liquidation_risk", "清盘/转型预警", &["清算", "清盘", "基金份额持有人大会", "资产净值低于", "终止合同", "转型"]),
];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct NewsEntry {
    pub title: String,
    pub time: String,
    pub datetime: String,
    pub source: String,
    pub source_tier: String,
    pub is_important: bool,
    pub tags: Vec<String>,
    pub matched_sectors: Vec<String>,
    #[serde(default)]
    pub url: String,
    #[serde(default)]
    pub region_group: String,
    #[serde(default)]
    pub sub_category: String,
    #[serde(default)]
    pub lang: String,
}

const DOMESTIC_HINT_KW: &[&str] = &[
    "中国人民银行", "央行", "证监会", "财政部", "统计局", "发改委", "国务院", "外管局",
    "A股", "沪指", "深成指", "创业板", "科创50", "科创板", "沪深300", "中证", "北向资金",
    "逆回购", "MLF", "LPR", "社融", "降准", "中国PMI", "中国CPI", "公募基金",
];

const OVERSEAS_HINT_KW: &[&str] = &[
    "美联储", "鲍威尔", "FOMC", "美股", "纳斯达克", "纳指", "标普", "道琼斯", "美国", "特朗普", "白宫",
    "英伟达", "苹果", "微软", "特斯拉", "欧洲央行", "欧元区", "日本央行", "日元", "英国央行",
    "港股", "恒生", "香港金管局", "伦敦金", "COMEX", "布伦特", "WTI", "中东", "俄乌", "关税",
];

const OVERSEAS_CB_KW: &[&str] = &[
    "美联储", "FOMC", "鲍威尔", "欧洲央行", "日本央行", "英国央行", "香港金管局", "联邦基金利率",
];

pub fn sub_category_label(sub: &str) -> &'static str {
    match sub {
        "domestic_fund_notice" => "境内 · 持仓官方公告",
        "domestic_policy_macro" => "境内 · 宏观与政策",
        "domestic_market_sector" => "境内 · A股与赛道",
        "overseas_central_bank" => "境外 · 海外央行与官宣",
        "overseas_macro_data" => "境外 · 宏观预期差",
        "overseas_market_zh" => "境外 · 中文市场要闻",
        "overseas_market_en" => "境外 · 英文一手快讯",
        _ => "市场要闻",
    }
}

pub fn classify_region_and_lang(
    title: &str,
    source: &str,
    tags: &[String],
    sectors: &[String],
    explicit_region: &str,
    explicit_sub: &str,
    explicit_lang: &str,
) -> (String, String, String, String) {
    let src = source.trim().to_ascii_lowercase();
    let lang = if explicit_lang == "zh" || explicit_lang == "en" {
        explicit_lang.to_string()
    } else if matches!(src.as_str(), "global_fed" | "global_ecb" | "global_cnbc") {
        "en".to_string()
    } else {
        let stripped = if let Some(idx) = title.find('】') {
            &title[idx + '】'.len_utf8()..]
        } else {
            title
        };
        let latin = stripped.chars().filter(|c| c.is_ascii_alphabetic()).count();
        let cjk = stripped.chars().filter(|c| ('\u{4e00}'..='\u{9fff}').contains(c)).count();
        if latin >= 16 && latin > cjk * 2 {
            "en".to_string()
        } else {
            "zh".to_string()
        }
    };

    let region = if matches!(
        src.as_str(),
        "global_fed" | "global_ecb" | "global_hkma" | "global_cnbc" | "em_focus_105" | "em_focus_106"
    ) {
        "overseas".to_string()
    } else if lang == "en" {
        "overseas".to_string()
    } else {
        let mut dom_hits = DOMESTIC_HINT_KW.iter().filter(|k| title.contains(**k)).count();
        let mut ovs_hits = OVERSEAS_HINT_KW.iter().filter(|k| title.contains(**k)).count();
        if sectors.iter().any(|s| s == "us_sp500_nasdaq" || s == "hstech") {
            ovs_hits += 1;
        }
        if sectors.iter().any(|s| matches!(s.as_str(), "csi_300" | "csi_500" | "csi_1000" | "star_50" | "dividend_low_vol" | "csi_dividend")) {
            dom_hits += 1;
        }
        if dom_hits > ovs_hits {
            "domestic".to_string()
        } else if ovs_hits > dom_hits {
            "overseas".to_string()
        } else if explicit_region == "domestic" || explicit_region == "overseas" {
            explicit_region.to_string()
        } else if src.starts_with("wscn") || src.starts_with("global_") {
            "overseas".to_string()
        } else {
            "domestic".to_string()
        }
    };

    let sub = if region == "domestic" {
        if src == "em_f10_notice" || explicit_sub == "domestic_fund_notice" {
            "domestic_fund_notice".to_string()
        } else {
            let is_pol = tags.iter().any(|t| t == "宏观流动性")
                || ["央行", "证监会", "财政部", "统计局", "发改委", "国务院", "逆回购", "LPR", "MLF", "降准", "降息", "社融", "PMI", "CPI", "国债"]
                    .iter()
                    .any(|k| title.contains(*k));
            if is_pol {
                "domestic_policy_macro".to_string()
            } else {
                "domestic_market_sector".to_string()
            }
        }
    } else if matches!(src.as_str(), "global_fed" | "global_ecb" | "global_hkma")
        || OVERSEAS_CB_KW.iter().any(|k| title.contains(*k))
    {
        "overseas_central_bank".to_string()
    } else if lang == "en" {
        "overseas_market_en".to_string()
    } else if explicit_sub.starts_with("overseas_") {
        explicit_sub.to_string()
    } else if ["CPI", "PCE", "非农", "PMI", "GDP", "失业率", "初请", "零售销售", "通胀"]
        .iter()
        .any(|k| title.contains(*k))
    {
        "overseas_macro_data".to_string()
    } else {
        "overseas_market_zh".to_string()
    };

    let sub_lbl = sub_category_label(&sub).to_string();
    (region, sub, sub_lbl, lang)
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HoldingNotice {
    pub fund_code: String,
    pub fund_name: String,
    pub notice_type: String,
    pub notice_label: String,
    pub title: String,
    pub date: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OvernightItem {
    pub label: String,
    pub price: Option<f64>,
    pub chg_pct: Option<f64>,
    pub is_live: bool,
    pub source: String,
}

fn make_agent(timeout_ms: u64) -> ureq::Agent {
    ureq::AgentBuilder::new()
        .timeout_connect(Duration::from_millis(timeout_ms.min(2500)))
        .timeout(Duration::from_millis(timeout_ms))
        .user_agent("Mozilla/5.0 (Linux; Android 14) AGY2-FundAdvisory/2.8.3")
        .build()
}

pub fn tag_news_text(text: &str) -> (Vec<String>, Vec<String>) {
    let mut tags = Vec::new();
    let mut sectors = Vec::new();
    if MACRO_KEYWORDS.iter().any(|k| text.contains(k)) {
        tags.push("宏观流动性".to_string());
    }
    if MARKET_KEYWORDS.iter().any(|k| text.contains(k)) {
        tags.push("A股大盘".to_string());
    }
    for &(sec_id, kws) in SECTOR_KEYWORD_RULES {
        if kws.iter().any(|kw| text.contains(kw)) {
            sectors.push(sec_id.to_string());
            if !tags.iter().any(|t| t == "赛道催化") {
                tags.push("赛道催化".to_string());
            }
        }
    }
    if tags.is_empty() {
        tags.push("市场快讯".to_string());
    }
    (tags, sectors)
}

pub fn classify_fund_notice(title: &str) -> Option<(&'static str, &'static str)> {
    let t = title.trim();
    if t.is_empty() {
        return None;
    }
    let has_high = NOTICE_RULES
        .iter()
        .any(|(_, _, kws)| kws.iter().any(|kw| t.contains(kw)));
    if !has_high && NOTICE_EXCLUDE.iter().any(|ex| t.contains(ex)) {
        return None;
    }
    for &(ntype, label, kws) in NOTICE_RULES {
        if kws.iter().any(|kw| t.contains(kw)) {
            return Some((ntype, label));
        }
    }
    None
}

pub fn fetch_overnight_live_snapshot() -> HashMap<String, OvernightItem> {
    let mut out: HashMap<String, OvernightItem> = HashMap::new();
    for (k, lbl) in [
        ("us_nasdaq", "纳斯达克"),
        ("us_sp500", "标普500"),
        ("hk_hstech", "恒生科技"),
        ("fx_usdcnh", "离岸人民币"),
        ("gold_global", "国际金价"),
        ("gold_cn", "国内黄金ETF"),
    ] {
        out.insert(
            k.to_string(),
            OvernightItem {
                label: lbl.to_string(),
                price: None,
                chg_pct: None,
                is_live: false,
                source: "none".to_string(),
            },
        );
    }

    let agent = make_agent(3000);
    let url = "https://push2.eastmoney.com/api/qt/ulist.np/get?fltt=2&fields=f12,f14,f2,f3,f18&secids=100.NDX,100.SPX,124.HSTECH,133.USDCNH,101.GC00Y,1.518880";
    if let Ok(resp) = agent
        .get(url)
        .set("Referer", "https://quote.eastmoney.com/")
        .call()
    {
        if let Ok(v) = resp.into_json::<Value>() {
            if let Some(arr) = v["data"]["diff"].as_array() {
                for row in arr {
                    let f12 = row["f12"].as_str().unwrap_or("").trim().to_ascii_uppercase();
                    let key = match f12.as_str() {
                        "NDX" => "us_nasdaq",
                        "SPX" => "us_sp500",
                        "HSTECH" => "hk_hstech",
                        "USDCNH" => "fx_usdcnh",
                        "GC00Y" => "gold_global",
                        "518880" => "gold_cn",
                        _ => continue,
                    };
                    let price = row["f2"].as_f64();
                    let chg = row["f3"].as_f64();
                    if let (Some(p), Some(c)) = (price, chg) {
                        if (-30.0..=30.0).contains(&c) {
                            if let Some(entry) = out.get_mut(key) {
                                entry.price = Some(p);
                                entry.chg_pct = Some((c * 100.0).round() / 100.0);
                                entry.is_live = true;
                                entry.source = "eastmoney_push2".to_string();
                            }
                        }
                    }
                }
            }
        }
    }
    out
}

pub fn fetch_l1_holding_notices(
    holdings_meta: &[(String, String, f64)],
    cutoff_date: &str,
) -> Vec<HoldingNotice> {
    if holdings_meta.is_empty() {
        return Vec::new();
    }
    let mut sorted = holdings_meta.to_vec();
    sorted.sort_by(|a, b| b.2.partial_cmp(&a.2).unwrap_or(std::cmp::Ordering::Equal));
    let mut eligible: Vec<_> = sorted.iter().filter(|x| x.2 >= 200.0).take(8).cloned().collect();
    if eligible.is_empty() {
        eligible = sorted.into_iter().take(4).collect();
    }
    let agent = make_agent(2500);
    let mut out = Vec::new();
    for (code, name, _) in eligible {
        let url = format!(
            "https://api.fund.eastmoney.com/f10/JJGG?fundcode={code}&pageIndex=1&pageSize=6&type=0"
        );
        let referer = format!("https://fundf10.eastmoney.com/jjgg_{code}.html");
        if let Ok(resp) = agent.get(&url).set("Referer", &referer).call() {
            if let Ok(v) = resp.into_json::<Value>() {
                if let Some(arr) = v["Data"].as_array() {
                    let mut per_fund = 0usize;
                    for row in arr {
                        let pub_d: String = row["PUBLISHDATE"]
                            .as_str()
                            .unwrap_or("")
                            .chars()
                            .take(10)
                            .collect();
                        if pub_d.len() < 10 || pub_d.as_str() < cutoff_date {
                            continue;
                        }
                        let title = row["TITLE"].as_str().unwrap_or("").trim();
                        if let Some((ntype, nlabel)) = classify_fund_notice(title) {
                            out.push(HoldingNotice {
                                fund_code: code.clone(),
                                fund_name: name.clone(),
                                notice_type: ntype.to_string(),
                                notice_label: nlabel.to_string(),
                                title: title.chars().take(110).collect(),
                                date: pub_d,
                            });
                            per_fund += 1;
                            if per_fund >= 2 {
                                break;
                            }
                        }
                    }
                }
            }
        }
        if out.len() >= 6 {
            break;
        }
    }
    out
}

pub fn fetch_em_kuaixun_col(col_id: &str, page: usize) -> Vec<NewsEntry> {
    let agent = make_agent(2500);
    let url = format!(
        "https://newsapi.eastmoney.com/kuaixun/v1/getlist_{col_id}_ajaxResult_50_{page}_.html"
    );
    let resp = match agent
        .get(&url)
        .set("Referer", "https://kuaixun.eastmoney.com/")
        .call()
    {
        Ok(r) => r,
        Err(_) => return Vec::new(),
    };
    let txt = match resp.into_string() {
        Ok(s) => s,
        Err(_) => return Vec::new(),
    };
    let (Some(s_idx), Some(e_idx)) = (txt.find('{'), txt.rfind('}')) else {
        return Vec::new();
    };
    if e_idx <= s_idx {
        return Vec::new();
    }
    let val: Value = match serde_json::from_str(&txt[s_idx..=e_idx]) {
        Ok(v) => v,
        Err(_) => return Vec::new(),
    };
    let is_focus = matches!(col_id, "101" | "105" | "106");
    let mut out = Vec::new();
    if let Some(arr) = val["LivesList"].as_array() {
        for it in arr {
            let title = it["title"].as_str().unwrap_or("").trim();
            if title.is_empty() {
                continue;
            }
            let digest = it["digest"].as_str().unwrap_or(title).trim();
            let tm = it["showtime"].as_str().unwrap_or("").trim().to_string();
            let (tags, sectors) = tag_news_text(&format!("{title} {digest}"));
            let time_part = if tm.len() >= 8 {
                tm[tm.len() - 8..].to_string()
            } else {
                tm.clone()
            };
            out.push(NewsEntry {
                title: title.chars().take(140).collect(),
                time: time_part,
                datetime: tm,
                source: if is_focus {
                    format!("em_focus_{col_id}")
                } else {
                    format!("em_live_{col_id}")
                },
                source_tier: if is_focus {
                    "L2_red_headline".to_string()
                } else {
                    "L4_live_flash".to_string()
                },
                is_important: is_focus,
                tags,
                matched_sectors: sectors,
                url: it["url_w"].as_str().unwrap_or("").to_string(),
                region_group: if matches!(col_id, "105" | "106") { "overseas".to_string() } else { String::new() },
                sub_category: String::new(),
                lang: "zh".to_string(),
            });
        }
    }
    out
}

pub fn fetch_wscn_red_lives() -> Vec<NewsEntry> {
    let agent = make_agent(2500);
    let url = "https://api-one-wscn.awtmt.com/apiv1/content/lives?channel=global-channel&client=pc&limit=40";
    let resp = match agent.get(url).set("Referer", "https://wallstreetcn.com/").call() {
        Ok(r) => r,
        Err(_) => return Vec::new(),
    };
    let val: Value = match resp.into_json() {
        Ok(v) => v,
        Err(_) => return Vec::new(),
    };
    let cst = FixedOffset::east_opt(8 * 3600).unwrap();
    let mut out = Vec::new();
    if let Some(arr) = val["data"]["items"].as_array() {
        for it in arr {
            if it["score"].as_i64().unwrap_or(0) < 2 {
                continue;
            }
            let raw_t = it["title"]
                .as_str()
                .filter(|s| !s.trim().is_empty())
                .or_else(|| it["content_text"].as_str())
                .unwrap_or("")
                .trim();
            if raw_t.is_empty() {
                continue;
            }
            let ts = it["display_time"].as_i64().unwrap_or(0);
            let dt = if ts > 0 {
                cst.timestamp_opt(ts, 0)
                    .single()
                    .unwrap_or_else(|| Utc::now().with_timezone(&cst))
            } else {
                Utc::now().with_timezone(&cst)
            };
            let (tags, sectors) = tag_news_text(raw_t);
            out.push(NewsEntry {
                title: raw_t.chars().take(140).collect(),
                time: dt.format("%H:%M:%S").to_string(),
                datetime: dt.format("%Y-%m-%d %H:%M:%S").to_string(),
                source: "wscn_red".to_string(),
                source_tier: "L2_red_headline".to_string(),
                is_important: true,
                tags,
                matched_sectors: sectors,
                url: it["uri"].as_str().unwrap_or("").to_string(),
                region_group: String::new(),
                sub_category: String::new(),
                lang: "zh".to_string(),
            });
        }
    }
    out
}

pub fn fetch_wscn_macro_surprises() -> Vec<Value> {
    let now_ts = Utc::now().timestamp();
    let url = format!(
        "https://api-one-wscn.awtmt.com/apiv1/finance/macrodatas?start={}&end={}",
        now_ts - 30 * 3600,
        now_ts + 3600
    );
    let agent = make_agent(2500);
    let resp = match agent.get(&url).set("Referer", "https://wallstreetcn.com/").call() {
        Ok(r) => r,
        Err(_) => return Vec::new(),
    };
    let val: Value = match resp.into_json() {
        Ok(v) => v,
        Err(_) => return Vec::new(),
    };
    let cst = FixedOffset::east_opt(8 * 3600).unwrap();
    let major: HashSet<&str> = ["美国", "中国", "欧元区", "日本", "英国", "德国", "香港", "中国香港"]
        .into_iter()
        .collect();
    let mut seen = HashSet::new();
    let mut out = Vec::new();
    if let Some(arr) = val["data"]["items"].as_array() {
        for it in arr {
            let imp = it["importance"].as_i64().unwrap_or(0);
            let country = it["country"].as_str().unwrap_or("").trim();
            let actual = it["actual"].as_str().unwrap_or("").trim();
            let forecast = it["forecast"].as_str().unwrap_or("").trim();
            let title = it["title"].as_str().unwrap_or("").trim();
            if imp < 2 || actual.is_empty() || actual == "--" || actual == "-" || title.is_empty() {
                continue;
            }
            if !country.is_empty() && !major.contains(country) && imp < 3 {
                continue;
            }
            let dk = format!("{country}:{title}");
            if !seen.insert(dk) {
                continue;
            }
            let a_num = actual.replace('%', "").parse::<f64>().ok();
            let f_num = forecast.replace('%', "").parse::<f64>().ok();
            let surprise_dir = match (a_num, f_num) {
                (Some(a), Some(f)) => {
                    let tol = (f.abs() * 0.03).max(0.05);
                    if a - f > tol {
                        "above"
                    } else if a - f < -tol {
                        "below"
                    } else {
                        "in_line"
                    }
                }
                _ => {
                    if forecast.is_empty() || forecast == "--" {
                        "published"
                    } else {
                        "in_line"
                    }
                }
            };
            let unit = it["unit"].as_str().unwrap_or("").trim();
            let pub_ts = it["public_date"].as_i64().unwrap_or(now_ts);
            let dt = cst
                .timestamp_opt(pub_ts, 0)
                .single()
                .unwrap_or_else(|| Utc::now().with_timezone(&cst));
            let fmt_v = |s: &str| -> String {
                if s.is_empty() {
                    "--".to_string()
                } else if !unit.is_empty() && !s.contains(unit) {
                    format!("{s}{unit}")
                } else {
                    s.to_string()
                }
            };
            out.push(json!({
                "region": if country.is_empty() { "全球" } else { country },
                "region_group": if country == "中国" || country == "中国大陆" { "domestic" } else { "overseas" },
                "indicator": title.chars().take(60).collect::<String>(),
                "importance": imp,
                "actual": fmt_v(actual),
                "forecast": fmt_v(forecast),
                "surprise_dir": surprise_dir,
                "released_at": dt.format("%Y-%m-%d %H:%M:%S").to_string(),
            }));
            if out.len() >= 8 {
                break;
            }
        }
    }
    out
}

pub fn is_track_b_fresh(payload: &Value, now_utc: DateTime<Utc>) -> bool {
    let gen_s = payload["generated_at_utc"].as_str().unwrap_or("").trim();
    if gen_s.len() < 19 {
        return false;
    }
    let parsed = DateTime::parse_from_rfc3339(gen_s)
        .map(|d| d.with_timezone(&Utc))
        .or_else(|_| {
            chrono::NaiveDateTime::parse_from_str(&gen_s[..19], "%Y-%m-%dT%H:%M:%S")
                .map(|ndt| Utc.from_utc_datetime(&ndt))
        });
    let Ok(gen_dt) = parsed else {
        return false;
    };
    let ttl = payload["freshness_ttl_sec"]
        .as_i64()
        .unwrap_or(21600)
        .clamp(3600, 43200);
    let age = (now_utc - gen_dt).num_seconds();
    (-600..=ttl).contains(&age)
}

pub fn fetch_track_b_global_intel(enabled: bool) -> (Option<Value>, Option<String>) {
    if !enabled {
        return (None, Some("global_intel_disabled_by_user".to_string()));
    }
    let agent = make_agent(2500);
    let now_utc = Utc::now();
    let mut last_err = "all_mirrors_failed".to_string();
    for &(name, url) in NEWS_RELEASE_MIRRORS {
        match agent.get(url).call() {
            Ok(resp) => match resp.into_json::<Value>() {
                Ok(v) if v.get("global_headlines").is_some() => {
                    if !is_track_b_fresh(&v, now_utc) {
                        return (None, Some("track_b_stale_over_6h".to_string()));
                    }
                    return (Some(v), None);
                }
                _ => {
                    last_err = format!("{name}:invalid_schema");
                }
            },
            Err(_) => {
                last_err = format!("{name}:unreachable");
            }
        }
    }
    (None, Some(format!("track_b_unavailable:{last_err}")))
}
