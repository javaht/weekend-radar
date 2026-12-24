//! 空间维度工具 —— 行政区提取、高德地图直达链接与室内外属性判定。

use regex::Regex;
use std::collections::HashMap;
use std::sync::OnceLock;

use crate::core::config::{get_city_preset, normalize_city_name};

fn landmark_districts() -> &'static HashMap<&'static str, Vec<(&'static str, &'static str)>> {
    static MAP: OnceLock<HashMap<&'static str, Vec<(&'static str, &'static str)>>> = OnceLock::new();
    MAP.get_or_init(|| {
        let mut m = HashMap::new();
        m.insert("北京", vec![
            ("中国国际展览中心", "朝阳区"),
            ("农业展览馆", "朝阳区"),
            ("国家会议中心", "朝阳区"),
            ("国家体育场", "朝阳区"),
            ("朝阳大悦城", "朝阳区"),
            ("北京展览馆", "西城区"),
            ("天桥艺术中心", "西城区"),
            ("国家大剧院", "西城区"),
            ("中国美术馆", "东城区"),
            ("国家博物馆", "东城区"),
            ("中关村", "海淀区"),
            ("五道口", "海淀区"),
            ("世纪坛", "海淀区"),
            ("三里屯", "朝阳区"),
            ("农展馆", "朝阳区"),
            ("顺义馆", "顺义区"),
            ("大红门", "丰台区"),
            ("王府井", "东城区"),
            ("酒仙桥", "朝阳区"),
            ("西二旗", "海淀区"),
            ("魏公村", "海淀区"),
            ("回龙观", "昌平区"),
            ("天通苑", "昌平区"),
            ("清华", "海淀区"),
            ("北大", "海淀区"),
            ("国图", "海淀区"),
            ("798", "朝阳区"),
            ("望京", "朝阳区"),
            ("国贸", "朝阳区"),
            ("奥林匹克", "朝阳区"),
            ("鸟巢", "朝阳区"),
            ("水立方", "朝阳区"),
            ("工体", "朝阳区"),
            ("国展", "朝阳区"),
            ("国博", "东城区"),
            ("故宫", "东城区"),
            ("北展", "西城区"),
            ("西单", "西城区"),
            ("首钢", "石景山区"),
            ("亦庄", "大兴区"),
            ("国家自然博物馆", "东城区"),
            ("东直门", "东城区"),
            ("北京喜剧院", "东城区"),
            ("南阳胡同", "东城区"),
            ("蜂巢剧场", "东城区"),
            ("红剧场", "东城区"),
            ("刘老根大舞台", "东城区"),
            ("乐空间", "东城区"),
            ("东四", "东城区"),
            ("南锣鼓巷", "东城区"),
            ("雍和宫", "东城区"),
            ("隆福寺", "东城区"),
            ("保利剧院", "东城区"),
            ("天坛", "东城区"),
            ("前门", "东城区"),
            ("金隅喜来登", "东城区"),
            ("华熙生物", "海淀区"),
            ("润百颜中心", "海淀区"),
            ("五棵松", "海淀区"),
            ("凯迪拉克中心", "海淀区"),
            ("首都体育馆", "海淀区"),
            ("北京海洋馆", "海淀区"),
            ("圆明园", "海淀区"),
            ("颐和园", "海淀区"),
            ("北京音乐厅", "西城区"),
            ("黄寺大街", "西城区"),
            ("人定湖", "西城区"),
            ("喜番", "西城区"),
            ("西直门", "西城区"),
            ("什刹海", "西城区"),
            ("大栅栏", "西城区"),
            ("护国寺", "西城区"),
            ("今日美术馆", "朝阳区"),
            ("启皓艺术馆", "朝阳区"),
            ("正大中心", "朝阳区"),
            ("亮马桥", "朝阳区"),
            ("朝阳公园", "朝阳区"),
            ("合生汇", "朝阳区"),
            ("蓝色港湾", "朝阳区"),
            ("郎园", "朝阳区"),
            ("大望路", "朝阳区"),
            ("中国园林博物馆", "丰台区"),
            ("丽泽", "丰台区"),
        ]);
        m.insert("深圳", vec![
            ("龙华国际会议中心", "龙华区"),
            ("深圳国际会展中心", "宝安区"),
            ("深圳科创学院", "南山区"),
            ("深铁皇冠假日", "南山区"),
            ("南方科技大学", "南山区"),
            ("香港中文大学", "龙岗区"),
            ("坂田生态科技园", "龙岗区"),
            ("深圳当代艺术", "福田区"),
            ("深圳会展中心", "福田区"),
            ("国际会展中心", "宝安区"),
            ("国际低碳城", "龙岗区"),
            ("科兴科学园", "南山区"),
            ("深圳大学", "南山区"),
            ("海上世界", "南山区"),
            ("欢乐港湾", "宝安区"),
            ("腾讯大厦", "南山区"),
            ("市民中心", "福田区"),
            ("深圳北站", "龙华区"),
            ("oct-loft", "南山区"),
            ("科技园", "南山区"),
            ("华侨城", "南山区"),
            ("深圳湾", "南山区"),
            ("海岸城", "南山区"),
            ("大学城", "南山区"),
            ("南科大", "南山区"),
            ("莲花山", "福田区"),
            ("保税区", "福田区"),
            ("车公庙", "福田区"),
            ("华强北", "福田区"),
            ("关山月", "福田区"),
            ("壹方城", "宝安区"),
            ("港中深", "龙岗区"),
            ("万象城", "罗湖区"),
            ("大梅沙", "盐田区"),
            ("会展中心", "福田区"),
            ("深大", "南山区"),
            ("南油", "南山区"),
            ("oct", "南山区"),
            ("蛇口", "南山区"),
            ("后海", "南山区"),
            ("西丽", "南山区"),
            ("岗厦", "福田区"),
            ("前海", "宝安区"),
            ("坂田", "龙岗区"),
            ("大运", "龙岗区"),
            ("东门", "罗湖区"),
            ("水贝", "罗湖区"),
            ("北站", "龙华区"),
            ("竹村", "龙华区"),
        ]);
        m.insert("上海", vec![
            ("新国际博览中心", "浦东新区"),
            ("国家会展中心", "青浦区"),
            ("上海文化广场", "黄浦区"),
            ("上海大剧院", "黄浦区"),
            ("上海博物馆", "黄浦区"),
            ("浦东美术馆", "浦东新区"),
            ("中华艺术宫", "浦东新区"),
            ("人民广场", "黄浦区"),
            ("中山公园", "长宁区"),
            ("陆家嘴", "浦东新区"),
            ("徐家汇", "徐汇区"),
            ("漕河泾", "徐汇区"),
            ("静安寺", "静安区"),
            ("大悦城", "静安区"),
            ("新天地", "黄浦区"),
            ("五角场", "杨浦区"),
            ("张江", "浦东新区"),
            ("世博", "浦东新区"),
            ("前滩", "浦东新区"),
            ("西岸", "徐汇区"),
            ("外滩", "黄浦区"),
            ("虹桥", "闵行区"),
            ("美琪大戏院", "静安区"),
            ("滨港商业中心", "虹口区"),
            ("梅赛德斯", "浦东新区"),
            ("上海话剧艺术中心", "徐汇区"),
            ("上海交响音乐厅", "徐汇区"),
            ("安福路", "徐汇区"),
            ("武康路", "徐汇区"),
            ("世纪公园", "浦东新区"),
        ]);
        m.insert("广州", vec![
            ("珠江新城", "天河区"),
            ("保利世贸", "海珠区"),
            ("广交会", "海珠区"),
            ("广州塔", "海珠区"),
            ("体育西", "天河区"),
            ("太古汇", "天河区"),
            ("天河城", "天河区"),
            ("科学城", "黄埔区"),
            ("北京路", "越秀区"),
            ("永庆坊", "荔湾区"),
            ("大学城", "番禺区"),
            ("琶洲", "海珠区"),
        ]);
        m.insert("杭州", vec![
            ("国际博览中心", "萧山区"),
            ("大会展中心", "萧山区"),
            ("未来科技城", "余杭区"),
            ("钱江新城", "上城区"),
            ("湖滨", "上城区"),
            ("奥体", "滨江区"),
            ("良渚", "余杭区"),
            ("西溪", "西湖区"),
            ("浙大", "西湖区"),
            ("武林", "拱墅区"),
        ]);
        m.insert("成都", vec![
            ("天府软件园", "高新区"),
            ("天府广场", "青羊区"),
            ("宽窄巷子", "青羊区"),
            ("东郊记忆", "成华区"),
            ("太古里", "锦江区"),
            ("春熙路", "锦江区"),
            ("世纪城", "武侯区"),
            ("西博城", "天府新区"),
            ("高新", "高新区"),
            ("五粮液文化体育中心", "金牛区"),
            ("凤凰山", "金牛区"),
        ]);
        m.insert("西安", vec![
            ("西安奥体中心", "灞桥区"),
            ("易俗大剧院", "新城区"),
            ("大雁塔", "雁塔区"),
            ("大唐不夜城", "曲江新区"),
            ("曲江", "曲江新区"),
            ("陕西历史博物馆", "雁塔区"),
            ("钟楼", "碑林区"),
        ]);
        m.insert("南京", vec![
            ("江苏荔枝大剧院", "玄武区"),
            ("青奥体育公园", "浦口区"),
            ("南京奥体中心", "建邺区"),
            ("新街口", "秦淮区"),
            ("夫子庙", "秦淮区"),
            ("南京博物院", "玄武区"),
        ]);
        m.insert("重庆", vec![
            ("拾楼小剧场", "渝中区"),
            ("解放碑", "渝中区"),
            ("观音桥", "江北区"),
            ("重庆大剧院", "江北区"),
            ("洪崖洞", "渝中区"),
        ]);
        m
    })
}

