//! 活动查询、周末分组、天气、源健康、历史批次与报告接口。

use axum::extract::{Path, Query, State};
use axum::http::{HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::Json;
use chrono::{Datelike, Local, NaiveDate};
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::path::{Path as FsPath, PathBuf};

use crate::core::config::abspath;
use crate::core::fetch::Fetcher;
use crate::core::genre::{genre_label, genre_of_rich};
use crate::core::geo::{amap_search_url, extract_district, is_indoor_event};
use crate::core::llm::LLM;
use crate::core::models::{configure_city, price_tier, price_tier_label, Event};
use crate::core::render::build_layout;
use crate::core::timerange::{event_weekend_dates, parse_date, weekend_groups};
use crate::core::weather::{fetch_city_weather, summarize_weekend_weather};
use crate::pipeline::fill_district;
use crate::server::auth::require_write;
use crate::server::routes::api_err;
use crate::server::state::AppState;
use crate::sources::base::coerce_event;
use crate::sources::html_sources::html_to_text_with_base;

const ENDING_SOON_DAYS: i64 = 3;
const NEW_DAYS: i64 = 3;

fn derived_tags(ev: &Event, today: NaiveDate) -> Vec<&'static str> {
    let mut tags = Vec::new();
    let yr = today.year();
    let sd = parse_date(&ev.start_date, Some(yr));
    let ed = parse_date(&ev.end_date, Some(yr)).or(sd);
    if let Some(e) = ed {
        let diff = (e - today).num_days();
        if (0..=ENDING_SOON_DAYS).contains(&diff) {
            tags.push("ending_soon");
        }
    }
    if let Some(fs) = parse_date(&ev.extra.first_seen, Some(yr)) {
        let diff = (today - fs).num_days();
        if (0..=NEW_DAYS).contains(&diff) {
            tags.push("new");
        }
    }
    if let Some(s) = sd {
        let diff = (s - today).num_days();
        if (0..=NEW_DAYS).contains(&diff) {
            tags.push("starting_soon");
        }
    }
    tags
}

fn serialize_event(ev: &Event, today: NaiveDate, city: &str, extra: Option<(&str, i64)>) -> Value {
    let genre = genre_of_rich(&ev.name, &ev.venue, &ev.note, &ev.category);
    let tier = price_tier(&ev.price_text, ev.is_free);
    let eff_city = if ev.extra.city.is_empty() { city } else { ev.extra.city.as_str() };
    let dist = extract_district(eff_city, &ev.venue, &ev.note, &ev.name, &ev.district);
    let sd = parse_date(&ev.start_date, Some(today.year()));
    let ed = parse_date(&ev.end_date, Some(today.year())).or(sd);
    let this_wknd = sd
        .map(|_| !event_weekend_dates(sd, ed, today, 7).is_empty())
        .unwrap_or(false);

    let mut obj = json!({
        "id": ev.extra.db_id,
        "name": ev.name,
        "name_norm": ev.name_norm(),
        "start_date": ev.start_date,
        "end_date": ev.end_date,
        "venue": ev.venue,
        "district": dist,
        "cover_url": ev.cover_url,
        "map_url": amap_search_url(eff_city, &ev.venue, &ev.name),
        "indoor": is_indoor_event(&ev.name, &ev.venue, genre, &ev.category),
        "price_text": ev.price_text,
        "is_free": ev.is_free,
        "category": ev.category,
        "genre": genre,
        "genre_label": genre_label(genre),
        "price_tier": tier,
        "price_tier_label": price_tier_label(tier),
        "derived_tags": derived_tags(ev, today),
        "this_weekend": this_wknd,
        "url": ev.url,
        "source": ev.source,
        "deadline": ev.deadline,
        "has_goods": ev.has_goods,
        "note": ev.note,
        "short_title": ev.extra.short_title,
        "vibe_tags": ev.extra.vibe_tags,
        "ai_comment": ev.extra.ai_comment,
    });
    if let Some((k, v)) = extra {
        obj[k] = json!(v);
    }
    obj
}

