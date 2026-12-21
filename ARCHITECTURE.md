# Weekend Radar（周末活动雷达）架构与需求演进文档

> 面向编码 Agent 与维护者的项目全景说明：涵盖整体拓扑、从 Rust 雷达本体到 LangGraph Agent / Hybrid RAG / GraphRAG / MCP / Plan-and-Execute + ToT 的全部设计决策、目录职责、接口清单、评测基线、工程不变量与后续演进方向。
>
> - 文档基准：`main` 分支（提交 `b3cd1ee`）
> - 快速规则入口：见根目录 [AGENTS.md](./AGENTS.md)

---

## 1. 项目定位与整体架构

**Weekend Radar（周末活动雷达）** 是一个覆盖 13 座城市的线下周末活动发现、差分追踪、多渠道推送与智能问答系统，由三层协同组成：

1. **Rust 核心服务（默认 `:8000`）**：单二进制（Tokio + Axum + Reqwest + Rusqlite），负责多源采集、状态差分（新增/取消/改址/降价）、定时队列、天气查询、Webhook 推送、ICS/RSS 订阅与静态前端托管（`web/dist`）。
2. **Vue 3 前端（`web/`）**：提供活动情报浏览（`IntelView`）、洞察图表（`InsightsView`）、任务与定时中控（`ConsoleView`）、配置面板（`SettingsView`）以及右下角 **Agent 智能问答弹窗**（`AgentChatWidget.vue`）。
3. **Python LangGraph Agent 边车 + 标准 MCP Server（默认 `:8001`）**：基于 FastAPI + LangGraph `StateGraph`，提供工具调用、HITL 人工审批与交互式中断、混合检索 + 重排 + HyDE + 轻量 GraphRAG、记忆与用户画像、关键词触发的推理模式路由与多策略行程打分、评测与治理韧性，并通过 `stdio` 与 `POST /mcp` 对外暴露 MCP 子集服务（见 6.3）。

```mermaid
flowchart LR
    U["浏览器 / Vue 3 SPA (web/dist)"] -->|"REST / SSE"| R["Rust Axum 服务 (:8000)"]
    U -->|"SSE / REST / Interrupt Resume"| A["Python FastAPI + LangGraph Agent (:8001)"]
    M["外部 MCP 客户端 (Cursor / Claude / Antigravity)"] -->|"JSON-RPC 2.0 (POST /mcp 或 stdio)"| MCP["weekend-radar-mcp (agent_service/mcp_server.py)"]
    MCP --> A

    A -->|"工具 HTTP 调用 (/api/*)"| R
    R --> DB1["SQLite 主库 + data/schedules.json"]
    R --> W["Webhook 推送 (飞书/企微/钉钉/Bark/TG 等)"]

    A --> DB2["SQLite 存储群 (Checkpointer / Memory / Profile / Idempotency / Traces)"]
    A --> DB3["SQLite 检索与图谱 (FTS5 + sqlite-vec + graph_nodes / graph_edges)"]

    R --> LLM["外部 LLM 网关 (9 家服务商 + Ollama)"]
    A --> LLM
    A --> EMB["Embedding / Rerank 网关 (缺省自动降级本地)"]
```

---

## 2. 需求演进与关键设计决策

按时间线与真实提交记录归纳项目的 5 个演进阶段及核心权衡：

### Phase 1：Rust 雷达本体（数据准确性与运维稳定性）
- **H/J 双轨采集策略**：JSON 接口（如 B 站会员购）由代码确定性映射，票价与日期等精确字段**绝不让 LLM 转述**；HTML 站点交给 LLM 抽取，避免维护 18 套易碎选择器。部分高频站点已补齐确定性 HTML 解析器并启用 LLM 超时快速失败（`a3522cd`、`a59ee0c`）。
- **防抖差分（`confirm_runs = 2`）**：连续两轮成立才确认变更，抵消 LLM 对同一活动票价写法波动导致的误报。
- **「无变化」与「源失败告警」严格分离**：全部源成功且无变化不打扰；任一源失败必推健康告警，且失败期间不把活动误标为取消（仅 `stable_sources` 全部成功时才记 `gone`）。
- **多城并发与推送解耦**：有界并发采集（Host 限流 + LLM 信号量 + SQLite WAL 锁），采集城市与推送城市彻底解耦（`1c63d28`、`931b60d`、`ec9ad7a`）。
- **品类偏好联动（`disabled_genres`）**：屏蔽品类同时影响推送判定、源告警、ICS 与 RSS 输出（`ab16b4e`）。
- **分享卡片导出**：Apple 液态玻璃风格分享卡片 + 同源封面代理（`14c2b57`、`ba1e336`）。

### Phase 2A：LangGraph Agent 执行闭环（`db87980`）
- 在界面右下角新增 `AgentChatWidget.vue` 问答弹窗。
- 由早期 LangChain 原型重构为 **LangGraph `StateGraph`**，实现 ReAct、Function Calling、Prompt Engineering、Pydantic 结构化输出（`AgentStructuredAnswer`）。
- 引入策略拦截护栏（`guardrails.py`）与写操作 **HITL 人工审批中断/恢复**（基于 SQLite Checkpointer），保护采集与推送等副作用动作。

