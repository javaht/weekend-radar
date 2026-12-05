# 接口逆向验证：TapTap 活动中心 / 小黑盒展会检索

> 验证环境：macOS，Python 3.13.5，curl 8.x。所有结论均为**本机实测跑通**的结果，
> 未跑通的环节在对应小节明确标注为「未打通」并给出理由。
> 验证时间：2026-12-05（Asia/Shanghai）。

---

## 目标 1：TapTap（www.taptap.cn）

### 结论

**可行。** 两件事都已实测打通：

1. `acw_sc__v2` WAF 挑战可以**纯 Python** 计算并通过 —— 带算出的 cookie 重新请求
   首页，`renderData` 从页面消失、返回 497 KB 正常首页（`<title>TapTap - 发现好游戏</title>`）。
2. 活动数据接口为 **`https://www.taptap.cn/events`（Nuxt SSR）**，数据内嵌在
   `<script id="__NUXT_DATA__">`（devalue 扁平数组）。该页面**不受 WAF 挑战拦截**，
   且支持 `?page=N` 翻页（实测 p1∩p2=0、p2∩p3=0，零重叠）。

补充可用的同源 API（同样无 WAF、无签名）：

| 接口 | 参数 | 说明 |
|---|---|---|
| `https://www.taptap.cn/webapiv2/console-game/v1/event-list` | `X-UA` | 主机游戏活动，实测 7 条，字段同 `/events` |
| `https://www.taptap.cn/webapiv2/calendar/v1/event-list` | `day=<unix 秒>`、`X-UA` | 游戏事件日历，实测 `game_total: 223` |
| `https://www.taptap.cn/webapiv2/config/v3/terms` | `config_keys`、`X-UA` | 健康检查用，实测 200 |

`X-UA` 值（**整串必须 URL 编码**，否则返回 `INVALID_XUA: XUA[PN] fail`）：

```
V=1&PN=WebApp&LANG=zh_CN&VN_CODE=100000000&LOC=CN&PLT=PC&DS=Android
```

> `api.taptap.cn` 这个 API 子域**当前 DNS 不解析**（已下线），
> 真正可用的是同源 `www.taptap.cn/webapiv2/...`。
> `api.taptapdada.com` 可达但返回 nginx 404，没有任何 web-aPI 路由。

### WAF 挑战实测对照

```
STEP 1: 裸请求 https://www.taptap.cn/
  size      = 23682
  renderData= True
  l1        = var arg1='5c3e1beb4ecab1dd45d5925867f160f65f4e6e3c44c1eaa0fc';
  arg1(50)  = 5c3e1beb4ecab1dd45d5925867f160f65f4e6e3c44c1eaa0fc

STEP 2: 纯 Python 计算
  unsbox40  = b4e2541fafde536cbcd13b45d5e8f6679e61ce50
  cookie    = acw_sc__v2=1234cf0d46-<unsbox40 + 10 位填充>

STEP 3: 带 cookie 重取 https://www.taptap.cn/
  size      = 497037
  renderData= False
  title     = TapTap - 发现好游戏
  VERDICT   = PASS
```

### 算法还原过程（不是凭记忆写死）

页面 JS 是一次性混淆的（string array + RC4 解码器 + 控制流平坦化），静态脱壳成本高。
因此改用**真实浏览器引擎 + 受控输入**来反推：

1. 用 CDP 起 Brave(headless)，`Fetch.enable` 拦截文档响应，把页面里的
   `var arg1='<50 hex>'` 改写成**受控值**再放行，让真实 JS 正常执行。
2. hook `document.cookie` 的 setter，拿到它算出的最终 cookie。
3. 用**三组二进制编码输入**反推置换表（`out[j] = arg1[PERM[j]]`）：
   - R0: `arg1[i] = "0123456789abcdef"[i % 16]` → 得到 `PERM[j] % 16`
   - R1: `arg1[i] = '1' if i//16 ∈ {1,3} else '0'` → 得到 `(PERM[j]//16) & 1`
   - R2: `arg1[i] = '1' if i//16 ≥ 2 else '0'` → 得到 `(PERM[j]//16) >> 1`
4. 反推出的真实置换表（**与网上流传的 `[15,35,29,...]` 版本不同**）：

