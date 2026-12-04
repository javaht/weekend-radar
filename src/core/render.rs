//! 报告渲染 —— Markdown 日报、纯文本推送、手机端流式卡片、本周末精选速览。

use chrono::{Datelike, Duration, NaiveDate};
use std::collections::{HashMap, HashSet};

use crate::core::genre::{genre_label, genre_of_rich};
use crate::core::geo::{amap_search_url, is_indoor_event};
use crate::core::models::Event;
use crate::core::planner::suggest_weekend_combo_for_day;
use crate::core::store::{DiffReport, SourceHealthReport, SourceStat};
use crate::core::timerange::{event_weekend_dates, parse_date};
use crate::core::weather::{summarize_weekend_weather, WeatherDay};

pub const LONG_RUN_DAYS: i64 = 7;

fn weekday_cn(d: NaiveDate) -> &'static str {
    match d.weekday().num_days_from_monday() {
        0 => "一",
        1 => "二",
        2 => "三",
        3 => "四",
        4 => "五",
        5 => "六",
        _ => "日",
    }
}

#[derive(Clone, Debug)]
pub struct RenderMeta {
    pub city: String,
    pub engine: String,
    pub has_baseline: bool,
    pub weather_map: HashMap<String, WeatherDay>,
    pub llm_desc: String,
    pub llm_calls: usize,
    pub llm_truncated: bool,
    pub public_url: String,
}

impl Default for RenderMeta {
    fn default() -> Self {
        Self {
            city: "北京".to_string(),
            engine: "抓取 + LLM 提取 / SQLite 差分".to_string(),
            has_baseline: false,
            weather_map: HashMap::new(),
            llm_desc: "未使用".to_string(),
            llm_calls: 0,
            llm_truncated: false,
            public_url: String::new(),
        }
    }
}

pub struct Layout {
    pub weekend: Vec<(String, Vec<Event>)>,
    pub weekend_dates: Vec<Vec<String>>,
    pub longrun: Vec<Event>,
    pub unplaced: Vec<Event>,
    pub expo: Vec<Event>,
    pub urgent: Vec<(i64, Event)>,
}

pub fn build_layout(
    events: &[Event],
    groups: &[(NaiveDate, Vec<NaiveDate>)],
    today: NaiveDate,
    window_days: i64,
) -> Layout {
    let yr = today.year();
    let mut longrun = Vec::new();
    let mut longrun_keys: HashSet<(String, String, String)> = HashSet::new();

    for ev in events {
        if ev.category == "C" {
            continue;
        }
        let sd = parse_date(&ev.start_date, Some(yr));
        let ed = parse_date(&ev.end_date, Some(yr)).or(sd);
        if let (Some(s), Some(e)) = (sd, ed) {
            if (e - s).num_days() >= LONG_RUN_DAYS {
                longrun_keys.insert((ev.name_norm(), ev.start_date.clone(), ev.end_date.clone()));
                longrun.push(ev.clone());
            }
        }
    }

    let mut by_group: HashMap<NaiveDate, Vec<Event>> =
        groups.iter().map(|(sat, _)| (*sat, Vec::new())).collect();
    let mut unplaced = Vec::new();

    for ev in events {
        if ev.category == "C" {
            continue;
        }
        let k = (ev.name_norm(), ev.start_date.clone(), ev.end_date.clone());
        if longrun_keys.contains(&k) {
            continue;
        }
        let sd = parse_date(&ev.start_date, Some(yr));
        let ed = parse_date(&ev.end_date, Some(yr)).or(sd);
        let keys = event_weekend_dates(sd, ed, today, window_days);
        if keys.is_empty() {
            unplaced.push(ev.clone());
            continue;
        }
        for sat in keys {
            if let Some(bucket) = by_group.get_mut(&sat) {
                bucket.push(ev.clone());
            }
        }
    }

    let mut weekend = Vec::new();
    let mut weekend_dates = Vec::new();
    for (sat, dates) in groups {
        let mut items = by_group.remove(sat).unwrap_or_default();
        items.sort_by(|a, b| {
            a.start_date
                .cmp(&b.start_date)
                .then_with(|| {
                    let fa = if a.is_free == Some(true) { 0 } else { 1 };
                    let fb = if b.is_free == Some(true) { 0 } else { 1 };
                    fa.cmp(&fb)
                })
                .then_with(|| a.name.cmp(&b.name))
        });
        let label = dates
            .iter()
            .map(|d| format!("{}/{}（{}）", d.month(), d.day(), weekday_cn(*d)))
            .collect::<Vec<_>>()
            .join(" · ");
        weekend.push((label, items));
        weekend_dates.push(
            dates
                .iter()
                .map(|d| d.format("%Y-%m-%d").to_string())
                .collect(),
        );
    }

    longrun.sort_by(|a, b| a.start_date.cmp(&b.start_date));

    let mut expo: Vec<Event> = events.iter().filter(|e| e.category == "C").cloned().collect();
    expo.sort_by(|a, b| a.start_date.cmp(&b.start_date).then_with(|| a.name.cmp(&b.name)));

    let mut urgent = Vec::new();
    for ev in events {
        if ev.deadline.is_empty() {
            continue;
        }
        if let Some(d) = parse_date(&ev.deadline, Some(yr)) {
            let n = (d - today).num_days();
            if (0..=3).contains(&n) {
                urgent.push((n, ev.clone()));
            }
        }
    }
    urgent.sort_by_key(|(n, _)| *n);

    Layout {
        weekend,
        weekend_dates,
        longrun,
        unplaced,
        expo,
        urgent,
    }
}

