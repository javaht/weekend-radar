//! 写接口的最小防护：绑定面判断 + token 校验 + 跨站 Origin 校验。

use axum::http::{HeaderMap, StatusCode};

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
    if let Ok(extra) = std::env::var("RADAR_CORS_ORIGINS") {
        for part in extra.split(',') {
            let t = part.trim();
            if !t.is_empty() {
                origins.push(t.to_string());
            }
        }
    }
    origins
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

pub fn require_write(headers: &HeaderMap) -> Result<(), (StatusCode, String)> {
    if let Some(origin_hv) = headers.get("origin") {
        let origin = origin_hv.to_str().unwrap_or("").trim().trim_end_matches('/');
        if !origin.is_empty() {
            let ok = allowed_origins()
                .iter()
                .any(|o| o.trim_end_matches('/') == origin);
            if !ok {
                return Err((StatusCode::FORBIDDEN, "跨站来源不允许写操作".into()));
            }
        }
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
