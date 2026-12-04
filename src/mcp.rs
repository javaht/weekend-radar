//! Weekend Radar 轻量 MCP Server（JSON-RPC 2.0 over stdio）。
//! 严格约定：所有调试/错误日志写入 stderr，stdout 仅输出 JSON-RPC 帧。

use chrono::{Datelike, Duration, Local, NaiveDate};
use serde_json::{json, Value};
use std::io::{self, BufRead, Write};
use std::path::Path;
use std::sync::Arc;

use crate::core::config::{abspath, load_config, normalize_city_name};
use crate::core::genre::{genre_label, genre_of_rich, GENRES};
use crate::core::geo::{amap_search_url, extract_district, is_indoor_event};
use crate::core::models::{price_tier, Event};
use crate::core::planner::suggest_weekend_combo_for_day;
use crate::core::store::Store;
use crate::core::timerange::{event_weekend_dates, parse_date, weekend_groups};
use crate::core::weather::{fetch_city_weather, summarize_weekend_weather};

pub const PROTOCOL_VERSION: &str = "2024-11-05";

pub fn tools_list() -> Value {
    let genre_ids: Vec<&str> = GENRES.iter().map(|(id, _)| *id).collect();
    json!([
        {
            "name": "list_weekend_events",
            "description": "按城市、周末序号(W1/W2...)、品类、室内外、价格档位或关键词列出已采集的近期线下活动。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名，如 北京/上海/深圳，默认取配置城市"},
                    "weekend_index": {"type": "integer", "description": "第几个周末（1=本周末，2=下周末，默认 1，0=全部）"},
                    "genre": {"type": "string", "enum": genre_ids, "description": "品类 key"},
                    "district": {"type": "string", "description": "行政区，如 南山区/海淀区"},
                    "free_only": {"type": "boolean", "description": "是否仅返回免费活动"},
                    "price_tier": {"type": "string", "enum": ["free", "under100", "mid", "high"], "description": "价格档位"},
                    "indoor": {"type": "boolean", "description": "true=仅室内，false=仅户外"},
                    "exclude_longrun": {"type": "boolean", "description": "是否排除超过 14 天的常设/长展"},
                    "keyword": {"type": "string", "description": "活动名/场馆/看点关键词"},
                    "limit": {"type": "integer", "description": "最多返回条数，默认 30"}
                }
            }
        },
        {
            "name": "search_events",
            "description": "按关键词、品类、行政区、价格档位、室内外属性检索本地 SQLite 活动库。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string", "description": "活动名/场馆/看点关键词"},
                    "city": {"type": "string", "description": "城市名，默认取配置城市"},
                    "genre": {"type": "string", "enum": genre_ids, "description": "品类 key"},
                    "district": {"type": "string", "description": "行政区筛选"},
                    "price_tier": {"type": "string", "enum": ["free", "under100", "mid", "high"], "description": "价格档位"},
                    "free_only": {"type": "boolean", "description": "是否仅免费"},
                    "indoor": {"type": "boolean", "description": "true=仅室内，false=仅户外"},
                    "exclude_longrun": {"type": "boolean", "description": "是否排除长展 (>14天)"},
                    "limit": {"type": "integer", "description": "最多返回条数，默认 20"}
                }
            }
        },
        {
            "name": "get_weekend_weather",
            "description": "查询指定城市本周末及未来 14 天天气预报，辅助室内外决策。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名，如 北京/上海/深圳"}
                }
            }
        },
        {
            "name": "suggest_weekend_combo",
            "description": "结合本周末天气与行政区聚簇，自动推荐顺路的一日游活动组合与约伴文案。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名"},
                    "district": {"type": "string", "description": "偏好行政区，可选"},
                    "day": {"type": "string", "enum": ["sat", "sun"], "description": "指定周六或周日"},
                    "genre": {"type": "string", "enum": genre_ids, "description": "限定品类（可选）"},
                    "offset": {"type": "integer", "description": "推荐组合轮换偏移，默认 0"}
                }
            }
        },
        {
            "name": "get_source_health",
            "description": "查看近期各数据源采集成功率、最新条数与连续 0 产出预警。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名（可选，留空看全部）"},
                    "limit_runs": {"type": "integer", "description": "统计最近几次运行，默认 10"}
                }
            }
        }
    ])
}

