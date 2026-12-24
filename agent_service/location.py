from __future__ import annotations

import ipaddress
import math
from typing import Any, Optional

import httpx

# 13 个支持城市的城区预设（与 src/core/config.rs 对齐，常用核心城区排前）
CITY_DISTRICTS: dict[str, list[str]] = {
    "北京": [
        "朝阳区", "海淀区", "东城区", "西城区", "丰台区", "石景山区",
        "通州区", "昌平区", "顺义区", "大兴区", "房山区", "门头沟区",
        "怀柔区", "平谷区", "密云区", "延庆区",
    ],
    "上海": [
        "浦东新区", "黄浦区", "静安区", "徐汇区", "长宁区", "杨浦区",
        "普陀区", "虹口区", "闵行区", "宝山区", "嘉定区", "青浦区",
        "松江区", "奉贤区", "金山区", "崇明区",
    ],
    "广州": [
        "天河区", "越秀区", "海珠区", "荔湾区", "白云区", "黄埔区",
        "番禺区", "花都区", "南沙区", "从化区", "增城区",
    ],
    "深圳": [
        "南山区", "福田区", "罗湖区", "宝安区", "龙华区", "龙岗区",
        "盐田区", "坪山区", "光明区", "大鹏新区",
    ],
    "杭州": [
        "西湖区", "上城区", "拱墅区", "滨江区", "余杭区", "萧山区",
        "临平区", "钱塘区", "富阳区", "临安区", "桐庐县", "淳安县", "建德市",
    ],
    "成都": [
        "锦江区", "青羊区", "武侯区", "高新区", "成华区", "金牛区",
        "天府新区", "双流区", "龙泉驿区", "温江区", "郫都区", "新都区", "青白江区", "新津区",
    ],
    "武汉": [
        "武昌区", "江汉区", "江岸区", "洪山区", "汉阳区", "硚口区",
        "青山区", "东湖高新区", "东西湖区", "江夏区", "汉南区", "蔡甸区", "黄陂区", "新洲区",
    ],
    "南京": [
        "玄武区", "鼓楼区", "秦淮区", "建邺区", "栖霞区", "雨花台区",
        "江宁区", "浦口区", "六合区", "溧水区", "高淳区",
    ],
    "西安": [
        "雁塔区", "碑林区", "莲湖区", "新城区", "未央区", "曲江新区",
        "高新区", "长安区", "灞桥区", "临潼区", "阎良区", "高陵区", "鄠邑区",
    ],
    "重庆": [
        "渝中区", "江北区", "南岸区", "沙坪坝区", "九龙坡区", "渝北区",
        "两江新区", "巴南区", "大渡口区", "北碚区", "万州区", "涪陵区",
    ],
    "苏州": [
        "姑苏区", "工业园区", "高新区", "吴中区", "相城区", "吴江区",
        "昆山市", "常熟市", "张家港市", "太仓市", "虎丘区",
    ],
    "天津": [
        "和平区", "河西区", "南开区", "河东区", "河北区", "红桥区",
        "滨海新区", "西青区", "东丽区", "津南区", "北辰区", "武清区", "宝坻区",
    ],
    "长沙": [
        "岳麓区", "芙蓉区", "天心区", "开福区", "雨花区", "望城区",
        "长沙县", "宁乡市", "浏阳市",
    ],
}

