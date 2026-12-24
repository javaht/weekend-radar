from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Optional

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.types import interrupt

from ..location import format_location_label
from ..memory import (
    MemoryBackend,
    MemoryItem,
    extract_memories_from_turn,
    format_memories_for_context,
)
from ..prompts import current_date_context
from ..retrieval.personalization import UserProfileStore
from ..runtime.context_manager import build_initial_messages, compact_messages_for_llm
from ..runtime.guardrails import (
    APPROVAL_TOOLS,
    INTERACTIVE_TOOLS,
    READ_ONLY_TOOLS,
    canonical_tool_call_key,
    check_input_guardrail,
    evaluate_tool_policy,
    flag_untrusted_tool_content,
    redact_secrets,
    sanitize_structured_answer,
)
from ..runtime.idempotency import IdempotencyStore
from ..runtime.loop_controls import (
    ConvergenceTracker,
    TokenBudget,
    build_partial_result,
    compress_observation,
    is_converging,
)
from ..runtime.reasoning import (
    ReasoningStreamParser,
    classify_reasoning_mode,
    extract_chunk_reasoning_delta,
    strip_think_tags,
)
from ..runtime.requirements import apply_requirements, extract_requirements, requirement_hint
from ..runtime.tracing import RunTracer
from ..schemas import (
    AgentStructuredAnswer,
    ChatHistoryItem,
    InterruptPayload,
    PlanApprovalPayload,
    ReActStep,
)
from ..skills import SkillRegistry
from ..tools.cache import ReadOnlyToolCache
from ..tools.errors import extract_tool_error
from ..tools.registry import summarize_tool_observation
from .interrupts import build_interactive_interrupt_payload, handle_human_approval_resume
from .multi_agent import (
    build_plan_approval_payload,
    get_subagent_profile,
    route_to_subagent,
    scope_tools_for_agent,
)
from .state import (
    AgentGraphState,
    emit_event,
    extract_raw_text,
    extract_text,
    normalize_tool_call,
    to_serializable_ai_message,
)
from .synthesis import synthesize_structured_answer

logger = logging.getLogger(__name__)

# Strong references to fire-and-forget tasks. asyncio only keeps a weak reference, so a
# task nobody holds can be garbage-collected mid-flight and its exception lost.
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()


def _track_background_task(task: asyncio.Task[Any]) -> asyncio.Task[Any]:
    """Hold a reference to ``task`` and log any exception it raises."""
    _BACKGROUND_TASKS.add(task)

    def _done(t: asyncio.Task[Any]) -> None:
        _BACKGROUND_TASKS.discard(t)
        if t.cancelled():
            return
        exc = t.exception()
        if exc is not None:
            logger.warning("后台任务异常（不影响本次回答）", exc_info=exc)

    task.add_done_callback(_done)
    return task


async def _execute_tool_call(
    tool_map: dict[str, BaseTool],
    name: str,
    args: dict[str, Any],
    event_feedback: Optional[dict[str, str]] = None,
) -> tuple[str, bool, Optional[str]]:
    tool = tool_map.get(name)
    if tool is None:
        return (
            json.dumps(
                {
                    "ok": False,
                    "error": f"未知工具 '{name}'，请从可用工具列表中选择。",
                    "error_code": "INVALID_ARGS",
                    "retryable": False,
                },
                ensure_ascii=False,
            ),
            False,
            "INVALID_ARGS",
        )
    try:
        # Runtime-only context, never exposed as model-controlled tool arguments.
        config = {"configurable": {"event_feedback": event_feedback}} if event_feedback else None
        raw_obs = await tool.ainvoke(args, config=config)
        obs_str = (
            raw_obs
            if isinstance(raw_obs, str)
            else json.dumps(raw_obs, ensure_ascii=False)
        )
        err_meta = extract_tool_error(obs_str)
        if err_meta is not None:
            return obs_str, False, err_meta["error_code"]
        return obs_str, True, None
    except Exception as exc:
        return (
            json.dumps(
                {
                    "ok": False,
                    "error": f"工具执行失败: {exc}",
                    "error_code": "INTERNAL_ERROR",
                    "retryable": False,
                },
                ensure_ascii=False,
            ),
            False,
            "INTERNAL_ERROR",
        )


async def _invoke_agent_model(
    llm_with_tools: Any,
    input_msgs: list[BaseMessage],
) -> tuple[AIMessage, str]:
    """Stream visible tokens and reasoning deltas separately while stripping <think> tags."""
    if not hasattr(llm_with_tools, "astream"):
        raw = await llm_with_tools.ainvoke(input_msgs)
        msg = to_serializable_ai_message(raw)
        clean_txt, r_txt = strip_think_tags(extract_raw_text(msg.content))
        extra_r = extract_chunk_reasoning_delta(raw)
        merged_r = "\n".join(p for p in (extra_r, r_txt) if p).strip()
        if merged_r:
            emit_event({"type": "reasoning", "delta": merged_r})
        if r_txt and isinstance(msg.content, str):
            msg = msg.model_copy(update={"content": clean_txt})
        return msg, merged_r

    agg: Any = None
    saw_tool_chunk = False
    parser = ReasoningStreamParser()
    reasoning_buf: list[str] = []
    try:
        async for chunk in llm_with_tools.astream(input_msgs):
            agg = chunk if agg is None else (agg + chunk)
            if getattr(chunk, "tool_call_chunks", None) or getattr(chunk, "tool_calls", None):
                saw_tool_chunk = True
            r_in = extract_chunk_reasoning_delta(chunk)
            c_in = extract_raw_text(getattr(chunk, "content", ""))
            clean_delta, r_delta = parser.feed(c_in, r_in)
            if r_delta:
                reasoning_buf.append(r_delta)
                emit_event({"type": "reasoning", "delta": r_delta})
            if not saw_tool_chunk and clean_delta:
                emit_event({"type": "token", "delta": clean_delta})
        tail_c, tail_r = parser.flush()
        if tail_r:
            reasoning_buf.append(tail_r)
            emit_event({"type": "reasoning", "delta": tail_r})
        if not saw_tool_chunk and tail_c:
            emit_event({"type": "token", "delta": tail_c})
    except Exception:
        if agg is None:
            raw = await llm_with_tools.ainvoke(input_msgs)
            msg = to_serializable_ai_message(raw)
            clean_txt, r_txt = strip_think_tags(extract_raw_text(msg.content))
            extra_r = extract_chunk_reasoning_delta(raw)
            merged_r = "\n".join(p for p in (extra_r, r_txt) if p).strip()
            if merged_r:
                emit_event({"type": "reasoning", "delta": merged_r})
            if r_txt and isinstance(msg.content, str):
                msg = msg.model_copy(update={"content": clean_txt})
            return msg, merged_r
        raise

    if agg is None:
        return AIMessage(content=""), ""
    msg = to_serializable_ai_message(agg)
    clean_txt, r_txt = strip_think_tags(extract_raw_text(msg.content))
    if r_txt and isinstance(msg.content, str):
        msg = msg.model_copy(update={"content": clean_txt})
    merged_reasoning = "".join(reasoning_buf).strip() or r_txt
    return msg, merged_reasoning


