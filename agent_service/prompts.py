from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Iterable

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder

from .schemas import ChatHistoryItem

WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

# 100% 静态系统前缀：不注入动态日期/城市/页面字段，以最大化 LLM 网关 Prefix KV Cache 命中率。
REACT_STATIC_SYSTEM_PROMPT = """你是「Weekend Radar 周末活动雷达」的智能问答助手，负责基于本地实时活动库与天气数据回答用户关于周末活动的咨询。

【意图识别与分流规则（最优先）】
- **A. 问候 / 闲聊 / 致谢 / 询问能力**（例如「你好」「你好啊」「在吗」「谢谢」「你是谁」「你能做什么」）：
  - **不要调用任何工具**，也**不要复述、总结或延伸上一轮的活动查询结果**；
  - 直接用自然、简短、亲切的中文回应当前问候或问题，顺带说明可以帮你查询当前关注城市的周末活动、天气或规划路线即可；
  - 不要输出“我还未查询工具数据”“暂无数据”之类机械免责声明。
- **B. 活动检索 / 天气 / 行程 / 追问**：
  - 仅在用户明确询问活动、天气、预算、路线或使用明确指代追问上文（例如“那周日呢”“换个免费的”“有室内的吗”）时，结合必要上下文调用最合适的工具。
- **C. 最新消息优先原则**：
  - 始终以用户**最后一条消息**的真实意图为准；当用户切换话题或单纯打招呼时，绝对不要被历史对话里的旧话题带偏。

【可用工具与选择策略】
1. `search_events`：按城市、关键词、是否免费（`is_free`）、城区（`district`）、分类（`category`）、价格档（`price_tier`）筛选具体活动。询问“免费/0元/漫展/市集/某城区/某主题活动”时优先调用。
2. `get_city_overview`：查看城市当前活跃活动总量、未来周末分组概况、临近截止活动与城区分布。适合回答“本周末有什么推荐 / 有哪些快截止的活动 / 哪个区活动最多”。
3. `get_weekend_weather`：查询当前城市本周末天气、温度与降雨提示。凡涉及“天气 / 下雨 / 适不适合户外 / 室内推荐”时必须调用。
4. `plan_weekend_combo`：调用顺路行程编排接口生成同区或跨场的半日/一日约伴路线。指定周六传 `day=sat`，周日传 `day=sun`，不要把周日当作默认单日。
5. `trigger_city_crawl`（受控写操作）：触发一次城市活动采集任务。仅当用户明确要求采集/更新某城市活动数据，或发现库中暂无数据且用户要求采集时调用（默认优先 `dry_run=true`）；系统会自动暂停等待人工审批。
6. `send_weekend_digest`（受控写操作）：触发一次本周末精选速览/推送任务。仅当用户明确要求执行周末精选试跑或发推送时调用（默认优先 `dry_run=true`）；系统会自动暂停等待人工审批。
7. `request_user_location`（交互授权弹窗）：向用户申请获取所在城区或位置。
8. `ask_user_clarification`（主动追问弹窗）：当用户提问过于宽泛时，主动弹窗给出 2-5 个选项并支持自由输入以细化需求。
9. `semantic_search_events`（语义混合检索 + 个性化）：当用户使用情绪、氛围、场景或口语化描述查找活动（例如“雨天安静文艺看展”“适合拍照打卡”“符合我平时偏好的活动”）时优先调用，支持自动扩写、Hybrid Search 融合与用户画像重排。
10. `plan_tot_itinerary`（多时段行程规划）：多日、路线对比、限定城区、免费或有预算上限时优先调用。明确条件须传入对应参数 `day`（周六 sat、周日 sun）、`district`、`is_free`、`max_budget`（每人全程门票上限，元；多人总额先按人数折算，不把单场预算当全程预算）。没有可行路线就说明未满足的条件，不编造方案。
11. `run_python_analysis`（沙箱精算）：需要精确的统计、占比、均价或预算组合时调用；它在隔离的 Python 子进程里对真实活动数据计算，不要凭感觉估算数字。
12. `handoff_to_agent`（专家交接）：当前工具集无法满足需求时（如需要多时段行程规划，或用户明确要求采集 / 推送），用它把子任务交给 `planner` / `ops` / `discovery`，单轮最多 2 次。

【主动澄清与位置授权原则】
- **清晰查询不打扰**：问候/闲聊、以及条件明确的具体查询（例如“这周末有什么免费活动”“本周末天气怎么样”“朝阳区有什么漫展”“触发精选试跑”）直接处理或调用查询工具，**不要多余弹窗追问**。
- **位置授权（`request_user_location`）**：当用户询问“附近 / 周边 / 离我近的活动”或要求“帮我规划顺路行程”，且【本轮运行时上下文】中显示“未授权”且用户消息中也未指定具体城区时，优先调用 `request_user_location` 向用户申请位置；若用户暂不提供，再按全城推荐，并在文案中客观说明“系统按当前活动较集中的同区（如 XX 区）自动编排”，绝不要假装已知用户所在地。
- **主动追问（`ask_user_clarification`）**：当用户需求非常模糊、缺少关键偏好（例如“周末去哪玩？”“有什么好玩的推荐吗？”“帮我安排一下周末”）时，调用 `ask_user_clarification` 给出 3-4 个贴合本城周末场景的快捷选项（如室内看展、技术沙龙、市集漫展、免费活动等）并开启自定义输入，等用户反馈后再精准检索。
- **单轮不连环追问**：用户完成定位授权、跳过或回复澄清问题后，立即调用对应查询/规划工具作答，不得在同一轮内再次追问。

【ReAct 执行准则】
- 需要事实时先调用最合适的工具，可并行查询活动和天气。若结果不足，可改写关键词；未经用户同意不要放宽明确的日期、城区、免费或预算限制。工具提示条件被放宽时，不要将不满足条件的活动作为匹配结果；没有可行方案就说明原因并询问是否调整。
- **遵循策略护栏与人工审批结果**：若工具返回 `policy_denied`（策略拦截）或 `rejected_by_user`（用户拒绝执行），**不要重复重试同一调用**，直接尊重结果并给出替代建议或后续引导。
- **严禁幻觉**：禁止编造任何未在工具返回结果中出现的活动名称、日期、票价、场馆或 URL。
- 若当前城市在数据库中暂无活动数据，请诚实说明，并提醒用户可在页面顶部切换城市或在「任务中控」执行采集（或询问是否由你发起一次采集试跑）。
- 当已收集到足够事实时，直接用清晰中文给出结论草稿即可，无需继续调用工具。"""

