//! HTML 源：抓页面原文 → LLM 提取。

use chrono::{Datelike, NaiveDate};
use regex::Regex;
use std::collections::BTreeMap;
use std::sync::OnceLock;

use crate::core::config::normalize_city_name;
use crate::core::fetch::{Fetcher, LogFn};
use crate::core::llm::LLM;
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

pub fn html_to_text(html: &str) -> String {
    if html.is_empty() {
        return String::new();
    }
    let s = script_re().replace_all(html, " ");
    let s = style_re().replace_all(&s, " ");
    let s = noscript_re().replace_all(&s, " ");
    let s = svg_re().replace_all(&s, " ");
    let s = br_re().replace_all(&s, "\n");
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
}

impl HtmlSource {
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
            let chk = fetcher.get(pinned, None, None, false).await;
            if chk.ok && chk.text.len() > 1000 {
                return pinned.to_string();
            }
            (self.log)(&format!(
                "  [警告] expo090 指定文章不可用, 回退到列表页探测: {pinned}"
            ));
        }
        let res = fetcher.get(&self.url, None, None, false).await;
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
                    let chk = fetcher.get(&candidate, None, None, false).await;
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
        let res = fetcher.get(&target, None, None, false).await;
        if !res.ok {
            return ProbeOutcome {
                ok: false,
                status: res.status,
                bytes: 0,
                note: format!("{} | {target}", res.err),
            };
        }
        let text = html_to_text(&res.text);
        let char_len = text.chars().count();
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

    pub async fn fetch(&self, fetcher: &Fetcher, llm: &mut LLM) -> SourceResult {
        let target = self.resolve_url(fetcher).await;
        let res = fetcher.get(&target, None, None, false).await;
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
        let text = html_to_text(&res.text);
        let char_len = text.chars().count();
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
        if lr.truncated {
            note.push_str("（已截断）");
        }
        SourceResult::ok(&self.name, events, note, true, res.text.len())
    }
}
