//! LLM 客户端 —— 支持 10 大 AI Provider 预设、OpenAI/Anthropic 双协议、max_tokens 自适应放大重发与截断 JSON 抢救。

use rand::Rng;
use regex::Regex;
use reqwest::header::{HeaderMap, HeaderName, HeaderValue, AUTHORIZATION, CONTENT_TYPE, USER_AGENT};
use serde::Serialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::HashSet;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;

use crate::core::config::{abspath, llm_concurrency, normalize_city_name, RadarConfig};
use crate::core::extract_cache::ExtractCache;
use crate::core::fetch::LogFn;
use crate::core::store::DbEventRow;

pub const VIBE_TAGS: &[&str] = &[
    "情侣约会",
    "独行友好",
    "亲子家庭",
    "适合拍照",
    "雨天室内",
    "免费必冲",
    "硬核干货",
    "限时稀缺",
];

#[derive(Clone, Debug)]
pub struct EventEnrichment {
    pub id: i64,
    pub short_title: String,
    pub vibe_tags: Vec<String>,
    pub ai_comment: String,
}

fn global_llm_semaphore(limit: usize) -> Arc<tokio::sync::Semaphore> {
    static SEM: OnceLock<std::sync::Mutex<(usize, Arc<tokio::sync::Semaphore>)>> = OnceLock::new();
    let lim = limit.clamp(1, 6);
    let lock = SEM.get_or_init(|| {
        std::sync::Mutex::new((lim, Arc::new(tokio::sync::Semaphore::new(lim))))
    });
    let mut g = lock.lock().unwrap_or_else(|e| e.into_inner());
    if g.0 != lim {
        *g = (lim, Arc::new(tokio::sync::Semaphore::new(lim)));
    }
    g.1.clone()
}

pub const MAGIC_DEFAULT_URL: &str = "http://127.0.0.1:3425";
pub const MAGIC_DEFAULT_MODEL: &str = "group/deepseek-v4-1-flash";

#[derive(Clone, Debug, Serialize)]
pub struct ProviderPreset {
    pub name: &'static str,
    pub base_url: &'static str,
    pub mode: &'static str,
    pub model: &'static str,
    pub env_keys: &'static [&'static str],
    pub use_key_file: bool,
}

pub const PROVIDER_PRESETS: &[ProviderPreset] = &[
    ProviderPreset {
        name: "magic",
        base_url: MAGIC_DEFAULT_URL,
        mode: "auto",
        model: MAGIC_DEFAULT_MODEL,
        env_keys: &["RADAR_LLM_KEY"],
        use_key_file: true,
    },
    ProviderPreset {
        name: "openai",
        base_url: "https://api.openai.com/v1",
        mode: "openai",
        model: "gpt-4o-mini",
        env_keys: &["RADAR_LLM_KEY", "OPENAI_API_KEY"],
        use_key_file: false,
    },
    ProviderPreset {
        name: "anthropic",
        base_url: "https://api.anthropic.com/v1",
        mode: "anthropic",
        model: "claude-haiku-5-5",
        env_keys: &["RADAR_LLM_KEY", "ANTHROPIC_API_KEY"],
        use_key_file: false,
    },
    ProviderPreset {
        name: "deepseek",
        base_url: "https://api.deepseek.com/v1",
        mode: "openai",
        model: "deepseek-chat",
        env_keys: &["RADAR_LLM_KEY", "DEEPSEEK_API_KEY"],
        use_key_file: false,
    },
    ProviderPreset {
        name: "siliconflow",
        base_url: "https://api.siliconflow.cn/v1",
        mode: "openai",
        model: "deepseek-ai/DeepSeek-V3",
        env_keys: &["RADAR_LLM_KEY", "SILICONFLOW_API_KEY"],
        use_key_file: false,
    },
    ProviderPreset {
        name: "openrouter",
        base_url: "https://openrouter.ai/api/v1",
        mode: "openai",
        model: "deepseek/deepseek-chat",
        env_keys: &["RADAR_LLM_KEY", "OPENROUTER_API_KEY"],
        use_key_file: false,
    },
    ProviderPreset {
        name: "dashscope",
        base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1",
        mode: "openai",
        model: "qwen-plus",
        env_keys: &["RADAR_LLM_KEY", "DASHSCOPE_API_KEY"],
        use_key_file: false,
    },
    ProviderPreset {
        name: "zhipu",
        base_url: "https://open.bigmodel.cn/api/paas/v4",
        mode: "openai",
        model: "glm-4-flash",
        env_keys: &["RADAR_LLM_KEY", "ZHIPU_API_KEY"],
        use_key_file: false,
    },
    ProviderPreset {
        name: "ollama",
        base_url: "http://127.0.0.1:11434/v1",
        mode: "openai",
        model: "qwen2.5:7b",
        env_keys: &["RADAR_LLM_KEY"],
        use_key_file: false,
    },
    ProviderPreset {
        name: "custom",
        base_url: "",
        mode: "openai",
        model: "",
        env_keys: &["RADAR_LLM_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"],
        use_key_file: false,
    },
];

pub fn get_provider_preset(name: &str) -> &'static ProviderPreset {
    let low = name.trim().to_lowercase();
    let norm = if low == "local" { "magic" } else { low.as_str() };
    PROVIDER_PRESETS
        .iter()
        .find(|p| p.name == norm)
        .unwrap_or(&PROVIDER_PRESETS[PROVIDER_PRESETS.len() - 1])
}

fn ver_suffix_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"/v\d+$").unwrap())
}

fn chat_tail_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"/(chat/completions|messages)$").unwrap())
}

fn json_fence_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?s)```(?:json)?\s*(.*?)```").unwrap())
}

