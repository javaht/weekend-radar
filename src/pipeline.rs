//! 主采集、合并、过滤、推送决策与运行模式（--plan / --probe / --run / --weekend-digest / --install-cron）。

use chrono::{Datelike, Duration, Local, NaiveDate};
use futures::stream::{FuturesUnordered, StreamExt};
use regex::Regex;
use std::collections::{HashMap, HashSet};
use std::fs::OpenOptions;
use std::io::Write;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, OnceLock};

use crate::core::config::{
    abspath, is_city_push_allowed, is_known_city, normalize_city_name, project_root,
    source_concurrency, RadarConfig,
};
use crate::core::fetch::{Fetcher, LogFn};
use crate::core::genre::{genre_of_rich, parse_disabled, source_relevant_to_enabled_genres};
use crate::core::geo::extract_district;
use crate::core::llm::LLM;
use crate::core::models::{
    current_city, get_city_norm_state, price_anchor, venue_same_for_city, Event,
};
use crate::core::push::send as push_send;
use crate::core::render::{
    render, render_health_alert, render_push_markdown, render_text, render_weekend_digest,
    RenderMeta,
};
use crate::core::store::{DiffReport, SourceHealthReport, SourceStat, Store};
use crate::core::timerange::{event_weekend_dates, is_expired, parse_date, weekend_groups};
use crate::core::weather::{fetch_city_weather, WeatherDay};
use crate::sources::base::SourceResult;
use crate::sources::registry::{build_sources, ConfiguredSource};
use crate::tools::probe::{format_probe, run_probe};

pub const EXIT_OK: i32 = 0;
pub const EXIT_FAIL: i32 = 1;
pub const EXIT_ARG: i32 = 2;
pub const EXIT_PUSH: i32 = 3;
pub const EXIT_STOPPED: i32 = 4;

pub fn window_of(cfg: &RadarConfig) -> (NaiveDate, i64, NaiveDate) {
    let today = Local::now().date_naive();
    let days = cfg.as_int("radar", "window_days", 15);
    (today, days, today + Duration::days(days))
}

pub fn build_runtime(
    cfg: &RadarConfig,
    today: NaiveDate,
    window_end: NaiveDate,
    log: &LogFn,
    include_disabled: bool,
    only: Option<&HashSet<String>>,
) -> (Fetcher, LLM, Vec<ConfiguredSource>) {
    let city = cfg.get("radar", "city");
    let _ = get_city_norm_state(city);
    let fetcher = Fetcher::with_proxy(
        cfg.as_float("fetch", "interval", 2.0),
        cfg.as_float("fetch", "timeout", 20.0),
        cfg.as_int("fetch", "retries", 3).max(1) as usize,
        cfg.as_float("fetch", "backoff_base", 2.0),
        cfg.csv_list("fetch", "allow_http"),
        cfg.csv_list("fetch", "proxy_hosts"),
        &cfg.get("fetch", "proxy_url"),
        log.clone(),
    );
    let llm = LLM::new(cfg, log.clone());
    let sources = build_sources(cfg, today, window_end, log, include_disabled, only);
    (fetcher, llm, sources)
}

async fn fetch_one_source<'a>(
    src: &'a ConfiguredSource,
    fetcher: &'a Fetcher,
    llm: &'a LLM,
    idx: usize,
) -> (usize, SourceResult) {
    (idx, src.fetch(fetcher, llm).await)
}

pub async fn collect(
    sources: &[ConfiguredSource],
    fetcher: &Fetcher,
    llm: &LLM,
    concurrency: usize,
    log: &LogFn,
    stop_flag: Option<&AtomicBool>,
) -> (Vec<Event>, Vec<SourceStat>, bool) {
    let limit = concurrency.clamp(1, 12);
    let mut results: Vec<Option<SourceResult>> = (0..sources.len()).map(|_| None).collect();
    let mut pending = FuturesUnordered::new();
    let mut next = 0usize;
    let mut stopped = false;

    let stop_requested = || stop_flag.is_some_and(|f| f.load(Ordering::Relaxed));
    let log_skipped = |remaining: usize| {
        log(&format!(
            "[停止] 收到停止请求，跳过剩余 {remaining} 个源"
        ));
    };

    while next < sources.len() && pending.len() < limit && !stop_requested() {
        let idx = next;
        next += 1;
        log(&format!("  [采集] {} ...", sources[idx].name));
        pending.push(fetch_one_source(&sources[idx], fetcher, llm, idx));
    }
    if next < sources.len() && !stopped && stop_requested() {
        stopped = true;
        log_skipped(sources.len() - next);
    }

    while let Some((idx, res)) = pending.next().await {
        if res.ok {
            let note_str = if res.note.is_empty() {
                String::new()
            } else {
                format!(" | {}", res.note)
            };
            log(&format!("  [完成] {} → {} 条{note_str}", res.name, res.count));
        } else {
            log(&format!("  [完成] {} → [失败] {}", res.name, res.err));
        }
        results[idx] = Some(res);
        if next < sources.len() && !stop_requested() {
            let idx = next;
            next += 1;
            log(&format!("  [采集] {} ...", sources[idx].name));
            pending.push(fetch_one_source(&sources[idx], fetcher, llm, idx));
        } else if next < sources.len() && !stopped {
            stopped = true;
            log_skipped(sources.len() - next);
        }
    }

    // 按源顺序汇总，保证后续合并/差分面对的事件与统计顺序和串行版本完全一致。
    let mut stats = Vec::with_capacity(sources.len());
    let mut events = Vec::new();
    for res in results.into_iter().flatten() {
        stats.push(SourceStat {
            name: res.name.clone(),
            ok: res.ok,
            count: res.count,
            err: res.err.clone(),
            note: res.note.clone(),
            used_llm: res.used_llm,
        });
        if res.ok {
            events.extend(res.events);
        }
    }
    (events, stats, stopped)
}

