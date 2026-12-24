//! 周末顺路行程推荐与约伴分享卡片生成器。

use chrono::{Datelike, Local, NaiveDate, Weekday};
use serde::Serialize;
use std::collections::{HashMap, HashSet};

use crate::core::genre::{genre_label, genre_of_rich};
use crate::core::geo::{amap_search_url, extract_district, is_indoor_event};
use crate::core::models::{price_anchor, Event};
use crate::core::timerange::{parse_date, weekend_groups};
use crate::core::weather::WeekendWeather;

#[derive(Clone, Debug, Serialize)]
pub struct ComboPlanItem {
    pub id: Option<i64>,
    pub slot: String,
    pub name: String,
    pub short_title: String,
    pub vibe_tags: Vec<String>,
    pub ai_comment: String,
    pub start_date: String,
    pub end_date: String,
    pub venue: String,
    pub district: String,
    pub price: String,
    pub genre: String,
    pub genre_label: String,
    pub indoor: Option<bool>,
    pub url: String,
    pub cover_url: String,
    pub map_url: String,
    pub note: String,
}

#[derive(Clone, Debug, Serialize)]
pub struct ComboPlanResponse {
    pub city: String,
    pub day: String,
    pub date_label: String,
    pub district: String,
    pub districts: Vec<String>,
    pub cross_district: bool,
    pub cross_day: bool,
    pub district_note: String,
    pub weather_summary: String,
    pub weather_tip: String,
    pub budget_hint: String,
    pub items: Vec<ComboPlanItem>,
    pub share_text: String,
}

fn slot_label(index: usize, total: usize, genre: &str) -> &'static str {
    if total <= 1 {
        return "主推场次";
    }
    if total == 2 {
        if index == 0 {
            return "上午 / 白天场";
        }
        return if matches!(genre, "concert" | "theater" | "comedy" | "opera" | "dance") {
            "晚间场"
        } else {
            "下午场"
        };
    }
    match index {
        0 => "上午 / 白天场",
        1 => "下午场",
        _ => "晚间场",
    }
}

fn budget_hint(events: &[Event]) -> String {
    if events.is_empty() {
        return "待定".to_string();
    }
    if events.iter().all(|e| e.is_free == Some(true)) {
        return "全程免费".to_string();
    }
    let mut totals = Vec::new();
    let mut has_unknown = false;
    for e in events {
        if e.is_free == Some(true) {
            continue;
        }
        let anc = price_anchor(&e.price_text);
        if let Ok(v) = anc.parse::<f64>() {
            totals.push(v);
        } else {
            has_unknown = true;
        }
    }
    if totals.is_empty() {
        return "部分收费（价格待核实）".to_string();
    }
    let s = totals.iter().sum::<f64>().round() as i64;
    if has_unknown {
        format!("预计最低 ¥{s}+（另含待核实场次）")
    } else {
        format!("预计人均最低 ¥{s} 起")
    }
}

fn serialize_item(ev: &Event, city: &str, slot: &str) -> ComboPlanItem {
    let genre = genre_of_rich(&ev.name, &ev.venue, &ev.note, &ev.category);
    let dist = extract_district(city, &ev.venue, &ev.note, &ev.name, &ev.district);
    let indoor = is_indoor_event(&ev.name, &ev.venue, genre, &ev.category);
    let price = if ev.is_free == Some(true) {
        "免费".to_string()
    } else if !ev.price_text.is_empty() {
        ev.price_text.clone()
    } else if ev.is_free == Some(false) {
        "收费（待核实）".to_string()
    } else {
        "待核实".to_string()
    };

    ComboPlanItem {
        id: ev.extra.db_id,
        slot: slot.to_string(),
        name: ev.name.clone(),
        short_title: ev.extra.short_title.clone(),
        vibe_tags: ev.extra.vibe_tags.clone(),
        ai_comment: ev.extra.ai_comment.clone(),
        start_date: ev.start_date.clone(),
        end_date: ev.end_date.clone(),
        venue: if ev.venue.is_empty() {
            "地点待定".to_string()
        } else {
            ev.venue.clone()
        },
        district: dist,
        price,
        genre: genre.to_string(),
        genre_label: genre_label(genre).to_string(),
        indoor,
        url: ev.url.clone(),
        cover_url: ev.cover_url.clone(),
        map_url: amap_search_url(city, &ev.venue, &ev.name),
        note: ev.note.clone(),
    }
}