# 核心城区质心坐标（用于浏览器 GPS 经纬度零依赖离线反查）
DISTRICT_CENTROIDS: dict[str, list[tuple[str, float, float]]] = {
    "北京": [
        ("朝阳区", 39.9219, 116.4436),
        ("海淀区", 39.9599, 116.2981),
        ("东城区", 39.9288, 116.4164),
        ("西城区", 39.9123, 116.3659),
        ("丰台区", 39.8585, 116.2870),
        ("石景山区", 39.9056, 116.2229),
        ("通州区", 39.9097, 116.6564),
        ("昌平区", 40.2207, 116.2312),
        ("顺义区", 40.1301, 116.6546),
        ("大兴区", 39.7269, 116.3414),
    ],
    "上海": [
        ("浦东新区", 31.2215, 121.5444),
        ("黄浦区", 31.2316, 121.4844),
        ("静安区", 31.2279, 121.4482),
        ("徐汇区", 31.1885, 121.4365),
        ("长宁区", 31.2204, 121.4246),
        ("杨浦区", 31.2595, 121.5261),
        ("普陀区", 31.2495, 121.3970),
        ("虹口区", 31.2645, 121.5051),
        ("闵行区", 31.1128, 121.3817),
        ("青浦区", 31.1507, 121.1242),
    ],
    "广州": [
        ("天河区", 23.1246, 113.3612),
        ("越秀区", 23.1289, 113.2668),
        ("海珠区", 23.0837, 113.3174),
        ("荔湾区", 23.1258, 113.2442),
        ("白云区", 23.1579, 113.2732),
        ("黄埔区", 23.1815, 113.4597),
        ("番禺区", 22.9377, 113.3842),
    ],
    "深圳": [
        ("南山区", 22.5333, 113.9304),
        ("福田区", 22.5229, 114.0545),
        ("罗湖区", 22.5484, 114.1316),
        ("宝安区", 22.5533, 113.8831),
        ("龙华区", 22.6566, 114.0294),
        ("龙岗区", 22.7209, 114.2469),
        ("盐田区", 22.5570, 114.2368),
    ],
    "杭州": [
        ("西湖区", 30.2594, 120.1302),
        ("上城区", 30.2424, 120.1693),
        ("拱墅区", 30.3193, 120.1421),
        ("滨江区", 30.2084, 120.2119),
        ("余杭区", 30.4189, 120.2994),
        ("萧山区", 30.1837, 120.2645),
    ],
    "成都": [
        ("锦江区", 30.6574, 104.0832),
        ("青羊区", 30.6739, 104.0616),
        ("武侯区", 30.6423, 104.0430),
        ("高新区", 30.5833, 104.0657),
        ("成华区", 30.6599, 104.1014),
        ("金牛区", 30.6913, 104.0522),
    ],
    "武汉": [
        ("武昌区", 30.5536, 114.3162),
        ("江汉区", 30.6015, 114.2709),
        ("江岸区", 30.6003, 114.3094),
        ("洪山区", 30.5003, 114.3438),
        ("汉阳区", 30.5537, 114.2185),
        ("东湖高新区", 30.4836, 114.4146),
    ],
    "南京": [
        ("玄武区", 32.0486, 118.7977),
        ("鼓楼区", 32.0663, 118.7697),
        ("秦淮区", 32.0205, 118.7945),
        ("建邺区", 32.0037, 118.7316),
        ("栖霞区", 32.0962, 118.9092),
        ("江宁区", 31.9526, 118.8399),
    ],
    "西安": [
        ("雁塔区", 34.2224, 108.9486),
        ("碑林区", 34.2305, 108.9343),
        ("莲湖区", 34.2656, 108.9401),
        ("新城区", 34.2664, 108.9608),
        ("未央区", 34.2929, 108.9468),
        ("曲江新区", 34.2121, 108.9722),
    ],
    "重庆": [
        ("渝中区", 29.5527, 106.5688),
        ("江北区", 29.6067, 106.5743),
        ("南岸区", 29.5231, 106.5635),
        ("沙坪坝区", 29.5411, 106.4575),
        ("九龙坡区", 29.5023, 106.5107),
        ("渝北区", 29.7181, 106.6312),
    ],
    "苏州": [
        ("姑苏区", 31.3117, 120.6196),
        ("工业园区", 31.3204, 120.7064),
        ("高新区", 31.2983, 120.5515),
        ("吴中区", 31.2623, 120.6322),
        ("相城区", 31.3688, 120.6424),
    ],
    "天津": [
        ("和平区", 39.1172, 117.2147),
        ("河西区", 39.1095, 117.2233),
        ("南开区", 39.1382, 117.1507),
        ("河东区", 39.1283, 117.2516),
        ("滨海新区", 39.0033, 117.7104),
    ],
    "长沙": [
        ("岳麓区", 28.2352, 112.9313),
        ("芙蓉区", 28.1844, 113.0326),
        ("天心区", 28.1127, 112.9899),
        ("开福区", 28.2558, 112.9862),
        ("雨花区", 28.1354, 113.0357),
    ],
}

