from __future__ import annotations

import json
import unittest
from datetime import date
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, AIMessageChunk, SystemMessage
from langgraph.checkpoint.memory import MemorySaver

from agent_service.eval.retrieval_eval import BENCHMARK_EVENTS
from agent_service.graph import run_graph_stream
from agent_service.graph.synthesis import parse_json_answer
from agent_service.mcp_server import PROTOCOL_VERSION, WeekendRadarMCPServer
from agent_service.prompts import REACT_STATIC_SYSTEM_PROMPT
from agent_service.retrieval import (
    AgenticRAGPipeline,
    EventGraphStore,
    EventIndexStore,
    HeuristicMultiFactorReranker,
    HyDEGenerator,
    HybridRetriever,
    LocalHashEmbeddingProvider,
)
from agent_service.runtime.reasoning import (
    ReasoningStreamParser,
    classify_reasoning_mode,
    strip_think_tags,
)
from agent_service.runtime.tot_planner import plan_tot_itinerary_from_events
from agent_service.schemas import AgentChatContext, AgentChatRequest, AgentStructuredAnswer
from agent_service.server import app
from agent_service.tools.registry import build_radar_tools


_FRIDAY = date(2026, 12, 18)


class _ThinkStreamingRunner:
    def __init__(self, result: AgentStructuredAnswer) -> None:
        self._result = result

    async def ainvoke(self, messages: Any) -> AgentStructuredAnswer:
        return self._result


class _ThinkAndToTModel:
    def __init__(self, seen_systems: list[str]) -> None:
        self._step = 0
        self._seen_systems = seen_systems

    def bind_tools(self, tools: Any) -> "_ThinkAndToTModel":
        return self

    async def astream(self, messages: Any):
        if messages and isinstance(messages[0], SystemMessage):
            self._seen_systems.append(str(messages[0].content))
        self._step += 1
        if self._step == 1:
            yield AIMessageChunk(content="<thi")
            yield AIMessageChunk(content="nk>需要规划多日行程，先调用 ToT 规划器。</th")
            yield AIMessageChunk(content="ink>")
            yield AIMessageChunk(
                content="",
                tool_calls=[
                    {
                        "name": "plan_tot_itinerary",
                        "args": {"city": "北京", "days": 2},
                        "id": "tc_tot_1",
                    }
                ],
                tool_call_chunks=[
                    {
                        "name": "plan_tot_itinerary",
                        "args": '{"city": "北京", "days": 2}',
                        "id": "tc_tot_1",
                        "index": 0,
                    }
                ],
            )
        else:
            yield AIMessageChunk(
                content="",
                additional_kwargs={"reasoning_content": "已对比多条分支并选出最优方案。"},
            )
            yield AIMessageChunk(content="已为你生成北京两日顺路方案。")

    def with_structured_output(self, schema: Any, **kwargs: Any) -> _ThinkStreamingRunner:
        return _ThinkStreamingRunner(
            AgentStructuredAnswer(
                summary="已为你规划北京两日 ToT 最优顺路行程。",
                recommendations=[],
                weather_tip="天气偏冷，已优先安排室内活动。",
                follow_up_questions=["需要换成全部免费的方案吗？"],
            )
        )


