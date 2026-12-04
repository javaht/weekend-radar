//! 配置文件的「读掩码 / 写落盘」公共逻辑 —— 逐行替换，保留全部注释与对齐空格。

use serde_json::{Map, Value};
use std::collections::{BTreeMap, HashSet};
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};
use std::path::Path;

use crate::core::config::{local_keys, RadarConfig};

pub const MASK: &str = "***";

pub const WEB_LOCKED_SECTIONS: &[&str] = &["auth", "server"];
pub const WEB_LOCKED_KEYS: &[(&str, &str)] = &[
    ("radar", "db"),
    ("radar", "out_dir"),
    ("llm", "key_file"),
];

pub fn is_web_locked_key(sec: &str, key: &str) -> bool {
    WEB_LOCKED_SECTIONS.contains(&sec)
        || WEB_LOCKED_KEYS.iter().any(|(s, k)| *s == sec && *k == key)
}

pub fn validate_ini_entry(sec: &str, key: &str, val: &str) -> Result<(), String> {
    let valid_ident = |s: &str| {
        !s.is_empty()
            && s.len() <= 64
            && s.chars()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '-' | '.'))
    };
    if !valid_ident(sec) || !valid_ident(key) {
        return Err(format!("非法配置键名: {sec}.{key}"));
    }
    if val.chars().any(|c| matches!(c, '\r' | '\n' | '\0')) {
        return Err(format!("配置项 {sec}.{key} 不能包含换行符或控制字符"));
    }
    Ok(())
}

pub fn allow_private_urls() -> bool {
    std::env::var("RADAR_ALLOW_PRIVATE_URLS")
        .map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes" | "on"))
        .unwrap_or(false)
}

pub fn is_disallowed_ip(ip: IpAddr, allow_loopback: bool, allow_private: bool) -> bool {
    match ip {
        IpAddr::V4(v4) => {
            let [a, b, _, _] = v4.octets();
            let is_link_local = a == 169 && b == 254;
            let is_cgnat = a == 100 && (64..=127).contains(&b);
            let is_this_net = a == 0;
            if is_link_local || is_this_net || v4.is_unspecified() || v4.is_broadcast() || v4.is_multicast() {
                return true;
            }
            if v4.is_loopback() && !allow_loopback {
                return true;
            }
            if (v4.is_private() || is_cgnat) && !allow_private {
                return true;
            }
            false
        }
        IpAddr::V6(v6) => {
            if let Some(mapped) = v6.to_ipv4_mapped() {
                return is_disallowed_ip(IpAddr::V4(mapped), allow_loopback, allow_private);
            }
            let seg0 = v6.segments()[0];
            let is_link_local = (seg0 & 0xffc0) == 0xfe80;
            let is_ula = (seg0 & 0xfe00) == 0xfc00;
            if is_link_local || v6.is_unspecified() || v6.is_multicast() {
                return true;
            }
            if v6.is_loopback() && !allow_loopback {
                return true;
            }
            if is_ula && !allow_private {
                return true;
            }
            false
        }
    }
}