#[derive(Deserialize)]
pub struct EventsQuery {
    pub status: Option<String>,
    pub category: Option<String>,
    pub is_free: Option<bool>,
    pub has_goods: Option<bool>,
    pub keyword: Option<String>,
    pub price_tier: Option<String>,
    pub district: Option<String>,
    pub start_date_ge: Option<String>,
    pub start_date_le: Option<String>,
    pub city: Option<String>,
    pub limit: Option<usize>,
    pub offset: Option<usize>,
}

pub async fn list_events(State(st): State<AppState>, Query(q): Query<EventsQuery>) -> Response {
    let base_cfg = st.get_cfg(None);
    let base_city = base_cfg.get("radar", "city").to_string();
    let cfg = st.get_cfg(q.city.as_deref());
    let city_name = cfg.get("radar", "city").to_string();
    let status = q.status.unwrap_or_else(|| "active".to_string());
    let status_opt = if status.is_empty() { None } else { Some(status) };
    let limit = q.limit.unwrap_or(100).clamp(1, 500);
    let offset = q.offset.unwrap_or(0);

    let Ok(store) = st.open_store(None, &base_city) else {
        return api_err(StatusCode::INTERNAL_SERVER_ERROR, "无法打开数据库");
    };
    let val = store.query_events(
        status_opt.as_deref(),
        q.category.as_deref(),
        q.is_free,
        q.has_goods,
        q.keyword.as_deref(),
        q.price_tier.as_deref(),
        q.district.as_deref(),
        q.start_date_ge.as_deref(),
        q.start_date_le.as_deref(),
        Some(&city_name),
        limit,
        offset,
    );
    Json(val).into_response()
}

#[derive(Deserialize)]
pub struct CityQuery {
    pub city: Option<String>,
}

pub async fn get_grouped_events(State(st): State<AppState>, Query(q): Query<CityQuery>) -> Response {
    let base_cfg = st.get_cfg(None);
    let base_city = base_cfg.get("radar", "city").to_string();
    let cfg = st.get_cfg(q.city.as_deref());
    let city_name = cfg.get("radar", "city").to_string();
    let today = Local::now().date_naive();
    let days = cfg.as_int("radar", "window_days", 15);
    let groups = weekend_groups(today, days);

    let (events, unenriched_count) = {
        let Ok(store) = st.open_store(Some(&cfg), &base_city) else {
            return api_err(StatusCode::INTERNAL_SERVER_ERROR, "无法打开数据库");
        };
        (
            store.get_active_events_as_objects(Some(&city_name)),
            store.count_unenriched_active_events(Some(&city_name)),
        )
    };

    let layout = build_layout(&events, &groups, today, days);
    let weather_map = fetch_city_weather(&city_name).await;

    let mut dist_counts: HashMap<String, usize> = HashMap::new();
    for e in &events {
        let dist = extract_district(&city_name, &e.venue, &e.note, &e.name, &e.district);
        if !dist.is_empty() {
            *dist_counts.entry(dist).or_insert(0) += 1;
        }
    }
    let mut districts_vec: Vec<(String, usize)> = dist_counts.into_iter().collect();
    districts_vec.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
    let districts_json: Vec<Value> = districts_vec
        .into_iter()
        .map(|(name, count)| json!({"name": name, "count": count}))
        .collect();

    let mut serialized_weekends = Vec::new();
    for (idx, (label, items)) in layout.weekend.iter().enumerate() {
        let w_dates = layout.weekend_dates.get(idx).cloned().unwrap_or_default();
        let w_sum = summarize_weekend_weather(&w_dates, &weather_map);
        serialized_weekends.push(json!({
            "label": label,
            "dates": w_dates,
            "weather": w_sum,
            "count": items.len(),
            "items": items.iter().map(|e| serialize_event(e, today, &city_name, None)).collect::<Vec<_>>(),
        }));
    }

    Json(json!({
        "city": city_name,
        "data_city": if events.is_empty() { "" } else { city_name.as_str() },
        "has_data": !events.is_empty(),
        "today": today.format("%Y-%m-%d").to_string(),
        "window_days": days,
        "total_active": events.len(),
        "unenriched_count": unenriched_count,
        "districts": districts_json,
        "weather_available": !weather_map.is_empty(),
        "weekends": serialized_weekends,
        "longrun": layout.longrun.iter().map(|e| serialize_event(e, today, &city_name, None)).collect::<Vec<_>>(),
        "expo": layout.expo.iter().map(|e| serialize_event(e, today, &city_name, None)).collect::<Vec<_>>(),
        "urgent": layout.urgent.iter().map(|(n, e)| serialize_event(e, today, &city_name, Some(("days_left", *n)))).collect::<Vec<_>>(),
        "unplaced": layout.unplaced.iter().map(|e| serialize_event(e, today, &city_name, None)).collect::<Vec<_>>(),
    }))
    .into_response()
}