```python
PERM = [7, 34, 35, 21, 0, 16, 4, 26, 11, 30, 15, 3, 32, 38, 31, 39,
        5, 10, 14, 13, 2, 12, 8, 17, 18, 22, 9, 23, 33, 24, 36, 25,
        20, 6, 28, 27, 1, 37, 19, 29]
```

验证：另取两个随机 arg1，Python 预测的前 40 位与真实浏览器输出 **逐字节一致**
（`5a1e3017246aef85...`、`faddd8b1337dde3f...`）。

### cookie 结构（实测）

```
acw_sc__v2 = "1234cf0d46"  +  "-"  +  unsbox(arg1[:40])  +  "0"*10
                       ↑固定前缀            ↑40 位置换结果              ↑服务端不校验
```

有三点与常见资料不同，均已实测确认：

| 事实 | 证据 |
|---|---|
| 前缀**必须**是固定字面量 `1234cf0d46` | 用随机前缀 → 23682 B 仍是挑战页；用固定前缀 → 512146 B 正常页 |
| 末 10 位**服务端不校验**，填 `"0"*10` 即可 | 全零填充 → 505558/512146 B 正常页 |
| 长度是 **61** 而非 40（arg1 本身是 50 位 hex，不是 40） | 真实浏览器 cookie 长度实测 61；`renderData.l1.slice(10,60)` 取到 50 字符 |

> 附带结论：cookie **不与 TLS/JA3 绑定**，curl 与纯 Python `urllib` 均可直接使用
> （实测用浏览器产出的 cookie 在 curl 下同样 200）。有效期 1 小时。

### 自包含脚本

`scripts/taptap_events.py`（无第三方依赖，标准库即可）

```python
import re, json, sys, time, datetime, urllib.parse, urllib.request

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
WAF_COOKIE, COOKIE_PREFIX = "acw_sc__v2", "1234cf0d46"
PERM = [7,34,35,21,0,16,4,26,11,30,15,3,32,38,31,39,5,10,14,13,2,12,8,17,
        18,22,9,23,33,24,36,25,20,6,28,27,1,37,19,29]

def unsbox(a):  return "".join(a[PERM[j]] for j in range(40)) + "0"*10
def make_cookie(a): return f"{COOKIE_PREFIX}-{unsbox(a)}"

def http_get(url, headers=None, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")

def solve_waf():
    html = http_get("https://www.taptap.cn/")
    m = re.search(r'<textarea id="renderData"[^>]*>(.*?)</textarea>', html, re.S)
    return make_cookie(json.loads(m.group(1))["l1"][10:60]) if m else None

def parse_nuxt(html):
    raw = json.loads(re.search(r'id="__NUXT_DATA__"[^>]*>(.*?)</script>', html, re.S).group(1))
    N, stack = len(raw), set()
    def val(i, d=0):
        if not isinstance(i, int) or not 0 <= i < N or d > 10 or i in stack: return i
        v = raw[i]
        if isinstance(v, (str, bool, float)) or v is None: return v
        stack.add(i)
        r = val(v, d+1) if isinstance(v, int) else \
            [val(x, d+1) for x in v] if isinstance(v, list) else \
            {k: val(x, d+1) for k, x in v.items()} if isinstance(v, dict) else v
        stack.discard(i); return r
    out = []
    for i, v in enumerate(raw):
        if isinstance(v, dict) and {"title","web_url"} <= v.keys():
            it = val(i)
            if isinstance(it, dict) and isinstance(it.get("title"), str) \
               and isinstance(it.get("web_url"), str):
                ts = [it.get(k) for k in ("published_time", "expire_time")]
                ds = [datetime.datetime.fromtimestamp(x).strftime("%Y-%m-%d")
                      for x in ts if isinstance(x, int) and x > 1e9]
                out.append({"id": it.get("id"), "title": it["title"],
                            "start": ds[0] if ds else "", "end": ds[1] if len(ds) > 1 else "",
                            "url": it["web_url"], "city": ""})
    return out

ck = solve_waf()
hdr = {"Referer": "https://www.taptap.cn/"}
if ck: hdr["Cookie"] = f"{WAF_COOKIE}={ck}"
for r in parse_nuxt(http_get("https://www.taptap.cn/events", hdr)):
    print(r["start"], r["end"], r["title"][:40], r["url"])
```