async def _safe_retain_memories(
    memory_backend: Optional[MemoryBackend],
    profile_store: Optional[UserProfileStore],
    user_id: str,
    user_message: str,
    city: str,
    district: str,
    trace: list[dict[str, Any]],
) -> None:
    try:
        extracted = extract_memories_from_turn(user_id, user_message, city, trace)
        if memory_backend is not None and extracted:
            await memory_backend.retain(user_id, extracted)
        if profile_store is not None:
            profile_store.record_turn_interaction(user_id, memories=extracted)
    except Exception:
        # 后台写回不该拖垮回答，但失败必须留痕，否则无法排查「画像为什么没更新」
        logger.warning("记忆/画像写回失败（不影响本次回答）", exc_info=True)


def make_input_guard_node(
    *,
    memory_backend: Optional[MemoryBackend] = None,
    profile_store: Optional[UserProfileStore] = None,
    tracer: Optional[RunTracer] = None,
):
    async def input_guard_node(state: AgentGraphState) -> dict[str, Any]:
        t0 = time.monotonic()
        user_input = (state.get("user_input") or "").strip()
        guard = check_input_guardrail(user_input)
        if not guard.allowed:
            ans = AgentStructuredAnswer(
                summary=guard.reply,
                recommendations=[],
                weather_tip=None,
                follow_up_questions=[],
            ).model_dump()
            emit_event(
                {
                    "type": "guardrail",
                    "stage": "input",
                    "action": "deny",
                    "reason": guard.reason,
                }
            )
            emit_event(
                {
                    "type": "answer",
                    "data": ans,
                    "trace": [],
                    "status": "blocked",
                    "stop_reason": "input_guardrail_blocked",
                    "token_usage": {},
                    "elapsed_ms": 0,
                    "cache_hits": 0,
                    "run_id": str(state.get("run_id") or ""),
                    "trace_id": str(state.get("trace_id") or ""),
                    "recalled_memories": 0,
                }
            )
            if tracer is not None:
                tracer.record_span(
                    "input_guard",
                    kind="node",
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    status="blocked",
                    attributes={"reason": guard.reason},
                )
            return {
                "blocked": True,
                "status": "blocked",
                "stop_reason": "input_guardrail_blocked",
                "answer": ans,
            }

        today, weekday = current_date_context()
        city = (state.get("city") or "北京").strip() or "北京"
        active_tab = (state.get("active_tab") or "intel").strip() or "intel"
        user_id = (state.get("user_id") or "default").strip() or "default"

        recalled_dicts: list[dict[str, Any]] = []
        memories_text = ""
        recalled_objs: list[MemoryItem] = []
        if memory_backend is not None:
            m_t0 = time.monotonic()
            try:
                recalled_objs = await memory_backend.recall(
                    user_id, user_input, city=city, limit=5
                )
                recalled_dicts = [m.to_dict() for m in recalled_objs]
                memories_text = format_memories_for_context(recalled_objs)
            except Exception:
                logger.warning("长期记忆召回失败，本次不注入记忆", exc_info=True)
                recalled_objs = []
                recalled_dicts = []
                memories_text = ""
            if tracer is not None:
                tracer.record_span(
                    "memory_recall",
                    kind="memory",
                    duration_ms=int((time.monotonic() - m_t0) * 1000),
                    attributes={
                        "backend": memory_backend.backend_name(),
                        "recalled_count": len(recalled_dicts),
                    },
                )

        profile_summary = ""
        if profile_store is not None:
            try:
                profile_summary, visible = profile_store.context_for_turn(user_id, user_input, recalled_objs)
                if len(visible) != len(recalled_objs):
                    recalled_dicts = [m.to_dict() for m in visible]
                    memories_text = format_memories_for_context(visible)
            except Exception:
                logger.warning("用户画像读取失败，本次不注入画像摘要", exc_info=True)
                profile_summary = ""

        plan_info = classify_reasoning_mode(
            user_input,
            city=city,
            filters=state.get("filters"),
            user_location=state.get("user_location"),
        )
        reasoning_mode = str(plan_info["mode"])
        execution_plan = list(plan_info["plan_steps"])
        if reasoning_mode != "direct" and not state.get("plan_mode"):
            emit_event(
                {
                    "type": "plan",
                    "mode": reasoning_mode,
                    "reason": str(plan_info["reason"]),
                    "steps": execution_plan,
                }
            )

        if tracer is not None:
            tracer.record_span(
                "input_guard",
                kind="node",
                duration_ms=int((time.monotonic() - t0) * 1000),
                attributes={
                    "recalled_memories": len(recalled_dicts),
                    "reasoning_mode": reasoning_mode,
                },
            )
        return {
            "blocked": False,
            "step": 0,
            "recalled_memories": recalled_dicts,
            "memories_text": memories_text,
            "profile_summary": profile_summary,
            "event_requirements": extract_requirements(user_input, city),
            "reasoning_plan_text": str(plan_info.get("prompt_hint") or ""),
            "reasoning_mode": reasoning_mode,
            "execution_plan": execution_plan,
            "reasoning_text": "",
            "tot_plan": None,
        }

    return input_guard_node


