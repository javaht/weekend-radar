//! 雷达任务执行、逐源健康探测、离线单测、定时任务与 SSE 实时日志。

use axum::extract::{Path, State};
use axum::http::{HeaderMap, StatusCode};
use axum::response::sse::{Event as SseEvent, KeepAlive, Sse};
use axum::response::{IntoResponse, Response};
use axum::Json;
use regex::Regex;
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::BTreeSet;
use std::convert::Infallible;
use std::sync::{Arc, Mutex as StdMutex, OnceLock};
use std::time::Duration;
use tokio::sync::{broadcast, Semaphore};
use tokio::task::JoinSet;

use crate::core::config::{
    city_concurrency, format_cities_label, normalize_city_name, resolve_city_list,
};
use crate::core::fetch::LogFn;
use crate::pipeline::{
    build_runtime, do_plan, do_run_unlocked, do_weekend_digest_unlocked, window_of,
    ProcessLockGuard, EXIT_FAIL, EXIT_OK, EXIT_STOPPED,
};
use crate::selftest::run_self_test;
use crate::server::auth::{require_admin, require_admin_write};
use crate::server::routes::api_err;
use crate::server::scheduler::{load_schedules, next_run, save_schedules, ScheduleItem};
use crate::server::state::AppState;
use crate::tools::probe::run_probe;

#[derive(Deserialize)]
pub struct RunTaskRequest {
    pub city: Option<String>,
    #[serde(default)]
    pub cities: Vec<String>,
    #[serde(default)]
    pub push_cities: Option<Vec<String>>,
    #[serde(default)]
    pub concurrency: Option<usize>,
    #[serde(default)]
    pub dry_run: bool,
    #[serde(default)]
    pub force_push: bool,
    pub channel: Option<String>,
}

#[derive(Deserialize)]
pub struct DigestTaskRequest {
    pub city: Option<String>,
    #[serde(default)]
    pub cities: Vec<String>,
    #[serde(default)]
    pub concurrency: Option<usize>,
    #[serde(default)]
    pub dry_run: bool,
    #[serde(default)]
    pub refresh: bool,
}

#[derive(Deserialize)]
pub struct CityReq {
    pub city: Option<String>,
}

#[derive(Deserialize)]
pub struct ScheduleRequest {
    pub id: Option<String>,
    #[serde(default = "default_mode")]
    pub mode: String,
    #[serde(default = "default_time")]
    pub time: String,
    #[serde(default)]
    pub weekdays: Vec<i32>,
    pub city: Option<String>,
    #[serde(default)]
    pub cities: Vec<String>,
    #[serde(default)]
    pub push_cities: Vec<String>,
    #[serde(default)]
    pub dry_run: Option<bool>,
    #[serde(default = "default_task_type")]
    pub task_type: String,
    pub enabled: Option<bool>,
    pub refresh: Option<bool>,
}

fn default_mode() -> String { "daily".into() }
fn default_time() -> String { "09:00".into() }
fn default_task_type() -> String { "run".into() }

fn hhmm_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^\d{1,2}:\d{2}$").unwrap())
}

pub async fn get_status(State(st): State<AppState>, headers: HeaderMap) -> Response {
    if let Err((code, msg)) = require_admin(&st, &headers) {
        return api_err(code, msg);
    }
    Json(st.status_snapshot()).into_response()
}

fn schedule_out(item: &ScheduleItem) -> Value {
    let nxt = if item.enabled {
        next_run(item).map(|dt| dt.format("%Y-%m-%dT%H:%M").to_string())
    } else {
        None
    };
    json!({
        "id": item.id,
        "mode": item.mode,
        "time": item.time,
        "weekdays": item.weekdays,
        "city": item.city,
        "cities": item.cities,
        "effective_city": item.eff_city,
        "push_cities": item.push_cities,
        "dry_run": item.dry_run,
        "task_type": item.task_type,
        "enabled": item.enabled,
        "refresh": item.refresh,
        "next_run": nxt,
    })
}

fn resolve_req_cities(st: &AppState, city: Option<&str>, cities: &[String]) -> Vec<String> {
    let base = st.get_cfg(None);
    let dc = base.get("radar", "city");
    let fallback = if dc.trim().is_empty() { "北京" } else { dc.trim() };
    if !cities.is_empty() {
        resolve_city_list(cities, fallback)
    } else if let Some(c) = city.map(str::trim).filter(|s| !s.is_empty()) {
        resolve_city_list(&[c.to_string()], fallback)
    } else {
        vec![normalize_city_name(fallback)]
    }
}

