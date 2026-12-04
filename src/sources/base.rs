//! 源适配器基类与公共解析辅助。

use chrono::{Datelike, DateTime, Duration, Local, NaiveDate, TimeZone};
use regex::Regex;
use serde_json::Value;
use std::sync::OnceLock;

use crate::core::models::{infer_is_free, Event};
use crate::core::timerange::{has_explicit_year, parse_date};

fn state_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"__INITIAL_STATE__\s*=\s*").unwrap())
}

/// 从 CSDN SSR 页面抠 __INITIAL_STATE__ JSON（大括号配平）。
pub fn extract_initial_state(html: &str) -> Option<Value> {
    if html.is_empty() {
        return None;
    }
    let m = state_re().find(html)?;
    let search_from = m.end().saturating_sub(1);
    let rel_start = html[search_from..].find('{')?;
    let start = search_from + rel_start;

    let bytes = html.as_bytes();
    let mut depth = 0i32;
    let mut i = start;
    let mut in_str = false;
    let mut esc = false;

    while i < bytes.len() {
        let b = bytes[i];
        if in_str {
            if esc {
                esc = false;
            } else if b == b'\\' {
                esc = true;
            } else if b == b'"' {
                in_str = false;
            }
        } else if b == b'"' {
            in_str = true;
        } else if b == b'{' {
            depth += 1;
        } else if b == b'}' {
            depth -= 1;
            if depth == 0 {
                break;
            }
        }
        i += 1;
    }
    if depth != 0 || i >= bytes.len() {
        return None;
    }
    serde_json::from_str(&html[start..=i]).ok()
}

#[derive(Clone, Debug)]
pub struct SourceResult {
    pub name: String,
    pub ok: bool,
    pub count: usize,
    pub events: Vec<Event>,
    pub err: String,
    pub note: String,
    pub used_llm: bool,
    pub raw_bytes: usize,
}

impl SourceResult {
    pub fn ok(name: impl Into<String>, events: Vec<Event>, note: impl Into<String>, used_llm: bool, raw_bytes: usize) -> Self {
        let cnt = events.len();
        Self {
            name: name.into(),
            ok: true,
            count: cnt,
            events,
            err: String::new(),
            note: note.into(),
            used_llm,
            raw_bytes,
        }
    }

    pub fn err(name: impl Into<String>, err: impl Into<String>, used_llm: bool, raw_bytes: usize) -> Self {
        Self {
            name: name.into(),
            ok: false,
            count: 0,
            events: Vec::new(),
            err: err.into(),
            note: String::new(),
            used_llm,
            raw_bytes,
        }
    }
}

pub fn clean_http_url(raw: Option<&str>) -> String {
    let s = raw.unwrap_or("").trim();
    if s.is_empty() || s.chars().any(|c| matches!(c, '\r' | '\n' | '\0')) {
        return String::new();
    }
    let candidate = if let Some(rest) = s.strip_prefix("//") {
        format!("https://{rest}")
    } else {
        s.to_string()
    };
    let Ok(parsed) = url::Url::parse(&candidate) else {
        return String::new();
    };
    if !matches!(parsed.scheme(), "http" | "https") || parsed.host_str().is_none() {
        return String::new();
    }
    parsed.to_string()
}

pub fn clean_cover_url(raw: Option<&str>) -> String {
    clean_http_url(raw)
}

fn tri_val(v: Option<&Value>) -> Option<bool> {
    let val = v?;
    if val.is_null() {
        return None;
    }
    if let Some(b) = val.as_bool() {
        return Some(b);
    }
    if let Some(n) = val.as_i64() {
        return if n == 1 { Some(true) } else if n == 0 { Some(false) } else { None };
    }
    if let Some(s) = val.as_str() {
        let low = s.trim().to_lowercase();
        if matches!(low.as_str(), "true" | "1" | "yes" | "是" | "免费") {
            return Some(true);
        }
        if matches!(low.as_str(), "false" | "0" | "no" | "否" | "收费") {
            return Some(false);
        }
    }
    None
}

