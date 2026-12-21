"""Scheduled LLM-as-a-Judge evaluation: alert rule, store, schedule timing, wiring."""

from __future__ import annotations

import unittest
from datetime import datetime
from typing import Any
from unittest.mock import patch

from agent_service.eval.scheduled import (
    EvalRunStore,
    decide_alert,
    run_scheduled_eval,
    seconds_until,
)


def _settings(**overrides: Any) -> Any:
    """AgentSettings without touching disk; only the fields the scheduler reads."""
    from agent_service.config import AgentSettings

    base = dict(
        provider="custom",
        model="m",
        base_url="http://127.0.0.1:9/v1",
        api_key="k",
        temperature=0.0,
        timeout=5.0,
        max_tokens=512,
        radar_api_base="http://127.0.0.1:8000",
        max_steps=1,
    )
    base.update(overrides)
    return AgentSettings(**base)


class AlertRuleTests(unittest.TestCase):
    def test_first_run_never_alerts(self):
        self.assertFalse(
            decide_alert(1.0, None, drop_threshold=0.3, cooldown_hours=24)
        )

    def test_alerts_when_score_drops_past_threshold(self):
        prev = {"avg_judge_score": 4.0, "alert": False, "created_at": 1_000.0}
        self.assertTrue(decide_alert(3.5, prev, drop_threshold=0.3, cooldown_hours=24))
        self.assertFalse(decide_alert(3.8, prev, drop_threshold=0.3, cooldown_hours=24))

    def test_exactly_at_threshold_does_not_alert(self):
        prev = {"avg_judge_score": 4.0, "alert": False, "created_at": 1_000.0}
        # 4.0 -> 3.7 is a drop of exactly 0.3: needs to be strictly larger
        self.assertFalse(decide_alert(3.7, prev, drop_threshold=0.3, cooldown_hours=24))

    def test_improving_or_equal_score_does_not_alert(self):
        prev = {"avg_judge_score": 3.0, "alert": False, "created_at": 1_000.0}
        self.assertFalse(decide_alert(3.0, prev, drop_threshold=0.3, cooldown_hours=24))
        self.assertFalse(decide_alert(4.5, prev, drop_threshold=0.3, cooldown_hours=24))

    def test_persistent_regression_realerts_only_after_cooldown(self):
        prev = {"avg_judge_score": 4.0, "alert": True, "created_at": 1_000.0}
        one_hour = 1_000.0 + 3600
        twenty_five_hours = 1_000.0 + 25 * 3600
        self.assertFalse(decide_alert(3.0, prev, drop_threshold=0.3, cooldown_hours=24, now=one_hour))
        self.assertTrue(
            decide_alert(3.0, prev, drop_threshold=0.3, cooldown_hours=24, now=twenty_five_hours)
        )


class EvalRunStoreTests(unittest.TestCase):
    def _summary(self, run_id: str, score: float, alert: bool = False) -> dict[str, Any]:
        return {
            "run_id": run_id,
            "total": 10,
            "passed": 9,
            "pass_rate": 0.9,
            "avg_judge_score": score,
            "alert": alert,
            "by_category": {"general": {"total": 10}},
            "failures": [],
        }

    def test_save_and_list_newest_first(self):
        store = EvalRunStore(":memory:")
        try:
            store.save_run(self._summary("eval-1", 4.0), created_at=100.0)
            store.save_run(self._summary("eval-2", 4.5), created_at=200.0)
            runs = store.list_runs()
            self.assertEqual([r["run_id"] for r in runs], ["eval-2", "eval-1"])
            self.assertEqual(store.latest()["run_id"], "eval-2")
            self.assertAlmostEqual(runs[0]["avg_judge_score"], 4.5)
        finally:
            store.close()

    def test_alert_flag_round_trips_and_payload_is_kept(self):
        store = EvalRunStore(":memory:")
        try:
            store.save_run(self._summary("eval-1", 4.0, alert=True), created_at=100.0)
            item = store.latest()
            self.assertTrue(item["alert"])
            self.assertEqual(item["summary"]["by_category"], {"general": {"total": 10}})
            self.assertEqual(item["passed"], 9)
        finally:
            store.close()

    def test_same_run_id_updates_instead_of_duplicating(self):
        store = EvalRunStore(":memory:")
        try:
            store.save_run(self._summary("eval-1", 4.0), created_at=100.0)
            store.save_run(self._summary("eval-1", 3.0), created_at=100.0)
            self.assertEqual(len(store.list_runs()), 1)
            self.assertAlmostEqual(store.latest()["avg_judge_score"], 3.0)
        finally:
            store.close()


class ScheduleTimingTests(unittest.TestCase):
    def test_next_occurrence_is_today_when_still_ahead(self):
        now = datetime(2026, 12, 21, 10, 0, 0)
        self.assertAlmostEqual(seconds_until("11:30", now), 1.5 * 3600, places=3)

    def test_rolls_over_to_tomorrow_when_time_has_passed(self):
        now = datetime(2026, 12, 21, 10, 0, 0)
        self.assertAlmostEqual(seconds_until("09:00", now), 23 * 3600, places=3)

    def test_never_returns_zero_wait(self):
        now = datetime(2026, 12, 21, 10, 0, 0)
        self.assertGreaterEqual(seconds_until("10:00", now), 1.0)


