from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, AsyncGenerator, Awaitable, Callable, Optional

from ..schemas import AgentChatContext, AgentChatRequest, AgentResumeRequest, AgentSyncResponse
from ..skills import SkillRegistry
from .schemas import (
    A2AArtifact,
    A2AMessage,
    A2APart,
    A2ATask,
    A2ATaskStatus,
    AgentCapabilities,
    AgentCard,
    AgentSkillCard,
)
from .task_store import A2ATaskStore


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _rpc_ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_err(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _extract_text_and_data(message_obj: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    parts = message_obj.get("parts") or []
    texts: list[str] = []
    data_merged: dict[str, Any] = {}
    for p in parts:
        if not isinstance(p, dict):
            continue
        kind = str(p.get("kind") or ("text" if "text" in p else "data"))
        if kind == "text" and isinstance(p.get("text"), str) and p["text"].strip():
            texts.append(p["text"].strip())
        elif kind == "data" and isinstance(p.get("data"), dict):
            data_merged.update(p["data"])
    return "\n".join(texts).strip(), data_merged


def _build_resume_from_message(
    run_id: str,
    interrupt_info: dict[str, Any],
    text: str,
    data: dict[str, Any],
) -> AgentResumeRequest:
    kind = str(interrupt_info.get("kind") or "tool_approval")
    if isinstance(data.get("decision"), str):
        return AgentResumeRequest(
            run_id=run_id,
            decision=data["decision"],
            edited_args=data.get("edited_args"),
            comment=data.get("comment") or text or None,
            selected_options=data.get("selected_options"),
            custom_input=data.get("custom_input") or (text or None),
            location=data.get("location"),
        )
    low = text.lower().strip()
    if kind == "plan_approval":
        if any(k in low for k in ("批准", "确认", "同意", "approve", "ok", "继续")):
            return AgentResumeRequest(run_id=run_id, decision="approve_plan")
        if any(k in low for k in ("取消", "放弃", "cancel", "reject", "算了")):
            return AgentResumeRequest(run_id=run_id, decision="cancel_plan", comment=text)
        return AgentResumeRequest(run_id=run_id, decision="revise_plan", comment=text)
    if kind == "clarification":
        return AgentResumeRequest(
            run_id=run_id,
            decision="clarify",
            custom_input=text or None,
        )
    if kind == "location_request":
        if any(k in low for k in ("跳过", "不提供", "skip", "reject")):
            return AgentResumeRequest(run_id=run_id, decision="reject")
        return AgentResumeRequest(
            run_id=run_id,
            decision="provide_location",
            location={"district": text, "source": "manual"} if text else None,
        )
    if any(k in low for k in ("批准", "同意", "approve", "执行")):
        return AgentResumeRequest(run_id=run_id, decision="approve")
    return AgentResumeRequest(run_id=run_id, decision="reject", comment=text or "外部 A2A 拒绝")


RunChatFn = Callable[[AgentChatRequest], Awaitable[AgentSyncResponse]]
ResumeChatFn = Callable[[AgentResumeRequest], Awaitable[AgentSyncResponse]]
RunStreamFn = Callable[[AgentChatRequest], AsyncGenerator[dict[str, Any], None]]
ResumeStreamFn = Callable[[AgentResumeRequest], AsyncGenerator[dict[str, Any], None]]


class WeekendRadarA2AServer:
    """Minimal zero-dependency A2A JSON-RPC 2.0 server backed by SQLite A2ATaskStore.

    Implements a **subset** of A2A 0.2.5: agent-card discovery, ``message/send``,
    ``message/stream`` (SSE-framed, not incremental — see ``stream_jsonrpc``),
    ``tasks/get``, ``tasks/cancel`` and a non-standard ``tasks/list``. Absent:
    ``tasks/resubscribe``, push notification configuration, and per-step streaming
    progress.
    """

    def __init__(
        self,
        task_store: Optional[A2ATaskStore] = None,
        skill_registry: Optional[SkillRegistry] = None,
    ) -> None:
        self.task_store = task_store if task_store is not None else A2ATaskStore()
        self.skill_registry = skill_registry

    def build_agent_card(self, base_url: str) -> dict[str, Any]:
        root = base_url.rstrip("/")
        skills: list[AgentSkillCard] = [
            AgentSkillCard(
                id="weekend-discovery",
                name="周末活动发现与检索",
                description="基于 Hybrid RAG（FTS5 + 向量 + RRF + 重排 + HyDE + GraphRAG）检索 13 城线下活动。",
                tags=["events", "hybrid-rag", "graph-rag"],
                examples=["这周末北京有什么免费室内看展？"],
            ),
            AgentSkillCard(
                id="tot-itinerary-planner",
                name="天气感知 ToT 行程规划",
                description="结合周末天气与同区顺路边，通过束搜索规划 1~3 天周末路线并输出备选对比。",
                tags=["planning", "tot", "weather"],
                examples=["帮我规划周五晚加周六日的北京顺路行程"],
            ),
            AgentSkillCard(
                id="sandbox-analysis",
                name="活动数据沙箱精算",
                description="在隔离 Python 沙箱中统计城区分布、免费占比、均价与预算组合。",
                tags=["sandbox", "analytics", "budget"],
                examples=["统计北京本周末各区活动分布和免费占比"],
            ),
        ]
        if self.skill_registry is not None:
            for s in self.skill_registry.list_skills():
                if not s.get("enabled"):
                    continue
                skills.append(
                    AgentSkillCard(
                        id=str(s["name"]),
                        name=str(s["title"]),
                        description=str(s["description"]),
                        tags=[str(t) for t in (s.get("triggers") or [])[:4]],
                    )
                )

        card = AgentCard(
            name="Weekend Radar Multi-Agent",
            description="覆盖 13 城的周末活动雷达多智能体（支持活动发现、ToT 行程规划、沙箱计算、动态 Skills、交互式 Plan 模式与 HITL 审批）。",
            url=f"{root}/a2a",
            version="1.0.0",
            protocolVersion="0.2.5",
            capabilities=AgentCapabilities(
                # SSE-framed delivery of message/stream, not incremental: see
                # stream_jsonrpc — the run completes before artifacts are emitted.
                streaming=True,
                pushNotifications=False,
                stateTransitionHistory=True,
            ),
            skills=skills,
        )
        return card.model_dump()

    def _apply_sync_result(
        self,
        task_dict: dict[str, Any],
        resp: AgentSyncResponse,
    ) -> dict[str, Any]:
        ts = _utc_iso()
        task_meta = dict(task_dict.get("metadata") or {})
        task_meta.update(
            {
                "run_id": resp.run_id,
                "trace_id": resp.trace_id,
                "active_agent": resp.active_agent,
                "active_agent_label": resp.active_agent_label,
                "matched_skills": list(resp.matched_skills),
                "handoff_history": list(resp.handoff_history),
                "stop_reason": resp.stop_reason,
            }
        )
        history = list(task_dict.get("history") or [])
        artifacts = list(task_dict.get("artifacts") or [])

        if resp.status == "interrupted" and resp.interrupt is not None:
            intr_dict = resp.interrupt.model_dump()
            task_meta["interrupt"] = intr_dict
            prompt_msg = A2AMessage(
                role="agent",
                messageId=uuid.uuid4().hex[:12],
                taskId=task_dict["id"],
                contextId=task_dict["contextId"],
                parts=[
                    A2APart(kind="text", text=resp.interrupt.reason),
                    A2APart(kind="data", data={"interrupt": intr_dict}),
                ],
            ).model_dump()
            history.append(prompt_msg)
            task_dict["status"] = A2ATaskStatus(
                state="input-required",
                message=A2AMessage.model_validate(prompt_msg),
                timestamp=ts,
            ).model_dump()
        elif resp.status == "blocked":
            task_meta.pop("interrupt", None)
            err_text = resp.answer.summary if resp.answer else "请求被安全护栏拦截。"
            agent_msg = A2AMessage(
                role="agent",
                messageId=uuid.uuid4().hex[:12],
                taskId=task_dict["id"],
                contextId=task_dict["contextId"],
                parts=[A2APart(kind="text", text=err_text)],
            ).model_dump()
            history.append(agent_msg)
            task_dict["status"] = A2ATaskStatus(
                state="failed",
                message=A2AMessage.model_validate(agent_msg),
                timestamp=ts,
            ).model_dump()
        else:
            task_meta.pop("interrupt", None)
            ans_dict = resp.answer.model_dump() if resp.answer else {"summary": "已完成"}
            summary_txt = str(ans_dict.get("summary") or "已完成")
            agent_msg = A2AMessage(
                role="agent",
                messageId=uuid.uuid4().hex[:12],
                taskId=task_dict["id"],
                contextId=task_dict["contextId"],
                parts=[A2APart(kind="text", text=summary_txt)],
            ).model_dump()
            history.append(agent_msg)
            art = A2AArtifact(
                artifactId=uuid.uuid4().hex[:12],
                name="weekend-radar-answer",
                parts=[
                    A2APart(kind="text", text=summary_txt),
                    A2APart(kind="data", data=ans_dict, mimeType="application/json"),
                ],
                metadata={
                    "active_agent": resp.active_agent,
                    "matched_skills": list(resp.matched_skills),
                },
            ).model_dump()
            artifacts.append(art)
            task_dict["status"] = A2ATaskStatus(
                state="completed",
                message=A2AMessage.model_validate(agent_msg),
                timestamp=ts,
            ).model_dump()

        task_dict["history"] = history
        task_dict["artifacts"] = artifacts
        task_dict["metadata"] = task_meta
        return self.task_store.save_task(task_dict)

    async def handle_jsonrpc(
        self,
        body: Any,
        *,
        run_chat_fn: Optional[RunChatFn] = None,
        resume_fn: Optional[ResumeChatFn] = None,
    ) -> Optional[dict[str, Any]]:
        if not isinstance(body, dict) or body.get("jsonrpc") != "2.0":
            return _rpc_err(None, -32600, "Invalid Request: expected JSON-RPC 2.0 object")

        req_id = body.get("id")
        method = str(body.get("method") or "")
        params = body.get("params") if isinstance(body.get("params"), dict) else {}

        if method == "tasks/get":
            task_id = str(params.get("id") or params.get("taskId") or "").strip()
            if not task_id:
                return _rpc_err(req_id, -32602, "Missing task id")
            task = self.task_store.get_task(task_id)
            if task is None:
                return _rpc_err(req_id, -32001, f"Task not found: {task_id}")
            return _rpc_ok(req_id, task)

        if method == "tasks/list":
            limit = int(params.get("limit") or 20)
            state = params.get("state")
            return _rpc_ok(
                req_id,
                {"tasks": self.task_store.list_tasks(limit=limit, state=state)},
            )

        if method == "tasks/cancel":
            task_id = str(params.get("id") or params.get("taskId") or "").strip()
            if not task_id:
                return _rpc_err(req_id, -32602, "Missing task id")
            task = self.task_store.get_task(task_id)
            if task is None:
                return _rpc_err(req_id, -32001, f"Task not found: {task_id}")
            # Only a task that can still make progress may be canceled. Overwriting a
            # terminal state rewrote history: a completed task became "canceled", which
            # told the client its result was withdrawn when it was not.
            cur_state = str((task.get("status") or {}).get("state") or "")
            if cur_state in ("completed", "failed", "canceled"):
                return _rpc_err(
                    req_id,
                    -32002,
                    f"Task not cancelable: already in terminal state '{cur_state}'",
                )
            task["status"] = A2ATaskStatus(state="canceled", timestamp=_utc_iso()).model_dump()
            saved = self.task_store.save_task(task)
            return _rpc_ok(req_id, saved)

        if method == "message/send":
            msg_obj = params.get("message")
            if not isinstance(msg_obj, dict):
                return _rpc_err(req_id, -32602, "Missing params.message")
            text, data = _extract_text_and_data(msg_obj)
            if not text and not data:
                return _rpc_err(req_id, -32602, "Message parts must include non-empty text or data")

            task_id = str(params.get("taskId") or msg_obj.get("taskId") or "").strip()
            existing = self.task_store.get_task(task_id) if task_id else None

            if (
                existing is not None
                and str((existing.get("status") or {}).get("state")) == "input-required"
            ):
                if resume_fn is None:
                    return _rpc_err(req_id, -32603, "Resume handler not configured")
                meta = existing.get("metadata") or {}
                run_id = str(meta.get("run_id") or "")
                intr_info = dict(meta.get("interrupt") or {})
                existing.setdefault("history", []).append(
                    A2AMessage(
                        role="user",
                        messageId=str(msg_obj.get("messageId") or uuid.uuid4().hex[:12]),
                        taskId=existing["id"],
                        contextId=existing["contextId"],
                        parts=[A2APart.model_validate(p) for p in (msg_obj.get("parts") or [])],
                    ).model_dump()
                )
                resume_req = _build_resume_from_message(run_id, intr_info, text, data)
                resp = await resume_fn(resume_req)
                updated = self._apply_sync_result(existing, resp)
                return _rpc_ok(req_id, updated)

            if run_chat_fn is None:
                return _rpc_err(req_id, -32603, "Chat handler not configured")

            new_task_id = task_id or f"a2a_{uuid.uuid4().hex[:12]}"
            context_id = str(
                msg_obj.get("contextId")
                or params.get("contextId")
                or f"ctx_{uuid.uuid4().hex[:10]}"
            )
            user_msg_dict = A2AMessage(
                role="user",
                messageId=str(msg_obj.get("messageId") or uuid.uuid4().hex[:12]),
                taskId=new_task_id,
                contextId=context_id,
                parts=[A2APart.model_validate(p) for p in (msg_obj.get("parts") or [])],
            ).model_dump()
            task_dict = A2ATask(
                id=new_task_id,
                contextId=context_id,
                status=A2ATaskStatus(state="working", timestamp=_utc_iso()),
                history=[A2AMessage.model_validate(user_msg_dict)],
                metadata=dict(params.get("metadata") or {}),
            ).model_dump()
            self.task_store.save_task(task_dict)

            req_meta = dict(params.get("metadata") or {})
            req_meta.update(msg_obj.get("metadata") or {})
            chat_req = AgentChatRequest(
                message=text or "请协助处理",
                context=AgentChatContext(
                    city=str(req_meta.get("city") or data.get("city") or "北京"),
                    userId=str(req_meta.get("userId") or "a2a-client"),
                    planMode=bool(req_meta.get("plan_mode") or data.get("plan_mode")),
                ),
            )
            resp = await run_chat_fn(chat_req)
            updated = self._apply_sync_result(task_dict, resp)
            return _rpc_ok(req_id, updated)

        return _rpc_err(req_id, -32601, f"Method not found: {method}")

    async def stream_jsonrpc(
        self,
        body: Any,
        *,
        run_chat_fn: Optional[RunChatFn] = None,
        resume_fn: Optional[ResumeChatFn] = None,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """Emit A2A status/artifact events for ``message/stream``.

        Not incremental: the whole run is executed synchronously via ``handle_jsonrpc``
        and its result is emitted as a single artifact-update plus a final status-update.
        Clients get valid A2A event shapes and correct terminal states, but no per-step
        progress — the ``working`` event below is emitted before the run starts, not
        between steps. The Agent Card advertises ``streaming: true``; treat that as
        "SSE-framed delivery", not token- or step-level streaming.
        """
        req_id = body.get("id") if isinstance(body, dict) else None
        params = body.get("params") if isinstance(body, dict) and isinstance(body.get("params"), dict) else {}
        msg_obj = params.get("message") if isinstance(params.get("message"), dict) else {}
        task_id = str(params.get("taskId") or msg_obj.get("taskId") or f"a2a_{uuid.uuid4().hex[:12]}")
        context_id = str(msg_obj.get("contextId") or f"ctx_{uuid.uuid4().hex[:10]}")

        yield _rpc_ok(
            req_id,
            {
                "kind": "status-update",
                "taskId": task_id,
                "contextId": context_id,
                "status": {"state": "working", "timestamp": _utc_iso()},
                "final": False,
            },
        )

        adapted = dict(body)
        adapted["method"] = "message/send"
        adapted_params = dict(params)
        adapted_params["taskId"] = task_id
        adapted["params"] = adapted_params
        resp = await self.handle_jsonrpc(
            adapted,
            run_chat_fn=run_chat_fn,
            resume_fn=resume_fn,
        )
        if not resp or "error" in resp:
            yield resp or _rpc_err(req_id, -32603, "Internal error")
            return

        task = resp["result"]
        for art in task.get("artifacts") or []:
            yield _rpc_ok(
                req_id,
                {
                    "kind": "artifact-update",
                    "taskId": task["id"],
                    "contextId": task["contextId"],
                    "artifact": art,
                },
            )
        yield _rpc_ok(
            req_id,
            {
                "kind": "status-update",
                "taskId": task["id"],
                "contextId": task["contextId"],
                "status": task["status"],
                "task": task,
                "final": True,
            },
        )