pub fn venue_conflict(a: &str, b: &str) -> bool {
    !venue_same_for_city(a, b, &current_city())
}

fn url_quality(url: &str) -> u8 {
    let u = url.to_lowercase();
    if ["bilibili.com", "allcpp.cn", "showstart.com", "damai.cn", "maoyan.com"]
        .iter()
        .any(|k| u.contains(k))
    {
        return 3;
    }
    if ["chncpa.org", "chnmuseum.cn", "dpm.org.cn", "cnccchina.com", "ciec.com.cn"]
        .iter()
        .any(|k| u.contains(k))
    {
        return 2;
    }
    if u.is_empty() { 0 } else { 1 }
}

fn digit_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\d").unwrap())
}

fn price_quality(price_text: &str, is_free: Option<bool>) -> u8 {
    let p = price_text.trim();
    if digit_re().is_match(p) {
        return 3;
    }
    if is_free == Some(true) || p.contains("免费") {
        return 2;
    }
    if p.is_empty() { 0 } else { 1 }
}

fn dates_compatible(st1: &str, et1: &str, st2: &str, et2: &str) -> bool {
    if st1.is_empty() || st2.is_empty() {
        return true;
    }
    let e1 = if et1.is_empty() { st1 } else { et1 };
    let e2 = if et2.is_empty() { st2 } else { et2 };
    st1.max(st2) <= e1.min(e2)
}

fn mark_venue_conflict(ev: &mut Event, other_venue: &str) {
    let v1 = if ev.venue.is_empty() { "—" } else { ev.venue.as_str() };
    let v2 = if other_venue.is_empty() { "—" } else { other_venue };
    let pair = format!("{v1} / {v2}");
    if ev.extra.venue_conflicts.contains(&pair) {
        return;
    }
    ev.extra.venue_conflicts.push(pair.clone());
    ev.extra.venue_conflict = ev.extra.venue_conflicts.join("；");
    if !ev.note.is_empty() {
        ev.note.push('；');
    }
    ev.note.push_str(&format!("场馆信息冲突（待核实）：{pair}"));
}

fn fuzzy_truncated_same(a: &str, b: &str) -> bool {
    if a == b {
        return true;
    }
    let ac = a.chars().count();
    let bc = b.chars().count();
    let min_c = ac.min(bc);
    if min_c < 8 {
        return false;
    }
    if ac < bc {
        b.starts_with(a)
    } else {
        a.starts_with(b)
    }
}

pub fn merge_events_for_city(events: Vec<Event>, city: &str, log: &LogFn) -> Vec<Event> {
    let mut merged: Vec<Event> = Vec::new();
    let mut conflicts = 0usize;
    let def_city = normalize_city_name(city);

    for mut ev in events {
        if ev.extra.city.is_empty() {
            ev.extra.city = def_city.clone();
        }
        let ev_city = ev.extra.city.as_str();
        let ev_norm = ev.name_norm_for_city(ev_city);
        let mut matched_idx: Option<usize> = None;

        for (i, cur) in merged.iter().enumerate() {
            let cur_norm = cur.name_norm_for_city(ev_city);
            if !dates_compatible(&cur.start_date, &cur.end_date, &ev.start_date, &ev.end_date) {
                continue;
            }
            if cur_norm == ev_norm {
                matched_idx = Some(i);
                break;
            }
            if fuzzy_truncated_same(&cur_norm, &ev_norm)
                && venue_same_for_city(&cur.venue, &ev.venue, ev_city)
            {
                matched_idx = Some(i);
                break;
            }
        }

        let Some(idx) = matched_idx else {
            if ev.extra.sources.is_empty() && !ev.source.is_empty() {
                ev.extra.sources.push(ev.source.clone());
            }
            merged.push(ev);
            continue;
        };

        let cur = &mut merged[idx];
        if !venue_same_for_city(&cur.venue, &ev.venue, ev_city) {
            conflicts += 1;
            let other_venue = ev.venue.clone();
            mark_venue_conflict(cur, &other_venue);
        } else if !ev.venue.is_empty() && (cur.venue.is_empty() || ev.venue.len() > cur.venue.len()) {
            cur.venue = ev.venue.clone();
        }
        if ev.name.chars().count() > cur.name.chars().count() && !ev.name.ends_with("...") && !ev.name.ends_with('…') {
            cur.name = ev.name.clone();
        }
        if cur.extra.sources.is_empty() && !cur.source.is_empty() {
            cur.extra.sources.push(cur.source.clone());
        }
        if !ev.source.is_empty() && !cur.extra.sources.contains(&ev.source) {
            cur.extra.sources.push(ev.source.clone());
        }
        if !ev.start_date.is_empty() && !cur.start_date.is_empty() && ev.start_date < cur.start_date {
            cur.start_date = ev.start_date.clone();
        }
        if !ev.end_date.is_empty() && !cur.end_date.is_empty() && ev.end_date > cur.end_date {
            cur.end_date = ev.end_date.clone();
        }
        if price_quality(&ev.price_text, ev.is_free) > price_quality(&cur.price_text, cur.is_free) {
            cur.price_text = ev.price_text.clone();
            cur.is_free = ev.is_free;
        } else if cur.price_text.is_empty() && !ev.price_text.is_empty() {
            cur.price_text = ev.price_text.clone();
        }
        if url_quality(&ev.url) > url_quality(&cur.url) {
            cur.url = ev.url.clone();
        } else if cur.url.is_empty() && !ev.url.is_empty() {
            cur.url = ev.url.clone();
        }
        if cur.deadline.is_empty() && !ev.deadline.is_empty() {
            cur.deadline = ev.deadline.clone();
        }
        if cur.note.is_empty() && !ev.note.is_empty() {
            cur.note = ev.note.clone();
        }
        if cur.district.is_empty() && !ev.district.is_empty() {
            cur.district = ev.district.clone();
        }
        if cur.cover_url.is_empty() && !ev.cover_url.is_empty() {
            cur.cover_url = ev.cover_url.clone();
        }
        if cur.has_goods.is_none() && ev.has_goods.is_some() {
            cur.has_goods = ev.has_goods;
        }
    }

    if conflicts > 0 {
        log(&format!("  [警告] 检出 {conflicts} 处跨源场馆冲突, 已合并并标注待核实"));
    }
    merged
}