### Phase 2B：成本/延迟优化、上下文工程、记忆与交互式中断（`1a95831`、`b0ce481`、`4018a85`）
- **Prefix KV Cache 优化**：`messages[0]` 严格固定为 100% 静态的 `REACT_STATIC_SYSTEM_PROMPT`；所有动态内容仅注入 `HumanMessage`，最大化网关前缀缓存命中率。
- **延迟与并发控制**：SSE 流式输出、只读工具并发与结果缓存（`ReadOnlyToolCache`）、`max_steps` / `max_wall_time` / `TokenBudget` 防死循环收敛。
- **大上下文配置**：默认 `context_max_tokens = 262144`（256k）、`token_budget = 524288`（512k），历史摘要预算上限 `65536`。
- **轻量记忆与画像**：默认零额外容器依赖的 `SqliteMemoryBackend`（同时预留 `HindsightMemoryBackend` 适配器接口，见 `agent_service/memory.py`）+ `UserProfileStore` 个性化偏好存储。
- **交互式定位与主动澄清**：支持浏览器 Geolocation + IP 回退（顶栏与 Agent 双向同步）；需求模糊时通过 `ask_user_clarification` 中断并弹出选项/自定义输入框。

### Phase 2C：评测体系（`1a95831`、`b561a82`）
- 建立离线评测与回归基线：32 条 Agent Eval + 10 条 Bad Case + 20 条检索消融数据集，配合 Heuristic / LLM-as-a-Judge 与性能基准脚本。

### Phase 3：Hybrid RAG、Rerank、弱召回 HyDE 与轻量 GraphRAG（`1a95831`、`c08cfa1`、`8ebb03f`、`a518637`）
- **混合检索与重排**：SQLite FTS5（BM25）+ `sqlite-vec` 向量检索 + RRF 融合（`rrf_merge_results`）+ Cross-Encoder / 启发式多因子重排。
- **独立向量/重排模型配置**：在配置与 Web `SettingsView.vue` 新增独立 `[embedding]` 区块，Embedding 与 Rerank 同行并排配置并支持拉取网关模型列表。
- **Agentic RAG + 按需 HyDE**：`grade_retrieval` 评估召回质量（`sufficient` / `weak` / `empty`），仅在 `weak` / `empty` 时触发 `hyde.py` 生成理想活动描述做二次召回，日常精准查询 **0 额外延迟**。
- **轻量 SQLite GraphRAG（`graph_rag.py`）**：与 `EventIndexStore` 增量同步，仅用 `graph_nodes` 与 `graph_edges` 两张表存储 5 类节点和 5 类边，支撑 1~2 跳顺路/同场馆/同标签扩展与区县+品类商圈摘要。

### Phase 4：模块化重构、UI 精简与治理韧性（`780bd74`、`6a7ba02`~`0890015`、`b561a82`）
- **目录模块化**：拆分原单文件 `graph.py` 为 `agent_service/graph/`，工具聚合至 `agent_service/tools/`，运行时与治理聚合至 `agent_service/runtime/`。
- **前端精简与持久化**：任务中控合并「手动运行」与「定时任务」为单卡（共享城市与推送范围，字段与按钮同行，删除冗余探测/结果/说明文案）；首页筛选栏紧凑等宽、自定义下拉箭头保证文案完整显示；页脚移除冗余技术栈标签；Agent 聊天记录通过 `localStorage` 跨刷新持久化（`46b77fd`）。
- **治理与 Agent Harness**：Token Bucket 限流与 3 态熔断器（`resilience.py`）、3 级 RBAC（`rbac.py`）、4 项离线代理指标门禁（`offline_proxy_metrics.py`，零 LLM，**不是 RAGAS**；真实 RAGAS 见 `ragas_official.py`）、基于真实 Trace 的快照回放与坏例导出（`replay.py`）、4 门禁 GitHub Actions CI（`agent-ci.yml`）。

### Phase 5：MCP Server 子集、交互式计划确认、关键词推理路由与多策略行程打分（`b3cd1ee`）
- **标准 MCP Server（`agent_service/mcp_server.py`）**：零依赖 JSON-RPC 2.0 实现（协议版本 `2025-03-26`），同时支持 `stdio` 与 `POST /mcp` Streamable HTTP，供 Cursor / Claude / Antigravity 直接查询雷达数据。
- **推理模式路由与思考链解析（`runtime/reasoning.py`）**：零 LLM 关键词路由器按命中线索切换 `direct` / `cot` / `tot`，并生成模板化执行计划（**不是模型规划**）；支持 `<think>...</think>` 与 `reasoning_content` 双协议流式解析。
- **多策略行程打分（`runtime/tot_planner.py` + `plan_tot_itinerary`）**：3 条内置策略 + 可选模型提议的策略，各自贪心选活动后按天气/预算/同区/GraphRAG `NEARBY` 统一打分排序，输出最优与备选对比。**不是 Beam Search**：没有束宽、没有部分状态回溯，`explored_nodes` 是候选计数而非搜索节点数。前端 `AgentChatWidget.vue` 展示可折叠「思考过程/执行计划」与路线对比卡片。