pub fn build_endpoint_url(base_url: &str, proto: &str) -> String {
    let b = base_url.trim().trim_end_matches('/');
    if b.is_empty() {
        return String::new();
    }
    if proto == "openai" {
        if b.ends_with("/chat/completions") {
            return b.to_string();
        }
        if ver_suffix_re().is_match(b) {
            return format!("{b}/chat/completions");
        }
        format!("{b}/v1/chat/completions")
    } else {
        if b.ends_with("/messages") {
            return b.to_string();
        }
        if ver_suffix_re().is_match(b) {
            return format!("{b}/messages");
        }
        format!("{b}/v1/messages")
    }
}

pub fn build_models_url(base_url: &str, _mode: &str) -> Vec<String> {
    let b0 = base_url.trim().trim_end_matches('/');
    if b0.is_empty() {
        return vec![];
    }
    let b = chat_tail_re().replace(b0, "").into_owned();
    if b.ends_with("/models") {
        return vec![b];
    }
    let mut cands = Vec::new();
    if ver_suffix_re().is_match(&b) {
        cands.push(format!("{b}/models"));
    } else {
        cands.push(format!("{b}/v1/models"));
    }
    cands.push(format!("{b}/models"));
    let mut seen = HashSet::new();
    cands
        .into_iter()
        .filter(|u| seen.insert(u.clone()))
        .collect()
}

pub fn resolve_provider_config(cfg: &RadarConfig) -> (String, String, String, String, &'static ProviderPreset) {
    let raw_prov = cfg.get("llm", "provider").trim().to_lowercase();
    let provider = if raw_prov.is_empty() {
        "deepseek".to_string()
    } else if raw_prov == "local" {
        "magic".to_string()
    } else {
        raw_prov
    };
    let preset = get_provider_preset(&provider);
    let raw_base = cfg.get("llm", "base_url").trim().trim_end_matches('/').to_string();
    let raw_mode = cfg.get("llm", "mode").trim().to_lowercase();
    let raw_model = cfg.get("llm", "model").trim().to_string();

    if provider != "magic" {
        let base_url = if raw_base.is_empty() || raw_base == MAGIC_DEFAULT_URL {
            preset.base_url.to_string()
        } else {
            raw_base
        };
        let model = if raw_model.is_empty() || raw_model == MAGIC_DEFAULT_MODEL {
            preset.model.to_string()
        } else {
            raw_model
        };
        let mode = if raw_mode.is_empty() {
            preset.mode.to_string()
        } else {
            raw_mode
        };
        (provider, base_url, mode, model, preset)
    } else {
        let base_url = if raw_base.is_empty() {
            preset.base_url.to_string()
        } else {
            raw_base
        };
        let model = if raw_model.is_empty() {
            preset.model.to_string()
        } else {
            raw_model
        };
        let mode = if raw_mode.is_empty() {
            preset.mode.to_string()
        } else {
            raw_mode
        };
        (provider, base_url, mode, model, preset)
    }
}

fn expand_tilde(path: &str) -> PathBuf {
    if let Some(rest) = path.strip_prefix("~/") {
        if let Ok(home) = std::env::var("HOME") {
            return PathBuf::from(home).join(rest);
        }
    }
    PathBuf::from(path)
}

pub fn load_key(cfg: &RadarConfig, log: &LogFn) -> String {
    let direct = cfg.get("llm", "key").trim();
    if !direct.is_empty() {
        return direct.to_string();
    }
    let (provider, _, _, _, preset) = resolve_provider_config(cfg);
    for env_name in preset.env_keys {
        if let Ok(v) = std::env::var(env_name) {
            if !v.trim().is_empty() {
                return v.trim().to_string();
            }
        }
    }
    if !preset.use_key_file && provider != "magic" {
        return String::new();
    }
    let kf_raw = cfg.get("llm", "key_file").trim();
    let kf = if kf_raw.is_empty() && provider == "magic" {
        "~/.config/magpie/caller-keys.json"
    } else {
        kf_raw
    };
    if kf.is_empty() {
        return String::new();
    }
    let path = expand_tilde(kf);
    match std::fs::read_to_string(&path) {
        Ok(raw) => {
            if let Ok(Value::Array(arr)) = serde_json::from_str::<Value>(&raw) {
                for item in arr {
                    if let Some(sec) = item.get("secret").and_then(|v| v.as_str()) {
                        let t = sec.trim();
                        if !t.is_empty() {
                            return t.to_string();
                        }
                    }
                }
            }
        }
        Err(e) => {
            if path.exists() {
                log(&format!("  [!] 读取 key_file 失败 ({}): {e}", path.display()));
            }
        }
    }
    String::new()
}

pub async fn fetch_model_ids(cfg: &RadarConfig, timeout_secs: u64, log: &LogFn) -> (Vec<String>, String) {
    let (_, base_url, mode, _, _) = resolve_provider_config(cfg);
    let key = load_key(cfg, log);
    let mut headers = HeaderMap::new();
    headers.insert(USER_AGENT, HeaderValue::from_static("weekend-radar/1.0"));
    headers.insert("Accept", HeaderValue::from_static("application/json"));
    if !key.is_empty() {
        if let Ok(hv) = HeaderValue::from_str(&format!("Bearer {key}")) {
            headers.insert(AUTHORIZATION, hv);
        }
    }
    if mode.eq_ignore_ascii_case("anthropic") {
        if !key.is_empty() {
            if let Ok(hv) = HeaderValue::from_str(&key) {
                headers.insert("x-apis-key", hv);
            }
        }
        headers.insert("anthropic-version", HeaderValue::from_static("2023-06-01"));
    }

    let client = reqwest::Client::builder()
        .no_proxy()
        .timeout(Duration::from_secs(timeout_secs.max(2)))
        .build()
        .unwrap_or_else(|_| reqwest::Client::new());

    let urls = build_models_url(&base_url, &mode);
    let mut errors = Vec::new();
    for u in urls {
        match client.get(&u).headers(headers.clone()).send().await {
            Ok(resp) => {
                let status = resp.status();
                if !status.is_success() {
                    errors.push(format!("HTTP {}", status.as_u16()));
                    continue;
                }
                let txt = resp.text().await.unwrap_or_default();
                let Ok(data) = serde_json::from_str::<Value>(&txt) else {
                    errors.push(format!("非 JSON 响应"));
                    continue;
                };
                let arr = data
                    .get("data")
                    .or_else(|| data.get("models"))
                    .and_then(|v| v.as_array())
                    .cloned()
                    .unwrap_or_default();
                let mut seen = HashSet::new();
                let mut ids = Vec::new();
                for x in arr {
                    let mid = if let Some(s) = x.as_str() {
                        Some(s.to_string())
                    } else if let Some(obj) = x.as_object() {
                        obj.get("id")
                            .or_else(|| obj.get("name"))
                            .or_else(|| obj.get("model"))
                            .and_then(|v| v.as_str())
                            .map(String::from)
                    } else {
                        None
                    };
                    if let Some(m) = mid {
                        let t = m.trim().to_string();
                        if !t.is_empty() && seen.insert(t.clone()) {
                            ids.push(t);
                        }
                    }
                }
                let host_part = u.split("//").nth(1).unwrap_or(&u).split('/').next().unwrap_or("");
                if !ids.is_empty() {
                    return (ids.clone(), format!("共 {} 个模型（{host_part}）", ids.len()));
                }
                errors.push(format!("{host_part}: 返回空列表"));
            }
            Err(e) => {
                let msg = e.to_string();
                errors.push(msg.chars().take(80).collect());
            }
        }
    }
    let note = if errors.is_empty() {
        "获取失败: 未配置 base_url".to_string()
    } else {
        format!("获取失败: {}", errors.into_iter().take(3).collect::<Vec<_>>().join("; "))
    };
    (vec![], note)
}

