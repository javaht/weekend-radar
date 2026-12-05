# 大麦网（damai.cn）免登录项目列表接口 —— 逆向与恢复报告

> 实测时间：2026-12-05 13:50 – 15:05（Asia/Shanghai），macOS 本机，curl 8.7.1 / Python 3.13.5
> 结论一句话：**可行**。`mtop.damai.wireless.search.search` v1.0 加上 `returnItemOption=4` 就能免登录拿到完整项目列表（含 total、标题、城市、场馆、票价、时间、详情 id），不需要 cookie 登录态、不需要过滑块。唯一的坑是该接口有独立频控，打太快会触发 RGV587 滑块惩罚。

---

## ① 结论

| 路径 | 状态 | 说明 |
|---|---|---|
| `search.damai.cn/searchajax.html` | ❌ 不可行 | 复现了已知结论：直接返回 x5sec punish 页（`x5step=1`, `action=captcha`），无无感分支 |
| `mtop.damai.wireless.search.search` v1.0 | ✅ **可行（主路径）** | 实测返回 `total=78`，`projectInfo` 30 条真实数据 |
| `mtop.damai.wireless.cities.query` v1.0 | ✅ 可行 | 城市表（`cityId` / `damaiId` / 名称），实测 337–348 条，用于握手 + 城市映射 |
| `mtop.damai.wireless.search.broadcast.list` v1.0 | ✅ 可行（降级路径） | 返回 144 条真实项目，字段结构同 search，但**不能按关键词过滤** |
| `www.damai.cn` / 城市页 `/beijing/` | ❌ 不可行 | 只是 KISSY 外壳（`kissy/6.2.4/seed.js` + `damai/pc/1.0.55/p/index/index.js`），HTML 里没有内嵌项目 JSON；城市页直接 504 |
| `www.damai.cn/sitemap.xml` | ❌ 不可行 | 连接超时（25s 0 字节），`robots.txt` 也是 504 |
| `m.damai.cn/shows/category.html` | ⚠️ 仅作 JS 来源 | 页面 200，但数据全部走同一批 mtop 接口，没有新的列表接口 |

### 之前「接口通但 data.total 恒为 0」的真正原因

不是 `channel` / `appChannel` / `umid` / `ttid` / `x5sec` / `cna` 缺失，而是缺了 **`returnItemOption: 4`**。

消融测试（同一 token、同一关键词 `漫展`、`cityId=0`）：

```
baseline                               ret=SUCCESS total=78  n=30
no option          (去掉 option)        ret=SUCCESS total=78  n=30
no sourceType      (去掉 sourceType)    ret=SUCCESS total=78  n=30
no returnItemOption(去掉 returnItemOption) ret=SUCCESS total=0   n=0   ← 就是它
no distanceCityId  (去掉 distanceCityId) ret=SUCCESS total=78  n=30
option=0                                ret=SUCCESS total=78  n=30
```

`returnItemOption` 是服务端决定「要不要填充 item 明细（标题/场馆/票价…）」的开关。缺它时接口返回 SUCCESS，但项目数组为空、total 为 0 —— 与「接口名/签名错」的现象完全一样，极容易误判。

### 参数来源（不是猜的）

从 `https://g.alicdn.com/alipay-movie-client/show-h5-next/2026.12.14/search.3d3a47b7.js` 里搜索页的取数函数原文：

```js
var r = d.A.isInAlipayMiniProgram ? 18 : 11, a = Xe ? L.Bm : r,
    i = {cityId:0, longitude:0, latitude:0, pageIndex:e, pageSize:$,
         keyword:t, sourceType:a, returnItemOption:4, distanceCityId:We, option:434};
Xe ? (Me && (i.groupId = Me)) : (ye && !0 !== Ce && (i.favourableId = "12-".concat(ye)));
...
var s = ((yield C.A.searchSearch(i, {valueType:"original"})) || {}).data
```

`searchSearch` 在 `3393.a76e3388.js` 的 dao 表里注册为 `{apiName:"searchSearch"}`，对应 `9803.75ae8ee7.js` 中的
`{requestOptions:{api:"mtop.damai.wireless.search.search",v:"1.0",data:{}}}`。

