# 抓不到的信息源：诊断与恢复总览

> 实测时间：2026-12-05（Asia/Shanghai），macOS 本机 + 家宽直连。
> 逐源细节见：`recovery-damai.md`、`recovery-090expo-cnena.md`、`recovery-taptap-xiaoheihe.md`。
> 可复现脚本见 `scripts/`。

---

## 0. 先纠正一个前提：README 那张表大部分已经过期

README 的「实测结论（2026-10-28，服务器）」是在**服务器 IP** 上测的。同一套代码在家宽下换 IP 后，
大部分「❌」直接变「✅」。所以「抓不到」要先分成三类，处理方式完全不同：

| 类别 | 含义 | 处理方式 |
|---|---|---|
| **A. 出口 IP 问题** | 站点没坏，只是服务器 IP 被限流/封 | 换出口（代理池），或降频。不需要改代码 |
| **B. 反爬门槛问题** | 有门槛但**门槛本身可计算** | 逆向门槛，代码里自动过。**已修复 3 个** |
| **C. 真·拿不到** | 登录墙 / 纯线上内容 / 接口下线 | 换源，不要硬刚 |

本次实测后，`off` 的源里已有 6 个从「抓不到」变成「能抓」。

---

## 1. 本次已实际修复并验证的源

| 源 | 原来 | 现在 | 关键突破 |
|---|---|---|---|
| **cnena**（中国会展网） | ❌ 403「WAF 硬拦，改 IP 无解」 | ✅ 200 / 26468 字正文 | **403 由 UA 串触发，与 IP 无关**。`Macintosh; Intel Mac OS X 10_15_7 … Chrome/131 … Safari/537.36` 这一串被精确拉黑，改成 Windows Chrome UA 立即 200 |
| **expo090**（090expo 漫展排期） | ❌ 永远 656 字节空壳 | ✅ 200 / 55947 字节，抽到当月排期文章 | 不是 IP 频控，是**会话级 safecode 门槛**，4 位码明文写在 `<td>NNNN</td>` 里，POST 回同一 URL 即放行 |
| **damai**（大麦） | ❌ x5sec 滑块 | ✅ 142 条真实项目 | 走 **mtop H5 网关**（绕过 searchajax）。`data` 里**必须**带 `returnItemOption: 4`，缺了它接口回 SUCCESS 但 total=0 |
| **xiudong**（秀动） | ❌ 命中验证页 | ✅ 200 / 103208 字节 | 列表页其实是 SSR，条目含 标题/艺人/票价/时间/城市 |
| **datexpo**（今日会展） | ❌ 空页/纯 JS | ✅ 200 / 68459 字节 | 列表页即含「展会名 + 起止日期」，城市码按预设即可 |
| **cncc**（国家会议中心） | 只查 2 个月，跨月漏 | ✅ 查 4 个月 + 去重 + 区分「接口空」和「接口失败」 | 原代码在窗口跨月时会漏下下个月的展会 |

### 1.1 cnena：403 的真相

```bash
# 403 —— 就是项目全局常量 UA 那一串
curl -A 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36' http://www.cnena.com/showroom/
# 200 —— 同 IP、同协议，只改 UA
curl -A 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36' http://www.cnena.com/showroom/
```

和 IP、协议、Referer 都无关（`-4`/`-6`、`--http1.1`、补 Referer 全部无效）。
所以这不是「WAF 硬拦」，而是**按 UA 串匹配的爬虫黑名单**，而且命中的正是本项目 `src/core/fetch.rs` 里的 `UA` 常量。

**代码改动**：给 `Fetcher` 增加了「按源覆盖 UA」能力。
- `config.ini` → `[fetch] ua_overrides = cnena=<Windows UA>`
- 语法：`name=UA; name2=UA2`（用 `;` 分隔，因为 UA 本身含逗号）
- 实现：`HtmlSource.ua_override` → 请求时注入 `User-Agent` 头；全局 UA 保持不变，不影响已校准的其它源

