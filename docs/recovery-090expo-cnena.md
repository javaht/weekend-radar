# 反爬恢复验证：090expo.com / cnena.com

> 实测时间：2026-12-05 14:00–14:30（Asia/Shanghai），macOS 本机直连。
> 脚本：[`scripts/recovery_probe.py`](../scripts/recovery_probe.py)（零第三方依赖，仅标准库 + 可选 curl 兜底）
> 本文只记录**实际跑通**的结果，未跑通的一律标注「未验证」。

---

## 0. 结论速览

| 目标 | README 原判断 | 实测结论 | 可用性 |
|---|---|---|---|
| **090expo.com** | 「抽到 15 条，但同 IP 短时间反复请求会返回 607 字节空壳，默认 off」 | **半对**。679 字节空壳确实存在，但它**不是 IP 频控，是会话级 safecode 门槛**；页面明文写着 4 位码，POST 回同一 URL 即放行，同会话内 0 间隔连打 15 次全通 | ✅ **可稳定抓取** |
| **cnena.com** | 「WAF 硬 403，改 IP 也无解」 | **错**。403 由 **UA 子串**触发，与 IP / 协议 / Referer 无关。换 UA 即 200，`/showroom/` 一页 50 条、详情页含开幕/结束日期与场馆 | ✅ **可稳定抓取** |

两个源都可以从 `off` 改 `on`。

---

## 1. 090expo.com（零距离展会网 / 漫展排期）

### 1.1 现象复现与真实机制

```
GET http://www.090expo.com/news/exponews.html
→ 200, 679 B, gb2312
```

响应体是一个「访问安全校验」表单，**4 位码明文写在 HTML 里**：

```html
<form method="post" action="" >
 <table align="center">
 <tr><td colspan="3" height="100" align="center"><B>访问安全校验</B></td>
 <tr><td>请输入：<input name="safecode" type="text" id="safecode" size="4" maxlength="4" /></td>
 <td>5536</td>                                          <!-- ← 明文验证码 -->
 <td><input type="submit" name="Submit" value="浏览网页" /></td>
</table></form>
```

> 注意：README 写的「607 字节」实测为 **679 字节**（可能随季节/广告位微调）。判定条件建议用
> `b"safecode" in body and len(body) < 2000`，不要写死字节数。

**关键机制（逐项实测）**

| 测试 | 操作 | 结果 |
|---|---|---|
| A | 全新会话第 1 次 GET | 679 B 校验页，`<td>5536</td>` |
| B | 连续新建会话 × 24，每次只 GET | **全部 679 B** —— 说明新会话恒被拦，**不是 IP 封禁** |
| C | 同会话串行 0 间隔 × 12 | **全部 37335 B 正文**，无一回落 |
| D | 同会话串行 0 间隔 × 15 | **全部 37335 B** |
| E | POST 输错码 `0000` | 仍返回校验页（实测 665 B，不封，可重试） |
| F | GET 后等 0 / 1 / 3 / 10 s 再 POST | **全部放行**，无时间窗限制 |
| G | 20 路并发 GET | 服务端超时 / 全部回落校验页 —— **必须串行** |
| H | `http://` vs `https://` | 站点只在 80 端口，HTTPS 不可用（`allow_http` 已放行） |

**放行原理**：POST `safecode=5536&Submit=浏览网页` 到同一 URL 后，服务端**换发新的 `ASPSESSIONID*`**，
该会话即被标记为已校验。此后同会话任意请求直通。

```
ASPSESSIONIDAQBSCCBC = ELIABEBBBAECCIJJIPEJ    (GET 时下发)
ASPSESSIONIDAQBSCCBC = ELIABEBBBAECCIJJIPEJJJGK    (POST 校验通过后换发)
```

### 1.2 可跑 Python（自包含）

