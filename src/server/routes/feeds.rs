//! 日历订阅 (.ics)、RSS 2.0 订阅源与顺路行程推荐接口。

use axum::extract::{Path, Query, State};
use axum::http::{header, HeaderMap, HeaderName, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::Json;
use chrono::{Datelike, Local};
use serde::Deserialize;
use std::collections::HashSet;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};

use crate::core::export::{build_ics_with_options, build_rss_with_self};
use crate::core::genre::{genre_of_rich, parse_disabled};
use crate::core::geo::{extract_district, is_indoor_event};
use crate::core::models::{price_tier, Event};
use crate::core::planner::{build_combo_from_events, suggest_weekend_combo_for_day};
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
    disabled: &HashSet<String>,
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
    let explicit_genre = genre.map(str::trim).filter(|s| !s.is_empty() && *s != "ALL");

    let mut out = Vec::new();
    for mut ev in events {
        if let Some(ids) = &id_set {
            let Some(eid) = ev.extra.db_id else { continue };
            if !ids.contains(&eid) {
                continue;
            }
        }
        let g = genre_of_rich(&ev.name, &ev.venue, &ev.note, &ev.category);
        if let Some(gf) = explicit_genre {
            if g != gf {
                continue;
            }
        } else if id_set.is_none() && !disabled.is_empty() && disabled.contains(g) {
            continue;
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

    let disabled = parse_disabled(cfg.get("push", "disabled_genres"));
    let explicit_genre = q
        .genre
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty() && *s != "ALL");
    let has_explicit_ids = q.event_ids.as_deref().is_some_and(|s| !s.trim().is_empty());

    let picked = filter_feed_events(
        events,
        &city_name,
        q.genre.as_deref(),
        &disabled,
        q.district.as_deref(),
        q.weekend_only.unwrap_or(false),
        q.event_ids.as_deref(),
        q.price_tier.as_deref(),
        q.free_only.unwrap_or(false),
        q.indoor,
    );
    let cancelled: Vec<Event> = cancelled
        .into_iter()
        .filter(|ev| {
            let g = genre_of_rich(&ev.name, &ev.venue, &ev.note, &ev.category);
            if let Some(gf) = explicit_genre {
                g == gf
            } else if has_explicit_ids || disabled.is_empty() {
                true
            } else {
                !disabled.contains(g)
            }
        })
        .collect();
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

fn is_non_public_ip(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => is_non_public_v4(v4),
        IpAddr::V6(v6) => is_non_public_v6(v6),
    }
}

fn is_non_public_v4(ip: Ipv4Addr) -> bool {
    let o = ip.octets();
    ip.is_private()
        || ip.is_loopback()
        || ip.is_link_local()
        || ip.is_broadcast()
        || ip.is_documentation()
        || ip.is_unspecified()
        || ip.is_multicast()
        || (o[0] == 100 && (o[1] & 0b1100_0000) == 64)
}

fn is_non_public_v6(ip: Ipv6Addr) -> bool {
    if let Some(v4) = ip.to_ipv4_mapped() {
        return is_non_public_v4(v4);
    }
    let seg0 = ip.segments()[0];
    ip.is_loopback()
        || ip.is_unspecified()
        || ip.is_multicast()
        || (seg0 & 0xfe00) == 0xfc00
        || (seg0 & 0xffc0) == 0xfe80
}

fn is_safe_public_cover_url(raw: &str) -> Option<url::Url> {
    let u = url::Url::parse(raw.trim()).ok()?;
    if !matches!(u.scheme(), "http" | "https") {
        return None;
    }
    let host = u.host()?;
    match host {
        url::Host::Ipv4(v4) => {
            if is_non_public_v4(v4) {
                return None;
            }
        }
        url::Host::Ipv6(v6) => {
            if is_non_public_v6(v6) {
                return None;
            }
        }
        url::Host::Domain(dom) => {
            let d = dom.to_ascii_lowercase();
            if d == "localhost" || d.ends_with(".local") || d.ends_with(".internal") {
                return None;
            }
            if let Ok(ip) = d.parse::<IpAddr>() {
                if is_non_public_ip(ip) {
                    return None;
                }
            }
        }
    }
    Some(u)
}

