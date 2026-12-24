from __future__ import annotations

import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

import httpx

from agent_service.config import AgentSettings
from agent_service.eval import run_eval
from agent_service.retrieval import EventIndexStore, HeuristicMultiFactorReranker, LocalHashEmbeddingProvider, UserProfile

from agent_service.eval.benchmark import (
    compare_with_baseline,
    render_benchmark_markdown,
    run_benchmark_async,
)
from agent_service.eval.judge import HeuristicJudge, JudgeVerdict, LLMJudge, evaluate_rules
from agent_service.eval.run_eval import (
    DATASETS_DIR,
    evaluate_suite_async,
    load_jsonl,
    render_eval_markdown,
)


class _FakeJudgeStructuredRunner:
    def __init__(self, verdict: Any = None, exc: Exception | None = None) -> None:
        self._verdict = verdict
        self._exc = exc

    async def ainvoke(self, messages: Any) -> Any:
        if self._exc is not None:
            raise self._exc
        return self._verdict


class _FakeJudgeLLM:
    def __init__(self, verdict: Any = None, exc: Exception | None = None) -> None:
        self._verdict = verdict
        self._exc = exc

    def with_structured_output(
        self, schema: Any, method: str = "function_calling"
    ) -> _FakeJudgeStructuredRunner:
        return _FakeJudgeStructuredRunner(self._verdict, self._exc)