fn ev_dict(ev: &Event, city: &str, yr: i32) -> Value {
    let g = genre_of_rich(&ev.name, &ev.venue, &ev.note, &ev.category);
    let dist = if !ev.district.is_empty() {
        ev.district.clone()
    } else {
        extract_district(city, &ev.venue, &ev.note, &ev.name, "")
    };
    let sd = parse_date(&ev.start_date, Some(yr));
    let ed = parse_date(&ev.end_date, Some(yr)).or(sd);
    let is_longrun = match (sd, ed) {
        (Some(s), Some(e)) => (e - s).num_days() > 14,
        _ => false,
    };
    json!({
        "id": ev.extra.db_id,
        "name": ev.name,
        "start_date": ev.start_date,
        "end_date": ev.end_date,
        "venue": ev.venue,
        "district": dist,
        "price_text": ev.price_text,
        "price_tier": price_tier(&ev.price_text, ev.is_free),
        "is_free": ev.is_free,
        "has_goods": ev.has_goods,
        "cover_url": ev.cover_url,
        "first_seen": ev.extra.first_seen,
        "is_longrun": is_longrun,
        "genre": g,
        "genre_label": genre_label(g),
        "indoor": is_indoor_event(&ev.name, &ev.venue, g, &ev.category),
        "url": ev.url,
        "map_url": amap_search_url(city, &ev.venue, &ev.name),
        "source": ev.source,
        "deadline": ev.deadline,
        "note": ev.note,
    })
}

fn meta_info(store: &Store, city: &str, today: NaiveDate) -> Value {
    let available = store.get_available_cities();
    let last_run_date = store.last_run_date_for_city(Some(city));
    let is_stale = if last_run_date.is_empty() {
        true
    } else if let Ok(d) = NaiveDate::parse_from_str(&last_run_date, "%Y-%m-%d") {
        today - d > Duration::days(3)
    } else {
        true
    };
    json!({
        "data_city": if available.iter().any(|c| c == city) { city } else { "" },
        "available_cities": available,
        "last_run_date": last_run_date,
        "is_stale": is_stale,
    })
}

fn filter_event_dicts(
    events: &[Event],
    city: &str,
    yr: i32,
    args: &Value,
) -> Vec<Value> {
    let genre_f = args.get("genre").and_then(|v| v.as_str()).filter(|s| !s.is_empty());
    let dist_f = args.get("district").and_then(|v| v.as_str()).filter(|s| !s.is_empty());
    let free_only = args.get("free_only").and_then(|v| v.as_bool()).unwrap_or(false);
    let tier_f = args.get("price_tier").and_then(|v| v.as_str()).filter(|s| !s.is_empty());
    let indoor_f = args.get("indoor").and_then(|v| v.as_bool());
    let excl_long = args.get("exclude_longrun").and_then(|v| v.as_bool()).unwrap_or(false);
    let kw_f = args
        .get("keyword")
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_lowercase())
        .filter(|s| !s.is_empty());

    let mut out = Vec::new();
    for ev in events {
        if let Some(kw) = &kw_f {
            let hay = format!("{} {} {} {}", ev.name, ev.venue, ev.district, ev.note).to_lowercase();
            if !hay.contains(kw) {
                continue;
            }
        }
        let d = ev_dict(ev, city, yr);
        if let Some(gf) = genre_f {
            if d["genre"].as_str() != Some(gf) {
                continue;
            }
        }
        if let Some(df) = dist_f {
            if d["district"].as_str() != Some(df) {
                continue;
            }
        }
        if free_only && d["price_tier"].as_str() != Some("free") {
            continue;
        }
        if let Some(tf) = tier_f {
            if d["price_tier"].as_str() != Some(tf) {
                continue;
            }
        }
        if let Some(ind) = indoor_f {
            if d["indoor"].as_bool() != Some(ind) {
                continue;
            }
        }
        if excl_long && d["is_longrun"].as_bool() == Some(true) {
            continue;
        }
        out.push(d);
    }
    out
}