```python
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""090expo.com safecode 门槛完整流程。零依赖。"""
import re, time, json, html as _html
import http.cookiejar, urllib.request, urllib.parse

BASE = "http://www.090expo.com"
LIST = BASE + "/news/exponews.html"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
GATE_MARK = "访问安全校验"
CODE_RE = re.compile(r"<td[^>]*>\s*(\d{4})\s*</td>")


class Client090:
    def __init__(self, interval=3.0):
        self.interval, self._last = interval, 0.0
        self.cj = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cj))
        self.op.addheaders = [("User-Agent", UA),
                              ("Accept-Language", "zh-CN,zh;q=0.9")]

    def _raw(self, url, data=None):
        wait = self.interval - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()
        body = urllib.parse.urlencode(data).encode() if data else None
        hdr = {"Referer": BASE + "/"} if data else {}
        with self.op.open(urllib.request.Request(url, data=body, headers=hdr),
                          timeout=30) as r:
            return r.status, r.read()

    @staticmethod
    def decode(raw):
        # 声明 gb2312，实际含 gb2312 外字符，用 gb18030 超集
        return raw.decode("gb18030", "replace")

    def get(self, url):
        st, raw = self._raw(url)
        text = self.decode(raw)
        # 门槛判定：含 safecode 表单 且 响应体很小
        if GATE_MARK in text and len(raw) < 2000:
            code = CODE_RE.search(text).group(1)
            # action="" → POST 回同一 URL，cookie jar 自动带上 ASPSESSIONID
            st, raw = self._raw(url, {"safecode": code, "Submit": "浏览网页"})
            text = self.decode(raw)
            if GATE_MARK in text:
                raise RuntimeError("safecode 被拒 code=%s" % code)
        return st, text


if __name__ == "__main__":
    c = Client090()
    st, text = c.get(LIST)
    print("status=%s len=%d 含漫展=%s" % (st, len(text), "漫展" in text))
    for m in re.finditer(r'href="(/news/exnews_(\d+)\.html)"[^>]*title="[^"]*?([^"]*)"', text):
        print(m.group(2), _html.unescape(m.group(3)).replace("新闻名称：", ""))
```

### 1.3 URL 规则

| 用途 | URL |
|---|---|
| 列表页 | `http://www.090expo.com/news/exponews.html` |
| 列表页（分页） | `?page=N`（实测第 1 页 30 条；分页参数未单独验证） |
| 按省份筛 | `?area=<AREA_ID>`（如 `area=1` 广东、`area=36` 北京、`area=39` 上海、`area=221` 浙江、`area=210` 江苏） |
| 按行业筛 | `?area=0&pro=<PRO_ID>` |
| **文章详情** | `http://www.090expo.com/news/exnews_{ID}.html` |
| 移动版 | `http://www.090expo.com/m/exnews_{ID}.html` |

**「当月排期表」定位方式**：列表页每个条目的 `<a title="新闻名称：YYYY年M月<省份>动漫展、演出排期表（...）">`。
筛选条件 = 标题含 `{YYYY}年` + `{M}月` + 目标省份 + `排期表`。

实测 2026-12 列表页共 30 条，其中 **25 条**是「2026年12月XX动漫展、演出排期表」：
`北京 64 条 / 上海 52 / 浙江 46 / 江苏 36 / 四川 30 / 湖北 23 / 河南 16 / 辽宁 16 / 天津 16 / 湖南 12 / 重庆 11 / 云南 10 / 福建 10 / 山东 10 / 陕西 8 / 江西 8 / 安徽 8 / 河北 6 / 吉林 6 / 贵州 5 / 黑龙江 5 / 广西 4 / 海南 3 / 香港 3 / 山西 2`。

> ⚠️ 文章 ID 每月会变（`config.ini` 里已注明）。**必须走列表页动态解析**，不要写死 ID。

### 1.4 正文结构 → 字段映射

真实 DOM（每场活动 4 段，注意标题在 `<UL class=intitle><B>`，时间/地点/票价在后续 `<BR>` 行）：

```html
<UL class=intitle><I></I><B>海口·限时7折｜《夜的钢琴曲五》作者-石进钢琴音乐会</B></UL>展会时间：2026年12月04日<BR>
展会地点：海口湾演艺中心滨海大道42号<BR><A href="https://show.bilibili.com/..." target=_blank><B>点击购票：</B>&yen;85(100元)&yen;153(180元)&yen;238(280元)&yen;323(380元)&yen;408(480元)&yen;493(580（VIP）)</A><BR><BR>
```