### Phase 6：Multi-Agent、动态 Skills、安全 Sandbox、A2A 协议与交互式 Plan 模式
- **动态 Skill 加载器（`skills/` + `agent_service/skills/`）**：支持 `SKILL.md` Frontmatter + Markdown SOP 热加载、启停、`/skill-name` 显式调用与渐进式披露（SOP 正文仅注入 `HumanMessage`，保护 Prefix KV Cache）。内置 4 个专题技能：`rainy-day-guide`、`family-kids-weekend`、`free-expo-hunter`、`weekend-budget-audit`。
- **专家角色路由（`agent_service/graph/multi_agent.py`）**：`supervisor` 节点按关键词表零 LLM 分派给 `discovery` / `planner` / `ops` 三个**角色**，按角色隔离绑定工具子集并注入对应 directive。`handoff_to_agent` 只切换 `active_agent` 与 directive（单轮最多 2 次防乒乓），**不换模型、不换上下文**——是单模型多角色，不是多智能体。
- **交互式 Plan 模式（`plan_review` 节点 + 前端 Plan 开关/确认卡）**：`plan_mode=true` 时先在只读阶段生成结构化 `PlanApprovalPayload` 并暂停，支持 `approve_plan`（批准执行）、`revise_plan`（附修改意见重拟）与 `cancel_plan`（取消退出）。
- **安全 Python 沙箱（`agent_service/runtime/sandbox.py` + `run_python_analysis`）**：AST 静态白名单校验（禁 `os/subprocess/open/eval/__*__`）+ 隔离子进程（`-I` + `RLIMIT_CPU/FSIZE/NOFILE` + 超时强杀），用于精准统计、占比、均价与预算组合计算。
- **标准 A2A 协议（`agent_service/a2a/`）**：提供 `GET /.well-known/agent.json` Agent Card 发现、SQLite `A2ATaskStore`、`POST /a2a` JSON-RPC 2.0（`message/send`、`message/stream`、`tasks/get`、`tasks/list`、`tasks/cancel`）以及 `A2AClient` 异步客户端；Agent 内部中断原生映射为 A2A `input-required` 状态。

---

## 3. 代码目录与模块职责

