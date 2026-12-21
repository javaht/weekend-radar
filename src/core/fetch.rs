//! HTTP 抓取 —— 重试 / 退避 / 限速 / HTTP 白名单 / 会话握手。

use rand::Rng;
use regex::Regex;
use reqwest::header::{HeaderMap, HeaderName, HeaderValue, ACCEPT, ACCEPT_LANGUAGE, CONTENT_TYPE, USER_AGENT};
use reqwest::Client;
use std::collections::{HashMap, HashSet};
use std::sync::{Arc, OnceLock};
use std::time::{Duration, Instant};
use tokio::sync::Mutex;
use url::Url;

fn host_limiter(host: &str) -> Arc<Mutex<Option<Instant>>> {
    static MAP: OnceLock<std::sync::Mutex<HashMap<String, Arc<Mutex<Option<Instant>>>>>> = OnceLock::new();
    let map = MAP.get_or_init(|| std::sync::Mutex::new(HashMap::new()));
    let mut guard = map.lock().unwrap_or_else(|e| e.into_inner());
    guard
        .entry(host.to_string())
        .or_insert_with(|| Arc::new(Mutex::new(None)))
        .clone()
}

pub const UA: &str = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

pub const BAN_MARKERS: &[&str] = &[
    "_____tmd_____",
    "x5secdata",
    "punish",
    "哎呀，访问太快",
    "请完成安全验证",
    "请完成拼图验证",
    "滑动验证",
    "网站防火墙",
    "请求过于频繁",
];

fn safe_code_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"<td[^>]*>\s*(\d{4})\s*</td>").unwrap())
}

fn handshake_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"WebShieldSessionVerify=([\w-]+)").unwrap())
}

pub fn looks_blocked(text: &str) -> bool {
    let head: String = text.chars().take(4000).collect();
    BAN_MARKERS.iter().any(|m| head.contains(m))
}

pub fn normalize_scheme(raw_url: &str, allow_http_hosts: &[String]) -> String {
    let Ok(mut parsed) = Url::parse(raw_url) else {
        return raw_url.to_string();
    };
    let host = parsed.host_str().unwrap_or("").to_lowercase();
    let allow: HashSet<String> = allow_http_hosts.iter().map(|h| h.to_lowercase()).collect();
    if !host.is_empty() && allow.contains(&host) && parsed.scheme() != "http" {
        let _ = parsed.set_scheme("http");
        return parsed.to_string();
    }
    raw_url.to_string()
}

#[derive(Clone, Debug)]
pub struct FetchResult {
    pub ok: bool,
    pub status: u16,
    pub text: String,
    pub url: String,
    pub err: String,
    pub elapsed: f64,
    /// 本次响应的原始 `Set-Cookie` 值。少数源（大麦 mtop）的 token 只通过
    /// Set-Cookie 下发，必须在握手时读到，否则算不出签名。
    pub set_cookies: Vec<String>,
}

impl FetchResult {
    pub fn err(status: u16, url: impl Into<String>, err: impl Into<String>, elapsed: f64) -> Self {
        Self {
            ok: false,
            status,
            text: String::new(),
            url: url.into(),
            err: err.into(),
            elapsed,
            set_cookies: Vec::new(),
        }
    }

    /// 从 Set-Cookie 里取指定 cookie 的值（不含属性）。
    pub fn cookie_value(&self, name: &str) -> Option<String> {
        let want = format!("{name}=");
        for raw in &self.set_cookies {
            let first = raw.split(';').next().unwrap_or("").trim();
            if let Some(rest) = first.strip_prefix(&want) {
                return Some(rest.to_string());
            }
        }
        None
    }
}

pub type LogFn = Arc<dyn Fn(&str) + Send + Sync>;

pub fn default_log() -> LogFn {
    Arc::new(|msg: &str| {
        let now = chrono::Local::now().format("%Y-%m-%d %H:%M:%S");
        println!("[{now}] {msg}");
    })
}

pub struct Fetcher {
    pub interval: f64,
    pub timeout: f64,
    pub retries: usize,
    pub backoff_base: f64,
    pub allow_http_hosts: Vec<String>,
    pub log: LogFn,
    /// 需要走代理的域名后缀（小写）。命中则经 `proxy_client` 转发。
    proxy_hosts: Vec<String>,
    client: Client,
    proxy_client: Option<Client>,
    last_req: Mutex<Option<Instant>>,
    calls: Mutex<usize>,
}