fn header_line(today: NaiveDate, window_days: i64) -> String {
    let win_end = today + Duration::days(window_days);
    format!(
        "运行日：{}（周{}）｜时间窗：{} → {}（{} 天）",
        today.format("%Y-%m-%d"),
        weekday_cn(today),
        today.format("%Y-%m-%d"),
        win_end.format("%Y-%m-%d"),
        window_days
    )
}

fn t_date(s: &str) -> String {
    let t = s.trim();
    if t.len() >= 10 && t.as_bytes()[4] == b'-' {
        t[5..].to_string()
    } else {
        t.to_string()
    }
}

fn t_span(ev: &Event) -> String {
    if !ev.end_date.is_empty() && ev.end_date != ev.start_date {
        format!("{} ~ {}", t_date(&ev.start_date), t_date(&ev.end_date))
    } else {
        t_date(&ev.start_date)
    }
}

fn t_price(ev: &Event) -> String {
    if ev.is_free == Some(true) {
        return "免费".to_string();
    }
    if !ev.price_text.is_empty() {
        return ev.price_text.clone();
    }
    if ev.is_free == Some(false) {
        return "收费（价格待核实）".to_string();
    }
    "待核实".to_string()
}

fn md_price(ev: &Event) -> String {
    if ev.is_free == Some(true) {
        return "**免费**".to_string();
    }
    t_price(ev)
}

fn md_cell(s: &str) -> String {
    let t = s.replace('|', "｜").replace('\n', " ");
    let trimmed = t.trim();
    if trimmed.is_empty() {
        "—".to_string()
    } else {
        trimmed.to_string()
    }
}

fn md_link(ev: &Event) -> String {
    if ev.url.is_empty() {
        if ev.source.is_empty() {
            "—".to_string()
        } else {
            ev.source.clone()
        }
    } else {
        let lbl = if ev.source.is_empty() {
            "链接"
        } else {
            ev.source.as_str()
        };
        format!("[{lbl}]({})", ev.url)
    }
}

fn diff_lines(diff: &DiffReport, meta: &RenderMeta, md: bool) -> Vec<String> {
    let mut lines = Vec::new();
    if diff.new.is_empty() && diff.changed.is_empty() && diff.gone.is_empty() {
        if meta.has_baseline {
            lines.push(if md {
                "_与上一轮相比无变化。_".into()
            } else {
                "与上一轮相比无变化。".into()
            });
        } else {
            lines.push(if md {
                "_首次运行，无对比基线。_".into()
            } else {
                "首次运行，无对比基线。".into()
            });
        }
        return lines;
    }

    if !diff.new.is_empty() {
        lines.push(if md {
            format!("**NEW（{}）**", diff.new.len())
        } else {
            format!("NEW（{}）", diff.new.len())
        });
        for ev in &diff.new {
            let d = if md {
                ev.start_date.clone()
            } else {
                t_date(&ev.start_date)
            };
            let v = if ev.venue.is_empty() { "—" } else { ev.venue.as_str() };
            lines.push(format!("- {d} ｜ {} ｜ {v}", ev.name));
        }
        lines.push(String::new());
    }

    if !diff.changed.is_empty() {
        lines.push(if md {
            format!("**变化（{}）**", diff.changed.len())
        } else {
            format!("变化（{}）", diff.changed.len())
        });
        for c in &diff.changed {
            let mut detail = Vec::new();
            if c.kind.contains("改地址") {
                detail.push(format!(
                    "地址 {} → {}",
                    if c.old_venue.is_empty() { "—" } else { &c.old_venue },
                    if c.event.venue.is_empty() { "—" } else { &c.event.venue }
                ));
            }
            if c.kind.contains("改价") {
                detail.push(format!(
                    "价格 {} → {}",
                    if c.old_price.is_empty() { "—" } else { &c.old_price },
                    if c.event.price_text.is_empty() { "—" } else { &c.event.price_text }
                ));
            }
            if c.kind.contains("改期") {
                detail.push(format!(
                    "日期 {} → {}",
                    if c.old_start.is_empty() { "—" } else { &c.old_start },
                    if c.event.start_date.is_empty() { "—" } else { &c.event.start_date }
                ));
            }
            lines.push(format!("- [{}] {}：{}", c.kind, c.event.name, detail.join("；")));
        }
        lines.push(String::new());
    }

    if !diff.gone.is_empty() {
        lines.push(if md {
            format!("**取消/下架（{}）**", diff.gone.len())
        } else {
            format!("取消/下架（{}）", diff.gone.len())
        });
        for row in &diff.gone {
            let raw_d = if row.start_date.is_empty() { "—" } else { &row.start_date };
            let d = if md { raw_d.to_string() } else { t_date(raw_d) };
            lines.push(format!("- {d} ｜ {}", row.name));
        }
        lines.push(String::new());
    }
    if !diff.pending_urgent.is_empty() {
        lines.push(if md {
            format!("**临近开场疑似变更（{}，待二次确认）**", diff.pending_urgent.len())
        } else {
            format!("临近开场疑似变更（{}，待二次确认）", diff.pending_urgent.len())
        });
        for c in &diff.pending_urgent {
            lines.push(format!("- [{}] {}", c.kind, c.event.name));
        }
        lines.push(String::new());
    }
    lines
}

