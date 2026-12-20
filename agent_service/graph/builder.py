from __future__ import annotations

from typing import Any, Optional

from langchain_core.tools import BaseTool
from langgraph.graph import END, START, StateGraph

from ..memory import MemoryBackend
from ..retrieval.personalization import UserProfileStore
from ..runtime.idempotency import IdempotencyStore
from ..runtime.loop_controls import TokenBudget, extract_tool_defaults
from ..runtime.tracing import RunTracer
from ..skills import SkillRegistry
from ..tools.cache import ReadOnlyToolCache
from .nodes import (
    make_agent_node,
    make_execute_tool_node,
    make_finalize_node,
    make_human_approval_node,
    make_input_guard_node,
    make_plan_review_node,
    make_policy_gate_node,
    make_supervisor_node,
)
from .state import AgentGraphState


def route_after_input(state: AgentGraphState) -> str:
    return "end" if state.get("blocked") else "supervisor"


def route_after_supervisor(state: AgentGraphState) -> str:
    if state.get("plan_mode") and not state.get("plan_approved"):
        return "plan_review"
    return "agent"


def route_after_plan_review(state: AgentGraphState) -> str:
    decision = str(state.get("plan_decision") or "")
    if decision == "approved" or state.get("plan_approved"):
        return "agent"
    if decision == "revise":
        return "supervisor"
    return "finalize"


def route_after_agent(state: AgentGraphState) -> str:
    if state.get("stop_reason"):
        return "finalize"
    return "policy_gate" if state.get("pending_tool_calls") else "finalize"


def route_after_tool(state: AgentGraphState) -> str:
    stop_reason = str(state.get("stop_reason") or "")
    if stop_reason in ("wall_time_exceeded", "token_budget_exceeded"):
        return "finalize"
    if state.get("pending_tool_calls"):
        return "policy_gate"
    if stop_reason:
        return "finalize"
    budget = TokenBudget.from_dict(state.get("token_budget_state"))
    if not budget.can_continue_loop():
        return "finalize"
    if int(state.get("step") or 0) < int(state.get("max_steps") or 5):
        return "agent"
    return "finalize"


def route_after_policy(state: AgentGraphState) -> str:
    if state.get("ready_batch"):
        return "execute_tool"
    if state.get("policy_action") == "require_approval":
        return "human_approval"
    return route_after_tool(state)


def route_after_approval(state: AgentGraphState) -> str:
    if state.get("approval_decision") == "execute":
        return "execute_tool"
    return route_after_tool(state)


def build_agent_graph(
    llm: Any = None,
    tools: list[BaseTool] | None = None,
    checkpointer: Any = None,
    tool_cache: Optional[ReadOnlyToolCache] = None,
    memory_backend: Optional[MemoryBackend] = None,
    idempotency_store: Optional[IdempotencyStore] = None,
    tracer: Optional[RunTracer] = None,
    profile_store: Optional[UserProfileStore] = None,
    skill_registry: Optional[SkillRegistry] = None,
):
    """Build and compile the LangGraph StateGraph for Weekend Radar Multi-Agent ReAct."""
    tool_list = list(tools or [])
    tool_map = {t.name: t for t in tool_list}
    tool_defaults = extract_tool_defaults(tool_list)
    active_cache = tool_cache if tool_cache is not None else ReadOnlyToolCache()

    builder = StateGraph(AgentGraphState)
    builder.add_node(
        "input_guard",
        make_input_guard_node(
            memory_backend=memory_backend,
            profile_store=profile_store,
            tracer=tracer,
        ),
    )
    builder.add_node(
        "supervisor",
        make_supervisor_node(
            skill_registry=skill_registry,
            tracer=tracer,
        ),
    )
    builder.add_node("plan_review", make_plan_review_node())
    builder.add_node(
        "agent",
        make_agent_node(llm=llm, tool_list=tool_list, tracer=tracer),
    )
    builder.add_node(
        "policy_gate",
        make_policy_gate_node(tool_defaults=tool_defaults),
    )
    builder.add_node("human_approval", make_human_approval_node())
    builder.add_node(
        "execute_tool",
        make_execute_tool_node(
            tool_map=tool_map,
            tool_defaults=tool_defaults,
            active_cache=active_cache,
            idempotency_store=idempotency_store,
            tracer=tracer,
        ),
    )
    builder.add_node(
        "finalize",
        make_finalize_node(
            llm=llm,
            memory_backend=memory_backend,
            profile_store=profile_store,
            tracer=tracer,
        ),
    )

    builder.add_edge(START, "input_guard")
    builder.add_conditional_edges(
        "input_guard",
        route_after_input,
        {"end": END, "supervisor": "supervisor"},
    )
    builder.add_conditional_edges(
        "supervisor",
        route_after_supervisor,
        {"plan_review": "plan_review", "agent": "agent"},
    )
    builder.add_conditional_edges(
        "plan_review",
        route_after_plan_review,
        {"agent": "agent", "supervisor": "supervisor", "finalize": "finalize"},
    )
    builder.add_conditional_edges(
        "agent",
        route_after_agent,
        {"policy_gate": "policy_gate", "finalize": "finalize"},
    )
    builder.add_conditional_edges(
        "policy_gate",
        route_after_policy,
        {
            "execute_tool": "execute_tool",
            "human_approval": "human_approval",
            "policy_gate": "policy_gate",
            "agent": "agent",
            "finalize": "finalize",
        },
    )
    builder.add_conditional_edges(
        "human_approval",
        route_after_approval,
        {
            "execute_tool": "execute_tool",
            "policy_gate": "policy_gate",
            "agent": "agent",
            "finalize": "finalize",
        },
    )
    builder.add_conditional_edges(
        "execute_tool",
        route_after_tool,
        {
            "policy_gate": "policy_gate",
            "agent": "agent",
            "finalize": "finalize",
        },
    )
    builder.add_edge("finalize", END)

    return builder.compile(checkpointer=checkpointer)