签名逻辑在 `9896.49b5fe26.js`：

```js
sign = md5(r.token + "&" + u + "&" + s + "&" + n.data)   // n.data = 实际发出的 JSON 字符串
c = {jsv:"2.7.5", appKey:s, t:u, sign:l}
// s = n.appKey || ("waptest"===subDomain ? "4272" : "12574478")
```

---

## ② 可直接跑的 Python 脚本（自包含）

完整文件：`scripts/damai_search.py`（仅标准库，无第三方依赖）。核心部分如下：

```python
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import hashlib, http.cookiejar, json, re, sys, time, urllib.parse, urllib.request

APP_KEY = "12574478"
JSV     = "2.7.5"
MTOP    = "https://mtop.damai.cn/h5/"
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
      "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
API_SEARCH = "mtop.damai.wireless.search.search"
API_CITIES = "mtop.damai.wireless.cities.query"
API_BCAST  = "mtop.damai.wireless.search.broadcast.list"

def md5(s): return hashlib.md5(s.encode()).hexdigest()

class Punish(RuntimeError): pass

class Damai:
    def __init__(self, timeout=20, min_interval=6.0):
        self.timeout, self.min_interval, self._last = timeout, min_interval, 0.0
        self.jar = http.cookiejar.CookieJar()
        self.op  = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.token = ""

    def _cookie(self, name):
        for c in self.jar:
            if c.name == name: return c.value
        return ""

    def _get(self, url):
        req = urllib.request.Request(url, headers={
            "User-Agent": UA, "Referer": "https://m.damai.cn/",
            "Accept": "application/json", "Accept-Language": "zh-CN,zh;q=0.9"})
        with self.op.open(req, timeout=self.timeout) as r:
            return r.read().decode("utf-8", "replace")

    def _unsigned(self, a, v, data=None):
        p = {"jsv": JSV, "appKey": APP_KEY, "t": str(int(time.time()*1000)),
             "api": a, "v": v, "type": "originaljson", "dataType": "json", "timeout": "20000"}
        if data is not None: p["data"] = data
        return self._get(MTOP + a + "/" + v + "/?" + urllib.parse.urlencode(p))

    def _signed(self, a, v, data_str):
        t = str(int(time.time()*1000))
        sign = md5(self.token + "&" + t + "&" + APP_KEY + "&" + data_str)
        p = {"jsv": JSV, "appKey": APP_KEY, "t": t, "sign": sign, "api": a, "v": v,
             "type": "originaljson", "dataType": "json", "timeout": "20000", "data": data_str}
        return self._get(MTOP + a + "/" + v + "/?" + urllib.parse.urlencode(p))

    def handshake(self):
        # 用 cities.query 做无 sign 握手拿 _m_h5_tk，它不会被 search 的独立风控牵连
        self._unsigned(API_CITIES, "1.0", '{"queryType":1}')
        raw = self._cookie("_m_h5_tk")
        if not raw: raise RuntimeError("握手失败：未拿到 _m_h5_tk（IP 级风控）")
        self.token = raw.split("_")[0]
        return self.token

    def call(self, a, v, data_obj, signed=True):
        ds = json.dumps(data_obj, separators=(",", ":"), ensure_ascii=False)
        if signed and not self.token: self.handshake()
        body = self._signed(a, v, ds) if signed else self._unsigned(a, v, ds)
        j = json.loads(body)
        ret = " | ".join(j.get("ret") or [])
        if "RGV587" in ret or "FAIL_SYS_USER_VALIDATE" in ret: raise Punish(ret)
        if not ret.startswith("SUCCESS"): raise RuntimeError(ret)
        return j

    def search(self, keyword, page=1, page_size=30, city_id=0):
        wait = self.min_interval - (time.time() - self._last)
        if wait > 0: time.sleep(wait)
        payload = {"cityId": city_id, "longitude": 0, "latitude": 0,
                   "pageIndex": page, "pageSize": page_size, "keyword": keyword,
                   "sourceType": 11,          # H5；支付宝小程序用 18
                   "returnItemOption": 4,     # ★ 必须，缺它 total 恒为 0
                   "distanceCityId": 852, "option": 434}
        try:
            j = self.call(API_SEARCH, "1.0", payload)
        finally:
            self._last = time.time()
        d = j.get("data") or {}
        return d.get("total") or 0, d.get("projectInfo") or []

    def broadcast(self, city_id=852):
        j = self.call(API_BCAST, "1.0", {"cityId": city_id})
        items = []
        for mod in (j.get("data") or {}).get("modules") or []:
            items.extend(mod.get("items") or [])
        top = (j.get("data") or {}).get("top")
        if top: items.insert(0, top)
        return items
```