def make_supervisor_node(
    *,
    skill_registry: Optional[SkillRegistry] = None,
    tracer: Optional[RunTracer] = None,
):
    registry = skill_registry if skill_registry is not None else SkillRegistry()

    async def supervisor_node(state: AgentGraphState) -> dict[str, Any]:
        t0 = time.monotonic()
        user_input = (state.get("user_input") or "").strip()
        city = (state.get("city") or "北京").strip() or "北京"
        active_tab = (state.get("active_tab") or "intel").strip() or "intel"
        user_role = str(state.get("user_role") or "admin")
        plan_feedback = str(state.get("plan_feedback") or "").strip()
        match_query = f"{user_input}\n{plan_feedback}".strip() if plan_feedback else user_input

        explicit_skills = list(state.get("active_skills") or [])
        matched_specs = registry.match_skills(
            match_query, explicit_skills=explicit_skills, max_skills=2
        )
        matched_dicts = [
            {
                "name": s.name,
                "title": s.title,
                "description": s.description,
                "preferred_agent": s.preferred_agent,
                "suggested_tools": list(s.suggested_tools),
            }
            for s in matched_specs
        ]
        skills_ctx = registry.format_progressive_context(matched_specs)
        if matched_dicts:
            emit_event({"type": "skills", "items": matched_dicts})

        route = route_to_subagent(
            match_query,
            active_tab=active_tab,
            matched_skills=matched_specs,
            reasoning_mode=str(state.get("reasoning_mode") or "direct"),
            user_role=user_role,
        )
        active_agent = route["agent"]
        active_label = route["label"]
        prof = get_subagent_profile(active_agent)
        emit_event(
            {
                "type": "agent_route",
                "agent": active_agent,
                "label": active_label,
                "reason": route["reason"],
                "is_handoff": False,
            }
        )

        out: dict[str, Any] = {
            "active_agent": active_agent,
            "active_agent_label": active_label,
            "matched_skills": matched_dicts,
        }

        if not state.get("messages"):
            today, weekday = current_date_context()
            raw_history = state.get("history") or []
            history_items = [ChatHistoryItem.model_validate(h) for h in raw_history]
            ctx_limit = int(state.get("context_max_tokens") or 262144)
            history_budget = max(600, min(65536, int(ctx_limit * 0.28)))
            plan_note = (
                "【计划模式】先进行只读评估，等待用户确认执行计划后再推进。"
                if (state.get("plan_mode") and not state.get("plan_approved"))
                else ""
            )
            init_msgs = build_initial_messages(
                user_input=user_input,
                history=history_items,
                today=today,
                weekday=weekday,
                city=city,
                active_tab=active_tab,
                memories_text=str(state.get("memories_text") or ""),
                profile_summary=str(state.get("profile_summary") or ""),
                page_summary=state.get("page_summary"),
                filters=state.get("filters"),
                user_location=state.get("user_location"),
                max_history_tokens=history_budget,
                reasoning_plan_text=str(state.get("reasoning_plan_text") or ""),
                skills_context_text=skills_ctx,
                subagent_directive=str(prof.get("directive") or ""),
                plan_mode_note="\n".join(filter(None, (plan_note, requirement_hint(state.get("event_requirements") or {})))),
            )
            out["messages"] = init_msgs

        if state.get("plan_mode") and not state.get("plan_approved"):
            rev = int(state.get("plan_revision") or 1)
            payload_dict = build_plan_approval_payload(
                user_input=user_input,
                city=city,
                active_agent=active_agent,
                matched_skills=matched_dicts,
                reasoning_mode=str(state.get("reasoning_mode") or "direct"),
                execution_plan=list(state.get("execution_plan") or []),
                filters=state.get("filters"),
                user_location=state.get("user_location"),
                plan_feedback=plan_feedback,
                revision=rev,
            )
            out["plan_payload"] = payload_dict
            out["execution_plan"] = list(payload_dict.get("steps") or [])

        if tracer is not None:
            tracer.record_span(
                "supervisor",
                kind="node",
                duration_ms=int((time.monotonic() - t0) * 1000),
                attributes={
                    "agent": active_agent,
                    "matched_skills": [s["name"] for s in matched_dicts],
                    "plan_mode": bool(state.get("plan_mode")),
                },
            )
        return out

    return supervisor_node


def _plan_progress(
    state: AgentGraphState,
    *,
    running: tuple[str, ...] = (),
    awaiting: str = "",
    structuring: bool = False,
    approved: bool = False,
    final_status: str = "",
    stop_reason: str = "",
) -> list[dict[str, Any]]:
    """Project the trace onto plan steps, independently of ReAct turn numbers."""
    steps = state.get("execution_plan") or []
    if not steps:
        return []
    trace = state.get("trace") or []
    # Automatic steps describe outcomes; /plan commits to specific tool calls.
    route = {} if state.get("plan_mode") else (state.get("tot_plan") or {})
    projected = []
    for index, step in enumerate(steps):
        tools = step.get("tools") or ([step["tool"]] if step.get("tool") else [])
        if stop_reason == "plan_cancelled" or state.get("plan_decision") == "cancelled":
            status = "cancelled"
        elif not tools:
            # Constraint extraction already ran in input_guard. A revision only
            # takes effect when plan_review injects it into the approved request.
            if index < len(steps) - 1:
                applied = step.get("status") == "done" or (approved and index == 0 and state.get("plan_feedback"))
                status = "done" if applied else ("skipped" if final_status else "pending")
            elif final_status:
                status = "done" if final_status == "completed" and stop_reason == "completed" else "partial"
            else:
                status = "running" if structuring else "pending"
        elif awaiting in tools:
            status = "awaiting_approval"
        elif any(name in tools for name in running):
            status = "running"
        else:
            calls = [item for item in trace if item.get("tool_name") in tools]
            if any(
                item.get("ok") and item.get("approval_status") != "rejected"
                and item.get("policy_action") != "deny" for item in calls
            ):
                status = "done"
            elif calls:
                last = calls[-1]
                if last.get("approval_status") == "rejected":
                    status = "rejected"
                elif last.get("policy_action") == "deny":
                    status = "blocked"
                else:
                    status = "failed"
            elif ("get_weekend_weather" in tools and route.get("weather_summary")) or (
                "search_events" in tools and route.get("best_branch")
            ):
                # The composite planner retrieves candidates internally; weather is optional.
                status = "done"
            else:
                status = "skipped" if final_status else "pending"
        projected.append({**step, "status": status})

    if not final_status and (approved or projected != steps):
        emit_event({
            "type": "plan", "mode": state.get("reasoning_mode") or "direct",
            "reason": "用户已批准执行计划" if approved else "执行进度更新", "steps": projected,
        })
    return projected