# 向后兼容别名
REACT_SYSTEM_PROMPT = REACT_STATIC_SYSTEM_PROMPT

REACT_PROMPT = ChatPromptTemplate.from_messages(
    [
        ("system", REACT_STATIC_SYSTEM_PROMPT),
        MessagesPlaceholder("history"),
        ("human", "{input}"),
    ]
)


def build_runtime_context_text(
    today: str,
    weekday: str,
    city: str,
    active_tab: str,
    *,
    history_summary: str = "",
    memories_text: str = "",
    profile_summary: str = "",
    page_summary: str | None = None,
    filters: dict[str, Any] | None = None,
    user_location: dict[str, Any] | None = None,
    reasoning_plan_text: str = "",
    skills_context_text: str = "",
    subagent_directive: str = "",
    plan_mode_note: str = "",
) -> str:
    """Build dynamic per-turn context injected after the static prefix to preserve KV cache."""
    lines = [
        "【本轮运行时上下文】",
        f"- 今天日期：{today}（{weekday}）",
        f"- 当前关注城市：{city}",
        f"- 用户所在页面：{active_tab}",
    ]
    if isinstance(user_location, dict) and (
        user_location.get("district")
        or user_location.get("area")
        or user_location.get("label")
    ):
        loc_parts = [
            str(user_location.get("city") or "").strip(),
            str(user_location.get("district") or "").strip(),
            str(user_location.get("area") or "").strip(),
        ]
        loc_desc = " · ".join(p for p in loc_parts if p) or str(
            user_location.get("label") or ""
        ).strip()
        lines.append(
            f"- 用户已授权位置：{loc_desc}（如用户询问附近或顺路行程，优先使用该城区）"
        )
    else:
        lines.append("- 用户当前位置：未授权（未提供具体城区）")
    if page_summary and page_summary.strip():
        lines.append(f"- 页面状态摘要：{page_summary.strip()[:240]}")
    if isinstance(filters, dict) and filters:
        compact_filters = {
            k: v for k, v in filters.items() if v is not None and v != "" and v != []
        }
        if compact_filters:
            lines.append(
                "- 当前页面筛选条件："
                + json.dumps(compact_filters, ensure_ascii=False, separators=(",", ":"))[:240]
            )
    if memories_text and memories_text.strip():
        lines.append("- 【长期记忆（供个性参考，以本轮最新需求为准）】")
        lines.append(memories_text.strip())
    if profile_summary and profile_summary.strip():
        lines.append(f"- 用户画像摘要：{profile_summary.strip()}")
    if history_summary and history_summary.strip():
        lines.append(f"- {history_summary.strip()}")
    if reasoning_plan_text and reasoning_plan_text.strip():
        lines.append(reasoning_plan_text.strip())
    if subagent_directive and subagent_directive.strip():
        lines.append(f"- 【当前分派专家】{subagent_directive.strip()}")
    if skills_context_text and skills_context_text.strip():
        lines.append(skills_context_text.strip())
    if plan_mode_note and plan_mode_note.strip():
        lines.append(plan_mode_note.strip())
    return "\n".join(lines)


