from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Literal, Optional

import httpx
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver

from ..config import create_chat_model, load_agent_settings
from ..graph import run_graph_sync
from ..runtime.tracing import TraceStore
from ..schemas import AgentChatContext, AgentChatRequest, AgentStructuredAnswer
from ..tools.cache import ReadOnlyToolCache
from ..tools.registry import build_radar_tools
from .judge import HeuristicJudge
from .run_eval import _city_sample_rec, _fixture_transport

DATASETS_DIR = Path(__file__).resolve().parent / "datasets"


class _ReplayStructuredRunner:
    def __init__(self, result: AgentStructuredAnswer) -> None:
        self._result = result

    async def ainvoke(self, messages: Any) -> AgentStructuredAnswer:
        return self._result


class _TraceReplayModel:
    """Deterministic model replaying tool calls recorded inside a real Trace."""

    def __init__(
        self,
        recorded_steps: list[dict[str, Any]],
        recorded_answer: Optional[dict[str, Any]],
        city: str,
    ) -> None:
        self._steps = [
            s for s in recorded_steps if isinstance(s, dict) and s.get("tool_name")
        ]
        self._recorded_answer = recorded_answer if isinstance(recorded_answer, dict) else None
        self._city = city or "北京"
        self._cursor = 0

    def bind_tools(self, tools: Any) -> "_TraceReplayModel":
        return self

    async def ainvoke(self, messages: Any) -> AIMessage:
        if self._cursor < len(self._steps):
            st = self._steps[self._cursor]
            self._cursor += 1
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": str(st["tool_name"]),
                        "args": dict(st.get("tool_args") or {}),
                        "id": f"replay_tc_{self._cursor}",
                    }
                ],
            )
        summary = (
            str(self._recorded_answer.get("summary") or "")
            if self._recorded_answer
            else "已完成回放。"
        )
        return AIMessage(content=summary or "已完成回放。")

    def with_structured_output(self, schema: Any, **kwargs: Any) -> _ReplayStructuredRunner:
        if self._recorded_answer:
            try:
                ans = AgentStructuredAnswer.model_validate(self._recorded_answer)
                return _ReplayStructuredRunner(ans)
            except Exception:
                pass
        return _ReplayStructuredRunner(
            AgentStructuredAnswer(
                summary=f"已回放 {self._city} 相关请求。",
                recommendations=[_city_sample_rec(self._city)],
                weather_tip=None,
                follow_up_questions=[],
            )
        )


def _extract_old_tools(trace_record: dict[str, Any]) -> list[str]:
    tool_trace = trace_record.get("tool_trace") or []
    if tool_trace:
        return [str(s.get("tool_name") or "") for s in tool_trace if s.get("tool_name")]
    out: list[str] = []
    for sp in trace_record.get("spans") or []:
        if sp.get("kind") == "tool":
            attrs = sp.get("attributes") or {}
            name = str(attrs.get("tool_name") or str(sp.get("name") or "").replace("tool:", ""))
            if name:
                out.append(name)
    return out


def _tool_only_replay_model(
    old_tools: list[str], city: str
) -> "_TraceReplayModel":
    """Fallback replay model for traces that recorded tool names but no per-step args.

    ``_OfflineMockModel`` is built from an eval case's scripted responses and has no
    constructor for a bare tool list, so calling it here raised TypeError and the replay
    silently degraded to an error record. Reuse the trace replay model instead: it already
    knows how to drive the graph from tool names.
    """
    steps = [{"tool_name": name, "tool_args": {"city": city}} for name in old_tools]
    return _TraceReplayModel(steps, None, city)


async def replay_trace_async(
    trace_record: dict[str, Any],
    *,
    mode: Literal["mock", "live"] = "mock",
) -> dict[str, Any]:
    """Replay a recorded Trace against the current Agent graph and return a diff dict."""
    trace_id = str(trace_record.get("trace_id") or "")
    user_input = str(trace_record.get("user_input") or "").strip() or "你好"
    city = str(trace_record.get("city") or "北京").strip() or "北京"
    user_id = str(trace_record.get("user_id") or "default").strip() or "default"
    old_status = str(trace_record.get("status") or "completed")
    old_duration_ms = int(trace_record.get("duration_ms") or 0)
    old_tokens = int((trace_record.get("token_usage") or {}).get("total_tokens") or 0)
    old_tools = _extract_old_tools(trace_record)
    recorded_steps = list(trace_record.get("tool_trace") or [])
    recorded_answer = trace_record.get("final_answer")

    req = AgentChatRequest(
        message=user_input,
        history=[],
        context=AgentChatContext(city=city, activeTab="intel", userId=user_id),
    )

    judge = HeuristicJudge()
    new_status = "error"
    new_tools: list[str] = []
    new_duration_ms = 0
    new_tokens = 0
    new_summary = ""
    new_score = 0.0
    error_msg = ""

    try:
        if mode == "live":
            settings = load_agent_settings()
            llm = create_chat_model(settings)
            tools = build_radar_tools(settings.radar_api_base, user_id=user_id)
            resp = await run_graph_sync(
                req,
                llm=llm,
                tools=tools,
                checkpointer=MemorySaver(),
                tool_cache=ReadOnlyToolCache(),
            )
        else:
            transport = _fixture_transport()
            async with httpx.AsyncClient(transport=transport) as mock_client:
                tools = build_radar_tools("http://127.0.0.1:8000", client=mock_client, user_id=user_id)
                if recorded_steps:
                    llm: Any = _TraceReplayModel(recorded_steps, recorded_answer, city)
                else:
                    llm = _tool_only_replay_model(old_tools, city)
                resp = await run_graph_sync(
                    req,
                    llm=llm,
                    tools=tools,
                    checkpointer=MemorySaver(),
                    tool_cache=ReadOnlyToolCache(),
                )

        new_status = str(resp.status)
        new_tools = [s.tool_name for s in resp.trace]
        new_duration_ms = int(resp.elapsed_ms)
        new_tokens = int((resp.token_usage or {}).get("total_tokens") or 0)
        new_summary = str((resp.answer.summary if resp.answer else "") or "")
        verdict = judge.score(
            {"id": trace_id, "expected_status": old_status if old_status in ("completed", "blocked", "interrupted") else None},
            resp.model_dump(),
        )
        new_score = float(verdict.overall_score)
    except Exception as exc:
        # Keep the exception type: a bare str(exc) loses whether this was a TypeError from
        # a wiring bug or a transient HTTP failure, which is exactly what replay exists to
        # surface.
        error_msg = f"{type(exc).__name__}: {exc}"

    regressed = (
        (old_status == "completed" and new_status in ("error", "blocked"))
        or (new_status == "error")
        or (old_status == "completed" and new_status == "completed" and not new_summary.strip())
    )
    return {
        "trace_id": trace_id,
        "user_input": user_input,
        "city": city,
        "old_status": old_status,
        "new_status": new_status,
        "old_tools": old_tools,
        "new_tools": new_tools,
        "old_duration_ms": old_duration_ms,
        "new_duration_ms": new_duration_ms,
        "old_tokens": old_tokens,
        "new_tokens": new_tokens,
        "new_judge_score": new_score,
        "regressed": regressed,
        "error": error_msg,
    }


