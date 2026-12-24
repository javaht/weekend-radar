//! HTML 源：抓页面原文 → LLM 提取。

use chrono::{Datelike, Duration, NaiveDate};
use regex::Regex;
use serde_json::json;
use std::collections::BTreeMap;
use std::sync::OnceLock;

use crate::core::config::normalize_city_name;
use crate::core::fetch::{Fetcher, LogFn};
use crate::core::llm::LLM;
use crate::core::models::Event;
use crate::sources::base::{coerce_event, SourceResult};

fn script_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?is)<script[^>]*>.*?</script>").unwrap())
}

fn style_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?is)<style[^>]*>.*?</style>").unwrap())
}

fn noscript_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?is)<noscript[^>]*>.*?</noscript>").unwrap())
}

fn svg_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?is)<svg[^>]*>.*?</svg>").unwrap())
}

fn br_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)<\s*(br|/p|/div|/tr|/li|/h\d)[^>]*>").unwrap())
}

fn tag_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?s)<[^>]+>").unwrap())
}

fn ws_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[ \t\u{3000}\u{00a0}]+").unwrap())
}

fn multi_nl_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\n{3,}").unwrap())
}

fn exnews_link_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#""(/news/exnews_\d+\.html)"[^>]*>([^<]{0,80})"#).unwrap())
}

fn root_url_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^(https?://[^/]+)").unwrap())
}

fn chrome_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?is)<(?:header|nav|footer)\b[^>]*>.*?</(?:header|nav|footer)>").unwrap())
}

fn img_tag_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?is)<img\b[^>]*>").unwrap())
}

fn img_attr_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r#"(?is)\b(?:data-original|data-src|data-lazy-src|src)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))"#).unwrap()
    })
}

fn anchor_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r#"(?is)<a\b[^>]*\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))[^>]*>(.*?)</a>"#).unwrap()
    })
}

fn img_marker_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\[img:[^\]]+\]").unwrap())
}

fn resolve_abs_url(base_url: &str, raw: &str) -> Option<String> {
    let href = html_escape::decode_html_entities(raw.trim()).into_owned();
    let h = href.trim();
    if h.is_empty()
        || h.starts_with('#')
        || h.to_lowercase().starts_with("javascript:")
        || h.to_lowercase().starts_with("mailto:")
        || h.to_lowercase().starts_with("tel:")
        || h.to_lowercase().starts_with("data:")
    {
        return None;
    }
    if let Ok(u) = url::Url::parse(h) {
        if matches!(u.scheme(), "http" | "https") {
            return Some(u.to_string());
        }
        return None;
    }
    if !base_url.is_empty() {
        if let Ok(base) = url::Url::parse(base_url) {
            if let Ok(joined) = base.join(h) {
                if matches!(joined.scheme(), "http" | "https") {
                    return Some(joined.to_string());
                }
            }
        }
    }
    None
}

fn is_noise_img(u: &str) -> bool {
    let low = u.to_lowercase();
    low.ends_with(".svg")
        || [
            "icon",
            "logo",
            "avatar",
            "spacer",
            "loading",
            "placeholder",
            "qrcode",
            "erweima",
            "favicon",
            "1x1",
        ]
        .iter()
        .any(|k| low.contains(k))
}

fn is_noise_link_text(t: &str) -> bool {
    let chars = t.chars().count();
    if chars < 2 || chars > 120 {
        return true;
    }
    matches!(
        t,
        "首页"
            | "登录"
            | "注册"
            | "更多"
            | "更多>"
            | "查看更多"
            | "上一页"
            | "下一页"
            | "末页"
            | "尾页"
            | "关于我们"
            | "联系我们"
            | "隐私政策"
            | "用户协议"
            | "返回顶部"
            | "顶部"
    )
}

fn extract_clean_text_with_links(html_slice: &str, base_url: &str) -> String {
    let with_imgs = img_tag_re().replace_all(html_slice, |caps: &regex::Captures| {
        let tag = &caps[0];
        for acap in img_attr_re().captures_iter(tag) {
            let raw = acap
                .get(1)
                .or_else(|| acap.get(2))
                .or_else(|| acap.get(3))
                .map(|m| m.as_str())
                .unwrap_or("");
            if let Some(abs) = resolve_abs_url(base_url, raw) {
                if !is_noise_img(&abs) {
                    return format!(" [img:{abs}] ");
                }
            }
        }
        " ".to_string()
    });

    let with_links = anchor_re().replace_all(&with_imgs, |caps: &regex::Captures| {
        let href = caps
            .get(1)
            .or_else(|| caps.get(2))
            .or_else(|| caps.get(3))
            .map(|m| m.as_str())
            .unwrap_or("");
        let inner_raw = &caps[4];
        let imgs_inside: Vec<String> = img_marker_re()
            .find_iter(inner_raw)
            .map(|m| m.as_str().to_string())
            .collect();
        let inner_no_img = img_marker_re().replace_all(inner_raw, " ");
        let inner_txt = tag_re().replace_all(&inner_no_img, " ");
        let inner_dec = html_escape::decode_html_entities(&inner_txt);
        let label = ws_re().replace_all(inner_dec.trim(), " ").into_owned();
        let img_suffix = if imgs_inside.is_empty() {
            String::new()
        } else {
            format!(" {}", imgs_inside.join(" "))
        };
        if !label.is_empty() && !is_noise_link_text(&label) {
            if let Some(abs) = resolve_abs_url(base_url, href) {
                return format!(" [{label}]({abs}){img_suffix} ");
            }
        }
        format!(" {label}{img_suffix} ")
    });

    let s = br_re().replace_all(&with_links, "\n");
    let s = tag_re().replace_all(&s, " ");
    let s = html_escape::decode_html_entities(&s);
    let s = ws_re().replace_all(&s, " ");
    let s = multi_nl_re().replace_all(&s, "\n\n");
    s.lines()
        .map(|l| l.trim())
        .filter(|l| !l.is_empty())
        .collect::<Vec<_>>()
        .join("\n")
}

pub fn html_to_text_with_base(html: &str, base_url: &str) -> String {
    if html.is_empty() {
        return String::new();
    }
    let s = script_re().replace_all(html, " ");
    let s = style_re().replace_all(&s, " ");
    let s = noscript_re().replace_all(&s, " ");
    let s = svg_re().replace_all(&s, " ");

    let trimmed = chrome_re().replace_all(&s, " ");
    let main_out = extract_clean_text_with_links(&trimmed, base_url);
    if main_out.chars().count() >= 200 {
        return main_out;
    }
    extract_clean_text_with_links(&s, base_url)
}

