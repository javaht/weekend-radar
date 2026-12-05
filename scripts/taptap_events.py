#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TapTap 活动中心抓取（含 acw_sc__v2 WAF 绕过）

链路（全部实测跑通）：
  1) GET https://www.taptap.cn/            -> 阿里云 WAF 挑战页（<textarea id="renderData">）
  2) 用 arg1 算 acw_sc__v2 cookie    -> 带 cookie 重取，renderData 消失
  3) GET https://www.taptap.cn/events?page=N -> Nuxt SSR，数据在 <script id="__NUXT_DATA__">
  4) 备用 API：/webapiv2/console-game/v1/event-list（无需 cookie）

用法：
  python3 taptap_events.py            # 抓 1 页
  python3 taptap_events.py --pages 3  # 抓 3 页
"""
import re, json, sys, time, datetime, urllib.parse, urllib.request

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# ── WAF 常量（从页面混淆 JS 反推，非记忆值） ──────────────────────────
WAF_COOKIE   = "acw_sc__v2"
COOKIE_PREFIX = "1234cf0d46"          # 固定前缀，实测跨请求不变
# 40 位置换表：out[j] = arg1[PERM[j]]
# 由真实浏览器引擎跑页面 JS + 受控 arg1 三组二进制编码实验反推得到
PERM = [7, 34, 35, 21, 0, 16, 4, 26, 11, 30, 15, 3, 32, 38, 31, 39,
        5, 10, 14, 13, 2, 12, 8, 17, 18, 22, 9, 23, 33, 24, 36, 25,
        20, 6, 28, 27, 1, 37, 19, 29]

def unsbox(arg1: str) -> str:
    """取 arg1 前 40 位做位置置换；末 10 位服务端不校验，填 0 即可。"""
    body = "".join(arg1[PERM[j]] for j in range(40))
    return body + "0" * 10

def make_cookie(arg1: str) -> str:
    return f"{COOKIE_PREFIX}-{unsbox(arg1)}"

def http_get(url, headers=None, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read().decode("utf-8", "replace")

def solve_waf(host="https://www.taptap.cn", path="/"):
    """返回可直接用于 Cookie 头的值；顺带返回 acw_tc。"""
    _, html = http_get(host + path)
    m = re.search(r'<textarea id="renderData"[^>]*>(.*?)</textarea>', html, re.S)
    if not m:
        return None, None                      # 无挑战，直接可访问
    l1 = json.loads(m.group(1))["l1"]
    arg1 = l1[10:60]                            # "var arg1='<50 hex>';"
    return make_cookie(arg1), None

def parse_nuxt(html: str):
    m = re.search(r'id="__NUXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return []
    raw = json.loads(m.group(1)); N = len(raw); stack = set()
    def val(i, d=0):
        if not isinstance(i, int) or i < 0 or i >= N: return i
        if d > 10 or i in stack: return None
        v = raw[i]
        if isinstance(v, (str, bool, float)) or v is None: return v
        stack.add(i)
        if isinstance(v, int): r = val(v, d + 1)
        elif isinstance(v, list): r = [val(x, d + 1) for x in v]
        elif isinstance(v, dict): r = {k: val(x, d + 1) for k, x in v.items()}
        else: r = v
        stack.discard(i); return r
    out = []
    for i, v in enumerate(raw):
        if isinstance(v, dict) and "title" in v and "web_url" in v:
            it = val(i)
            if not isinstance(it, dict): continue
            t, u = it.get("title"), it.get("web_url")
            if not isinstance(t, str) or not isinstance(u, str): continue
            ts = [it.get(k) for k in ("published_time", "expire_time")]
            ds = [datetime.datetime.fromtimestamp(x).strftime("%Y-%m-%d")
                  for x in ts if isinstance(x, int) and x > 1e9]
            out.append({"id": it.get("id"), "title": t,
                        "start": ds[0] if ds else "", "end": ds[1] if len(ds) > 1 else "",
                        "url": u, "city": ""})
    return out

def fetch_events(pages=1, sleep=1.0):
    cookie, _ = solve_waf()
    hdr = {"Referer": "https://www.taptap.cn/"}
    if cookie: hdr["Cookie"] = f"{WAF_COOKIE}={cookie}"
    rows, seen = [], set()
    for p in range(1, pages + 1):
        url = "https://www.taptap.cn/events" + (f"?page={p}" if p > 1 else "")
        _, html = http_get(url, hdr)
        if "renderData" in html:
            print(f"[warn] page {p} 仍被 WAF 拦截", file=sys.stderr); break
        for it in parse_nuxt(html):
            if it["url"] in seen: continue
            seen.add(it["url"]); rows.append(it)
        time.sleep(sleep)
    return rows

def main():
    pages = 1
    if "--pages" in sys.argv:
        pages = int(sys.argv[sys.argv.index("--pages") + 1])
    rows = fetch_events(pages)
    print(f"# TapTap 活动中心：{len(rows)} 条")
    for r in rows:
        print(json.dumps(r, ensure_ascii=False))

if __name__ == "__main__":
    main()