```text
weekend-radar/
├── src/                         # Rust 主服务（采集、差分、调度、推送、API）
│   ├── main.rs / lib.rs         # CLI 入口（--plan/--run/--probe/--serve/--mcp/--self-test）
│   ├── pipeline.rs              # 采集-抽取-差分-推送主流程（尊重 disabled_genres）
│   ├── selftest.rs              # 离线自测
│   ├── mcp.rs                   # Rust 侧零依赖 stdio MCP Server
│   ├── core/                    # 配置、品类、地理、LLM、模型、规划、推送、渲染、SQLite、时间、天气
│   ├── sources/                 # H/J 采集源注册表、确定性 HTML/JSON 解析器与 fake 源
│   ├── server/                  # Axum 路由、认证、config_io、日志、scheduler、state
│   │   └── routes/              # config / events / feeds / llm / push / radar
│   └── tools/probe.rs           # 源连通性与 LLM 协议探测
│
├── agent_service/               # Python LangGraph Agent + MCP 边车
│   ├── server.py                # FastAPI HTTP/SSE/MCP 入口 (:8001)
│   ├── mcp_server.py            # 标准 JSON-RPC 2.0 MCP Server (stdio + POST /mcp)
│   ├── config.py                # 配置加载（config.ini + config.local.ini + 环境变量）
│   ├── prompts.py               # 100% 静态 REACT_STATIC_SYSTEM_PROMPT（KV Cache 友好）
│   ├── schemas.py               # Pydantic 结构化输出与 API Schema
│   ├── memory.py                # MemoryBackend Protocol + Sqlite / Hindsight 实现
│   ├── location.py              # 13 城预设城区、坐标反解与 IP 定位回退
│   ├── graph/                   # LangGraph 状态图编排
│   │   ├── state.py             # AgentGraphState 定义
│   │   ├── builder.py           # StateGraph 拓扑构建与条件路由
│   │   ├── nodes.py             # 6 个核心节点实现
│   │   ├── interrupts.py        # 写操作审批与定位/澄清交互式中断
│   │   ├── synthesis.py         # 结构化输出合成与降级
│   │   └── runner.py            # 执行驱动、SSE 事件流与恢复入口
│   ├── tools/                   # 工具层
│   │   ├── registry.py          # 10 个 LangChain @tool 注册与 HTTP 调用封装
│   │   ├── cache.py             # ReadOnlyToolCache 只读结果缓存
│   │   └── errors.py            # 工具异常标准化与重试判定
│   ├── runtime/                 # 运行时控制、推理与安全治理
│   │   ├── context_manager.py   # Token 估算、历史裁剪与摘要预算
│   │   ├── loop_controls.py     # TokenBudget、步数/时间与防死循环控制
│   │   ├── guardrails.py        # Prompt Injection 拦截、策略拦截、密钥/幻觉校验
│   │   ├── idempotency.py       # 写操作幂等存储
│   │   ├── tracing.py           # RunTracer 链路追踪存储
│   │   ├── resilience.py        # TokenBucketRateLimiter + 3 态 CircuitBreaker
│   │   ├── rbac.py              # 3 级 RBAC (viewer / operator / admin)
│   │   ├── reasoning.py         # 关键词推理模式路由器 + 双协议思考链流式解析
│   │   └── tot_planner.py       # 天气感知多策略行程打分规划器（非 Beam Search）
│   ├── retrieval/               # 检索与图谱层
│   │   ├── embeddings.py        # OpenAI 兼容 Embedding 提供商 + 本地哈希降级
│   │   ├── vector_store.py      # EventIndexStore（SQLite FTS5 + sqlite-vec）
│   │   ├── hybrid.py            # HybridRetriever 与 rrf_merge_results
│   │   ├── reranker.py          # Cross-Encoder 与启发式多因子重排
│   │   ├── hyde.py              # 弱召回/空召回按需 HyDE 生成器
│   │   ├── graph_rag.py         # EventGraphStore（2 表轻量 SQLite 图谱）
│   │   ├── agentic_rag.py       # grade_retrieval 分级与 AgenticRAGPipeline
│   │   └── personalization.py   # UserProfileStore 用户画像与个性化加权
│   ├── eval/                    # 评测与 Agent Harness
│   │   ├── run_eval.py          # Agent Eval + Bad Case 回归入口
│   │   ├── retrieval_eval.py    # 7 组检索消融实验
│   │   ├── offline_proxy_metrics.py  # 4 项离线代理指标（非 RAGAS）
│   │   ├── ragas_official.py    # 官方 ragas 库指标（需真实模型）
│   │   ├── judge.py             # Heuristic / LLM-as-a-Judge 评分器
│   │   ├── benchmark.py         # 延迟与 Token 基准测试
│   │   ├── replay.py            # Trace 快照回放与坏例导出
│   │   └── datasets/            # agent_eval.jsonl / bad_cases.jsonl / retrieval_eval.jsonl
│   └── tests/                   # 13 个单元测试模块（161 条用例）
│
├── web/src/                     # Vue 3 SPA
│   ├── App.vue                  # 顶栏布局与精简页脚
│   ├── api/                     # client.ts (Rust API) / agent.ts (Agent API)
│   ├── views/                   # IntelView / InsightsView / ConsoleView / SettingsView
│   ├── components/              # AgentChatWidget.vue 等 9 个业务组件
│   └── utils/shareCard.ts       # 液态玻璃分享卡片导出
│
└── .github/workflows/           # build-release.yml / docker-smoke.yml / agent-ci.yml
```

---

## 4. Agent 核心架构详解

### 4.1 LangGraph `StateGraph` 拓扑（`agent_service/graph/builder.py`）

```mermaid
flowchart TD
    S(["START"]) --> IG["input_guard (注入拦截 / 记忆与画像预取 / 路由复杂度)"]
    IG -->|"blocked = true"| E(["END"])
    IG -->|"blocked = false"| SUP["supervisor (动态 Skills 匹配 / 路由至 discovery / planner / ops)"]
    SUP -->|"plan_mode 且未批准"| PR["plan_review (计划确认卡中断 / 修订 / 批准 / 取消)"]
    SUP -->|"直接执行"| AG["agent (专家工具子集绑定 / ReAct 推理 / 思考链解析)"]
    PR -->|"approve_plan"| AG
    PR -->|"revise_plan"| SUP
    PR -->|"cancel_plan"| FIN["finalize (结构化输出合成 / 记忆写回 / Trace 落盘)"]
    AG -->|"pending_tool_calls 且无 stop_reason"| PG["policy_gate (RBAC / Plan 只读锁 / 护栏 / 写操作判定)"]
    AG -->|"无待执行工具或触发 stop_reason"| FIN
    PG -->|"ready_batch (安全只读/沙箱/交接)"| ET["execute_tool (并发执行 / Handoff 拦截 / 缓存 / 幂等)"]
    PG -->|"policy_action = require_approval"| HA["human_approval (HITL 中断与审批)"]
    PG -->|"拦截或继续路由"| FIN
    HA -->|"execute"| ET
    HA -->|"reject / skip"| AG
    ET -->|"预算与步数未耗尽"| AG
    ET -->|"存在剩余 pending_tool_calls"| PG
    ET -->|"预算/超时/stop_reason"| FIN
    FIN --> E
```

关键条件路由函数：`route_after_input`、`route_after_supervisor`、`route_after_plan_review`、`route_after_agent`、`route_after_policy`、`route_after_approval`、`route_after_tool`。