⚠️ 注意：**https 不可用**（证书是 `*.cdn.myqcloud.com`，域名不匹配），必须走 http，
所以 `[fetch] allow_http` 里加了 `www.cnena.com,cnena.com`。

### 1.2 expo090：明文安全码

```html
<!-- GET 返回 656 字节 -->
<form method="post" action="">
  <td>请输入：<input name="safecode" .../></td>
  <td>5536</td>                       <!-- 验证码就明文写在这 -->
  <td><input type="submit" name="Submit" value="浏览网页"/></td>
</form>
```

新会话**必然**被拦（连开 24 个新会话全部 656 字节），说明不是 IP 频控。
POST `safecode=5536&Submit=浏览网页` 到同一 URL 后服务端换发 `ASPSESSIONID*`，该会话此后直通。

**代码改动**：`Fetcher::get` 里加了一段通用逻辑 —— 响应 < 2000 字节且含 `safecode`，
自动解析 `<td>(\d{4})</td>` 并 POST 回同一 URL，然后继续走原来的抽取流程。不再需要人肉干预。

⚠️ 站点必须**串行**访问（20 路并发会全部回落校验页），建议 `[fetch] interval >= 2`。

### 1.3 damai：mtop 网关 + 一个必须的隐藏参数

`search.damai.cn/searchajax.html` 的 x5sec 是**滑块**（`x5step=1`、`action=captcha`），
加 cookie / Referer 都过不去，这条路彻底死掉。

真正的路是 mtop H5 网关：

```
POST/GET https://mtop.damai.cn/h5/mtop.damai.wireless.search.search/1.0/
  jsv=2.7.5&appKey=12574478&t=<ms>&sign=<md5>&api=...&v=1.0&type=originaljson&data=<json>
```

握手（两步）：
1. 先发一次**无 sign** 请求，服务端下发 `Set-Cookie: _m_h5_tk=<tk>_<过期>`
2. 取 `_` 前的 `<tk>`，`sign = md5(tk + "&" + t + "&" + appKey + "&" + data)`

**唯一的坑**（耗掉了最多排查时间）：`data` 里必须带 `returnItemOption: 4`。
缺了它接口照样返回 `["SUCCESS::调用成功"]`，但 `total=0`、`projectInfo=[]`——
看起来像「接口没数据」，实际只是缺参数。参数来自 `show-h5-next/*.js` 里的 dao 注册表，不是猜的。

字段映射：

| 目标 | 字段 | 备注 |
|---|---|---|
| 标题 | `name` | 含 `<span class="c4">` 高亮标签，需去标签 |
| 开始/结束 | `showTime` | `2026.12.19 周六 10:00`、`2027.01.01-01.03`；**不要**用 `sellEndTime`（那是售票截止） |
| 城市/场馆 | `cityName` / `venueName` | 地址在 `logicAddress` |
| 票价 | `priceStr` | `68-128` |
| 链接 | `schema` 里的 `id=` | → `https://detail.damai.cn/item.htm?id={id}` |

⚠️ **`cityId` 要传 damaiId**（北京 852 / 上海 872 / 广州 893 / 深圳 906），
不是中国天气的 `1010xxxx`。原配置里 `damai_city = 101010100` 是天气码，接上 mtop 后必然 0 条——
已改成城市名（程序从 `cities.query` 的城市表自动解析），旧 weather code 仍做了兼容翻译。

⚠️ **强风控**：`search.search` 有独立风控，连续打约 20 次触发
`RGV587_ERROR` / `x5sec` 滑块，惩罚**按接口生效且持续 40 分钟以上**。
所以代码里做了两件事：
1. 命中 RGV587 后进程内冷却 1 小时，避免定时任务每轮都撞一次把封禁续期
2. **自动降级**到 `mtop.damai.wireless.search.broadcast.list` —— 这个接口不受上述风控牵连，
   实测稳定返回 142 条真实项目（含日期/城市/票价/链接），只是不能按关键词过滤