#[derive(Clone, Debug)]
pub struct LlmResult {
    pub ok: bool,
    pub text: String,
    pub items: Vec<Value>,
    pub err: String,
    pub proto: String,
    pub model: String,
    pub truncated: bool,
    /// True when items came from the content-addressed extraction cache (no LLM call this round).
    pub from_cache: bool,
}

impl LlmResult {
    fn fail(err: impl Into<String>, proto: &str, model: &str) -> Self {
        Self {
            ok: false,
            text: String::new(),
            items: vec![],
            err: err.into(),
            proto: proto.to_string(),
            model: model.to_string(),
            truncated: false,
            from_cache: false,
        }
    }
}

#[derive(Debug)]
enum CallErr {
    BudgetExhausted(usize),
    Http(u16, String),
    Other(String),
}

pub type PostOverrideFn = Arc<dyn Fn(&str, &Value, &[(&str, &str)]) -> Result<(u16, String), String> + Send + Sync>;

pub struct LLM {
    pub provider: String,
    pub base: String,
    pub mode: String,
    pub model: String,
    pub temperature: f64,
    pub timeout: f64,
    pub max_chars: usize,
    pub max_tokens: usize,
    pub max_tokens_retry_escalation: usize,
    pub max_tokens_retry_max: usize,
    pub llm_concurrency: usize,
    pub key: String,
    pub log: LogFn,
    pub city: String,
    resolved: Mutex<Option<String>>,
    calls: AtomicUsize,
    truncated: AtomicBool,
    extract_cache: Option<ExtractCache>,
    client: reqwest::Client,
    post_override: Option<PostOverrideFn>,
}

impl LLM {
    pub fn new(cfg: &RadarConfig, log: LogFn) -> Self {
        let (provider, base, mode, model, _) = resolve_provider_config(cfg);
        let temperature = cfg.as_float("llm", "temperature", 0.0);
        let timeout = cfg.as_float("llm", "timeout", 180.0).max(5.0);
        let max_chars = cfg.as_int("llm", "max_chars", 24000).max(500) as usize;
        let max_tokens = cfg.as_int("llm", "max_tokens", 8192).max(256) as usize;
        let key = load_key(cfg, &log);
        let city = normalize_city_name(cfg.get("radar", "city"));
        let conc = llm_concurrency(cfg);
        let resolved = if mode == "auto" { None } else { Some(mode.clone()) };
        let extract_cache = if cfg.as_bool("llm", "extraction_cache", false) {
            let raw_path = cfg.get("llm", "extraction_cache_path").trim();
            let path = if raw_path.is_empty() {
                abspath("data/extract_cache.json")
            } else {
                abspath(raw_path)
            };
            let ttl_hours = cfg
                .as_int("llm", "extraction_cache_ttl_hours", 720)
                .max(1);
            let max_entries = cfg
                .as_int("llm", "extraction_cache_max_entries", 512)
                .max(1) as usize;
            Some(ExtractCache::open(path, max_entries, ttl_hours * 3600))
        } else {
            None
        };
        let client = reqwest::Client::builder()
            .no_proxy()
            .timeout(Duration::from_secs_f64(timeout))
            .build()
            .unwrap_or_else(|_| reqwest::Client::new());

        Self {
            provider,
            base,
            mode,
            model,
            temperature,
            timeout,
            max_chars,
            max_tokens,
            max_tokens_retry_escalation: 4,
            max_tokens_retry_max: 4,
            llm_concurrency: conc,
            key,
            log,
            city,
            resolved: Mutex::new(resolved),
            calls: AtomicUsize::new(0),
            truncated: AtomicBool::new(false),
            extract_cache,
            client,
            post_override: None,
        }
    }

    pub fn set_post_override(&mut self, f: PostOverrideFn) {
        self.post_override = Some(f);
    }

    pub fn resolved_proto(&self) -> Option<String> {
        self.resolved
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()
    }

    pub fn call_count(&self) -> usize {
        self.calls.load(Ordering::Relaxed)
    }

    pub fn was_truncated(&self) -> bool {
        self.truncated.load(Ordering::Relaxed)
    }

    fn resolve_auto_proto(&self, proto: &str) {
        if self.mode == "auto" {
            if let Ok(mut guard) = self.resolved.lock() {
                *guard = Some(proto.to_string());
            }
        }
    }