const FAKE_DISTRICT_WORDS: &[&str] = &[
    "园区", "社区", "景区", "展区", "盲区", "分区", "市区", "城区", "小区",
    "工业区", "开发区", "商务区", "核心区", "自贸区", "保税区", "功能区",
    "片区", "地区", "特区", "街区", "北区", "南区", "东区", "西区", "新区",
    "中区", "郊区", "山区", "湾区", "校区", "厂区", "库区", "禁区", "误区",
];

fn generic_district_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[\u{4e00}-\u{9fa5}]{2,4}(?:新区|区|县)$").unwrap())
}

fn unavailable_venue_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"报名后|报名确认|待核实|见详情|见链接|未指定|未标明|线上|未知|地址待定|具体地点").unwrap()
    })
}

fn outdoor_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"公园|广场|草坪|户外|露营|徒步|骑行|马拉松|越野|跑步|赏花|红叶|银杏|菊花|樱花|梅花|采摘|植物园|森林|海滩|游园|古镇|古村|景区|绿道|登山").unwrap()
    })
}

fn indoor_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)博物馆|美术馆|艺术馆|展览馆|会展中心|会议中心|博览中心|博览城|剧院|大剧院|剧场|音乐厅|酒店|大厦|写字楼|多功能厅|会议室|书店|教室|空间|基地|俱乐部|livehouse|影城|电影院|体育馆|科技馆|文化馆|图书馆|展厅|购物中心|商场|万象城|大悦城").unwrap()
    })
}

