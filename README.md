# 周末活动雷达 (Weekend Radar)

纯 Rust 原生单二进制实现（Tokio + Axum + Reqwest + Rusqlite），按周末维度扫描指定城市的线下活动（展会/漫展/市集、技术沙龙、大中型博览会），
写入 Markdown 日报，用 SQLite 记住历史以计算「新增 / 取消 / 改地址 / 降价」，
有变化时通过轻量 Webhook 推送至 **飞书 / 企业微信 / 钉钉 / Bark / Telegram / Server酱 / PushDeer**。

## 构建与运行

```bash
# 编译 Release 二进制（无需 Python 运行时）
cargo build --release

# 正式运行（默认读取当前目录或可执行文件所在目录的 config.ini）
./target/release/weekend-radar --run
```

其余模式与快捷参数：

```bash
./target/release/weekend-radar                                  # 默认 --plan：抓取+提取+打印，不写库不推送（安全）
./target/release/weekend-radar --city 上海 --probe               # 切换城市并执行逐源健康表 + LLM 协议探测
./target/release/weekend-radar --city 深圳 --provider deepseek --channel feishu --run
./target/release/weekend-radar --self-test                      # 离线自测，不联网、不需要配置
./target/release/weekend-radar --run --dry-run                  # 全流程但不推送（首次上线用）
./target/release/weekend-radar --weekend-digest                 # 推送「本周末去哪儿」精选速览（含周末天气与临近截止）
./target/release/weekend-radar --serve                          # Web 控制台（默认仅绑 127.0.0.1:8000）
./target/release/weekend-radar --mcp                            # 启动零依赖 MCP Server (JSON-RPC 2.0 over stdio)
```

退出码：`0` 成功｜`1` 自测或探测失败｜`2` 参数/配置问题｜`3` 推送失败｜`4` 协作式中止。

## Web 控制台的安全边界

`--serve` **默认只绑 `127.0.0.1`**，浏览器打开 `http://127.0.0.1:8000` 即可。
控制台能改配置、跑任务、发推送，没有登录态，所以：

- 确需对外暴露时：`./target/release/weekend-radar --serve --host 0.0.0.0` 并**同时**设置
  `RADAR_WRITE_TOKEN`，所有写接口需带 `X-Radar-token: <该值>` 头；
  未配置 token 且对外暴露时写接口一律 403。CORS 只放行本机来源，
  可用 `RADAR_CORS_ORIGINS` 追加白名单。
- `GET /api/config` 对密钥类字段返回 `***`，不回传明文。
- 网页保存配置时，真实 Key / 网关地址 / 各渠道密钥写入**被 git 忽略的
  `config.local.ini`**（或通过 `RADAR_CONFIG_DIR` 指定的持久化配置目录），绝不写回模板 `config.ini`；且采用逐行替换，保留配置文件的注释、
  `[sources]` 的对齐空格与城市模板占位符（`GET /config` 返回未渲染模板，原样保存零 diff）。
  `llm.base_url` 是接口地址而非密钥，保持明文可编辑；真正掩码的是各类 key / secret / webhook。
- `[llm]` 区块的「获取模型」按钮通过后端 `POST /api/llm/models` 拉取网关
  `/v1/models`（兼容 `/models`）列表，之后「模型名称」变为下拉选择，也可切回手动输入。
  页面编辑中未保存的 base_url / key 会作为临时值参与请求；`***` 掩码自动回落磁盘真实配置。
- 设置页所有配置项（radar / llm / push / sources 开关 / 品类偏好）均支持自动保存（文本输入失焦保存，开关/选择即时保存），
  右下角闪现「已保存」或具体错误详情。Webhook 调试台支持「触发单次测试」（不写配置）与「保存渠道配置」（写入 `config.local.ini` 并可一键设为默认推送渠道）。密钥「显示」走独立的写保护接口
  `GET /api/config/secret` 取真实值，查看动作本身不触发保存。
- 如在远程或自定义端口（`--host 0.0.0.0` + `RADAR_WRITE_TOKEN`）下访问 Web 控制台，顶栏右上角提供解锁入口，支持输入并本地记住 `X-Radar-token`。

## Docker 运行

