//! JSON 源：大麦、B站会员购、CPP、国家会议中心、开源中国(+GOTC)、CSDN、CSDN首页日历。

use chrono::{Datelike, Duration, Local, NaiveDate, TimeZone};
use regex::Regex;
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::sync::OnceLock;

use crate::core::config::normalize_city_name;
use crate::core::fetch::{Fetcher, LogFn};
use crate::core::models::Event;
use crate::sources::base::{coerce_event, extract_initial_state, SourceResult};

fn find_list<'a>(obj: &'a Value, wanted_keys: &[&str], depth: usize) -> Option<&'a Vec<Value>> {
    if depth > 6 {
        return None;
    }
    match obj {
        Value::Array(arr) => {
            for item in arr {
                if let Some(map) = item.as_object() {
                    if wanted_keys.iter().any(|k| map.contains_key(*k)) {
                        return Some(arr);
                    }
                }
            }
            for item in arr {
                if let Some(found) = find_list(item, wanted_keys, depth + 1) {
                    return Some(found);
                }
            }
            None
        }
        Value::Object(map) => {
            for v in map.values() {
                if let Some(found) = find_list(v, wanted_keys, depth + 1) {
                    return Some(found);
                }
            }
            None
        }
        _ => None,
    }
}

fn first_val<'a>(obj: &'a serde_json::Map<String, Value>, names: &[&str]) -> Option<&'a Value> {
    for n in names {
        if let Some(v) = obj.get(*n) {
            if !v.is_null() {
                if let Some(s) = v.as_str() {
                    if s.is_empty() {
                        continue;
                    }
                }
                return Some(v);
            }
        }
    }
    None
}

fn first_str(obj: &serde_json::Map<String, Value>, names: &[&str]) -> String {
    first_val(obj, names)
        .map(|v| match v {
            Value::String(s) => s.trim().to_string(),
            Value::Number(n) => n.to_string(),
            _ => String::new(),
        })
        .unwrap_or_default()
}

fn cents_to_yuan(v: Option<&Value>) -> Option<f64> {
    let val = v?;
    let f = if let Some(n) = val.as_f64() {
        n
    } else if let Some(s) = val.as_str() {
        s.trim().parse::<f64>().ok()?
    } else {
        return None;
    };
    Some(if f.abs() >= 100.0 { f / 100.0 } else { f })
}

fn fmt_yuan(v: f64) -> String {
    if (v - v.round()).abs() < 1e-6 {
        format!("{}", v.round() as i64)
    } else {
        format!("{v:.2}")
    }
}

/// 大麦：走 mtop H5 网关（search.damai.cn 的 searchajax 被 x5sec 滑块挡住，走不通）。
///
/// 三个必须知道的点（2026-12 实测）：
/// 1. 握手：先发一次无 sign 请求，服务端下发 `_m_h5_tk=<token>_<过期>`，
///    取 `_` 前的部分作为 token，再算 sign = md5(token&t&appKey&data)。
/// 2. `data` 里 **必须** 带 `returnItemOption: 4`。缺了它接口照样回 SUCCESS，
///    但 total 恒为 0、列表为空 —— 看起来像"接口没数据"，其实只是缺参数。
/// 3. search 接口有独立风控：过密会回 RGV587 / x5sec 滑块，且惩罚按接口生效、
///    持续 40 分钟以上。所以这里只翻很少的页，并把 RGV587 明确报成"被风控"。
pub struct DamaiSource {
    pub url: String,
    pub city: String,
    pub keyword: String,
    pub pages: usize,
}

const DAMAI_APPKEY: &str = "12574478";
const DAMAI_JSV: &str = "2.7.5";
const DAMAI_HOST: &str = "https://mtop.damai.cn/h5/";
const DAMAI_UA: &str = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1";

/// 大麦 search 接口的封禁按接口生效、可持续 40 分钟以上，
/// 一旦命中就在进程内冷却 1 小时，避免定时任务每轮都去撞一次把封禁续期。
static DAMAI_COOLDOWN: std::sync::atomic::AtomicI64 = std::sync::atomic::AtomicI64::new(0);

fn damai_md5(s: &str) -> String {
    use md5::{Digest, Md5};
    let mut h = Md5::new();
    h.update(s.as_bytes());
    format!("{:x}", h.finalize())
}

fn damai_strip_tags(s: &str) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| Regex::new(r"<[^>]+>").unwrap());
    re.replace_all(s, "").trim().to_string()
}

fn damai_schema_id_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[?&]id=(\d+)").unwrap())
}

fn damai_parse_cities(obj: &Value) -> BTreeMap<String, i64> {
    let mut cities = BTreeMap::new();
    if let Some(areas) = obj.get("data").and_then(|d| d.get("areas")).and_then(|a| a.as_array()) {
        for area in areas {
            if let Some(list) = area.get("cities").and_then(|c| c.as_array()) {
                for c in list {
                    let Some(cm) = c.as_object() else { continue };
                    let name = first_str(cm, &["name"]);
                    let id = cm.get("damaiId").and_then(|v| {
                        v.as_i64()
                            .or_else(|| v.as_str().and_then(|s| s.trim().parse::<i64>().ok()))
                    });
                    if !name.is_empty() {
                        if let Some(id) = id {
                            cities.insert(name, id);
                        }
                    }
                }
            }
        }
    }
    cities
}

fn damai_parse_item(item: &Value, default_url: &str) -> Option<Event> {
    let m = item.as_object()?;
    let name = damai_strip_tags(&first_str(m, &["name", "nameNoHtml", "title"]));
    if name.is_empty() {
        return None;
    }
    let (start, end) = damai_parse_show_time(&first_str(m, &["showTime", "show_time"]));
    let start = start?;
    let id = first_str(m, &["id", "itemId"]);
    let schema = first_str(m, &["schema"]);
    let url = if let Some(c) = damai_schema_id_re().captures(&schema) {
        format!("https://detail.damai.cn/item.htm?id={}", &c[1])
    } else if !id.is_empty() {
        format!("https://detail.damai.cn/item.htm?id={id}")
    } else {
        String::new()
    };
    let raw = json!({
        "name": name,
        "start_date": start,
        "end_date": end.unwrap_or_default(),
        "venue": first_str(m, &["venueName", "venue"]),
        "district": first_str(m, &["districtName", "district_name"]),
        "price_text": first_str(m, &["priceStr", "formattedPriceStr", "priceLow"]),
        "url": url,
        "note": first_str(m, &["guideCategoryName", "categoryName"]),
        "cover_url": first_str(m, &["verticalPic", "pic", "poster"]),
    });
    coerce_event(&raw, "damai", "A", default_url)
}

