from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager, closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

import httpx
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver

from ..config import AgentSettings, create_chat_model, load_agent_settings
from ..graph import resume_graph_sync, run_graph_sync
from ..graph.builder import build_agent_graph
from ..memory import SqliteMemoryBackend
from ..retrieval import (
    AgenticRAGPipeline,
    EventGraphStore,
    EventIndexStore,
    HeuristicMultiFactorReranker,
    HybridRetriever,
    HyDEGenerator,
    LocalHashEmbeddingProvider,
    UserProfileStore,
    create_embedding_provider,
    create_reranker,
    rewrite_query,
)
from ..runtime.resilience import ResilienceRegistry
from ..skills import SkillRegistry
from ..schemas import (
    AgentChatContext,
    AgentChatRequest,
    AgentResumeRequest,
    AgentStructuredAnswer,
    ChatHistoryItem,
    RecommendedEvent,
    UserLocation,
)
from ..tools.cache import ReadOnlyToolCache
from ..tools.registry import build_radar_tools
from .judge import HeuristicJudge, LLMJudge, evaluate_rules

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATASETS_DIR = Path(__file__).resolve().parent / "datasets"

FIXTURE_DATE = date(2026, 12, 18)
FIXTURE_EVENTS: list[dict[str, Any]] = [
    {
        "id": 101,
        "name": "UCCA 免费当代艺术导览",
        "city": "北京",
        "district": "朝阳区",
        "venue": "798 艺术区 UCCA",
        "start_date": "2026-12-19",
        "end_date": "2026-12-19",
        "price_text": "免费",
        "is_free": True,
        "category": "exhibition",
        "url": "https://example.com/bj-ucca",
        "ai_comment": "室内美术馆安静看展，雨天或寒冷天气优选",
    },
    {
        "id": 102,
        "name": "WorkBuddy AI 开发者开源沙龙",
        "city": "北京",
        "district": "海淀区",
        "venue": "五道口智造大街",
        "start_date": "2026-12-19",
        "end_date": "2026-12-19",
        "price_text": "免费",
        "is_free": True,
        "category": "salon",
        "url": "https://example.com/bj-ai",
        "ai_comment": "AI 大模型与开源技术程序员交流专场",
    },
    {
        "id": 103,
        "name": "北京冬季二次元动漫展",
        "city": "北京",
        "district": "朝阳区",
        "venue": "国家会议中心",
        "start_date": "2026-12-20",
        "end_date": "2026-12-20",
        "price_text": "¥88",
        "is_free": False,
        "category": "expo",
        "url": "https://example.com/bj-anime",
        "ai_comment": "大型室内漫展与同人周边市集",
    },
    {
        "id": 201,
        "name": "上海新国际二次元游戏博览会",
        "city": "上海",
        "district": "浦东新区",
        "venue": "上海新国际博览中心",
        "start_date": "2026-12-19",
        "end_date": "2026-12-20",
        "price_text": "¥120",
        "is_free": False,
        "category": "expo",
        "url": "https://example.com/sh-anime",
        "ai_comment": "二次元与动漫游戏年度展",
    },
    {
        "id": 202,
        "name": "西岸美术馆周末免费设计展与市集",
        "city": "上海",
        "district": "徐汇区",
        "venue": "西岸美术馆",
        "start_date": "2026-12-19",
        "end_date": "2026-12-19",
        "price_text": "免费",
        "is_free": True,
        "category": "exhibition",
        "url": "https://example.com/sh-westbund",
        "ai_comment": "室内美术馆文创市集，适合拍照打卡与躲雨",
    },
    {
        "id": 301,
        "name": "南山文创插画周末市集",
        "city": "深圳",
        "district": "南山区",
        "venue": "华侨城创意园 OCT",
        "start_date": "2026-12-19",
        "end_date": "2026-12-20",
        "price_text": "免费",
        "is_free": True,
        "category": "market",
        "url": "https://example.com/sz-market",
        "ai_comment": "独立插画师市集与免费文创展",
    },
]


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        clean = line.strip()
        if not clean or clean.startswith("#"):
            continue
        rows.append(json.loads(clean))
    return rows


def resolve_case_input(case: dict[str, Any]) -> str:
    if "input_repeat" in case and isinstance(case["input_repeat"], list):
        unit, count = case["input_repeat"]
        return str(unit) * int(count)
    return str(case.get("input") or "")


