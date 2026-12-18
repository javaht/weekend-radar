from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import time
from pathlib import Path
from typing import Any, Literal, Optional

import httpx
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver

from ..config import create_chat_model, load_agent_settings
from ..graph import run_graph_stream
from ..schemas import AgentChatContext, AgentChatRequest, AgentStructuredAnswer
from ..tools.cache import ReadOnlyToolCache
from ..tools.registry import build_radar_tools
from .run_eval import _OfflineMockModel, _city_sample_rec, _fixture_transport

WORKLOAD_CASES: list[dict[str, str]] = [
    {"id": "bench_greet", "category": "greeting", "input": "你好啊", "city": "北京"},
    {"id": "bench_free", "category": "search_events", "input": "这周末北京有什么免费活动？", "city": "北京"},
    {"id": "bench_weather", "category": "weather", "input": "本周末北京天气怎么样？", "city": "北京"},
    {"id": "bench_overview", "category": "city_overview", "input": "北京最近活跃活动情况怎么样？", "city": "北京"},
    {"id": "bench_combo", "category": "combo_plan", "input": "我在朝阳区，帮我规划周六顺路行程", "city": "北京"},
    {"id": "bench_sh", "category": "search_events", "input": "上海本周末有漫展吗？", "city": "上海"},
]


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    idx = (len(sorted_vals) - 1) * max(0.0, min(1.0, p))
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(sorted_vals[lo], 2)
    frac = idx - lo
    return round(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac, 2)


def _mock_for_bench(case: dict[str, str]) -> _OfflineMockModel:
    cat = case["category"]
    city = case["city"]
    rec = _city_sample_rec(city)
    if cat == "greeting":
        return _OfflineMockModel(
            [AIMessage(content="你好啊！有什么周末活动想咨询的？")],
            AgentStructuredAnswer(summary="你好啊！有什么周末活动想咨询的？"),
        )
    if cat == "weather":
        return _OfflineMockModel(
            [
                AIMessage(content="查天气。", tool_calls=[{"id": "b1", "name": "get_weekend_weather", "args": {"city": city}}]),
                AIMessage(content="晴转多云。"),
            ],
            AgentStructuredAnswer(summary=f"{city}周末晴转多云。", weather_tip="适宜室内外活动"),
        )
    if cat == "city_overview":
        return _OfflineMockModel(
            [
                AIMessage(content="查概览。", tool_calls=[{"id": "b1", "name": "get_city_overview", "args": {"city": city}}]),
                AIMessage(content="已汇总。"),
            ],
            AgentStructuredAnswer(summary=f"{city}活跃活动概览已完成。", recommendations=[rec]),
        )
    if cat == "combo_plan":
        return _OfflineMockModel(
            [
                AIMessage(content="排行程。", tool_calls=[{"id": "b1", "name": "plan_weekend_combo", "args": {"city": city, "day": "sat", "district": "朝阳区"}}]),
                AIMessage(content="已规划。"),
            ],
            AgentStructuredAnswer(summary="已为你排好朝阳区周六顺路行程。", recommendations=[rec]),
        )
    return _OfflineMockModel(
        [
            AIMessage(content="检索活动。", tool_calls=[{"id": "b1", "name": "search_events", "args": {"city": city}}]),
            AIMessage(content="完成。"),
        ],
        AgentStructuredAnswer(summary=f"已为你筛选{city}周末活动。", recommendations=[rec]),
    )