pub fn html_to_text(html: &str) -> String {
    html_to_text_with_base(html, "")
}

#[derive(Clone, Debug)]
pub struct ProbeOutcome {
    pub ok: bool,
    pub status: u16,
    pub bytes: usize,
    pub note: String,
}

pub struct HtmlSource {
    pub name: String,
    pub url: String,
    pub extra_cfg: BTreeMap<String, String>,
    pub today: NaiveDate,
    pub window_end: NaiveDate,
    pub log: LogFn,
    pub default_category: String,
    pub is_expo090: bool,
    /// 按源覆盖 User-Agent。部分站点（实测 cnena.com）对特定 UA 串做了黑名单，
    /// 全局 UA 会被判 403，只能用该源自己的 UA 才抓得到。
    pub ua_override: Option<String>,
}

impl HtmlSource {
    /// 构造按源覆盖的请求头；没有覆盖时返回 None，走全局默认头。
    fn hdrs(&self) -> Option<Vec<(&str, &str)>> {
        self.ua_override
            .as_deref()
            .map(|ua| ua.trim())
            .filter(|ua| !ua.is_empty())
            .map(|ua| vec![("User-Agent", ua)])
    }

    pub async fn resolve_url(&self, fetcher: &Fetcher) -> String {
        if !self.is_expo090 {
            return self.url.clone();
        }
        let pinned = self
            .extra_cfg
            .get("expo090_article")
            .map(|s| s.trim())
            .unwrap_or("");
        if !pinned.is_empty() {
            let chk = fetcher.get(pinned, None, self.hdrs().as_deref(), false).await;
            if chk.ok && chk.text.len() > 1000 {
                return pinned.to_string();
            }
            (self.log)(&format!(
                "  [警告] expo090 指定文章不可用, 回退到列表页探测: {pinned}"
            ));
        }
        let res = fetcher.get(&self.url, None, self.hdrs().as_deref(), false).await;
        if !res.ok {
            return self.url.clone();
        }
        let year = self.today.year();
        let month = self.today.month();
        let city_name = normalize_city_name(
            self.extra_cfg
                .get("city")
                .map(|s| s.as_str())
                .unwrap_or("北京"),
        );
        let root = root_url_re()
            .captures(&self.url)
            .map(|c| c[1].to_string())
            .unwrap_or_else(|| "http://www.090expo.com".to_string());

        for m in [month, month % 12 + 1] {
            for cap in exnews_link_re().captures_iter(&res.text) {
                let href = &cap[1];
                let title = &cap[2];
                if title.contains(&year.to_string())
                    && title.contains(&format!("{m}月"))
                    && title.contains(&city_name)
                {
                    let candidate = format!("{root}{href}");
                    let chk = fetcher.get(&candidate, None, self.hdrs().as_deref(), false).await;
                    if chk.ok && chk.text.len() > 1000 {
                        (self.log)(&format!("  [i] 090expo 命中当月文章: {candidate}"));
                        return candidate;
                    }
                }
            }
        }
        self.url.clone()
    }

    pub async fn probe(&self, fetcher: &Fetcher) -> ProbeOutcome {
        let target = self.resolve_url(fetcher).await;
        let res = fetcher.get(&target, None, self.hdrs().as_deref(), false).await;
        if !res.ok {
            return ProbeOutcome {
                ok: false,
                status: res.status,
                bytes: 0,
                note: format!("{} | {target}", res.err),
            };
        }
        let text = html_to_text_with_base(&res.text, &target);
        let char_len = text.chars().count();
        if let Some(evs) = try_parse_structured(&self.name, &res.text, &target, self.today) {
            return ProbeOutcome {
                ok: true,
                status: res.status,
                bytes: res.text.len(),
                note: format!(
                    "规则解析 {} 条(免LLM) | 正文 {char_len} 字 | {target}",
                    evs.len()
                ),
            };
        }
        let ok = char_len >= 200;
        let note = if ok {
            format!("正文 {char_len} 字 | {target}")
        } else {
            format!("正文过短({char_len} 字)，可能需登录或纯 JS 渲染 | {target}")
        };
        ProbeOutcome {
            ok,
            status: res.status,
            bytes: res.text.len(),
            note,
        }
    }

    pub async fn fetch(&self, fetcher: &Fetcher, llm: &LLM) -> SourceResult {
        let target = self.resolve_url(fetcher).await;
        let res = fetcher.get(&target, None, self.hdrs().as_deref(), false).await;
        if !res.ok {
            return SourceResult::err(
                &self.name,
                if res.err.is_empty() {
                    format!("HTTP {}", res.status)
                } else {
                    res.err
                },
                false,
                0,
            );
        }
        let text = html_to_text_with_base(&res.text, &target);
        let char_len = text.chars().count();
        if let Some(events) = try_parse_structured(&self.name, &res.text, &target, self.today) {
            return SourceResult::ok(
                &self.name,
                events,
                format!("规则解析(免LLM) | 页面 {char_len} 字"),
                false,
                res.text.len(),
            );
        }
        if char_len < 200 {
            return SourceResult::err(
                &self.name,
                format!("页面正文过短({char_len} 字), 可能需登录或纯 JS 渲染"),
                false,
                res.text.len(),
            );
        }
        let lr = llm
            .extract_events(
                &text,
                &self.name,
                &self.today.format("%Y-%m-%d").to_string(),
                &self.window_end.format("%Y-%m-%d").to_string(),
                &self.default_category,
                &target,
            )
            .await;
        if !lr.ok {
            return SourceResult::err(
                &self.name,
                format!("LLM 失败: {}", lr.err),
                true,
                res.text.len(),
            );
        }
        let mut events = Vec::new();
        for raw in &lr.items {
            if let Some(ev) = coerce_event(raw, &self.name, &self.default_category, &target) {
                events.push(ev);
            }
        }
        let mut note = format!("页面 {char_len} 字");
        if lr.from_cache {
            note.push_str(" | 抽取缓存命中(免LLM)");
        }
        if lr.truncated {
            note.push_str("（已截断）");
        }
        SourceResult::ok(&self.name, events, note, !lr.from_cache, res.text.len())
    }
}

fn clean_inline_html(s: &str) -> String {
    let no_tags = tag_re().replace_all(s, " ");
    let decoded = html_escape::decode_html_entities(&no_tags);
    ws_re().replace_all(decoded.trim(), " ").trim().to_string()
}

fn fmt_ymd(y: u32, m: u32, d: u32) -> Option<String> {
    NaiveDate::from_ymd_opt(y as i32, m, d).map(|nd| nd.format("%Y-%m-%d").to_string())
}