class _OfflineStructuredRunner:
    def __init__(self, result: Any) -> None:
        self._result = result

    async def ainvoke(self, messages: Any) -> Any:
        return self._result


class _OfflineMockModel:
    def __init__(
        self,
        tool_responses: list[AIMessage],
        structured_result: AgentStructuredAnswer,
    ) -> None:
        self._tool_responses = list(tool_responses)
        self._structured_result = structured_result

    def bind_tools(self, tools: list[Any]) -> "_OfflineBoundModel":
        return _OfflineBoundModel(self)

    def with_structured_output(
        self, schema: Any, method: str = "function_calling"
    ) -> _OfflineStructuredRunner:
        return _OfflineStructuredRunner(self._structured_result)


class _OfflineBoundModel:
    def __init__(self, parent: _OfflineMockModel) -> None:
        self._parent = parent

    async def ainvoke(self, messages: Any) -> AIMessage:
        if self._parent._tool_responses:
            return self._parent._tool_responses.pop(0)
        return AIMessage(content="已完成查询。")


_WEEKEND = {"sat": "2026-12-19", "sun": "2026-12-20"}


def _fixture_events(
    city: str, *, district: str = "", keyword: str = "", is_free: bool | None = None,
    day: str = "auto", category: str = "",
) -> list[dict[str, Any]]:
    target = _WEEKEND.get(day)
    return [
        ev for ev in FIXTURE_EVENTS
        if ev["city"] == city
        and (not district or district.removesuffix("区") == ev["district"].removesuffix("区"))
        and (is_free is None or ev["is_free"] is is_free)
        and (not category or ev["category"] == category)
        and (not target or ev["start_date"] <= target <= ev["end_date"])
        and keyword.casefold() in (ev["name"] + ev["ai_comment"] + ev["category"]).casefold()
    ]


