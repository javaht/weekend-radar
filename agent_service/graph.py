from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from typing import Annotated, Any, AsyncGenerator, Optional, TypedDict

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command, interrupt

from .context_manager import build_initial_messages, compact_messages_for_llm
from .guardrails import (
    READ_ONLY_TOOLS,
    canonical_tool_call_key,
    check_input_guardrail,
    evaluate_tool_policy,
    redact_secrets,
    sanitize_structured_answer,
)
from .loop_controls import (
    ConvergenceTracker,
    TokenBudget,
    build_partial_result,
    compress_observation,
    extract_tool_defaults,
    is_converging,
)
from .prompts import build_structured_synthesis_instruction, current_date_context
from .schemas import (
    AgentChatRequest,
    AgentResumeRequest,
    AgentStructuredAnswer,
    AgentSyncResponse,
    ChatHistoryItem,
    InterruptPayload,
    ReActStep,
)
from .tool_cache import ReadOnlyToolCache
from .tools import summarize_tool_observation

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


class AgentGraphState(TypedDict, total=False):
    messages: Annotated[list[BaseMessage], add_messages]
    run_id: str
    city: str
    active_tab: str
    page_summary: Optional[str]
    filters: Optional[dict[str, Any]]
    user_input: str
    history: list[dict[str, str]]
    step: int
    max_steps: int
    max_tool_calls: int
    context_max_tokens: int
    started_at: float
    max_wall_time: float
    total_tool_calls: int
    seen_calls: list[str]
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


def _emit(payload: dict[str, Any]) -> None:
    """Safely emit custom SSE events when running under LangGraph stream_mode='custom'."""
    try:
        writer = get_stream_writer()
        writer(payload)
    except Exception:
        pass


def _extract_raw_text(content: Any) -> str:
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


def _extract_text(content: Any) -> str:
    return _extract_raw_text(content).strip()


def _parse_json_answer(raw_text: str) -> AgentStructuredAnswer:
    text = raw_text.strip()
    fence_match = _JSON_FENCE_RE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()

    try:
        return AgentStructuredAnswer.model_validate_json(text)
    except Exception:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            return AgentStructuredAnswer.model_validate_json(text[start : end + 1])
        raise


def _coerce_structured_answer(result: Any) -> AgentStructuredAnswer:
    if isinstance(result, AgentStructuredAnswer):
        return result
    if hasattr(result, "model_dump"):
        return AgentStructuredAnswer.model_validate(result.model_dump())
    if isinstance(result, dict):
        return AgentStructuredAnswer.model_validate(result)
    if isinstance(result, str):
        return _parse_json_answer(result)
    raise TypeError(f"Unsupported structured output type: {type(result)!r}")


async def synthesize_structured_answer(
    llm: Any,
    messages: list[BaseMessage],
    user_message: str,
    draft_text: str = "",
    *,
    budget: Optional[TokenBudget] = None,
) -> AgentStructuredAnswer:
    """Convert ReAct conversation + tool observations into a validated AgentStructuredAnswer."""
    synthesis_instruction = build_structured_synthesis_instruction(
        user_message, json_mode=False
    )
    synthesis_messages = [*messages, HumanMessage(content=synthesis_instruction)]

    if hasattr(llm, "with_structured_output"):
        try:
            structured_llm = llm.with_structured_output(
                AgentStructuredAnswer, method="function_calling"
            )
            raw_structured = None
            if hasattr(structured_llm, "astream"):
                try:
                    prev_summary = ""
                    last_chunk = None
                    async for chunk in structured_llm.astream(synthesis_messages):
                        last_chunk = chunk
                        curr_summary = ""
                        if isinstance(chunk, dict):
                            curr_summary = str(chunk.get("summary") or "")
                        elif hasattr(chunk, "summary"):
                            curr_summary = str(getattr(chunk, "summary") or "")
                        if curr_summary and curr_summary.startswith(prev_summary):
                            delta = curr_summary[len(prev_summary) :]
                            if delta:
                                _emit({"type": "token", "delta": delta})
                            prev_summary = curr_summary
                    raw_structured = last_chunk
                except Exception:
                    raw_structured = None

            if raw_structured is None:
                raw_structured = await structured_llm.ainvoke(synthesis_messages)

            answer = _coerce_structured_answer(raw_structured)
            if budget is not None:
                budget.record_llm_call(
                    AIMessage(content=answer.model_dump_json()),
                    synthesis_messages,
                )
            return answer
        except Exception:
            pass

    try:
        json_instruction = build_structured_synthesis_instruction(
            user_message, json_mode=True
        )
        fallback_messages = [*messages, HumanMessage(content=json_instruction)]
        ai_msg = await llm.ainvoke(fallback_messages)
        if budget is not None:
            budget.record_llm_call(ai_msg, fallback_messages)
        raw_text = _extract_text(getattr(ai_msg, "content", ai_msg))
        return _parse_json_answer(raw_text)
    except Exception:
        pass

    return AgentStructuredAnswer(
        summary=draft_text or "已完成信息检索，但未能生成结构化结果，请换个问法再试。",
        recommendations=[],
        weather_tip=None,
        follow_up_questions=[],
    )


