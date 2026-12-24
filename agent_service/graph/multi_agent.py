from __future__ import annotations

from typing import Any, Iterable, Optional

from langchain_core.tools import BaseTool

SUBAGENT_PROFILES: dict[str, dict[str, Any]] = {
    "discovery": {
        "name": "discovery",
        "label": "活动发现专家",
        "description": "专注活动检索、Hybrid RAG 语义召回、城区概览、统计分析与需求澄清。",
        "allowed_tools": frozenset(
            {
                "search_events",
                "semantic_search_events",
                "get_city_overview",
                "get_weekend_weather",
                "run_python_analysis",
                "request_user_location",
                "ask_user_clarification",
                "handoff_to_agent",
            }
        ),
        "directive": (
            "你当前以【活动发现专家（discovery）】身份工作："
            "优先精准召回真实活动、必要时使用 `run_python_analysis` 做精确统计/预算计算；"
            "若用户进一步需要多时段顺路行程规划，可调用 `handoff_to_agent(target_agent='planner')` 交接；"
            "若用户明确要求采集或推送，可调用 `handoff_to_agent(target_agent='ops')` 交接。"
        ),
    },
    "planner": {
        "name": "planner",
        "label": "行程规划专家",
        "description": "专注结合天气预报、预算、室内外偏好与 GraphRAG 顺路关系规划多时段周末行程。",
        "allowed_tools": frozenset(
            {
                "get_weekend_weather",
                "search_events",
                "semantic_search_events",
                "plan_weekend_combo",
                "plan_tot_itinerary",
                "run_python_analysis",
                "request_user_location",
                "ask_user_clarification",
                "handoff_to_agent",
            }
        ),
        "directive": (
            "你当前以【行程规划专家（planner）】身份工作："
            "优先核实天气并编排同区顺路、节奏合理的周末路线；"
            "复杂多日/多约束规划优先调用 `plan_tot_itinerary` 并对比备选方案；"
            "如发现需要触发数据采集或推送，调用 `handoff_to_agent(target_agent='ops')` 交接。"
        ),
    },
    "ops": {
        "name": "ops",
        "label": "雷达运维专家",
        "description": "负责受控写操作（城市采集试跑/执行、周末精选推送）与城市数据健康概览。",
        "allowed_tools": frozenset(
            {
                "get_city_overview",
                "search_events",
                "trigger_city_crawl",
                "send_weekend_digest",
                "handoff_to_agent",
            }
        ),
        "directive": (
            "你当前以【雷达运维专家（ops）】身份工作："
            "执行采集或推送前默认优先 `dry_run=true`，所有写操作均由系统策略护栏暂停等待人工确认；"
            "若用户转向普通活动推荐或路线规划，可调用 `handoff_to_agent` 交回 `discovery` 或 `planner`。"
        ),
    },
}

_OPS_CUES = (
    "采集", "抓取", "重跑", "试跑", "刷新数据", "更新数据", "推送", "发日报", "精选推送",
    "digest", "crawl", "重新采集", "补抓",
)
_PLANNER_CUES = (
    "行程", "规划", "路线", "安排", "顺路", "半日", "一日", "两日", "三天", "两天",
    "周五", "周六+周日", "组合", "怎么逛", "怎么玩", "串联", "避雨路线",
)


def get_subagent_profile(agent_name: str) -> dict[str, Any]:
    key = (agent_name or "discovery").strip().lower()
    return SUBAGENT_PROFILES.get(key, SUBAGENT_PROFILES["discovery"])