```bash
# 构建镜像
docker build -t weekend-radar .

# 离线自测
docker run --rm weekend-radar --self-test

# 探测上海数据源与 DeepSeek 模型连通性
docker run --rm \
  -e RADAR_CITY=上海 \
  -e RADAR_LLM_PROVIDER=deepseek \
  -e DEEPSEEK_API_KEY=sk-xxx \
  weekend-radar --probe

# 启动常驻 Web 控制台（推荐配合 docker-compose.yml，配置与数据均持久化至 ./data）
docker compose up -d

# 或手动运行常驻容器（容器内自动设置 RADAR_CONFIG_DIR=/app/data/config）
docker run -d --name weekend-radar \
  -p 8000:8000 \
  -v $(pwd)/data:/app/data \
  -e RADAR_CITY=上海 \
  -e RADAR_LLM_PROVIDER=deepseek \
  -e DEEPSEEK_API_KEY=sk-xxx \
  -e RADAR_WRITE_TOKEN=your-strong-token \
  weekend-radar --serve --host 0.0.0.0 --port 8000
```

## 部署与定时任务

编译后仅需单个可执行文件 `weekend-radar` + `config.ini` + `web/dist` 即可部署运行，零 Python 运行时依赖。

**定时策略分工（二选一，避免并发重复执行）：**
- **常驻 Web / Docker 模式**：直接在 Web 控制台「任务中控 → 定时任务」添加日常采集与周末精选定时（内置串行队列，自动持久化到 `data/schedules.json`），**无需再装系统 crontab**。
- **一次性 CLI 模式**：如果不常驻 `--serve`，可使用系统 crontab 定时触发单次运行：

```cron
0 9 * * * cd /path/to/weekend-radar && ./target/release/weekend-radar --run >> data/cron.log 2>&1
```

也可以直接 `./target/release/weekend-radar --install-cron` 让程序自动写入当前用户的 crontab。

## LLM 配置（支持 9 大主流服务商与本地模型）

默认 `provider = deepseek`（通过 `DEEPSEEK_API_KEY` 或 Web 控制台配置 Key），同时内置 `openai`、`anthropic`、`siliconflow`、`openrouter`、`dashscope`、`zhipu`、`ollama`（本机免 Key）及 `custom` 兼容网关。`mode = auto` 会自动探测 OpenAI 与 Anthropic 协议兼容端点。

## 三件事必须知道

**1. 为什么源要分 H / J 两类。**
JSON 接口（B 站会员购）由代码直接映射字段，票价是原始字符串。
HTML 页面交给 LLM 提取，因为给 18 个站点各写一套选择器，等于维护 18 份
随时会坏的代码。分工的原则是：**票价和日期这类精确字段绝不让模型转述**。

**2. 「无变化」和「采集失败」是两件事。**
全部源成功且无变化 → 不推送。
任何一个源失败 → **必推健康告警**，哪怕当天没有活动。
如果不这样做，某天某个站挂了你收到的是"今天没活动"，而真相是"我没抓到"。

**3. 源失败时不会标记活动取消。**
只有全部源成功、**且该活动来自确定性源**（`[radar] stable_sources`，默认只有 `bili`）
时，缺席才会被记成 `gone`。原因见下一条。

**4. 变更要连续两轮成立才算数（`confirm_runs = 2`）。**
这是实测撞出来的最重要的一个设计。LLM 每轮转述同一场活动，票价写法会变
（`¥80(预售票)¥90(现场票)` vs `¥80-158`），抽取覆盖条数也会跳（同一批数据在
26–39 条之间波动）。如果按"字符串变了就算变更"，同一天跑两次会报出
「14 条改价、2 条取消」——全是假的，而且会天天触发推送，让「有变化才推」形同虚设。

所以现在：
- 指纹里的票价先归一到**最低价**，场馆先归一再去重标点，只比实质
- 一次变更连续 2 轮都成立才写进报告、才允许触发推送
- LLM 抽取源不参与"取消"判定（缺席通常只是这轮没抽到）
- 推送按性质分级：取消 / 改地址 → 立刻推；新增需 ≥ `min_new_changes`（默认 3）

代价：真实变更会晚一天体现。换来的是推送不抽风。

## 配置

全部在 `config.ini`，无需命令行参数。

> **敏感值与容器持久化请使用 `config.local.ini` 或 `RADAR_CONFIG_DIR`**（已被 `.gitignore` 忽略）。
> 加载顺序是「内置默认值 → `config.ini` →（`$RADAR_CONFIG_DIR/config.ini`）→ `config.local.ini`」，后者最后覆盖，
> 用来放真实 API Key、网关地址这类不能进公开仓库的值。
> 仓库里的 `config.ini` 只留安全默认与注释。

- `[sources]` 一行一个平台：`平台名 = 类|开关|入口URL`
  - `H` HTML（LLM 提取）、`J` JSON 接口、`S` 仅链接发现
  - 加平台 = 加一行 + 跑 `--probe` 校准，**不用改代码**