pub fn merge_events(events: Vec<Event>, log: &LogFn) -> Vec<Event> {
    merge_events_for_city(events, &current_city(), log)
}

pub fn fill_district(ev: &mut Event, target_city: Option<&str>) {
    ev.district = extract_district(
        target_city.unwrap_or(&ev.extra.city),
        &ev.venue,
        &ev.note,
        &ev.name,
        &ev.district,
    );
}

pub fn filter_events(
    events: Vec<Event>,
    today: NaiveDate,
    days: i64,
    weekend_only: bool,
    exclude_keywords: &[String],
    target_city: Option<&str>,
) -> Vec<Event> {
    let mut out = Vec::new();
    let win_end = today + Duration::days(days);
    let tc = target_city
        .map(normalize_city_name)
        .filter(|s| !s.is_empty());
    let yr = today.year();

    for mut ev in events {
        if let Some(c) = &tc {
            let where_text = format!("{} {} {}", ev.venue, ev.name, ev.note);
            if !where_text.contains(c.as_str()) {
                let mut hit_other = false;
                for preset in crate::core::config::city_presets_list() {
                    if &preset.name == c {
                        continue;
                    }
                    let o = &preset.name;
                    if ev.name.contains(&format!("{o}站"))
                        || ev.name.contains(&format!("{o}场"))
                        || ev.venue.contains(o.as_str())
                    {
                        hit_other = true;
                        break;
                    }
                }
                if hit_other {
                    continue;
                }
            }
        }

        let text = format!("{} {}", ev.name, ev.note);
        let mut excluded = false;
        for k in exclude_keywords {
            if k.is_empty() {
                continue;
            }
            if text.contains(k.as_str()) {
                if k == "戏剧" && (text.contains("2.5次元") || text.contains("漫展") || text.contains("动漫")) {
                    continue;
                }
                excluded = true;
                break;
            }
        }
        if excluded {
            continue;
        }

        let Some(sd) = parse_date(&ev.start_date, Some(yr)) else {
            continue;
        };
        let ed = parse_date(&ev.end_date, Some(yr)).unwrap_or(sd);
        if is_expired(Some(ed), today) {
            continue;
        }
        if sd > win_end {
            continue;
        }
        if ev.category == "C" {
            let hits = event_weekend_dates(Some(sd), Some(ed), today, days);
            ev.extra.has_weekend = Some(!hits.is_empty());
            fill_district(&mut ev, tc.as_deref());
            out.push(ev);
            continue;
        }
        if weekend_only && event_weekend_dates(Some(sd), Some(ed), today, days).is_empty() {
            continue;
        }
        let genre_count_ok = true;
        let _ = genre_count_ok;
        fill_district(&mut ev, tc.as_deref());
        if let Some(c) = &tc {
            ev.extra.city = c.clone();
        }
        out.push(ev);
    }
    out
}

pub fn build_meta(
    cfg: &RadarConfig,
    llm: &LLM,
    has_baseline: bool,
    weather_map: std::collections::HashMap<String, WeatherDay>,
) -> RenderMeta {
    let city = cfg.get("radar", "city");
    let resolved_proto = llm.resolved_proto();
    let prov = if !llm.provider.is_empty() {
        llm.provider.as_str()
    } else {
        resolved_proto.as_deref().unwrap_or("auto")
    };
    RenderMeta {
        city: if city.is_empty() { "北京".into() } else { city.into() },
        engine: "抓取 + LLM 提取 / SQLite 差分".into(),
        has_baseline,
        weather_map,
        llm_desc: if llm.call_count() > 0 {
            format!("{prov} @ {}", llm.model)
        } else {
            "未使用".into()
        },
        llm_calls: llm.call_count(),
        llm_truncated: llm.was_truncated(),
        public_url: cfg.get("push", "public_url").trim().to_string(),
    }
}

