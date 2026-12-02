//! CSDN 业界频道文章源：转载 bot 分页发现 + LLM 标题过滤 + 详情页提取。

use chrono::NaiveDate;
use regex::Regex;
use serde_json::Value;
use std::collections::{BTreeMap, HashSet};
use std::sync::OnceLock;

use crate::core::config::normalize_city_name;
use crate::core::fetch::{Fetcher, LogFn};
use crate::core::llm::LLM;
use crate::sources::base::{coerce_event, extract_initial_state, SourceResult};
use crate::sources::html_sources::{html_to_text, ProbeOutcome};

fn list_item_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r#"(?s)href="([^"]*?/article/details/(\d+))"[^>]*>\s*(?:<span[^>]*>.*?</span>\s*)?([^<]{2,150})\s*</a>.*?class="date"[^>]*>([^<]{4,20})<"#).unwrap()
    })
}

fn json_arr_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?s)\[.*\]").unwrap())
}

pub struct CsdnFeedSource {
    pub list_pages: usize,
    pub city_name: String,
    pub today: NaiveDate,
    pub window_end: NaiveDate,
    pub log: LogFn,
}

impl CsdnFeedSource {
    const BOT: &'static str = "weixin_51159214";
    const SITE: &'static str = "https://www.csdn.net";

    pub fn new(
        cfg: &BTreeMap<String, String>,
        today: NaiveDate,
        window_end: NaiveDate,
        log: LogFn,
    ) -> Self {
        let list_pages = cfg
            .get("csdnfeed_pages")
            .and_then(|s| s.parse::<usize>().ok())
            .unwrap_or(3)
            .max(1);
        let city_name = normalize_city_name(cfg.get("city").map(|s| s.as_str()).unwrap_or("北京"));
        Self {
            list_pages,
            city_name,
            today,
            window_end,
            log,
        }
    }

    async fn discover(&self, fetcher: &Fetcher) -> Result<Vec<(String, String, String)>, String> {
        let mut items = Vec::new();
        for page in 1..=self.list_pages {
            let url = format!("https://blog.csdn.net/{}/article/list/{page}", Self::BOT);
            let res = fetcher
                .get(&url, None, Some(&[("Referer", "https://blog.csdn.net/")]), false)
                .await;
            if !res.ok {
                if page == 1 {
                    return Err(if res.err.is_empty() {
                        format!("HTTP {}", res.status)
                    } else {
                        res.err
                    });
                }
                break;
            }
            let mut batch_cnt = 0usize;
            for cap in list_item_re().captures_iter(&res.text) {
                items.push((
                    cap[2].to_string(),
                    cap[4].trim().to_string(),
                    cap[3].trim().to_string(),
                ));
                batch_cnt += 1;
            }
            if batch_cnt == 0 {
                if page == 1 {
                    return Err("列表页未解析出条目(页面结构可能已改版)".into());
                }
                break;
            }
        }
        Ok(items)
    }

    async fn filter_candidates(
        &self,
        items: &[(String, String, String)],
        llm: &mut LLM,
    ) -> Result<Vec<(String, String, String)>, String> {
        let lines: Vec<String> = items.iter().map(|(_, d, t)| format!("{d} | {t}")).collect();
        let body = lines.join("\n");
        let system = format!(
            "你是文章分类器。输入是 CSDN 业界频道文章列表「发布日期 | 标题」。\n\
             只输出 JSON 数组, 不要解释。\n\
             任务: 挑出属于【线下/线上活动预告或报名】的条目——\
             技术沙龙、Meetup、开发者大会、峰会、Workshop、赛事、直播预告、训练营等。\n\
             排除: 产品软文、品牌推广、选购指南、行情分析、新闻评论、招聘广告。\n\
             特别注意: 若标题明确标注了外地城市站（如上海站/广州站/深圳站等）且不含当前目标城市【{}】，也必须排除。\n\
             拿不准的宁可排除。输出被选中条目的标题原文: [\"标题1\",\"标题2\"]。\
             没有一条符合就输出 []。",
            self.city_name
        );
        let prompt = format!("文章列表共 {} 条:\n{body}", lines.len());
        let res = llm.complete(&prompt, &system).await;
        if !res.ok {
            return Err(format!("LLM 过滤失败: {}", res.err));
        }
        let text = res.text.trim();
        let Some(m) = json_arr_re().find(text) else {
            let preview: String = text.chars().take(120).collect();
            return Err(format!("LLM 过滤输出无法解析: {preview:?}"));
        };
        let Ok(Value::Array(arr)) = serde_json::from_str::<Value>(m.as_str()) else {
            let preview: String = text.chars().take(120).collect();
            return Err(format!("LLM 过滤输出不是合法 JSON: {preview:?}"));
        };
        let picked: HashSet<String> = arr
            .into_iter()
            .filter_map(|v| v.as_str().map(|s| s.trim().to_string()))
            .collect();
        Ok(items
            .iter()
            .filter(|(_, _, t)| picked.contains(t))
            .cloned()
            .collect())
    }

