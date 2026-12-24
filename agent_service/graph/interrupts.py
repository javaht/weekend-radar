from __future__ import annotations

import json
import time
from typing import Any

from langchain_core.messages import ToolMessage

from ..location import get_suggested_districts, resolve_location
from ..runtime.requirements import extract_requirements
from ..schemas import (
    ClarificationOption,
    ClarificationPayload,
    InterruptPayload,
    LocationRequestPayload,
    ReActStep,
)
from .state import AgentGraphState, emit_event


def normalize_clarification_options(raw_opts: Any) -> list[ClarificationOption]:
    if not isinstance(raw_opts, list):
        return []
    out: list[ClarificationOption] = []
    for item in raw_opts[:6]:
        if isinstance(item, dict):
            label = str(item.get("label") or item.get("value") or "").strip()
            if not label:
                continue
            desc = str(item.get("description") or "").strip() or None
            val = str(item.get("value") or label).strip()
            out.append(ClarificationOption(label=label, description=desc, value=val))
        elif isinstance(item, str) and item.strip():
            lbl = item.strip()
            out.append(ClarificationOption(label=lbl, value=lbl))
    return out


def defer_sibling_tool_calls(
    pending_rest: list[dict[str, Any]],
    step: int,
    note: str,
) -> list[ToolMessage]:
    """Emit synthetic ToolMessages for deferred sibling calls so tool_call_id pairing stays valid."""
    msgs: list[ToolMessage] = []
    for idx, sib in enumerate(pending_rest):
        sib_name = str(sib.get("name") or "")
        sib_id = str(sib.get("id") or f"call_{step}_defer_{idx}_{sib_name}")
        obs = json.dumps(
            {"ok": False, "deferred": True, "note": note},
            ensure_ascii=False,
        )
        msgs.append(ToolMessage(content=obs, tool_call_id=sib_id, name=sib_name))
    return msgs


def build_interactive_interrupt_payload(
    *,
    run_id: str,
    step: int,
    tool_name: str,
    args: dict[str, Any],
    city: str,
    reason: str,
) -> dict[str, Any]:
    if tool_name == "request_user_location":
        target_city = str(args.get("city") or city or "北京").strip() or "北京"
        return InterruptPayload(
            run_id=run_id,
            step=step,
            kind="location_request",
            tool_name=tool_name,
            tool_args=args,
            risk_level="low",
            reason=reason,
            editable_fields=[],
            location_prompt=LocationRequestPayload(
                city=target_city,
                reason=reason,
                suggested_districts=get_suggested_districts(target_city, limit=8),
            ),
        ).model_dump()

    opts = normalize_clarification_options(args.get("options"))
    clar_payload = ClarificationPayload(
        question=str(args.get("question") or reason).strip(),
        reason=str(args.get("reason") or "").strip(),
        options=opts,
        allow_multiple=bool(args.get("allow_multiple", False)),
        allow_custom_input=bool(args.get("allow_custom_input", True)),
        input_placeholder=str(
            args.get("input_placeholder") or "或直接输入你的具体需求..."
        ),
    )
    return InterruptPayload(
        run_id=run_id,
        step=step,
        kind="clarification",
        tool_name=tool_name,
        tool_args=args,
        risk_level="low",
        reason=clar_payload.question,
        editable_fields=[],
        clarification=clar_payload,
    ).model_dump()


