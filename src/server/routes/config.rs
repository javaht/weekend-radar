//! 配置查看与在线修改、城市/模型预设字典。

use axum::extract::{Query, State};
use axum::http::{HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::Json;
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashSet};

use crate::core::config::{city_presets_list, writable_config_paths, RadarConfig};
use crate::core::genre::{dump_genres, is_known_genre, parse_disabled, GENRES};
use crate::core::llm::PROVIDER_PRESETS;
use crate::core::models::{price_tier_label, PRICE_TIERS};
use crate::server::auth::{require_admin, require_admin_write};
use crate::server::config_io::{
    is_web_locked_key, mask_sections_json, replace_ini_lines, split_changes_with_clear,
    validate_ini_entry, validate_url_value, ChangesMap, LOCAL_HEADER,
};
use crate::server::routes::api_err;
use crate::server::state::AppState;

pub async fn get_presets(State(st): State<AppState>) -> Response {
    let base_city = st.get_cfg(None).get("radar", "city").to_string();
    let counts = st
        .open_store(None, &base_city)
        .map(|s| s.get_city_active_counts())
        .unwrap_or_default();
    let cities: Vec<Value> = city_presets_list()
        .iter()
        .map(|p| {
            json!({
                "name": p.name,
                "adcode": p.adcode,
                "damai_city": p.damai_city,
                "bendibao_city": p.bendibao_city,
                "douban_city": p.douban_city,
                "active_count": counts.get(&p.name).copied().unwrap_or(0),
            })
        })
        .collect();
    let providers: Vec<Value> = PROVIDER_PRESETS
        .iter()
        .map(|p| {
            json!({
                "name": p.name,
                "base_url": p.base_url,
                "mode": p.mode,
                "model": p.model,
            })
        })
        .collect();
    let genres: Vec<Value> = GENRES
        .iter()
        .map(|(k, v)| json!({ "id": k, "label": v }))
        .collect();
    Json(json!({
        "default_city": base_city,
        "cities": cities,
        "providers": providers,
        "genres": genres,
    }))
    .into_response()
}

pub async fn get_price_tiers() -> Response {
    let tiers: Vec<Value> = PRICE_TIERS
        .iter()
        .map(|t| json!({ "id": t, "label": price_tier_label(t) }))
        .collect();
    Json(json!({ "tiers": tiers })).into_response()
}

pub async fn get_genres(State(st): State<AppState>, headers: HeaderMap) -> Response {
    if let Err((code, msg)) = require_admin(&st, &headers) {
        return api_err(code, msg);
    }
    let cfg = st.get_cfg(None);
    let disabled = parse_disabled(cfg.get("push", "disabled_genres"));
    let genres: Vec<Value> = GENRES
        .iter()
        .map(|(k, v)| json!({ "id": k, "label": v, "enabled": !disabled.contains(*k) }))
        .collect();
    Json(json!({ "genres": genres })).into_response()
}

#[derive(Deserialize)]
pub struct GenrePrefsRequest {
    #[serde(default)]
    pub disabled: Vec<String>,
}

pub async fn update_genres(
    State(st): State<AppState>,
    headers: HeaderMap,
    Json(req): Json<GenrePrefsRequest>,
) -> Response {
    if let Err((code, msg)) = require_admin_write(&st, &headers) {
        return api_err(code, msg);
    }
    let unknown: Vec<&str> = req
        .disabled
        .iter()
        .map(|s| s.as_str())
        .filter(|g| !is_known_genre(g))
        .collect();
    if !unknown.is_empty() {
        return api_err(
            StatusCode::BAD_REQUEST,
            format!("未知品类: {}", unknown.join(", ")),
        );
    }
    let set: HashSet<String> = req.disabled.into_iter().collect();
    let mut changes = ChangesMap::new();
    let mut push_map = BTreeMap::new();
    push_map.insert("disabled_genres".to_string(), dump_genres(&set));
    changes.insert("push".to_string(), push_map);

    let (ini_path, _) = match writable_config_paths() {
        Ok(p) => p,
        Err(e) => return api_err(StatusCode::INTERNAL_SERVER_ERROR, e),
    };
    if let Err(e) = replace_ini_lines(&ini_path, &changes, "") {
        return api_err(StatusCode::INTERNAL_SERVER_ERROR, format!("保存失败: {e}"));
    }
    let cfg = st.get_cfg(None);
    let disabled = parse_disabled(cfg.get("push", "disabled_genres"));
    let genres: Vec<Value> = GENRES
        .iter()
        .map(|(k, v)| json!({ "id": k, "label": v, "enabled": !disabled.contains(*k) }))
        .collect();
    Json(json!({
        "message": "品类推送偏好已保存",
        "genres": genres,
    }))
    .into_response()
}

