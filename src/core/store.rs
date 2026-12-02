//! SQLite 状态库 + 差分引擎 —— 与已有 data/radar.sqlite 100% 表结构兼容。

use chrono::NaiveDate;
use rusqlite::{params, Connection, Row};
use serde::Serialize;
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::path::Path;
use std::sync::{Mutex, OnceLock};

use crate::core::fetch::LogFn;
use crate::core::geo::extract_district;
use crate::core::models::{price_anchor, price_tier, tri_from_db, tri_to_db, venue_same, Event};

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
  total     INTEGER,
  added     INTEGER,
  changed   INTEGER,
  gone      INTEGER,
  sources_ok INTEGER,
  sources_fail INTEGER,
  detail    TEXT
);
"#;

const RESCHEDULE_DAYS: i64 = 60;

fn initialized_paths() -> &'static Mutex<HashSet<String>> {
    static SET: OnceLock<Mutex<HashSet<String>>> = OnceLock::new();
    SET.get_or_init(|| Mutex::new(HashSet::new()))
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

pub struct Store {
    pub path: String,
    pub log: LogFn,
    pub default_city: String,
    pub gone_after: i64,
    pub stable_sources: HashSet<String>,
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
        let path_str = path.to_string_lossy().into_owned();
        let def_city = default_city.trim().to_string();
        let st = Self {
            path: path_str,
            log,
            default_city: def_city.clone(),
            gone_after: gone_after.max(1),
            stable_sources: stable_sources.iter().cloned().collect(),
            confirm_runs: confirm_runs.max(1),
            conn,
        };
        st.ensure_schema()?;
        if !def_city.is_empty() {
            st.conn.execute(
                "UPDATE events SET city=? WHERE city IS NULL OR city=''",
                params![def_city],
            )?;
        }
        Ok(st)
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
        let _ = self.conn.execute("DROP INDEX IF EXISTS ux_events", []);
        let _ = self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_events ON events(name_norm, IFNULL(start_date,''), IFNULL(end_date,''), IFNULL(city,''))",
            [],
        );
        let _ = self.conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_events_city ON events(city)",
            [],
        );
        init_set.insert(self.path.clone());
        Ok(())
    }

    fn key_of(ev: &Event) -> (String, String, String) {
        (ev.name_norm(), ev.start_date.clone(), ev.end_date.clone())
    }

    fn sources_of(ev: &Event) -> String {
        let mut srcs = ev.extra.sources.clone();
        if !ev.source.is_empty() && !srcs.contains(&ev.source) {
            srcs.insert(0, ev.source.clone());
        }
        srcs.join(",")
    }

    fn is_stable(&self, row: &DbEventRow) -> bool {
        let mut srcs: HashSet<String> = row
            .sources
            .split(',')
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect();
        if !row.source.is_empty() {
            srcs.insert(row.source.clone());
        }
        srcs.iter().any(|s| self.stable_sources.contains(s))
    }

    pub fn active_map(&self, city: Option<&str>) -> HashMap<(String, String, String), DbEventRow> {
        let mut map = HashMap::new();
        let sql = if city.is_some_and(|c| !c.is_empty()) {
            "SELECT * FROM events WHERE status='active' AND city=?"
        } else {
            "SELECT * FROM events WHERE status='active'"
        };
        let Ok(mut stmt) = self.conn.prepare(sql) else {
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

    pub fn expire(&self, today_iso: &str) -> usize {
        let n = self
            .conn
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

    fn find_moved<'a>(
        ev: &Event,
        by_name: &'a HashMap<String, Vec<DbEventRow>>,
        claimed: &HashSet<i64>,
        round_keys: &HashSet<(String, String, String)>,
    ) -> Option<&'a DbEventRow> {
        let sd = NaiveDate::parse_from_str(&ev.start_date, "%Y-%m-%d").ok()?;
        let cands = by_name.get(&ev.name_norm())?;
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

    fn insert_ev(&self, ev: &Event, today_iso: &str, city: &str) -> rusqlite::Result<()> {
        let (nn, sd, ed) = Self::key_of(ev);
        let dead_id: Option<i64> = self
            .conn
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
            self.write_ev(&dummy, ev, today_iso, 0, city)?;
            self.conn
                .execute("UPDATE events SET first_seen=? WHERE id=?", params![today_iso, did])?;
            return Ok(());
        }

        self.conn.execute(
            "INSERT INTO events(name,name_norm,start_date,end_date,venue,price_text,is_free,category,url,source,sources,deadline,has_goods,note,district,cover_url,fingerprint,first_seen,last_seen,city,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'active')",
            params![
                ev.name,
                ev.name_norm(),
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
                ev.fingerprint(),
                today_iso,
                today_iso,
                city,
            ],
        )?;
        Ok(())
    }

    fn write_ev(
        &self,
        old: &DbEventRow,
        ev: &Event,
        today_iso: &str,
        chg: i64,
        city: &str,
    ) -> rusqlite::Result<()> {
        let (nn, sd, ed) = Self::key_of(ev);
        self.conn.execute(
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
        self.conn.execute(
            "UPDATE events SET name=?,name_norm=?,start_date=?,end_date=?,venue=?,price_text=?,is_free=?,category=?,url=?,source=?,sources=?,deadline=?,has_goods=?,note=?,district=?,cover_url=?,fingerprint=?,city=?,last_seen=?,status='active',miss_count=0,key_chg_count=?,pending_fp=NULL WHERE id=?",
            params![
                ev.name,
                ev.name_norm(),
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
                ev.fingerprint(),
                city,
                today_iso,
                chg,
                old.id,
            ],
        )?;
        Ok(())
    }

    fn classify(old: &DbEventRow, ev: &Event) -> String {
        let mut kinds = Vec::new();
        if !venue_same(&old.venue, &ev.venue) {
            kinds.push("改地址");
        }
        if price_anchor(&old.price_text) != price_anchor(&ev.price_text) {
            kinds.push("改价");
        }
        if old.start_date != ev.start_date {
            kinds.push("改期");
        }
        kinds.join("+")
    }

    pub fn apply(
        &mut self,
        events: &[Event],
        today_iso: &str,
        all_sources_ok: bool,
        source_stats: &[SourceStat],
        city: &str,
    ) -> rusqlite::Result<DiffReport> {
        self.expire(today_iso);
        let prev = self.active_map(if city.is_empty() { None } else { Some(city) });
        let mut by_name: HashMap<String, Vec<DbEventRow>> = HashMap::new();
        for row in prev.values() {
            by_name
                .entry(row.name_norm.clone())
                .or_default()
                .push(row.clone());
        }
        let round_keys: HashSet<(String, String, String)> =
            events.iter().map(Self::key_of).collect();
        let mut claimed: HashSet<i64> = HashSet::new();

        let mut report = DiffReport::default();

        for ev in events {
            let k = Self::key_of(ev);
            let mut old_ref: Option<&DbEventRow> = prev.get(&k).filter(|r| !claimed.contains(&r.id));
            if old_ref.is_none() {
                old_ref = Self::find_moved(ev, &by_name, &claimed, &round_keys);
            }

            let Some(old) = old_ref else {
                self.insert_ev(ev, today_iso, city)?;
                report.new.push(ev.clone());
                continue;
            };
            claimed.insert(old.id);

            let fp = ev.fingerprint();
            if old.fingerprint == fp {
                self.write_ev(old, ev, today_iso, 0, city)?;
                report.unchanged += 1;
                continue;
            }

            let chg = if old.pending_fp == fp {
                old.key_chg_count + 1
            } else {
                1
            };
            if chg < self.confirm_runs {
                self.conn.execute(
                    "UPDATE events SET key_chg_count=?, pending_fp=?, last_seen=?, miss_count=0 WHERE id=?",
                    params![chg, fp, today_iso, old.id],
                )?;
                report.unchanged += 1;
                continue;
            }

            let kind = Self::classify(old, ev);
            self.write_ev(old, ev, today_iso, 0, city)?;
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

        if all_sources_ok {
            for row in prev.values() {
                if claimed.contains(&row.id) {
                    continue;
                }
                if !self.is_stable(row) {
                    continue;
                }
                let misses = row.miss_count + 1;
                if misses >= self.gone_after {
                    self.conn.execute(
                        "UPDATE events SET status='gone', miss_count=?, last_seen=? WHERE id=?",
                        params![misses, today_iso, row.id],
                    )?;
                    report.gone.push(row.clone());
                } else {
                    self.conn.execute(
                        "UPDATE events SET miss_count=? WHERE id=?",
                        params![misses, row.id],
                    )?;
                }
            }
        } else if !prev.is_empty() {
            (self.log)("  [警告] 有源失败, 本轮跳过「取消」判定, 避免误报");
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

        self.conn.execute(
            "INSERT INTO runs(run_date,total,added,changed,gone,sources_ok,sources_fail,detail) VALUES(?,?,?,?,?,?,?,?)",
            params![
                today_iso,
                events.len() as i64,
                report.new.len() as i64,
                report.changed.len() as i64,
                report.gone.len() as i64,
                ok_cnt,
                fail_cnt,
                detail_json,
            ],
        )?;

        Ok(report)
    }

    pub fn last_run_date(&self) -> String {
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
        let sql = if city.is_some_and(|c| !c.is_empty()) {
            "SELECT * FROM events WHERE status='active' AND city=? ORDER BY start_date ASC"
        } else {
            "SELECT * FROM events WHERE status='active' ORDER BY start_date ASC"
        };
        let Ok(mut stmt) = self.conn.prepare(sql) else {
            return vec![];
        };
        let iter = if let Some(c) = city.filter(|c| !c.is_empty()) {
            stmt.query_map(params![c], DbEventRow::from_row)
        } else {
            stmt.query_map([], DbEventRow::from_row)
        };
        let Ok(rows) = iter else {
            return vec![];
        };
        rows.flatten().map(|r| r.to_event()).collect()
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
                        let eff_dist = if !r.district.trim().is_empty() {
                            r.district.trim().to_string()
                        } else {
                            extract_district(eff_city, &r.venue, &r.note, &r.name, "")
                        };
                        if let Some(df) = district_filter.filter(|s| !s.is_empty()) {
                            if eff_dist != df {
                                continue;
                            }
                        }
                        let mut val = r.to_json_value();
                        val["price_tier"] = Value::String(tier.to_string());
                        val["district"] = Value::String(eff_dist);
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
                    items.push(r.to_json_value());
                }
            }
        }
        serde_json::json!({ "total": total, "items": items })
    }

    pub fn get_runs(&self, limit: usize, offset: usize) -> Value {
        let total: i64 = self
            .conn
            .query_row("SELECT COUNT(*) FROM runs", [], |r| r.get(0))
            .unwrap_or(0);
        let mut items = Vec::new();
        if let Ok(mut stmt) = self
            .conn
            .prepare("SELECT id, run_date, total, added, changed, gone, sources_ok, sources_fail, detail FROM runs ORDER BY id DESC LIMIT ? OFFSET ?")
        {
            let res = stmt.query_map(params![limit.max(1) as i64, offset as i64], |r| {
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
                }))
            });
            if let Ok(rows) = res {
                for x in rows.flatten() {
                    items.push(x);
                }
            }
        }
        serde_json::json!({ "total": total, "items": items })
    }

    pub fn get_stats(&self) -> Value {
        let (total, active, gone, expired): (i64, i64, i64, i64) = self
            .conn
            .query_row(
                "SELECT COUNT(*), COALESCE(SUM(CASE WHEN status='active' THEN 1 ELSE 0 END),0), COALESCE(SUM(CASE WHEN status='gone' THEN 1 ELSE 0 END),0), COALESCE(SUM(CASE WHEN status='expired' THEN 1 ELSE 0 END),0) FROM events",
                [],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
            )
            .unwrap_or((0, 0, 0, 0));
        let total_runs: i64 = self
            .conn
            .query_row("SELECT COUNT(*) FROM runs", [], |r| r.get(0))
            .unwrap_or(0);
        serde_json::json!({
            "total_events": total,
            "active_events": active,
            "gone_events": gone,
            "expired_events": expired,
            "total_runs": total_runs,
            "last_run_date": self.last_run_date(),
        })
    }

    pub fn get_source_health(&self, limit_runs: usize) -> SourceHealthReport {
        let runs_val = self.get_runs(limit_runs.max(1), 0);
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
}