### 4.2 已注册工具清单（12 个，`agent_service/tools/registry.py`）

| 工具名 | 类别 / 权限 | 说明 |
| --- | --- | --- |
| `search_events` | 只读 / `viewer` | 调用 `GET /api/events`，按关键词/城区/品类/免费等结构化筛选 |
| `get_city_overview` | 只读 / `viewer` | 调用 `GET /api/events/grouped`，获取城市活动聚合概览 |
| `get_weekend_weather` | 只读 / `viewer` | 调用 `GET /api/weather`，查询周末天气与室内外建议 |
| `plan_weekend_combo` | 只读 / `viewer` | 调用 `POST /api/plan/combo`，生成基础周末组合 |
| `semantic_search_events` | 只读 / `viewer` | Hybrid RAG（向量 + BM25 + RRF + 重排 + 按需 HyDE + GraphRAG） |
| `plan_tot_itinerary` | 只读 / `viewer` | 结合天气与 GraphRAG 顺路边对多条策略行程打分排序，输出最优与备选 |
| `run_python_analysis` | 沙箱只读 / `viewer` | 隔离 Python 子进程（AST 白名单 + 资源限额），精算活动统计/均价/预算组合 |
| `handoff_to_agent` | 编排只读 / `viewer` | 在 `discovery` / `planner` / `ops` 间显式交接子任务（单轮上限 2 次） |
| `request_user_location` | 交互中断 / `viewer` | 触发前端定位权限申请并等待坐标/城区回传 |
| `ask_user_clarification` | 交互中断 / `viewer` | 需求不明确时触发澄清弹窗（选项 + 自定义输入） |
| `trigger_city_crawl` | 写操作 / `operator`（HITL） | 触发城市采集或试跑，执行前需审批并做幂等校验 |
| `send_weekend_digest` | 写操作 / `operator`（HITL） | 触发周末精选推送，执行前需审批并做幂等校验 |

### 4.3 上下文工程与 Prefix KV Cache 不变量
- **静态前缀原则**：`messages[0]` 必须为 100% 静态的 `REACT_STATIC_SYSTEM_PROMPT`（定义于 `agent_service/prompts.py`）。
- **动态上下文隔离**：`user_location`、`memories_text`、`profile_summary`、`history_summary`、`reasoning_plan_text` 等所有动态信息**仅允许注入 `HumanMessage`**，严禁拼入 `SystemMessage`。
- **预算默认值**（`agent_service/config.py`、`agent_service/graph/nodes.py`）：
  - `context_max_tokens = 262144`（256k）
  - `token_budget = 524288`（512k）
  - `history_budget = max(600, min(65536, int(ctx_limit * 0.28)))`（上限 65,536）
  - `max_wall_time = 90.0` 秒

### 4.4 记忆、HITL、幂等与追踪
- **记忆管理（`agent_service/memory.py`）**：定义 `MemoryBackend` 协议，默认启用本地 `SqliteMemoryBackend`（零外部依赖）；内置 `HindsightMemoryBackend` 适配器接口支持未来切换外部记忆服务。
- **用户画像（`agent_service/retrieval/personalization.py`）**：`UserProfileStore` 维护城市/区域/品类/预算等偏好，用于召回个性化加权。
- **幂等与链路追踪（`agent_service/runtime/`）**：`IdempotencyStore` 防止重复写操作；`RunTracer` 持久化每次运行的步骤耗时、工具调用与 Token 消耗。

### 4.5 推理模式路由与双协议解析
- `classify_reasoning_mode`（`agent_service/runtime/reasoning.py`）为**零 LLM 确定性路由器**：
  - 含规划动词 + 多时段/顺路/对比线索 → `tot`（引导调用 `plan_tot_itinerary` 并生成 4 步执行计划）
  - 命中 ≥2 项约束（天气/预算/区域/品类/人群/筛选/定位）→ `cot`（生成 3 步推理引导）
  - 其余短查询 → `direct`（零额外开销）
- `strip_think_tags` 与流式解析器同时兼容 `<think>...</think>` 标签与 DeepSeek/OpenAI 风格的 `reasoning_content` 字段，将思考过程与正文分离推流到前端可折叠面板。
- `tot_planner.py` 在候选活动池上结合天气（不利天气优先室内）、预算、同区/GraphRAG `NEARBY` 顺路边，对每条策略各做一次确定性选择与打分，输出最优方案与备选路线对比（无树搜索）。

### 4.6 安全护栏、RBAC 与韧性保护
- **Guardrails（`runtime/guardrails.py`）**：输入侧 Prompt Injection 拦截与策略拦截；输出侧事实落地校验与密钥脱敏。
- **3 级 RBAC（`runtime/rbac.py`）**：
  - `viewer`：只读查询、检索、规划与交互中断工具
  - `operator`：在 `viewer` 基础上增加写工具（`trigger_city_crawl`、`send_weekend_digest`）、`retrieval:sync`、`traces:read`
  - `admin`：全量权限（含 `embedding:write`、`embedding:secret`、跨用户读 Trace 的 `traces:all`）；按用户隔离的记忆/画像访问由 `check_user_scope` 判定，不走权限字符串
  - **向后兼容规则**：未配置 `AGENT_RBAC_TOKENS` 且无 `X-Agent-Role` 请求头时，`resolve_request_role` 默认返回 `admin`（保持单人本地/私网免鉴权体验）；配置 `AGENT_RBAC_TOKENS` 后切换为严格令牌映射模式。
