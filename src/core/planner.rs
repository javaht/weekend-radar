//! 周末顺路行程推荐与约伴分享卡片生成器。

use chrono::{Datelike, Local, NaiveDate};
use serde::Serialize;
use std::collections::{HashMap, HashSet};

use crate::core::genre::{genre_label, genre_of};
use crate::core::geo::{amap_search_url, extract_district, is_indoor_event};
use crate::core::models::{price_anchor, Event};
use crate::core::timerange::{parse_date, weekend_groups};
use crate::core::weather::WeekendWeather;

#[derive(Clone, Debug, Serialize)]
pub struct ComboPlanItem {
    pub id: Option<i64>,
    pub slot: String,
    pub name: String,
    pub start_date: String,
    pub end_date: String,
    pub venue: String,
    pub district: String,
    pub price: String,
    pub genre: String,
    pub genre_label: String,
    pub indoor: Option<bool>,
    pub url: String,
    pub map_url: String,
    pub note: String,
}

#[derive(Clone, Debug, Serialize)]
pub struct ComboPlanResponse {
    pub city: String,
    pub date_label: String,
    pub district: String,
    pub districts: Vec<String>,
    pub cross_district: bool,
    pub district_note: String,
    pub weather_summary: String,
    pub weather_tip: String,
    pub budget_hint: String,
    pub items: Vec<ComboPlanItem>,
    pub share_text: String,
}

fn slot_label(index: usize, total: usize, genre: &str) -> &'static str {
    if total <= 1 {
        return "全天 / 主场";
    }
    if total == 2 {
        if index == 0 {
            return "上午 · 10:00";
        }
        return if matches!(genre, "concert" | "theater" | "comedy" | "opera" | "dance") {
            "晚上 · 19:00"
        } else {
            "下午 · 14:30"
        };
    }
    match index {
        0 => "上午 · 10:00",
        1 => "下午 · 14:30",
        _ => "晚间 · 19:00",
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
    let genre = genre_of(&ev.name, &ev.category);
    let dist = if !ev.district.is_empty() {
        ev.district.clone()
    } else {
        extract_district(city, &ev.venue, &ev.note, &ev.name, "")
    };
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
        map_url: amap_search_url(city, &ev.venue, &ev.name),
        note: ev.note.clone(),
    }
}

fn build_share_text(
    city: &str,
    date_label: &str,
    district_note: &str,
    weather_summary: &str,
    items: &[ComboPlanItem],
    budget: &str,
) -> String {
    let dl = if date_label.is_empty() { "本周末" } else { date_label };
    let mut lines = vec![format!("📅 {city}周末约伴行程 · {dl}")];
    if !district_note.is_empty() {
        lines.push(format!("📍 区域：{district_note}"));
    }
    if !weather_summary.is_empty() {
        lines.push(format!("🌤️ 天气：{weather_summary}"));
    }
    lines.push(String::new());
    for (idx, it) in items.iter().enumerate() {
        lines.push(format!("{}. 【{}】{}", idx + 1, it.slot, it.name));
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
    let mut chosen: Vec<Event> = events.iter().take(4).cloned().collect();
    chosen.sort_by(|a, b| {
        let ga = genre_of(&a.name, &a.category);
        let gb = genre_of(&b.name, &b.category);
        let ea = if matches!(ga, "concert" | "theater" | "comedy" | "opera" | "dance") { 1 } else { 0 };
        let eb = if matches!(gb, "concert" | "theater" | "comedy" | "opera" | "dance") { 1 } else { 0 };
        ea.cmp(&eb)
            .then_with(|| a.start_date.cmp(&b.start_date))
            .then_with(|| a.name.cmp(&b.name))
    });

    let total = chosen.len();
    let items: Vec<ComboPlanItem> = chosen
        .iter()
        .enumerate()
        .map(|(i, ev)| serialize_item(ev, city, slot_label(i, total, genre_of(&ev.name, &ev.category))))
        .collect();

    let mut uniq_dists = Vec::new();
    for it in &items {
        if !it.district.is_empty() && !uniq_dists.contains(&it.district) {
            uniq_dists.push(it.district.clone());
        }
    }

    let (district_note, cross_district) = if uniq_dists.len() == 1 {
        (format!("{}（同区顺路，无需跨城折腾）", uniq_dists[0]), false)
    } else if uniq_dists.len() > 1 {
        (
            format!("跨区组合（{}），注意预留交通时间", uniq_dists.join(" → ")),
            true,
        )
    } else {
        (String::new(), false)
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
    );

    ComboPlanResponse {
        city: city.to_string(),
        date_label: eff_date_label,
        district: if uniq_dists.len() == 1 {
            uniq_dists[0].clone()
        } else {
            String::new()
        },
        districts: uniq_dists,
        cross_district,
        district_note,
        weather_summary,
        weather_tip,
        budget_hint: budget,
        items,
        share_text,
    }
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
    let today = today_opt.unwrap_or_else(|| Local::now().date_naive());
    let groups = weekend_groups(today, 14);
    let w1_dates = groups
        .first()
        .map(|(_, ds)| ds.clone())
        .unwrap_or_else(|| vec![today]);
    let w1_start = w1_dates[0];
    let w1_end = *w1_dates.last().unwrap();
    let wd_cn = ["一", "二", "三", "四", "五", "六", "日"];
    let date_label = w1_dates
        .iter()
        .map(|d| format!("{}/{}（{}）", d.month(), d.day(), wd_cn[d.weekday().num_days_from_monday() as usize]))
        .collect::<Vec<_>>()
        .join(" · ");

    let yr = today.year();
    let mut candidates: Vec<Event> = events
        .iter()
        .filter(|ev| {
            let Some(sd) = parse_date(&ev.start_date, Some(yr)) else {
                return false;
            };
            let ed = parse_date(&ev.end_date, Some(yr)).unwrap_or(sd);
            sd <= w1_end && ed >= w1_start
        })
        .cloned()
        .collect();
    if candidates.is_empty() {
        candidates = events.to_vec();
    }

    let rainy = weather_info.map(|w| w.rainy).unwrap_or(false);
    let mut buckets: HashMap<String, Vec<Event>> = HashMap::new();
    for ev in candidates {
        let dist = if !ev.district.is_empty() {
            ev.district.clone()
        } else {
            extract_district(city, &ev.venue, &ev.note, &ev.name, "")
        };
        let key = if dist.is_empty() {
            "全城通用".to_string()
        } else {
            dist
        };
        buckets.entry(key).or_default().push(ev);
    }

    let score_ev = |ev: &Event| -> f64 {
        let g = genre_of(&ev.name, &ev.category);
        let ind = is_indoor_event(&ev.name, &ev.venue, g, &ev.category);
        let mut sc = 0.0;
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
        return build_combo_from_events(&[], city, &date_label, weather_info);
    }

    let mut pool: Vec<Vec<Event>> = Vec::new();
    for k in ordered_keys {
        let mut evs = buckets.remove(&k).unwrap_or_default();
        evs.sort_by(|a, b| {
            score_ev(b)
                .partial_cmp(&score_ev(a))
                .unwrap_or(std::cmp::Ordering::Equal)
                .then_with(|| a.start_date.cmp(&b.start_date))
                .then_with(|| a.name.cmp(&b.name))
        });

        let mut picked: Vec<Event> = Vec::new();
        let mut seen_genres: HashSet<&'static str> = HashSet::new();
        for e in &evs {
            let g = genre_of(&e.name, &e.category);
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
    build_combo_from_events(&chosen, city, &date_label, weather_info)
}