def finish_interactive_resume(
    *,
    state: AgentGraphState,
    intr_dict: dict[str, Any],
    pending: list[dict[str, Any]],
    step: int,
    name: str,
    orig_args: dict[str, Any],
    call_id: str,
    obs_obj: dict[str, Any],
    obs_summary: str,
    approval_status: str,
    defer_note: str,
    resumed_trace_id: str,
    extra_updates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Emit tool_end, record trace, defer sibling calls, and resume ReAct loop."""
    obs_str = json.dumps(obs_obj, ensure_ascii=False)
    policy_reason = str(intr_dict.get("reason") or "")
    step_rec = ReActStep(
        step=step,
        thought=state.get("current_thought") or "",
        tool_name=name,
        tool_args=orig_args,
        observation_summary=obs_summary,
        ok=True,
        policy_action="require_approval",
        policy_reason=policy_reason,
        approval_status=approval_status,
    ).model_dump()
    emit_event(
        {
            "type": "tool_end",
            "step": step,
            "tool_name": name,
            "tool_args": orig_args,
            "observation_summary": obs_summary,
            "ok": True,
            "policy_action": "require_approval",
            "policy_reason": policy_reason,
            "approval_status": approval_status,
        }
    )
    seen_interactive = list(state.get("seen_interactive_tools") or [])
    if name not in seen_interactive:
        seen_interactive.append(name)
    msgs_out = [
        ToolMessage(content=obs_str, tool_call_id=call_id, name=name),
        *defer_sibling_tool_calls(pending[1:], step, defer_note),
    ]
    out: dict[str, Any] = {
        "approval_decision": "answered",
        "ready_batch": [],
        "pending_tool_calls": [],
        "seen_interactive_tools": seen_interactive,
        "trace": [*list(state.get("trace") or []), step_rec],
        "messages": msgs_out,
        "interrupt_payload": None,
        "approved_args": None,
        "approval_status": None,
    }
    if extra_updates:
        out.update(extra_updates)
    if resumed_trace_id:
        out["trace_id"] = resumed_trace_id
    return out


def handle_human_approval_resume(
    state: AgentGraphState,
    intr_dict: dict[str, Any],
    resume_val: Any,
) -> dict[str, Any]:
    """Process the user's resume payload after interrupt() returns."""
    resume_data = resume_val if isinstance(resume_val, dict) else {}
    intr_kind = str(intr_dict.get("kind") or "tool_approval")
    decision = str(resume_data.get("decision") or "reject")
    edited_args = resume_data.get("edited_args")
    comment = resume_data.get("comment")
    resumed_trace_id = str(resume_data.get("trace_id") or "").strip()
    resumed_at = float(resume_data.get("resumed_at") or time.monotonic())

    pending = list(state.get("pending_tool_calls") or [])
    tc = pending[0]
    step = int(state.get("step") or 1)
    name = str(tc.get("name") or "")
    orig_args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
    call_id = str(tc.get("id") or f"call_{step}_{name}")

    if intr_kind == "location_request":
        raw_loc = resume_data.get("location")
        updated_loc = state.get("user_location")
        if decision == "provide_location" and isinstance(raw_loc, dict):
            resolved = resolve_location(
                city=raw_loc.get("city") or state.get("city"),
                lat=raw_loc.get("lat"),
                lon=raw_loc.get("lon"),
                district=raw_loc.get("district"),
                area=raw_loc.get("area"),
                source=raw_loc.get("source"),
            )
            updated_loc = resolved
            obs_obj = {"ok": True, "granted": True, **resolved}
            loc_label = (
                resolved.get("label")
                or resolved.get("district")
                or resolved.get("area")
                or "已定位"
            )
            obs_summary = f"用户已授权位置：{loc_label}"
            approval_status = "approved"
        else:
            obs_obj = {
                "ok": True,
                "granted": False,
                "note": "用户暂不提供具体位置，请按当前城市全城综合推荐，切勿再次调用 request_user_location。",
            }
            obs_summary = "用户暂不提供位置，按全城推荐"
            approval_status = "rejected"

        return finish_interactive_resume(
            state=state,
            intr_dict=intr_dict,
            pending=pending,
            step=step,
            name=name,
            orig_args=orig_args,
            call_id=call_id,
            obs_obj=obs_obj,
            obs_summary=obs_summary,
            approval_status=approval_status,
            defer_note="已处理位置授权，请结合最新位置重新调用工具。",
            resumed_trace_id=resumed_trace_id,
            extra_updates={
                "user_location": updated_loc,
                "started_at": resumed_at,
                "stop_reason": "",
                "early_stop_note": "",
            },
        )

    if intr_kind == "clarification":
        raw_sel = resume_data.get("selected_options")
        sel = (
            [str(x).strip() for x in raw_sel if str(x).strip()]
            if isinstance(raw_sel, list)
            else []
        )
        custom = str(resume_data.get("custom_input") or "").strip()
        if decision == "clarify" and (sel or custom):
            parts: list[str] = []
            if sel:
                parts.append("已选：" + "、".join(sel))
            if custom:
                parts.append(f"补充：{custom}")
            summary_txt = "；".join(parts)
            obs_obj = {
                "ok": True,
                "answered": True,
                "selected_options": sel,
                "custom_input": custom,
                "summary": summary_txt,
            }
            obs_summary = f"用户补充需求：{summary_txt}"
            approval_status = "approved"
        else:
            obs_obj = {
                "ok": True,
                "answered": False,
                "note": "用户跳过细化问题，请直接基于当前城市热门活动做综合推荐，不要再次追问。",
            }
            obs_summary = "用户跳过补充，按综合推荐"
            approval_status = "rejected"

        requirements = state.get("event_requirements") or {}
        if obs_obj["answered"]:
            for response in ("、".join(sel), custom):
                if response:
                    requirements = extract_requirements(response, state.get("city") or "北京", requirements)
            obs_obj["event_requirements"] = requirements
        return finish_interactive_resume(
            state=state,
            intr_dict=intr_dict,
            pending=pending,
            step=step,
            name=name,
            orig_args=orig_args,
            call_id=call_id,
            obs_obj=obs_obj,
            obs_summary=obs_summary,
            approval_status=approval_status,
            defer_note="用户已反馈补充需求，请结合新需求重新选择或调用工具。",
            resumed_trace_id=resumed_trace_id,
            extra_updates={
                "event_requirements": requirements,
                "started_at": resumed_at,
                "stop_reason": "",
                "early_stop_note": "",
            },
        )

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
        out_exec: dict[str, Any] = {
            "approval_decision": "execute",
            "ready_batch": [tc],
            "pending_tool_calls": pending[1:],
            "approved_args": effective_args,
            "approval_status": approval_status,
            "started_at": resumed_at,
            "stop_reason": "",
            "early_stop_note": "",
        }
        if resumed_trace_id:
            out_exec["trace_id"] = resumed_trace_id
        return out_exec

    reason_note = str(comment or "").strip() or "用户拒绝执行该操作"
    obs_str = json.dumps(
        {
            "ok": False,
            "rejected_by_user": True,
            "error_code": "USER_REJECTED",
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
        error_code="USER_REJECTED",
    ).model_dump()

    emit_event(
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
            "error_code": "USER_REJECTED",
        }
    )
    trace = [*list(state.get("trace") or []), step_rec]
    out_rej: dict[str, Any] = {
        "approval_decision": "rejected",
        "ready_batch": [],
        "pending_tool_calls": pending[1:],
        "trace": trace,
        "messages": [ToolMessage(content=obs_str, tool_call_id=call_id, name=name)],
        "interrupt_payload": None,
        "approved_args": None,
        "approval_status": None,
        "started_at": resumed_at,
        "stop_reason": "",
        "early_stop_note": "",
    }
    if resumed_trace_id:
        out_rej["trace_id"] = resumed_trace_id
    return out_rej