pub async fn get_stats(State(st): State<AppState>, Query(q): Query<CityQuery>) -> Response {
    let base_city = st.get_cfg(None).get("radar", "city").to_string();
    let Ok(store) = st.open_store(None, &base_city) else {
        return api_err(StatusCode::INTERNAL_SERVER_ERROR, "无法打开数据库");
    };
    Json(store.get_stats_for_city(q.city.as_deref())).into_response()
}

pub async fn get_weather(State(st): State<AppState>, Query(q): Query<CityQuery>) -> Response {
    let cfg = st.get_cfg(q.city.as_deref());
    let city_name = cfg.get("radar", "city").to_string();
    let days = fetch_city_weather(&city_name).await;
    let today = Local::now().date_naive();
    let groups = weekend_groups(today, 14);
    let w1_dates: Vec<String> = groups
        .first()
        .map(|(_, ds)| ds.iter().map(|d| d.format("%Y-%m-%d").to_string()).collect())
        .unwrap_or_default();
    Json(json!({
        "city": city_name,
        "available": !days.is_empty(),
        "days": days,
        "this_weekend": summarize_weekend_weather(&w1_dates, &days),
    }))
    .into_response()
}

#[derive(Deserialize)]
pub struct HealthQuery {
    pub limit_runs: Option<usize>,
    pub city: Option<String>,
}

pub async fn get_sources_health(State(st): State<AppState>, Query(q): Query<HealthQuery>) -> Response {
    let base_city = st.get_cfg(None).get("radar", "city").to_string();
    let Ok(store) = st.open_store(None, &base_city) else {
        return api_err(StatusCode::INTERNAL_SERVER_ERROR, "无法打开数据库");
    };
    let lim = q.limit_runs.unwrap_or(10).clamp(1, 50);
    Json(store.get_source_health_for_city(lim, q.city.as_deref())).into_response()
}

#[derive(Deserialize)]
pub struct RunsQuery {
    pub limit: Option<usize>,
    pub offset: Option<usize>,
    pub city: Option<String>,
}

pub async fn list_runs(State(st): State<AppState>, Query(q): Query<RunsQuery>) -> Response {
    let base_city = st.get_cfg(None).get("radar", "city").to_string();
    let Ok(store) = st.open_store(None, &base_city) else {
        return api_err(StatusCode::INTERNAL_SERVER_ERROR, "无法打开数据库");
    };
    Json(store.get_runs_for_city(
        q.limit.unwrap_or(20).clamp(1, 100),
        q.offset.unwrap_or(0),
        q.city.as_deref(),
    ))
    .into_response()
}

