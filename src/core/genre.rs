//! 活动品类 —— 给每条活动打一个稳定的「品类」标签，供用户按品类开关。

use regex::Regex;
use std::collections::HashSet;
use std::sync::OnceLock;

/// 品类目录（顺序即前端展示顺序）
pub const GENRES: &[(&str, &str)] = &[
    ("expo", "展会 / 博览会"),
    ("anime", "漫展 / 同人"),
    ("museum", "博物馆 / 美术展"),
    ("concert", "音乐会 / 演唱会"),
    ("dance", "舞蹈 / 芭蕾"),
    ("theater", "话剧 / 音乐剧"),
    ("opera", "戏曲 / 歌剧"),
    ("comedy", "脱口秀 / 相声"),
    ("market", "市集 / 快闪"),
    ("festival", "节庆 / 户外"),
    ("sports", "运动 / 赛事"),
    ("tech", "技术 / 开发者"),
    ("other", "其他"),
];

fn rules() -> &'static Vec<(&'static str, Regex)> {
    static RULES: OnceLock<Vec<(&'static str, Regex)>> = OnceLock::new();
    RULES.get_or_init(|| {
        vec![
            ("comedy", Regex::new(r"脱口秀|单口喜剧|即兴喜剧|开放麦|相声|漫才|喜剧|笑场|包袱|德云社|开心麻花|小剧场").unwrap()),
            ("anime", Regex::new(r"(?i)漫展|同人|only|only展|动漫|二次元|cosplay|谷子|痛包|嘉年华|ACG|BACC|CPP|GA\d").unwrap()),
            ("opera", Regex::new(r"戏曲|京剧|昆曲|越剧|黄梅戏|评剧|豫剧|歌剧|音乐剧|舞台剧").unwrap()),
            ("theater", Regex::new(r"话剧|戏剧|沉浸剧|餐食剧|独角戏|戏剧场").unwrap()),
            ("dance", Regex::new(r"舞蹈|芭蕾|舞剧|弗拉明戈|现代舞").unwrap()),
            ("concert", Regex::new(r"音乐会|演唱会|交响|合唱|独奏|室内乐|管弦|民乐|音乐节|巡演").unwrap()),
            ("market", Regex::new(r"市集|快闪|手作|摆摊|文创|集市").unwrap()),
            ("festival", Regex::new(r"红叶|银杏|菊花|赏花|樱花|梅花|潮玩节|庙会|灯会|冰雪节|文化节|旅游节|采摘").unwrap()),
            ("sports", Regex::new(r"马拉松|赛事|运动会|骑行|徒步|球赛|电竞|比赛|越野|跑步").unwrap()),
            ("expo", Regex::new(r"博览会|博会|展会|会展|交易会|展览会|峰会|论坛|大会|产业展").unwrap()),
            ("museum", Regex::new(r"博物馆|美术馆|画展|艺术展|特展|展览|文博|故宫|国博|艺术馆|影像展|摄影展|大展|作品展|邀请展|文献展|科普展|油画|绘画|雕塑|艺术|展").unwrap()),
            ("tech", Regex::new(r"(?i)开发者|开源|技术沙龙|meetup|hackathon|黑客松|AI|编程|代码|工程|demo").unwrap()),
        ]
    })
}

pub fn genre_of(name: &str, category: &str) -> &'static str {
    for (g, pat) in rules() {
        if pat.is_match(name) {
            return g;
        }
    }
    match category {
        "B" => "tech",
        "C" => "expo",
        "A" => "museum",
        _ => "other",
    }
}

pub fn genre_label(g: &str) -> &'static str {
    for (k, v) in GENRES {
        if *k == g {
            return v;
        }
    }
    "其他"
}

pub fn is_known_genre(g: &str) -> bool {
    GENRES.iter().any(|(k, _)| *k == g)
}

pub fn parse_disabled(raw: &str) -> HashSet<String> {
    let mut disabled = HashSet::new();
    let cleaned = raw.replace('，', ",");
    for item in cleaned.split(',') {
        let item = item.trim();
        if let Some((k, v)) = item.split_once('=') {
            let vv = v.trim().to_lowercase();
            if matches!(vv.as_str(), "off" | "false" | "0" | "no") {
                disabled.insert(k.trim().to_string());
            }
        }
    }
    disabled
}

pub fn dump_genres(disabled: &HashSet<String>) -> String {
    GENRES
        .iter()
        .filter(|(g, _)| disabled.contains(*g))
        .map(|(g, _)| format!("{g}=off"))
        .collect::<Vec<_>>()
        .join(",")
}
