//! 多渠道轻量 Webhook 推送模块（7 大交付渠道，支持多渠道逗号并发/顺序触发）。

use base64::engine::general_purpose::STANDARD as B64;
use base64::Engine;
use futures::future::join_all;
use hmac::{Hmac, Mac};
use regex::Regex;
use reqwest::header::{HeaderMap, HeaderValue, CONTENT_TYPE, USER_AGENT};
use serde_json::{json, Value};
use sha2::Sha256;
use std::sync::{Arc, OnceLock};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use crate::core::config::RadarConfig;
use crate::core::fetch::LogFn;

type HmacSha256 = Hmac<Sha256>;

pub const SUPPORTED_CHANNELS: &[&str] = &[
    "pushdeer",
    "feishu",
    "wecom",
    "dingtalk",
    "bark",
    "telegram",
    "serverchan",
];

#[derive(Clone, Debug)]
pub struct PushResult {
    pub ok: bool,
    pub status: u16,
    pub body: String,
    pub err: String,
    pub channel: String,
}

impl PushResult {
    pub fn ok(status: u16, body: String, channel: &str) -> Self {
        Self {
            ok: true,
            status,
            body,
            err: String::new(),
            channel: channel.to_string(),
        }
    }

    pub fn fail(status: u16, body: String, err: impl Into<String>, channel: &str) -> Self {
        Self {
            ok: false,
            status,
            body,
            err: err.into(),
            channel: channel.to_string(),
        }
    }
}

pub type PushTransport = Arc<dyn Fn(&str, &[u8], &str) -> Result<(u16, String), String> + Send + Sync>;

pub fn truncate_chars(text: &str, limit: usize) -> String {
    let chars: Vec<char> = text.chars().collect();
    if chars.len() <= limit {
        return text.to_string();
    }
    let head: String = chars.into_iter().take(limit).collect();
    format!("{head}\n\n…（已截断，完整内容见报告文件）")
}

pub fn truncate_utf8_bytes(text: &str, max_bytes: usize) -> String {
    if text.len() <= max_bytes {
        return text.to_string();
    }
    let suffix = "\n\n…（已截断，完整内容见报告文件）";
    let budget = max_bytes.saturating_sub(suffix.len()).max(100);
    let mut cut = budget.min(text.len());
    while cut > 0 && !text.is_char_boundary(cut) {
        cut -= 1;
    }
    format!("{}{}", &text[..cut], suffix)
}

pub fn feishu_sign(timestamp: &str, secret: &str) -> String {
    let string_to_sign = format!("{timestamp}\n{secret}");
    let mut mac = HmacSha256::new_from_slice(string_to_sign.as_bytes()).expect("HMAC accepts any key");
    mac.update(&[]);
    let bytes = mac.finalize().into_bytes();
    B64.encode(bytes)
}

pub fn dingtalk_signed_url(url: &str, secret: &str) -> String {
    let ts_ms = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0);
    let timestamp = ts_ms.to_string();
    let string_to_sign = format!("{timestamp}\n{secret}");
    let mut mac = HmacSha256::new_from_slice(secret.as_bytes()).expect("HMAC accepts any key");
    mac.update(string_to_sign.as_bytes());
    let b64 = B64.encode(mac.finalize().into_bytes());
    let sign = urlencoding::encode(&b64);
    let sep = if url.contains('?') { "&" } else { "?" };
    format!("{url}{sep}timestamp={timestamp}&sign={sign}")
}

fn sctp_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^sctp(\d+)t").unwrap())
}

