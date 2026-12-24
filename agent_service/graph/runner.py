from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from typing import Any, AsyncGenerator, Optional

from langchain_core.tools import BaseTool
from langgraph.types import Command

from ..location import resolve_location
from ..memory import MemoryBackend
from ..retrieval.personalization import UserProfileStore
from ..runtime.idempotency import IdempotencyStore
from ..runtime.loop_controls import ConvergenceTracker, TokenBudget
from ..runtime.tracing import RunTracer, TraceStore
from ..skills import SkillRegistry
from ..schemas import (
    AgentChatRequest,
    AgentResumeRequest,
    AgentStructuredAnswer,
    AgentSyncResponse,
    InterruptPayload,
    ReActStep,
)
from ..tools.cache import ReadOnlyToolCache
from .builder import build_agent_graph
from .state import AgentGraphState

logger = logging.getLogger(__name__)


def _extract_interrupt_value(chunk: Any) -> Optional[dict[str, Any]]:
    if not isinstance(chunk, dict) or "__interrupt__" not in chunk:
        return None
    intr_items = chunk.get("__interrupt__") or ()
    if not intr_items:
        return None
    first = intr_items[0]
    val = getattr(first, "value", first)
    return dict(val) if isinstance(val, dict) else {"value": val}


async def _stream_graph_execution(
    graph: Any,
    graph_input: Any,
    config: dict[str, Any],
    *,
    tracer: Optional[RunTracer] = None,
    trace_store: Optional[TraceStore] = None,
) -> AsyncGenerator[dict[str, Any], None]:
    pending_interrupt: Optional[dict[str, Any]] = None
    final_status = "completed"
    final_stop_reason = "completed"
    final_usage: dict[str, int] = {}
    final_cache_hits = 0
    final_tool_trace: list[dict[str, Any]] = []
    final_answer: Optional[dict[str, Any]] = None

    try:
        async for mode, chunk in graph.astream(
            graph_input, config=config, stream_mode=["custom", "updates"]
        ):
            if mode == "custom" and isinstance(chunk, dict):
                if chunk.get("type") == "answer":
                    final_status = str(chunk.get("status") or "completed")
                    final_stop_reason = str(chunk.get("stop_reason") or "completed")
                    final_usage = dict(chunk.get("token_usage") or {})
                    final_cache_hits = int(chunk.get("cache_hits") or 0)
                    final_tool_trace = list(chunk.get("trace") or [])
                    if isinstance(chunk.get("data"), dict):
                        final_answer = dict(chunk["data"])
                yield chunk
            elif mode == "updates":
                intr_val = _extract_interrupt_value(chunk)
                if intr_val is not None:
                    pending_interrupt = intr_val

        if pending_interrupt is not None:
            final_status = "interrupted"
            final_stop_reason = "interrupted"
            snapshot = await graph.aget_state(config)
            trace = list((snapshot.values or {}).get("trace") or [])
            final_tool_trace = trace
            yield {"type": "interrupt", "data": pending_interrupt, "trace": trace}

        yield {"type": "done"}
    except Exception:
        final_status = "error"
        final_stop_reason = "error"
        raise
    finally:
        if tracer is not None and trace_store is not None:
            try:
                rec = tracer.build_record(
                    status=final_status,
                    stop_reason=final_stop_reason,
                    token_usage=final_usage,
                    cache_hits=final_cache_hits,
                    tool_trace=final_tool_trace,
                    final_answer=final_answer,
                )
                # save_trace is synchronous sqlite; keep it off the event loop so a slow
                # write cannot delay the SSE 'done' frame or other concurrent runs.
                await asyncio.to_thread(trace_store.save_trace, rec)
            except Exception:
                logger.warning("Trace 落盘失败（不影响本次回答）", exc_info=True)