async fn call_tool(name: &str, args: &Value, db_path_override: Option<&Path>) -> Result<Value, String> {
    let cfg = load_config(None);
    let def_city = cfg.get("radar", "city").to_string();
    let db_rel = cfg.get("radar", "db");
    let db_path = db_path_override
        .map(|p| p.to_path_buf())
        .unwrap_or_else(|| abspath(if db_rel.is_empty() { "data/radar.sqlite" } else { db_rel }));
    let stderr_log: Arc<dyn Fn(&str) + Send + Sync> = Arc::new(|m: &str| {
        eprintln!("{m}");
    });
    let city = normalize_city_name(
        args.get("city")
            .and_then(|v| v.as_str())
            .unwrap_or(def_city.as_str()),
    );
    let today = Local::now().date_naive();
    let yr = today.year();

    match name {
        "list_weekend_events" => {
            let store = Store::open(&db_path, stderr_log, 2, &["bili".into()], 2, &def_city)
                .map_err(|e| e.to_string())?;
            let meta = meta_info(&store, &city, today);
            let events = store.get_active_events_as_objects(Some(&city));
            let wk_idx = args.get("weekend_index").and_then(|v| v.as_i64()).unwrap_or(1);
            let groups = weekend_groups(today, 30);
            let target_sat = if wk_idx >= 1 && (wk_idx as usize) <= groups.len() {
                Some(groups[(wk_idx as usize) - 1].0)
            } else {
                None
            };
            let limit = args.get("limit").and_then(|v| v.as_i64()).unwrap_or(30).clamp(1, 100) as usize;

            let wk_events: Vec<Event> = events
                .into_iter()
                .filter(|ev| {
                    if let Some(sat) = target_sat {
                        let sd = parse_date(&ev.start_date, Some(yr));
                        let ed = parse_date(&ev.end_date, Some(yr)).or(sd);
                        sd.is_some() && event_weekend_dates(sd, ed, today, 30).contains(&sat)
                    } else {
                        true
                    }
                })
                .collect();

            let mut out = filter_event_dicts(&wk_events, &city, yr, args);
            out.truncate(limit);
            Ok(json!({
                "city": city,
                "weekend_index": wk_idx,
                "count": out.len(),
                "meta": meta,
                "items": out,
            }))
        }
        "search_events" => {
            let store = Store::open(&db_path, stderr_log, 2, &["bili".into()], 2, &def_city)
                .map_err(|e| e.to_string())?;
            let meta = meta_info(&store, &city, today);
            let limit = args.get("limit").and_then(|v| v.as_i64()).unwrap_or(20).clamp(1, 100) as usize;
            let events = store.get_active_events_as_objects(Some(&city));
            let matched = filter_event_dicts(&events, &city, yr, args);
            let total = matched.len();
            let paged: Vec<Value> = matched.into_iter().take(limit).collect();
            Ok(json!({
                "city": city,
                "total": total,
                "meta": meta,
                "items": paged,
            }))
        }
        "get_weekend_weather" => {
            let store = Store::open(&db_path, stderr_log, 2, &["bili".into()], 2, &def_city)
                .map_err(|e| e.to_string())?;
            let meta = meta_info(&store, &city, today);
            let days = fetch_city_weather(&city).await;
            let groups = weekend_groups(today, 14);
            let w1_dates: Vec<String> = groups
                .first()
                .map(|(_, ds)| ds.iter().map(|d| d.format("%Y-%m-%d").to_string()).collect())
                .unwrap_or_default();
            Ok(json!({
                "city": city,
                "available": !days.is_empty(),
                "meta": meta,
                "this_weekend": summarize_weekend_weather(&w1_dates, &days),
                "days": days,
            }))
        }
        "suggest_weekend_combo" => {
            let (meta, mut events) = {
                let store = Store::open(&db_path, stderr_log, 2, &["bili".into()], 2, &def_city)
                    .map_err(|e| e.to_string())?;
                (meta_info(&store, &city, today), store.get_active_events_as_objects(Some(&city)))
            };
            if let Some(gf) = args.get("genre").and_then(|v| v.as_str()).filter(|s| !s.is_empty()) {
                events.retain(|e| genre_of_rich(&e.name, &e.venue, &e.note, &e.category) == gf);
            }
            let days = fetch_city_weather(&city).await;
            let groups = weekend_groups(today, 14);
            let w1_dates: Vec<String> = groups
                .first()
                .map(|(_, ds)| ds.iter().map(|d| d.format("%Y-%m-%d").to_string()).collect())
                .unwrap_or_default();
            let w1_weather = summarize_weekend_weather(&w1_dates, &days);
            let plan = suggest_weekend_combo_for_day(
                &events,
                &city,
                w1_weather.as_ref(),
                args.get("district").and_then(|v| v.as_str()),
                3,
                args.get("offset").and_then(|v| v.as_i64()).unwrap_or(0).max(0) as usize,
                Some(today),
                args.get("day").and_then(|v| v.as_str()),
            );
            let mut val = serde_json::to_value(plan).map_err(|e| e.to_string())?;
            if let Some(obj) = val.as_object_mut() {
                obj.insert("meta".into(), meta);
            }
            Ok(val)
        }
        "get_source_health" => {
            let store = Store::open(&db_path, stderr_log, 2, &["bili".into()], 2, &def_city)
                .map_err(|e| e.to_string())?;
            let meta = meta_info(&store, &city, today);
            let lim = args.get("limit_runs").and_then(|v| v.as_i64()).unwrap_or(10).max(1) as usize;
            let city_opt = args.get("city").and_then(|v| v.as_str()).filter(|s| !s.trim().is_empty());
            let hl = store.get_source_health_for_city(lim, city_opt);
            let mut val = serde_json::to_value(hl).map_err(|e| e.to_string())?;
            if let Some(obj) = val.as_object_mut() {
                obj.insert("meta".into(), meta);
            }
            Ok(val)
        }
        _ => Err(format!("未知工具: {name}")),
    }
}