建议频率：`search.search` 间隔 ≥ 6 秒、每小时 ≤ 100 次、每小时 1~2 页即可。

### 1.4 cncc：不是抓不到，是查的月份不够

接口正常（`getActivityData?month=YYYY-MM`），返回 `[]` 只是**这两个月国家会议中心确实没活动**。
原实现只查当月和下月，30 天窗口跨月时会漏掉下下个月。现改为按今天起展开 4 个月、按「标题+开始日期」去重，
并把「接口全部失败」单独报成错误，而不是静默 0 条。

---

## 2. 技术已打通、但**产品上不该接**的源

逆向都成功了，可是内容品类不对——接进来只会往报告里灌噪音。

| 源 | 技术状态 | 为什么不该接 |
|---|---|---|
| **TapTap** | ✅ 完全打通 | `renderData` WAF 挑战纯 Python 可算（置换表反推，不是网上流传的那份）；活动数据在 `GET https://www.taptap.cn/events?page=N` 的 `__NUXT_DATA__` 里，`page` 翻页零重叠。**但条目全是线上抽奖/下载活动，`city` 字段全空**；真正线下的 `/webapiv2/offline-events/*` 需要登录 |
| **小黑盒** | ✅ 完全打通 | hkey 签名还原到 5/5 逐位对拍一致，`_rnd` AES-GCM 也实现了，search 接口需带 `smidV2` cookie。搜索「展会」能返回 10 条真实展会。**但需要人工从浏览器复制一次 cookie**，且内容是游戏论坛帖、无城市结构、信噪比低 |

结论：这两个源**保留 off**。脚本 `scripts/taptap_events.py`、`scripts/xiaoheihe_search.py` 留在仓库里，
将来若要做「侧边补充」或有了 token 体系再启用。

---

## 3. 真·拿不到，建议直接换源

| 源 | 结论 | 替代 |
|---|---|---|
| **活动行 huodongxing** | 城市参数对（中文名，212KB），但**活动列表是前端 JS 渲染**，HTML 里只有侧栏推荐链接，正文 17942 字全是导航/筛选器。要做得逆向它的列表 XHR | 现有 bili / cpp / lianpu 已覆盖同类活动 |
| **cnena** | 已修复（见上） | — |
| **gcores 机核** | `/events`、`/apis` 全部 404，站点没有活动频道，`/news` 只是资讯流 | 判死，删行或保持 off |
| **csdn** | 接口活着但**全部 `ended: true`**，total 只有 29，即会议频道已停止更新 | 判死。换 `csdncalendar`（首页活动日历，仍有效） |
| **csdnfeed** | 抓的转载号已被广告污染（「空气净化器怎么选」「每日互动（个推）」） | 换个转载号或判死 |
| **小红书 / 微博** | 登录墙 + `x-s`/`x-t` 签名 + 强反爬；微博 `m.weibo.cn` 的 getIndex 历史免登录路径现已要求 `SUB` cookie | 需要人工提供一次 cookie 才能稳定用，成本 > 收益，建议放弃 |
| **onezh**（第一展会网） | 200 / 82032 字节，但日期里混着 2014/2017 的旧数据，与 datexpo 同模板同内容（同一家） | 与 datexpo 重复，保持 off 去重 |

---

## 4. 一个必须知道的系统性坑

**新配置键不注册到默认值 = 静默失效。**

`load_config` 的合并逻辑是「只覆盖内置默认里已存在的 key」：

```rust
if sec_map.contains_key(&k) { ... }   // 默认里没有 → 直接丢弃，且不报错
```

本次加 `fetch.ua_overrides` 时就踩了：配置文件写了，读出来永远是空字符串，且没有任何警告。
凡是新增配置项，**必须**在 `builtin_defaults()` 里注册一个空默认值。

---

## 5. 当前源健康表（2026-12-05 17:00，家宽）