    async fn fetch_detail(&self, fetcher: &Fetcher, aid: &str, date: &str) -> Result<String, String> {
        let date_prefix: String = date.chars().take(10).collect();
        let www_url = format!("{}/article/{date_prefix}/{aid}", Self::SITE);
        let res = fetcher
            .get(&www_url, None, Some(&[("Referer", "https://www.csdn.net/")]), false)
            .await;
        if res.ok {
            let content = extract_initial_state(&res.text)
                .and_then(|st| {
                    st.get("pageData")?
                        .get("data")?
                        .get("blog-article-content")?
                        .get("content")?
                        .as_str()
                        .map(String::from)
                });
            if let Some(c) = content {
                if !c.is_empty() {
                    return Ok(html_to_text(&c));
                }
            }
            return Err("详情页 SSR 无正文(结构可能已改版)".into());
        }
        let blog_url = format!("https://blog.csdn.net/{}/article/details/{aid}", Self::BOT);
        let res2 = fetcher
            .get(&blog_url, None, Some(&[("Referer", "https://blog.csdn.net/")]), false)
            .await;
        if res2.ok && res2.text.len() > 5000 {
            let text = html_to_text(&res2.text);
            if text.chars().count() > 200 {
                return Ok(text);
            }
        }
        Err(if res.err.is_empty() {
            format!("HTTP {}", res.status)
        } else {
            res.err
        })
    }

    pub async fn probe(&self, fetcher: &Fetcher) -> ProbeOutcome {
        match self.discover(fetcher).await {
            Ok(items) => {
                let sample = items
                    .iter()
                    .take(2)
                    .map(|(_, _, t)| t.as_str())
                    .collect::<Vec<_>>()
                    .join(" / ");
                let preview: String = sample.chars().take(60).collect();
                ProbeOutcome {
                    ok: !items.is_empty(),
                    status: 200,
                    bytes: items.len(),
                    note: format!("列表 {} 条, 例: {preview}", items.len()),
                }
            }
            Err(e) => ProbeOutcome {
                ok: false,
                status: 0,
                bytes: 0,
                note: e,
            },
        }
    }

    pub async fn fetch(&self, fetcher: &Fetcher, llm: &mut LLM) -> SourceResult {
        let items = match self.discover(fetcher).await {
            Ok(v) => v,
            Err(e) => return SourceResult::err("csdnfeed", e, false, 0),
        };
        let raw_cnt = items.len();
        let hits = match self.filter_candidates(&items, llm).await {
            Ok(v) => v,
            Err(e) => return SourceResult::err("csdnfeed", e, true, 0),
        };
        (self.log)(&format!(
            "  [i] csdnfeed: {raw_cnt} 篇文章, LLM 挑出 {} 篇疑似活动预告",
            hits.len()
        ));
        if hits.is_empty() {
            return SourceResult::ok(
                "csdnfeed",
                vec![],
                format!("列表 {raw_cnt} 篇, 无活动预告类"),
                true,
                0,
            );
        }

        let mut events = Vec::new();
        for (aid, date, title) in &hits {
            let text = match self.fetch_detail(fetcher, aid, date).await {
                Ok(t) => t,
                Err(e) => {
                    let preview: String = title.chars().take(30).collect();
                    (self.log)(&format!("  [警告] csdnfeed 详情失败 {preview}: {e}"));
                    continue;
                }
            };
            if text.is_empty() {
                continue;
            }
            let date_prefix: String = date.chars().take(10).collect();
            let decl_url = format!("{}/article/{date_prefix}/{aid}", Self::SITE);
            let lr = llm
                .extract_events(
                    &text,
                    "csdnfeed",
                    &self.today.format("%Y-%m-%d").to_string(),
                    &self.window_end.format("%Y-%m-%d").to_string(),
                    "B",
                    &decl_url,
                )
                .await;
            if !lr.ok {
                let preview: String = title.chars().take(30).collect();
                (self.log)(&format!("  [警告] csdnfeed 提取失败 {preview}: {}", lr.err));
                continue;
            }
            for raw_ev in &lr.items {
                if let Some(ev) = coerce_event(raw_ev, "csdnfeed", "B", &decl_url) {
                    events.push(ev);
                }
            }
        }

        SourceResult::ok(
            "csdnfeed",
            events.clone(),
            format!("列表 {raw_cnt} 篇 → 命中 {} 篇 → 抽出 {} 条", hits.len(), events.len()),
            true,
            0,
        )
    }
}