pub fn render(
    events: &[Event],
    groups: &[(NaiveDate, Vec<NaiveDate>)],
    today: NaiveDate,
    window_days: i64,
    diff: &DiffReport,
    source_stats: &[SourceStat],
    meta: &RenderMeta,
) -> String {
    let lay = build_layout(events, groups, today, window_days);
    let city = if meta.city.is_empty() { "北京" } else { meta.city.as_str() };
    let mut out = Vec::new();
    out.push(format!("# {city}周末活动雷达 · {}", today.format("%Y-%m-%d")));
    out.push(String::new());
    out.push(format!("> {}", header_line(today, window_days)));
    out.push("> 标注：★ 有实物（周边/集章/赠品/纸质证明/管饭）".into());
    out.push(format!("> 生成方式：{}", meta.engine));
    out.push(String::new());

    for (idx, (label, items)) in lay.weekend.iter().enumerate() {
        let w_dates = lay.weekend_dates.get(idx).map(|v| v.as_slice()).unwrap_or(&[]);
        let w_sum = summarize_weekend_weather(w_dates, &meta.weather_map);
        let w_suffix = w_sum
            .map(|w| format!(" ｜ {}", w.summary))
            .unwrap_or_default();
        out.push(format!("## W{} · {label}{w_suffix}", idx + 1));
        out.push(String::new());
        if items.is_empty() {
            out.push("_本周末无检索到符合条件的活动。_".into());
            out.push(String::new());
            continue;
        }
        let show_goods = items.iter().any(|ev| ev.has_goods == Some(true));
        let show_deadline = items.iter().any(|ev| !ev.deadline.is_empty());
        let mut headers = vec!["日期", "活动", "地点", "费用"];
        if show_goods {
            headers.push("实物★");
        }
        if show_deadline {
            headers.push("报名截止⚠️");
        }
        headers.push("一句话看点");
        headers.push("来源");
        out.push(format!("| {} |", headers.join(" | ")));
        out.push(format!(
            "|{}|",
            headers.iter().map(|_| "---").collect::<Vec<_>>().join("|")
        ));
        for ev in items {
            let mut cells = vec![
                md_cell(&t_date(&ev.start_date)),
                md_cell(&ev.name),
                md_cell(&ev.venue),
                md_price(ev),
            ];
            if show_goods {
                cells.push(if ev.has_goods == Some(true) { "★".into() } else { String::new() });
            }
            if show_deadline {
                cells.push(md_cell(&ev.deadline));
            }
            cells.push(md_cell(&ev.note));
            cells.push(md_link(ev));
            out.push(format!("| {} |", cells.join(" | ")));
        }
        out.push(String::new());
    }

    if !lay.longrun.is_empty() {
        out.push("## 持续展出中（这周末也能去，非周末限定）".into());
        out.push(String::new());
        let show_goods_lr = lay.longrun.iter().any(|ev| ev.has_goods == Some(true));
        let mut headers = vec!["展期", "活动", "地点", "费用"];
        if show_goods_lr {
            headers.push("实物★");
        }
        headers.push("来源");
        out.push(format!("| {} |", headers.join(" | ")));
        out.push(format!(
            "|{}|",
            headers.iter().map(|_| "---").collect::<Vec<_>>().join("|")
        ));
        for ev in &lay.longrun {
            let mut cells = vec![
                md_cell(&t_span(ev)),
                md_cell(&ev.name),
                md_cell(&ev.venue),
                md_price(ev),
            ];
            if show_goods_lr {
                cells.push(if ev.has_goods == Some(true) { "★".into() } else { String::new() });
            }
            cells.push(md_link(ev));
            out.push(format!("| {} |", cells.join(" | ")));
        }
        out.push(String::new());
    }

    if !lay.unplaced.is_empty() {
        out.push("## 其他（日期未能归入周末）".into());
        out.push(String::new());
        out.push("| 日期 | 活动 | 地点 | 费用 | 来源 |".into());
        out.push("|---|---|---|---|---|".into());
        for ev in lay.unplaced.iter().take(20) {
            out.push(format!(
                "| {} | {} | {} | {} | {} |",
                md_cell(&ev.start_date),
                md_cell(&ev.name),
                md_cell(&ev.venue),
                md_price(ev),
                md_link(ev)
            ));
        }
        out.push(String::new());
    }

    out.push("## 博览会速览（B2B 为主）".into());
    out.push(String::new());
    if lay.expo.is_empty() {
        out.push("_本轮未检索到博览会条目。_".into());
        out.push(String::new());
    } else {
        out.push("| 日期 | 博览会 | 地点 | 费用/预约 | 周末属性 | 一句话看点 |".into());
        out.push("|---|---|---|---|---|---|".into());
        for ev in &lay.expo {
            let span = if !ev.end_date.is_empty() && ev.end_date != ev.start_date {
                format!("{} ~ {}", ev.start_date, ev.end_date)
            } else {
                ev.start_date.clone()
            };
            let wk = if ev.extra.has_weekend == Some(true) {
                "★周末场"
            } else {
                "无周末场"
            };
            out.push(format!(
                "| {} | {} | {} | {} | {} | {} |",
                md_cell(&span),
                md_cell(&ev.name),
                md_cell(&ev.venue),
                md_price(ev),
                wk,
                md_cell(&ev.note)
            ));
        }
        out.push(String::new());
    }
    out.push("> B2B 预登记一律走官网，不要用搜博网、聚展网、去展网等第三方中介链接。".into());
    out.push(String::new());

    out.push("## 截止提醒（3 天内）".into());
    out.push(String::new());
    if lay.urgent.is_empty() {
        out.push("_3 天内无临近截止项。_".into());
    } else {
        out.push("| 剩 | 事项 | 说明 |".into());
        out.push("|---|---|---|".into());
        for (n, ev) in &lay.urgent {
            out.push(format!(
                "| {n} 天 | **{}** | {} |",
                md_cell(&ev.name),
                md_cell(&ev.deadline)
            ));
        }
    }
    out.push(String::new());

    out.push("## 新增与变化".into());
    out.push(String::new());
    out.extend(diff_lines(diff, meta, true));

    out.push("## 本次抓取统计".into());
    out.push(String::new());
    out.push("| 源 | 状态 | 抓到条数 | 备注 |".into());
    out.push("|---|---|---|---|".into());
    for s in source_stats {
        let status = if s.ok { "✅" } else { "❌ 失败" };
        let remark = if !s.err.is_empty() { &s.err } else { &s.note };
        out.push(format!("| {} | {status} | {} | {} |", s.name, s.count, md_cell(remark)));
    }
    out.push(String::new());
    out.push(format!(
        "LLM：{}，调用 {} 次{}",
        meta.llm_desc,
        meta.llm_calls,
        if meta.llm_truncated { "，**有截断**" } else { "" }
    ));
    out.push(String::new());
    out.join("\n")
}

