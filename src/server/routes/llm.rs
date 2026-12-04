//! LLM 可用模型列表拉取接口。

use axum::extract::State;
use axum::http::{HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::Json;
use serde::Deserialize;
use serde_json::json;

use crate::core::llm::fetch_model_ids;
use crate::server::auth::require_admin_write;
use crate::server::config_io::{
    allow_private_urls, validate_outbound_url_with_dns, validate_url_value, MASK,
};
use crate::server::routes::api_err;
use crate::server::state::AppState;

#[derive(Deserialize)]
pub struct ModelsRequest {
    pub base_url: Option<String>,
    pub key: Option<String>,
    pub mode: Option<String>,
    pub provider: Option<String>,
}

pub async fn list_models(
    State(st): State<AppState>,
    headers: HeaderMap,
    Json(req): Json<ModelsRequest>,
) -> Response {
    if let Err((code, msg)) = require_admin_write(&st, &headers) {
        return api_err(code, msg);
    }
    let mut cfg = st.get_cfg(None);
    for (field, raw_opt) in [
        ("base_url", req.base_url),
        ("key", req.key),
        ("mode", req.mode),
        ("provider", req.provider),
    ] {
        let Some(raw) = raw_opt else { continue };
        let val = raw.trim();
        if val.is_empty() || val == MASK {
            continue;
        }
        if field == "base_url" {
            if let Err(e) = validate_url_value("llm", field, val) {
                return api_err(StatusCode::BAD_REQUEST, e);
            }
            let allow_priv = allow_private_urls();
            if let Err(e) = validate_outbound_url_with_dns(val, true, allow_priv).await {
                return api_err(StatusCode::BAD_REQUEST, e);
            }
        }
        cfg.set("llm", field, val);
    }
    let log = st.log_fn();
    let (ids, note) = fetch_model_ids(&cfg, 12, &log).await;
    let count = ids.len();
    Json(json!({
        "ok": !ids.is_empty(),
        "models": ids,
        "count": count,
        "current": cfg.get("llm", "model"),
        "note": note,
    }))
    .into_response()
}