    async fn post_url(&self, url: &str, payload: &Value, headers: &[(&str, &str)]) -> Result<(u16, String), CallErr> {
        if let Some(f) = &self.post_override {
            let (st, body) = f(url, payload, headers).map_err(CallErr::Other)?;
            if st >= 400 {
                return Err(CallErr::Http(st, body.chars().take(200).collect()));
            }
            return Ok((st, body));
        }

        let mut hm = HeaderMap::new();
        hm.insert(CONTENT_TYPE, HeaderValue::from_static("application/json"));
        hm.insert(USER_AGENT, HeaderValue::from_static("weekend-radar/1.0"));
        for (k, v) in headers {
            if let (Ok(hn), Ok(hv)) = (
                HeaderName::from_bytes(k.as_bytes()),
                HeaderValue::from_str(v),
            ) {
                hm.insert(hn, hv);
            }
        }

        for attempt in 0..=2usize {
            let permit = global_llm_semaphore(self.llm_concurrency)
                .acquire_owned()
                .await
                .map_err(|e| CallErr::Other(e.to_string()))?;
            let resp_res = self
                .client
                .post(url)
                .headers(hm.clone())
                .json(payload)
                .send()
                .await;
            let resp = match resp_res {
                Ok(r) => r,
                Err(e) => {
                    drop(permit);
                    (self.log)(&format!(
                        "  [警告] LLM 请求异常 (第 {}/3 次): {e}",
                        attempt + 1
                    ));
                    // 单次请求已达到完整 timeout 时不再静默重试，避免单源拖死数分钟
                    if e.is_timeout() || attempt >= 2 {
                        return Err(CallErr::Other(e.to_string()));
                    }
                    let jitter: f64 = rand::thread_rng().gen_range(0.0..0.5);
                    tokio::time::sleep(Duration::from_secs_f64((1 << attempt) as f64 + jitter)).await;
                    continue;
                }
            };
            let st = resp.status().as_u16();
            let body = resp.text().await.unwrap_or_default();
            drop(permit);
            if matches!(st, 429 | 502 | 503 | 504) && attempt < 2 {
                let jitter: f64 = rand::thread_rng().gen_range(0.0..0.8);
                let wait = ((2u64 << attempt) as f64 + jitter).min(20.0);
                (self.log)(&format!(
                    "  [警告] LLM 返回 HTTP {st}，{wait:.1}s 后重试 (第 {}/3 次)",
                    attempt + 1
                ));
                tokio::time::sleep(Duration::from_secs_f64(wait)).await;
                continue;
            }
            if st >= 400 {
                return Err(CallErr::Http(st, body.chars().take(200).collect()));
            }
            return Ok((st, body));
        }
        Err(CallErr::Other("LLM 请求重试耗尽".into()))
    }

    async fn call_proto(&self, proto: &str, prompt: &str, system: &str, budget: usize) -> Result<(String, String, bool), CallErr> {
        if proto == "openai" {
            let mut msgs = Vec::new();
            if !system.is_empty() {
                msgs.push(json!({"role": "system", "content": system}));
            }
            msgs.push(json!({"role": "user", "content": prompt}));
            let payload = json!({
                "model": self.model,
                "messages": msgs,
                "temperature": self.temperature,
                "max_tokens": budget,
            });
            let url = build_endpoint_url(&self.base, "openai");
            let auth = if self.key.is_empty() {
                String::new()
            } else {
                format!("Bearer {}", self.key)
            };
            let hdrs: Vec<(&str, &str)> = if auth.is_empty() {
                vec![]
            } else {
                vec![("Authorization", auth.as_str())]
            };
            let (_, body) = self.post_url(&url, &payload, &hdrs).await?;
            let obj: Value = serde_json::from_str(&body)
                .map_err(|e| CallErr::Other(format!("JSON 解析失败: {e}")))?;
            let choices = obj
                .get("choices")
                .and_then(|v| v.as_array())
                .ok_or_else(|| CallErr::Other(format!("响应无 choices: {}", &body.chars().take(200).collect::<String>())))?;
            if choices.is_empty() {
                return Err(CallErr::Other(format!("响应无 choices: {}", &body.chars().take(200).collect::<String>())));
            }
            let choice = &choices[0];
            let content = choice
                .get("message")
                .and_then(|m| m.get("content"))
                .and_then(|c| c.as_str())
                .unwrap_or("")
                .to_string();
            let cut = choice.get("finish_reason").and_then(|v| v.as_str()) == Some("length");
            if cut && content.is_empty() {
                return Err(CallErr::BudgetExhausted(budget));
            }
            let model = obj
                .get("model")
                .and_then(|v| v.as_str())
                .unwrap_or(&self.model)
                .to_string();
            Ok((content, model, cut))
        } else {
            let mut payload = json!({
                "model": self.model,
                "max_tokens": budget,
                "temperature": self.temperature,
                "messages": [{"role": "user", "content": prompt}],
            });
            if !system.is_empty() {
                payload["system"] = json!(system);
            }
            let url = build_endpoint_url(&self.base, "anthropic");
            let api_key = if self.key.is_empty() { "magic" } else { self.key.as_str() };
            let hdrs = vec![
                ("x-api-key", api_key),
                ("anthropic-version", "2023-06-01"),
            ];
            let (_, body) = self.post_url(&url, &payload, &hdrs).await?;
            let obj: Value = serde_json::from_str(&body)
                .map_err(|e| CallErr::Other(format!("JSON 解析失败: {e}")))?;
            let blocks = obj
                .get("content")
                .and_then(|v| v.as_array())
                .cloned()
                .unwrap_or_default();
            let mut text = String::new();
            for b in blocks {
                if let Some(t) = b.get("text").and_then(|v| v.as_str()) {
                    text.push_str(t);
                }
            }
            if text.is_empty() {
                return Err(CallErr::Other(format!("响应无 content: {}", &body.chars().take(200).collect::<String>())));
            }
            let model = obj
                .get("model")
                .and_then(|v| v.as_str())
                .unwrap_or(&self.model)
                .to_string();
            Ok((text, model, false))
        }
    }