def make_plan_review_node():
    async def plan_review_node(state: AgentGraphState) -> dict[str, Any]:
        run_id = str(state.get("run_id") or "")
        step = int(state.get("step") or 0)
        raw_plan = state.get("plan_payload") or build_plan_approval_payload(
            user_input=str(state.get("user_input") or ""),
            city=str(state.get("city") or "北京"),
            active_agent=str(state.get("active_agent") or "discovery"),
            matched_skills=list(state.get("matched_skills") or []),
            reasoning_mode=str(state.get("reasoning_mode") or "direct"),
            execution_plan=list(state.get("execution_plan") or []),
            filters=state.get("filters"),
            user_location=state.get("user_location"),
            plan_feedback=str(state.get("plan_feedback") or ""),
            revision=int(state.get("plan_revision") or 1),
        )
        plan_obj = PlanApprovalPayload.model_validate(raw_plan)
        intr = InterruptPayload(
            run_id=run_id,
            step=step,
            kind="plan_approval",
            tool_name="plan_mode",
            tool_args={"revision": plan_obj.revision, "assigned_agent": plan_obj.assigned_agent},
            risk_level="medium" if plan_obj.has_side_effects else "low",
            reason=plan_obj.summary or "请确认或修订本次执行计划",
            editable_fields=[],
            plan_approval=plan_obj,
        ).model_dump()

        resume_val = interrupt(intr)
        resume_data = resume_val if isinstance(resume_val, dict) else {}
        decision = str(resume_data.get("decision") or "cancel_plan")
        comment = str(resume_data.get("comment") or resume_data.get("custom_input") or "").strip()
        resumed_trace_id = str(resume_data.get("trace_id") or "").strip()
        resumed_at = float(resume_data.get("resumed_at") or time.monotonic())

        if decision in ("approve_plan", "approve"):
            confirmed_steps = _plan_progress(
                {**state, "execution_plan": [s.model_dump() for s in plan_obj.steps]}, approved=True
            )
            steps_txt = "\n".join(f"{s['id']}. {s['title']}" for s in confirmed_steps)
            if state.get("plan_feedback"):
                steps_txt += "\n" + requirement_hint(state.get("event_requirements") or {})
            out_ok: dict[str, Any] = {
                "plan_approved": True,
                "plan_decision": "approved",
                "execution_plan": confirmed_steps,
                "interrupt_payload": None,
                "started_at": resumed_at,
                "stop_reason": "",
                "early_stop_note": "",
                "messages": [
                    HumanMessage(
                        content=f"【已批准执行计划】请严格按以下步骤推进执行：\n{steps_txt}"
                    )
                ],
            }
            if resumed_trace_id:
                out_ok["trace_id"] = resumed_trace_id
            return out_ok

        if decision == "revise_plan":
            prev_rev = int(state.get("plan_revision") or 1)
            prev_fb = str(state.get("plan_feedback") or "").strip()
            new_fb = f"{prev_fb}；{comment}".strip("；") if (prev_fb and comment) else (comment or prev_fb or "请进一步优化并精简步骤")
            out_rev: dict[str, Any] = {
                "plan_approved": False,
                "plan_decision": "revise",
                "plan_revision": prev_rev + 1,
                "plan_feedback": new_fb,
                "event_requirements": extract_requirements(
                    comment, state.get("city") or "北京", state.get("event_requirements")
                ),
                "interrupt_payload": None,
                "started_at": resumed_at,
            }
            if resumed_trace_id:
                out_rev["trace_id"] = resumed_trace_id
            return out_rev

        out_cancel: dict[str, Any] = {
            "plan_approved": False,
            "plan_decision": "cancelled",
            "interrupt_payload": None,
            "started_at": resumed_at,
            "stop_reason": "plan_cancelled",
            "draft_text": "已取消本次执行计划，你可以随时调整需求或关闭 Plan 模式后重新提问。",
        }
        if resumed_trace_id:
            out_cancel["trace_id"] = resumed_trace_id
        return out_cancel

    return plan_review_node


def make_agent_node(
    *,
    llm: Any,
    tool_list: list[BaseTool],
    tracer: Optional[RunTracer] = None,
):
    async def agent_node(state: AgentGraphState) -> dict[str, Any]:
        if llm is None:
            raise RuntimeError("LLM instance is required to run agent_node.")

        t0 = time.monotonic()
        budget = TokenBudget.from_dict(state.get("token_budget_state"))
        current_step = int(state.get("step") or 0)
        started_at = float(state.get("started_at") or 0.0)
        max_wall_time = float(state.get("max_wall_time") or 90.0)
        if started_at > 0 and (time.monotonic() - started_at) > max_wall_time:
            return {
                "pending_tool_calls": [],
                "stop_reason": "wall_time_exceeded",
                "early_stop_note": "本次思考耗时已接近超时上限，已直接整理当前检索到的结果。",
            }
        if current_step > 0 and not budget.can_continue_loop():
            return {
                "pending_tool_calls": [],
                "stop_reason": "token_budget_exceeded",
                "early_stop_note": "本轮 Token 预算已达上限，已直接基于现有结果总结。",
            }

        step = current_step + 1
        emit_event(
            {
                "type": "status",
                "stage": "thinking",
                "step": step,
                "node": "agent_node",
            }
        )

        ctx_limit = int(state.get("context_max_tokens") or 262144)
        compacted_msgs, ctx_meta = compact_messages_for_llm(
            list(state.get("messages") or []),
            max_context_tokens=ctx_limit,
        )
        if ctx_meta["compacted_tool_msgs"] > 0 or ctx_meta["dropped_history_msgs"] > 0:
            emit_event(
                {
                    "type": "guardrail",
                    "stage": "context",
                    "action": "compact",
                    "reason": (
                        f"上下文压缩：折叠 {ctx_meta['compacted_tool_msgs']} 条旧工具结果，"
                        f"裁剪 {ctx_meta['dropped_history_msgs']} 条早期对话"
                    ),
                }
            )

        scoped_tools = scope_tools_for_agent(
            tool_list, str(state.get("active_agent") or "discovery")
        )
        llm_with_tools = llm.bind_tools(scoped_tools)
        ai_msg, step_reasoning = await _invoke_agent_model(llm_with_tools, compacted_msgs)
        call_tokens = budget.record_llm_call(ai_msg, compacted_msgs)

        text_content = extract_text(getattr(ai_msg, "content", ""))
        raw_calls = getattr(ai_msg, "tool_calls", None) or []
        pending = [normalize_tool_call(tc) for tc in raw_calls]
        requirements = state.get("event_requirements") or {}
        for call in pending:
            call["args"] = apply_requirements(call["name"], call["args"], requirements)
        if pending:
            # Keep the model-visible tool call, policy decision, cache key and trace in sync.
            ai_msg = ai_msg.model_copy(update={"tool_calls": pending})
        prev_reasoning = str(state.get("reasoning_text") or "")
        merged_reasoning = (
            f"{prev_reasoning}\n{step_reasoning}".strip()
            if (prev_reasoning and step_reasoning)
            else (step_reasoning or prev_reasoning)
        )

        if tracer is not None:
            tracer.record_span(
                f"agent_step_{step}",
                kind="llm",
                duration_ms=int((time.monotonic() - t0) * 1000),
                attributes={
                    "step": step,
                    "tool_calls": len(pending),
                    "tokens": call_tokens,
                    "has_reasoning": bool(step_reasoning),
                },
            )

        return {
            "messages": [ai_msg],
            "step": step,
            "draft_text": text_content or state.get("draft_text", ""),
            "current_thought": text_content,
            "pending_tool_calls": pending,
            "token_budget_state": budget.to_dict(),
            "reasoning_text": merged_reasoning[:2000],
        }

    return agent_node