pub async fn get_schedules(State(st): State<AppState>, headers: HeaderMap) -> Response {
    if let Err((code, msg)) = require_admin(&st, &headers) {
        return api_err(code, msg);
    }
    let cfg = st.get_cfg(None);
    let items: Vec<Value> = load_schedules(&cfg).iter().map(schedule_out).collect();
    Json(json!({ "items": items })).into_response()
}

pub async fn upsert_schedule(
    State(st): State<AppState>,
    headers: HeaderMap,
    Json(req): Json<ScheduleRequest>,
) -> Response {
    if let Err((code, msg)) = require_admin_write(&st, &headers) {
        return api_err(code, msg);
    }
    let raw_t = req.time.trim();
    if !hhmm_re().is_match(raw_t) {
        return api_err(StatusCode::BAD_REQUEST, "time 需为 HH:MM");
    }
    let parts: Vec<&str> = raw_t.split(':').collect();
    let (Ok(hh), Ok(mm)) = (parts[0].parse::<u32>(), parts[1].parse::<u32>()) else {
        return api_err(StatusCode::BAD_REQUEST, "time 需为 HH:MM");
    };
    if hh >= 24 || mm >= 60 {
        return api_err(StatusCode::BAD_REQUEST, "time 超出范围");
    }

    let mode = req.mode.trim().to_lowercase();
    if mode != "daily" && mode != "weekly" {
        return api_err(StatusCode::BAD_REQUEST, "mode 仅支持 daily / weekly");
    }

    let mut days: Vec<i32> = if mode == "daily" {
        (1..=7).collect()
    } else {
        let set: BTreeSet<i32> = req
            .weekdays
            .into_iter()
            .filter(|d| (1..=7).contains(d))
            .collect();
        if set.is_empty() {
            return api_err(StatusCode::BAD_REQUEST, "weekly 模式至少要选一个星期");
        }
        set.into_iter().collect()
    };
    if mode == "daily" {
        days = (1..=7).collect();
    }

    let cfg = st.get_cfg(None);
    let dc = cfg.get("radar", "city");
    let fallback = if dc.trim().is_empty() { "北京" } else { dc.trim() };
    let target_cities = if !req.cities.is_empty() {
        resolve_city_list(&req.cities, fallback)
    } else if let Some(c) = req.city.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        resolve_city_list(&[c.to_string()], fallback)
    } else {
        vec![normalize_city_name(fallback)]
    };
    if target_cities.iter().any(|c| c.chars().count() > 20) {
        return api_err(StatusCode::BAD_REQUEST, "城市名过长");
    }
    let task_type = req.task_type.trim().to_lowercase();
    if task_type != "run" && task_type != "digest" {
        return api_err(StatusCode::BAD_REQUEST, "task_type 仅支持 run / digest");
    }

    let eff_city = format_cities_label(&target_cities);
    let city = if target_cities.len() == 1 {
        target_cities[0].clone()
    } else {
        target_cities.join(",")
    };
    let push_cities: Vec<String> = if req.push_cities.is_empty() {
        Vec::new()
    } else {
        let mut out = Vec::new();
        for item in resolve_city_list(&req.push_cities, "") {
            if !item.is_empty() && !out.contains(&item) {
                out.push(item);
            }
        }
        out
    };
    let dry_run = req.dry_run.unwrap_or(false) && task_type == "run";

    let mut items = load_schedules(&cfg);
    let formatted_time = format!("{hh:02}:{mm:02}");
    let enabled = req.enabled.unwrap_or(true);
    let refresh = req.refresh.unwrap_or(false) && task_type == "digest";
    let mut updated = false;
    for item in &mut items {
        let hit_id = req.id.as_deref().is_some_and(|id| !id.is_empty() && item.id == id);
        let hit_key = req.id.as_deref().is_none_or(|id| id.is_empty())
            && item.eff_city == eff_city
            && item.task_type == task_type;
        if hit_id || hit_key {
            item.mode = mode.clone();
            item.time = formatted_time.clone();
            item.weekdays = days.clone();
            item.city = city.clone();
            item.cities = target_cities.clone();
            item.eff_city = eff_city.clone();
            item.push_cities = push_cities.clone();
            item.dry_run = dry_run;
            item.task_type = task_type.clone();
            item.enabled = enabled;
            item.refresh = refresh;
            updated = true;
            break;
        }
    }
    if !updated {
        items.push(ScheduleItem {
            id: uuid::Uuid::new_v4().simple().to_string()[..8].to_string(),
            mode: mode.clone(),
            time: formatted_time.clone(),
            weekdays: days,
            city,
            cities: target_cities,
            push_cities,
            dry_run,
            task_type: task_type.clone(),
            eff_city: eff_city.clone(),
            enabled,
            refresh,
        });
    }

    let saved = match save_schedules(&items, &cfg) {
        Ok(s) => s,
        Err(e) => return api_err(StatusCode::INTERNAL_SERVER_ERROR, format!("保存失败: {e}")),
    };
    st.logger.log(&format!(
        "[定时] 已{}定时任务：城市 {eff_city} · {} {formatted_time}（{}）",
        if updated { "更新" } else { "新增" },
        if mode == "daily" { "每天" } else { "每周" },
        if task_type == "digest" { "周末精选" } else { "日常采集" }
    ));
    let out: Vec<Value> = saved.iter().map(schedule_out).collect();
    Json(json!({ "items": out })).into_response()
}