pub fn validate_outbound_url(raw: &str, allow_loopback: bool, allow_private: bool) -> Result<(), String> {
    let v = raw.trim();
    if v.is_empty() {
        return Ok(());
    }
    if v.chars().any(|c| matches!(c, '\r' | '\n' | '\0')) {
        return Err("URL 不能包含换行符或控制字符".into());
    }
    let parsed = url::Url::parse(v).map_err(|_| "无效的 URL 格式".to_string())?;
    if !matches!(parsed.scheme(), "http" | "https") {
        return Err("URL 必须是 http:// 或 https:// 开头的地址".into());
    }
    let Some(host_raw) = parsed.host_str() else {
        return Err("URL 缺少主机名".into());
    };
    let host = host_raw.trim_matches(|c| c == '[' || c == ']').to_ascii_lowercase();
    if host == "metadata.google.internal" || host == "metadata.goog" || host == "169.254.169.254" {
        return Err("禁止访问云元数据地址".into());
    }
    if !allow_loopback && (host == "localhost" || host.ends_with(".localhost")) {
        return Err("禁止访问本机回环地址".into());
    }
    if !allow_private && (host.ends_with(".local") || host.ends_with(".internal")) {
        return Err("禁止访问内网域名".into());
    }
    if let Ok(ip) = host.parse::<IpAddr>() {
        if is_disallowed_ip(ip, allow_loopback, allow_private) {
            return Err("禁止访问本机或内网 IP 地址".into());
        }
    } else if let Ok(v4) = host.parse::<Ipv4Addr>() {
        if is_disallowed_ip(IpAddr::V4(v4), allow_loopback, allow_private) {
            return Err("禁止访问本机或内网 IP 地址".into());
        }
    } else if let Ok(v6) = host.parse::<Ipv6Addr>() {
        if is_disallowed_ip(IpAddr::V6(v6), allow_loopback, allow_private) {
            return Err("禁止访问本机或内网 IP 地址".into());
        }
    }
    Ok(())
}

pub async fn validate_outbound_url_with_dns(
    raw: &str,
    allow_loopback: bool,
    allow_private: bool,
) -> Result<(), String> {
    validate_outbound_url(raw, allow_loopback, allow_private)?;
    let parsed = match url::Url::parse(raw.trim()) {
        Ok(u) => u,
        Err(_) => return Ok(()),
    };
    let Some(host_raw) = parsed.host_str() else {
        return Ok(());
    };
    let host = host_raw.trim_matches(|c| c == '[' || c == ']');
    if host.parse::<IpAddr>().is_ok() {
        return Ok(());
    }
    let port = parsed.port_or_known_default().unwrap_or(80);
    if let Ok(addrs) = tokio::net::lookup_host((host, port)).await {
        for addr in addrs {
            if is_disallowed_ip(addr.ip(), allow_loopback, allow_private) {
                return Err("目标域名解析到受限的本机或内网 IP 地址".into());
            }
        }
    }
    Ok(())
}

pub const SENSITIVE_KEYS: &[(&str, &str)] = &[
    ("llm", "key"),
    ("push", "pushkey"),
    ("push", "secret"),
    ("push", "webhook"),
    ("push", "feishu_webhook"),
    ("push", "feishu_secret"),
    ("push", "wecom_webhook"),
    ("push", "wecom_key"),
    ("push", "dingtalk_webhook"),
    ("push", "dingtalk_secret"),
    ("push", "bark_url"),
    ("push", "bark_key"),
    ("push", "telegram_bot_token"),
    ("push", "telegram_chat_id"),
    ("push", "serverchan_sendkey"),
    ("auth", "admin_password"),
];

pub const LOCAL_HEADER: &str = "\
# ============================================================\n\
#  本机私有配置覆盖（已被 .gitignore 忽略，绝不提交）\n\
#  这里放真实 API Key、内网网关地址这类不能进公开仓库的值。\n\
#  加载顺序: 内置默认值 → config.ini → config.local.ini（本文件最后覆盖）\n\
# ============================================================\n\n";

pub fn is_sensitive(sec: &str, key: &str) -> bool {
    SENSITIVE_KEYS.iter().any(|(s, k)| *s == sec && *k == key)
}

pub fn mask_sections(cfg: &RadarConfig) -> BTreeMap<String, BTreeMap<String, String>> {
    let mut out = BTreeMap::new();
    for (sec, kv) in &cfg.sections {
        let mut m = BTreeMap::new();
        for (k, v) in kv {
            if is_sensitive(sec, k) && !v.trim().is_empty() {
                m.insert(k.clone(), MASK.to_string());
            } else {
                m.insert(k.clone(), v.clone());
            }
        }
        out.insert(sec.clone(), m);
    }
    out
}