| 目标字段 | 来源 | 处理要点 |
|---|---|---|
| `name` | `<UL class=intitle><B>` 文本 | 去掉「限时N折｜」营销前缀 |
| `city` | 同上，`城市·` 前缀 | **分隔符是 `·` (U+00B7) 不是 `・` (U+30FB)**；只取开头 2–4 个汉字，因为活动名内部也有 `·`（如《爱·永恒》） |
| `date_text` | `展会时间：` 到下一个 `<BR>` | 格式 `2026年12月04日` 或 `2026年12月25日-12月26日` 或 `2026年12月31日-2027年01月01日` |
| `venue` | `展会地点：` 到下一个 `<BR>` | 常为空或截断，可空 |
| `prices[]` | `点击购票：` 后的 `&yen;A(B元)` | **必须 `html.unescape`**，否则 `&yen;` 不会变 `¥`。`A`=折后价，`B`=票面价 |
| `min_price` / `max_price` | `prices` 派生 | 用于「降价」检测 |
| `source_url` | 文章 URL | 去重键 |
| 购票链接 | `<A href>` | 指向 `show.bilibili.com` 或大麦，可作深链 |

### 1.5 真实抽取样例

文章：`http://www.090expo.com/news/exnews_7858.html`
标题：`2026年12月海南动漫展、演出排期表（音乐会、演唱会、舞台剧、其它）`

```json
[
  {
    "name": "《夜的钢琴曲五》作者-石进钢琴音乐会",
    "city": "海口",
    "date_text": "2026年12月04日",
    "venue": "海口湾演艺中心滨海大道42号",
    "prices": [
      {"price": 85.0,  "face": "100元"},
      {"price": 153.0, "face": "180元"},
      {"price": 238.0, "face": "280元"},
      {"price": 323.0, "face": "380元"},
      {"price": 408.0, "face": "480元"},
      {"price": 493.0, "face": "580（VIP）"}
    ],
    "min_price": 85.0, "max_price": 493.0, "price_count": 6,
    "source_url": "http://www.090expo.com/news/exnews_7858.html"
  },
  {
    "name": "《爱·永恒》理查德·克莱德曼钢琴音乐会",
    "city": "海口",
    "date_text": "2026年12月06日",
    "venue": "海南国际会展中心东方环球大剧院滨海大道258号",
    "price_count": 7, "min_price": 380.0, "max_price": 1280.0
  },
  {
    "name": "老舍经典话剧《骆驼祥子》",
    "city": "海口",
    "date_text": "2026年12月25日-12月26日",
    "venue": "海口湾演艺中心滨海大道42号",
    "price_count": 6, "min_price": 29.0, "max_price": 290.0
  }
]
```

**全量验证**：`python3 scripts/recovery_probe.py 090 month 2026 12`

```
命中 25 篇 2026年12月排期表
total 410 条   其中 price_count >= 3 的 323 条
```

—— 远超 README 记录的 15 条，**结构化日期 + 城市 + 多档票价全部可得**。

### 1.6 频控 / 间隔建议

| 项 | 实测值 |
|---|---|
| 门槛性质 | **会话级**，不是 IP 级。新会话首个 GET 必被拦 |
| 触发后表现 | 200 + 679 B「访问安全校验」页（HTTP 状态码不变，**只能靠 body 判断**） |
| 恢复方式 | 不需要等。立即 POST 明文码即可，**无冷却时间** |
| 输错码 | 仍返回校验页（实测 665 B，不封，可无限重试） |
| 同会话安全间隔 | **0 秒也可**（实测串行 15 次全通） |
| 并发上限 | **必须串行**。20 路并发 → 服务端超时 + 全部回落校验页 |
| 单请求耗时 | ~1.8 s（服务端慢，非本地网络） |

**落地建议**

1. **每个抓取任务一个 `Client090` 会话**，先过校验，再连发所有文章请求 —— 只付一次校验成本。
2. **串行 + 2~3 s 间隔**（`INTERVAL = 3.0`）。虽然同会话能 0 间隔，但站点单请求就 1.8 s，并发无收益还容易触发超时。
3. **换会话（换 IP / 重启进程）时必过一次校验**，这是常态，不是异常，不要计为失败。
4. 判定失败：`len(body) < 2000 and "访问安全校验" in body` → 走 safecode 流程，**不要直接标 source error**。
5. 25 篇文章 × 1.8 s ≈ 45 s 跑完，一天一次足够。

---

## 2. cnena.com（中国会展门户）

### 2.1 README 的结论是错的

README 写「WAF 硬 403，改 IP 也无解」。**实测：403 完全由 UA 决定，换 UA 即 200，且返回完整正文。**