fn clamp_date_range(start: Option<String>, end: Option<String>) -> (Option<String>, Option<String>) {
    match (start, end) {
        (Some(s), Some(e)) => {
            if e < s {
                (Some(s.clone()), Some(s))
            } else {
                (Some(s), Some(e))
            }
        }
        (Some(s), None) => (Some(s.clone()), Some(s)),
        _ => (None, None),
    }
}

fn parse_cn_date_range(s: &str) -> (Option<String>, Option<String>) {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| {
        Regex::new(
            r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日(?:\s*[-~～至—–]+\s*(?:(\d{4})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日)?",
        )
        .unwrap()
    });
    let Some(c) = re.captures(s) else {
        return (None, None);
    };
    let y1: u32 = c[1].parse().unwrap_or(0);
    let m1: u32 = c[2].parse().unwrap_or(0);
    let d1: u32 = c[3].parse().unwrap_or(0);
    let start = fmt_ymd(y1, m1, d1);
    let end = if let (Some(m2_m), Some(d2_m)) = (c.get(5), c.get(6)) {
        let y2 = c
            .get(4)
            .and_then(|m| m.as_str().parse::<u32>().ok())
            .unwrap_or(y1);
        let m2 = m2_m.as_str().parse::<u32>().unwrap_or(0);
        let d2 = d2_m.as_str().parse::<u32>().unwrap_or(0);
        fmt_ymd(y2, m2, d2)
    } else {
        None
    };
    clamp_date_range(start, end)
}

fn parse_slash_or_dash_date_range(s: &str) -> (Option<String>, Option<String>) {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| {
        Regex::new(
            r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})(?:\s*[-~～—–]+\s*(?:(\d{4})[./-])?(\d{1,2})[./-](\d{1,2}))?",
        )
        .unwrap()
    });
    let Some(c) = re.captures(s) else {
        return (None, None);
    };
    let y1: u32 = c[1].parse().unwrap_or(0);
    let m1: u32 = c[2].parse().unwrap_or(0);
    let d1: u32 = c[3].parse().unwrap_or(0);
    let start = fmt_ymd(y1, m1, d1);
    let end = if let (Some(m2_m), Some(d2_m)) = (c.get(5), c.get(6)) {
        let y2 = c
            .get(4)
            .and_then(|m| m.as_str().parse::<u32>().ok())
            .unwrap_or(y1);
        let m2 = m2_m.as_str().parse::<u32>().unwrap_or(0);
        let d2 = d2_m.as_str().parse::<u32>().unwrap_or(0);
        fmt_ymd(y2, m2, d2)
    } else {
        None
    };
    clamp_date_range(start, end)
}

fn href_attr_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"(?is)\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))"#).unwrap())
}

fn title_attr_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"(?is)\btitle\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))"#).unwrap())
}

fn extract_attr(re: &Regex, attrs: &str) -> Option<String> {
    let c = re.captures(attrs)?;
    let raw = c
        .get(1)
        .or_else(|| c.get(2))
        .or_else(|| c.get(3))
        .map(|m| m.as_str())
        .unwrap_or("");
    let dec = html_escape::decode_html_entities(raw.trim()).into_owned();
    let trimmed = dec.trim().to_string();
    if trimmed.is_empty() {
        None
    } else {
        Some(trimmed)
    }
}

fn strip_cn_label_prefix(s: &str, labels: &[&str]) -> String {
    let mut t = s.trim();
    for lbl in labels {
        if let Some(rest) = t.strip_prefix(lbl) {
            t = rest.trim_start_matches([':', '：', ' ']).trim();
            break;
        }
    }
    t.to_string()
}