    pub async fn complete(&self, prompt: &str, system: &str) -> LlmResult {
        if self.base.trim().is_empty() {
            return LlmResult::fail("未配置 llm.base_url", "", &self.model);
        }
        let resolved_now = self.resolved_proto();
        let order: Vec<String> = match resolved_now.as_deref() {
            Some("openai") => vec!["openai".to_string()],
            Some("anthropic") => vec!["anthropic".to_string()],
            _ => vec!["openai".to_string(), "anthropic".to_string()],
        };

        let mut last = String::new();
        for proto in order {
            let mut budget = self.max_tokens;
            let mut retries = 0usize;
            let first_res: Result<(String, String, bool), CallErr> = loop {
                self.calls.fetch_add(1, Ordering::Relaxed);
                match self.call_proto(&proto, prompt, system, budget).await {
                    Ok(ok) => break Ok(ok),
                    Err(CallErr::BudgetExhausted(used)) => {
                        if retries >= self.max_tokens_retry_max {
                            break Err(CallErr::BudgetExhausted(used));
                        }
                        retries += 1;
                        budget *= self.max_tokens_retry_escalation;
                        (self.log)(&format!(
                            "  [警告] LLM 思考耗尽额度, 放大 max_tokens={budget} 重发 ({proto}, 第 {retries} 次)"
                        ));
                    }
                    Err(e) => break Err(e),
                }
            };

            let (mut text, mut model, mut cut) = match first_res {
                Ok(v) => v,
                Err(CallErr::BudgetExhausted(b)) => {
                    let msg = format!("{proto} RuntimeError: LLM 思考/生成耗尽上限 (finish_reason=length, max_tokens={b})");
                    (self.log)(&format!("  [警告] LLM {proto} 协议失败: {msg}"));
                    last = msg;
                    continue;
                }
                Err(CallErr::Http(code, detail)) => {
                    let msg = format!("{proto} HTTP {code} {detail}");
                    (self.log)(&format!("  [警告] LLM {proto} 协议失败: {msg}"));
                    last = msg;
                    continue;
                }
                Err(CallErr::Other(e)) => {
                    let msg = format!("{proto} Error: {e}");
                    (self.log)(&format!("  [警告] LLM {proto} 协议失败: {msg}"));
                    last = msg;
                    continue;
                }
            };

            let mut fatal_retry_err: Option<String> = None;
            while cut && retries < self.max_tokens_retry_max {
                retries += 1;
                budget *= self.max_tokens_retry_escalation;
                (self.log)(&format!(
                    "  [警告] LLM 输出被 max_tokens 截断, 放大到 {budget} 重发 ({proto}, 第 {retries} 次)"
                ));
                self.calls.fetch_add(1, Ordering::Relaxed);
                match self.call_proto(&proto, prompt, system, budget).await {
                    Ok((nt, nm, nc)) => {
                        text = nt;
                        model = nm;
                        cut = nc;
                    }
                    Err(CallErr::BudgetExhausted(_)) => {
                        // 思考耗尽，继续循环放大，保留上一轮已有正文
                        continue;
                    }
                    Err(CallErr::Http(code, detail)) => {
                        if matches!(code, 401 | 403 | 429) {
                            fatal_retry_err = Some(format!("{proto} HTTP {code} {detail}"));
                            break;
                        }
                        (self.log)(&format!(
                            "  [警告] 放大额度重发被拒 (HTTP {code}), 保留上一轮不完整输出"
                        ));
                        break;
                    }
                    Err(CallErr::Other(e)) => {
                        fatal_retry_err = Some(format!("{proto} Error: {e}"));
                        break;
                    }
                }
            }

            if let Some(err_msg) = fatal_retry_err {
                (self.log)(&format!("  [警告] LLM {proto} 协议失败: {err_msg}"));
                last = err_msg;
                continue;
            }

            if self.mode == "auto" {
                self.resolve_auto_proto(&proto);
            }
            if cut {
                (self.log)(&format!("  [警告] LLM 输出仍被 max_tokens={budget} 截断, 放弃重试"));
            }
            return LlmResult {
                ok: true,
                text,
                items: vec![],
                err: String::new(),
                proto,
                model,
                truncated: cut,
                from_cache: false,
            };
        }
        LlmResult::fail(last, "", &self.model)
    }

    pub async fn probe(&self) -> Vec<(String, bool, String)> {
        let protos: Vec<&str> = if self.mode == "auto" {
            vec!["openai", "anthropic"]
        } else {
            vec![self.mode.as_str()]
        };
        let mut out = Vec::new();
        for p in protos {
            self.calls.fetch_add(1, Ordering::Relaxed);
            match self.call_proto(p, "回复一个词: ok", "", self.max_tokens).await {
                Ok((text, model, _)) => {
                    let preview: String = text.chars().take(40).collect();
                    out.push((
                        p.to_string(),
                        true,
                        format!("provider={} model={} 回复={:?}", self.provider, model, preview),
                    ));
                }
                Err(CallErr::Http(code, _)) => {
                    out.push((p.to_string(), false, format!("HTTP {code}")));
                }
                Err(CallErr::BudgetExhausted(b)) => {
                    out.push((p.to_string(), false, format!("max_tokens={b} 耗尽")));
                }
                Err(CallErr::Other(e)) => {
                    out.push((p.to_string(), false, e));
                }
            }
        }
        out
    }

    fn month_anchor(today_iso: &str) -> String {
        let t = today_iso.trim();
        if t.len() >= 7 && t.is_char_boundary(7) {
            format!("{}-01", &t[..7])
        } else {
            "0000-01-01".to_string()
        }
    }

    fn extraction_cache_key(
        &self,
        source_name: &str,
        body: &str,
        declared_url: &str,
        anchor: &str,
    ) -> String {
        let mut hasher = Sha256::new();
        for part in [
            "extract-v2",
            source_name,
            self.city.as_str(),
            self.provider.as_str(),
            self.base.as_str(),
            self.model.as_str(),
            declared_url,
            anchor,
        ] {
            hasher.update(part.as_bytes());
            hasher.update([0u8]);
        }
        hasher.update(body.as_bytes());
        hasher
            .finalize()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect()
    }