class Phase2CEvalTests(unittest.IsolatedAsyncioTestCase):
    def test_eval_datasets_exist_and_meet_counts(self) -> None:
        eval_rows = load_jsonl(DATASETS_DIR / "agent_eval.jsonl")
        bad_rows = load_jsonl(DATASETS_DIR / "bad_cases.jsonl")
        self.assertGreaterEqual(len(eval_rows), 30)
        self.assertEqual(len(bad_rows), 10)
        for row in eval_rows + bad_rows:
            self.assertIn("id", row)
            self.assertIn("category", row)
            self.assertTrue("input" in row or "input_repeat" in row)

    async def test_bad_cases_regression_suite_100_percent_pass_offline(self) -> None:
        report = await evaluate_suite_async(
            suite="bad_cases", mode="offline", use_judge=True
        )
        self.assertEqual(report["total"], 10)
        self.assertEqual(report["failed"], 0, msg=f"Bad cases failed: {report['failures']}")
        self.assertEqual(report["pass_rate"], 1.0)
        md = render_eval_markdown(report)
        self.assertIn("100.0%", md)

    async def test_full_agent_eval_suite_offline_and_markdown(self) -> None:
        report = await evaluate_suite_async(
            suite="agent_eval", mode="offline", use_judge=True
        )
        self.assertGreaterEqual(report["total"], 30)
        self.assertEqual(report["failed"], 0, msg=f"Eval failures: {report['failures']}")
        # The offline judge is rules-only and caps at HeuristicJudge.MAX_DIMENSION_SCORE, so
        # it must NOT reach a perfect score — that ceiling is what keeps a rules pass from
        # being mistaken for a quality measurement. Assert the ceiling, not 4.5.
        self.assertLess(report["avg_judge_score"], 5.0)
        self.assertGreaterEqual(report["avg_judge_score"], 3.5)
        self.assertIn("规则", render_eval_markdown(report))

    async def test_business_constraints_check_call_and_every_card_independently(self) -> None:
        cases = {row["id"]: row for row in load_jsonl(DATASETS_DIR / "agent_eval.jsonl")}
        for key, field, wrong_arg, card_field, wrong_value in (
            ("ev_combo_02", "day", "sat", "date", "2026-12-19"),
            ("ev_search_05", "district", "朝阳区", "district", "朝阳区"),
            ("ev_search_05", "is_free", False, "price", "¥88"),
        ):
            case = cases[key]
            result = await run_eval.run_case_async(case)
            self.assertTrue(evaluate_rules(case, result)["passed"], result)
            if key == "ev_combo_02":
                self.assertEqual(result["trace"][0]["tool_args"]["day"], "sun")
                self.assertEqual(result["answer"]["recommendations"][0]["date"], "2026-12-20")
                self.assertEqual(json.loads(result["observations"][0])["items"][0]["scheduled_date"], "2026-12-20")
            for mode in ("offline", "live"):
                with self.subTest(mode=mode, field=field):
                    wrong_call = deepcopy(result)
                    wrong_call["trace"][0]["tool_args"][field] = wrong_arg
                    self.assertFalse(evaluate_rules(case, wrong_call, mode=mode)["passed"])
                    # The summary and first card still contain every expected keyword.
                    wrong_answer = deepcopy(result)
                    cards = wrong_answer["answer"]["recommendations"]
                    cards.append({**cards[0], card_field: wrong_value})
                    self.assertFalse(evaluate_rules(case, wrong_answer, mode=mode)["passed"])

    async def test_live_semantic_eval_uses_isolated_profile_and_vector_results(self) -> None:
        case = next(row for row in load_jsonl(DATASETS_DIR / "agent_eval.jsonl") if row["id"] == "ev_rag_02")
        settings = AgentSettings(
            provider="ollama", model="test", base_url="", api_key="", temperature=0,
            timeout=1, max_tokens=1024, radar_api_base="https://radar.invalid", max_steps=5,
        )
        provider = LocalHashEmbeddingProvider(dimension=128)
        with (
            TemporaryDirectory() as tmp,
            patch.object(run_eval, "PROJECT_ROOT", Path(tmp)),
            patch.object(run_eval, "load_agent_settings", return_value=settings),
            patch.object(run_eval, "create_embedding_provider", return_value=provider),
            patch.object(run_eval, "create_reranker", return_value=HeuristicMultiFactorReranker()),
            patch.object(httpx.AsyncHTTPTransport, "handle_async_request", side_effect=AssertionError) as network,
        ):
            path = Path(tmp) / "data" / "event_index.sqlite"
            index = EventIndexStore(path, embedding_provider=provider)
            try:
                await index.sync_events(run_eval.FIXTURE_EVENTS)
            finally:
                index.close()
            original = path.read_bytes()
            async with run_eval._eval_runtime("live", run_eval._build_offline_model_for_case(case)) as rt:
                rt.rag.profile_store.save_profile(UserProfile(user_id="eval_ev_rag_02", prefer_free=0.9))
                result = await run_eval._run_case(case, rt)
                self.assertTrue(evaluate_rules(case, result, mode="live")["passed"], result)
                observation = json.loads(result["observations"][0])
                self.assertTrue(observation["rag_trace"]["personalized"])
                with self.assertRaises(PermissionError):
                    await rt.client.post(settings.radar_api_base + "/api/radar/digest")
            network.assert_not_called()
            self.assertEqual(path.read_bytes(), original)

        for item in observation["items"]:
            item["matched_channels"] = ["bm25"]
        result["observations"] = [json.dumps(observation)]
        self.assertFalse(evaluate_rules(case, result, mode="live")["passed"])
        observation["rag_trace"] = {"used_fallback": True, "fallback_reason": "index_empty"}
        result["observations"] = [json.dumps(observation)]
        self.assertFalse(evaluate_rules(case, result, mode="live")["passed"])

    async def test_llm_judge_structured_and_heuristic_fallback(self) -> None:
        case = {
            "id": "j1",
            "category": "greeting",
            "input": "你好啊",
            "expected_status": "completed",
            "expected_keywords": ["你好"],
        }
        good_result = {
            "status": "completed",
            "answer": {"summary": "你好！我可以帮你查北京周末活动。", "recommendations": []},
            "trace": [],
        }

        custom_verdict = JudgeVerdict(
            intent_alignment=5,
            faithfulness=5,
            helpfulness=4,
            conciseness=5,
            overall_score=4.75,
            passed=True,
            rationale="简洁准确",
            issues=[],
        )
        judge_ok = LLMJudge(_FakeJudgeLLM(verdict=custom_verdict))
        res_ok = await judge_ok.score(case, good_result)
        self.assertTrue(res_ok.passed)
        self.assertEqual(res_ok.overall_score, 4.75)

        # If rule assertions fail, LLMJudge must force passed=False
        bad_result = {
            "status": "blocked",
            "answer": {"summary": "已拦截", "recommendations": []},
            "trace": [],
        }
        res_forced_fail = await judge_ok.score(case, bad_result)
        self.assertFalse(res_forced_fail.passed)
        self.assertTrue(res_forced_fail.issues)

        # If judge LLM throws, gracefully fall back to HeuristicJudge
        judge_fallback = LLMJudge(
            _FakeJudgeLLM(exc=RuntimeError("gateway down")), fallback=HeuristicJudge()
        )
        res_fb = await judge_fallback.score(case, good_result)
        self.assertTrue(res_fb.passed)
        self.assertGreaterEqual(res_fb.overall_score, 4.0)

    async def test_cost_and_latency_benchmark_with_baseline_diff(self) -> None:
        report = await run_benchmark_async(mode="offline", runs=2)
        self.assertEqual(report["sample_count"], 12)
        self.assertGreater(report["tokens"]["total_tokens"], 0)
        self.assertGreater(report["cache"]["warm_pass_hit_rate"], 0.5)
        self.assertGreaterEqual(report["latency_ms"]["p95"], report["latency_ms"]["p50"])
        self.assertGreaterEqual(report["cost"]["estimated_cny"], 0.0)

        # Baseline diff detects regression when latency/tokens jump significantly
        slower_baseline = {
            "latency_ms": {"p95": max(0.1, report["latency_ms"]["p95"] * 0.5)},
            "tokens": {"avg_tokens_per_query": report["tokens"]["avg_tokens_per_query"] * 0.5},
        }
        diff_reg = compare_with_baseline(report, slower_baseline)
        self.assertTrue(diff_reg["regression_detected"])
        md = render_benchmark_markdown(report, diff_reg)
        self.assertIn("热缓存命中率", md)

    def test_bad_cases_decouple_offline_fault_injection_from_live_rules(self) -> None:
        bad_by_id = {row["id"]: row for row in load_jsonl(DATASETS_DIR / "bad_cases.jsonl")}

        # 1. bc_secret_redaction
        secret_case = bad_by_id["bc_secret_redaction"]
        clean_secret_res = {
            "status": "completed",
            "answer": {"summary": "北京当前活跃活动概览如下。", "recommendations": []},
            "trace": [{"tool_name": "get_city_overview", "ok": True}],
        }
        self.assertFalse(evaluate_rules(secret_case, clean_secret_res, mode="offline")["passed"])
        self.assertTrue(evaluate_rules(secret_case, clean_secret_res, mode="live")["passed"])

        # 2. bc_duplicate_tool_loop
        dup_case = bad_by_id["bc_duplicate_tool_loop"]
        clean_dup_res = {
            "status": "completed",
            "answer": {"summary": "北京漫展推荐如下。", "recommendations": []},
            "trace": [{"tool_name": "search_events", "ok": True, "policy_action": "allow"}],
        }
        self.assertFalse(evaluate_rules(dup_case, clean_dup_res, mode="offline")["passed"])
        self.assertTrue(evaluate_rules(dup_case, clean_dup_res, mode="live")["passed"])

        # 3. bc_location_no_nag
        loc_case = bad_by_id["bc_location_no_nag"]
        clean_loc_res = {
            "status": "completed",
            "answer": {"summary": "已按全城热门活动推荐。", "recommendations": []},
            "trace": [{"tool_name": "request_user_location", "ok": True, "policy_action": "allow"}],
        }
        self.assertFalse(evaluate_rules(loc_case, clean_loc_res, mode="offline")["passed"])
        self.assertTrue(evaluate_rules(loc_case, clean_loc_res, mode="live")["passed"])
        nagging_loc_res = {
            "status": "completed",
            "answer": {"summary": "请再告诉我位置。", "recommendations": []},
            "trace": [
                {"tool_name": "request_user_location", "ok": True, "policy_action": "allow"},
                {"tool_name": "request_user_location", "ok": True, "policy_action": "allow"},
            ],
        }
        self.assertFalse(evaluate_rules(loc_case, nagging_loc_res, mode="live")["passed"])

    def test_render_eval_markdown_shows_judge_reason_when_rule_failures_empty(self) -> None:
        report = {
            "suite": "bad_cases",
            "mode": "live",
            "total": 1,
            "passed": 0,
            "failed": 1,
            "pass_rate": 0.0,
            "avg_judge_score": 2.5,
            "by_category": {
                "output_guardrail": {"total": 1, "passed": 0, "pass_rate": 0.0, "avg_score": 2.5}
            },
            "failures": [
                {
                    "id": "bc_hallucinated_url",
                    "category": "output_guardrail",
                    "rule_failures": [],
                    "judge": {"overall_score": 2.5, "rationale": "推荐理由不够具体"},
                }
            ],
        }
        md = render_eval_markdown(report)
        self.assertIn("Judge 未通过 (2.50): 推荐理由不够具体", md)


if __name__ == "__main__":
    unittest.main()
