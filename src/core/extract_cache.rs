//! 内容寻址的 LLM 抽取结果缓存。
//!
//! 同一来源页面的正文未变化时，直接复用上一轮模型输出，跳过一次 LLM 调用。
//! 缓存只保存模型返回的原始 items，下游仍统一走 `coerce_event` 与 `filter_events`，
//! 因此事件形状、时间窗口过滤与差分语义都不变。

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashMap;
use std::fs;
use std::path::PathBuf;
use std::sync::{Arc, Mutex, OnceLock, Weak};
use std::time::{SystemTime, UNIX_EPOCH};

const FILE_VERSION: u32 = 1;

#[derive(Clone, Debug, Serialize, Deserialize)]
struct CacheEntry {
    items: Vec<Value>,
    #[serde(default)]
    truncated: bool,
    created_at: i64,
    #[serde(default)]
    last_hit: i64,
    #[serde(default)]
    hits: u64,
}

#[derive(Serialize, Deserialize)]
struct CacheFile {
    version: u32,
    entries: HashMap<String, CacheEntry>,
}

struct CacheInner {
    path: PathBuf,
    max_entries: usize,
    ttl_secs: i64,
    entries: HashMap<String, CacheEntry>,
    loaded: bool,
}

#[derive(Clone)]
pub struct ExtractCache {
    inner: Arc<Mutex<CacheInner>>,
}

fn now_secs() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

fn lock_inner(inner: &Mutex<CacheInner>) -> std::sync::MutexGuard<'_, CacheInner> {
    inner.lock().unwrap_or_else(|e| e.into_inner())
}

impl CacheInner {
    fn load(path: PathBuf, max_entries: usize, ttl_secs: i64) -> Self {
        let mut entries = fs::read_to_string(&path)
            .ok()
            .and_then(|text| serde_json::from_str::<CacheFile>(&text).ok())
            .filter(|file| file.version == FILE_VERSION)
            .map(|file| file.entries)
            .unwrap_or_default();
        let now = now_secs();
        if ttl_secs > 0 {
            entries.retain(|_, e| now - e.created_at <= ttl_secs);
        }
        prune_entries(&mut entries, max_entries);
        Self {
            path,
            max_entries: max_entries.max(1),
            ttl_secs,
            entries,
            loaded: true,
        }
    }

    fn save(&self) -> Result<(), String> {
        if !self.loaded {
            return Ok(());
        }
        let file = CacheFile {
            version: FILE_VERSION,
            entries: self.entries.clone(),
        };
        let data = serde_json::to_vec(&file).map_err(|e| e.to_string())?;
        if let Some(parent) = self.path.parent() {
            fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        let tmp = self.path.with_extension("json.tmp");
        fs::write(&tmp, &data).map_err(|e| e.to_string())?;
        fs::rename(&tmp, &self.path).map_err(|e| e.to_string())
    }
}

fn prune_entries(entries: &mut HashMap<String, CacheEntry>, max_entries: usize) {
    let max_entries = max_entries.max(1);
    if entries.len() <= max_entries {
        return;
    }
    let mut ranked: Vec<(String, i64, i64)> = entries
        .iter()
        .map(|(k, e)| (k.clone(), e.last_hit.max(e.created_at), e.created_at))
        .collect();
    ranked.sort_by(|a, b| a.1.cmp(&b.1).then_with(|| a.2.cmp(&b.2)));
    let excess = entries.len() - max_entries;
    for (key, _, _) in ranked.into_iter().take(excess) {
        entries.remove(&key);
    }
}

fn registry() -> &'static Mutex<HashMap<PathBuf, Weak<Mutex<CacheInner>>>> {
    static REGISTRY: OnceLock<Mutex<HashMap<PathBuf, Weak<Mutex<CacheInner>>>>> = OnceLock::new();
    REGISTRY.get_or_init(|| Mutex::new(HashMap::new()))
}