async def run_graph_stream(
    req: AgentChatRequest,
    llm: Any,
    tools: list[BaseTool],
    checkpointer: Any,
    max_steps: int = 5,
    max_tool_calls: int = 50,
    *,
    token_budget: int = 524288,
    max_wall_time: float = 90.0,
    context_max_tokens: int = 262144,
    tool_cache: Optional[ReadOnlyToolCache] = None,
    memory_backend: Optional[MemoryBackend] = None,
    idempotency_store: Optional[IdempotencyStore] = None,
    trace_store: Optional[TraceStore] = None,
    profile_store: Optional[UserProfileStore] = None,
    user_role: Optional[str] = None,
    skill_registry: Optional[SkillRegistry] = None,
) -> AsyncGenerator[dict[str, Any], None]:
    """Run the compiled LangGraph ReAct workflow and yield SSE-compatible events."""
    run_id = uuid.uuid4().hex[:16]
    city = (req.context.city or "北京").strip() or "北京"
    user_id = (req.context.userId or "default").strip() or "default"
    eff_role = str(user_role or req.context.userRole or "admin").strip().lower() or "admin"
    raw_msg = req.message.strip()
    plan_prefix = re.match(r"^/plan(?:\s+([\s\S]+))$", raw_msg, re.IGNORECASE)
    if plan_prefix:
        effective_input = plan_prefix.group(1).strip()
        effective_plan_mode = True
    else:
        effective_input = raw_msg
        effective_plan_mode = bool(
            req.plan_mode if req.plan_mode is not None else req.context.planMode
        )
    tracer = RunTracer(
        run_id=run_id,
        user_id=user_id,
        city=city,
        user_input=effective_input,
    )
    graph = build_agent_graph(
        llm=llm,
        tools=tools,
        checkpointer=checkpointer,
        tool_cache=tool_cache,
        memory_backend=memory_backend,
        idempotency_store=idempotency_store,
        tracer=tracer,
        profile_store=profile_store,
        skill_registry=skill_registry,
    )
    config = {"configurable": {"thread_id": run_id}}

    raw_user_loc = (
        req.context.userLocation.model_dump(exclude_none=True)
        if req.context.userLocation is not None
        else None
    )
    normalized_user_loc = None
    if isinstance(raw_user_loc, dict) and any(
        raw_user_loc.get(k) is not None and raw_user_loc.get(k) != ""
        for k in ("district", "area", "lat", "lon", "label")
    ):
        normalized_user_loc = resolve_location(
            city=raw_user_loc.get("city") or city,
            lat=raw_user_loc.get("lat"),
            lon=raw_user_loc.get("lon"),
            district=raw_user_loc.get("district"),
            area=raw_user_loc.get("area"),
            source=raw_user_loc.get("source"),
        )

    initial_state: AgentGraphState = {
        "run_id": run_id,
        "trace_id": tracer.trace_id,
        "user_id": user_id,
        "event_feedback": req.context.eventFeedback,
        "user_role": eff_role,
        "city": city,
        "active_tab": (req.context.activeTab or "intel").strip() or "intel",
        "page_summary": req.context.pageSummary,
        "filters": req.context.filters,
        "user_location": normalized_user_loc,
        "user_input": effective_input,
        "history": [h.model_dump() for h in req.history],
        "recalled_memories": [],
        "step": 0,
        "max_steps": max_steps,
        "max_tool_calls": max_tool_calls,
        "context_max_tokens": context_max_tokens,
        "started_at": time.monotonic(),
        "max_wall_time": max_wall_time,
        "total_tool_calls": 0,
        "seen_calls": [],
        "seen_interactive_tools": [],
        "pending_tool_calls": [],
        "ready_batch": [],
        "current_thought": "",
        "trace": [],
        "observations": [],
        "draft_text": "",
        "blocked": False,
        "token_budget_state": TokenBudget(max_total_tokens=token_budget).to_dict(),
        "convergence_state": ConvergenceTracker().to_dict(),
        "cache_hits": 0,
        "stop_reason": "",
        "early_stop_note": "",
        "status": "completed",
        "reasoning_mode": "direct",
        "execution_plan": [],
        "reasoning_text": "",
        "tot_plan": None,
        "plan_mode": effective_plan_mode,
        "plan_approved": False,
        "plan_revision": 1,
        "plan_feedback": "",
        "plan_decision": "",
        "plan_payload": None,
        "memories_text": "",
        "profile_summary": "",
        "reasoning_plan_text": "",
        "active_skills": list(req.context.activeSkills or []),
        "matched_skills": [],
        "active_agent": "discovery",
        "active_agent_label": "活动发现专家",
        "handoff_history": [],
    }

    async for ev in _stream_graph_execution(
        graph,
        initial_state,
        config,
        tracer=tracer,
        trace_store=trace_store,
    ):
        yield ev