fn is_fake_district(cand: &str, city_name: &str) -> bool {
    if cand.is_empty()
        || FAKE_DISTRICT_WORDS.contains(&cand)
        || cand.starts_with("中国")
        || cand.starts_with(city_name)
    {
        return true;
    }
    for w in FAKE_DISTRICT_WORDS {
        if *w != "新区" && cand.ends_with(w) {
            return true;
        }
    }
    false
}

pub fn extract_district(
    city: &str,
    venue: &str,
    note: &str,
    _name: &str,
    raw_district: &str,
) -> String {
    let venue = venue.trim();
    if city.trim().is_empty() || note.contains("场馆信息冲突")
        || venue.contains("线上") || venue.eq_ignore_ascii_case("online")
    {
        return String::new();
    }
    let city_name = normalize_city_name(city);
    let preset = get_city_preset(&city_name);
    let raw = raw_district.trim();
    let local_raw = raw.strip_prefix(&city_name).unwrap_or(raw).trim_start_matches('市');
    // 只接受独立简称，避免把“朝阳门”“和平路”等当成行政区。
    for d in &preset.districts {
        let short = d.strip_suffix("新区").filter(|s| s.chars().count() >= 2)
            .unwrap_or_else(|| d.trim_end_matches(['区', '县', '市']));
        if raw == d || raw == short || local_raw == d {
            return d.clone();
        }
    }
    if preset.districts.is_empty() && generic_district_re().is_match(raw)
        && !is_fake_district(raw, &city_name)
    {
        return raw.to_string();
    }

    // 活动主题、宣传文案不是举办地点。备注只接受显式地址，多个城区不猜。
    static ADDRESS: OnceLock<Regex> = OnceLock::new();
    let address = ADDRESS.get_or_init(|| {
        Regex::new(r"(?:^|[；;。\s])(?:举办地点|活动地点|活动地址|地址|地点)[:：]\s*([^；;。\n]+)").unwrap()
    });
    let addresses: Vec<_> = address.captures_iter(note).filter_map(|c| c.get(1)).collect();
    let mut hits = preset.districts.iter().filter(|d| {
        venue.contains(d.as_str()) || venue == d.trim_end_matches(['区', '县', '市'])
            || addresses.iter().any(|m| m.as_str().contains(d.as_str()))
    });
    if let Some(d) = hits.next() {
        return if hits.next().is_none() { d.clone() } else { String::new() };
    }
    if venue.is_empty() || unavailable_venue_re().is_match(venue) {
        return String::new();
    }
    // 同一段地名以最长匹配为准（如深圳国际会展中心）；独立地标冲突则留空。
    let Some(landmarks) = landmark_districts().get(city_name.as_str()) else {
        return String::new();
    };
    let low = venue.to_lowercase();
    let mut matches: Vec<_> = landmarks.iter().filter(|(kw, _)| low.contains(kw)).collect();
    matches.sort_by_key(|(kw, _)| std::cmp::Reverse(kw.len()));
    if let Some(&(key, district)) = matches.first().copied() {
        if matches.iter().all(|(kw, d)| *d == district || key.contains(kw)) {
            return district.to_string();
        }
    }
    String::new()
}

