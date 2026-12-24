from __future__ import annotations

from typing import Annotated, Any, Optional, TypedDict

from langchain_core.messages import AIMessage, BaseMessage
from langgraph.config import get_stream_writer
from langgraph.graph.message import add_messages


class AgentGraphState(TypedDict, total=False):
    messages: Annotated[list[BaseMessage], add_messages]
    run_id: str
    trace_id: str
    user_id: str
    event_feedback: dict[str, str]
    user_role: str
    city: str
    active_tab: str
    page_summary: Optional[str]
    filters: Optional[dict[str, Any]]
    user_location: Optional[dict[str, Any]]
    user_input: str
    event_requirements: dict[str, Any]
    history: list[dict[str, str]]
    recalled_memories: list[dict[str, Any]]
    step: int
    max_steps: int
    max_tool_calls: int
    context_max_tokens: int
    started_at: float
    max_wall_time: float
    total_tool_calls: int
    seen_calls: list[str]
    seen_interactive_tools: list[str]
    pending_tool_calls: list[dict[str, Any]]
    ready_batch: list[dict[str, Any]]
    current_thought: str
    trace: list[dict[str, Any]]
    observations: list[str]
    draft_text: str
    blocked: bool
    policy_action: str
    interrupt_payload: Optional[dict[str, Any]]
    approved_args: Optional[dict[str, Any]]
    approval_status: Optional[str]
    approval_decision: Optional[str]
    token_budget_state: dict[str, Any]
    convergence_state: dict[str, Any]
    cache_hits: int
    stop_reason: str
    early_stop_note: str
    status: str
    answer: Optional[dict[str, Any]]
    reasoning_mode: str
    execution_plan: list[dict[str, Any]]
    reasoning_text: str
    tot_plan: Optional[dict[str, Any]]
    plan_mode: bool
    plan_approved: bool
    plan_revision: int
    plan_feedback: str
    plan_decision: str
    plan_payload: Optional[dict[str, Any]]
    memories_text: str
    profile_summary: str
    reasoning_plan_text: str
    active_skills: list[str]
    matched_skills: list[dict[str, Any]]
    active_agent: str
    active_agent_label: str
    handoff_history: list[dict[str, Any]]


def emit_event(payload: dict[str, Any]) -> None:
    """Safely emit custom SSE events when running under LangGraph stream_mode='custom'."""
    try:
        writer = get_stream_writer()
        writer(payload)
    except Exception:
        pass


def extract_raw_text(content: Any) -> str:
    """Extract text without stripping edge spaces so streaming token deltas stay intact."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts)
    return str(content or "")


def extract_text(content: Any) -> str:
    return extract_raw_text(content).strip()


def normalize_tool_call(tc: Any) -> dict[str, Any]:
    if isinstance(tc, dict):
        return {
            "name": str(tc.get("name") or ""),
            "args": tc.get("args") if isinstance(tc.get("args"), dict) else {},
            "id": tc.get("id"),
        }
    return {
        "name": str(getattr(tc, "name", "") or ""),
        "args": getattr(tc, "args", {}) or {},
        "id": getattr(tc, "id", None),
    }


def to_serializable_ai_message(msg: Any) -> AIMessage:
    """Convert AIMessageChunk or dict-like response to a clean AIMessage for checkpointer serde."""
    if type(msg) is AIMessage:
        return msg
    raw_calls = getattr(msg, "tool_calls", None) or []
    tool_calls = [normalize_tool_call(tc) for tc in raw_calls]
    resp_meta = getattr(msg, "response_metadata", None)
    usage_meta = getattr(msg, "usage_metadata", None)
    return AIMessage(
        content=getattr(msg, "content", "") or "",
        tool_calls=tool_calls,
        response_metadata=dict(resp_meta) if isinstance(resp_meta, dict) else {},
        usage_metadata=dict(usage_meta) if isinstance(usage_meta, dict) else None,
        id=getattr(msg, "id", None),
    )
