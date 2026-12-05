#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
大麦网 (damai.cn) 免登录项目列表抓取 —— mtop 网关直连

关键结论（2026-12-05 实测）：
  * 可用接口：mtop.damai.wireless.search.search  v1.0
  * 必需参数：keyword + returnItemOption=4
    （缺 returnItemOption 时接口照样返回 SUCCESS，但 total=0、projectInfo=[]，
      这是绝大多数“接口通但没数据”的真正原因）
  * 签名：sign = md5(token + "&" + t + "&" + appKey + "&" + data)
    token = _m_h5_tk cookie 中 "_" 之前的部分
  * 该接口有独立风控：请求过密会返回 RGV587_ERROR（x5step=2 / captchacapslidev2 滑块），
    且惩罚按“接口”生效，持续 40 分钟以上；同期的 cities.query / broadcast.list
    仍然正常。因此本脚本做了节流 + 自动降级。

用法：
    python3 damai_search.py                       # 默认：漫展 / 全国 / 第 1 页
    python3 damai_search.py -k 演唱会 -c 110100     # 北京演唱会
    python3 damai_search.py -k 漫展 --all           # 翻完所有页
    python3 damai_search.py -k 漫展 --json          # 输出原始 JSON

依赖：仅标准库。
"""

import argparse
import hashlib
import http.cookiejar
import json
import re
import sys
import time
import urllib.parse
import urllib.request

# ---------------------------------------------------------------- 常量

APP_KEY = "12574478"
JSV = "2.7.5"
MTOP_HOST = "https://mtop.damai.cn/h5/"
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
      "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")

API_SEARCH = "mtop.damai.wireless.search.search"
API_CITIES = "mtop.damai.wireless.cities.query"
API_BROADCAST = "mtop.damai.wireless.search.broadcast.list"

# 全国 / 海外 的 cityId（来自 cities.query 实测返回）
CITY_NATIONWIDE = 0
CITY_OVERSEAS = 990990

PUNISH_RET = "FAIL_SYS_USER_VALIDATE"
PUNISH_CODE = "RGV587"


class DamaiPunish(RuntimeError):
    """接口被风控拦截（RGV587 / x5sec 滑块）。"""


class DamaiError(RuntimeError):
    pass


# ---------------------------------------------------------------- 工具

def md5(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def strip_tags(s: str) -> str:
    """列表里 name 字段带 <span class="c4">高亮标签，需要去掉。"""
    if not s:
        return ""
    s = re.sub(r"<[^>]+>", "", s)
    s = s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">") \
         .replace("&quot;", '"').replace("&#39;", "'").replace("&nbsp;", " ")
    return s.strip()


# ---------------------------------------------------------------- 客户端

class DamaiClient:
    def __init__(self, timeout=20, min_interval=6.0):
        self.timeout = timeout
        self.min_interval = min_interval      # 两次 search.search 之间的最小间隔（秒）
        self._last_search = 0.0
        self._jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self._jar))
        self._token = ""

    # ---------- 底层 ----------

    def _cookie(self, name):
        for c in self._jar:
            if c.name == name:
                return c.value
        return ""

    def _get(self, url):
        req = urllib.request.Request(url, headers={
            "User-Agent": UA,
            "Referer": "https://m.damai.cn/",
            "Accept": "application/json",
            "Accept-Language": "zh-CN,zh;q=0.9",
        })
        with self._opener.open(req, timeout=self.timeout) as r:
            return r.read().decode("utf-8", "replace")

    def _unsigned(self, api, ver, data_str=None):
        p = {"jsv": JSV, "appKey": APP_KEY, "t": str(int(time.time() * 1000)),
             "api": api, "v": ver, "type": "originaljson",
             "dataType": "json", "timeout": "20000"}
        if data_str is not None:
            p["data"] = data_str
        return self._get(MTOP_HOST + api + "/" + ver + "/?" + urllib.parse.urlencode(p))

    def _signed(self, api, ver, data_str):
        t = str(int(time.time() * 1000))
        sign = md5(self._token + "&" + t + "&" + APP_KEY + "&" + data_str)
        p = {"jsv": JSV, "appKey": APP_KEY, "t": t, "sign": sign,
             "api": api, "v": ver, "type": "originaljson",
             "dataType": "json", "timeout": "20000", "data": data_str}
        return self._get(MTOP_HOST + api + "/" + ver + "/?" + urllib.parse.urlencode(p))

    def handshake(self, api=API_CITIES, ver="1.0", data='{"queryType":1}'):
        """拿 _m_h5_tk。用 cities.query 做握手：它不会被 search 的独立风控牵连，
        而且顺带把城市表缓存下来。"""
        self._unsigned(api, ver, data)
        raw = self._cookie("_m_h5_tk")
        if not raw:
            raise DamaiError("握手失败：没有拿到 _m_h5_tk（可能整机 IP 已被风控）")
        self._token = raw.split("_")[0]
        return self._token

    def call(self, api, ver, data_obj, signed=True):
        data_str = json.dumps(data_obj, separators=(",", ":"), ensure_ascii=False)
        if signed and not self._token:
            self.handshake()
        body = self._signed(api, ver, data_str) if signed else self._unsigned(api, ver, data_str)
        try:
            j = json.loads(body)
        except ValueError:
            raise DamaiError("返回不是 JSON: " + body[:200])
        ret = j.get("ret") or []
        ret_str = " | ".join(ret) if isinstance(ret, list) else str(ret)
        if PUNISH_CODE in ret_str or PUNISH_RET in ret_str:
            raise DamaiPunish(ret_str)
        if not ret_str.startswith("SUCCESS"):
            raise DamaiError(ret_str or "未知错误")
        return j

    # ---------- 业务 ----------

    def cities(self):
        j = self.call(API_CITIES, "1.0", {"queryType": 1})
        out = {}
        for area in (j.get("data") or {}).get("areas") or []:
            for c in area.get("cities") or []:
                name = c.get("name")
                if name and name not in out:
                    out[name] = {"cityId": c.get("cityId"), "damaiId": c.get("damaiId")}
        return out

    def search(self, keyword, page=1, page_size=30, city_id=CITY_NATIONWIDE):
        wait = self.min_interval - (time.time() - self._last_search)
        if wait > 0:
            time.sleep(wait)
        payload = {
            "cityId": city_id,
            "longitude": 0,
            "latitude": 0,
            "pageIndex": page,
            "pageSize": page_size,
            "keyword": keyword,
            "sourceType": 11,          # 11 = H5（支付宝小程序是 18）
            "returnItemOption": 4,     # ★ 必须，缺它 total 恒为 0
            "distanceCityId": 852,     # 定位城市，缺省也行；852=北京
            "option": 434,
        }
        try:
            j = self.call(API_SEARCH, "1.0", payload)
        finally:
            self._last_search = time.time()
        d = j.get("data") or {}
        return d.get("total") or 0, d.get("projectInfo") or []

    def broadcast(self, city_id=852):
        """降级通道：正在热抢 / 广播位项目。不可按关键词过滤，但字段结构与 search 一致。"""
        j = self.call(API_BROADCAST, "1.0", {"cityId": city_id})
        items = []
        for mod in (j.get("data") or {}).get("modules") or []:
            items.extend(mod.get("items") or [])
        top = (j.get("data") or {}).get("top")
        if top:
            items.insert(0, top)
        return items


# ---------------------------------------------------------------- 归一化

def _parse_show_time(s):
    """showTime 可能是 '2026.12.19 周六 10:00' 或 '2027.01.01-01.03' 或 '2026.12.26-12.27'。
    返回 (start_date, end_date)，都是 YYYY-MM-DD 或 None。"""
    if not s:
        return None, None
    s = s.strip()
    m = re.match(r"^(\d{4})\.(\d{1,2})\.(\d{1,2})\s*-\s*(?:(\d{4})\.)?(\d{1,2})\.(\d{1,2})", s)
    if m:
        y1, mo1, d1, y2, mo2, d2 = m.groups()
        start = "%s-%02d-%02d" % (y1, int(mo1), int(d1))
        end = "%s-%02d-%02d" % (y2 or y1, int(mo2), int(d2))
        return start, end
    m = re.match(r"^(\d{4})\.(\d{1,2})\.(\d{1,2})", s)
    if m:
        y, mo, d = m.groups()
        one = "%s-%02d-%02d" % (y, int(mo), int(d))
        return one, one
    return None, None


def normalize(it):
    """列表项 JSON -> 周末雷达需要的字段。字段名取自 search.search 实测返回。"""
    item_id = it.get("id") or it.get("itemId")
    start, end = _parse_show_time(it.get("showTime"))
    name = strip_tags(it.get("name") or it.get("title") or "")
    city = it.get("cityName") or it.get("venueCity") or ""
    venue = it.get("venueName") or ""
    price = it.get("priceStr") or it.get("formattedPriceStr") or it.get("priceLow") or ""
    schema = it.get("schema") or ""
    link = ""
    m = re.search(r"[?&]id=(\d+)", schema)
    if m:
        link = "https://detail.damai.cn/item.htm?id=" + m.group(1)
    elif item_id:
        link = "https://detail.damai.cn/item.htm?id=%s" % item_id
    return {
        "id": item_id,
        "title": name,
        "start_date": start,
        "end_date": end,
        "show_time_raw": it.get("showTime") or "",
        "city": city,
        "venue": venue,
        "price": price,
        "url": link,
        "category": it.get("guideCategoryName") or it.get("categoryName") or "",
    }


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description="大麦网免登录项目列表（mtop）")
    ap.add_argument("-k", "--keyword", default="漫展")
    ap.add_argument("-c", "--city", default="全国",
                    help="城市名或 damaiId 数字（默认 全国；也接受 北京/上海/广州/深圳… "
                         "或直接给 damaiId，如北京 852）。注意 search 用的是 damaiId，不是 cityId。")
    ap.add_argument("-p", "--page", type=int, default=1)
    ap.add_argument("-n", "--page-size", type=int, default=30)
    ap.add_argument("--all", action="store_true", help="翻完所有页（自动节流）")
    ap.add_argument("--json", action="store_true", help="打印原始 JSON 而不是表格")
    ap.add_argument("--interval", type=float, default=6.0, help="请求最小间隔秒数，默认 6")
    ap.add_argument("--fallback", action="store_true",
                    help="search 被风控时改用 broadcast.list（不可按关键词过滤）")
    a = ap.parse_args(argv)

    cli = DamaiClient(min_interval=a.interval)
    try:
        cli.handshake()
    except DamaiError as e:
        print("[握手失败] %s" % e, file=sys.stderr)
        return 2

    # 城市名 -> damaiId（search 用的是 damaiId，不是 cityId）
    city_id = a.city
    if not str(a.city).lstrip("-").isdigit():
        try:
            table = cli.cities()
        except (DamaiError, DamaiPunish) as e:
            print("[城市表获取失败] %s" % e, file=sys.stderr)
            return 2
        hit = table.get(str(a.city).strip())
        if not hit:
            print("[城市未找到] %s；可用示例：%s" % (a.city, "、".join(list(table)[:12])),
                  file=sys.stderr)
            return 2
        city_id = hit["damaiId"]
    else:
        city_id = int(a.city)

    records, total = [], 0
    try:
        page = a.page
        while True:
            total, items = cli.search(a.keyword, page=page, page_size=a.page_size,
                                      city_id=city_id)
            records.extend(normalize(x) for x in items)
            if not a.all or not items or len(records) >= total:
                break
            page += 1
    except DamaiPunish as e:
        print("[search.search 被风控] %s" % e, file=sys.stderr)
        print("  该接口的滑块惩罚按接口生效，通常持续 40 分钟以上；期间可改用 --fallback。",
              file=sys.stderr)
        if not a.fallback:
            return 3
        items = cli.broadcast(city_id=city_id or 852)
        records = [normalize(x) for x in items]
        total = len(records)
        print("  [降级] broadcast.list 返回 %d 条（非关键词过滤）" % total, file=sys.stderr)
    except DamaiError as e:
        print("[接口错误] %s" % e, file=sys.stderr)
        return 4

    if a.json:
        print(json.dumps(records, ensure_ascii=False, indent=2))
        return 0

    print("keyword=%s city=%s(damaiId=%s) total=%d 返回=%d" % (a.keyword, a.city, city_id, total, len(records)))
    for r in records:
        print("%s ~ %s | %-6s | %-28s | %-10s | %s" % (
            r["start_date"] or "?", r["end_date"] or "?",
            r["city"][:6], r["title"][:28], r["price"][:10], r["url"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