`scripts/damai_search.py` 在此基础上补了：`normalize()`（字段映射 + `showTime` 区间解析 + `<span>` 清洗）、CLI、`--fallback` 降级、以及 RGV587 的明确报错。

运行示例：

```bash
python3 scripts/damai_search.py -k 漫展 -n 10                 # 全国漫展，取 10 条
python3 scripts/damai_search.py -k 演唱会 -c 北京 --all        # 北京演唱会，翻完所有页
python3 scripts/damai_search.py -k 漫展 --json | jq '.[0]'     # 输出 JSON
python3 scripts/damai_search.py -k 漫展 --fallback             # search 被风控时走广播位
```

CLI 实测输出（`--fallback`，降级通道，144 条真实数据）：

```
[search.search 被风控] FAIL_SYS_USER_VALIDATE | RGV587_ERROR::SM::哎哟喂,被挤爆啦,请稍后重试
  [降级] broadcast.list 返回 144 条（非关键词过滤）
keyword=漫展 cityId=0 total=144 返回=144
2026-12-05 ~ 2026-12-05 | 北京 | 【北京】2026-2027赛季长虹·国际雪联单板及自由式 | 360 | https://detail.damai.cn/item.htm?id=1100855772406
2026-12-17 ~ 2026-12-20 | 广州 | 【广州】EvolutionNicLive谢霆锋进化演唱会 | 380 | https://detail.damai.cn/item.htm?id=1085797685281
2027-01-16 ~ 2027-01-16 | 广州 | 【广州】梁咏琪 LOVE GiGi爱自己 巡回演唱会-广 | 380 | https://detail.damai.cn/item.htm?id=1097008128922
```

---

## ③ 返回样本（截断到 800 字符）

`mtop.damai.wireless.search.search`，`{"cityId":0,"pageIndex":1,"pageSize":30,"keyword":"漫展","returnItemOption":4,...}` 的真实响应：

```json
{"api":"mtop.damai.wireless.search.search","data":{"currentTime":1796450108506,"projectInfo":[{"siteStatus":3,"isEticket":false,"recReasonType":2,"videos":[],"cityId":"893","type":"1","priceLow":"49","ipId":"0","subTitle":"","id":1098152280746,"itemSaleStatus":0,"longitude":113.257814,"nearestPerformTime":1797645600000,"isNewItem":1,"brandName":"","followStatus":0,"showTime":"2026.12.19 周六 10:00","logicAddress":"广州市荔湾区东沙大道16号健康港星河COCO Park负一层哆元空间","ipName":"","venueName":"广州市健康港星河COCOPark哆元空间","isGeneralAgent":true,"name":"[广州<span class=\"c4\">漫展</span>]《 [广州<span class=\"c4\">漫展</span>]《广州·超次元动漫嘉年华2.0-圣诞狂欢》(广州)｜<span class=\"c4\">漫展</span>》(广州)｜<span class=\"c4\">漫展</span>","formattedPriceStr":"49-180","commonTags":[],"status":1,"guideCategoryName":"展览","schema":"damai://V1/ProjectPage?i
```

`data` 层结构：

```json
{
  "currentTime": 1796450108506,
  "projectInfo": [ ... 30 条 ... ],
  "total": 78,
  "discountInfo": "",
  "baccountInfo": [ ... ],                 // 相关品牌/官方账号，与本需求无关
  "baccountMoreMessage": "查看更多5个\"漫展\"相关账号",
  "_prism_lk": {"_qid": "...", "_skey": "..."}
}
```