    pub async fn extract_events(
        &self,
        page_text: &str,
        source_name: &str,
        today_iso: &str,
        window_end_iso: &str,
        default_category: &str,
        declared_url: &str,
    ) -> LlmResult {
        self.extract_events_impl(
            page_text,
            source_name,
            today_iso,
            window_end_iso,
            default_category,
            declared_url,
            true,
        )
        .await
    }

    /// 手动导入等调用方使用：保持旧的日期敏感 prompt 且不读写抽取缓存，
    /// 由调用方自行校验窗口，避免导入窗口外活动。
    pub async fn extract_events_no_cache(
        &self,
        page_text: &str,
        source_name: &str,
        today_iso: &str,
        window_end_iso: &str,
        default_category: &str,
        declared_url: &str,
    ) -> LlmResult {
        self.extract_events_impl(
            page_text,
            source_name,
            today_iso,
            window_end_iso,
            default_category,
            declared_url,
            false,
        )
        .await
    }

    async fn extract_events_impl(
        &self,
        page_text: &str,
        source_name: &str,
        today_iso: &str,
        window_end_iso: &str,
        _default_category: &str,
        declared_url: &str,
        use_cache: bool,
    ) -> LlmResult {
        let chars: Vec<char> = page_text.chars().collect();
        let input_truncated = chars.len() > self.max_chars;
        let body: String = chars.into_iter().take(self.max_chars).collect();

        let cache_active = use_cache && self.extract_cache.is_some();
        let anchor = Self::month_anchor(today_iso);
        let cache_key = if cache_active {
            self.extract_cache.as_ref().map(|_| {
                self.extraction_cache_key(source_name, &body, declared_url, &anchor)
            })
        } else {
            None
        };
        if let (Some(cache), Some(key)) = (&self.extract_cache, cache_key.as_deref()) {
            if let Some((items, cached_truncated)) = cache.get(key) {
                (self.log)(&format!("  [i] {source_name} 抽取缓存命中（免 LLM）"));
                if cached_truncated {
                    self.truncated.store(true, Ordering::Relaxed);
                }
                return LlmResult {
                    ok: true,
                    text: String::new(),
                    items,
                    err: String::new(),
                    proto: "cache".to_string(),
                    model: self.model.clone(),
                    truncated: cached_truncated,
                    from_cache: true,
                };
            }
        }
        if input_truncated {
            self.truncated.store(true, Ordering::Relaxed);
        }

        let src_label = if declared_url.is_empty() {
            source_name
        } else {
            declared_url
        };
        let (system, prompt) = if cache_active {
            // 启用缓存时，抽取提示只按「月锚点」过滤，确保同一页面跨日可复用缓存；
            // 精确的时间窗口仍由 Rust 侧 filter_events 处理。
            let system = format!(
                "你是严谨的活动信息抽取器。只输出紧凑 JSON 数组(单行无缩进), 不要任何解释、不要 markdown 代码块。\n\
                 规则:\n\
                 1) 只抽取页面中明确出现的信息, 绝不编造。未知或为空的字段直接省略(不要输出 null)。\n\
                 2) 日期统一成 YYYY-MM-DD。只保留结束日期(未给出则按开始日期)不早于抽取锚点({})的活动; 不要按今天或滚动窗口过滤(窗口截止日由本地程序处理), 锚点之后结束的活动即使开始较早或较远也保留。\n\
                 3) category: A=展会/漫展/市集/快闪/博物馆特展/画展艺术展/音乐会/演唱会/舞蹈/话剧/音乐剧/脱口秀/亲子/户外节庆; B=AI/开源/开发者/技术沙龙; C=大中型博览会(B2B)。\n\
                 4) url 与 cover_url: 若文本中出现 [活动名](具体URL), 务必填该条活动自己的详情/购票 URL, 不要填来源列表首页; 若活动附近有 [img:URL], 提取为 cover_url。\n\
                 5) 严禁抽取参观攻略/预约指南/实拍游记/签售券/加购券等非独立活动; 标题不要附带「被截断」说明或末尾省略号。\n\
                 6) is_free: 明确免费填 true; 有明确票价填 false; 不确定省略。has_goods: 页面明确提到周边/集章/赠品/纸质证书/管饭才填 true。\n\
                 7) 每条必须有 name 和 start_date, 缺任一则丢弃该条; 只要中国{}的活动, 其他城市丢弃。\n\
                 字段: name,start_date,end_date,venue,price_text,is_free,category,url,cover_url,deadline,has_goods,note",
                anchor, self.city
            );
            let prompt = format!(
                "来源页面: {src_label}\n抽取锚点: {anchor}（只排除结束日期早于该日期的活动）\n请从下面的页面文本中抽取活动。\n---\n{body}\n---"
            );
            (system, prompt)
        } else {
            let system = format!(
                "你是严谨的活动信息抽取器。只输出紧凑 JSON 数组(单行无缩进), 不要任何解释、不要 markdown 代码块。\n\
                 规则:\n\
                 1) 只抽取页面中明确出现的信息, 绝不编造。未知或为空的字段直接省略(不要输出 null)。\n\
                 2) 日期统一成 YYYY-MM-DD。只保留在时间窗口内(未结束且 start_date<=窗口截止)的活动, 窗口外或已结束直接丢弃。\n\
                 3) category: A=展会/漫展/市集/快闪/博物馆特展/画展艺术展/音乐会/演唱会/舞蹈/话剧/音乐剧/脱口秀/亲子/户外节庆; B=AI/开源/开发者/技术沙龙; C=大中型博览会(B2B)。\n\
                 4) url 与 cover_url: 若文本中出现 [活动名](具体URL), 务必填该条活动自己的详情/购票 URL, 不要填来源列表首页; 若活动附近有 [img:URL], 提取为 cover_url。\n\
                 5) 严禁抽取参观攻略/预约指南/实拍游记/签售券/加购券等非独立活动; 标题不要附带「被截断」说明或末尾省略号。\n\
                 6) is_free: 明确免费填 true; 有明确票价填 false; 不确定省略。has_goods: 页面明确提到周边/集章/赠品/纸质证书/管饭才填 true。\n\
                 7) 每条必须有 name 和 start_date, 缺任一则丢弃该条; 只要中国{}的活动, 其他城市丢弃。\n\
                 字段: name,start_date,end_date,venue,price_text,is_free,category,url,cover_url,deadline,has_goods,note",
                self.city
            );
            let prompt = format!(
                "来源页面: {src_label}\n今天: {today_iso}, 时间窗口截止: {window_end_iso}\n请从下面的页面文本中抽取落在窗口内的活动。\n---\n{body}\n---"
            );
            (system, prompt)
        };

        let mut res = self.complete(&prompt, &system).await;
        if !res.ok {
            return res;
        }
        let (arr_opt, partial) = Self::parse_json_array(&res.text);
        let Some(arr) = arr_opt else {
            let preview: String = res.text.chars().take(160).collect();
            return LlmResult::fail(
                format!("LLM 输出无法解析为 JSON 数组: {preview:?}"),
                &res.proto,
                &res.model,
            );
        };
        if partial {
            (self.log)(&format!(
                "  [警告] {source_name} LLM 输出被截断, 已抢救前 {} 条完整活动",
                arr.len()
            ));
        }
        let truncated = input_truncated || res.truncated || partial;
        res.items = arr;
        res.truncated = truncated;
        res.from_cache = false;
        if truncated {
            self.truncated.store(true, Ordering::Relaxed);
        }
        if cache_active {
            if let (Some(cache), Some(key)) = (&self.extract_cache, cache_key.as_deref()) {
                // 截断/不完整的结果不写入缓存，避免把残缺数组当成稳定结果复用。
                if !truncated {
                    if let Err(e) = cache.put(key, &res.items, false) {
                        (self.log)(&format!("  [警告] 抽取缓存写入失败: {e}"));
                    }
                }
            }
        }
        res
    }