```
GET http://www.cnena.com/
UA: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) ... Chrome/131.0.0.0 Safari/537.36
→ 403 Forbidden, 186 B
   Server: TencentEdgeOne
   EO-LOG-UUID: 1067708018743711497
```

换成 `Mozilla/5.0 (Macintosh) Chrome/131.0.0.0 Safari/537.36`（去掉 `Intel Mac OS X 10_15_7`）：

```
→ 200, 95213 B
   <title>【中国会展门户|CNENA.COM】- 会展产业垂直门户网站</title>
```

### 2.2 逐项尝试记录

#### ① 换 UA

| UA | 结果 |
|---|---|
| 真实 macOS Chrome 131（`Intel Mac OS X 10_15_7` + `Chrome/131.0.0.0`） | **403** 186 B |
| 真实 macOS Chrome 120 | **403** 186 B |
| 真实 macOS Chrome 100 | **403** 186 B |
| `Macintosh; Intel Mac OS X 10_15_7` + `Chrome/131.0.0.0`（无 Safari） | **403** 186 B |
| `Macintosh; Intel Mac OS X 10_15_7`（无 Chrome） | **200** 95213 B |
| `Macintosh; Intel Mac OS X 10_15_7` + Safari 605.1.15 | **200** 95213 B |
| `Macintosh; Intel Mac OS X 10_15_6` + Chrome 131 | **200** 95213 B |
| `Macintosh; Intel Mac OS X 14_5` + Chrome 131 | **200** 95213 B |
| `Mozilla/5.0 (Macintosh) Chrome/131.0.0.0 Safari/537.36` | **200** 95213 B |
| Windows 10 Chrome 131 | **200** 95213 B |
| Linux x86_64 Chrome 131 | **200** 95213 B |
| iPhone Safari 17.5 | **200** 95213 B |
| iPhone 微信内置（`MicroMessenger/8.0.49`） | **200** 95213 B |
| 百度蜘蛛（`Baiduspider/2.0`） | **200** 95213 B |
| Googlebot 2.1 | **200** 95213 B |
| Bingbot 2.0 | **200** 95213 B |
| YandexBot 3.0 | **200** 95213 B |
| 搜狗蜘蛛 | **200** 95213 B |
| PostmanRuntime/7.36 | **200** 95213 B |
| Android 14 Chrome 131 | **200** 95213 B |
| `curl/8.7.1`（curl 默认） | **403** 186 B |
| `Wget/1.21` | **403** 186 B |
| `Go-http-client/2.0` | **403** 186 B |
| `okhttp/4.12.0` | **403** 186 B |
| `python-requests/2.32` | **403** 186 B |
| **空 UA**（`-A ""`） | **200** 95213 B |

**→ 403 规则可以精确到两条：**

1. **黑名单**：UA 含 `curl` / `Wget` / `Go-http-client` / `okhttp` / `python-requests` 等库标识 → 403。
2. **特征串**：UA 同时含 **`Intel Mac OS X 10_15_7`** 和 **`Chrome/`** → 403（这是 macOS 桌面 Chrome 的默认串，
   估计被用来挡某类采集器）。把 `10_15_7` 改成 `10_15_6` / `14_5`，或去掉 `Chrome/`，立即 200。

> 推论：**用浏览器真实 UA 反而被拦，用「稍微不标准」的 UA 或空 UA 反而通**。这解释了为什么 README 误判为「WAF 硬 403」。

#### ② 换协议 / 域名

| URL | 结果 |
|---|---|
| `http://www.cnena.com/` | 403（坏 UA）/ 200（好 UA） |
| `https://www.cnena.com/` | **证书不匹配** —— 证书 CN 是 `*.cdn.myqcloud.com`（TencentEdgeOne），
curl 报 `SSL: no alternative certificate subject name matches target host name`。加 `-k` 后 → 403（坏 UA） |
| `https://cnena.com/` | 连接失败（000） |
| `http://cnena.com/` | **301** 跳转（`-L` 跟随后 → 403，因为跟到了坏 UA 的 www） |
| `http://m.cnena.com/` | 连接失败（000，**无 DNS 解析**） |
| `https://www.cnena.com/exhibition/` | 403（坏 UA）/ 200 但内容为 **404 页面**（好 UA） |

