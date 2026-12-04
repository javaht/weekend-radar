//! 周末天气联动模块 —— 对接免 Key 的 Open-Meteo 预报接口，带磁盘/内存双层缓存与静默降级。

use chrono::{Datelike, NaiveDate};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{OnceLock, RwLock};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use crate::core::config::{abspath, get_city_preset, normalize_city_name};

pub const OPEN_METEO_URL: &str = "https://api.open-meteo.com/v1/forecast";
pub const CACHE_TTL_SECS: f64 = 3.0 * 3600.0;

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq)]
pub struct WeatherDay {
    pub date: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub weekday: Option<String>,
    pub code: Option<i64>,
    pub label: String,
    pub icon: String,
    pub temp_min: Option<i64>,
    pub temp_max: Option<i64>,
    pub precip_prob: Option<i64>,
    pub is_rainy: bool,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct WeekendWeather {
    pub days: Vec<WeatherDay>,
    pub summary: String,
    pub rainy: bool,
    pub tip: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
struct CacheEntry {
    ts: f64,
    days: HashMap<String, WeatherDay>,
}

fn mem_cache() -> &'static RwLock<HashMap<String, CacheEntry>> {
    static CACHE: OnceLock<RwLock<HashMap<String, CacheEntry>>> = OnceLock::new();
    CACHE.get_or_init(|| RwLock::new(HashMap::new()))
}

fn weather_disk_lock() -> &'static std::sync::Mutex<()> {
    static LOCK: OnceLock<std::sync::Mutex<()>> = OnceLock::new();
    LOCK.get_or_init(|| std::sync::Mutex::new(()))
}

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

pub fn decode_wmo(code: Option<i64>) -> (&'static str, &'static str, bool) {
    let Some(c) = code else {
        return ("多云", "⛅", false);
    };
    match c {
        0 => ("晴", "☀️", false),
        1 => ("晴间多云", "🌤️", false),
        2 => ("多云", "⛅", false),
        3 => ("阴", "☁️", false),
        45 => ("雾", "🌫️", false),
        48 => ("冻雾", "🌫️", false),
        51 => ("小毛雨", "🌦️", true),
        53 => ("毛雨", "🌦️", true),
        55 => ("浓毛雨", "🌧️", true),
        56 => ("冻毛雨", "🌧️", true),
        57 => ("强冻毛雨", "🌧️", true),
        61 => ("小雨", "🌦️", true),
        63 => ("中雨", "🌧️", true),
        65 => ("大雨", "🌧️", true),
        66 => ("冻雨", "🌧️", true),
        67 => ("强冻雨", "🌧️", true),
        71 => ("小雪", "🌨️", true),
        73 => ("中雪", "🌨️", true),
        75 => ("大雪", "❄️", true),
        77 => ("雪粒", "🌨️", true),
        80 => ("阵雨", "🌦️", true),
        81 => ("中阵雨", "🌧️", true),
        82 => ("大暴雨", "⛈️", true),
        85 => ("小阵雪", "🌨️", true),
        86 => ("大阵雪", "❄️", true),
        95 => ("雷阵雨", "⛈️", true),
        96 => ("雷暴冰雹", "⛈️", true),
        99 => ("强雷暴冰雹", "⛈️", true),
        _ => {
            if c >= 50 {
                ("有雨", "🌧️", true)
            } else {
                ("多云", "⛅", false)
            }
        }
    }
}

pub fn parse_open_meteo_daily(payload: &Value) -> HashMap<String, WeatherDay> {
    let mut out = HashMap::new();
    let Some(daily) = payload.get("daily").and_then(|v| v.as_object()) else {
        return out;
    };
    let times = daily
        .get("time")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let codes = daily
        .get("weather_code")
        .or_else(|| daily.get("weathercode"))
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let tmax = daily
        .get("temperature_2m_max")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let tmin = daily
        .get("temperature_2m_min")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let pprob = daily
        .get("precipitation_probability_max")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();

    for (i, d_val) in times.iter().enumerate() {
        let Some(d_str) = d_val.as_str() else {
            continue;
        };
        if d_str.is_empty() {
            continue;
        }
        let code = codes.get(i).and_then(|v| v.as_i64());
        let (label, icon, mut is_rainy) = decode_wmo(code);
        let prob = pprob
            .get(i)
            .and_then(|v| v.as_f64())
            .map(|f| f.round() as i64);
        if let Some(p) = prob {
            if p >= 60 && !is_rainy && !matches!(code, Some(0) | Some(1)) {
                is_rainy = true;
            }
        }
        let lo = tmin.get(i).and_then(|v| v.as_f64()).map(|f| f.round() as i64);
        let hi = tmax.get(i).and_then(|v| v.as_f64()).map(|f| f.round() as i64);
        out.insert(
            d_str.to_string(),
            WeatherDay {
                date: d_str.to_string(),
                weekday: None,
                code,
                label: label.to_string(),
                icon: icon.to_string(),
                temp_min: lo,
                temp_max: hi,
                precip_prob: prob,
                is_rainy,
            },
        );
    }
    out
}

fn load_disk_cache(path: &Path) -> HashMap<String, CacheEntry> {
    let Ok(raw) = std::fs::read_to_string(path) else {
        return HashMap::new();
    };
    serde_json::from_str(&raw).unwrap_or_default()
}