pub async fn list_reports(State(st): State<AppState>) -> Response {
    let cfg = st.get_cfg(None);
    let raw_dir = cfg.get("radar", "out_dir");
    let out_dir = abspath(if raw_dir.is_empty() { "data/reports" } else { raw_dir });
    if !out_dir.is_dir() {
        return Json(json!({ "reports": [] })).into_response();
    }
    let mut names = Vec::new();
    if let Ok(rd) = std::fs::read_dir(&out_dir) {
        for entry in rd.flatten() {
            let fname = entry.file_name().to_string_lossy().into_owned();
            if fname.ends_with(".md") {
                names.push(fname);
            }
        }
    }
    names.sort_by(|a, b| b.cmp(a));
    let mut files = Vec::new();
    for fname in names {
        let p = out_dir.join(&fname);
        if let Ok(meta) = std::fs::metadata(&p) {
            let mtime = meta
                .modified()
                .ok()
                .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                .map(|d| d.as_secs_f64())
                .unwrap_or(0.0);
            files.push(json!({
                "date": fname.trim_end_matches(".md"),
                "filename": fname,
                "size": meta.len(),
                "mtime": mtime,
            }));
        }
    }
    Json(json!({ "reports": files })).into_response()
}

fn resolve_report_path(out_dir: &FsPath, raw: &str) -> Result<PathBuf, (StatusCode, String)> {
    let trimmed = raw.trim();
    if trimmed.is_empty()
        || trimmed.contains("..")
        || trimmed.contains('/')
        || trimmed.contains('\\')
    {
        return Err((StatusCode::BAD_REQUEST, "非法文件名".into()));
    }
    let valid_chars = trimmed
        .chars()
        .all(|c| c.is_alphanumeric() || matches!(c, '-' | '_' | '.'));
    if !valid_chars {
        return Err((StatusCode::BAD_REQUEST, "文件名包含非法字符".into()));
    }
    let fname = if trimmed.ends_with(".md") {
        trimmed.to_string()
    } else {
        format!("{trimmed}.md")
    };
    if fname == ".md" {
        return Err((StatusCode::BAD_REQUEST, "非法文件名".into()));
    }
    Ok(out_dir.join(fname))
}

pub async fn get_report_content(State(st): State<AppState>, Path(date): Path<String>) -> Response {
    let cfg = st.get_cfg(None);
    let raw_dir = cfg.get("radar", "out_dir");
    let out_dir = abspath(if raw_dir.is_empty() { "data/reports" } else { raw_dir });
    let p = match resolve_report_path(&out_dir, &date) {
        Ok(p) => p,
        Err((code, msg)) => return api_err(code, msg),
    };
    match std::fs::read_to_string(&p) {
        Ok(content) => Json(json!({ "date": date, "content": content })).into_response(),
        Err(_) => api_err(StatusCode::NOT_FOUND, "Report not found"),
    }
}

pub async fn delete_report(
    State(st): State<AppState>,
    headers: HeaderMap,
    Path(date): Path<String>,
) -> Response {
    if let Err((code, msg)) = require_write(&headers) {
        return api_err(code, msg);
    }
    let cfg = st.get_cfg(None);
    let raw_dir = cfg.get("radar", "out_dir");
    let out_dir = abspath(if raw_dir.is_empty() { "data/reports" } else { raw_dir });
    let p = match resolve_report_path(&out_dir, &date) {
        Ok(p) => p,
        Err((code, msg)) => return api_err(code, msg),
    };
    if !p.is_file() {
        return api_err(StatusCode::NOT_FOUND, "日报文件不存在");
    }
    if let Err(e) = std::fs::remove_file(&p) {
        return api_err(StatusCode::INTERNAL_SERVER_ERROR, format!("删除日报失败: {e}"));
    }
    st.logger.log(&format!("已删除往期日报: {date}"));
    Json(json!({ "ok": true, "deleted": date })).into_response()
}

#[derive(Deserialize)]
pub struct BatchDeleteReportsRequest {
    #[serde(default)]
    pub dates: Vec<String>,
}