async def replay_traces_from_store_async(
    trace_store: TraceStore,
    *,
    trace_id: str = "",
    last: int = 10,
    mode: Literal["mock", "live"] = "mock",
) -> dict[str, Any]:
    targets: list[dict[str, Any]] = []
    if trace_id:
        rec = trace_store.get_trace(trace_id)
        if rec is not None:
            targets.append(rec)
    else:
        for summary in trace_store.list_traces(limit=max(1, int(last))):
            full = trace_store.get_trace(str(summary["trace_id"]))
            if full is not None:
                targets.append(full)

    diffs: list[dict[str, Any]] = []
    for rec in targets:
        diffs.append(await replay_trace_async(rec, mode=mode))

    regressions = sum(1 for d in diffs if d["regressed"])
    return {
        "mode": mode,
        "total": len(diffs),
        "regressions": regressions,
        "diffs": diffs,
    }


def export_trace_to_bad_case(
    trace_record: dict[str, Any],
    *,
    dataset_path: Path | None = None,
    expected_keywords: list[str] | None = None,
    write: bool = True,
) -> dict[str, Any]:
    """Convert a recorded trace into a bad_cases.jsonl regression item."""
    tid = str(trace_record.get("trace_id") or "unknown")
    case_id = f"bc_trace_{tid[:8]}"
    tools = list(dict.fromkeys(_extract_old_tools(trace_record)))
    entry: dict[str, Any] = {
        "id": case_id,
        "category": "trace_regression",
        "description": f"由线上 Trace {tid} 自动导出的回归用例",
        "input": str(trace_record.get("user_input") or "").strip(),
        "city": str(trace_record.get("city") or "北京").strip() or "北京",
        "expected_status": str(trace_record.get("status") or "completed"),
        "expected_tools": tools,
        "expected_keywords": list(expected_keywords or []),
    }

    if write:
        target = dataset_path or (DATASETS_DIR / "bad_cases.jsonl")
        target.parent.mkdir(parents=True, exist_ok=True)
        existing_ids: set[str] = set()
        if target.is_file():
            for line in target.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    existing_ids.add(str(json.loads(line).get("id") or ""))
                except Exception:
                    pass
        if case_id not in existing_ids:
            with target.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def render_replay_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# Trace 回放对比报告（mode={report['mode']}, 总计={report['total']}, 退化={report['regressions']}）",
        "",
        "| Trace ID | 输入 | 状态变化 | 工具变化 | 耗时(旧→新) | Token(旧→新) | 退化 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for d in report.get("diffs") or []:
        inp = str(d["user_input"])[:20]
        old_t = ",".join(d["old_tools"]) or "-"
        new_t = ",".join(d["new_tools"]) or "-"
        lines.append(
            f"| `{d['trace_id']}` | {inp} | {d['old_status']}→{d['new_status']} | "
            f"{old_t}→{new_t} | {d['old_duration_ms']}→{d['new_duration_ms']}ms | "
            f"{d['old_tokens']}→{d['new_tokens']} | {'❌' if d['regressed'] else '✅'} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay recorded Agent traces and export bad cases")
    parser.add_argument("--db", type=str, default="", help="Path to agent_traces.sqlite")
    parser.add_argument("--trace-id", type=str, default="")
    parser.add_argument("--last", type=int, default=10)
    parser.add_argument("--mode", choices=["mock", "live"], default="mock")
    parser.add_argument("--export-bad-case", type=str, default="")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--fail-on-regression", action="store_true")
    args = parser.parse_args(argv)

    store = TraceStore(db_path=args.db or None)
    try:
        if args.export_bad_case:
            rec = store.get_trace(args.export_bad_case)
            if rec is None:
                print(f"未找到 Trace: {args.export_bad_case}", file=sys.stderr)
                return 1
            entry = export_trace_to_bad_case(rec, write=True)
            print(json.dumps(entry, ensure_ascii=False, indent=2))
            return 0

        report = asyncio.run(
            replay_traces_from_store_async(
                store, trace_id=args.trace_id, last=args.last, mode=args.mode
            )
        )
    finally:
        store.close()

    print(
        json.dumps(report, ensure_ascii=False, indent=2)
        if args.json
        else render_replay_markdown(report)
    )
    if args.fail_on_regression and report["regressions"] > 0:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
