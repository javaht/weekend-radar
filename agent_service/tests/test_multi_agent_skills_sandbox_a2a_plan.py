from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver

from agent_service.a2a import A2AClient, A2ATaskStore, WeekendRadarA2AServer
from agent_service.graph import (
    get_graph_mermaid,
    get_graph_run_state,
    resume_graph_stream,
    resume_graph_sync,
    run_graph_stream,
    run_graph_sync,
)
from agent_service.graph.multi_agent import (
    SUBAGENT_PROFILES,
    route_to_subagent,
    scope_tools_for_agent,
)
from agent_service.prompts import REACT_STATIC_SYSTEM_PROMPT
from agent_service.runtime.context_manager import build_initial_messages
from agent_service.runtime.guardrails import (
    APPROVAL_TOOLS,
    INTERACTIVE_TOOLS,
    READ_ONLY_TOOLS,
    evaluate_tool_policy,
)
from agent_service.runtime.rbac import check_tool_permission
from agent_service.runtime.sandbox import run_sandboxed_python, validate_sandbox_code
from agent_service.schemas import (
    AgentChatContext,
    AgentChatRequest,
    AgentResumeRequest,
    AgentStructuredAnswer,
)
from agent_service.server import app
from agent_service.skills import SkillRegistry
from agent_service.tools.registry import build_radar_tools, summarize_tool_observation


class _ScriptedStructuredModel:
    def __init__(self, result: AgentStructuredAnswer) -> None:
        self._result = result

    async def ainvoke(self, messages: Any) -> AgentStructuredAnswer:
        return self._result


class _ScriptedMultiAgentLLM:
    def __init__(self, steps: list[AIMessage], answer: AgentStructuredAnswer) -> None:
        self._steps = list(steps)
        self._answer = answer
        self.bound_tool_names: list[list[str]] = []
        self.seen_system_prompts: list[str] = []
        self.calls = 0

    def bind_tools(self, tools: Any) -> "_ScriptedMultiAgentLLM":
        self.bound_tool_names.append([getattr(t, "name", "") for t in (tools or [])])
        return self

    async def ainvoke(self, messages: Any) -> AIMessage:
        if messages:
            self.seen_system_prompts.append(str(getattr(messages[0], "content", "")))
        idx = min(self.calls, len(self._steps) - 1)
        self.calls += 1
        return self._steps[idx]

    def with_structured_output(self, schema: Any, **kwargs: Any) -> _ScriptedStructuredModel:
        return _ScriptedStructuredModel(self._answer)


class TestDynamicSkills(unittest.TestCase):
    def test_builtin_skills_load_match_toggle_and_reload(self) -> None:
        reg = SkillRegistry()
        items = reg.list_skills()
        names = {s["name"] for s in items}
        self.assertTrue(
            {
                "rainy-day-guide",
                "family-kids-weekend",
                "free-expo-hunter",
                "weekend-budget-audit",
            }.issubset(names)
        )

        # Trigger matching
        matched_rain = reg.match_skills("这周末下雨想去室内避雨看展")
        self.assertTrue(any(s.name == "rainy-day-guide" for s in matched_rain))

        # Explicit /skill-name matching
        matched_exp = reg.match_skills("帮我看看 /free-expo-hunter 北京周末")
        self.assertEqual(matched_exp[0].name, "free-expo-hunter")

        # Toggle disable
        reg.set_enabled("free-expo-hunter", False)
        matched_after = reg.match_skills("这周末免费活动")
        self.assertFalse(any(s.name == "free-expo-hunter" for s in matched_after))
        reg.set_enabled("free-expo-hunter", True)

        # Hot reload with temp dir
        with tempfile.TemporaryDirectory() as tmpdir:
            sdir = Path(tmpdir) / "custom-coffee"
            sdir.mkdir(parents=True)
            (sdir / "SKILL.md").write_text(
                "---\nname: custom-coffee\ntitle: 咖啡市集探索\ntriggers: [咖啡, 手冲]\npreferred_agent: discovery\npriority: 99\n---\n优先筛选咖啡市集活动。",
                encoding="utf-8",
            )
            tmp_reg = SkillRegistry(skills_dir=tmpdir)
            self.assertEqual(tmp_reg.match_skills("北京手冲咖啡市集")[0].name, "custom-coffee")

    def test_progressive_disclosure_preserves_static_system_prompt(self) -> None:
        reg = SkillRegistry()
        matched = reg.match_skills("带娃下雨天室内玩")
        ctx = reg.format_progressive_context(matched)
        self.assertIn("动态加载技能", ctx)
        msgs = build_initial_messages(
            user_input="带娃下雨天室内玩",
            history=[],
            today="2026-12-20",
            weekday="周日",
            city="北京",
            active_tab="intel",
            skills_context_text=ctx,
            subagent_directive="当前以 planner 身份工作",
        )
        # Hard invariant: SystemMessage[0] MUST remain 100% static
        self.assertEqual(msgs[0].content, REACT_STATIC_SYSTEM_PROMPT)
        self.assertIn("动态加载技能", msgs[-1].content)
        self.assertIn("planner", msgs[-1].content)