async fn http_post(
    url: &str,
    data: &[u8],
    content_type: &str,
    timeout_secs: u64,
    log: &LogFn,
    tag: &str,
    transport: Option<&PushTransport>,
) -> (bool, u16, String, String) {
    if let Some(t) = transport {
        return match t(url, data, content_type) {
            Ok((st, body)) => {
                if st >= 400 {
                    log(&format!("  [!] {tag} HTTP {st}: {}", body.chars().take(400).collect::<String>()));
                    (false, st, body, format!("HTTP {st}"))
                } else {
                    (true, st, body, String::new())
                }
            }
            Err(e) => {
                log(&format!("  [!] {tag} 请求异常: {e}"));
                (false, 0, String::new(), e)
            }
        };
    }

    let mut headers = HeaderMap::new();
    headers.insert(USER_AGENT, HeaderValue::from_static("weekend-radar/1.0"));
    if let Ok(hv) = HeaderValue::from_str(content_type) {
        headers.insert(CONTENT_TYPE, hv);
    }

    let client = reqwest::Client::builder()
        .no_proxy()
        .timeout(Duration::from_secs(timeout_secs.max(5)))
        .build()
        .unwrap_or_else(|_| reqwest::Client::new());

    match client.post(url).headers(headers).body(data.to_vec()).send().await {
        Ok(resp) => {
            let st = resp.status().as_u16();
            let body = resp.text().await.unwrap_or_default();
            if st >= 400 {
                let preview: String = body.chars().take(400).collect();
                log(&format!("  [!] {tag} HTTP {st}: {preview}"));
                return (false, st, body, format!("HTTP {st}"));
            }
            (true, st, body, String::new())
        }
        Err(e) => {
            log(&format!("  [!] {tag} 请求异常: {e}"));
            (false, 0, String::new(), e.to_string())
        }
    }
}

fn pget<'a>(cfg: &'a RadarConfig, k: &str) -> &'a str {
    cfg.get("push", k).trim()
}

fn first_nonempty<'a>(vals: &[&'a str]) -> &'a str {
    vals.iter().copied().find(|s| !s.is_empty()).unwrap_or("")
}

async fn send_pushdeer(
    cfg: &RadarConfig,
    title: &str,
    desp: &str,
    push_type: &str,
    timeout: u64,
    log: &LogFn,
    transport: Option<&PushTransport>,
) -> PushResult {
    let endpoint = pget(cfg, "endpoint");
    let pushkey = pget(cfg, "pushkey");
    if endpoint.is_empty() || pushkey.is_empty() {
        return PushResult::fail(0, String::new(), "未配置 push.endpoint / push.pushkey", "pushdeer");
    }
    let body_form = format!(
        "pushkey={}&text={}&desp={}&type={}",
        urlencoding::encode(pushkey),
        urlencoding::encode(title),
        urlencoding::encode(desp),
        urlencoding::encode(push_type)
    );
    let (ok, status, body, err) = http_post(
        endpoint,
        body_form.as_bytes(),
        "application/x-www-form-urlencoded",
        timeout,
        log,
        "PushDeer",
        transport,
    )
    .await;
    if !ok {
        return PushResult::fail(status, body, err, "pushdeer");
    }
    let Ok(obj) = serde_json::from_str::<Value>(&body) else {
        return PushResult::fail(status, body, "响应不是 JSON", "pushdeer");
    };
    if obj.get("code").and_then(|v| v.as_i64()) == Some(0) {
        PushResult::ok(status, body, "pushdeer")
    } else {
        let code = obj.get("code").map(|v| v.to_string()).unwrap_or_default();
        PushResult::fail(status, body, format!("code={code}"), "pushdeer")
    }
}

fn md_link_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\[([^\]]+)\]\((https?://[^)\s]+)\)").unwrap())
}

fn md_bold_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\*\*([^*]+)\*\*").unwrap())
}

fn md_heading_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?m)^#{1,6}\s+(.+)$").unwrap())
}

fn html_esc(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}

fn html_attr_esc(s: &str) -> String {
    html_esc(s).replace('"', "&quot;")
}

pub fn md_to_telegram_html(title: &str, desp: &str) -> String {
    let trimmed_body = truncate_chars(desp, 3200);
    let mut lines = vec![format!("<b>{}</b>", html_esc(title)), String::new()];
    for raw_line in trimmed_body.lines() {
        let mut line = html_esc(raw_line);
        if let Some(rest) = line.strip_prefix("### ").or_else(|| line.strip_prefix("## ")).or_else(|| line.strip_prefix("# ")) {
            line = format!("<b>{}</b>", rest.trim());
        } else if let Some(rest) = line.strip_prefix("&gt; ") {
            line = format!("<i>{}</i>", rest.trim());
        }
        line = md_link_re()
            .replace_all(&line, |caps: &regex::Captures| {
                format!(
                    "<a href=\"{}\">{}</a>",
                    html_attr_esc(&caps[2]),
                    &caps[1]
                )
            })
            .into_owned();
        line = md_bold_re().replace_all(&line, "<b>$1</b>").into_owned();
        lines.push(line);
    }
    let out = lines.join("\n");
    if out.chars().count() <= 4090 {
        out
    } else {
        out.chars().take(4080).collect::<String>() + "\n…"
    }
}