# 热门商圈/地标到城区的映射（与 src/core/geo.rs 互补）
LANDMARK_TO_DISTRICT: dict[str, dict[str, str]] = {
    "北京": {
        "中国国际展览中心": "朝阳区",
        "朝阳大悦城": "朝阳区",
        "国家会议中心": "朝阳区",
        "农业展览馆": "朝阳区",
        "国家体育场": "朝阳区",
        "奥林匹克": "朝阳区",
        "三里屯": "朝阳区",
        "望京": "朝阳区",
        "国贸": "朝阳区",
        "798": "朝阳区",
        "酒仙桥": "朝阳区",
        "大望路": "朝阳区",
        "鸟巢": "朝阳区",
        "水立方": "朝阳区",
        "工体": "朝阳区",
        "奥森": "朝阳区",
        "国展": "朝阳区",
        "农展馆": "朝阳区",
        "亮马桥": "朝阳区",
        "双井": "朝阳区",
        "中关村": "海淀区",
        "五道口": "海淀区",
        "上地": "海淀区",
        "西二旗": "海淀区",
        "清河": "海淀区",
        "世纪坛": "海淀区",
        "清华": "海淀区",
        "北大": "海淀区",
        "国图": "海淀区",
        "魏公村": "海淀区",
        "公主坟": "海淀区",
        "王府井": "东城区",
        "东直门": "东城区",
        "南锣鼓巷": "东城区",
        "中国美术馆": "东城区",
        "国家博物馆": "东城区",
        "故宫": "东城区",
        "国博": "东城区",
        "雍和宫": "东城区",
        "前门": "东城区",
        "西单": "西城区",
        "金融街": "西城区",
        "北京展览馆": "西城区",
        "国家大剧院": "西城区",
        "天桥艺术中心": "西城区",
        "北展": "西城区",
        "什刹海": "西城区",
        "首钢": "石景山区",
        "亦庄": "大兴区",
        "大红门": "丰台区",
        "丽泽": "丰台区",
        "顺义馆": "顺义区",
        "副中心": "通州区",
        "运河": "通州区",
        "回龙观": "昌平区",
        "天通苑": "昌平区",
    },
    "上海": {
        "新国际博览中心": "浦东新区",
        "浦东美术馆": "浦东新区",
        "中华艺术宫": "浦东新区",
        "陆家嘴": "浦东新区",
        "张江": "浦东新区",
        "世博": "浦东新区",
        "前滩": "浦东新区",
        "世纪公园": "浦东新区",
        "静安寺": "静安区",
        "大悦城": "静安区",
        "南京西路": "静安区",
        "徐家汇": "徐汇区",
        "漕河泾": "徐汇区",
        "西岸": "徐汇区",
        "武康路": "徐汇区",
        "人民广场": "黄浦区",
        "新天地": "黄浦区",
        "外滩": "黄浦区",
        "上海博物馆": "黄浦区",
        "上海大剧院": "黄浦区",
        "中山公园": "长宁区",
        "五角场": "杨浦区",
        "国家会展中心": "青浦区",
        "虹桥": "闵行区",
    },
    "深圳": {
        "科技园": "南山区",
        "高新园": "南山区",
        "海岸城": "南山区",
        "海上世界": "南山区",
        "华侨城": "南山区",
        "深圳湾": "南山区",
        "后海": "南山区",
        "蛇口": "南山区",
        "西丽": "南山区",
        "深大": "南山区",
        "大学城": "南山区",
        "oct": "南山区",
        "市民中心": "福田区",
        "会展中心": "福田区",
        "车公庙": "福田区",
        "华强北": "福田区",
        "岗厦": "福田区",
        "莲花山": "福田区",
        "欢乐港湾": "宝安区",
        "前海": "宝安区",
        "壹方城": "宝安区",
        "万象城": "罗湖区",
        "东门": "罗湖区",
        "深圳北站": "龙华区",
        "坂田": "龙岗区",
        "大运": "龙岗区",
        "大梅沙": "盐田区",
    },
    "广州": {
        "珠江新城": "天河区",
        "体育西": "天河区",
        "太古汇": "天河区",
        "天河城": "天河区",
        "广州塔": "海珠区",
        "琶洲": "海珠区",
        "北京路": "越秀区",
        "永庆坊": "荔湾区",
        "科学城": "黄埔区",
        "大学城": "番禺区",
    },
    "杭州": {
        "西溪": "西湖区",
        "浙大": "西湖区",
        "钱江新城": "上城区",
        "湖滨": "上城区",
        "武林": "拱墅区",
        "奥体": "滨江区",
        "未来科技城": "余杭区",
        "良渚": "余杭区",
        "国际博览中心": "萧山区",
    },
    "成都": {
        "太古里": "锦江区",
        "春熙路": "锦江区",
        "宽窄巷子": "青羊区",
        "天府广场": "青羊区",
        "东郊记忆": "成华区",
        "世纪城": "武侯区",
        "天府软件园": "高新区",
        "金融城": "高新区",
        "西博城": "天府新区",
    },
}


