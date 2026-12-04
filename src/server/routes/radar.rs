//! 雷达任务执行、逐源健康探测、离线单测、定时任务与 SSE 实时日志。

use axum::extract::{Path, State};
use axum::http::{HeaderMap, StatusCode};
use axum::response::sse::{Event as SseEvent, KeepAlive, Sse};
use axum::response::{IntoResponse, Response};
use axum::Json;
use futures::stream::Stream;
use regex::Regex;
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::BTreeSet;
use std::convert::Infallible;
use std::sync::OnceLock;
use std::time::Duration;
use tokio::sync::broadcast;

use crate::pipeline::{
    build_runtime, do_plan, do_run, do_weekend_digest, window_of, EXIT_OK, EXIT_STOPPED,
};
use crate::selftest::run_self_test;
use crate::server::auth::require_write;
use crate::server::routes::api_err;
use crate::server::scheduler::{load_schedules, next_run, save_schedules, ScheduleItem};
use crate::server::state::AppState;
use crate::tools::probe::run_probe;

#[derive(Deserialize)]
pub struct RunTaskRequest {
    pub city: Option<String>,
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

pub async fn get_status(State(st): State<AppState>) -> Response {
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
        "effective_city": item.eff_city,
        "task_type": item.task_type,
        "enabled": item.enabled,
        "refresh": item.refresh,
        "next_run": nxt,
    })
}

pub async fn get_schedules(State(st): State<AppState>) -> Response {
    let cfg = st.get_cfg(None);
    let items: Vec<Value> = load_schedules(&cfg).iter().map(schedule_out).collect();
    Json(json!({ "items": items })).into_response()
}

pub async fn upsert_schedule(
    State(st): State<AppState>,
    headers: HeaderMap,
    Json(req): Json<ScheduleRequest>,
) -> Response {
    if let Err((code, msg)) = require_write(&headers) {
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

    let city = req.city.unwrap_or_default().trim().to_string();
    if city.chars().count() > 20 {
        return api_err(StatusCode::BAD_REQUEST, "城市名过长");
    }
    let task_type = req.task_type.trim().to_lowercase();
    if task_type != "run" && task_type != "digest" {
        return api_err(StatusCode::BAD_REQUEST, "task_type 仅支持 run / digest");
    }

    let cfg = st.get_cfg(None);
    let eff_city = if city.is_empty() {
        let dc = cfg.get("radar", "city");
        if dc.is_empty() { "北京".to_string() } else { dc.to_string() }
    } else {
        city.clone()
    };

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
            item.eff_city = eff_city.clone();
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
    if let Err((code, msg)) = require_write(&headers) {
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

pub async fn stream_logs(
    State(st): State<AppState>,
) -> Sse<impl Stream<Item = Result<SseEvent, Infallible>>> {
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
    Sse::new(body_stream).keep_alive(
        KeepAlive::new()
            .interval(Duration::from_secs(15))
            .text("ping"),
    )
}

pub async fn clear_logs(State(st): State<AppState>, headers: HeaderMap) -> Response {
    if let Err((code, msg)) = require_write(&headers) {
        return api_err(code, msg);
    }
    st.logger.clear_history();
    Json(json!({ "ok": true })).into_response()
}

pub async fn execute_run_async(
    st: AppState,
    city: Option<String>,
    dry_run: bool,
    force_push: bool,
    channel: Option<String>,
) {
    let _guard = st.task_lock.lock().await;
    st.update_task_status(true, Some("run"), city.as_deref(), None);
    let mut cfg = st.get_cfg(city.as_deref());
    if let Some(ch) = channel.filter(|s| !s.is_empty()) {
        cfg.set("push", "channel", ch);
    }
    let log = st.log_fn();
    let code = do_run(&cfg, dry_run, force_push, &log, Some(&st.stop_flag)).await;
    let res = json!({
        "exit_code": code,
        "success": code == EXIT_OK,
        "stopped": code == EXIT_STOPPED,
    });
    st.update_task_status(false, None, None, Some(res));
}

pub async fn execute_digest_async(
    st: AppState,
    city: Option<String>,
    dry_run: bool,
    refresh: bool,
) {
    let _guard = st.task_lock.lock().await;
    st.update_task_status(true, Some("digest"), city.as_deref(), None);
    let cfg = st.get_cfg(city.as_deref());
    let log = st.log_fn();
    let code = do_weekend_digest(&cfg, dry_run, refresh, &log, Some(&st.stop_flag)).await;
    let res = json!({
        "exit_code": code,
        "success": code == EXIT_OK,
        "stopped": code == EXIT_STOPPED,
    });
    st.update_task_status(false, None, None, Some(res));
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
    if let Err((code, msg)) = require_write(&headers) {
        return api_err(code, msg);
    }
    let running = st.task_status.read().map(|r| r.running).unwrap_or(false);
    if st.task_lock.try_lock().is_err() || running {
        return api_err(StatusCode::CONFLICT, "已有正在运行的任务，请等待其完成");
    }
    st.clear_stop();
    let st_bg = st.clone();
    let city_out = req.city.clone();
    tokio::spawn(async move {
        execute_run_async(st_bg, req.city, req.dry_run, req.force_push, req.channel).await;
    });
    Json(json!({
        "message": "任务已触发",
        "city": city_out,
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
    if let Err((code, msg)) = require_write(&headers) {
        return api_err(code, msg);
    }
    let running = st.task_status.read().map(|r| r.running).unwrap_or(false);
    if st.task_lock.try_lock().is_err() || running {
        return api_err(StatusCode::CONFLICT, "已有正在运行的任务，请等待其完成");
    }
    st.clear_stop();
    let st_bg = st.clone();
    let city_out = req.city.clone();
    tokio::spawn(async move {
        execute_digest_async(st_bg, req.city, req.dry_run, req.refresh).await;
    });
    Json(json!({
        "message": "本周末精选任务已触发",
        "city": city_out,
        "dry_run": req.dry_run,
        "refresh": req.refresh,
    }))
    .into_response()
}

pub async fn stop_run(State(st): State<AppState>, headers: HeaderMap) -> Response {
    if let Err((code, msg)) = require_write(&headers) {
        return api_err(code, msg);
    }
    let (running, tt) = {
        let r = st.task_status.read().unwrap();
        (r.running, r.task_type.clone())
    };
    if !running || tt.as_deref() != Some("run") {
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
    if let Err((code, msg)) = require_write(&headers) {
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
    if let Err((code, msg)) = require_write(&headers) {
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
    if let Err((code, msg)) = require_write(&headers) {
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