class MCPReasoningAndToTTests(unittest.IsolatedAsyncioTestCase):
    def test_reasoning_mode_classifier_and_stream_parser(self) -> None:
        # direct
        self.assertEqual(classify_reasoning_mode("你好")["mode"], "direct")
        self.assertEqual(classify_reasoning_mode("北京天气怎么样")["mode"], "direct")
        # cot (>= 2 constraint groups)
        cot = classify_reasoning_mode("雨天北京朝阳区有什么免费适合带娃的博物馆？")
        self.assertEqual(cot["mode"], "cot")
        self.assertGreaterEqual(len(cot["plan_steps"]), 3)
        self.assertIn("CoT", cot["prompt_hint"])
        # tot (multi-day/route planning)
        tot = classify_reasoning_mode("帮我安排周五晚加周六周日两天顺路行程，兼顾天气和预算")
        self.assertEqual(tot["mode"], "tot")
        self.assertEqual(len(tot["plan_steps"]), 4)
        self.assertIn("plan_tot_itinerary", tot["prompt_hint"])

        # Stream parser across arbitrary chunk splits
        parser = ReasoningStreamParser()
        chunks = [
            ("前缀<th", ""),
            ("ink>内部思考1", "额外思考"),
            ("内部思考2</thi", ""),
            ("nk>可见正文", ""),
        ]
        vis_all: list[str] = []
        r_all: list[str] = []
        for c, r in chunks:
            vc, vr = parser.feed(c, r)
            vis_all.append(vc)
            r_all.append(vr)
        tc, tr = parser.flush()
        vis_all.append(tc)
        r_all.append(tr)
        self.assertEqual("".join(vis_all), "前缀可见正文")
        self.assertIn("额外思考", "".join(r_all))
        self.assertIn("内部思考1内部思考2", "".join(r_all))

        # strip_think_tags + synthesis JSON fallback
        raw_json = '<think>整理字段</think>{"summary":"测试成功","recommendations":[],"weather_tip":null,"follow_up_questions":[]}'
        clean, rtxt = strip_think_tags(raw_json)
        self.assertEqual(rtxt, "整理字段")
        self.assertTrue(clean.startswith("{"))
        parsed = parse_json_answer(raw_json)
        self.assertEqual(parsed.summary, "测试成功")

    async def test_tot_beam_search_planner_scoring_pruning_and_graph_bonus(self) -> None:
        store = EventIndexStore(
            db_path=":memory:", embedding_provider=LocalHashEmbeddingProvider(128)
        )
        graph_store = EventGraphStore(index_store=store)
        try:
            await store.sync_events(BENCHMARK_EVENTS)
            beijing_events = [e for e in BENCHMARK_EVENTS if e["city"] == "北京"]
            # Bad weather -> outdoor camping event (1007) should be pruned/avoided in winning branch
            plan = plan_tot_itinerary_from_events(
                beijing_events,
                today=_FRIDAY,
                city="北京",
                days=2,
                prefer_district="朝阳区",
                prefer_free=True,
                weather_summary="周六中雨转低温 -2~5℃",
                graph_store=graph_store,
            )
            self.assertTrue(plan["ok"])
            self.assertEqual(plan["strategy"], "tot-beam-search")
            self.assertTrue(plan["adverse_weather"])
            best = plan["best_branch"]
            self.assertIsNotNone(best)
            self.assertEqual(len(best["slots"]), 4)
            self.assertTrue(all(s["indoor"] for s in best["slots"]))
            self.assertGreater(plan["tree_stats"]["explored_nodes"], 4)
            self.assertGreaterEqual(len(plan["alternatives"]), 1)
        finally:
            store.close()

    async def test_agent_graph_emits_plan_reasoning_and_tot_events_preserving_kv_cache(self) -> None:
        store = EventIndexStore(
            db_path=":memory:", embedding_provider=LocalHashEmbeddingProvider(128)
        )
        graph_store = EventGraphStore(index_store=store)
        try:
            await store.sync_events(BENCHMARK_EVENTS)
            rag = AgenticRAGPipeline(
                HybridRetriever(store),
                HeuristicMultiFactorReranker(),
                hyde_generator=HyDEGenerator(llm=None),
                graph_store=graph_store,
            )
            client = httpx.AsyncClient(transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json={"this_weekend": {"summary": "晴"}})
            ))
            self.addAsyncCleanup(client.aclose)
            tools = build_radar_tools(client=client, rag_pipeline=rag, reference_date=_FRIDAY)
            seen_systems: list[str] = []
            llm = _ThinkAndToTModel(seen_systems)

            events: list[dict[str, Any]] = []
            async for ev in run_graph_stream(
                AgentChatRequest(
                    message="帮我规划北京周六周日两日顺路行程",
                    context=AgentChatContext(city="北京"),
                ),
                llm=llm,
                tools=tools,
                checkpointer=MemorySaver(),
            ):
                events.append(ev)

            ev_types = [e.get("type") for e in events]
            self.assertIn("plan", ev_types)
            self.assertIn("reasoning", ev_types)
            self.assertIn("tot_plan", ev_types)
            self.assertIn("answer", ev_types)
            ans_ev = next(e for e in events if e.get("type") == "answer")
            self.assertEqual(ans_ev["reasoning_mode"], "tot")
            self.assertTrue(len(ans_ev["execution_plan"]) == 4)
            snapshots = [[s["status"] for s in e["steps"]] for e in events if e["type"] == "plan"]
            self.assertIn(["pending", "pending", "running", "pending"], snapshots)
            self.assertIn(["done", "done", "done", "running"], snapshots)
            self.assertEqual([s["status"] for s in ans_ev["execution_plan"]], ["done"] * 4)
            self.assertTrue(bool(ans_ev["reasoning_text"]))
            self.assertIsNotNone(ans_ev["tot_plan"])
            # KV Cache invariant: static system prompt remains byte-identical
            self.assertTrue(len(seen_systems) >= 1)
            for sys_txt in seen_systems:
                self.assertEqual(sys_txt, REACT_STATIC_SYSTEM_PROMPT)
        finally:
            store.close()

    async def test_agent_and_combo_recheck_relaxed_results_and_keep_source_fields(self) -> None:
        sunday = {"id": 10, "name": "周日展", "start_date": "2026-12-20", "end_date": "2026-12-20",
                  "price_text": "80元", "is_free": False, "district": "海淀区", "venue": "甲馆",
                  "url": "https://example.com/10"}
        invalid = [
            {**sunday, "district": "朝阳区"},
            {**sunday, "price_text": "免费", "is_free": True},
            {**sunday, "price_text": "120元"},
            {**sunday, "start_date": "2026-12-19", "end_date": "2026-12-19"},
        ]
        rag = SimpleNamespace(
            retriever=SimpleNamespace(index_store=SimpleNamespace(count_docs=lambda: 4)),
            search=AsyncMock(return_value={"items": invalid, "rag_trace": {"used_fallback": True}}),
        )
        queries = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/weather":
                return httpx.Response(200, json={"this_weekend": {"summary": "小雨"}})
            if request.url.path == "/api/plan/combo":
                return httpx.Response(200, json={"day": "sun", "items": [invalid[0]], "budget_hint": "旧报价"})
            self.assertEqual(request.url.path, "/api/events")
            queries.append(dict(request.url.params))
            return httpx.Response(200, json={"items": [*invalid, sunday]})

        args = {"day": "sun", "district": "海淀区", "is_free": False, "max_budget": 80}
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            tools = {t.name: t for t in build_radar_tools(client=client, rag_pipeline=rag, reference_date=_FRIDAY)}
            tot = json.loads(await tools["plan_tot_itinerary"].ainvoke(args))
            combo = json.loads(await tools["plan_weekend_combo"].ainvoke(args))
            empty = json.loads(await tools["plan_weekend_combo"].ainvoke({**args, "max_budget": 79}))
        self.assertTrue(tot["adverse_weather"])
        self.assertNotIn("旧报价", combo["budget_hint"])
        self.assertFalse(empty["ok"])
        self.assertEqual(empty["items"], [])
        self.assertEqual(len(queries), 3)
        for query in queries:
            self.assertEqual((query["district"], query["is_free"]), ("海淀区", "false"))
        for items in (tot["best_branch"]["slots"], combo["items"]):
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["scheduled_date"], sunday["start_date"])
            self.assertEqual(items[0]["price"], sunday["price_text"])
            for key in ("id", "district", "venue", "url", "start_date", "end_date", "is_free"):
                self.assertEqual(items[0][key], sunday[key])

    async def test_plain_combo_keeps_verified_rust_slots(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/api/plan/combo")
            self.assertEqual(json.loads(request.content)["day"], "sun")
            return httpx.Response(200, json={
                "day": "sun", "weather_tip": "防晒", "date_label": "12/20（日）",
                "items": [{"id": 3, "slot": "晚间场", "name": "音乐会", "start_date": "2026-12-20",
                           "price": "¥99", "district": "海淀区"}],
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            tools = {t.name: t for t in build_radar_tools(client=client, reference_date=_FRIDAY)}
            args = {"day": "sun", "district": "海淀"}
            combo = json.loads(await tools["plan_weekend_combo"].ainvoke(args))
            capped = json.loads(await tools["plan_weekend_combo"].ainvoke({**args, "max_budget": 99}))
        self.assertEqual(capped["ticket_total_upper_yuan"], 99)
        self.assertEqual(combo["weather_tip"], "防晒")
        event = combo["items"][0]
        self.assertEqual((event["id"], event["slot"], event["scheduled_date"]), (3, "晚间场", "2026-12-20"))

    async def test_mcp_sunday_and_budget_survive_rag_relaxation(self) -> None:
        self.enterContext(patch("agent_service.runtime.tot_planner.date", wraps=date)).today.return_value = _FRIDAY
        events = [
            {"name": "周六场", "date": "2026-12-19", "price": "30元", "district": "海淀区"},
            {"name": "外区场", "date": "2026-12-20", "price": "30元", "district": "朝阳区"},
            {"name": "免费场", "date": "2026-12-20", "price": "免费", "district": "海淀区"},
            {"name": "付费场", "date": "2026-12-20", "price": "30元", "district": "海淀区"},
        ]
        rag = SimpleNamespace(search=AsyncMock(return_value={"items": events}))
        mcp = WeekendRadarMCPServer(event_index=object(), rag_pipeline=rag, radar_api_base="http://mock")
        self.enterContext(patch.object(mcp, "_fetch_weather_summary", return_value="晴"))
        args = {"day": "sun", "district": "海淀区", "is_free": False, "max_budget": 30}
        plan = await mcp._call_tool("plan_tot_itinerary", args)
        self.assertEqual([s["name"] for s in plan["best_branch"]["slots"]], ["付费场"])
        none = await mcp._call_tool("plan_tot_itinerary", {**args, "max_budget": 29})
        self.assertIsNone(none["best_branch"])
        with self.assertRaises(ValueError):
            await mcp._call_tool("plan_tot_itinerary", {**args, "day": "invalid"})

    async def test_mcp_server_jsonrpc_protocol(self) -> None:
        self.enterContext(patch("agent_service.runtime.tot_planner.date", wraps=date)).today.return_value = _FRIDAY
        self.enterContext(patch.object(WeekendRadarMCPServer, "_fetch_weather_summary", return_value="晴"))
        store = EventIndexStore(
            db_path=":memory:", embedding_provider=LocalHashEmbeddingProvider(128)
        )
        graph_store = EventGraphStore(index_store=store)
        try:
            await store.sync_events(BENCHMARK_EVENTS)
            rag = AgenticRAGPipeline(
                HybridRetriever(store),
                HeuristicMultiFactorReranker(),
                hyde_generator=HyDEGenerator(llm=None),
                graph_store=graph_store,
            )
            mcp = WeekendRadarMCPServer(
                event_index=store,
                graph_store=graph_store,
                rag_pipeline=rag,
                radar_api_base="http://127.0.0.1:8000",
            )

            init_r = await mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
            assert init_r is not None
            self.assertEqual(init_r["result"]["protocolVersion"], PROTOCOL_VERSION)

            notif_r = await mcp.handle_jsonrpc(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
            )
            self.assertIsNone(notif_r)

            ping_r = await mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "ping"})
            assert ping_r is not None and ping_r["result"] == {}

            tools_r = await mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
            assert tools_r is not None
            tool_names = [t["name"] for t in tools_r["result"]["tools"]]
            self.assertEqual(len(tool_names), 5)
            self.assertIn("plan_tot_itinerary", tool_names)
            self.assertIn("get_city_graph_summary", tool_names)

            call_rag = await mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "semantic_search_events", "arguments": {"query": "免费看展", "city": "北京", "limit": 3}},
                }
            )
            assert call_rag is not None and not call_rag["result"]["isError"]
            parsed_rag = json.loads(call_rag["result"]["content"][0]["text"])
            self.assertTrue(parsed_rag["ok"])
            self.assertTrue(len(parsed_rag["items"]) > 0)

            call_tot = await mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "plan_tot_itinerary", "arguments": {"city": "北京", "days": 2}},
                }
            )
            assert call_tot is not None and not call_tot["result"]["isError"]
            parsed_tot = json.loads(call_tot["result"]["content"][0]["text"])
            self.assertEqual(parsed_tot["strategy"], "tot-beam-search")
            self.assertTrue(parsed_tot["ok"])
            self.assertEqual({s["scheduled_date"] for s in parsed_tot["best_branch"]["slots"]},
                             {"2026-12-19", "2026-12-20"})

            call_graph = await mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {"name": "get_city_graph_summary", "arguments": {"city": "北京"}},
                }
            )
            assert call_graph is not None and not call_graph["result"]["isError"]
            self.assertIn("北京活动图谱概览", call_graph["result"]["content"][0]["text"])

            res_list = await mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 7, "method": "resources/list"})
            assert res_list is not None and len(res_list["result"]["resources"]) == 2

            res_cities = await mcp.handle_jsonrpc(
                {"jsonrpc": "2.0", "id": 8, "method": "resources/read", "params": {"uri": "radar://cities"}}
            )
            assert res_cities is not None
            self.assertIn("朝阳区", res_cities["result"]["contents"][0]["text"])

            res_graph = await mcp.handle_jsonrpc(
                {"jsonrpc": "2.0", "id": 9, "method": "resources/read", "params": {"uri": "radar://graph/北京"}}
            )
            assert res_graph is not None
            self.assertIn("北京活动图谱概览", res_graph["result"]["contents"][0]["text"])

            pr_list = await mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 10, "method": "prompts/list"})
            assert pr_list is not None and len(pr_list["result"]["prompts"]) == 1

            pr_get = await mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "prompts/get",
                    "params": {"name": "weekend_itinerary_planner", "arguments": {"city": "北京", "days": "2"}},
                }
            )
            assert pr_get is not None
            self.assertIn("plan_tot_itinerary", pr_get["result"]["messages"][0]["content"]["text"])

            bad_m = await mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 12, "method": "nonexistent/method"})
            assert bad_m is not None
            self.assertEqual(bad_m["error"]["code"], -32601)
        finally:
            store.close()

    def test_mcp_fastapi_endpoint(self) -> None:
        with TestClient(app) as client:
            h = client.get("/api/agent/health").json()
            for feat in (
                "mcp_server",
            ):
                self.assertIn(feat, h["features"])

            info = client.get("/api/agent/mcp/info")
            self.assertEqual(info.status_code, 200)
            self.assertIn("stdio", info.json()["client_configs"])

            rpc = client.post("/mcp", json={"jsonrpc": "2.0", "id": 99, "method": "tools/list"})
            self.assertEqual(rpc.status_code, 200)
            self.assertEqual(len(rpc.json()["result"]["tools"]), 5)


if __name__ == "__main__":
    unittest.main()