fn short_md(s: &str) -> &str {
    if s.len() >= 10 { &s[5..] } else { s }
}

fn short_date_span(sd: &str, ed: &str) -> String {
    let fs = short_md(sd);
    let fe = short_md(ed);
    if fs.is_empty() {
        String::new()
    } else if fe.is_empty() || fe == fs {
        fs.to_string()
    } else {
        format!("{fs}~{fe}")
    }
}

fn events_cross_day(events: &[Event]) -> bool {
    if events.len() <= 1 {
        return false;
    }
    let yr = Local::now().date_naive().year();
    let mut ranges: Vec<(NaiveDate, NaiveDate)> = Vec::new();
    for ev in events {
        let Some(sd) = parse_date(&ev.start_date, Some(yr)) else { continue };
        let ed = parse_date(&ev.end_date, Some(yr)).unwrap_or(sd).max(sd);
        ranges.push((sd, ed));
    }
    if ranges.len() <= 1 {
        return false;
    }
    let max_start = ranges.iter().map(|r| r.0).max().unwrap();
    let min_end = ranges.iter().map(|r| r.1).min().unwrap();
    max_start > min_end
}

fn build_share_text(
    city: &str,
    date_label: &str,
    district_note: &str,
    weather_summary: &str,
    items: &[ComboPlanItem],
    budget: &str,
    cross_day: bool,
) -> String {
    let dl = if date_label.is_empty() { "本周末" } else { date_label };
    let mut lines = vec![format!("📅 {city}周末约伴行程 · {dl}")];
    if !district_note.is_empty() {
        lines.push(format!("📍 区域：{district_note}"));
    }
    if !weather_summary.is_empty() {
        lines.push(format!("🌤️ 天气：{weather_summary}"));
    }
    if cross_day {
        lines.push("⚠️ 提示：所选活动横跨不同日期，注意确认各自开场时间".into());
    }
    lines.push(String::new());
    for (idx, it) in items.iter().enumerate() {
        let dspan = short_date_span(&it.start_date, &it.end_date);
        let d_tag = if dspan.is_empty() { String::new() } else { format!(" · {dspan}") };
        lines.push(format!("{}. 【{}{}】{}", idx + 1, it.slot, d_tag, it.name));
        let meta: Vec<&str> = [it.district.as_str(), it.venue.as_str(), it.price.as_str()]
            .into_iter()
            .filter(|s| !s.is_empty())
            .collect();
        if !meta.is_empty() {
            lines.push(format!("   {}", meta.join(" ｜ ")));
        }
        if !it.url.is_empty() {
            lines.push(format!("   详情：{}", it.url));
        }
        if !it.map_url.is_empty() {
            lines.push(format!("   导航：{}", it.map_url));
        }
    }
    lines.push(String::new());
    lines.push(format!("💰 预算参考：{budget}"));
    lines.push("要一起吗？回复你想去的那几场～".into());
    lines.join("\n")
}

pub fn build_combo_from_events(
    events: &[Event],
    city: &str,
    date_label: &str,
    weather_info: Option<&WeekendWeather>,
) -> ComboPlanResponse {
    build_combo_with_day(events, city, "all", date_label, weather_info)
}