async def _execute_tool_call(
    tool_map: dict[str, BaseTool],
    name: str,
    args: dict[str, Any],
) -> tuple[str, bool]:
    tool = tool_map.get(name)
    if tool is None:
        return (
            json.dumps(
                {"error": f"未知工具 '{name}'，请从可用工具列表中选择。"},
                ensure_ascii=False,
            ),
            False,
        )
    try:
        raw_obs = await tool.ainvoke(args)
        obs_str = (
            raw_obs
            if isinstance(raw_obs, str)
            else json.dumps(raw_obs, ensure_ascii=False)
        )
        return obs_str, True
    except Exception as exc:
        return (
            json.dumps(
                {"error": f"工具执行失败: {exc}"},
                ensure_ascii=False,
            ),
            False,
        )


def _normalize_tool_call(tc: Any) -> dict[str, Any]:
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


def _to_serializable_ai_message(msg: Any) -> AIMessage:
    """Convert AIMessageChunk or dict-like response to a clean AIMessage for checkpointer serde."""
    if type(msg) is AIMessage:
        return msg
    raw_calls = getattr(msg, "tool_calls", None) or []
    tool_calls = [_normalize_tool_call(tc) for tc in raw_calls]
    resp_meta = getattr(msg, "response_metadata", None)
    usage_meta = getattr(msg, "usage_metadata", None)
    return AIMessage(
        content=getattr(msg, "content", "") or "",
        tool_calls=tool_calls,
        response_metadata=dict(resp_meta) if isinstance(resp_meta, dict) else {},
        usage_metadata=dict(usage_meta) if isinstance(usage_meta, dict) else None,
        id=getattr(msg, "id", None),
    )


async def _invoke_agent_model(
    llm_with_tools: Any,
    input_msgs: list[BaseMessage],
) -> AIMessage:
    """Stream text tokens in real time while still detecting tool calls cleanly."""
    if not hasattr(llm_with_tools, "astream"):
        raw = await llm_with_tools.ainvoke(input_msgs)
        return _to_serializable_ai_message(raw)

    agg: Any = None
    saw_tool_chunk = False
    try:
        async for chunk in llm_with_tools.astream(input_msgs):
            agg = chunk if agg is None else (agg + chunk)
            if getattr(chunk, "tool_call_chunks", None) or getattr(chunk, "tool_calls", None):
                saw_tool_chunk = True
            if not saw_tool_chunk:
                delta = _extract_raw_text(getattr(chunk, "content", ""))
                if delta:
                    _emit({"type": "token", "delta": delta})
    except Exception:
        if agg is None:
            raw = await llm_with_tools.ainvoke(input_msgs)
            return _to_serializable_ai_message(raw)
        raise

    if agg is None:
        return AIMessage(content="")
    return _to_serializable_ai_message(agg)


