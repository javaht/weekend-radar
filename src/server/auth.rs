//! 写接口防护 + 邮箱密码注册/登录 + HttpOnly Session Cookie + 管理员鉴权。

use axum::http::{HeaderMap, HeaderValue, StatusCode};
use base64::engine::general_purpose::URL_SAFE_NO_PAD as B64URL;
use base64::Engine;
use hmac::{Hmac, Mac};
use rand::RngCore;
use regex::Regex;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::net::SocketAddr;
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};
use tokio::sync::Semaphore;

use crate::core::config::{load_config, RadarConfig};
use crate::core::store::UserRecord;
use crate::server::state::AppState;

type HmacSha256 = Hmac<Sha256>;

pub const SESSION_COOKIE_NAME: &str = "radar_session";
pub const SESSION_TTL_SECS: i64 = 7 * 24 * 3600;
pub const PBKDF2_ITERATIONS: u32 = 100_000;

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

fn is_valid_host_header(raw: &str) -> bool {
    let s = raw.trim();
    !s.is_empty()
        && s.len() <= 255
        && s.chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | ':' | '-' | '[' | ']'))
}

pub fn trust_proxy_headers(cfg: &RadarConfig) -> bool {
    if let Ok(v) = std::env::var("RADAR_TRUST_PROXY") {
        let low = v.trim().to_ascii_lowercase();
        if matches!(low.as_str(), "1" | "true" | "yes" | "on") {
            return true;
        }
        if matches!(low.as_str(), "0" | "false" | "no" | "off") {
            return false;
        }
    }
    let raw = cfg.get("server", "trust_proxy").trim().to_ascii_lowercase();
    matches!(raw.as_str(), "1" | "true" | "yes" | "on")
}