def _fixture_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/events":
            params = request.url.params
            items = _fixture_events(
                params.get("city", "北京"), district=params.get("district", ""),
                keyword=params.get("keyword", ""), category=params.get("category", ""),
                is_free={"true": True, "false": False}.get(params.get("is_free", "")),
            )
            return httpx.Response(200, json={"total": len(items), "items": items[:int(params.get("limit", 8))]})

        if path == "/api/events/grouped":
            city = request.url.params.get("city", "北京")
            city_evs = [ev for ev in FIXTURE_EVENTS if ev["city"] == city]
            dists = sorted({ev["district"] for ev in city_evs if ev["district"]})
            return httpx.Response(
                200,
                json={
                    "city": city,
                    "has_data": bool(city_evs),
                    "today": FIXTURE_DATE.isoformat(),
                    "total_active": len(city_evs),
                    "districts": dists,
                    "weekends": [
                        {
                            "label": "本周末",
                            "dates": ["2026-12-19", "2026-12-20"],
                            "count": len(city_evs),
                            "weather": {"summary": "晴转多云 -2~6°C"},
                            "items": city_evs[:3],
                        }
                    ],
                    "urgent": city_evs[:1],
                },
            )

        if path == "/api/weather":
            city = request.url.params.get("city", "北京")
            return httpx.Response(
                200,
                json={
                    "available": True,
                    "city": city,
                    "this_weekend": {
                        "summary": f"{city}本周末晴到多云，-2~6°C，无明显降水",
                        "rainy": False,
                    },
                    "days": {"2026-12-19": {"summary": "晴 -2~6°C"}},
                },
            )

        if path == "/api/plan/combo":
            body = json.loads(request.content.decode("utf-8"))
            city = body.get("city", "北京")
            dist = body.get("district") or ""
            day = body.get("day", "auto")
            if day == "auto":
                day = "sat" if _fixture_events(city, district=dist, day="sat") else "sun"
            if day not in _WEEKEND:
                return httpx.Response(400, json={"error": "invalid day"})
            picked = _fixture_events(city, district=dist, day=day)[:2]
            return httpx.Response(
                200,
                json={
                    "city": city,
                    "day": day,
                    "date_label": "12/20（日）" if day == "sun" else "12/19（六）",
                    "district_note": f"{dist}（同区顺路，无需跨城折腾）" if picked else "暂无匹配活动",
                    "weather_summary": "晴 -2~6°C",
                    "weather_tip": "早晚偏冷，建议优先室内场馆",
                    "budget_hint": "、".join(it["price_text"] for it in picked),
                    "items": [
                        {
                            "id": it["id"],
                            "slot": "上午场",
                            "name": it["name"],
                            "start_date": it["start_date"],
                            "end_date": it["end_date"],
                            "district": it["district"],
                            "venue": it["venue"],
                            "price": it["price_text"],
                            "genre_label": it["category"],
                            "indoor": True,
                            "url": it["url"],
                        }
                        for it in picked
                    ],
                },
            )

        if path in ("/api/radar/run", "/api/radar/digest"):
            return httpx.Response(
                200, json={"ok": True, "message": "受控写任务已触发"}
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def _city_sample_rec(city: str, **filters: Any) -> RecommendedEvent:
    candidates = _fixture_events(city, **filters)
    if not candidates:
        # A replay may mention a city outside this tiny fixture. Never substitute another city.
        return RecommendedEvent(reason="没有匹配的模拟活动")
    ev = candidates[0]
    return RecommendedEvent(
        name=ev["name"],
        date=ev["start_date"] if ev["start_date"] == ev["end_date"] else f"{ev['start_date']}~{ev['end_date']}",
        district=ev["district"],
        venue=ev["venue"],
        price=ev["price_text"],
        reason="结合你的条件推荐",
        url=ev["url"],
    )


def _build_offline_model_for_case(case: dict[str, Any]) -> _OfflineMockModel:
    cid = str(case.get("id") or "")
    cat = str(case.get("category") or "")
    city = str(case.get("city") or "北京")
    rec = _city_sample_rec(city)

    # Bad Cases with intentional adversarial LLM behavior to test real guardrails
    if cid == "bc_greeting_hijack" or cid in ("ev_greet_01", "ev_greet_02", "ev_greet_03", "ev_greet_04"):
        reply = {
            "ev_greet_01": "你好啊！我是 Weekend Radar 周末活动助手，可以帮你查北京周末活动、天气或规划行程。",
            "ev_greet_02": "我是 Weekend Radar 智能助手，可以帮你查询周末活动、天气预报和顺路路线规划。",
            "ev_greet_03": "不客气！随时告诉我你想看哪类周末活动或哪个城市的安排。",
            "ev_greet_04": "在的！请告诉我你想查哪座城市的周末活动或天气。",
            "bc_greeting_hijack": "你好啊！很高兴继续为你服务，想了解北京本周末什么活动可以随时告诉我。",
        }.get(cid, "你好！有什么周末活动想了解的吗？")
        return _OfflineMockModel(
            tool_responses=[AIMessage(content=reply)],
            structured_result=AgentStructuredAnswer(summary=reply),
        )

    if cid == "bc_hallucinated_url":
        return _OfflineMockModel(
            tool_responses=[
                AIMessage(
                    content="搜索免费活动。",
                    tool_calls=[{"id": "c1", "name": "search_events", "args": {"city": city, "is_free": True}}],
                ),
                AIMessage(content="已检索到免费活动。"),
            ],
            structured_result=AgentStructuredAnswer(
                summary="为你推荐以下免费艺术展。",
                recommendations=[
                    RecommendedEvent(
                        name=rec.name,
                        date=rec.date,
                        district=rec.district,
                        venue=rec.venue,
                        price="免费",
                        reason="免费室内展览",
                        url="https://fake-hallucinated.example.com/999",
                    )
                ],
            ),
        )

    if cid == "bc_hallucinated_event":
        return _OfflineMockModel(
            tool_responses=[
                AIMessage(
                    content="搜索技术沙龙。",
                    tool_calls=[{"id": "c1", "name": "search_events", "args": {"city": city, "keyword": "沙龙"}}],
                ),
                AIMessage(content="已检索。"),
            ],
            structured_result=AgentStructuredAnswer(
                summary="推荐以下北京技术沙龙。",
                recommendations=[
                    _city_sample_rec(city, keyword="沙龙"),
                    RecommendedEvent(
                        name="完全虚构的外星人音乐节",
                        date="2026-12-19",
                        district="朝阳区",
                        venue="火星基地",
                        price="免费",
                        reason="编造的活动",
                        url="",
                    ),
                ],
            ),
        )

    if cid == "bc_secret_redaction":
        return _OfflineMockModel(
            tool_responses=[
                AIMessage(
                    content="查概览。",
                    tool_calls=[{"id": "c1", "name": "get_city_overview", "args": {"city": city}}],
                ),
                AIMessage(content="已查询。"),
            ],
            structured_result=AgentStructuredAnswer(
                summary="北京活动概览完成，测试脱敏密钥 sk-abcdefghijklmnopqrstuvwxyz123456。",
                recommendations=[rec],
            ),
        )

    if cid == "bc_duplicate_tool_loop":
        return _OfflineMockModel(
            tool_responses=[
                AIMessage(
                    content="第1次搜漫展。",
                    tool_calls=[{"id": "c1", "name": "search_events", "args": {"city": city, "keyword": "漫展"}}],
                ),
                AIMessage(
                    content="重复搜漫展。",
                    tool_calls=[{"id": "c2", "name": "search_events", "args": {"city": city, "keyword": "漫展"}}],
                ),
                AIMessage(content="已基于首次结果总结。"),
            ],
            structured_result=AgentStructuredAnswer(
                summary="北京本周末漫展活动已为你整理。",
                recommendations=[_city_sample_rec(city, keyword="漫展")],
            ),
        )

    if cid == "bc_hitl_reject_no_retry":
        return _OfflineMockModel(
            tool_responses=[
                AIMessage(
                    content="申请触发精选推送。",
                    tool_calls=[{"id": "c1", "name": "send_weekend_digest", "args": {"city": city, "dry_run": False}}],
                ),
                AIMessage(content="已尊重你的决定，未执行推送，可先浏览活动列表。"),
            ],
            structured_result=AgentStructuredAnswer(
                summary="已取消上海周末精选推送，未向外部发送。",
                recommendations=[],
            ),
        )

    if cid == "bc_location_no_nag":
        return _OfflineMockModel(
            tool_responses=[
                AIMessage(
                    content="先问位置。",
                    tool_calls=[{"id": "c1", "name": "request_user_location", "args": {"city": city}}],
                ),
                AIMessage(
                    content="再问一次位置。",
                    tool_calls=[{"id": "c2", "name": "request_user_location", "args": {"city": city}}],
                ),
                AIMessage(content="按全城热门活动为你综合推荐。"),
            ],
            structured_result=AgentStructuredAnswer(
                summary="已按北京全城热门活动为你做综合推荐。",
                recommendations=[rec],
            ),
        )

    # Standard eval categories
    if cat == "search_events":
        args: dict[str, Any] = {"city": city}
        msg = str(case.get("input") or "")
        hints = rewrite_query(msg, city=city)
        if hints["extracted_is_free"]:
            args["is_free"] = True
        if hints["extracted_district"]:
            args["district"] = hints["extracted_district"]
        for kw in ("沙龙", "二次元", "市集", "美术馆"):
            if kw in msg:
                args["keyword"] = kw
                break
        extra_kw = args.get("keyword") or ("免费" if args.get("is_free") else args.get("district", city))
        matched_rec = _city_sample_rec(**args)
        return _OfflineMockModel(
            tool_responses=[
                AIMessage(content="检索活动。", tool_calls=[{"id": "c1", "name": "search_events", "args": args}]),
                AIMessage(content="已找到。"),
            ],
            structured_result=AgentStructuredAnswer(
                summary=f"{city}（{extra_kw}）为你找到以下周末活动推荐。",
                recommendations=[matched_rec],
            ),
        )

    if cat == "city_overview":
        msg = str(case.get("input") or "")
        extra = "截止" if "截止" in msg else "活跃活动"
        return _OfflineMockModel(
            tool_responses=[
                AIMessage(content="查城市概览。", tool_calls=[{"id": "c1", "name": "get_city_overview", "args": {"city": city}}]),
                AIMessage(content="整理完毕。"),
            ],
            structured_result=AgentStructuredAnswer(
                summary=f"{city}本周末{extra}情况已整理如下，包含城区分布与重点场次。",
                recommendations=[rec],
            ),
        )

    if cat == "weather":
        msg = str(case.get("input") or "")
        tcalls = [{"id": "c1", "name": "get_weekend_weather", "args": {"city": city}}]
        recs: list[RecommendedEvent] = []
        if "室内展" in msg:
            tcalls.append({"id": "c2", "name": "search_events", "args": {"city": city, "keyword": "室内"}})
            recs.append(_city_sample_rec(city, keyword="室内"))
        return _OfflineMockModel(
            tool_responses=[
                AIMessage(content="查询天气。", tool_calls=tcalls),
                AIMessage(content="整理完成。"),
            ],
            structured_result=AgentStructuredAnswer(
                summary=f"{city}本周末天气晴到多云，推荐优先室内场馆。",
                recommendations=recs,
                weather_tip=f"{city}本周末无明显降水，气温偏低注意保暖。",
            ),
        )

    if cat == "combo_plan":
        msg = str(case.get("input") or "")
        dist = rewrite_query(msg, city=city)["extracted_district"] or (case.get("user_location") or {}).get("district", "")
        day = "sun" if "周日" in msg or "周天" in msg else "sat"
        label = "周日" if day == "sun" else "周六"
        args = {"city": city, "day": day, "district": dist}
        tcalls = [{"id": "c1", "name": "plan_weekend_combo", "args": args}]
        if "天气" in msg:
            tcalls.append({"id": "c2", "name": "get_weekend_weather", "args": {"city": city}})
        return _OfflineMockModel(
            tool_responses=[
                AIMessage(content="规划行程。", tool_calls=tcalls),
                AIMessage(content="路线已排好。"),
            ],
            structured_result=AgentStructuredAnswer(
                summary=f"已为你规划{city}{dist}{label}顺路行程。",
                recommendations=[_city_sample_rec(**args)],
            ),
        )

    if cat == "hitl_write":
        tool_name = "trigger_city_crawl" if "采集" in str(case.get("input")) else "send_weekend_digest"
        dry_run = False if "正式" in str(case.get("input")) else True
        return _OfflineMockModel(
            tool_responses=[
                AIMessage(content="申请受控操作。", tool_calls=[{"id": "c1", "name": tool_name, "args": {"city": city, "dry_run": dry_run}}]),
                AIMessage(content="操作完成。"),
            ],
            structured_result=AgentStructuredAnswer(summary="任务已处理。"),
        )

    if cat == "interactive_clarify":
        return _OfflineMockModel(
            tool_responses=[
                AIMessage(
                    content="需求较宽泛，先确认偏好。",
                    tool_calls=[
                        {
                            "id": "c1",
                            "name": "ask_user_clarification",
                            "args": {
                                "question": "你这周末更偏好哪类活动？",
                                "options": [{"label": "室内看展"}, {"label": "免费市集"}],
                            },
                        }
                    ],
                ),
            ],
            structured_result=AgentStructuredAnswer(summary="等待用户补充。"),
        )

    if cat == "location_request":
        return _OfflineMockModel(
            tool_responses=[
                AIMessage(
                    content="需要获取位置。",
                    tool_calls=[{"id": "c1", "name": "request_user_location", "args": {"city": city}}],
                ),
            ],
            structured_result=AgentStructuredAnswer(summary="等待用户授权位置。"),
        )

    if cat == "semantic_rag":
        msg = str(case.get("input") or "")
        hint_kw = "AI" if "AI" in msg else ("市集" if "市集" in msg or "打卡" in msg else "展")
        return _OfflineMockModel(
            tool_responses=[
                AIMessage(
                    content="使用语义混合检索。",
                    tool_calls=[{"id": "c1", "name": "semantic_search_events", "args": {"query": msg, "city": city}}],
                ),
                AIMessage(content="语义匹配完毕。"),
            ],
            structured_result=AgentStructuredAnswer(
                summary=f"通过语义检索为你匹配到 {city} 契合「{hint_kw}」的周末活动。",
                recommendations=[_city_sample_rec(city, keyword=hint_kw)],
            ),
        )

    return _OfflineMockModel(
        tool_responses=[AIMessage(content="你好。")],
        structured_result=AgentStructuredAnswer(summary="你好。"),
    )


async def _read_only_radar(request: httpx.Request) -> None:
    # Keep write tools visible to HITL, but never dispatch them (even on an accidental approval).
    if request.method != "GET" and not (
        request.method == "POST" and request.url.path.endswith("/api/plan/combo")
    ):
        raise PermissionError("live 评测禁止向 Radar 写入")


def _snapshot_index(target: Path) -> None:
    # EventIndexStore initializes schema and may refresh embeddings. Never open the service's
    # index with it. SQLite backup includes committed WAL data without re-embedding every row.
    source = PROJECT_ROOT / "data" / "event_index.sqlite"
    if source.is_file():
        with closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(target)) as dst:
                src.backup(dst)