fn event_allowed_by_genre(ev: &Event, disabled: &HashSet<String>) -> bool {
    if disabled.is_empty() {
        return true;
    }
    !disabled.contains(genre_of_rich(&ev.name, &ev.venue, &ev.note, &ev.category))
}

fn genre_filtered_diff(diff: &DiffReport, disabled: &HashSet<String>) -> DiffReport {
    if disabled.is_empty() {
        return diff.clone();
    }
    DiffReport {
        new: diff.new.iter().filter(|e| event_allowed_by_genre(e, disabled)).cloned().collect(),
        changed: diff
            .changed
            .iter()
            .filter(|c| event_allowed_by_genre(&c.event, disabled))
            .cloned()
            .collect(),
        pending_urgent: diff
            .pending_urgent
            .iter()
            .filter(|c| event_allowed_by_genre(&c.event, disabled))
            .cloned()
            .collect(),
        gone: diff
            .gone
            .iter()
            .filter(|r| !disabled.contains(genre_of_rich(&r.name, &r.venue, &r.note, &r.category)))
            .cloned()
            .collect(),
        unchanged: diff.unchanged,
    }
}

pub fn decide_push(
    cfg: &RadarConfig,
    stats: &[SourceStat],
    diff: &DiffReport,
    events: &[Event],
    today: NaiveDate,
    force_push: bool,
) -> (bool, String) {
    if force_push {
        return (true, "手动强制推送 (--force-push)".into());
    }
    let disabled = parse_disabled(cfg.get("push", "disabled_genres"));
    let f_diff = genre_filtered_diff(diff, &disabled);
    let f_events: Vec<&Event> = events
        .iter()
        .filter(|e| event_allowed_by_genre(e, &disabled))
        .collect();

    let relevant_all_ok = stats
        .iter()
        .filter(|s| source_relevant_to_enabled_genres(&s.name, &disabled))
        .all(|s| s.ok);
    let min_new = cfg.as_int("push", "min_new_changes", 3).max(0) as usize;
    let n_new = f_diff.new.len();
    let n_gone = f_diff.gone.len();
    let n_addr = f_diff
        .changed
        .iter()
        .filter(|c| c.kind.contains("改地址"))
        .count();
    let n_resched = f_diff
        .changed
        .iter()
        .filter(|c| c.kind.contains("改期"))
        .count();
    let n_drop = f_diff
        .changed
        .iter()
        .filter(|c| c.kind.contains("降价"))
        .count();
    let n_pend = f_diff.pending_urgent.len();

    let yr = today.year();
    let mut urgent = false;
    for ev in f_events {
        if !ev.deadline.is_empty() {
            if let Some(d) = parse_date(&ev.deadline, Some(yr)) {
                let left = (d - today).num_days();
                if matches!(left, 0 | 1 | 3) {
                    urgent = true;
                    break;
                }
            }
        }
    }

    let notify_no_change = cfg.as_bool("push", "notify_on_no_change", false);
    let notify_fail = cfg.as_bool("push", "notify_on_source_failure", true);

    if !relevant_all_ok && notify_fail {
        return (true, "健康告警：有源采集失败".into());
    }
    if n_gone > 0 {
        return (true, format!("有 {n_gone} 条取消"));
    }
    if n_addr > 0 {
        return (true, format!("有 {n_addr} 条改地址"));
    }
    if n_resched > 0 {
        return (true, format!("有 {n_resched} 条改期"));
    }
    if n_drop > 0 {
        return (true, format!("有 {n_drop} 条降价"));
    }
    if n_pend > 0 {
        return (true, format!("临近开场疑似变更 {n_pend} 条"));
    }
    if n_new >= min_new {
        return (true, format!("新增 {n_new} 条"));
    }
    if urgent {
        return (true, "临近报名截止".into());
    }
    if notify_no_change {
        return (true, "每日报告（无实质变化）".into());
    }
    (
        false,
        format!(
            "无实质变化（新增 {n_new}/{min_new}，变化 {}），不推送",
            f_diff.changed.len()
        ),
    )
}

fn should_send_health_alert(
    stats: &[SourceStat],
    health: Option<&SourceHealthReport>,
    cooldown_path: &std::path::Path,
    today: NaiveDate,
) -> (bool, String) {
    let failed: Vec<&SourceStat> = stats.iter().filter(|s| !s.ok).collect();
    if failed.is_empty() {
        return (false, String::new());
    }
    let total = stats.len().max(1);
    let high_ratio = failed.len() * 2 >= total;
    let persistent_fails: Vec<String> = failed
        .iter()
        .filter(|s| {
            if high_ratio {
                return true;
            }
            if let Some(h) = health {
                if let Some(item) = h.sources.iter().find(|x| x.name == s.name) {
                    return item.total_runs >= 2 && !item.last_ok && item.ok_runs < item.total_runs;
                }
            }
            true
        })
        .map(|s| s.name.clone())
        .collect();

    if persistent_fails.is_empty() {
        return (false, "单次偶发失败，未达连续告警阈值".into());
    }

    let now_ts = chrono::Utc::now().timestamp();
    let _cd_lock = alert_cooldown_lock().lock().unwrap_or_else(|e| e.into_inner());
    let mut map: HashMap<String, i64> = std::fs::read_to_string(cooldown_path)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();

    let need_alert: Vec<String> = persistent_fails
        .into_iter()
        .filter(|name| {
            let last_ts = map.get(name).copied().unwrap_or(0);
            now_ts - last_ts >= 86400
        })
        .collect();

    if need_alert.is_empty() {
        return (false, format!("健康告警处于 24h 冷却期（{}）", today.format("%Y-%m-%d")));
    }

    for name in &need_alert {
        map.insert(name.clone(), now_ts);
    }
    if let Some(p) = cooldown_path.parent() {
        let _ = std::fs::create_dir_all(p);
    }
    if let Ok(txt) = serde_json::to_string(&map) {
        let tmp = cooldown_path.with_extension("json.tmp");
        if std::fs::write(&tmp, txt).is_ok() {
            let _ = std::fs::rename(&tmp, cooldown_path);
        }
    }
    (true, format!("健康告警：{} 源异常", need_alert.join("/")))
}

