//! 数据模型 —— 所有源最终收敛到这里, 下游只认 Event。

use md5::{Digest, Md5};
use regex::Regex;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::sync::{Arc, OnceLock, RwLock};

use crate::core::config::{get_city_preset, normalize_city_name};

pub const PRICE_TIERS: &[&str] = &["free", "under100", "mid", "high", "unknown"];

pub fn price_tier_label(tier: &str) -> &'static str {
    match tier {
        "free" => "免费",
        "under100" => "¥100 以下",
        "mid" => "¥100-300",
        "high" => "¥300 以上",
        "unknown" => "价格待核实",
        _ => "",
    }
}

pub struct CityNormState {
    pub city: String,
    city_prefix_re: Regex,
    noise_tags_re: Regex,
    suffix_city_re: Regex,
    venue_aliases: Vec<(Regex, String)>,
}

fn compile_city_state(city_name: &str, explicit_aliases: Option<&[(String, String)]>) -> CityNormState {
    let c = normalize_city_name(city_name);
    let esc = regex::escape(&c);
    let city_prefix_re = Regex::new(&format!(
        r"^(?:{esc}|{esc}市|北京|北京市)[·・\-—:：\s]*"
    ))
    .unwrap();
    let noise_tags_re = Regex::new(&format!(
        r"[【\[（(](?:{esc}|{esc}站|{esc}场|北京|北京站|北京场|大麦|大麦专享|秀动|猫眼|专题|品牌展会|早鸟|早鸟特惠|特展|常设展|巡展|预售|现场票|官方[预售]*)[】\]）)]"
    ))
    .unwrap();
    let suffix_city_re = Regex::new(&format!(
        r"[·・\-—\s]*(?:{esc}站|{esc}场|北京站|北京场)$"
    ))
    .unwrap();

    let raw_aliases: Vec<(String, String)> = if let Some(a) = explicit_aliases {
        a.to_vec()
    } else {
        get_city_preset(&c).venue_aliases
    };

    let venue_aliases = raw_aliases
        .into_iter()
        .filter_map(|(pat, repl)| Regex::new(&pat).ok().map(|r| (r, repl)))
        .collect();

    CityNormState {
        city: c,
        city_prefix_re,
        noise_tags_re,
        suffix_city_re,
        venue_aliases,
    }
}

fn city_norm_cache() -> &'static RwLock<HashMap<String, Arc<CityNormState>>> {
    static CACHE: OnceLock<RwLock<HashMap<String, Arc<CityNormState>>>> = OnceLock::new();
    CACHE.get_or_init(|| {
        let mut m = HashMap::new();
        m.insert("北京".to_string(), Arc::new(compile_city_state("北京", None)));
        RwLock::new(m)
    })
}

fn default_city_lock() -> &'static RwLock<String> {
    static DEF: OnceLock<RwLock<String>> = OnceLock::new();
    DEF.get_or_init(|| RwLock::new("北京".to_string()))
}

pub fn get_city_norm_state(city_name: &str) -> Arc<CityNormState> {
    let c = normalize_city_name(city_name);
    if let Ok(r) = city_norm_cache().read() {
        if let Some(st) = r.get(&c) {
            return st.clone();
        }
    }
    let st = Arc::new(compile_city_state(&c, None));
    if let Ok(mut w) = city_norm_cache().write() {
        return w.entry(c).or_insert_with(|| st.clone()).clone();
    }
    st
}

pub fn configure_city(city_name: &str) {
    let c = normalize_city_name(city_name);
    let _ = get_city_norm_state(&c);
    if let Ok(mut w) = default_city_lock().write() {
        *w = c;
    }
}

pub fn current_city() -> String {
    default_city_lock()
        .read()
        .map(|r| r.clone())
        .unwrap_or_else(|_| "北京".to_string())
}

fn strip_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r#"[\s·・\-—_/\\|:：,，.。!！?？()（）\[\]【】「」『』"'“”‘’]+"#).unwrap()
    })
}

fn venue_noise_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[（(][^）)]*[）)]").unwrap())
}

fn venue_punct_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[\s·・\-—_/\\|:：,，.。!！?？]").unwrap())
}

fn price_num_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\d+(?:\.\d+)?").unwrap())
}

fn price_non_money_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)满\s*\d+(?:\.\d+)?\s*减\s*\d+(?:\.\d+)?|立减\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*(?:日|天|人|场|次|期|届|折|岁|号|月|年|小时|h|份|张)").unwrap()
    })
}

fn price_currency_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)(?:[¥￥]|rmb)\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*元").unwrap())
}

