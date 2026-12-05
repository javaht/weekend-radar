#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
小黑盒（xiaoheihe.cn）签名还原 + 展会/线下内容检索

签名算法（从 static.max-c.com 的 Vite bundle 还原，实测逐位对拍通过）：
  非对称摘要版：hkey = Tr(path, _time+1, nonce)
  其中 nonce = 32 位大写 hex 随机串（随请求发出，服务端可重算）
  版本头：version=999.0.4
  _rnd  = "16:" + base64url( AESGCM(key, iv, JSON([_time, nonce, path])) )
          AAD = b"heybox-rnd:v16"，key = base64decode(KEY_B64)

实测结论：
  * hkey 与真实浏览器 5/5 完全一致（见 verify_hkey()）
  * _rnd 服务端不强制校验，缺省也能拿到 200（本脚本默认带，兼容未来收紧）
  * 搜索接口：/bbs/app/api/general/search/v1
      必带 q + search_type=general + is_pull_down + offset + limit + dw
      缺 search_type 时返回空 items（静默忽略，不报错）

用法：
  python3 xiaoheihe_search.py 展会
  python3 xiaoheihe_search.py 试玩会 ChinaJoy --limit 20
"""
import base64, hashlib, json, os, secrets, sys, time, urllib.parse, urllib.request

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
HOST = "https://api.xiaoheihe.cn"

# ── 常量（逐字取自 bundle） ────────────────────────────────────────────
ALPHA   = "AB45STUVWZEFGJ6CH01D237IXYPQRKLMN89"
KEY_B64 = "HFFSTsqmvG3uGxPNXDQW+1VARfqgG4nT6LS1PX7F8NQ="
VERSION = "999.0.4"

def md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()

def _fP(s, r, n):      # 取 r[:n]（n 为负则从头截断）做字符模映射
    o = r[:n]
    return "".join(r[ord(c) % len(o)] for c in s)

def _pP(s, t):
    return "".join(t[ord(c) % len(t)] for c in s)

def _rSe(arr):
    return "".join(arr[i][n] for n in range(max(map(len, arr)))
                   for i in range(len(arr)) if n < len(arr[i]))

def _P3(e): return (((e << 1) ^ 27) & 255) if e & 128 else (e << 1)
def _Nc(e): return _P3(e) ^ e
def _Sf(e): return _Nc(_P3(e))
def _Hh(e): return _Sf(_Nc(_P3(e)))
def _fg(e): return _Hh(e) ^ _Sf(e) ^ _Nc(e)

def _nSe(e):
    """注意：JS 原实现原地改写前 4 项并返回整个数组（6 个字符码都参与求和）"""
    t = [_fg(e[0]) ^ _Hh(e[1]) ^ _Sf(e[2]) ^ _Nc(e[3]),
         _Nc(e[0]) ^ _fg(e[1]) ^ _Hh(e[2]) ^ _Sf(e[3]),
         _Sf(e[0]) ^ _Nc(e[1]) ^ _fg(e[2]) ^ _Hh(e[3]),
         _Hh(e[0]) ^ _Sf(e[1]) ^ _Nc(e[2]) ^ _fg(e[3])]
    for i in range(4):
        e[i] = t[i]
    return e

def _js_mod(a, b):
    r = abs(a) % abs(b)
    return -r if a < 0 else r

def hkey(path: str, t: int, nonce: str) -> str:
    """path 归一化为 /a/b/，t 传 _time+1"""
    p = "/" + "/".join(x for x in path.split("/") if x) + "/"
    o = _fP(str(t), ALPHA, -2)
    a = _pP(p, ALPHA)
    s = _pP(nonce, ALPHA)
    l = md5(_rSe([o, a, s])[:20])
    u = str(_js_mod(sum(_nSe([ord(c) for c in l[-6:]])), 100)).zfill(2)
    return _fP(l[:5], ALPHA, -4) + u

def rnd16(t: int, nonce: str, path: str) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    p = path if path.endswith("/") else path + "/"
    iv = os.urandom(12)
    pt = json.dumps([str(t), nonce, p], separators=(",", ":")).encode()
    ct = AESGCM(base64.b64decode(KEY_B64)).encrypt(iv, pt, b"heybox-rnd:v16")
    return "16:" + base64.urlsafe_b64encode(iv + ct).decode().rstrip("=")

def signed_url(path: str, extra: dict | None = None, with_rnd: bool = True) -> str:
    t = int(time.time()); nonce = secrets.token_hex(16).upper()
    q = {"app": "heybox", "os_type": "web", "x_app": "heybox_website",
         "x_client_type": "web", "x_os_type": "Mac", "x_client_version": "",
         "client_type": "web", "web_version": "3.0"}
    q.update({k: str(v) for k, v in (extra or {}).items()})
    q["version"] = VERSION
    q["hkey"]    = hkey(path, t + 1, nonce)
    q["_time"]   = str(t)
    q["nonce"]   = nonce
    if with_rnd:
        q["_rnd"] = rnd16(t, nonce, path)
    return f"{HOST}{path}?{urllib.parse.urlencode(q)}"

COOKIE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "xhh_cookie.txt")

def load_cookie() -> str:
    """smidV2 由站点 JS 生成，纯 HTTP 拿不到；从文件读取或环境变量 XHH_COOKIE。"""
    env = os.environ.get("XHH_COOKIE")
    if env:
        return env.strip()
    try:
        with open(COOKIE_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except FileNotFoundError:
        return ""

def api(path: str, extra: dict | None = None, with_rnd: bool = True):
    hdr = {"User-Agent": UA, "Referer": "https://www.xiaoheihe.cn/",
           "Accept": "application/json"}
    ck = load_cookie()
    if ck:
        hdr["Cookie"] = ck
    req = urllib.request.Request(signed_url(path, extra, with_rnd), headers=hdr)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())

def search(kw: str, limit: int = 30, offset: int = 0):
    d = api("/bbs/app/api/general/search/v1",
            {"q": kw, "search_type": "general", "is_pull_down": "0",
             "offset": str(offset), "limit": str(limit), "dw": "628"})
    rows = []
    for x in d.get("result", {}).get("items", []):
        info = x.get("info") or {}
        if "linkid" not in info:
            continue
        rows.append({
            "id": info["linkid"],
            "title": re_strip(info.get("title", "")),
            "date": time.strftime("%Y-%m-%d", time.localtime(info.get("create_at", 0))),
            "url": f"https://www.xiaoheihe.cn/app/bbs/link/{info['linkid']}",
            "city": guess_city(re_strip(info.get("title", "")) + re_strip(info.get("description", ""))),
        })
    return rows

CITY_RE = None
def guess_city(text: str) -> str:
    """从标题粗抽城市（小黑盒无城市字段）"""
    global CITY_RE
    import re as _re
    if CITY_RE is None:
        cities = ["北京","上海","广州","深圳","杭州","成都","重庆","武汉","南京","西安","长沙",
                  "苏州","天津","合肥","郑州","青岛","厦门","福州","济南","沈阳","大连","宁波",
                  "东莞","佛山","昆明","南昌","贵阳","南宁","石家庄","太原","哈尔滨","长春","兰州"]
        CITY_RE = _re.compile("|".join(cities))
    m = CITY_RE.search(text or "")
    return m.group(0) if m else ""

def re_strip(s: str) -> str:
    import re
    return re.sub(r"<[^>]+>", "", s or "").strip()

def verify_hkey():
    """回归用例：与真实浏览器抓包逐位对拍"""
    cases = [("/chatroom/v2/common/tab", 1796451390, "AE805CE05DD23E4514DE4BCDA7D6D04A", "TS01X15"),
             ("/account/restore_login", 1796451390, "715F2109BEA25D8A4A97FB809CD81468", "7DU3I67"),
             ("/heyboxpc/client/get_download_url", 1796451390, "279216BE014598B89B894A832457CEC5", "IWI1W74"),
             ("/account/data_report_web/", 1796451390, "84C06C2C947E6416390E7798B92F19F0", "SITUU03"),
             ("/account/data_report_web/", 1796451390, "841000BC957EB83A9A09F60413D39084", "VW1ID26")]
    ok = 0
    for p, t, n, exp in cases:
        got = hkey(p, t, n)
        print(f"  {p:38s} expect={exp} got={got} {'OK' if got == exp else 'FAIL'}")
        ok += got == exp
    print(f"hkey 对拍: {ok}/{len(cases)}")
    return ok == len(cases)

def main():
    argv = sys.argv[1:]
    limit = 30
    args = []
    i = 0
    while i < len(argv):
        if argv[i] == "--limit":
            limit = int(argv[i + 1]); i += 2; continue
        if argv[i].startswith("--"):
            i += 1; continue
        args.append(argv[i]); i += 1
    if not args or args[0] == "--verify":
        verify_hkey(); return
    for kw in args:
        rows = search(kw, limit)
        print(f"# 小黑盒搜索「{kw}」：{len(rows)} 条")
        for r in rows:
            print(json.dumps(r, ensure_ascii=False))
        time.sleep(1.2)

if __name__ == "__main__":
    main()