# 13 城中英文/简称标准化映射（适配浏览器/IP 定位返回的英文城市名与“XX市”）
CITY_ALIASES: dict[str, str] = {
    "北京": "北京", "北京市": "北京", "beijing": "北京", "peking": "北京",
    "上海": "上海", "上海市": "上海", "shanghai": "上海",
    "广州": "广州", "广州市": "广州", "guangzhou": "广州", "canton": "广州",
    "深圳": "深圳", "深圳市": "深圳", "shenzhen": "深圳",
    "杭州": "杭州", "杭州市": "杭州", "hangzhou": "杭州",
    "成都": "成都", "成都市": "成都", "chengdu": "成都",
    "武汉": "武汉", "武汉市": "武汉", "wuhan": "武汉",
    "南京": "南京", "南京市": "南京", "nanjing": "南京",
    "西安": "西安", "西安市": "西安", "xian": "西安", "xi'an": "西安",
    "重庆": "重庆", "重庆市": "重庆", "chongqing": "重庆",
    "苏州": "苏州", "苏州市": "苏州", "suzhou": "苏州",
    "天津": "天津", "天津市": "天津", "tianjin": "天津",
    "长沙": "长沙", "长沙市": "长沙", "changsha": "长沙",
}


def normalize_supported_city(raw: Optional[str]) -> str:
    """Normalize Chinese/English city names to a supported preset name if matched."""
    text = (raw or "").strip()
    if not text:
        return ""
    low = text.lower().replace(" city", "").strip()
    if low in CITY_ALIASES:
        return CITY_ALIASES[low]
    for alias, canonical in CITY_ALIASES.items():
        if alias in low:
            return canonical
    return text


def _is_global_ip(ip_str: str) -> bool:
    clean = (ip_str or "").strip()
    if not clean:
        return False
    try:
        addr = ipaddress.ip_address(clean)
        return addr.is_global
    except ValueError:
        return False


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _strip_district_suffix(name: str) -> str:
    s = name.strip()
    for suf in ("新区", "区", "县", "市"):
        if s.endswith(suf) and len(s) > len(suf) + 1:
            return s[: -len(suf)]
    return s


def event_district(city: str, district: str, venue: str = "") -> str:
    """活动地址不同于用户定位：不默认北京，不跨城匹配，不从标题推测。"""
    city = CITY_ALIASES.get(city.strip().lower(), city.strip())
    districts = CITY_DISTRICTS.get(city, ())
    venue = venue.strip()
    if not districts or "线上" in venue or venue.lower() == "online":
        return ""
    raw = district.strip()
    for d in districts:
        if raw in (d, _strip_district_suffix(d), city + d, city + "市" + d):
            return d
    if not venue:
        return ""
    explicit = [d for d in districts if d in venue or venue == _strip_district_suffix(d)]
    if explicit:
        return explicit[0] if len(explicit) == 1 else ""
    # 本地兜底只接受场馆开头的具体地标，不用用户定位中的任意子串或泛称。
    place = venue.removeprefix(city + "市").removeprefix(city).lstrip(" ·-|")
    landmarks = LANDMARK_TO_DISTRICT.get(city, {})
    hits = {d for key, d in landmarks.items() if len(key) >= 3 and key in venue}
    if len(hits) == 1 and any(
        len(key) >= 3 and (venue.startswith(key) or place.startswith(key)) for key in landmarks
    ):
        return hits.pop()
    return ""