class TestPythonSandbox(unittest.TestCase):
    def test_sandbox_executes_pure_math_and_statistics(self) -> None:
        events = [
            {"name": "展A", "district": "朝阳区", "is_free": True, "price": "免费"},
            {"name": "展B", "district": "朝阳区", "is_free": False, "price": "¥80"},
            {"name": "展C", "district": "海淀区", "is_free": False, "price": "¥120"},
        ]
        code = (
            "from collections import Counter\n"
            "import statistics\n"
            "free_cnt = sum(1 for e in EVENTS if e.get('is_free'))\n"
            "dists = dict(Counter(e['district'] for e in EVENTS))\n"
            "RESULT = {'total': len(EVENTS), 'free_ratio': round(free_cnt / len(EVENTS), 2), 'districts': dists, 'avg_paid': statistics.mean([80, 120])}\n"
            "print('done')\n"
        )
        res = run_sandboxed_python(code, events=events, timeout_sec=3.0)
        self.assertTrue(res.ok, res.error)
        self.assertEqual(res.result["total"], 3)
        self.assertEqual(res.result["free_ratio"], 0.33)
        self.assertEqual(res.result["avg_paid"], 100)
        self.assertEqual(res.result["districts"]["朝阳区"], 2)
        self.assertIn("done", res.stdout)

    def test_sandbox_blocks_dangerous_code_and_timeout(self) -> None:
        dangerous_cases = [
            ("import os\nRESULT = os.listdir('.')", "SANDBOX_FORBIDDEN_IMPORT"),
            ("from subprocess import run\nrun(['ls'])", "SANDBOX_FORBIDDEN_IMPORT"),
            ("f = open('/etc/passwd')", "SANDBOX_FORBIDDEN_CALL"),
            ("eval('1+1')", "SANDBOX_FORBIDDEN_CALL"),
            ("x = ().__class__.__subclasses__()", "SANDBOX_FORBIDDEN_ATTR"),
        ]
        for bad_code, expected_code in dangerous_cases:
            ok, code, _ = validate_sandbox_code(bad_code)
            self.assertFalse(ok, f"Should reject: {bad_code}")
            self.assertEqual(code, expected_code)

        # Infinite loop must be terminated cleanly
        res_to = run_sandboxed_python("while True:\n    pass\n", timeout_sec=0.5)
        self.assertFalse(res_to.ok)
        self.assertEqual(res_to.error_code, "SANDBOX_TIMEOUT")

    def test_sandbox_blocks_module_attribute_escape(self) -> None:
        """Whitelisted modules must not expose sys/os, which would reach the real interpreter."""
        # Chain A: statistics.sys / fractions.sys -> sys.modules["os"] -> popen
        for mod in ("statistics", "fractions"):
            for attr in ("sys", "os"):
                res = run_sandboxed_python(
                    f"import {mod}\nRESULT = {mod}.{attr}.modules['os'].popen('id').read()",
                    events=[],
                )
                self.assertFalse(res.ok, f"{mod}.{attr} must not be reachable")
                self.assertIn("has no attribute", res.error)

    def test_sandbox_blocks_operator_string_escape(self) -> None:
        """operator.attrgetter resolves names from strings, so the AST scan cannot see them."""
        # Chain B: attrgetter("__"+"globals__") -> real __builtins__ -> open / __import__("os")
        escapes = [
            'import operator\nRESULT = operator.attrgetter("__class__")(1)',
            'import operator\nRESULT = operator.methodcaller("__subclasses__")(1)',
            'import operator\ng = operator.attrgetter\n'
            'RESULT = g("__" + "globals__")(len)["__builtins__"]["open"]("/etc/hosts").read()',
            'import operator\nRESULT = operator.itemgetter("__class__")([1])',
        ]
        for bad_code in escapes:
            ok, code, _ = validate_sandbox_code(bad_code)
            self.assertFalse(ok, f"Should reject: {bad_code}")
            self.assertEqual(code, "SANDBOX_FORBIDDEN_IMPORT")

        # Dunder string literals are rejected regardless of how they are assembled
        ok, code, _ = validate_sandbox_code('s = "__globals__"\nRESULT = s')
        self.assertFalse(ok)
        self.assertEqual(code, "SANDBOX_FORBIDDEN_DUNDER_LITERAL")

    def test_sandbox_audit_hook_backstop(self) -> None:
        """Even with the AST check bypassed, the child audit hook refuses the operation."""
        import json as _json
        import subprocess as _subprocess

        from agent_service.runtime.sandbox import ALLOWED_MODULES, _CHILD_RUNNER

        payload = _json.dumps(
            {
                "code": (
                    "import statistics\n"
                    "b = statistics.mean.__globals__['__builtins__']\n"
                    "RESULT = {'x': b['open']('/etc/hosts').read()[:20]}\n"
                ),
                "events": [],
                "context": {},
                "cpu_sec": 3,
                "allowed_modules": sorted(ALLOWED_MODULES),
            },
            ensure_ascii=False,
        )
        proc = _subprocess.run(
            [sys.executable, "-I", "-c", _CHILD_RUNNER],
            input=payload,
            capture_output=True,
            text=True,
            timeout=10,
            env={},
        )
        out = _json.loads(proc.stdout.strip())
        self.assertFalse(out["ok"])
        self.assertIn("sandbox denied audit event", out["error"])

    def test_sandbox_still_runs_whitelisted_computations(self) -> None:
        """Every whitelisted module must keep working after the hardening."""
        code = (
            "import math, statistics, json, collections, datetime, itertools, functools, re, decimal, fractions\n"
            "from collections import Counter, defaultdict\n"
            "from decimal import Decimal\n"
            "from fractions import Fraction\n"
            "from datetime import date, timedelta\n"
            "from itertools import chain\n"
            "from functools import reduce\n"
            "RESULT = {\n"
            "  'mean': statistics.mean([1, 2, 3]),\n"
            "  'sqrt': math.sqrt(9),\n"
            "  'counter': dict(Counter('aab')),\n"
            "  'dec': str(Decimal('1.1') + Decimal('2.2')),\n"
            "  'frac': str(Fraction(1, 3) + Fraction(1, 6)),\n"
            "  'date': str(date(2026, 1, 1) + timedelta(days=1)),\n"
            "  'chain': list(chain([1, 2], [3])),\n"
            "  'reduce': reduce(lambda a, b: a + b, [1, 2, 3]),\n"
            "  're': bool(re.match(r'^ab', 'abc')),\n"
            "  'json': json.dumps({'k': 1}),\n"
            "  'dd': len(defaultdict(int)),\n"
            "}\n"
        )
        res = run_sandboxed_python(code, events=[{"name": "x", "price": 10}], context={"city": "北京"})
        self.assertTrue(res.ok, res.error)
        self.assertEqual(res.result["mean"], 2)
        self.assertEqual(res.result["sqrt"], 3.0)
        self.assertEqual(res.result["counter"], {"a": 2, "b": 1})
        self.assertEqual(res.result["dec"], "3.3")
        self.assertEqual(res.result["frac"], "1/2")
        self.assertEqual(res.result["date"], "2026-01-02")
        self.assertEqual(res.result["reduce"], 6)
        self.assertTrue(res.result["re"])