/// `showTime` 形如 `2026.12.19 周六 10:00`、`2027.01.01-01.03`、`2026.12.26-12.27`。
/// 返回 (开始, 结束)，统一成 YYYY-MM-DD。
fn damai_parse_show_time(s: &str) -> (Option<String>, Option<String>) {
    static RANGE: OnceLock<Regex> = OnceLock::new();
    static SINGLE: OnceLock<Regex> = OnceLock::new();
    let range = RANGE.get_or_init(|| {
        Regex::new(r"^(\d{4})\.(\d{1,2})\.(\d{1,2})\s*-\s*(?:(\d{4})\.)?(\d{1,2})\.(\d{1,2})").unwrap()
    });
    let single = SINGLE.get_or_init(|| Regex::new(r"^(\d{4})\.(\d{1,2})\.(\d{1,2})").unwrap());
    let s = s.trim();
    if let Some(c) = range.captures(s) {
        let y1 = &c[1];
        let y2 = c.get(4).map(|m| m.as_str()).unwrap_or(y1);
        let start = format!("{y1}-{:02}-{:02}", c[2].parse::<u32>().unwrap_or(1), c[3].parse::<u32>().unwrap_or(1));
        let end = format!("{y2}-{:02}-{:02}", c[5].parse::<u32>().unwrap_or(1), c[6].parse::<u32>().unwrap_or(1));
        return (Some(start), Some(end));
    }
    if let Some(c) = single.captures(s) {
        let one = format!("{}-{:02}-{:02}", &c[1], c[2].parse::<u32>().unwrap_or(1), c[3].parse::<u32>().unwrap_or(1));
        return (Some(one.clone()), Some(one));
    }
    (None, None)
}

impl DamaiSource {
    pub fn new(url: &str, cfg: &BTreeMap<String, String>) -> Self {
        Self {
            url: url.to_string(),
            city: cfg.get("damai_city").cloned().unwrap_or_else(|| "北京".into()),
            keyword: cfg.get("damai_keyword").cloned().unwrap_or_else(|| "漫展".into()),
            pages: cfg
                .get("damai_pages")
                .and_then(|s| s.parse::<usize>().ok())
                .unwrap_or(1)
                .clamp(1, 3),
        }
    }

    fn mtop_url(api: &str, ver: &str, data: &str, tk: Option<&str>) -> String {
        let t = chrono::Utc::now().timestamp_millis().to_string();
        let mut qs = format!(
            "jsv={DAMAI_JSV}&appKey={DAMAI_APPKEY}&t={t}&api={api}&v={ver}&type=originaljson&dataType=json&timeout=20000&data={}",
            urlencoding::encode(data)
        );
        if let Some(tk) = tk {
            let sign = damai_md5(&format!("{tk}&{t}&{DAMAI_APPKEY}&{data}"));
            qs.push_str(&format!("&sign={sign}"));
        }
        format!("{DAMAI_HOST}{api}/{ver}/?{qs}")
    }

    fn hdrs() -> [(&'static str, &'static str); 3] {
        [
            ("User-Agent", DAMAI_UA),
            ("Referer", "https://m.damai.cn/"),
            ("Accept", "application/json"),
        ]
    }

    /// 握手：先发无 sign 请求拿 `_m_h5_tk`，再补发带签名的 `cities.query` 拉取城市映射表。
    /// （无签名请求只会下发 cookie 并返回 FAIL_SYS_TOKEN_EMPTY，不会返回 data.areas）
    async fn handshake(&self, fetcher: &Fetcher) -> Result<(String, BTreeMap<String, i64>), String> {
        let data = r#"{"queryType":1}"#;
        let url = Self::mtop_url("mtop.damai.wireless.cities.query", "1.0", data, None);
        let res = fetcher.get_json(&url, None, Some(&Self::hdrs())).await;
        if !res.ok {
            return Err(format!("握手请求失败: {}", if res.err.is_empty() { format!("HTTP {}", res.status) } else { res.err }));
        }
        let tk = res
            .cookie_value("_m_h5_tk")
            .and_then(|v| v.split('_').next().map(|s| s.to_string()))
            .filter(|s| !s.is_empty())
            .ok_or_else(|| "握手失败: 未拿到 _m_h5_tk（IP 可能已被整机风控）".to_string())?;
        let signed_url = Self::mtop_url("mtop.damai.wireless.cities.query", "1.0", data, Some(&tk));
        let city_res = fetcher.get_json(&signed_url, None, Some(&Self::hdrs())).await;
        let cities = if city_res.ok {
            serde_json::from_str::<Value>(&city_res.text)
                .map(|obj| damai_parse_cities(&obj))
                .unwrap_or_default()
        } else {
            BTreeMap::new()
        };
        Ok((tk, cities))
    }

    fn resolve_city_id(&self, cities: &BTreeMap<String, i64>) -> i64 {
        // damai_city 允许直接写 damaiId 数字；写城市名则查表；查不到用全国 0。
        let raw = self.city.trim();
        if let Ok(n) = raw.parse::<i64>() {
            // 老配置里存的是天气 cityCode（1010xxxx），不是 damaiId。
            // 直接当 damaiId 用会查不到任何项目，所以先翻译回城市名。
            let legacy = match n {
                101010100 => Some("北京"),
                101020100 => Some("上海"),
                101280100 => Some("广州"),
                101280600 => Some("深圳"),
                101210100 => Some("杭州"),
                101270100 => Some("成都"),
                101200100 => Some("武汉"),
                101190100 => Some("南京"),
                101110100 => Some("西安"),
                101040100 => Some("重庆"),
                101190400 => Some("苏州"),
                101030100 => Some("天津"),
                101250100 => Some("长沙"),
                _ => None,
            };
            if let Some(name) = legacy {
                return cities.get(name).copied().unwrap_or(0);
            }
            return n;
        }
        let name = normalize_city_name(raw);
        cities.get(&name).copied().unwrap_or(0)
    }