def route_to_subagent(
    user_input: str,
    *,
    active_tab: str = "intel",
    matched_skills: Iterable[Any] | None = None,
    reasoning_mode: str = "direct",
    user_role: str = "admin",
) -> dict[str, str]:
    """Zero-LLM deterministic Supervisor router choosing discovery / planner / ops."""
    text = (user_input or "").strip()
    low = text.lower()
    role_low = (user_role or "admin").strip().lower()

    if any(cue in low for cue in _OPS_CUES):
        if role_low == "viewer":
            prof = SUBAGENT_PROFILES["discovery"]
            return {
                "agent": "discovery",
                "label": prof["label"],
                "reason": "当前角色仅具备只读权限，保留在活动发现专家节点处理查询",
            }
        prof = SUBAGENT_PROFILES["ops"]
        return {
            "agent": "ops",
            "label": prof["label"],
            "reason": "检测到采集/刷新/推送等运维操作意图，交由雷达运维专家受控处理",
        }

    skills_list = list(matched_skills or ())
    for sk in skills_list:
        pref = str(getattr(sk, "preferred_agent", "") or (sk.get("preferred_agent") if isinstance(sk, dict) else "")).strip().lower()
        if pref in SUBAGENT_PROFILES:
            prof = SUBAGENT_PROFILES[pref]
            sname = str(getattr(sk, "name", "") or (sk.get("name") if isinstance(sk, dict) else ""))
            return {
                "agent": pref,
                "label": prof["label"],
                "reason": f"命中技能 `{sname}`，优先分派给{prof['label']}",
            }

    if reasoning_mode == "tot" or any(cue in text for cue in _PLANNER_CUES):
        prof = SUBAGENT_PROFILES["planner"]
        return {
            "agent": "planner",
            "label": prof["label"],
            "reason": "检测到行程规划/多时段顺路需求，交由行程规划专家处理",
        }

    if active_tab == "console" and any(k in text for k in ("任务", "状态", "健康", "源")):
        if role_low != "viewer":
            prof = SUBAGENT_PROFILES["ops"]
            return {
                "agent": "ops",
                "label": prof["label"],
                "reason": "当前处于任务中控页且涉及运行状态，分派给雷达运维专家",
            }

    prof = SUBAGENT_PROFILES["discovery"]
    return {
        "agent": "discovery",
        "label": prof["label"],
        "reason": "默认分派给活动发现专家执行检索、统计或问答",
    }


def scope_tools_for_agent(tool_list: list[BaseTool], agent_name: str) -> list[BaseTool]:
    """Bind only tools allowed for the active specialist; fallback to full list for custom test mocks."""
    if not tool_list:
        return []
    prof = get_subagent_profile(agent_name)
    allowed: frozenset[str] = prof["allowed_tools"]
    scoped = [t for t in tool_list if getattr(t, "name", "") in allowed]
    if scoped:
        return scoped
    return list(tool_list)