def get_suggested_districts(city: str, limit: int = 8) -> list[str]:
    clean_city = (city or "北京").strip() or "北京"
    items = CITY_DISTRICTS.get(clean_city) or []
    return items[: max(1, limit)]


def _match_district_in_city(city: str, text: str) -> str:
    clean = (text or "").strip()
    if not clean:
        return ""
    districts = CITY_DISTRICTS.get(city) or []
    for d in districts:
        if d in clean:
            return d
    for d in districts:
        short = _strip_district_suffix(d)
        if len(short) >= 2 and short in clean:
            return d

    landmarks = LANDMARK_TO_DISTRICT.get(city) or {}
    low = clean.lower()
    for kw, dist in sorted(landmarks.items(), key=lambda kv: len(kv[0]), reverse=True):
        if kw.lower() in low:
            return dist
    return ""


def format_location_label(loc: dict[str, Any] | None) -> str:
    if not isinstance(loc, dict):
        return ""
    city = str(loc.get("city") or "").strip()
    district = str(loc.get("district") or "").strip()
    area = str(loc.get("area") or "").strip()
    if not district and not area:
        existing_label = str(loc.get("label") or "").strip()
        return existing_label

    parts: list[str] = []
    if city:
        parts.append(city)
    if district and area and area != district and district not in area:
        parts.append(f"{district}（{area}）")
    elif district:
        parts.append(district)
    elif area:
        parts.append(area)
    return " · ".join(parts)


def resolve_location(
    *,
    city: Optional[str] = None,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    district: Optional[str] = None,
    area: Optional[str] = None,
    source: Optional[str] = None,
) -> dict[str, Any]:
    """Resolve coordinates, district name, or landmark text into a normalized UserLocation dict."""
    raw_city = (city or "").strip()
    target_city = normalize_supported_city(raw_city)
    raw_district = (district or "").strip()
    raw_area = (area or "").strip()

    if lat is not None and lon is not None:
        lat_f = float(lat)
        lon_f = float(lon)
        best_city = ""
        best_dist = ""
        best_km = float("inf")
        for c_name, rows in DISTRICT_CENTROIDS.items():
            for d_name, d_lat, d_lon in rows:
                km = _haversine_km(lat_f, lon_f, d_lat, d_lon)
                if km < best_km:
                    best_km = km
                    best_city = c_name
                    best_dist = d_name

        if best_km <= 80.0:
            res: dict[str, Any] = {
                "ok": True,
                "city": best_city,
                "district": best_dist,
                "area": raw_area,
                "lat": round(lat_f, 6),
                "lon": round(lon_f, 6),
                "source": source or "geolocation",
                "distance_km": round(best_km, 2),
                "supported_city": best_city in CITY_DISTRICTS,
            }
            res["label"] = format_location_label(res)
            return res

        fallback_area = raw_area or f"{lat_f:.3f},{lon_f:.3f}"
        res = {
            "ok": True,
            "city": target_city,
            "district": "",
            "area": fallback_area,
            "lat": round(lat_f, 6),
            "lon": round(lon_f, 6),
            "source": source or "geolocation",
            "supported_city": target_city in CITY_DISTRICTS,
            "note": "坐标不在 13 个支持城市范围内",
        }
        res["label"] = format_location_label(res)
        return res

    eff_city = target_city or "北京"
    matched_district = ""
    if raw_district:
        matched_district = _match_district_in_city(eff_city, raw_district) or raw_district

    landmark_area = raw_area
    if raw_area and not matched_district:
        matched_district = _match_district_in_city(eff_city, raw_area)
        if matched_district and (raw_area == matched_district or _strip_district_suffix(matched_district) == raw_area):
            landmark_area = ""

    # If city wasn't matched directly, also check landmarks across other cities only when city wasn't explicitly constrained
    if not matched_district and not target_city and raw_area:
        for c_name in CITY_DISTRICTS:
            m = _match_district_in_city(c_name, raw_area)
            if m:
                eff_city = c_name
                matched_district = m
                break

    eff_source = source or ("district_pick" if raw_district and not raw_area else "manual")
    out: dict[str, Any] = {
        "ok": True,
        "city": eff_city,
        "district": matched_district,
        "area": landmark_area,
        "source": eff_source,
        "supported_city": eff_city in CITY_DISTRICTS,
    }
    out["label"] = format_location_label(out)
    return out