class ScheduleConfigTests(unittest.TestCase):
    """The four eval settings live in [llm] next to the other agent runtime knobs."""

    def _load(self, ini_text: str) -> Any:
        import os
        import tempfile
        from pathlib import Path

        from agent_service.config import load_agent_settings

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config.ini").write_text(ini_text, encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True):
                return load_agent_settings(project_root=root)

    def test_disabled_by_default(self):
        settings = self._load("[llm]\nprovider = custom\n")
        self.assertFalse(settings.eval_schedule_enabled)
        self.assertEqual(settings.eval_schedule_time, "03:30")
        self.assertAlmostEqual(settings.eval_alert_drop, 0.3)
        self.assertEqual(settings.eval_alert_cooldown_hours, 24)

    def test_reads_values_from_ini_and_normalises_time(self):
        settings = self._load(
            "[llm]\nprovider = custom\n"
            "eval_schedule_enabled = on\n"
            "eval_schedule_time = 4:05\n"
            "eval_alert_drop = 0.5\n"
            "eval_alert_cooldown_hours = 12\n"
        )
        self.assertTrue(settings.eval_schedule_enabled)
        self.assertEqual(settings.eval_schedule_time, "04:05")
        self.assertAlmostEqual(settings.eval_alert_drop, 0.5)
        self.assertEqual(settings.eval_alert_cooldown_hours, 12)

    def test_bad_values_fall_back_to_defaults_instead_of_breaking_startup(self):
        settings = self._load(
            "[llm]\nprovider = custom\n"
            "eval_schedule_enabled = maybe\n"
            "eval_schedule_time = 25:99\n"
            "eval_alert_drop = abc\n"
            "eval_alert_cooldown_hours = 0\n"
        )
        self.assertFalse(settings.eval_schedule_enabled)
        self.assertEqual(settings.eval_schedule_time, "03:30")
        self.assertAlmostEqual(settings.eval_alert_drop, 0.3)
        self.assertEqual(settings.eval_alert_cooldown_hours, 1)

    def test_drop_is_clamped_to_the_judge_scale(self):
        settings = self._load("[llm]\nprovider = custom\neval_alert_drop = 99\n")
        self.assertAlmostEqual(settings.eval_alert_drop, 5.0)

    def test_safe_summary_exposes_schedule_without_secrets(self):
        settings = self._load("[llm]\nprovider = custom\neval_schedule_enabled = true\n")
        summary = settings.safe_summary()
        self.assertTrue(summary["eval_schedule_enabled"])
        self.assertEqual(summary["eval_schedule_time"], "03:30")


class RunScheduledEvalTests(unittest.IsolatedAsyncioTestCase):
    async def test_stores_summary_and_marks_alert_on_drop(self):
        store = EvalRunStore(":memory:")
        settings = _settings()
        previous = {
            "run_id": "eval-prev",
            "total": 2,
            "passed": 2,
            "failed": 0,
            "pass_rate": 1.0,
            "avg_judge_score": 4.5,
            "by_category": {},
            "failures": [],
        }
        store.save_run(previous, created_at=100.0)
        report = {
            "suite": "all",
            "mode": "live",
            "total": 2,
            "passed": 1,
            "failed": 1,
            "pass_rate": 0.5,
            "avg_judge_score": 3.5,
            "by_category": {"general": {"total": 2, "passed": 1, "pass_rate": 0.5, "avg_score": 3.5}},
            "failures": [
                {
                    "id": "case-1",
                    "suite": "agent_eval",
                    "category": "general",
                    "rule_failures": ["missing keyword"],
                    "judge": {"overall_score": 2.0, "passed": False},
                }
            ],
            "results": [],
        }

        class _FakeModel:
            pass

        async def _fake_suite(**kwargs: Any) -> dict[str, Any]:
            # The scheduler must ask for the live suite and hand over the judge model.
            self.assertEqual(kwargs["mode"], "live")
            self.assertTrue(kwargs["use_judge"])
            self.assertIs(kwargs["judge_llm"], fake_judge)
            self.assertIs(kwargs["live_llm"], fake_live)
            return report

        fake_judge = _FakeModel()
        fake_live = _FakeModel()
        with patch("agent_service.eval.scheduled.evaluate_suite_async", _fake_suite):
            summary = await run_scheduled_eval(
                settings=settings,
                store=store,
                live_llm=fake_live,
                judge_llm=fake_judge,
                run_ragas=False,
                now=1_000_000.0,
            )

        self.assertTrue(summary["alert"])
        self.assertAlmostEqual(summary["previous_avg_judge_score"], 4.5)
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["failures"][0]["id"], "case-1")
        self.assertNotIn("ragas", summary)
        stored = store.latest()
        self.assertTrue(stored["alert"])
        self.assertAlmostEqual(stored["avg_judge_score"], 3.5)
        self.assertNotIn("results", stored["summary"], "per-case raw results are not persisted")

    async def test_builds_judge_model_from_settings_when_none_given(self):
        store = EvalRunStore(":memory:")
        created: list[Any] = []

        class _FakeModel:
            pass

        def _fake_create(settings: Any) -> Any:
            model = _FakeModel()
            created.append(model)
            return model

        async def _fake_suite(**kwargs: Any) -> dict[str, Any]:
            self.assertIs(kwargs["judge_llm"], created[0])
            return {
                "suite": "all",
                "mode": "live",
                "total": 1,
                "passed": 1,
                "failed": 0,
                "pass_rate": 1.0,
                "avg_judge_score": 4.0,
                "by_category": {},
                "failures": [],
                "results": [],
            }

        with (
            patch("agent_service.eval.scheduled.create_chat_model", _fake_create),
            patch("agent_service.eval.scheduled.evaluate_suite_async", _fake_suite),
        ):
            summary = await run_scheduled_eval(
                settings=_settings(),
                store=store,
                live_llm=_FakeModel(),
                run_ragas=False,
                now=1.0,
            )
        self.assertFalse(summary["alert"])
        self.assertEqual(len(created), 1)
        store.close()