fn alert_cooldown_lock() -> &'static Mutex<()> {
    static LOCK: OnceLock<Mutex<()>> = OnceLock::new();
    LOCK.get_or_init(|| Mutex::new(()))
}

pub struct ProcessLockGuard {
    path: PathBuf,
}

impl ProcessLockGuard {
    pub fn acquire_default() -> Result<Self, String> {
        Self::acquire(abspath("data/radar.pid.lock"))
    }

    pub fn acquire(path: PathBuf) -> Result<Self, String> {
        if let Some(p) = path.parent() {
            let _ = std::fs::create_dir_all(p);
        }
        if path.exists() {
            if let Ok(meta) = std::fs::metadata(&path) {
                if let Ok(modified) = meta.modified() {
                    if modified.elapsed().map(|d| d.as_secs() > 3600).unwrap_or(false) {
                        let _ = std::fs::remove_file(&path);
                    }
                }
            }
        }
        match OpenOptions::new().write(true).create_new(true).open(&path) {
            Ok(mut f) => {
                let _ = writeln!(f, "{}", std::process::id());
                Ok(Self { path })
            }
            Err(_) => {
                let pid_info = std::fs::read_to_string(&path).unwrap_or_default();
                Err(format!("已有另一个 radar 任务正在运行 (lock pid={})", pid_info.trim()))
            }
        }
    }
}

impl Drop for ProcessLockGuard {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.path);
    }
}

fn sanitize_city_filename(city: &str) -> String {
    let cleaned: String = city
        .trim()
        .chars()
        .filter(|c| c.is_alphanumeric() || matches!(c, '-' | '_'))
        .collect();
    if cleaned.is_empty() {
        "默认".to_string()
    } else {
        cleaned
    }
}

fn write_report(
    cfg: &RadarConfig,
    text: &str,
    today: NaiveDate,
    city: &str,
) -> Result<PathBuf, std::io::Error> {
    let raw_dir = cfg.get("radar", "out_dir");
    let out_dir = abspath(if raw_dir.is_empty() { "data/reports" } else { raw_dir });
    std::fs::create_dir_all(&out_dir)?;
    let c_slug = sanitize_city_filename(city);
    let path = out_dir.join(format!("{}_{c_slug}.md", today.format("%Y-%m-%d")));
    let tmp = path.with_extension("md.tmp");
    std::fs::write(&tmp, text)?;
    std::fs::rename(&tmp, &path)?;
    Ok(path)
}

pub async fn do_plan(cfg: &RadarConfig, log: &LogFn) -> i32 {
    let (today, days, window_end) = window_of(cfg);
    let weekend_only = cfg.as_bool("radar", "weekend_only", true);
    let city = cfg.get("radar", "city");
    log(&format!(
        "模式: --plan（只读，不写库不推送）  城市: {city}  窗口: {} → {}",
        today.format("%Y-%m-%d"),
        window_end.format("%Y-%m-%d")
    ));
    let (fetcher, llm, sources) = build_runtime(cfg, today, window_end, log, false, None);
    if sources.is_empty() {
        log("[!] config.ini 的 [sources] 没有任何启用的源");
        return EXIT_ARG;
    }
    let (events, stats, _) = collect(
        &sources,
        &fetcher,
        &llm,
        source_concurrency(cfg),
        log,
        None,
    )
    .await;
    let raw_n = events.len();
    let merged = merge_events_for_city(events, city, log);
    let merged_n = merged.len();
    let exclude = cfg.csv_list("radar", "exclude_keywords");
    let mut final_evs = filter_events(merged, today, days, weekend_only, &exclude, Some(city));
    log("");
    log(&format!(
        "采集 {raw_n} 条，合并去重后 {merged_n} 条，落在窗口内 {} 条",
        final_evs.len()
    ));
    final_evs.sort_by(|a, b| a.start_date.cmp(&b.start_date).then_with(|| a.name.cmp(&b.name)));
    for ev in &final_evs {
        let v = if ev.venue.is_empty() { "—" } else { ev.venue.as_str() };
        log(&format!("  {} | {} | {v} | {}", ev.start_date, ev.name, ev.category));
    }
    let bad: Vec<&SourceStat> = stats.iter().filter(|s| !s.ok).collect();
    log("");
    log(&format!("源: 成功 {} / 失败 {}", stats.len() - bad.len(), bad.len()));
    for s in bad {
        log(&format!("  [失败] {}: {}", s.name, s.err));
    }
    EXIT_OK
}