impl Fetcher {
    pub fn new(
        interval: f64,
        timeout: f64,
        retries: usize,
        backoff_base: f64,
        allow_http_hosts: Vec<String>,
        log: LogFn,
    ) -> Self {
        Self::with_proxy(
            interval,
            timeout,
            retries,
            backoff_base,
            allow_http_hosts,
            Vec::new(),
            "",
            log,
        )
    }

    /// `proxy_hosts` 为域名后缀列表，`proxy_url` 形如 `http://127.0.0.1:7890`。
    /// 二者任一为空则所有请求直连，与 `new` 行为一致。
    #[allow(clippy::too_many_arguments)]
    pub fn with_proxy(
        interval: f64,
        timeout: f64,
        retries: usize,
        backoff_base: f64,
        allow_http_hosts: Vec<String>,
        proxy_hosts: Vec<String>,
        proxy_url: &str,
        log: LogFn,
    ) -> Self {
        let mut default_headers = HeaderMap::new();
        default_headers.insert(USER_AGENT, HeaderValue::from_static(UA));
        default_headers.insert(
            ACCEPT,
            HeaderValue::from_static(
                "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            ),
        );
        default_headers.insert(
            ACCEPT_LANGUAGE,
            HeaderValue::from_static("zh-CN,zh;q=0.9,en;q=0.8"),
        );

        let build_client = |proxy: Option<reqwest::Proxy>| -> Client {
            let builder = Client::builder()
                .cookie_store(true)
                .default_headers(default_headers.clone())
                .timeout(Duration::from_secs_f64(timeout.max(1.0)));
            let builder = match proxy {
                Some(p) => builder.proxy(p),
                None => builder.no_proxy(),
            };
            builder.build().unwrap_or_else(|_| Client::new())
        };

        let proxy_hosts: Vec<String> = proxy_hosts
            .into_iter()
            .map(|h| h.trim().to_lowercase())
            .filter(|h| !h.is_empty())
            .collect();
        let proxy_url = proxy_url.trim();
        let proxy_client = if proxy_hosts.is_empty() || proxy_url.is_empty() {
            None
        } else {
            match reqwest::Proxy::all(proxy_url) {
                Ok(p) => Some(build_client(Some(p))),
                Err(e) => {
                    (log)(&format!(
                        "  [警告] [fetch] proxy_url 无效, 相关域名将直连: {proxy_url} ({e})"
                    ));
                    None
                }
            }
        };

        Self {
            interval: interval.max(0.0),
            timeout: timeout.max(1.0),
            retries: retries.max(1),
            backoff_base,
            allow_http_hosts,
            log,
            proxy_hosts,
            client: build_client(None),
            proxy_client,
            last_req: Mutex::new(None),
            calls: Mutex::new(0),
        }
    }

    /// 目标域名命中 `proxy_hosts` 任一后缀时返回代理客户端。
    fn client_for(&self, url: &str) -> &Client {
        if let Some(pc) = &self.proxy_client {
            if let Some(host) = Url::parse(url)
                .ok()
                .and_then(|u| u.host_str().map(|s| s.to_lowercase()))
            {
                if self.proxy_hosts.iter().any(|suf| host == *suf || host.ends_with(&format!(".{suf}"))) {
                    return pc;
                }
            }
        }
        &self.client
    }

    pub async fn throttle(&self) {
        if self.interval <= 0.0 {
            return;
        }
        let mut guard = self.last_req.lock().await;
        if let Some(prev) = *guard {
            let gap = prev.elapsed().as_secs_f64();
            if gap < self.interval {
                tokio::time::sleep(Duration::from_secs_f64(self.interval - gap)).await;
            }
        }
        *guard = Some(Instant::now());
    }

    /// 进程级按域名串行限频，多城市并发时防止同一个站点同时被打爆触发风控。
    pub async fn throttle_for_url(&self, url: &str) {
        if self.interval <= 0.0 {
            return;
        }
        let host = Url::parse(url)
            .ok()
            .and_then(|u| u.host_str().map(|s| s.to_lowercase()))
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| "_default".to_string());
        let limiter = host_limiter(&host);
        let mut guard = limiter.lock().await;
        if let Some(prev) = *guard {
            let gap = prev.elapsed().as_secs_f64();
            if gap < self.interval {
                let jitter = if self.interval >= 0.5 {
                    rand::thread_rng().gen_range(0.0..0.25)
                } else {
                    0.0
                };
                tokio::time::sleep(Duration::from_secs_f64((self.interval - gap) + jitter)).await;
            }
        }
        *guard = Some(Instant::now());
    }