fn feishu_clean_md(desp: &str) -> String {
    md_heading_re().replace_all(desp, "**$1**").into_owned()
}

fn feishu_template_for_title(title: &str) -> &'static str {
    if title.contains("告警") || title.contains("失败") || title.contains("取消") {
        "red"
    } else if title.contains("精选") || title.contains("去哪儿") {
        "purple"
    } else {
        "blue"
    }
}

async fn send_feishu(
    cfg: &RadarConfig,
    title: &str,
    desp: &str,
    push_type: &str,
    timeout: u64,
    log: &LogFn,
    transport: Option<&PushTransport>,
) -> PushResult {
    let url = first_nonempty(&[pget(cfg, "feishu_webhook"), pget(cfg, "webhook")]);
    if url.is_empty() {
        return PushResult::fail(0, String::new(), "未配置 push.feishu_webhook (或 push.webhook)", "feishu");
    }
    let secret = first_nonempty(&[pget(cfg, "feishu_secret"), pget(cfg, "secret")]);
    let pub_url = pget(cfg, "public_url").trim_end_matches('/');
    let mut data = if push_type == "markdown" {
        let mut elements = vec![json!({"tag": "markdown", "content": feishu_clean_md(desp)})];
        if !pub_url.is_empty() {
            elements.push(json!({
                "tag": "action",
                "actions": [{
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "打开 Web 控制台"},
                    "type": "primary",
                    "url": pub_url,
                }]
            }));
        }
        json!({
            "msg_type": "interactive",
            "card": {
                "config": {"wide_screen_mode": true},
                "header": {
                    "title": {"tag": "plain_text", "content": title},
                    "template": feishu_template_for_title(title),
                },
                "elements": elements,
            },
        })
    } else {
        json!({
            "msg_type": "text",
            "content": {"text": format!("{title}\n\n{desp}")},
        })
    };
    if !secret.is_empty() {
        let ts = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0)
            .to_string();
        data["timestamp"] = json!(ts);
        data["sign"] = json!(feishu_sign(&ts, secret));
    }
    let raw = serde_json::to_vec(&data).unwrap_or_default();
    let (ok, status, body, err) = http_post(
        url,
        &raw,
        "application/json; charset=utf-8",
        timeout,
        log,
        "飞书",
        transport,
    )
    .await;
    if !ok {
        return PushResult::fail(status, body, err, "feishu");
    }
    let Ok(obj) = serde_json::from_str::<Value>(&body) else {
        return PushResult::fail(status, body, "响应不是 JSON", "feishu");
    };
    if obj.get("code").and_then(|v| v.as_i64()) == Some(0)
        || obj.get("StatusCode").and_then(|v| v.as_i64()) == Some(0)
    {
        PushResult::ok(status, body, "feishu")
    } else {
        PushResult::fail(
            status,
            body.clone(),
            format!(
                "code={} msg={}",
                obj.get("code").map(|v| v.to_string()).unwrap_or_default(),
                obj.get("msg").and_then(|v| v.as_str()).unwrap_or("")
            ),
            "feishu",
        )
    }
}