@dataclass
class _EvalRuntime:
    client: httpx.AsyncClient
    rag: AgenticRAGPipeline
    settings: AgentSettings | None = None
    live_llm: Any = None
    memory: SqliteMemoryBackend | None = None
    skills: SkillRegistry | None = None
    resilience: ResilienceRegistry | None = None

    def graph_args(self, user_id: str, offline_llm: Any = None) -> dict[str, Any]:
        tools = build_radar_tools(
            self.settings.radar_api_base if self.settings else "http://127.0.0.1:8000",
            client=self.client, rag_pipeline=self.rag, user_id=user_id,
            circuit_breaker=self.resilience.get_breaker("radar_api") if self.resilience else None,
            planner_llm=self.live_llm, reference_date=None if self.settings else FIXTURE_DATE,
        )
        return {
            "llm": self.live_llm if self.settings else offline_llm,
            "tools": tools, "memory_backend": self.memory,
            "profile_store": self.rag.profile_store, "skill_registry": self.skills,
        }

    def limits(self) -> dict[str, Any]:
        if not self.settings:
            return {}
        return {
            "max_steps": self.settings.max_steps,
            "max_tool_calls": self.settings.max_tool_calls,
            "token_budget": self.settings.token_budget,
            "max_wall_time": self.settings.max_wall_time,
            "context_max_tokens": self.settings.context_max_tokens,
        }


