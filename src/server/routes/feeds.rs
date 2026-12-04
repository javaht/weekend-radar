//! 日历订阅 (.ics)、RSS 2.0 订阅源与顺路行程推荐接口。

use axum::extract::{Path, Query, State};
use axum::http::{header, HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::Json;
use chrono::{Datelike, Local};
use serde::Deserialize;
use std::collections::HashSet;

use crate::core::export::{build_ics_with_options, build_rss_with_self};
use crate::core::genre::{genre_of_rich, parse_disabled};
use crate::core::geo::{extract_district, is_indoor_event};
use crate::core::models::{price_tier, Event};
use crate::core::planner::{build_combo_from_events, suggest_weekend_combo_for_day};
use crate::core::timerange::{event_weekend_dates, parse_date, weekend_groups};
use crate::core::weather::{fetch_city_weather, summarize_weekend_weather};
use crate::server::auth::trust_proxy_headers;
use crate::server::routes::api_err;
use crate::server::state::AppState;

#[derive(Deserialize)]
pub struct FeedQuery {
    pub city: Option<String>,
    pub genre: Option<String>,
    pub district: Option<String>,
    pub weekend_only: Option<bool>,
    pub event_ids: Option<String>,
    pub price_tier: Option<String>,
    pub free_only: Option<bool>,
    pub indoor: Option<bool>,
    pub exclude_longrun: Option<bool>,
}

#[allow(clippy::too_many_arguments)]
fn filter_feed_events(
    events: Vec<Event>,
    city_name: &str,
    genre: Option<&str>,
    district: Option<&str>,
    weekend_only: bool,
    event_ids: Option<&str>,
    price_tier_f: Option<&str>,
    free_only: bool,
    indoor_f: Option<bool>,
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
        let g = genre_of_rich(&ev.name, &ev.venue, &ev.note, &ev.category);
        if let Some(gf) = genre {
            if !gf.is_empty() && gf != "ALL" && g != gf {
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
        let tier = price_tier(&ev.price_text, ev.is_free);
        if free_only && tier != "free" {
            continue;
        }
        if let Some(pt) = price_tier_f {
            if !pt.is_empty() && tier != pt {
                continue;
            }
        }
        if let Some(ind) = indoor_f {
            if is_indoor_event(&ev.name, &ev.venue, g, &ev.category) != Some(ind) {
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

    let (events, cancelled) = {
        let Ok(store) = st.open_store(Some(&cfg), &base_city) else {
            return api_err(StatusCode::INTERNAL_SERVER_ERROR, "无法打开数据库");
        };
        let act = store.get_active_events_as_objects(Some(&city_name));
        let gone = if q.event_ids.as_deref().is_none_or(|s| s.trim().is_empty()) {
            store.get_recently_gone_events(Some(&city_name), 7)
        } else {
            Vec::new()
        };
        (act, gone)
    };

    let picked = filter_feed_events(
        events,
        &city_name,
        q.genre.as_deref(),
        q.district.as_deref(),
        q.weekend_only.unwrap_or(false),
        q.event_ids.as_deref(),
        q.price_tier.as_deref(),
        q.free_only.unwrap_or(false),
        q.indoor,
    );
    let excl_long = q
        .exclude_longrun
        .unwrap_or_else(|| q.event_ids.as_deref().is_none_or(|s| s.trim().is_empty()));
    let ics = build_ics_with_options(&picked, &cancelled, &city_name, None, excl_long, 1);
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
    let ics = build_ics_with_options(&[ev], &[], &city_name, Some(&cal_name), false, 1);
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
        q.weekend_only.unwrap_or(false),
        q.event_ids.as_deref(),
        q.price_tier.as_deref(),
        q.free_only.unwrap_or(false),
        q.indoor,
    );
    let pub_url = cfg.get("push", "public_url").trim().trim_end_matches('/').to_string();
    let site_url = if !pub_url.is_empty() {
        pub_url
    } else {
        let trust_proxy = trust_proxy_headers(&cfg);
        let proto = if trust_proxy {
            headers
                .get("x-forwarded-proto")
                .and_then(|v| v.to_str().ok())
                .and_then(|s| s.split(',').next())
                .map(|s| s.trim())
                .filter(|s| matches!(*s, "http" | "https"))
                .unwrap_or("http")
        } else {
            "http"
        };
        let host = if trust_proxy {
            headers
                .get("x-forwarded-host")
                .or_else(|| headers.get(header::HOST))
        } else {
            headers.get(header::HOST)
        }
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.split(',').next())
        .map(|s| s.trim())
        .filter(|s| {
            !s.is_empty()
                && s.len() <= 255
                && s.chars()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | ':' | '-' | '[' | ']'))
        })
        .unwrap_or("127.0.0.1:8000");
        format!("{proto}://{host}")
    };
    let self_url = format!("{site_url}/api/feed.xml?city={}", urlencoding::encode(&city_name));
    let xml = build_rss_with_self(&picked, &city_name, &site_url, &self_url);
    ([(header::CONTENT_TYPE, "application/rss+xml; charset=utf-8")], xml).into_response()
}

#[derive(Deserialize)]
pub struct ComboPlanRequest {
    pub city: Option<String>,
    pub event_ids: Option<Vec<i64>>,
    pub district: Option<String>,
    pub offset: Option<usize>,
    pub day: Option<String>,
    pub genre: Option<String>,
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

    let disabled = parse_disabled(cfg.get("push", "disabled_genres"));
    let genre_filter = req.genre.as_deref().map(|s| s.trim()).filter(|s| !s.is_empty() && *s != "ALL");
    let filtered_events: Vec<Event> = events
        .into_iter()
        .filter(|e| {
            let g = genre_of_rich(&e.name, &e.venue, &e.note, &e.category);
            if !disabled.is_empty() && disabled.contains(g) {
                return false;
            }
            if let Some(gf) = genre_filter {
                return g == gf;
            }
            true
        })
        .collect();

    let plan = suggest_weekend_combo_for_day(
        &filtered_events,
        &city_name,
        w1_weather.as_ref(),
        req.district.as_deref(),
        3,
        req.offset.unwrap_or(0),
        Some(today),
        req.day.as_deref(),
    );
    Json(plan).into_response()
}
