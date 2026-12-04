pub mod auth;
pub mod config_io;
pub mod logger;
pub mod routes;
pub mod scheduler;
pub mod state;

use axum::extract::{DefaultBodyLimit, Request};
use axum::http::{header, HeaderName, HeaderValue, Method, StatusCode};
use axum::middleware::{self, Next};
use axum::response::{Html, Response};
use axum::routing::{delete, get, post};
use axum::{Json, Router};
use serde_json::json;
use std::net::SocketAddr;
use tower_http::cors::CorsLayer;
use tower_http::services::{ServeDir, ServeFile};

use crate::core::config::abspath;
use crate::pipeline::{EXIT_FAIL, EXIT_OK};
use crate::server::auth::allowed_origins;
use crate::server::routes::{auth as auth_routes, config, events, feeds, llm, push, radar};
use crate::server::scheduler::spawn_scheduler;
use crate::server::state::AppState;

async fn security_headers_middleware(req: Request, next: Next) -> Response {
    let is_asset = req.uri().path().starts_with("/assets/");
    let mut resp = next.run(req).await;
    let status = resp.status();
    let headers = resp.headers_mut();
    headers.insert(
        header::X_CONTENT_TYPE_OPTIONS,
        HeaderValue::from_static("nosniff"),
    );
    headers.insert(header::X_FRAME_OPTIONS, HeaderValue::from_static("DENY"));
    headers.insert(
        HeaderName::from_static("referrer-policy"),
        HeaderValue::from_static("strict-origin-when-cross-origin"),
    );
    headers.insert(
        HeaderName::from_static("permissions-policy"),
        HeaderValue::from_static("geolocation=(), microphone=(), camera=()"),
    );
    headers.insert(
        HeaderName::from_static("content-security-policy"),
        HeaderValue::from_static(
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' https: http: data:; font-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
        ),
    );

    let is_html = headers
        .get(header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .is_some_and(|ct| ct.to_ascii_lowercase().starts_with("text/html"));
    if is_html {
        headers.insert(
            header::CACHE_CONTROL,
            HeaderValue::from_static("no-cache, no-store, must-revalidate"),
        );
        headers.insert(header::PRAGMA, HeaderValue::from_static("no-cache"));
    } else if is_asset && status == StatusCode::OK {
        headers.insert(
            header::CACHE_CONTROL,
            HeaderValue::from_static("public, max-age=31536000, immutable"),
        );
    }
    resp
}

pub fn build_router(state: AppState) -> Router {
    let origins: Vec<HeaderValue> = allowed_origins()
        .into_iter()
        .filter_map(|o| HeaderValue::from_str(&o).ok())
        .collect();
    let cors = CorsLayer::new()
        .allow_origin(origins)
        .allow_credentials(false)
        .allow_methods([Method::GET, Method::POST, Method::PUT, Method::DELETE, Method::OPTIONS])
        .allow_headers(tower_http::cors::Any);

    let api = Router::new()
        .route("/api/health", get(|| async { Json(json!({ "status": "ok", "app": "weekend-radar" })) }))
        .route("/api/auth/status", get(auth_routes::get_auth_status))
        .route("/api/auth/register", post(auth_routes::register))
        .route("/api/auth/login", post(auth_routes::login))
        .route("/api/auth/logout", post(auth_routes::logout))
        // config & presets
        .route("/api/presets", get(config::get_presets))
        .route("/api/price-tiers", get(config::get_price_tiers))
        .route("/api/genres", get(config::get_genres).put(config::update_genres))
        .route("/api/config", get(config::get_config).put(config::update_config))
        .route("/api/config/secret", get(config::reveal_secret))
        // llm & push
        .route("/api/llm/models", post(llm::list_models))
        .route("/api/push/channels", get(push::list_supported_channels))
        .route("/api/push/test", post(push::test_push_channel))
        // events & insights
        .route("/api/events", get(events::list_events))
        .route("/api/events/import", post(events::import_events))
        .route("/api/events/grouped", get(events::get_grouped_events))
        .route("/api/events/stats", get(events::get_stats))
        .route("/api/weather", get(events::get_weather))
        .route("/api/sources/health", get(events::get_sources_health))
        .route("/api/runs", get(events::list_runs))
        .route("/api/reports", get(events::list_reports))
        .route("/api/reports/batch-delete", post(events::batch_delete_reports))
        .route(
            "/api/reports/:date",
            get(events::get_report_content).delete(events::delete_report),
        )
        // feeds & combo
        .route("/api/calendar.ics", get(feeds::get_calendar_ics))
        .route("/api/events/:event_id/calendar.ics", get(feeds::get_single_event_ics))
        .route("/api/feed.xml", get(feeds::get_rss_feed))
        .route("/api/plan/combo", post(feeds::plan_weekend_combo))
        // radar tasks & schedules & logs
        .route("/api/radar/status", get(radar::get_status))
        .route("/api/radar/schedules", get(radar::get_schedules).put(radar::upsert_schedule))
        .route("/api/radar/schedules/:sid", delete(radar::delete_schedule))
        .route("/api/radar/logs/stream", get(radar::stream_logs))
        .route("/api/radar/logs/clear", post(radar::clear_logs))
        .route("/api/radar/run", post(radar::trigger_run))
        .route("/api/radar/digest", post(radar::trigger_digest))
        .route("/api/radar/stop", post(radar::stop_run))
        .route("/api/radar/plan", post(radar::trigger_plan))
        .route("/api/radar/probe", post(radar::trigger_probe))
        .route("/api/radar/self-test", post(radar::trigger_self_test))
        .with_state(state)
        .layer(cors);

    let web_dist = abspath("web/dist");
    let router = if web_dist.is_dir() && web_dist.join("index.html").is_file() {
        let index_file = web_dist.join("index.html");
        let svc = ServeDir::new(web_dist).fallback(ServeFile::new(index_file));
        api.fallback_service(svc)
    } else {
        let guide = Html(
            r#"<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>Weekend Radar - 未构建前端</title>
<style>body{font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;max-width:620px;margin:80px auto;padding:0 20px;color:#111;line-height:1.7}code,pre{background:#f4f4f5;padding:2px 6px;border-radius:6px;font-family:monospace}pre{padding:12px 16px}</style></head>
<body><h2>Weekend Radar API 已就绪，但缺少前端构建产物</h2>
<p>未检测到 <code>web/dist/index.html</code>。请先构建 Web 控制台前端资源：</p>
<pre>cd web &amp;&amp; npm install &amp;&amp; npm run build</pre>
<p>构建完成后刷新此页面即可使用控制台；API 健康检查：<a href="/api/health">/api/health</a>。</p></body></html>"#,
        );
        api.fallback(get(move || async move { guide.clone() }))
    };

    router
        .layer(DefaultBodyLimit::max(1024 * 1024))
        .layer(middleware::from_fn(security_headers_middleware))
}

pub async fn do_serve(host: &str, port: u16) -> i32 {
    std::env::set_var("RADAR_SERVE_HOST", host);
    std::env::set_var("RADAR_SERVE_PORT", port.to_string());
    let display_host = if host == "0.0.0.0" { "127.0.0.1" } else { host };
    let state = AppState::new();
    let web_dist = abspath("web/dist");
    if !web_dist.join("index.html").is_file() {
        state.logger.log("[!] 未找到 web/dist/index.html，请先执行 `cd web && npm run build` 构建前端控制台");
    }
    state.logger.log(&format!("启动 Web 服务控制台: http://{display_host}:{port}"));

    spawn_scheduler(state.clone());
    let app = build_router(state);

    let addr = format!("{host}:{port}");
    let listener = match tokio::net::TcpListener::bind(&addr).await {
        Ok(l) => l,
        Err(e) => {
            eprintln!("[!] 绑定地址 {addr} 失败: {e}");
            return EXIT_FAIL;
        }
    };
    if let Err(e) = axum::serve(
        listener,
        app.into_make_service_with_connect_info::<SocketAddr>(),
    )
    .await
    {
        eprintln!("[!] Web 服务异常退出: {e}");
        return EXIT_FAIL;
    }
    EXIT_OK
}