pub fn mask_sections_json(cfg: &RadarConfig) -> Value {
    let masked = mask_sections(cfg);
    let mut root = Map::new();
    for (sec, kv) in masked {
        let mut sm = Map::new();
        for (k, v) in kv {
            if sec == "extra" && k == "city" {
                continue;
            }
            sm.insert(k, Value::String(v));
        }
        root.insert(sec, Value::Object(sm));
    }
    Value::Object(root)
}

pub type ChangesMap = BTreeMap<String, BTreeMap<String, String>>;

pub fn split_changes(changes: &ChangesMap, ini_path: &Path) -> (ChangesMap, ChangesMap) {
    let local_path = ini_path.with_file_name(format!(
        "{}.local.ini",
        ini_path
            .file_stem()
            .map(|s| s.to_string_lossy().into_owned())
            .unwrap_or_else(|| "config".to_string())
    ));
    split_changes_with_clear(changes, &local_path, &HashSet::new())
}

pub fn split_changes_with_clear(
    changes: &ChangesMap,
    local_path: &Path,
    clear_secrets: &HashSet<String>,
) -> (ChangesMap, ChangesMap) {
    let local_existing = local_keys(local_path);

    let mut public = ChangesMap::new();
    let mut private = ChangesMap::new();
    for (sec, kv) in changes {
        for (k, v) in kv {
            if v == MASK {
                continue;
            }
            let full_key = format!("{sec}.{k}");
            if is_sensitive(sec, k) && v.trim().is_empty() && !clear_secrets.contains(&full_key) {
                continue;
            }
            let to_private = is_sensitive(sec, k) || local_existing.contains_key(&(sec.clone(), k.clone()));
            let target = if to_private { &mut private } else { &mut public };
            target.entry(sec.clone()).or_default().insert(k.clone(), v.clone());
        }
    }
    (public, private)
}