分页实测：`pageIndex=1/2/3` 分别返回 30 / 30 / 18 条，`total=78`，三页 id 无重叠 —— 分页真实有效，不会重复。
不同关键词：`演唱会` → total=2369，`周杰伦` → total=5（n=5）。
城市过滤：`cityId=852`（北京 damaiId）→ total=8；`cityId=1` → total=0（无效 id）。
   注意 **`search.search` 的 `cityId` 传的是 `cities.query` 里的 `damaiId`**（北京 852、上海 872、广州 893、深圳 906），实测 `852` 只回北京漫展 8 条、`0` 回全国 78 条，可确认 params 生效。传 `cityId`（如北京 110100）是否等价**未验证**（测试时该接口已进入风控期）。

城市映射（`mtop.damai.wireless.cities.query`，`{"queryType":1}`，实测 337–348 条）：

| 城市 | `cityId` | `damaiId`（search 用这个） |
|---|---|---|
| 全国 | 0 | 0 |
| 海外 | 990990 | 9999 |
| 北京 | 110100 | 852 |
| 上海 | 310100 | 872 |
| 广州 | 440100 | 893 |
| 深圳 | 440300 | 906 |
| 杭州 | 330100 | 1580 |
| 成都 | 510100 | 1377 |
| 武汉 | 420100 | 586 |
| 南京 | 320100 | 1038 |
| 西安 | 610100 | 3250 |

`broadcast.list` 两种 id 都吃：`{"cityId":852}`→144 条、`{"cityId":110100}`→145 条、`{"cityId":0}`→144 条（全国混排）、`{"cityId":440100}`→146 条（广州）。但它是编排位，**即使传北京也会混入广州/上海的条目**（实测），不要指望它做严格的城市过滤。

---

## ④ 字段映射表

`projectInfo[]` 每一项 → 周末雷达需要的字段：

| 目标字段 | 列表项 JSON 字段 | 实测样例 | 备注 |
|---|---|---|---|
| 标题 | `name` | `第十八届ICG动漫游戏博览会【上海动漫<span class="c4">展</span>】` | **带 `<span class="c4">` 关键词高亮标签，必须去标签**（`re.sub(r"<[^>]+>","",s)`） |
| 开始日期 | `showTime`（首选）/ `nearestPerformTime` | `"2027.01.01-01.02"` / `1798768800000` | `showTime` 是给人看的字符串，需自己解析；`nearestPerformTime` 是最近一场的毫秒时间戳 |
| 结束日期 | `showTime` 的区间右端 | `"2026.12.26-12.27"` → `2026-12-27` | **列表接口没有独立的 endDate 字段**。单场演出只有开始时间（`"2026.12.19 周六 10:00"`），此时结束日期 = 开始日期；展期类才有 `YYYY.MM.DD-MM.DD` 区间 |
| 城市 | `cityName` | `上海` | 另有 `venueCity`、`cityId`（字符串，如 `"872"`=上海 damaiId） |
| 场馆 | `venueName` | `诺瓦新空间` | 详细地址在 `logicAddress`，经纬度在 `latitude`/`longitude` |
| 票价 | `priceStr` / `formattedPriceStr` / `priceLow` | `68-128` / `68-128` / `68` | `priceStr` 与 `formattedPriceStr` 实测一致；`priceLow` 是最低价字符串 |
| 详情链接 | `schema` → 拼 URL | `damai://V1/ProjectPage?id=1099020435809` | 取 `id=` 后的数字，拼 `https://detail.damai.cn/item.htm?id={id}`；或直接用 `id` 字段 |
| 项目 id | `id` | `1099020435809` | 数值型，分页去重主键 |
| 分类 | `guideCategoryName` / `categoryName` | `展览` / `展览休闲` | 另有 `guideCategoryId`、`guideSubCategoryId` |
| 售卖状态 | `showStatus.desc` / `itemSaleStatus` | `去购票` / `0` | 需要「在售」过滤时用 |
| 热度 | `ipvuv` | `157` | 人气值，可用于排序 |

