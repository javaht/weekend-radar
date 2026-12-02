//! Weekend Radar 轻量 MCP Server（JSON-RPC 2.0 over stdio）。
//! 严格约定：所有调试/错误日志写入 stderr，stdout 仅输出 JSON-RPC 帧。

use chrono::{Datelike, Local};
use serde_json::{json, Value};
use std::io::{self, BufRead, Write};
use std::path::Path;
use std::sync::Arc;

use crate::core::config::{abspath, load_config, normalize_city_name};
use crate::core::genre::{genre_label, genre_of};
use crate::core::geo::{amap_search_url, extract_district, is_indoor_event};
use crate::core::models::{price_tier, Event};
use crate::core::planner::suggest_weekend_combo;
use crate::core::store::Store;
use crate::core::timerange::{event_weekend_dates, parse_date, weekend_groups};
use crate::core::weather::{fetch_city_weather, summarize_weekend_weather};

pub const PROTOCOL_VERSION: &str = "2024-11-05";

pub fn tools_list() -> Value {
    json!([
        {
            "name": "list_weekend_events",
            "description": "按城市、周末序号(W1/W2...)、品类或行政区列出已采集的近期线下活动。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名，如 北京/上海/深圳，默认取配置城市"},
                    "weekend_index": {"type": "integer", "description": "第几个周末（1=本周末，2=下周末，默认 1，0=全部）"},
                    "genre": {"type": "string", "description": "品类 key，如 museum/anime/tech/concert/market/expo"},
                    "district": {"type": "string", "description": "行政区，如 南山区/海淀区"},
                    "free_only": {"type": "boolean", "description": "是否仅返回免费活动"},
                    "limit": {"type": "integer", "description": "最多返回条数，默认 30"}
                }
            }
        },
        {
            "name": "search_events",
            "description": "按关键词、行政区、价格档位检索本地 SQLite 活动库。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string", "description": "活动名/场馆/看点关键词"},
                    "city": {"type": "string", "description": "城市名，默认取配置城市"},
                    "district": {"type": "string", "description": "行政区筛选"},
                    "price_tier": {"type": "string", "description": "free / under100 / mid / high"},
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
                    "limit_runs": {"type": "integer", "description": "统计最近几次运行，默认 10"}
                }
            }
        }
    ])
}

fn ev_dict(ev: &Event, city: &str) -> Value {
    let g = genre_of(&ev.name, &ev.category);
    let dist = if !ev.district.is_empty() {
        ev.district.clone()
    } else {
        extract_district(city, &ev.venue, &ev.note, &ev.name, "")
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

    match name {
        "list_weekend_events" => {
            let store = Store::open(&db_path, stderr_log, 2, &["bili".into()], 2, &def_city)
                .map_err(|e| e.to_string())?;
            let events = store.get_active_events_as_objects(Some(&city));
            let wk_idx = args.get("weekend_index").and_then(|v| v.as_i64()).unwrap_or(1);
            let groups = weekend_groups(today, 30);
            let target_sat = if wk_idx >= 1 && (wk_idx as usize) <= groups.len() {
                Some(groups[(wk_idx as usize) - 1].0)
            } else {
                None
            };
            let genre_f = args.get("genre").and_then(|v| v.as_str());
            let dist_f = args.get("district").and_then(|v| v.as_str());
            let free_only = args.get("free_only").and_then(|v| v.as_bool()).unwrap_or(false);
            let limit = args.get("limit").and_then(|v| v.as_i64()).unwrap_or(30).clamp(1, 100) as usize;
            let yr = today.year();

            let mut out = Vec::new();
            for ev in &events {
                if let Some(sat) = target_sat {
                    let sd = parse_date(&ev.start_date, Some(yr));
                    let ed = parse_date(&ev.end_date, Some(yr)).or(sd);
                    if sd.is_none() || !event_weekend_dates(sd, ed, today, 30).contains(&sat) {
                        continue;
                    }
                }
                let d = ev_dict(ev, &city);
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
                out.push(d);
                if out.len() >= limit {
                    break;
                }
            }
            Ok(json!({
                "city": city,
                "weekend_index": wk_idx,
                "count": out.len(),
                "items": out,
            }))
        }
        "search_events" => {
            let store = Store::open(&db_path, stderr_log, 2, &["bili".into()], 2, &def_city)
                .map_err(|e| e.to_string())?;
            let limit = args.get("limit").and_then(|v| v.as_i64()).unwrap_or(20).clamp(1, 100) as usize;
            let res = store.query_events(
                Some("active"),
                None,
                None,
                None,
                args.get("keyword").and_then(|v| v.as_str()),
                args.get("price_tier").and_then(|v| v.as_str()),
                args.get("district").and_then(|v| v.as_str()),
                None,
                None,
                Some(&city),
                limit,
                0,
            );
            Ok(json!({
                "city": city,
                "total": res["total"],
                "items": res["items"],
            }))
        }
        "get_weekend_weather" => {
            let days = fetch_city_weather(&city).await;
            let groups = weekend_groups(today, 14);
            let w1_dates: Vec<String> = groups
                .first()
                .map(|(_, ds)| ds.iter().map(|d| d.format("%Y-%m-%d").to_string()).collect())
                .unwrap_or_default();
            Ok(json!({
                "city": city,
                "available": !days.is_empty(),
                "this_weekend": summarize_weekend_weather(&w1_dates, &days),
                "days": days,
            }))
        }
        "suggest_weekend_combo" => {
            let events = {
                let store = Store::open(&db_path, stderr_log, 2, &["bili".into()], 2, &def_city)
                    .map_err(|e| e.to_string())?;
                store.get_active_events_as_objects(Some(&city))
            };
            let days = fetch_city_weather(&city).await;
            let groups = weekend_groups(today, 14);
            let w1_dates: Vec<String> = groups
                .first()
                .map(|(_, ds)| ds.iter().map(|d| d.format("%Y-%m-%d").to_string()).collect())
                .unwrap_or_default();
            let w1_weather = summarize_weekend_weather(&w1_dates, &days);
            let plan = suggest_weekend_combo(
                &events,
                &city,
                w1_weather.as_ref(),
                args.get("district").and_then(|v| v.as_str()),
                3,
                args.get("offset").and_then(|v| v.as_i64()).unwrap_or(0).max(0) as usize,
                Some(today),
            );
            serde_json::to_value(plan).map_err(|e| e.to_string())
        }
        "get_source_health" => {
            let store = Store::open(&db_path, stderr_log, 2, &["bili".into()], 2, &def_city)
                .map_err(|e| e.to_string())?;
            let lim = args.get("limit_runs").and_then(|v| v.as_i64()).unwrap_or(10).max(1) as usize;
            let hl = store.get_source_health(lim);
            serde_json::to_value(hl).map_err(|e| e.to_string())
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