    pub async fn sleep_backoff(&self, attempt: usize) {
        let exp = 2_f64.powi((attempt.saturating_sub(1)) as i32);
        let jitter: f64 = rand::thread_rng().gen_range(0.0..1.0);
        let delay = (self.backoff_base * exp + jitter).min(30.0);
        tokio::time::sleep(Duration::from_secs_f64(delay)).await;
    }

    fn build_header_map(headers: Option<&[(&str, &str)]>) -> HeaderMap {
        let mut hm = HeaderMap::new();
        if let Some(list) = headers {
            for (k, v) in list {
                if let (Ok(hn), Ok(hv)) = (
                    HeaderName::from_bytes(k.as_bytes()),
                    HeaderValue::from_str(v),
                ) {
                    hm.insert(hn, hv);
                }
            }
        }
        hm
    }

    fn decode_body(content_type: &str, bytes: &[u8]) -> String {
        let low = content_type.to_lowercase();
        if let Some(pos) = low.find("charset=") {
            let cs = low[pos + 8..]
                .split(';')
                .next()
                .unwrap_or("")
                .trim()
                .trim_matches('"')
                .trim_matches('\'');
            if !cs.is_empty() && cs != "iso-8859-1" && cs != "latin1" {
                if let Some(enc) = encoding_rs::Encoding::for_label(cs.as_bytes()) {
                    let (cow, _, _) = enc.decode(bytes);
                    return cow.into_owned();
                }
            }
        }
        if let Ok(s) = std::str::from_utf8(bytes) {
            return s.to_string();
        }
        let (cow, _, _) = encoding_rs::GB18030.decode(bytes);
        cow.into_owned()
    }