def make_policy_gate_node(*, tool_defaults: dict[str, dict[str, Any]]):
    async def policy_gate_node(state: AgentGraphState) -> dict[str, Any]:
        pending = list(state.get("pending_tool_calls") or [])
        step = int(state.get("step") or 1)
        temp_seen = list(state.get("seen_calls") or [])
        seen_interactive = list(state.get("seen_interactive_tools") or [])
        temp_total = int(state.get("total_tool_calls") or 0)
        max_tool_calls = int(state.get("max_tool_calls") or 50)
        existing_loc = state.get("user_location")

        ready_batch: list[dict[str, Any]] = []
        synthetic_messages: list[ToolMessage] = []
        new_trace_items: list[dict[str, Any]] = []

        idx = 0
        while idx < len(pending):
            tc = pending[idx]
            name = str(tc.get("name") or "")
            args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
            call_id = str(tc.get("id") or f"call_{step}_{idx}_{name}")

            # Short-circuit location prompt if user already authorized a matching location
            if (
                name == "request_user_location"
                and isinstance(existing_loc, dict)
                and (existing_loc.get("district") or existing_loc.get("area"))
            ):
                req_city = str(args.get("city") or state.get("city") or "").strip()
                loc_city = str(existing_loc.get("city") or "").strip()
                if not loc_city or not req_city or loc_city == req_city:
                    lbl = format_location_label(existing_loc) or str(
                        existing_loc.get("district") or existing_loc.get("area") or ""
                    )
                    obs_summary = f"已复用已授权位置：{lbl}"
                    obs_str = json.dumps(
                        {"ok": True, "granted": True, "cached": True, **existing_loc},
                        ensure_ascii=False,
                    )
                    step_rec = ReActStep(
                        step=step,
                        thought=state.get("current_thought") or "",
                        tool_name=name,
                        tool_args=args,
                        observation_summary=obs_summary,
                        ok=True,
                        policy_action="allow",
                        cache_hit=True,
                    ).model_dump()
                    emit_event(
                        {
                            "type": "tool_end",
                            "step": step,
                            "tool_name": name,
                            "tool_args": args,
                            "observation_summary": obs_summary,
                            "ok": True,
                            "policy_action": "allow",
                            "cache_hit": True,
                        }
                    )
                    new_trace_items.append(step_rec)
                    synthetic_messages.append(
                        ToolMessage(content=obs_str, tool_call_id=call_id, name=name)
                    )
                    if name not in seen_interactive:
                        seen_interactive.append(name)
                    idx += 1
                    continue

            decision = evaluate_tool_policy(
                tool_name=name,
                tool_args=args,
                seen_calls=temp_seen,
                total_calls=temp_total,
                max_tool_calls=max_tool_calls,
                tool_defaults=tool_defaults,
                seen_interactive_tools=seen_interactive,
                user_role=str(state.get("user_role") or "admin"),
                plan_mode_readonly=bool(
                    state.get("plan_mode") and not state.get("plan_approved")
                ),
            )

            if decision.action == "deny":
                obs_str = json.dumps(
                    {
                        "ok": False,
                        "policy_denied": True,
                        "error_code": "POLICY_DENIED",
                        "tool_name": name,
                        "reason": decision.reason,
                    },
                    ensure_ascii=False,
                )
                obs_summary = f"策略拦截：{decision.reason}"
                step_rec = ReActStep(
                    step=step,
                    thought=state.get("current_thought") or "",
                    tool_name=name,
                    tool_args=args,
                    observation_summary=obs_summary,
                    ok=False,
                    policy_action="deny",
                    policy_reason=decision.reason,
                    error_code="POLICY_DENIED",
                ).model_dump()

                emit_event(
                    {
                        "type": "guardrail",
                        "stage": "tool",
                        "action": "deny",
                        "tool_name": name,
                        "reason": decision.reason,
                    }
                )
                emit_event(
                    {
                        "type": "tool_end",
                        "step": step,
                        "tool_name": name,
                        "tool_args": args,
                        "observation_summary": obs_summary,
                        "ok": False,
                        "policy_action": "deny",
                        "policy_reason": decision.reason,
                        "error_code": "POLICY_DENIED",
                    }
                )
                new_trace_items.append(step_rec)
                synthetic_messages.append(
                    ToolMessage(content=obs_str, tool_call_id=call_id, name=name)
                )
                idx += 1
                continue

            if decision.action == "require_approval":
                if ready_batch:
                    break
                run_id_str = str(state.get("run_id") or "")
                if name in INTERACTIVE_TOOLS:
                    payload = build_interactive_interrupt_payload(
                        run_id=run_id_str,
                        step=step,
                        tool_name=name,
                        args=args,
                        city=str(state.get("city") or "北京"),
                        reason=decision.reason,
                    )
                else:
                    payload = InterruptPayload(
                        run_id=run_id_str,
                        step=step,
                        kind="tool_approval",
                        tool_name=name,
                        tool_args=args,
                        risk_level=decision.risk_level,
                        reason=decision.reason,
                        editable_fields=decision.editable_fields,
                    ).model_dump()
                trace = [*list(state.get("trace") or []), *new_trace_items]
                out: dict[str, Any] = {
                    "policy_action": "require_approval",
                    "ready_batch": [],
                    "pending_tool_calls": pending[idx:],
                    "seen_interactive_tools": seen_interactive,
                    "trace": trace,
                    "execution_plan": _plan_progress({**state, "trace": trace}, awaiting=name),
                    "interrupt_payload": payload,
                    "approved_args": None,
                    "approval_status": None,
                }
                if synthetic_messages:
                    out["messages"] = synthetic_messages
                return out

            ready_batch.append(tc)
            temp_seen.append(
                canonical_tool_call_key(name, args, tool_defaults=tool_defaults)
            )
            temp_total += 1
            idx += 1

        remaining = pending[idx:]
        trace = [*list(state.get("trace") or []), *new_trace_items]
        out = {
            "policy_action": "allow" if ready_batch else "deny",
            "ready_batch": ready_batch,
            "pending_tool_calls": remaining,
            "seen_interactive_tools": seen_interactive,
            "trace": trace,
            "interrupt_payload": None,
            "approved_args": None,
            "approval_status": None,
        }
        if synthetic_messages:
            out["messages"] = synthetic_messages
            out["execution_plan"] = _plan_progress({**state, "trace": trace})
        return out

    return policy_gate_node