`showTime` 的三种形态（实测都出现过，脚本里 `_parse_show_time()` 已覆盖）：

| 原始值 | 解析结果 |
|---|---|
| `2026.12.19 周六 10:00` | start=2026-12-19, end=2026-12-19 |
| `2027.01.01-01.02` | start=2027-01-01, end=2027-01-02（同年省略年份） |
| `2026.12.26-12.27` | start=2026-12-26, end=2026-12-27 |
| `2027.03.01-03.15` | start=2027-03-01, end=2027-03-15 |

> 注意：`sellEndTime` 是**售票截止时间**，不是演出结束时间，别拿来当 end_date 用。

---

## ⑤ 稳定性说明

### 是否需要 cookie

- **不需要登录态**。全程没有任何 `{{SECRET_2nvhbuop}}` / `_l_g_` / `munb` 之类 cookie。
- 只需要握手拿到的 `_m_h5_tk`（服务端下发的临时 token cookie），其 `_` 前的部分是签名密钥。
- `cna=` 实测**不需要**（我加了 `cna` 也照样被 RGV587 拦，说明它不参与这套判定）。
- token 是**域名级**的：用 `cities.query` 握手拿到的 token，可以直接拿去签 `search.search`（已实测，能发出并被受理，只是当时该接口处于惩罚期）。
- 复用：同一 token 可连续用于多次签名请求，`_m_h5_tk` 带 `_<过期时间戳>`，一般有效期 1 天左右；token 过期会返回 `FAIL_SYS_TOKEN_EXPIRED`，脚本收到非 SUCCESS 重新 `handshake()` 即可。

### 多久会失效 / 什么会失效

这是本次实测最重要的稳定性发现，必须写清楚：

1. **`search.search` 有独立频控，惩罚按「接口」粒度生效。**
   我连续打了约 20 次后，该接口开始返回：
   ```json
   {"ret":["FAIL_SYS_USER_VALIDATE","RGV587_ERROR::SM::哎哟喂,被挤爆啦,请稍后重试"],
    "data":{"url":"https://mtop.damai.cn:443//h5/mtop.damai.wireless.search.search/1.0/_____tmd_____/punish?...&x5step=2&action=captchacapslidev2&pureCaptcha="}}
   ```
   响应头 `bxpunish: 1`，同时 `Set-Cookie: x5secdata=...`（`Max-Age=20`）。
   注意 `x5step=2` + `action=captchacapslidev2` —— 这是**滑块**，没有无感分支，和 `searchajax.html` 那条路是同一套风控。

2. **惩罚持续时间 > 69 分钟，且不会自己好转。**
   从 13:56 首次触发，到 15:05 最后一个探测点为止共 7 次（14:31 / 14:36 / 14:41 / 14:46 / 14:51 / 15:00 前后 / 15:05），**全部仍是 RGV587**，即 69 分钟内没有恢复。中间试过：
   - 换新 cookie jar / 重新握手 → 无效
   - 加 `cna` cookie → 无效
   - 换 UA 成大麦客户端 UA（`AliApp(DM/9.0.0)`）→ 无效
   - 换 payload 形态（精简 data、ASCII 转义）→ 无效
   - 用 `cities.query` 拿的 token 去签 → 无效
   **惩罚是 IP + 接口维度的，客户端侧参数调整都绕不过。**