    /// 降级通道：正在热抢 / 广播位项目。不可按关键词过滤，但字段与 search 一致。
    async fn fetch_broadcast(&self, fetcher: &Fetcher, tk: &str, city_id: i64) -> (Vec<Event>, usize, String) {
        let data = json!({ "cityId": if city_id > 0 { city_id } else { 852 } }).to_string();
        let url = Self::mtop_url("mtop.damai.wireless.search.broadcast.list", "1.0", &data, Some(tk));
        let res = fetcher.get_json(&url, None, Some(&Self::hdrs())).await;
        if !res.ok {
            return (Vec::new(), res.text.len(), format!("降级请求失败: {}", res.err));
        }
        let Ok(obj) = serde_json::from_str::<Value>(&res.text) else {
            return (Vec::new(), res.text.len(), "降级返回非 JSON".into());
        };
        let mut items: Vec<Value> = Vec::new();
        if let Some(mods) = obj.get("data").and_then(|d| d.get("modules")).and_then(|m| m.as_array()) {
            for m in mods {
                if let Some(list) = m.get("items").and_then(|i| i.as_array()) {
                    items.extend(list.iter().cloned());
                }
            }
        }
        if let Some(top) = obj.get("data").and_then(|d| d.get("top")) {
            if !top.is_null() {
                items.insert(0, top.clone());
            }
        }
        let mut events = Vec::new();
        let mut seen = std::collections::HashSet::new();
        for item in &items {
            let Some(ev) = damai_parse_item(item, &self.url) else { continue };
            if !seen.insert(ev.name.clone()) {
                continue;
            }
            events.push(ev);
        }
        let note = format!("降级条数={}", events.len());
        (events, res.text.len(), note)
    }

    async fn fallback_on_punish(
        &self,
        fetcher: &Fetcher,
        tk: &str,
        city_id: i64,
        raw_bytes: usize,
        existing: Vec<Event>,
    ) -> SourceResult {
        DAMAI_COOLDOWN.store(
            chrono::Utc::now().timestamp() + 3600,
            std::sync::atomic::Ordering::Relaxed,
        );
        if existing.is_empty() {
            // 风控只针对 search.search 这一个接口，broadcast.list 仍可用。
            // 降级拿到的不是关键词过滤结果，但字段结构一致、含日期/城市/票价，
            // 比"这一轮 damai 空着"有用得多。标注清楚来源即可。
            let (evs, n, note) = self.fetch_broadcast(fetcher, tk, city_id).await;
            let total_bytes = raw_bytes + n;
            if !evs.is_empty() {
                return SourceResult::ok(
                    "damai",
                    evs,
                    format!("search 被风控(RGV587) → 已降级 broadcast.list (cityId={city_id}); {note}"),
                    false,
                    total_bytes,
                );
            }
            return SourceResult::ok(
                "damai",
                existing,
                format!("被大麦风控(RGV587/滑块, cityId={city_id}), 已进入 1 小时冷却; 降级通道也无数据"),
                false,
                total_bytes,
            );
        }
        SourceResult::ok(
            "damai",
            existing,
            format!(
                "关键词={} cityId={} 后续翻页被风控(RGV587), 已进入 1 小时冷却",
                self.keyword, city_id
            ),
            false,
            raw_bytes,
        )
    }

    pub async fn fetch(&self, fetcher: &Fetcher) -> SourceResult {
        let until = DAMAI_COOLDOWN.load(std::sync::atomic::Ordering::Relaxed);
        let cooling = until > chrono::Utc::now().timestamp();
        // 握手：拿 token + 城市表。cookie 由 Fetcher 的 cookie_store 自动带上。
        // 冷却期内也握手（cities.query 不受 search 风控牵连），这样才能走降级通道。
        let (tk, cities) = match self.handshake(fetcher).await {
            Ok(v) => v,
            Err(e) => {
                return SourceResult::ok(
                    "damai",
                    Vec::new(),
                    format!("握手失败({e}){}", if cooling { "，且 search 处于风控冷却" } else { "" }),
                    false,
                    0,
                )
            }
        };
        let city_id = self.resolve_city_id(&cities);
        if cooling {
            let (evs, n, note) = self.fetch_broadcast(fetcher, &tk, city_id).await;
            return SourceResult::ok(
                "damai",
                evs,
                format!(
                    "search 风控冷却中(剩 {} 秒, cityId={city_id}) → broadcast 降级; {note}",
                    until - chrono::Utc::now().timestamp()
                ),
                false,
                n,
            );
        }
        let mut events = Vec::new();
        let mut raw_bytes = 0usize;
        let mut total_reported = 0i64;

        for page in 1..=self.pages {
            let data = json!({
                "cityId": city_id,
                "longitude": 0,
                "latitude": 0,
                "pageIndex": page,
                "pageSize": 30,
                "keyword": self.keyword,
                "sourceType": 11,
                // ★ 缺这一项接口会回 SUCCESS 但 total=0，务必保留
                "returnItemOption": 4,
                "option": 434,
            })
            .to_string();
            let url = Self::mtop_url("mtop.damai.wireless.search.search", "1.0", &data, Some(&tk));
            let res = fetcher.get_json(&url, None, Some(&Self::hdrs())).await;
            if !res.ok {
                // 被风控时 body 里是 RGV587 / x5sec 的 punish 页，要报清楚，
                // 否则会被当成"站点挂了"去反复重试，把封禁越拖越长。
                if res.text.contains("RGV587") || res.text.contains("x5secdata") {
                    return self
                        .fallback_on_punish(fetcher, &tk, city_id, raw_bytes + res.text.len(), events)
                        .await;
                }
                if page == 1 {
                    return SourceResult::err(
                        "damai",
                        if res.err.is_empty() { format!("HTTP {}", res.status) } else { res.err },
                        false,
                        res.text.len(),
                    );
                }
                break;
            }
            raw_bytes += res.text.len();
            let Ok(obj) = serde_json::from_str::<Value>(&res.text) else {
                return SourceResult::err("damai", "返回非 JSON", false, raw_bytes);
            };
            let ret = obj
                .get("ret")
                .and_then(|v| v.as_array())
                .map(|a| a.iter().filter_map(|x| x.as_str()).collect::<Vec<_>>().join(" | "))
                .unwrap_or_default();
            if ret.contains("RGV587") || ret.contains("USER_VALIDATE") {
                return self
                    .fallback_on_punish(fetcher, &tk, city_id, raw_bytes, events)
                    .await;
            }
            if !ret.starts_with("SUCCESS") {
                if page == 1 {
                    return SourceResult::err("damai", format!("mtop 返回: {ret}"), false, raw_bytes);
                }
                break;
            }
            let d = obj.get("data").cloned().unwrap_or(Value::Null);
            total_reported = d.get("total").and_then(|v| v.as_i64()).unwrap_or(total_reported);
            let list = d
                .get("projectInfo")
                .and_then(|v| v.as_array())
                .cloned()
                .unwrap_or_default();
            if list.is_empty() {
                break;
            }
            for item in &list {
                if let Some(ev) = damai_parse_item(item, &self.url) {
                    events.push(ev);
                }
            }
        }

        let note = format!(
            "关键词={} cityId={} 接口 total={} 翻页={}",
            self.keyword, city_id, total_reported, self.pages
        );
        SourceResult::ok("damai", events, note, false, raw_bytes)
    }
}