fn infer_image_mime(ct_hdr: &str, url_path: &str) -> Option<String> {
    let ct = ct_hdr.split(';').next().unwrap_or("").trim().to_ascii_lowercase();
    if ct.starts_with("image/") && !ct.contains("svg") {
        return Some(ct);
    }
    let p = url_path.to_ascii_lowercase();
    if p.ends_with(".jpg") || p.ends_with(".jpeg") {
        Some("image/jpeg".to_string())
    } else if p.ends_with(".png") {
        Some("image/png".to_string())
    } else if p.ends_with(".webp") {
        Some("image/webp".to_string())
    } else if p.ends_with(".gif") {
        Some("image/gif".to_string())
    } else {
        None
    }
}

/// 同源代理库内活动的 `cover_url`，供前端 Canvas 绘制分享图时避免跨域污染。
pub async fn get_event_cover(State(st): State<AppState>, Path(event_id): Path<i64>) -> Response {
    let base_city = st.get_cfg(None).get("radar", "city").to_string();
    let ev = {
        let Ok(store) = st.open_store(None, &base_city) else {
            return StatusCode::INTERNAL_SERVER_ERROR.into_response();
        };
        store.get_event_by_id(event_id)
    };
    let Some(ev) = ev else {
        return StatusCode::NOT_FOUND.into_response();
    };
    if ev.cover_url.trim().is_empty() {
        return StatusCode::NOT_FOUND.into_response();
    }
    let Some(parsed) = is_safe_public_cover_url(&ev.cover_url) else {
        return StatusCode::BAD_REQUEST.into_response();
    };

    let client = match reqwest::Client::builder()
        .no_proxy()
        .timeout(std::time::Duration::from_secs(15))
        .build()
    {
        Ok(c) => c,
        Err(_) => return StatusCode::BAD_GATEWAY.into_response(),
    };

    // B 站会员购原图动辄 4~8MB，优先请求其 CDN @480w.jpg 缩略图，失败再回退原图
    let mut candidates = Vec::with_capacity(2);
    if parsed
        .host_str()
        .is_some_and(|h| h.to_ascii_lowercase().contains("hdslb.com"))
        && !parsed.path().contains('@')
        && parsed.query().is_none()
    {
        candidates.push(format!("{}@480w.jpg", parsed.as_str()));
    }
    candidates.push(parsed.as_str().to_string());

    for target_url in &candidates {
        let Some(t_parsed) = is_safe_public_cover_url(target_url) else {
            continue;
        };
        let mut req = client
            .get(t_parsed.as_str())
            .header(reqwest::header::USER_AGENT, crate::core::fetch::UA);
        if t_parsed
            .host_str()
            .is_some_and(|h| h.to_ascii_lowercase().contains("doubanio.com"))
        {
            req = req.header(reqwest::header::REFERER, "https://www.douban.com/");
        }

        let Ok(resp) = req.send().await else {
            continue;
        };
        if !resp.status().is_success() || is_safe_public_cover_url(resp.url().as_str()).is_none() {
            continue;
        }
        let ct_hdr = resp
            .headers()
            .get(reqwest::header::CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .to_string();
        let final_path = resp.url().path().to_string();
        let Some(mime) = infer_image_mime(&ct_hdr, &final_path) else {
            continue;
        };

        let Ok(bytes) = resp.bytes().await else {
            continue;
        };
        if bytes.is_empty() || bytes.len() > 20 * 1024 * 1024 {
            continue;
        }

        return (
            StatusCode::OK,
            [
                (header::CONTENT_TYPE, mime),
                (header::CACHE_CONTROL, "public, max-age=3600".to_string()),
                (
                    HeaderName::from_static("x-content-type-options"),
                    "nosniff".to_string(),
                ),
            ],
            bytes,
        )
            .into_response();
    }

    StatusCode::BAD_GATEWAY.into_response()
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

    let disabled = parse_disabled(cfg.get("push", "disabled_genres"));
    let picked = filter_feed_events(
        events,
        &city_name,
        q.genre.as_deref(),
        &disabled,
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
        let proto = headers
            .get("x-forwarded-proto")
            .and_then(|v| v.to_str().ok())
            .and_then(|s| s.split(',').next())
            .map(|s| s.trim())
            .filter(|s| matches!(*s, "http" | "https"))
            .unwrap_or("http");
        let host = headers
            .get("x-forwarded-host")
            .or_else(|| headers.get(header::HOST))
            .and_then(|v| v.to_str().ok())
            .and_then(|s| s.split(',').next())
            .map(|s| s.trim())
            .filter(|s| !s.is_empty())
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