pub async fn delete_schedule(
    State(st): State<AppState>,
    headers: HeaderMap,
    Path(sid): Path<String>,
) -> Response {
    if let Err((code, msg)) = require_admin_write(&st, &headers) {
        return api_err(code, msg);
    }
    let cfg = st.get_cfg(None);
    let items = load_schedules(&cfg);
    let remain: Vec<ScheduleItem> = items.iter().filter(|x| x.id != sid).cloned().collect();
    if remain.len() == items.len() {
        return api_err(StatusCode::NOT_FOUND, "定时任务不存在");
    }
    let saved = match save_schedules(&remain, &cfg) {
        Ok(s) => s,
        Err(e) => return api_err(StatusCode::INTERNAL_SERVER_ERROR, format!("删除失败: {e}")),
    };
    st.logger.log(&format!("[定时] 已删除定时任务 {sid}"));
    let out: Vec<Value> = saved.iter().map(schedule_out).collect();
    Json(json!({ "items": out })).into_response()
}

pub async fn stream_logs(State(st): State<AppState>, headers: HeaderMap) -> Response {
    if let Err((code, msg)) = require_admin(&st, &headers) {
        return api_err(code, msg);
    }
    let (hist, mut rx) = st.logger.subscribe();
    let (tx, mpsc_rx) = tokio::sync::mpsc::channel::<Result<SseEvent, Infallible>>(256);
    tokio::spawn(async move {
        for line in hist {
            if tx.send(Ok(SseEvent::default().data(line))).await.is_err() {
                return;
            }
        }
        loop {
            match rx.recv().await {
                Ok(line) => {
                    if tx.send(Ok(SseEvent::default().data(line))).await.is_err() {
                        break;
                    }
                }
                Err(broadcast::error::RecvError::Lagged(_)) => continue,
                Err(broadcast::error::RecvError::Closed) => break,
            }
        }
    });

    let body_stream = tokio_stream::wrappers::ReceiverStream::new(mpsc_rx);
    Sse::new(body_stream)
        .keep_alive(
            KeepAlive::new()
                .interval(Duration::from_secs(15))
                .text("ping"),
        )
        .into_response()
}

pub async fn clear_logs(State(st): State<AppState>, headers: HeaderMap) -> Response {
    if let Err((code, msg)) = require_admin_write(&st, &headers) {
        return api_err(code, msg);
    }
    st.logger.clear_history();
    Json(json!({ "ok": true })).into_response()
}

#[derive(Default)]
struct BatchProgress {
    active: Vec<String>,
    done: usize,
    ok: usize,
    fail: usize,
    stopped: bool,
    last_code: i32,
}

impl BatchProgress {
    fn label(&self, total: usize) -> String {
        if total <= 1 {
            return self.active.first().cloned().unwrap_or_default();
        }
        let running_str = if self.active.is_empty() {
            "收尾中".to_string()
        } else if self.active.len() <= 3 {
            self.active.join("、")
        } else {
            format!("{} 等{}城", self.active[..2].join("、"), self.active.len())
        };
        format!("{running_str} ({}/{total})", self.done)
    }
}