class TestMultiAgentAndPlanMode(unittest.IsolatedAsyncioTestCase):
    def test_router_and_tool_scoping_and_mermaid(self) -> None:
        tools = build_radar_tools("http://127.0.0.1:8000")
        self.assertEqual(len(tools), 12)

        r_ops = route_to_subagent("帮我触发一次北京采集试跑", user_role="admin")
        self.assertEqual(r_ops["agent"], "ops")
        r_ops_viewer = route_to_subagent("帮我触发一次北京采集试跑", user_role="viewer")
        self.assertEqual(r_ops_viewer["agent"], "discovery")
        r_plan = route_to_subagent("帮我规划两天顺路行程")
        self.assertEqual(r_plan["agent"], "planner")
        r_disc = route_to_subagent("这周末北京有什么展览")
        self.assertEqual(r_disc["agent"], "discovery")

        disc_tools = {t.name for t in scope_tools_for_agent(tools, "discovery")}
        self.assertIn("run_python_analysis", disc_tools)
        self.assertIn("handoff_to_agent", disc_tools)
        self.assertNotIn("trigger_city_crawl", disc_tools)

        # The static prompt asks for ask_user_clarification on e.g. 「帮我安排一下周末」, which routes
        # to planner — so planner has to be able to clarify instead of planning blind
        planner_tools = {t.name for t in scope_tools_for_agent(tools, "planner")}
        self.assertIn("ask_user_clarification", planner_tools)
        self.assertIn("request_user_location", planner_tools)
        self.assertNotIn("trigger_city_crawl", planner_tools)

        ops_tools = {t.name for t in scope_tools_for_agent(tools, "ops")}
        self.assertIn("trigger_city_crawl", ops_tools)
        self.assertIn("send_weekend_digest", ops_tools)

        # Plan mode readonly guardrail
        dec = evaluate_tool_policy(
            "trigger_city_crawl",
            {"city": "北京"},
            seen_calls=[],
            total_calls=0,
            plan_mode_readonly=True,
        )
        self.assertEqual(dec.action, "deny")

        mermaid = get_graph_mermaid()
        for node in ("input_guard", "supervisor", "plan_review", "agent", "policy_gate", "human_approval"):
            self.assertIn(node, mermaid)

    def test_tool_metadata_is_registered_everywhere(self) -> None:
        """A tool lives in several hand-maintained lists; registering it in only some fails loudly here."""
        tools = build_radar_tools("http://127.0.0.1:8000")
        names = {t.name for t in tools}

        # Policy classification: every tool in exactly one bucket, no stale names
        self.assertFalse(READ_ONLY_TOOLS & INTERACTIVE_TOOLS)
        self.assertFalse(READ_ONLY_TOOLS & set(APPROVAL_TOOLS))
        self.assertFalse(INTERACTIVE_TOOLS & set(APPROVAL_TOOLS))
        self.assertEqual(names, READ_ONLY_TOOLS | INTERACTIVE_TOOLS | set(APPROVAL_TOOLS))

        # RBAC: viewer gets everything except the two write tools
        for name in names:
            self.assertEqual(
                check_tool_permission("viewer", name).allowed, name not in APPROVAL_TOOLS, name
            )

        # Prompt guidance and UI summaries know every tool
        for name in names:
            self.assertIn(f"`{name}`", REACT_STATIC_SYSTEM_PROMPT)
            self.assertNotEqual(summarize_tool_observation(name, '{"ok": true}'), "工具执行完成")

        # Specialist tool sets only reference real tools
        for agent_name, profile in SUBAGENT_PROFILES.items():
            allowed = set(profile["allowed_tools"])
            self.assertTrue(allowed, agent_name)
            self.assertTrue(allowed <= names, agent_name)

    async def test_handoff_execution_and_limit_guardrail(self) -> None:
        tools = build_radar_tools("http://127.0.0.1:8000")
        llm = _ScriptedMultiAgentLLM(
            steps=[
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "handoff_to_agent",
                            "args": {"target_agent": "planner", "reason": "需要进一步编排顺路路线"},
                            "id": "call_ho_1",
                        }
                    ],
                ),
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "handoff_to_agent",
                            "args": {"target_agent": "ops", "reason": "二次交接"},
                            "id": "call_ho_2",
                        }
                    ],
                ),
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "handoff_to_agent",
                            "args": {"target_agent": "discovery", "reason": "三次交接应被拦"},
                            "id": "call_ho_3",
                        }
                    ],
                ),
                AIMessage(content="已完成协作汇总"),
            ],
            answer=AgentStructuredAnswer(summary="已完成专家交接汇总", recommendations=[]),
        )
        req = AgentChatRequest(
            message="北京有什么展览？",
            context=AgentChatContext(city="北京"),
        )
        resp = await run_graph_sync(
            req,
            llm=llm,
            tools=tools,
            checkpointer=MemorySaver(),
            max_steps=6,
            max_tool_calls=6,
        )
        self.assertEqual(resp.status, "completed")
        self.assertEqual(len(resp.handoff_history), 2)
        self.assertEqual(resp.handoff_history[0]["to_agent"], "planner")
        self.assertEqual(resp.handoff_history[1]["to_agent"], "ops")
        # SystemMessage invariant across multi-agent loop
        self.assertTrue(all(p == REACT_STATIC_SYSTEM_PROMPT for p in llm.seen_system_prompts))

    async def test_interactive_plan_mode_revise_approve_and_cancel(self) -> None:
        tools = build_radar_tools("http://127.0.0.1:8000")
        cp = MemorySaver()
        llm = _ScriptedMultiAgentLLM(
            steps=[AIMessage(content="已按计划完成推荐")],
            answer=AgentStructuredAnswer(summary="已按批准计划执行完毕", recommendations=[]),
        )
        req = AgentChatRequest(
            message="帮我规划北京周六日行程",
            context=AgentChatContext(city="北京", planMode=True),
        )
        # 1) Initial pause for plan review
        r1 = await run_graph_sync(req, llm=llm, tools=tools, checkpointer=cp)
        self.assertEqual(r1.status, "interrupted")
        self.assertEqual(r1.interrupt.kind, "plan_approval")
        self.assertEqual(r1.interrupt.plan_approval.revision, 1)
        self.assertEqual(llm.calls, 0)

        # 2) Revise plan -> re-pauses with revision 2 and feedback applied
        r2 = await resume_graph_sync(
            AgentResumeRequest(
                run_id=r1.run_id,
                decision="revise_plan",
                comment="只要免费室内展并控制预算",
            ),
            llm=llm,
            tools=tools,
            checkpointer=cp,
        )
        self.assertEqual(r2.status, "interrupted")
        self.assertEqual(r2.interrupt.kind, "plan_approval")
        self.assertEqual(r2.interrupt.plan_approval.revision, 2)
        self.assertTrue(
            any("免费室内展" in st.title for st in r2.interrupt.plan_approval.steps)
        )
        self.assertEqual(llm.calls, 0)

        # 3) Approve plan -> executes to completion
        r3 = await resume_graph_sync(
            AgentResumeRequest(run_id=r1.run_id, decision="approve_plan"),
            llm=llm,
            tools=tools,
            checkpointer=cp,
        )
        self.assertEqual(r3.status, "completed")
        self.assertEqual(r3.answer.summary, "已按计划完成推荐")
        self.assertEqual(llm.calls, 1)
        approved = (await get_graph_run_state(cp, r1.run_id))["execution_plan"]
        self.assertEqual(approved[0]["status"], "done")  # revision applied
        self.assertEqual({s["status"] for s in approved if s["tool"]}, {"skipped"})
        self.assertEqual(approved[-1]["status"], "done")

        # 4) Cancel flow exits cleanly without invoking LLM
        llm_cancel = _ScriptedMultiAgentLLM(
            steps=[AIMessage(content="不应执行")],
            answer=AgentStructuredAnswer(summary="不应执行", recommendations=[]),
        )
        c1 = await run_graph_sync(req, llm=llm_cancel, tools=tools, checkpointer=cp)
        c2 = await resume_graph_sync(
            AgentResumeRequest(run_id=c1.run_id, decision="cancel_plan"),
            llm=llm_cancel,
            tools=tools,
            checkpointer=cp,
        )
        self.assertEqual(c2.status, "completed")
        self.assertEqual(c2.stop_reason, "plan_cancelled")
        self.assertEqual(llm_cancel.calls, 0)
        cancelled = (await get_graph_run_state(cp, c1.run_id))["execution_plan"]
        self.assertEqual({s["status"] for s in cancelled}, {"cancelled"})

    async def test_plan_progress_tracks_separate_write_approvals(self) -> None:
        cp = MemorySaver()
        llm = _ScriptedMultiAgentLLM(
            steps=[
                AIMessage(content="", tool_calls=[
                    {"id": "crawl", "name": "trigger_city_crawl", "args": {"city": "北京", "dry_run": True}},
                    {"id": "digest", "name": "send_weekend_digest", "args": {"city": "北京", "dry_run": True}},
                ]),
                AIMessage(content="仅推送试跑。"),
            ],
            answer=AgentStructuredAnswer(summary="仅推送试跑。"),
        )
        requests = []

        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request.url.path)
            return httpx.Response(200, json={"ok": True, "dry_run": True})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            tools = build_radar_tools(client=client)
            review = await run_graph_sync(
                AgentChatRequest(message="/plan 试跑北京采集并推送精选"), llm, tools, cp
            )
            first = await resume_graph_sync(
                AgentResumeRequest(run_id=review.run_id, decision="approve_plan"), llm, tools, cp
            )
            self.assertEqual(first.interrupt.tool_name, "trigger_city_crawl")
            paused = (await get_graph_run_state(cp, review.run_id))["execution_plan"]
            self.assertEqual([s["status"] for s in paused], ["pending", "awaiting_approval", "pending", "pending"])
            second = await resume_graph_sync(
                AgentResumeRequest(run_id=review.run_id, decision="reject"), llm, tools, cp
            )
            self.assertEqual(second.interrupt.tool_name, "send_weekend_digest")
            events = [ev async for ev in resume_graph_stream(
                AgentResumeRequest(run_id=review.run_id, decision="approve"), llm, tools, cp
            )]
        self.assertEqual(requests, ["/api/radar/digest"])
        plans = [[s["status"] for s in ev["steps"]] for ev in events if ev["type"] == "plan"]
        self.assertIn(["pending", "rejected", "running", "pending"], plans)
        answer = next(ev for ev in events if ev["type"] == "answer")
        self.assertEqual([s["status"] for s in answer["execution_plan"]], ["skipped", "rejected", "done", "done"])

    async def test_automatic_plan_tracks_tool_failure_and_budget_fallback(self) -> None:
        llm = _ScriptedMultiAgentLLM(
            steps=[AIMessage(content="", tool_calls=[{"id": "search", "name": "search_events", "args": {}}])],
            answer=AgentStructuredAnswer(summary="预算耗尽，不应调用合成。"),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(400))) as client:
            events = [ev async for ev in run_graph_stream(
                AgentChatRequest(message="北京免费室内展览有哪些？"), llm, build_radar_tools(client=client),
                MemorySaver(), token_budget=1,
            )]
        plans = [[s["status"] for s in ev["steps"]] for ev in events if ev["type"] == "plan"]
        self.assertIn(["done", "running", "pending"], plans)
        self.assertIn(["done", "failed", "pending"], plans)
        answer = next(ev for ev in events if ev["type"] == "answer")
        self.assertEqual(answer["stop_reason"], "token_budget_exceeded")
        self.assertEqual([s["status"] for s in answer["execution_plan"]], ["done", "failed", "partial"])

    async def test_automatic_plan_distinguishes_policy_denial_from_skipped_search(self) -> None:
        llm = _ScriptedMultiAgentLLM(
            steps=[
                AIMessage(content="", tool_calls=[
                    {"id": "weather", "name": "get_weekend_weather", "args": {"city": "北京"}},
                    {"id": "route", "name": "plan_tot_itinerary", "args": {"city": "北京"}},
                ]),
                AIMessage(content="仅查到天气。"),
            ],
            answer=AgentStructuredAnswer(summary="仅查到天气。"),
        )
        transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"this_weekend": {"summary": "晴"}}))
        async with httpx.AsyncClient(transport=transport) as client:
            events = [ev async for ev in run_graph_stream(
                AgentChatRequest(message="规划北京周六行程"), llm, build_radar_tools(client=client),
                MemorySaver(), max_tool_calls=1,
            )]
        answer = next(ev for ev in events if ev["type"] == "answer")
        self.assertEqual([s["status"] for s in answer["execution_plan"]], ["done", "skipped", "blocked", "done"])

    async def test_slash_plan_prefix_activates_plan_mode_and_strips_prefix(self) -> None:
        tools = build_radar_tools("http://127.0.0.1:8000")
        cp = MemorySaver()
        llm = _ScriptedMultiAgentLLM(
            steps=[AIMessage(content="已按 /plan 推荐")],
            answer=AgentStructuredAnswer(summary="已按 /plan 执行完毕", recommendations=[]),
        )
        req = AgentChatRequest(
            message="/plan 帮我规划北京两日行程",
            context=AgentChatContext(city="北京"),
        )
        r1 = await run_graph_sync(req, llm=llm, tools=tools, checkpointer=cp)
        self.assertEqual(r1.status, "interrupted")
        self.assertEqual(r1.interrupt.kind, "plan_approval")
        self.assertEqual(llm.calls, 0)
        # Ensure cleaned user_input has no leading /plan prefix in checkpoint
        st = await get_graph_run_state(cp, r1.run_id)
        self.assertEqual(st["user_input"], "帮我规划北京两日行程")

    async def test_hitl_resume_resets_wall_time_and_partial_result_keeps_action_receipt(self) -> None:
        import time as _time
        from agent_service.graph.builder import build_agent_graph
        from agent_service.runtime.loop_controls import build_partial_result

        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"ok": True, "city": "北京", "dry_run": True, "message": "周末精选任务已触发"},
            )

        cp = MemorySaver()
        llm = _ScriptedMultiAgentLLM(
            steps=[
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "send_weekend_digest",
                            "args": {"city": "北京", "dry_run": True, "refresh": False},
                            "id": "call_digest_1",
                        }
                    ],
                ),
                AIMessage(content="已成功触发北京周末精选试跑。"),
            ],
            answer=AgentStructuredAnswer(summary="已成功触发北京周末精选试跑。", recommendations=[]),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
            tools = build_radar_tools("http://127.0.0.1:8000", client=client)
            r1 = await run_graph_sync(
                AgentChatRequest(
                    message="帮我触发一次北京的周末精选试跑",
                    context=AgentChatContext(city="北京"),
                ),
                llm=llm,
                tools=tools,
                checkpointer=cp,
                max_wall_time=1.0,
            )
            self.assertEqual(r1.status, "interrupted")

            # Simulate user waiting 150s on the approval card before clicking approve
            real_mono = _time.monotonic()
            with patch("agent_service.graph.runner.time.monotonic", return_value=real_mono + 150.0), \
                 patch("agent_service.graph.nodes.time.monotonic", return_value=real_mono + 150.0):
                r2 = await resume_graph_sync(
                    AgentResumeRequest(run_id=r1.run_id, decision="approve"),
                    llm=llm,
                    tools=tools,
                    checkpointer=cp,
                )
            self.assertEqual(r2.status, "completed")
            self.assertNotEqual(r2.stop_reason, "wall_time_exceeded")

        partial = build_partial_result(
            [json.dumps({"ok": True, "city": "北京", "dry_run": True, "message": "周末精选任务已触发"}, ensure_ascii=False)],
            reason="超时降级",
        )
        self.assertIn("周末精选任务已触发", partial.summary)
        self.assertNotIn("换个关键词或城区再试试？", partial.follow_up_questions)