async def run_benchmark_async(
    *,
    mode: Literal["offline", "live"] = "offline",
    runs: int = 2,
    input_usd_per_1m: float = 0.14,
    output_usd_per_1m: float = 0.28,
    usd_to_cny: float = 7.2,
) -> dict[str, Any]:
    tool_cache = ReadOnlyToolCache()
    checkpointer = MemorySaver()
    settings = load_agent_settings() if mode == "live" else None
    live_llm = create_chat_model(settings) if settings else None

    samples: list[dict[str, Any]] = []
    pass_count = max(1, int(runs))

    async with httpx.AsyncClient(transport=_fixture_transport()) as mock_client:
        for pass_idx in range(pass_count):
            pass_label = "cold" if pass_idx == 0 else f"warm_{pass_idx}"
            for case in WORKLOAD_CASES:
                req = AgentChatRequest(
                    message=case["input"],
                    context=AgentChatContext(city=case["city"], userId="bench_user"),
                )
                llm = _mock_for_bench(case) if mode == "offline" else live_llm
                tools = (
                    build_radar_tools("http://127.0.0.1:8000", client=mock_client)
                    if mode == "offline"
                    else build_radar_tools(settings.radar_api_base)
                )

                t0 = time.monotonic()
                ttft_ms: Optional[float] = None
                usage: dict[str, int] = {}
                cache_hits = 0
                tool_calls = 0

                async for ev in run_graph_stream(
                    req,
                    llm=llm,
                    tools=tools,
                    checkpointer=checkpointer,
                    tool_cache=tool_cache,
                ):
                    ev_type = ev.get("type")
                    if ttft_ms is None and ev_type in ("status", "token", "answer"):
                        ttft_ms = round((time.monotonic() - t0) * 1000.0, 2)
                    if ev_type == "answer":
                        usage = dict(ev.get("token_usage") or {})
                        cache_hits = int(ev.get("cache_hits") or 0)
                        tool_calls = len(ev.get("trace") or [])

                total_ms = round((time.monotonic() - t0) * 1000.0, 2)
                samples.append(
                    {
                        "pass": pass_label,
                        "id": case["id"],
                        "ttft_ms": ttft_ms if ttft_ms is not None else total_ms,
                        "latency_ms": total_ms,
                        "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                        "completion_tokens": int(usage.get("completion_tokens") or 0),
                        "total_tokens": int(usage.get("total_tokens") or 0),
                        "cache_hits": cache_hits,
                        "tool_calls": tool_calls,
                    }
                )

    latencies = sorted(s["latency_ms"] for s in samples)
    ttfts = sorted(s["ttft_ms"] for s in samples)
    total_prompt = sum(s["prompt_tokens"] for s in samples)
    total_comp = sum(s["completion_tokens"] for s in samples)
    total_tokens = sum(s["total_tokens"] for s in samples)
    total_calls = sum(s["tool_calls"] for s in samples)
    total_hits = sum(s["cache_hits"] for s in samples)

    cost_usd = (
        (total_prompt / 1_000_000.0) * input_usd_per_1m
        + (total_comp / 1_000_000.0) * output_usd_per_1m
    )
    cost_cny = cost_usd * usd_to_cny

    warm_samples = [s for s in samples if s["pass"] != "cold"]
    warm_calls = sum(s["tool_calls"] for s in warm_samples)
    warm_hits = sum(s["cache_hits"] for s in warm_samples)

    return {
        "mode": mode,
        "runs": pass_count,
        "sample_count": len(samples),
        "ttft_ms": {
            "p50": _percentile(ttfts, 0.50),
            "p95": _percentile(ttfts, 0.95),
            "mean": round(sum(ttfts) / max(1, len(ttfts)), 2),
        },
        "latency_ms": {
            "p50": _percentile(latencies, 0.50),
            "p95": _percentile(latencies, 0.95),
            "max": round(max(latencies), 2) if latencies else 0.0,
            "mean": round(sum(latencies) / max(1, len(latencies)), 2),
        },
        "tokens": {
            "prompt_tokens": total_prompt,
            "completion_tokens": total_comp,
            "total_tokens": total_tokens,
            "avg_tokens_per_query": round(total_tokens / max(1, len(samples)), 1),
        },
        "cost": {
            "estimated_usd": round(cost_usd, 6),
            "estimated_cny": round(cost_cny, 5),
            "per_1k_queries_cny": round(
                (cost_cny / max(1, len(samples))) * 1000.0, 2
            ),
        },
        "cache": {
            "overall_tool_calls": total_calls,
            "overall_cache_hits": total_hits,
            "overall_hit_rate": round(total_hits / max(1, total_calls), 4),
            "warm_pass_hit_rate": round(warm_hits / max(1, warm_calls), 4),
        },
        "samples": samples,
    }