fn t_join(parts: &[&str], sep: &str) -> String {
    parts
        .iter()
        .copied()
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(sep)
}

fn t_event(ev: &Event, show_deadline: bool) -> String {
    let mut lines = Vec::new();
    let title_name = if ev.name.is_empty() { "（未命名）" } else { ev.name.as_str() };
    lines.push(t_join(&[&t_span(ev), title_name], " "));
    let price = t_price(ev);
    let goods = if ev.has_goods == Some(true) { "★" } else { "" };
    let dl = if show_deadline && !ev.deadline.is_empty() {
        format!("截止 {}", t_date(&ev.deadline))
    } else {
        String::new()
    };
    let tail = t_join(&[&ev.venue, &price, goods, &dl, &ev.note], " ｜ ");
    if !tail.is_empty() {
        lines.push(format!("    {tail}"));
    }
    if !ev.url.is_empty() {
        lines.push(format!("    {}", ev.url));
    }
    lines.join("\n")
}

pub fn render_text(
    events: &[Event],
    groups: &[(NaiveDate, Vec<NaiveDate>)],
    today: NaiveDate,
    window_days: i64,
    diff: &DiffReport,
    source_stats: &[SourceStat],
    meta: &RenderMeta,
) -> String {
    let lay = build_layout(events, groups, today, window_days);
    let city = if meta.city.is_empty() { "北京" } else { meta.city.as_str() };
    let mut out = Vec::new();
    out.push(format!("{city}周末活动雷达 · {}", today.format("%Y-%m-%d")));
    out.push(header_line(today, window_days));
    if let Some(w1_dates) = lay.weekend_dates.first() {
        if let Some(w) = summarize_weekend_weather(w1_dates, &meta.weather_map) {
            out.push(format!("本周末天气：{}", w.summary));
        }
    }
    out.push("标注：★ 有实物（周边/集章/赠品/纸质证明/管饭）".into());
    out.push(String::new());

    for (idx, (label, items)) in lay.weekend.iter().enumerate() {
        out.push(format!("【W{}】{label}", idx + 1));
        out.push(String::new());
        if items.is_empty() {
            out.push("本周末无检索到符合条件的活动。".into());
            out.push(String::new());
            continue;
        }
        for ev in items {
            out.push(t_event(ev, true));
        }
        out.push(String::new());
    }

    if !lay.longrun.is_empty() {
        out.push("【持续展出中】这周末也能去，非周末限定".into());
        out.push(String::new());
        for ev in &lay.longrun {
            out.push(t_join(&[&t_span(ev), &ev.name], " "));
            let price = t_price(ev);
            let goods = if ev.has_goods == Some(true) { "★" } else { "" };
            let tail = t_join(&[&ev.venue, &price, goods], " ｜ ");
            if !tail.is_empty() {
                out.push(format!("    {tail}"));
            }
            if !ev.url.is_empty() {
                out.push(format!("    {}", ev.url));
            }
        }
        out.push(String::new());
    }

    if !lay.unplaced.is_empty() {
        out.push("【其他】日期未能归入周末".into());
        out.push(String::new());
        for ev in lay.unplaced.iter().take(20) {
            out.push(t_join(&[&t_date(&ev.start_date), &ev.name], " "));
            let price = t_price(ev);
            let tail = t_join(&[&ev.venue, &price], " ｜ ");
            if !tail.is_empty() {
                out.push(format!("    {tail}"));
            }
            if !ev.url.is_empty() {
                out.push(format!("    {}", ev.url));
            }
        }
        out.push(String::new());
    }

    out.push("【博览会速览】B2B 为主".into());
    out.push(String::new());
    if lay.expo.is_empty() {
        out.push("本轮未检索到博览会条目。".into());
        out.push(String::new());
    } else {
        for ev in &lay.expo {
            out.push(t_join(&[&t_span(ev), &ev.name], " "));
            let price = t_price(ev);
            let wk = if ev.extra.has_weekend == Some(true) {
                "★周末场"
            } else {
                "无周末场"
            };
            let tail = t_join(&[&ev.venue, &price, wk, &ev.note], " ｜ ");
            if !tail.is_empty() {
                out.push(format!("    {tail}"));
            }
        }
        out.push(String::new());
    }
    out.push("B2B 预登记一律走官网，不要用搜博网、聚展网、去展网等第三方中介链接。".into());
    out.push(String::new());

    out.push("【截止提醒】3 天内".into());
    out.push(String::new());
    if lay.urgent.is_empty() {
        out.push("3 天内无临近截止项。".into());
    } else {
        for (n, ev) in &lay.urgent {
            out.push(format!("剩 {n} 天 ｜ {} ｜ {}", ev.name, t_date(&ev.deadline)));
        }
    }
    out.push(String::new());

    out.push("【新增与变化】".into());
    out.push(String::new());
    out.extend(diff_lines(diff, meta, false));
    out.push(String::new());

    out.push("【本次抓取统计】".into());
    out.push(String::new());
    for s in source_stats {
        let status = if s.ok { "✅" } else { "❌ 失败" };
        let remark = if !s.err.is_empty() { &s.err } else { &s.note };
        let tail = if remark.is_empty() {
            String::new()
        } else {
            format!(" ｜ {remark}")
        };
        out.push(format!("{} ｜ {status} ｜ {} 条{tail}", s.name, s.count));
    }
    out.push(String::new());
    out.push(format!(
        "LLM：{}，调用 {} 次{}",
        meta.llm_desc,
        meta.llm_calls,
        if meta.llm_truncated { "，有截断" } else { "" }
    ));
    out.push(String::new());
    out.join("\n")
}

