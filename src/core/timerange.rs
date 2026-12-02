//! 时间窗口与周末判定 —— 纯函数, 零网络依赖。

use chrono::{Datelike, Duration, NaiveDate};
use regex::Regex;
use std::collections::{BTreeMap, HashSet};
use std::sync::OnceLock;

fn date_re_full() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})").unwrap())
}

fn date_re_short() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^(\d{1,2})[-/月](\d{1,2})$").unwrap())
}

/// 把各种日期串解析成 NaiveDate。失败返回 None。
pub fn parse_date(text: &str, default_year: Option<i32>) -> Option<NaiveDate> {
    let s = text.trim();
    if s.is_empty() {
        return None;
    }
    if let Some(c) = date_re_full().captures(s) {
        let y: i32 = c[1].parse().ok()?;
        let m: u32 = c[2].parse().ok()?;
        let d: u32 = c[3].parse().ok()?;
        return NaiveDate::from_ymd_opt(y, m, d);
    }
    if let Some(yr) = default_year {
        if let Some(c) = date_re_short().captures(s) {
            let m: u32 = c[1].parse().ok()?;
            let d: u32 = c[2].parse().ok()?;
            return NaiveDate::from_ymd_opt(yr, m, d);
        }
    }
    None
}

/// 日期串里是否写明了四位年份（决定能不能做跨年补年）。
pub fn has_explicit_year(text: &str) -> bool {
    !text.is_empty() && date_re_full().is_match(text)
}

pub fn is_weekend(d: NaiveDate) -> bool {
    d.weekday().num_days_from_monday() >= 5
}

/// 返回 d 所属那个周末的周六。周日归到前一天的周六；工作日返回 None。
pub fn saturday_of(d: NaiveDate) -> Option<NaiveDate> {
    match d.weekday().num_days_from_monday() {
        5 => Some(d),
        6 => Some(d - Duration::days(1)),
        _ => None,
    }
}

/// 返回窗口内所有周末分组: [(sat_date, [属于该周末且在窗口内的日期])]。
pub fn weekend_groups(today: NaiveDate, window_days: i64) -> Vec<(NaiveDate, Vec<NaiveDate>)> {
    let end = today + Duration::days(window_days);
    let mut groups: BTreeMap<NaiveDate, Vec<NaiveDate>> = BTreeMap::new();
    let mut d = today;
    while d <= end {
        if let Some(sat) = saturday_of(d) {
            let entry = groups.entry(sat).or_default();
            if !entry.contains(&d) {
                entry.push(d);
            }
        }
        d += Duration::days(1);
    }
    groups.into_iter().collect()
}

/// 活动落在哪些周末 —— 返回该周末的周六 NaiveDate 集合。
pub fn event_weekend_dates(
    ev_start: Option<NaiveDate>,
    ev_end: Option<NaiveDate>,
    today: NaiveDate,
    window_days: i64,
) -> HashSet<NaiveDate> {
    let mut hits = HashSet::new();
    let Some(s) = ev_start else {
        return hits;
    };
    let mut e = ev_end.unwrap_or(s);
    if e < s {
        e = s;
    }
    let end_of_window = today + Duration::days(window_days);
    let mut d = s.max(today);
    let last = e.min(end_of_window);
    while d <= last {
        if let Some(sat) = saturday_of(d) {
            hits.insert(sat);
        }
        d += Duration::days(1);
    }
    hits
}

pub fn is_expired(ev_end: Option<NaiveDate>, today: NaiveDate) -> bool {
    ev_end.map(|e| e < today).unwrap_or(false)
}

pub fn days_until(target: Option<NaiveDate>, today: NaiveDate) -> Option<i64> {
    target.map(|t| (t - today).num_days())
}

pub fn format_group_label(sat: NaiveDate, dates: &[NaiveDate]) -> String {
    if dates.is_empty() {
        return format!("{}/{}", sat.month(), sat.day());
    }
    let first = *dates.iter().min().unwrap();
    let last = *dates.iter().max().unwrap();
    if first == last {
        let wd = if first.weekday().num_days_from_monday() == 5 {
            "六"
        } else {
            "日"
        };
        return format!("{}/{}（{}）", first.month(), first.day(), wd);
    }
    format!(
        "{}/{}（六）– {}/{}（日）",
        first.month(),
        first.day(),
        last.month(),
        last.day()
    )
}