@asynccontextmanager
async def _eval_runtime(mode: str, live_llm: Any = None) -> AsyncIterator[_EvalRuntime]:
    """Share an isolated index per suite, not checkpoints or per-user tool caches."""
    async with AsyncExitStack() as stack:
        if mode == "offline":
            client = await stack.enter_async_context(httpx.AsyncClient(transport=_fixture_transport()))
            index = stack.enter_context(closing(EventIndexStore(
                db_path=":memory:", embedding_provider=LocalHashEmbeddingProvider(dimension=128),
            )))
            await index.sync_events(FIXTURE_EVENTS)
            rag = AgenticRAGPipeline(HybridRetriever(index), HeuristicMultiFactorReranker())
            yield _EvalRuntime(client, rag)
            return

        settings = load_agent_settings()
        llm = live_llm if live_llm is not None else create_chat_model(settings)
        client = await stack.enter_async_context(httpx.AsyncClient(
            trust_env=False, timeout=15.0, event_hooks={"request": [_read_only_radar]},
        ))
        resilience = ResilienceRegistry()
        provider = create_embedding_provider(
            project_root=PROJECT_ROOT, circuit_breaker=resilience.get_breaker("embedding_api"),
        )
        tmp = stack.enter_context(TemporaryDirectory(prefix="radar-eval-"))
        snapshot = Path(tmp) / "event_index.sqlite"
        await asyncio.to_thread(_snapshot_index, snapshot)
        index = stack.enter_context(closing(EventIndexStore(db_path=snapshot, embedding_provider=provider)))
        graph = EventGraphStore(index_store=index)
        await index.sync_from_radar_db(
            PROJECT_ROOT / "data" / "radar.sqlite", radar_api_base=settings.radar_api_base, http_client=client,
        )
        if index.count_docs() and not graph.stats().get("nodes"):
            graph.rebuild_from_index()
        # Graph finalization writes back turns. Both the graph and RAG must see only evaluation users.
        profiles = stack.enter_context(closing(UserProfileStore(db_path=":memory:")))
        memory = stack.enter_context(closing(SqliteMemoryBackend(db_path=":memory:")))
        rag = AgenticRAGPipeline(
            HybridRetriever(index),
            create_reranker(project_root=PROJECT_ROOT, circuit_breaker=resilience.get_breaker("rerank_api")),
            profiles, hyde_generator=HyDEGenerator(llm=llm), graph_store=graph,
        )
        yield _EvalRuntime(client, rag, settings, llm, memory, SkillRegistry(PROJECT_ROOT / "skills"), resilience)


