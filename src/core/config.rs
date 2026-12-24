//! 配置读取、13 城预设联动与环境变量/CLI 覆盖。

use std::collections::{BTreeMap, HashMap};
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

pub const BEIJING_ONLY_SOURCES: &[&str] = &["chnmuseum", "chncpa", "cncc"];

#[derive(Clone, Debug)]
pub struct CityPreset {
    pub name: String,
    pub adcode: String,
    pub damai_city: String,
    pub bendibao_city: String,
    pub bendibao_host: String,
    pub douban_city: String,
    pub artron_code: String,
    pub lat: Option<f64>,
    pub lon: Option<f64>,
    pub districts: Vec<String>,
    pub venue_aliases: Vec<(String, String)>,
}

pub fn city_presets_list() -> &'static Vec<CityPreset> {
    static PRESETS: OnceLock<Vec<CityPreset>> = OnceLock::new();
    PRESETS.get_or_init(|| {
        vec![
            CityPreset {
                name: "北京".into(),
                adcode: "110000".into(),
                damai_city: "北京".into(),
                bendibao_city: "bj".into(),
                bendibao_host: "".into(),
                douban_city: "beijing".into(),
                artron_code: "1-%E5%8C%97%E4%BA%AC".into(),
                lat: Some(39.9042),
                lon: Some(116.4074),
                districts: vec![
                    "东城区", "西城区", "朝阳区", "丰台区", "石景山区", "海淀区",
                    "门头沟区", "房山区", "通州区", "顺义区", "昌平区", "大兴区",
                    "怀柔区", "平谷区", "密云区", "延庆区",
                ].into_iter().map(String::from).collect(),
                venue_aliases: vec![
                    (r"^国展".into(), "中国国际展览中心".into()),
                    (r"^北展".into(), "北京展览馆".into()),
                    (r"^(?:全国农展馆?|农展馆?)".into(), "全国农业展览馆".into()),
                    (r"^(?:国博|国家博物馆)".into(), "中国国家博物馆".into()),
                    (r"^工体".into(), "工人体育场".into()),
                    (r"^首体".into(), "首都体育馆".into()),
                ],
            },
            CityPreset {
                name: "上海".into(),
                adcode: "310000".into(),
                damai_city: "上海".into(),
                bendibao_city: "sh".into(),
                bendibao_host: "".into(),
                douban_city: "shanghai".into(),
                artron_code: "2-%E4%B8%8A%E6%B5%B7".into(),
                lat: Some(31.2304),
                lon: Some(121.4737),
                districts: vec![
                    "黄浦区", "徐汇区", "长宁区", "静安区", "普陀区", "虹口区",
                    "杨浦区", "闵行区", "宝山区", "嘉定区", "浦东新区", "金山区",
                    "松江区", "青浦区", "奉贤区", "崇明区",
                ].into_iter().map(String::from).collect(),
                venue_aliases: vec![
                    (r"^(?:上海)?(?:国家会展中心|国展)".into(), "国家会展中心".into()),
                    (r"^(?:上海)?新国际(?:博览中心)?".into(), "上海新国际博览中心".into()),
                    (r"^(?:上海)?世博展览馆".into(), "上海世博展览馆".into()),
                    (r"^(?:上博|上海博物馆)".into(), "上海博物馆".into()),
                ],
            },
            CityPreset {
                name: "广州".into(),
                adcode: "440100".into(),
                damai_city: "广州".into(),
                bendibao_city: "gz".into(),
                bendibao_host: "".into(),
                douban_city: "guangzhou".into(),
                artron_code: "3-%E5%B9%BF%E4%B8%9C".into(),
                lat: Some(23.1291),
                lon: Some(113.2644),
                districts: vec![
                    "荔湾区", "越秀区", "海珠区", "天河区", "白云区", "黄埔区",
                    "番禺区", "花都区", "南沙区", "从化区", "增城区",
                ].into_iter().map(String::from).collect(),
                venue_aliases: vec![
                    (r"^(?:广交会展馆|琶洲展馆)".into(), "中国进出口商品交易会展馆".into()),
                    (r"^(?:广州)?保利世贸(?:博览馆)?".into(), "保利世贸博览馆".into()),
                ],
            },
            CityPreset {
                name: "深圳".into(),
                adcode: "440300".into(),
                damai_city: "深圳".into(),
                bendibao_city: "sz".into(),
                bendibao_host: "sz.bendibao.com".into(),
                douban_city: "shenzhen".into(),
                artron_code: "3-%E5%B9%BF%E4%B8%9C".into(),
                lat: Some(22.5431),
                lon: Some(114.0579),
                districts: vec![
                    "罗湖区", "福田区", "南山区", "宝安区", "龙岗区",
                    "盐田区", "龙华区", "坪山区", "光明区", "大鹏新区",
                ].into_iter().map(String::from).collect(),
                venue_aliases: vec![
                    (r"^(?:深圳)?国际会展中心".into(), "深圳国际会展中心".into()),
                    (r"^(?:深圳)?会展中心".into(), "深圳会展中心".into()),
                ],
            },
            CityPreset {
                name: "杭州".into(),
                adcode: "330100".into(),
                damai_city: "杭州".into(),
                bendibao_city: "hz".into(),
                bendibao_host: "".into(),
                douban_city: "hangzhou".into(),
                artron_code: "8-%E6%B5%99%E6%B1%9F".into(),
                lat: Some(30.2741),
                lon: Some(120.1551),
                districts: vec![
                    "上城区", "拱墅区", "西湖区", "滨江区", "萧山区", "余杭区",
                    "临平区", "钱塘区", "富阳区", "临安区", "桐庐县", "淳安县", "建德市",
                ].into_iter().map(String::from).collect(),
                venue_aliases: vec![
                    (r"^(?:杭州)?国际博览中心|杭博".into(), "杭州国际博览中心".into()),
                    (r"^(?:杭州)?大会展中心".into(), "杭州大会展中心".into()),
                ],
            },
            CityPreset {
                name: "成都".into(),
                adcode: "510100".into(),
                damai_city: "成都".into(),
                bendibao_city: "cd".into(),
                bendibao_host: "".into(),
                douban_city: "chengdu".into(),
                artron_code: "22-%E5%9B%9B%E5%B7%9D".into(),
                lat: Some(30.5728),
                lon: Some(104.0668),
                districts: vec![
                    "锦江区", "青羊区", "金牛区", "武侯区", "成华区", "龙泉驿区",
                    "青白江区", "新都区", "温江区", "双流区", "郫都区", "新津区",
                    "天府新区", "高新区",
                ].into_iter().map(String::from).collect(),
                venue_aliases: vec![
                    (r"^(?:成都)?世纪城(?:新国际会展中心)?".into(), "世纪城新国际会展中心".into()),
                    (r"^中国西部国际博览城|西博城".into(), "中国西部国际博览城".into()),
                ],
            },
            CityPreset {
                name: "武汉".into(),
                adcode: "420100".into(),
                damai_city: "武汉".into(),
                bendibao_city: "wh".into(),
                bendibao_host: "".into(),
                douban_city: "wuhan".into(),
                artron_code: "16-%E6%B9%96%E5%8C%97".into(),
                lat: Some(30.5928),
                lon: Some(114.3055),
                districts: vec![
                    "江岸区", "江汉区", "硚口区", "汉阳区", "武昌区", "青山区",
                    "洪山区", "东西湖区", "汉南区", "蔡甸区", "江夏区", "黄陂区", "新洲区",
                ].into_iter().map(String::from).collect(),
                venue_aliases: vec![],
            },
            CityPreset {
                name: "南京".into(),
                adcode: "320100".into(),
                damai_city: "南京".into(),
                bendibao_city: "nj".into(),
                bendibao_host: "".into(),
                douban_city: "nanjing".into(),
                artron_code: "7-%E6%B1%9F%E8%8B%8F".into(),
                lat: Some(32.0603),
                lon: Some(118.7969),
                districts: vec![
                    "玄武区", "秦淮区", "建邺区", "鼓楼区", "浦口区", "栖霞区",
                    "雨花台区", "江宁区", "六合区", "溧水区", "高淳区",
                ].into_iter().map(String::from).collect(),
                venue_aliases: vec![],
            },
            CityPreset {
                name: "西安".into(),
                adcode: "610100".into(),
                damai_city: "西安".into(),
                bendibao_city: "xa".into(),
                bendibao_host: "".into(),
                douban_city: "xian".into(),
                artron_code: "26-%E9%99%95%E8%A5%BF".into(),
                lat: Some(34.3416),
                lon: Some(108.9398),
                districts: vec![
                    "新城区", "碑林区", "莲湖区", "灞桥区", "未央区", "雁塔区",
                    "阎良区", "临潼区", "长安区", "高陵区", "鄠邑区", "高新区", "曲江新区",
                ].into_iter().map(String::from).collect(),
                venue_aliases: vec![],
            },
            CityPreset {
                name: "重庆".into(),
                adcode: "500000".into(),
                damai_city: "重庆".into(),
                bendibao_city: "cq".into(),
                bendibao_host: "".into(),
                douban_city: "chongqing".into(),
                artron_code: "21-%E9%87%8D%E5%BA%86".into(),
                lat: Some(29.5630),
                lon: Some(106.5516),
                districts: vec![
                    "万州区", "涪陵区", "渝中区", "大渡口区", "江北区", "沙坪坝区",
                    "九龙坡区", "南岸区", "北碚区", "渝北区", "巴南区", "两江新区",
                ].into_iter().map(String::from).collect(),
                venue_aliases: vec![],
            },
            CityPreset {
                name: "苏州".into(),
                adcode: "320500".into(),
                damai_city: "苏州".into(),
                bendibao_city: "suzhou".into(),
                bendibao_host: "".into(),
                douban_city: "suzhou".into(),
                artron_code: "7-%E6%B1%9F%E8%8B%8F".into(),
                lat: Some(31.2989),
                lon: Some(120.5853),
                districts: vec![
                    "虎丘区", "吴中区", "相城区", "姑苏区", "吴江区", "工业园区",
                    "常熟市", "张家港市", "昆山市", "太仓市",
                ].into_iter().map(String::from).collect(),
                venue_aliases: vec![],
            },
            CityPreset {
                name: "天津".into(),
                adcode: "120000".into(),
                damai_city: "天津".into(),
                bendibao_city: "tj".into(),
                bendibao_host: "".into(),
                douban_city: "tianjin".into(),
                artron_code: "14-%E5%A4%A9%E6%B4%A5".into(),
                lat: Some(39.3434),
                lon: Some(117.3616),
                districts: vec![
                    "和平区", "河东区", "河西区", "南开区", "河北区", "红桥区",
                    "东丽区", "西青区", "津南区", "北辰区", "武清区", "宝坻区", "滨海新区",
                ].into_iter().map(String::from).collect(),
                venue_aliases: vec![],
            },
            CityPreset {
                name: "长沙".into(),
                adcode: "430100".into(),
                damai_city: "长沙".into(),
                bendibao_city: "cs".into(),
                bendibao_host: "".into(),
                douban_city: "changsha".into(),
                artron_code: "17-%E6%B9%96%E5%8D%97".into(),
                lat: Some(28.2282),
                lon: Some(112.9388),
                districts: vec![
                    "芙蓉区", "天心区", "岳麓区", "开福区", "雨花区", "望城区",
                    "长沙县", "浏阳市", "宁乡市",
                ].into_iter().map(String::from).collect(),
                venue_aliases: vec![],
            },
        ]
    })
}

