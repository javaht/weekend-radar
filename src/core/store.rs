//! SQLite 状态库 + 差分引擎 —— 与已有 data/radar.sqlite 100% 表结构兼容。

use chrono::{Duration, Local, NaiveDate};
use rusqlite::{params, Connection, Row};
use serde::Serialize;
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::path::Path;
use std::sync::{Mutex, OnceLock};

use crate::core::config::city_presets_list;
use crate::core::fetch::LogFn;
use crate::core::genre::genre_of_rich;
use crate::core::geo::extract_district;
use crate::core::models::{
    price_anchor, price_tier, tri_from_db, tri_to_db, venue_same_for_city, Event,
};

const SCHEMA: &str = r#"
CREATE TABLE IF NOT EXISTS events(
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  name        TEXT NOT NULL,
  name_norm   TEXT NOT NULL,
  start_date  TEXT,
  end_date    TEXT,
  venue       TEXT,
  price_text  TEXT,
  is_free     INTEGER,
  category    TEXT,
  url         TEXT,
  source      TEXT,
  deadline    TEXT,
  has_goods   INTEGER,
  note        TEXT,
  fingerprint TEXT NOT NULL,
  first_seen  TEXT,
  last_seen   TEXT,
  miss_count  INTEGER DEFAULT 0,
  key_chg_count INTEGER DEFAULT 0,
  pending_fp  TEXT,
  sources     TEXT,
  city        TEXT DEFAULT '',
  district    TEXT DEFAULT '',
  cover_url   TEXT DEFAULT '',
  status      TEXT DEFAULT 'active'
);
CREATE INDEX IF NOT EXISTS ix_events_status ON events(status);

CREATE TABLE IF NOT EXISTS runs(
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  run_date  TEXT,
  city      TEXT DEFAULT '',
  total     INTEGER,
  added     INTEGER,
  changed   INTEGER,
  gone      INTEGER,
  sources_ok INTEGER,
  sources_fail INTEGER,
  detail    TEXT
);

CREATE TABLE IF NOT EXISTS users(
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  email         TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  role          TEXT NOT NULL DEFAULT 'user',
  created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_sessions(
  token_hash TEXT PRIMARY KEY,
  user_id    INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_user_sessions_user ON user_sessions(user_id);
CREATE INDEX IF NOT EXISTS ix_user_sessions_exp ON user_sessions(expires_at);
"#;

const RESCHEDULE_DAYS: i64 = 60;

fn initialized_paths() -> &'static Mutex<HashSet<String>> {
    static SET: OnceLock<Mutex<HashSet<String>>> = OnceLock::new();
    SET.get_or_init(|| Mutex::new(HashSet::new()))
}

fn db_write_lock() -> &'static Mutex<()> {
    static LOCK: OnceLock<Mutex<()>> = OnceLock::new();
    LOCK.get_or_init(|| Mutex::new(()))
}

#[derive(Clone, Debug, Serialize)]
pub struct SourceStat {
    pub name: String,
    pub ok: bool,
    pub count: usize,
    pub err: String,
    #[serde(default)]
    pub note: String,
    #[serde(default)]
    pub used_llm: bool,
}

#[derive(Clone, Debug)]
pub struct DbEventRow {
    pub id: i64,
    pub name: String,
    pub name_norm: String,
    pub start_date: String,
    pub end_date: String,
    pub venue: String,
    pub price_text: String,
    pub is_free: Option<bool>,
    pub category: String,
    pub url: String,
    pub source: String,
    pub sources: String,
    pub deadline: String,
    pub has_goods: Option<bool>,
    pub note: String,
    pub district: String,
    pub cover_url: String,
    pub fingerprint: String,
    pub first_seen: String,
    pub last_seen: String,
    pub miss_count: i64,
    pub key_chg_count: i64,
    pub pending_fp: String,
    pub city: String,
    pub status: String,
}

impl DbEventRow {
    fn from_row(row: &Row) -> rusqlite::Result<Self> {
        let g_str = |col: &str| -> String {
            row.get::<_, Option<String>>(col).ok().flatten().unwrap_or_default()
        };
        let g_i64 = |col: &str| -> i64 {
            row.get::<_, Option<i64>>(col).ok().flatten().unwrap_or(0)
        };
        Ok(Self {
            id: row.get("id")?,
            name: g_str("name"),
            name_norm: g_str("name_norm"),
            start_date: g_str("start_date"),
            end_date: g_str("end_date"),
            venue: g_str("venue"),
            price_text: g_str("price_text"),
            is_free: tri_from_db(row.get::<_, Option<i64>>("is_free").ok().flatten()),
            category: {
                let c = g_str("category");
                if c.is_empty() { "A".into() } else { c }
            },
            url: g_str("url"),
            source: g_str("source"),
            sources: g_str("sources"),
            deadline: g_str("deadline"),
            has_goods: tri_from_db(row.get::<_, Option<i64>>("has_goods").ok().flatten()),
            note: g_str("note"),
            district: g_str("district"),
            cover_url: g_str("cover_url"),
            fingerprint: g_str("fingerprint"),
            first_seen: g_str("first_seen"),
            last_seen: g_str("last_seen"),
            miss_count: g_i64("miss_count"),
            key_chg_count: g_i64("key_chg_count"),
            pending_fp: g_str("pending_fp"),
            city: g_str("city"),
            status: g_str("status"),
        })
    }

    pub fn key(&self) -> (String, String, String) {
        (self.name_norm.clone(), self.start_date.clone(), self.end_date.clone())
    }

    pub fn to_event(&self) -> Event {
        let mut ev = Event {
            name: self.name.clone(),
            start_date: self.start_date.clone(),
            end_date: self.end_date.clone(),
            venue: self.venue.clone(),
            price_text: self.price_text.clone(),
            is_free: self.is_free,
            category: self.category.clone(),
            url: self.url.clone(),
            source: self.source.clone(),
            deadline: self.deadline.clone(),
            has_goods: self.has_goods,
            note: self.note.clone(),
            district: self.district.clone(),
            cover_url: self.cover_url.clone(),
            extra: Default::default(),
        };
        ev.extra.db_id = Some(self.id);
        ev.extra.city = self.city.clone();
        ev.extra.sources_csv = if self.sources.is_empty() {
            self.source.clone()
        } else {
            self.sources.clone()
        };
        ev.extra.sources = ev
            .extra
            .sources_csv
            .split(',')
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect();
        ev.extra.first_seen = self.first_seen.clone();
        ev.extra.last_seen = self.last_seen.clone();
        ev
    }