fn city_prefixed_log(base: &LogFn, city: &str, multi: bool) -> LogFn {
    if !multi {
        return base.clone();
    }
    let b = base.clone();
    let tag = format!("[{city}] ");
    Arc::new(move |msg: &str| {
        b(&format!("{tag}{msg}"));
    })
}

pub async fn execute_run_batch_async(
    st: AppState,
    cities: Vec<String>,
    push_cities: Option<Vec<String>>,
    dry_run: bool,
    force_push: bool,
    channel: Option<String>,
    concurrency: Option<usize>,
) {
    let _guard = st.task_lock.lock().await;
    st.clear_stop();
    let total = cities.len();
    let log = st.log_fn();
    let _proc_lock = match ProcessLockGuard::acquire_default() {
        Ok(g) => g,
        Err(msg) => {
            log(&format!("[!] {msg}"));
            let res = json!({
                "exit_code": EXIT_FAIL,
                "success": false,
                "stopped": false,
                "cities_total": total,
                "cities_ok": 0,
                "cities_failed": total,
                "cities": cities,
            });
            st.update_task_status(false, None, None, Some(res));
            return;
        }
    };

    let base_cfg = st.get_cfg(None);
    let max_conc = concurrency
        .unwrap_or_else(|| city_concurrency(&base_cfg))
        .clamp(1, 6)
        .min(total.max(1));
    if total > 1 {
        log(&format!(
            "========== 开始并发采集 {total} 座城市（并发上限 {max_conc}，按域名限频 + LLM 并发保护） =========="
        ));
    }

    let push_allow: Option<Vec<String>> = push_cities.map(|list| {
        list.into_iter()
            .map(|s| normalize_city_name(&s))
            .filter(|s| !s.is_empty())
            .collect()
    });
    let progress = Arc::new(StdMutex::new(BatchProgress {
        last_code: EXIT_OK,
        ..Default::default()
    }));
    let sem = Arc::new(Semaphore::new(max_conc));
    let mut set = JoinSet::new();

    for (idx, city_name) in cities.iter().enumerate() {
        let sem_c = sem.clone();
        let st_c = st.clone();
        let prog_c = progress.clone();
        let log_c = log.clone();
        let city_owned = city_name.clone();
        let allow_c = push_allow.clone();
        let channel_c = channel.clone();
        let stagger_ms = ((idx % max_conc) as u64) * 350;

        set.spawn(async move {
            let Ok(_permit) = sem_c.acquire_owned().await else {
                return;
            };
            if st_c.stop_requested() {
                let mut p = prog_c.lock().unwrap_or_else(|e| e.into_inner());
                p.stopped = true;
                return;
            }
            if total > 1 && stagger_ms > 0 {
                tokio::time::sleep(Duration::from_millis(stagger_ms)).await;
                if st_c.stop_requested() {
                    let mut p = prog_c.lock().unwrap_or_else(|e| e.into_inner());
                    p.stopped = true;
                    return;
                }
            }

            {
                let mut p = prog_c.lock().unwrap_or_else(|e| e.into_inner());
                p.active.push(city_owned.clone());
                let lbl = p.label(total);
                drop(p);
                st_c.update_task_status(true, Some("run"), Some(&lbl), None);
            }

            let clog = city_prefixed_log(&log_c, &city_owned, total > 1);
            if total > 1 {
                clog(&format!("开始采集（{}/{total}）", idx + 1));
            }
            let mut cfg = st_c.get_cfg(Some(&city_owned));
            if let Some(ch) = channel_c.as_deref().filter(|s| !s.is_empty()) {
                cfg.set("push", "channel", ch);
            }
            let mut city_dry_run = dry_run;
            if !city_dry_run {
                if let Some(ref allow) = allow_c {
                    let norm = normalize_city_name(&city_owned);
                    if allow.iter().any(|c| c == &norm) {
                        cfg.set("push", "push_cities", "");
                    } else {
                        city_dry_run = true;
                        clog("  [i] 按本次推送城市设置，该城市仅采集入库、不推送");
                    }
                }
            }
            let code = do_run_unlocked(&cfg, city_dry_run, force_push, &clog, Some(&st_c.stop_flag)).await;

            {
                let mut p = prog_c.lock().unwrap_or_else(|e| e.into_inner());
                p.active.retain(|x| x != &city_owned);
                p.done += 1;
                if code == EXIT_STOPPED {
                    p.stopped = true;
                    p.last_code = EXIT_STOPPED;
                } else if code == EXIT_OK {
                    p.ok += 1;
                } else {
                    p.fail += 1;
                    p.last_code = code;
                }
                let lbl = p.label(total);
                drop(p);
                st_c.update_task_status(true, Some("run"), Some(&lbl), None);
            }
        });
    }

    while set.join_next().await.is_some() {}

    let (ok_n, fail_n, stopped, last_code) = {
        let p = progress.lock().unwrap_or_else(|e| e.into_inner());
        (p.ok, p.fail, p.stopped, p.last_code)
    };

    if total > 1 {
        log(&format!(
            "========== 批量并发采集结束：成功 {ok_n}/{total}，失败 {fail_n}，并发度 {max_conc}{} ==========",
            if stopped { "（已手动中止）" } else { "" }
        ));
    }

    let final_code = if stopped {
        EXIT_STOPPED
    } else if fail_n == 0 {
        EXIT_OK
    } else {
        last_code
    };
    let res = json!({
        "exit_code": final_code,
        "success": !stopped && fail_n == 0,
        "stopped": stopped,
        "cities_total": total,
        "cities_ok": ok_n,
        "cities_failed": fail_n,
        "concurrency": max_conc,
        "cities": cities,
    });
    st.update_task_status(false, None, None, Some(res));
}