_RAGAS_REPORT = {
    "engine": "ragas_official",
    "ragas_version": "0.4.4",
    "model": "m",
    "dataset": "retrieval_eval.jsonl",
    "total": 20,
    "averages": {
        "context_precision": 0.9,
        "context_recall": 0.8,
        "faithfulness": 0.85,
        "answer_relevancy": None,
    },
    "ragas_score": 0.85,
    "errors": {"answer_relevancy": "metric not built (no embedding model configured)"},
    "elapsed_ms": 1,
    "cases": [{"id": "rq_01", "query": "q"}],
}


async def _healthy_suite(**kwargs: Any) -> dict[str, Any]:
    return {
        "suite": "all",
        "mode": "live",
        "total": 1,
        "passed": 1,
        "failed": 0,
        "pass_rate": 1.0,
        "avg_judge_score": 4.0,
        "by_category": {},
        "failures": [],
        "results": [],
    }


class ScheduledEvalRagasTests(unittest.IsolatedAsyncioTestCase):
    """The official RAGAS pass is stored alongside the judge score, and never breaks it."""

    async def test_ragas_scores_are_stored_without_per_case_detail(self):
        store = EvalRunStore(":memory:")
        seen: list[Any] = []

        async def _fake_ragas(**kwargs: Any) -> dict[str, Any]:
            seen.append(kwargs)
            return dict(_RAGAS_REPORT)

        with patch("agent_service.eval.scheduled.evaluate_suite_async", _healthy_suite):
            summary = await run_scheduled_eval(
                settings=_settings(),
                store=store,
                live_llm=object(),
                judge_llm=object(),
                ragas_runner=_fake_ragas,
                now=1_000.0,
            )
        self.assertEqual(len(seen), 1)
        self.assertEqual(summary["ragas"]["ragas_score"], 0.85)
        self.assertEqual(summary["ragas"]["averages"]["faithfulness"], 0.85)
        self.assertIn("answer_relevancy", summary["ragas"]["errors"])
        self.assertNotIn("cases", summary["ragas"], "per-case RAGAS detail is not persisted")
        self.assertEqual(store.latest()["summary"]["ragas"]["ragas_score"], 0.85)

    async def test_ragas_failure_keeps_the_judge_run(self):
        store = EvalRunStore(":memory:")

        async def _boom(**kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("embedding endpoint down")

        with (
            patch("agent_service.eval.scheduled.evaluate_suite_async", _healthy_suite),
            patch("agent_service.eval.scheduled.logger") as fake_logger,
        ):
            summary = await run_scheduled_eval(
                settings=_settings(),
                store=store,
                live_llm=object(),
                judge_llm=object(),
                ragas_runner=_boom,
                now=1_000.0,
            )
        self.assertNotIn("ragas", summary)
        self.assertEqual(summary["passed"], 1)
        self.assertAlmostEqual(summary["avg_judge_score"], 4.0)
        self.assertIsNotNone(store.latest(), "judge result is still stored")
        fake_logger.exception.assert_called_once()

    async def test_ragas_can_be_skipped(self):
        store = EvalRunStore(":memory:")
        calls: list[Any] = []

        async def _should_not_run(**kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs)
            return dict(_RAGAS_REPORT)

        with patch("agent_service.eval.scheduled.evaluate_suite_async", _healthy_suite):
            summary = await run_scheduled_eval(
                settings=_settings(),
                store=store,
                live_llm=object(),
                judge_llm=object(),
                run_ragas=False,
                ragas_runner=_should_not_run,
                now=1_000.0,
            )
        self.assertEqual(calls, [])
        self.assertNotIn("ragas", summary)


if __name__ == "__main__":
    unittest.main()