- `[llm]` 默认使用 `deepseek`（可通过环境变量 `DEEPSEEK_API_KEY` / `RADAR_LLM_KEY` 或 Web 配置页设置）；也支持 `openai`、`anthropic`、`ollama`、`custom` 等 9 种预设，`mode = auto` 会先试 OpenAI 协议、再试 Anthropic 协议。
- `[fetch] allow_http` —— **重要**：`090expo` 和 `manzhan` 只有 80 端口，
  https 直接拒绝连接。把它们写进白名单强制走 http，否则永远抓不到，
  而且报错看起来像"站点挂了"（这类假阴性最难查）。
- `[push] enabled` 是双开关之一，不是 `true` 就绝不推送。

## 实测结论（2026-12-05，家宽；旧表见 `docs/source-recovery-overview.md`）

> 2026-10-28 那张服务器 IP 的表已经大面积过期。**同一套代码换 IP 结果完全不同**，
> 所以先分三类：出口 IP 问题 / 反爬门槛问题 / 真拿不到。
> 详细逆向记录：[`docs/source-recovery-overview.md`](docs/source-recovery-overview.md)。

| 源 | 结果 | 说明 |
|---|---|---|
| 本地宝 / manzhan / 豆瓣 / 展大人 / 联谱 / 活动网 / 秀动 / 今日会展 | ✅ | 正常抓到正文与条目 |
| **CNENA** | ✅ | 403 **由 UA 串触发、与 IP 无关**。全局 UA 那一串被精确拉黑，用 `[fetch] ua_overrides` 给该源单独换 Windows UA 即 200 |
| **090expo** | ✅ | 656 字节空壳是**会话级 safecode 门槛**（4 位码明文在 HTML 里），已由 Fetcher 自动通过；需串行、间隔 ≥2s |
| **大麦** | ✅ | 绕开 searchajax 的 x5sec，走 **mtop H5 网关**；`data` 必带 `returnItemOption: 4`（缺了会回 SUCCESS 但 total=0）；search 有独立风控，命中后自动降级 `broadcast.list` |
| B 站会员购 / CPP / 开源中国 / 活动日历 | ✅ | JSON 接口 |
| 活动行 | ⚠️ | 城市参数正确（中文名），但**列表由前端 JS 渲染**，HTML 里没有条目。要接需逆向列表 XHR |
| 机核 / CSDN 会议 / CSDN 转载号 | ❌ | 无活动频道 / 接口内容已停更（全部 ended）/ 转载号被广告污染。建议换源 |
| TapTap / 小黑盒 | ⚠️ | 反爬已完全逆向后跑通（`scripts/taptap_events.py`、`scripts/xiaoheihe_search.py`），但**内容是线上活动/论坛帖**，不是线下展会，故保持 off |
| 第一展会网 | ⚠️ | 与今日会展同模板同内容（同一家），去重后保持 off |
| 小红书 / 微博超话 | ❌ | 登录墙 + 签名接口，需人工 cookie，成本 > 收益 |

**换网络之后这张表会变**，以那台机器上 `--probe` 的结果为准。

## 日历订阅、RSS 与 MCP 接入

启动 Web 服务（`./target/release/weekend-radar --serve`）后，直接提供以下标准订阅与开放入口：

- **iCalendar 日历订阅（`.ics`）**：`http://127.0.0.1:8000/api/calendar.ics?city=深圳`（支持 `genre` / `district` / `weekend_only=true` 过滤，可直接在 Apple 日历 / Google 日历 / 飞书日历订阅）。
- **RSS 2.0 订阅源**：`http://127.0.0.1:8000/api/feed.xml?city=深圳`
- **零依赖 MCP Server（stdio）**：在任意支持 MCP 的 AI 客户端（Claude Desktop / Cursor / Antigravity 等）添加如下配置，即可直接对话查询本地活动库、周末天气与顺路行程：

```json
{
  "mcpServers": {
    "weekend-radar": {
      "command": "/path/to/weekend-radar/target/release/weekend-radar",
      "args": ["--mcp"]
    }
  }
}
```

## 已知边界

- 不做浏览器自动化。服务器上装 Chromium 是新的故障面，而大麦/B 站都有 JSON 接口。
- 不做语义核验。跨源场馆冲突只做机械比对并标注「待核实」，真假仍需人判断。
- 不做历史回填。第一次运行没有基线，`新增与变化` 从第二次起才有意义。
- 13 城预设联动（`[radar] city` 或 `--city`）；Web 头部切换城市仅改变展示口径，
  **库内数据由配置城市采集**，换城市需以该城市执行一次任务才会更新清单。
- 窗口 30 天；C 类博览会不受周末限制（会标注有无周末场）。