> ⚠️ HTTPS 不要用 —— 证书是 CDN 通配证书，域名不匹配。**只用 `http://`**。

#### ③ 补全请求头 / HTTP 版本

| 组合 | 结果 |
|---|---|
| 坏 UA + `Accept` + `Accept-Language: zh-CN,zh;q=0.9` + `Referer: https://www.baidu.com/` + `Connection: keep-alive` + `--http1.1` + `Sec-Fetch-*` + `Upgrade-Insecure-Requests` | **403** 186 B |
| 同上但走 `https` + `-k` | **403** 186 B |
| 坏 UA + `Referer: http://www.cnena.com/`（自身 Referer） | **403** 186 B |

→ **补请求头完全无效。403 只看 UA。**

#### ④ IP / 静态文件 / 双栈

| 测试 | 结果 |
|---|---|
| `curl -4`（坏 UA） | 403 186 B |
| `curl -6`（坏 UA） | 403 186 B |
| `curl -4` + 好 UA | **200** 95213 B |
| 403 之后立刻用好 UA 再打 | **200** —— **没有任何 IP 级封禁/冷却** |
| `http://www.cnena.com/robots.txt` 好 UA | 200，**0 B**（空文件） |
| `http://www.cnena.com/robots.txt` 坏 UA | 403 186 B |
| `http://www.cnena.com/sitemap.xml` 好 UA | 200，**29783 B** —— 但内容是 **404 页面**（软 404） |
| `http://www.cnena.com/sitemap_index.xml` 好 UA | 404，5741 B（真 404） |
| `http://www.cnena.com/rss.xml` 好 UA | 200，29783 B —— 也是 404 页 |
| `http://www.cnena.com/feed` 好 UA | 200，29783 B —— 也是 404 页 |
| `http://www.cnena.com/favicon.ico` 好 UA | 200，1150 B |

> **重要**：cnena 有**软 404**（HTTP 200 + 404 内容页）。判断可用性必须看 body 里的
> `<title>404 您所访问的页面不存在哦`，不能只看状态码。WAF 在**所有路径**上生效（含静态文件），
> 但既然是 UA 级，静态文件同样换 UA 就能过。

#### ⑤ 子域 / 替代入口

| 主机 | DNS | 结果 |
|---|---|---|
| `expo.cnena.com` | **无解析** | 000 |
| `zhanhui.cnena.com` | **无解析** | 000 |
| `m.cnena.com` | **无解析** | 000 |
| `news.cnena.com` | **无解析** | 000 |
| `bbs.cnena.com` | **无解析** | 000 |
| `www.cnena.com.cn` | **无解析** | 000 |

**→ 没有姊妹域，也没有 RSS。** 但不需要，主站已经通了。

#### ⑥ 真实可用的入口（好 UA）

| 路径 | 状态 | 大小 | 内容 |
|---|---|---|---|
| `/` | 200 | 95213 B | 首页，标题 `【中国会展门户\|CNENA.COM】- 会展产业垂直门户网站` |
| `/showroom/` | **200** | **108981 B** | **展会信息列表，50 条**，标题 `展会信息-2026展会查询\|全国展会预告\|行业展会\|展览排期` |
| `/news/` | **200** | 98215 B | 展通社新闻，112 条链接 |
| `/waizhan/` | **200** | 79551 B | 国外展会 |
| `/topzhanhui/listall-htm-ordertype-1.html` | **200** | 35589 B | 中国品牌展会目录 |
| `/expo/`、`/zhanhui/` | 200 | 29783 B | **软 404**（不要用） |
| `/exhibition/`、`/exhibition/list.html`、`/exhibitions.htm` | 404 / 软 404 | — | 不存在 |

### 2.3 cnena URL 规则与字段

| 用途 | URL |
|---|---|
| **列表页（主）** | `http://www.cnena.com/showroom/` |
| 按城市 | `http://www.cnena.com/showroom/list_city.php?cityid={CITY_ID}` |
| 按时间 | `http://www.cnena.com/showroom/list_time.php?daytime={YYYYMM}` |
| 按行业 | `http://www.cnena.com/showroom/list-htm-fid-{FID}.html` |
| **详情页** | `http://www.cnena.com/showroom/bencandy-htm-fid-{FID}-id-{ID}.html` |
| 品牌展目录 | `http://www.cnena.com/topzhanhui/listall-htm-ordertype-1.html` |
| 品牌展详情 | `http://www.cnena.com/topzhanhui/bencandy-htm-fid-{FID}-id-{ID}.html` |
| 新闻 | `http://www.cnena.com/news/bencandy-htm-fid-{FID}-id-{ID}.html` |