    pub async fn get(
        &self,
        url: &str,
        params: Option<&[(&str, &str)]>,
        headers: Option<&[(&str, &str)]>,
        expect_json: bool,
    ) -> FetchResult {
        let target = normalize_scheme(url, &self.allow_http_hosts);
        if target != url {
            (self.log)(&format!("  [i] 白名单命中, 改用 http: {target}"));
        }
        let hdrs = Self::build_header_map(headers);
        let mut last_err = String::new();

        for attempt in 1..=self.retries {
            self.throttle_for_url(&target).await;
            let t0 = Instant::now();
            let client = self.client_for(&target);
            let mut req = client.get(&target).headers(hdrs.clone());
            if let Some(p) = params {
                req = req.query(p);
            }
            match req.send().await {
                Ok(resp) => {
                    *self.calls.lock().await += 1;
                    let status = resp.status().as_u16();
                    let retry_after_secs = resp
                        .headers()
                        .get("retry-after")
                        .and_then(|v| v.to_str().ok())
                        .and_then(|s| s.trim().parse::<f64>().ok());
                    let elapsed = t0.elapsed().as_secs_f64();
                    let set_cookies: Vec<String> = resp
                        .headers()
                        .get_all("set-cookie")
                        .iter()
                        .filter_map(|v| v.to_str().ok())
                        .map(|s| s.to_string())
                        .collect();
                    if status == 404 {
                        return FetchResult::err(404, target, "HTTP 404", elapsed);
                    }
                    if matches!(status, 403 | 407 | 412) {
                        return FetchResult::err(
                            status,
                            target,
                            format!("反爬拦截 HTTP {status}"),
                            elapsed,
                        );
                    }
                    if status == 429 || status >= 500 {
                        last_err = format!("HTTP {status}");
                        if attempt < self.retries {
                            if status == 429 {
                                if let Some(ra) = retry_after_secs {
                                    tokio::time::sleep(Duration::from_secs_f64(ra.clamp(1.0, 30.0))).await;
                                    continue;
                                }
                            }
                            self.sleep_backoff(attempt).await;
                            continue;
                        }
                        return FetchResult::err(status, target, last_err, elapsed);
                    }
                    if status != 200 {
                        return FetchResult::err(
                            status,
                            target,
                            format!("HTTP {status}"),
                            elapsed,
                        );
                    }

                    let ct = resp
                        .headers()
                        .get(CONTENT_TYPE)
                        .and_then(|v| v.to_str().ok())
                        .unwrap_or("")
                        .to_string();
                    let bytes = match resp.bytes().await {
                        Ok(b) => b,
                        Err(e) => {
                            last_err = format!("ReadError: {e}");
                            if attempt < self.retries {
                                self.sleep_backoff(attempt).await;
                                continue;
                            }
                            return FetchResult::err(0, target, last_err, t0.elapsed().as_secs_f64());
                        }
                    };
                    let mut text = Self::decode_body(&ct, &bytes);

                    // 明文安全码门槛（实测 090expo.com）：服务端返回 <2000 字节的表单页，
                    // 4 位数字码直接写在 <td>NNNN</td> 里。POST 回同一 URL 后会话即放行。
                    // 这不是 IP 频控，新会话必然被拦，所以必须在会话内自动过一次。
                    if text.len() < 2000 && text.contains("safecode") {
                        if let Some(code) = safe_code_re()
                            .captures(&text)
                            .and_then(|c| c.get(1).map(|m| m.as_str().to_string()))
                        {
                            let body = format!(
                                "safecode={code}&Submit={}",
                                urlencoding::encode("浏览网页")
                            );
                            self.throttle_for_url(&target).await;
                            if let Ok(r2) = self
                                .client
                                .post(&target)
                                .headers(hdrs.clone())
                                .header(CONTENT_TYPE, "application/x-www-form-urlencoded")
                                .body(body)
                                .send()
                                .await
                            {
                                *self.calls.lock().await += 1;
                                if let Ok(b2) = r2.bytes().await {
                                    text = Self::decode_body(&ct, &b2);
                                    (self.log)(&format!(
                                        "  [i] 安全码门槛已通过 (code={code}) → {target}"
                                    ));
                                }
                            }
                        }
                    }

                    // 会话握手页：访问根路径种下 Session Cookie 后重取原页，最多 3 轮
                    for _ in 0..3 {
                        if !(text.len() < 2000 && handshake_re().is_match(&text)) {
                            break;
                        }
                        if let Ok(parsed) = Url::parse(&target) {
                            let root = format!(
                                "{}://{}/",
                                parsed.scheme(),
                                parsed.host_str().unwrap_or("")
                            );
                            self.throttle_for_url(&root).await;
                            let _ = client.get(&root).headers(hdrs.clone()).send().await;
                            *self.calls.lock().await += 1;
                            self.throttle_for_url(&target).await;
                            let mut r2 = client.get(&target).headers(hdrs.clone());
                            if let Some(p) = params {
                                r2 = r2.query(p);
                            }
                            if let Ok(resp2) = r2.send().await {
                                *self.calls.lock().await += 1;
                                let ct2 = resp2
                                    .headers()
                                    .get(CONTENT_TYPE)
                                    .and_then(|v| v.to_str().ok())
                                    .unwrap_or("")
                                    .to_string();
                                if let Ok(b2) = resp2.bytes().await {
                                    text = Self::decode_body(&ct2, &b2);
                                }
                            }
                        } else {
                            break;
                        }
                    }

                    if looks_blocked(&text) {
                        return FetchResult {
                            ok: false,
                            status: 200,
                            text,
                            url: target,
                            err: "反爬拦截（命中验证页，需 cookie 或换 IP）".into(),
                            elapsed,
                            set_cookies: set_cookies.clone(),
                        };
                    }
                    if expect_json && serde_json::from_str::<serde_json::Value>(&text).is_err() {
                        return FetchResult {
                            ok: false,
                            status: 200,
                            text,
                            url: target,
                            err: "返回的不是 JSON".into(),
                            elapsed,
                            set_cookies: set_cookies.clone(),
                        };
                    }
                    return FetchResult {
                        ok: true,
                        status: 200,
                        text,
                        url: target,
                        err: String::new(),
                        elapsed,
                        set_cookies: set_cookies.clone(),
                    };
                }
                Err(e) => {
                    last_err = format!("RequestError: {e}");
                    if attempt < self.retries {
                        (self.log)(&format!(
                            "  [警告] 第 {attempt} 次请求失败, 退避重试: {last_err}"
                        ));
                        self.sleep_backoff(attempt).await;
                        continue;
                    }
                    return FetchResult::err(0, target, last_err, t0.elapsed().as_secs_f64());
                }
            }
        }
        FetchResult::err(0, target, last_err, 0.0)
    }