async def resume_graph_stream(
    resume_req: AgentResumeRequest,
    llm: Any,
    tools: list[BaseTool],
    checkpointer: Any,
    *,
    tool_cache: Optional[ReadOnlyToolCache] = None,
    memory_backend: Optional[MemoryBackend] = None,
    idempotency_store: Optional[IdempotencyStore] = None,
    trace_store: Optional[TraceStore] = None,
    profile_store: Optional[UserProfileStore] = None,
    skill_registry: Optional[SkillRegistry] = None,
) -> AsyncGenerator[dict[str, Any], None]:
    """Resume a paused LangGraph thread via Command(resume=...) with idempotency protection."""
    idem_key = (resume_req.idempotencyKey or "").strip()
    if idem_key and idempotency_store is not None:
        state_flag, cached_resp = await asyncio.to_thread(
            idempotency_store.try_begin_resume,
            idem_key,
            resume_req.run_id,
            resume_req.decision,
        )
        if state_flag == "completed" and isinstance(cached_resp, dict):
            yield cached_resp
            yield {"type": "done"}
            return
        if state_flag == "in_progress":
            yield {
                "type": "error",
                "message": "该审批请求正在处理中，请勿重复提交。",
            }
            yield {"type": "done"}
            return

    tracer = RunTracer(
        run_id=resume_req.run_id,
        user_id="default",
        city="北京",
        user_input=f"resume:{resume_req.decision}",
    )
    graph = build_agent_graph(
        llm=llm,
        tools=tools,
        checkpointer=checkpointer,
        tool_cache=tool_cache,
        memory_backend=memory_backend,
        idempotency_store=idempotency_store,
        tracer=tracer,
        profile_store=profile_store,
        skill_registry=skill_registry,
    )
    config = {"configurable": {"thread_id": resume_req.run_id}}

    snapshot = await graph.aget_state(config)
    if not snapshot or not snapshot.values:
        if idem_key and idempotency_store is not None:
            await asyncio.to_thread(idempotency_store.clear_resume, idem_key)
        yield {"type": "error", "message": "未找到对应的暂停会话（run_id 不存在）。"}
        yield {"type": "done"}
        return

    vals = snapshot.values or {}
    tracer.user_id = str(vals.get("user_id") or "default")
    tracer.city = str(vals.get("city") or "北京")
    tracer.user_input = str(vals.get("user_input") or tracer.user_input)

    has_interrupt = any(
        getattr(t, "interrupts", None) for t in (snapshot.tasks or ())
    )
    if not has_interrupt:
        if idem_key and idempotency_store is not None:
            await asyncio.to_thread(idempotency_store.clear_resume, idem_key)
        yield {"type": "error", "message": "当前会话未处于暂停状态，无法重复恢复执行。"}
        yield {"type": "done"}
        return

    # Old clients omit context; only the checkpoint owner can replace (including clear) the snapshot.
    ctx = resume_req.context
    refresh_feedback = (
        ctx is not None and ctx.userId == tracer.user_id and ctx.city == tracer.city
        and "eventFeedback" in ctx.model_fields_set
    )
    cmd = Command(
        update={"event_feedback": ctx.eventFeedback} if refresh_feedback else None,
        resume={
            "decision": resume_req.decision,
            "edited_args": resume_req.edited_args,
            "comment": resume_req.comment,
            "selected_options": resume_req.selected_options,
            "custom_input": resume_req.custom_input,
            "location": (
                resume_req.location.model_dump(exclude_none=True)
                if resume_req.location is not None
                else None
            ),
            "trace_id": tracer.trace_id,
            "resumed_at": time.monotonic(),
        }
    )
    last_answer_ev: Optional[dict[str, Any]] = None
    try:
        async for ev in _stream_graph_execution(
            graph,
            cmd,
            config,
            tracer=tracer,
            trace_store=trace_store,
        ):
            if ev.get("type") == "answer":
                last_answer_ev = ev
            yield ev
        if idem_key and idempotency_store is not None and last_answer_ev is not None:
            await asyncio.to_thread(
                idempotency_store.finish_resume, idem_key, last_answer_ev
            )
    except Exception:
        if idem_key and idempotency_store is not None:
            await asyncio.to_thread(idempotency_store.clear_resume, idem_key)
        raise