pub async fn do_probe(cfg: &RadarConfig, log: &LogFn) -> i32 {
    let (today, _, window_end) = window_of(cfg);
    let city = cfg.get("radar", "city");
    log(&format!(
        "模式: --probe（逐源探测，含未启用源；不调用 LLM 提取）  城市: {city}"
    ));
    let (fetcher, llm, sources) = build_runtime(cfg, today, window_end, log, true, None);
    log(&format!("  [探测] LLM Provider={} ({}) ...", llm.provider, llm.base));
    let llm_rows = llm.probe().await;
    for (proto, ok, note) in &llm_rows {
        log(&format!("    {} {proto}: {note}", if *ok { "✅" } else { "❌" }));
    }
    let (rows, _, fail_n) = run_probe(&sources, &fetcher, &llm, log).await;
    println!();
    println!("{}", format_probe(&rows, &llm_rows));
    if fail_n == 0 { EXIT_OK } else { EXIT_FAIL }
}

pub async fn do_run(
    cfg: &RadarConfig,
    dry_run: bool,
    force_push: bool,
    log: &LogFn,
    stop_flag: Option<&AtomicBool>,
) -> i32 {
    let _proc_lock = match ProcessLockGuard::acquire_default() {
        Ok(g) => g,
        Err(msg) => {
            log(&format!("[!] {msg}"));
            return EXIT_FAIL;
        }
    };
    do_run_unlocked(cfg, dry_run, force_push, log, stop_flag).await
}

