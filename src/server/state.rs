//! Web 控制台共享状态、任务互斥锁与协作式停止信号。

use serde::Serialize;
use serde_json::Value;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, RwLock};
use tokio::sync::Mutex;

use crate::core::config::{abspath, apply_env_and_city, load_config, CliOverrides, RadarConfig};
use crate::core::fetch::LogFn;
use crate::core::store::Store;
use crate::server::logger::EventBusLogger;

#[derive(Clone, Debug, Default, Serialize)]
pub struct TaskStatus {
    pub running: bool,
    pub task_type: Option<String>,
    pub city: Option<String>,
    pub started_at: Option<String>,
    pub last_result: Option<Value>,
}

#[derive(Clone)]
pub struct AppState {
    pub task_lock: Arc<Mutex<()>>,
    pub stop_flag: Arc<AtomicBool>,
    pub task_status: Arc<RwLock<TaskStatus>>,
    pub logger: Arc<EventBusLogger>,
}

impl AppState {
    pub fn new() -> Self {
        Self {
            task_lock: Arc::new(Mutex::new(())),
            stop_flag: Arc::new(AtomicBool::new(false)),
            task_status: Arc::new(RwLock::new(TaskStatus::default())),
            logger: Arc::new(EventBusLogger::new(500)),
        }
    }

    pub fn log_fn(&self) -> LogFn {
        let logger = self.logger.clone();
        Arc::new(move |msg: &str| logger.log(msg))
    }

    pub fn request_stop(&self) {
        self.stop_flag.store(true, Ordering::Relaxed);
    }

    pub fn clear_stop(&self) {
        self.stop_flag.store(false, Ordering::Relaxed);
    }

    pub fn stop_requested(&self) -> bool {
        self.stop_flag.load(Ordering::Relaxed)
    }

    pub fn update_task_status(
        &self,
        running: bool,
        task_type: Option<&str>,
        city: Option<&str>,
        result: Option<Value>,
    ) {
        if let Ok(mut w) = self.task_status.write() {
            w.running = running;
            w.task_type = if running {
                task_type.map(String::from)
            } else {
                None
            };
            w.city = if running { city.map(String::from) } else { None };
            if running {
                w.started_at = Some(chrono::Local::now().format("%Y-%m-%d %H:%M:%S").to_string());
            }
            if result.is_some() {
                w.last_result = result;
            }
        }
    }

    pub fn status_snapshot(&self) -> Value {
        let st = self.task_status.read().unwrap().clone();
        let stopping = st.running && self.stop_requested();
        serde_json::json!({
            "running": st.running,
            "task_type": st.task_type,
            "city": st.city,
            "started_at": st.started_at,
            "last_result": st.last_result,
            "stopping": stopping,
        })
    }

    pub fn get_cfg(&self, city_override: Option<&str>) -> RadarConfig {
        let mut cfg = load_config(Some(&abspath("config.ini")));
        if let Some(c) = city_override.filter(|s| !s.trim().is_empty()) {
            let ov = CliOverrides {
                city: Some(c.trim().to_string()),
                ..Default::default()
            };
            apply_env_and_city(&mut cfg, Some(&ov));
        }
        cfg
    }

    pub fn open_store(&self, cfg: Option<&RadarConfig>, default_city: &str) -> rusqlite::Result<Store> {
        let owned;
        let c = match cfg {
            Some(x) => x,
            None => {
                owned = self.get_cfg(None);
                &owned
            }
        };
        let raw_db = c.get("radar", "db");
        let db_path = abspath(if raw_db.is_empty() { "data/radar.sqlite" } else { raw_db });
        let gone_after = c.as_int("radar", "gone_after_misses", 2);
        let stable = c.csv_list("radar", "stable_sources");
        let confirm = c.as_int("radar", "confirm_runs", 2);
        Store::open(&db_path, self.log_fn(), gone_after, &stable, confirm, default_city)
    }
}

impl Default for AppState {
    fn default() -> Self {
        Self::new()
    }
}