pub fn replace_ini_lines(
    path: &Path,
    changes: &ChangesMap,
    create_header: &str,
) -> Result<HashSet<(String, String)>, String> {
    if changes.is_empty() {
        return Ok(HashSet::new());
    }
    if !path.exists() {
        if let Some(p) = path.parent() {
            let _ = std::fs::create_dir_all(p);
        }
        std::fs::write(path, create_header).map_err(|e| e.to_string())?;
    }
    let content = std::fs::read_to_string(path).map_err(|e| e.to_string())?;
    let mut lines: Vec<String> = content.lines().map(|l| format!("{l}\n")).collect();
    if content.is_empty() {
        lines.clear();
    }

    let mut current_sec: Option<String> = None;
    let mut seen: BTreeMap<String, HashSet<String>> = changes
        .keys()
        .map(|s| (s.clone(), HashSet::new()))
        .collect();
    let mut out: Vec<String> = Vec::with_capacity(lines.len() + 8);

    for raw in lines {
        let stripped = raw.trim();
        if stripped.starts_with('[') && stripped.ends_with(']') {
            current_sec = Some(stripped[1..stripped.len() - 1].to_string());
            out.push(raw);
            continue;
        }
        if stripped.is_empty() || stripped.starts_with('#') || stripped.starts_with(';') {
            out.push(raw);
            continue;
        }
        let Some(sec_name) = current_sec.as_deref() else {
            out.push(raw);
            continue;
        };
        let Some((lhs_raw, _)) = raw.split_once('=') else {
            out.push(raw);
            continue;
        };
        let key = lhs_raw.trim().to_string();
        if let Some(sec_changes) = changes.get(sec_name) {
            if let Some(raw_val) = sec_changes.get(&key) {
                let mut val = raw_val.replace(['\r', '\n', '\0'], " ");
                if let Some(pos) = val.find("  #") {
                    val = val[..pos].trim_end().to_string();
                } else if sec_name != "sources" {
                    if let Some(pos) = val.find('#') {
                        val = val[..pos].trim_end().to_string();
                    }
                }
                let mut lhs = lhs_raw.to_string();
                let mut tail = String::new();
                let trimmed = raw.trim_end_matches('\n').trim_end_matches('\r');
                let cut = if sec_name == "sources" {
                    trimmed.find("  #")
                } else {
                    trimmed.find('#')
                };
                if let Some(c) = cut {
                    if c > 0 {
                        let head = &trimmed[..c];
                        let comment = &trimmed[c + if sec_name == "sources" { 3 } else { 1 }..];
                        tail = format!("  #{comment}");
                        if let Some((h_lhs, _)) = head.split_once('=') {
                            lhs = h_lhs.to_string();
                        }
                    }
                }
                let rhs = if val.is_empty() {
                    String::new()
                } else {
                    format!(" {val}")
                };
                out.push(format!("{lhs}={rhs}{tail}\n"));
                seen.entry(sec_name.to_string())
                    .or_default()
                    .insert(key);
                continue;
            }
        }
        out.push(raw);
    }

    for (sec, kv) in changes {
        let sec_seen = seen.get(sec);
        let missing: Vec<(&String, &String)> = kv
            .iter()
            .filter(|(k, _)| !sec_seen.is_some_and(|s| s.contains(*k)))
            .collect();
        if missing.is_empty() {
            continue;
        }
        let header_line = format!("[{sec}]");
        let mut appended = false;
        for i in 0..out.len() {
            if out[i].trim() == header_line {
                let mut j = i + 1;
                let mut last = i;
                while j < out.len() && !out[j].trim().starts_with('[') {
                    let t = out[j].trim();
                    if !t.is_empty() && !t.starts_with('#') {
                        last = j;
                    }
                    j += 1;
                }
                for (k, v) in missing.iter() {
                    last += 1;
                    out.insert(last, format!("{k} = {}\n", v.replace(['\r', '\n', '\0'], " ")));
                }
                appended = true;
                break;
            }
        }
        if !appended {
            out.push(format!("\n[{sec}]\n"));
            for (k, v) in missing {
                out.push(format!("{k} = {}\n", v.replace(['\r', '\n', '\0'], " ")));
            }
        }
    }

    let tmp_path = path.with_extension("ini.tmp");
    let joined = out.concat();
    std::fs::write(&tmp_path, joined).map_err(|e| e.to_string())?;
    std::fs::rename(&tmp_path, path).map_err(|e| e.to_string())?;

    let mut ret = HashSet::new();
    for (s, ks) in seen {
        for k in ks {
            ret.insert((s.clone(), k));
        }
    }
    Ok(ret)
}

pub fn validate_url_value(section: &str, key: &str, value: &str) -> Result<(), String> {
    let allow_priv = allow_private_urls();
    if section == "sources" {
        let v = value.trim();
        let parts: Vec<&str> = v.splitn(3, '|').collect();
        let raw_tpl = if parts.len() == 3 { parts[2].trim() } else { v };
        if raw_tpl.is_empty() {
            return Ok(());
        }
        let sample = raw_tpl
            .replace("{city}", "beijing")
            .replace("{city_url}", "beijing")
            .replace("{bendibao_city}", "bj")
            .replace("{douban_city}", "beijing")
            .replace("{artron_code}", "1")
            .replace("{datexpo_code}", "1");
        return validate_outbound_url(&sample, allow_priv, allow_priv)
            .map_err(|e| format!("{section}.{key}: {e}"));
    }
    if !(key == "base_url" || key == "endpoint" || key.contains("webhook") || key.ends_with("_url")) {
        return Ok(());
    }
    let v = value.trim();
    if v.is_empty() {
        return Ok(());
    }
    let allow_loopback = (section == "llm" && key == "base_url") || allow_priv;
    validate_outbound_url(v, allow_loopback, allow_priv)
        .map_err(|e| format!("{section}.{key}: {e}"))
}