```
huodongxing off ✅ 200 212413  正文 17942 字（但列表 JS 渲染，见 §3）
bendibao    on  ✅ 200 263912
expo090     on  ✅ 200  55947  ← 本次修复
manzhan     on  ✅ 200  15953
douban      on  ✅ 200  65932
xiudong     on  ✅ 200 103208  ← 本次启用
bili        on  ✅ 200 161510  51 条
chnmuseum   on  ✅ 200  81749
chncpa      on  ✅ 200 122002
artron      on  ✅ 200  59128
cpp         on  ✅ 200  35646  58 条
damai       on  ✅ 200  81907  142 条 ← 本次修复（走降级通道）
lianpu      on  ✅ 200 428078
huodong     on  ✅ 200  78334
segmentfault on ✅ 200  62896
indienova   on  ✅ 200  43248  正文仅 686 字
csdn        on  ✅ 200  25403  0 条（接口内容已停更，见 §3）
csdnfeed    on  ✅ 200    120  已污染，见 §3
csdncalendar on ✅ 200 650408  2 条
openatom    on  ✅ 200  41852  正文仅 1426 字
gcores      off ✅ 200 142678  无活动频道，见 §3
taptap      off ✅ 200  23682  仅线上活动，见 §2
oschina     on  ✅ 200 182796  39 条
xiaoheihe   off ❌ 200   3918  SPA 壳（技术已打通但需 cookie，见 §2）
zhandaren   on  ✅ 200 338599
cncc        on  ✅ 200      8  0 条（4 个月全空，真实无活动）  ← 本次修复覆盖范围
datexpo     on  ✅ 200  68459  ← 本次启用
onezh       off ✅ 200  82032  与 datexpo 重复
cnena       on  ✅ 200 116924  正文 26468 字  ← 本次修复
```

**LLM 网关：`openai` 协议 401。** 这是当前最要紧的一个问题——
所有 `H` 类源都要靠 LLM 抽取，key 失效时它们会「抓到了但一条也抽不出来」，
而 `ok=true, count=0` 会被当成「今天没活动」。`config.local.ini` 里 `[llm] key` 当前是
未替换的占位符（19 字节，形如 `{{...}}`），magic 网关直接拒绝。
历史报告（`data/reports/2026-11-*.md`）证明这条链曾经完全正常，所以不是代码问题，填回真 key 即可。

---

## 6. 还值得做的一件事：把 HTML 源改成确定性解析

现在 `H` 类源靠 LLM 转述，票价/日期会漂移（README 的 `confirm_runs=2` 就是为这个加的）。
但其中几个站的条目字段是**规整的 SSR**，完全可以用规则直接解析，比 LLM 稳得多：

| 源 | 结构 | 可提取 |
|---|---|---|
| xiudong | `<a class="show-item">` 内 `.title` / `.price` / `.time` / `.addr` | 标题/票价/时间/城市，全部具备 |
| cnena | `<a ... title="展会名">` + `<center>2027-03-17</center>` | 标题/行业/开幕日期 |
| datexpo / onezh | `<a title='展会名'>` + `<p class='time'>2026年12月04日~12月06日</p>` | 标题/起止日期 |
| zhandaren | Nuxt SSR payload（devalue 扁平数组格式） | 需写 devalue 解码器，字段最全 |

前三个建议优先做——它们能把「票价和日期这类精确字段绝不转述」这条原则真正落地。

---

## 7. 复现

```bash
# 全源健康表（含未启用源）
./target/release/weekend-radar --probe

# 大麦单源验证（search 被风控时加 --fallback）
python3 scripts/damai_search.py -k 漫展 -c 北京 -n 5 [--fallback]

# 090expo safecode / cnena UA 矩阵
python3 scripts/recovery_probe.py 090 month 2026 12
python3 scripts/recovery_probe.py cnena ua

# TapTap WAF / 小黑盒签名对拍
python3 scripts/taptap_events.py
python3 scripts/xiaoheihe_search.py --verify
```