pub fn is_known_city(city_name: &str) -> bool {
    let c = normalize_city_name(city_name);
    city_presets_list().iter().any(|p| p.name == c)
}

pub fn datexpo_city_code(city: &str) -> &'static str {
    match city {
        "北京" => "1_1_0_0_0",
        "上海" => "1_21_0_0_0",
        "广州" => "1_423_424_0_0",
        "深圳" => "1_423_524_0_0",
        "杭州" => "1_3133_3134_0_0",
        "成都" => "1_2589_2590_0_0",
        "武汉" => "1_1320_1321_0_0",
        "南京" => "1_1643_1644_0_0",
        "西安" => "1_2471_2472_0_0",
        "重庆" => "1_62_0_0_0",
        "苏州" => "1_1643_1692_0_0",
        "天津" => "1_42_0_0_0",
        "长沙" => "1_1436_1437_0_0",
        _ => "1_1_0_0_0",
    }
}

pub fn normalize_city_name(raw_city: &str) -> String {
    let s = raw_city.trim();
    if s.is_empty() {
        return "北京".to_string();
    }
    let chars: Vec<char> = s.chars().collect();
    if chars.len() > 2 && *chars.last().unwrap() == '市' {
        return chars[..chars.len() - 1].iter().collect();
    }
    s.to_string()
}

