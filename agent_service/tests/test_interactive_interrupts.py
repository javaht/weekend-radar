from __future__ import annotations

import json
import unittest
from datetime import date
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver

from agent_service.graph import resume_graph_sync, run_graph_sync
from agent_service.location import (
    get_suggested_districts,
    normalize_supported_city,
    resolve_location,
    resolve_location_by_ip,
)
from agent_service.prompts import REACT_STATIC_SYSTEM_PROMPT
from agent_service.runtime.requirements import apply_requirements, extract_requirements
from agent_service.schemas import (
    AgentChatContext,
    AgentChatRequest,
    AgentResumeRequest,
    AgentStructuredAnswer,
    RecommendedEvent,
    UserLocation,
)
from agent_service.server import app
from agent_service.tools import build_radar_tools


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
        self.tool_call_history: list[list[Any]] = []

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
        return AIMessage(content="已完成推荐。")


class InteractiveInterruptsTests(unittest.IsolatedAsyncioTestCase):
    def test_location_resolver_coords_districts_and_landmarks(self) -> None:
        # 1. Beijing Haidian coordinates
        haidian = resolve_location(city="北京", lat=39.961, lon=116.302)
        self.assertEqual(haidian["city"], "北京")
        self.assertEqual(haidian["district"], "海淀区")
        self.assertIn("海淀区", haidian["label"])

        # 2. Beijing Chaoyang landmark
        wangjing = resolve_location(city="北京", area="望京")
        self.assertEqual(wangjing["city"], "北京")
        self.assertEqual(wangjing["district"], "朝阳区")
        self.assertEqual(wangjing["area"], "望京")
        self.assertEqual(wangjing["label"], "北京 · 朝阳区（望京）")

        # 3. Short district name normalization
        short_hd = resolve_location(city="北京", district="海淀")
        self.assertEqual(short_hd["district"], "海淀区")

        # 4. Shanghai & Shenzhen coordinates
        pudong = resolve_location(lat=31.222, lon=121.545)
        self.assertEqual(pudong["city"], "上海")
        self.assertEqual(pudong["district"], "浦东新区")

        nanshan = resolve_location(lat=22.533, lon=113.931)
        self.assertEqual(nanshan["city"], "深圳")
        self.assertEqual(nanshan["district"], "南山区")

        # 5. Out-of-range coordinates fallback gracefully
        remote = resolve_location(city="北京", lat=0.0, lon=0.0)
        self.assertEqual(remote["district"], "")
        self.assertIn("不在", remote.get("note", ""))
        self.assertGreaterEqual(len(get_suggested_districts("北京")), 8)

    async def test_clarification_interrupt_and_resume_with_options_and_custom_input(self) -> None:
        captured_params: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/events":
                captured_params.append(dict(request.url.params))
                return httpx.Response(
                    200,
                    json={
                        "total": 3,
                        "items": [
                            {"id": 102, "name": "小型画展", "price_text": "50元", "is_free": False},
                            {"id": 103, "name": "主题特展", "price_text": "51元", "is_free": False},
                            {
                                "id": 101,
                                "name": "UCCA 免费当代艺术导览",
                                "start_date": "2026-12-19",
                                "end_date": "2026-12-19",
                                "district": "朝阳区",
                                "venue": "798 艺术区",
                                "price_text": "免费",
                                "is_free": True,
                                "url": "https://example.com/ucca",
                            }
                        ],
                    },
                )
            return httpx.Response(404)

        fake_llm = _FakeChatModel(
            tool_responses=[
                AIMessage(
                    content="你的需求比较宽泛，我先确认一下偏好。",
                    tool_calls=[
                        {
                            "id": "call_clar_1",
                            "name": "ask_user_clarification",
                            "args": {
                                "question": "这周末你更偏向哪种类型的活动？",
                                "reason": "确认偏好后可以帮你精准筛选场次",
                                "options": [
                                    {"label": "室内看展", "description": "美术馆 / 艺术展"},
                                    {"label": "技术沙龙", "description": "AI / 开发者交流"},
                                ],
                                "allow_multiple": True,
                                "allow_custom_input": True,
                            },
                        }
                    ],
                ),
                AIMessage(
                    content="明白，按你的要求查询免费室内展。",
                    tool_calls=[
                        {
                            "id": "call_search_1",
                            "name": "search_events",
                            "args": {"city": "北京", "keyword": "展", "is_free": True},
                        }
                    ],
                ),
                AIMessage(content="已为你找到合适活动。"),
            ],
            structured_result=AgentStructuredAnswer(
                summary="已根据你选择的「室内看展」与「预算 50 元内」为你匹配以下展览。",
                recommendations=[
                    RecommendedEvent(event_id=102, reason="预算内"),
                    RecommendedEvent(event_id=103, reason="超预算，不应出现在结果中"),
                    RecommendedEvent(
                        name="UCCA 免费当代艺术导览",
                        date="2026-12-19",
                        district="朝阳区",
                        venue="798 艺术区",
                        price="免费",
                        reason="室内免费艺术导览",
                        url="https://example.com/ucca",
                    )
                ],
                follow_up_questions=["需要帮你规划周六同区顺路行程吗？"],
            ),
        )

        checkpointer = MemorySaver()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            tools = build_radar_tools("http://127.0.0.1:8000", client=client)
            paused = await run_graph_sync(
                AgentChatRequest(
                    message="这周末去哪玩？",
                    context=AgentChatContext(city="北京", userId="u_clar"),
                ),
                llm=fake_llm,
                tools=tools,
                checkpointer=checkpointer,
            )
            self.assertEqual(paused.status, "interrupted")
            self.assertIsNotNone(paused.interrupt)
            self.assertEqual(paused.interrupt.kind, "clarification")
            self.assertIsNotNone(paused.interrupt.clarification)
            self.assertEqual(len(paused.interrupt.clarification.options), 2)
            self.assertTrue(paused.interrupt.clarification.allow_multiple)

            resumed = await resume_graph_sync(
                AgentResumeRequest(
                    run_id=paused.interrupt.run_id,
                    decision="clarify",
                    selected_options=["室内看展"],
                    custom_input="免费或 50 元以内",
                    idempotencyKey="clar-resume-1",
                ),
                llm=fake_llm,
                tools=tools,
                checkpointer=checkpointer,
            )
            self.assertEqual(resumed.status, "completed")
            self.assertEqual(len(captured_params), 1)
            self.assertNotIn("is_free", captured_params[0])
            self.assertEqual(resumed.trace[1].tool_args["max_budget"], 50)
            search = next(m for m in fake_llm.tool_call_history[-1] if isinstance(m, ToolMessage) and m.name == "search_events")
            self.assertEqual([it["id"] for it in json.loads(search.content)["items"]], [101, 102])
            self.assertEqual({r.event_id for r in resumed.answer.recommendations}, {101, 102})
            self.assertEqual(resumed.trace[0].tool_name, "ask_user_clarification")
            self.assertEqual(resumed.trace[0].approval_status, "approved")
            self.assertIn("室内看展", resumed.trace[0].observation_summary)

    def test_requirements_distinguish_hard_limits_from_preferences_and_revisions(self) -> None:
        req = extract_requirements("周六在海淀区，三个人一共200元，单场最多50元，最好免费", "北京")
        args = apply_requirements("plan_tot_itinerary", {"is_free": True}, req)
        self.assertEqual(args["ticket_limit"], 50)
        self.assertEqual(args["max_budget"], 66.66)
        self.assertTrue(args["prefer_free"])
        self.assertNotIn("is_free", args)
        revised = extract_requirements("改到周日，朝阳优先，只要免费", "北京", req)
        args = apply_requirements("search_events", {"district": "海淀区", "day": "sat"}, revised)
        self.assertNotIn("district", args)
        self.assertEqual(args["prefer_district"], "朝阳区")
        self.assertEqual((args["day"], args["max_budget"], args["is_free"]), ("sun", 50, True))
        self.assertEqual(req["hard"]["day"], "sat")
        self.assertEqual(apply_requirements("send_weekend_digest", {"city": "上海"}, req), {"city": "上海"})
        self.assertNotIn("day", extract_requirements("周六和周日都可以", "北京")["hard"])
        self.assertNotIn("district", extract_requirements("海淀或朝阳都行", "北京")["hard"])
        self.assertNotIn("is_free", extract_requirements("预算100元以内", "北京")["hard"])
        self.assertEqual(extract_requirements("两个人，人均预算100元", "北京")["hard"]["max_budget"], 100)

    async def test_explicit_trip_constraints_override_model_before_search_and_planning(self) -> None:
        rows = [
            {"id": i, "name": f"展览{i}", "start_date": f"2026-12-{day}", "district": area,
             "price_text": price, "is_free": False, "venue": "甲馆"}
            for i, (day, area, price) in enumerate([
                (19, "海淀区", "80元"), (20, "朝阳区", "80元"), (20, "海淀区", "101元"), (20, "海淀区", "100元"),
            ], 1)
        ]

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/weather":
                return httpx.Response(200, json={})
            self.assertEqual(request.url.params["district"], "海淀区")
            return httpx.Response(200, json={"items": rows, "total": len(rows)})

        model = _FakeChatModel([
            AIMessage(content="", tool_calls=[
                {"id": name, "name": name, "args": {"day": "sat", "district": "朝阳区", "max_budget": 200}}
                for name in ("search_events", "plan_tot_itinerary")
            ]), AIMessage(content="已安排"),
        ], structured_result=AgentStructuredAnswer(summary="推荐", recommendations=[
            RecommendedEvent(event_id=row["id"], reason="看展") for row in rows
        ]))
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            tools = build_radar_tools("http://radar.test", client=client, reference_date=date(2026, 12, 18))
            response = await run_graph_sync(
                AgentChatRequest(message="周日下午我想在海淀找个适合约会的展览，两个人一共不超过200元，不要太吵"),
                llm=model, tools=tools, checkpointer=MemorySaver(),
            )
        self.assertEqual([r.event_id for r in response.answer.recommendations], [4])
        self.assertEqual(len(response.trace), 2)
        for step in response.trace:
            self.assertTrue(step.ok, step.observation_summary)
            self.assertEqual(step.tool_args["day"], "sun")
            self.assertEqual(step.tool_args["district"], "海淀区")
            self.assertEqual(step.tool_args["max_budget"], 100)
        tools_out = {m.name: json.loads(m.content) for m in model.tool_call_history[-1] if isinstance(m, ToolMessage)}
        self.assertEqual([x["id"] for x in tools_out["search_events"]["items"]], [4])
        slots = tools_out["plan_tot_itinerary"]["best_branch"]["slots"]
        self.assertEqual([(s["event_id"], s["slot"]) for s in slots], [(4, "周日下午")])

    async def test_location_interrupt_with_sibling_deferral_and_coords_or_decline(self) -> None:
        combo_bodies: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/plan/combo":
                body = json.loads(request.content.decode("utf-8"))
                combo_bodies.append(body)
                return httpx.Response(
                    200,
                    json={
                        "city": "北京",
                        "date_label": "12/19（六）",
                        "district_note": "海淀区（同区顺路）",
                        "weather_summary": "晴 -2~5°C",
                        "weather_tip": "注意保暖",
                        "budget_hint": "全程免费",
                        "items": [
                            {
                                "slot": "上午场",
                                "name": "五道口 AI 开源沙龙",
                                "start_date": "2026-12-19",
                                "end_date": "2026-12-19",
                                "district": "海淀区",
                                "venue": "智造大街",
                                "price": "免费",
                                "url": "https://example.com/salon",
                            }
                        ],
                    },
                )
            return httpx.Response(404)

        # LLM emits request_user_location AND a sibling plan_weekend_combo in the same step;
        # sibling must be deferred with a valid ToolMessage so LLM re-runs with district="海淀区".
        fake_llm = _FakeChatModel(
            tool_responses=[
                AIMessage(
                    content="需要先了解你的位置。",
                    tool_calls=[
                        {
                            "id": "call_loc_1",
                            "name": "request_user_location",
                            "args": {"city": "北京", "reason": "为你匹配离你最近的顺路行程"},
                        },
                        {
                            "id": "call_combo_sib",
                            "name": "plan_weekend_combo",
                            "args": {"city": "北京", "day": "sat"},
                        },
                    ],
                ),
                AIMessage(
                    content="已得知你在海淀区，正在规划海淀区顺路行程。",
                    tool_calls=[
                        {
                            "id": "call_combo_haidian",
                            "name": "plan_weekend_combo",
                            "args": {"city": "北京", "day": "sat", "district": "海淀区"},
                        }
                    ],
                ),
                AIMessage(content="行程已排好。"),
            ],
            structured_result=AgentStructuredAnswer(
                summary="已为你规划周六海淀区半日顺路行程。",
                recommendations=[
                    RecommendedEvent(
                        name="五道口 AI 开源沙龙",
                        date="2026-12-19",
                        district="海淀区",
                        venue="智造大街",
                        price="免费",
                        reason="海淀区同区顺路",
                        url="https://example.com/salon",
                    )
                ],
            ),
        )

        checkpointer = MemorySaver()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            tools = build_radar_tools(
                "http://127.0.0.1:8000", client=client, reference_date=date(2026, 12, 18)
            )
            paused = await run_graph_sync(
                AgentChatRequest(
                    message="帮我规划一个周六半日顺路行程",
                    context=AgentChatContext(city="北京", userId="u_loc"),
                ),
                llm=fake_llm,
                tools=tools,
                checkpointer=checkpointer,
            )
            self.assertEqual(paused.status, "interrupted")
            self.assertEqual(paused.interrupt.kind, "location_request")
            self.assertIn("海淀区", paused.interrupt.location_prompt.suggested_districts)

            resumed = await resume_graph_sync(
                AgentResumeRequest(
                    run_id=paused.interrupt.run_id,
                    decision="provide_location",
                    location=UserLocation(city="北京", area="五道口", source="manual"),
                    idempotencyKey="loc-resume-1",
                ),
                llm=fake_llm,
                tools=tools,
                checkpointer=checkpointer,
            )
            self.assertEqual(resumed.status, "completed")
            # Sibling call was deferred cleanly and both tool_call_ids received ToolMessages
            second_call_msgs = fake_llm.tool_call_history[1]
            tool_msg_ids = [
                m.tool_call_id for m in second_call_msgs if isinstance(m, ToolMessage)
            ]
            self.assertIn("call_loc_1", tool_msg_ids)
            self.assertIn("call_combo_sib", tool_msg_ids)
            self.assertEqual(len(combo_bodies), 1)
            self.assertEqual(combo_bodies[0].get("district"), "海淀区")

        # Also verify declining location works cleanly without interrupting again
        decline_llm = _FakeChatModel(
            tool_responses=[
                AIMessage(
                    content="请授权位置。",
                    tool_calls=[
                        {
                            "id": "call_loc_dec",
                            "name": "request_user_location",
                            "args": {"city": "北京"},
                        }
                    ],
                ),
                # Second call attempts request_user_location again -> must be denied by anti-nagging guardrail!
                AIMessage(
                    content="再问一次。",
                    tool_calls=[
                        {
                            "id": "call_loc_again",
                            "name": "request_user_location",
                            "args": {"city": "北京"},
                        }
                    ],
                ),
                AIMessage(content="好的，将按全城热门区域为你安排。"),
            ],
            structured_result=AgentStructuredAnswer(
                summary="暂未获取你的位置，已为你按全城热门区域推荐。",
                recommendations=[],
            ),
        )
        cp2 = MemorySaver()
        paused2 = await run_graph_sync(
            AgentChatRequest(message="附近有什么好玩的？", context=AgentChatContext(city="北京")),
            llm=decline_llm,
            tools=build_radar_tools("http://127.0.0.1:8000"),
            checkpointer=cp2,
        )
        self.assertEqual(paused2.status, "interrupted")
        resumed2 = await resume_graph_sync(
            AgentResumeRequest(run_id=paused2.interrupt.run_id, decision="reject"),
            llm=decline_llm,
            tools=build_radar_tools("http://127.0.0.1:8000"),
            checkpointer=cp2,
        )
        self.assertEqual(resumed2.status, "completed")
        self.assertTrue(
            any(
                st.tool_name == "request_user_location" and st.policy_action == "deny"
                for st in resumed2.trace
            )
        )

    async def test_existing_user_location_short_circuits_and_preserves_kv_cache(self) -> None:
        fake_llm = _FakeChatModel(
            tool_responses=[
                AIMessage(
                    content="先查下位置。",
                    tool_calls=[
                        {
                            "id": "call_loc_cached",
                            "name": "request_user_location",
                            "args": {"city": "北京"},
                        }
                    ],
                ),
                AIMessage(content="你在海淀区，马上推荐。"),
            ],
            structured_result=AgentStructuredAnswer(
                summary="已结合你的海淀区位置为你筛选活动。",
                recommendations=[],
            ),
        )
        resp = await run_graph_sync(
            AgentChatRequest(
                message="帮我找附近的活动",
                context=AgentChatContext(
                    city="北京",
                    userLocation=UserLocation(city="北京", district="海淀区", source="district_pick"),
                ),
            ),
            llm=fake_llm,
            tools=build_radar_tools("http://127.0.0.1:8000"),
            checkpointer=MemorySaver(),
        )
        # No interrupt because userLocation was already provided in context
        self.assertEqual(resp.status, "completed")
        self.assertEqual(resp.trace[0].tool_name, "request_user_location")
        self.assertTrue(resp.trace[0].cache_hit)
        self.assertIn("海淀区", resp.trace[0].observation_summary)

        # Verify KV Cache prefix stability: messages[0] stays 100% static
        first_call_msgs = fake_llm.tool_call_history[0]
        self.assertIsInstance(first_call_msgs[0], SystemMessage)
        self.assertEqual(first_call_msgs[0].content, REACT_STATIC_SYSTEM_PROMPT)
        self.assertIn("用户已授权位置：北京 · 海淀区", first_call_msgs[-1].content)

    def test_fastapi_location_endpoints_and_health_features(self) -> None:
        with TestClient(app) as client:
            h = client.get("/api/agent/health").json()
            self.assertIn("request_user_location", h["tools"])
            self.assertIn("ask_user_clarification", h["tools"])
            self.assertIn("request_user_location", h["tools"])
            self.assertIn("ask_user_clarification", h["tools"])

            dists = client.get("/api/agent/location/districts?city=上海").json()
            self.assertEqual(dists["city"], "上海")
            self.assertIn("浦东新区", dists["districts"])

            resolved = client.post(
                "/api/agent/location/resolve",
                json={"city": "北京", "area": "中关村", "source": "manual"},
            ).json()
            self.assertEqual(resolved["district"], "海淀区")
            self.assertEqual(resolved["label"], "北京 · 海淀区（中关村）")

            with patch(
                "agent_service.server.resolve_location_by_ip",
                new=AsyncMock(
                    return_value={
                        "ok": True,
                        "city": "北京",
                        "district": "海淀区",
                        "area": "",
                        "source": "ip",
                        "supported_city": True,
                        "label": "北京 · 海淀区",
                    }
                ),
            ):
                ip_res = client.get("/api/agent/location/ip")
                self.assertEqual(ip_res.status_code, 200)
                self.assertEqual(ip_res.json()["city"], "北京")
                self.assertEqual(ip_res.json()["source"], "ip")

    async def test_normalize_supported_city_and_ip_geolocation_fallback(self) -> None:
        self.assertEqual(normalize_supported_city("Beijing"), "北京")
        self.assertEqual(normalize_supported_city("上海市"), "上海")
        self.assertEqual(normalize_supported_city("Shenzhen City"), "深圳")

        # 1. ipwho.is primary provider
        def handler_ok(request: httpx.Request) -> httpx.Response:
            if "ipwho.is" in str(request.url):
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "city": "Shanghai",
                        "region": "Shanghai",
                        "latitude": 31.231,
                        "longitude": 121.484,
                    },
                )
            return httpx.Response(404)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler_ok)) as c1:
            res1 = await resolve_location_by_ip("1.2.3.4", client=c1)
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["city"], "上海")
            self.assertEqual(res1["district"], "黄浦区")
            self.assertEqual(res1["source"], "ip")
            self.assertTrue(res1["supported_city"])

        # 2. Primary fails -> fallback to ip-api.com
        def handler_fb(request: httpx.Request) -> httpx.Response:
            if "ipwho.is" in str(request.url):
                return httpx.Response(503)
            if "ip-api.com" in str(request.url):
                return httpx.Response(
                    200,
                    json={
                        "status": "success",
                        "city": "北京市",
                        "regionName": "北京",
                        "lat": 39.922,
                        "lon": 116.444,
                    },
                )
            return httpx.Response(404)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler_fb)) as c2:
            res2 = await resolve_location_by_ip("127.0.0.1", client=c2)
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["city"], "北京")
            self.assertEqual(res2["district"], "朝阳区")

        # 3. Both providers fail -> graceful ok=False
        def handler_err(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("offline", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler_err)) as c3:
            res3 = await resolve_location_by_ip("1.2.3.4", client=c3)
            self.assertFalse(res3["ok"])


if __name__ == "__main__":
    unittest.main()