def make_human_approval_node():
    async def human_approval_node(state: AgentGraphState) -> dict[str, Any]:
        # Keep everything before interrupt() pure and side-effect-free for deterministic resume.
        intr_dict = state.get("interrupt_payload") or {}
        resume_val = interrupt(intr_dict)
        out = handle_human_approval_resume(state, intr_dict, resume_val)
        if "trace" in out:
            out["execution_plan"] = _plan_progress({**state, "trace": out["trace"]})
        return out

    return human_approval_node


def make_execute_tool_node(
    *,
    tool_map: dict[str, BaseTool],
    tool_defaults: dict[str, dict[str, Any]],
    active_cache: ReadOnlyToolCache,
    idempotency_store: Optional[IdempotencyStore] = None,
    tracer: Optional[RunTracer] = None,
):
    async def execute_tool_node(state: AgentGraphState) -> dict[str, Any]:
        batch = list(state.get("ready_batch") or [])
        if not batch:
            return {"ready_batch": []}

        run_id = str(state.get("run_id") or "")
        step = int(state.get("step") or 1)
        thought = state.get("current_thought") or ""
        # Cache entries are per-user: personalized tools must not leak across users.
        user_id = str(state.get("user_id") or "default").strip() or "default"
        approved_args = state.get("approved_args")
        approval_status = state.get("approval_status")
        intr_dict = state.get("interrupt_payload") or {}
        policy_action = "require_approval" if approval_status else "allow"
        policy_reason = str(intr_dict.get("reason") or "") if approval_status else ""

        prepared: list[tuple[str, dict[str, Any], str]] = []
        for idx, tc in enumerate(batch):
            name = str(tc.get("name") or "")
            orig_args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
            effective_args = (
                dict(approved_args)
                if (idx == 0 and isinstance(approved_args, dict))
                else dict(orig_args)
            )
            call_id = str(tc.get("id") or f"call_{step}_{idx}_{name}")
            prepared.append((name, effective_args, call_id))
            emit_event(
                {
                    "type": "tool_start",
                    "step": step,
                    "tool_name": name,
                    "tool_args": effective_args,
                    "thought": thought,
                }
            )

        async def _run_one(
            name: str, effective_args: dict[str, Any], call_id: str
        ) -> tuple[str, bool, bool, int, Optional[str], bool]:
            t0 = time.monotonic()
            feedback = state.get("event_feedback") if effective_args.get("city", "北京") == state.get("city") else None
            if not approval_status and name in READ_ONLY_TOOLS:
                cached = active_cache.get(
                    name, effective_args, tool_defaults=tool_defaults, user_id=user_id, event_feedback=feedback
                )
                if cached is not None:
                    elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))
                    return cached, True, True, elapsed_ms, None, False

            is_guarded_write = bool(approval_status) or (name in APPROVAL_TOOLS)
            exec_key = f"{run_id}:{step}:{call_id}" if run_id else ""
            if is_guarded_write and idempotency_store is not None and exec_key:
                idem_state, prev = await asyncio.to_thread(
                    idempotency_store.try_begin_tool, exec_key, run_id, name
                )
                if idem_state == "completed" and prev is not None:
                    elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))
                    prev_json, prev_ok = prev
                    prev_err = extract_tool_error(prev_json)
                    return (
                        prev_json,
                        prev_ok,
                        False,
                        elapsed_ms,
                        prev_err["error_code"] if prev_err else None,
                        True,
                    )
                if idem_state == "in_progress":
                    elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))
                    busy_json = json.dumps(
                        {
                            "ok": False,
                            "error": "该写操作正在执行中，已拦截并发重复触发。",
                            "error_code": "CONFLICT_BUSY",
                            "retryable": False,
                        },
                        ensure_ascii=False,
                    )
                    return busy_json, False, False, elapsed_ms, "CONFLICT_BUSY", False

            obs_str, ok, err_code = await _execute_tool_call(tool_map, name, effective_args, feedback)
            elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))

            if is_guarded_write and idempotency_store is not None and exec_key:
                if ok or err_code in ("CONFLICT_BUSY", "AUTH_REQUIRED", "INVALID_ARGS"):
                    await asyncio.to_thread(
                        idempotency_store.finish_tool, exec_key, obs_str, ok
                    )
                else:
                    await asyncio.to_thread(idempotency_store.fail_tool, exec_key)

            if ok and not approval_status and name in READ_ONLY_TOOLS:
                active_cache.set(
                    name, effective_args, obs_str, tool_defaults=tool_defaults,
                    user_id=user_id, event_feedback=feedback,
                )
            elif ok and name in ("trigger_city_crawl", "send_weekend_digest"):
                active_cache.invalidate_city(str(effective_args.get("city") or ""))

            return obs_str, ok, False, elapsed_ms, err_code, False

        running_plan = _plan_progress(state, running=tuple(name for name, _, _ in prepared))
        results = await asyncio.gather(
            *(_run_one(name, args, call_id) for name, args, call_id in prepared)
        )

        seen_calls = list(state.get("seen_calls") or [])
        total_tool_calls = int(state.get("total_tool_calls") or 0)
        cache_hits = int(state.get("cache_hits") or 0)
        observations = list(state.get("observations") or [])
        trace = list(state.get("trace") or [])
        tool_messages: list[ToolMessage] = []
        step_obs_for_conv: list[tuple[str, str, bool]] = []
        tot_plan_update: Optional[dict[str, Any]] = state.get("tot_plan")
        active_agent = str(state.get("active_agent") or "discovery")
        active_agent_label = str(
            state.get("active_agent_label") or get_subagent_profile(active_agent)["label"]
        )
        handoff_history = list(state.get("handoff_history") or [])

        for (name, effective_args, call_id), (
            obs_str,
            ok,
            cache_hit,
            duration_ms,
            err_code,
            replayed,
        ) in zip(prepared, results):
            seen_calls.append(
                canonical_tool_call_key(name, effective_args, tool_defaults=tool_defaults)
            )
            total_tool_calls += 1
            if cache_hit:
                cache_hits += 1
            if ok:
                observations.append(obs_str)
                if name == "plan_tot_itinerary":
                    try:
                        parsed_tot = json.loads(obs_str)
                        if isinstance(parsed_tot, dict) and parsed_tot.get("best_branch"):
                            tot_plan_update = parsed_tot
                            emit_event({"type": "tot_plan", "data": parsed_tot})
                    except Exception:
                        pass
                elif name == "handoff_to_agent":
                    target_key = str(effective_args.get("target_agent") or "").strip().lower()
                    ho_reason = str(effective_args.get("reason") or "").strip()
                    ho_note = str(effective_args.get("context_note") or "").strip()
                    if target_key in ("discovery", "planner", "ops"):
                        if len(handoff_history) >= 2:
                            ok = False
                            err_code = "HANDOFF_LIMIT"
                            obs_str = json.dumps(
                                {
                                    "ok": False,
                                    "error_code": "HANDOFF_LIMIT",
                                    "error": "单轮专家交接已达上限（2 次），请由当前专家直接汇总回答。",
                                },
                                ensure_ascii=False,
                            )
                        else:
                            prev_agent = active_agent
                            prof = get_subagent_profile(target_key)
                            active_agent = target_key
                            active_agent_label = prof["label"]
                            ho_rec = {
                                "step": step,
                                "from_agent": prev_agent,
                                "to_agent": target_key,
                                "to_label": active_agent_label,
                                "reason": ho_reason,
                            }
                            handoff_history.append(ho_rec)
                            emit_event(
                                {
                                    "type": "agent_route",
                                    "agent": active_agent,
                                    "label": active_agent_label,
                                    "from_agent": prev_agent,
                                    "reason": ho_reason,
                                    "is_handoff": True,
                                }
                            )
                            obs_str = json.dumps(
                                {
                                    "ok": True,
                                    "handoff": True,
                                    "from_agent": prev_agent,
                                    "target_agent": active_agent,
                                    "target_label": active_agent_label,
                                    "reason": ho_reason,
                                    "context_note": ho_note,
                                    "directive": prof["directive"],
                                },
                                ensure_ascii=False,
                            )
            step_obs_for_conv.append((name, obs_str, ok))

            obs_summary = summarize_tool_observation(name, obs_str)
            if cache_hit:
                obs_summary = f"{obs_summary}（命中缓存）"
            elif replayed:
                obs_summary = f"{obs_summary}（幂等回放）"

            if tracer is not None:
                tracer.record_span(
                    f"tool:{name}",
                    kind="tool",
                    duration_ms=duration_ms,
                    status="ok" if ok else "error",
                    attributes={
                        "step": step,
                        "tool_name": name,
                        "cache_hit": cache_hit,
                        "replayed": replayed,
                        "error_code": err_code or "",
                    },
                )

            step_rec = ReActStep(
                step=step,
                thought=thought,
                tool_name=name,
                tool_args=effective_args,
                observation_summary=obs_summary,
                ok=ok,
                policy_action=policy_action,
                policy_reason=policy_reason,
                approval_status=approval_status,
                cache_hit=cache_hit,
                duration_ms=duration_ms,
                error_code=err_code,
                replayed=replayed,
            ).model_dump()
            trace.append(step_rec)

            emit_event(
                {
                    "type": "tool_end",
                    "step": step,
                    "tool_name": name,
                    "tool_args": effective_args,
                    "observation_summary": obs_summary,
                    "ok": ok,
                    "policy_action": policy_action,
                    "policy_reason": policy_reason,
                    "approval_status": approval_status,
                    "cache_hit": cache_hit,
                    "duration_ms": duration_ms,
                    "error_code": err_code,
                    "replayed": replayed,
                }
            )

            ctx_obs = (
                compress_observation(name, obs_str, max_chars=2400) if ok else obs_str
            )
            # Tool output is untrusted (scraped event text), so a page can carry injected
            # instructions. Prepend a marker telling the model to treat the content as
            # data — it does not block the tool, since the data itself is needed.
            if ok:
                injection_note = flag_untrusted_tool_content(name, obs_str)
                if injection_note:
                    emit_event(
                        {
                            "type": "guardrail",
                            "stage": "tool_output",
                            "action": "flag",
                            "tool_name": name,
                            "reason": injection_note,
                        }
                    )
                    ctx_obs = f"【安全提示】{injection_note}\n\n{ctx_obs}"
            tool_messages.append(
                ToolMessage(content=ctx_obs, tool_call_id=call_id, name=name)
            )

        tracker = ConvergenceTracker.from_dict(state.get("convergence_state"))
        tracker.record_step(thought, step_obs_for_conv)
        conv_res = is_converging(tracker)

        stop_reason = str(state.get("stop_reason") or "")
        early_stop_note = str(state.get("early_stop_note") or "")

        started_at = float(state.get("started_at") or 0.0)
        max_wall_time = float(state.get("max_wall_time") or 90.0)
        budget = TokenBudget.from_dict(state.get("token_budget_state"))

        if started_at > 0 and (time.monotonic() - started_at) > max_wall_time:
            stop_reason = "wall_time_exceeded"
            early_stop_note = "本次检索耗时已接近超时上限，已直接整理已有结果。"
        elif not budget.can_continue_loop():
            stop_reason = "token_budget_exceeded"
            early_stop_note = "本轮 Token 预算已达上限，已停止继续检索并整理已有结果。"
        elif not conv_res.is_converging and not state.get("pending_tool_calls"):
            stop_reason = "converged_early"
            early_stop_note = conv_res.reason
            emit_event(
                {
                    "type": "guardrail",
                    "stage": "loop",
                    "action": "early_stop",
                    "reason": conv_res.reason,
                }
            )

        return {
            "ready_batch": [],
            "seen_calls": seen_calls,
            "total_tool_calls": total_tool_calls,
            "cache_hits": cache_hits,
            "observations": observations,
            "trace": trace,
            "messages": tool_messages,
            "convergence_state": tracker.to_dict(),
            "stop_reason": stop_reason,
            "early_stop_note": early_stop_note,
            "interrupt_payload": None,
            "approved_args": None,
            "approval_status": None,
            "approval_decision": None,
            "tot_plan": tot_plan_update,
            "execution_plan": _plan_progress(
                {**state, "execution_plan": running_plan, "trace": trace, "tot_plan": tot_plan_update}
            ),
            "active_agent": active_agent,
            "active_agent_label": active_agent_label,
            "handoff_history": handoff_history,
        }

    return execute_tool_node