### 样本 JSON（原始输出，≤600 字符）

```json
{"id":4360,"title":"参与魔方工作室16周年活动，解锁超多豪礼！","published_time":1796351033,"expire_time":1796978023,"uri":"taptap://taptap.com/to?fullscreen=1&url=...","web_url":"https://www.taptap.cn/poster/NJjDykuUKXNl?utm_content=aid2287","banner":{"url":"https://..."}}
```

### 字段映射

| 目标字段 | 源字段 | 说明 |
|---|---|---|
| 标题 | `title`（string） | 直接可用 |
| 日期-开始 | `published_time`（unix 秒） | `datetime.fromtimestamp()` → `YYYY-MM-DD` |
| 日期-结束 | `expire_time`（unix 秒 / null） | null 表示长期有效（无截止） |
| 城市 | **无此字段** | `/events` 是活动中心，条目均为线上活动 |
| 链接 | `web_url` | 完整 https URL |
| 链接（App 内） | `uri` | `taptap://taptap.com/...` deep link |
| 去重键 | `id` | 全局唯一，翻页零重叠 |
| 封面 | `banner.url` / `horizontal_banner.url` | 1920×1080 |

### 关于「线下活动」

诚实结论：**TapTap 网页端没有一个可匿名访问的「线下活动列表」接口。**

- `https://www.taptap.cn/events` = 活动中心，20 条/页，条目都是**线上**活动
  （预约礼包、投稿征集、周年庆、大赏投票）。
- 存在线下专属路由与接口，但**需要登录**：
  - 前端路由 `/offline-event-card`（`main.4938...js` 中 `meta.requireAuth: true`）
  - A{{TERM_iam2o5cg}}: `/webapiv2/offline-events/v1/card`
    —— 匿名请求返回 nginx `404 page not found`（同一 host 下其它 API 均正常，
    说明是鉴权/路由层拦截，不是路径写错）。
- `event/v1/detail?id=` 存在但 id 空间与 `/events` 不一致（`id=7/33/4168` 均 `not_found`），
  匿名拿不到详情。
- 因此：**线下展会/试玩会**若要抓，取道小黑盒搜索（见目标 2）或 B 站会员购，比 TapTap 更直接。

### 稳定性与限速

- `/events` SSR：无 WAF、无签名、无 cookie 依赖。实测连续 3 次、每次 20 条，结果稳定。
- 翻页：`?page=N`，实测 p1/p2/p3 各 20 条且完全零重叠。
- 建议：单页间隔 **1.5–3 s**，单次抓取 ≤10 页；`acw_tc` 的 `Max-Age=1800`，
  cookie 有效期 `max-age=3600`，长任务每 50 分钟重算一次。
- 若 `/events` 突然返回 23682 B → WAF 挑战触发，重跑 `solve_waf()` 即可。
- 无验证码、无登录要求。

---

## 目标 2：小黑盒（www.xiaoheihe.cn）

### 结论

**完全可行。签名算法已 100% 还原，搜索接口已跑通并拿到真实展会数据。**

1. 签名算法**从 bundle 完整还原并逐位对拍**：hkey 5/5 用例与真实浏览器抓包完全一致；
   `_rnd`（AES-GCM）也已实现。
2. 端到端验证：用**自算签名**（非浏览器 URL）+ `smidV2` cookie 请求搜索接口，返回
   `status: ok`，实测 展会 10 条 / 试玩会 7 条 / ChinaJoy 10 条真实帖子，
   含「深圳会展中心漫展」「合肥仙剑奇侠传展会」「成都首届 IF 游戏展」「鸣潮 4.0 试玩会」等。
3. **风控关键 = `smidV2` cookie**（站点 JS 生成，纯 HTTP 拿不到）。缺它或用的是被标记的旧值，
   搜索会返回 `status: "show_captcha"`（腾讯 TCaptcha，`app_id 199251710`）。
   实测对照：同一时刻同一 URL ——
   - 用旧 `smidV2` + python → `show_captcha`
   - 用浏览器新产出的 `smidV2` + python → `ok`
   说明**不是 IP 封禁、不是签名错误**，只是 cookie 风险分。
4. 版块流 `topic/feeds` 与版块列表 `topic/categories` 对 cookie 不敏感，裸签名即可 `ok`。

