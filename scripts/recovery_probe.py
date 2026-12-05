#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
weekend-radar 抓取恢复验证脚本（2026-12-05 实机跑通）
覆盖两个被反爬挡住的目标：
  目标1  090expo.com   会话级 safecode 门槛（明文 4 位数字）
  目标2  cnena.com     UA 黑名单（不是 IP WAF）

零第三方依赖，只用标准库。

用法:
  python3 recovery_probe.py 090 list                 # 列表页 -> 文章链接 + 年月/城市定位
  python3 recovery_probe.py 090 article 7858         # 单篇 -> 结构化事件 JSON
  python3 recovery_probe.py 090 month 2026 12        # 当月全部省份排期表 -> 汇总
  python3 recovery_probe.py 090 rate                 # 频控/门槛探测
  python3 recovery_probe.py cnena ua                 # UA 黑名单边界矩阵
  python3 recovery_probe.py cnena list               # /showroom/ 列表 -> 条目链接
  python3 recovery_probe.py cnena article URL        # 详情页 -> 名称/日期/地点
  python3 recovery_probe.py alt                      # 3 个替代源可用性 + 条目规则
"""
import re
import sys
import json
import time
import html as _html
import http.cookiejar
import urllib.parse
import urllib.request
import gzip

# ────────────────────────────────────────────────────────────────
# 目标 1：090expo.com
# ────────────────────────────────────────────────────────────────
BASE_090 = "http://www.090expo.com"
LIST_090 = BASE_090 + "/news/exponews.html"

# 站点只吃 http:80（config.ini 里 allow_http 已放行），全站 GB2312
UA_MAC = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

SAFECODE_TD_RE = re.compile(r"<td[^>]*>\s*(\d{4})\s*</td>")
GATE_MARK = "访问安全校验"

# 频控建议：同会话内实测 0 间隔串行 15 次全通；
# 但换 IP / 换会话每来一次都要过校验，稳妥用 2~4s。
INTERVAL = 3.0
_last = [0.0]


def _throttle(interval=INTERVAL):
    wait = interval - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    _last[0] = time.time()


class Client090:
    """090expo 会话客户端：自动解 safecode 门槛。

    关键机制（实测）:
      * 全新会话的第一个 GET 一定返回 679B「访问安全校验」页，里面 <td>5536</td>
        明文写着 4 位码 —— 这不是 IP 封禁，是会话级门槛。
      * POST safecode 到同一 URL(action="")，服务端换发新的 ASPSESSIONID，
        此后同会话内连打不再校验。
      * 输错码 -> 仍然返回 679B 校验页（不会封）。
      * 20 路并发会让服务端超时/全量回校验页，必须串行。
    """

    def __init__(self, interval=INTERVAL):
        self.interval = interval
        self.cj = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cj))
        self.op.addheaders = [
            ("User-Agent", UA_MAC),
            ("Accept", "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"),
            ("Accept-Language", "zh-CN,zh;q=0.9"),
            ("Connection", "keep-alive"),
        ]
        self.passed = False
        self.stats = {"gate": 0, "pass": 0, "requests": 0}

    # ---- 底层 ----
    def _raw(self, url, data=None, interval=None):
        _throttle(self.interval if interval is None else interval)
        self.stats["requests"] += 1
        body = urllib.parse.urlencode(data).encode() if data else None
        hdr = {"Referer": BASE_090 + "/"} if data else {}
        req = urllib.request.Request(url, data=body, headers=hdr)
        with self.op.open(req, timeout=30) as r:
            return r.status, r.read()

    @staticmethod
    def decode(raw):
        # 站点声明 gb2312，实际有 gb2312 外的字，用 gb18030 超集最稳
        return raw.decode("gb18030", "replace")

    def solve_safecode(self, text):
        m = SAFECODE_TD_RE.search(text)
        return m.group(1) if m else None

    def _pass_gate(self, url, text):
        code = self.solve_safecode(text)
        if not code:
            raise RuntimeError("校验页里没找到 4 位码")
        st, raw = self._raw(url, {"safecode": code, "Submit": "浏览网页"})
        t = self.decode(raw)
        if GATE_MARK in t:
            raise RuntimeError("safecode 被拒 (code=%s)" % code)
        self.passed = True
        self.stats["pass"] += 1
        return st, t

    # ---- 对外 ----
    def get(self, url):
        st, raw = self._raw(url)
        text = self.decode(raw)
        if GATE_MARK in text and len(raw) < 2000:
            self.stats["gate"] += 1
            return self._pass_gate(url, text)
        return st, text

    def post(self, url, code):
        st, raw = self._raw(url, {"safecode": code, "Submit": "浏览网页"})
        return st, self.decode(raw)


# ---- 列表页解析 ----
LIST_ITEM_RE = re.compile(
    r'href="(/news/exnews_(\d+)\.html)"[^>]*title="[^"]*?([^"]*)"')


def parse_list_090(text):
    """列表页 -> [{id,url,title,year,month,city,is_schedule}]"""
    out, seen = [], set()
    for m in LIST_ITEM_RE.finditer(text):
        href, nid, title = m.group(1), m.group(2), _html.unescape(m.group(3))
        title = title.replace("新闻名称：", "").strip()
        if nid in seen:
            continue
        seen.add(nid)
        ym = re.search(r"(\d{4})年(\d{1,2})月", title)
        # 「2026年12月海南动漫展、演出排期表」-> 海南
        prov = re.search(r"年\d{1,2}月([\u4e00-\u9fa5]{2,4}?)(?:展会|动漫展|演出|排期)", title)
        out.append({
            "id": nid,
            "url": BASE_090 + href,
            "title": title,
            "year": int(ym.group(1)) if ym else None,
            "month": int(ym.group(2)) if ym else None,
            "city": prov.group(1) if prov else None,
            "is_schedule": "排期表" in title,
        })
    return out


# ---- 正文解析 ----
# 真实 DOM（每个活动 4 段，注意标题在 <UL class=intitle><B> 里，时间/地点/票价在后续 <BR> 行）
#   <UL class=intitle><I></I><B>海口·活动名</B></UL>展会时间：2026年12月04日<BR>
#   展会地点：<地址><BR><A ...><B>点击购票：</B>&yen;85(100元)...<BR>
EVENT_RE = re.compile(
    r"<(?:UL|P|DIV)[^>]*class=[\"']?intitle[^>]*>\s*(?:<I></I>)?\s*<B>(?P<head>.*?)</B>\s*</(?:UL|P|DIV)>"
    r"\s*展会时间[：:]\s*(?P<date>.*?)<BR\s*/?>\s*展会地点[：:]\s*(?P<venue>.*?)<BR\s*/?>"
    r".*?(?P<prices>[\s\S]*?)(?=<(?:UL|P|DIV)[^>]*class=[\"']?intitle|</DIV>\s*</DIV>)",
    re.S | re.I)

PRICE_RE = re.compile(r"[¥￥]\s*(\d+(?:\.\d+)?)\s*\(([^)]*)\)")


def parse_prices(s):
    """'¥85(100元)¥153(180元)' -> [{price:85.0, face:'100元'}]"""
    res = [{"price": float(m.group(1)), "face": m.group(2).strip()}
           for m in PRICE_RE.finditer(s)]
    if not res:  # 只有原价没有折后价
        res = [{"price": float(m.group(1)), "face": None}
               for m in re.finditer(r"[¥￥]\s*(\d+(?:\.\d+)?)", s)]
    return res


def _clean(x):
    x = re.sub(r"<[^>]+>", "", x)
    x = _html.unescape(x)          # &yen; -> ¥ 关键一步
    x = re.sub(r"[\s\u3000]+", " ", x).strip()
    return x.rstrip("点击购票：:").strip()


def parse_article_090(text, url=""):
    title = ""
    tm = re.search(r"<title>(.*?)</title>", text, re.S)
    if tm:
        title = _html.unescape(tm.group(1)).split("-")[0].strip()

    rows = []
    for m in EVENT_RE.finditer(text):
        head_c = _clean(m.group("head"))
        # 城市与活动名用「·」(U+00B7) 连接；但活动名内部也有「·」（如《爱·永恒》），
        # 所以只把「开头 2~4 个汉字 + ・」当城市
        city, name = None, head_c
        mc = re.match(r"^([\u4e00-\u9fa5]{2,4})[・·](.+)$", head_c)
        if mc:
            city, name = mc.group(1), mc.group(2).strip()
        # 去掉「限时7折｜」这类营销前缀
        name = re.sub(r"^[^｜|]{0,8}?[｜|]", "", name).strip()
        name = re.sub(r"^限时\d+折", "", name).strip()

        date = _clean(m.group("date"))
        venue = _clean(m.group("venue"))
        pl = parse_prices(_clean(m.group("prices")))
        if not name or not date:
            continue
        rows.append({
            "name": name,
            "city": city,
            "date_text": date,
            "venue": venue,
            "prices": pl,
            "min_price": min((p["price"] for p in pl), default=None),
            "max_price": max((p["price"] for p in pl), default=None),
            "price_count": len(pl),
            "source_url": url,
        })
    return {"title": title, "count": len(rows), "events": rows}


def cmd_090_list():
    c = Client090()
    st, text = c.get(LIST_090)
    items = parse_list_090(text)
    print("status=%s 条目=%d  (gate=%d pass=%d)" %
          (st, len(items), c.stats["gate"], c.stats["pass"]))
    for it in items:
        print("%-6s %04d-%02d %-4s %s %s" % (
            it["id"], it["year"] or 0, it["month"] or 0, it["city"] or "-",
            "排期表" if it["is_schedule"] else "     ", it["title"][:50]))
    return items


def cmd_090_article(nid):
    c = Client090()
    url = "%s/news/exnews_%s.html" % (BASE_090, nid)
    st, text = c.get(url)
    d = parse_article_090(text, url)
    d["status"] = st
    print(json.dumps(d, ensure_ascii=False, indent=2))
    return d


def cmd_090_month(year, month):
    c = Client090()
    st, text = c.get(LIST_090)
    hits = [i for i in parse_list_090(text)
            if i["year"] == year and i["month"] == month and i["is_schedule"]]
    print("命中 %d 篇 %d年%d月排期表" % (len(hits), year, month), file=sys.stderr)
    rows = []
    for h in hits:
        st2, t2 = c.get(h["url"])
        d = parse_article_090(t2, h["url"])
        print("  %-46s -> %2d 条" % (h["title"][:46], d["count"]), file=sys.stderr)
        rows.extend(d["events"])
    out = {"year": year, "month": month, "total": len(rows),
           "articles": len(hits), "events": rows}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return out


def cmd_090_rate():
    print("== A) 全新会话第一个 GET（应当命中 679B 校验页） ==")
    c = Client090(interval=0)
    st, raw = c._raw(LIST_090, interval=0)
    print("   %s %dB  gate=%s" % (st, len(raw), GATE_MARK in c.decode(raw)))

    print("== B) 过校验后同会话 0 间隔串行 12 次 ==")
    c2 = Client090(interval=0)
    c2.get(LIST_090)
    sizes = []
    for _ in range(12):
        st, raw = c2._raw(LIST_090, interval=0)
        sizes.append(len(raw))
    print("   sizes=%s" % sizes)

    print("== C) 输错码 ==")
    c3 = Client090(interval=0)
    st, raw = c3._raw(LIST_090, interval=0)
    code = c3.solve_safecode(c3.decode(raw))
    st, t = c3.post(LIST_090, "0000")
    print("   真码=%s 输错 -> %dB gate=%s" % (code, len(t), GATE_MARK in t))

    print("== D) 连续新建会话（每次只 GET）看是否 IP 级封禁 ==")
    sizes = []
    for _ in range(10):
        c4 = Client090(interval=0)
        st, raw = c4._raw(LIST_090, interval=0)
        sizes.append(len(raw))
    print("   sizes=%s  (679=校验页, 37335=正文)" % sizes)
    print("   结论: 新会话恒为校验页 -> 会话级门槛，非 IP 频控")


# ────────────────────────────────────────────────────────────────
# 目标 2：cnena.com
# ────────────────────────────────────────────────────────────────
BASE_CN = "http://www.cnena.com"

# 实测：403 由 UA 子串触发，与 IP / 协议 / Referer 无关。
# 命中组合 = "Intel Mac OS X 10_15_7" 且 "Chrome/"
BAD_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
# 可用 UA（任选）：
GOOD_UA = "Mozilla/5.0 (Macintosh) Chrome/131.0.0.0 Safari/537.36"
GOOD_UAS = {
    "空UA": "",
    "简写Chrome": "Mozilla/5.0 (Macintosh) Chrome/131.0.0.0 Safari/537.36",
    "Windows Chrome": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Mac 10_15_6 + Chrome": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_6) AppleWebKit/537.36 "
                             "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "iPhone 微信": ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
                  "(KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.49(0x18003130) "
                  "NetType/WIFI Language/zh_CN"),
    "Baiduspider": "Mozilla/5.0 (compatible; Baiduspider/2.0; +http://www.baidu.com/search/spider.html)",
    "Googlebot": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
    "Postman": "PostmanRuntime/7.36",
}


def http_get(url, ua=None, extra_headers=None, timeout=25, follow=True, retries=3):
    """带 gzip 解压 + 重试的 GET（zhanhuigang 偶发 TLS EOF、eshow365 偶发 502）。"""
    last = (0, b"", {})
    for attempt in range(retries):
        req = urllib.request.Request(url)
        if ua is not None:
            req.add_header("User-Agent", ua)
        req.add_header("Accept-Encoding", "gzip, deflate")
        for k, v in (extra_headers or {}).items():
            req.add_header(k, v)
        op = urllib.request.build_opener()
        if not follow:
            class NoRedir(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *a, **k):
                    return None
            op = urllib.request.build_opener(NoRedir)
        try:
            with op.open(req, timeout=timeout) as r:
                raw = r.read()
                if "gzip" in (r.headers.get("Content-Encoding") or "").lower():
                    raw = gzip.decompress(raw)
                return r.status, raw, dict(r.headers)
        except urllib.error.HTTPError as e:
            body = e.read()
            last = (e.code, body, dict(e.headers or {}))
            if e.code < 500:
                return last
        except Exception as e:
            last = (0, str(e).encode(), {})
        time.sleep(1.5 * (attempt + 1))
    return last


def curl_get(url, ua=None, timeout=30):
    """curl 兜底：部分站点按 TLS 指纹(JA3)放行 curl、拒绝 Python ssl
    （zhanhuigang 实测：curl 200，urllib 恒定 SSL UNEXPECTED_EOF）。"""
    import subprocess
    cmd = ["curl", "-s", "-L", "--compressed", "--max-time", str(timeout),
           "-A", ua if ua is not None else GOOD_UA, "-w", "\n%{http_code}", url]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout + 5)
        body, _, code = r.stdout.rpartition(b"\n")
        return int(code or 0), body, {}
    except Exception as e:
        return 0, str(e).encode(), {}


def decode_cn(raw):
    # cnena 声明 gb2312，实际是 GBK
    return raw.decode("gb18030", "replace")


SHOWROOM_ITEM_RE = re.compile(
    r'href="(http://www\.cnena\.com/showroom/bencandy-htm-fid-(\d+)-id-(\d+)\.html)"[^>]*>([^<]{2,80})')


def cmd_cnena_ua():
    print("== UA 黑名单边界矩阵 (http://www.cnena.com/) ==")
    cases = [
        ("真实 macOS Chrome 131", BAD_UA),
        ("真实 macOS Chrome 120", BAD_UA.replace("131", "120")),
        ("真实 macOS Chrome 100", BAD_UA.replace("131", "100")),
        ("Mac10_15_7 + Chrome (无 Safari)", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/131.0.0.0"),
        ("Mac10_15_7 无 Chrome", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"),
        ("Mac10_15_7 + Safari", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15"),
        ("Mac10_15_6 + Chrome", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_6) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
        ("Mac14_5 + Chrome", "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
        ("Macintosh(简) + Chrome", "Mozilla/5.0 (Macintosh) Chrome/131.0.0.0 Safari/537.36"),
        ("Windows Chrome 131", GOOD_UAS["Windows Chrome"]),
        ("Linux Chrome 131", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
        ("iPhone 微信", GOOD_UAS["iPhone 微信"]),
        ("Baiduspider", GOOD_UAS["Baiduspider"]),
        ("Googlebot", GOOD_UAS["Googlebot"]),
        ("Postman", GOOD_UAS["Postman"]),
        ("curl/8.7.1", "curl/8.7.1"),
        ("Wget/1.21", "Wget/1.21"),
        ("Go-http-client/2.0", "Go-http-client/2.0"),
        ("okhttp/4.12.0", "okhttp/4.12.0"),
        ("python-requests/2.32", "python-requests/2.32"),
        ("空 UA", ""),
    ]
    for label, ua in cases:
        st, raw, _ = http_get(BASE_CN + "/", ua)
        mark = "403" if st == 403 else ("200" if st == 200 else str(st))
        print("  %-34s %-5s %6dB  %s" % (label, mark, len(raw),
                                         "OK" if st == 200 else ""))


def cmd_cnena_list():
    print("== /showroom/ 列表页 ==")
    st, raw, hdr = http_get(BASE_CN + "/showroom/", GOOD_UA)
    text = decode_cn(raw)
    print("  status=%s %dB server=%s" % (st, len(raw), hdr.get("Server")))
    tm = re.search(r"<title>(.*?)</title>", text, re.S)
    print("  title=%s" % (tm.group(1).strip() if tm else "?"))
    items, seen = [], set()
    for m in SHOWROOM_ITEM_RE.finditer(text):
        href, fid, iid, name = m.groups()
        if iid in seen:
            continue
        seen.add(iid)
        items.append({"url": href, "fid": fid, "id": iid,
                      "name": _html.unescape(name).strip()})
    print("  条目=%d" % len(items))
    for it in items[:10]:
        print("   %s | %s" % (it["id"], it["name"][:44]))
    print("  URL 规则: /showroom/bencandy-htm-fid-{FID}-id-{ID}.html")
    return items


def cmd_cnena_article(url):
    st, raw, _ = http_get(url, GOOD_UA)
    text = decode_cn(raw)
    print("status=%s %dB" % (st, len(raw)))
    tm = re.search(r"<title>(.*?)</title>", text, re.S)
    title = _html.unescape(tm.group(1)).strip() if tm else ""
    plain = re.sub(r"<[^>]+>", "\n", text)
    plain = _html.unescape(plain)

    def grab(label):
        m = re.search(label + r"[：:]\s*([^\n]{0,60})", plain)
        return m.group(1).strip() if m else None

    out = {
        "url": url,
        "title": title,
        "start_date": grab("开幕日期"),
        "end_date": grab("结束日期"),
        "venue": grab("展会地点") or grab("地点"),
        "time_text": grab("时间"),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return out


# ────────────────────────────────────────────────────────────────
# 替代源验证
# ────────────────────────────────────────────────────────────────
def cmd_alt():
    print("== 替代源可用性 ==")
    targets = [
        ("eshow365", "http://www.eshow365.com/"),
        ("zhanhuigang", "https://www.zhanhuigang.com/"),  # 走 curl，见下方
        ("haozhanhui", "https://www.haozhanhui.com/"),
        ("jufair", "https://www.jufair.com/"),
        ("expo-china", "http://www.expo-china.com/"),
    ]
    for name, url in targets:
        if name == "zhanhuigang":
            st, raw, _ = curl_get(url, GOOD_UA)
        else:
            st, raw, _ = http_get(url, GOOD_UA)
        print("  %-14s %-4s %8dB" % (name, st, len(raw)))

    print("\n== eshow365 列表页 /zhanhui/ ==")
    st, raw, _ = http_get("http://www.eshow365.com/zhanhui/", GOOD_UA)
    t = raw.decode("utf-8", "replace")
    rows = re.findall(
        r"<li><a href='([^']+)'[^>]*title='([^']+)'>[^<]*</a><span>([^<]+)</span>", t)
    print("  status=%s 条目=%d" % (st, len(rows)))
    for r in rows[:5]:
        print("   %-10s %-34s %s" % (r[2], r[1][:34], r[0]))
    print("  规则: /zhanhui/html/{ID}_0.html  (日期在紧邻 <span>，只有 MM/DD 需补年份)")

    print("\n== zhanhuigang 列表页 /zhanhui-0-{Y}-{M}-0-1.html ==")
    # zhanhuigang 按 TLS 指纹拦截 Python ssl，必须用 curl
    st, raw, _ = curl_get("https://www.zhanhuigang.com/zhanhui-0-2026-12-0-1.html", GOOD_UA)
    t = raw.decode("gb18030", "replace")
    rows = re.findall(r'href="([^"]*/zhanhui-(\d+)\.html)"[^>]*>([^<]{2,60})', t)
    print("  status=%s 条目=%d" % (st, len(rows)))
    for r in rows[:5]:
        print("   %-8s %s" % (r[1], r[2][:44]))
    print("  规则: /zhanhui-{ID}.html  列表: /zhanhui-0-{年}-{月}-0-{页}.html")

    print("\n== jufair 列表页 /n-cn/ ==")
    st, raw, _ = http_get("https://www.jufair.com/n-cn/", GOOD_UA)
    t = raw.decode("utf-8", "replace")
    links = sorted(set(re.findall(r'href="(/exhibition/[a-z0-9-]+/)"', t)))
    dates = re.findall(r"20\d{2}\.\d{1,2}\.\d{1,2}", t)
    print("  status=%s 条目=%d 日期=%d" % (st, len(links), len(dates)))
    for l in links[:5]:
        print("   %s" % l)
    print("  规则: /exhibition/{slug}/  日期格式 2026.12.02-12.05")


# ────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    argv = sys.argv[1:]
    if not argv:
        print(__doc__)
        sys.exit(0)
    if argv[0] == "090":
        sub = argv[1] if len(argv) > 1 else "list"
        if sub == "list":
            cmd_090_list()
        elif sub == "article":
            cmd_090_article(argv[2])
        elif sub == "month":
            cmd_090_month(int(argv[2]), int(argv[3]))
        elif sub == "rate":
            cmd_090_rate()
    elif argv[0] == "cnena":
        sub = argv[1] if len(argv) > 1 else "ua"
        if sub == "ua":
            cmd_cnena_ua()
        elif sub == "list":
            cmd_cnena_list()
        elif sub == "article":
            cmd_cnena_article(argv[2])
    elif argv[0] == "alt":
        cmd_alt()
    else:
        print(__doc__)