pub struct BiliSource {
    pub url: String,
    pub area: String,
    pub p_types: Vec<String>,
    pub pagesize: usize,
    pub max_pages: usize,
}

impl BiliSource {
    pub fn new(url: &str, cfg: &BTreeMap<String, String>) -> Self {
        let ps = cfg
            .get("bili_pagesize")
            .and_then(|s| s.parse::<usize>().ok())
            .unwrap_or(20)
            .clamp(1, 20);
        let max_pages = cfg
            .get("bili_pages")
            .and_then(|s| s.parse::<usize>().ok())
            .unwrap_or(2)
            .clamp(1, 3);
        let p_types: Vec<String> = cfg
            .get("bili_ptype")
            .map(|s| {
                s.split(',')
                    .map(|p| p.trim().to_string())
                    .filter(|p| !p.is_empty())
                    .collect::<Vec<_>>()
            })
            .filter(|v| !v.is_empty())
            .unwrap_or_else(|| vec!["展览".into(), "演出".into(), "本地生活".into()]);
        Self {
            url: url.to_string(),
            area: cfg.get("bili_area").cloned().unwrap_or_else(|| "110000".into()),
            p_types,
            pagesize: ps,
            max_pages,
        }
    }

    pub async fn fetch(&self, fetcher: &Fetcher) -> SourceResult {
        let ps_str = self.pagesize.to_string();
        let hdrs = [
            ("Referer", "https://show.bilibili.com/"),
            ("Accept", "application/json, text/plain, */*"),
        ];
        let mut events = Vec::new();
        let mut seen_keys = std::collections::HashSet::new();
        let mut total_bytes = 0usize;
        let mut ok_calls = 0usize;
        let mut last_err = String::new();

        for p_type in &self.p_types {
            for page in 1..=self.max_pages {
                let page_str = page.to_string();
                let params = [
                    ("area", self.area.as_str()),
                    ("p_type", p_type.as_str()),
                    ("page", page_str.as_str()),
                    ("pagesize", ps_str.as_str()),
                    ("version", "134"),
                    ("platform", "web"),
                    ("filter", ""),
                ];
                let res = fetcher.get_json(&self.url, Some(&params), Some(&hdrs)).await;
                if !res.ok {
                    let base_err = if res.err.is_empty() {
                        format!("HTTP {}", res.status)
                    } else {
                        res.err
                    };
                    last_err = format!("{base_err}(路径含被打码的 api 段, 若 404 需在 config 里换真实路径)");
                    break;
                }
                total_bytes += res.text.len();
                let Ok(obj) = serde_json::from_str::<Value>(&res.text) else {
                    last_err = "返回非 JSON".into();
                    break;
                };
                let Some(lst) = find_list(&obj, &["project_name", "projectName", "name"], 0) else {
                    if page == 1 {
                        last_err = "未找到项目列表".into();
                    }
                    break;
                };
                ok_calls += 1;
                let lst_len = lst.len();
                for item in lst {
                    let Some(m) = item.as_object() else { continue };
                    let name = first_str(m, &["project_name", "projectName", "name"]);
                    let start = first_val(m, &["start_time", "startTime", "start_unix"]);
                    if name.is_empty() || start.is_none() {
                        continue;
                    }
                    let pid = first_str(m, &["project_id", "projectId", "id"]);
                    let url = if pid.is_empty() {
                        String::new()
                    } else {
                        format!("https://show.bilibili.com/platform/detail.html?id={pid}")
                    };
                    let lo = cents_to_yuan(first_val(m, &["price_low", "priceLow"]));
                    let hi = cents_to_yuan(first_val(m, &["price_high", "priceHigh"]));
                    let price = match (lo, hi) {
                        (Some(l), Some(h)) if (l - h).abs() > 1e-6 => {
                            format!("¥{}-{}", fmt_yuan(l), fmt_yuan(h))
                        }
                        (Some(l), _) => format!("¥{}起", fmt_yuan(l)),
                        _ => String::new(),
                    };
                    let district = first_str(m, &["district_name", "districtName"]);
                    let note_val = first_str(m, &["project_label", "sub_title", "sale_flag"]);
                    let end_val = first_val(m, &["end_time", "endTime", "end_unix"])
                        .cloned()
                        .unwrap_or(Value::Null);
                    let raw = json!({
                        "name": name,
                        "start_date": start.unwrap(),
                        "end_date": end_val,
                        "venue": first_str(m, &["venue_name", "venueName"]),
                        "price_text": price,
                        "url": url,
                        "note": note_val,
                        "district": district,
                        "cover_url": first_str(m, &["cover", "cover_url", "project_cover", "pic"]),
                    });
                    if let Some(ev) = coerce_event(&raw, "bili", "A", &self.url) {
                        let dedup_k = if !pid.is_empty() {
                            pid
                        } else {
                            format!("{}|{}", ev.name_norm(), ev.start_date)
                        };
                        if seen_keys.insert(dedup_k) {
                            events.push(ev);
                        }
                    }
                }
                if lst_len < self.pagesize {
                    break;
                }
            }
        }
        if ok_calls == 0 {
            return SourceResult::err(
                "bili",
                if last_err.is_empty() { "请求失败".into() } else { last_err },
                false,
                total_bytes,
            );
        }
        SourceResult::ok(
            "bili",
            events,
            format!("p_type={}", self.p_types.join("/")),
            false,
            total_bytes,
        )
    }
}

pub struct CppSource {
    pub url: String,
    pub city: String,
    pub city_name: String,
    pub pagesize: usize,
    pub max_pages: usize,
}

impl CppSource {
    pub fn new(url: &str, cfg: &BTreeMap<String, String>) -> Self {
        let city_name = normalize_city_name(cfg.get("city").map(|s| s.as_str()).unwrap_or("北京"));
        let ps = cfg
            .get("cpp_pagesize")
            .and_then(|s| s.parse::<usize>().ok())
            .unwrap_or(30)
            .clamp(1, 50);
        let max_pages = cfg
            .get("cpp_pages")
            .and_then(|s| s.parse::<usize>().ok())
            .unwrap_or(2)
            .clamp(1, 3);
        Self {
            url: url.to_string(),
            city: cfg.get("cpp_city").cloned().unwrap_or_else(|| "110000".into()),
            city_name,
            pagesize: ps,
            max_pages,
        }
    }