/// 090expo 排期文章页规则解析：
/// `<UL class=intitle>...<B>标题</B></UL>展会时间：...<BR>展会地点：...<BR><A href="...">点击购票：...</A>`
fn parse_expo090_html(html: &str, base_url: &str) -> Option<Vec<Event>> {
    static BODY_RE: OnceLock<Regex> = OnceLock::new();
    static TITLE_RE: OnceLock<Regex> = OnceLock::new();
    static TIME_RE: OnceLock<Regex> = OnceLock::new();
    static VENUE_RE: OnceLock<Regex> = OnceLock::new();
    static TICKET_TEXT_RE: OnceLock<Regex> = OnceLock::new();

    let body_re = BODY_RE.get_or_init(|| Regex::new(r"(?is)<body\b[^>]*>").unwrap());
    let title_re = TITLE_RE.get_or_init(|| {
        Regex::new(r#"(?is)<ul\b[^>]*\bclass\s*=\s*(?:"[^"]*\bintitle\b[^"]*"|'[^']*\bintitle\b[^']*'|intitle\b)[^>]*>(.*?)</ul>"#).unwrap()
    });
    let time_re = TIME_RE.get_or_init(|| Regex::new(r"展会时间[:：]\s*([^<\r\n]+)").unwrap());
    let venue_re = VENUE_RE.get_or_init(|| Regex::new(r"展会地点[:：]\s*([^<\r\n]+)").unwrap());
    let ticket_text_re =
        TICKET_TEXT_RE.get_or_init(|| Regex::new(r"点击购票[:：]\s*([^<\r\n]+)").unwrap());

    let body = if let Some(bm) = body_re.find(html) {
        &html[bm.start()..]
    } else {
        html
    };
    let matches: Vec<(usize, usize, String)> = title_re
        .captures_iter(body)
        .filter_map(|c| {
            let full = c.get(0)?;
            let inner = c.get(1)?.as_str().to_string();
            Some((full.start(), full.end(), inner))
        })
        .collect();
    if matches.is_empty() {
        return None;
    }

    let mut events = Vec::new();
    for (idx, (_, end_pos, raw_title)) in matches.iter().enumerate() {
        let next_start = matches.get(idx + 1).map(|m| m.0).unwrap_or(body.len());
        let mut limit = (end_pos + 2500).min(next_start);
        while limit > *end_pos && !body.is_char_boundary(limit) {
            limit -= 1;
        }
        let block = &body[*end_pos..limit];

        let name = clean_inline_html(raw_title);
        if name.is_empty() {
            continue;
        }
        let Some(t_cap) = time_re.captures(block) else {
            continue;
        };
        let (Some(start_date), end_date) = parse_cn_date_range(&clean_inline_html(&t_cap[1])) else {
            continue;
        };
        let venue = venue_re
            .captures(block)
            .map(|c| clean_inline_html(&c[1]))
            .unwrap_or_default();

        let mut url = String::new();
        let mut price_text = String::new();
        for ac in anchor_re().captures_iter(block) {
            let inner_txt = clean_inline_html(&ac[4]);
            if inner_txt.contains("购票") {
                let href = ac
                    .get(1)
                    .or_else(|| ac.get(2))
                    .or_else(|| ac.get(3))
                    .map(|m| m.as_str())
                    .unwrap_or("");
                if let Some(abs) = resolve_abs_url(base_url, href) {
                    url = abs;
                }
                price_text = strip_cn_label_prefix(&inner_txt, &["点击购票"]);
                break;
            }
        }
        if price_text.is_empty() {
            if let Some(pc) = ticket_text_re.captures(block) {
                price_text = clean_inline_html(&pc[1]);
            }
        }

        let raw = json!({
            "name": name,
            "start_date": start_date,
            "end_date": end_date.unwrap_or_default(),
            "venue": venue,
            "price_text": price_text,
            "url": url,
        });
        if let Some(ev) = coerce_event(&raw, "expo090", "A", base_url) {
            events.push(ev);
        }
    }
    Some(events)
}

/// 秀动（showstart.com）SSR 列表页规则解析：
/// `<a href="/event/..." class="show-item ..."> .title / .artist / .price / .time / .addr </a>`
fn parse_xiudong_html(html: &str, base_url: &str) -> Option<Vec<Event>> {
    static ITEM_RE: OnceLock<Regex> = OnceLock::new();
    static TITLE_RE: OnceLock<Regex> = OnceLock::new();
    static ARTIST_RE: OnceLock<Regex> = OnceLock::new();
    static PRICE_RE: OnceLock<Regex> = OnceLock::new();
    static TIME_RE: OnceLock<Regex> = OnceLock::new();
    static ADDR_RE: OnceLock<Regex> = OnceLock::new();

    let item_re = ITEM_RE.get_or_init(|| Regex::new(r"(?is)<a\b([^>]*)>(.*?)</a>").unwrap());
    let title_re = TITLE_RE.get_or_init(|| {
        Regex::new(r#"(?is)<div\b[^>]*\bclass\s*=\s*(?:"[^"]*\btitle\b[^"]*"|'[^']*\btitle\b[^']*')[^>]*>(.*?)</div>"#).unwrap()
    });
    let artist_re = ARTIST_RE.get_or_init(|| {
        Regex::new(r#"(?is)<div\b[^>]*\bclass\s*=\s*(?:"[^"]*\bartist\b[^"]*"|'[^']*\bartist\b[^']*')[^>]*>(.*?)</div>"#).unwrap()
    });
    let price_re = PRICE_RE.get_or_init(|| {
        Regex::new(r#"(?is)<div\b[^>]*\bclass\s*=\s*(?:"[^"]*\bprice\b[^"]*"|'[^']*\bprice\b[^']*')[^>]*>(.*?)</div>"#).unwrap()
    });
    let time_re = TIME_RE.get_or_init(|| {
        Regex::new(r#"(?is)<div\b[^>]*\bclass\s*=\s*(?:"[^"]*\btime\b[^"]*"|'[^']*\btime\b[^']*')[^>]*>(.*?)</div>"#).unwrap()
    });
    let addr_re = ADDR_RE.get_or_init(|| {
        Regex::new(r#"(?is)<div\b[^>]*\bclass\s*=\s*(?:"[^"]*\baddr\b[^"]*"|'[^']*\baddr\b[^']*')[^>]*>(.*?)</div>"#).unwrap()
    });

    let mut matched = 0usize;
    let mut events = Vec::new();
    for cap in item_re.captures_iter(html) {
        let attrs = &cap[1];
        if !attrs.contains("show-item") {
            continue;
        }
        matched += 1;
        let inner = &cap[2];

        let name = title_re
            .captures(inner)
            .map(|c| clean_inline_html(&c[1]))
            .unwrap_or_default();
        if name.is_empty() {
            continue;
        }
        let time_str = time_re
            .captures(inner)
            .map(|c| clean_inline_html(&c[1]))
            .unwrap_or_default();
        let (Some(start_date), end_date) = parse_slash_or_dash_date_range(&time_str) else {
            continue;
        };

        let url = extract_attr(href_attr_re(), attrs)
            .and_then(|h| resolve_abs_url(base_url, &h))
            .unwrap_or_default();
        let price_text = price_re
            .captures(inner)
            .map(|c| strip_cn_label_prefix(&clean_inline_html(&c[1]), &["价格"]))
            .unwrap_or_default();
        let venue = addr_re
            .captures(inner)
            .map(|c| clean_inline_html(&c[1]))
            .unwrap_or_default();
        let artist = artist_re
            .captures(inner)
            .map(|c| strip_cn_label_prefix(&clean_inline_html(&c[1]), &["艺人"]))
            .unwrap_or_default();
        let note = if artist.is_empty() {
            String::new()
        } else {
            format!("艺人：{artist}")
        };

        let raw = json!({
            "name": name,
            "start_date": start_date,
            "end_date": end_date.unwrap_or_default(),
            "venue": venue,
            "price_text": price_text,
            "url": url,
            "note": note,
        });
        if let Some(ev) = coerce_event(&raw, "xiudong", "A", base_url) {
            events.push(ev);
        }
    }
    if matched == 0 {
        return None;
    }
    Some(events)
}

/// 中国会展网（cnena.com/showroom/）表格行规则解析：
/// `<tr><td>行业</td><td><a href="...bencandy..." title="展会名">...</a></td><td>YYYY-MM-DD</td>...</tr>`
fn parse_cnena_html(html: &str, base_url: &str) -> Option<Vec<Event>> {
    static TR_RE: OnceLock<Regex> = OnceLock::new();
    static TD_RE: OnceLock<Regex> = OnceLock::new();
    static A_RE: OnceLock<Regex> = OnceLock::new();

    let tr_re = TR_RE.get_or_init(|| Regex::new(r"(?is)<tr\b[^>]*>(.*?)</tr>").unwrap());
    let td_re = TD_RE.get_or_init(|| Regex::new(r"(?is)<td\b[^>]*>(.*?)</td>").unwrap());
    let a_re = A_RE.get_or_init(|| Regex::new(r"(?is)<a\b([^>]*)>(.*?)</a>").unwrap());

    let mut matched = 0usize;
    let mut events = Vec::new();
    for tr in tr_re.captures_iter(html) {
        let row = &tr[1];
        if !row.contains("bencandy") {
            continue;
        }
        let tds: Vec<&str> = td_re
            .captures_iter(row)
            .filter_map(|c| c.get(1).map(|m| m.as_str()))
            .collect();
        if tds.len() < 3 {
            continue;
        }
        matched += 1;

        let industry = clean_inline_html(tds[0]);
        let Some(ac) = a_re.captures(tds[1]) else {
            continue;
        };
        let a_attrs = &ac[1];
        let url = extract_attr(href_attr_re(), a_attrs)
            .and_then(|h| resolve_abs_url(base_url, &h))
            .unwrap_or_default();
        let raw_name = extract_attr(title_attr_re(), a_attrs)
            .unwrap_or_else(|| clean_inline_html(&ac[2]));
        let mut name = clean_inline_html(&raw_name);
        for suffix in ["【专题】", "【品牌展会】", "【推荐】"] {
            if let Some(stripped) = name.strip_suffix(suffix) {
                name = stripped.trim().to_string();
            }
        }
        if name.is_empty() {
            continue;
        }

        let dt_str = clean_inline_html(tds[2]);
        let (Some(start_date), end_date) = parse_slash_or_dash_date_range(&dt_str) else {
            continue;
        };

        let raw = json!({
            "name": name,
            "start_date": start_date,
            "end_date": end_date.unwrap_or_default(),
            "url": url,
            "note": industry,
        });
        if let Some(ev) = coerce_event(&raw, "cnena", "C", base_url) {
            events.push(ev);
        }
    }
    if matched == 0 {
        return None;
    }
    Some(events)
}

/// 今日会展（datexpo.com）列表卡片规则解析：
/// `<li class='info'> ... <a class='name' href='...' title='...'> ... <p class='time'>YYYY年MM月DD日~MM月DD日</p> ... </li>`
fn parse_datexpo_html(html: &str, base_url: &str) -> Option<Vec<Event>> {
    static LI_RE: OnceLock<Regex> = OnceLock::new();
    static NAME_A_RE: OnceLock<Regex> = OnceLock::new();
    static TIME_P_RE: OnceLock<Regex> = OnceLock::new();

    let li_re = LI_RE.get_or_init(|| {
        Regex::new(r#"(?is)<li\b[^>]*\bclass\s*=\s*(?:"[^"]*\binfo\b[^"]*"|'[^']*\binfo\b[^']*')[^>]*>(.*?)</li>"#).unwrap()
    });
    let name_a_re = NAME_A_RE.get_or_init(|| {
        Regex::new(r#"(?is)<a\b([^>]*\bclass\s*=\s*(?:"[^"]*\bname\b[^"]*"|'[^']*\bname\b[^']*')[^>]*)>(.*?)</a>"#).unwrap()
    });
    let time_p_re = TIME_P_RE.get_or_init(|| {
        Regex::new(r#"(?is)<p\b[^>]*\bclass\s*=\s*(?:"[^"]*\btime\b[^"]*"|'[^']*\btime\b[^']*')[^>]*>(.*?)</p>"#).unwrap()
    });

    let mut matched = 0usize;
    let mut events = Vec::new();
    for li in li_re.captures_iter(html) {
        matched += 1;
        let card = &li[1];
        let Some(ac) = name_a_re.captures(card) else {
            continue;
        };
        let a_attrs = &ac[1];
        let url = extract_attr(href_attr_re(), a_attrs)
            .and_then(|h| resolve_abs_url(base_url, &h))
            .unwrap_or_default();
        let raw_name = extract_attr(title_attr_re(), a_attrs)
            .unwrap_or_else(|| clean_inline_html(&ac[2]));
        let name = clean_inline_html(&raw_name);
        if name.is_empty() {
            continue;
        }
        let Some(tp) = time_p_re.captures(card) else {
            continue;
        };
        let (Some(start_date), end_date) = parse_cn_date_range(&clean_inline_html(&tp[1])) else {
            continue;
        };
        let cover_url = img_tag_re()
            .find(card)
            .and_then(|im| img_attr_re().captures(im.as_str()))
            .and_then(|c| {
                c.get(1)
                    .or_else(|| c.get(2))
                    .or_else(|| c.get(3))
                    .map(|m| m.as_str().to_string())
            })
            .and_then(|s| resolve_abs_url(base_url, &s))
            .unwrap_or_default();

        let raw = json!({
            "name": name,
            "start_date": start_date,
            "end_date": end_date.unwrap_or_default(),
            "url": url,
            "cover_url": cover_url,
        });
        if let Some(ev) = coerce_event(&raw, "datexpo", "C", base_url) {
            events.push(ev);
        }
    }
    if matched == 0 {
        return None;
    }
    Some(events)
}

/// 中国国家博物馆（chnmuseum.cn/zl/）展讯列表规则解析：
/// `<li class="scale_imgs"> <a href="..."> <img src="..."> <div class="hide_title">标题</div> ... 展期 / 地点 </li>`
fn parse_chnmuseum_html(html: &str, base_url: &str, today: NaiveDate) -> Option<Vec<Event>> {
    static LI_RE: OnceLock<Regex> = OnceLock::new();
    static TITLE_RE: OnceLock<Regex> = OnceLock::new();
    static P_RE: OnceLock<Regex> = OnceLock::new();
    static MONTHS_RE: OnceLock<Regex> = OnceLock::new();

    let li_re = LI_RE.get_or_init(|| {
        Regex::new(r#"(?is)<li\b[^>]*\bclass\s*=\s*(?:"[^"]*\bscale_imgs\b[^"]*"|'[^']*\bscale_imgs\b[^']*')[^>]*>(.*?)</li>"#).unwrap()
    });
    let title_re = TITLE_RE.get_or_init(|| {
        Regex::new(r#"(?is)<div\b[^>]*\bclass\s*=\s*(?:"[^"]*\bhide_title\b[^"]*"|'[^']*\bhide_title\b[^']*')[^>]*>(.*?)</div>"#).unwrap()
    });
    let p_re = P_RE.get_or_init(|| Regex::new(r"(?is)<p\b[^>]*>(.*?)</p>").unwrap());
    let months_re = MONTHS_RE.get_or_init(|| Regex::new(r"展期\s*(\d+)\s*个?月").unwrap());

    let mut matched = 0usize;
    let mut events = Vec::new();
    for li in li_re.captures_iter(html) {
        let block = &li[1];
        let Some(t_cap) = title_re.captures(block) else {
            continue;
        };
        let name = clean_inline_html(&t_cap[1]);
        if name.is_empty() {
            continue;
        }
        matched += 1;

        let url = anchor_re()
            .captures(block)
            .and_then(|c| c.get(1).or_else(|| c.get(2)).or_else(|| c.get(3)))
            .and_then(|m| resolve_abs_url(base_url, m.as_str()))
            .unwrap_or_default();
        let cover_url = img_tag_re()
            .find(block)
            .and_then(|im| img_attr_re().captures(im.as_str()))
            .and_then(|c| c.get(1).or_else(|| c.get(2)).or_else(|| c.get(3)))
            .and_then(|m| resolve_abs_url(base_url, m.as_str()))
            .unwrap_or_default();

        let ps: Vec<String> = p_re
            .captures_iter(block)
            .map(|c| clean_inline_html(&c[1]))
            .collect();
        let mut date_text = String::new();
        let mut raw_venue = String::new();
        for pair in ps.chunks(2) {
            if pair.len() < 2 {
                continue;
            }
            if pair[0].contains("展期") {
                date_text = pair[1].clone();
            } else if pair[0].contains("地点") {
                raw_venue = pair[1].clone();
            }
        }
        if date_text.is_empty() || date_text.contains("基本陈列") {
            continue;
        }

        let (start_opt, mut end_opt) = {
            let cn = parse_cn_date_range(&date_text);
            if cn.0.is_some() {
                cn
            } else {
                parse_slash_or_dash_date_range(&date_text)
            }
        };
        let Some(start_date) = start_opt else {
            continue;
        };
        let Ok(sd) = NaiveDate::parse_from_str(&start_date, "%Y-%m-%d") else {
            continue;
        };
        let has_explicit_range = date_text.contains('—')
            || date_text.contains('–')
            || date_text.contains('-')
            || date_text.contains('~')
            || date_text.contains('～')
            || date_text.contains('至');
        if !has_explicit_range {
            if sd.year() < today.year() - 1 {
                continue;
            }
            if let Some(mc) = months_re.captures(&date_text) {
                let months: i64 = mc[1].parse().unwrap_or(3).clamp(1, 24);
                end_opt = Some((sd + Duration::days(months * 30)).format("%Y-%m-%d").to_string());
            } else if date_text.contains('起')
                || date_text.contains("开展")
                || date_text.contains("开幕")
                || date_text.contains("长期")
            {
                let open_end = (today + Duration::days(180)).max(sd);
                end_opt = Some(open_end.format("%Y-%m-%d").to_string());
            }
        }

        let external_city = ["成都", "卡塔尔", "前海", "上海", "深圳", "广州", "杭州", "南京", "西安", "重庆", "苏州", "天津", "长沙", "武汉"]
            .iter()
            .any(|k| raw_venue.contains(k));
        let venue = if raw_venue.is_empty() {
            "中国国家博物馆".to_string()
        } else if external_city || raw_venue.contains("国家博物馆") {
            raw_venue
        } else {
            format!("中国国家博物馆 {raw_venue}")
        };

        let raw = json!({
            "name": name,
            "start_date": start_date,
            "end_date": end_opt.unwrap_or_default(),
            "venue": venue,
            "price_text": "免费（需预约）",
            "is_free": true,
            "url": url,
            "cover_url": cover_url,
        });
        if let Some(ev) = coerce_event(&raw, "chnmuseum", "A", base_url) {
            events.push(ev);
        }
    }
    if matched == 0 {
        return None;
    }
    Some(events)
}

/// 展大人（zhandaren.com）Nuxt SSR 首页卡片规则解析：
/// `<div class="exhibition-item"> ... <img class="item-cover" src="..."> ... <a href="/exhibition/info?id=..."> <div class="item-title">...</div> <div class="item-prop item-time">...</div> <div class="item-cost"><span class="value">...</span></div>`
fn parse_zhandaren_html(html: &str, base_url: &str) -> Option<Vec<Event>> {
    static TITLE_RE: OnceLock<Regex> = OnceLock::new();
    static TIME_RE: OnceLock<Regex> = OnceLock::new();
    static COST_RE: OnceLock<Regex> = OnceLock::new();
    static PROP_RE: OnceLock<Regex> = OnceLock::new();

    let title_re = TITLE_RE.get_or_init(|| {
        Regex::new(r#"(?is)<div\b[^>]*\bclass\s*=\s*(?:"[^"]*\bitem-title\b[^"]*"|'[^']*\bitem-title\b[^']*')[^>]*>(.*?)</div>"#).unwrap()
    });
    let time_re = TIME_RE.get_or_init(|| {
        Regex::new(r#"(?is)<div\b[^>]*\bclass\s*=\s*(?:"[^"]*\bitem-time\b[^"]*"|'[^']*\bitem-time\b[^']*')[^>]*>(.*?)</div>"#).unwrap()
    });
    let cost_re = COST_RE.get_or_init(|| {
        Regex::new(r#"(?is)<div\b[^>]*\bclass\s*=\s*(?:"[^"]*\bitem-cost\b[^"]*"|'[^']*\bitem-cost\b[^']*')[^>]*>(.*?)</div>"#).unwrap()
    });
    let prop_re = PROP_RE.get_or_init(|| {
        Regex::new(r#"(?is)<div\b[^>]*\bclass\s*=\s*(?:"[^"]*\bitem-prop\b[^"]*"|'[^']*\bitem-prop\b[^']*')[^>]*>(.*?)</div>"#).unwrap()
    });

    let chunks: Vec<&str> = html.split(r#"class="exhibition-item""#).skip(1).collect();
    if chunks.is_empty() {
        return None;
    }

    let mut matched = 0usize;
    let mut events = Vec::new();
    for raw_chunk in chunks {
        let mut limit = raw_chunk.len().min(4500);
        while limit > 0 && !raw_chunk.is_char_boundary(limit) {
            limit -= 1;
        }
        let card = &raw_chunk[..limit];
        let Some(t_cap) = title_re.captures(card) else {
            continue;
        };
        let name = clean_inline_html(&t_cap[1]);
        if name.is_empty() {
            continue;
        }
        matched += 1;

        let Some(tm_cap) = time_re.captures(card) else {
            continue;
        };
        let (Some(start_date), end_date) = parse_slash_or_dash_date_range(&clean_inline_html(&tm_cap[1])) else {
            continue;
        };

        let url = anchor_re()
            .captures_iter(card)
            .filter_map(|c| c.get(1).or_else(|| c.get(2)).or_else(|| c.get(3)).map(|m| m.as_str()))
            .find(|h| h.contains("/exhibition/info"))
            .and_then(|h| resolve_abs_url(base_url, h))
            .unwrap_or_default();
        let cover_url = img_tag_re()
            .find(card)
            .and_then(|im| img_attr_re().captures(im.as_str()))
            .and_then(|c| c.get(1).or_else(|| c.get(2)).or_else(|| c.get(3)))
            .and_then(|m| resolve_abs_url(base_url, m.as_str()))
            .unwrap_or_default();
        let price_text = cost_re
            .captures(card)
            .map(|c| clean_inline_html(&c[1]))
            .unwrap_or_default();

        let mut venue = String::new();
        for pc in prop_re.captures_iter(card) {
            let full = pc.get(0).map(|m| m.as_str()).unwrap_or("");
            if full.contains("item-time") || full.contains("item-deadline") {
                continue;
            }
            let txt = clean_inline_html(&pc[1]);
            if !txt.is_empty() && !txt.contains("进行中") && !txt.contains("已结束") {
                venue = txt;
                break;
            }
        }

        let raw = json!({
            "name": name,
            "start_date": start_date,
            "end_date": end_date.unwrap_or_default(),
            "venue": venue,
            "price_text": price_text,
            "url": url,
            "cover_url": cover_url,
        });
        if let Some(ev) = coerce_event(&raw, "zhandaren", "C", base_url) {
            events.push(ev);
        }
    }
    if matched == 0 {
        return None;
    }
    Some(events)
}

/// 若站点属于结构规整的 SSR 模板源，直接确定性解析，免去 LLM 耗时与幻觉；
/// 返回 `None` 时自动回退到原有的 LLM 抽取流程。
pub fn try_parse_structured(
    source_name: &str,
    html: &str,
    base_url: &str,
    today: NaiveDate,
) -> Option<Vec<Event>> {
    match source_name {
        "expo090" => parse_expo090_html(html, base_url),
        "xiudong" => parse_xiudong_html(html, base_url),
        "cnena" => parse_cnena_html(html, base_url),
        "datexpo" => parse_datexpo_html(html, base_url),
        "chnmuseum" => parse_chnmuseum_html(html, base_url, today),
        "zhandaren" => parse_zhandaren_html(html, base_url),
        _ => None,
    }
}

#[cfg(test)]
mod structured_html_tests {
    use super::*;

    fn sample_today() -> NaiveDate {
        NaiveDate::from_ymd_opt(2026, 12, 5).unwrap()
    }

    #[test]
    fn parses_expo090_items_with_ticket_url_and_prices() {
        let html = r#"<html><head><meta name="description" content="---动漫展---北京·IPM展会时间：2026年12月05日" /></head><body>
        <UL class=intitle><I></I><B>北京·IPM综合同人创作交流展</B></UL>展会时间：2026年12月05日<BR>展会地点：北京国家会议中心大屯路甲20号<BR><A href="https://show.bilibili.com/platform/detail.html?id=1007522" target=_blank><B>点击购票：</B>&yen;70(早鸟票)&yen;80(预售票)</A><BR><BR>
        <UL class=intitle><I></I><B>北京·第五人格主题店</B></UL>展会时间：2026年12月11日-2027年01月31日<BR>展会地点：雕刻时光咖啡馆<BR>点击购票：&yen;10(入场券)<BR>
        </body></html>"#;

        let evs = try_parse_structured(
            "expo090",
            html,
            "http://www.090expo.com/news/exnews_7831.html",
            sample_today(),
        )
        .expect("should match expo090 template");
        assert_eq!(evs.len(), 2);
        assert_eq!(evs[0].name, "北京·IPM综合同人创作交流展");
        assert_eq!(evs[0].start_date, "2026-12-05");
        assert_eq!(evs[0].end_date, "2026-12-05");
        assert_eq!(evs[0].venue, "北京国家会议中心大屯路甲20号");
        assert_eq!(evs[0].price_text, "¥70(早鸟票)¥80(预售票)");
        assert_eq!(evs[0].url, "https://show.bilibili.com/platform/detail.html?id=1007522");

        assert_eq!(evs[1].start_date, "2026-12-11");
        assert_eq!(evs[1].end_date, "2027-01-31");
        assert_eq!(evs[1].price_text, "¥10(入场券)");
    }

    #[test]
    fn parses_xiudong_show_items() {
        let html = r#"<div class="list">
        <a href="/event/298329" class="show-item item" data-v-45a60ebc>
          <div class="title">开心麻花《午夜调查局》</div>
          <div class="artist">艺人：开心麻花</div>
          <div class="price">价格：<span>¥100起</span></div>
          <div class="time">时间：2026/12/18 19:30</div>
          <div class="addr"><i class="el-icon-location"></i>[北京]北京·隆福寺A99剧场</div>
        </a></div>"#;

        let evs = try_parse_structured("xiudong", html, "https://www.showstart.com/event/list", sample_today())
            .expect("should match xiudong template");
        assert_eq!(evs.len(), 1);
        assert_eq!(evs[0].name, "开心麻花《午夜调查局》");
        assert_eq!(evs[0].start_date, "2026-12-18");
        assert_eq!(evs[0].price_text, "¥100起");
        assert_eq!(evs[0].venue, "[北京]北京·隆福寺A99剧场");
        assert_eq!(evs[0].url, "https://www.showstart.com/event/298329");
        assert_eq!(evs[0].note, "艺人：开心麻花");
    }

    #[test]
    fn parses_cnena_table_rows_and_strips_suffixes() {
        let html = r#"<table>
        <tr><th>所属行业</th><th>展会名称</th><th>举办时间</th><th>倒计时</th></tr>
        <tr>
          <td><a href="http://www.cnena.com/showroom/list-htm-fid-21.html"><center>数码|消费电子</center></a></td>
          <td><a href="http://www.cnena.com/showroom/bencandy-htm-fid-21-id-48500.html" title="AWE2027中国家电及消费电子博览会【专题】">AWE2027【专题】</a></td>
          <td><a href="http://www.cnena.com/showroom/bencandy-htm-fid-21-id-48500.html"><center>2027-03-17</center></a></td>
          <td><script></script></td>
        </tr></table>"#;

        let evs = try_parse_structured("cnena", html, "http://www.cnena.com/showroom/", sample_today())
            .expect("should match cnena template");
        assert_eq!(evs.len(), 1);
        assert_eq!(evs[0].name, "AWE2027中国家电及消费电子博览会");
        assert_eq!(evs[0].start_date, "2027-03-17");
        assert_eq!(evs[0].category, "C");
        assert_eq!(evs[0].note, "数码|消费电子");
        assert_eq!(
            evs[0].url,
            "http://www.cnena.com/showroom/bencandy-htm-fid-21-id-48500.html"
        );
    }

    #[test]
    fn parses_datexpo_cards_and_clamps_inverted_end_year() {
        let html = r#"<div class="zhlist">
        <li class='info'><div class='djs'>还剩<span>10</span>天</div><a class='img' href='/web/index_89375.html'><img src='https://img.onezh.com/a.jpg' class='img_235'></a><a class='name' target='_blank' href='/web/index_89375.html' title='2026北京教育展'>2026北京教育展</a><p class='time'>2026年12月12日~12月14日</p></li>
        <li class='info'><a class='name' href='/web/index_999.html' title='错年展会'>错年展会</a><p class='time'>2027年02月25日~2026年02月27日</p></li>
        </div>"#;

        let evs = try_parse_structured(
            "datexpo",
            html,
            "https://www.datexpo.com/zhanhui/1_1_0_0_0/0/",
            sample_today(),
        )
        .expect("should match datexpo template");
        assert_eq!(evs.len(), 2);
        assert_eq!(evs[0].name, "2026北京教育展");
        assert_eq!(evs[0].start_date, "2026-12-12");
        assert_eq!(evs[0].end_date, "2026-12-14");
        assert_eq!(evs[0].url, "https://www.datexpo.com/web/index_89375.html");
        assert_eq!(evs[0].cover_url, "https://img.onezh.com/a.jpg");

        assert_eq!(evs[1].start_date, "2027-02-25");
        assert_eq!(evs[1].end_date, "2027-02-25");
    }

    #[test]
    fn parses_chnmuseum_exhibitions_with_ranges_and_open_ended_dates() {
        let html = r#"<ul>
        <li class="scale_imgs"><a href="./lszl/202612/t20261202_1.shtml"><img src="./lszl/202612/p1.jpg" /><div class="hide_layout"><div class="hide_title">万方同乐——中国古代百戏文物展</div><div class="hide_box"><p>展期</p><p>2026年12月2日起对公众展出</p></div><div class="hide_box"><p>地点</p><p>南2展厅</p></div></div></a></li>
        <li class="scale_imgs"><a href="./lszl/202610/t20261008_2.shtml"><img src="./lszl/202610/p2.jpg" /><div class="hide_layout"><div class="hide_title">罗工柳艺术文献展</div><div class="hide_box"><p>展期</p><p>2026年10月1日—2027年3月28日</p></div><div class="hide_box"><p>地点</p><p>北10展厅</p></div></div></a></li>
        <li class="scale_imgs"><a href="./lszl/202610/t20261010_3.shtml"><img src="./lszl/202610/p3.jpg" /><div class="hide_layout"><div class="hide_title">大河之东</div><div class="hide_box"><p>展期</p><p>2026年9月29日开幕，展期3个月</p></div><div class="hide_box"><p>地点</p><p>北8展厅</p></div></div></a></li>
        <li class="scale_imgs"><a href="./ztcl/t1.shtml"><img src="./ztcl/p.jpg" /><div class="hide_layout"><div class="hide_title">古代中国</div><div class="hide_box"><p>展期</p><p>基本陈列（常设）</p></div><div class="hide_box"><p>地点</p><p>北20展厅</p></div></div></a></li>
        <li class="scale_imgs"><a href="./out/t2.shtml"><img src="./out/p.jpg" /><div class="hide_layout"><div class="hide_title">珠玑玉佩</div><div class="hide_box"><p>展期</p><p>2026年11月27日—2027年4月5日</p></div><div class="hide_box"><p>地点</p><p>成都博物馆3楼特展厅</p></div></div></a></li>
        </ul>"#;

        let evs = try_parse_structured("chnmuseum", html, "https://www.chnmuseum.cn/zl/", sample_today())
            .expect("should match chnmuseum template");
        assert_eq!(evs.len(), 4);
        assert_eq!(evs[0].name, "万方同乐——中国古代百戏文物展");
        assert_eq!(evs[0].start_date, "2026-12-02");
        assert!(evs[0].end_date > "2027-01-01".to_string());
        assert_eq!(evs[0].venue, "中国国家博物馆 南2展厅");
        assert_eq!(evs[0].url, "https://www.chnmuseum.cn/zl/lszl/202612/t20261202_1.shtml");

        assert_eq!(evs[1].start_date, "2026-10-01");
        assert_eq!(evs[1].end_date, "2027-03-28");

        assert_eq!(evs[2].start_date, "2026-09-29");
        assert_eq!(evs[2].end_date, "2026-12-28");

        assert_eq!(evs[3].venue, "成都博物馆3楼特展厅");
    }

    #[test]
    fn parses_zhandaren_exhibition_cards() {
        let html = r#"<div class="list">
        <div class="exhibition-item" data-v-7984d31e><div class="item-image"><a href="/exhibition/info?id=S01KSER"><img class="item-cover" src="https://img.zdrcdn.com/a.jpg"></a></div><a href="/exhibition/info?id=S01KSER"><div class="item-info"><div class="item-title">2026全球智能制造与电子产品博览会（AIE）</div><div class="item-prop item-time"><span>2026/12/03 ~ 12/05</span></div><div class="item-extras"><div class="item-cost"><span class="value">免费</span></div></div></div></a></div>
        </div>"#;

        let evs = try_parse_structured("zhandaren", html, "https://www.zhandaren.com/", sample_today())
            .expect("should match zhandaren template");
        assert_eq!(evs.len(), 1);
        assert_eq!(evs[0].name, "2026全球智能制造与电子产品博览会（AIE）");
        assert_eq!(evs[0].start_date, "2026-12-03");
        assert_eq!(evs[0].end_date, "2026-12-05");
        assert_eq!(evs[0].price_text, "免费");
        assert_eq!(evs[0].url, "https://www.zhandaren.com/exhibition/info?id=S01KSER");
        assert_eq!(evs[0].cover_url, "https://img.zdrcdn.com/a.jpg");
    }

    #[test]
    fn non_matching_html_returns_none_for_llm_fallback() {
        let td = sample_today();
        assert!(try_parse_structured("expo090", "<html><body>nothing</body></html>", "http://x", td).is_none());
        assert!(try_parse_structured("xiudong", "<html><body>nothing</body></html>", "http://x", td).is_none());
        assert!(try_parse_structured("cnena", "<html><body>nothing</body></html>", "http://x", td).is_none());
        assert!(try_parse_structured("datexpo", "<html><body>nothing</body></html>", "http://x", td).is_none());
        assert!(try_parse_structured("chnmuseum", "<html><body>nothing</body></html>", "http://x", td).is_none());
        assert!(try_parse_structured("zhandaren", "<html><body>nothing</body></html>", "http://x", td).is_none());
        assert!(try_parse_structured("bendibao", "<html><body>any</body></html>", "http://x", td).is_none());
    }
}