pub async fn batch_delete_reports(
    State(st): State<AppState>,
    headers: HeaderMap,
    Json(req): Json<BatchDeleteReportsRequest>,
) -> Response {
    if let Err((code, msg)) = require_write(&headers) {
        return api_err(code, msg);
    }
    let cfg = st.get_cfg(None);
    let raw_dir = cfg.get("radar", "out_dir");
    let out_dir = abspath(if raw_dir.is_empty() { "data/reports" } else { raw_dir });
    let mut deleted = Vec::new();
    let mut not_found = Vec::new();

    for raw in req.dates {
        let p = match resolve_report_path(&out_dir, &raw) {
            Ok(p) => p,
            Err((code, msg)) => return api_err(code, msg),
        };
        if p.is_file() {
            if let Err(e) = std::fs::remove_file(&p) {
                return api_err(StatusCode::INTERNAL_SERVER_ERROR, format!("删除 {raw} 失败: {e}"));
            }
            deleted.push(raw);
        } else {
            not_found.push(raw);
        }
    }
    if !deleted.is_empty() {
        st.logger.log(&format!("已批量删除 {} 份往期日报", deleted.len()));
    }
    Json(json!({
        "ok": true,
        "deleted": deleted,
        "not_found": not_found,
    }))
    .into_response()
}

#[derive(Deserialize)]
pub struct ImportEventRequest {
    pub url: Option<String>,
    pub text: Option<String>,
    pub city: Option<String>,
}

pub async fn import_events(
    State(st): State<AppState>,
    headers: HeaderMap,
    Json(req): Json<ImportEventRequest>,
) -> Response {
    if let Err((code, msg)) = require_write(&headers) {
        return api_err(code, msg);
    }
    let raw_url = req.url.unwrap_or_default().trim().to_string();
    let raw_text = req.text.unwrap_or_default().trim().to_string();
    if raw_url.is_empty() && raw_text.is_empty() {
        return api_err(StatusCode::BAD_REQUEST, "请至少输入活动网页 URL 或活动文案");
    }
    if !raw_url.is_empty() && !(raw_url.starts_with("http://") || raw_url.starts_with("https://")) {
        return api_err(StatusCode::BAD_REQUEST, "URL 必须以 http:// 或 https:// 开头");
    }

    let base_city = st.get_cfg(None).get("radar", "city").to_string();
    let cfg = st.get_cfg(req.city.as_deref());
    let city_name = cfg.get("radar", "city").to_string();
    configure_city(&city_name);
    let log = st.log_fn();
    let today = Local::now().date_naive();
    let days = cfg.as_int("radar", "window_days", 15);
    let window_end = today + chrono::Duration::days(days);

    let mut combined_parts = Vec::new();
    if !raw_url.is_empty() {
        let fetcher = Fetcher::new(
            0.5,
            cfg.as_float("fetch", "timeout", 20.0),
            2,
            1.5,
            cfg.csv_list("fetch", "allow_http"),
            log.clone(),
        );
        let res = fetcher.get(&raw_url, None, None, false).await;
        if res.ok && !res.text.is_empty() {
            let page_txt = html_to_text_with_base(&res.text, &raw_url);
            if !page_txt.is_empty() {
                combined_parts.push(page_txt);
            }
        } else if raw_text.is_empty() {
            let reason = if res.err.is_empty() { format!("HTTP {}", res.status) } else { res.err };
            return api_err(
                StatusCode::BAD_REQUEST,
                format!("抓取网页失败 ({reason})；建议直接复制活动全文粘贴到下方文本框导入"),
            );
        }
    }
    if !raw_text.is_empty() {
        combined_parts.push(raw_text.clone());
    }
    let payload_text = combined_parts.join("\n\n");
    if payload_text.chars().count() < 12 {
        return api_err(StatusCode::BAD_REQUEST, "有效文本过短，无法提取活动信息");
    }

    let llm = LLM::new(&cfg, log.clone());
    let lr = llm
        .extract_events_no_cache(
            &payload_text,
            "manual",
            &today.format("%Y-%m-%d").to_string(),
            &window_end.format("%Y-%m-%d").to_string(),
            "A",
            &raw_url,
        )
        .await;
    if !lr.ok {
        return api_err(
            StatusCode::BAD_GATEWAY,
            format!("LLM 提取失败: {}（请检查「配置渠道 → LLM」配置）", lr.err),
        );
    }

    let fallback_u = if raw_url.is_empty() { "" } else { raw_url.as_str() };
    let mut parsed_events = Vec::new();
    for item in &lr.items {
        if let Some(mut ev) = coerce_event(item, "manual", "A", fallback_u) {
            ev.extra.city = city_name.clone();
            fill_district(&mut ev, Some(&city_name));
            parsed_events.push(ev);
        }
    }
    if parsed_events.is_empty() {
        return api_err(
            StatusCode::BAD_REQUEST,
            "未能从内容中识别出属于当前城市且未过期的有效活动（需含名称与开始日期）",
        );
    }

    let today_iso = today.format("%Y-%m-%d").to_string();
    let mut saved = Vec::new();
    {
        let Ok(mut store) = st.open_store(Some(&cfg), &base_city) else {
            return api_err(StatusCode::INTERNAL_SERVER_ERROR, "无法打开数据库");
        };
        for mut ev in parsed_events {
            match store.insert_manual_event(&ev, &today_iso, &city_name) {
                Ok(id) => {
                    ev.extra.db_id = Some(id);
                    saved.push(serialize_event(&ev, today, &city_name, None));
                }
                Err(e) => {
                    return api_err(StatusCode::INTERNAL_SERVER_ERROR, format!("入库失败: {e}"));
                }
            }
        }
    }
    log(&format!("手动导入 {city_name} 活动 {} 条", saved.len()));
    Json(json!({
        "ok": true,
        "city": city_name,
        "count": saved.len(),
        "items": saved,
    }))
    .into_response()
}

