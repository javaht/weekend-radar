//! 离线自测 —— 不联网、不调模型、不需要外部配置。

use chrono::{Datelike, Duration, Local, NaiveDate};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use crate::core::config::{
    abspath, apply_env_and_city, city_concurrency, format_cities_label, is_city_push_allowed,
    llm_concurrency, load_config, resolve_city_list, source_concurrency, CliOverrides,
    OrderedSources, RadarConfig,
};
use crate::core::export::{build_ics, build_ics_with_options, build_rss};
use crate::core::fetch::{Fetcher, LogFn};
use crate::core::genre::{genre_of_rich, GENRES};
use crate::core::geo::{amap_search_url, extract_district, is_indoor_event};
use crate::core::llm::{build_endpoint_url, resolve_provider_config, PostOverrideFn, LLM};
use crate::core::models::{configure_city, normalize_name, price_anchor, venue_same, Event};
use crate::core::planner::{build_combo_from_events, suggest_weekend_combo, suggest_weekend_combo_for_day};
use crate::core::push::{send_with_transport, PushTransport};
use crate::core::render::{
    render, render_health_alert, render_push_markdown, render_text, render_weekend_digest, RenderMeta,
};
use crate::core::store::{DiffReport, SourceStat, Store};
use crate::core::timerange::{
    event_weekend_dates, is_expired, is_weekend, saturday_of, weekend_groups,
};
use crate::core::weather::{fetch_city_weather_with, parse_open_meteo_daily, summarize_weekend_weather};
use crate::mcp;
use crate::pipeline::{
    decide_push, filter_events, merge_events, merge_events_for_city, venue_conflict, EXIT_FAIL,
    EXIT_OK,
};
use crate::server::auth::require_write;
use crate::server::config_io::{split_changes_with_clear, ChangesMap};
use crate::server::scheduler::normalize_item;
use crate::sources::base::{coerce_event, parse_flexible_str};
use crate::sources::fake::FakeSource;
use crate::sources::html_sources::html_to_text_with_base;

fn drop_sqlite(path: &Path) {
    let _ = std::fs::remove_file(path);
    let j = PathBuf::from(format!("{}-journal", path.display()));
    let _ = std::fs::remove_file(j);
}

