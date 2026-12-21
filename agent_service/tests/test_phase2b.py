from __future__ import annotations

import asyncio
import json
import os
import unittest
from typing import Any
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver

from agent_service.graph import resume_graph_sync, run_graph_sync
from agent_service.runtime.idempotency import IdempotencyStore
from agent_service.memory import (
    HindsightMemoryBackend,
    SqliteMemoryBackend,
    create_memory_backend,
    extract_memories_from_turn,
)
from agent_service.prompts import REACT_STATIC_SYSTEM_PROMPT
from agent_service.schemas import (
    AgentChatContext,
    AgentChatRequest,
    AgentResumeRequest,
    AgentStructuredAnswer,
)
from agent_service.server import app
from agent_service.runtime.tracing import TraceStore
from agent_service.tools.registry import build_radar_tools


class _FakeStructuredRunner:
    def __init__(self, result: Any) -> None:
        self._result = result

    async def ainvoke(self, messages: Any) -> Any:
        return self._result


class _FakeChatModel:
    def __init__(
        self,
        tool_responses: list[AIMessage],
        structured_result: Any = None,
    ) -> None:
        self._tool_responses = list(tool_responses)
        self._structured_result = structured_result
        self.tool_call_history: list[Any] = []

    def bind_tools(self, tools: list[Any]) -> "_FakeBoundModel":
        return _FakeBoundModel(self)

    def with_structured_output(
        self, schema: Any, method: str = "function_calling"
    ) -> _FakeStructuredRunner:
        return _FakeStructuredRunner(self._structured_result)


class _FakeBoundModel:
    def __init__(self, parent: _FakeChatModel) -> None:
        self._parent = parent

    async def ainvoke(self, messages: Any) -> AIMessage:
        self._parent.tool_call_history.append(list(messages))
        if self._parent._tool_responses:
            return self._parent._tool_responses.pop(0)
        return AIMessage(content="已完成。")