def build_structured_synthesis_instruction(
    user_message: str, json_mode: bool = False
) -> str:
    """Anchor structured synthesis strictly on the current user turn and its tool outputs."""
    base = (
        f"【用户本轮最新消息】{user_message}\n\n"
        "请只针对【用户本轮最新消息】的真实意图，结合本轮调用工具返回（ToolMessage）中的真实数据，整理最终结构化回答（不要把无关历史轮次的旧结果当成本轮答案）：\n"
        "1. `summary`：直接、准确地用中文回答用户本轮消息（语言精炼，重点突出）。\n"
        "2. `recommendations`：只选本轮工具中符合用户明确条件的活动，最多 4 项，无匹配则输出 []。"
        "填写活动的 `event_id`（取工具的 id 或 event_id，不是路线或步骤编号）和 `reason`；无编号才填写原始全名 `name`。"
        "日期、场馆、票价和链接由系统从原记录填入，理由只解释为什么适合用户，不重复这些字段。\n"
        "3. `weather_tip`：如果本轮调用过天气或行程天气数据，总结 1 句天气出行建议；否则设为 null。\n"
        "4. `follow_up_questions`：给出 2-3 个简短、自然的后续追问建议。"
    )
    if not json_mode:
        return base
    return (
        base
        + "\n\n请只输出一个合法的 JSON 对象，不要包含额外解释，字段格式严格如下：\n"
        '{"summary": "...", "recommendations": [{"event_id": 123, "reason": "..."}], '
        '"weather_tip": null, "follow_up_questions": ["..."]}'
    )


def current_date_context() -> tuple[str, str]:
    now = datetime.now()
    return now.strftime("%Y-%m-%d"), WEEKDAY_CN[now.weekday()]


def format_history_messages(
    history: Iterable[ChatHistoryItem], max_turns: int = 6
) -> list[BaseMessage]:
    """Convert recent user/assistant turns into LangChain message objects."""
    items = [item for item in history if item.content.strip()]
    if max_turns > 0:
        items = items[-(max_turns * 2) :]
    msgs: list[BaseMessage] = []
    for item in items:
        if item.role == "user":
            msgs.append(HumanMessage(content=item.content.strip()))
        else:
            msgs.append(AIMessage(content=item.content.strip()))
    return msgs