    pub fn parse_json_array(text: &str) -> (Option<Vec<Value>>, bool) {
        Self::parse_json_array_with(text, |item| {
            item.as_object()
                .map(|m| {
                    m.get("name").and_then(|v| v.as_str()).is_some_and(|x| !x.is_empty())
                        && m.get("start_date").and_then(|v| v.as_str()).is_some_and(|x| !x.is_empty())
                })
                .unwrap_or(false)
        })
    }

    fn parse_json_array_with<F>(text: &str, pred: F) -> (Option<Vec<Value>>, bool)
    where
        F: Fn(&Value) -> bool,
    {
        let mut s = text.trim().to_string();
        if s.is_empty() {
            return (None, false);
        }
        if let Some(cap) = json_fence_re().captures(&s) {
            s = cap[1].trim().to_string();
        }
        let Some(start) = s.find('[') else {
            return (None, false);
        };
        if let Some(end) = s.rfind(']') {
            if end > start {
                if let Ok(Value::Array(arr)) = serde_json::from_str::<Value>(&s[start..=end]) {
                    let valid = arr.into_iter().filter(|item| pred(item)).collect();
                    return (Some(valid), false);
                }
            }
        }

        // 截断容错：逐个解析已完整的 JSON 对象
        let slice = &s[start + 1..];
        let mut pos = 0usize;
        let mut salvaged = Vec::new();
        while pos < slice.len() {
            let rest = &slice[pos..];
            let trimmed_offset = rest
                .char_indices()
                .find(|(_, c)| !matches!(c, ' ' | '\t' | '\r' | '\n' | ','))
                .map(|(idx, _)| idx);
            let Some(off) = trimmed_offset else {
                break;
            };
            pos += off;
            if slice[pos..].starts_with(']') {
                break;
            }
            let mut de = serde_json::Deserializer::from_str(&slice[pos..]).into_iter::<Value>();
            match de.next() {
                Some(Ok(val)) => {
                    let consumed = de.byte_offset();
                    if consumed == 0 {
                        break;
                    }
                    if pred(&val) {
                        salvaged.push(val);
                    }
                    pos += consumed;
                }
                _ => break,
            }
        }
        if !salvaged.is_empty() {
            return (Some(salvaged), true);
        }
        (None, false)
    }

    pub fn parse_enrichment_items(text: &str) -> Vec<EventEnrichment> {
        let (arr_opt, _) = Self::parse_json_array_with(text, |item| {
            item.as_object()
                .is_some_and(|m| m.get("id").and_then(|v| v.as_i64()).is_some())
        });
        let Some(arr) = arr_opt else {
            return Vec::new();
        };
        let mut out = Vec::new();
        for item in arr {
            let Some(m) = item.as_object() else { continue };
            let Some(id) = m.get("id").and_then(|v| v.as_i64()) else { continue };
            let short_title: String = m
                .get("short_title")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .chars()
                .take(28)
                .collect();
            let ai_comment: String = m
                .get("ai_comment")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .chars()
                .take(48)
                .collect();
            let mut tags = Vec::new();
            if let Some(raw_tags) = m.get("vibe_tags").and_then(|v| v.as_array()) {
                for t in raw_tags {
                    let Some(ts) = t.as_str().map(str::trim) else { continue };
                    if let Some(&canon) = VIBE_TAGS.iter().find(|&&allowed| allowed == ts) {
                        if !tags.iter().any(|x| x == canon) {
                            tags.push(canon.to_string());
                        }
                        if tags.len() >= 3 {
                            break;
                        }
                    }
                }
            }
            if short_title.is_empty() && tags.is_empty() && ai_comment.is_empty() {
                continue;
            }
            out.push(EventEnrichment {
                id,
                short_title,
                vibe_tags: tags,
                ai_comment,
            });
        }
        out
    }