async def _collect_sync_response(
    stream: AsyncGenerator[dict[str, Any], None]
) -> AgentSyncResponse:
    final_answer: AgentStructuredAnswer | None = None
    final_interrupt: InterruptPayload | None = None
    final_trace: list[ReActStep] = []
    status: str = "completed"
    stop_reason: str = "completed"
    token_usage: dict[str, int] = {}
    elapsed_ms: int = 0
    cache_hits: int = 0
    run_id: str = ""
    trace_id: str = ""
    recalled_memories: int = 0
    active_agent: str = ""
    active_agent_label: str = ""
    matched_skills: list[str] = []
    handoff_history: list[dict[str, Any]] = []

    async for event in stream:
        ev_type = event.get("type")
        if (
            ev_type == "guardrail"
            and event.get("stage") == "input"
            and event.get("action") == "deny"
        ):
            status = "blocked"
        elif ev_type == "agent_route":
            active_agent = str(event.get("agent") or active_agent)
            active_agent_label = str(event.get("label") or active_agent_label)
        elif ev_type == "skills":
            matched_skills = [
                str(s.get("name") or "")
                for s in (event.get("items") or [])
                if isinstance(s, dict) and s.get("name")
            ]
        elif ev_type == "interrupt":
            status = "interrupted"
            final_interrupt = InterruptPayload.model_validate(event["data"])
            run_id = final_interrupt.run_id
            final_trace = [ReActStep.model_validate(s) for s in event.get("trace", [])]
        elif ev_type == "answer":
            final_answer = AgentStructuredAnswer.model_validate(event["data"])
            final_trace = [ReActStep.model_validate(s) for s in event.get("trace", [])]
            if event.get("status") in ("completed", "blocked", "partial"):
                status = str(event["status"])
            stop_reason = str(event.get("stop_reason") or "completed")
            token_usage = dict(event.get("token_usage") or {})
            elapsed_ms = int(event.get("elapsed_ms") or 0)
            cache_hits = int(event.get("cache_hits") or 0)
            run_id = str(event.get("run_id") or run_id)
            trace_id = str(event.get("trace_id") or trace_id)
            recalled_memories = int(event.get("recalled_memories") or 0)
            if event.get("active_agent"):
                active_agent = str(event["active_agent"])
            if event.get("active_agent_label"):
                active_agent_label = str(event["active_agent_label"])
            if isinstance(event.get("matched_skills"), list):
                matched_skills = [str(s) for s in event["matched_skills"] if s]
            if isinstance(event.get("handoff_history"), list):
                handoff_history = list(event["handoff_history"])
        elif ev_type == "error":
            raise RuntimeError(str(event.get("message") or "Agent 执行失败"))

    if status == "interrupted" and final_interrupt is not None:
        return AgentSyncResponse(
            status="interrupted",
            answer=None,
            interrupt=final_interrupt,
            trace=final_trace,
            stop_reason="interrupted",
            token_usage=token_usage,
            elapsed_ms=elapsed_ms,
            cache_hits=cache_hits,
            run_id=run_id,
            trace_id=trace_id,
            recalled_memories=recalled_memories,
            active_agent=active_agent,
            active_agent_label=active_agent_label,
            matched_skills=matched_skills,
            handoff_history=handoff_history,
        )

    if final_answer is None:
        final_answer = AgentStructuredAnswer(
            summary="未能生成回答，请稍后再试。",
            recommendations=[],
            weather_tip=None,
            follow_up_questions=[],
        )
    return AgentSyncResponse(
        status=status if status in ("blocked", "partial") else "completed",
        answer=final_answer,
        interrupt=None,
        trace=final_trace,
        stop_reason=stop_reason,
        token_usage=token_usage,
        elapsed_ms=elapsed_ms,
        cache_hits=cache_hits,
        run_id=run_id,
        trace_id=trace_id,
        recalled_memories=recalled_memories,
        active_agent=active_agent,
        active_agent_label=active_agent_label,
        matched_skills=matched_skills,
        handoff_history=handoff_history,
    )


