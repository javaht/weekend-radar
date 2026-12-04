//! 写接口的最小防护：绑定面判断 + token 校验 + 跨站 Origin 校验。

use axum::http::{HeaderMap, StatusCode};
use serde_json::{json, Value};

pub fn is_local_host(host: &str) -> bool {
    matches!(
        host.trim(),
        "127.0.0.1" | "localhost" | "::1" | "0:0:0:0:0:0:0:1"
    )
}

pub fn allowed_origins() -> Vec<String> {
    let mut origins = vec![
        "http://127.0.0.1:8000".to_string(),
        "http://localhost:8000".to_string(),
    ];
    if let Ok(port) = std::env::var("RADAR_SERVE_PORT") {
        let p = port.trim();
        if !p.is_empty() && p != "8000" {
            origins.push(format!("http://127.0.0.1:{p}"));
            origins.push(format!("http://localhost:{p}"));
        }
    }
    if let Ok(extra) = std::env::var("RADAR_CORS_ORIGINS") {
        for part in extra.split(',') {
            let t = part.trim().trim_end_matches('/');
            if !t.is_empty() && !origins.iter().any(|x| x == t) {
                origins.push(t.to_string());
            }
        }
    }
    origins
}

fn norm_authority(raw: &str, scheme_hint: Option<&str>) -> String {
    let s = raw.trim().to_ascii_lowercase();
    if let Some(rest) = s.strip_suffix(":80") {
        if scheme_hint != Some("https") {
            return rest.to_string();
        }
    }
    if let Some(rest) = s.strip_suffix(":443") {
        if scheme_hint == Some("https") {
            return rest.to_string();
        }
    }
    s
}

pub fn is_same_origin(headers: &HeaderMap, origin: &str) -> bool {
    let Ok(parsed) = url::Url::parse(origin) else {
        return false;
    };
    let Some(host) = parsed.host_str() else {
        return false;
    };
    let scheme = parsed.scheme();
    let origin_auth = match parsed.port() {
        Some(p) => format!("{}:{}", host.to_ascii_lowercase(), p),
        None => host.to_ascii_lowercase(),
    };

    for hname in ["x-forwarded-host", "host"] {
        if let Some(hv) = headers.get(hname).and_then(|v| v.to_str().ok()) {
            let first = hv.split(',').next().unwrap_or("").trim();
            if !first.is_empty() && norm_authority(first, Some(scheme)) == origin_auth {
                return true;
            }
        }
    }
    false
}

pub fn is_origin_allowed(headers: &HeaderMap) -> bool {
    let Some(origin_hv) = headers.get("origin") else {
        return true;
    };
    let origin = origin_hv.to_str().unwrap_or("").trim().trim_end_matches('/');
    if origin.is_empty() {
        return true;
    }
    if is_same_origin(headers, origin) {
        return true;
    }
    allowed_origins()
        .iter()
        .any(|o| o.trim_end_matches('/') == origin)
}

pub fn writes_are_public() -> bool {
    if let Ok(pub_flag) = std::env::var("RADAR_SERVE_PUBLIC") {
        if matches!(
            pub_flag.trim().to_lowercase().as_str(),
            "1" | "true" | "yes" | "on"
        ) {
            return true;
        }
    }
    let host = std::env::var("RADAR_SERVE_HOST").unwrap_or_else(|_| "127.0.0.1".into());
    !is_local_host(&host)
}

fn constant_time_eq(a: &str, b: &str) -> bool {
    let ab = a.as_bytes();
    let bb = b.as_bytes();
    if ab.len() != bb.len() {
        return false;
    }
    let mut diff = 0u8;
    for (x, y) in ab.iter().zip(bb.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

pub fn auth_status(headers: &HeaderMap) -> Value {
    let public = writes_are_public();
    let token = std::env::var("RADAR_WRITE_TOKEN")
        .unwrap_or_default()
        .trim()
        .to_string();
    let token_configured = !token.is_empty();
    let origin_ok = is_origin_allowed(headers);
    let provided = headers
        .get("x-radar-token")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    let unlocked = if token_configured {
        origin_ok && constant_time_eq(provided, &token)
    } else {
        origin_ok && !public
    };
    json!({
        "public": public,
        "token_required": token_configured || public,
        "token_configured": token_configured,
        "unlocked": unlocked,
        "origin_ok": origin_ok,
    })
}

pub fn require_write(headers: &HeaderMap) -> Result<(), (StatusCode, String)> {
    if !is_origin_allowed(headers) {
        return Err((StatusCode::FORBIDDEN, "跨站来源不允许写操作".into()));
    }

    let token = std::env::var("RADAR_WRITE_TOKEN")
        .unwrap_or_default()
        .trim()
        .to_string();
    if token.is_empty() {
        if writes_are_public() {
            return Err((
                StatusCode::FORBIDDEN,
                "服务已对外暴露但未配置 RADAR_WRITE_TOKEN，写操作已禁用".into(),
            ));
        }
        return Ok(());
    }

    let provided = headers
        .get("x-radar-token")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    if !constant_time_eq(provided, &token) {
        return Err((StatusCode::FORBIDDEN, "无效或未提供的写操作 token".into()));
    }
    Ok(())
}