    pub fn to_json_value(&self) -> Value {
        serde_json::json!({
            "id": self.id,
            "name": self.name,
            "name_norm": self.name_norm,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "venue": self.venue,
            "price_text": self.price_text,
            "is_free": tri_to_db(self.is_free),
            "category": self.category,
            "url": self.url,
            "source": self.source,
            "sources": self.sources,
            "deadline": self.deadline,
            "has_goods": tri_to_db(self.has_goods),
            "note": self.note,
            "district": self.district,
            "cover_url": self.cover_url,
            "fingerprint": self.fingerprint,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "city": self.city,
            "status": self.status,
        })
    }
}

#[derive(Clone, Debug)]
pub struct ChangedItem {
    pub event: Event,
    pub old_venue: String,
    pub old_price: String,
    pub old_start: String,
    pub kind: String,
}

#[derive(Clone, Debug, Default)]
pub struct DiffReport {
    pub new: Vec<Event>,
    pub changed: Vec<ChangedItem>,
    pub pending_urgent: Vec<ChangedItem>,
    pub gone: Vec<DbEventRow>,
    pub unchanged: usize,
}

#[derive(Clone, Debug, Serialize)]
pub struct SourceHealthItem {
    pub name: String,
    pub last_ok: bool,
    pub last_count: usize,
    pub last_err: String,
    pub last_run_date: String,
    pub total_runs: usize,
    pub ok_runs: usize,
    pub zero_streak: usize,
    pub success_rate: f64,
    pub warn_zero: bool,
}

#[derive(Clone, Debug, Serialize)]
pub struct SourceHealthReport {
    pub runs_analyzed: usize,
    pub sources: Vec<SourceHealthItem>,
}

#[derive(Clone, Debug, Serialize)]
pub struct UserRecord {
    pub id: i64,
    pub email: String,
    pub role: String,
    pub created_at: String,
}

#[derive(Debug)]
pub enum CreateUserError {
    EmailExists,
    RegistrationClosed,
    Db(rusqlite::Error),
}

impl From<rusqlite::Error> for CreateUserError {
    fn from(e: rusqlite::Error) -> Self {
        Self::Db(e)
    }
}

pub struct Store {
    pub path: String,
    pub log: LogFn,
    pub default_city: String,
    pub gone_after: i64,
    pub stable_sources: HashSet<String>,
    pub stable_confirm_runs: i64,
    pub confirm_runs: i64,
    pub conn: Connection,
}

impl Store {
    pub fn open(
        path: &Path,
        log: LogFn,
        gone_after: i64,
        stable_sources: &[String],
        confirm_runs: i64,
        default_city: &str,
    ) -> rusqlite::Result<Self> {
        if let Some(parent) = path.parent() {
            if !parent.as_os_str().is_empty() {
                let _ = std::fs::create_dir_all(parent);
            }
        }
        let conn = Connection::open(path)?;
        let _ = conn.busy_timeout(std::time::Duration::from_secs(15));
        let _ = conn.pragma_update(None, "journal_mode", "WAL");
        let _ = conn.pragma_update(None, "synchronous", "NORMAL");
        let _ = conn.pragma_update(None, "foreign_keys", "ON");
        let path_str = path.to_string_lossy().into_owned();
        let def_city = default_city.trim().to_string();
        let conf = confirm_runs.max(1);
        let st = Self {
            path: path_str,
            log,
            default_city: def_city.clone(),
            gone_after: gone_after.max(1),
            stable_sources: stable_sources.iter().cloned().collect(),
            stable_confirm_runs: conf,
            confirm_runs: conf,
            conn,
        };
        st.ensure_schema()?;
        if !def_city.is_empty() {
            let mut blank_rows: Vec<(i64, String, String)> = Vec::new();
            if let Ok(mut stmt) = st
                .conn
                .prepare("SELECT id, name, venue FROM events WHERE city IS NULL OR city=''")
            {
                if let Ok(rows) = stmt.query_map([], |r| {
                    Ok((
                        r.get::<_, i64>(0)?,
                        r.get::<_, Option<String>>(1)?.unwrap_or_default(),
                        r.get::<_, Option<String>>(2)?.unwrap_or_default(),
                    ))
                }) {
                    for x in rows.flatten() {
                        blank_rows.push(x);
                    }
                }
            }
            if !blank_rows.is_empty() {
                let _wlock = db_write_lock().lock().unwrap_or_else(|e| e.into_inner());
                for (eid, ename, evenue) in blank_rows {
                    let mut guessed = def_city.clone();
                    let mut hits = Vec::new();
                    for p in city_presets_list() {
                        if p.name == def_city {
                            continue;
                        }
                        if evenue.contains(&p.name)
                            || ename.contains(&format!("{}·", p.name))
                            || ename.contains(&format!("{}站", p.name))
                        {
                            hits.push(p.name.clone());
                        }
                    }
                    if hits.len() == 1 {
                        guessed = hits.remove(0);
                    }
                    let _ = st.conn.execute(
                        "UPDATE events SET city=? WHERE id=? AND (city IS NULL OR city='')",
                        params![guessed, eid],
                    );
                }
            }
        }
        Ok(st)
    }

    pub fn with_stable_confirm(mut self, n: i64) -> Self {
        self.stable_confirm_runs = n.max(1);
        self
    }