pub fn parse_flexible_value(val: Option<&Value>) -> Option<NaiveDate> {
    let v = val?;
    if v.is_null() {
        return None;
    }
    if let Some(num) = v.as_f64() {
        return parse_flexible_ts(num);
    }
    if let Some(s) = v.as_str() {
        return parse_flexible_str(s);
    }
    None
}

pub fn parse_flexible_ts(mut v: f64) -> Option<NaiveDate> {
    if v > 1e11 {
        v /= 1000.0;
    }
    let secs = v as i64;
    let dt: DateTime<Local> = Local.timestamp_opt(secs, 0).single()?;
    Some(dt.date_naive())
}

pub fn parse_flexible_str(raw: &str) -> Option<NaiveDate> {
    let s = raw.trim();
    if s.is_empty() {
        return None;
    }
    if let Ok(num) = s.parse::<f64>() {
        if num > 1e8 {
            return parse_flexible_ts(num);
        }
    }
    let today = Local::now().date_naive();
    let mut d = parse_date(s, Some(today.year()))?;
    if !has_explicit_year(s) && d < today - Duration::days(60) {
        if let Some(next_y) = NaiveDate::from_ymd_opt(d.year() + 1, d.month(), d.day()) {
            d = next_y;
        }
    }
    Some(d)
}

fn val_as_str(v: Option<&Value>) -> String {
    match v {
        Some(Value::String(s)) => s.trim().to_string(),
        Some(Value::Number(n)) => n.to_string(),
        _ => String::new(),
    }
}

fn trunc_note_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[（(][^）)]*截断[^）)]*[）)]|(?:\.{3,}|…+)$").unwrap())
}

fn non_event_noise_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"参观攻略|预约攻略|游玩攻略|打卡攻略|实拍攻略|购票攻略|参观指南|预约指南|签售券|加购券").unwrap()
    })
}

fn clean_event_name(raw: &str) -> String {
    let cleaned = trunc_note_re().replace_all(raw.trim(), "");
    cleaned.trim().to_string()
}

pub fn coerce_event(
    raw: &Value,
    source_name: &str,
    default_category: &str,
    fallback_url: &str,
) -> Option<Event> {
    let obj = raw.as_object()?;
    let name = clean_event_name(&val_as_str(obj.get("name")));
    if name.is_empty() || non_event_noise_re().is_match(&name) {
        return None;
    }
    let sd = parse_flexible_value(obj.get("start_date").or_else(|| obj.get("start_time")))?;
    let mut ed = parse_flexible_value(obj.get("end_date").or_else(|| obj.get("end_time"))).unwrap_or(sd);
    if ed < sd {
        ed = sd;
    }
    let raw_url = val_as_str(obj.get("url"));
    let url = {
        let u = clean_http_url(Some(&raw_url));
        if u.is_empty() {
            clean_http_url(Some(fallback_url))
        } else {
            u
        }
    };
    let mut cat = val_as_str(obj.get("category")).to_uppercase();
    if !matches!(cat.as_str(), "A" | "B" | "C") {
        cat = default_category.to_string();
    }
    let price_text = val_as_str(obj.get("price_text"));
    let is_free = infer_is_free(&price_text, tri_val(obj.get("is_free")));
    let cover_raw = val_as_str(obj.get("cover_url"));

    let raw_dl = val_as_str(obj.get("deadline"));
    let deadline = if raw_dl.is_empty() {
        String::new()
    } else if let Some(d) = parse_flexible_str(&raw_dl) {
        d.format("%Y-%m-%d").to_string()
    } else {
        raw_dl
    };

    Some(
        Event {
            name,
            start_date: sd.format("%Y-%m-%d").to_string(),
            end_date: ed.format("%Y-%m-%d").to_string(),
            venue: val_as_str(obj.get("venue")),
            price_text,
            is_free,
            category: cat,
            url,
            source: source_name.to_string(),
            deadline,
            has_goods: tri_val(obj.get("has_goods")),
            note: val_as_str(obj.get("note")),
            district: val_as_str(obj.get("district")),
            cover_url: clean_cover_url(Some(&cover_raw)),
            extra: Default::default(),
        }
        .finalize(),
    )
}
