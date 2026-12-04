//! 进程内定时任务：按 data/schedules.json 触发日常采集(run)与周末精选(digest)。

use chrono::{Datelike, Duration, Local, NaiveDateTime, NaiveTime, Timelike};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{BTreeSet, HashMap};
use std::path::Path;
use std::time::Duration as StdDuration;

use crate::core::config::{abspath, RadarConfig};
use crate::server::routes::radar::{execute_digest_async, execute_run_async};
use crate::server::state::AppState;

const TICK_SECONDS: u64 = 20;

fn default_true() -> bool {
    true
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ScheduleItem {
    pub id: String,
    pub mode: String,
    pub time: String,
    pub weekdays: Vec<i32>,
    pub city: String,
    pub task_type: String,
    #[serde(default)]
    pub eff_city: String,
    #[serde(default = "default_true")]
    pub enabled: bool,
    #[serde(default)]
    pub refresh: bool,
}

fn parse_hhmm(text: &str) -> (u32, u32) {
    let parts: Vec<&str> = text.trim().split(':').collect();
    if parts.len() >= 2 {
        if let (Ok(h), Ok(m)) = (parts[0].parse::<u32>(), parts[1].parse::<u32>()) {
            if h < 24 && m < 60 {
                return (h, m);
            }
        }
    }
    (9, 0)
}

fn parse_days_str(text: &str) -> Vec<i32> {
    let mut set = BTreeSet::new();
    for p in text.split(',') {
        if let Ok(n) = p.trim().parse::<i32>() {
            if (1..=7).contains(&n) {
                set.insert(n);
            }
        }
    }
    if set.is_empty() {
        (1..=7).collect()
    } else {
        set.into_iter().collect()
    }
}

pub fn normalize_item(raw: &Value, cfg: Option<&RadarConfig>) -> ScheduleItem {
    let time_raw = raw.get("time").and_then(|v| v.as_str()).unwrap_or("09:00");
    let (h, m) = parse_hhmm(time_raw);
    let mut mode = raw
        .get("mode")
        .and_then(|v| v.as_str())
        .unwrap_or("daily")
        .trim()
        .to_lowercase();
    if mode != "daily" && mode != "weekly" {
        mode = "daily".to_string();
    }

    let mut days: Vec<i32> = if mode == "daily" {
        (1..=7).collect()
    } else if let Some(arr) = raw.get("weekdays").and_then(|v| v.as_array()) {
        let mut set = BTreeSet::new();
        for x in arr {
            if let Some(n) = x.as_i64().or_else(|| x.as_str().and_then(|s| s.parse().ok())) {
                if (1..=7).contains(&n) {
                    set.insert(n as i32);
                }
            }
        }
        if set.is_empty() {
            (1..=7).collect()
        } else {
            set.into_iter().collect()
        }
    } else {
        parse_days_str(raw.get("weekdays").and_then(|v| v.as_str()).unwrap_or(""))
    };
    if mode == "daily" {
        days = (1..=7).collect();
    }

    let city = raw
        .get("city")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    let mut task_type = raw
        .get("task_type")
        .and_then(|v| v.as_str())
        .unwrap_or("run")
        .trim()
        .to_lowercase();
    if task_type != "run" && task_type != "digest" {
        task_type = "run".to_string();
    }
    let id = raw
        .get("id")
        .and_then(|v| v.as_str())
        .map(|s| s.to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| uuid::Uuid::new_v4().simple().to_string()[..8].to_string());

    let default_city = cfg
        .map(|c| {
            let v = c.get("radar", "city");
            if v.is_empty() { "北京" } else { v }
        })
        .unwrap_or("北京");
    let eff_city = if city.is_empty() {
        default_city.to_string()
    } else {
        city.clone()
    };

    let enabled = raw.get("enabled").and_then(|v| v.as_bool()).unwrap_or(true);
    let refresh = raw.get("refresh").and_then(|v| v.as_bool()).unwrap_or(false);

    ScheduleItem {
        id,
        mode,
        time: format!("{h:02}:{m:02}"),
        weekdays: days,
        city,
        task_type,
        eff_city,
        enabled,
        refresh,
    }
}

fn schedules_file() -> std::path::PathBuf {
    abspath("data/schedules.json")
}

fn state_file() -> std::path::PathBuf {
    abspath("data/schedule_last.json")
}

fn save_json(path: &Path, val: &Value) -> Result<(), String> {
    if let Some(p) = path.parent() {
        let _ = std::fs::create_dir_all(p);
    }
    let tmp = path.with_extension("json.tmp");
    let text = serde_json::to_string_pretty(val).map_err(|e| e.to_string())?;
    std::fs::write(&tmp, text).map_err(|e| e.to_string())?;
    std::fs::rename(&tmp, path).map_err(|e| e.to_string())?;
    Ok(())
}

pub fn load_schedules(cfg: &RadarConfig) -> Vec<ScheduleItem> {
    let path = schedules_file();
    let raw_arr: Vec<Value> = match std::fs::read_to_string(&path) {
        Ok(text) => serde_json::from_str::<Vec<Value>>(&text).unwrap_or_default(),
        Err(_) => {
            let mut migrated = Vec::new();
            if cfg.as_bool("schedule", "enabled", false) {
                migrated.push(serde_json::json!({
                    "mode": cfg.get("schedule", "mode"),
                    "time": cfg.get("schedule", "time"),
                    "weekdays": cfg.get("schedule", "weekdays"),
                    "city": cfg.get("schedule", "city"),
                }));
            }
            let _ = save_json(&path, &Value::Array(migrated.clone()));
            migrated
        }
    };
    raw_arr
        .into_iter()
        .filter(|v| v.is_object())
        .map(|v| normalize_item(&v, Some(cfg)))
        .collect()
}

pub fn save_schedules(items: &[ScheduleItem], cfg: &RadarConfig) -> Result<Vec<ScheduleItem>, String> {
    let mut cleaned = Vec::new();
    let mut stored_json = Vec::new();
    for item in items {
        let v = serde_json::to_value(item).unwrap_or(Value::Null);
        let norm = normalize_item(&v, Some(cfg));
        stored_json.push(serde_json::json!({
            "id": norm.id,
            "mode": norm.mode,
            "time": norm.time,
            "weekdays": norm.weekdays,
            "city": norm.city,
            "task_type": norm.task_type,
            "enabled": norm.enabled,
            "refresh": norm.refresh,
        }));
        cleaned.push(norm);
    }
    save_json(&schedules_file(), &Value::Array(stored_json))?;
    Ok(cleaned)
}

pub fn next_run(item: &ScheduleItem) -> Option<NaiveDateTime> {
    let now = Local::now().naive_local();
    let (h, m) = parse_hhmm(&item.time);
    let t = NaiveTime::from_hms_opt(h, m, 0)?;
    for i in 0..=8 {
        let day = now.date() + Duration::days(i);
        let wd = day.weekday().number_from_monday() as i32;
        if item.mode == "weekly" && !item.weekdays.contains(&wd) {
            continue;
        }
        let cand = NaiveDateTime::new(day, t);
        if cand > now {
            return Some(cand);
        }
    }
    None
}

fn matches_now(item: &ScheduleItem, now: NaiveDateTime) -> bool {
    let (h, m) = parse_hhmm(&item.time);
    if now.time().hour() != h || now.time().minute() != m {
        return false;
    }
    let wd = now.date().weekday().number_from_monday() as i32;
    if item.mode == "weekly" && !item.weekdays.contains(&wd) {
        return false;
    }
    true
}

struct ScheduledJob {
    city: String,
    task_type: String,
    refresh: bool,
}

pub fn spawn_scheduler(state: AppState) {
    let (job_tx, mut job_rx) = tokio::sync::mpsc::channel::<ScheduledJob>(32);
    let worker_state = state.clone();
    tokio::spawn(async move {
        while let Some(job) = job_rx.recv().await {
            if job.task_type == "digest" {
                execute_digest_async(worker_state.clone(), Some(job.city), false, job.refresh).await;
            } else {
                execute_run_async(worker_state.clone(), Some(job.city), false, false, None).await;
            }
        }
    });

    tokio::spawn(async move {
        let mut last: HashMap<String, String> = std::fs::read_to_string(state_file())
            .ok()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default();

        loop {
            let cfg = state.get_cfg(None);
            let items = load_schedules(&cfg);
            let now = Local::now().naive_local();
            let stamp = now.format("%Y-%m-%d %H:%M").to_string();

            for item in items {
                if !item.enabled || !matches_now(&item, now) {
                    continue;
                }
                if last.get(&item.id).map(|s| s.as_str()) == Some(stamp.as_str()) {
                    continue;
                }

                let freq_desc = if item.mode == "weekly" {
                    format!(
                        "每周{}",
                        item.weekdays
                            .iter()
                            .map(|d| d.to_string())
                            .collect::<Vec<_>>()
                            .join(",")
                    )
                } else {
                    "每天".to_string()
                };
                let type_desc = if item.task_type == "digest" {
                    if item.refresh { "周末精选·先刷新" } else { "周末精选" }
                } else {
                    "日常采集"
                };

                let job = ScheduledJob {
                    city: item.eff_city.clone(),
                    task_type: item.task_type.clone(),
                    refresh: item.refresh,
                };
                if let Err(e) = job_tx.try_send(job) {
                    state.logger.log(&format!(
                        "[定时] {stamp} 触发（{}）入队失败: {e}",
                        item.eff_city
                    ));
                    continue;
                }

                last.insert(item.id.clone(), stamp.clone());
                if let Ok(v) = serde_json::to_value(&last) {
                    if let Err(e) = save_json(&state_file(), &v) {
                        state.logger.log(&format!("[定时] 写入状态失败: {e}"));
                    }
                }
                state.logger.log(&format!(
                    "[定时] {stamp} 已入队：城市 {}，{freq_desc} {}（{type_desc}）",
                    item.eff_city, item.time
                ));
            }
            tokio::time::sleep(StdDuration::from_secs(TICK_SECONDS)).await;
        }
    });
}
