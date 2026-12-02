//! 日历订阅 (.ics / RFC 5545) 与 RSS 2.0 XML 导出。

use chrono::{Datelike, Duration, Local, Utc};
use md5::{Digest, Md5};

use crate::core::genre::{genre_label, genre_of};
use crate::core::geo::{amap_search_url, extract_district};
use crate::core::models::Event;
use crate::core::timerange::parse_date;

fn ics_escape(text: &str) -> String {
    text.replace('\\', "\\\\")
        .replace("\r\n", "\\n")
        .replace('\r', "\\n")
        .replace('\n', "\\n")
        .replace(';', "\\;")
        .replace(',', "\\,")
}

fn fold_ics_line(line: &str) -> String {
    if line.len() <= 75 {
        return line.to_string();
    }
    let mut parts = Vec::new();
    let mut cur = String::new();
    for ch in line.chars() {
        let ch_len = ch.len_utf8();
        if cur.len() + ch_len > 75 {
            parts.push(cur);
            cur = format!(" {ch}");
        } else {
            cur.push(ch);
        }
    }
    if !cur.is_empty() {
        parts.push(cur);
    }
    parts.join("\r\n")
}

fn event_uid(ev: &Event, city: &str) -> String {
    let raw = format!("{}|{}|{}|{}", city, ev.name_norm(), ev.start_date, ev.end_date);
    let mut h = Md5::new();
    h.update(raw.as_bytes());
    let hex: String = h.finalize().iter().map(|b| format!("{b:02x}")).collect();
    format!("{}@weekend-radar", &hex[..16])
}

fn price_desc(ev: &Event) -> String {
    if ev.is_free == Some(true) {
        return "免费".to_string();
    }
    if !ev.price_text.is_empty() {
        return ev.price_text.clone();
    }
    if ev.is_free == Some(false) {
        return "收费（价格待核实）".to_string();
    }
    "待核实".to_string()
}

pub fn build_ics(events: &[Event], city: &str, cal_name: Option<&str>) -> String {
    let c = city.trim();
    let title = cal_name
        .map(String::from)
        .unwrap_or_else(|| if c.is_empty() { "周末活动雷达".into() } else { format!("{c}周末活动雷达") });
    let today = Local::now().date_naive();
    let dtstamp = Utc::now().format("%Y%m%dT%H%M%SZ").to_string();

    let mut lines = vec![
        "BEGIN:VCALENDAR".to_string(),
        "VERSION:2.0".to_string(),
        "PRODID:-//Weekend Radar//Calendar Feed//ZH".to_string(),
        "CALSCALE:GREGORIAN".to_string(),
        "METHOD:PUBLISH".to_string(),
        format!("X-WR-CALNAME:{}", ics_escape(&title)),
        "X-WR-TIMEZONE:Asia/Shanghai".to_string(),
    ];

    for ev in events {
        let Some(sd) = parse_date(&ev.start_date, Some(today.year())) else {
            continue;
        };
        let mut ed = parse_date(&ev.end_date, Some(today.year())).unwrap_or(sd);
        if ed < sd {
            ed = sd;
        }
        let dtend = ed + Duration::days(1);

        let dist = if !ev.district.is_empty() {
            ev.district.clone()
        } else {
            extract_district(c, &ev.venue, &ev.note, &ev.name, "")
        };
        let g_label = genre_label(genre_of(&ev.name, &ev.category));
        let map_url = amap_search_url(c, &ev.venue, &ev.name);

        let mut desc = vec![
            format!("品类：{g_label}"),
            format!("费用：{}", price_desc(ev)),
        ];
        if !dist.is_empty() {
            desc.push(format!("区域：{dist}"));
        }
        if !ev.venue.is_empty() {
            desc.push(format!("地点：{}", ev.venue));
        }
        if !ev.deadline.is_empty() {
            desc.push(format!("报名截止：{}", ev.deadline));
        }
        if !ev.note.is_empty() {
            desc.push(format!("看点：{}", ev.note));
        }
        if !ev.url.is_empty() {
            desc.push(format!("详情：{}", ev.url));
        }
        if !map_url.is_empty() {
            desc.push(format!("地图：{map_url}"));
        }

        let loc = if !ev.venue.is_empty() {
            ev.venue.as_str()
        } else if !dist.is_empty() {
            dist.as_str()
        } else {
            c
        };
        let summary = if ev.name.is_empty() { "线下活动" } else { ev.name.as_str() };

        lines.push("BEGIN:VEVENT".into());
        lines.push(format!("UID:{}", event_uid(ev, c)));
        lines.push(format!("DTSTAMP:{dtstamp}"));
        lines.push(format!("DTSTART;VALUE=DATE:{}", sd.format("%Y%m%d")));
        lines.push(format!("DTEND;VALUE=DATE:{}", dtend.format("%Y%m%d")));
        lines.push(format!("SUMMARY:{}", ics_escape(summary)));
        lines.push(format!("DESCRIPTION:{}", ics_escape(&desc.join("\n"))));
        if !loc.is_empty() {
            lines.push(format!("LOCATION:{}", ics_escape(loc)));
        }
        if !ev.url.is_empty() {
            lines.push(format!("URL:{}", ev.url));
        }
        lines.push("END:VEVENT".into());
    }

    lines.push("END:VCALENDAR".into());
    let folded: Vec<String> = lines.into_iter().map(|l| fold_ics_line(&l)).collect();
    format!("{}\r\n", folded.join("\r\n"))
}