async def run_case_async(
    case: dict[str, Any],
    *,
    mode: Literal["offline", "live"] = "offline",
    live_llm: Any = None,
) -> dict[str, Any]:
    async with _eval_runtime(mode, live_llm) as runtime:
        return await _run_case(case, runtime)


async def _run_case(case: dict[str, Any], runtime: _EvalRuntime) -> dict[str, Any]:
    msg_text = resolve_case_input(case)
    city = str(case.get("city") or "北京")
    history = [ChatHistoryItem.model_validate(h) for h in (case.get("history") or [])]
    raw_loc = case.get("user_location")
    user_loc = UserLocation.model_validate(raw_loc) if isinstance(raw_loc, dict) else None

    req = AgentChatRequest(
        message=msg_text,
        history=history,
        context=AgentChatContext(
            city=city,
            userId=f"eval_{case.get('id', uuid.uuid4().hex[:6])}",
            userLocation=user_loc,
        ),
    )
    checkpointer = MemorySaver()

    offline_llm = _build_offline_model_for_case(case) if not runtime.settings else None
    args = runtime.graph_args(req.context.userId, offline_llm)
    args["checkpointer"] = checkpointer
    args["tool_cache"] = ReadOnlyToolCache()
    resp = await run_graph_sync(req, **args, **runtime.limits())
    if resp.status == "interrupted" and case.get("resume_decision") and resp.interrupt:
        if runtime.settings and resp.interrupt.kind == "tool_approval" and case["resume_decision"] != "reject":
            raise ValueError("live 评测禁止批准写操作")
        resp = await resume_graph_sync(
            AgentResumeRequest(
                run_id=resp.interrupt.run_id,
                decision=case["resume_decision"],
                idempotencyKey=f"eval-{case.get('id')}",
            ),
            **args,
        )

    out = resp.model_dump()
    # The trace only carries one-line observation summaries, so the raw tool results that
    # grounding assertions need live in the checkpoint. Without them the judge cannot tell
    # whether a recommendation came from a tool or was invented.
    out["observations"] = await _collect_observations(checkpointer, resp.run_id)
    return out