async def run_graph_sync(
    req: AgentChatRequest,
    llm: Any,
    tools: list[BaseTool],
    checkpointer: Any,
    max_steps: int = 5,
    max_tool_calls: int = 50,
    *,
    token_budget: int = 524288,
    max_wall_time: float = 90.0,
    context_max_tokens: int = 262144,
    tool_cache: Optional[ReadOnlyToolCache] = None,
    memory_backend: Optional[MemoryBackend] = None,
    idempotency_store: Optional[IdempotencyStore] = None,
    trace_store: Optional[TraceStore] = None,
    profile_store: Optional[UserProfileStore] = None,
    user_role: Optional[str] = None,
    skill_registry: Optional[SkillRegistry] = None,
) -> AgentSyncResponse:
    return await _collect_sync_response(
        run_graph_stream(
            req,
            llm=llm,
            tools=tools,
            checkpointer=checkpointer,
            max_steps=max_steps,
            max_tool_calls=max_tool_calls,
            token_budget=token_budget,
            max_wall_time=max_wall_time,
            context_max_tokens=context_max_tokens,
            tool_cache=tool_cache,
            memory_backend=memory_backend,
            idempotency_store=idempotency_store,
            trace_store=trace_store,
            profile_store=profile_store,
            user_role=user_role,
            skill_registry=skill_registry,
        )
    )


async def resume_graph_sync(
    resume_req: AgentResumeRequest,
    llm: Any,
    tools: list[BaseTool],
    checkpointer: Any,
    *,
    tool_cache: Optional[ReadOnlyToolCache] = None,
    memory_backend: Optional[MemoryBackend] = None,
    idempotency_store: Optional[IdempotencyStore] = None,
    trace_store: Optional[TraceStore] = None,
    profile_store: Optional[UserProfileStore] = None,
    skill_registry: Optional[SkillRegistry] = None,
) -> AgentSyncResponse:
    return await _collect_sync_response(
        resume_graph_stream(
            resume_req,
            llm=llm,
            tools=tools,
            checkpointer=checkpointer,
            tool_cache=tool_cache,
            memory_backend=memory_backend,
            idempotency_store=idempotency_store,
            trace_store=trace_store,
            profile_store=profile_store,
            skill_registry=skill_registry,
        )
    )


async def get_graph_run_state(checkpointer: Any, run_id: str) -> Optional[dict[str, Any]]:
    """Inspect a persisted LangGraph thread via native aget_state()."""
    graph = build_agent_graph(llm=None, tools=[], checkpointer=checkpointer)
    config = {"configurable": {"thread_id": run_id}}
    snapshot = await graph.aget_state(config)
    if not snapshot or not snapshot.values:
        return None

    values = snapshot.values
    next_nodes = list(snapshot.next or ())
    interrupts = []
    for task in snapshot.tasks or ():
        for intr in getattr(task, "interrupts", ()) or ():
            val = getattr(intr, "value", intr)
            interrupts.append(val)

    status = "paused" if interrupts else ("blocked" if values.get("blocked") else "completed")
    return {
        "run_id": run_id,
        "trace_id": str(values.get("trace_id") or ""),
        "user_id": str(values.get("user_id") or "default"),
        "status": status,
        "next_nodes": next_nodes,
        "step": int(values.get("step") or 0),
        "city": str(values.get("city") or "北京"),
        "user_input": str(values.get("user_input") or ""),
        "interrupt": interrupts[0] if interrupts else values.get("interrupt_payload"),
        "trace": list(values.get("trace") or []),
        "reasoning_mode": values.get("reasoning_mode") or "direct",
        "execution_plan": list(values.get("execution_plan") or []),
        "answer": values.get("answer"),
    }


def get_graph_mermaid() -> str:
    """Return the compiled LangGraph topology as a Mermaid flowchart string."""
    graph = build_agent_graph(llm=None, tools=[], checkpointer=None)
    return graph.get_graph().draw_mermaid()