pub async fn execute_run_async(
    st: AppState,
    city: Option<String>,
    dry_run: bool,
    force_push: bool,
    channel: Option<String>,
) {
    let cities = resolve_req_cities(&st, city.as_deref(), &[]);
    execute_run_batch_async(st, cities, None, dry_run, force_push, channel, Some(1)).await;
}

pub async fn execute_digest_batch_async(
    st: AppState,
    cities: Vec<String>,
    dry_run: bool,
    refresh: bool,
    concurrency: Option<usize>,
) {
    let _guard = st.task_lock.lock().await;
    st.clear_stop();
    let total = cities.len();
    let log = st.log_fn();
    let _proc_lock = if refresh {
        match ProcessLockGuard::acquire_default() {
            Ok(g) => Some(g),
            Err(msg) => {
                log(&format!("[!] {msg}"));
                let res = json!({
                    "exit_code": EXIT_FAIL,
                    "success": false,
                    "stopped": false,
                    "cities_total": total,
                    "cities_ok": 0,
                    "cities_failed": total,
                    "cities": cities,
                });
                st.update_task_status(false, None, None, Some(res));
                return;
            }
        }
    } else {
        None
    };

    let base_cfg = st.get_cfg(None);
    let max_conc = concurrency
        .unwrap_or_else(|| city_concurrency(&base_cfg))
        .clamp(1, 6)
        .min(total.max(1));
    if total > 1 {
        log(&format!(
            "========== 开始并发处理 {total} 座城市周末精选（并发上限 {max_conc}） =========="
        ));
    }

    let progress = Arc::new(StdMutex::new(BatchProgress {
        last_code: EXIT_OK,
        ..Default::default()
    }));
    let sem = Arc::new(Semaphore::new(max_conc));
    let mut set = JoinSet::new();

    for (idx, city_name) in cities.iter().enumerate() {
        let sem_c = sem.clone();
        let st_c = st.clone();
        let prog_c = progress.clone();
        let log_c = log.clone();
        let city_owned = city_name.clone();
        let stagger_ms = ((idx % max_conc) as u64) * 350;

        set.spawn(async move {
            let Ok(_permit) = sem_c.acquire_owned().await else {
                return;
            };
            if st_c.stop_requested() {
                let mut p = prog_c.lock().unwrap_or_else(|e| e.into_inner());
                p.stopped = true;
                return;
            }
            if total > 1 && stagger_ms > 0 {
                tokio::time::sleep(Duration::from_millis(stagger_ms)).await;
                if st_c.stop_requested() {
                    let mut p = prog_c.lock().unwrap_or_else(|e| e.into_inner());
                    p.stopped = true;
                    return;
                }
            }

            {
                let mut p = prog_c.lock().unwrap_or_else(|e| e.into_inner());
                p.active.push(city_owned.clone());
                let lbl = p.label(total);
                drop(p);
                st_c.update_task_status(true, Some("digest"), Some(&lbl), None);
            }

            let clog = city_prefixed_log(&log_c, &city_owned, total > 1);
            let mut cfg = st_c.get_cfg(Some(&city_owned));
            // 批量精选由调用方显式指定目标城市列表，不再被全局 push_cities 误拦
            cfg.set("push", "push_cities", "");
            let code = do_weekend_digest_unlocked(&cfg, dry_run, refresh, &clog, Some(&st_c.stop_flag)).await;

            {
                let mut p = prog_c.lock().unwrap_or_else(|e| e.into_inner());
                p.active.retain(|x| x != &city_owned);
                p.done += 1;
                if code == EXIT_STOPPED {
                    p.stopped = true;
                    p.last_code = EXIT_STOPPED;
                } else if code == EXIT_OK {
                    p.ok += 1;
                } else {
                    p.fail += 1;
                    p.last_code = code;
                }
                let lbl = p.label(total);
                drop(p);
                st_c.update_task_status(true, Some("digest"), Some(&lbl), None);
            }
        });
    }

    while set.join_next().await.is_some() {}

    let (ok_n, fail_n, stopped, last_code) = {
        let p = progress.lock().unwrap_or_else(|e| e.into_inner());
        (p.ok, p.fail, p.stopped, p.last_code)
    };

    if total > 1 {
        log(&format!(
            "========== 批量周末精选结束：成功 {ok_n}/{total}，失败 {fail_n}，并发度 {max_conc}{} ==========",
            if stopped { "（已手动中止）" } else { "" }
        ));
    }

    let final_code = if stopped {
        EXIT_STOPPED
    } else if fail_n == 0 {
        EXIT_OK
    } else {
        last_code
    };
    let res = json!({
        "exit_code": final_code,
        "success": !stopped && fail_n == 0,
        "stopped": stopped,
        "cities_total": total,
        "cities_ok": ok_n,
        "cities_failed": fail_n,
        "concurrency": max_conc,
        "cities": cities,
    });
    st.update_task_status(false, None, None, Some(res));
}