fn district_prefix_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"^(?:东城|西城|朝阳|海淀|丰台|石景山|顺义|大兴|通州|昌平|怀柔|平谷|密云|延庆|门头沟|房山|黄浦|徐汇|长宁|静安|普陀|虹口|杨浦|闵行|宝山|嘉定|浦东新|松江|青浦|奉贤|金山|崇明|罗湖|福田|南山|龙岗|龙华|坪山|光明|盐田|大鹏新|天河|海珠|越秀|荔湾|白云|番禺|黄埔|花都|南沙|上城|下城|江干|拱墅|西湖|滨江|萧山|余杭|临平|钱塘|富阳|锦江|青羊|金牛|武侯|成华|龙泉驿|双流|郫都|天府新|高新)(?:区|新区)").unwrap()
    })
}

fn branch_hall_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(顺义馆|朝阳馆|通州馆|大兴馆|亦庄馆|新馆|老馆|东馆|西馆|南馆|北馆|主馆|分馆)").unwrap()
    })
}

fn institution_prefix_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"^(?:国家大剧院|北京保利剧院|保利剧院|天桥艺术中心|北京国际会议中心|国家会议中心|中国国家博物馆|故宫博物院|中国美术馆|首都博物馆|中国国际展览中心|首钢会展中心|首都国际会展中心|上海大剧院|上海文化广场|上海博物馆|中华艺术宫|浦东美术馆|西岸美术馆)[·・\-—:：\s]+",
        )
        .unwrap()
    })
}

fn paid_hint_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"购票|买票|订票|票价|预售|门票|元|￥|¥|收费|报名费").unwrap())
}