fn md_push_event(
    ev: &Event,
    city: &str,
    show_deadline: bool,
    show_date: bool,
    extra_note: Option<&str>,
) -> String {
    let name = if ev.name.is_empty() { "（未命名）" } else { ev.name.as_str() };
    let title = if ev.url.is_empty() {
        name.to_string()
    } else {
        format!("[{name}]({})", ev.url)
    };
    let mut tags = Vec::new();
    if show_date {
        let span = t_span(ev);
        if !span.is_empty() {
            tags.push(format!("📅 {span}"));
        }
    }
    if !ev.venue.is_empty() {
        tags.push(format!("📍 {}", ev.venue));
    }
    let map_url = amap_search_url(city, &ev.venue, &ev.name);
    if !map_url.is_empty() {
        tags.push(format!("[导航]({map_url})"));
    }
    if !ev.price_text.is_empty() || ev.is_free.is_some() {
        tags.push(format!("💰 {}", t_price(ev)));
    }
    if ev.has_goods == Some(true) {
        tags.push("★有实物".to_string());
    }
    if show_deadline && !ev.deadline.is_empty() {
        tags.push(format!("⚠️截止 {}", t_date(&ev.deadline)));
    }
    let note = extra_note.unwrap_or(&ev.note);
    if !note.is_empty() {
        tags.push(note.to_string());
    }
    let mut line = format!("- **{title}**");
    if !tags.is_empty() {
        line.push_str(&format!("\n  > {}", tags.join(" ｜ ")));
    }
    line
}

fn md_push_diff(diff: &DiffReport, city: &str, meta: &RenderMeta) -> Vec<String> {
    let mut out = Vec::new();
    if diff.new.is_empty()
        && diff.changed.is_empty()
        && diff.gone.is_empty()
        && diff.pending_urgent.is_empty()
    {
        if meta.has_baseline {
            out.push("_与上一轮相比无变化。_".into());
        } else {
            out.push("_首次运行，无对比基线。_".into());
        }
        return out;
    }

    if !diff.new.is_empty() {
        out.push(format!("**🔥 NEW 新增（{}）**", diff.new.len()));
        out.push(String::new());
        for ev in diff.new.iter().take(12) {
            out.push(md_push_event(ev, city, false, true, None));
        }
        if diff.new.len() > 12 {
            out.push(format!("> _其余 {} 条新增见 Web 控制台或本地日报_", diff.new.len() - 12));
        }
        out.push(String::new());
    }

    if !diff.changed.is_empty() {
        out.push(format!("**🔄 变更提醒（{}）**", diff.changed.len()));
        out.push(String::new());
        for c in &diff.changed {
            let name = if c.event.name.is_empty() { "（未命名）" } else { c.event.name.as_str() };
            let title = if c.event.url.is_empty() {
                name.to_string()
            } else {
                format!("[{name}]({})", c.event.url)
            };
            let mut details = Vec::new();
            if c.kind.contains("改地址") {
                details.push(format!(
                    "📍 地址 {} → {}",
                    if c.old_venue.is_empty() { "—" } else { &c.old_venue },
                    if c.event.venue.is_empty() { "—" } else { &c.event.venue }
                ));
            }
            if c.kind.contains("改价") || c.kind.contains("降价") {
                details.push(format!(
                    "💰 价格 {} → {}",
                    if c.old_price.is_empty() { "—" } else { &c.old_price },
                    if c.event.price_text.is_empty() { "—" } else { &c.event.price_text }
                ));
            }
            if c.kind.contains("改期") {
                details.push(format!(
                    "📅 日期 {} → {}",
                    if c.old_start.is_empty() { "—" } else { &c.old_start },
                    if c.event.start_date.is_empty() { "—" } else { &c.event.start_date }
                ));
            }
            let mut line = format!("- **[{}] {title}**", c.kind);
            if !details.is_empty() {
                line.push_str(&format!("\n  > {}", details.join(" ｜ ")));
            }
            out.push(line);
        }
        out.push(String::new());
    }

    if !diff.pending_urgent.is_empty() {
        out.push(format!("**⚠️ 临近开场疑似变更（{}，待二次确认）**", diff.pending_urgent.len()));
        out.push(String::new());
        for c in &diff.pending_urgent {
            let name = if c.event.name.is_empty() { "（未命名）" } else { c.event.name.as_str() };
            out.push(format!("- **[{}] {name}**（{}）", c.kind, t_date(&c.event.start_date)));
        }
        out.push(String::new());
    }

    if !diff.gone.is_empty() {
        out.push(format!("**❌ 取消 / 下架（{}）**", diff.gone.len()));
        out.push(String::new());
        for row in &diff.gone {
            let name = if row.name.is_empty() { "（未命名）" } else { row.name.as_str() };
            let d = t_date(if row.start_date.is_empty() { "—" } else { &row.start_date });
            out.push(format!(
                "- **{name}**\n  > 🕒 档期 {d} ｜ ⚠️ 已从源平台下架或取消"
            ));
        }
        out.push(String::new());
    }
    out
}