- **限流与熔断（`runtime/resilience.py`）**：线程安全的按 Key `TokenBucketRateLimiter`（限流返回 `429`）以及 3 态 `CircuitBreaker`（`closed` → `open` → `half_open`），保护 LLM / Embedding / Rerank / Radar 等外部依赖并在故障时平滑降级。

---

## 5. 检索与 RAG 全链路

```mermaid
flowchart LR
    Q["用户查询"] --> FTS["SQLite FTS5 (BM25 关键词召回)"]
    Q --> VEC["sqlite-vec (Dense 向量召回)"]
    FTS --> RRF["RRF 融合 (rrf_merge_results)"]
    VEC --> RRF
    RRF --> RR["Reranker (Cross-Encoder / 启发式多因子重排)"]
    RR --> GR["grade_retrieval 质量分级"]
    GR -->|"sufficient (日常精准查询)"| OUT["输出 Top-K 活动"]
    GR -->|"weak / empty"| HYDE["HyDE 生成理想活动描述 -> 二次召回"]
    HYDE --> GR2["GraphRAG 1-2 跳扩展 (graph_rag.py)"]
    OUT -.->|"按需附带商圈摘要"| GR2
    GR2 --> OUT2["增强结果 + 顺路关联 + 商圈摘要"]
```

- **索引与同步**：`EventIndexStore`（`retrieval/vector_store.py`）维护 SQLite FTS5 + `sqlite-vec` 混合索引，并挂载 `EventGraphStore` 增量同步图谱。同步在启动、手动 `POST /api/agent/retrieval/sync` 与 Embedding 配置变更时进行；语义检索 / ToT 工具每次调用前经 `ensure_fresh()` 比对 `radar.sqlite`（含 WAL）的修改时间，源库有变化就增量重同步，因此 Rust 采集完成后无需重启。同步时城区取自 Radar API（Rust 在读取时由场馆 / 备注 / 名称推导），而不是常为空的原始列。
- **轻量 GraphRAG Schema（`retrieval/graph_rag.py`）**：
  - 仅 2 张 SQLite 表：`graph_nodes`、`graph_edges`。
  - 5 类节点：`Event`、`Venue`、`District`、`Category`、`Tag`。
  - 5 类边：`AT_VENUE`、`IN_DISTRICT`、`HAS_CATEGORY`、`HAS_TAG`、`NEARBY`（同日重叠/同区或同场馆邻近）。
  - 建图 **0 Token 成本**，支持局部多跳扩展与按「区县 + 品类」聚合的商圈全局概览。
- **自动降级**：远端 Rerank 未配置或熔断器开启时，回退到启发式多因子重排（`reranker.py`）。远端 Embedding 未配置时使用本地哈希向量（`embeddings.py`）；已配置但调用失败或熔断时抛出 `EmbeddingUnavailableError`——检索退化为仅 BM25 通道、索引同步中止且不落盘，**不会**用同维度的哈希向量顶替（两者向量空间不兼容，混入会持久污染索引）。

---

## 6. 接口与协议清单

### 6.1 Rust 主服务 API（默认 `:8000`，`src/server/mod.rs`）
- **健康与认证**：`GET /api/health`、`GET /api/auth/status`
- **配置与模型/渠道**：`GET /api/presets`、`GET /api/price-tiers`、`GET|PUT /api/genres`、`GET|PUT /api/config`、`GET /api/config/secret`、`POST /api/llm/models`、`GET /api/push/channels`、`POST /api/push/test`
- **活动、天气与报告**：`GET /api/events`、`POST /api/events/import`、`POST /api/events/enrich`、`GET /api/events/grouped`、`GET /api/events/stats`、`GET /api/weather`、`GET /api/sources/health`、`GET /api/runs`、`GET /api/reports`、`POST /api/reports/batch-delete`、`GET /api/reports/:name`
- **订阅与规划**：`GET /api/calendar.ics`、`GET /api/events/:event_id/calendar.ics`、`GET /api/events/:event_id/cover`、`GET /api/feed.xml`、`POST /api/plan/combo`
- **任务中控与定时**：`GET /api/radar/status`、`GET|PUT /api/radar/schedules`、`DELETE /api/radar/schedules/:sid`、`GET /api/radar/logs/stream`、`POST /api/radar/logs/clear`、`POST /api/radar/run`、`POST /api/radar/digest`、`POST /api/radar/stop`、`POST /api/radar/plan`、`POST /api/radar/probe`、`POST /api/radar/self-test`