pub fn all_preset_city_names() -> Vec<String> {
    city_presets_list().iter().map(|p| p.name.clone()).collect()
}

pub fn resolve_city_list(raw_items: &[String], fallback_city: &str) -> Vec<String> {
    let mut out = Vec::new();
    for item in raw_items {
        for part in item.split([',', '，', '、', ';', '；']) {
            let tok = part.trim();
            if tok.is_empty() {
                continue;
            }
            let low = tok.to_lowercase();
            if matches!(low.as_str(), "all" | "全部" | "全部城市" | "*") {
                return all_preset_city_names();
            }
            let norm = normalize_city_name(tok);
            if !out.contains(&norm) {
                out.push(norm);
            }
        }
    }
    if out.is_empty() {
        vec![normalize_city_name(fallback_city)]
    } else {
        out
    }
}

pub fn format_cities_label(cities: &[String]) -> String {
    let all = all_preset_city_names();
    if cities.len() >= all.len() && all.iter().all(|c| cities.contains(c)) {
        return format!("全部 {} 城", cities.len());
    }
    if cities.is_empty() {
        return "北京".to_string();
    }
    if cities.len() == 1 {
        return cities[0].clone();
    }
    if cities.len() <= 3 {
        return cities.join("、");
    }
    format!("{} 等 {} 城", cities[..2].join("、"), cities.len())
}

pub fn is_city_push_allowed(cfg: &RadarConfig, city: &str) -> bool {
    let raw = cfg.get("push", "push_cities").trim();
    if raw.is_empty() {
        return true;
    }
    let tokens: Vec<&str> = raw
        .split([',', '，', '、', ';', '；'])
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .collect();
    if tokens.is_empty() {
        return true;
    }
    for t in &tokens {
        let low = t.to_lowercase();
        if matches!(low.as_str(), "all" | "全部" | "全部城市" | "*") {
            return true;
        }
        if matches!(low.as_str(), "none" | "无" | "关闭") {
            return false;
        }
    }
    let target = normalize_city_name(city);
    tokens.iter().any(|t| normalize_city_name(t) == target)
}

