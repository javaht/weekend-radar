pub mod auth;
pub mod config_io;
pub mod logger;
pub mod routes;
pub mod scheduler;
pub mod state;

use axum::http::{HeaderValue, Method};
use axum::routing::{delete, get, post};
use axum::{Json, Router};
use serde_json::json;
use tower_http::cors::CorsLayer;
use tower_http::services::{ServeDir, ServeFile};

use crate::core::config::abspath;
use crate::pipeline::{EXIT_FAIL, EXIT_OK};
use crate::server::auth::allowed_origins;
use crate::server::routes::{config, events, feeds, llm, push, radar};
use crate::server::scheduler::spawn_scheduler;
use crate::server::state::AppState;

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
    let docs_dir = abspath("docs");
    let static_dir = if web_dist.is_dir() { web_dist } else { docs_dir };

    if static_dir.is_dir() {
        let index_file = static_dir.join("index.html");
        let svc = ServeDir::new(static_dir).fallback(ServeFile::new(index_file));
        api.fallback_service(svc)
    } else {
        api
    }
}

pub async fn do_serve(host: &str, port: u16) -> i32 {
    std::env::set_var("RADAR_SERVE_HOST", host);
    let display_host = if host == "0.0.0.0" { "127.0.0.1" } else { host };
    let state = AppState::new();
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
    if let Err(e) = axum::serve(listener, app).await {
        eprintln!("[!] Web 服务异常退出: {e}");
        return EXIT_FAIL;
    }
    EXIT_OK
}