### 6.2 Python Agent API（默认 `:8001`，`agent_service/server.py`）
- **状态与图结构**：`GET /api/agent/health`、`GET /api/agent/graph`、`GET /api/agent/runs/{run_id}`
- **对话与中断恢复**：`POST /api/agent/chat`（SSE）、`POST /api/agent/chat/sync`、`POST /api/agent/resume`（SSE）、`POST /api/agent/resume/sync`
- **记忆与用户画像**：`GET /api/agent/memory`、`DELETE /api/agent/memory/{memory_id}`、`GET /api/agent/profile`、`DELETE /api/agent/profile`
- **检索与图谱**：`POST /api/agent/retrieval/sync`、`GET /api/agent/retrieval/graph/summary`、`POST /api/agent/retrieval/search`
- **Embedding / Rerank 配置**：`GET|PUT /api/agent/embedding/config`、`GET /api/agent/embedding/secret`、`POST /api/agent/embedding/models`
- **定位服务**：`GET /api/agent/location/districts`、`POST /api/agent/location/resolve`、`GET /api/agent/location/ip`
- **追踪、Skills、MCP 与 A2A**：`GET /api/agent/traces`、`GET /api/agent/traces/{trace_id}`、`GET /api/agent/skills`、`POST /api/agent/skills/reload`、`PUT /api/agent/skills/{skill_name}`、`GET /api/agent/mcp/info`、`POST /mcp`、`GET /.well-known/agent.json`、`GET /api/agent/a2a/info`、`POST /a2a`

### 6.3 标准 MCP Server（`weekend-radar-mcp v1.0.0`，`agent_service/mcp_server.py`）
传输模式：`stdio` 独立进程 或 FastAPI 挂载的 `POST /mcp`（Streamable HTTP JSON-RPC 2.0，协议版本 `2025-03-26`）。
- **Tools（5）**：`semantic_search_events`、`search_events`、`get_weekend_weather`、`plan_tot_itinerary`、`get_city_graph_summary`
- **Resources（2 + 1 模板）**：`radar://cities`（支持城市与城区预设）、`radar://graph/北京`（北京活动图谱概览）、`radar://graph/{city}`（动态模板）
- **Prompts（1）**：`weekend_itinerary_planner`（参数：`city` 必填，`days`、`preferences` 可选）

> 注：Rust 主服务另提供一个独立零依赖 `--mcp` 模式（`src/mcp.rs`），用于无 Python 运行时的轻量 MCP 接入。

---

## 7. 评测体系与 CI 门禁

GitHub Actions 工作流 [.github/workflows/agent-ci.yml](./.github/workflows/agent-ci.yml) 在 `agent_service/**` 变更时自动执行 **4 道回归门禁**：

| 门禁 | 命令 | 最新验证基线（`b3cd1ee`） |
| --- | --- | --- |
| 1. 单元测试 | `python3 -m unittest discover -s agent_service/tests -v` | 161 条；其中 4 条 `test_ragas_official` 依赖官方 ragas 库（`requirements.txt` 已含 `ragas>=0.4.0`），未安装时 ERROR |
| 2. Agent 离线评测 & Bad Case | `python3 -m agent_service.eval.run_eval --suite all --mode offline --markdown --min-pass-rate 0.95` | **42 / 42 (100.0%, Judge 5.00/5.0)** |
| 3. 7 组检索消融实验 | `python3 -m agent_service.eval.retrieval_eval --min-recall5 0.90 --min-ndcg5 0.93` | `hybrid_rerank`: R@5 `0.912`, MRR `1.000`, NDCG@5 `0.957`<br>`hybrid_rerank + hyde + graph_rag`: R@5 **`0.950`** (+0.038), MRR `1.000`, NDCG@5 **`0.971`** (+0.014) |
| 4. 离线代理指标门禁（非 RAGAS） | `python3 -m agent_service.eval.offline_proxy_metrics --mode offline --min-faithfulness 0.85 --min-context-precision 0.85` | Context Precision `0.879`、Context Recall `0.983`、Faithfulness `0.947`、Answer Relevancy `0.647`、Overall `0.864` |

另提供 Trace 回放与坏例导出工具：`python3 -m agent_service.eval.replay`（支持将线上/本地异常 Trace 一键转为 `bad_cases.jsonl` 回归用例）。

---

## 8. 配置安全、开发与运维规范

### 8.1 配置分层与安全边界
- **`config.ini`**：入库模板文件，仅保留占位符与默认非敏感参数。
- **`config.local.ini`**：已在 `.gitignore` 中忽略，所有真实 API Key、Webhook 密钥、私有网关地址均写入此文件。
- **环境变量覆盖**：`RADAR_LLM_PROVIDER`、`RADAR_LLM_BASE_URL`、`RADAR_LLM_KEY`、`RADAR_WRITE_TOKEN`、`RADAR_CORS_ORIGINS`、`RADAR_CONFIG_DIR`、`AGENT_RBAC_TOKENS` 等。
- **暴露保护**：Rust `--serve` 默认仅绑 `127.0.0.1:8000`；对外暴露须配合 `RADAR_WRITE_TOKEN`（写接口校验 `X-Radar-token`）。密钥类字段在 `GET /api/config` 与 `GET /api/agent/embedding/config` 中统一掩码为 `***`，读取明文走受权限保护的 `secret` 端点。
- **提交规范**：严禁将 API Key、个人内网/Tailscale IP 或本地偏好覆盖文件提交到仓库。