fn save_disk_cache(path: &Path, data: &HashMap<String, CacheEntry>) {
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let tmp = path.with_extension("json.tmp");
    if let Ok(raw) = serde_json::to_string(data) {
        if std::fs::write(&tmp, raw).is_ok() {
            let _ = std::fs::rename(&tmp, path);
        }
    }
}

pub async fn fetch_city_weather(city: &str) -> HashMap<String, WeatherDay> {
    let cache_path = abspath("data/weather_cache.json");
    fetch_city_weather_with(city, Some(&cache_path), 5, CACHE_TTL_SECS, None).await
}

pub type WeatherMockFn<'a> = &'a mut (dyn FnMut(&str) -> Option<Value> + Send);

pub async fn fetch_city_weather_with(
    city: &str,
    cache_path: Option<&Path>,
    timeout_secs: u64,
    ttl: f64,
    mock_fetcher: Option<WeatherMockFn<'_>>,
) -> HashMap<String, WeatherDay> {
    let c = normalize_city_name(city);
    let preset = get_city_preset(&c);
    let (Some(lat), Some(lon)) = (preset.lat, preset.lon) else {
        return HashMap::new();
    };
    let now = now_secs();

    // 当传入自定义 cache_path 时以磁盘为准（避免与全局 mem_cache 串台）
    if mock_fetcher.is_none() {
        if let Ok(r) = mem_cache().read() {
            if let Some(entry) = r.get(&c) {
                if (now - entry.ts) < ttl {
                    return entry.days.clone();
                }
            }
        }
    }

    if let Some(cp) = cache_path {
        let disk = load_disk_cache(cp);
        if let Some(entry) = disk.get(&c) {
            if (now - entry.ts) < ttl && !entry.days.is_empty() {
                if mock_fetcher.is_none() {
                    if let Ok(mut w) = mem_cache().write() {
                        w.insert(c.clone(), entry.clone());
                    }
                }
                return entry.days.clone();
            }
        }
    }

    let url = format!(
        "{OPEN_METEO_URL}?latitude={lat}&longitude={lon}&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max&timezone=Asia%2FShanghai&forecast_days=14"
    );

    let payload_opt: Option<Value> = if let Some(f) = mock_fetcher {
        f(&url)
    } else {
        let client = reqwest::Client::builder()
            .no_proxy()
            .timeout(Duration::from_secs(timeout_secs.max(1)))
            .build()
            .ok();
        match client {
            Some(cli) => match cli
                .get(&url)
                .header("User-Agent", "weekend-radar/1.0")
                .send()
                .await
            {
                Ok(resp) => resp.json::<Value>().await.ok(),
                Err(_) => None,
            },
            None => None,
        }
    };

    let days = payload_opt
        .as_ref()
        .map(parse_open_meteo_daily)
        .unwrap_or_default();

    if !days.is_empty() {
        let rec = CacheEntry {
            ts: now,
            days: days.clone(),
        };
        if let Ok(mut w) = mem_cache().write() {
            w.insert(c.clone(), rec.clone());
        }
        if let Some(cp) = cache_path {
            let _disk_guard = weather_disk_lock().lock().unwrap_or_else(|e| e.into_inner());
            let mut disk = load_disk_cache(cp);
            disk.insert(c, rec);
            save_disk_cache(cp, &disk);
        }
    }
    days
}

pub fn default_weather_cache_path() -> PathBuf {
    abspath("data/weather_cache.json")
}

pub fn summarize_weekend_weather(
    dates_iso: &[String],
    weather_map: &HashMap<String, WeatherDay>,
) -> Option<WeekendWeather> {
    if dates_iso.is_empty() || weather_map.is_empty() {
        return None;
    }
    let wd_cn = ["一", "二", "三", "四", "五", "六", "日"];
    let mut picked = Vec::new();
    for ds in dates_iso {
        let Some(item) = weather_map.get(ds) else {
            continue;
        };
        let mut copy = item.clone();
        let wd = NaiveDate::parse_from_str(ds, "%Y-%m-%d")
            .ok()
            .map(|d| wd_cn[d.weekday().num_days_from_monday() as usize].to_string());
        copy.weekday = wd;
        picked.push(copy);
    }
    if picked.is_empty() {
        return None;
    }

    let mut parts = Vec::new();
    for d in &picked {
        let temp = match (d.temp_min, d.temp_max) {
            (Some(lo), Some(hi)) => format!("{lo}~{hi}°C"),
            (None, Some(hi)) => format!("{hi}°C"),
            _ => String::new(),
        };
        let mut segs = Vec::new();
        if let Some(w) = &d.weekday {
            if !w.is_empty() {
                segs.push(w.as_str());
            }
        }
        if !d.icon.is_empty() {
            segs.push(d.icon.as_str());
        }
        if !d.label.is_empty() {
            segs.push(d.label.as_str());
        }
        if !temp.is_empty() {
            segs.push(temp.as_str());
        }
        parts.push(segs.join(" "));
    }

    let rainy = picked.iter().any(|d| d.is_rainy);
    let snowy = picked
        .iter()
        .any(|d| d.label.contains('雪') || d.label.contains("冰雹"));
    let tip = if snowy {
        "有雨雪预报，建议优先选择室内展馆或沙龙".to_string()
    } else if rainy {
        "有降雨预报，建议优先选择室内展馆或沙龙".to_string()
    } else {
        String::new()
    };
    Some(WeekendWeather {
        days: picked,
        summary: parts.join(" · "),
        rainy,
        tip,
    })
}