def build_plan_approval_payload(
    *,
    user_input: str,
    city: str,
    active_agent: str,
    matched_skills: list[dict[str, Any]],
    reasoning_mode: str,
    execution_plan: list[dict[str, Any]],
    filters: Optional[dict[str, Any]] = None,
    user_location: Optional[dict[str, Any]] = None,
    plan_feedback: str = "",
    revision: int = 1,
) -> dict[str, Any]:
    """Deterministically build a structured interactive PlanApprovalPayload."""
    prof = get_subagent_profile(active_agent)
    target_city = (city or "北京").strip() or "北京"
    text = (user_input or "").strip()
    fb = (plan_feedback or "").strip()

    constraints: list[str] = [f"目标城市：{target_city}"]
    if isinstance(user_location, dict) and (user_location.get("district") or user_location.get("area")):
        loc_txt = str(user_location.get("district") or user_location.get("area") or "").strip()
        if loc_txt:
            constraints.append(f"位置偏好：{loc_txt}")
    if isinstance(filters, dict):
        for k, v in filters.items():
            if v not in (None, "", []):
                constraints.append(f"筛选 {k}={v}")
    if fb:
        constraints.append(f"用户修订要求：{fb[:120]}")

    has_side_effects = active_agent == "ops"
    estimated_tools: list[str] = []
    steps: list[dict[str, Any]] = []

    if active_agent == "ops":
        estimated_tools = ["get_city_overview"]
        if any(k in text for k in ("采集", "抓取", "重跑", "更新", "补抓")):
            estimated_tools.append("trigger_city_crawl")
        if any(k in text for k in ("推送", "精选", "日报", "digest")):
            estimated_tools.append("send_weekend_digest")
        if len(estimated_tools) == 1:
            estimated_tools.append("trigger_city_crawl")
        steps = [
            {"id": 1, "title": f"检查 {target_city} 当前活跃活动与数据概览", "tool": "get_city_overview", "read_only": True, "status": "pending"},
        ]
        for tool in estimated_tools[1:]:
            action = "触发城市采集" if tool == "trigger_city_crawl" else "触发周末精选推送"
            steps.append({"id": len(steps) + 1, "title": f"{action}（执行前再次审批）", "tool": tool, "read_only": False, "status": "pending"})
        steps.append({"id": len(steps) + 1, "title": "汇总任务结果并给出后续建议", "tool": None, "read_only": True, "status": "pending"})
    elif active_agent == "planner":
        estimated_tools = ["get_weekend_weather", "semantic_search_events", "plan_tot_itinerary"]
        steps = [
            {"id": 1, "title": f"查询 {target_city} 本周末天气与室内外建议", "tool": "get_weekend_weather", "read_only": True, "status": "pending"},
            {"id": 2, "title": "召回符合约束的候选活动与同区顺路关系", "tool": "semantic_search_events", "read_only": True, "status": "pending"},
            {"id": 3, "title": "使用 ToT 束搜索展开并对比备选路线方案", "tool": "plan_tot_itinerary", "read_only": True, "status": "pending"},
            {"id": 4, "title": "汇总行程规划结果与取舍说明", "tool": None, "read_only": True, "status": "pending"},
        ]
    else:
        estimated_tools = ["semantic_search_events", "search_events"]
        if any(k in text or k in fb for k in ("统计", "占比", "均价", "预算", "计算", "分析")):
            estimated_tools.append("run_python_analysis")
        steps = [
            {"id": 1, "title": f"围绕「{text[:24]}」检索 {target_city} 真实活动", "tool": "semantic_search_events", "read_only": True, "status": "pending"},
        ]
        if "run_python_analysis" in estimated_tools:
            steps.append({"id": 2, "title": "在隔离 Python 沙箱中执行精确统计/预算计算", "tool": "run_python_analysis", "read_only": True, "status": "pending"})
            steps.append({"id": 3, "title": "整理结构化结论与推荐清单", "tool": None, "read_only": True, "status": "pending"})
        else:
            steps.append({"id": 2, "title": "交叉筛选核对票价、日期与场馆信息", "tool": "search_events", "read_only": True, "status": "pending"})
            steps.append({"id": 3, "title": "整理结构化结论与推荐活动卡片", "tool": None, "read_only": True, "status": "pending"})

    if fb:
        steps.insert(
            0,
            {"id": 0, "title": f"应用修订意见：{fb[:48]}", "tool": None, "read_only": True, "status": "pending"},
        )
        for i, st in enumerate(steps, start=1):
            st["id"] = i

    title = (
        f"执行计划草案（第 {revision} 版）"
        if revision > 1
        else "执行计划草案"
    )
    summary = (
        f"将由【{prof['label']}】按以下步骤处理"
        + (f"（含修订：{fb[:40]}）" if fb else "")
        + ("；涉及受控写操作，执行到写步骤时将再次请求人工确认。" if has_side_effects else "；全程仅使用只读/沙箱工具。")
    )

    return {
        "title": title,
        "summary": summary,
        "revision": revision,
        "assigned_agent": active_agent,
        "assigned_agent_label": prof["label"],
        "matched_skills": [str(s.get("name") or "") for s in matched_skills if s.get("name")],
        "constraints": constraints,
        "estimated_tools": estimated_tools,
        "has_side_effects": has_side_effects,
        "steps": steps,
    }
