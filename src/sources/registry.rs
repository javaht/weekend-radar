//! 源注册表 —— 把 config.ini 的一行文本变成可执行的源对象。

use chrono::NaiveDate;
use std::collections::HashSet;

use crate::core::config::{parse_source_row, RadarConfig};
use crate::core::fetch::{Fetcher, LogFn};
use crate::core::llm::LLM;
use crate::sources::base::SourceResult;
use crate::sources::csdnfeed::CsdnFeedSource;
use crate::sources::html_sources::{HtmlSource, ProbeOutcome};
use crate::sources::json_sources::{
    BiliSource, CnccSource, CppSource, CsdnCalendarSource, CsdnSource, DamaiSource, OschinaSource,
};

pub fn category_hint(name: &str) -> &'static str {
    match name {
        "expo090" | "manzhan" | "huodongxing" | "bendibao" | "damai" | "bili" | "lianpu"
        | "huodong" | "xiudong" | "chnmuseum" | "chncpa" | "artron" | "cpp" => "A",
        "gcores" | "taptap" | "indienova" | "oschina" | "segmentfault" | "csdn"
        | "csdncalendar" | "csdnfeed" | "xiaoheihe" | "openatom" => "B",
        "datexpo" | "onezh" | "zhandaren" | "cnena" | "cncc" => "C",
        _ => "A",
    }
}

pub fn known_unavailable_reason(name: &str) -> Option<&'static str> {
    match name {
        "xiaohongshu" => Some("登录墙 + 强反爬, 且原文大量软广"),
        "weibo" => Some("超话流需登录态"),
        _ => None,
    }
}

pub enum SourceKind {
    Unsupported { name: String, reason: String },
    Damai(DamaiSource),
    Bili(BiliSource),
    Cpp(CppSource),
    Cncc(CnccSource),
    Oschina(OschinaSource),
    Csdn(CsdnSource),
    CsdnCalendar(CsdnCalendarSource),
    CsdnFeed(CsdnFeedSource),
    Html(HtmlSource),
}

pub struct ConfiguredSource {
    pub name: String,
    pub enabled: bool,
    pub url: String,
    pub inner: SourceKind,
}

impl ConfiguredSource {
    pub async fn fetch(&self, fetcher: &Fetcher, llm: &mut LLM) -> SourceResult {
        match &self.inner {
            SourceKind::Unsupported { name, reason } => {
                SourceResult::err(name, format!("不支持: {reason}"), false, 0)
            }
            SourceKind::Damai(s) => s.fetch(fetcher).await,
            SourceKind::Bili(s) => s.fetch(fetcher).await,
            SourceKind::Cpp(s) => s.fetch(fetcher).await,
            SourceKind::Cncc(s) => s.fetch(fetcher).await,
            SourceKind::Oschina(s) => s.fetch(fetcher).await,
            SourceKind::Csdn(s) => s.fetch(fetcher).await,
            SourceKind::CsdnCalendar(s) => s.fetch(fetcher, &llm.log).await,
            SourceKind::CsdnFeed(s) => s.fetch(fetcher, llm).await,
            SourceKind::Html(s) => s.fetch(fetcher, llm).await,
        }
    }

    pub async fn probe(&self, fetcher: &Fetcher, llm: &mut LLM) -> ProbeOutcome {
        match &self.inner {
            SourceKind::Html(s) => s.probe(fetcher).await,
            SourceKind::CsdnFeed(s) => s.probe(fetcher).await,
            _ => {
                let res = self.fetch(fetcher, llm).await;
                let note = if res.ok {
                    format!("{} 条 {}", res.count, res.note).trim().to_string()
                } else {
                    res.err
                };
                ProbeOutcome {
                    ok: res.ok,
                    status: if res.ok { 200 } else { 0 },
                    bytes: res.raw_bytes,
                    note,
                }
            }
        }
    }
}

pub fn build_sources(
    cfg: &RadarConfig,
    today: NaiveDate,
    window_end: NaiveDate,
    log: &LogFn,
    include_disabled: bool,
    only: Option<&HashSet<String>>,
) -> Vec<ConfiguredSource> {
    let extra = cfg.sections.get("extra").cloned().unwrap_or_default();
    let mut sources = Vec::new();

    for (raw_name, val) in &cfg.sources.items {
        let name = raw_name.trim().to_lowercase();
        if let Some(filter) = only {
            if !filter.contains(&name) {
                continue;
            }
        }
        if let Some(reason) = known_unavailable_reason(&name) {
            sources.push(ConfiguredSource {
                name: name.clone(),
                enabled: false,
                url: String::new(),
                inner: SourceKind::Unsupported {
                    name,
                    reason: reason.to_string(),
                },
            });
            continue;
        }
        let Some(parsed) = parse_source_row(val) else {
            log(&format!("  [警告] [sources] {name} 配置格式错误, 跳过: {val:?}"));
            continue;
        };
        if !parsed.enabled && !include_disabled {
            continue;
        }
        let url = parsed.url.clone();
        let cat = category_hint(&name).to_string();

        let inner = if parsed.kind == "J" {
            match name.as_str() {
                "damai" => SourceKind::Damai(DamaiSource::new(&url, &extra)),
                "bili" => SourceKind::Bili(BiliSource::new(&url, &extra)),
                "cpp" => SourceKind::Cpp(CppSource::new(&url, &extra)),
                "cncc" => SourceKind::Cncc(CnccSource { url: url.clone() }),
                "oschina" => SourceKind::Oschina(OschinaSource::new(&url, &extra)),
                "csdn" => SourceKind::Csdn(CsdnSource::new(&url, &extra)),
                "csdncalendar" => SourceKind::CsdnCalendar(CsdnCalendarSource::new(&extra)),
                _ => SourceKind::Unsupported {
                    name: name.clone(),
                    reason: "未实现该 JSON 源".into(),
                },
            }
        } else if parsed.kind == "H" {
            if name == "csdnfeed" {
                SourceKind::CsdnFeed(CsdnFeedSource::new(&extra, today, window_end, log.clone()))
            } else {
                SourceKind::Html(HtmlSource {
                    name: name.clone(),
                    url: url.clone(),
                    extra_cfg: extra.clone(),
                    today,
                    window_end,
                    log: log.clone(),
                    default_category: cat,
                    is_expo090: name == "expo090",
                    ua_override: cfg.source_ua(&name),
                })
            }
        } else {
            SourceKind::Unsupported {
                name: name.clone(),
                reason: "站点地图模式仅做链接发现, 未实现".into(),
            }
        };

        sources.push(ConfiguredSource {
            name,
            enabled: parsed.enabled,
            url,
            inner,
        });
    }
    sources
}