pub async fn execute_digest_async(
    st: AppState,
    city: Option<String>,
    dry_run: bool,
    refresh: bool,
) {
    let cities = resolve_req_cities(&st, city.as_deref(), &[]);
    execute_digest_batch_async(st, cities, dry_run, refresh, Some(1)).await;
}

async fn execute_plan_async(st: AppState, city: Option<String>) {
    let _guard = st.task_lock.lock().await;
    st.update_task_status(true, Some("plan"), city.as_deref(), None);
    let cfg = st.get_cfg(city.as_deref());
    let log = st.log_fn();
    let code = do_plan(&cfg, &log).await;
    let res = json!({
        "exit_code": code,
        "success": code == EXIT_OK,
    });
    st.update_task_status(false, None, None, Some(res));
}

pub async fn trigger_run(
    State(st): State<AppState>,
    headers: HeaderMap,
    Json(req): Json<RunTaskRequest>,
) -> Response {
    if let Err((code, msg)) = require_admin_write(&st, &headers) {
        return api_err(code, msg);
    }
    let running = st.task_status.read().map(|r| r.running).unwrap_or(false);
    if st.task_lock.try_lock().is_err() || running {
        return api_err(StatusCode::CONFLICT, "已有正在运行的任务，请等待其完成");
    }
    st.clear_stop();
    let cities = resolve_req_cities(&st, req.city.as_deref(), &req.cities);
    let label = format_cities_label(&cities);
    let cities_out = cities.clone();
    let st_bg = st.clone();
    tokio::spawn(async move {
        execute_run_batch_async(
            st_bg,
            cities,
            req.push_cities,
            req.dry_run,
            req.force_push,
            req.channel,
            req.concurrency,
        )
        .await;
    });
    Json(json!({
        "message": "任务已触发",
        "city": label,
        "cities": cities_out,
        "dry_run": req.dry_run,
        "force_push": req.force_push,
    }))
    .into_response()
}

