//! 日历订阅 (.ics)、RSS 2.0 订阅源与顺路行程推荐接口。

use axum::extract::{Path, Query, State};
use axum::http::{header, HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::Json;
use chrono::{Datelike, Local};
use serde::Deserialize;
use std::collections::HashSet;

use crate::core::export::{build_ics, build_rss};
use crate::core::genre::genre_of;
use crate::core::geo::extract_district;
use crate::core::models::Event;
use crate::core::planner::{build_combo_from_events, suggest_weekend_combo};
use crate::core::timerange::{event_weekend_dates, parse_date, weekend_groups};
use crate::core::weather::{fetch_city_weather, summarize_weekend_weather};
use crate::server::routes::api_err;
use crate::server::state::AppState;

#[derive(Deserialize)]
pub struct FeedQuery {
    pub city: Option<String>,
    pub genre: Option<String>,
    pub district: Option<String>,
    pub weekend_only: Option<bool>,
    pub event_ids: Option<String>,
}

fn filter_feed_events(
    events: Vec<Event>,
    city_name: &str,
    genre: Option<&str>,
    district: Option<&str>,
    weekend_only: bool,
    event_ids: Option<&str>,
) -> Vec<Event> {
    let today = Local::now().date_naive();
    let yr = today.year();
    let id_set: Option<HashSet<i64>> = event_ids.map(|raw| {
        raw.split(',')
            .filter_map(|p| p.trim().parse::<i64>().ok())
            .collect()
    });

    let mut out = Vec::new();
    for mut ev in events {
        if let Some(ids) = &id_set {
            let Some(eid) = ev.extra.db_id else { continue };
            if !ids.contains(&eid) {
                continue;
            }
        }
        if let Some(g) = genre {
            if !g.is_empty() && g != "ALL" && genre_of(&ev.name, &ev.category) != g {
                continue;
            }
        }
        let dist = if !ev.district.trim().is_empty() {
            ev.district.trim().to_string()
        } else {
            extract_district(city_name, &ev.venue, &ev.note, &ev.name, "")
        };
        if ev.district.is_empty() {
            ev.district = dist.clone();
        }
        if let Some(df) = district {
            if !df.is_empty() && dist != df {
                continue;
            }
        }
        if weekend_only {
            let sd = parse_date(&ev.start_date, Some(yr));
            let ed = parse_date(&ev.end_date, Some(yr)).or(sd);
            if sd.is_none() || event_weekend_dates(sd, ed, today, 30).is_empty() {
                continue;
            }
        }
        out.push(ev);
    }
    out
}

pub async fn get_calendar_ics(State(st): State<AppState>, Query(q): Query<FeedQuery>) -> Response {
    let base_city = st.get_cfg(None).get("radar", "city").to_string();
    let cfg = st.get_cfg(q.city.as_deref());
    let city_name = cfg.get("radar", "city").to_string();

    let events = {
        let Ok(store) = st.open_store(Some(&cfg), &base_city) else {
            return api_err(StatusCode::INTERNAL_SERVER_ERROR, "无法打开数据库");
        };
        store.get_active_events_as_objects(Some(&city_name))
    };

    let picked = filter_feed_events(
        events,
        &city_name,
        q.genre.as_deref(),
        q.district.as_deref(),
        q.weekend_only.unwrap_or(false),
        q.event_ids.as_deref(),
    );
    let ics = build_ics(&picked, &city_name, None);
    (
        [
            (header::CONTENT_TYPE, "text/calendar; charset=utf-8"),
            (header::CONTENT_DISPOSITION, "inline; filename=\"weekend-radar.ics\""),
            (header::CACHE_CONTROL, "no-cache"),
        ],
        ics,
    )
        .into_response()
}

pub async fn get_single_event_ics(State(st): State<AppState>, Path(event_id): Path<i64>) -> Response {
    let base_city = st.get_cfg(None).get("radar", "city").to_string();
    let ev = {
        let Ok(store) = st.open_store(None, &base_city) else {
            return api_err(StatusCode::INTERNAL_SERVER_ERROR, "无法打开数据库");
        };
        store.get_event_by_id(event_id)
    };
    let Some(ev) = ev else {
        return api_err(StatusCode::NOT_FOUND, "活动不存在");
    };
    let city_name = if ev.extra.city.is_empty() {
        base_city
    } else {
        ev.extra.city.clone()
    };
    let cal_name = ev.name.clone();
    let ics = build_ics(&[ev], &city_name, Some(&cal_name));
    let disp = format!("attachment; filename=\"event-{event_id}.ics\"");
    (
        StatusCode::OK,
        [
            (header::CONTENT_TYPE.as_str(), "text/calendar; charset=utf-8".to_string()),
            (header::CONTENT_DISPOSITION.as_str(), disp),
        ],
        ics,
    )
        .into_response()
}

pub async fn get_rss_feed(
    State(st): State<AppState>,
    headers: HeaderMap,
    Query(q): Query<FeedQuery>,
) -> Response {
    let base_city = st.get_cfg(None).get("radar", "city").to_string();
    let cfg = st.get_cfg(q.city.as_deref());
    let city_name = cfg.get("radar", "city").to_string();

    let events = {
        let Ok(store) = st.open_store(Some(&cfg), &base_city) else {
            return api_err(StatusCode::INTERNAL_SERVER_ERROR, "无法打开数据库");
        };
        store.get_active_events_as_objects(Some(&city_name))
    };

    let picked = filter_feed_events(
        events,
        &city_name,
        q.genre.as_deref(),
        q.district.as_deref(),
        false,
        None,
    );
    let host = headers
        .get(header::HOST)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("127.0.0.1:8000");
    let site_url = format!("http://{host}");
    let xml = build_rss(&picked, &city_name, &site_url);
    ([(header::CONTENT_TYPE, "application/rss+xml; charset=utf-8")], xml).into_response()
}

#[derive(Deserialize)]
pub struct ComboPlanRequest {
    pub city: Option<String>,
    pub event_ids: Option<Vec<i64>>,
    pub district: Option<String>,
    pub offset: Option<usize>,
}

pub async fn plan_weekend_combo(
    State(st): State<AppState>,
    Json(req): Json<ComboPlanRequest>,
) -> Response {
    let base_city = st.get_cfg(None).get("radar", "city").to_string();
    let cfg = st.get_cfg(req.city.as_deref());
    let city_name = cfg.get("radar", "city").to_string();

    let events = {
        let Ok(store) = st.open_store(Some(&cfg), &base_city) else {
            return api_err(StatusCode::INTERNAL_SERVER_ERROR, "无法打开数据库");
        };
        store.get_active_events_as_objects(Some(&city_name))
    };

    let today = Local::now().date_naive();
    let groups = weekend_groups(today, 14);
    let w1_dates: Vec<String> = groups
        .first()
        .map(|(_, ds)| ds.iter().map(|d| d.format("%Y-%m-%d").to_string()).collect())
        .unwrap_or_default();
    let weather_map = fetch_city_weather(&city_name).await;
    let w1_weather = summarize_weekend_weather(&w1_dates, &weather_map);

    if let Some(ids) = req.event_ids.filter(|v| !v.is_empty()) {
        let id_set: HashSet<i64> = ids.into_iter().collect();
        let chosen: Vec<Event> = events
            .into_iter()
            .filter(|e| e.extra.db_id.is_some_and(|id| id_set.contains(&id)))
            .collect();
        if chosen.is_empty() {
            return api_err(StatusCode::NOT_FOUND, "未找到选中的活动");
        }
        return Json(build_combo_from_events(&chosen, &city_name, "", w1_weather.as_ref()))
            .into_response();
    }

    let plan = suggest_weekend_combo(
        &events,
        &city_name,
        w1_weather.as_ref(),
        req.district.as_deref(),
        3,
        req.offset.unwrap_or(0),
        Some(today),
    );
    Json(plan).into_response()
}
