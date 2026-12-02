//! 逐源健康探测 —— 只做 GET，不调 LLM 提取。

use serde::Serialize;

use crate::core::fetch::{Fetcher, LogFn};
use crate::core::llm::LLM;
use crate::sources::registry::ConfiguredSource;

#[derive(Clone, Debug, Serialize)]
pub struct ProbeRow {
    pub name: String,
    pub enabled: bool,
    pub ok: bool,
    pub status: u16,
    pub bytes: usize,
    pub note: String,
    pub url: String,
}

pub async fn run_probe(
    sources: &[ConfiguredSource],
    fetcher: &Fetcher,
    llm: &mut LLM,
    log: &LogFn,
) -> (Vec<ProbeRow>, usize, usize) {
    let mut rows = Vec::new();
    for src in sources {
        let suffix = if src.enabled { "" } else { "（未启用，仅探测）" };
        log(&format!("  [探测] {} {suffix} ...", src.name));
        let r = src.probe(fetcher, llm).await;
        rows.push(ProbeRow {
            name: src.name.clone(),
            enabled: src.enabled,
            ok: r.ok,
            status: r.status,
            bytes: r.bytes,
            note: r.note,
            url: src.url.clone(),
        });
    }
    let ok_n = rows.iter().filter(|r| r.ok).count();
    let fail_n = rows.len() - ok_n;
    (rows, ok_n, fail_n)
}

pub fn format_probe(rows: &[ProbeRow], llm_rows: &[(String, bool, String)]) -> String {
    let mut out = vec![
        "源健康表".to_string(),
        String::new(),
        "| 源 | 启用 | 状态 | HTTP | 字节 | 说明 |".to_string(),
        "|---|---|---|---|---|---|".to_string(),
    ];
    for r in rows {
        let mark = if r.ok { "✅" } else { "❌" };
        let st = if r.status > 0 { r.status.to_string() } else { "—".into() };
        let by = if r.bytes > 0 { r.bytes.to_string() } else { "—".into() };
        let note: String = r.note.replace('|', "｜").chars().take(80).collect();
        out.push(format!(
            "| {} | {} | {mark} | {st} | {by} | {note} |",
            r.name,
            if r.enabled { "on" } else { "off" }
        ));
    }
    out.push(String::new());
    out.push("LLM 网关协议".into());
    out.push(String::new());
    out.push("| 协议 | 结果 | 说明 |".into());
    out.push("|---|---|---|".into());
    if llm_rows.is_empty() {
        out.push("| — | — | 未探测 |".into());
    } else {
        for (proto, ok, note) in llm_rows {
            let mark = if *ok { "✅" } else { "❌" };
            let n: String = note.replace('|', "｜").chars().take(90).collect();
            out.push(format!("| {proto} | {mark} | {n} |"));
        }
    }
    out.push(String::new());
    out.join("\n")
}