async def resolve_location_by_ip(
    client_ip: str = "",
    *,
    client: Optional[httpx.AsyncClient] = None,
) -> dict[str, Any]:
    """Best-effort city/coordinate lookup by IP for plain HTTP environments."""
    ip_suffix = client_ip.strip() if _is_global_ip(client_ip) else ""

    async def _get_json(url: str) -> dict[str, Any]:
        if client is not None:
            resp = await client.get(url)
            resp.raise_for_status()
            return resp.json()
        async with httpx.AsyncClient(trust_env=True, timeout=3.5) as local_client:
            resp = await local_client.get(url)
            resp.raise_for_status()
            return resp.json()

    raw_city = ""
    raw_region = ""
    lat_val: Optional[float] = None
    lon_val: Optional[float] = None

    # Provider 1: ipwho.is
    try:
        d1 = await _get_json(f"https://ipwho.is/{ip_suffix}" if ip_suffix else "https://ipwho.is/")
        if d1.get("success") is not False and (d1.get("city") or d1.get("latitude") is not None):
            raw_city = str(d1.get("city") or "").strip()
            raw_region = str(d1.get("region") or "").strip()
            if d1.get("latitude") is not None and d1.get("longitude") is not None:
                lat_val = float(d1["latitude"])
                lon_val = float(d1["longitude"])
    except Exception:
        pass

    # Provider 2 fallback: ip-api.com (Chinese city names supported)
    if not raw_city and lat_val is None:
        try:
            q = f"http://ip-api.com/json/{ip_suffix}?lang=zh-CN&fields=status,city,regionName,lat,lon" if ip_suffix else "http://ip-api.com/json/?lang=zh-CN&fields=status,city,regionName,lat,lon"
            d2 = await _get_json(q)
            if d2.get("status") == "success":
                raw_city = str(d2.get("city") or "").strip()
                raw_region = str(d2.get("regionName") or "").strip()
                if d2.get("lat") is not None and d2.get("lon") is not None:
                    lat_val = float(d2["lat"])
                    lon_val = float(d2["lon"])
        except Exception:
            pass

    if not raw_city and not raw_region and lat_val is None:
        return {"ok": False, "error": "无法通过 IP 获取当前位置"}

    norm_city = normalize_supported_city(raw_city)
    if norm_city not in CITY_DISTRICTS and raw_region:
        reg_norm = normalize_supported_city(raw_region)
        if reg_norm in CITY_DISTRICTS:
            norm_city = reg_norm

    if norm_city in CITY_DISTRICTS:
        res: dict[str, Any] = {
            "ok": True,
            "city": norm_city,
            "district": "",
            "area": "",
            "source": "ip",
            "supported_city": True,
            "raw_city": raw_city or raw_region,
        }
        if lat_val is not None and lon_val is not None:
            coord_res = resolve_location(city=norm_city, lat=lat_val, lon=lon_val, source="ip")
            if coord_res.get("city") == norm_city and coord_res.get("district"):
                res["district"] = coord_res["district"]
            res["lat"] = coord_res.get("lat")
            res["lon"] = coord_res.get("lon")
        res["label"] = format_location_label(res) or norm_city
        return res

    if lat_val is not None and lon_val is not None:
        coord_res = resolve_location(city=raw_city or raw_region, lat=lat_val, lon=lon_val, source="ip")
        coord_res["raw_city"] = raw_city or raw_region
        return coord_res

    return {
        "ok": True,
        "city": norm_city or raw_city or raw_region,
        "district": "",
        "area": "",
        "source": "ip",
        "supported_city": False,
        "raw_city": raw_city or raw_region,
        "label": norm_city or raw_city or raw_region,
    }
