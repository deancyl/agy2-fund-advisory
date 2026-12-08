use chrono::{Datelike, Duration as ChronoDuration, NaiveDate, Timelike, Utc, Weekday};
use serde_json::json;
use std::collections::HashSet;
use std::path::Path;

/// 内置 2025-2027 中国 A 股主要法定节假日休市兜底表（仅当 bundle_meta.json 缺省或超界时生效）
const BUILTIN_CN_HOLIDAYS: &[&str] = &[
    // 2025
    "2025-01-01",
    "2025-01-28", "2025-01-29", "2025-01-30", "2025-01-31", "2025-02-03", "2025-02-04",
    "2025-04-04",
    "2025-05-01", "2025-05-02", "2025-05-05",
    "2025-06-02",
    "2025-10-01", "2025-10-02", "2025-10-03", "2025-10-06", "2025-10-07", "2025-10-08",
    // 2026
    "2026-01-01", "2026-01-02",
    "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20", "2026-02-23",
    "2026-04-06",
    "2026-05-01", "2026-05-04", "2026-05-05",
    "2026-06-19",
    "2026-09-25",
    "2026-10-01", "2026-10-02", "2026-10-05", "2026-10-06", "2026-10-07",
    // 2027
    "2027-01-01",
    "2027-02-05", "2027-02-08", "2027-02-09", "2027-02-10", "2027-02-11", "2027-02-12",
    "2027-04-05",
    "2027-05-03", "2027-05-04", "2027-05-05",
    "2027-06-09",
    "2027-09-15",
    "2027-10-01", "2027-10-04", "2027-10-05", "2027-10-06", "2027-10-07",
];

#[derive(Debug, Clone)]
pub struct TradeCalendar {
    trade_days: HashSet<String>,
    min_date: Option<String>,
    max_date: Option<String>,
    sorted_days: Vec<String>,
}

impl TradeCalendar {
    pub fn from_dates(raw: &[String]) -> Self {
        let mut set = HashSet::new();
        let mut sorted: Vec<String> = Vec::new();
        for s in raw {
            let digits: String = s.chars().filter(|c| c.is_ascii_digit()).collect();
            if digits.len() >= 8 {
                let iso = format!("{}-{}-{}", &digits[0..4], &digits[4..6], &digits[6..8]);
                if set.insert(iso.clone()) {
                    sorted.push(iso);
                }
            }
        }
        sorted.sort();
        let min_date = sorted.first().cloned();
        let max_date = sorted.last().cloned();
        Self {
            trade_days: set,
            min_date,
            max_date,
            sorted_days: sorted,
        }
    }

    pub fn is_trade_day(&self, ymd: &str) -> bool {
        let clean = ymd.trim();
        let iso = if clean.len() == 8 && clean.chars().all(|c| c.is_ascii_digit()) {
            format!("{}-{}-{}", &clean[0..4], &clean[4..6], &clean[6..8])
        } else {
            clean.chars().take(10).collect::<String>()
        };

        if let (Some(ref mn), Some(ref mx)) = (&self.min_date, &self.max_date) {
            if iso.as_str() >= mn.as_str() && iso.as_str() <= mx.as_str() {
                return self.trade_days.contains(&iso);
            }
        }

        // 超出 bundle 日期范围时，走法定节假日兜底 + 周一至周五规则
        if BUILTIN_CN_HOLIDAYS.contains(&iso.as_str()) {
            return false;
        }
        if let Ok(d) = NaiveDate::parse_from_str(&iso, "%Y-%m-%d") {
            return !matches!(d.weekday(), Weekday::Sat | Weekday::Sun);
        }
        false
    }

    /// 返回截至 `now_ymd`（结合是否已过 15:00 收盘）的最近一个已收盘交易日 YYYY-MM-DD
    pub fn latest_completed_trade_date(&self, now_ymd: &str, after_close: bool) -> String {
        let clean = now_ymd.trim();
        let iso = if clean.len() == 8 && clean.chars().all(|c| c.is_ascii_digit()) {
            format!("{}-{}-{}", &clean[0..4], &clean[4..6], &clean[6..8])
        } else {
            clean.chars().take(10).collect::<String>()
        };
        if after_close && self.is_trade_day(&iso) {
            return iso;
        }
        if let Ok(base) = NaiveDate::parse_from_str(&iso, "%Y-%m-%d") {
            for back in 1..=30 {
                let d = base - ChronoDuration::days(back);
                let cand = d.format("%Y-%m-%d").to_string();
                if self.is_trade_day(&cand) {
                    return cand;
                }
            }
        }
        self.max_date.clone().unwrap_or(iso)
    }

    /// 按北京时间（UTC+8）计算当前最近已收盘交易日（15:00 及之后视作当日已收盘）
    pub fn current_cn_completed_trade_date(&self) -> String {
        let bj_now = Utc::now() + ChronoDuration::hours(8);
        let bj_ymd = bj_now.format("%Y-%m-%d").to_string();
        let after_close = bj_now.hour() >= 15;
        self.latest_completed_trade_date(&bj_ymd, after_close)
    }

    /// 原子落盘 `<app_data_dir>/briefings/trade_calendar.json` 供 Android Kotlin 闹钟/Worker 读取
    pub fn persist_to_data_dir(&self, data_dir: &Path) {
        let dir = data_dir.join("briefings");
        if std::fs::create_dir_all(&dir).is_err() {
            return;
        }
        let payload = json!({
            "schema_version": "1.0",
            "trade_days": self.sorted_days,
            "builtin_holidays": BUILTIN_CN_HOLIDAYS,
        });
        let target = dir.join("trade_calendar.json");
        let tmp = dir.join("trade_calendar.json.tmp");
        if let Ok(txt) = serde_json::to_string(&payload) {
            if std::fs::write(&tmp, txt).is_ok() {
                let _ = std::fs::rename(&tmp, &target);
            }
        }
    }
}