**详情页字段映射**（实测 `showroom/bencandy-htm-fid-1-id-49041.html`）：

```json
{
  "url": "http://www.cnena.com/showroom/bencandy-htm-fid-1-id-49041.html",
  "title": "2027重庆矿业冶金展-2027中国(重庆)国际矿业装备暨冶金工业博览会欢迎您",
  "start_date": "2027-06-10",       // 页面「开幕日期：」
  "end_date": "2027-06-12",         // 页面「结束日期：」
  "venue": "重庆国际博览中心",        // 页面「展会地点：」
  "time_text": "2027年6月10-12日 地点： 重庆国际博览中心"
}
```

| 字段 | 正则 |
|---|---|
| 名称 | `<title>(.*?)-(.*?)</title>` 或列表页 `<a>` 文本 |
| 开始日期 | `开幕日期[：:]\s*(\d{4}-\d{2}-\d{2})` |
| 结束日期 | `结束日期[：:]\s*(\d{4}-\d{2}-\d{2})` |
| 场馆 | `展会地点[：:]\s*([^\n<]{2,40})` |
| 城市 | 标题里 `(北京\|上海\|广州\|深圳\|...)` 或场馆名反查 |

**编码**：声明 `charset=gb2312`，实际是 **GBK**。用 `gb18030` 解码。

### 2.4 cnena 落地建议

```python
CN_UA = "Mozilla/5.0 (Macintosh) Chrome/131.0.0.0 Safari/537.36"   # 关键：不要用带 10_15_7 的完整 Chrome UA
# 或干脆 CN_UA = "" 也能通

# 判定：cnena 有软 404，必须查 body
def cnena_ok(status, body_text):
    return status == 200 and "您所访问的页面不存在" not in body_text
```

- 只用 `http://`（HTTPS 证书不匹配）。
- 抓取入口：`/showroom/` + `list_time.php?daytime=YYYYMM` + `list_city.php?cityid=N`。
- 页面正常 100 KB 左右，无反爬延迟迹象；仍建议 2 s 间隔。
- 详情页 27 KB，字段齐全，可直接入库。

---

## 3. 替代源实测（cnena 不再是「不可行」，但仍建议做冗余）

`python3 scripts/recovery_probe.py alt` 实测结果：

| 站点 | 首页 | 结论 |
|---|---|---|
| `www.eshow365.com` | **200** 339596 B | ✅ 可抓 |
| `www.zhanhuigang.com` | **200** 105869 B | ✅ 可抓（**需 curl**） |
| `www.haozhanhui.com` | **200** 101388 B | ✅ 可抓（**数据最全**） |
| `www.jufair.com` | **200** 176313 B | ✅ 可抓 |
| `www.expo-china.com` | **502** | ❌ 站点自身故障 |

### 3.1 eshow365（E展网）

- 列表页：`http://www.eshow365.com/zhanhui/`（200，58987 B，**36 条**）
- 条目链接：`http://www.eshow365.com/zhanhui/html/{ID}_0.html`
- 日期：紧邻的 `<span>`，格式 `MM/DD`（**只有月日，需按标题年份补年**）
- 城市/行业：`/city/{拼音}zhanhui.html`、`/hangye/{行业}.html`
- 编码：**UTF-8**，但**需要 gzip 解压**（不 `--compressed` 会得到乱码）

```html
<li><a href='/zhanhui/html/213123_0.html' class="zhtitle12" target="_blank" title='2028第八届TOPS它博会'>2028第八届TOPS它博会</a><span>2028/04/06</span></li>
```

### 3.2 zhanhuigang（展会港）

- 列表页：`https://www.zhanhuigang.com/zhanhui-0-{年}-{月}-0-{页}.html`
  例：`https://www.zhanhuigang.com/zhanhui-0-2026-12-0-1.html`（200，**38 条**）