impl ExtractCache {
    /// 打开（或复用同进程内已打开的）指定路径缓存。
    /// `ttl_secs <= 0` 表示不做时间淘汰，只受 `max_entries` 限制。
    pub fn open(path: impl Into<PathBuf>, max_entries: usize, ttl_secs: i64) -> Self {
        let path = path.into();
        let key = fs::canonicalize(&path).unwrap_or_else(|_| path.clone());
        let mut reg = registry().lock().unwrap_or_else(|e| e.into_inner());
        if let Some(existing) = reg.get(&key).and_then(|w| w.upgrade()) {
            return Self { inner: existing };
        }
        let inner = Arc::new(Mutex::new(CacheInner::load(path, max_entries, ttl_secs)));
        reg.insert(key, Arc::downgrade(&inner));
        Self { inner }
    }

    pub fn get(&self, key: &str) -> Option<(Vec<Value>, bool)> {
        let mut inner = lock_inner(&self.inner);
        let ttl = inner.ttl_secs;
        let now = now_secs();
        let expired = inner
            .entries
            .get(key)
            .is_some_and(|e| ttl > 0 && now - e.created_at > ttl);
        if expired {
            inner.entries.remove(key);
            return None;
        }
        let entry = inner.entries.get_mut(key)?;
        entry.last_hit = now;
        entry.hits += 1;
        Some((entry.items.clone(), entry.truncated))
    }

    pub fn put(&self, key: &str, items: &[Value], truncated: bool) -> Result<(), String> {
        let mut inner = lock_inner(&self.inner);
        let now = now_secs();
        inner.entries.insert(
            key.to_string(),
            CacheEntry {
                items: items.to_vec(),
                truncated,
                created_at: now,
                last_hit: now,
                hits: 0,
            },
        );
        let max_entries = inner.max_entries;
        prune_entries(&mut inner.entries, max_entries);
        inner.save()
    }

    pub fn len(&self) -> usize {
        lock_inner(&self.inner).entries.len()
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    pub fn path(&self) -> PathBuf {
        lock_inner(&self.inner).path.clone()
    }
}

pub fn cache_path_default() -> PathBuf {
    crate::core::config::abspath("data/extract_cache.json")
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn tmp_path(tag: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        std::env::temp_dir().join(format!(
            "wr-extract-cache-{tag}-{}-{nanos}.json",
            std::process::id()
        ))
    }

    #[test]
    fn roundtrip_and_persist() {
        let path = tmp_path("roundtrip");
        let items = vec![json!({"name": "活动A", "start_date": "2026-12-05"})];
        {
            let cache = ExtractCache::open(&path, 8, 3600);
            assert!(cache.get("k1").is_none());
            cache.put("k1", &items, false).unwrap();
            let (got, truncated) = cache.get("k1").expect("hit");
            assert_eq!(got, items);
            assert!(!truncated);
        }
        let cache2 = ExtractCache::open(&path, 8, 3600);
        let (got, _) = cache2.get("k1").expect("persisted hit");
        assert_eq!(got, items);
        let _ = fs::remove_file(&path);
    }

    #[test]
    fn prunes_to_max_entries() {
        let path = tmp_path("prune");
        let cache = ExtractCache::open(&path, 2, 3600);
        cache.put("a", &[json!({"name": "a"})], false).unwrap();
        cache.put("b", &[json!({"name": "b"})], false).unwrap();
        cache.put("c", &[json!({"name": "c"})], false).unwrap();
        assert_eq!(cache.len(), 2);
        let _ = fs::remove_file(&path);
    }

    #[test]
    fn expired_entry_is_dropped() {
        let path = tmp_path("expired");
        let cache = ExtractCache::open(&path, 8, 3600);
        cache.put("k", &[json!({"name": "a"})], false).unwrap();
        {
            let mut inner = lock_inner(&cache.inner);
            inner.ttl_secs = 1;
            if let Some(e) = inner.entries.get_mut("k") {
                e.created_at = now_secs() - 10;
            }
        }
        assert!(cache.get("k").is_none());
        let _ = fs::remove_file(&path);
    }
}