/// 不单独获取 `radar.pid.lock` 的单城运行逻辑，供多城并发批次外层统一持锁后调用。
pub async fn do_run_unlocked(
    cfg: &RadarConfig,
    dry_run: bool,
    force_push: bool,
    log: &LogFn,
    stop_flag: Option<&AtomicBool>,
) -> i32 {
    let (today, days, window_end) = window_of(cfg);
    let weekend_only = cfg.as_bool("radar", "weekend_only", true);
    let city = cfg.get("radar", "city").to_string();
    log(&format!(
        "模式: --run{}  城市: {city}  窗口: {} → {}",
        if dry_run { "（dry-run，不推送）" } else { "" },
        today.format("%Y-%m-%d"),
        window_end.format("%Y-%m-%d")
    ));

    let (fetcher, llm, sources) = build_runtime(cfg, today, window_end, log, false, None);
    if sources.is_empty() {
        log("[!] config.ini 的 [sources] 没有任何启用的源");
        return EXIT_ARG;
    }

    let (events, stats, stopped) = collect(
        &sources,
        &fetcher,
        &llm,
        source_concurrency(cfg),
        log,
        stop_flag,
    )
    .await;
    if stopped {
        log("[停止] 已中止，本轮不入库、不写报告、不推送");
        return EXIT_STOPPED;
    }
    let merged = merge_events_for_city(events, &city, log);
    let exclude = cfg.csv_list("radar", "exclude_keywords");
    let final_evs = filter_events(merged, today, days, weekend_only, &exclude, Some(&city));
    let ok_n = stats.iter().filter(|s| s.ok).count();
    let fail_n = stats.len() - ok_n;
    log(&format!(
        "入表 {} 条（源 成功 {ok_n} / 失败 {fail_n}）",
        final_evs.len()
    ));

    let weather_map = fetch_city_weather(&city).await;
    let db_rel = {
        let r = cfg.get("radar", "db");
        if r.is_empty() { "data/radar.sqlite" } else { r }
    };
    let db_path = abspath(db_rel);
    let gone_after = cfg.as_int("radar", "gone_after_misses", 2);
    let stable = cfg.csv_list("radar", "stable_sources");
    let stable_confirm = cfg.as_int("radar", "stable_confirm_runs", 1);
    let confirm = cfg.as_int("radar", "confirm_runs", 2);
    let disabled = parse_disabled(cfg.get("push", "disabled_genres"));
    let push_stats: Vec<SourceStat> = if disabled.is_empty() {
        stats.clone()
    } else {
        stats
            .iter()
            .filter(|s| source_relevant_to_enabled_genres(&s.name, &disabled))
            .cloned()
            .collect()
    };

    let (diff, text, push_content, push_evs, push_diff, health_report, unenriched) = {
        let mut store = match Store::open(&db_path, log.clone(), gone_after, &stable, confirm, &city) {
            Ok(s) => s.with_stable_confirm(stable_confirm),
            Err(e) => {
                log(&format!("[!] 打开数据库失败: {e}"));
                return EXIT_FAIL;
            }
        };
        let has_baseline = !store.last_run_date_for_city(Some(&city)).is_empty();
        let all_ok = stats.iter().all(|s| s.ok);
        let diff = match store.apply(&final_evs, &today.format("%Y-%m-%d").to_string(), all_ok, &stats, &city) {
            Ok(d) => d,
            Err(e) => {
                log(&format!("[!] 写入差分状态失败: {e}"));
                return EXIT_FAIL;
            }
        };
        let unenriched = store.get_unenriched_active_events(Some(&city), 60);
        let health_report = store.get_source_health_for_city(5, Some(&city));
        log(&format!(
            "差分: NEW {} / 变化 {} / 取消 {}",
            diff.new.len(),
            diff.changed.len(),
            diff.gone.len()
        ));
        let groups = weekend_groups(today, days);
        let meta = build_meta(cfg, &llm, has_baseline, weather_map);
        let text = render(&final_evs, &groups, today, days, &diff, &stats, &meta);

        let push_evs: Vec<Event> = final_evs
            .iter()
            .filter(|e| event_allowed_by_genre(e, &disabled))
            .cloned()
            .collect();
        let push_diff = genre_filtered_diff(&diff, &disabled);
        if !disabled.is_empty() {
            log(&format!(
                "品类过滤: 推送保留 {}/{} 条（新增 {} / 变化 {} / 取消 {}）",
                push_evs.len(),
                final_evs.len(),
                push_diff.new.len(),
                push_diff.changed.len(),
                push_diff.gone.len(),
            ));
        }
        let push_fmt = cfg.get("push", "format").trim().to_lowercase();
        let push_content = if push_fmt == "text" {
            render_text(&push_evs, &groups, today, days, &push_diff, &push_stats, &meta)
        } else {
            render_push_markdown(&push_evs, &groups, today, days, &push_diff, &push_stats, &meta)
        };
        (diff, text, push_content, push_evs, push_diff, health_report, unenriched)
    };

    if !unenriched.is_empty() {
        let items = crate::core::llm::enrich_rows_with_llm(&unenriched, &llm, &city, log).await;
        if !items.is_empty() {
            if let Ok(store) = Store::open(&db_path, log.clone(), gone_after, &stable, confirm, &city) {
                for item in items {
                    let tags_csv = item.vibe_tags.join(",");
                    let _ = store.update_event_enrichment(
                        item.id,
                        &item.short_title,
                        &tags_csv,
                        &item.ai_comment,
                    );
                }
            }
        }
    }

    match write_report(cfg, &text, today, &city) {
        Ok(p) => log(&format!("报告已写入: {}", p.display())),
        Err(e) => log(&format!("[警告] 写入报告失败: {e}")),
    }

    let (mut should, mut reason) = decide_push(cfg, &stats, &diff, &final_evs, today, force_push);
    let mut final_push_body = push_content;
    if should && reason.starts_with("健康告警") {
        let (allow_alert, alert_reason) = should_send_health_alert(
            &push_stats,
            Some(&health_report),
            &abspath("data/alert_cooldown.json"),
            today,
        );
        if allow_alert {
            reason = alert_reason;
            final_push_body = render_health_alert(&city, &push_stats, Some(&health_report), today);
        } else {
            log(&format!("健康告警降噪跳过：{alert_reason}"));
            let fake_ok: Vec<SourceStat> = stats
                .iter()
                .map(|s| SourceStat { ok: true, ..s.clone() })
                .collect();
            let (s2, r2) = decide_push(cfg, &fake_ok, &diff, &final_evs, today, force_push);
            should = s2;
            reason = r2;
        }
    }
    if !should {
        log(&format!("推送跳过：{reason}"));
        return EXIT_OK;
    }
    if !disabled.is_empty() && !reason.starts_with("健康告警") {
        let has_allowed = !push_evs.is_empty()
            || !push_diff.new.is_empty()
            || !push_diff.changed.is_empty()
            || !push_diff.gone.is_empty()
            || !push_diff.pending_urgent.is_empty();
        if !has_allowed {
            log("推送跳过：按已选品类偏好过滤后无匹配活动，不推送");
            return EXIT_OK;
        }
    }
    if dry_run {
        log(&format!("dry-run：本应推送（{reason}），已跳过"));
        return EXIT_OK;
    }
    if !cfg.as_bool("push", "enabled", true) {
        log(&format!("[警告] push.enabled = false，按配置不推送（{reason}）"));
        return EXIT_OK;
    }
    if !force_push && !is_city_push_allowed(cfg, &city) {
        log(&format!(
            "推送跳过：城市「{city}」不在推送城市白名单（{}）中",
            cfg.get("push", "push_cities")
        ));
        return EXIT_OK;
    }

    let title = format!("{city}周末活动雷达 {} · {reason}", today.format("%m-%d"));
    let res = push_send(cfg, &title, &final_push_body, log, 25).await;
    if res.ok {
        log(&format!("推送成功 ({})", res.channel));
        EXIT_OK
    } else {
        let preview: String = res.body.chars().take(300).collect();
        log(&format!(
            "[FAIL] 推送失败 ({})：{} | 响应: {preview}",
            res.channel, res.err
        ));
        EXIT_PUSH
    }
}

pub async fn do_weekend_digest(
    cfg: &RadarConfig,
    dry_run: bool,
    refresh: bool,
    log: &LogFn,
    stop_flag: Option<&AtomicBool>,
) -> i32 {
    let _proc_lock = if refresh {
        match ProcessLockGuard::acquire_default() {
            Ok(g) => Some(g),
            Err(msg) => {
                log(&format!("[!] {msg}"));
                return EXIT_FAIL;
            }
        }
    } else {
        None
    };
    do_weekend_digest_unlocked(cfg, dry_run, refresh, log, stop_flag).await
}