pub async fn trigger_digest(
    State(st): State<AppState>,
    headers: HeaderMap,
    Json(req): Json<DigestTaskRequest>,
) -> Response {
    if let Err((code, msg)) = require_admin_write(&st, &headers) {
        return api_err(code, msg);
    }
    let running = st.task_status.read().map(|r| r.running).unwrap_or(false);
    if st.task_lock.try_lock().is_err() || running {
        return api_err(StatusCode::CONFLICT, "已有正在运行的任务，请等待其完成");
    }
    st.clear_stop();
    let cities = resolve_req_cities(&st, req.city.as_deref(), &req.cities);
    let label = format_cities_label(&cities);
    let cities_out = cities.clone();
    let st_bg = st.clone();
    tokio::spawn(async move {
        execute_digest_batch_async(st_bg, cities, req.dry_run, req.refresh, req.concurrency).await;
    });
    Json(json!({
        "message": "本周末精选任务已触发",
        "city": label,
        "cities": cities_out,
        "dry_run": req.dry_run,
        "refresh": req.refresh,
    }))
    .into_response()
}

pub async fn stop_run(State(st): State<AppState>, headers: HeaderMap) -> Response {
    if let Err((code, msg)) = require_admin_write(&st, &headers) {
        return api_err(code, msg);
    }
    let (running, tt) = {
        let r = st.task_status.read().unwrap();
        (r.running, r.task_type.clone())
    };
    if !running || !matches!(tt.as_deref(), Some("run") | Some("digest")) {
        return api_err(StatusCode::CONFLICT, "当前没有可停止的运行任务");
    }
    st.request_stop();
    st.logger
        .log("[停止] 已收到停止请求，当前数据源结束后中止（本轮不入库、不推送）");
    Json(json!({ "message": "已请求停止，当前数据源结束后中止" })).into_response()
}

pub async fn trigger_plan(
    State(st): State<AppState>,
    headers: HeaderMap,
    Json(req): Json<CityReq>,
) -> Response {
    if let Err((code, msg)) = require_admin_write(&st, &headers) {
        return api_err(code, msg);
    }
    let running = st.task_status.read().map(|r| r.running).unwrap_or(false);
    if st.task_lock.try_lock().is_err() || running {
        return api_err(StatusCode::CONFLICT, "已有正在运行的任务，请等待其完成");
    }
    let st_bg = st.clone();
    let city_out = req.city.clone();
    tokio::spawn(async move {
        execute_plan_async(st_bg, req.city).await;
    });
    Json(json!({ "message": "Plan 试跑已触发", "city": city_out })).into_response()
}

pub async fn trigger_probe(
    State(st): State<AppState>,
    headers: HeaderMap,
    Json(req): Json<CityReq>,
) -> Response {
    if let Err((code, msg)) = require_admin_write(&st, &headers) {
        return api_err(code, msg);
    }
    let Ok(_guard) = st.task_lock.try_lock() else {
        return api_err(StatusCode::CONFLICT, "已有任务占用锁，请稍候");
    };
    let cfg = st.get_cfg(req.city.as_deref());
    let (today, _, window_end) = window_of(&cfg);
    let city = cfg.get("radar", "city").to_string();
    let log = st.log_fn();
    log(&format!("模式: Web 触发 --probe（逐源健康探测） 城市: {city}"));

    let (fetcher, mut llm, sources) = build_runtime(&cfg, today, window_end, &log, true, None);
    let llm_rows = llm.probe().await;
    let (rows, ok_n, fail_n) = run_probe(&sources, &fetcher, &mut llm, &log).await;

    Json(json!({
        "city": city,
        "ok_count": ok_n,
        "fail_count": fail_n,
        "total": rows.len(),
        "sources": rows,
        "llm_probe": llm_rows
            .into_iter()
            .map(|(p, ok, note)| json!({ "protocol": p, "ok": ok, "note": note }))
            .collect::<Vec<_>>(),
    }))
    .into_response()
}

pub async fn trigger_self_test(State(st): State<AppState>, headers: HeaderMap) -> Response {
    if let Err((code, msg)) = require_admin_write(&st, &headers) {
        return api_err(code, msg);
    }
    let Ok(_guard) = st.task_lock.try_lock() else {
        return api_err(StatusCode::CONFLICT, "已有任务占用锁，请稍候");
    };
    let log = st.log_fn();
    log("模式: Web 触发 --self-test（离线单元断言自测）");
    let code = run_self_test(&log).await;
    Json(json!({ "exit_code": code, "success": code == 0 })).into_response()
}
