//! 邮箱 + 密码注册、登录、登出与会话状态接口。

use axum::extract::{ConnectInfo, State};
use axum::http::{header::SET_COOKIE, HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::Json;
use serde::Deserialize;
use serde_json::json;
use std::net::SocketAddr;
use std::time::Duration;

use crate::core::store::CreateUserError;
use crate::server::auth::{
    allow_public_register, auth_status_for_state, build_session_cookie, check_rate_limit, client_ip,
    configured_admin_emails, expires_utc_iso, extract_cookie, generate_session_token,
    hash_password_async, is_origin_allowed, is_user_admin, normalize_and_validate_email,
    now_utc_iso, sha256_hex, trust_proxy_headers, validate_password, verify_password_async,
    SESSION_COOKIE_NAME, SESSION_TTL_SECS,
};
use crate::server::routes::api_err;
use crate::server::state::AppState;

#[derive(Deserialize)]
pub struct AuthCredentialsRequest {
    #[serde(default)]
    pub email: String,
    #[serde(default)]
    pub password: String,
}

pub async fn get_auth_status(State(st): State<AppState>, headers: HeaderMap) -> Response {
    Json(auth_status_for_state(&st, &headers)).into_response()
}

pub async fn register(
    State(st): State<AppState>,
    peer: Option<ConnectInfo<SocketAddr>>,
    headers: HeaderMap,
    Json(req): Json<AuthCredentialsRequest>,
) -> Response {
    if !is_origin_allowed(&headers) {
        return api_err(StatusCode::FORBIDDEN, "跨站来源不允许注册");
    }
    let cfg = st.get_cfg(None);
    let ip = client_ip(&headers, peer.map(|c| c.0), trust_proxy_headers(&cfg));
    if let Err(retry) = check_rate_limit("register_ip", &ip, 5, Duration::from_secs(600)) {
        return api_err(
            StatusCode::TOO_MANY_REQUESTS,
            format!("注册请求过于频繁，请 {retry} 秒后再试"),
        );
    }

    let email = match normalize_and_validate_email(&req.email) {
        Ok(e) => e,
        Err(msg) => return api_err(StatusCode::BAD_REQUEST, msg),
    };
    if let Err(msg) = validate_password(&req.password) {
        return api_err(StatusCode::BAD_REQUEST, msg);
    }

    let admin_emails = configured_admin_emails(&cfg);
    let allow_register = allow_public_register(&cfg);
    let pw_hash = match hash_password_async(req.password).await {
        Ok(h) => h,
        Err(e) => return api_err(StatusCode::INTERNAL_SERVER_ERROR, e),
    };

    let store = match st.open_store(None, "") {
        Ok(s) => s,
        Err(e) => return api_err(StatusCode::INTERNAL_SERVER_ERROR, format!("数据库打开失败: {e}")),
    };

    let user = match store.create_user(&email, &pw_hash, &admin_emails, allow_register) {
        Ok(u) => u,
        Err(CreateUserError::EmailExists) => {
            return api_err(StatusCode::CONFLICT, "该邮箱已注册，请直接登录");
        }
        Err(CreateUserError::RegistrationClosed) => {
            return api_err(StatusCode::FORBIDDEN, "当前站点未开放普通用户注册，请联系管理员");
        }
        Err(CreateUserError::Db(e)) => {
            return api_err(StatusCode::INTERNAL_SERVER_ERROR, format!("注册失败: {e}"));
        }
    };

    let token = generate_session_token();
    let token_hash = sha256_hex(&token);
    let now = now_utc_iso();
    let exp = expires_utc_iso(SESSION_TTL_SECS);
    if let Err(e) = store.create_session(user.id, &token_hash, &now, &exp) {
        return api_err(StatusCode::INTERNAL_SERVER_ERROR, format!("创建会话失败: {e}"));
    }

    let is_admin = is_user_admin(&user, &admin_emails);
    let cookie = build_session_cookie(&headers, Some(&token), SESSION_TTL_SECS);
    let mut resp = Json(json!({
        "ok": true,
        "authenticated": true,
        "is_admin": is_admin,
        "has_admin": is_admin || store.count_admins().map(|c| c > 0).unwrap_or(false),
        "admin_whitelist_enabled": !admin_emails.is_empty(),
        "allow_register": allow_register,
        "user": {
            "id": user.id,
            "email": user.email,
            "role": user.role,
        },
    }))
    .into_response();
    resp.headers_mut().insert(SET_COOKIE, cookie);
    resp
}

pub async fn login(
    State(st): State<AppState>,
    peer: Option<ConnectInfo<SocketAddr>>,
    headers: HeaderMap,
    Json(req): Json<AuthCredentialsRequest>,
) -> Response {
    if !is_origin_allowed(&headers) {
        return api_err(StatusCode::FORBIDDEN, "跨站来源不允许登录");
    }
    let cfg = st.get_cfg(None);
    let ip = client_ip(&headers, peer.map(|c| c.0), trust_proxy_headers(&cfg));
    if let Err(retry) = check_rate_limit("login_ip", &ip, 20, Duration::from_secs(300)) {
        return api_err(
            StatusCode::TOO_MANY_REQUESTS,
            format!("登录尝试过于频繁，请 {retry} 秒后再试"),
        );
    }

    let email = match normalize_and_validate_email(&req.email) {
        Ok(e) => e,
        Err(msg) => return api_err(StatusCode::BAD_REQUEST, msg),
    };
    if let Err(retry) = check_rate_limit(
        "login_acct",
        &format!("{ip}:{email}"),
        10,
        Duration::from_secs(300),
    ) {
        return api_err(
            StatusCode::TOO_MANY_REQUESTS,
            format!("登录尝试过于频繁，请 {retry} 秒后再试"),
        );
    }
    if req.password.is_empty() {
        return api_err(StatusCode::BAD_REQUEST, "请输入密码");
    }

    let admin_emails = configured_admin_emails(&cfg);
    let allow_register = allow_public_register(&cfg);

    let store = match st.open_store(None, "") {
        Ok(s) => s,
        Err(e) => return api_err(StatusCode::INTERNAL_SERVER_ERROR, format!("数据库打开失败: {e}")),
    };

    let (mut user, pw_hash) = match store.get_user_by_email(&email) {
        Ok(Some(pair)) => pair,
        Ok(None) => return api_err(StatusCode::UNAUTHORIZED, "邮箱或密码错误"),
        Err(e) => return api_err(StatusCode::INTERNAL_SERVER_ERROR, format!("查询用户失败: {e}")),
    };

    match verify_password_async(req.password, pw_hash).await {
        Ok(true) => {}
        Ok(false) => return api_err(StatusCode::UNAUTHORIZED, "邮箱或密码错误"),
        Err(e) => return api_err(StatusCode::INTERNAL_SERVER_ERROR, e),
    }

    if user.role != "admin" && admin_emails.contains(&user.email) {
        let _ = store.promote_user_admin(user.id);
        user.role = "admin".into();
    }

    let token = generate_session_token();
    let token_hash = sha256_hex(&token);
    let now = now_utc_iso();
    let exp = expires_utc_iso(SESSION_TTL_SECS);
    if let Err(e) = store.create_session(user.id, &token_hash, &now, &exp) {
        return api_err(StatusCode::INTERNAL_SERVER_ERROR, format!("创建会话失败: {e}"));
    }

    let is_admin = is_user_admin(&user, &admin_emails);
    let cookie = build_session_cookie(&headers, Some(&token), SESSION_TTL_SECS);
    let mut resp = Json(json!({
        "ok": true,
        "authenticated": true,
        "is_admin": is_admin,
        "has_admin": is_admin || store.count_admins().map(|c| c > 0).unwrap_or(false),
        "admin_whitelist_enabled": !admin_emails.is_empty(),
        "allow_register": allow_register,
        "user": {
            "id": user.id,
            "email": user.email,
            "role": user.role,
        },
    }))
    .into_response();
    resp.headers_mut().insert(SET_COOKIE, cookie);
    resp
}

pub async fn logout(State(st): State<AppState>, headers: HeaderMap) -> Response {
    if !is_origin_allowed(&headers) {
        return api_err(StatusCode::FORBIDDEN, "跨站来源不允许登出");
    }
    if let Some(token) = extract_cookie(&headers, SESSION_COOKIE_NAME) {
        if let Ok(store) = st.open_store(None, "") {
            let _ = store.delete_session(&sha256_hex(&token));
        }
    }
    let cookie = build_session_cookie(&headers, None, 0);
    let mut resp = Json(json!({ "ok": true })).into_response();
    resp.headers_mut().insert(SET_COOKIE, cookie);
    resp
}