pub fn build_combo_with_day(
    events: &[Event],
    city: &str,
    day: &str,
    date_label: &str,
    weather_info: Option<&WeekendWeather>,
) -> ComboPlanResponse {
    let mut chosen: Vec<Event> = events.iter().take(4).cloned().collect();
    chosen.sort_by(|a, b| {
        let ga = genre_of_rich(&a.name, &a.venue, &a.note, &a.category);
        let gb = genre_of_rich(&b.name, &b.venue, &b.note, &b.category);
        let ea = if matches!(ga, "concert" | "theater" | "comedy" | "opera" | "dance") { 1 } else { 0 };
        let eb = if matches!(gb, "concert" | "theater" | "comedy" | "opera" | "dance") { 1 } else { 0 };
        a.start_date
            .cmp(&b.start_date)
            .then_with(|| ea.cmp(&eb))
            .then_with(|| a.name.cmp(&b.name))
    });

    let cross_day = events_cross_day(&chosen);
    let total = chosen.len();
    let items: Vec<ComboPlanItem> = chosen
        .iter()
        .enumerate()
        .map(|(i, ev)| {
            let g = genre_of_rich(&ev.name, &ev.venue, &ev.note, &ev.category);
            serialize_item(ev, city, slot_label(i, total, g))
        })
        .collect();

    let mut uniq_dists = Vec::new();
    for it in &items {
        if !it.district.is_empty() && !uniq_dists.contains(&it.district) {
            uniq_dists.push(it.district.clone());
        }
    }

    let missing = items.iter().any(|it| it.district.is_empty());
    let cross_district = uniq_dists.len() > 1;
    let district_note = if missing {
        let prefix = if cross_district { "跨区组合，" } else { "" };
        format!("{prefix}有活动城区待确认，请核实地点与交通时间")
    } else if cross_district {
        format!("跨区组合（{}），注意预留交通时间", uniq_dists.join(" → "))
    } else if total > 1 {
        format!("{}（同区，具体距离与交通时间待确认）", uniq_dists[0])
    } else {
        uniq_dists.first().cloned().unwrap_or_default()
    };

    let weather_summary = weather_info.map(|w| w.summary.clone()).unwrap_or_default();
    let weather_tip = weather_info.map(|w| w.tip.clone()).unwrap_or_default();
    let budget = budget_hint(&chosen);
    let eff_date_label = if !date_label.is_empty() {
        date_label.to_string()
    } else if let Some(first) = chosen.first() {
        if first.start_date.is_empty() {
            "本周末".to_string()
        } else {
            first.start_date.clone()
        }
    } else {
        "本周末".to_string()
    };

    let share_text = build_share_text(
        city,
        &eff_date_label,
        &district_note,
        &weather_summary,
        &items,
        &budget,
        cross_day,
    );

    ComboPlanResponse {
        city: city.to_string(),
        day: day.to_string(),
        date_label: eff_date_label,
        district: if !missing && uniq_dists.len() == 1 {
            uniq_dists[0].clone()
        } else {
            String::new()
        },
        districts: uniq_dists,
        cross_district,
        cross_day,
        district_note,
        weather_summary,
        weather_tip,
        budget_hint: budget,
        items,
        share_text,
    }
}

fn fmt_cn_day(d: NaiveDate) -> String {
    let wd_cn = ["一", "二", "三", "四", "五", "六", "日"];
    format!("{}/{}（{}）", d.month(), d.day(), wd_cn[d.weekday().num_days_from_monday() as usize])
}

pub fn suggest_weekend_combo(
    events: &[Event],
    city: &str,
    weather_info: Option<&WeekendWeather>,
    prefer_district: Option<&str>,
    max_items: usize,
    offset: usize,
    today_opt: Option<NaiveDate>,
) -> ComboPlanResponse {
    suggest_weekend_combo_for_day(
        events,
        city,
        weather_info,
        prefer_district,
        max_items,
        offset,
        today_opt,
        None,
    )
}