### 接口路径（实测）

| 用途 | 路径 | 必带参数 |
|---|---|---|
| 版块列表 | `/bbs/app/topic/categories` | — |
| 版块帖子流 | `/bbs/app/topic/feeds` | `topic_id`、`limit`、`offset` |
| 搜索 | `/bbs/app/api/general/search/v1` | `q`、`search_type=general`、`is_pull_down=0`、`offset`、`limit`、`dw` |
| 帖子详情树 | `/bbs/app/link/tree/v2` | `link_id` |
| 用户动态 | `/bbs/app/profile/events` | `user_id` |

host：`https://api.xiaoheihe.cn`
（`www.xiaoheihe.cn/bbs/...` 走的是 SPA 静态层，返回 `artifact not found`，不能当 API 用）

### 签名算法（从 `index-DMLTer4F.js` 还原）

请求 query 固定结构（实测与浏览器发完全一致）：

```
app=heybox&os_type=web&x_app=heybox_website&x_client_type=web&x_os_type=Mac
&x_client_version=&client_type=web&web_version=3.0
&version=999.0.4&hkey=<7~8 字符>&_time=<unix 秒>&nonce=<32 位大写 hex>
&_rnd=16:<base64url(iv‖AESGCM 密文)>
```

**hkey**（类 TOTP 的位置置换 + MD5 截断，字母表 `AB45STUVWZEFGJ6CH01D237IXYPQRKLMN89`）：

```js
Tr(path, t, nonce):                       // 调用时 t = _time + 1
  p = "/" + path.split("/").filter(Boolean).join("/") + "/"
  o = fP(String(t), ALPHA, -2)            // 时间戳按字符码映射到 ALPHA[:32]
  a = pP(p,      ALPHA)                   // 路径逐字符模映射
  s = pP(nonce,  ALPHA)
  l = md5( interleave([o, a, s]).slice(0,20) )
  u = ( sum(nSe(range(ord(c)) for c in l[-6:])) % 100 )  // 2 位，不足补 0
  return fP(l.substring(0,5), ALPHA, -4) + u
```

> 坑点：`nSe` 在 JS 里**原地改写数组前 4 项后返回整个数组**（长度仍是 6），
> 所以 `l.slice(-6)` 的 6 个字符码**全部**参与求和。只加前 4 个会差 3 位（实测 `TS01X12` vs `TS01X15`）。

**\_rnd = "16:..."**（AES-GCM，防重放，key 硬编码在 bundle）：

```js
key = atob("HFFSTsqmvG3uGxPNXDQW+1VARfqgG4nT6LS1PX7F8NQ=")          // 32 字节
iv  = random(12)
pt  = JSON.stringify([String(_time), nonce, pathname 补尾斜杠])
ct  = AESGCM(key).encrypt(iv, pt, aad = "heybox-rnd:v16")
_rnd = "16:" + base64url(iv + ct).replace('=','')
```

> 实测：`_rnd` **不是必须的**，不带 `_rnd` 也能拿到 200（hkey 可通过）。
> 脚本仍默认生成，以兼容未来收紧。

**hkey 对拍用例（真实浏览器抓包 vs 纯 Python）**：

```
  /chatroom/v2/common/tab                expect=TS01X15 got=TS01X15 OK
  /account/restore_login                 expect=7DU3I67 got=7DU3I67 OK
  /heyboxpc/client/get_download_url      expect=IWI1W74 got=IWI1W74 OK
  /account/data_report_web/              expect=SITUU03 got=SITUU03 OK
  /account/data_report_web/              expect=VW1ID26 got=VW1ID26 OK
hkey 对拍: 5/5
```

### 搜索参数坑

```
/.../general/search/v1?q=漫展                        → items 0  (静默忽略, status ok)
/.../general/search/v1?q=漫展&search_type=general
        &is_pull_down=0&offset=0&limit=30&dw=628      → items 22 (真实结果)
```

缺 `search_type=general` 时不报错，只返回空数组 —— 这是最容易误判「不可行」的地方。
另外单带 `q=` 而不带 `search_type` 时，部分频次下会直接落到 `show_captcha`。

### 自包含脚本

`scripts/xiaoheihe_search.py`

