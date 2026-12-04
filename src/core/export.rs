//! 日历订阅 (.ics / RFC 5545) 与 RSS 2.0 XML 导出。

use chrono::{Datelike, Duration, Local, Utc};
use md5::{Digest, Md5};

use crate::core::genre::{genre_label, genre_of_rich};
use crate::core::geo::{amap_search_url, extract_district};
use crate::core::models::Event;
use crate::core::timerange::parse_date;
use crate::sources::base::clean_http_url;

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
    if let Some(id) = ev.extra.db_id {
        if id > 0 {
            return format!("ev-{id}@weekend-radar");
        }
    }
    let raw = format!("{}|{}", city, ev.name_norm_for_city(city));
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
    build_ics_with_options(events, &[], city, cal_name, false, 1)
}

pub fn build_ics_with_options(
    events: &[Event],
    cancelled: &[Event],
    city: &str,
    cal_name: Option<&str>,
    exclude_longrun: bool,
    alarm_days: i64,
) -> String {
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
        "REFRESH-INTERVAL;VALUE=DURATION:PT12H".to_string(),
        "X-PUBLISHED-TTL:PT12H".to_string(),
        "BEGIN:VTIMEZONE".to_string(),
        "TZID:Asia/Shanghai".to_string(),
        "BEGIN:STANDARD".to_string(),
        "DTSTART:19700101T000000".to_string(),
        "TZOFFSETFROM:+0800".to_string(),
        "TZOFFSETTO:+0800".to_string(),
        "TZNAME:CST".to_string(),
        "END:STANDARD".to_string(),
        "END:VTIMEZONE".to_string(),
    ];

    let append_ev = |lines: &mut Vec<String>, ev: &Event, is_cancelled: bool| {
        let Some(sd) = parse_date(&ev.start_date, Some(today.year())) else {
            return;
        };
        let mut ed = parse_date(&ev.end_date, Some(today.year())).unwrap_or(sd);
        if ed < sd {
            ed = sd;
        }
        if !is_cancelled && exclude_longrun && (ed - sd).num_days() > 14 {
            return;
        }
        let dtend = ed + Duration::days(1);

        let dist = if !ev.district.is_empty() {
            ev.district.clone()
        } else {
            extract_district(c, &ev.venue, &ev.note, &ev.name, "")
        };
        let g_label = genre_label(genre_of_rich(&ev.name, &ev.venue, &ev.note, &ev.category));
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
        let safe_url = clean_http_url(Some(&ev.url));
        if !safe_url.is_empty() {
            desc.push(format!("详情：{safe_url}"));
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
        let base_name = if ev.name.is_empty() { "线下活动" } else { ev.name.as_str() };
        let summary = if is_cancelled {
            format!("[已取消] {base_name}")
        } else {
            base_name.to_string()
        };

        lines.push("BEGIN:VEVENT".into());
        lines.push(format!("UID:{}", event_uid(ev, c)));
        lines.push(format!("DTSTAMP:{dtstamp}"));
        lines.push(format!("SEQUENCE:{}", if is_cancelled { 1 } else { 0 }));
        lines.push(format!(
            "STATUS:{}",
            if is_cancelled { "CANCELLED" } else { "CONFIRMED" }
        ));
        lines.push(format!("DTSTART;VALUE=DATE:{}", sd.format("%Y%m%d")));
        lines.push(format!("DTEND;VALUE=DATE:{}", dtend.format("%Y%m%d")));
        lines.push(format!("SUMMARY:{}", ics_escape(&summary)));
        lines.push(format!("CATEGORIES:{}", ics_escape(g_label)));
        lines.push(format!("DESCRIPTION:{}", ics_escape(&desc.join("\n"))));
        if !loc.is_empty() {
            lines.push(format!("LOCATION:{}", ics_escape(loc)));
        }
        if !safe_url.is_empty() {
            lines.push(format!("URL:{safe_url}"));
        }
        if !is_cancelled && alarm_days > 0 {
            lines.push("BEGIN:VALARM".into());
            lines.push("ACTION:DISPLAY".into());
            lines.push(format!("DESCRIPTION:{}", ics_escape(&format!("即将开始：{base_name}"))));
            lines.push(format!("TRIGGER:-P{alarm_days}D"));
            lines.push("END:VALARM".into());
        }
        lines.push("END:VEVENT".into());
    };

    for ev in events {
        append_ev(&mut lines, ev, false);
    }
    for ev in cancelled {
        append_ev(&mut lines, ev, true);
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

fn html_esc(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}

fn cdata_safe(html: &str) -> String {
    html.replace("]]>", "]]&gt;")
}

fn cover_mime(url: &str) -> &'static str {
    let low = url.to_lowercase();
    if low.contains(".png") {
        "image/png"
    } else if low.contains(".webp") {
        "image/webp"
    } else {
        "image/jpeg"
    }
}

pub fn build_rss(events: &[Event], city: &str, site_url: &str) -> String {
    build_rss_with_self(events, city, site_url, "")
}

pub fn build_rss_with_self(events: &[Event], city: &str, site_url: &str, self_url: &str) -> String {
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

    let mut sorted: Vec<&Event> = events.iter().collect();
    sorted.sort_by(|a, b| {
        b.extra
            .first_seen
            .cmp(&a.extra.first_seen)
            .then_with(|| a.start_date.cmp(&b.start_date))
            .then_with(|| a.name.cmp(&b.name))
    });

    let mut items_xml = Vec::new();
    for ev in sorted.into_iter().take(100) {
        let dist = if !ev.district.is_empty() {
            ev.district.clone()
        } else {
            extract_district(c, &ev.venue, &ev.note, &ev.name, "")
        };
        let g_label = genre_label(genre_of_rich(&ev.name, &ev.venue, &ev.note, &ev.category));
        let map_url = amap_search_url(c, &ev.venue, &ev.name);
        let guid = event_uid(ev, c);
        let safe_url = clean_http_url(Some(&ev.url));
        let safe_cover = clean_http_url(Some(&ev.cover_url));
        let ev_link = if safe_url.is_empty() { link } else { safe_url.as_str() };

        let span = if !ev.end_date.is_empty() && ev.end_date != ev.start_date {
            format!("{} ~ {}", ev.start_date, ev.end_date)
        } else {
            ev.start_date.clone()
        };

        let mut html_parts = Vec::new();
        if !safe_cover.is_empty() {
            html_parts.push(format!(
                "<p><img src=\"{}\" alt=\"{}\" style=\"max-width:480px;border-radius:8px;\" /></p>",
                html_esc(&safe_cover),
                html_esc(&ev.name)
            ));
        }
        html_parts.push(format!(
            "<p><strong>时间：</strong>{}<br/><strong>品类：</strong>{}<br/><strong>费用：</strong>{}</p>",
            html_esc(if span.is_empty() { "待定" } else { span.as_str() }),
            html_esc(g_label),
            html_esc(&price_desc(ev))
        ));
        if !dist.is_empty() || !ev.venue.is_empty() {
            let loc = [dist.as_str(), ev.venue.as_str()]
                .into_iter()
                .filter(|s| !s.is_empty())
                .collect::<Vec<_>>()
                .join(" · ");
            html_parts.push(format!("<p><strong>地点：</strong>{}</p>", html_esc(&loc)));
        }
        if !ev.deadline.is_empty() {
            html_parts.push(format!("<p><strong>报名截止：</strong>{}</p>", html_esc(&ev.deadline)));
        }
        if !ev.note.is_empty() {
            html_parts.push(format!("<p><strong>看点：</strong>{}</p>", html_esc(&ev.note)));
        }
        let mut links = Vec::new();
        if !safe_url.is_empty() {
            links.push(format!("<a href=\"{}\">查看活动详情 / 购票</a>", html_esc(&safe_url)));
        }
        if !map_url.is_empty() {
            links.push(format!("<a href=\"{}\">高德地图导航</a>", html_esc(&map_url)));
        }
        if !links.is_empty() {
            html_parts.push(format!("<p>{}</p>", links.join(" ｜ ")));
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

        let enclosure_xml = if !safe_cover.is_empty() {
            format!(
                "\n      <enclosure url=\"{}\" type=\"{}\" length=\"0\" />",
                xml_escape(&safe_cover),
                cover_mime(&safe_cover)
            )
        } else {
            String::new()
        };

        let ev_name = if ev.name.is_empty() { "线下活动" } else { ev.name.as_str() };
        items_xml.push(format!(
            "    <item>\n      <title>{}</title>\n      <link>{}</link>\n      <guid isPermaLink=\"false\">{}</guid>\n      <category>{}</category>\n      <pubDate>{}</pubDate>{}\n      <description><![CDATA[{}]]></description>\n    </item>",
            xml_escape(ev_name),
            xml_escape(ev_link),
            xml_escape(&guid),
            xml_escape(g_label),
            xml_escape(&pub_rfc),
            enclosure_xml,
            cdata_safe(&html_parts.join("\n")),
        ));
    }

    let atom_self = if self_url.trim().is_empty() {
        format!("{link}/api/feed.xml")
    } else {
        self_url.trim().to_string()
    };
    let desc_city = if c.is_empty() { "同城" } else { c };
    format!(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<rss version=\"2.0\" xmlns:atom=\"http://www.w3.org/2005/Atom\">\n  <channel>\n    <title>{}</title>\n    <link>{}</link>\n    <atom:link href=\"{}\" rel=\"self\" type=\"application/rss+xml\" />\n    <description>{}线下活动情报订阅源</description>\n    <language>zh-cn</language>\n    <lastBuildDate>{}</lastBuildDate>\n{}\n  </channel>\n</rss>\n",
        xml_escape(&title),
        xml_escape(link),
        xml_escape(&atom_self),
        xml_escape(desc_city),
        xml_escape(&now_rfc),
        items_xml.join("\n"),
    )
}