def run_benchmark(
    *,
    mode: Literal["offline", "live"] = "offline",
    runs: int = 2,
) -> dict[str, Any]:
    return asyncio.run(run_benchmark_async(mode=mode, runs=runs))


def compare_with_baseline(
    current: dict[str, Any], baseline: dict[str, Any]
) -> dict[str, Any]:
    cur_p95 = float((current.get("latency_ms") or {}).get("p95") or 0.0)
    base_p95 = float((baseline.get("latency_ms") or {}).get("p95") or 0.0)
    cur_tok = float((current.get("tokens") or {}).get("avg_tokens_per_query") or 0.0)
    base_tok = float((baseline.get("tokens") or {}).get("avg_tokens_per_query") or 0.0)

    p95_delta_pct = (
        round(((cur_p95 - base_p95) / base_p95) * 100.0, 2) if base_p95 > 0 else 0.0
    )
    tokens_delta_pct = (
        round(((cur_tok - base_tok) / base_tok) * 100.0, 2) if base_tok > 0 else 0.0
    )
    regression = p95_delta_pct > 25.0 or tokens_delta_pct > 20.0
    return {
        "p95_delta_pct": p95_delta_pct,
        "tokens_delta_pct": tokens_delta_pct,
        "regression_detected": regression,
    }


def render_benchmark_markdown(
    report: dict[str, Any], diff: Optional[dict[str, Any]] = None
) -> str:
    lat = report["latency_ms"]
    ttft = report["ttft_ms"]
    tok = report["tokens"]
    cost = report["cost"]
    cache = report["cache"]
    lines = [
        f"# Weekend Radar 成本与延迟基准报告（mode={report['mode']}, runs={report['runs']}）",
        "",
        "| 指标项 | 数值 |",
        "| --- | --- |",
        f"| 样本数 | {report['sample_count']} |",
        f"| TTFT P50 / P95 | {ttft['p50']}ms / {ttft['p95']}ms |",
        f"| 端到端延迟 P50 / P95 / Max | {lat['p50']}ms / {lat['p95']}ms / {lat['max']}ms |",
        f"| 平均每轮 Token | {tok['avg_tokens_per_query']} tok (总计 {tok['total_tokens']}) |",
        f"| 预估千次问答成本 | ¥{cost['per_1k_queries_cny']} (本次 ¥{cost['estimated_cny']}) |",
        f"| 热缓存命中率（Warm Pass） | {cache['warm_pass_hit_rate'] * 100:.1f}% ({cache['overall_cache_hits']}/{cache['overall_tool_calls']}) |",
    ]
    if diff is not None:
        lines.extend(
            [
                "",
                f"- 基线对比：P95 变化 `{diff['p95_delta_pct']:+.1f}%`，平均 Token 变化 `{diff['tokens_delta_pct']:+.1f}%`，是否回退：`{diff['regression_detected']}`",
            ]
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Weekend Radar cost & latency benchmark")
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument("--baseline", type=str, default="")
    parser.add_argument("--markdown", action="store_true")
    parser.add_argument("--output", type=str, default="")
    args = parser.parse_args(argv)

    report = run_benchmark(mode=args.mode, runs=args.runs)
    diff = None
    if args.baseline and Path(args.baseline).is_file():
        base_data = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        diff = compare_with_baseline(report, base_data)
        report["baseline_diff"] = diff

    if args.output:
        content = (
            render_benchmark_markdown(report, diff)
            if args.markdown
            else json.dumps(report, ensure_ascii=False, indent=2)
        )
        Path(args.output).write_text(content, encoding="utf-8")

    print(render_benchmark_markdown(report, diff))
    return 0


if __name__ == "__main__":
    sys.exit(main())