    pub async fn enrich_events_batch(&self, rows: &[DbEventRow]) -> Result<Vec<EventEnrichment>, String> {
        if rows.is_empty() {
            return Ok(Vec::new());
        }
        let compact_rows: Vec<Value> = rows
            .iter()
            .map(|r| {
                let name: String = r.name.chars().take(60).collect();
                let venue: String = r.venue.chars().take(40).collect();
                let note: String = r.note.chars().take(40).collect();
                let price = if r.is_free == Some(true) {
                    "免费".to_string()
                } else {
                    r.price_text.chars().take(24).collect()
                };
                json!({
                    "id": r.id,
                    "name": name,
                    "venue": venue,
                    "price": price,
                    "category": r.category,
                    "note": note,
                })
            })
            .collect();
        let allowed = VIBE_TAGS.join(" / ");
        let system = format!(
            "你是周末活动策展编辑。为输入的每条活动输出一个紧凑 JSON 数组(单行无缩进, 不要 markdown 代码块):\n\
             [{{\"id\":数字,\"short_title\":\"...\",\"vibe_tags\":[...],\"ai_comment\":\"...\"}}]\n\
             规则:\n\
             1) short_title: 8~20字干净短标题, 去掉城市前缀/【站】/营销括号, 保留核心演出或展览名。\n\
             2) vibe_tags: 只能从以下 8 个标签里选 1~3 个最贴切的: {allowed}。\n\
             3) ai_comment: 12~30字真诚的一句话看点或避坑/预约提示(例如是否适合情侣/独行/拍照、需预约等), 绝不编造日期和票价。\n\
             4) id 必须原样保留, 输入多少条就输出多少条。"
        );
        let prompt = serde_json::to_string(&compact_rows).unwrap_or_else(|_| "[]".into());
        let res = self.complete(&prompt, &system).await;
        if !res.ok {
            return Err(res.err);
        }
        let parsed = Self::parse_enrichment_items(&res.text);
        if parsed.is_empty() {
            return Err("AI 增强返回无法解析为有效 JSON".into());
        }
        Ok(parsed)
    }
}

pub async fn enrich_rows_with_llm(
    rows: &[DbEventRow],
    llm: &LLM,
    city: &str,
    log: &LogFn,
) -> Vec<EventEnrichment> {
    if llm.base.trim().is_empty() || rows.is_empty() {
        return Vec::new();
    }
    let total = rows.len();
    let mut out = Vec::new();
    for chunk in rows.chunks(20) {
        match llm.enrich_events_batch(chunk).await {
            Ok(items) => out.extend(items),
            Err(e) => {
                log(&format!("  [警告] AI 标签增强跳过本批: {e}"));
                break;
            }
        }
    }
    if !out.is_empty() {
        log(&format!(
            "  [AI 增强] 为 {city} 生成了 {}/{} 条活动的短标题与场景标签",
            out.len(),
            total
        ));
    }
    out
}

#[cfg(test)]
mod enrich_tests {
    use super::*;
    use crate::core::store::Store;
    use std::path::PathBuf;
    use std::sync::Arc;

    #[test]
    fn parse_enrichment_filters_invalid_tags_and_clamps_lengths() {
        let raw = r#"```json
        [
          {"id": 101, "short_title": " 加勒比海盗影视交响音乐会 ", "vibe_tags": ["情侣约会", "瞎编标签", "雨天室内", "独行友好", "适合拍照"], "ai_comment": "适合周末带对象听经典配乐，记得提前选座。"},
          {"id": 102, "short_title": "国博百戏文物特展", "vibe_tags": ["免费必冲"], "ai_comment": "需提前在国博小程序预约门票"}
        ]
        ```"#;
        let items = LLM::parse_enrichment_items(raw);
        assert_eq!(items.len(), 2);
        assert_eq!(items[0].id, 101);
        assert_eq!(items[0].short_title, "加勒比海盗影视交响音乐会");
        assert_eq!(
            items[0].vibe_tags,
            vec!["情侣约会", "雨天室内", "独行友好"]
        );
        assert_eq!(items[1].vibe_tags, vec!["免费必冲"]);
    }

    #[test]
    fn store_persists_enrichment_without_breaking_queries() {
        let log: LogFn = Arc::new(|_| {});
        let db = PathBuf::from(format!(
            "/tmp/radar_enrich_test_{}.sqlite",
            std::process::id()
        ));
        let _ = std::fs::remove_file(&db);
        let mut store = Store::open(&db, log, 2, &[], 2, "北京").unwrap();
        let today = chrono::Local::now().date_naive().format("%Y-%m-%d").to_string();
        let future = (chrono::Local::now().date_naive() + chrono::Duration::days(7))
            .format("%Y-%m-%d")
            .to_string();
        let ev = crate::core::models::Event {
            name: "北京·测试展览".into(),
            start_date: future.clone(),
            end_date: future,
            venue: "国博".into(),
            source: "chnmuseum".into(),
            ..Default::default()
        }
        .finalize();
        store.apply(&[ev], &today, true, &[], "北京").unwrap();
        assert_eq!(store.count_unenriched_active_events(Some("北京")), 1);
        let unenriched = store.get_unenriched_active_events(Some("北京"), 10);
        assert_eq!(unenriched.len(), 1);
        let id = unenriched[0].id;
        store
            .update_event_enrichment(id, "国博测试展", "雨天室内,免费必冲", "免费大展适合雨天逛")
            .unwrap();
        assert_eq!(store.count_unenriched_active_events(Some("北京")), 0);
        let fetched = store.get_event_by_id(id).unwrap();
        assert_eq!(fetched.extra.short_title, "国博测试展");
        assert_eq!(fetched.extra.vibe_tags, vec!["雨天室内", "免费必冲"]);
        assert_eq!(fetched.extra.ai_comment, "免费大展适合雨天逛");
        drop(store);
        let _ = std::fs::remove_file(&db);
    }
}