pub fn render_health_alert(
    city: &str,
    stats: &[SourceStat],
    health: Option<&SourceHealthReport>,
    today: NaiveDate,
) -> String {
    let c = if city.is_empty() { "北京" } else { city };
    let failed: Vec<&SourceStat> = stats.iter().filter(|s| !s.ok).collect();
    let ok_n = stats.iter().filter(|s| s.ok).count();
    let mut out = vec![
        format!("# 🚨 {c}周末雷达健康告警 · {}", today.format("%m-%d")),
        String::new(),
        format!(
            "> 本轮扫描 {} 个数据源：✅ 成功 {} 个 ｜ ❌ 失败 **{}** 个",
            stats.len(),
            ok_n,
            failed.len()
        ),
        String::new(),
        "### ❌ 异常数据源明细".into(),
        String::new(),
    ];
    for s in &failed {
        let err = if s.err.is_empty() { "未知错误" } else { s.err.as_str() };
        let hist = health
            .and_then(|h| h.sources.iter().find(|x| x.name == s.name))
            .map(|h| format!(" ｜ 近{}轮成功 {}/{}", h.total_runs, h.ok_runs, h.total_runs))
            .unwrap_or_default();
        out.push(format!("- **{}**：{err}{hist}", s.name));
    }
    out.push(String::new());
    out.push("### 🛠 建议排查".into());
    out.push("- 打开 Web 控制台「任务中控 → 连通性探测 (Probe)」一键复测。".into());
    out.push("- 若站点已改版或长期限流，可在「配置渠道 → 数据源」中暂时停用，避免反复告警。".into());
    out.join("\n")
}

pub fn render_push_markdown(
    events: &[Event],
    groups: &[(NaiveDate, Vec<NaiveDate>)],
    today: NaiveDate,
    window_days: i64,
    diff: &DiffReport,
    source_stats: &[SourceStat],
    meta: &RenderMeta,
) -> String {
    let lay = build_layout(events, groups, today, window_days);
    let city = if meta.city.is_empty() { "北京" } else { meta.city.as_str() };
    let mut out = Vec::new();
    out.push(format!("# 🎯 {city}周末活动雷达 · {}", today.format("%m-%d")));
    out.push(String::new());
    out.push(format!("> 📅 {}", header_line(today, window_days)));
    if let Some(w1_dates) = lay.weekend_dates.first() {
        if let Some(w) = summarize_weekend_weather(w1_dates, &meta.weather_map) {
            out.push(format!("> 🌤️ 本周末天气：{}", w.summary));
        }
    }
    out.push("> 💡 标注：★ 有实物（周边/集章/赠品/纸质证明/管饭）".into());
    out.push(String::new());

    out.push("### ⏰ 临近截止提醒（3 天内）".into());
    out.push(String::new());
    if lay.urgent.is_empty() {
        out.push("_3 天内无临近截止项。_".into());
    } else {
        for (n, ev) in &lay.urgent {
            let link = if ev.url.is_empty() {
                ev.name.clone()
            } else {
                format!("[{}]({})", ev.name, ev.url)
            };
            let left_label = if *n == 0 {
                "**今天截止**".to_string()
            } else {
                format!("剩 **{n}** 天")
            };
            out.push(format!("- **{link}**：{left_label}（{} 截止）", t_date(&ev.deadline)));
        }
    }
    out.push(String::new());

    let diff_l = md_push_diff(diff, city, meta);
    if !diff_l.is_empty() {
        out.push("### 🔔 新增与变化".into());
        out.push(String::new());
        out.extend(diff_l);
        out.push(String::new());
    }

    for (idx, (label, items)) in lay.weekend.iter().enumerate() {
        out.push(format!("### 📅 【W{}】{label}", idx + 1));
        out.push(String::new());
        if items.is_empty() {
            out.push("_本周末无检索到符合条件的活动。_".into());
            out.push(String::new());
            continue;
        }
        let cap = if idx == 0 { 12 } else { 6 };
        for ev in items.iter().take(cap) {
            out.push(md_push_event(ev, city, true, true, None));
        }
        if items.len() > cap {
            out.push(format!("> _本组共 {} 场，其余 {} 场请打开控制台查看_", items.len(), items.len() - cap));
        }
        out.push(String::new());
    }

    if !lay.longrun.is_empty() {
        out.push("### 🏛️ 持续展出中（非周末限定）".into());
        out.push(String::new());
        for ev in lay.longrun.iter().take(8) {
            out.push(md_push_event(ev, city, false, true, None));
        }
        if lay.longrun.len() > 8 {
            out.push(format!("> _其余 {} 场持续展出请见控制台_", lay.longrun.len() - 8));
        }
        out.push(String::new());
    }

    if !lay.unplaced.is_empty() {
        out.push("### 📌 其他（日期未能归入周末）".into());
        out.push(String::new());
        for ev in lay.unplaced.iter().take(10) {
            out.push(md_push_event(ev, city, false, true, None));
        }
        out.push(String::new());
    }

    out.push("### 🏢 博览会速览（B2B 为主）".into());
    out.push(String::new());
    if lay.expo.is_empty() {
        out.push("_本轮未检索到博览会条目。_".into());
        out.push(String::new());
    } else {
        for ev in lay.expo.iter().take(10) {
            let wk = if ev.extra.has_weekend == Some(true) {
                "★周末场"
            } else {
                "无周末场"
            };
            let note = if ev.note.is_empty() {
                wk.to_string()
            } else {
                format!("{wk} ｜ {}", ev.note)
            };
            out.push(md_push_event(ev, city, false, true, Some(&note)));
        }
        out.push(String::new());
    }
    out.push("> 💡 *B2B 预登记一律走官网，不要用搜博网、聚展网、去展网等第三方中介链接。*".into());
    out.push(String::new());

    out.push("### 📊 本次抓取统计".into());
    out.push(String::new());
    for s in source_stats {
        let status = if s.ok { "✅" } else { "❌ 失败" };
        let remark = if !s.err.is_empty() { &s.err } else { &s.note };
        let tail = if remark.is_empty() {
            String::new()
        } else {
            format!(" ｜ {remark}")
        };
        out.push(format!("- **{}**：{status} {} 条{tail}", s.name, s.count));
    }
    out.push(String::new());
    out.push(format!(
        "> 🤖 LLM：{}，调用 {} 次{}",
        meta.llm_desc,
        meta.llm_calls,
        if meta.llm_truncated { "，**有截断**" } else { "" }
    ));
    if !meta.public_url.trim().is_empty() {
        out.push(format!(
            "> 🔗 [打开 Web 控制台查看全部活动]({})",
            meta.public_url.trim().trim_end_matches('/')
        ));
    }
    out.push(String::new());
    out.join("\n")
}