    fn ensure_schema(&self) -> rusqlite::Result<()> {
        let mut init_set = initialized_paths().lock().unwrap();
        if init_set.contains(&self.path) {
            return Ok(());
        }
        self.conn.execute_batch(SCHEMA)?;
        for col in [
            "miss_count INTEGER DEFAULT 0",
            "key_chg_count INTEGER DEFAULT 0",
            "pending_fp TEXT",
            "sources TEXT",
            "district TEXT DEFAULT ''",
            "cover_url TEXT DEFAULT ''",
            "city TEXT DEFAULT ''",
        ] {
            let _ = self.conn.execute(&format!("ALTER TABLE events ADD COLUMN {col}"), []);
        }
        let _ = self.conn.execute("ALTER TABLE runs ADD COLUMN city TEXT DEFAULT ''", []);
        let _ = self.conn.execute("DROP INDEX IF EXISTS ux_events", []);
        let _ = self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_events ON events(name_norm, IFNULL(start_date,''), IFNULL(end_date,''), IFNULL(city,''))",
            [],
        );
        let _ = self.conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_events_city ON events(city)",
            [],
        );
        let _ = self.conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_runs_city ON runs(city)",
            [],
        );
        init_set.insert(self.path.clone());
        Ok(())
    }

    fn today_iso() -> String {
        Local::now().date_naive().format("%Y-%m-%d").to_string()
    }

    fn key_of(ev: &Event, city: &str) -> (String, String, String) {
        (
            ev.name_norm_for_city(city),
            ev.start_date.clone(),
            ev.end_date.clone(),
        )
    }

    fn sources_of(ev: &Event) -> String {
        let mut srcs = ev.extra.sources.clone();
        if !ev.source.is_empty() && !srcs.contains(&ev.source) {
            srcs.insert(0, ev.source.clone());
        }
        srcs.join(",")
    }

    fn stable_srcs_of_row(&self, row: &DbEventRow) -> Vec<String> {
        let mut srcs: HashSet<String> = row
            .sources
            .split(',')
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect();
        if !row.source.is_empty() {
            srcs.insert(row.source.clone());
        }
        srcs.into_iter()
            .filter(|s| self.stable_sources.contains(s))
            .collect()
    }

    fn is_stable(&self, row: &DbEventRow) -> bool {
        !self.stable_srcs_of_row(row).is_empty()
    }

    fn is_event_stable(&self, ev: &Event) -> bool {
        (!ev.source.is_empty() && self.stable_sources.contains(&ev.source))
            || ev.extra.sources.iter().any(|s| self.stable_sources.contains(s))
    }

    pub fn active_map_on(
        conn: &Connection,
        city: Option<&str>,
    ) -> HashMap<(String, String, String), DbEventRow> {
        let mut map = HashMap::new();
        let sql = if city.is_some_and(|c| !c.is_empty()) {
            "SELECT * FROM events WHERE status='active' AND city=?"
        } else {
            "SELECT * FROM events WHERE status='active'"
        };
        let Ok(mut stmt) = conn.prepare(sql) else {
            return map;
        };
        let rows_iter = if let Some(c) = city.filter(|c| !c.is_empty()) {
            stmt.query_map(params![c], DbEventRow::from_row)
        } else {
            stmt.query_map([], DbEventRow::from_row)
        };
        if let Ok(iter) = rows_iter {
            for r in iter.flatten() {
                map.insert(r.key(), r);
            }
        }
        map
    }

    pub fn active_map(&self, city: Option<&str>) -> HashMap<(String, String, String), DbEventRow> {
        Self::active_map_on(&self.conn, city)
    }

    pub fn expire_on(&self, conn: &Connection, today_iso: &str) -> usize {
        let n = conn
            .execute(
                "UPDATE events SET status='expired' WHERE status='active' AND COALESCE(NULLIF(end_date,''), NULLIF(start_date,'')) < ?",
                params![today_iso],
            )
            .unwrap_or(0);
        if n > 0 {
            (self.log)(&format!("  [i] {n} 条活动已结束, 归档为 expired"));
        }
        n
    }

    pub fn expire(&self, today_iso: &str) -> usize {
        self.expire_on(&self.conn, today_iso)
    }

    fn find_moved<'a>(
        ev: &Event,
        city: &str,
        by_name: &'a HashMap<String, Vec<DbEventRow>>,
        claimed: &HashSet<i64>,
        round_keys: &HashSet<(String, String, String)>,
    ) -> Option<&'a DbEventRow> {
        let sd = NaiveDate::parse_from_str(&ev.start_date, "%Y-%m-%d").ok()?;
        let cands = by_name.get(&ev.name_norm_for_city(city))?;
        let mut best: Option<(&DbEventRow, i64)> = None;
        for row in cands {
            if claimed.contains(&row.id) || round_keys.contains(&row.key()) {
                continue;
            }
            let Ok(rsd) = NaiveDate::parse_from_str(&row.start_date, "%Y-%m-%d") else {
                continue;
            };
            let gap = (rsd - sd).num_days().abs();
            if gap <= RESCHEDULE_DAYS && best.map(|(_, bg)| gap < bg).unwrap_or(true) {
                best = Some((row, gap));
            }
        }
        best.map(|(r, _)| r)
    }

    fn insert_ev_on(
        &self,
        conn: &Connection,
        ev: &Event,
        today_iso: &str,
        city: &str,
    ) -> rusqlite::Result<i64> {
        let (nn, sd, ed) = Self::key_of(ev, city);
        let dead_id: Option<i64> = conn
            .query_row(
                "SELECT id FROM events WHERE status!='active' AND name_norm=? AND IFNULL(start_date,'')=? AND IFNULL(end_date,'')=? AND IFNULL(city,'')=?",
                params![nn, sd, ed, city],
                |r| r.get(0),
            )
            .ok();

        if let Some(did) = dead_id {
            let dummy = DbEventRow {
                id: did,
                name: String::new(),
                name_norm: String::new(),
                start_date: String::new(),
                end_date: String::new(),
                venue: String::new(),
                price_text: String::new(),
                is_free: None,
                category: String::new(),
                url: String::new(),
                source: String::new(),
                sources: String::new(),
                deadline: String::new(),
                has_goods: None,
                note: String::new(),
                district: String::new(),
                cover_url: String::new(),
                fingerprint: String::new(),
                first_seen: String::new(),
                last_seen: String::new(),
                miss_count: 0,
                key_chg_count: 0,
                pending_fp: String::new(),
                city: city.to_string(),
                status: String::new(),
            };
            self.write_ev_on(conn, &dummy, ev, today_iso, 0, city)?;
            conn.execute("UPDATE events SET first_seen=? WHERE id=?", params![today_iso, did])?;
            return Ok(did);
        }

        conn.execute(
            "INSERT INTO events(name,name_norm,start_date,end_date,venue,price_text,is_free,category,url,source,sources,deadline,has_goods,note,district,cover_url,fingerprint,first_seen,last_seen,city,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'active')",
            params![
                ev.name,
                nn,
                ev.start_date,
                ev.end_date,
                ev.venue,
                ev.price_text,
                tri_to_db(ev.is_free),
                ev.category,
                ev.url,
                ev.source,
                Self::sources_of(ev),
                ev.deadline,
                tri_to_db(ev.has_goods),
                ev.note,
                ev.district,
                ev.cover_url,
                ev.fingerprint_for_city(city),
                today_iso,
                today_iso,
                city,
            ],
        )?;
        Ok(conn.last_insert_rowid())
    }

    fn write_ev_on(
        &self,
        conn: &Connection,
        old: &DbEventRow,
        ev: &Event,
        today_iso: &str,
        chg: i64,
        city: &str,
    ) -> rusqlite::Result<()> {
        let (nn, sd, ed) = Self::key_of(ev, city);
        conn.execute(
            "DELETE FROM events WHERE status!='active' AND id!=? AND name_norm=? AND IFNULL(start_date,'')=? AND IFNULL(end_date,'')=? AND IFNULL(city,'')=?",
            params![old.id, nn, sd, ed, city],
        )?;
        let district_val = if !ev.district.trim().is_empty() {
            ev.district.trim()
        } else {
            old.district.as_str()
        };
        let cover_val = if !ev.cover_url.trim().is_empty() {
            ev.cover_url.trim()
        } else {
            old.cover_url.as_str()
        };
        conn.execute(
            "UPDATE events SET name=?,name_norm=?,start_date=?,end_date=?,venue=?,price_text=?,is_free=?,category=?,url=?,source=?,sources=?,deadline=?,has_goods=?,note=?,district=?,cover_url=?,fingerprint=?,city=?,last_seen=?,status='active',miss_count=0,key_chg_count=?,pending_fp=NULL WHERE id=?",
            params![
                ev.name,
                nn,
                ev.start_date,
                ev.end_date,
                ev.venue,
                ev.price_text,
                tri_to_db(ev.is_free),
                ev.category,
                ev.url,
                ev.source,
                Self::sources_of(ev),
                ev.deadline,
                tri_to_db(ev.has_goods),
                ev.note,
                district_val,
                cover_val,
                ev.fingerprint_for_city(city),
                city,
                today_iso,
                chg,
                old.id,
            ],
        )?;
        Ok(())
    }

    fn classify(old: &DbEventRow, ev: &Event, city: &str) -> String {
        let mut kinds = Vec::new();
        if !venue_same_for_city(&old.venue, &ev.venue, city) {
            kinds.push("改地址");
        }
        let old_anc = price_anchor(&old.price_text);
        let new_anc = price_anchor(&ev.price_text);
        if old_anc != new_anc {
            if let (Ok(ov), Ok(nv)) = (old_anc.parse::<f64>(), new_anc.parse::<f64>()) {
                if nv + 1e-6 < ov {
                    kinds.push("降价");
                } else {
                    kinds.push("改价");
                }
            } else {
                kinds.push("改价");
            }
        } else if old.is_free != ev.is_free {
            kinds.push("改价");
        }
        if old.start_date != ev.start_date || old.end_date != ev.end_date {
            kinds.push("改期");
        }
        kinds.join("+")
    }

    pub fn insert_manual_event(
        &mut self,
        ev: &Event,
        today_iso: &str,
        city: &str,
    ) -> rusqlite::Result<i64> {
        let _wlock = db_write_lock().lock().unwrap_or_else(|e| e.into_inner());
        let tx = self.conn.unchecked_transaction()?;
        let (nn, sd, ed) = Self::key_of(ev, city);
        let existing: Option<DbEventRow> = tx
            .query_row(
                "SELECT * FROM events WHERE status='active' AND name_norm=? AND IFNULL(start_date,'')=? AND IFNULL(end_date,'')=? AND IFNULL(city,'')=?",
                params![nn, sd, ed, city],
                DbEventRow::from_row,
            )
            .ok();
        let id = if let Some(old) = existing {
            self.write_ev_on(&tx, &old, ev, today_iso, 0, city)?;
            old.id
        } else {
            self.insert_ev_on(&tx, ev, today_iso, city)?
        };
        tx.commit()?;
        Ok(id)
    }

    pub fn apply(
        &mut self,
        events: &[Event],
        today_iso: &str,
        all_sources_ok: bool,
        source_stats: &[SourceStat],
        city: &str,
    ) -> rusqlite::Result<DiffReport> {
        let _wlock = db_write_lock().lock().unwrap_or_else(|e| e.into_inner());
        let tx = self.conn.unchecked_transaction()?;
        self.expire_on(&tx, today_iso);
        let prev = Self::active_map_on(&tx, if city.is_empty() { None } else { Some(city) });
        let mut by_name: HashMap<String, Vec<DbEventRow>> = HashMap::new();
        for row in prev.values() {
            by_name
                .entry(row.name_norm.clone())
                .or_default()
                .push(row.clone());
        }
        let round_keys: HashSet<(String, String, String)> =
            events.iter().map(|e| Self::key_of(e, city)).collect();
        let mut claimed: HashSet<i64> = HashSet::new();
        let today_dt = NaiveDate::parse_from_str(today_iso, "%Y-%m-%d").ok();

        let mut report = DiffReport::default();

        for ev in events {
            let k = Self::key_of(ev, city);
            let mut old_ref: Option<&DbEventRow> = prev.get(&k).filter(|r| !claimed.contains(&r.id));
            if old_ref.is_none() {
                old_ref = Self::find_moved(ev, city, &by_name, &claimed, &round_keys);
            }

            let Some(old) = old_ref else {
                self.insert_ev_on(&tx, ev, today_iso, city)?;
                report.new.push(ev.clone());
                continue;
            };
            claimed.insert(old.id);

            let fp = ev.fingerprint_for_city(city);
            if old.fingerprint == fp {
                self.write_ev_on(&tx, old, ev, today_iso, 0, city)?;
                report.unchanged += 1;
                continue;
            }

            let eff_confirm = if self.is_stable(old) || self.is_event_stable(ev) {
                self.stable_confirm_runs
            } else {
                self.confirm_runs
            };

            let chg = if old.pending_fp == fp {
                old.key_chg_count + 1
            } else {
                1
            };
            if chg < eff_confirm {
                tx.execute(
                    "UPDATE events SET key_chg_count=?, pending_fp=?, last_seen=?, miss_count=0 WHERE id=?",
                    params![chg, fp, today_iso, old.id],
                )?;
                if let (Some(td), Ok(sd)) = (today_dt, NaiveDate::parse_from_str(&ev.start_date, "%Y-%m-%d")) {
                    let gap = (sd - td).num_days();
                    if (-1..=3).contains(&gap) {
                        let raw_kind = Self::classify(old, ev, city);
                        if !raw_kind.is_empty() {
                            report.pending_urgent.push(ChangedItem {
                                event: ev.clone(),
                                old_venue: old.venue.clone(),
                                old_price: old.price_text.clone(),
                                old_start: old.start_date.clone(),
                                kind: format!("疑似{raw_kind}(待确认)"),
                            });
                        }
                    }
                }
                report.unchanged += 1;
                continue;
            }

            let kind = Self::classify(old, ev, city);
            self.write_ev_on(&tx, old, ev, today_iso, 0, city)?;
            if !kind.is_empty() {
                report.changed.push(ChangedItem {
                    event: ev.clone(),
                    old_venue: old.venue.clone(),
                    old_price: old.price_text.clone(),
                    old_start: old.start_date.clone(),
                    kind,
                });
            } else {
                report.unchanged += 1;
            }
        }

        let ok_sources: HashSet<&str> = source_stats
            .iter()
            .filter(|s| s.ok)
            .map(|s| s.name.as_str())
            .collect();
        let use_per_source = !source_stats.is_empty();
        let mut skipped_by_fail = 0usize;

        for row in prev.values() {
            if claimed.contains(&row.id) {
                continue;
            }
            let stable_srcs = self.stable_srcs_of_row(row);
            if stable_srcs.is_empty() {
                continue;
            }
            let can_judge = if all_sources_ok || !use_per_source {
                true
            } else {
                stable_srcs.iter().any(|s| ok_sources.contains(s.as_str()))
            };
            if !can_judge {
                skipped_by_fail += 1;
                continue;
            }
            let misses = row.miss_count + 1;
            if misses >= self.gone_after {
                tx.execute(
                    "UPDATE events SET status='gone', miss_count=?, last_seen=? WHERE id=?",
                    params![misses, today_iso, row.id],
                )?;
                report.gone.push(row.clone());
            } else {
                tx.execute(
                    "UPDATE events SET miss_count=? WHERE id=?",
                    params![misses, row.id],
                )?;
            }
        }
        if skipped_by_fail > 0 {
            (self.log)(&format!(
                "  [警告] 有稳定源本轮失败, 已跳过 {skipped_by_fail} 条对应活动的「取消」判定, 避免误报"
            ));
        }

        let ok_cnt = source_stats.iter().filter(|s| s.ok).count() as i64;
        let fail_cnt = source_stats.iter().filter(|s| !s.ok).count() as i64;
        let detail_json = serde_json::to_string(
            &source_stats
                .iter()
                .map(|s| {
                    serde_json::json!({
                        "name": s.name,
                        "ok": s.ok,
                        "count": s.count,
                        "err": s.err,
                    })
                })
                .collect::<Vec<_>>(),
        )
        .unwrap_or_else(|_| "[]".to_string());

        tx.execute(
            "INSERT INTO runs(run_date,city,total,added,changed,gone,sources_ok,sources_fail,detail) VALUES(?,?,?,?,?,?,?,?,?)",
            params![
                today_iso,
                city,
                events.len() as i64,
                report.new.len() as i64,
                report.changed.len() as i64,
                report.gone.len() as i64,
                ok_cnt,
                fail_cnt,
                detail_json,
            ],
        )?;
        tx.commit()?;

        Ok(report)
    }

    pub fn last_run_date(&self) -> String {
        self.last_run_date_for_city(None)
    }

    pub fn last_run_date_for_city(&self, city: Option<&str>) -> String {
        if let Some(c) = city.filter(|s| !s.trim().is_empty()) {
            let hit = self
                .conn
                .query_row(
                    "SELECT run_date FROM runs WHERE city=? ORDER BY id DESC LIMIT 1",
                    params![c.trim()],
                    |r| r.get::<_, Option<String>>(0),
                )
                .ok()
                .flatten()
                .unwrap_or_default();
            if !hit.is_empty() {
                return hit;
            }
            if c.trim() != self.default_city && !self.default_city.is_empty() {
                return String::new();
            }
        }
        self.conn
            .query_row("SELECT run_date FROM runs ORDER BY id DESC LIMIT 1", [], |r| {
                r.get::<_, Option<String>>(0)
            })
            .ok()
            .flatten()
            .unwrap_or_default()
    }

    pub fn get_event_by_id(&self, event_id: i64) -> Option<Event> {
        self.conn
            .query_row(
                "SELECT * FROM events WHERE id=?",
                params![event_id],
                DbEventRow::from_row,
            )
            .ok()
            .map(|r| r.to_event())
    }

    pub fn get_active_events_as_objects(&self, city: Option<&str>) -> Vec<Event> {
        let today = Self::today_iso();
        let (sql, city_param) = if let Some(c) = city.filter(|c| !c.is_empty()) {
            (
                "SELECT * FROM events WHERE status='active' AND city=? AND (COALESCE(NULLIF(end_date,''), NULLIF(start_date,'')) = '' OR COALESCE(NULLIF(end_date,''), NULLIF(start_date,'')) >= ?) ORDER BY start_date ASC",
                Some(c),
            )
        } else {
            (
                "SELECT * FROM events WHERE status='active' AND (COALESCE(NULLIF(end_date,''), NULLIF(start_date,'')) = '' OR COALESCE(NULLIF(end_date,''), NULLIF(start_date,'')) >= ?) ORDER BY start_date ASC",
                None,
            )
        };
        let Ok(mut stmt) = self.conn.prepare(sql) else {
            return vec![];
        };
        let iter = if let Some(c) = city_param {
            stmt.query_map(params![c, today], DbEventRow::from_row)
        } else {
            stmt.query_map(params![today], DbEventRow::from_row)
        };
        let Ok(rows) = iter else {
            return vec![];
        };
        rows.flatten().map(|r| r.to_event()).collect()
    }

    pub fn get_recently_gone_events(&self, city: Option<&str>, days: i64) -> Vec<Event> {
        let cutoff = (Local::now().date_naive() - Duration::days(days.max(1)))
            .format("%Y-%m-%d")
            .to_string();
        let (sql, city_param) = if let Some(c) = city.filter(|c| !c.is_empty()) {
            (
                "SELECT * FROM events WHERE status='gone' AND city=? AND last_seen >= ? ORDER BY last_seen DESC",
                Some(c),
            )
        } else {
            (
                "SELECT * FROM events WHERE status='gone' AND last_seen >= ? ORDER BY last_seen DESC",
                None,
            )
        };
        let Ok(mut stmt) = self.conn.prepare(sql) else {
            return vec![];
        };
        let iter = if let Some(c) = city_param {
            stmt.query_map(params![c, cutoff], DbEventRow::from_row)
        } else {
            stmt.query_map(params![cutoff], DbEventRow::from_row)
        };
        let Ok(rows) = iter else {
            return vec![];
        };
        rows.flatten().map(|r| r.to_event()).collect()
    }

    pub fn get_city_active_counts(&self) -> HashMap<String, i64> {
        let today = Self::today_iso();
        let mut out = HashMap::new();
        if let Ok(mut stmt) = self.conn.prepare(
            "SELECT city, COUNT(*) FROM events WHERE status='active' AND IFNULL(city,'') != '' AND (COALESCE(NULLIF(end_date,''), NULLIF(start_date,'')) = '' OR COALESCE(NULLIF(end_date,''), NULLIF(start_date,'')) >= ?) GROUP BY city",
        ) {
            if let Ok(rows) = stmt.query_map(params![today], |r| {
                Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?))
            }) {
                for (c, cnt) in rows.flatten() {
                    out.insert(c, cnt);
                }
            }
        }
        out
    }

    pub fn get_available_cities(&self) -> Vec<String> {
        let mut list: Vec<(String, i64)> = self.get_city_active_counts().into_iter().collect();
        list.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
        list.into_iter().map(|(c, _)| c).collect()
    }

    #[allow(clippy::too_many_arguments)]
    pub fn query_events(
        &self,
        status: Option<&str>,
        category: Option<&str>,
        is_free: Option<bool>,
        has_goods: Option<bool>,
        keyword: Option<&str>,
        price_tier_filter: Option<&str>,
        district_filter: Option<&str>,
        start_date_ge: Option<&str>,
        start_date_le: Option<&str>,
        city: Option<&str>,
        limit: usize,
        offset: usize,
    ) -> Value {
        let mut clauses: Vec<String> = Vec::new();
        let mut params_vec: Vec<rusqlite::types::Value> = Vec::new();

        if let Some(st) = status.filter(|s| !s.is_empty()) {
            clauses.push("status = ?".into());
            params_vec.push(st.to_string().into());
            if st == "active" {
                clauses.push(
                    "(COALESCE(NULLIF(end_date,''), NULLIF(start_date,'')) = '' OR COALESCE(NULLIF(end_date,''), NULLIF(start_date,'')) >= ?)".into(),
                );
                params_vec.push(Self::today_iso().into());
            }
        }
        if let Some(c) = city.filter(|s| !s.is_empty()) {
            clauses.push("city = ?".into());
            params_vec.push(c.to_string().into());
        }
        if let Some(cat) = category.filter(|s| !s.is_empty()) {
            clauses.push("category = ?".into());
            params_vec.push(cat.to_string().into());
        }
        if let Some(fr) = is_free {
            clauses.push("is_free = ?".into());
            params_vec.push((if fr { 1i64 } else { 0i64 }).into());
        }
        if let Some(hg) = has_goods {
            clauses.push("has_goods = ?".into());
            params_vec.push((if hg { 1i64 } else { 0i64 }).into());
        }
        if let Some(kw) = keyword.map(|s| s.trim()).filter(|s| !s.is_empty()) {
            let pat = format!("%{kw}%");
            clauses.push("(name LIKE ? OR venue LIKE ? OR note LIKE ?)".into());
            params_vec.push(pat.clone().into());
            params_vec.push(pat.clone().into());
            params_vec.push(pat.into());
        }
        if let Some(sd) = start_date_ge.filter(|s| !s.is_empty()) {
            clauses.push("start_date >= ?".into());
            params_vec.push(sd.to_string().into());
        }
        if let Some(ed) = start_date_le.filter(|s| !s.is_empty()) {
            clauses.push("start_date <= ?".into());
            params_vec.push(ed.to_string().into());
        }

        let where_sql = if clauses.is_empty() {
            String::new()
        } else {
            format!("WHERE {}", clauses.join(" AND "))
        };
        let lim = limit.max(1);

        if price_tier_filter.is_some_and(|s| !s.is_empty())
            || district_filter.is_some_and(|s| !s.is_empty())
        {
            let sql = format!("SELECT * FROM events {where_sql} ORDER BY start_date ASC, id DESC");
            let mut items = Vec::new();
            if let Ok(mut stmt) = self.conn.prepare(&sql) {
                let p_refs = rusqlite::params_from_iter(params_vec.iter());
                if let Ok(rows) = stmt.query_map(p_refs, DbEventRow::from_row) {
                    for r in rows.flatten() {
                        let tier = price_tier(&r.price_text, r.is_free);
                        if let Some(pt) = price_tier_filter.filter(|s| !s.is_empty()) {
                            if tier != pt {
                                continue;
                            }
                        }
                        let eff_city = if !r.city.is_empty() {
                            r.city.as_str()
                        } else {
                            city.unwrap_or(&self.default_city)
                        };
                        let eff_dist = extract_district(eff_city, &r.venue, &r.note, &r.name, &r.district);
                        if let Some(df) = district_filter.filter(|s| !s.is_empty()) {
                            let norm_df = extract_district(eff_city, "", "", "", df);
                            let target = if norm_df.is_empty() { df } else { norm_df.as_str() };
                            if eff_dist != target {
                                continue;
                            }
                        }
                        let mut val = r.to_json_value();
                        val["price_tier"] = Value::String(tier.to_string());
                        val["district"] = Value::String(eff_dist);
                        val["genre"] = Value::String(genre_of_rich(&r.name, &r.venue, &r.note, &r.category).to_string());
                        items.push(val);
                    }
                }
            }
            let total = items.len();
            let paged: Vec<Value> = items.into_iter().skip(offset).take(lim).collect();
            return serde_json::json!({ "total": total, "items": paged });
        }

        let cnt_sql = format!("SELECT COUNT(*) FROM events {where_sql}");
        let total: i64 = self
            .conn
            .query_row(
                &cnt_sql,
                rusqlite::params_from_iter(params_vec.iter()),
                |r| r.get(0),
            )
            .unwrap_or(0);

        let sql = format!(
            "SELECT * FROM events {where_sql} ORDER BY start_date ASC, id DESC LIMIT ? OFFSET ?"
        );
        params_vec.push((lim as i64).into());
        params_vec.push((offset as i64).into());
        let mut items = Vec::new();
        if let Ok(mut stmt) = self.conn.prepare(&sql) {
            if let Ok(rows) = stmt.query_map(
                rusqlite::params_from_iter(params_vec.iter()),
                DbEventRow::from_row,
            ) {
                for r in rows.flatten() {
                    let eff_city = if !r.city.is_empty() {
                        r.city.as_str()
                    } else {
                        city.unwrap_or(&self.default_city)
                    };
                    let eff_dist = extract_district(eff_city, &r.venue, &r.note, &r.name, &r.district);
                    let tier = price_tier(&r.price_text, r.is_free);
                    let mut val = r.to_json_value();
                    val["price_tier"] = Value::String(tier.to_string());
                    val["district"] = Value::String(eff_dist);
                    val["genre"] = Value::String(genre_of_rich(&r.name, &r.venue, &r.note, &r.category).to_string());
                    items.push(val);
                }
            }
        }
        serde_json::json!({ "total": total, "items": items })
    }

    pub fn get_runs(&self, limit: usize, offset: usize) -> Value {
        self.get_runs_for_city(limit, offset, None)
    }

    pub fn get_runs_for_city(&self, limit: usize, offset: usize, city: Option<&str>) -> Value {
        let city_filter = city.map(|s| s.trim()).filter(|s| !s.is_empty());
        let total: i64 = if let Some(c) = city_filter {
            self.conn
                .query_row("SELECT COUNT(*) FROM runs WHERE city=?", params![c], |r| r.get(0))
                .unwrap_or(0)
        } else {
            self.conn
                .query_row("SELECT COUNT(*) FROM runs", [], |r| r.get(0))
                .unwrap_or(0)
        };
        let mut items = Vec::new();
        let sql = if city_filter.is_some() {
            "SELECT id, run_date, total, added, changed, gone, sources_ok, sources_fail, detail, IFNULL(city,'') FROM runs WHERE city=? ORDER BY id DESC LIMIT ? OFFSET ?"
        } else {
            "SELECT id, run_date, total, added, changed, gone, sources_ok, sources_fail, detail, IFNULL(city,'') FROM runs ORDER BY id DESC LIMIT ? OFFSET ?"
        };
        if let Ok(mut stmt) = self.conn.prepare(sql) {
            let mapper = |r: &Row| -> rusqlite::Result<Value> {
                let detail_str: String = r.get::<_, Option<String>>(8)?.unwrap_or_default();
                let detail: Value = serde_json::from_str(&detail_str).unwrap_or(Value::String(detail_str));
                Ok(serde_json::json!({
                    "id": r.get::<_, i64>(0)?,
                    "run_date": r.get::<_, Option<String>>(1)?.unwrap_or_default(),
                    "total": r.get::<_, Option<i64>>(2)?.unwrap_or(0),
                    "added": r.get::<_, Option<i64>>(3)?.unwrap_or(0),
                    "changed": r.get::<_, Option<i64>>(4)?.unwrap_or(0),
                    "gone": r.get::<_, Option<i64>>(5)?.unwrap_or(0),
                    "sources_ok": r.get::<_, Option<i64>>(6)?.unwrap_or(0),
                    "sources_fail": r.get::<_, Option<i64>>(7)?.unwrap_or(0),
                    "detail": detail,
                    "city": r.get::<_, Option<String>>(9)?.unwrap_or_default(),
                }))
            };
            let res = if let Some(c) = city_filter {
                stmt.query_map(params![c, limit.max(1) as i64, offset as i64], mapper)
            } else {
                stmt.query_map(params![limit.max(1) as i64, offset as i64], mapper)
            };
            if let Ok(rows) = res {
                for x in rows.flatten() {
                    items.push(x);
                }
            }
        }
        serde_json::json!({ "total": total, "items": items })
    }

    pub fn get_stats(&self) -> Value {
        self.get_stats_for_city(None)
    }

    pub fn get_stats_for_city(&self, city: Option<&str>) -> Value {
        let today = Self::today_iso();
        let city_filter = city.map(|s| s.trim()).filter(|s| !s.is_empty());
        let (total, active, gone, expired): (i64, i64, i64, i64) = if let Some(c) = city_filter {
            self.conn
                .query_row(
                    "SELECT COUNT(*), COALESCE(SUM(CASE WHEN status='active' AND (COALESCE(NULLIF(end_date,''), NULLIF(start_date,'')) = '' OR COALESCE(NULLIF(end_date,''), NULLIF(start_date,'')) >= ?) THEN 1 ELSE 0 END),0), COALESCE(SUM(CASE WHEN status='gone' THEN 1 ELSE 0 END),0), COALESCE(SUM(CASE WHEN status='expired' OR (status='active' AND COALESCE(NULLIF(end_date,''), NULLIF(start_date,'')) != '' AND COALESCE(NULLIF(end_date,''), NULLIF(start_date,'')) < ?) THEN 1 ELSE 0 END),0) FROM events WHERE city=?",
                    params![today, today, c],
                    |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
                )
                .unwrap_or((0, 0, 0, 0))
        } else {
            self.conn
                .query_row(
                    "SELECT COUNT(*), COALESCE(SUM(CASE WHEN status='active' AND (COALESCE(NULLIF(end_date,''), NULLIF(start_date,'')) = '' OR COALESCE(NULLIF(end_date,''), NULLIF(start_date,'')) >= ?) THEN 1 ELSE 0 END),0), COALESCE(SUM(CASE WHEN status='gone' THEN 1 ELSE 0 END),0), COALESCE(SUM(CASE WHEN status='expired' OR (status='active' AND COALESCE(NULLIF(end_date,''), NULLIF(start_date,'')) != '' AND COALESCE(NULLIF(end_date,''), NULLIF(start_date,'')) < ?) THEN 1 ELSE 0 END),0) FROM events",
                    params![today, today],
                    |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
                )
                .unwrap_or((0, 0, 0, 0))
        };
        let total_runs: i64 = if let Some(c) = city_filter {
            self.conn
                .query_row("SELECT COUNT(*) FROM runs WHERE city=?", params![c], |r| r.get(0))
                .unwrap_or(0)
        } else {
            self.conn
                .query_row("SELECT COUNT(*) FROM runs", [], |r| r.get(0))
                .unwrap_or(0)
        };
        serde_json::json!({
            "city": city_filter.unwrap_or(""),
            "total_events": total,
            "active_events": active,
            "gone_events": gone,
            "expired_events": expired,
            "total_runs": total_runs,
            "last_run_date": self.last_run_date_for_city(city_filter),
        })
    }

    pub fn get_source_health(&self, limit_runs: usize) -> SourceHealthReport {
        self.get_source_health_for_city(limit_runs, None)
    }

    pub fn get_source_health_for_city(&self, limit_runs: usize, city: Option<&str>) -> SourceHealthReport {
        let runs_val = self.get_runs_for_city(limit_runs.max(1), 0, city);
        let runs_items = runs_val
            .get("items")
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default();

        struct Acc {
            name: String,
            last_ok: bool,
            last_count: usize,
            last_err: String,
            last_run_date: String,
            total_runs: usize,
            ok_runs: usize,
            zero_streak: usize,
            counting_zero: bool,
        }

        let mut by_source: HashMap<String, Acc> = HashMap::new();
        let mut order: Vec<String> = Vec::new();

        for r in &runs_items {
            let Some(detail) = r.get("detail").and_then(|v| v.as_array()) else {
                continue;
            };
            let rdate = r
                .get("run_date")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            for s in detail {
                let Some(name) = s.get("name").and_then(|v| v.as_str()).filter(|n| !n.is_empty()) else {
                    continue;
                };
                let ok = s.get("ok").and_then(|v| v.as_bool()).unwrap_or(false);
                let cnt = s.get("count").and_then(|v| v.as_u64()).unwrap_or(0) as usize;
                let err = s
                    .get("err")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                if !by_source.contains_key(name) {
                    order.push(name.to_string());
                    by_source.insert(
                        name.to_string(),
                        Acc {
                            name: name.to_string(),
                            last_ok: ok,
                            last_count: cnt,
                            last_err: err,
                            last_run_date: rdate.clone(),
                            total_runs: 0,
                            ok_runs: 0,
                            zero_streak: 0,
                            counting_zero: true,
                        },
                    );
                }
                let rec = by_source.get_mut(name).unwrap();
                rec.total_runs += 1;
                if ok {
                    rec.ok_runs += 1;
                }
                if rec.counting_zero {
                    if ok && cnt == 0 {
                        rec.zero_streak += 1;
                    } else {
                        rec.counting_zero = false;
                    }
                }
            }
        }

        let sources = order
            .into_iter()
            .filter_map(|name| by_source.remove(&name))
            .map(|rec| {
                let rate = if rec.total_runs > 0 {
                    ((rec.ok_runs as f64 / rec.total_runs as f64) * 100.0).round() / 100.0
                } else {
                    0.0
                };
                let warn_zero = rec.last_ok && rec.zero_streak >= 3;
                SourceHealthItem {
                    name: rec.name,
                    last_ok: rec.last_ok,
                    last_count: rec.last_count,
                    last_err: rec.last_err,
                    last_run_date: rec.last_run_date,
                    total_runs: rec.total_runs,
                    ok_runs: rec.ok_runs,
                    zero_streak: rec.zero_streak,
                    success_rate: rate,
                    warn_zero,
                }
            })
            .collect();

        SourceHealthReport {
            runs_analyzed: runs_items.len(),
            sources,
        }
    }

    pub fn count_admins(&self) -> rusqlite::Result<i64> {
        self.conn
            .query_row("SELECT COUNT(*) FROM users WHERE role = 'admin'", [], |r| r.get(0))
    }

    pub fn create_user(
        &self,
        email: &str,
        password_hash: &str,
        admin_emails: &HashSet<String>,
        allow_public_register: bool,
    ) -> Result<UserRecord, CreateUserError> {
        let _guard = db_write_lock().lock().unwrap();
        let norm_email = email.trim().to_ascii_lowercase();
        let existing: Option<i64> = self
            .conn
            .query_row(
                "SELECT id FROM users WHERE email = ?1",
                params![norm_email],
                |r| r.get(0),
            )
            .ok();
        if existing.is_some() {
            return Err(CreateUserError::EmailExists);
        }

        let role = if !admin_emails.is_empty() {
            if admin_emails.contains(&norm_email) {
                "admin"
            } else {
                "user"
            }
        } else {
            let admin_cnt: i64 = self.count_admins()?;
            if admin_cnt == 0 {
                "admin"
            } else {
                "user"
            }
        };

        if role != "admin" && !allow_public_register {
            return Err(CreateUserError::RegistrationClosed);
        }

        let created_at = Local::now().to_rfc3339();
        if let Err(e) = self.conn.execute(
            "INSERT INTO users(email, password_hash, role, created_at) VALUES(?1, ?2, ?3, ?4)",
            params![norm_email, password_hash, role, created_at],
        ) {
            if let rusqlite::Error::SqliteFailure(err, _) = &e {
                if err.extended_code == rusqlite::ffi::SQLITE_CONSTRAINT_UNIQUE
                    || err.code == rusqlite::ErrorCode::ConstraintViolation
                {
                    return Err(CreateUserError::EmailExists);
                }
            }
            return Err(CreateUserError::Db(e));
        }
        let id = self.conn.last_insert_rowid();
        Ok(UserRecord {
            id,
            email: norm_email,
            role: role.to_string(),
            created_at,
        })
    }

    pub fn get_user_by_email(&self, email: &str) -> rusqlite::Result<Option<(UserRecord, String)>> {
        let norm_email = email.trim().to_ascii_lowercase();
        let mut stmt = self.conn.prepare(
            "SELECT id, email, password_hash, role, created_at FROM users WHERE email = ?1",
        )?;
        let mut rows = stmt.query(params![norm_email])?;
        if let Some(row) = rows.next()? {
            let user = UserRecord {
                id: row.get(0)?,
                email: row.get(1)?,
                role: row.get(3)?,
                created_at: row.get(4)?,
            };
            let hash: String = row.get(2)?;
            Ok(Some((user, hash)))
        } else {
            Ok(None)
        }
    }

    pub fn promote_user_admin(&self, user_id: i64) -> rusqlite::Result<()> {
        let _guard = db_write_lock().lock().unwrap();
        self.conn
            .execute("UPDATE users SET role = 'admin' WHERE id = ?1", params![user_id])?;
        Ok(())
    }

    pub fn create_session(
        &self,
        user_id: i64,
        token_hash: &str,
        now_iso: &str,
        expires_at: &str,
    ) -> rusqlite::Result<()> {
        let _guard = db_write_lock().lock().unwrap();
        let _ = self.conn.execute(
            "DELETE FROM user_sessions WHERE expires_at <= ?1",
            params![now_iso],
        );
        self.conn.execute(
            "INSERT INTO user_sessions(token_hash, user_id, created_at, expires_at) VALUES(?1, ?2, ?3, ?4)",
            params![token_hash, user_id, now_iso, expires_at],
        )?;
        let _ = self.conn.execute(
            "DELETE FROM user_sessions
             WHERE user_id = ?1
               AND token_hash NOT IN (
                 SELECT token_hash FROM user_sessions
                 WHERE user_id = ?1
                 ORDER BY created_at DESC, rowid DESC
                 LIMIT 10
               )",
            params![user_id],
        );
        Ok(())
    }

    pub fn get_user_by_session(
        &self,
        token_hash: &str,
        now_iso: &str,
    ) -> rusqlite::Result<Option<UserRecord>> {
        let mut stmt = self.conn.prepare(
            "SELECT u.id, u.email, u.role, u.created_at
             FROM user_sessions s
             JOIN users u ON u.id = s.user_id
             WHERE s.token_hash = ?1 AND s.expires_at > ?2",
        )?;
        let mut rows = stmt.query(params![token_hash, now_iso])?;
        if let Some(row) = rows.next()? {
            Ok(Some(UserRecord {
                id: row.get(0)?,
                email: row.get(1)?,
                role: row.get(2)?,
                created_at: row.get(3)?,
            }))
        } else {
            Ok(None)
        }
    }

    pub fn delete_session(&self, token_hash: &str) -> rusqlite::Result<()> {
        let _guard = db_write_lock().lock().unwrap();
        self.conn.execute(
            "DELETE FROM user_sessions WHERE token_hash = ?1",
            params![token_hash],
        )?;
        Ok(())
    }
}
