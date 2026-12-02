//! 实时日志广播器与环形缓冲区 —— 支撑控制台终端与 Web SSE 流式输出。

use std::collections::VecDeque;
use std::sync::Mutex;
use tokio::sync::broadcast;

pub struct EventBusLogger {
    history: Mutex<VecDeque<String>>,
    maxlen: usize,
    tx: broadcast::Sender<String>,
}

impl EventBusLogger {
    pub fn new(maxlen: usize) -> Self {
        let (tx, _) = broadcast::channel(512);
        Self {
            history: Mutex::new(VecDeque::with_capacity(maxlen)),
            maxlen,
            tx,
        }
    }

    pub fn log(&self, msg: &str) {
        let ts = chrono::Local::now().format("%Y-%m-%d %H:%M:%S");
        let formatted = format!("[{ts}] {msg}");
        println!("{formatted}");
        if let Ok(mut h) = self.history.lock() {
            if h.len() >= self.maxlen {
                h.pop_front();
            }
            h.push_back(formatted.clone());
        }
        let _ = self.tx.send(formatted);
    }

    pub fn subscribe(&self) -> (Vec<String>, broadcast::Receiver<String>) {
        let hist = self
            .history
            .lock()
            .map(|h| h.iter().cloned().collect())
            .unwrap_or_default();
        (hist, self.tx.subscribe())
    }

    pub fn clear_history(&self) {
        if let Ok(mut h) = self.history.lock() {
            h.clear();
        }
    }
}