    pub async fn get_json(
        &self,
        url: &str,
        params: Option<&[(&str, &str)]>,
        headers: Option<&[(&str, &str)]>,
    ) -> FetchResult {
        self.get(url, params, headers, true).await
    }

    /// 供测试断言：目标 URL 是否会经代理发出。
    #[cfg(test)]
    fn uses_proxy(&self, url: &str) -> bool {
        self.proxy_client
            .as_ref()
            .map(|pc| std::ptr::eq(self.client_for(url), pc))
            .unwrap_or(false)
    }

    pub async fn post_json(
        &self,
        url: &str,
        body: &serde_json::Value,
        headers: Option<&[(&str, &str)]>,
    ) -> Result<(serde_json::Value, usize), String> {
        let hdrs = Self::build_header_map(headers);
        let mut last = String::new();
        for attempt in 1..=self.retries {
            self.throttle().await;
            match self
                .client
                .post(url)
                .headers(hdrs.clone())
                .json(body)
                .send()
                .await
            {
                Ok(r) => {
                    let status = r.status().as_u16();
                    if status >= 500 && attempt < self.retries {
                        last = format!("HTTP {status}");
                        self.sleep_backoff(attempt).await;
                        continue;
                    }
                    let txt = r.text().await.unwrap_or_default();
                    let n = txt.len();
                    let val: serde_json::Value = serde_json::from_str(&txt)
                        .map_err(|e| format!("JSON 解析失败: {e}"))?;
                    return Ok((val, n));
                }
                Err(e) => {
                    last = format!("RequestError: {e}");
                    if attempt < self.retries {
                        self.sleep_backoff(attempt).await;
                        continue;
                    }
                }
            }
        }
        Err(last)
    }
}

#[cfg(test)]
mod proxy_tests {
    use super::*;

    fn fetcher(hosts: &[&str]) -> Fetcher {
        Fetcher::with_proxy(
            0.0,
            5.0,
            1,
            1.0,
            Vec::new(),
            hosts.iter().map(|s| s.to_string()).collect(),
            "http://127.0.0.1:7890",
            default_log(),
        )
    }

    #[test]
    fn suffix_match_routes_exact_and_subdomain() {
        let f = fetcher(&["huodongxing.com"]);
        assert!(f.uses_proxy("https://www.huodongxing.com/events?city=x"));
        assert!(f.uses_proxy("https://huodongxing.com/"));
        assert!(f.uses_proxy("https://verify.huodongxing.com/gt3"));
    }

    #[test]
    fn unrelated_hosts_stay_direct() {
        let f = fetcher(&["huodongxing.com"]);
        assert!(!f.uses_proxy("https://www.douban.com/events"));
        assert!(!f.uses_proxy("https://www.chnmuseum.cn/zl/"));
        // 仅后缀相似但不是同一域，不能误伤
        assert!(!f.uses_proxy("https://nothuodongxing.com/"));
        assert!(!f.uses_proxy("https://huodongxing.com.evil.example/"));
    }

    #[test]
    fn empty_config_means_all_direct() {
        let f = fetcher(&[]);
        assert!(!f.uses_proxy("https://www.huodongxing.com/"));
        let g = Fetcher::new(0.0, 5.0, 1, 1.0, Vec::new(), default_log());
        assert!(!g.uses_proxy("https://www.huodongxing.com/"));
    }

    #[test]
    fn invalid_proxy_url_falls_back_to_direct_with_warning() {
        let logs = std::sync::Arc::new(std::sync::Mutex::new(Vec::<String>::new()));
        let sink = logs.clone();
        let log: LogFn = Arc::new(move |m: &str| {
            sink.lock().unwrap().push(m.to_string());
        });
        let f = Fetcher::with_proxy(
            0.0,
            5.0,
            1,
            1.0,
            Vec::new(),
            vec!["huodongxing.com".into()],
            "not a url",
            log,
        );
        assert!(!f.uses_proxy("https://www.huodongxing.com/"));
        let got = logs.lock().unwrap().join("\n");
        assert!(got.contains("proxy_url 无效"), "expected warning, got: {got}");
    }
}