async fn send_wecom(
    cfg: &RadarConfig,
    title: &str,
    desp: &str,
    push_type: &str,
    timeout: u64,
    log: &LogFn,
    transport: Option<&PushTransport>,
) -> PushResult {
    let wurl = first_nonempty(&[pget(cfg, "wecom_webhook"), pget(cfg, "webhook")]);
    let wkey = first_nonempty(&[pget(cfg, "wecom_key"), pget(cfg, "pushkey")]);
    let url = if !wurl.is_empty() {
        wurl.to_string()
    } else if !wkey.is_empty() {
        format!(
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={}",
            urlencoding::encode(wkey)
        )
    } else {
        return PushResult::fail(0, String::new(), "未配置 push.wecom_webhook 或 push.wecom_key", "wecom");
    };
    let combined = if push_type == "markdown" {
        format!("# {title}\n\n{desp}")
    } else {
        format!("{title}\n\n{desp}")
    };
    let content = truncate_utf8_bytes(&combined, 4000);
    let mtype = if push_type == "markdown" { "markdown" } else { "text" };
    let data = json!({"msgtype": mtype, mtype: {"content": content}});
    let raw = serde_json::to_vec(&data).unwrap_or_default();
    let (ok, status, body, err) = http_post(
        &url,
        &raw,
        "application/json; charset=utf-8",
        timeout,
        log,
        "企业微信",
        transport,
    )
    .await;
    if !ok {
        return PushResult::fail(status, body, err, "wecom");
    }
    let Ok(obj) = serde_json::from_str::<Value>(&body) else {
        return PushResult::fail(status, body, "响应不是 JSON", "wecom");
    };
    if obj.get("errcode").and_then(|v| v.as_i64()) == Some(0) {
        PushResult::ok(status, body, "wecom")
    } else {
        PushResult::fail(
            status,
            body.clone(),
            format!(
                "errcode={} errmsg={}",
                obj.get("errcode").map(|v| v.to_string()).unwrap_or_default(),
                obj.get("errmsg").and_then(|v| v.as_str()).unwrap_or("")
            ),
            "wecom",
        )
    }
}

async fn send_dingtalk(
    cfg: &RadarConfig,
    title: &str,
    desp: &str,
    push_type: &str,
    timeout: u64,
    log: &LogFn,
    transport: Option<&PushTransport>,
) -> PushResult {
    let raw_url = first_nonempty(&[pget(cfg, "dingtalk_webhook"), pget(cfg, "webhook")]);
    if raw_url.is_empty() {
        return PushResult::fail(0, String::new(), "未配置 push.dingtalk_webhook (或 push.webhook)", "dingtalk");
    }
    let secret = first_nonempty(&[pget(cfg, "dingtalk_secret"), pget(cfg, "secret")]);
    let url = if secret.is_empty() {
        raw_url.to_string()
    } else {
        dingtalk_signed_url(raw_url, secret)
    };
    let data = if push_type == "markdown" {
        let md_txt = truncate_utf8_bytes(&format!("# {title}\n\n{desp}"), 18000);
        json!({
            "msgtype": "markdown",
            "markdown": {"title": title, "text": md_txt},
        })
    } else {
        let plain = truncate_utf8_bytes(&format!("{title}\n\n{desp}"), 18000);
        json!({
            "msgtype": "text",
            "text": {"content": plain},
        })
    };
    let raw = serde_json::to_vec(&data).unwrap_or_default();
    let (ok, status, body, err) = http_post(
        &url,
        &raw,
        "application/json; charset=utf-8",
        timeout,
        log,
        "钉钉",
        transport,
    )
    .await;
    if !ok {
        return PushResult::fail(status, body, err, "dingtalk");
    }
    let Ok(obj) = serde_json::from_str::<Value>(&body) else {
        return PushResult::fail(status, body, "响应不是 JSON", "dingtalk");
    };
    if obj.get("errcode").and_then(|v| v.as_i64()) == Some(0) {
        PushResult::ok(status, body, "dingtalk")
    } else {
        PushResult::fail(
            status,
            body.clone(),
            format!(
                "errcode={} errmsg={}",
                obj.get("errcode").map(|v| v.to_string()).unwrap_or_default(),
                obj.get("errmsg").and_then(|v| v.as_str()).unwrap_or("")
            ),
            "dingtalk",
        )
    }
}