fn trust_proxy_env_or_cfg(cfg: Option<&RadarConfig>) -> bool {
    match cfg {
        Some(c) => trust_proxy_headers(c),
        None => trust_proxy_headers(&load_config(None)),
    }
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

    let trust_proxy = trust_proxy_env_or_cfg(None);
    let check_header = |hname: &str| -> bool {
        if let Some(hv) = headers.get(hname).and_then(|v| v.to_str().ok()) {
            let first = hv.split(',').next().unwrap_or("").trim();
            if is_valid_host_header(first) && norm_authority(first, Some(scheme)) == origin_auth {
                return true;
            }
        }
        false
    };

    if check_header("host") {
        return true;
    }
    if trust_proxy && check_header("x-forwarded-host") {
        return true;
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

fn constant_time_eq_bytes(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (x, y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

fn constant_time_eq(a: &str, b: &str) -> bool {
    constant_time_eq_bytes(a.as_bytes(), b.as_bytes())
}

pub fn pbkdf2_hmac_sha256(password: &[u8], salt: &[u8], iterations: u32, dk_len: usize) -> Vec<u8> {
    let mut out = Vec::with_capacity(dk_len);
    let mut block_idx: u32 = 1;
    while out.len() < dk_len {
        let mut mac = HmacSha256::new_from_slice(password).expect("HMAC accepts any key length");
        mac.update(salt);
        mac.update(&block_idx.to_be_bytes());
        let mut u: [u8; 32] = mac.finalize().into_bytes().into();
        let mut t = u;
        for _ in 1..iterations {
            let mut m = HmacSha256::new_from_slice(password).expect("HMAC accepts any key length");
            m.update(&u);
            u = m.finalize().into_bytes().into();
            for (dst, src) in t.iter_mut().zip(u.iter()) {
                *dst ^= *src;
            }
        }
        let take = (dk_len - out.len()).min(32);
        out.extend_from_slice(&t[..take]);
        block_idx += 1;
    }
    out
}

pub fn hash_password(password: &str) -> String {
    let mut salt = [0u8; 16];
    rand::thread_rng().fill_bytes(&mut salt);
    let dk = pbkdf2_hmac_sha256(password.as_bytes(), &salt, PBKDF2_ITERATIONS, 32);
    format!(
        "pbkdf2$sha256${}${}${}",
        PBKDF2_ITERATIONS,
        B64URL.encode(salt),
        B64URL.encode(dk)
    )
}

pub fn verify_password(password: &str, encoded: &str) -> bool {
    let parts: Vec<&str> = encoded.split('$').collect();
    if parts.len() != 5 || parts[0] != "pbkdf2" || parts[1] != "sha256" {
        return false;
    }
    let Ok(iters) = parts[2].parse::<u32>() else {
        return false;
    };
    if iters == 0 || iters > 2_000_000 {
        return false;
    }
    let Ok(salt) = B64URL.decode(parts[3]) else {
        return false;
    };
    let Ok(expected) = B64URL.decode(parts[4]) else {
        return false;
    };
    if expected.is_empty() {
        return false;
    }
    let actual = pbkdf2_hmac_sha256(password.as_bytes(), &salt, iters, expected.len());
    constant_time_eq_bytes(&actual, &expected)
}

fn pbkdf2_semaphore() -> &'static Semaphore {
    static SEM: OnceLock<Semaphore> = OnceLock::new();
    SEM.get_or_init(|| Semaphore::new(4))
}

pub async fn hash_password_async(password: String) -> Result<String, String> {
    let _permit = pbkdf2_semaphore()
        .acquire()
        .await
        .map_err(|_| "认证服务繁忙".to_string())?;
    tokio::task::spawn_blocking(move || hash_password(&password))
        .await
        .map_err(|e| format!("密码哈希失败: {e}"))
}

pub async fn verify_password_async(password: String, encoded: String) -> Result<bool, String> {
    let _permit = pbkdf2_semaphore()
        .acquire()
        .await
        .map_err(|_| "认证服务繁忙".to_string())?;
    tokio::task::spawn_blocking(move || verify_password(&password, &encoded))
        .await
        .map_err(|e| format!("密码校验失败: {e}"))
}

pub fn check_rate_limit(bucket: &str, key: &str, max_hits: usize, window: Duration) -> Result<(), u64> {
    static STORE: OnceLock<Mutex<HashMap<String, Vec<Instant>>>> = OnceLock::new();
    let map_lock = STORE.get_or_init(|| Mutex::new(HashMap::new()));
    let mut map = map_lock.lock().unwrap_or_else(|e| e.into_inner());
    let now = Instant::now();
    let cutoff = now.checked_sub(window).unwrap_or(now);

    if map.len() > 2000 {
        map.retain(|_, ts| {
            ts.retain(|t| *t > cutoff);
            !ts.is_empty()
        });
    }

    let full_key = format!("{bucket}:{key}");
    let entry = map.entry(full_key).or_default();
    entry.retain(|t| *t > cutoff);
    if entry.len() >= max_hits {
        let oldest = entry.first().copied().unwrap_or(now);
        let elapsed = now.saturating_duration_since(oldest);
        let retry = window.saturating_sub(elapsed).as_secs().max(1);
        return Err(retry);
    }
    entry.push(now);
    Ok(())
}

pub fn client_ip(headers: &HeaderMap, peer: Option<SocketAddr>, trust_proxy: bool) -> String {
    if trust_proxy {
        for hname in ["x-forwarded-for", "x-real-ip"] {
            if let Some(raw) = headers.get(hname).and_then(|v| v.to_str().ok()) {
                let first = raw.split(',').next().unwrap_or("").trim();
                if !first.is_empty() && first.len() <= 64 {
                    return first.to_string();
                }
            }
        }
    }
    peer.map(|p| p.ip().to_string())
        .unwrap_or_else(|| "unknown".to_string())
}

pub fn sha256_hex(input: &str) -> String {
    let digest = Sha256::digest(input.as_bytes());
    let mut out = String::with_capacity(digest.len() * 2);
    for b in digest {
        use std::fmt::Write;
        let _ = write!(&mut out, "{b:02x}");
    }
    out
}

pub fn generate_session_token() -> String {
    let mut buf = [0u8; 32];
    rand::thread_rng().fill_bytes(&mut buf);
    B64URL.encode(buf)
}

fn email_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$").unwrap())
}

pub fn normalize_and_validate_email(raw: &str) -> Result<String, String> {
    let email = raw.trim().to_ascii_lowercase();
    if email.is_empty() {
        return Err("请输入邮箱地址".into());
    }
    if email.len() > 254 || !email_re().is_match(&email) {
        return Err("邮箱格式不正确".into());
    }
    Ok(email)
}

pub fn validate_password(raw: &str) -> Result<(), String> {
    let n = raw.chars().count();
    if n < 8 {
        return Err("密码长度不能少于 8 位".into());
    }
    if n > 128 {
        return Err("密码长度不能超过 128 位".into());
    }
    Ok(())
}

pub fn now_utc_iso() -> String {
    chrono::Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true)
}

pub fn expires_utc_iso(ttl_secs: i64) -> String {
    (chrono::Utc::now() + chrono::Duration::seconds(ttl_secs))
        .to_rfc3339_opts(chrono::SecondsFormat::Secs, true)
}

pub fn extract_cookie(headers: &HeaderMap, name: &str) -> Option<String> {
    for hv in headers.get_all("cookie") {
        let Ok(raw) = hv.to_str() else {
            continue;
        };
        for pair in raw.split(';') {
            let trimmed = pair.trim();
            if let Some((k, v)) = trimmed.split_once('=') {
                if k.trim() == name {
                    let val = v.trim();
                    if !val.is_empty() {
                        return Some(val.to_string());
                    }
                }
            }
        }
    }
    None
}

fn force_secure_cookie(cfg: Option<&RadarConfig>) -> bool {
    if let Ok(v) = std::env::var("RADAR_SECURE_COOKIE") {
        let low = v.trim().to_ascii_lowercase();
        if matches!(low.as_str(), "1" | "true" | "yes" | "on") {
            return true;
        }
        if matches!(low.as_str(), "0" | "false" | "no" | "off") {
            return false;
        }
    }
    if let Some(c) = cfg {
        let raw = c.get("auth", "secure_cookie").trim().to_ascii_lowercase();
        if matches!(raw.as_str(), "1" | "true" | "yes" | "on") {
            return true;
        }
    }
    false
}

fn request_is_https(headers: &HeaderMap, cfg: Option<&RadarConfig>) -> bool {
    if force_secure_cookie(cfg) {
        return true;
    }
    if trust_proxy_env_or_cfg(cfg) {
        if let Some(proto) = headers.get("x-forwarded-proto").and_then(|v| v.to_str().ok()) {
            if proto
                .split(',')
                .next()
                .unwrap_or("")
                .trim()
                .eq_ignore_ascii_case("https")
            {
                return true;
            }
        }
    }
    if let Some(origin) = headers.get("origin").and_then(|v| v.to_str().ok()) {
        if origin.trim().to_ascii_lowercase().starts_with("https://") {
            return true;
        }
    }
    false
}

pub fn build_session_cookie(headers: &HeaderMap, token: Option<&str>, max_age: i64) -> HeaderValue {
    let val = token.unwrap_or("");
    let secure = if request_is_https(headers, None) {
        "; Secure"
    } else {
        ""
    };
    let s = format!(
        "{SESSION_COOKIE_NAME}={val}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}{secure}"
    );
    HeaderValue::from_str(&s).unwrap_or_else(|_| {
        HeaderValue::from_static("radar_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0")
    })
}

pub fn configured_admin_emails(cfg: &RadarConfig) -> HashSet<String> {
    let mut set = HashSet::new();
    let mut push_raw = |raw: &str| {
        for part in raw.split(|c: char| c == ',' || c == ';' || c.is_whitespace()) {
            let norm = part.trim().to_ascii_lowercase();
            if !norm.is_empty() {
                set.insert(norm);
            }
        }
    };
    push_raw(cfg.get("auth", "admin_emails"));
    if let Ok(v) = std::env::var("RADAR_ADMIN_EMAILS") {
        push_raw(&v);
    }
    if let Ok(v) = std::env::var("RADAR_ADMIN_EMAIL") {
        push_raw(&v);
    }
    set
}

pub fn allow_public_register(cfg: &RadarConfig) -> bool {
    if let Ok(v) = std::env::var("RADAR_ALLOW_REGISTER") {
        let low = v.trim().to_ascii_lowercase();
        if matches!(low.as_str(), "0" | "false" | "no" | "off") {
            return false;
        }
        if matches!(low.as_str(), "1" | "true" | "yes" | "on") {
            return true;
        }
    }
    let raw = cfg.get("auth", "allow_register").trim().to_ascii_lowercase();
    if raw.is_empty() {
        return true;
    }
    !matches!(raw.as_str(), "0" | "false" | "no" | "off")
}

fn has_valid_write_token(headers: &HeaderMap) -> bool {
    let token = std::env::var("RADAR_WRITE_TOKEN")
        .unwrap_or_default()
        .trim()
        .to_string();
    if token.is_empty() {
        return false;
    }
    let provided = headers
        .get("x-radar-token")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    constant_time_eq(provided, &token)
}

pub fn resolve_session_user(st: &AppState, headers: &HeaderMap) -> Option<UserRecord> {
    let token = extract_cookie(headers, SESSION_COOKIE_NAME)?;
    let token_hash = sha256_hex(&token);
    let store = st.open_store(None, "").ok()?;
    let now = now_utc_iso();
    store.get_user_by_session(&token_hash, &now).ok().flatten()
}

pub fn is_user_admin(user: &UserRecord, admin_emails: &HashSet<String>) -> bool {
    if user.role == "admin" {
        return true;
    }
    admin_emails.contains(&user.email.to_ascii_lowercase())
}

pub fn require_admin(st: &AppState, headers: &HeaderMap) -> Result<(), (StatusCode, String)> {
    if has_valid_write_token(headers) {
        return Ok(());
    }
    let cfg = st.get_cfg(None);
    let admin_emails = configured_admin_emails(&cfg);
    match resolve_session_user(st, headers) {
        Some(user) => {
            if is_user_admin(&user, &admin_emails) {
                Ok(())
            } else {
                Err((StatusCode::FORBIDDEN, "当前账号无后台管理权限".into()))
            }
        }
        None => Err((StatusCode::UNAUTHORIZED, "请先登录管理员账号".into())),
    }
}

pub fn require_admin_write(st: &AppState, headers: &HeaderMap) -> Result<(), (StatusCode, String)> {
    if !is_origin_allowed(headers) {
        return Err((StatusCode::FORBIDDEN, "跨站来源不允许写操作".into()));
    }
    require_admin(st, headers)
}

pub fn auth_status_for_state(st: &AppState, headers: &HeaderMap) -> Value {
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
    let token_ok = token_configured && origin_ok && constant_time_eq(provided, &token);

    let cfg = st.get_cfg(None);
    let admin_emails = configured_admin_emails(&cfg);
    let allow_register = allow_public_register(&cfg);
    let has_admin = st
        .open_store(None, "")
        .and_then(|s| s.count_admins())
        .map(|c| c > 0)
        .unwrap_or(false);

    let user = resolve_session_user(st, headers);
    let is_admin = token_ok
        || user
            .as_ref()
            .is_some_and(|u| is_user_admin(u, &admin_emails));
    let authenticated = user.is_some();

    let user_json = user.as_ref().map(|u| {
        let effective_role = if is_user_admin(u, &admin_emails) {
            "admin"
        } else {
            u.role.as_str()
        };
        json!({
            "id": u.id,
            "email": u.email,
            "role": effective_role,
        })
    });

    json!({
        "authenticated": authenticated,
        "is_admin": is_admin,
        "has_admin": has_admin,
        "admin_whitelist_enabled": !admin_emails.is_empty(),
        "allow_register": allow_register,
        "user": user_json,
        "public": public,
        "token_required": token_configured || public,
        "token_configured": token_configured,
        "unlocked": is_admin,
        "origin_ok": origin_ok,
    })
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