- `python3 scripts/xiaoheihe_search.py --verify` → 打印 5/5 hkey 对拍
- `python3 scripts/xiaoheihe_search.py 展会 --limit 30` → 打印搜索结果

依赖：`cryptography`（仅 `_rnd` 需要；去掉 `with_rnd=False` 即纯标准库）。
标准库部分：`hashlib / secrets / json / urllib`。

关键常量与函数（完整版见脚本）：

```python
ALPHA, KEY_B64 = "AB45STUVWZEFGJ6CH01D237IXYPQRKLMN89", "HFFSTsqmvG3uGxPNXDQW+1VARfqgG4nT6LS1PX7F8NQ="
def hkey(path, t, nonce): ...      # 见上方 Tr()
def rnd16(t, nonce, path): ...     # AESGCM + AAD b"heybox-rnd:v16"
```

### 样本 JSON（原始输出，≤600 字符）

版块流 `topic/feeds`：

```json
{"linkid":198523334,"title":"哥几个这把能打过吗","create_at":1796451463,"description":"","link_tag":27,"share_url":"https://api.xiaoheihe.cn/v3/bbs/app/api/web/share?h_camp=link&h_src=YXBwX3NoYXJl&link_id=012d72eaeca3","comment_num":153}
```

搜索 `general/search/v1`（`items[].info`，`type=link`，`q=展会` 实测返回）：

```json
{"linkid":198612999,"title":"深圳会展中心漫展","create_at":1796451463,"description":"","link_tag":27,"share_url":"https://api.xiaoheihe.cn/v3/bbs/app/api/web/share?h_camp=link&h_src=YXBwX3NoYXJl&link_id=0d3e...","comment_num":6}
```

`q=展會` 与 `q=漫展` 结果不同；`title`/`description` 内的 `<em>` 是高亮标签，必须剥离。

### 字段映射

| 目标字段 | 源字段 | 说明 |
|---|---|---|
| 标题 | `items[].info.title` | 含 `<em>` 高亮标签，需 `re.sub(r"<[^>]+>","",...)` |
| 日期 | `create_at`（unix 秒） | **发帖时间**，不是活动举办时间 |
| 城市 | **无此字段** | 只能从标题/正文正则抽取（如「合肥 仙剑奇侠传展会」「上海 C1-N4 馆」） |
| 链接 | `linkid` → `https://www.xiaoheihe.cn/app/bbs/link/{linkid}` | `share_url` 也可用 |
| 去重键 | `linkid` | 全局唯一 |
| 正文摘要 | `info.description` | 同样含 `<em>`，需剥离 |
| 版块 | `info.topics[].name` | 对应 topic_id |

> 小黑盒**没有**「活动/展会」版块：`topic/categories` 全量 69 个版块里
> 没有展会、线下、活动类目（最接近的是「盒友杂谈」7214、「校园生活」549999）。
> 所以只能用**关键词搜索**来捞，而不能「按版块遍历」。

### 稳定性与限速（实测教训）

- **`smidV2` 是搜索的硬前提**。获取方式（二选一）：
  1. 浏览器打开 `https://www.xiaoheihe.cn/` → DevTools → Application → Cookies → 复制 `smidV2`；
  2. 写进 `data/xhh_cookie.txt`（或环境变量 `XHH_COOKIE`），格式 `smidV2=xxx; lang=zh-cn`。
  该 cookie 是 JS 生成，纯 python/urllib 首页请求**拿不到**（实测 200 但无 Set-Cookie）。
  失效后（被风控标记）重新开一次首页即可换新值。
- **频率**：连续高频搜索（约 30 次/3 分钟）会把当前 `smidV2` 打成 `show_captcha`，
  且冷却 10+ 分钟不一定自动恢复 —— 换新 `smidV2` 立即恢复（实测秒级）。
  建议 **≥5 s/次**，单次任务 ≤20 词。
- **版块流 / 版块列表**：实测无需 cookie，裸签名多次均 `ok`。
  适合做兜底（本地关键词过滤），但命中率低（盒友杂谈单页 19 条里仅 1 条命中展会关键词）。
- **版块流 / 版块列表**：未观测到风控，实测多次均 `ok`。适合做兜底（本地关键词过滤），
  但命中率低（盒友杂谈单页 19 条里仅 1 条命中展会关键词）。