    pub async fn fetch(&self, fetcher: &Fetcher) -> SourceResult {
        let ps_str = self.pagesize.to_string();
        let hdrs = [
            ("Referer", "https://cp.allcpp.cn/"),
            ("Accept", "application/json, text/plain, */*"),
        ];
        let mut events = Vec::new();
        let mut seen_keys = std::collections::HashSet::new();
        let mut total_bytes = 0usize;

        for page in 1..=self.max_pages {
            let page_str = page.to_string();
            let params = [
                ("city", self.city.as_str()),
                ("pageNo", page_str.as_str()),
                ("pageSize", ps_str.as_str()),
            ];
            let res = fetcher.get_json(&self.url, Some(&params), Some(&hdrs)).await;
            if !res.ok {
                if page == 1 {
                    return SourceResult::err(
                        "cpp",
                        if res.err.is_empty() { format!("HTTP {}", res.status) } else { res.err },
                        false,
                        res.text.len(),
                    );
                }
                break;
            }
            total_bytes += res.text.len();
            let Ok(obj) = serde_json::from_str::<Value>(&res.text) else {
                if page == 1 {
                    return SourceResult::err("cpp", "返回非 JSON", false, res.text.len());
                }
                break;
            };
            let lst = obj
                .get("result")
                .and_then(|r| r.get("list"))
                .and_then(|v| v.as_array())
                .or_else(|| find_list(&obj, &["name", "enterTime", "cityName"], 0))
                .cloned()
                .unwrap_or_default();
            let lst_len = lst.len();

            for item in lst {
                let Some(m) = item.as_object() else { continue };
                let cname = m.get("cityName").and_then(|v| v.as_str()).unwrap_or("");
                let addr = m.get("enterAddress").and_then(|v| v.as_str()).unwrap_or("");
                if !cname.is_empty() && !cname.contains(&self.city_name) && !addr.contains(&self.city_name) {
                    continue;
                }
                let name = first_str(m, &["name"]);
                let Some(start_ms) = m.get("enterTime").and_then(|v| v.as_f64()) else {
                    continue;
                };
                if name.is_empty() {
                    continue;
                }
                let Some(sd) = Local.timestamp_opt((start_ms / 1000.0) as i64, 0).single() else {
                    continue;
                };
                let start_date = sd.date_naive().format("%Y-%m-%d").to_string();
                let end_date = m
                    .get("endTime")
                    .and_then(|v| v.as_f64())
                    .and_then(|ms| Local.timestamp_opt((ms / 1000.0) as i64, 0).single())
                    .map(|dt| dt.date_naive().format("%Y-%m-%d").to_string())
                    .unwrap_or_else(|| start_date.clone());

                let eid = first_str(m, &["id", "eventId"]);
                let url = if eid.is_empty() {
                    String::new()
                } else {
                    format!("https://www.allcpp.cn/allcpp/event/getEventMain.do?id={eid}")
                };
                let area = first_str(m, &["areaName"]);
                let venue = if !area.is_empty() || !addr.is_empty() {
                    format!("{} {} {}", self.city_name, area, addr).trim().to_string()
                } else {
                    self.city_name.clone()
                };
                let ticket_status = m.get("ticketStatus").and_then(|v| v.as_i64());
                let price_text = if ticket_status == Some(0) {
                    "未开票"
                } else {
                    "购票见详情"
                };
                let mut raw_cover = first_str(m, &["logoPicUrl", "appLogoPicUrl", "cover", "pic", "banner"]);
                if raw_cover.starts_with('/') {
                    raw_cover = format!("https://imagecdn3.allcpp.cn{raw_cover}");
                }
                let raw_type = first_str(m, &["type"]);
                let note_val = if raw_type.is_empty() || raw_type.eq_ignore_ascii_case("ONLY") {
                    String::new()
                } else {
                    raw_type
                };
                let raw = json!({
                    "name": name,
                    "start_date": start_date,
                    "end_date": end_date,
                    "venue": venue,
                    "price_text": price_text,
                    "url": url,
                    "note": note_val,
                    "district": area,
                    "cover_url": raw_cover,
                });
                if let Some(ev) = coerce_event(&raw, "cpp", "A", &self.url) {
                    let dedup_k = if !eid.is_empty() {
                        eid
                    } else {
                        format!("{}|{}", ev.name_norm(), ev.start_date)
                    };
                    if seen_keys.insert(dedup_k) {
                        events.push(ev);
                    }
                }
            }
            if lst_len < self.pagesize {
                break;
            }
        }
        SourceResult::ok(
            "cpp",
            events,
            format!("city={}", self.city),
            false,
            total_bytes,
        )
    }
}

pub struct CnccSource {
    pub url: String,
}

impl CnccSource {
    /// 采集窗口默认 30 天，跨两个月时只查当月+下月会漏掉「下下月」的展会，
    /// 这里按月展开到今天之后 3 个月，并按标题+开始日期去重。
    const MONTH_SPAN: u32 = 3;

    fn months_from(today: NaiveDate) -> Vec<String> {
        let first = NaiveDate::from_ymd_opt(today.year(), today.month(), 1).unwrap();
        (0..=Self::MONTH_SPAN)
            .map(|i| {
                let d = first + Duration::days(31 * i as i64);
                let d = NaiveDate::from_ymd_opt(d.year(), d.month(), 1).unwrap();
                d.format("%Y-%m").to_string()
            })
            .collect()
    }

