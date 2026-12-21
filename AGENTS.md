# AGENTS.md — Coding Agent Guide

> 全量架构、需求演进、接口清单与路线图请先阅读 [ARCHITECTURE.md](./ARCHITECTURE.md)。本文档仅保留修改代码时必须遵守的硬约束与高频命令。

## 1. 三层架构速览
- **`src/`（Rust, 默认 `:8000`）**：多源活动采集、状态差分、定时任务、Webhook 推送、ICS/RSS、静态前端托管。
- **`agent_service/`（Python FastAPI + LangGraph, 默认 `:8001`）**：
  - `graph/`：`StateGraph`（`input_guard -> supervisor -> (plan_review) -> agent <-> policy_gate -> (human_approval) -> execute_tool -> finalize`），含 `multi_agent.py`（`discovery` / `planner` / `ops` 路由与工具子集隔离）
  - `skills/` + 根目录 `skills/`：`SKILL.md` 动态加载与渐进式披露（SOP 仅注入 `HumanMessage`）
  - `tools/`：12 个 `@tool`（含 `run_python_analysis` 沙箱精算、`handoff_to_agent` 专家交接、`semantic_search_events`、`plan_tot_itinerary`、2 个 HITL 写工具、2 个交互中断工具）
  - `runtime/`：上下文预算、安全 Python 沙箱（`sandbox.py`）、限流/熔断（`resilience.py`）、3 级 RBAC（`rbac.py`）、自适应 CoT/ToT 路由与思考链解析（`reasoning.py`、`tot_planner.py`）、护栏/幂等/追踪
  - `retrieval/`：FTS5 + `sqlite-vec` + RRF + Rerank + 弱/空召回按需 HyDE + 2 表 SQLite GraphRAG
  - `mcp_server.py` & `a2a/`：零依赖 JSON-RPC 2.0 MCP Server（`stdio` + `POST /mcp`）与标准 A2A 协议（`/.well-known/agent.json` + `POST /a2a` + `A2AClient`）
  - `eval/`：Agent Eval、7 组检索消融、4 指标 RAGAS、Trace Replay
- **`web/`（Vue 3 SPA）**：`IntelView`、`InsightsView`、`ConsoleView`、`SettingsView`、`AgentChatWidget.vue`。

## 2. 硬性工程不变量（修改前必读）
1. **Prefix KV Cache 不变量**：`messages[0]` 必须保持为 100% 静态的 `REACT_STATIC_SYSTEM_PROMPT`（`agent_service/prompts.py`）；`user_location`、`memories_text`、`profile_summary`、`history_summary`、`reasoning_plan_text` 等动态上下文**只能注入 `HumanMessage`**。
2. **秘密与配置隔离**：真实 API Key、Webhook 密钥、私有网关与个人服务器 IP 绝不能写入代码、文档或 `config.ini` 模板，只能存放在被 `.gitignore` 忽略的 `config.local.ini` 或环境变量中；不要擅自暂存/提交/回退用户本地的 `config.ini` 偏好修改。
3. **RBAC 向后兼容**：未设置 `AGENT_RBAC_TOKENS` 且无 `X-Agent-Role` 头时，`agent_service/runtime/rbac.py` 中的 `resolve_request_role` 必须保持默认返回 `admin`。
4. **子目录路径层级**：`agent_service/{graph,tools,runtime,retrieval,eval,skills,a2a}/` 内的模块定位仓库根目录时须使用 `Path(__file__).resolve().parents[2]`，避免误在 `agent_service/data/` 建库。
5. **Rust 采集与差分语义**：保持 H/J 双轨采集（精确字段不交由 LLM 转述）与 `confirm_runs = 2` 防抖差分；「无变化」与「源失败告警」严格分离，源失败期间不得将活动标记为取消。
6. **上下文默认预算**：`context_max_tokens = 262144`、`token_budget = 524288`、历史摘要预算上限 `65536`。
7. **工具结果形状与 Radar 查询契约**：调用 `GET /api/events` 的工具必须经 `agent_service/tools/registry.py` 的 `_events_query_params` 构造参数（Rust `EventsQuery` 只认 `keyword` 与 `true`/`false`）。工具返回活动的结果形状必须能被 `agent_service/runtime/loop_controls.py` 的 `iter_observation_events` 识别；收敛指纹、输出接地、降级拼装只认它，新增结果形状只改这一处。
8. **Embedding 失败不混向量**：远端 Embedding 调用失败或熔断时抛 `EmbeddingUnavailableError`，检索退化为仅 BM25、同步中止不落盘；禁止用本地哈希向量顶替远端向量写入同一索引。

## 3. 常用验证命令
改动后按影响范围运行以下校验（与 `.github/workflows/agent-ci.yml` 对齐）：

```bash
# 1. Agent 单元测试（161 条；4 条 test_ragas_official 需先 pip install -r agent_service/requirements.txt）
python3 -m unittest discover -s agent_service/tests -v

# 2. Agent 离线评测 & Bad Case 门禁
python3 -m agent_service.eval.run_eval --suite all --mode offline --markdown --min-pass-rate 0.95

# 3. 检索消融门禁
python3 -m agent_service.eval.retrieval_eval --min-recall5 0.90 --min-ndcg5 0.93

# 4. RAGAS 4 指标离线门禁
python3 -m agent_service.eval.offline_proxy_metrics --mode offline --min-faithfulness 0.85 --min-context-precision 0.85

# 5. 前端构建（修改 web/ 时）
cd web && npm run build
```

## 4. 部署禁忌
- 部署时严禁覆盖远端 `config.ini`、`config.local.ini`、`data/*` 与 Rust 二进制。
- macOS 打包使用 `COPYFILE_DISABLE=1 tar` 并清理 `._*`。
- 重启 Python Agent 后等待约 4 秒完成 `sqlite-vec` 初始化再做健康检查（`/api/agent/health`）。