class TestA2AProtocolAndEndpoints(unittest.IsolatedAsyncioTestCase):
    async def test_a2a_server_and_client_lifecycle(self) -> None:
        store = A2ATaskStore(db_path=":memory:")
        reg = SkillRegistry()
        srv = WeekendRadarA2AServer(task_store=store, skill_registry=reg)
        cp = MemorySaver()
        tools = build_radar_tools("http://127.0.0.1:8000")
        llm = _ScriptedMultiAgentLLM(
            steps=[AIMessage(content="A2A 任务完成")],
            answer=AgentStructuredAnswer(summary="已为你完成北京周末行程", recommendations=[]),
        )

        # 1) Discovery card
        card = srv.build_agent_card("http://testserver")
        self.assertEqual(card["url"], "http://testserver/a2a")
        self.assertTrue(len(card["skills"]) >= 5)

        async def _chat(req: AgentChatRequest):
            return await run_graph_sync(req, llm=llm, tools=tools, checkpointer=cp, skill_registry=reg)

        async def _resume(req: AgentResumeRequest):
            return await resume_graph_sync(req, llm=llm, tools=tools, checkpointer=cp, skill_registry=reg)

        # 2) Input-required flow (plan_mode=True) -> resume via taskId -> completed
        r1 = await srv.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "message/send",
                "params": {
                    "message": {"role": "user", "parts": [{"kind": "text", "text": "规划北京周末"}]},
                    "metadata": {"city": "北京", "plan_mode": True},
                },
            },
            run_chat_fn=_chat,
            resume_fn=_resume,
        )
        task_id = r1["result"]["id"]
        self.assertEqual(r1["result"]["status"]["state"], "input-required")

        r2 = await srv.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "message/send",
                "params": {
                    "taskId": task_id,
                    "message": {"role": "user", "parts": [{"kind": "text", "text": "批准执行"}]},
                },
            },
            run_chat_fn=_chat,
            resume_fn=_resume,
        )
        self.assertEqual(r2["result"]["status"]["state"], "completed")
        self.assertTrue(len(r2["result"]["artifacts"]) == 1)

        # 3) tasks/get & tasks/cancel
        r_get = await srv.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": 3, "method": "tasks/get", "params": {"id": task_id}}
        )
        self.assertEqual(r_get["result"]["id"], task_id)

        # A task that already reached "completed" must NOT be cancelable: overwriting the
        # terminal state told clients their result was withdrawn when it was not.
        r_cancel_done = await srv.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": 4, "method": "tasks/cancel", "params": {"id": task_id}}
        )
        self.assertIn("error", r_cancel_done)
        self.assertEqual(r_cancel_done["error"]["code"], -32002)
        still = await srv.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": 41, "method": "tasks/get", "params": {"id": task_id}}
        )
        self.assertEqual(still["result"]["status"]["state"], "completed")

        # A non-terminal task cancels normally
        submitted = srv.task_store.save_task(
            {
                "id": "a2a_pending_task",
                "contextId": "ctx_pending",
                "status": {"state": "submitted", "timestamp": ""},
                "history": [],
                "artifacts": [],
                "metadata": {},
            }
        )
        r_cancel = await srv.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": 42, "method": "tasks/cancel", "params": {"id": submitted["id"]}}
        )
        self.assertEqual(r_cancel["result"]["status"]["state"], "canceled")

        # 4) message/stream SSE frames
        frames = [
            ev
            async for ev in srv.stream_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "message/stream",
                    "params": {
                        "message": {"role": "user", "parts": [{"kind": "text", "text": "北京活动"}]},
                    },
                },
                run_chat_fn=_chat,
                resume_fn=_resume,
            )
        ]
        self.assertGreaterEqual(len(frames), 3)
        self.assertEqual(frames[0]["result"]["status"]["state"], "working")
        self.assertTrue(frames[-1]["result"]["final"])
        store.close()

    def test_fastapi_health_skills_and_a2a_card_endpoints(self) -> None:
        with TestClient(app) as client:
            h = client.get("/api/agent/health").json()
            for feat in (
                "dynamic_skills",
                "sandbox_code_execution",
                "a2a_protocol",
            ):
                self.assertIn(feat, h["features"])
            self.assertEqual(h["subagents"], ["discovery", "planner", "ops"])
            self.assertGreaterEqual(h["skills_count"], 4)

            skills_res = client.get("/api/agent/skills").json()
            self.assertTrue(skills_res["ok"])
            self.assertGreaterEqual(skills_res["count"], 4)

            # Toggle skill via PUT
            put_res = client.put(
                "/api/agent/skills/free-expo-hunter", json={"enabled": False}
            ).json()
            self.assertFalse(put_res["skill"]["enabled"])
            client.put("/api/agent/skills/free-expo-hunter", json={"enabled": True})

            # Viewer cannot reload skills
            forbid = client.post("/api/agent/skills/reload", headers={"X-Agent-Role": "viewer"})
            self.assertEqual(forbid.status_code, 403)

            card = client.get("/.well-known/agent.json").json()
            self.assertEqual(card["name"], "Weekend Radar Multi-Agent")
            self.assertTrue(card["url"].endswith("/a2a"))

            info = client.get("/api/agent/a2a/info").json()
            self.assertTrue(info["ok"])


if __name__ == "__main__":
    unittest.main()