pub fn render_weekend_digest(
    events: &[Event],
    groups: &[(NaiveDate, Vec<NaiveDate>)],
    today: NaiveDate,
    window_days: i64,
    meta: &RenderMeta,
    weather_map: &HashMap<String, WeatherDay>,
    fmt: &str,
) -> String {
    let lay = build_layout(events, groups, today, window_days);
    let city = if meta.city.is_empty() { "北京" } else { meta.city.as_str() };
    let (w1_label, w1_items) = lay
        .weekend
        .first()
        .map(|(l, i)| (l.as_str(), i.clone()))
        .unwrap_or(("本周末", Vec::new()));
    let w1_dates = lay.weekend_dates.first().map(|v| v.as_slice()).unwrap_or(&[]);
    let w1_weather = summarize_weekend_weather(w1_dates, weather_map);
    let rainy = w1_weather.as_ref().map(|w| w.rainy).unwrap_or(false);

    let indoor_rank = |ev: &Event| -> (u8, String, u8, String) {
        let ind = is_indoor_event(&ev.name, &ev.venue, genre_of_rich(&ev.name, &ev.venue, &ev.note, &ev.category), &ev.category);
        let r = if !rainy {
            0
        } else if ind == Some(true) {
            0
        } else if ind.is_none() {
            1
        } else {
            2
        };
        let free_r = if ev.is_free == Some(true) { 0 } else { 1 };
        (r, ev.start_date.clone(), free_r, ev.name.clone())
    };

    let mut w1_sorted = w1_items;
    w1_sorted.sort_by_key(|ev| indoor_rank(ev));

    let yr = today.year();
    let mut longrun_this_wknd = Vec::new();
    if let (Some(ws), Some(we)) = (
        w1_dates.first().and_then(|s| parse_date(s, Some(yr))),
        w1_dates.last().and_then(|s| parse_date(s, Some(yr))),
    ) {
        for ev in &lay.longrun {
            let sd = parse_date(&ev.start_date, Some(yr));
            let ed = parse_date(&ev.end_date, Some(yr)).or(sd);
            if let (Some(s), Some(e)) = (sd, ed) {
                if s <= we && e >= ws {
                    longrun_this_wknd.push(ev.clone());
                }
            }
        }
    }
    longrun_this_wknd.sort_by_key(|ev| indoor_rank(ev));
    longrun_this_wknd.truncate(8);

    let expo_wknd: Vec<Event> = lay
        .expo
        .into_iter()
        .filter(|e| e.extra.has_weekend == Some(true))
        .collect();

    if fmt == "text" {
        let mut out = vec![format!("{city}本周末去哪儿 · {w1_label}")];
        if let Some(w) = &w1_weather {
            out.push(format!("天气：{}", w.summary));
            if !w.tip.is_empty() {
                out.push(format!("提示：{}", w.tip));
            }
        }
        out.push(String::new());
        if !lay.urgent.is_empty() {
            out.push("【临近截止（3 天内）】".into());
            for (n, ev) in &lay.urgent {
                out.push(format!("剩 {n} 天 ｜ {} ｜ {}", ev.name, t_date(&ev.deadline)));
            }
            out.push(String::new());
        }
        out.push(format!("【本周末活动（{} 场）】", w1_sorted.len()));
        if w1_sorted.is_empty() {
            out.push("本周末暂无新增或排期活动。".into());
        } else {
            for ev in w1_sorted.iter().take(12) {
                let ind = is_indoor_event(&ev.name, &ev.venue, genre_of_rich(&ev.name, &ev.venue, &ev.note, &ev.category), &ev.category);
                let tag = if rainy && ind == Some(false) {
                    "户外·注意天气"
                } else if rainy && ind == Some(true) {
                    "室内"
                } else {
                    ""
                };
                out.push(t_join(&[&t_span(ev), &ev.name, tag], " "));
                let price = t_price(ev);
                let tail = t_join(&[&ev.district, &ev.venue, &price, &ev.note], " ｜ ");
                if !tail.is_empty() {
                    out.push(format!("    {tail}"));
                }
                if !ev.url.is_empty() {
                    out.push(format!("    {}", ev.url));
                }
            }
            if w1_sorted.len() > 12 {
                out.push(format!("...其余 {} 场请打开控制台查看", w1_sorted.len() - 12));
            }
        }
        if !longrun_this_wknd.is_empty() {
            out.push(String::new());
            out.push("【持续展出中（本周末可去）】".into());
            for ev in &longrun_this_wknd {
                out.push(t_join(&[&t_span(ev), &ev.name, &t_price(ev)], " ｜ "));
            }
        }
        if !expo_wknd.is_empty() {
            out.push(String::new());
            out.push("【含周末场的博览会】".into());
            for ev in &expo_wknd {
                out.push(t_join(&[&t_span(ev), &ev.name, &ev.venue], " ｜ "));
            }
        }
        out.push(String::new());
        return out.join("\n");
    }

    let combo_opt = if w1_sorted.len() >= 2 {
        let p = suggest_weekend_combo_for_day(events, city, w1_weather.as_ref(), None, 3, 0, Some(today), None);
        if p.items.len() >= 2 { Some(p) } else { None }
    } else {
        None
    };

    let mut out = vec![format!("# 🎯 {city}本周末去哪儿 · {w1_label}"), String::new()];
    if let Some(w) = &w1_weather {
        out.push(format!("> 🌤️ 天气：{}", w.summary));
        if !w.tip.is_empty() {
            out.push(format!("> 💡 {}", w.tip));
        }
    } else {
        out.push(format!("> 📅 基准日：{} · 本周末精选速览", today.format("%Y-%m-%d")));
    }
    out.push(String::new());

    if let Some(cp) = &combo_opt {
        out.push(format!("### 🧭 顺路一日游推荐（{} · {}）", cp.date_label, cp.budget_hint));
        if !cp.district_note.is_empty() {
            out.push(format!("> 📍 {}", cp.district_note));
        }
        out.push(String::new());
        for (i, it) in cp.items.iter().enumerate() {
            let link = if it.url.is_empty() {
                it.name.clone()
            } else {
                format!("[{}]({})", it.name, it.url)
            };
            out.push(format!("{}. **【{}】{link}** ｜ {} ｜ {}", i + 1, it.slot, it.venue, it.price));
        }
        out.push(String::new());
    }

    if !lay.urgent.is_empty() {
        out.push("### ⏰ 临近报名截止（3 天内）".into());
        out.push(String::new());
        for (n, ev) in &lay.urgent {
            let link = if ev.url.is_empty() {
                ev.name.clone()
            } else {
                format!("[{}]({})", ev.name, ev.url)
            };
            out.push(format!("- **{link}**：剩 **{n}** 天（{} 截止）", t_date(&ev.deadline)));
        }
        out.push(String::new());
    }

    out.push(format!("### 📍 本周末日程（{} 场）", w1_sorted.len()));
    out.push(String::new());
    if w1_sorted.is_empty() {
        out.push("_本周末暂无匹配活动，可查看下方持续展出。_".into());
    } else {
        for ev in w1_sorted.iter().take(12) {
            let g = genre_of_rich(&ev.name, &ev.venue, &ev.note, &ev.category);
            let g_label = genre_label(g);
            let ind = is_indoor_event(&ev.name, &ev.venue, g, &ev.category);
            let mut extra_parts = vec![g_label.to_string()];
            if !ev.district.is_empty() {
                extra_parts.push(ev.district.clone());
            }
            if rainy && ind == Some(false) {
                extra_parts.push("⚠️户外·注意天气".into());
            } else if rainy && ind == Some(true) {
                extra_parts.push("🏠室内".into());
            }
            if !ev.note.is_empty() {
                extra_parts.push(ev.note.clone());
            }
            let joined = extra_parts.join(" ｜ ");
            out.push(md_push_event(ev, city, true, true, Some(&joined)));
        }
        if w1_sorted.len() > 12 {
            out.push(format!("> _其余 {} 场请打开控制台查看_", w1_sorted.len() - 12));
        }
    }
    out.push(String::new());

    if !longrun_this_wknd.is_empty() {
        out.push("### 🏛️ 持续展出中（本周末可去）".into());
        out.push(String::new());
        for ev in &longrun_this_wknd {
            out.push(md_push_event(ev, city, false, true, None));
        }
        out.push(String::new());
    }

    if !expo_wknd.is_empty() {
        out.push("### 🏢 含周末场博览会".into());
        out.push(String::new());
        for ev in &expo_wknd {
            out.push(md_push_event(ev, city, false, true, None));
        }
        out.push(String::new());
    }

    out.join("\n")
}