async fn send_bark(
    cfg: &RadarConfig,
    title: &str,
    desp: &str,
    push_type: &str,
    timeout: u64,
    log: &LogFn,
    transport: Option<&PushTransport>,
) -> PushResult {
    let base = first_nonempty(&[pget(cfg, "bark_url"), pget(cfg, "webhook")]).trim_end_matches('/');
    let bkey = first_nonempty(&[pget(cfg, "bark_key"), pget(cfg, "pushkey")]).trim_matches('/');
    let url = if base.is_empty() && !bkey.is_empty() {
        format!("https://api.day.app/{}", urlencoding::encode(bkey))
    } else if !base.is_empty() && !bkey.is_empty() && !base.ends_with(bkey) {
        format!("{base}/{}", urlencoding::encode(bkey))
    } else if !base.is_empty() {
        base.to_string()
    } else {
        return PushResult::fail(0, String::new(), "未配置 push.bark_url 或 push.bark_key", "bark");
    };

    let level = if title.contains("告警") || title.contains("取消") || title.contains("失败") {
        "timeSensitive"
    } else {
        "active"
    };
    let pub_url = pget(cfg, "public_url").trim_end_matches('/');
    let mut data = json!({
        "title": title,
        "body": truncate_chars(desp, 4000),
        "group": "weekend-radar",
        "level": level,
        "isArchive": 1,
    });
    if !pub_url.is_empty() {
        data["url"] = json!(pub_url);
    }
    if push_type == "markdown" {
        data["markdown"] = json!(truncate_chars(desp, 4000));
    }
    let raw = serde_json::to_vec(&data).unwrap_or_default();
    let (ok, status, body, err) = http_post(
        &url,
        &raw,
        "application/json; charset=utf-8",
        timeout,
        log,
        "Bark",
        transport,
    )
    .await;
    if !ok {
        return PushResult::fail(status, body, err, "bark");
    }
    let Ok(obj) = serde_json::from_str::<Value>(&body) else {
        return PushResult::fail(status, body, "响应不是 JSON", "bark");
    };
    if obj.get("code").and_then(|v| v.as_i64()) == Some(200) {
        PushResult::ok(status, body, "bark")
    } else {
        PushResult::fail(
            status,
            body.clone(),
            format!(
                "code={} message={}",
                obj.get("code").map(|v| v.to_string()).unwrap_or_default(),
                obj.get("message").and_then(|v| v.as_str()).unwrap_or("")
            ),
            "bark",
        )
    }
}

async fn send_telegram(
    cfg: &RadarConfig,
    title: &str,
    desp: &str,
    _push_type: &str,
    timeout: u64,
    log: &LogFn,
    transport: Option<&PushTransport>,
) -> PushResult {
    let token = pget(cfg, "telegram_bot_token");
    let chat_id = pget(cfg, "telegram_chat_id");
    let wurl = pget(cfg, "webhook");
    let url = if !wurl.is_empty() {
        wurl.to_string()
    } else if !token.is_empty() {
        format!("https://api.telegram.org/bot{token}/sendMessage")
    } else {
        String::new()
    };
    if url.is_empty() || chat_id.is_empty() {
        return PushResult::fail(
            0,
            String::new(),
            "未配置 push.telegram_bot_token / push.telegram_chat_id",
            "telegram",
        );
    }
    let text = md_to_telegram_html(title, desp);
    let data = json!({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": true,
    });
    let raw = serde_json::to_vec(&data).unwrap_or_default();
    let (ok, status, body, err) = http_post(
        &url,
        &raw,
        "application/json; charset=utf-8",
        timeout,
        log,
        "Telegram",
        transport,
    )
    .await;
    if !ok {
        return PushResult::fail(status, body, err, "telegram");
    }
    let Ok(obj) = serde_json::from_str::<Value>(&body) else {
        return PushResult::fail(status, body, "响应不是 JSON", "telegram");
    };
    if obj.get("ok").and_then(|v| v.as_bool()) == Some(true) {
        PushResult::ok(status, body, "telegram")
    } else {
        PushResult::fail(
            status,
            body.clone(),
            format!(
                "description={}",
                obj.get("description").and_then(|v| v.as_str()).unwrap_or("")
            ),
            "telegram",
        )
    }
}