/// 等价 Python `(?<!\d)0+(\d+)`，避免把 2026 变成 226，只剥离 06 -> 6。
fn strip_leading_zeros(input: &str) -> String {
    let chars: Vec<char> = input.chars().collect();
    let mut out = String::with_capacity(input.len());
    let mut i = 0;
    while i < chars.len() {
        let prev_is_digit = i > 0 && chars[i - 1].is_ascii_digit();
        if !prev_is_digit && chars[i] == '0' {
            let mut j = i;
            while j < chars.len() && chars[j] == '0' {
                j += 1;
            }
            if j < chars.len() && chars[j].is_ascii_digit() {
                i = j;
                continue;
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

pub fn normalize_venue_for_city(venue: &str, city: &str) -> String {
    let raw = venue.trim();
    if raw.is_empty() {
        return String::new();
    }
    let st = get_city_norm_state(city);
    let s = st.city_prefix_re.replace(raw, "");
    let s = district_prefix_re().replace(&s, "");
    let s = venue_noise_re().replace_all(&s, "");
    let s = venue_punct_re().replace_all(&s, "").to_lowercase();
    let mut out = s;
    for (pat, repl) in &st.venue_aliases {
        out = pat.replace(&out, repl.as_str()).into_owned();
    }
    out
}

pub fn normalize_venue(venue: &str) -> String {
    normalize_venue_for_city(venue, &current_city())
}

pub fn venue_same_for_city(a: &str, b: &str, city: &str) -> bool {
    let na = normalize_venue_for_city(a, city);
    let nb = normalize_venue_for_city(b, city);
    if na.is_empty() || nb.is_empty() {
        return true;
    }
    let ba = branch_hall_re().find(&na).map(|m| m.as_str());
    let bb = branch_hall_re().find(&nb).map(|m| m.as_str());
    if let (Some(x), Some(y)) = (ba, bb) {
        if x != y {
            return false;
        }
    }
    if na.starts_with(&nb) || nb.starts_with(&na) {
        return true;
    }
    let min_chars = na.chars().count().min(nb.chars().count());
    min_chars >= 4 && (na.contains(&nb) || nb.contains(&na))
}

pub fn venue_same(a: &str, b: &str) -> bool {
    venue_same_for_city(a, b, &current_city())
}

pub fn price_anchor(price_text: &str) -> String {
    let cleaned = price_non_money_re().replace_all(price_text, " ");
    let mut nums: Vec<f64> = price_currency_re()
        .captures_iter(&cleaned)
        .filter_map(|cap| {
            cap.get(1)
                .or_else(|| cap.get(2))
                .and_then(|m| m.as_str().parse::<f64>().ok())
        })
        .collect();
    if nums.is_empty() {
        nums = price_num_re()
            .find_iter(&cleaned)
            .filter_map(|m| m.as_str().parse::<f64>().ok())
            .collect();
    }
    if nums.is_empty() {
        return String::new();
    }
    nums.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    format!("{:.2}", nums[0])
}

pub fn infer_is_free(price_text: &str, is_free: Option<bool>) -> Option<bool> {
    if is_free.is_some() {
        return is_free;
    }
    let s = price_text.trim();
    if s.is_empty() {
        return None;
    }
    if s.contains("免费") {
        return Some(true);
    }
    if paid_hint_re().is_match(s) {
        return Some(false);
    }
    None
}

pub fn price_tier(price_text: &str, is_free: Option<bool>) -> &'static str {
    if is_free == Some(true) {
        return "free";
    }
    let s = price_text.trim();
    if s.is_empty() {
        return "unknown";
    }
    if s.contains("免费") {
        return "free";
    }
    let anchor = price_anchor(s);
    if anchor.is_empty() {
        return "unknown";
    }
    let Ok(v) = anchor.parse::<f64>() else {
        return "unknown";
    };
    if v <= 0.0 {
        "free"
    } else if v < 100.0 {
        "under100"
    } else if v < 300.0 {
        "mid"
    } else {
        "high"
    }
}

pub fn normalize_name_for_city(name: &str, city: &str) -> String {
    let raw = name.trim();
    if raw.is_empty() {
        return String::new();
    }
    let st = get_city_norm_state(city);
    let s = st.noise_tags_re.replace_all(raw, "");
    let s = st.suffix_city_re.replace(&s, "");
    let s = st.city_prefix_re.replace(&s, "");
    let s = institution_prefix_re().replace(&s, "");
    let s = strip_re().replace_all(&s, "").to_lowercase();
    strip_leading_zeros(&s)
}

pub fn normalize_name(name: &str) -> String {
    normalize_name_for_city(name, &current_city())
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct EventExtra {
    #[serde(default)]
    pub db_id: Option<i64>,
    #[serde(default)]
    pub city: String,
    #[serde(default)]
    pub sources: Vec<String>,
    #[serde(default)]
    pub sources_csv: String,
    #[serde(default)]
    pub first_seen: String,
    #[serde(default)]
    pub last_seen: String,
    #[serde(default)]
    pub has_weekend: Option<bool>,
    #[serde(default)]
    pub venue_conflicts: Vec<String>,
    #[serde(default)]
    pub venue_conflict: String,
    #[serde(default)]
    pub short_title: String,
    #[serde(default)]
    pub vibe_tags: Vec<String>,
    #[serde(default)]
    pub ai_comment: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Event {
    pub name: String,
    pub start_date: String,
    pub end_date: String,
    pub venue: String,
    pub price_text: String,
    pub is_free: Option<bool>,
    pub category: String,
    pub url: String,
    pub source: String,
    pub deadline: String,
    pub has_goods: Option<bool>,
    pub note: String,
    pub district: String,
    pub cover_url: String,
    #[serde(default)]
    pub extra: EventExtra,
}

impl Default for Event {
    fn default() -> Self {
        Self {
            name: String::new(),
            start_date: String::new(),
            end_date: String::new(),
            venue: String::new(),
            price_text: String::new(),
            is_free: None,
            category: "A".to_string(),
            url: String::new(),
            source: String::new(),
            deadline: String::new(),
            has_goods: None,
            note: String::new(),
            district: String::new(),
            cover_url: String::new(),
            extra: EventExtra::default(),
        }
    }
}

impl Event {
    pub fn finalize(mut self) -> Self {
        self.name = self.name.trim().to_string();
        if self.end_date.is_empty() {
            self.end_date = self.start_date.clone();
        }
        self
    }

    pub fn name_norm_for_city(&self, city: &str) -> String {
        let eff = if !self.extra.city.is_empty() {
            self.extra.city.as_str()
        } else {
            city
        };
        normalize_name_for_city(&self.name, eff)
    }

    pub fn name_norm(&self) -> String {
        self.name_norm_for_city(&current_city())
    }

    fn venue_fp_key(venue: &str, city: &str) -> String {
        let nv = normalize_venue_for_city(venue, city);
        if let Some(m) = branch_hall_re().find(&nv) {
            let branch = m.as_str();
            let base: String = nv.replace(branch, "").chars().take(8).collect();
            return format!("{base}{branch}");
        }
        nv.chars().take(8).collect()
    }

    /// 变更指纹 —— 只放「实质」字段（不含 district/cover_url），保留分馆标识防止跨馆改址漏报。
    pub fn fingerprint_for_city(&self, city: &str) -> String {
        let eff = if !self.extra.city.is_empty() {
            self.extra.city.as_str()
        } else {
            city
        };
        let v_norm = Self::venue_fp_key(&self.venue, eff);
        let free_tag = match self.is_free {
            Some(true) => "1",
            Some(false) => "0",
            None => "",
        };
        let raw = format!(
            "{}|{}|{}|{}|{}|{}",
            self.name_norm_for_city(eff),
            self.start_date,
            self.end_date,
            price_anchor(&self.price_text),
            free_tag,
            v_norm
        );
        let mut hasher = Md5::new();
        hasher.update(raw.as_bytes());
        let res = hasher.finalize();
        let hex: String = res.iter().map(|b| format!("{b:02x}")).collect();
        hex.chars().take(16).collect()
    }

    pub fn fingerprint(&self) -> String {
        self.fingerprint_for_city(&current_city())
    }
}

pub fn tri_to_db(v: Option<bool>) -> Option<i64> {
    v.map(|b| if b { 1 } else { 0 })
}

pub fn tri_from_db(v: Option<i64>) -> Option<bool> {
    v.map(|n| n != 0)
}