pub async fn do_weekend_digest_unlocked(
    cfg: &RadarConfig,
    dry_run: bool,
    refresh: bool,
    log: &LogFn,
    stop_flag: Option<&AtomicBool>,
) -> i32 {
    let (today, days, _) = window_of(cfg);
    let city = cfg.get("radar", "city").to_string();
    let _ = get_city_norm_state(&city);
    log(&format!(
        "模式: --weekend-digest{}  城市: {city}",
        if dry_run { "（dry-run，不推送）" } else { "" }
    ));

    if refresh {
        let code = do_run_unlocked(cfg, true, false, log, stop_flag).await;
        if code != EXIT_OK {
            return code;
        }
    }

    let db_rel = {
        let r = cfg.get("radar", "db");
        if r.is_empty() { "data/radar.sqlite" } else { r }
    };
    let db_path = abspath(db_rel);
    let gone_after = cfg.as_int("radar", "gone_after_misses", 2);
    let stable = cfg.csv_list("radar", "stable_sources");
    let confirm = cfg.as_int("radar", "confirm_runs", 2);

    let mut events = {
        let Ok(store) = Store::open(&db_path, log.clone(), gone_after, &stable, confirm, &city) else {
            log("[!] 打开数据库失败");
            return EXIT_FAIL;
        };
        store.get_active_events_as_objects(Some(&city))
    };

    if events.is_empty() {
        log(&format!("[!] 数据库中暂无「{city}」的活动数据，跳过本周末精选推送"));
        return EXIT_OK;
    }

    for ev in &mut events {
        fill_district(ev, Some(&city));
    }
    let disabled = parse_disabled(cfg.get("push", "disabled_genres"));
    if !disabled.is_empty() {
        events.retain(|e| !disabled.contains(genre_of_rich(&e.name, &e.venue, &e.note, &e.category)));
        if events.is_empty() {
            log(&format!("[!] 按品类偏好过滤后「{city}」暂无可推送活动，跳过本周末精选推送"));
            return EXIT_OK;
        }
    }

    let groups = weekend_groups(today, days);
    let weather_map = fetch_city_weather(&city).await;
    let meta = RenderMeta {
        city: city.clone(),
        weather_map: weather_map.clone(),
        ..Default::default()
    };
    let push_fmt = cfg.get("push", "format").trim().to_lowercase();
    let fmt = if push_fmt == "text" { "text" } else { "markdown" };
    let content = render_weekend_digest(&events, &groups, today, days, &meta, &weather_map, fmt);

    if dry_run {
        log(&format!("dry-run：本周末精选预览：\n{content}"));
        return EXIT_OK;
    }
    if !cfg.as_bool("push", "enabled", true) {
        log("[警告] push.enabled = false，按配置不推送本周末精选");
        return EXIT_OK;
    }
    if !is_city_push_allowed(cfg, &city) {
        log(&format!(
            "本周末精选推送跳过：城市「{city}」不在推送城市白名单（{}）中",
            cfg.get("push", "push_cities")
        ));
        return EXIT_OK;
    }

    let title = format!("{city}本周末去哪儿 · {} 精选速览", today.format("%m-%d"));
    let res = push_send(cfg, &title, &content, log, 25).await;
    if res.ok {
        log(&format!("本周末精选推送成功 ({})", res.channel));
        EXIT_OK
    } else {
        let preview: String = res.body.chars().take(300).collect();
        log(&format!(
            "[FAIL] 本周末精选推送失败 ({})：{} | 响应: {preview}",
            res.channel, res.err
        ));
        EXIT_PUSH
    }
}

pub fn do_install_cron(expr: &str, log: &LogFn) -> i32 {
    use std::io::Write;
    use std::process::{Command, Stdio};

    let root = project_root();
    let exe = std::env::current_exe()
        .map(|p| p.to_string_lossy().into_owned())
        .unwrap_or_else(|_| "weekend-radar".to_string());
    let cmd = format!("cd {} && {exe} --run >> data/cron.log 2>&1", root.display());
    let line = format!("{expr} {cmd} # weekend-radar");

    let cur = match Command::new("crontab").arg("-l").output() {
        Ok(o) => String::from_utf8_lossy(&o.stdout).into_owned(),
        Err(e) => {
            log(&format!("[!] 读取 crontab 失败: {e}"));
            return EXIT_FAIL;
        }
    };
    let mut lines: Vec<String> = cur
        .lines()
        .filter(|l| !l.contains("weekend-radar"))
        .map(String::from)
        .collect();
    lines.push(line.clone());
    let payload = format!("{}\n", lines.join("\n"));

    let mut child = match Command::new("crontab")
        .arg("-")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
    {
        Ok(c) => c,
        Err(e) => {
            log(&format!("[!] 写入 crontab 失败: {e}"));
            return EXIT_FAIL;
        }
    };
    if let Some(mut stdin) = child.stdin.take() {
        let _ = stdin.write_all(payload.as_bytes());
    }
    match child.wait_with_output() {
        Ok(out) if out.status.success() => {
            log("已安装定时任务：");
            log(&format!("  {line}"));
            EXIT_OK
        }
        Ok(out) => {
            let err = String::from_utf8_lossy(&out.stderr);
            log(&format!(
                "[!] crontab 写入返回 {:?}: {}",
                out.status.code(),
                err.chars().take(300).collect::<String>()
            ));
            EXIT_FAIL
        }
        Err(e) => {
            log(&format!("[!] 写入 crontab 失败: {e}"));
            EXIT_FAIL
        }
    }
}

#[allow(dead_code)]
fn _unused_helpers_check() {
    let _ = is_known_city("北京");
    let _ = price_anchor("¥80");
}
