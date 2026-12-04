pub mod auth;
pub mod config;
pub mod events;
pub mod feeds;
pub mod llm;
pub mod push;
pub mod radar;

use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use serde_json::json;

pub fn api_err(status: StatusCode, detail: impl Into<String>) -> Response {
    (status, axum::Json(json!({ "detail": detail.into() }))).into_response()
}