pub fn amap_search_url(city: &str, venue: &str, _name: &str) -> String {
    let v = venue.trim();
    if v.is_empty() || matches!(v, "—" | "-" | "见链接" | "见详情") {
        return String::new();
    }
    if unavailable_venue_re().is_match(v) {
        return String::new();
    }
    let c = normalize_city_name(city);
    let kw = if v.contains(&c) || v.chars().count() >= 8 {
        v.to_string()
    } else {
        format!("{c} {v}").trim().to_string()
    };
    format!(
        "https://uri.amap.com/search?keyword={}&city={}",
        urlencoding::encode(&kw),
        urlencoding::encode(&c)
    )
}

pub fn is_indoor_event(name: &str, venue: &str, genre: &str, category: &str) -> Option<bool> {
    let text = format!("{name} {venue}");
    let has_outdoor = outdoor_re().is_match(&text);
    let has_indoor = indoor_re().is_match(&text);
    if has_outdoor && !has_indoor {
        return Some(false);
    }
    if has_indoor {
        return Some(true);
    }
    if matches!(
        genre,
        "museum" | "theater" | "opera" | "dance" | "comedy" | "tech" | "expo"
    ) {
        return Some(true);
    }
    if matches!(genre, "festival" | "sports") {
        return Some(false);
    }
    if matches!(category, "B" | "C") {
        return Some(true);
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn district_requires_city_and_location_evidence() {
        assert_eq!(extract_district("北京", "西二旗站", "", "", "未知城区"), "海淀区");
        assert_eq!(extract_district("北京", "", "活动地址：北京市东城区东长安街", "", ""), "东城区");
        assert_eq!(extract_district("深圳", "深圳国际会展中心", "", "", ""), "宝安区");
        assert_eq!(extract_district("北京", "", "", "", "海淀"), "海淀区");
        for venue in ["某艺术区", "朝阳门", "东城区/西城区", "中关村·三里屯", "线上"] {
            assert_eq!(extract_district("北京", venue, "回顾海淀区", "故宫讲座", "浦东新区"), "");
        }
        assert_eq!(extract_district("", "中关村", "", "", ""), "");
        assert_eq!(extract_district("成都", "", "", "", "高新"), "高新区");
        assert_eq!(extract_district("北京", "中关村", "场馆信息冲突（待核实）", "", "海淀区"), "");
    }
}