pub async fn handle_request(req: &Value, db_path_override: Option<&Path>) -> Option<Value> {
    let Some(obj) = req.as_object() else {
        return Some(json!({
            "jsonrpc": "2.0",
            "id": Value::Null,
            "error": {"code": -32600, "message": "Invalid Request"},
        }));
    };
    let req_id = obj.get("id").cloned().unwrap_or(Value::Null);
    let method = obj.get("method").and_then(|v| v.as_str()).unwrap_or("");
    let params = obj.get("params").cloned().unwrap_or_else(|| json!({}));

    if method == "notifications/initialized" || (req_id.is_null() && method.starts_with("notifications/")) {
        return None;
    }

    match method {
        "initialize" => Some(json!({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "weekend-radar", "version": "1.1.0"},
            }
        })),
        "ping" => Some(json!({"jsonrpc": "2.0", "id": req_id, "result": {}})),
        "tools/list" => Some(json!({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": tools_list()},
        })),
        "tools/call" => {
            let tname = params.get("name").and_then(|v| v.as_str()).unwrap_or("");
            let targs = params.get("arguments").cloned().unwrap_or_else(|| json!({}));
            match call_tool(tname, &targs, db_path_override).await {
                Ok(payload) => Some(json!({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{
                            "type": "text",
                            "text": serde_json::to_string_pretty(&payload).unwrap_or_else(|_| payload.to_string()),
                        }],
                        "isError": false,
                    }
                })),
                Err(e) => Some(json!({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": format!("工具执行失败: {e}")}],
                        "isError": true,
                    }
                })),
            }
        }
        _ => Some(json!({
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": format!("Method not found: {method}")},
        })),
    }
}

pub async fn run_mcp_stdio() {
    let stdin = io::stdin();
    let mut stdout = io::stdout();
    for line_res in stdin.lock().lines() {
        let Ok(raw) = line_res else { break };
        let trimmed = raw.trim();
        if trimmed.is_empty() {
            continue;
        }
        let req: Value = match serde_json::from_str(trimmed) {
            Ok(v) => v,
            Err(e) => {
                let err = json!({
                    "jsonrpc": "2.0",
                    "id": Value::Null,
                    "error": {"code": -32700, "message": format!("Parse error: {e}")},
                });
                let _ = writeln!(stdout, "{err}");
                let _ = stdout.flush();
                continue;
            }
        };
        if let Some(resp) = handle_request(&req, None).await {
            let _ = writeln!(stdout, "{resp}");
            let _ = stdout.flush();
        }
    }
}