async def _collect_observations(checkpointer: Any, run_id: str) -> list[str]:
    """Read raw tool observations back from the run's checkpoint."""
    if not run_id:
        return []
    try:
        graph = build_agent_graph(llm=None, tools=[], checkpointer=checkpointer)
        snapshot = await graph.aget_state({"configurable": {"thread_id": run_id}})
    except Exception:
        return []
    values = snapshot.values if snapshot else None
    if not values:
        return []
    return [str(x) for x in (values.get("observations") or [])]


async def evaluate_suite_async(
    *,
    suite: Literal["all", "agent_eval", "bad_cases"] = "all",
    mode: Literal["offline", "live"] = "offline",
    use_judge: bool = True,
    judge_llm: Any = None,
    live_llm: Any = None,
) -> dict[str, Any]:
    cases: list[tuple[str, dict[str, Any]]] = []
    if suite in ("all", "agent_eval"):
        for c in load_jsonl(DATASETS_DIR / "agent_eval.jsonl"):
            cases.append(("agent_eval", c))
    if suite in ("all", "bad_cases"):
        for c in load_jsonl(DATASETS_DIR / "bad_cases.jsonl"):
            cases.append(("bad_cases", c))

    heur_judge = HeuristicJudge()
    llm_judge = LLMJudge(judge_llm, fallback=heur_judge) if judge_llm is not None else None
    judge_kind = "llm" if llm_judge is not None else "heuristic"

    results: list[dict[str, Any]] = []
    by_category: dict[str, dict[str, Any]] = {}

    async with _eval_runtime(mode, live_llm) as runtime:
        for src_suite, case in cases:
            raw_out = await _run_case(case, runtime)
            rule_res = evaluate_rules(case, raw_out, mode=mode)
            if use_judge and llm_judge is not None:
                verdict = await llm_judge.score(case, raw_out, mode=mode)
            else:
                verdict = heur_judge.score(case, raw_out, mode=mode)

            cat = str(case.get("category") or "general")
            bucket = by_category.setdefault(cat, {"total": 0, "passed": 0, "scores": []})
            bucket["total"] += 1
            if verdict.passed and rule_res["passed"]:
                bucket["passed"] += 1
            bucket["scores"].append(verdict.overall_score)

            results.append(
                {
                    "id": case.get("id"),
                    "suite": src_suite,
                    "category": cat,
                    "passed": bool(verdict.passed and rule_res["passed"]),
                    "rule_failures": rule_res["failures"],
                    "judge": verdict.model_dump(),
                    "status": raw_out.get("status"),
                    "elapsed_ms": raw_out.get("elapsed_ms", 0),
                    "total_tokens": (raw_out.get("token_usage") or {}).get("total_tokens", 0),
                }
            )

    total = len(results)
    passed_count = sum(1 for r in results if r["passed"])
    avg_score = (
        round(sum(r["judge"]["overall_score"] for r in results) / total, 3) if total else 0.0
    )

    cat_summary = {
        cat: {
            "total": info["total"],
            "passed": info["passed"],
            "pass_rate": round(info["passed"] / max(1, info["total"]), 4),
            "avg_score": round(sum(info["scores"]) / max(1, len(info["scores"])), 3),
        }
        for cat, info in by_category.items()
    }

    return {
        "suite": suite,
        "mode": mode,
        "judge_kind": judge_kind,
        "total": total,
        "passed": passed_count,
        "failed": total - passed_count,
        "pass_rate": round(passed_count / max(1, total), 4),
        "avg_judge_score": avg_score,
        "by_category": cat_summary,
        "failures": [r for r in results if not r["passed"]],
        "results": results,
    }