def make_finalize_node(
    *,
    llm: Any,
    memory_backend: Optional[MemoryBackend] = None,
    profile_store: Optional[UserProfileStore] = None,
    tracer: Optional[RunTracer] = None,
):
    async def finalize_node(state: AgentGraphState) -> dict[str, Any]:
        t0 = time.monotonic()
        trace = list(state.get("trace") or [])
        draft_text = str(state.get("draft_text") or "")
        observations = list(state.get("observations") or [])
        budget = TokenBudget.from_dict(state.get("token_budget_state"))
        stop_reason = str(state.get("stop_reason") or "completed")
        early_stop_note = str(state.get("early_stop_note") or "")
        cache_hits = int(state.get("cache_hits") or 0)
        started_at = float(state.get("started_at") or 0.0)
        recalled_count = len(state.get("recalled_memories") or [])

        final_status = "completed"

        if stop_reason in ("wall_time_exceeded", "token_budget_exceeded") or (
            trace and not budget.can_synthesize()
        ):
            if not budget.can_synthesize() and stop_reason == "completed":
                stop_reason = "token_budget_exceeded"
                early_stop_note = "本轮 Token 预算已耗尽，已零额外开销组装已有结果。"
            answer = build_partial_result(
                observations,
                draft_text=draft_text,
                reason=early_stop_note,
            )
            final_status = "partial"
            emit_event(
                {
                    "type": "guardrail",
                    "stage": "budget",
                    "action": "partial_result",
                    "reason": early_stop_note or "触发预算/超时降级，返回部分可用结果",
                }
            )
        elif not trace and draft_text:
            clean_summary, redacted = redact_secrets(draft_text)
            if redacted:
                emit_event(
                    {
                        "type": "guardrail",
                        "stage": "output",
                        "action": "redact",
                        "reason": "已对输出中的疑似敏感凭据进行自动脱敏。",
                    }
                )
            answer = AgentStructuredAnswer(
                summary=clean_summary,
                recommendations=[],
                weather_tip=None,
                follow_up_questions=[],
            )
        else:
            if llm is None:
                raise RuntimeError("LLM instance is required to run finalize_node.")
            _plan_progress(state, structuring=True)
            emit_event(
                {
                    "type": "status",
                    "stage": "structuring",
                    "step": len(trace) + 1,
                    "node": "finalize_node",
                }
            )
            ctx_limit = int(state.get("context_max_tokens") or 262144)
            compacted_msgs, _ = compact_messages_for_llm(
                list(state.get("messages") or []),
                max_context_tokens=ctx_limit,
            )
            raw_answer, synth_meta = await synthesize_structured_answer(
                llm,
                compacted_msgs,
                user_message=str(state.get("user_input") or ""),
                draft_text=draft_text,
                budget=budget,
            )
            answer, guard_meta = sanitize_structured_answer(raw_answer, observations)
            if synth_meta["fallback"]:
                # 合成降级要让调用方看得见：JSON 模式兜底算完成，只剩草稿/占位文案只能算部分结果
                emit_event(
                    {
                        "type": "guardrail",
                        "stage": "output",
                        "action": "degrade",
                        "reason": synth_meta["reason"],
                    }
                )
                if synth_meta["fallback"] != "json_mode":
                    final_status = "partial"
            if (
                guard_meta["redacted_secrets"]
                or guard_meta["cleared_urls"] > 0
                or guard_meta["stripped_recs"] > 0
            ):
                reasons: list[str] = []
                if guard_meta["redacted_secrets"]:
                    reasons.append("敏感信息已脱敏")
                if guard_meta["cleared_urls"] > 0:
                    reasons.append(f"清理 {guard_meta['cleared_urls']} 条未核实链接")
                if guard_meta["stripped_recs"] > 0:
                    reasons.append(f"过滤 {guard_meta['stripped_recs']} 条无法唯一核实的活动")
                emit_event(
                    {
                        "type": "guardrail",
                        "stage": "output",
                        "action": "sanitize",
                        "reason": "；".join(reasons),
                    }
                )

        if memory_backend is not None or profile_store is not None:
            loc_dict = state.get("user_location") or {}
            loc_dist = str(loc_dict.get("district") or "") if isinstance(loc_dict, dict) else ""
            # 调度后台异步记忆提取与画像更新，不阻塞 SSE 首包与结束推送
            # 调度后台异步记忆提取与画像更新，不阻塞 SSE 首包与结束推送。
            # 引用必须保留：无人持有的 task 会被 GC 回收，异常也被静默丢弃。
            _track_background_task(
                asyncio.create_task(
                    _safe_retain_memories(
                        memory_backend,
                        profile_store,
                        str(state.get("user_id") or "default"),
                        str(state.get("user_input") or ""),
                        str(state.get("city") or "北京"),
                        loc_dist,
                        trace,
                    )
                )
            )

        elapsed_ms = (
            max(0, int((time.monotonic() - started_at) * 1000))
            if started_at > 0
            else 0
        )
        usage = budget.usage_summary()
        usage["cache_hits"] = cache_hits
        usage["elapsed_ms"] = elapsed_ms

        if tracer is not None:
            tracer.record_span(
                "finalize",
                kind="node",
                duration_ms=int((time.monotonic() - t0) * 1000),
                attributes={"status": final_status, "stop_reason": stop_reason},
            )

        ans_dict = answer.model_dump()
        reasoning_mode = str(state.get("reasoning_mode") or "direct")
        completed_plan = _plan_progress(state, final_status=final_status, stop_reason=stop_reason)
        reasoning_text = str(state.get("reasoning_text") or "")[:2000]
        tot_plan_data = state.get("tot_plan")
        active_agent = str(state.get("active_agent") or "discovery")
        active_agent_label = str(
            state.get("active_agent_label") or get_subagent_profile(active_agent)["label"]
        )
        matched_skill_names = [
            str(s.get("name") or "")
            for s in (state.get("matched_skills") or [])
            if isinstance(s, dict) and s.get("name")
        ]
        handoff_history = list(state.get("handoff_history") or [])
        emit_event(
            {
                "type": "answer",
                "data": ans_dict,
                "trace": trace,
                "status": final_status,
                "stop_reason": stop_reason,
                "token_usage": usage,
                "elapsed_ms": elapsed_ms,
                "cache_hits": cache_hits,
                "run_id": str(state.get("run_id") or ""),
                "trace_id": str(state.get("trace_id") or ""),
                "recalled_memories": recalled_count,
                "reasoning_mode": reasoning_mode,
                "execution_plan": completed_plan,
                "reasoning_text": reasoning_text,
                "tot_plan": tot_plan_data,
                "active_agent": active_agent,
                "active_agent_label": active_agent_label,
                "matched_skills": matched_skill_names,
                "handoff_history": handoff_history,
            }
        )
        return {
            "answer": ans_dict,
            "status": final_status,
            "stop_reason": stop_reason,
            "token_budget_state": budget.to_dict(),
            "execution_plan": completed_plan,
        }

    return finalize_node
