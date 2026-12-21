"""Official RAGAS library integration: sample assembly, per-metric isolation, reporting."""

from __future__ import annotations

import unittest
from pathlib import Path
from typing import Any

from agent_service.eval import ragas_official as ro


def _settings(**overrides: Any) -> Any:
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


class _StubMetric:
    """Records the keyword arguments of every call and returns a fixed score.

    Mirrors the real interface: ``await ascore(**kwargs) -> object with .value``.
    """

    def __init__(self, value: float = 1.0, error: Exception | None = None) -> None:
        self.value = value
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def ascore(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return type("MetricResult", (), {"value": self.value})()


def _stub_metrics(**overrides: Any) -> dict[str, _StubMetric]:
    out = {name: _StubMetric() for name in ro.METRIC_NAMES}
    out.update(overrides)
    return out


def _dataset(tmp: Path, cases: int = 2) -> Path:
    lines = []
    for i in range(cases):
        lines.append(
            '{"id": "rq_%02d", "query": "周末免费看展", "city": "北京", '
            '"relevance": {"1001": 3, "1002": 1}}' % i
        )
    path = tmp / "retrieval_eval.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class HelperTests(unittest.TestCase):
    def test_answer_text_flattens_summary_and_recommendations(self):
        text = ro._answer_text(
            {
                "summary": "为你推荐：",
                "recommendations": [
                    {"name": "艺术展", "district": "朝阳区", "venue": "UCCA", "price": "免费"},
                    {"name": "", "venue": "只剩场馆"},
                    "not-a-dict",
                ],
            }
        )
        self.assertIn("为你推荐：", text)
        self.assertIn("艺术展，朝阳区，UCCA，免费", text)
        self.assertIn("只剩场馆", text)

    def test_answer_text_for_empty_answer(self):
        self.assertEqual(ro._answer_text({"summary": "", "recommendations": []}), "")

    def test_reference_text_only_includes_relevant_event_ids(self):
        sample = ro.BENCHMARK_EVENTS[0]
        text = ro._reference_text({int(sample["id"])})
        self.assertIn(str(sample["name"]), text)
        self.assertNotIn(str(ro.BENCHMARK_EVENTS[1]["name"]), text)


class EvaluateOfficialTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_metric_is_called_with_the_arguments_it_requires(self):
        import tempfile

        metrics = _stub_metrics()
        with tempfile.TemporaryDirectory() as tmp:
            report = await ro.evaluate_ragas_official_async(
                settings=_settings(), dataset_path=_dataset(Path(tmp), cases=1), metrics=metrics
            )
        self.assertEqual(report["total"], 1)

        cp = metrics["context_precision"].calls[0]
        self.assertEqual(set(cp), {"user_input", "response", "retrieved_contexts"})
        self.assertTrue(cp["retrieved_contexts"], "retrieved contexts must not be empty")

        cr = metrics["context_recall"].calls[0]
        self.assertEqual(set(cr), {"user_input", "retrieved_contexts", "reference"})
        self.assertTrue(cr["reference"], "context_recall needs a reference built from relevant ids")

        self.assertEqual(set(metrics["faithfulness"].calls[0]), set(cp))

        # answer_relevancy must not depend on retrieved contexts
        self.assertEqual(set(metrics["answer_relevancy"].calls[0]), {"user_input", "response"})

    async def test_one_failing_metric_does_not_sink_the_run(self):
        import tempfile

        metrics = _stub_metrics(faithfulness=_StubMetric(error=RuntimeError("model timeout")))
        with tempfile.TemporaryDirectory() as tmp:
            report = await ro.evaluate_ragas_official_async(
                settings=_settings(), dataset_path=_dataset(Path(tmp), cases=2), metrics=metrics
            )
        self.assertIsNone(report["averages"]["faithfulness"])
        self.assertIn("model timeout", report["errors"]["faithfulness"])
        self.assertEqual(report["averages"]["context_precision"], 1.0)
        # the composite is the mean of the metrics that produced a number, not diluted by the failure
        self.assertAlmostEqual(report["ragas_score"], 1.0)
        self.assertEqual(report["total"], 2)

    async def test_averages_are_means_over_all_cases(self):
        import tempfile

        metrics = _stub_metrics(
            context_precision=_StubMetric(0.5),
            context_recall=_StubMetric(1.0),
        )
        with tempfile.TemporaryDirectory() as tmp:
            report = await ro.evaluate_ragas_official_async(
                settings=_settings(), dataset_path=_dataset(Path(tmp), cases=4), metrics=metrics
            )
        self.assertAlmostEqual(report["averages"]["context_precision"], 0.5)
        self.assertAlmostEqual(report["averages"]["context_recall"], 1.0)
        self.assertEqual(len(report["cases"]), 4)
        self.assertEqual(report["cases"][0]["id"], "rq_00")
        self.assertEqual(
            set(report["cases"][0]) - {"id", "query", "city", "retrieved_ids"},
            set(ro.METRIC_NAMES),
        )

    async def test_max_cases_limits_the_run(self):
        import tempfile

        metrics = _stub_metrics()
        with tempfile.TemporaryDirectory() as tmp:
            report = await ro.evaluate_ragas_official_async(
                settings=_settings(),
                dataset_path=_dataset(Path(tmp), cases=5),
                metrics=metrics,
                max_cases=2,
            )
        self.assertEqual(report["total"], 2)
        self.assertEqual(len(metrics["faithfulness"].calls), 2)

    async def test_metric_without_embedding_model_is_reported_as_skipped(self):
        import tempfile

        # no embedding model configured -> answer_relevancy is never built
        metrics = _stub_metrics()
        del metrics["answer_relevancy"]
        with tempfile.TemporaryDirectory() as tmp:
            report = await ro.evaluate_ragas_official_async(
                settings=_settings(), dataset_path=_dataset(Path(tmp), cases=1), metrics=metrics
            )
        self.assertIsNone(report["averages"]["answer_relevancy"])
        self.assertIn("no embedding model", report["errors"]["answer_relevancy"])
        self.assertIsNone(report["cases"][0]["answer_relevancy"])
        # the other three still score, and the composite ignores the skipped one
        self.assertAlmostEqual(report["ragas_score"], 1.0)

    async def test_hung_metric_times_out_without_hanging_other_metrics(self):
        import asyncio
        import tempfile

        class _HungMetric:
            async def ascore(self, **kwargs: Any) -> Any:
                await asyncio.sleep(2.0)
                return type("MetricResult", (), {"value": 1.0})()

        metrics = _stub_metrics(context_precision=_HungMetric())
        with tempfile.TemporaryDirectory() as tmp:
            report = await ro.evaluate_ragas_official_async(
                settings=_settings(),
                dataset_path=_dataset(Path(tmp), cases=1),
                metrics=metrics,
                per_metric_timeout_s=0.05,
            )
        self.assertIsNone(report["averages"]["context_precision"])
        self.assertIn("TimeoutError", report["errors"]["context_precision"])
        self.assertEqual(report["averages"]["context_recall"], 1.0)
        self.assertEqual(report["averages"]["faithfulness"], 1.0)
        self.assertEqual(report["averages"]["answer_relevancy"], 1.0)


class ReportRenderingTests(unittest.TestCase):
    def test_markdown_marks_skipped_metrics_with_a_dash(self):
        report = {
            "ragas_version": "0.4.4",
            "model": "m",
            "total": 3,
            "ragas_score": 0.75,
            "averages": {
                "context_precision": 0.5,
                "context_recall": 1.0,
                "faithfulness": None,
                "answer_relevancy": 0.75,
            },
            "errors": {"faithfulness": "RuntimeError: boom"},
        }
        md = ro.render_ragas_official_markdown(report)
        self.assertIn("0.7500", md)
        self.assertIn("| faithfulness | — |", md)
        self.assertIn("RuntimeError: boom", md)

    def test_markdown_handles_no_scored_metric(self):
        report = {
            "ragas_version": "0.4.4",
            "model": "m",
            "total": 0,
            "ragas_score": None,
            "averages": {name: None for name in ro.METRIC_NAMES},
            "errors": {},
        }
        md = ro.render_ragas_official_markdown(report)
        self.assertIn("RAGAS 均分：—", md)


class BuildMetricsTests(unittest.IsolatedAsyncioTestCase):
    def test_builds_three_metrics_when_no_embedding_model_is_configured(self):
        emb = _embedding_settings(model="")
        metrics = ro.build_ragas_metrics(_settings(), client=object(), embedding_settings=emb)
        self.assertEqual(
            set(metrics), {"context_precision", "context_recall", "faithfulness"}
        )
        for name, metric in metrics.items():
            self.assertTrue(hasattr(metric, "ascore"), name)

    def test_builds_all_four_when_an_embedding_model_is_configured(self):
        emb = _embedding_settings(model="text-embedding-3-small")
        metrics = ro.build_ragas_metrics(
            _settings(), client=object(), embedding_settings=emb, embedding_client=object()
        )
        self.assertEqual(set(metrics), set(ro.METRIC_NAMES))
        self.assertTrue(hasattr(metrics["answer_relevancy"], "ascore"))

    def test_configures_max_tokens_on_instructor_llm(self):
        emb = _embedding_settings(model="")
        default_metrics = ro.build_ragas_metrics(_settings(), client=object(), embedding_settings=emb)
        self.assertEqual(default_metrics["faithfulness"].llm.model_args["max_tokens"], 4096)
        custom_metrics = ro.build_ragas_metrics(
            _settings(), client=object(), embedding_settings=emb, max_tokens=2048
        )
        self.assertEqual(custom_metrics["faithfulness"].llm.model_args["max_tokens"], 2048)

    async def test_real_metrics_accept_our_arguments_and_reach_the_model_call(self):
        """End-to-end against the real library, with an endpoint that does not exist.

        This is the deepest check possible without calling a model: every metric
        must get past argument validation and client construction and fail on the
        network. A ``TypeError`` / ``ValueError`` here would mean our call shape
        or client wrapper drifted from what ragas expects.
        """
        import asyncio

        emb = _embedding_settings(model="text-embedding-3-small")
        metrics = ro.build_ragas_metrics(_settings(), embedding_settings=emb)
        calls = {
            "context_precision": dict(
                user_input="周末免费看展",
                retrieved_contexts=["A / UCCA / 免费"],
                response="推荐 A",
            ),
            "context_recall": dict(
                user_input="周末免费看展", retrieved_contexts=["A / UCCA / 免费"], reference="A"
            ),
            "faithfulness": dict(
                user_input="周末免费看展",
                retrieved_contexts=["A / UCCA / 免费"],
                response="推荐 A",
            ),
            "answer_relevancy": dict(user_input="周末免费看展", response="推荐 A"),
        }
        for name, kwargs in calls.items():
            with self.subTest(metric=name):
                try:
                    await asyncio.wait_for(metrics[name].ascore(**kwargs), timeout=30)
                except asyncio.TimeoutError:
                    self.fail(f"{name}: did not reach the model call within 30s")
                except (TypeError, ValueError) as exc:
                    self.fail(f"{name}: rejected our call shape: {exc!r}")
                except Exception:
                    # A connection / gateway error is the expected outcome here.
                    pass


def _embedding_settings(model: str):
    from agent_service.config import EmbeddingSettings

    return EmbeddingSettings(
        base_url="http://127.0.0.1:9/v1", model=model, api_key="k"
    )


if __name__ == "__main__":
    unittest.main()