fn config_payload(cfg: &RadarConfig) -> Value {
    let sources_obj = if !cfg.source_templates.items.is_empty() {
        cfg.source_templates.to_map()
    } else {
        cfg.sources.to_map()
    };
    json!({
        "sections": mask_sections_json(cfg),
        "sources": sources_obj,
    })
}

pub async fn get_config(State(st): State<AppState>, headers: HeaderMap) -> Response {
    if let Err((code, msg)) = require_admin(&st, &headers) {
        return api_err(code, msg);
    }
    let cfg = st.get_cfg(None);
    let mut payload = config_payload(&cfg);
    if let Some(obj) = payload.as_object_mut() {
        obj.insert("message".into(), Value::String("ok".into()));
    }
    Json(payload).into_response()
}

#[derive(Deserialize)]
pub struct SecretQuery {
    pub section: Option<String>,
    pub key: Option<String>,
}

pub async fn reveal_secret(
    State(st): State<AppState>,
    headers: HeaderMap,
    Query(q): Query<SecretQuery>,
) -> Response {
    if let Err((code, msg)) = require_admin(&st, &headers) {
        return api_err(code, msg);
    }
    let sec = q.section.as_deref().unwrap_or("llm");
    let key = q.key.as_deref().unwrap_or("key");
    let cfg = st.get_cfg(None);
    let val = cfg.get(sec, key).trim().to_string();
    Json(json!({
        "value": val,
        "configured": !val.is_empty(),
    }))
    .into_response()
}

#[derive(Deserialize)]
pub struct UpdateConfigRequest {
    #[serde(default)]
    pub sections: BTreeMap<String, BTreeMap<String, Value>>,
    pub sources: Option<BTreeMap<String, Value>>,
    #[serde(default)]
    pub clear_secrets: Vec<String>,
}

fn val_to_string(v: &Value) -> Option<String> {
    match v {
        Value::Null => None,
        Value::String(s) => Some(s.clone()),
        Value::Bool(b) => Some(if *b { "true".into() } else { "false".into() }),
        Value::Number(n) => Some(n.to_string()),
        other => Some(other.to_string()),
    }
}

pub async fn update_config(
    State(st): State<AppState>,
    headers: HeaderMap,
    Json(req): Json<UpdateConfigRequest>,
) -> Response {
    if let Err((code, msg)) = require_admin_write(&st, &headers) {
        return api_err(code, msg);
    }
    let (ini_path, local_path) = match writable_config_paths() {
        Ok(p) => p,
        Err(e) => return api_err(StatusCode::INTERNAL_SERVER_ERROR, e),
    };

    let mut changes = ChangesMap::new();
    for (sec_name, kv) in req.sections {
        if sec_name == "sources" {
            continue;
        }
        let sec = changes.entry(sec_name.clone()).or_default();
        for (k, v) in kv {
            if sec_name == "extra" && k == "city" {
                continue;
            }
            if let Some(s) = val_to_string(&v) {
                sec.insert(k, s);
            }
        }
    }
    if let Some(srcs) = req.sources {
        let sec = changes.entry("sources".to_string()).or_default();
        for (k, v) in srcs {
            if let Some(s) = val_to_string(&v) {
                sec.insert(k, s);
            }
        }
    }

    for (sec_name, kv) in &changes {
        for (k, v) in kv {
            if is_web_locked_key(sec_name, k) {
                return api_err(
                    StatusCode::BAD_REQUEST,
                    format!("出于安全考虑，不允许通过 Web 修改 {sec_name}.{k}"),
                );
            }
            if let Err(e) = validate_ini_entry(sec_name, k, v) {
                return api_err(StatusCode::BAD_REQUEST, e);
            }
            if let Err(e) = validate_url_value(sec_name, k, v) {
                return api_err(StatusCode::BAD_REQUEST, e);
            }
        }
    }

    let clear_set: HashSet<String> = req.clear_secrets.into_iter().collect();
    let (public, private) = split_changes_with_clear(&changes, &local_path, &clear_set);
    if let Err(e) = replace_ini_lines(&ini_path, &public, "") {
        return api_err(StatusCode::INTERNAL_SERVER_ERROR, format!("写入配置失败: {e}"));
    }
    if !private.is_empty() {
        if let Err(e) = replace_ini_lines(&local_path, &private, LOCAL_HEADER) {
            return api_err(StatusCode::INTERNAL_SERVER_ERROR, format!("写入本地配置失败: {e}"));
        }
    }

    let new_cfg = st.get_cfg(None);
    let mut payload = config_payload(&new_cfg);
    if let Some(obj) = payload.as_object_mut() {
        obj.insert("message".into(), Value::String("配置更新成功".into()));
    }
    Json(payload).into_response()
}
