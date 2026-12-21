"""RAGAS with the official ``ragas`` package.

``offline_proxy_metrics.py`` keeps a dependency-free, offline stand-in for the four
RAGAS metrics for the CI gate. Those are proxies, not RAGAS; this module is the real thing. This module runs the same benchmark through the
real library so the numbers can be compared with published RAGAS results. Every
metric here calls the model, so it only runs on demand (CLI) or from the
scheduled evaluation — never in the offline gate.

Required keyword arguments per metric (ragas 0.4 ``metrics.collections``; each
``ascore`` call returns a ``MetricResult`` whose ``.value`` is the 0..1 score):

- ContextPrecisionWithoutReference: user_input, retrieved_contexts, response
- ContextRecall:                 user_input, retrieved_contexts, reference
- Faithfulness:                  user_input, retrieved_contexts, response
- AnswerRelevancy:               user_input, response  (+ embeddings)

The library accepts only its own ``InstructorLLM`` / ``OpenAIEmbeddings`` wrappers,
so both are built here from the project's model and embedding settings.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any, Optional

from ..config import AgentSettings, load_agent_settings, load_embedding_settings
from ..retrieval import (
    AgenticRAGPipeline,
    EventGraphStore,
    EventIndexStore,
    HeuristicMultiFactorReranker,
    HybridRetriever,
    LocalHashEmbeddingProvider,
)
from .offline_proxy_metrics import BENCHMARK_EVENTS, DATASETS_DIR, _synthesize_grounded_answer, load_jsonl

METRIC_NAMES = ("context_precision", "context_recall", "faithfulness", "answer_relevancy")
DEFAULT_MAX_TOKENS = 4096
DEFAULT_METRIC_TIMEOUT_S = 120.0


def _ragas_imports() -> tuple[dict[str, Any], Any]:
    """Import ragas lazily: it is an optional dependency of the offline gate."""
    try:
        from ragas.llms import InstructorLLM
        from ragas.metrics.collections import (
            AnswerRelevancy,
            ContextPrecisionWithoutReference,
            ContextRecall,
            Faithfulness,
        )
    except ImportError as exc:  # pragma: no cover - depends on the install
        raise ImportError(
            "官方 ragas 库未安装：pip install -r agent_service/requirements.txt"
        ) from exc
    return {
        "context_precision": ContextPrecisionWithoutReference,
        "context_recall": ContextRecall,
        "faithfulness": Faithfulness,
        "answer_relevancy": AnswerRelevancy,
    }, InstructorLLM


def ragas_version() -> str:
    try:
        import ragas

        return str(getattr(ragas, "__version__", "unknown"))
    except Exception:
        return "not installed"


def _context_text(item: dict[str, Any]) -> str:
    parts = [
        str(item.get("name") or ""),
        str(item.get("venue") or ""),
        str(item.get("start_date") or ""),
        str(item.get("ai_comment") or item.get("note") or ""),
    ]
    return " / ".join(p for p in parts if p)


def _answer_text(answer: dict[str, Any]) -> str:
    """Flatten the structured answer into prose: the RAGAS prompts read plain text."""
    lines = [str(answer.get("summary") or "").strip()]
    for rec in answer.get("recommendations") or []:
        if not isinstance(rec, dict):
            continue
        detail = "，".join(
            str(rec.get(k)).strip()
            for k in ("name", "district", "venue", "price")
            if str(rec.get(k) or "").strip()
        )
        if detail:
            lines.append(detail)
    return "\n".join(line for line in lines if line)


def _reference_text(event_ids: set[int]) -> str:
    """Ground truth for ContextRecall: the benchmark events judged relevant for the query."""
    lines = []
    for ev in BENCHMARK_EVENTS:
        try:
            if int(ev.get("id", -1)) in event_ids:
                lines.append(_context_text(ev))
        except (TypeError, ValueError):
            continue
    return "\n".join(lines)


def build_ragas_metrics(
    settings: AgentSettings,
    *,
    client: Any = None,
    embedding_settings: Any = None,
    embedding_client: Any = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> dict[str, Any]:
    """Build the official metric objects bound to the project's model endpoints.

    ``answer_relevancy`` needs a real embedding model: the library only accepts its
    own ``OpenAIEmbeddings`` here, not the project's local hash embeddings. When no
    embedding model is configured that metric is left out and reported as skipped.
    """
    metric_classes, InstructorLLM = _ragas_imports()

    # The official metrics call the model with structured-output arguments, which a bare
    # OpenAI client rejects; they need an instructor-wrapped client.
    if client is None:
        import openai
        import instructor

        client = instructor.from_openai(
            openai.AsyncOpenAI(
                base_url=settings.base_url, api_key=settings.api_key or "not-needed"
            )
        )
    ragas_llm = InstructorLLM(
        model=settings.model, client=client, provider="openai", max_tokens=max_tokens
    )

    metrics: dict[str, Any] = {
        "context_precision": metric_classes["context_precision"](llm=ragas_llm),
        "context_recall": metric_classes["context_recall"](llm=ragas_llm),
        "faithfulness": metric_classes["faithfulness"](llm=ragas_llm),
    }

    if embedding_settings is None:
        embedding_settings = load_embedding_settings()
    if embedding_settings.model:
        from ragas.embeddings import OpenAIEmbeddings

        if embedding_client is None:
            import openai

            embedding_client = openai.AsyncOpenAI(
                base_url=embedding_settings.base_url,
                api_key=embedding_settings.api_key or "not-needed",
            )
        metrics["answer_relevancy"] = metric_classes["answer_relevancy"](
            llm=ragas_llm, embeddings=OpenAIEmbeddings(client=embedding_client, model=embedding_settings.model)
        )
    return metrics


async def evaluate_ragas_official_async(
    *,
    settings: AgentSettings,
    dataset_path: Path | None = None,
    max_cases: int = 0,
    metrics: Any = None,
    per_metric_timeout_s: float = DEFAULT_METRIC_TIMEOUT_S,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> dict[str, Any]:
    """Run the official RAGAS metrics over the retrieval benchmark.

    ``metrics`` is injectable so tests can supply stubs; it maps metric name to an
    object exposing ``async ascore(**kwargs) -> MetricResult`` with a ``.value``.
    """
    if metrics is None:
        metrics = build_ragas_metrics(settings, max_tokens=max_tokens)

    path = dataset_path or (DATASETS_DIR / "retrieval_eval.jsonl")
    queries = load_jsonl(path)
    if max_cases > 0:
        queries = queries[:max_cases]

    emb_provider = LocalHashEmbeddingProvider(dimension=256)
    index_store = EventIndexStore(db_path=":memory:", embedding_provider=emb_provider)
    graph_store = EventGraphStore(index_store=index_store)
    started = time.perf_counter()
    try:
        await index_store.sync_events(BENCHMARK_EVENTS)
        rag = AgenticRAGPipeline(
            HybridRetriever(index_store), HeuristicMultiFactorReranker(), graph_store=graph_store
        )

        cases: list[dict[str, Any]] = []
        sums: dict[str, float] = {name: 0.0 for name in METRIC_NAMES}
        counts: dict[str, int] = {name: 0 for name in METRIC_NAMES}
        errors: dict[str, str] = {}
        for name in METRIC_NAMES:
            if name not in metrics:
                errors[name] = "metric not built (no embedding model configured)"

        async def _score(name: str, **kwargs: Any) -> Optional[float]:
            try:
                coro = metrics[name].ascore(**kwargs)
                if per_metric_timeout_s > 0:
                    result = await asyncio.wait_for(coro, timeout=per_metric_timeout_s)
                else:
                    result = await coro
                return float(getattr(result, "value", result))
            except (asyncio.TimeoutError, TimeoutError):
                errors[name] = f"TimeoutError: exceeded {per_metric_timeout_s:.0f}s"
                return None
            except Exception as exc:  # one bad case must not sink the whole run
                errors[name] = f"{type(exc).__name__}: {exc}"[:200]
                return None

        for row in queries:
            query = str(row["query"])
            city = str(row.get("city") or "北京")
            rel_map = {int(k): int(v) for k, v in (row.get("relevance") or {}).items()}
            high_rel_ids = {eid for eid, g in rel_map.items() if g >= 2} or {
                eid for eid, g in rel_map.items() if g > 0
            }

            found = await rag.search(query, city=city, top_k=6, use_personalization=False)
            context_items = list(found.get("items") or [])
            retrieved_contexts = [_context_text(c) for c in context_items]
            answer = _synthesize_grounded_answer(query, context_items)
            response_text = _answer_text(answer)
            # Each official metric takes its own keyword arguments (ragas 0.4 metrics.collections).
            calls = {
                "context_precision": dict(
                    user_input=query, response=response_text, retrieved_contexts=retrieved_contexts
                ),
                "context_recall": dict(
                    user_input=query,
                    retrieved_contexts=retrieved_contexts,
                    reference=_reference_text(high_rel_ids),
                ),
                "faithfulness": dict(
                    user_input=query, response=response_text, retrieved_contexts=retrieved_contexts
                ),
                "answer_relevancy": dict(user_input=query, response=response_text),
            }

            scores: dict[str, Optional[float]] = {name: None for name in METRIC_NAMES}
            for name, kwargs in calls.items():
                if name not in metrics:
                    continue
                value = await _score(name, **kwargs)
                if value is not None:
                    sums[name] += value
                    counts[name] += 1
                scores[name] = value
            cases.append(
                {
                    "id": str(row.get("id") or ""),
                    "query": query,
                    "city": city,
                    "retrieved_ids": [int(c["id"]) for c in context_items if c.get("id") is not None],
                    **scores,
                }
            )
    finally:
        index_store.close()

    averages = {
        name: (round(sums[name] / counts[name], 4) if counts[name] else None) for name in METRIC_NAMES
    }
    for name in METRIC_NAMES:
        if averages[name] is None and name not in errors:
            errors[name] = "no scored cases"
    scored = [value for value in averages.values() if value is not None]
    return {
        "engine": "ragas_official",
        "ragas_version": ragas_version(),
        "model": settings.model,
        "dataset": str(path),
        "total": len(queries),
        "averages": averages,
        # Mean of the metrics that produced a number, so a skipped metric does not read as 0.
        "ragas_score": round(sum(scored) / len(scored), 4) if scored else None,
        "errors": errors,
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
        "cases": cases,
    }


def evaluate_ragas_official(
    *,
    dataset_path: Path | None = None,
    max_cases: int = 0,
    per_metric_timeout_s: float = DEFAULT_METRIC_TIMEOUT_S,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> dict[str, Any]:
    settings = load_agent_settings()
    if not settings.api_key:
        raise RuntimeError("未配置模型密钥：官方 ragas 指标需要调用大模型")
    return asyncio.run(
        evaluate_ragas_official_async(
            settings=settings,
            dataset_path=dataset_path,
            max_cases=max_cases,
            per_metric_timeout_s=per_metric_timeout_s,
            max_tokens=max_tokens,
        )
    )


def render_ragas_official_markdown(report: dict[str, Any]) -> str:
    ragas_score = report.get("ragas_score")
    score_text = "—" if ragas_score is None else f"{ragas_score:.4f}"
    lines = [
        "# Weekend Radar RAGAS 评测报告（官方 ragas 库）",
        "",
        f"- ragas 版本：{report['ragas_version']} · 模型：{report['model']} · 用例数：{report['total']}",
        f"- RAGAS 均分：{score_text}",
        "",
        "| 指标 | 得分 |",
        "| --- | ---: |",
    ]
    for name in METRIC_NAMES:
        value = report["averages"].get(name)
        lines.append(f"| {name} | {'—' if value is None else f'{value:.4f}'} |")
    if report.get("errors"):
        lines += ["", "## 未产出分数的指标", ""]
        for name, reason in report["errors"].items():
            lines.append(f"- `{name}`：{reason}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the 4 official RAGAS metrics over the retrieval benchmark")
    parser.add_argument("--json", action="store_true", help="print the full JSON report instead of markdown")
    parser.add_argument("--output", type=str, default="", help="write the report to this file")
    parser.add_argument("--max-cases", type=int, default=0, help="only evaluate the first N cases (0 = all)")
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_METRIC_TIMEOUT_S,
        help="per-metric timeout in seconds (0 disables timeout)",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=DEFAULT_MAX_TOKENS,
        help="max completion tokens passed to ragas InstructorLLM",
    )
    parser.add_argument(
        "--min-score",
        type=float,
        default=0.0,
        help="fail (exit 1) when the RAGAS mean falls below this; 0 disables the gate",
    )
    parser.add_argument(
        "--require-all-metrics",
        action="store_true",
        help="fail when any metric produced no score (otherwise those metrics are skipped)",
    )
    args = parser.parse_args(argv)

    try:
        report = evaluate_ragas_official(
            max_cases=args.max_cases,
            per_metric_timeout_s=args.timeout,
            max_tokens=args.max_tokens,
        )
    except (RuntimeError, ImportError) as exc:
        # Missing key or missing ragas package: report it and exit non-zero instead of
        # letting the traceback be the only signal.
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    rendered = (
        json.dumps(report, ensure_ascii=False, indent=2)
        if args.json
        else render_ragas_official_markdown(report)
    )
    if args.output:
        Path(args.output).write_text(rendered, encoding="utf-8")
    else:
        print(rendered)

    # An unconditional exit 0 made this unusable as a gate: a run where every metric errored
    # looked identical to a clean pass. Report failure explicitly instead.
    failed = False
    if args.require_all_metrics and report.get("errors"):
        print(
            "未产出分数的指标：" + ", ".join(sorted(report["errors"])),
            file=sys.stderr,
        )
        failed = True
    score = report.get("ragas_score")
    if args.min_score > 0:
        if score is None:
            print("RAGAS 均分为空，无法满足阈值门禁。", file=sys.stderr)
            failed = True
        elif float(score) < args.min_score:
            print(
                f"RAGAS 均分 {float(score):.4f} 低于阈值 {args.min_score:.4f}",
                file=sys.stderr,
            )
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