#[derive(Deserialize)]
pub struct EnrichRequest {
    pub city: Option<String>,
    pub limit: Option<usize>,
}

pub async fn enrich_events(
    State(st): State<AppState>,
    headers: HeaderMap,
    Json(body): Json<EnrichRequest>,
) -> Response {
    if let Err((code, msg)) = require_write(&headers) {
        return api_err(code, msg);
    }
    let base_city = st.get_cfg(None).get("radar", "city").to_string();
    let cfg = st.get_cfg(body.city.as_deref());
    let city_name = cfg.get("radar", "city").to_string();
    let limit = body.limit.unwrap_or(40).clamp(1, 80);
    let log = st.log_fn();

    let rows = {
        let Ok(store) = st.open_store(Some(&cfg), &base_city) else {
            return api_err(StatusCode::INTERNAL_SERVER_ERROR, "无法打开数据库");
        };
        store.get_unenriched_active_events(Some(&city_name), limit)
    };
    let llm = LLM::new(&cfg, log.clone());
    let items = crate::core::llm::enrich_rows_with_llm(&rows, &llm, &city_name, &log).await;

    let (enriched, remaining) = {
        let Ok(store) = st.open_store(Some(&cfg), &base_city) else {
            return api_err(StatusCode::INTERNAL_SERVER_ERROR, "无法打开数据库");
        };
        let mut cnt = 0usize;
        for item in items {
            let tags_csv = item.vibe_tags.join(",");
            if store
                .update_event_enrichment(
                    item.id,
                    &item.short_title,
                    &tags_csv,
                    &item.ai_comment,
                )
                .is_ok()
            {
                cnt += 1;
            }
        }
        (cnt, store.count_unenriched_active_events(Some(&city_name)))
    };
    Json(json!({
        "ok": true,
        "city": city_name,
        "enriched": enriched,
        "remaining": remaining,
    }))
    .into_response()
}