    pub async fn fetch(&self, fetcher: &Fetcher) -> SourceResult {
        let today = Local::now().date_naive();
        let months = Self::months_from(today);
        let hdrs = [
            ("Referer", "https://www.cnccchina.com/activity.html"),
            ("Accept", "application/json, text/javascript, */*"),
        ];
        let mut events = Vec::new();
        let mut total_bytes = 0usize;
        let mut ok_months = 0usize;
        let mut seen = std::collections::HashSet::new();
        for m in &months {
            let res = fetcher
                .get_json(&self.url, Some(&[("month", m.as_str())]), Some(&hdrs))
                .await;
            if !res.ok {
                continue;
            }
            ok_months += 1;
            total_bytes += res.text.len();
            let Ok(Value::Array(arr)) = serde_json::from_str::<Value>(&res.text) else {
                continue;
            };
            for item in arr {
                let Some(obj) = item.as_object() else { continue };
                let title = first_str(obj, &["title"]);
                let st = first_str(obj, &["start_time"]).replace('.', "-");
                let et = first_str(obj, &["end_time"]).replace('.', "-");
                if title.is_empty() || st.is_empty() {
                    continue;
                }
                if !seen.insert(format!("{title}|{st}")) {
                    continue;
                }
                let desc = first_str(obj, &["desc"]);
                let raw = json!({
                    "name": title,
                    "start_date": st,
                    "end_date": if et.is_empty() { st.clone() } else { et },
                    "venue": "国家会议中心",
                    "price_text": "展会/见官网预约",
                    "url": "https://www.cnccchina.com/activity.html",
                    "note": if desc.is_empty() { "博览会" } else { desc.as_str() },
                });
                if let Some(ev) = coerce_event(&raw, "cncc", "C", &self.url) {
                    events.push(ev);
                }
            }
        }
        if ok_months == 0 {
            return SourceResult::err(
                "cncc",
                format!("接口全部失败 months={}", months.join(",")),
                false,
                total_bytes,
            );
        }
        SourceResult::ok(
            "cncc",
            events,
            format!(
                "months={} ok={}/{}",
                months.join(","),
                ok_months,
                months.len()
            ),
            false,
            total_bytes,
        )
    }
}

pub struct OschinaSource {
    pub url: String,
    pub city_name: String,
}

fn gotc_conf_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"\{name:"(GOTC[^"]*)"[^{}]*?\}"#).unwrap())
}

fn gotc_reg_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"register:"(https?://[^"]+)""#).unwrap())
}

fn gotc_chunk_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"import\("\./([\w.-]+\.js)"\)"#).unwrap())
}

fn gotc_main_js_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"src="(/assets/[\w.-]+\.js)""#).unwrap())
}

impl OschinaSource {
    const MAX_PAGES: usize = 4;
    const PAGE_SIZE: usize = 50;
    const GOTC_URL: &'static str = "https://gotc.oschina.net/";

    pub fn new(url: &str, cfg: &BTreeMap<String, String>) -> Self {
        Self {
            url: url.to_string(),
            city_name: normalize_city_name(cfg.get("city").map(|s| s.as_str()).unwrap_or("北京")),
        }
    }

    fn js_field(src: &str, key: &str) -> String {
        let pat = format!(r#"\b{key}:"([^"]*)""#);
        Regex::new(&pat)
            .ok()
            .and_then(|re| re.captures(src))
            .map(|c| c[1].to_string())
            .unwrap_or_default()
    }

    async fn fetch_gotc(&self, fetcher: &Fetcher) -> (Option<Event>, String) {
        let home = fetcher.get(Self::GOTC_URL, None, None, false).await;
        if !home.ok {
            return (None, format!("GOTC 首页: {}", home.err));
        }
        let Some(cap) = gotc_main_js_re().captures(&home.text) else {
            return (None, "GOTC 首页没找到主 JS".into());
        };
        let root = Self::GOTC_URL.trim_end_matches('/');
        let main_js = fetcher.get(&format!("{root}{}", &cap[1]), None, None, false).await;
        if !main_js.ok {
            return (None, format!("GOTC 主 JS: {}", main_js.err));
        }
        let mut js = main_js.text;
        let mut chunk = String::new();
        for m in gotc_chunk_re().captures_iter(&js) {
            let full = m.get(0).unwrap();
            let tail_end = (full.end() + 300).min(js.len());
            // 安全切片按字节找边界
            let mut safe_end = tail_end;
            while safe_end > full.end() && !js.is_char_boundary(safe_end) {
                safe_end -= 1;
            }
            if js[full.end()..safe_end].contains("GOTC") {
                chunk = m[1].to_string();
                break;
            }
        }
        if !chunk.is_empty() {
            let page = fetcher.get(&format!("{root}/assets/{chunk}"), None, None, false).await;
            if !page.ok {
                return (None, format!("GOTC 页面分包: {}", page.err));
            }
            js = page.text;
        }
        let Some(conf) = gotc_conf_re().captures(&js) else {
            return (None, "GOTC 页面结构变了, 没找到 {name:\"GOTC...\"} 配置对象".into());
        };
        let src = &conf[0];
        let full_title = Self::js_field(src, "full");
        let title = if full_title.is_empty() {
            conf[1].to_string()
        } else {
            format!("{} {full_title}", &conf[1])
        };
        let place = Self::js_field(src, "place");
        if !place.contains(&self.city_name) {
            return (None, String::new());
        }
        let reg = gotc_reg_re().captures(&js).map(|c| c[1].to_string());
        let theme = Self::js_field(src, "theme");
        let mut note_parts = Vec::new();
        if !theme.is_empty() {
            note_parts.push(theme);
        }
        if let Some(r) = reg {
            note_parts.push(format!("观众报名: {r}"));
        }
        let date_str = Self::js_field(src, "date");
        let raw = json!({
            "name": title,
            "start_date": date_str,
            "venue": place,
            "url": Self::GOTC_URL,
            "note": note_parts.join("；"),
        });
        match coerce_event(&raw, "oschina", "B", Self::GOTC_URL) {
            Some(ev) => (Some(ev), String::new()),
            None => (None, format!("GOTC 日期解析失败: {date_str:?}")),
        }
    }

    fn in_city(&self, item: &serde_json::Map<String, Value>) -> bool {
        let where_str = format!(
            "{} {} {}",
            first_str(item, &["province"]),
            first_str(item, &["city"]),
            first_str(item, &["spot"])
        );
        where_str.contains(&self.city_name) && !where_str.contains("线上")
    }

    pub async fn fetch(&self, fetcher: &Fetcher) -> SourceResult {
        let hdrs = [
            ("Referer", "https://www.oschina.net/event"),
            ("Accept", "application/json, text/plain, */*"),
        ];
        let stop_before = (Local::now().date_naive() - Duration::days(180))
            .format("%Y-%m-%d")
            .to_string();
        let mut items: Vec<Value> = Vec::new();
        let mut raw_bytes = 0usize;
        let ps_str = Self::PAGE_SIZE.to_string();

        for page in 1..=Self::MAX_PAGES {
            let pg_str = page.to_string();
            let res = fetcher
                .get_json(
                    &self.url,
                    Some(&[("pageNum", pg_str.as_str()), ("pageSize", ps_str.as_str())]),
                    Some(&hdrs),
                )
                .await;
            if !res.ok {
                if page == 1 {
                    return SourceResult::err(
                        "oschina",
                        if res.err.is_empty() { format!("HTTP {}", res.status) } else { res.err },
                        false,
                        0,
                    );
                }
                break;
            }
            raw_bytes += res.text.len();
            let Ok(obj) = serde_json::from_str::<Value>(&res.text) else {
                return SourceResult::err("oschina", "返回非 JSON", false, raw_bytes);
            };
            let code = obj.get("code").and_then(|v| v.as_i64());
            let Some(batch) = obj.get("result").and_then(|v| v.as_array()) else {
                return SourceResult::err(
                    "oschina",
                    format!(
                        "接口返回 code={:?} {}",
                        code,
                        obj.get("message").and_then(|v| v.as_str()).unwrap_or("")
                    ),
                    false,
                    raw_bytes,
                );
            };
            if code != Some(200) {
                return SourceResult::err(
                    "oschina",
                    format!(
                        "接口返回 code={:?} {}",
                        code,
                        obj.get("message").and_then(|v| v.as_str()).unwrap_or("")
                    ),
                    false,
                    raw_bytes,
                );
            }
            let batch_len = batch.len();
            let all_old = batch.iter().all(|i| {
                i.get("startTime")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    < stop_before.as_str()
            });
            items.extend(batch.iter().cloned());
            if batch_len < Self::PAGE_SIZE || all_old {
                break;
            }
        }

        let mut events = Vec::new();
        for item in &items {
            let Some(m) = item.as_object() else { continue };
            if !self.in_city(m) {
                continue;
            }
            let eid = first_str(m, &["id"]);
            let fee_free = m.get("feeType").and_then(|v| v.as_i64()) == Some(0);
            let detail = first_str(m, &["feeDetail"]);
            let topic = html_escape::decode_html_entities(&first_str(m, &["topic"])).into_owned();
            let spot = first_str(m, &["spot"]);
            let city = first_str(m, &["city"]);
            let venue = if spot.is_empty() { city } else { spot };
            let deadline: String = first_str(m, &["joinDeadTime"]).chars().take(10).collect();
            let raw = json!({
                "name": topic,
                "start_date": first_val(m, &["startTime"]).cloned().unwrap_or(Value::Null),
                "end_date": first_val(m, &["endTime"]).cloned().unwrap_or(Value::Null),
                "venue": venue,
                "price_text": if fee_free { "免费" } else if detail.is_empty() { "收费" } else { detail.as_str() },
                "is_free": if fee_free { Value::Bool(true) } else { Value::Null },
                "url": if eid.is_empty() { String::new() } else { format!("https://www.oschina.net/event/{eid}") },
                "deadline": deadline,
                "note": "开源中国活动",
                "cover_url": first_str(m, &["banner", "cover", "logo", "image"]),
            });
            if let Some(ev) = coerce_event(&raw, "oschina", "B", "https://www.oschina.net/event") {
                events.push(ev);
            }
        }

        let (gotc, gerr) = self.fetch_gotc(fetcher).await;
        let has_gotc = gotc.is_some();
        if let Some(g) = gotc {
            if !events.iter().any(|e| e.name_norm() == g.name_norm()) {
                events.push(g);
            }
        }
        let gotc_note = if !gerr.is_empty() {
            format!("（GOTC 跳过: {gerr}）")
        } else if has_gotc {
            "（含 GOTC）".to_string()
        } else {
            String::new()
        };
        SourceResult::ok(
            "oschina",
            events.clone(),
            format!(
                "接口 {} 条, {} 线下 {} 条{gotc_note}",
                items.len(),
                self.city_name,
                events.len(),
            ),
            false,
            raw_bytes,
        )
    }
}

pub struct CsdnSource {
    pub url: String,
    pub city_name: String,
}

impl CsdnSource {
    const MAX_PAGES: usize = 5;
    const PAGE_SIZE: usize = 20;
    const SITE: &'static str = "https://con.csdn.net";