async fn send_serverchan(
    cfg: &RadarConfig,
    title: &str,
    desp: &str,
    _push_type: &str,
    timeout: u64,
    log: &LogFn,
    transport: Option<&PushTransport>,
) -> PushResult {
    let sendkey = first_nonempty(&[pget(cfg, "serverchan_sendkey"), pget(cfg, "pushkey")]);
    let wurl = pget(cfg, "webhook");
    let url = if !wurl.is_empty() {
        wurl.to_string()
    } else if !sendkey.is_empty() {
        if let Some(cap) = sctp_re().captures(sendkey) {
            format!(
                "https://{}.push.ft07.com/send/{}.send",
                &cap[1],
                urlencoding::encode(sendkey)
            )
        } else {
            format!("https://sctapi.ftqq.com/{}.send", urlencoding::encode(sendkey))
        }
    } else {
        return PushResult::fail(
            0,
            String::new(),
            "未配置 push.serverchan_sendkey (或 push.webhook)",
            "serverchan",
        );
    };
    let data = json!({"title": title, "desp": desp});
    let raw = serde_json::to_vec(&data).unwrap_or_default();
    let (ok, status, body, err) = http_post(
        &url,
        &raw,
        "application/json; charset=utf-8",
        timeout,
        log,
        "Server酱",
        transport,
    )
    .await;
    if !ok {
        return PushResult::fail(status, body, err, "serverchan");
    }
    let Ok(obj) = serde_json::from_str::<Value>(&body) else {
        return PushResult::fail(status, body, "响应不是 JSON", "serverchan");
    };
    let ok_errno = obj
        .get("data")
        .and_then(|d| d.get("errno"))
        .and_then(|v| v.as_i64())
        == Some(0);
    if obj.get("code").and_then(|v| v.as_i64()) == Some(0) || ok_errno {
        PushResult::ok(status, body, "serverchan")
    } else {
        PushResult::fail(
            status,
            body.clone(),
            format!(
                "code={} message={}",
                obj.get("code").map(|v| v.to_string()).unwrap_or_default(),
                obj.get("message").and_then(|v| v.as_str()).unwrap_or("")
            ),
            "serverchan",
        )
    }
}

pub async fn send(cfg: &RadarConfig, title: &str, body: &str, log: &LogFn, timeout: u64) -> PushResult {
    send_with_transport(cfg, title, body, log, timeout, None).await
}

pub async fn send_with_transport(
    cfg: &RadarConfig,
    title: &str,
    body: &str,
    log: &LogFn,
    timeout: u64,
    transport: Option<&PushTransport>,
) -> PushResult {
    let raw_ch = cfg.get("push", "channel");
    let mut channels: Vec<String> = raw_ch
        .split(',')
        .map(|c| c.trim().to_lowercase())
        .filter(|c| !c.is_empty())
        .collect();
    if channels.is_empty() {
        channels.push("pushdeer".to_string());
    }

    let mut push_type = cfg.get("push", "format").trim().to_lowercase();
    if push_type != "markdown" && push_type != "text" {
        push_type = "markdown".to_string();
    }
    let limit = cfg.as_int("push", "max_chars", 18000).max(500) as usize;
    let desp = truncate_chars(body, limit);

    let futs = channels.iter().map(|ch| {
        let desp = desp.clone();
        let push_type = push_type.clone();
        async move {
            match ch.as_str() {
                "pushdeer" => send_pushdeer(cfg, title, &desp, &push_type, timeout, log, transport).await,
                "feishu" => send_feishu(cfg, title, &desp, &push_type, timeout, log, transport).await,
                "wecom" => send_wecom(cfg, title, &desp, &push_type, timeout, log, transport).await,
                "dingtalk" => send_dingtalk(cfg, title, &desp, &push_type, timeout, log, transport).await,
                "bark" => send_bark(cfg, title, &desp, &push_type, timeout, log, transport).await,
                "telegram" => send_telegram(cfg, title, &desp, &push_type, timeout, log, transport).await,
                "serverchan" => send_serverchan(cfg, title, &desp, &push_type, timeout, log, transport).await,
                _ => PushResult::fail(
                    0,
                    String::new(),
                    format!(
                        "不支持的推送渠道 {:?}（可选: {}）",
                        ch,
                        SUPPORTED_CHANNELS.join(", ")
                    ),
                    ch,
                ),
            }
        }
    });
    let results = join_all(futs).await;

    if results.len() == 1 {
        return results.into_iter().next().unwrap();
    }
    let all_ok = results.iter().all(|r| r.ok);
    let errs: Vec<String> = results
        .iter()
        .filter(|r| !r.ok)
        .map(|r| format!("{}:{}", r.channel, r.err))
        .collect();
    let bodies: Vec<String> = results
        .iter()
        .map(|r| format!("{}:{}", r.channel, r.body.chars().take(120).collect::<String>()))
        .collect();
    PushResult {
        ok: all_ok,
        status: if all_ok { 200 } else { 0 },
        body: bodies.join(" | "),
        err: errs.join("; "),
        channel: channels.join(","),
    }
}