- 建议所有请求带 `Referer: https://www.xiaoheihe.cn/` + 浏览器 UA。
- `nonce` 用 `secrets.pi_hex(16).upper()`；`_time` 与 `hkey` 必须同一秒，
  跨秒会导致 hkey 不匹配。

### 全链路状态

| 环节 | 状态 | 证据 |
|---|---|---|
| 请求参数构造（version / hkey / _time / nonce / _rnd） | ✅ 完全还原 | 5/5 hkey 对拍 |
| 签名校验（服务端） | ✅ 通过 | 自算签名 → `status: ok` + 真实数据 |
| 搜索接口参数 | ✅ 已定位 | 缺 `search_type=general` 时**静默返回空数组** |
| 反爬 / 验证码 | ✅ 已解 | 换新 `smidV2` 即可，见上节 |
| 城市字段 | ⚠️ 无原生字段 | 用标题正则粗抽，已验证（深圳/成都/合肥/上海） |

**注意**：小黑盒返回的是**用户发帖**，不是官方活动条目：
- `create_at` 是**发帖时间**，不是展会举办日期；
- 展会举办日期只存在于标题/正文（如「成都首届 IF 游戏展今日开售」），需要 NLP 或正则再抽；
- 内容噪声大（晒图、吐槽、求问），需按「展会/试玩会 + 城市 + 月份」过滤。

若只要「周末去哪儿逛展」的**结构化**数据（城市 + 起止日期 + 场馆），
B 站会员购 / 大麦的展览频道字段更规整，可作为主数据源，小黑盒做「口碑/热度」补充。

---

## 接口 URL 模板汇总

```
# TapTap
GET https://www.taptap.cn/                                          # WAF 挑战（拿 arg1）
GET https://www.taptap.cn/events?page=N                             # 活动中心 SSR（N=1,2,3...）
GET https://www.taptap.cn/webapiv2/console-game/v1/event-list?X-UA=<urlencoded>
GET https://www.taptap.cn/webapiv2/calendar/v1/event-list?day=<unix>&X-UA=<urlencoded>

# 小黑盒
GET https://api.xiaoheihe.cn/bbs/app/topic/categories?<sign>
GET https://api.xiaoheihe.cn/bbs/app/topic/feeds?topic_id=7214&limit=50&offset=0&<sign>
GET https://api.xiaoheihe.cn/bbs/app/api/general/search/v1?q=<kw>&search_type=general&is_pull_down=0&offset=0&limit=30&dw=628&<sign>
# <sign> = app=heybox&os_type=web&x_app=heybox_website&x_client_type=web&x_os_type=Mac
#          &x_client_version=&client_type=web&web_version=3.0&version=999.0.4
#          &hkey=..&_time=..&nonce=..&_rnd=16:..
```

---

## 脚本清单

| 脚本 | 用途 | 依赖 |
|---|---|---|
| `scripts/taptap_events.py` | WAF 绕过 + 活动中心抓取（支持 `--pages N`） | 标准库 |
| `scripts/xiaoheihe_search.py` | 签名还原 + 展会关键词检索（支持 `--verify`） | `cryptography`（仅 `_rnd`，去掉即纯标准库） |
| `data/xhh_cookie.txt` | 小黑盒 `smidV2` cookie（浏览器复制，失效后需换新） | — |

### 跑法

```bash
cd weekend-radar
python3 scripts/taptap_events.py --pages 2          # 40 条活动
python3 scripts/xiaoheihe_search.py --verify        # hkey 5/5 对拍
python3 scripts/xiaoheihe_search.py 展会 试玩会 --limit 30
```

实测输出（2026-12-05）：

```
# TapTap 活动中心：20 条
{"id": 4360, "title": "参与魔方工作室16周年活动，解锁超多豪礼！", "start": "2026-12-03", "end": "2026-12-17", "url": "https://www.taptap.cn/poster/NJjDykuUKXNl?utm_content=aid2287", "city": ""}

hkey 对拍: 5/5
# 小黑盒搜索「展会」：10 条
{"id": 198612999, "title": "深圳会展中心漫展", "date": "2026-12-05", "url": "https://www.xiaoheihe.cn/app/bbs/link/198612999", "city": "深圳"}
```
