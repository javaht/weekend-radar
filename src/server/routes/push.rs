//! 推送通道测试与支持渠道查询接口。

use axum::extract::State;
use axum::http::{HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::Json;
use serde::Deserialize;
use serde_json::json;
use std::collections::BTreeMap;

use crate::core::push::{send as push_send, SUPPORTED_CHANNELS};
use crate::server::auth::{require_admin, require_admin_write};
use crate::server::config_io::{
    allow_private_urls, validate_outbound_url_with_dns, validate_url_value,
};
use crate::server::routes::api_err;
use crate::server::state::AppState;

#[derive(Deserialize)]
pub struct PushTestRequest {
    pub channel: String,
    pub title: Option<String>,
    pub body: Option<String>,
    pub webhook: Option<String>,
    pub secret: Option<String>,
    pub pushkey: Option<String>,
    pub fields: Option<BTreeMap<String, String>>,
}

pub async fn list_supported_channels(State(st): State<AppState>, headers: HeaderMap) -> Response {
    if let Err((code, msg)) = require_admin(&st, &headers) {
        return api_err(code, msg);
    }
    Json(json!({ "channels": SUPPORTED_CHANNELS })).into_response()
}

pub async fn test_push_channel(
    State(st): State<AppState>,
    headers: HeaderMap,
    Json(req): Json<PushTestRequest>,
) -> Response {
    if let Err((code, msg)) = require_admin_write(&st, &headers) {
        return api_err(code, msg);
    }
    let mut pcfg = st.get_cfg(None);

    let allow_priv = allow_private_urls();
    if let Some(wh) = &req.webhook {
        if !wh.is_empty() {
            if let Err(e) = validate_url_value("push", "webhook", wh) {
                return api_err(StatusCode::BAD_REQUEST, e);
            }
            if let Err(e) = validate_outbound_url_with_dns(wh, allow_priv, allow_priv).await {
                return api_err(StatusCode::BAD_REQUEST, e);
            }
        }
    }

    pcfg.set("push", "channel", &req.channel);
    if let Some(wh) = &req.webhook {
        if !wh.is_empty() {
            pcfg.set("push", "webhook", wh);
            match req.channel.as_str() {
                "feishu" => pcfg.set("push", "feishu_webhook", wh),
                "wecom" => pcfg.set("push", "wecom_webhook", wh),
                "dingtalk" => pcfg.set("push", "dingtalk_webhook", wh),
                "pushdeer" => pcfg.set("push", "endpoint", wh),
                "bark" => pcfg.set("push", "bark_url", wh),
                _ => {}
            }
        }
    }

    let key_val = req
        .pushkey
        .as_deref()
        .or(req.secret.as_deref())
        .unwrap_or("")
        .trim()
        .to_string();
    if !key_val.is_empty() {
        pcfg.set("push", "secret", &key_val);
        pcfg.set("push", "pushkey", &key_val);
        match req.channel.as_str() {
            "feishu" => pcfg.set("push", "feishu_secret", &key_val),
            "dingtalk" => pcfg.set("push", "dingtalk_secret", &key_val),
            "wecom" => pcfg.set("push", "wecom_key", &key_val),
            "pushdeer" => pcfg.set("push", "pushkey", &key_val),
            "bark" => pcfg.set("push", "bark_key", &key_val),
            "serverchan" => pcfg.set("push", "serverchan_sendkey", &key_val),
            "telegram" => {
                if key_val.chars().all(|c| c.is_ascii_digit())
                    || key_val.starts_with('@')
                    || key_val.starts_with('-')
                {
                    pcfg.set("push", "telegram_chat_id", &key_val);
                } else {
                    pcfg.set("push", "telegram_bot_token", &key_val);
                }
            }
            _ => {}
        }
    }

    if let Some(fields) = req.fields {
        for (k, v) in fields {
            if let Err(e) = validate_url_value("push", &k, &v) {
                return api_err(StatusCode::BAD_REQUEST, e);
            }
            if (k == "base_url" || k == "endpoint" || k.contains("webhook") || k.ends_with("_url"))
                && !v.trim().is_empty()
            {
                if let Err(e) = validate_outbound_url_with_dns(&v, allow_priv, allow_priv).await {
                    return api_err(StatusCode::BAD_REQUEST, e);
                }
            }
            pcfg.set("push", &k, &v);
        }
    }

    let log = st.log_fn();
    log(&format!("触发通道测试: {}", req.channel));
    let title = req
        .title
        .unwrap_or_else(|| "周末活动雷达 - 测试推送".to_string());
    let body = req
        .body
        .unwrap_or_else(|| "这是一条来自 Weekend Radar 控制台的测试通知。通道配置正常！".to_string());
    let res = push_send(&pcfg, &title, &body, &log, 25).await;
    Json(json!({
        "ok": res.ok,
        "status": res.status,
        "channel": res.channel,
        "body": res.body,
        "err": res.err,
    }))
    .into_response()
}