pub fn city_concurrency(cfg: &RadarConfig) -> usize {
    cfg.as_int("radar", "city_concurrency", 3).clamp(1, 6) as usize
}

pub fn llm_concurrency(cfg: &RadarConfig) -> usize {
    cfg.as_int("llm", "concurrency", 2).clamp(1, 6) as usize
}

pub fn source_concurrency(cfg: &RadarConfig) -> usize {
    cfg.as_int("fetch", "source_concurrency", 4).clamp(1, 12) as usize
}

pub fn get_city_preset(city_name: &str) -> CityPreset {
    let c = normalize_city_name(city_name);
    for p in city_presets_list() {
        if p.name == c {
            return p.clone();
        }
    }
    let enc = urlencoding::encode(&c).into_owned();
    CityPreset {
        name: c,
        adcode: String::new(),
        damai_city: String::new(),
        bendibao_city: String::new(),
        bendibao_host: String::new(),
        douban_city: String::new(),
        artron_code: format!("0-{enc}"),
        lat: None,
        lon: None,
        districts: vec![],
        venue_aliases: vec![],
    }
}

/// 确定项目根目录（包含 config.ini 的目录）。
pub fn project_root() -> PathBuf {
    if let Ok(env_root) = std::env::var("RADAR_HOME") {
        let p = PathBuf::from(env_root.trim());
        if p.is_dir() {
            return p;
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        if cwd.join("config.ini").exists() {
            return cwd;
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        let mut cur = exe.parent().map(|p| p.to_path_buf());
        for _ in 0..4 {
            if let Some(dir) = cur {
                if dir.join("config.ini").exists() {
                    return dir;
                }
                cur = dir.parent().map(|p| p.to_path_buf());
            } else {
                break;
            }
        }
        if let Some(dir) = exe.parent() {
            return dir.to_path_buf();
        }
    }
    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

pub fn abspath(rel: &str) -> PathBuf {
    if rel.is_empty() {
        return project_root();
    }
    let p = Path::new(rel);
    if p.is_absolute() {
        p.to_path_buf()
    } else {
        project_root().join(p)
    }
}

pub fn default_sections() -> BTreeMap<String, BTreeMap<String, String>> {
    let mut root: BTreeMap<String, BTreeMap<String, String>> = BTreeMap::new();

    let mut radar = BTreeMap::new();
    for (k, v) in [
        ("window_days", "15"),
        ("out_dir", "data/reports"),
        ("db", "data/radar.sqlite"),
        ("weekend_only", "true"),
        ("city", "北京"),
        ("exclude_keywords", "取消,不含门票,已售罄,停办"),
        ("gone_after_misses", "2"),
        ("stable_sources", "bili,cpp,cncc,oschina,csdn,csdncalendar"),
        ("stable_confirm_runs", "1"),
        ("confirm_runs", "2"),
        ("city_concurrency", "3"),
    ] {
        radar.insert(k.into(), v.into());
    }
    root.insert("radar".into(), radar);

    let mut schedule = BTreeMap::new();
    for (k, v) in [
        ("enabled", "false"),
        ("mode", "daily"),
        ("time", "09:00"),
        ("weekdays", "1,2,3,4,5,6,7"),
        ("city", ""),
    ] {
        schedule.insert(k.into(), v.into());
    }
    root.insert("schedule".into(), schedule);

    let mut llm = BTreeMap::new();
    for (k, v) in [
        ("provider", "deepseek"),
        ("base_url", ""),
        ("mode", "auto"),
        ("model", ""),
        ("key", ""),
        ("key_file", ""),
        ("max_chars", "24000"),
        ("max_tokens", "8192"),
        ("temperature", "0"),
        ("timeout", "180"),
        ("concurrency", "2"),
        // 抽取结果缓存：缺省关闭以保持既有行为；config.ini 模板显式开启。
        ("extraction_cache", "off"),
        ("extraction_cache_path", "data/extract_cache.json"),
        ("extraction_cache_ttl_hours", "720"),
        ("extraction_cache_max_entries", "512"),
    ] {
        llm.insert(k.into(), v.into());
    }
    root.insert("llm".into(), llm);

    let mut fetch = BTreeMap::new();
    for (k, v) in [
        ("interval", "2"),
        ("timeout", "20"),
        ("retries", "3"),
        ("backoff_base", "2"),
        // 同城内源级并发上限（按域限频与 LLM 并发信号量仍然生效）。
        ("source_concurrency", "4"),
        ("allow_http", "www.090expo.com,090expo.com,www.manzhan.com,manzhan.com"),
        // 按源覆盖 UA：`name=UA; name2=UA2`。空 = 全部使用全局 UA。
        // 注意：新配置键必须在这里注册，否则 load_config 的合并逻辑会静默丢弃。
        ("ua_overrides", ""),
        // 按域名走代理：命中后缀的请求经 proxy_url 转发，其余保持直连。
        // 用于出口 IP 被站点 WAF 拉黑、换出口才能抓到的源（实测活动行）。
        ("proxy_hosts", ""),
        ("proxy_url", "http://127.0.0.1:7890"),
    ] {
        fetch.insert(k.into(), v.into());
    }
    root.insert("fetch".into(), fetch);

    let mut extra = BTreeMap::new();
    for (k, v) in [
        ("city", "北京"),
        ("damai_city", "北京"),
        ("damai_keyword", "漫展"),
        ("damai_pages", "1"),
        ("bili_area", "110000"),
        ("bili_ptype", "展览,演出,本地生活"),
        ("bili_pagesize", "20"),
        ("bili_pages", "2"),
        ("cpp_city", "110000"),
        ("cpp_pagesize", "30"),
        ("cpp_pages", "2"),
        ("expo090_article", ""),
    ] {
        extra.insert(k.into(), v.into());
    }
    root.insert("extra".into(), extra);

    let mut push = BTreeMap::new();
    for (k, v) in [
        ("enabled", "true"),
        ("channel", "pushdeer"),
        ("format", "markdown"),
        ("endpoint", "https://api2.pushdeer.com/message/push"),
        ("pushkey", ""),
        ("webhook", ""),
        ("secret", ""),
        ("feishu_webhook", ""),
        ("feishu_secret", ""),
        ("wecom_webhook", ""),
        ("wecom_key", ""),
        ("dingtalk_webhook", ""),
        ("dingtalk_secret", ""),
        ("bark_url", ""),
        ("bark_key", ""),
        ("telegram_bot_token", ""),
        ("telegram_chat_id", ""),
        ("serverchan_sendkey", ""),
        ("notify_on_no_change", "false"),
        ("notify_on_source_failure", "true"),
        ("min_new_changes", "3"),
        ("disabled_genres", ""),
        ("push_cities", ""),
        ("max_chars", "18000"),
        ("public_url", ""),
    ] {
        push.insert(k.into(), v.into());
    }
    root.insert("push".into(), push);

    root
}

/// 保持插入顺序的源映射（与 Python dict 一致）
#[derive(Clone, Debug, Default)]
pub struct OrderedSources {
    pub items: Vec<(String, String)>,
}

impl OrderedSources {
    pub fn insert(&mut self, k: impl Into<String>, v: impl Into<String>) {
        let key = k.into();
        let val = v.into();
        if let Some((_, existing)) = self.items.iter_mut().find(|(ek, _)| ek == &key) {
            *existing = val;
        } else {
            self.items.push((key, val));
        }
    }

    pub fn get(&self, k: &str) -> Option<&str> {
        self.items
            .iter()
            .find(|(ek, _)| ek == k)
            .map(|(_, v)| v.as_str())
    }

    pub fn clear(&mut self) {
        self.items.clear();
    }

    pub fn to_map(&self) -> BTreeMap<String, String> {
        self.items.iter().cloned().collect()
    }
}

#[derive(Clone, Debug)]
pub struct RadarConfig {
    pub sections: BTreeMap<String, BTreeMap<String, String>>,
    pub sources: OrderedSources,
    pub source_templates: OrderedSources,
}

impl Default for RadarConfig {
    fn default() -> Self {
        Self {
            sections: default_sections(),
            sources: OrderedSources::default(),
            source_templates: OrderedSources::default(),
        }
    }
}

impl RadarConfig {
    pub fn get(&self, sec: &str, key: &str) -> &str {
        self.sections
            .get(sec)
            .and_then(|m| m.get(key))
            .map(|s| s.as_str())
            .unwrap_or("")
    }

    pub fn set(&mut self, sec: &str, key: &str, val: impl Into<String>) {
        self.sections
            .entry(sec.to_string())
            .or_default()
            .insert(key.to_string(), val.into());
    }

    pub fn as_int(&self, sec: &str, key: &str, fallback: i64) -> i64 {
        self.get(sec, key).trim().parse::<i64>().unwrap_or(fallback)
    }

    pub fn as_float(&self, sec: &str, key: &str, fallback: f64) -> f64 {
        self.get(sec, key).trim().parse::<f64>().unwrap_or(fallback)
    }

    pub fn as_bool(&self, sec: &str, key: &str, fallback: bool) -> bool {
        match self.get(sec, key).trim().to_lowercase().as_str() {
            "1" | "true" | "yes" | "on" => true,
            "0" | "false" | "no" | "off" => false,
            _ => fallback,
        }
    }

    pub fn csv_list(&self, sec: &str, key: &str) -> Vec<String> {
        self.get(sec, key)
            .split(',')
            .map(|x| x.trim().to_string())
            .filter(|x| !x.is_empty())
            .collect()
    }

    /// 按源覆盖 User-Agent。格式：`cnena=UA串; zuoyebang=UA串`。
    /// 用 `;` 分隔条目（UA 本身含逗号，不能用逗号）。
    pub fn source_ua(&self, name: &str) -> Option<String> {
        let raw = self.get("fetch", "ua_overrides");
        for entry in raw.split(';') {
            let Some((k, v)) = entry.split_once('=') else {
                continue;
            };
            if k.trim().eq_ignore_ascii_case(name.trim()) {
                let ua = v.trim();
                if !ua.is_empty() {
                    return Some(ua.to_string());
                }
            }
        }
        None
    }
}

#[derive(Clone, Debug, Default)]
pub struct CliOverrides {
    pub city: Option<String>,
    pub provider: Option<String>,
    pub model: Option<String>,
    pub base_url: Option<String>,
    pub channel: Option<String>,
}

/// 逐行解析 INI 文件（等同 Python ConfigParser(interpolation=None)）。
pub fn parse_ini_file(path: &Path) -> Option<Vec<(String, Vec<(String, String)>)>> {
    let text = std::fs::read_to_string(path).ok()?;
    let mut sections: Vec<(String, Vec<(String, String)>)> = Vec::new();
    let mut cur_sec: Option<usize> = None;

    for raw in text.lines() {
        let line = raw.trim();
        if line.is_empty() || line.starts_with('#') || line.starts_with(';') {
            continue;
        }
        if line.starts_with('[') && line.ends_with(']') {
            let name = line[1..line.len() - 1].trim().to_string();
            if let Some(pos) = sections.iter().position(|(n, _)| n == &name) {
                cur_sec = Some(pos);
            } else {
                sections.push((name, Vec::new()));
                cur_sec = Some(sections.len() - 1);
            }
            continue;
        }
        if let Some(idx) = cur_sec {
            if let Some((k, v)) = raw.split_once('=') {
                let key = k.trim().to_lowercase();
                let val = v.trim().to_string();
                let entries = &mut sections[idx].1;
                if let Some((_, ev)) = entries.iter_mut().find(|(ek, _)| ek == &key) {
                    *ev = val;
                } else {
                    entries.push((key, val));
                }
            }
        }
    }
    Some(sections)
}

pub fn config_dir() -> Option<PathBuf> {
    std::env::var("RADAR_CONFIG_DIR")
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .map(|s| abspath(&s))
}

pub fn resolve_config_paths(explicit: Option<&Path>) -> (PathBuf, Option<PathBuf>, PathBuf) {
    if let Some(p) = explicit {
        let cfg_path = p.to_path_buf();
        let stem = cfg_path
            .file_stem()
            .map(|s| s.to_string_lossy().into_owned())
            .unwrap_or_else(|| "config".to_string());
        let local_path = cfg_path.with_file_name(format!("{stem}.local.ini"));
        return (cfg_path, None, local_path);
    }
    let base_ini = abspath("config.ini");
    if let Some(dir) = config_dir() {
        let ov_ini = dir.join("config.ini");
        let local_ini = dir.join("config.local.ini");
        return (base_ini, Some(ov_ini), local_ini);
    }
    (base_ini, None, abspath("config.local.ini"))
}

pub fn writable_config_paths() -> Result<(PathBuf, PathBuf), String> {
    let base_ini = abspath("config.ini");
    if let Some(dir) = config_dir() {
        std::fs::create_dir_all(&dir).map_err(|e| format!("创建配置目录失败: {e}"))?;
        let target_ini = dir.join("config.ini");
        if !target_ini.exists() {
            if !base_ini.exists() {
                return Err("config.ini 不存在".into());
            }
            std::fs::copy(&base_ini, &target_ini).map_err(|e| format!("复制 config.ini 失败: {e}"))?;
        }
        return Ok((target_ini, dir.join("config.local.ini")));
    }
    if !base_ini.exists() {
        return Err("config.ini 不存在".into());
    }
    Ok((base_ini, abspath("config.local.ini")))
}

pub fn load_config(path: Option<&Path>) -> RadarConfig {
    let (cfg_path, override_ini, local_path) = resolve_config_paths(path);
    let mut cfg = RadarConfig::default();
    let has_any = cfg_path.exists()
        || override_ini.as_ref().is_some_and(|p| p.exists())
        || local_path.exists();
    if !has_any {
        apply_env_and_city(&mut cfg, None);
        return cfg;
    }

    let mut files = Vec::new();
    if cfg_path.exists() {
        files.push(cfg_path);
    }
    if let Some(ov) = override_ini {
        if ov.exists() && !files.contains(&ov) {
            files.push(ov);
        }
    }
    if local_path.exists() && !files.contains(&local_path) {
        files.push(local_path);
    }

    for p in files {
        let Some(parsed) = parse_ini_file(&p) else {
            continue;
        };
        for (sec_name, kv) in parsed {
            if sec_name == "sources" {
                for (k, v) in kv {
                    let raw = v.trim().to_string();
                    cfg.sources.insert(k.clone(), raw.clone());
                    cfg.source_templates.insert(k, raw);
                }
                continue;
            }
            if let Some(sec_map) = cfg.sections.get_mut(&sec_name) {
                for (k, v) in kv {
                    if sec_map.contains_key(&k) {
                        let val = v.trim();
                        if !val.is_empty() || matches!(k.as_str(), "disabled_genres" | "push_cities") {
                            sec_map.insert(k, val.to_string());
                        }
                    }
                }
            }
        }
    }

    apply_env_and_city(&mut cfg, None);
    cfg
}

pub fn apply_env_and_city(cfg: &mut RadarConfig, cli: Option<&CliOverrides>) {
    let env_map = [
        ("RADAR_CITY", "radar", "city"),
        ("RADAR_WINDOW_DAYS", "radar", "window_days"),
        ("RADAR_CITY_CONCURRENCY", "radar", "city_concurrency"),
        ("RADAR_LLM_PROVIDER", "llm", "provider"),
        ("RADAR_LLM_BASE_URL", "llm", "base_url"),
        ("RADAR_LLM_MODE", "llm", "mode"),
        ("RADAR_LLM_MODEL", "llm", "model"),
        ("RADAR_LLM_KEY", "llm", "key"),
        ("RADAR_LLM_CONCURRENCY", "llm", "concurrency"),
        ("RADAR_PUSH_ENABLED", "push", "enabled"),
        ("RADAR_PUSH_CHANNEL", "push", "channel"),
        ("RADAR_PUSH_CITIES", "push", "push_cities"),
        ("RADAR_PUSH_FORMAT", "push", "format"),
        ("RADAR_PUSH_WEBHOOK", "push", "webhook"),
        ("RADAR_PUSH_KEY", "push", "pushkey"),
        ("RADAR_PUSH_SECRET", "push", "secret"),
        ("RADAR_FEISHU_WEBHOOK", "push", "feishu_webhook"),
        ("RADAR_FEISHU_SECRET", "push", "feishu_secret"),
        ("RADAR_WECOM_WEBHOOK", "push", "wecom_webhook"),
        ("RADAR_WECOM_KEY", "push", "wecom_key"),
        ("RADAR_DINGTALK_WEBHOOK", "push", "dingtalk_webhook"),
        ("RADAR_DINGTALK_SECRET", "push", "dingtalk_secret"),
        ("RADAR_BARK_URL", "push", "bark_url"),
        ("RADAR_BARK_KEY", "push", "bark_key"),
        ("RADAR_TELEGRAM_BOT_TOKEN", "push", "telegram_bot_token"),
        ("RADAR_TELEGRAM_CHAT_ID", "push", "telegram_chat_id"),
        ("RADAR_SERVERCHAN_SENDKEY", "push", "serverchan_sendkey"),
    ];
    for (env_k, sec, key) in env_map {
        if let Ok(val) = std::env::var(env_k) {
            let trimmed = val.trim();
            if !trimmed.is_empty() {
                cfg.set(sec, key, trimmed);
            }
        }
    }

    if let Some(c) = cli {
        if let Some(v) = &c.city {
            if !v.trim().is_empty() {
                cfg.set("radar", "city", v.trim());
            }
        }
        if let Some(v) = &c.provider {
            if !v.trim().is_empty() {
                cfg.set("llm", "provider", v.trim());
            }
        }
        if let Some(v) = &c.model {
            if !v.trim().is_empty() {
                cfg.set("llm", "model", v.trim());
            }
        }
        if let Some(v) = &c.base_url {
            if !v.trim().is_empty() {
                cfg.set("llm", "base_url", v.trim());
            }
        }
        if let Some(v) = &c.channel {
            if !v.trim().is_empty() {
                cfg.set("push", "channel", v.trim());
            }
        }
    }

    let city = normalize_city_name(cfg.get("radar", "city"));
    cfg.set("radar", "city", &city);
    cfg.set("extra", "city", &city);
    let preset = get_city_preset(&city);
    let city_url = urlencoding::encode(&city).into_owned();

    if city != "北京" {
        if !preset.adcode.is_empty() {
            if matches!(cfg.get("extra", "bili_area"), "" | "110000") {
                cfg.set("extra", "bili_area", &preset.adcode);
            }
            if matches!(cfg.get("extra", "cpp_city"), "" | "110000") {
                cfg.set("extra", "cpp_city", &preset.adcode);
            }
        }
        if !preset.damai_city.is_empty() && matches!(cfg.get("extra", "damai_city"), "" | "北京" | "101010100") {
            cfg.set("extra", "damai_city", &preset.damai_city);
        }
        if cfg.get("extra", "expo090_article").contains("7772") {
            cfg.set("extra", "expo090_article", "");
        }
    }

    let base = if !cfg.source_templates.items.is_empty() {
        cfg.source_templates.items.clone()
    } else {
        cfg.sources.items.clone()
    };

    if !base.is_empty() {
        let bendibao_city = if preset.bendibao_city.is_empty() {
            "bj".to_string()
        } else {
            preset.bendibao_city.clone()
        };
        let douban_city = if preset.douban_city.is_empty() {
            "beijing".to_string()
        } else {
            preset.douban_city.clone()
        };
        let artron_code = if preset.artron_code.is_empty() {
            format!("0-{city_url}")
        } else {
            preset.artron_code.clone()
        };
        let datexpo_code = datexpo_city_code(&city).to_string();

        let known_city = is_known_city(&city);
        let mut rendered = OrderedSources::default();
        for (sname, raw_row) in &base {
            let sname_low = sname.trim().to_lowercase();
            if city != "北京" && BEIJING_ONLY_SOURCES.contains(&sname_low.as_str()) {
                if let Some(parsed) = parse_source_row(raw_row) {
                    if parsed.enabled {
                        rendered.insert(
                            sname.clone(),
                            format!("{}|off|{}", parsed.kind, parsed.url),
                        );
                        continue;
                    }
                }
                rendered.insert(sname.clone(), raw_row.clone());
                continue;
            }

            if !known_city {
                let needs_preset_city = matches!(
                    sname_low.as_str(),
                    "bendibao" | "douban" | "datexpo" | "lianpu" | "huodong" | "bili" | "cpp" | "damai"
                );
                let has_custom_code = match sname_low.as_str() {
                    "bili" => !matches!(cfg.get("extra", "bili_area"), "" | "110000"),
                    "cpp" => !matches!(cfg.get("extra", "cpp_city"), "" | "110000"),
                    "damai" => !matches!(cfg.get("extra", "damai_city"), "" | "北京" | "101010100"),
                    _ => false,
                };
                if needs_preset_city && !has_custom_code {
                    if let Some(parsed) = parse_source_row(raw_row) {
                        if parsed.enabled {
                            rendered.insert(
                                sname.clone(),
                                format!("{}|off|{}", parsed.kind, parsed.url),
                            );
                            continue;
                        }
                    }
                }
            }

            let mut new_row = raw_row
                .replace("{city}", &city)
                .replace("{city_url}", &city_url)
                .replace("{bendibao_city}", &bendibao_city)
                .replace("{douban_city}", &douban_city)
                .replace("{artron_code}", &artron_code)
                .replace("{datexpo_code}", &datexpo_code);

            if city != "北京" {
                new_row = new_row
                    .replace("city=%E5%8C%97%E4%BA%AC", &format!("city={city_url}"))
                    .replace("1-%E5%8C%97%E4%BA%AC-0", &format!("{artron_code}-0"));
                if !preset.bendibao_city.is_empty() {
                    new_row = new_row.replace(
                        "m.bj.bendibao.com",
                        &format!("m.{}.bendibao.com", preset.bendibao_city),
                    );
                }
                if !preset.bendibao_host.is_empty() {
                    new_row = new_row.replace(
                        &format!("m.{bendibao_city}.bendibao.com"),
                        &preset.bendibao_host,
                    );
                }
                if !preset.douban_city.is_empty() {
                    new_row = new_row
                        .replace("beijing.douban.com", &format!("{}.douban.com", preset.douban_city))
                        .replace("/city/beijing", &format!("/city/{}", preset.douban_city))
                        .replace("/event/beijing", &format!("/event/{}", preset.douban_city))
                        .replace("/beijing/", &format!("/{}/", preset.douban_city));
                }
            }
            rendered.insert(sname.clone(), new_row);
        }
        cfg.sources = rendered;
        if cfg.source_templates.items.is_empty() {
            cfg.source_templates.items = base;
        }
    }
}

#[derive(Clone, Debug)]
pub struct ParsedSourceRow {
    pub kind: String,
    pub enabled: bool,
    pub url: String,
}

pub fn parse_source_row(val: &str) -> Option<ParsedSourceRow> {
    let head = val.split('#').next().unwrap_or("");
    let parts: Vec<&str> = head.split('|').map(|s| s.trim()).collect();
    if parts.len() < 3 {
        return None;
    }
    let kind = parts[0].to_uppercase();
    if !matches!(kind.as_str(), "H" | "J" | "S") {
        return None;
    }
    let enabled = matches!(parts[1].to_lowercase().as_str(), "on" | "true" | "1" | "yes");
    let url = parts[2].to_string();
    if !url.starts_with("http") {
        return None;
    }
    Some(ParsedSourceRow { kind, enabled, url })
}

pub fn local_keys(path: &Path) -> HashMap<(String, String), ()> {
    let mut out = HashMap::new();
    if let Some(parsed) = parse_ini_file(path) {
        for (sec, kv) in parsed {
            for (k, _) in kv {
                out.insert((sec.clone(), k), ());
            }
        }
    }
    out
}