    pub fn new(url: &str, cfg: &BTreeMap<String, String>) -> Self {
        Self {
            url: url.to_string(),
            city_name: normalize_city_name(cfg.get("city").map(|s| s.as_str()).unwrap_or("北京")),
        }
    }

    pub async fn fetch(&self, fetcher: &Fetcher) -> SourceResult {
        let hdrs = [
            ("Referer", "https://con.csdn.net/"),
            ("Accept", "application/json, text/plain, */*"),
        ];
        let mut items = Vec::new();
        let mut raw_bytes = 0usize;

        for page in 0..Self::MAX_PAGES {
            let body = json!({"page": page, "size": Self::PAGE_SIZE});
            let (obj, n) = match fetcher.post_json(&self.url, &body, Some(&hdrs)).await {
                Ok(v) => v,
                Err(e) => {
                    if page == 0 {
                        return SourceResult::err("csdn", e, false, raw_bytes);
                    }
                    break;
                }
            };
            raw_bytes += n;
            let code = obj.get("code").and_then(|v| v.as_i64());
            let Some(data) = obj.get("data").and_then(|v| v.as_object()) else {
                return SourceResult::err(
                    "csdn",
                    format!(
                        "接口返回 code={:?} {}",
                        code,
                        obj.get("msg").and_then(|v| v.as_str()).unwrap_or("")
                    ),
                    false,
                    raw_bytes,
                );
            };
            if code != Some(200) {
                return SourceResult::err(
                    "csdn",
                    format!(
                        "接口返回 code={:?} {}",
                        code,
                        obj.get("msg").and_then(|v| v.as_str()).unwrap_or("")
                    ),
                    false,
                    raw_bytes,
                );
            }
            let batch = data
                .get("items")
                .and_then(|v| v.as_array())
                .cloned()
                .unwrap_or_default();
            let empty = batch.is_empty();
            items.extend(batch);
            let total_pages = data.get("totalPages").and_then(|v| v.as_i64()).unwrap_or(1) as usize;
            if empty || page + 1 >= total_pages {
                break;
            }
        }

        let mut events = Vec::new();
        for item in &items {
            let Some(m) = item.as_object() else { continue };
            if m.get("ended").and_then(|v| v.as_bool()) == Some(true)
                || m.get("format").and_then(|v| v.as_str()) == Some("ONLINE")
            {
                continue;
            }
            let where_str = format!("{} {}", first_str(m, &["cityName"]), first_str(m, &["venue"]));
            if !where_str.contains(&self.city_name) {
                continue;
            }
            let note_parts: Vec<String> = [
                first_str(m, &["meetingTypeDisplay"]),
                first_str(m, &["organizerName"]),
            ]
            .into_iter()
            .filter(|s| !s.is_empty())
            .collect();
            let id = first_str(m, &["id"]);
            let venue = {
                let v = first_str(m, &["venue"]);
                if v.is_empty() { first_str(m, &["cityName"]) } else { v }
            };
            let raw = json!({
                "name": first_str(m, &["title"]),
                "start_date": first_val(m, &["startTime"]).cloned().unwrap_or(Value::Null),
                "end_date": first_val(m, &["endTime"]).cloned().unwrap_or(Value::Null),
                "venue": venue,
                "url": if id.is_empty() { String::new() } else { format!("{}/{id}", Self::SITE) },
                "note": note_parts.join(" · "),
                "cover_url": first_str(m, &["coverUrl", "bannerUrl", "imageUrl", "poster"]),
            });
            if let Some(ev) = coerce_event(&raw, "csdn", "B", Self::SITE) {
                events.push(ev);
            }
        }
        SourceResult::ok(
            "csdn",
            events.clone(),
            format!("接口 {} 条, {} 线下未结束 {} 条", items.len(), self.city_name, events.len()),
            false,
            raw_bytes,
        )
    }
}

pub struct CsdnCalendarSource {
    pub city_name: String,
}

fn md_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^(\d{1,2})[-/月](\d{1,2})").unwrap())
}