def build_agent_graph(
    llm: Any = None,
    tools: list[BaseTool] | None = None,
    checkpointer: Any = None,
    tool_cache: Optional[ReadOnlyToolCache] = None,
):
    """Build and compile the LangGraph StateGraph for Weekend Radar ReAct Agent."""
    tool_list = list(tools or [])
    tool_map = {t.name: t for t in tool_list}
    tool_defaults = extract_tool_defaults(tool_list)
    active_cache = tool_cache if tool_cache is not None else ReadOnlyToolCache()

    async def input_guard_node(state: AgentGraphState) -> dict[str, Any]:
        user_input = (state.get("user_input") or "").strip()
        guard = check_input_guardrail(user_input)
        if not guard.allowed:
            ans = AgentStructuredAnswer(
                summary=guard.reply,
                recommendations=[],
                weather_tip=None,
                follow_up_questions=[],
            ).model_dump()
            _emit(
                {
                    "type": "guardrail",
                    "stage": "input",
                    "action": "deny",
                    "reason": guard.reason,
                }
            )
            _emit(
                {
                    "type": "answer",
                    "data": ans,
                    "trace": [],
                    "status": "blocked",
                    "stop_reason": "input_guardrail_blocked",
                    "token_usage": {},
                    "elapsed_ms": 0,
                    "cache_hits": 0,
                }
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
        raw_history = state.get("history") or []
        history_items = [ChatHistoryItem.model_validate(h) for h in raw_history]
        ctx_limit = int(state.get("context_max_tokens") or 8000)
        history_budget = max(600, min(2600, int(ctx_limit * 0.28)))

        init_msgs = build_initial_messages(
            user_input=user_input,
            history=history_items,
            today=today,
            weekday=weekday,
            city=city,
            active_tab=active_tab,
            page_summary=state.get("page_summary"),
            filters=state.get("filters"),
            max_history_tokens=history_budget,
        )
        return {"blocked": False, "messages": init_msgs, "step": 0}

    async def agent_node(state: AgentGraphState) -> dict[str, Any]:
        if llm is None:
            raise RuntimeError("LLM instance is required to run agent_node.")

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
        _emit(
            {
                "type": "status",
                "stage": "thinking",
                "step": step,
                "node": "agent_node",
            }
        )

        ctx_limit = int(state.get("context_max_tokens") or 8000)
        compacted_msgs, ctx_meta = compact_messages_for_llm(
            list(state.get("messages") or []),
            max_context_tokens=ctx_limit,
        )
        if ctx_meta["compacted_tool_msgs"] > 0 or ctx_meta["dropped_history_msgs"] > 0:
            _emit(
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

        llm_with_tools = llm.bind_tools(tool_list)
        ai_msg = await _invoke_agent_model(llm_with_tools, compacted_msgs)
        budget.record_llm_call(ai_msg, compacted_msgs)

        text_content = _extract_text(getattr(ai_msg, "content", ""))
        raw_calls = getattr(ai_msg, "tool_calls", None) or []
        pending = [_normalize_tool_call(tc) for tc in raw_calls]

        return {
            "messages": [ai_msg],
            "step": step,
            "draft_text": text_content or state.get("draft_text", ""),
            "current_thought": text_content,
            "pending_tool_calls": pending,
            "token_budget_state": budget.to_dict(),
        }

    async def policy_gate_node(state: AgentGraphState) -> dict[str, Any]:
        pending = list(state.get("pending_tool_calls") or [])
        step = int(state.get("step") or 1)
        temp_seen = list(state.get("seen_calls") or [])
        temp_total = int(state.get("total_tool_calls") or 0)
        max_tool_calls = int(state.get("max_tool_calls") or 6)

        ready_batch: list[dict[str, Any]] = []
        denied_messages: list[ToolMessage] = []
        new_trace_items: list[dict[str, Any]] = []

        idx = 0
        while idx < len(pending):
            tc = pending[idx]
            name = str(tc.get("name") or "")
            args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
            call_id = str(tc.get("id") or f"call_{step}_{idx}_{name}")

            decision = evaluate_tool_policy(
                tool_name=name,
                tool_args=args,
                seen_calls=temp_seen,
                total_calls=temp_total,
                max_tool_calls=max_tool_calls,
                tool_defaults=tool_defaults,
            )

            if decision.action == "deny":
                obs_str = json.dumps(
                    {"policy_denied": True, "tool_name": name, "reason": decision.reason},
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
                ).model_dump()

                _emit(
                    {
                        "type": "guardrail",
                        "stage": "tool",
                        "action": "deny",
                        "tool_name": name,
                        "reason": decision.reason,
                    }
                )
                _emit(
                    {
                        "type": "tool_end",
                        "step": step,
                        "tool_name": name,
                        "tool_args": args,
                        "observation_summary": obs_summary,
                        "ok": False,
                        "policy_action": "deny",
                        "policy_reason": decision.reason,
                    }
                )
                new_trace_items.append(step_rec)
                denied_messages.append(
                    ToolMessage(content=obs_str, tool_call_id=call_id, name=name)
                )
                idx += 1
                continue

            if decision.action == "require_approval":
                # If read-only calls already batched ahead of this approval tool, execute them in parallel first.
                if ready_batch:
                    break
                payload = InterruptPayload(
                    run_id=str(state.get("run_id") or ""),
                    step=step,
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
                    "trace": trace,
                    "interrupt_payload": payload,
                    "approved_args": None,
                    "approval_status": None,
                }
                if denied_messages:
                    out["messages"] = denied_messages
                return out

            # decision.action == "allow" -> group into concurrent read-only batch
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
            "trace": trace,
            "interrupt_payload": None,
            "approved_args": None,
            "approval_status": None,
        }
        if denied_messages:
            out["messages"] = denied_messages
        return out

    async def human_approval_node(state: AgentGraphState) -> dict[str, Any]:
        # Keep everything before interrupt() pure and side-effect-free for deterministic resume.
        intr_dict = state.get("interrupt_payload") or {}
        resume_val = interrupt(intr_dict)

        resume_data = resume_val if isinstance(resume_val, dict) else {}
        decision = str(resume_data.get("decision") or "reject")
        edited_args = resume_data.get("edited_args")
        comment = resume_data.get("comment")

        pending = list(state.get("pending_tool_calls") or [])
        tc = pending[0]
        step = int(state.get("step") or 1)
        name = str(tc.get("name") or "")
        orig_args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        call_id = str(tc.get("id") or f"call_{step}_{name}")

        if decision in ("approve", "edit"):
            effective_args = dict(orig_args)
            if decision == "edit" and isinstance(edited_args, dict):
                allowed_fields = set(intr_dict.get("editable_fields") or [])
                for k, v in edited_args.items():
                    if not allowed_fields or k in allowed_fields:
                        effective_args[k] = v
            approval_status = (
                "edited"
                if (decision == "edit" and effective_args != orig_args)
                else "approved"
            )
            return {
                "approval_decision": "execute",
                "ready_batch": [tc],
                "pending_tool_calls": pending[1:],
                "approved_args": effective_args,
                "approval_status": approval_status,
            }

        reason_note = str(comment or "").strip() or "用户拒绝执行该操作"
        obs_str = json.dumps(
            {
                "rejected_by_user": True,
                "tool_name": name,
                "comment": reason_note,
            },
            ensure_ascii=False,
        )
        obs_summary = f"人工拒绝：{reason_note}"
        policy_reason = str(intr_dict.get("reason") or "")
        step_rec = ReActStep(
            step=step,
            thought=state.get("current_thought") or "",
            tool_name=name,
            tool_args=orig_args,
            observation_summary=obs_summary,
            ok=False,
            policy_action="require_approval",
            policy_reason=policy_reason,
            approval_status="rejected",
        ).model_dump()

        _emit(
            {
                "type": "tool_end",
                "step": step,
                "tool_name": name,
                "tool_args": orig_args,
                "observation_summary": obs_summary,
                "ok": False,
                "policy_action": "require_approval",
                "policy_reason": policy_reason,
                "approval_status": "rejected",
            }
        )
        trace = [*list(state.get("trace") or []), step_rec]
        return {
            "approval_decision": "rejected",
            "ready_batch": [],
            "pending_tool_calls": pending[1:],
            "trace": trace,
            "messages": [ToolMessage(content=obs_str, tool_call_id=call_id, name=name)],
            "interrupt_payload": None,
            "approved_args": None,
            "approval_status": None,
        }

    async def execute_tool_node(state: AgentGraphState) -> dict[str, Any]:
        batch = list(state.get("ready_batch") or [])
        if not batch:
            return {"ready_batch": []}

        step = int(state.get("step") or 1)
        thought = state.get("current_thought") or ""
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
            _emit(
                {
                    "type": "tool_start",
                    "step": step,
                    "tool_name": name,
                    "tool_args": effective_args,
                    "thought": thought,
                }
            )

        async def _run_one(
            name: str, effective_args: dict[str, Any]
        ) -> tuple[str, bool, bool, int]:
            t0 = time.monotonic()
            if not approval_status and name in READ_ONLY_TOOLS:
                cached = active_cache.get(name, effective_args, tool_defaults=tool_defaults)
                if cached is not None:
                    elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))
                    return cached, True, True, elapsed_ms

            obs_str, ok = await _execute_tool_call(tool_map, name, effective_args)
            elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))
            if ok and not approval_status and name in READ_ONLY_TOOLS:
                active_cache.set(name, effective_args, obs_str, tool_defaults=tool_defaults)
            elif ok and name in ("trigger_city_crawl", "send_weekend_digest"):
                active_cache.invalidate_city(str(effective_args.get("city") or ""))
            return obs_str, ok, False, elapsed_ms

        results = await asyncio.gather(
            *(_run_one(name, args) for name, args, _ in prepared)
        )

        seen_calls = list(state.get("seen_calls") or [])
        total_tool_calls = int(state.get("total_tool_calls") or 0)
        cache_hits = int(state.get("cache_hits") or 0)
        observations = list(state.get("observations") or [])
        trace = list(state.get("trace") or [])
        tool_messages: list[ToolMessage] = []
        step_obs_for_conv: list[tuple[str, str, bool]] = []

        for (name, effective_args, call_id), (obs_str, ok, cache_hit, duration_ms) in zip(
            prepared, results
        ):
            seen_calls.append(
                canonical_tool_call_key(name, effective_args, tool_defaults=tool_defaults)
            )
            total_tool_calls += 1
            if cache_hit:
                cache_hits += 1
            if ok:
                observations.append(obs_str)
            step_obs_for_conv.append((name, obs_str, ok))

            obs_summary = (
                summarize_tool_observation(name, obs_str)
                if ok
                else f"工具执行异常：{obs_str[:120]}"
            )
            if cache_hit:
                obs_summary = f"{obs_summary}（命中缓存）"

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
            ).model_dump()
            trace.append(step_rec)

            _emit(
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
                }
            )

            # 双轨策略：完整原文留在 observations 做防幻觉校验，上下文 ToolMessage 用压缩版降本省 Token
            ctx_obs = (
                compress_observation(name, obs_str, max_chars=2400) if ok else obs_str
            )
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
            _emit(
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
        }

    async def finalize_node(state: AgentGraphState) -> dict[str, Any]:
        trace = list(state.get("trace") or [])
        draft_text = str(state.get("draft_text") or "")
        observations = list(state.get("observations") or [])
        budget = TokenBudget.from_dict(state.get("token_budget_state"))
        stop_reason = str(state.get("stop_reason") or "completed")
        early_stop_note = str(state.get("early_stop_note") or "")
        cache_hits = int(state.get("cache_hits") or 0)
        started_at = float(state.get("started_at") or 0.0)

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
            _emit(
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
                _emit(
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
            _emit(
                {
                    "type": "status",
                    "stage": "structuring",
                    "step": len(trace) + 1,
                    "node": "finalize_node",
                }
            )
            ctx_limit = int(state.get("context_max_tokens") or 8000)
            compacted_msgs, _ = compact_messages_for_llm(
                list(state.get("messages") or []),
                max_context_tokens=ctx_limit,
            )
            raw_answer = await synthesize_structured_answer(
                llm,
                compacted_msgs,
                user_message=str(state.get("user_input") or ""),
                draft_text=draft_text,
                budget=budget,
            )
            answer, guard_meta = sanitize_structured_answer(raw_answer, observations)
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
                    reasons.append(f"过滤 {guard_meta['stripped_recs']} 条未在工具结果中出现的活动")
                _emit(
                    {
                        "type": "guardrail",
                        "stage": "output",
                        "action": "sanitize",
                        "reason": "；".join(reasons),
                    }
                )

        elapsed_ms = max(0, int((time.monotonic() - started_at) * 1000)) if started_at > 0 else 0
        usage = budget.usage_summary()
        usage["cache_hits"] = cache_hits
        usage["elapsed_ms"] = elapsed_ms

        ans_dict = answer.model_dump()
        _emit(
            {
                "type": "answer",
                "data": ans_dict,
                "trace": trace,
                "status": final_status,
                "stop_reason": stop_reason,
                "token_usage": usage,
                "elapsed_ms": elapsed_ms,
                "cache_hits": cache_hits,
            }
        )
        return {
            "answer": ans_dict,
            "status": final_status,
            "stop_reason": stop_reason,
            "token_budget_state": budget.to_dict(),
        }

    def route_after_input(state: AgentGraphState) -> str:
        return "end" if state.get("blocked") else "agent"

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

    builder = StateGraph(AgentGraphState)
    builder.add_node("input_guard", input_guard_node)
    builder.add_node("agent", agent_node)
    builder.add_node("policy_gate", policy_gate_node)
    builder.add_node("human_approval", human_approval_node)
    builder.add_node("execute_tool", execute_tool_node)
    builder.add_node("finalize", finalize_node)

    builder.add_edge(START, "input_guard")
    builder.add_conditional_edges(
        "input_guard",
        route_after_input,
        {"end": END, "agent": "agent"},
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
) -> AsyncGenerator[dict[str, Any], None]:
    pending_interrupt: Optional[dict[str, Any]] = None

    async for mode, chunk in graph.astream(
        graph_input, config=config, stream_mode=["custom", "updates"]
    ):
        if mode == "custom" and isinstance(chunk, dict):
            yield chunk
        elif mode == "updates":
            intr_val = _extract_interrupt_value(chunk)
            if intr_val is not None:
                pending_interrupt = intr_val

    if pending_interrupt is not None:
        snapshot = await graph.aget_state(config)
        trace = list((snapshot.values or {}).get("trace") or [])
        yield {"type": "interrupt", "data": pending_interrupt, "trace": trace}

    yield {"type": "done"}


async def run_graph_stream(
    req: AgentChatRequest,
    llm: Any,
    tools: list[BaseTool],
    checkpointer: Any,
    max_steps: int = 5,
    max_tool_calls: int = 6,
    *,
    token_budget: int = 24000,
    max_wall_time: float = 90.0,
    context_max_tokens: int = 8000,
    tool_cache: Optional[ReadOnlyToolCache] = None,
) -> AsyncGenerator[dict[str, Any], None]:
    """Run the compiled LangGraph ReAct workflow and yield SSE-compatible events."""
    run_id = uuid.uuid4().hex[:16]
    graph = build_agent_graph(
        llm=llm,
        tools=tools,
        checkpointer=checkpointer,
        tool_cache=tool_cache,
    )
    config = {"configurable": {"thread_id": run_id}}

    initial_state: AgentGraphState = {
        "run_id": run_id,
        "city": (req.context.city or "北京").strip() or "北京",
        "active_tab": (req.context.activeTab or "intel").strip() or "intel",
        "page_summary": req.context.pageSummary,
        "filters": req.context.filters,
        "user_input": req.message.strip(),
        "history": [h.model_dump() for h in req.history],
        "step": 0,
        "max_steps": max_steps,
        "max_tool_calls": max_tool_calls,
        "context_max_tokens": context_max_tokens,
        "started_at": time.monotonic(),
        "max_wall_time": max_wall_time,
        "total_tool_calls": 0,
        "seen_calls": [],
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
    }

    async for ev in _stream_graph_execution(graph, initial_state, config):
        yield ev


async def resume_graph_stream(
    resume_req: AgentResumeRequest,
    llm: Any,
    tools: list[BaseTool],
    checkpointer: Any,
    *,
    tool_cache: Optional[ReadOnlyToolCache] = None,
) -> AsyncGenerator[dict[str, Any], None]:
    """Resume a paused LangGraph thread via Command(resume=...) and stream remaining events."""
    graph = build_agent_graph(
        llm=llm,
        tools=tools,
        checkpointer=checkpointer,
        tool_cache=tool_cache,
    )
    config = {"configurable": {"thread_id": resume_req.run_id}}

    snapshot = await graph.aget_state(config)
    if not snapshot or not snapshot.values:
        yield {"type": "error", "message": "未找到对应的暂停会话（run_id 不存在）。"}
        yield {"type": "done"}
        return

    has_interrupt = any(
        getattr(t, "interrupts", None) for t in (snapshot.tasks or ())
    )
    if not has_interrupt:
        yield {"type": "error", "message": "当前会话未处于暂停状态，无法重复恢复执行。"}
        yield {"type": "done"}
        return

    cmd = Command(
        resume={
            "decision": resume_req.decision,
            "edited_args": resume_req.edited_args,
            "comment": resume_req.comment,
        }
    )
    async for ev in _stream_graph_execution(graph, cmd, config):
        yield ev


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

    async for event in stream:
        ev_type = event.get("type")
        if (
            ev_type == "guardrail"
            and event.get("stage") == "input"
            and event.get("action") == "deny"
        ):
            status = "blocked"
        elif ev_type == "interrupt":
            status = "interrupted"
            final_interrupt = InterruptPayload.model_validate(event["data"])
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
    )


async def run_graph_sync(
    req: AgentChatRequest,
    llm: Any,
    tools: list[BaseTool],
    checkpointer: Any,
    max_steps: int = 5,
    max_tool_calls: int = 6,
    *,
    token_budget: int = 24000,
    max_wall_time: float = 90.0,
    context_max_tokens: int = 8000,
    tool_cache: Optional[ReadOnlyToolCache] = None,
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
        )
    )


async def resume_graph_sync(
    resume_req: AgentResumeRequest,
    llm: Any,
    tools: list[BaseTool],
    checkpointer: Any,
    *,
    tool_cache: Optional[ReadOnlyToolCache] = None,
) -> AgentSyncResponse:
    return await _collect_sync_response(
        resume_graph_stream(
            resume_req,
            llm=llm,
            tools=tools,
            checkpointer=checkpointer,
            tool_cache=tool_cache,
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
        "status": status,
        "next_nodes": next_nodes,
        "step": int(values.get("step") or 0),
        "city": str(values.get("city") or "北京"),
        "interrupt": interrupts[0] if interrupts else values.get("interrupt_payload"),
        "trace": list(values.get("trace") or []),
    }


def get_graph_mermaid() -> str:
    """Return the compiled LangGraph topology as a Mermaid flowchart string."""
    graph = build_agent_graph(llm=None, tools=[], checkpointer=None)
    return graph.get_graph().draw_mermaid()