pub async fn run_self_test(log: &LogFn) -> i32 {
    let mut fails: Vec<String> = Vec::new();
    let mut check = |label: &str, cond: bool, detail: &str| {
        if cond {
            log(&format!("  [PASS] {label}"));
        } else {
            log(&format!("  [FAIL] {label} {detail}"));
            fails.push(label.to_string());
        }
    };

    log("自测: 时间窗口");
    let today = NaiveDate::from_ymd_opt(2026, 10, 27).unwrap();
    check(
        "10/31 是周六",
        is_weekend(NaiveDate::from_ymd_opt(2026, 10, 31).unwrap()),
        "",
    );
    check("10/27 不是周末", !is_weekend(today), "");
    check(
        "周日归属前一天周六",
        saturday_of(NaiveDate::from_ymd_opt(2026, 11, 1).unwrap())
            == NaiveDate::from_ymd_opt(2026, 10, 31),
        "",
    );
    let groups = weekend_groups(today, 30);
    check(
        "30 天窗口内有 4 个周末",
        groups.len() == 4,
        &format!("实际 {}", groups.len()),
    );
    check(
        "11/28 超出 30 天窗口",
        NaiveDate::from_ymd_opt(2026, 11, 28).unwrap() > today + Duration::days(30),
        "",
    );
    let sat_1031 = NaiveDate::from_ymd_opt(2026, 10, 31).unwrap();
    let nov_1 = NaiveDate::from_ymd_opt(2026, 11, 1).unwrap();
    check(
        "11/1 在 10/31 周末组",
        groups
            .iter()
            .find(|(s, _)| *s == sat_1031)
            .is_some_and(|(_, ds)| ds.contains(&nov_1)),
        "",
    );
    check(
        "多日活动命中两个周末",
        event_weekend_dates(
            NaiveDate::from_ymd_opt(2026, 11, 7),
            NaiveDate::from_ymd_opt(2026, 11, 15),
            today,
            30,
        )
        .len()
            == 2,
        "11/7-11/15 应跨 11/7-8 与 11/14-15",
    );
    check(
        "单日活动的周末只算一个",
        event_weekend_dates(
            NaiveDate::from_ymd_opt(2026, 11, 7),
            NaiveDate::from_ymd_opt(2026, 11, 8),
            today,
            30,
        )
        .len()
            == 1,
        "",
    );
    check(
        "已结束识别",
        is_expired(NaiveDate::from_ymd_opt(2026, 9, 1), today),
        "",
    );

    log("自测: 名称归一");
    configure_city("北京");
    check(
        "北京前缀被去掉",
        normalize_name("北京·BACC 动漫游戏嘉年华06") == normalize_name("BACC动漫游戏嘉年华6"),
        &format!(
            "{:?} vs {:?}",
            normalize_name("北京·BACC 动漫游戏嘉年华06"),
            normalize_name("BACC动漫游戏嘉年华6")
        ),
    );
    check(
        "不同活动不被误合并",
        normalize_name("米家only 4.0") != normalize_name("逆转裁判ONLY"),
        "",
    );
    check(
        "营销标签与场馆前缀剥离",
        normalize_name("国家大剧院：【大麦专享】捷杰耶夫音乐会（北京站）")
            == normalize_name("捷杰耶夫音乐会"),
        "",
    );
    check(
        "年份2026不被误伤",
        normalize_name("2026中国国际机床展").contains("2026"),
        "",
    );
    check(
        "场馆别名映射",
        venue_same("国展顺义馆", "中国国际展览中心顺义馆W1展厅"),
        "",
    );

    log("自测: 跨源合并与质量裁决");
    let ev_m1 = Event {
        name: "北京·第三届赤马EDCShowcase".into(),
        start_date: "2026-10-31".into(),
        end_date: "2026-10-31".into(),
        venue: "首钢会展中心".into(),
        price_text: "待核实".into(),
        url: "https://m.bj.bendibao.com/xiuxian/".into(),
        source: "bendibao".into(),
        ..Default::default()
    }
    .finalize();
    let ev_m2 = Event {
        name: "第三届赤马EDCShowcase".into(),
        start_date: "2026-10-31".into(),
        end_date: "2026-11-01".into(),
        venue: "北京首钢会展中心1号馆".into(),
        price_text: "¥168-399".into(),
        url: "https://show.bilibili.com/1006670".into(),
        source: "bili".into(),
        ..Default::default()
    }
    .finalize();
    let m_res = merge_events(vec![ev_m1, ev_m2], log);
    check("跨源单日与多日合并为一条", m_res.len() == 1, "");
    check("合并后日期扩展为最大区间", m_res[0].end_date == "2026-11-01", "");
    check("优质票价胜出", m_res[0].price_text == "¥168-399", "");
    check("直达购票链接胜出", m_res[0].url.contains("bilibili.com"), "");

    let ev_c1 = Event {
        name: "北京·某漫展".into(),
        start_date: "2026-11-07".into(),
        venue: "北京酷车国际汇展中心".into(),
        source: "bendibao".into(),
        ..Default::default()
    }
    .finalize();
    let ev_c2 = Event {
        name: "某漫展".into(),
        start_date: "2026-11-07".into(),
        venue: "北京大红门国际会展中心".into(),
        source: "manzhan".into(),
        ..Default::default()
    }
    .finalize();
    let c_res = merge_events(vec![ev_c1, ev_c2], log);
    check(
        "同名同日不同场馆合并为单条防止SQLite唯一键崩溃",
        c_res.len() == 1,
        &format!("实际 {} 条", c_res.len()),
    );
    check(
        "同名同日不同场馆保留「待核实」冲突标注",
        !c_res[0].extra.venue_conflict.is_empty() && c_res[0].note.contains("待核实"),
        "",
    );

    log("自测: 补年份只作用于缺年份的日期");
    let real_today = Local::now().date_naive();
    let old_iso = (real_today - Duration::days(200)).format("%Y-%m-%d").to_string();
    check(
        "写明年份的旧日期不被加一年",
        parse_flexible_str(&old_iso) == NaiveDate::parse_from_str(&old_iso, "%Y-%m-%d").ok(),
        "",
    );
    let old_md = real_today - Duration::days(100);
    let bumped = parse_flexible_str(&format!("{}/{}", old_md.month(), old_md.day()));
    check(
        "缺年份的日期仍按跨年规则补年",
        bumped.is_some_and(|d| d > real_today - Duration::days(60)),
        "",
    );

    log("自测: 场馆冲突判定");
    check(
        "同场馆带地址不算冲突",
        !venue_conflict(
            "北京酷车国际汇展中心金蝉西路甲1号（地铁七号线南楼梓庄站）",
            "北京酷车国际汇展中心",
        ),
        "",
    );
    check(
        "同场馆加标点不算冲突",
        !venue_conflict("首钢国际会展中心 1 号馆（1+2F）", "首钢国际会展中心1号馆"),
        "",
    );
    check(
        "真不同场馆必须报冲突",
        venue_conflict("北京酷车国际汇展中心", "北京大红门国际会展中心"),
        "",
    );
    check("空场馆不报冲突", !venue_conflict("", "某地"), "");

    log("自测: LLM 措辞波动不应被误判为变更");
    let ev_w1 = Event {
        name: "北京·某同人展".into(),
        start_date: "2026-11-07".into(),
        end_date: "2026-11-08".into(),
        venue: "北京酷车国际汇展中心金蝉西路甲1号（地铁七号线）".into(),
        price_text: "¥80(预售票)¥90(现场票)¥158(VIP票)".into(),
        source: "fake".into(),
        ..Default::default()
    }
    .finalize();
    let ev_w2 = Event {
        name: "北京·某同人展".into(),
        start_date: "2026-11-07".into(),
        end_date: "2026-11-08".into(),
        venue: "酷车国际汇展中心".into(),
        price_text: "¥80-158".into(),
        source: "fake".into(),
        ..Default::default()
    }
    .finalize();
    check(
        "同一活动不同措辞指纹相同",
        ev_w1.fingerprint() == ev_w2.fingerprint(),
        &format!("{} vs {}", ev_w1.fingerprint(), ev_w2.fingerprint()),
    );
    check("同一场馆不同详细度视为相同", venue_same(&ev_w1.venue, &ev_w2.venue), "");
    check("真涨价能识别", price_anchor("¥120起") != price_anchor("¥80起"), "");

    log("自测: 采集→差分→渲染 全链路");
    let tmp_base = abspath("data/_selftest_rust");
    let _ = std::fs::create_dir_all(tmp_base.parent().unwrap());
    let tmp_db = PathBuf::from(format!("{}.sqlite", tmp_base.display()));
    drop_sqlite(&tmp_db);

    let fake = FakeSource::new(None, false);
    let res = fake.fetch();
    check("假源返回事件", res.ok && res.count == 4, "");
    let events = filter_events(merge_events(res.events, log), today, 30, true, &[], None);
    check(
        "已结束活动被过滤",
        events.iter().all(|e| e.name != "假·已结束活动"),
        &format!("剩余 {} 条", events.len()),
    );
    check(
        "C 类保留工作日场次",
        events
            .iter()
            .any(|e| e.category == "C" && e.extra.has_weekend.is_some()),
        "",
    );

    log("自测: 全局城市守卫");
    let ev_bj = Event { name: "北京·技术沙龙".into(), start_date: "2026-11-07".into(), venue: "中关村".into(), ..Default::default() }.finalize();
    let ev_sh = Event { name: "某大会上海站".into(), start_date: "2026-11-07".into(), venue: "上海新国际".into(), ..Default::default() }.finalize();
    let ev_gz = Event { name: "开源大会".into(), start_date: "2026-11-07".into(), venue: "广州保利世贸".into(), ..Default::default() }.finalize();
    let ev_safe = Event { name: "纯本地展会无城市名".into(), start_date: "2026-11-07".into(), venue: "北投购物公园".into(), ..Default::default() }.finalize();
    let filtered_bj = filter_events(
        vec![ev_bj.clone(), ev_sh.clone(), ev_gz.clone(), ev_safe.clone()],
        today,
        30,
        true,
        &[],
        Some("北京"),
    );
    check(
        "外地城市活动被全局城市守卫丢弃",
        filtered_bj.len() == 2
            && !filtered_bj.iter().any(|e| e.name == "某大会上海站")
            && !filtered_bj.iter().any(|e| e.name == "开源大会"),
        "",
    );
    check(
        "本地无城市前缀活动保留",
        filtered_bj.iter().any(|e| e.name == "纯本地展会无城市名")
            && filtered_bj.iter().any(|e| e.name == "北京·技术沙龙"),
        "",
    );

    let ok_stats = vec![SourceStat {
        name: "fake".into(),
        ok: true,
        count: events.len(),
        err: String::new(),
        note: String::new(),
        used_llm: false,
    }];
    let fail_stats = vec![SourceStat {
        name: "fake".into(),
        ok: false,
        count: 0,
        err: "模拟超时".into(),
        note: String::new(),
        used_llm: false,
    }];
    let today_iso = today.format("%Y-%m-%d").to_string();

    let mut store = Store::open(&tmp_db, log.clone(), 2, &[], 2, "").unwrap();
    let d1 = store.apply(&events, &today_iso, true, &ok_stats, "").unwrap();
    check("首轮全部为 NEW", d1.new.len() == events.len(), "");
    let d2 = store.apply(&events, &today_iso, true, &ok_stats, "").unwrap();
    check("次轮无新增", d2.new.is_empty() && d2.changed.is_empty(), "");

    let moved: Vec<Event> = events
        .iter()
        .map(|e| {
            let mut m = e.clone();
            m.venue = "新场馆".into();
            m.source = "fake".into();
            m
        })
        .collect();
    let d3a = store.apply(&moved, &today_iso, false, &fail_stats, "").unwrap();
    check(
        "变更首轮不报（待确认）",
        d3a.changed.is_empty(),
        &format!("实际 {}", d3a.changed.len()),
    );
    check("源失败时不标取消", d3a.gone.is_empty(), "");
    let d3 = store.apply(&moved, &today_iso, false, &fail_stats, "").unwrap();
    check(
        "连续两轮后才报改地址",
        d3.changed.iter().any(|c| c.kind.contains("改地址")),
        "",
    );
    drop(store);
    drop_sqlite(&tmp_db);

    let tmp2 = PathBuf::from(format!("{}.2.sqlite", tmp_base.display()));
    drop_sqlite(&tmp2);
    let mut s2 = Store::open(&tmp2, log.clone(), 2, &["fake".into()], 2, "").unwrap();
    s2.apply(&[ev_w1.clone()], &today_iso, true, &ok_stats, "").unwrap();
    let g1 = s2.apply(&[], &today_iso, true, &ok_stats, "").unwrap();
    check("缺席一轮不判取消", g1.gone.is_empty(), "");
    let g2 = s2.apply(&[], &today_iso, true, &ok_stats, "").unwrap();
    check("缺席两轮才判取消", g2.gone.len() == 1, "");
    drop(s2);
    drop_sqlite(&tmp2);

    let tmp3 = PathBuf::from(format!("{}.3.sqlite", tmp_base.display()));
    drop_sqlite(&tmp3);
    let mut s3 = Store::open(&tmp3, log.clone(), 2, &["bili".into()], 2, "").unwrap();
    let llm_ev = Event {
        name: "北京·某同人展B".into(),
        start_date: "2026-11-14".into(),
        end_date: "2026-11-14".into(),
        venue: "某处".into(),
        price_text: "¥50".into(),
        source: "bendibao".into(),
        ..Default::default()
    }
    .finalize();
    s3.apply(&[llm_ev], &today_iso, true, &ok_stats, "").unwrap();
    let g3 = s3.apply(&[], &today_iso, true, &ok_stats, "").unwrap();
    let g4 = s3.apply(&[], &today_iso, true, &ok_stats, "").unwrap();
    check("LLM 源缺席不判取消", g3.gone.is_empty() && g4.gone.is_empty(), "");
    drop(s3);
    drop_sqlite(&tmp3);

    log("自测: 改期 / 过期归档 / 多源稳定性 / 变更确认 / 复活");
    let make_ev = |start: &str, price: &str, src: &str, srcs: Vec<&str>| -> Event {
        let mut e = Event {
            name: "北京·复测展".into(),
            start_date: start.into(),
            end_date: start.into(),
            venue: "某馆".into(),
            price_text: price.into(),
            source: src.into(),
            ..Default::default()
        };
        e.extra.sources = srcs.into_iter().map(String::from).collect();
        e.finalize()
    };

    let p4 = PathBuf::from(format!("{}.4.sqlite", tmp_base.display()));
    drop_sqlite(&p4);
    let mut s4 = Store::open(&p4, log.clone(), 2, &["bili".into()], 2, "").unwrap();
    s4.apply(&[make_ev("2026-11-07", "¥50", "bili", vec![])], &today_iso, true, &ok_stats, "").unwrap();
    let r1 = s4.apply(&[make_ev("2026-11-14", "¥50", "bili", vec![])], &today_iso, true, &ok_stats, "").unwrap();
    check(
        "改期首轮不报 NEW 也不报变化",
        r1.new.is_empty() && r1.changed.is_empty() && r1.gone.is_empty(),
        "",
    );
    let r2 = s4.apply(&[make_ev("2026-11-14", "¥50", "bili", vec![])], &today_iso, true, &ok_stats, "").unwrap();
    check(
        "改期连续两轮后报「改期」",
        r2.changed.iter().any(|c| c.kind.contains("改期")) && r2.new.is_empty(),
        "",
    );
    let n_rows: i64 = s4.conn.query_row("SELECT COUNT(*) FROM events", [], |r| r.get(0)).unwrap();
    check("改期不会留下重复记录", n_rows == 1, &format!("实际 {n_rows} 行"));
    drop(s4);
    drop_sqlite(&p4);

    let p5 = PathBuf::from(format!("{}.5.sqlite", tmp_base.display()));
    drop_sqlite(&p5);
    let mut s5 = Store::open(&p5, log.clone(), 2, &["bili".into()], 2, "").unwrap();
    s5.apply(&[make_ev("2026-10-28", "¥50", "bili", vec![])], "2026-10-27", true, &ok_stats, "").unwrap();
    s5.apply(&[], "2026-10-30", true, &ok_stats, "").unwrap();
    let r5 = s5.apply(&[], "2026-10-31", true, &ok_stats, "").unwrap();
    let st5: String = s5.conn.query_row("SELECT status FROM events", [], |r| r.get(0)).unwrap();
    check("已结束活动归档为 expired 而不是 gone", st5 == "expired" && r5.gone.is_empty(), "");
    drop(s5);
    drop_sqlite(&p5);

    let p6 = PathBuf::from(format!("{}.6.sqlite", tmp_base.display()));
    drop_sqlite(&p6);
    let mut s6 = Store::open(&p6, log.clone(), 2, &["bili".into()], 2, "").unwrap();
    s6.apply(&[make_ev("2026-11-07", "¥50", "bendibao", vec!["bendibao", "bili"])], &today_iso, true, &ok_stats, "").unwrap();
    s6.apply(&[], &today_iso, true, &ok_stats, "").unwrap();
    let g6 = s6.apply(&[], &today_iso, true, &ok_stats, "").unwrap();
    check("合并后首源非稳定源、但含 bili 时仍参与取消判定", g6.gone.len() == 1, "");
    let back = s6.apply(&[make_ev("2026-11-07", "¥50", "bili", vec![])], &today_iso, true, &ok_stats, "").unwrap();
    let st6: String = s6.conn.query_row("SELECT status FROM events", [], |r| r.get(0)).unwrap();
    check("取消后重新出现的活动被复活为 active", back.new.len() == 1 && st6 == "active", "");
    drop(s6);
    drop_sqlite(&p6);

    let p7 = PathBuf::from(format!("{}.7.sqlite", tmp_base.display()));
    drop_sqlite(&p7);
    let mut s7 = Store::open(&p7, log.clone(), 2, &["bili".into()], 2, "").unwrap();
    s7.apply(&[make_ev("2026-11-07", "¥50", "bili", vec![])], &today_iso, true, &ok_stats, "").unwrap();
    s7.apply(&[make_ev("2026-11-07", "¥60", "bili", vec![])], &today_iso, true, &ok_stats, "").unwrap();
    let r7a = s7.apply(&[make_ev("2026-11-07", "¥70", "bili", vec![])], &today_iso, true, &ok_stats, "").unwrap();
    check("变更来回乱跳不累计确认", r7a.changed.is_empty(), "");
    let r7b = s7.apply(&[make_ev("2026-11-07", "¥70", "bili", vec![])], &today_iso, true, &ok_stats, "").unwrap();
    check("同一新值连续两轮才确认改价", r7b.changed.iter().any(|c| c.kind.contains("改价")), "");
    drop(s7);
    drop_sqlite(&p7);

    log("自测: 截止提醒不连推");
    let mut dl_cfg = RadarConfig::default();
    dl_cfg.set("push", "min_new_changes", "3");
    dl_cfg.set("push", "notify_on_no_change", "false");
    dl_cfg.set("push", "notify_on_source_failure", "true");
    let empty_diff = DiffReport::default();
    let dl_check = |days_left: i64| -> bool {
        let mut e = make_ev("2026-11-07", "¥50", "bili", vec![]);
        e.deadline = (today + Duration::days(days_left)).format("%Y-%m-%d").to_string();
        decide_push(&dl_cfg, &ok_stats, &empty_diff, &[e], today, false).0
    };
    check("截止剩 3 天 / 1 天 / 当天时推送", dl_check(3) && dl_check(1) && dl_check(0), "");
    check("截止剩 2 天 / 4 天时不重复推", !dl_check(2) && !dl_check(4), "");
    check(
        "--force-push 强制触发推送",
        decide_push(&dl_cfg, &ok_stats, &empty_diff, &[], today, true).0,
        "",
    );

    let meta = RenderMeta {
        city: "北京".into(),
        has_baseline: true,
        ..Default::default()
    };
    let text = render(&moved, &weekend_groups(today, 30), today, 30, &d3, &fail_stats, &meta);
    for section in [
        "# 北京周末活动雷达",
        "## 本次抓取统计",
        "## 新增与变化",
        "## 博览会速览",
        "## 截止提醒",
    ] {
        check(&format!("报告含章节 {section}"), text.contains(section), "");
    }
    check("失败源在统计里显示为 ❌", text.contains('❌'), "");

    let text_plain = render_text(&moved, &weekend_groups(today, 30), today, 30, &d3, &fail_stats, &meta);
    for section in [
        "北京周末活动雷达",
        "【本次抓取统计】",
        "【新增与变化】",
        "【博览会速览】",
        "【截止提醒】",
    ] {
        check(&format!("纯文本含章节 {section}"), text_plain.contains(section), "");
    }
    check("纯文本无 Markdown 表格语法", !text_plain.contains("|---|"), "");
    check(
        "纯文本无 Markdown 标题/加粗",
        !text_plain.contains("## ") && !text_plain.contains("**"),
        "",
    );
    check("纯文本无 Markdown 链接", !text_plain.contains("](http"), "");
    check("纯文本含失败源 ❌", text_plain.contains('❌'), "");

    let mut moved_with_url = moved.clone();
    if !moved_with_url.is_empty() {
        moved_with_url[0].url = "https://example.com/event1".into();
    }
    let md_push = render_push_markdown(
        &moved_with_url,
        &weekend_groups(today, 30),
        today,
        30,
        &d3,
        &fail_stats,
        &meta,
    );
    for section in [
        "# 🎯 北京周末活动雷达",
        "### 📊 本次抓取统计",
        "### 🔔 新增与变化",
        "### 🏢 博览会速览",
        "### ⏰ 临近截止提醒",
    ] {
        check(&format!("推送 Markdown 含章节 {section}"), md_push.contains(section), "");
    }
    check("推送 Markdown 无表格语法", !md_push.contains("|---|"), "");
    check("推送 Markdown 含超链接语法", md_push.contains("](http"), "");
    check("推送 Markdown 含失败源 ❌", md_push.contains('❌'), "");

    log("自测: 多城市参数化与预设联动");
    let mut sh_cfg = RadarConfig::default();
    let mut tmpl = OrderedSources::default();
    tmpl.insert("bendibao", "H|on |https://m.bj.bendibao.com/xiuxian/");
    tmpl.insert("douban", "H|on |https://beijing.douban.com/events");
    tmpl.insert("chnmuseum", "H|on |https://www.chnmuseum.cn/zl/");
    tmpl.insert("bili", "J|on |https://show.bilibili.com/api/ticket/project/listV2");
    sh_cfg.sources = tmpl.clone();
    sh_cfg.source_templates = tmpl;
    let ov = CliOverrides {
        city: Some("上海市".into()),
        ..Default::default()
    };
    apply_env_and_city(&mut sh_cfg, Some(&ov));
    check("城市名归一为上海", sh_cfg.get("radar", "city") == "上海", "");
    check(
        "B站与CPP自动切换上海行政区划码 310000",
        sh_cfg.get("extra", "bili_area") == "310000" && sh_cfg.get("extra", "cpp_city") == "310000",
        "",
    );
    // damai_city 现在存的是城市名（或直接写 damaiId 数字），mtop search 用的是 damaiId
    // 而不是天气 cityCode，写天气码会被当成非法 damaiId 查不到数据。
    check(
        "大麦自动切换上海城市名",
        sh_cfg.get("extra", "damai_city") == "上海",
        "",
    );
    check(
        "本地宝与豆瓣 URL 自动切换为上海子域名",
        sh_cfg.sources.get("bendibao").is_some_and(|s| s.contains("m.sh.bendibao.com"))
            && sh_cfg.sources.get("douban").is_some_and(|s| s.contains("shanghai.douban.com")),
        "",
    );
    check(
        "非北京城市自动跳过北京专属场馆源 chnmuseum",
        sh_cfg.sources.get("chnmuseum").is_some_and(|s| s.contains("|off|")),
        "",
    );
    configure_city("上海");
    check(
        "上海活动名称前缀与后缀剥离",
        normalize_name("上海·CP30 同人展（上海站）") == normalize_name("CP30同人展"),
        "",
    );
    check(
        "上海场馆简称映射",
        venue_same("上海新国际", "上海新国际博览中心N1馆"),
        "",
    );
    let mut sh_meta = meta.clone();
    sh_meta.city = "上海".into();
    let sh_report = render(&moved, &weekend_groups(today, 30), today, 30, &d3, &fail_stats, &sh_meta);
    check("报告标题随城市变为上海", sh_report.contains("# 上海周末活动雷达"), "");
    configure_city("北京");

    log("自测: AI Provider 预设与端点拼接");
    let mut ds_cfg = RadarConfig::default();
    ds_cfg.set("llm", "provider", "deepseek");
    ds_cfg.set("llm", "mode", "");
    let (prov, b_url, mode, model_name, _) = resolve_provider_config(&ds_cfg);
    check(
        "DeepSeek 预设自动填充 base_url 与 model",
        prov == "deepseek"
            && b_url.contains("api.deepseek.com")
            && model_name == "deepseek-chat"
            && mode == "openai",
        "",
    );
    check(
        "端点拼接兼容 /v1、/v4 与裸域名",
        build_endpoint_url("http://127.0.0.1:3425", "openai") == "http://127.0.0.1:3425/v1/chat/completions"
            && build_endpoint_url("https://api.deepseek.com/v1", "openai") == "https://api.deepseek.com/v1/chat/completions"
            && build_endpoint_url("https://open.bigmodel.cn/api/paas/v4", "openai") == "https://open.bigmodel.cn/api/paas/v4/chat/completions"
            && build_endpoint_url("https://api.anthropic.com/v1", "anthropic") == "https://api.anthropic.com/v1/messages",
        "",
    );

    log("自测: 7 大渠道轻量 Webhook 模板");
    let captured: Arc<Mutex<Vec<(String, String)>>> = Arc::new(Mutex::new(Vec::new()));
    let cap_clone = captured.clone();
    let fake_transport: PushTransport = Arc::new(move |url: &str, data: &[u8], _ct: &str| {
        let body = String::from_utf8_lossy(data).into_owned();
        cap_clone.lock().unwrap().push((url.to_string(), body));
        Ok((200, r#"{"code":0,"StatusCode":0,"errcode":0,"ok":true}"#.to_string()))
    });

    let mut pcfg = RadarConfig::default();
    for (k, v) in [
        ("pushkey", "PDU_TEST"),
        ("feishu_webhook", "https://open.feishu.cn/open-apis/bot/v2/hook/test"),
        ("feishu_secret", "sec_feishu"),
        ("wecom_key", "wk_test"),
        ("dingtalk_webhook", "https://oapi.dingtalk.com/robot/send?access_token=dt"),
        ("dingtalk_secret", "sec_dt"),
        ("bark_key", "bark_dev_key"),
        ("telegram_bot_token", "123:ABC"),
        ("telegram_chat_id", "999"),
        ("serverchan_sendkey", "SCT12345Txxx"),
    ] {
        pcfg.set("push", k, v);
    }
    let long_body = format!("测试正文 **{}**", "长".repeat(2000));
    for ch in ["pushdeer", "feishu", "wecom", "dingtalk", "telegram", "serverchan"] {
        pcfg.set("push", "channel", ch);
        let r = send_with_transport(&pcfg, "测试标题", &long_body, log, 25, Some(&fake_transport)).await;
        check(&format!("Webhook 渠道 {ch} 发送成功"), r.ok, &r.err);
    }
    let cap_bark = captured.clone();
    let bark_transport: PushTransport = Arc::new(move |url: &str, data: &[u8], _ct: &str| {
        let body = String::from_utf8_lossy(data).into_owned();
        cap_bark.lock().unwrap().push((url.to_string(), body));
        Ok((200, r#"{"code":200,"StatusCode":0}"#.to_string()))
    });
    pcfg.set("push", "channel", "feishu,bark");
    let r_multi = send_with_transport(&pcfg, "多渠道标题", "正文", log, 25, Some(&bark_transport)).await;
    check("多渠道逗号分隔同时发送 (feishu,bark)", r_multi.ok, &r_multi.err);
    {
        let caps = captured.lock().unwrap();
        check(
            "飞书带 sign 签名字段",
            caps.iter().any(|(_, b)| b.contains("\"sign\"")),
            "",
        );
        check(
            "钉钉 URL 带 sign 加签参数",
            caps.iter().any(|(u, _)| u.contains("dingtalk.com") && u.contains("sign=")),
            "",
        );
        check(
            "企微自动字节截断 <=4096 bytes",
            caps.iter()
                .filter(|(u, _)| u.contains("weixin.qq.com"))
                .all(|(_, b)| b.len() <= 4200),
            "",
        );
    }

    log("自测: LLM JSON 数组解析与截断容错");
    let (ok_arr, ok_part) = LLM::parse_json_array(r#"[{"name":"音乐会A","start_date":"2026-11-28"}]"#);
    check(
        "完整 JSON 数组正常解析且未标记截断",
        ok_arr.as_ref().is_some_and(|a| a.len() == 1) && !ok_part,
        "",
    );
    let trunc_raw = r#"[{"name":"音乐会A","start_date":"2026-11-28","venue":"音乐厅"},{"name":"音乐会B","start_date":"2026-11-29"},{"name":"被截断的活动","start_date":"2026-12-0"#;
    let (salv_arr, salv_part) = LLM::parse_json_array(trunc_raw);
    check(
        "被截断未闭合 JSON 数组能抢救前面完整对象并标记截断",
        salv_arr
            .as_ref()
            .is_some_and(|a| a.len() == 2 && a[0]["name"] == "音乐会A" && a[1]["name"] == "音乐会B")
            && salv_part,
        "",
    );
    let (bad_arr, bad_part) = LLM::parse_json_array("not json at all");
    check("纯非 JSON 文本仍返回 None", bad_arr.is_none() && !bad_part, "");

    log("自测: LLM 额度截断的自适应重发");
    let fake_llm = |mode: &str, responder: Arc<dyn Fn(usize, &str, usize) -> Result<(u16, String), String> + Send + Sync>| -> (LLM, Arc<Mutex<Vec<(String, usize)>>>) {
        let seen = Arc::new(Mutex::new(Vec::new()));
        let seen_c = seen.clone();
        let mut c = RadarConfig::default();
        c.set("llm", "base_url", "http://fake-gw");
        c.set("llm", "key", "k");
        c.set("llm", "model", "m");
        c.set("llm", "mode", mode);
        let mut llm = LLM::new(&c, log.clone());
        let ov: PostOverrideFn = Arc::new(move |url: &str, payload: &Value, _hdrs: &[(&str, &str)]| {
            let proto = if url.contains("completions") { "openai" } else { "anthropic" };
            let budget = payload.get("max_tokens").and_then(|v| v.as_u64()).unwrap_or(0) as usize;
            let mut g = seen_c.lock().unwrap();
            g.push((proto.to_string(), budget));
            let n = g.len();
            drop(g);
            responder(n, proto, budget)
        });
        llm.set_post_override(ov);
        (llm, seen)
    };
    let oai = |content: &str, finish: &str| -> Result<(u16, String), String> {
        Ok((200, json!({"choices": [{"message": {"content": content}, "finish_reason": finish}], "model": "m"}).to_string()))
    };
    let anth = |content: &str| -> Result<(u16, String), String> {
        Ok((200, json!({"content": [{"type": "text", "text": content}], "stop_reason": "end_turn", "model": "m"}).to_string()))
    };

    let (m, seen) = fake_llm("openai", Arc::new(move |_, _, _| oai("[]", "stop")));
    let r = m.complete("p", "s").await;
    check(
        "正常完成: 只发 1 次, 用配置额度 8192, 不标记截断",
        r.ok && !r.truncated && *seen.lock().unwrap() == vec![("openai".into(), 8192)] && m.call_count() == 1,
        "",
    );

    let (m, seen) = fake_llm("openai", Arc::new(move |n, _, _| if n == 1 { oai("", "length") } else { oai("完整", "stop") }));
    let r = m.complete("p", "s").await;
    let budgets: Vec<usize> = seen.lock().unwrap().iter().map(|x| x.1).collect();
    check(
        "思考耗尽(正文为空): 放大到 32768 重发并成功",
        r.ok && r.text == "完整" && !r.truncated && budgets == vec![8192, 32768] && m.call_count() == 2,
        "",
    );

    let (m, seen) = fake_llm("openai", Arc::new(move |n, _, _| if n < 4 { oai("", "length") } else { oai("完整", "stop") }));
    let r = m.complete("p", "s").await;
    let budgets: Vec<usize> = seen.lock().unwrap().iter().map(|x| x.1).collect();
    check(
        "连续耗尽: 额度逐级放大 8192→32768→131072→524288",
        r.ok && r.text == "完整" && budgets == vec![8192, 32768, 131072, 524288],
        "",
    );

    let (m, seen) = fake_llm("openai", Arc::new(move |_, _, _| oai("", "length")));
    let r = m.complete("p", "s").await;
    check(
        "一直耗尽: 恰好 1+4 次后失败, 不会无限循环",
        !r.ok && seen.lock().unwrap().len() == 5 && m.call_count() == 5 && r.err.contains("max_tokens=2097152"),
        "",
    );

    let (m, seen) = fake_llm("openai", Arc::new(move |n, _, _| if n == 1 { oai("", "length") } else { Ok((400, "bad".into())) }));
    let r = m.complete("p", "s").await;
    check(
        "首次正文为空且重发被拒: 如实失败(手上没有可保留的正文)",
        !r.ok && seen.lock().unwrap().len() == 2 && r.err.contains("400"),
        "",
    );

    let (m, seen) = fake_llm("openai", Arc::new(move |n, _, _| if n == 1 { oai(r#"[{"name":"a""#, "length") } else { Ok((400, "bad".into())) }));
    let r = m.complete("p", "s").await;
    check(
        "有正文但被截断、重发被拒(400): 保留不完整正文并标记截断, 不整页失败",
        r.ok && r.truncated && r.text == r#"[{"name":"a""# && seen.lock().unwrap().len() == 2,
        "",
    );

    for code in [401u16, 403, 429] {
        let (m, seen) = fake_llm("openai", Arc::new(move |n, _, _| if n == 1 { oai("x", "length") } else { Ok((code, "err".into())) }));
        let r = m.complete("p", "s").await;
        check(
            &format!("有正文但被截断、重发遇真故障 HTTP {code}: 如实失败"),
            !r.ok && seen.lock().unwrap().len() == 2 && r.err.contains(&code.to_string()),
            "",
        );
    }

    let (m, _) = fake_llm("auto", Arc::new(move |_, p, _| if p == "openai" { Ok((502, "bad".into())) } else { anth("备用协议") }));
    let r = m.complete("p", "s").await;
    check(
        "auto: openai 502 回退到另一协议",
        r.ok && r.text == "备用协议" && r.proto == "anthropic",
        "",
    );

    let (m, seen) = fake_llm("auto", Arc::new(move |_, p, _| if p == "openai" { oai("", "length") } else { anth("备用协议") }));
    let r = m.complete("p", "s").await;
    check(
        "auto: openai 5 次全部耗尽后回退到另一协议",
        r.ok && r.proto == "anthropic" && seen.lock().unwrap().len() == 6,
        "",
    );

    let _a = r#"{"name":"活动A","start_date":"2026-11-28"}"#;
    let _b = r#"{"name":"活动B","start_date":"2026-11-29"}"#;
    let full_ab = format!("[{_a},{_b}]");
    let (m, _) = fake_llm("openai", Arc::new(move |n, _, _| if n == 1 { oai("", "length") } else { oai(&full_ab, "stop") }));
    let r = m.extract_events("页面", "s", "2026-11-26", "2026-12-26", "A", "").await;
    check("extract_events: 耗尽后重发拿到完整结果 → 2 条, 无截断", r.ok && r.items.len() == 2 && !r.truncated, "");

    let trunc_ab = format!("[{_a},{_b}");
    let (m, seen) = fake_llm("openai", Arc::new(move |_, _, _| oai(&trunc_ab, "length")));
    let r = m.extract_events("页面", "s", "2026-11-26", "2026-12-26", "A", "").await;
    check(
        "extract_events: 重试用尽仍被截断(只缺收尾括号) → 救回 2 条完整活动",
        r.ok && r.items.len() == 2 && r.truncated && seen.lock().unwrap().len() == 5,
        "",
    );

    let mid_ab = format!(r#"[{_a},{{"name":"活动B","start_"#);
    let (m, _) = fake_llm("openai", Arc::new(move |_, _, _| oai(&mid_ab, "length")));
    let r = m.extract_events("页面", "s", "2026-11-26", "2026-12-26", "A", "").await;
    check(
        "extract_events: 重试用尽仍被截断(断在对象中间) → 只救回 1 条",
        r.ok && r.items.len() == 1 && r.items[0]["name"] == "活动A" && r.truncated,
        "",
    );

    log("自测: 抽取结果内容寻址缓存");
    let cache_path = std::env::temp_dir().join(format!(
        "wr-selftest-extract-cache-{}-{}.json",
        std::process::id(),
        Local::now().timestamp_nanos_opt().unwrap_or(0)
    ));
    let _ = std::fs::remove_file(&cache_path);
    let cache_calls = Arc::new(Mutex::new(0usize));
    let cache_prompts = Arc::new(Mutex::new(Vec::<String>::new()));
    let cached_llm = {
        let mut c = RadarConfig::default();
        c.set("llm", "base_url", "http://fake-gw");
        c.set("llm", "key", "k");
        c.set("llm", "model", "m");
        c.set("llm", "mode", "openai");
        c.set("llm", "extraction_cache", "on");
        c.set(
            "llm",
            "extraction_cache_path",
            cache_path.to_string_lossy().to_string(),
        );
        let mut llm = LLM::new(&c, log.clone());
        let calls_c = cache_calls.clone();
        let prompts_c = cache_prompts.clone();
        let ov: PostOverrideFn = Arc::new(move |_url, payload, _hdrs| {
            *calls_c.lock().unwrap() += 1;
            prompts_c
                .lock()
                .unwrap()
                .push(serde_json::to_string(payload).unwrap_or_default());
            oai(r#"[{"name":"活动A","start_date":"2026-12-05"}]"#, "stop")
        });
        llm.set_post_override(ov);
        llm
    };
    let r1 = cached_llm
        .extract_events("同一页面正文", "s_cache", "2026-11-26", "2026-12-26", "A", "http://x/1")
        .await;
    check(
        "缓存开启：首次未命中走 LLM 且 prompt 使用抽取锚点",
        r1.ok && !r1.from_cache && r1.items.len() == 1 && *cache_calls.lock().unwrap() == 1
            && cache_prompts.lock().unwrap().first().is_some_and(|p| p.contains("抽取锚点") && !p.contains("时间窗口截止")),
        "",
    );
    let r2 = cached_llm
        .extract_events("同一页面正文", "s_cache", "2026-11-27", "2026-12-27", "A", "http://x/1")
        .await;
    check(
        "同月跨日同页命中缓存：不调用 LLM 且 items 一致",
        r2.ok && r2.from_cache && r2.items == r1.items && *cache_calls.lock().unwrap() == 1,
        "",
    );
    let r3 = cached_llm
        .extract_events("页面内容已变化", "s_cache", "2026-11-27", "2026-12-27", "A", "http://x/1")
        .await;
    check(
        "页面内容变化：缓存未命中并重新调用 LLM",
        r3.ok && !r3.from_cache && *cache_calls.lock().unwrap() == 2,
        "",
    );
    let r4 = cached_llm
        .extract_events("同一页面正文", "s_cache", "2026-12-01", "2027-01-01", "A", "http://x/1")
        .await;
    check(
        "跨月锚点变化：重新调用 LLM",
        r4.ok && !r4.from_cache && *cache_calls.lock().unwrap() == 3,
        "",
    );
    {
        let mut c = RadarConfig::default();
        c.set("llm", "base_url", "http://fake-gw");
        c.set("llm", "key", "k");
        c.set("llm", "model", "m");
        c.set("llm", "mode", "openai");
        c.set("llm", "extraction_cache", "on");
        c.set(
            "llm",
            "extraction_cache_path",
            cache_path.to_string_lossy().to_string(),
        );
        let mut llm = LLM::new(&c, log.clone());
        let trunc_calls = Arc::new(Mutex::new(0usize));
        let trunc_calls_c = trunc_calls.clone();
        let partial_json = r#"[{"name":"活动A","start_date":"2026-12-05"},{"name":"截断"#;
        let ov: PostOverrideFn = Arc::new(move |_u, _p, _h| {
            *trunc_calls_c.lock().unwrap() += 1;
            oai(partial_json, "length")
        });
        llm.set_post_override(ov);
        let _ = llm
            .extract_events("截断页面", "s_trunc", "2026-11-26", "2026-12-26", "A", "")
            .await;
        let t2 = llm
            .extract_events("截断页面", "s_trunc", "2026-11-26", "2026-12-26", "A", "")
            .await;
        check(
            "截断/不完整结果不写入缓存：第二次仍重新调用 LLM",
            t2.ok && !t2.from_cache && *trunc_calls.lock().unwrap() >= 2,
            "",
        );
    }
    {
        let before = *cache_calls.lock().unwrap();
        let r5 = cached_llm
            .extract_events_no_cache("同一页面正文", "s_cache", "2026-11-26", "2026-12-26", "A", "http://x/1")
            .await;
        let r6 = cached_llm
            .extract_events_no_cache("同一页面正文", "s_cache", "2026-11-26", "2026-12-26", "A", "http://x/1")
            .await;
        let last_prompt = cache_prompts.lock().unwrap().last().cloned().unwrap_or_default();
        check(
            "手动导入路径不读写抽取缓存，并保留日期窗口 prompt",
            !r5.from_cache && !r6.from_cache
                && *cache_calls.lock().unwrap() == before + 2
                && last_prompt.contains("时间窗口截止"),
            "",
        );
    }
    {
        let (plain, plain_seen) = fake_llm(
            "openai",
            Arc::new(move |_, _, _| oai(r#"[{"name":"活动A","start_date":"2026-12-05"}]"#, "stop")),
        );
        let _ = plain.extract_events("页面", "s_off", "2026-11-26", "2026-12-26", "A", "").await;
        let p2 = plain.extract_events("页面", "s_off", "2026-11-26", "2026-12-26", "A", "").await;
        check(
            "缓存关闭：保持旧行为，每次都会调用 LLM",
            !p2.from_cache && plain_seen.lock().unwrap().len() == 2,
            "",
        );
    }
    let _ = std::fs::remove_file(&cache_path);

    log("自测: 空间维度（行政区提取 / 高德直达 / 室内外判定）");
    check("深圳地标识别到南山区", extract_district("深圳", "深圳·华侨城创意文化园 OCT-LOFT", "", "", "") == "南山区", "");
    check("北京地标识别到海淀区", extract_district("北京", "中关村创业大街", "", "", "") == "海淀区", "");
    check(
        "高频场馆地标补全准确",
        extract_district("北京", "国家自然博物馆", "", "", "") == "东城区"
            && extract_district("北京", "华熙生物·润百颜中心", "", "", "") == "海淀区"
            && extract_district("北京", "今日美术馆2号馆", "", "", "") == "朝阳区"
            && extract_district("北京", "中国园林博物馆", "", "", "") == "丰台区"
            && extract_district("西安", "西安奥体中心体育馆", "", "", "") == "灞桥区",
        "",
    );
    check(
        "伪区名(园区/保税区)不被误抓",
        extract_district("深圳", "坂田生态科技园区", "", "", "") == "龙岗区"
            && extract_district("深圳", "某产业园区A栋", "", "", "").is_empty()
            && extract_district("北京", "", "", "", "朝阳") == "朝阳区"
            && extract_district("北京", "", "", "", "海淀") == "海淀区"
            && extract_district("北京", "", "", "", "丰台") == "丰台区",
        "",
    );
    check(
        "有效场馆生成高德直达链接",
        amap_search_url("深圳", "深圳湾体育中心", "").contains("uri.amap.com/search"),
        "",
    );
    check(
        "模糊占位场馆不生成地图链接",
        amap_search_url("深圳", "报名后可查看详细地址", "").is_empty(),
        "",
    );
    check(
        "博物馆/沙龙判室内，公园赏花判户外",
        is_indoor_event("深圳当代艺术与城市规划馆特展", "当代艺术馆", "museum", "A") == Some(true)
            && is_indoor_event("莲花山公园露营市集", "莲花山公园", "market", "A") == Some(false),
        "",
    );

    log("自测: 周末天气解析、缓存与雨天摘要");
    let fake_meteo = json!({
        "daily": {
            "time": ["2026-10-31", "2026-11-01"],
            "weather_code": [0, 63],
            "temperature_2m_max": [24.2, 18.6],
            "temperature_2m_min": [16.1, 13.4],
            "precipitation_probability_max": [10, 85],
        }
    });
    let w_days = parse_open_meteo_daily(&fake_meteo);
    let w_sum = summarize_weekend_weather(&["2026-10-31".into(), "2026-11-01".into()], &w_days);
    check(
        "天气摘要正确识别周六晴与周日中雨",
        w_sum
            .as_ref()
            .is_some_and(|w| w.rainy && w.summary.contains("☀️") && w.summary.contains("🌧️")),
        "",
    );
    let snow_meteo = json!({
        "daily": {
            "time": ["2026-12-05", "2026-12-06"],
            "weather_code": [71, 73],
            "temperature_2m_max": [6.0, 5.0],
            "temperature_2m_min": [3.0, 0.0],
            "precipitation_probability_max": [70, 80],
        }
    });
    let snow_days = parse_open_meteo_daily(&snow_meteo);
    let snow_sum = summarize_weekend_weather(&["2026-12-05".into(), "2026-12-06".into()], &snow_days);
    check(
        "降雪天气提示使用雨雪文案而非降雨",
        snow_sum
            .as_ref()
            .is_some_and(|w| w.rainy && w.tip.contains("雨雪") && !w.tip.contains("降雨")),
        "",
    );
    let w_cache_file = PathBuf::from(format!("{}.wcache.json", tmp_base.display()));
    let _ = std::fs::remove_file(&w_cache_file);
    let mut calls_w = 0usize;
    let mut mock_fn = |_u: &str| -> Option<Value> {
        calls_w += 1;
        Some(fake_meteo.clone())
    };
    let w1 = fetch_city_weather_with("深圳", Some(&w_cache_file), 5, 10800.0, Some(&mut mock_fn)).await;
    let w2 = fetch_city_weather_with("深圳", Some(&w_cache_file), 5, 10800.0, Some(&mut mock_fn)).await;
    check("天气缓存生效且只触发一次请求", w1.len() == 2 && w2 == w1 && calls_w == 1, "");
    let _ = std::fs::remove_file(&w_cache_file);

    log("自测: 封面图提取 / 长周期 B 类防刷屏 / 全空列折叠 / 周末精选");
    let ev_cov = coerce_event(
        &json!({
            "name": "深圳·某二次元展",
            "start_date": "2026-10-31",
            "venue": "南山会展中心",
            "district": "南山",
            "cover_url": "//i0.hdslb.com/bfs/openplatform/test.jpg",
        }),
        "bili",
        "A",
        "",
    )
    .unwrap();
    check(
        "协议相对封面图自动补全 https",
        ev_cov.cover_url == "https://i0.hdslb.com/bfs/openplatform/test.jpg",
        "",
    );

    let long_b = Event {
        name: "三周硬件共创营".into(),
        start_date: "2026-10-28".into(),
        end_date: "2026-11-20".into(),
        venue: "华侨城 OCT-LOFT".into(),
        category: "B".into(),
        source: "lianpu".into(),
        ..Default::default()
    }
    .finalize();
    let plain_a = Event {
        name: "单日科技沙龙".into(),
        start_date: "2026-10-31".into(),
        venue: "深大".into(),
        category: "B".into(),
        source: "lianpu".into(),
        ..Default::default()
    }
    .finalize();
    let md_clean = render(
        &[long_b, plain_a],
        &weekend_groups(today, 30),
        today,
        30,
        &DiffReport::default(),
        &ok_stats,
        &RenderMeta {
            weather_map: w_days.clone(),
            has_baseline: true,
            ..Default::default()
        },
    );
    check(
        "长周期 B 类活动归入持续展出不跨周刷屏",
        md_clean.contains("## 持续展出中") && md_clean.matches("三周硬件共创营").count() == 1,
        "",
    );
    check(
        "全空实物/截止列自动折叠隐藏",
        !md_clean.contains("实物★") && !md_clean.contains("报名截止⚠️"),
        "",
    );
    check("Markdown 分组头附带周末天气", md_clean.contains("🌧️"), "");

    let outdoor_ev = Event {
        name: "莲花山公园户外市集".into(),
        start_date: "2026-10-31".into(),
        venue: "莲花山公园".into(),
        category: "A".into(),
        ..Default::default()
    }
    .finalize();
    let indoor_ev = Event {
        name: "当代艺术馆特展".into(),
        start_date: "2026-10-31".into(),
        venue: "深圳当代艺术馆".into(),
        category: "A".into(),
        ..Default::default()
    }
    .finalize();
    let digest_md = render_weekend_digest(
        &[outdoor_ev, indoor_ev.clone()],
        &weekend_groups(today, 30),
        today,
        30,
        &RenderMeta {
            city: "深圳".into(),
            ..Default::default()
        },
        &w_days,
        "markdown",
    );
    check(
        "雨天周末精选把室内展排在户外市集之前且附带天气提示",
        digest_md.find("当代艺术馆特展").unwrap_or(99999)
            < digest_md.find("莲花山公园户外市集").unwrap_or(0)
            && digest_md.contains("户外·注意天气"),
        "",
    );

    log("自测: .ics 日历导出 / RSS XML / 顺路行程规划");
    let ics_txt = build_ics(&[indoor_ev.clone()], "深圳", None);
    check(
        "ICS 包含标准 VCALENDAR 与次日 DTEND",
        ics_txt.contains("BEGIN:VCALENDAR")
            && ics_txt.contains("DTSTART;VALUE=DATE:20261031")
            && ics_txt.contains("DTEND;VALUE=DATE:20261101"),
        "",
    );
    let rss_txt = build_rss(&[indoor_ev], "深圳", "http://127.0.0.1:8000");
    check(
        "RSS 2.0 XML 良构且包含活动节点与 CDATA",
        rss_txt.contains("<rss version=\"2.0\"")
            && rss_txt.contains("xmlns:atom=")
            && rss_txt.contains("<![CDATA[")
            && rss_txt.contains("<title>当代艺术馆特展</title>"),
        "",
    );

    let ev_ns1 = Event {
        name: "南山AI黑客松".into(),
        start_date: "2026-10-31".into(),
        venue: "深圳大学".into(),
        district: "南山区".into(),
        is_free: Some(true),
        category: "B".into(),
        ..Default::default()
    }
    .finalize();
    let ev_ns2 = Event {
        name: "南山艺术展".into(),
        start_date: "2026-10-31".into(),
        venue: "华侨城创意园".into(),
        district: "南山区".into(),
        price_text: "¥68".into(),
        category: "A".into(),
        ..Default::default()
    }
    .finalize();
    let ev_ft1 = Event {
        name: "福田脱口秀".into(),
        start_date: "2026-10-31".into(),
        venue: "福田中心区".into(),
        district: "福田区".into(),
        price_text: "¥120".into(),
        category: "A".into(),
        ..Default::default()
    }
    .finalize();
    let combo = suggest_weekend_combo(
        &[ev_ns1.clone(), ev_ns2, ev_ft1.clone()],
        "深圳",
        w_sum.as_ref(),
        None,
        3,
        0,
        Some(today),
    );
    check(
        "顺路推荐优先聚合南山区同区组合并生成约伴文案",
        combo.district == "南山区"
            && combo.items.len() == 2
            && combo.share_text.contains("南山AI黑客松"),
        "",
    );
    let manual_combo = build_combo_from_events(&[ev_ns1.clone(), ev_ft1], "深圳", "", w_sum.as_ref());
    check("跨区自选组合给出跨区交通提示", manual_combo.cross_district, "");

    log("自测: 源健康统计 / 双类型定时 / MCP JSON-RPC 协议");
    let p8 = PathBuf::from(format!("{}.8.sqlite", tmp_base.display()));
    drop_sqlite(&p8);
    let mut s8 = Store::open(&p8, log.clone(), 2, &["bili".into()], 2, "深圳").unwrap();
    let h_stats = vec![
        SourceStat { name: "bili".into(), ok: true, count: 10, err: String::new(), note: String::new(), used_llm: false },
        SourceStat { name: "manzhan".into(), ok: true, count: 0, err: String::new(), note: String::new(), used_llm: false },
    ];
    for _ in 0..3 {
        s8.apply(&[ev_ns1.clone()], &today_iso, true, &h_stats, "深圳").unwrap();
    }
    let hl = s8.get_source_health(5);
    let mz = hl.sources.iter().find(|x| x.name == "manzhan");
    check(
        "连续 3 轮 0 产出触发 warn_zero 预警",
        mz.is_some_and(|x| x.zero_streak == 3 && x.warn_zero),
        "",
    );
    drop(s8);
    drop_sqlite(&p8);

    let s_run = normalize_item(&json!({"mode": "daily", "time": "09:00", "city": "深圳"}), None);
    let s_dig = normalize_item(&json!({"mode": "weekly", "time": "20:00", "weekdays": [4], "city": "深圳", "task_type": "digest"}), None);
    check(
        "定时任务支持默认 run 与 digest 双类型",
        s_run.task_type == "run" && s_dig.task_type == "digest",
        "",
    );

    let init_r = mcp::handle_request(&json!({"jsonrpc": "2.0", "id": 1, "method": "initialize"}), None).await;
    let list_r = mcp::handle_request(&json!({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}), None).await;
    let notif_r = mcp::handle_request(&json!({"jsonrpc": "2.0", "method": "notifications/initialized"}), None).await;
    check(
        "MCP 协议 initialize / tools/list / notification 符合规范",
        init_r.is_some_and(|v| v["result"]["serverInfo"]["name"] == "weekend-radar")
            && list_r.is_some_and(|v| v["result"]["tools"].as_array().is_some_and(|a| a.len() == 5))
            && notif_r.is_none(),
        "",
    );

    let _unused: BTreeMap<String, String> = BTreeMap::new();
    let _unused2: HashMap<String, String> = HashMap::new();
    let _ = load_config(None);

    log("自测: P0/P1 新增能力回归校验");
    let raw_html = r#"<html><body><nav><a href="/home">首页</a></nav><div><a href="/ev/42"><img src="/img/p.jpg"/>国博秋日特展</a><img src="/logo.png"/></div></body></html>"#;
    let extracted_txt = html_to_text_with_base(raw_html, "https://example.com/list");
    check(
        "HTML 保留绝对活动详情链接与封面图并过滤噪音图",
        extracted_txt.contains("[国博秋日特展](https://example.com/ev/42)")
            && extracted_txt.contains("[img:https://example.com/img/p.jpg]")
            && !extracted_txt.contains("logo.png"),
        &extracted_txt,
    );

    check(
        "品类规则修正（音乐剧归theater / AI加词边界 / 不再兜底museum）",
        genre_of_rich("经典音乐剧《猫》", "", "", "A") == "theater"
            && genre_of_rich("Shanghai Cocktail Fair", "", "", "A") == "other"
            && genre_of_rich("周末美食嘉年华", "", "", "A") == "market"
            && genre_of_rich("少儿亲子绘本展", "", "", "A") == "family"
            && genre_of_rich("当代新展", "上海当代美术馆", "", "A") == "museum",
        "",
    );
    check(
        "技术大会/峰会优先归为 tech，泛商业大会仍归 expo",
        genre_of_rich("2026 非凡大赏 · AI 创造者大会", "", "", "B") == "tech"
            && genre_of_rich("第十五届全球软件案例研究峰会", "", "", "B") == "tech"
            && genre_of_rich("2026 YSS 国际青年创新大会", "", "", "B") == "expo",
        "",
    );
    let mut tech_only_cfg = RadarConfig::default();
    tech_only_cfg.set("push", "min_new_changes", "3");
    tech_only_cfg.set("push", "notify_on_no_change", "false");
    tech_only_cfg.set("push", "notify_on_source_failure", "true");
    tech_only_cfg.set(
        "push",
        "disabled_genres",
        "expo=off,anime=off,museum=off,concert=off,dance=off,theater=off,opera=off,comedy=off,market=off,family=off,festival=off,sports=off,other=off",
    );
    let anime_diff = DiffReport {
        new: vec![
            Event { name: "北京·蔚蓝档案only".into(), start_date: "2026-12-12".into(), category: "A".into(), source: "cpp".into(), ..Default::default() }.finalize(),
            Event { name: "北京·型月Only".into(), start_date: "2026-12-12".into(), category: "A".into(), source: "cpp".into(), ..Default::default() }.finalize(),
            Event { name: "北京·米家同人only".into(), start_date: "2026-12-12".into(), category: "A".into(), source: "cpp".into(), ..Default::default() }.finalize(),
        ],
        ..Default::default()
    };
    let artron_fail_stats = vec![
        SourceStat { name: "oschina".into(), ok: true, count: 1, err: String::new(), note: String::new(), used_llm: false },
        SourceStat { name: "artron".into(), ok: false, count: 0, err: "timeout".into(), note: String::new(), used_llm: false },
    ];
    let oschina_fail_stats = vec![
        SourceStat { name: "oschina".into(), ok: false, count: 0, err: "timeout".into(), note: String::new(), used_llm: false },
        SourceStat { name: "artron".into(), ok: true, count: 5, err: String::new(), note: String::new(), used_llm: false },
    ];
    let tech_diff = DiffReport {
        new: vec![
            Event { name: "北京 DevFest".into(), start_date: "2026-12-12".into(), category: "B".into(), source: "lianpu".into(), ..Default::default() }.finalize(),
            Event { name: "开源黑客松".into(), start_date: "2026-12-12".into(), category: "B".into(), source: "oschina".into(), ..Default::default() }.finalize(),
            Event { name: "AI 开发者沙龙".into(), start_date: "2026-12-12".into(), category: "B".into(), source: "csdn".into(), ..Default::default() }.finalize(),
        ],
        ..Default::default()
    };
    check(
        "仅启用 tech 时：非技术新增与非技术源失败均不触发推送，仅 tech 源/活动触发",
        !decide_push(&tech_only_cfg, &ok_stats, &anime_diff, &[], today, false).0
            && !decide_push(&tech_only_cfg, &artron_fail_stats, &empty_diff, &[], today, false).0
            && decide_push(&tech_only_cfg, &oschina_fail_stats, &empty_diff, &[], today, false).0
            && decide_push(&tech_only_cfg, &ok_stats, &tech_diff, &[], today, false).0,
        "",
    );
    check("品类目录包含 family", GENRES.iter().any(|(k, _)| *k == "family"), "");
    check(
        "票价锚点排除天数与满减数字",
        price_anchor("2日通票168元") == "168.00"
            && price_anchor("满100减20 门票88元") == "88.00",
        "",
    );
    let fp_shunyi = Event { name: "某大会".into(), start_date: "2026-12-05".into(), venue: "中国国际展览中心顺义馆".into(), ..Default::default() }.finalize();
    let fp_chaoyang = Event { name: "某大会".into(), start_date: "2026-12-05".into(), venue: "中国国际展览中心朝阳馆".into(), ..Default::default() }.finalize();
    check("分馆变更指纹不同", fp_shunyi.fingerprint() != fp_chaoyang.fingerprint(), "");

    let p9 = PathBuf::from(format!("{}.9.sqlite", tmp_base.display()));
    drop_sqlite(&p9);
    let mut s9 = Store::open(&p9, log.clone(), 2, &["bili".into()], 2, "北京")
        .unwrap()
        .with_stable_confirm(1);
    let mix_stats_ok = vec![
        SourceStat { name: "bili".into(), ok: true, count: 1, err: String::new(), note: String::new(), used_llm: false },
        SourceStat { name: "onezh".into(), ok: false, count: 0, err: "timeout".into(), note: String::new(), used_llm: false },
    ];
    let fut_day = (real_today + Duration::days(2)).format("%Y-%m-%d").to_string();
    let ev_bili = Event { name: "未来B站展".into(), start_date: fut_day.clone(), venue: "某馆".into(), source: "bili".into(), ..Default::default() }.finalize();
    s9.apply(&[ev_bili.clone()], &real_today.format("%Y-%m-%d").to_string(), false, &mix_stats_ok, "北京").unwrap();
    s9.apply(&[], &real_today.format("%Y-%m-%d").to_string(), false, &mix_stats_ok, "北京").unwrap();
    let g_indep = s9.apply(&[], &real_today.format("%Y-%m-%d").to_string(), false, &mix_stats_ok, "北京").unwrap();
    check("单源独立取消：onezh 失败不影响 bili 正常判取消", g_indep.gone.len() == 1, "");

    let past_ev = Event { name: "已过期老活动".into(), start_date: "2024-01-01".into(), end_date: "2024-01-02".into(), source: "bili".into(), ..Default::default() }.finalize();
    s9.insert_manual_event(&past_ev, "2024-01-01", "北京").unwrap();
    check(
        "读路径默认过滤已过期活动",
        s9.get_active_events_as_objects(Some("北京")).iter().all(|e| e.name != "已过期老活动"),
        "",
    );
    drop(s9);
    drop_sqlite(&p9);

    let alert_md = render_health_alert("北京", &mix_stats_ok, None, today);
    check(
        "健康告警独立模板置顶展示失败源与错误原因",
        alert_md.contains("健康告警") && alert_md.contains("onezh") && alert_md.contains("timeout"),
        "",
    );

    let ics_opt = build_ics_with_options(&[ev_ns1.clone()], &[ev_bili.clone()], "深圳", None, true, 1);
    check(
        "ICS 含 VTIMEZONE / REFRESH-INTERVAL / VALARM / STATUS:CANCELLED",
        ics_opt.contains("BEGIN:VTIMEZONE")
            && ics_opt.contains("REFRESH-INTERVAL")
            && ics_opt.contains("BEGIN:VALARM")
            && ics_opt.contains("STATUS:CANCELLED"),
        "",
    );

    let sat_only = Event { name: "仅周六市集".into(), start_date: "2026-10-31".into(), venue: "南山区A".into(), district: "南山区".into(), ..Default::default() }.finalize();
    let sun_only = Event { name: "仅周日演出".into(), start_date: "2026-11-01".into(), venue: "南山区B".into(), district: "南山区".into(), ..Default::default() }.finalize();
    let sat_plan = suggest_weekend_combo_for_day(&[sat_only.clone(), sun_only.clone()], "深圳", None, None, 3, 0, Some(today), Some("sat"));
    check("单日排程周六不包含仅周日活动", sat_plan.items.iter().all(|i| i.name != "仅周日演出"), "");
    let cross_plan = build_combo_from_events(&[sat_only, sun_only], "深圳", "", None);
    check("跨天手动组合标注 cross_day", cross_plan.cross_day, "");

    let mut chg_map = ChangesMap::new();
    let mut llm_map = BTreeMap::new();
    llm_map.insert("key".to_string(), String::new());
    chg_map.insert("llm".to_string(), llm_map);
    let (_, priv_skip) = split_changes_with_clear(&chg_map, Path::new("/nonexistent.local.ini"), &std::collections::HashSet::new());
    check("敏感字段空串不触发覆写清空", !priv_skip.contains_key("llm"), "");

    std::env::set_var("RADAR_SERVE_PORT", "8765");
    let mut hm = axum::http::HeaderMap::new();
    hm.insert("origin", "http://127.0.0.1:8765".parse().unwrap());
    check("动态端口 8765 本机 Origin 放行", require_write(&hm).is_ok(), "");
    std::env::remove_var("RADAR_SERVE_PORT");

    let mut hm_same = axum::http::HeaderMap::new();
    hm_same.insert("origin", "https://radar.example.com".parse().unwrap());
    hm_same.insert("host", "radar.example.com".parse().unwrap());
    check("同源域名写请求放行", require_write(&hm_same).is_ok(), "");

    let p_mcp = PathBuf::from(format!("{}.mcp.sqlite", tmp_base.display()));
    drop_sqlite(&p_mcp);
    let s_mcp = Store::open(&p_mcp, log.clone(), 2, &["bili".into()], 2, "北京").unwrap();
    drop(s_mcp);
    let search_r = mcp::handle_request(
        &json!({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "search_events", "arguments": {"city": "北京"}}}),
        Some(&p_mcp),
    )
    .await;
    drop_sqlite(&p_mcp);
    check(
        "MCP search_events 返回 meta 新鲜度字段",
        search_r.is_some_and(|v| v["result"]["content"][0]["text"].as_str().unwrap_or("").contains("available_cities")),
        "",
    );

    log("自测: 多城市批量采集解析、推送城市白名单与多城定时任务");
    let all_resolved = resolve_city_list(&["all".into()], "北京");
    check(
        "all 解析出 13 座预设城市",
        all_resolved.len() == 13 && all_resolved.contains(&"北京".to_string()) && all_resolved.contains(&"长沙".to_string()),
        "",
    );
    let mix_resolved = resolve_city_list(&["北京, 上海市、深圳".into()], "北京");
    check(
        "混合分隔符多城市名归一化且保序",
        mix_resolved == vec!["北京", "上海", "深圳"],
        "",
    );
    check(
        "城市列表摘要标签正确",
        format_cities_label(&["北京".into()]) == "北京"
            && format_cities_label(&["北京".into(), "上海".into()]) == "北京、上海"
            && format_cities_label(&["北京".into(), "上海".into(), "广州".into(), "深圳".into()]) == "北京、上海 等 4 城"
            && format_cities_label(&all_resolved) == "全部 13 城",
        "",
    );

    let mut wl_cfg = RadarConfig::default();
    check(
        "默认配置包含 push.push_cities 键",
        wl_cfg.sections.get("push").is_some_and(|m| m.contains_key("push_cities")),
        "",
    );
    wl_cfg.set("push", "push_cities", "");
    check("空推送白名单放行任意城市", is_city_push_allowed(&wl_cfg, "杭州"), "");
    wl_cfg.set("push", "push_cities", "北京,深圳");
    check(
        "指定推送白名单仅放行配置城市",
        is_city_push_allowed(&wl_cfg, "北京")
            && is_city_push_allowed(&wl_cfg, "深圳市")
            && !is_city_push_allowed(&wl_cfg, "杭州"),
        "",
    );
    wl_cfg.set("push", "push_cities", "none");
    check("push_cities=none 禁止推送", !is_city_push_allowed(&wl_cfg, "北京"), "");

    let sch_legacy = normalize_item(&json!({"city": "北京", "time": "09:00", "mode": "daily"}), None);
    let sch_multi = normalize_item(
        &json!({"cities": ["北京", "上海"], "push_cities": ["北京"], "dry_run": false, "time": "09:00", "mode": "daily"}),
        None,
    );
    check(
        "定时任务向后兼容单城并支持多城与推送白名单",
        sch_legacy.cities == vec!["北京"]
            && sch_legacy.eff_city == "北京"
            && sch_multi.cities == vec!["北京", "上海"]
            && sch_multi.eff_city == "北京、上海"
            && sch_multi.push_cities == vec!["北京"]
            && !sch_multi.dry_run,
        "",
    );

    log("自测: 多城市并发保护（配置夹紧 / 无全局串城 / SQLite 并发写 / 按域名限频）");
    let mut conc_cfg = RadarConfig::default();
    check(
        "默认配置含 city_concurrency / llm.concurrency / source_concurrency / extraction_cache",
        conc_cfg.sections.get("radar").is_some_and(|m| m.contains_key("city_concurrency"))
            && conc_cfg.sections.get("llm").is_some_and(|m| m.contains_key("concurrency"))
            && conc_cfg.sections.get("llm").is_some_and(|m| m.contains_key("extraction_cache"))
            && conc_cfg.sections.get("fetch").is_some_and(|m| m.contains_key("source_concurrency")),
        "",
    );
    conc_cfg.set("radar", "city_concurrency", "99");
    conc_cfg.set("llm", "concurrency", "0");
    conc_cfg.set("fetch", "source_concurrency", "99");
    check(
        "并发上限安全夹紧（city/llm 1..=6，source 1..=12）",
        city_concurrency(&conc_cfg) == 6
            && llm_concurrency(&conc_cfg) == 1
            && source_concurrency(&conc_cfg) == 12,
        "",
    );

    let (m_bj, m_sh) = tokio::join!(
        async {
            let e1 = Event {
                name: "北京·动漫展".into(),
                start_date: "2026-11-07".into(),
                venue: "国展顺义馆".into(),
                ..Default::default()
            }
            .finalize();
            merge_events_for_city(vec![e1], "北京", &log)
        },
        async {
            let e2 = Event {
                name: "上海·动漫展（上海站）".into(),
                start_date: "2026-11-07".into(),
                venue: "上海新国际".into(),
                ..Default::default()
            }
            .finalize();
            merge_events_for_city(vec![e2], "上海", &log)
        }
    );
    check(
        "多城市并发 merge_events_for_city 互不串城",
        m_bj.len() == 1
            && m_sh.len() == 1
            && m_bj[0].extra.city == "北京"
            && m_sh[0].extra.city == "上海"
            && m_sh[0].name_norm_for_city("上海") == "动漫展",
        "",
    );

    let p_conc = PathBuf::from(format!("{}.conc.sqlite", tmp_base.display()));
    drop_sqlite(&p_conc);
    // 先初始化一次 schema，再 4 个 tokio 任务同时打开连接并发写入不同城市
    let _init_store = Store::open(&p_conc, log.clone(), 2, &["bili".into()], 1, "北京").unwrap();
    drop(_init_store);
    let mut db_tasks = Vec::new();
    for c_name in ["北京", "上海", "广州", "深圳"] {
        let p_c = p_conc.clone();
        let l_c = log.clone();
        let cname = c_name.to_string();
        let fut_d = fut_day.clone();
        let today_c = today_iso.clone();
        let stats_c = ok_stats.clone();
        db_tasks.push(tokio::spawn(async move {
            let mut st = Store::open(&p_c, l_c, 2, &["bili".into()], 1, &cname).map_err(|e| e.to_string())?;
            let ev = Event {
                name: format!("{cname}并发测试活动"),
                start_date: fut_d,
                venue: format!("{cname}中心场馆"),
                source: "bili".into(),
                ..Default::default()
            }
            .finalize();
            st.apply(&[ev], &today_c, true, &stats_c, &cname)
                .map_err(|e| e.to_string())
        }));
    }
    let mut db_all_ok = true;
    for t in db_tasks {
        if !matches!(t.await, Ok(Ok(_))) {
            db_all_ok = false;
        }
    }
    let verify_store = Store::open(&p_conc, log.clone(), 2, &["bili".into()], 1, "北京").unwrap();
    let city_counts = verify_store.get_city_active_counts();
    drop(verify_store);
    drop_sqlite(&p_conc);
    check(
        "4 个并发写库任务无 SQLITE_BUSY 且 4 城均成功入库",
        db_all_ok
            && ["北京", "上海", "广州", "深圳"]
                .iter()
                .all(|c| city_counts.get(*c).copied().unwrap_or(0) == 1),
        "",
    );

    let tf_fetcher = Fetcher::new(0.25, 5.0, 1, 1.0, vec![], log.clone());
    let t_same0 = std::time::Instant::now();
    tokio::join!(
        tf_fetcher.throttle_for_url("https://same-host.test/a"),
        tf_fetcher.throttle_for_url("https://same-host.test/b")
    );
    let same_elapsed = t_same0.elapsed().as_secs_f64();
    let t_diff0 = std::time::Instant::now();
    tokio::join!(
        tf_fetcher.throttle_for_url("https://host-a.test/1"),
        tf_fetcher.throttle_for_url("https://host-b.test/1")
    );
    let diff_elapsed = t_diff0.elapsed().as_secs_f64();
    check(
        "按域名限频：同域名并发串行间隔、不同域名并发不阻塞",
        same_elapsed >= 0.20 && diff_elapsed < 0.18,
        &format!("same={same_elapsed:.3}s diff={diff_elapsed:.3}s"),
    );

    println!();
    if fails.is_empty() {
        log("自测全部通过");
        EXIT_OK
    } else {
        log(&format!("自测失败 {} 项: {}", fails.len(), fails.join(", ")));
        EXIT_FAIL
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::core::fetch::default_log;

    #[tokio::test]
    async fn offline_suite_passes() {
        let log = default_log();
        assert_eq!(run_self_test(&log).await, EXIT_OK);
    }
}