impl CsdnCalendarSource {
    const HOME: &'static str = "https://www.csdn.net/";

    pub fn new(cfg: &BTreeMap<String, String>) -> Self {
        Self {
            city_name: normalize_city_name(cfg.get("city").map(|s| s.as_str()).unwrap_or("北京")),
        }
    }

    pub async fn fetch(&self, fetcher: &Fetcher, _log: &LogFn) -> SourceResult {
        let res = fetcher
            .get(Self::HOME, None, Some(&[("Referer", "https://www.csdn.net/")]), false)
            .await;
        if !res.ok {
            return SourceResult::err(
                "csdncalendar",
                if res.err.is_empty() { format!("HTTP {}", res.status) } else { res.err },
                false,
                0,
            );
        }
        let items = extract_initial_state(&res.text)
            .and_then(|st| {
                st.get("pageData")?
                    .get("data")?
                    .get("event-calendar")?
                    .as_array()
                    .cloned()
            })
            .unwrap_or_default();
        if items.is_empty() {
            return SourceResult::err(
                "csdncalendar",
                "首页未找到 event-calendar 组件(页面结构可能已改版)",
                false,
                res.text.len(),
            );
        }

        let today = Local::now().date_naive();
        let mut events = Vec::new();
        for it in items {
            let Some(m) = it.as_object() else { continue };
            let md = m
                .get("ext")
                .and_then(|e| e.get("event_date"))
                .and_then(|v| v.as_str())
                .unwrap_or("");
            let Some(cap) = md_re().captures(md) else { continue };
            let (Ok(mo), Ok(da)) = (cap[1].parse::<u32>(), cap[2].parse::<u32>()) else {
                continue;
            };
            let Some(mut d) = NaiveDate::from_ymd_opt(today.year(), mo, da) else {
                continue;
            };
            if d < today - Duration::days(60) {
                if let Some(ny) = NaiveDate::from_ymd_opt(d.year() + 1, d.month(), d.day()) {
                    d = ny;
                } else {
                    continue;
                }
            }
            let title = first_str(m, &["title"]);
            if title.is_empty() {
                continue;
            }
            let url = first_str(m, &["url"]);
            let label = m
                .get("ext")
                .and_then(|e| e.get("label"))
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .to_string();
            let venue = if label.is_empty() { "见链接".to_string() } else { label.clone() };
            let where_str = format!("{label} {title}");
            if !where_str.contains(&self.city_name) {
                continue;
            }
            let raw = json!({
                "name": title,
                "start_date": d.format("%Y-%m-%d").to_string(),
                "venue": venue,
                "url": url,
                "note": "CSDN 活动日历",
            });
            if let Some(ev) = coerce_event(&raw, "csdncalendar", "B", Self::HOME) {
                events.push(ev);
            }
        }
        SourceResult::ok(
            "csdncalendar",
            events.clone(),
            format!("首页 event-calendar {} 条", events.len()),
            false,
            res.text.len(),
        )
    }
}

#[cfg(test)]
mod damai_tests {
    use super::*;

    #[test]
    fn parse_cities_supports_int_and_string_damai_id() {
        let payload = json!({
            "data": {
                "areas": [
                    {
                        "cities": [
                            {"name": "北京", "damaiId": 852},
                            {"name": "上海", "damaiId": "872"},
                            {"name": "广州", "damaiId": 893}
                        ]
                    }
                ]
            }
        });
        let map = damai_parse_cities(&payload);
        assert_eq!(map.get("北京"), Some(&852));
        assert_eq!(map.get("上海"), Some(&872));
        assert_eq!(map.get("广州"), Some(&893));
    }

    #[test]
    fn resolve_city_id_handles_names_legacy_codes_and_numeric_ids() {
        let mut cities = BTreeMap::new();
        cities.insert("北京".to_string(), 852);
        cities.insert("上海".to_string(), 872);

        let make = |city: &str| -> DamaiSource {
            let mut cfg = BTreeMap::new();
            cfg.insert("damai_city".to_string(), city.to_string());
            DamaiSource::new("https://mtop.damai.cn/", &cfg)
        };

        assert_eq!(make("北京").resolve_city_id(&cities), 852);
        assert_eq!(make("上海市").resolve_city_id(&cities), 872);
        assert_eq!(make("101020100").resolve_city_id(&cities), 872);
        assert_eq!(make("893").resolve_city_id(&cities), 893);
        assert_eq!(make("火星").resolve_city_id(&cities), 0);
    }

    #[test]
    fn damai_preserves_structured_district() {
        let item = json!({
            "name": "周末演出", "showTime": "2026.12.19", "venueName": "剧场",
            "districtName": "海淀区", "id": "123"
        });
        assert_eq!(damai_parse_item(&item, "").unwrap().district, "海淀区");
    }

    #[test]
    fn parse_show_time_handles_single_same_year_and_cross_year_ranges() {
        assert_eq!(
            damai_parse_show_time("2026.12.19 周六 10:00"),
            (Some("2026-12-19".to_string()), Some("2026-12-19".to_string()))
        );
        assert_eq!(
            damai_parse_show_time("2026.12.26-12.27"),
            (Some("2026-12-26".to_string()), Some("2026-12-27".to_string()))
        );
        assert_eq!(
            damai_parse_show_time("2026.12.31-2027.01.03"),
            (Some("2026-12-31".to_string()), Some("2027-01-03".to_string()))
        );
    }
}