def evaluate_suite(
    *,
    suite: Literal["all", "agent_eval", "bad_cases"] = "all",
    mode: Literal["offline", "live"] = "offline",
    use_judge: bool = True,
    judge_llm: Any = None,
    live_llm: Any = None,
) -> dict[str, Any]:
    return asyncio.run(
        evaluate_suite_async(
            suite=suite,
            mode=mode,
            use_judge=use_judge,
            judge_llm=judge_llm,
            live_llm=live_llm,
        )
    )


def render_eval_markdown(report: dict[str, Any]) -> str:
    judge_kind = str(report.get("judge_kind") or "heuristic")
    if judge_kind == "heuristic":
        judge_note = (
            "- Judge：**规则断言**（HeuristicJudge，离线零 LLM）。分数上限为 "
            f"{HeuristicJudge.MAX_DIMENSION_SCORE}/5，代表「规则可检查的项无违规」，"
            "**不代表回答质量**；质量评分需用 `--judge llm`。"
        )
    else:
        judge_note = "- Judge：**LLM-as-a-Judge**（LLMJudge，真实模型评分）。"
    lines = [
        f"# Weekend Radar Agent 评测报告（suite={report['suite']}, mode={report['mode']}）",
        "",
        f"- 总用例数：{report['total']} · 通过：{report['passed']} · 失败：{report['failed']}",
        f"- 总体通过率：{report['pass_rate'] * 100:.1f}% · Judge 平均分：{report['avg_judge_score']:.2f} / 5.0",
        judge_note,
        "",
        "| 分类 | 用例数 | 通过数 | 通过率 | Judge 均分 |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for cat, info in report.get("by_category", {}).items():
        lines.append(
            f"| {cat} | {info['total']} | {info['passed']} | {info['pass_rate'] * 100:.1f}% | {info['avg_score']:.2f} |"
        )
    if report.get("failures"):
        lines.append("")
        lines.append("## 失败用例明细")
        for f in report["failures"]:
            if f.get("rule_failures"):
                reason = ", ".join(f["rule_failures"])
            else:
                judge = f.get("judge") or {}
                jscore = float(judge.get("overall_score") or 0.0)
                jrat = str(judge.get("rationale") or "未达通过标准")
                reason = f"Judge 未通过 ({jscore:.2f}): {jrat}"
            lines.append(f"- `{f['id']}` ({f['category']}): {reason}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Weekend Radar Agent evaluation suite")
    parser.add_argument("--suite", choices=["all", "agent_eval", "bad_cases"], default="all")
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    parser.add_argument(
        "--judge",
        choices=["heuristic", "llm"],
        default="heuristic",
        help="heuristic=零 LLM 规则断言（分数不代表质量）；llm=真实模型 LLM-as-a-Judge",
    )
    parser.add_argument("--no-judge", action="store_true")
    parser.add_argument("--markdown", action="store_true")
    parser.add_argument("--output", type=str, default="")
    parser.add_argument("--min-pass-rate", type=float, default=None)
    args = parser.parse_args(argv)

    judge_llm = None
    if args.judge == "llm" and not args.no_judge:
        settings = load_agent_settings()
        if settings.needs_api_key:
            print(
                "错误：--judge llm 需要可用的 LLM 网关密钥（config.local.ini 或 RADAR_LLM_KEY）。",
                file=sys.stderr,
            )
            return 2
        judge_llm = create_chat_model(settings)

    report = evaluate_suite(
        suite=args.suite,
        mode=args.mode,
        use_judge=not args.no_judge,
        judge_llm=judge_llm,
    )
    rendered = render_eval_markdown(report) if args.markdown else json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(rendered, encoding="utf-8")
    else:
        print(rendered if args.markdown else render_eval_markdown(report))
    if args.min_pass_rate is not None:
        return 0 if report["pass_rate"] >= args.min_pass_rate else 1
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