class Phase2BTests(unittest.IsolatedAsyncioTestCase):
    async def test_sqlite_memory_extract_retain_recall_and_kv_cache_preservation(self) -> None:
        store = SqliteMemoryBackend(db_path=":memory:")
        try:
            greeting_mems = extract_memories_from_turn("u1", "你好啊", "北京", [])
            self.assertEqual(greeting_mems, [])

            extracted = extract_memories_from_turn(
                "u1",
                "我常住北京，喜欢在朝阳区看免费室内展览，不喜欢话剧，预算 100 元以内",
                "北京",
                [{"tool_name": "send_weekend_digest", "approval_status": "edited", "tool_args": {"city": "北京", "dry_run": True}}],
            )
            self.assertGreaterEqual(len(extracted), 4)
            saved = await store.retain("u1", extracted)
            self.assertEqual(saved, len(extracted))

            # Reinforce same preference -> should deduplicate and increase confidence
            extra = extract_memories_from_turn("u1", "我喜欢免费活动", "北京", [])
            await store.retain("u1", extra)
            all_items = await store.list_memories("u1")
            free_items = [m for m in all_items if "免费" in m.content]
            self.assertEqual(len(free_items), 1)
            self.assertGreater(free_items[0].confidence, 0.86)

            recalled = await store.recall("u1", "推荐免费室内展", city="北京", limit=3)
            self.assertEqual(len(recalled), 3)

            # Run full graph and ensure recalled memories go into dynamic HumanMessage while messages[0] stays static
            fake_llm = _FakeChatModel(
                tool_responses=[AIMessage(content="好的，优先为你留意免费室内展。")]
            )
            resp = await run_graph_sync(
                AgentChatRequest(
                    message="这周末有什么推荐？",
                    context=AgentChatContext(city="北京", userId="u1"),
                ),
                llm=fake_llm,
                tools=build_radar_tools("http://127.0.0.1:8000"),
                checkpointer=MemorySaver(),
                memory_backend=store,
            )
            self.assertEqual(resp.recalled_memories, 5)
            sent_msgs = fake_llm.tool_call_history[0]
            self.assertIsInstance(sent_msgs[0], SystemMessage)
            self.assertEqual(sent_msgs[0].content, REACT_STATIC_SYSTEM_PROMPT)
            self.assertIn("长期记忆", sent_msgs[-1].content)

            # Allow async retain task to settle, then test delete
            await asyncio.sleep(0.05)
            deleted = await store.delete_memory("u1", recalled[0].id)
            self.assertTrue(deleted)
        finally:
            store.close()

    async def test_hindsight_memory_adapter_http_contract_and_fallback(self) -> None:
        calls: list[tuple[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append((request.method, request.url.path))
            if request.url.path.endswith("/memories/recall"):
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {"id": "h1", "text": "用户偏好海淀区免费技术沙龙", "type": "preference", "score": 0.91}
                        ]
                    },
                )
            if request.url.path.endswith("/memories"):
                return httpx.Response(200, json={"ok": True})
            return httpx.Response(404)

        with patch.dict(os.environ, {"HINDSIGHT_BASE_URL": "http://127.0.0.1:8888"}, clear=False):
            auto_backend = create_memory_backend()
            self.assertEqual(auto_backend.backend_name(), "hindsight")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            backend = HindsightMemoryBackend("http://127.0.0.1:8888", client=client)
            items = await backend.recall("u42", "沙龙", city="北京", limit=3)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0].kind, "preference")
            self.assertIn("海淀区", items[0].content)

            written = await backend.retain("u42", items)
            self.assertEqual(written, 1)
            self.assertEqual(
                calls,
                [
                    ("POST", "/v1/default/banks/weekend-radar:u42/memories/recall"),
                    ("POST", "/v1/default/banks/weekend-radar:u42/memories"),
                ],
            )

        # Graceful fallback when Hindsight endpoint is unreachable
        def err_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(err_handler)) as bad_client:
            bad_backend = HindsightMemoryBackend("http://127.0.0.1:8888", client=bad_client)
            self.assertEqual(await bad_backend.recall("u42", "test"), [])
            self.assertEqual(await bad_backend.retain("u42", items), 0)

    async def test_unified_tool_errors_and_readonly_retry_vs_write_no_retry(self) -> None:
        attempts = {"events": 0, "digest": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/events":
                attempts["events"] += 1
                if attempts["events"] == 1:
                    return httpx.Response(503, json={"error": "temporary unavailable"})
                return httpx.Response(200, json={"total": 0, "items": []})
            if request.url.path == "/api/radar/digest":
                attempts["digest"] += 1
                return httpx.Response(409, json={"error": "已有正在运行的任务"})
            return httpx.Response(401, json={"error": "invalid token"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            tools = {t.name: t for t in build_radar_tools("http://127.0.0.1:8000", client=client)}

            # Read-only tool retries once on 503 and succeeds
            ev_res = json.loads(await tools["search_events"].ainvoke({"city": "北京"}))
            self.assertTrue(ev_res["ok"])
            self.assertEqual(attempts["events"], 2)

            # Write tool does NOT retry and returns CONFLICT_BUSY
            dig_res = json.loads(
                await tools["send_weekend_digest"].ainvoke({"city": "北京", "dry_run": True})
            )
            self.assertFalse(dig_res["ok"])
            self.assertEqual(dig_res["error_code"], "CONFLICT_BUSY")
            self.assertFalse(dig_res["retryable"])
            self.assertEqual(attempts["digest"], 1)

            # 401 maps to AUTH_REQUIRED
            crawl_res = json.loads(
                await tools["trigger_city_crawl"].ainvoke({"city": "北京", "dry_run": True})
            )
            self.assertFalse(crawl_res["ok"])
            self.assertEqual(crawl_res["error_code"], "AUTH_REQUIRED")

    async def test_idempotency_prevents_double_write_and_saves_trace(self) -> None:
        digest_calls = {"count": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/radar/digest":
                digest_calls["count"] += 1
                return httpx.Response(
                    200,
                    json={"message": "本周末精选任务已触发", "city": "上海", "dry_run": True},
                )
            return httpx.Response(404)

        idem_store = IdempotencyStore(db_path=":memory:")
        trace_store = TraceStore(db_path=":memory:")
        checkpointer = MemorySaver()
        try:
            fake_llm = _FakeChatModel(
                tool_responses=[
                    AIMessage(
                        content="准备触发上海周末精选试跑。",
                        tool_calls=[
                            {
                                "id": "call_idem_1",
                                "name": "send_weekend_digest",
                                "args": {"city": "上海", "dry_run": True, "refresh": False},
                            }
                        ],
                    ),
                    AIMessage(content="任务已触发。"),
                ],
                structured_result=AgentStructuredAnswer(
                    summary="已触发上海周末精选试跑。",
                    recommendations=[],
                ),
            )

            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                tools = build_radar_tools("http://127.0.0.1:8000", client=client)
                paused = await run_graph_sync(
                    AgentChatRequest(
                        message="触发上海精选试跑",
                        context=AgentChatContext(city="上海", userId="u_idem"),
                    ),
                    llm=fake_llm,
                    tools=tools,
                    checkpointer=checkpointer,
                    idempotency_store=idem_store,
                    trace_store=trace_store,
                )
                self.assertEqual(paused.status, "interrupted")
                run_id = paused.interrupt.run_id

                # First resume executes write tool
                resumed1 = await resume_graph_sync(
                    AgentResumeRequest(
                        run_id=run_id,
                        decision="approve",
                        idempotencyKey="idem-approve-1",
                    ),
                    llm=fake_llm,
                    tools=tools,
                    checkpointer=checkpointer,
                    idempotency_store=idem_store,
                    trace_store=trace_store,
                )
                self.assertEqual(resumed1.status, "completed")
                self.assertEqual(digest_calls["count"], 1)
                self.assertTrue(bool(resumed1.trace_id))

                # Duplicate resume with same idempotencyKey replays without calling backend again
                resumed2 = await resume_graph_sync(
                    AgentResumeRequest(
                        run_id=run_id,
                        decision="approve",
                        idempotencyKey="idem-approve-1",
                    ),
                    llm=fake_llm,
                    tools=tools,
                    checkpointer=checkpointer,
                    idempotency_store=idem_store,
                    trace_store=trace_store,
                )
                self.assertEqual(resumed2.status, "completed")
                self.assertEqual(digest_calls["count"], 1)

                # Tool-level idempotency also prevents re-execution on same exec_key
                st, prev = idem_store.try_begin_tool(f"{run_id}:1:call_idem_1", run_id, "send_weekend_digest")
                self.assertEqual(st, "completed")
                self.assertIsNotNone(prev)
                self.assertTrue(prev[1])

            traces = trace_store.list_traces(limit=10, user_id="u_idem")
            self.assertGreaterEqual(len(traces), 2)
            full_trace = trace_store.get_trace(resumed1.trace_id)
            self.assertIsNotNone(full_trace)
            span_names = [s["name"] for s in full_trace["spans"]]
            self.assertIn("tool:send_weekend_digest", span_names)
            self.assertIn("finalize", span_names)
        finally:
            idem_store.close()
            trace_store.close()

    def test_fastapi_phase2b_endpoints_smoke(self) -> None:
        with TestClient(app) as client:
            health_res = client.get("/api/agent/health")
            self.assertEqual(health_res.status_code, 200)
            h = health_res.json()
            for feat in (
                "long_term_memory",
                "unified_tool_errors",
                "idempotency_recovery",
                "end_to_end_tracing",
            ):
                self.assertIn(feat, h["features"])

            mem_res = client.get("/api/agent/memory?user_id=smoke_user")
            self.assertEqual(mem_res.status_code, 200)
            self.assertIn("items", mem_res.json())

            traces_res = client.get("/api/agent/traces?limit=5")
            self.assertEqual(traces_res.status_code, 200)
            self.assertIn("items", traces_res.json())

            # POST /api/agent/memory creates a manual memory and syncs user profile
            uid = "smoke_manual_mem"
            create_res = client.post(
                "/api/agent/memory",
                json={
                    "user_id": uid,
                    "content": "常去朝阳区，偏爱免费展览",
                    "kind": "preference",
                    "city": "北京",
                },
                headers={"X-Agent-User": uid},
            )
            self.assertEqual(create_res.status_code, 200)
            created = create_res.json()
            self.assertTrue(created["ok"])
            mem_id = created["item"]["id"]
            self.assertIn("朝阳区", created["profile"]["preferred_districts"])
            self.assertGreater(created["profile"]["prefer_free"], 0.0)

            prof_res = client.get(f"/api/agent/profile?user_id={uid}")
            self.assertEqual(prof_res.status_code, 200)
            self.assertIn("朝阳区", prof_res.json()["preferred_districts"])

            list_res = client.get(f"/api/agent/memory?user_id={uid}")
            self.assertEqual(list_res.status_code, 200)
            self.assertTrue(any(it["id"] == mem_id for it in list_res.json()["items"]))

            del_res = client.delete(
                f"/api/agent/memory/{mem_id}?user_id={uid}",
                headers={"X-Agent-User": uid},
            )
            self.assertEqual(del_res.status_code, 200)
            self.assertTrue(del_res.json()["ok"])

            del_prof = client.delete(
                f"/api/agent/profile?user_id={uid}",
                headers={"X-Agent-User": uid},
            )
            self.assertEqual(del_prof.status_code, 200)

            # Verify TraceStore.list_traces exposes prompt_tokens and cached_tokens
            from agent_service.runtime.tracing import TraceRecord

            ts = TraceStore(db_path=":memory:")
            try:
                ts.save_trace(
                    TraceRecord(
                        trace_id="t_cache_1",
                        run_id="r_cache",
                        user_id="u_cache",
                        city="北京",
                        user_input="hi",
                        status="completed",
                        stop_reason="completed",
                        started_at=1700000000.0,
                        duration_ms=1500,
                        token_usage={
                            "prompt_tokens": 1200,
                            "completion_tokens": 80,
                            "total_tokens": 1280,
                            "cached_tokens": 768,
                        },
                    )
                )
                items = ts.list_traces(limit=5, user_id="u_cache")
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["prompt_tokens"], 1200)
                self.assertEqual(items[0]["cached_tokens"], 768)
            finally:
                ts.close()


if __name__ == "__main__":
    unittest.main()