- 条目链接：`https://www.zhanhuigang.com/zhanhui-{ID}.html`
- 编码：**GBK**（用 `gb18030`）
- ⚠️ **Python `urllib`/`requests` 会被 TLS 指纹拦截**（`SSL: UNEXPECTED_EOF_WHILE_READING`，
  试过 TLS1.2 限制、改密码套件、换 UA 全部无效），但 **curl 恒定 200**。→ 该源**必须走 curl 子进程**或 `curl_cffi`。

### 3.3 haozhanhui（好展会）— 推荐首选替代

- 列表页：`https://www.haozhanhui.com/zhanlanjihua/`（200，46032 B，**572 个展会条目 / 604 个日期**）
- 条目链接：`https://www.haozhanhui.com/exh/exh_index_{HASH}.html`
- 详情页字段（实测 `exh_index_cddjjn.html`，9621 B）：

```html
<script>
  var StartTime = '2026/12/9 0:00:00';
  var EndTime   = '2026/12/11 0:00:00';
</script>
<div id='exhtime'>2026-12-09~12-11</div>
<li><strong>展会场馆：</strong><a href="https://www.haozhanhui.com/place/190.html">上海新国际博览中心</a></li>
```

| 字段 | 提取 |
|---|---|
| 名称 | `<title>【{展会名}】时间_地点_怎么样-好展会网</title>` 或 `title='...'` |
| 开始/结束 | `var StartTime = '(\d{4}/\d{1,2}/\d{1,2})'` / `var EndTime = ...` |
| 日期区间 | `<div id='exhtime'>([^<]+)</div>` |
| 场馆 | `展会场馆：</strong><a[^>]*>([^<]+)</a>` |
| 编码 | UTF-8 |

- 注意：`/exh/` 目录页 403（Apache `禁止访问`），**只用 `/zhanlanjihua/`**。

### 3.4 jufair（聚展网）

- 列表页：`https://www.jufair.com/n-cn/`（200，23685 B，**40 条**）
- 条目链接：`https://www.jufair.com/exhibition/{slug}/` 或 `/exhibition/{ID}/`
- 日期格式：`2026.12.02-12.05`（在 `<time>` 标签里）
- 编码：UTF-8；国际展 `/n-intl/`，资讯 `/information/`

---

## 4. 对 weekend-radar 的改动建议

### config.ini

```ini
# 原来
# expo090     = H|off|http://www.090expo.com/news/exponews.html
# cnena       = H|off|http://www.cnena.com/  # WAF 硬 403，改 IP 也无解

# 改为
expo090     = H|on|http://www.090expo.com/news/exponews.html
cnena       = H|on|http://www.cnena.com/showroom/
```

### 代码侧

1. **`Fetcher` 需要「会话级」能力**：090expo 的 safecode 放行后 cookie 必须在后续请求中复用。
   当前 `fetcher.get(&url, None, None, false)` 每次独立请求，会每次都吃校验页。
   → 给 `Fetcher` 加一个 `CookieJar` 或按 host 缓存 `ASPSESSIONID`。
2. **`res.ok` 判定不能只看状态码**：090expo 门槛页和 cnena 软 404 都是 HTTP 200。
   → 加 `min_chars` / `body_contains_deny_marker` 检查。
3. **cnena UA 必须单独配置**：全局 UA 若是 macOS Chrome 默认串会吃 403。
   → 给 source 加 `ua` 覆盖项，cnena 用 `Mozilla/5.0 (Macintosh) Chrome/131.0.0.0 Safari/537.36`。
4. **090expo 的 `resolve_url` 已正确**（按 `年+月+城市` 匹配 `exnews_link_re`），只是缺 safecode 处理。
5. README 第 155 行、`config.ini` 第 208 行的注释需要更正。

---

## 5. 复跑命令

```bash
cd weekend-radar/scripts

python3 recovery_probe.py 090 list            # 列表页 → 30 条，gate=1 pass=1
python3 recovery_probe.py 090 article 7858    # 3 条事件，含 6 档票价
python3 recovery_probe.py 090 month 2026 12   # 25 篇 → 410 条（323 条多档票价）
python3 recovery_probe.py 090 rate            # 门槛/并发/错码探测

python3 recovery_probe.py cnena ua            # 21 种 UA 矩阵
python3 recovery_probe.py cnena list          # /showroom/ → 50 条
python3 recovery_probe.py cnena article http://www.cnena.com/showroom/bencandy-htm-fid-1-id-49041.html

python3 recovery_probe.py alt                 # 5 个替代源 + 条目规则
```