### 8.2 常用本地验证命令
```bash
# Python Agent 单元测试
python3 -m unittest discover -s agent_service/tests -v

# 前端构建
cd web && npm run build

# Rust 离线自测（需本地已配置 rustup default stable）
cargo run -- --self-test
```

### 8.3 服务器部署注意事项（通用清单）
1. macOS 打包务必使用 `COPYFILE_DISABLE=1 tar`，解压后清理 `._*` 残留文件并修正文件属主。
2. 部署代码时**严禁覆盖**远端 `config.ini`、`config.local.ini`、`data/*` 与正在运行的 Rust 二进制文件。
3. 重启 Python Agent 边车后，由于 FastAPI 与 `sqlite-vec` 初始化需要时间，建议等待约 **4 秒** 再请求 `GET /api/agent/health`。
4. 若 Rust 源码有变更（如 `ab16b4e`），需通过 GitHub Actions Release 构建目标平台二进制或先配置 Rust 工具链后再更新远端二进制。

---

## 9. 能力成熟度盘点与后续演进方向

### 9.1 Agent 工程能力矩阵

按「实现深度」而非「是否有同名代码」分级。命名存在但实现深度不足的项单列，避免把
"写了模块"误读成"具备能力"。

| 状态 | 覆盖项 |
| --- | --- |
| ✅ 实现完整、可验证 | Function Calling / Tool Use、ReAct、Agent Loop、Prompt Engineering、结构化输出（含多级降级）、成本与延迟优化（SSE/预算/KV Cache/只读并发与缓存）、Memory、Context Engineering、State / Checkpointer、Workflow / DAG、Skill 动态加载与渐进式披露、Sandbox 代码执行（AST + 干净模块 + 审计钩子三层）、Hybrid Search / Rerank / RRF、Agentic RAG + GraphRAG + HyDE、Bad Case 回归与规则评测、Agent Harness（CI 门禁 + Trace Replay）、Agent Runtime、HITL 人机协同、Observability / Tracing、Guardrails / RBAC / 输出接地、Retry / Fallback / 限流熔断 |
| 🟡 有实现但深度不足 | **专家角色路由**（单模型 + 3 套 directive + 工具子集，`handoff` 不换模型不换上下文，不是多智能体）、**多策略行程打分**（3 条固定策略贪心选活动后统一打分，无束宽无回溯，不是 Beam Search / ToT）、**交互式计划确认**（计划由关键词模板生成，非模型规划）、**推理模式路由**（零 LLM 关键词计数，非自适应 CoT）、**离线代理指标**（零 LLM 近似，非 RAGAS；官方 RAGAS 需真实模型、不在 CI）、**注入检测**（正则首轮过滤，可被改写绕过；已覆盖工具返回内容）、**MCP / A2A**（协议子集，见 6.3 与 Phase 6） |
| ⬜ 未实现 | RAG 文档解析与切分（结构化活动库全链路已完成；非结构化 PDF / Markdown 长文档按需补充）、`tasks/resubscribe` / push notification / 逐级流式进度、真实模型的质量评分基线（`--judge llm` 已可用但尚未纳入 CI） |

### 9.2 优先级路线图

1. **P0 — 数据质量治理（最高收益）**
   - 回填活动库中缺失的 `district` 字段（线上采样显示部分城市超半数活动落入「未知城区」）。
   - 在检索索引与 GraphRAG 摘要中将底层 `A`/`B` 等原始品类枚举映射为可读中文品类，显著提升商圈摘要与筛选质量。
2. **P1 — 前端产品化透出**
   - 新增「记忆 / 用户画像」查看与编辑界面（对接 `/api/agent/memory`、`/api/agent/profile`）。
   - 在 `ConsoleView.vue` 新增 Agent Trace 瀑布流与熔断器健康状态面板。
   - 在 Agent 推荐卡片上增加「一键加入行程 / 地图导航」。
3. **P2 — 运维与发布完善**
   - 配置 HTTPS 反向代理，统一单端口入口（将 `/api/agent/*` 反代至 `:8001`）并托管 `systemd` 自动重启。
   - 编译并部署包含 `disabled_genres` 过滤修复的 Rust 最新二进制（`ab16b4e`）。
4. **P3 — 按需扩展的 Agent 能力**
   - 轻量 Skill 目录与动态加载器（`agent_service/skills/`）。
   - 轻量 Supervisor / 多智能体路由（检索员 / 行程规划师 / 运维助手）。
   - 仅在引入长篇游记/攻略 PDF 时补充非结构化文档 Parsing & Chunking 管道。