fn xml_escape(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&apos;")
}

pub fn build_rss(events: &[Event], city: &str, site_url: &str) -> String {
    let c = city.trim();
    let title = if c.is_empty() {
        "周末活动雷达".to_string()
    } else {
        format!("{c}周末活动雷达")
    };
    let link = if site_url.trim().is_empty() {
        "http://127.0.0.1:8000"
    } else {
        site_url.trim().trim_end_matches('/')
    };
    let now_rfc = Utc::now().to_rfc2822();

    let mut items_xml = Vec::new();
    for ev in events.iter().take(100) {
        let dist = if !ev.district.is_empty() {
            ev.district.clone()
        } else {
            extract_district(c, &ev.venue, &ev.note, &ev.name, "")
        };
        let g_label = genre_label(genre_of(&ev.name, &ev.category));
        let map_url = amap_search_url(c, &ev.venue, &ev.name);
        let guid = event_uid(ev, c);
        let ev_link = if ev.url.is_empty() { link } else { ev.url.as_str() };

        let span = if !ev.end_date.is_empty() && ev.end_date != ev.start_date {
            format!("{} ~ {}", ev.start_date, ev.end_date)
        } else {
            ev.start_date.clone()
        };

        let mut desc = vec![
            format!("时间：{}", if span.is_empty() { "待定" } else { span.as_str() }),
            format!("品类：{g_label}"),
            format!("费用：{}", price_desc(ev)),
        ];
        if !dist.is_empty() {
            desc.push(format!("区域：{dist}"));
        }
        if !ev.venue.is_empty() {
            desc.push(format!("场馆：{}", ev.venue));
        }
        if !ev.note.is_empty() {
            desc.push(format!("看点：{}", ev.note));
        }
        if !map_url.is_empty() {
            desc.push(format!("高德地图：{map_url}"));
        }

        let pub_rfc = if !ev.extra.first_seen.is_empty() {
            chrono::NaiveDate::parse_from_str(&ev.extra.first_seen, "%Y-%m-%d")
                .ok()
                .and_then(|d| d.and_hms_opt(0, 0, 0))
                .map(|dt| chrono::DateTime::<Utc>::from_naive_utc_and_offset(dt, Utc).to_rfc2822())
                .unwrap_or_else(|| now_rfc.clone())
        } else {
            now_rfc.clone()
        };

        let ev_name = if ev.name.is_empty() { "线下活动" } else { ev.name.as_str() };
        items_xml.push(format!(
            "    <item>\n      <title>{}</title>\n      <link>{}</link>\n      <guid isPermaLink=\"false\">{}</guid>\n      <category>{}</category>\n      <pubDate>{}</pubDate>\n      <description>{}</description>\n    </item>",
            xml_escape(ev_name),
            xml_escape(ev_link),
            xml_escape(&guid),
            xml_escape(g_label),
            xml_escape(&pub_rfc),
            xml_escape(&desc.join("\n")),
        ));
    }

    let desc_city = if c.is_empty() { "同城" } else { c };
    format!(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<rss version=\"2.0\">\n  <channel>\n    <title>{}</title>\n    <link>{}</link>\n    <description>{}线下活动情报订阅源</description>\n    <language>zh-cn</language>\n    <lastBuildDate>{}</lastBuildDate>\n{}\n  </channel>\n</rss>\n",
        xml_escape(&title),
        xml_escape(link),
        xml_escape(desc_city),
        xml_escape(&now_rfc),
        items_xml.join("\n"),
    )
}