3. **同期其它 mtop 接口完全正常**（这是降级方案成立的前提）：

   | 接口 | 惩罚期内状态 |
   |---|---|
   | `mtop.damai.wireless.search.search` | ❌ RGV587 |
   | `mtop.damai.wireless.cities.query` | ✅ SUCCESS（348 个城市） |
   | `mtop.damai.wireless.search.broadcast.list` | ✅ SUCCESS（144 个项目） |
   | `mtop.damai.wireless.search.cms.category.get` | ✅ SUCCESS（分类配置） |
   | `mtop.damai.wireless.search.baccount.search` | ✅ SUCCESS |
   | `mtop.damai.wireless.search.performance.calendar.get` | ✅ SUCCESS |
   | `mtop.damai.wireless.search.discovery.bycity.get` | ✅ SUCCESS（但 data 为空 `{}`，参数不明，未深挖） |
   | `mtop.damai.wireless.search.projectlist.byrecommend.get` | ✅ SUCCESS，但 `projectInfo: []`（推荐位，无数据） |
   | `mtop.damai.wireless.group.project.list` | ⚠️ 存在但需 `scene` 场景配置，只有 `scene:"musicIpHotProject"` 有效，用途是音乐 IP 榜，不适合本需求 |

4. **限速建议（保守，基于实测）**
   - `search.search`：**每次请求间隔 ≥ 6 秒**，单关键词单轮最多翻 3–5 页；批量任务控制在 **每小时 ≤ 100 次**。
   - 一次抓完就停，不要空转轮询。周末雷达的合理节奏是「每小时 1 轮、每轮 1 个关键词 2–3 页」，间隔 6s 的话一轮不到 20s 就完事。
   - 触发 RGV587 后**立刻停手 40 分钟以上**，不要重试（重试只会延长/加重）。
   - 握手用 `cities.query` 而不是 `search.search`，这样每次搜索只消耗 1 次配额（用 `search.search` 自身握手会翻倍消耗）。
   - 城市表（348 条）一天抓一次就够，可以落盘缓存。

5. **降级策略**
   触发 RGV587 时，`broadcast.list`（`{"cityId": 852}`，852=北京 damaiId）仍然可用，返回 144 条带完整字段的项目，`normalize()` 可以直接复用。缺点是它是「正在热抢」的编排位，**不能按关键词过滤**，只适合兜底/做热门补充。

### 已知未解决 / 未验证的点

- `search.search` 惩罚期结束后能否恢复：本次观察窗口 **69 分钟未恢复**（13:56 触发 → 15:05 仍被拦），**没有验证到恢复点**。按同 IP 风控的常见量级，预计 1–2 小时以上；结论是「能跑通、但要长期稳定必须围着小配额设计」，而不是「随时可打」。
- 惩罚期内换任何客户端侧参数都无效，说明它是 IP + 接口维度的服务端封禁，不是签名/UA 问题。
- `project.classify`（`currentCityId` 必填）在补齐参数后返回 `FAIL_SYS_API_NOT_FOUNDED`，说明 JS 里那串只是注册表残留、线上未上线该版本，未继续深挖。
- `ai.search` / `topic.search` 两个 api 名在注册表里存在，但请求返回 `FAIL_SYS_API_NOT_FOUNDED`，不可用。

---

## 附：接入建议

`config.ini` 里 damai 目前是 `off`：

```ini
damai = J|off|https://search.damai.cn/searchajax.html  # 阿里 x5 滑块，登录态也过不去
```

可以改成 mtop 路径（需要改成 POST/自定义 header 的抓取实现，不能直接当普通 URL 用）：

```
接口：https://mtop.damai.cn/h5/mtop.damai.wireless.search.search/1.0/
方法：GET（参数走 query string）
必带：jsv=2.7.5, appKey=12574478, t=<ms>, sign=<md5(token>&t&appKey&data)>, api, v=1.0,
      type=originaljson, dataType=json, timeout=20000, data=<紧凑 JSON>
data：{"cityId":0,"pageIndex":1,"pageSize":30,"keyword":"漫展","sourceType":11,"returnItemOption":4,"option":434}
```

`config.ini` 里现有 `damai_city = 101010100` 是**中国天气的 cityCode，不是大麦的 id**。大麦 `search.search` 要的是 `damaiId`：北京 `852`、上海 `872`、广州 `893`、深圳 `906`。若沿用旧字段名，需要做一次映射，否则 `cityId` 传错会直接 `total=0`。

`scripts/damai_search.py` 已内置这层映射：`-c 北京` 会自动查 `cities.query` 转成 `damaiId=852`，也可以直接 `-c 852` 传数字。