#[allow(clippy::too_many_arguments)]
pub fn suggest_weekend_combo_for_day(
    events: &[Event],
    city: &str,
    weather_info: Option<&WeekendWeather>,
    prefer_district: Option<&str>,
    max_items: usize,
    offset: usize,
    today_opt: Option<NaiveDate>,
    target_day: Option<&str>,
) -> ComboPlanResponse {
    let today = today_opt.unwrap_or_else(|| Local::now().date_naive());
    let groups = weekend_groups(today, 14);
    let w1_dates = groups
        .first()
        .map(|(_, ds)| ds.clone())
        .unwrap_or_else(|| vec![today]);
    let yr = today.year();

    let events_on_date = |d: NaiveDate| -> Vec<Event> {
        events
            .iter()
            .filter(|ev| {
                let Some(sd) = parse_date(&ev.start_date, Some(yr)) else {
                    return false;
                };
                let ed = parse_date(&ev.end_date, Some(yr)).unwrap_or(sd).max(sd);
                sd <= d && ed >= d
            })
            .cloned()
            .collect()
    };

    let sat_opt = w1_dates.iter().copied().find(|d| d.weekday() == Weekday::Sat);
    let sun_opt = w1_dates.iter().copied().find(|d| d.weekday() == Weekday::Sun);

    let (chosen_day_code, chosen_date, mut candidates) = match target_day.map(|s| s.trim().to_lowercase()).as_deref() {
        Some("sat") => {
            if let Some(d) = sat_opt.or_else(|| w1_dates.first().copied()) {
                ("sat".to_string(), d, events_on_date(d))
            } else {
                ("sat".to_string(), today, Vec::new())
            }
        }
        Some("sun") => {
            if let Some(d) = sun_opt.or_else(|| w1_dates.last().copied()) {
                ("sun".to_string(), d, events_on_date(d))
            } else {
                ("sun".to_string(), today, Vec::new())
            }
        }
        _ => match (sat_opt, sun_opt) {
            (Some(sat_d), Some(sun_d)) => {
                let sat_evs = events_on_date(sat_d);
                let sun_evs = events_on_date(sun_d);
                if sun_evs.len() > sat_evs.len() {
                    ("sun".to_string(), sun_d, sun_evs)
                } else {
                    ("sat".to_string(), sat_d, sat_evs)
                }
            }
            (Some(d), None) => ("sat".to_string(), d, events_on_date(d)),
            (None, Some(d)) => ("sun".to_string(), d, events_on_date(d)),
            (None, None) => ("sat".to_string(), today, events_on_date(today)),
        },
    };

    let date_label = fmt_cn_day(chosen_date);
    if candidates.is_empty() && target_day.is_none() {
        let w1_start = w1_dates[0];
        let w1_end = *w1_dates.last().unwrap();
        candidates = events
            .iter()
            .filter(|ev| {
                let Some(sd) = parse_date(&ev.start_date, Some(yr)) else { return false };
                let ed = parse_date(&ev.end_date, Some(yr)).unwrap_or(sd).max(sd);
                sd <= w1_end && ed >= w1_start
            })
            .cloned()
            .collect();
    }
    if candidates.is_empty() {
        return build_combo_with_day(&[], city, &chosen_day_code, &date_label, weather_info);
    }

    let rainy = weather_info.map(|w| w.rainy).unwrap_or(false);
    let mut buckets: HashMap<String, Vec<Event>> = HashMap::new();
    for ev in candidates {
        let dist = extract_district(city, &ev.venue, &ev.note, &ev.name, &ev.district);
        let key = if dist.is_empty() {
            "全城通用".to_string()
        } else {
            dist
        };
        buckets.entry(key).or_default().push(ev);
    }

    let score_ev = |ev: &Event| -> f64 {
        let g = genre_of_rich(&ev.name, &ev.venue, &ev.note, &ev.category);
        let ind = is_indoor_event(&ev.name, &ev.venue, g, &ev.category);
        let mut sc = 0.0;
        if ev.category == "C" {
            sc -= 1.5;
        }
        if rainy {
            if ind == Some(true) {
                sc += 4.0;
            } else if ind == Some(false) {
                sc -= 3.5;
            }
        }
        if ev.is_free == Some(true) {
            sc += 2.0;
        } else if let Ok(v) = price_anchor(&ev.price_text).parse::<f64>() {
            if v <= 100.0 {
                sc += 1.2;
            }
        }
        if !ev.url.is_empty() {
            sc += 0.5;
        }
        if !ev.venue.is_empty() && !ev.venue.contains("待核实") && !ev.venue.contains("报名后") {
            sc += 0.8;
        }
        sc
    };

    // 先在桶内按得分排序，修复之前未排序直接取前 4 的 Bug
    for evs in buckets.values_mut() {
        evs.sort_by(|a, b| {
            score_ev(b)
                .partial_cmp(&score_ev(a))
                .unwrap_or(std::cmp::Ordering::Equal)
                .then_with(|| a.start_date.cmp(&b.start_date))
                .then_with(|| a.name.cmp(&b.name))
        });
    }

    let mut ordered_keys: Vec<String> = buckets.keys().cloned().collect();
    ordered_keys.sort_by(|ka, kb| {
        let pa = if prefer_district == Some(ka.as_str()) { 0 } else { 1 };
        let pb = if prefer_district == Some(kb.as_str()) { 0 } else { 1 };
        let ga = if ka != "全城通用" { 0 } else { 1 };
        let gb = if kb != "全城通用" { 0 } else { 1 };
        let sa: f64 = buckets[ka].iter().take(4).map(&score_ev).sum();
        let sb: f64 = buckets[kb].iter().take(4).map(&score_ev).sum();
        pa.cmp(&pb)
            .then_with(|| ga.cmp(&gb))
            .then_with(|| sb.partial_cmp(&sa).unwrap_or(std::cmp::Ordering::Equal))
            .then_with(|| buckets[kb].len().cmp(&buckets[ka].len()))
            .then_with(|| ka.cmp(kb))
    });

    if ordered_keys.is_empty() {
        return build_combo_with_day(&[], city, &chosen_day_code, &date_label, weather_info);
    }

    let mut pool: Vec<Vec<Event>> = Vec::new();
    for k in ordered_keys {
        let evs = buckets.remove(&k).unwrap_or_default();

        let mut picked: Vec<Event> = Vec::new();
        let mut seen_genres: HashSet<&'static str> = HashSet::new();
        for e in &evs {
            let g = genre_of_rich(&e.name, &e.venue, &e.note, &e.category);
            if seen_genres.contains(g) && evs.len() > max_items {
                continue;
            }
            seen_genres.insert(g);
            picked.push(e.clone());
            if picked.len() >= max_items {
                break;
            }
        }
        if picked.len() < max_items {
            for e in &evs {
                if !picked.iter().any(|p| p.name == e.name && p.start_date == e.start_date) {
                    picked.push(e.clone());
                }
                if picked.len() >= max_items {
                    break;
                }
            }
        }
        if !picked.is_empty() {
            pool.push(picked.clone());
        }
        if evs.len() >= max_items + 2 {
            let alt: Vec<Event> = evs.iter().skip(1).take(max_items).cloned().collect();
            if !alt.is_empty() {
                pool.push(alt);
            }
        }
    }

    let chosen = if pool.is_empty() {
        Vec::new()
    } else {
        pool[offset % pool.len()].clone()
    };
    build_combo_with_day(&chosen, city, &chosen_day_code, &date_label, weather_info)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn partial_district_does_not_imply_same_district_or_route() {
        let a = Event { district: "海淀区".into(), ..Default::default() };
        let b = Event { district: "未知城区".into(), ..Default::default() };
        let plan = build_combo_from_events(&[a.clone(), b], "北京", "", None);
        assert!(plan.district.is_empty());
        assert!(plan.district_note.contains("待确认"));
        assert!(!plan.share_text.contains("同区"));
        let plan = build_combo_from_events(&[a.clone(), a], "北京", "", None);
        assert_eq!(plan.district, "海淀区");
        assert!(!plan.district_note.contains("顺路"));
    }
}
