from __future__ import annotations

import asyncio
import json
import logging
from datetime import date
from typing import Any, Literal, Optional

import httpx
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, Field

from .errors import ToolExecutionError, request_with_retry
from ..location import _strip_district_suffix
from ..runtime.sandbox import run_sandboxed_python
from ..runtime.tot_planner import (
    itinerary_candidates,
    plan_tot_itinerary_from_events,
    propose_branches_with_llm,
    public_itinerary_event,
    ticket_total_upper_yuan,
    weekend_slots,
)

logger = logging.getLogger(__name__)


class _EventInput(BaseModel):
    city: str = Field(default="北京", description="目标城市名称，例如：北京、上海、深圳")
    district: Optional[str] = Field(default=None, description="限定城区（如朝阳区），不指定则全城")
    is_free: Optional[bool] = Field(default=None, description="true=只要免费，false=只要收费，不限则省略")
    prefer_district: Optional[str] = Field(default=None, description="优先但不限于该城区")
    prefer_free: bool = Field(default=False, description="优先免费，允许付费备选")


class _SearchWindow(_EventInput):
    day: Optional[Literal["sat", "sun"]] = Field(default=None, description="仅限本周六或周日；未指定则不限制日期")
    max_budget: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False, description="单人单场门票上限（元）")


class SearchEventsInput(_SearchWindow):
    keyword: Optional[str] = Field(default=None, description="搜索关键词，例如：漫展、市集、AI、摄影")
    category: Optional[str] = Field(default=None, description="活动大类，如 exhibition / salon / expo")
    price_tier: Optional[str] = Field(default=None, description="价格档位过滤")
    limit: int = Field(default=8, ge=1, le=15, description="返回数量上限，建议 5-10")


class SemanticSearchEventsInput(_SearchWindow):
    query: str = Field(
        ...,
        description="自然语言语义检索需求，例如：雨天安静文艺看展、适合拍照打卡的小众市集、AI开发者线下交流",
    )
    limit: int = Field(default=6, ge=1, le=12, description="返回数量上限，建议 4-8")


class CityOverviewInput(_SearchWindow):
    """筛选仅影响样例活动，不改变全市统计。"""


class WeekendWeatherInput(BaseModel):
    city: str = Field(default="北京", description="城市名称，例如：北京、深圳")


class _ItineraryInput(_EventInput):
    day: Literal["auto", "sat", "sun"] = Field(
        default="auto", description="本周末排期：auto=自动，sat=仅周六，sun=仅周日。指定日期时只安排这一天"
    )
    period: Optional[Literal["上午", "下午"]] = Field(default=None, description="限定建议出行时段，非活动开场时间")
    ticket_limit: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False, description="每人每场门票上限（元），非全程总额")
    max_budget: Optional[float] = Field(
        default=None, ge=0, allow_inf_nan=False,
        description="每人全程门票总预算上限（元），不含餐饮交通；区间取最高价，排除价格上限未知的活动",
    )


class PlanWeekendComboInput(_ItineraryInput):
    genre: Optional[str] = Field(default=None, description="偏好品类标签，不指定则综合推荐")


class PlanToTItineraryInput(_ItineraryInput):
    days: int = Field(
        default=1,
        ge=1,
        le=3,
        description="day=auto 时：1=半日/单日，2=周六+周日，3=周五晚+周六+周日",
    )
    prefer_indoor: bool = Field(default=False, description="是否优先室内活动（如雨雪/寒冷天气）")
    theme: Optional[str] = Field(default=None, description="可选主题偏好，如：看展、市集、AI沙龙、亲子")


class RunPythonAnalysisInput(BaseModel):
    code: str = Field(
        ...,
        description=(
            "在隔离沙箱中执行的纯计算 Python 代码。可读取预注入的只读列表变量 EVENTS（含 name/district/price/is_free/category/date/venue），"
            "请将可 JSON 序列化的统计结果赋值给 RESULT 变量（支持 math/statistics/collections/re/itertools/datetime/json 等白名单库）。"
        ),
    )
    city: str = Field(default="北京", description="要加载活动样本数据的城市名称")
    keyword: Optional[str] = Field(default=None, description="可选关键词过滤，缩窄 EVENTS 范围")
    is_free: Optional[bool] = Field(default=None, description="可选是否仅加载免费活动")
    limit: int = Field(default=60, ge=1, le=200, description="加载到 EVENTS 的活动上限")


class HandoffToAgentInput(BaseModel):
    target_agent: Literal["discovery", "planner", "ops"] = Field(
        ...,
        description="目标专家智能体：discovery（活动发现/统计）、planner（行程规划/天气）、ops（采集与推送运维）",
    )
    reason: str = Field(..., description="转交原因，一句话说明需要目标专家处理的子任务")
    context_note: str = Field(default="", description="传递给目标专家的简短上下文或关键发现")


class TriggerCityCrawlInput(BaseModel):
    city: str = Field(default="北京", description="要采集活动数据的目标城市，例如：北京、上海、深圳")
    dry_run: bool = Field(
        default=True,
        description="是否仅试跑（true=抓取并更新本地分析但不外发推送；false=正常执行并按配置推送）",
    )


class SendWeekendDigestInput(BaseModel):
    city: str = Field(default="北京", description="目标城市名称")
    dry_run: bool = Field(
        default=True,
        description="是否试跑（true=仅生成速览报告不外发推送；false=真实推送到已配置的渠道）",
    )
    refresh: bool = Field(
        default=False,
        description="是否顺带刷新城市活动数据",
    )


class RequestUserLocationInput(BaseModel):
    reason: str = Field(
        default="为了推荐离你更近的周末活动与同区顺路行程，需要确认你当前所在城区或位置。",
        description="向用户解释为何需要位置的一句话说明",
    )
    city: Optional[str] = Field(default=None, description="当前目标城市名称")


class ClarificationOptionInput(BaseModel):
    label: str = Field(..., description="选项展示标题，简短清晰，如：室内看展 / 美术馆")
    description: Optional[str] = Field(default=None, description="一句话补充说明，可选")
    value: Optional[str] = Field(default=None, description="可选值，缺省等同 label")


class AskUserClarificationInput(BaseModel):
    question: str = Field(..., description="向用户提出的主问题，简明口语化")
    reason: Optional[str] = Field(
        default=None,
        description="为什么需要补充该信息的一句话说明，可选",
    )
    options: list[ClarificationOptionInput] = Field(
        default_factory=list,
        description="提供 2-5 个快捷选项，方便用户直接点选",
    )
    allow_multiple: bool = Field(
        default=False,
        description="是否允许用户多选",
    )
    allow_custom_input: bool = Field(
        default=True,
        description="是否同时允许用户自由输入自定义偏好",
    )
    input_placeholder: str = Field(
        default="或直接输入你的具体想法...",
        description="自定义输入框的提示语",
    )


def _event_feedback(config: RunnableConfig) -> dict[str, str]:
    return config.get("configurable", {}).get("event_feedback") or {}


def _visible_events(items: list[dict[str, Any]], config: RunnableConfig) -> list[dict[str, Any]]:
    feedback = _event_feedback(config)
    return [ev for ev in items if feedback.get(str(ev.get("id") or ev.get("event_id"))) != "hidden"]


def _compact_event(item: dict[str, Any]) -> dict[str, Any]:
    start_d = str(item.get("start_date") or "")
    end_d = str(item.get("end_date") or "")
    date_str = start_d if not end_d or end_d == start_d else f"{start_d}~{end_d}"
    return {
        "id": item.get("id"),
        "name": item.get("name") or "",
        "date": date_str,
        "district": item.get("district") or "",
        "venue": item.get("venue") or "",
        "price": item.get("price_text") or ("免费" if item.get("is_free") else ""),
        "is_free": item.get("is_free"),
        "category": item.get("category") or "",
        "genre": item.get("genre") or "",
        "genre_label": item.get("genre_label") or "",
        "deadline": item.get("deadline") or "",
        "url": item.get("url") or "",
        "ai_comment": item.get("ai_comment") or "",
    }


def _dump_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _events_query_params(
    city: str,
    *,
    limit: int,
    keyword: Optional[str] = None,
    is_free: Optional[bool] = None,
    district: Optional[str] = None,
    category: Optional[str] = None,
    price_tier: Optional[str] = None,
) -> dict[str, Any]:
    """Build the GET /api/events query for Rust's EventsQuery.

    Single place that knows the contract (keyword + true/false bools); every tool calling
    /api/events must go through it so the two services cannot drift apart again.
    """
    params: dict[str, Any] = {"city": city, "status": "active", "limit": limit}
    if keyword:
        params["keyword"] = keyword
    if is_free is not None:
        params["is_free"] = "true" if is_free else "false"
    if district:
        params["district"] = district
    if category:
        params["category"] = category
    if price_tier:
        params["price_tier"] = price_tier
    return params


async def _ensure_index_fresh(index_store: Any) -> None:
    """Incrementally refresh the retrieval index when its source DB changed; keep serving on failure."""
    ensure = getattr(index_store, "ensure_fresh", None)
    if ensure is None:
        return
    try:
        await ensure()
    except Exception:
        logger.warning("检索索引增量刷新失败，沿用现有索引", exc_info=True)


def summarize_tool_observation(tool_name: str, raw_output: str) -> str:
    """Create a short Chinese 1-line summary for UI ReAct trace display."""
    try:
        data = json.loads(raw_output)
    except Exception:
        snippet = raw_output.strip().replace("\n", " ")
        return snippet[:100] + ("..." if len(snippet) > 100 else "")

    if isinstance(data, dict) and (data.get("error") or data.get("ok") is False):
        code = str(data.get("error_code") or "").strip()
        msg = str(data.get("error") or "执行异常").strip()
        if code:
            return f"调用失败 [{code}]：{msg}"
        return f"调用返回异常：{msg}"

    if tool_name == "search_events":
        total = data.get("total", 0)
        returned = data.get("returned", 0)
        return f"匹配到 {total} 条活动，返回前 {returned} 条"

    if tool_name == "semantic_search_events":
        returned = data.get("returned", 0)
        rag_trace = data.get("rag_trace") or {}
        tags: list[str] = []
        if rag_trace.get("personalized"):
            tags.append("个性化")
        if rag_trace.get("used_fallback"):
            tags.append("放宽自修正")
        suffix = f"（{' · '.join(tags)}）" if tags else ""
        return f"语义混合检索返回 {returned} 条高相关活动{suffix}"

    if tool_name == "get_city_overview":
        city = data.get("city", "")
        total = data.get("total_active", 0)
        weekends = len(data.get("weekends", []))
        urgent = len(data.get("urgent", []))
        return f"{city} 活跃活动 {total} 条，覆盖 {weekends} 个周末分组，临近截止 {urgent} 条"

    if tool_name == "get_weekend_weather":
        tw = data.get("this_weekend") or {}
        summary = tw.get("summary") or ""
        if summary:
            return f"本周末天气：{summary}"
        return "已获取周末天气数据" if data.get("available") else "暂无该城市天气数据"

    if tool_name == "plan_weekend_combo":
        items = data.get("items") or []
        date_label = data.get("date_label") or ""
        budget = data.get("budget_hint") or ""
        return f"生成 {len(items)} 站顺路行程（{date_label} {budget}）".strip()

    if tool_name == "plan_tot_itinerary":
        stats = data.get("tree_stats") or {}
        best = data.get("best_branch") or {}
        alts = data.get("alternatives") or []
        return (
            f"ToT 束搜索探索 {stats.get('explored_nodes', 0)} 节点，"
            f"选出最优方案「{best.get('label', '最优路线')}」({best.get('total_score', 0)}分)，"
            f"对比 {len(alts)} 条备选/剪枝路线"
        )

    if tool_name == "trigger_city_crawl":
        city = data.get("city") or ""
        dry = "试跑" if data.get("dry_run") else "正式"
        msg = data.get("message") or "采集任务已触发"
        return f"{msg}（{city} · {dry}）"

    if tool_name == "send_weekend_digest":
        city = data.get("city") or ""
        dry = "试跑" if data.get("dry_run") else "正式推送"
        msg = data.get("message") or "周末精选任务已触发"
        return f"{msg}（{city} · {dry}）"

    if tool_name == "request_user_location":
        if data.get("granted"):
            lbl = data.get("label") or data.get("district") or data.get("area") or "已授权"
            return f"已获取位置：{lbl}"
        return "用户暂不提供位置，按全城推荐"

    if tool_name == "ask_user_clarification":
        if data.get("answered"):
            summary = str(data.get("summary") or "").strip()
            return f"用户已补充：{summary}" if summary else "用户已补充需求"
        return "用户跳过补充，按综合推荐"

    if tool_name == "run_python_analysis":
        ev_cnt = data.get("event_count", 0)
        ms = data.get("elapsed_ms", 0)
        return f"沙箱计算完成（样本 {ev_cnt} 条，耗时 {ms}ms）"

    if tool_name == "handoff_to_agent":
        target = str(data.get("target_agent") or "")
        reason = str(data.get("reason") or "")
        return f"已交接至 {target} 专家：{reason}" if reason else f"已交接至 {target} 专家"

    return "工具执行完成"


def build_radar_tools(
    radar_api_base: str = "http://127.0.0.1:8000",
    client: httpx.AsyncClient | None = None,
    write_token: str | None = None,
    rag_pipeline: Optional[Any] = None,
    user_id: str = "default",
    circuit_breaker: Optional[Any] = None,
    planner_llm: Optional[Any] = None,
    reference_date: Optional[date] = None,
) -> list[BaseTool]:
    """Build LangChain @tool functions backed by the local Weekend Radar HTTP API.

    ``planner_llm`` lets the ToT planner ask the model for extra itinerary strategies;
    without it the planner uses only its built-in strategies.
    """
    base = radar_api_base.rstrip("/")

    async def _request(
        method: str,
        path: str,
        *,
        tool_name: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        is_write: bool = False,
    ) -> dict[str, Any]:
        url = f"{base}{path}"
        headers: dict[str, str] = {}
        if is_write and write_token:
            headers["X-Radar-token"] = write_token

        async def _do() -> dict[str, Any]:
            if client is not None:
                resp = await client.request(
                    method, url, params=params, json=json_body, headers=headers or None
                )
                resp.raise_for_status()
                return resp.json()
            async with httpx.AsyncClient(trust_env=False, timeout=15.0) as local_client:
                resp = await local_client.request(
                    method, url, params=params, json=json_body, headers=headers or None
                )
                resp.raise_for_status()
                return resp.json()

        # 只读工具对瞬时超时/5xx 自动退避重试 1 次；写工具严禁自动重试以防重复副作用
        return await request_with_retry(
            _do,
            max_retries=1,
            base_delay=0.25,
            allow_retry=not is_write,
            tool_name=tool_name,
            circuit_breaker=circuit_breaker,
        )

    def _search_items(
        items: list[dict[str, Any]], *, city: str, district: Optional[str], is_free: Optional[bool],
        day: Optional[str], max_budget: Optional[float], prefer_district: Optional[str], prefer_free: bool,
    ) -> list[dict[str, Any]]:
        # Recheck even when semantic recall relaxed its filters. Preserve relevance order on ties.
        if not (day or district or is_free is not None or max_budget is not None or prefer_district or prefer_free):
            return items
        matches = itinerary_candidates(
            items, weekend_slots(1, day, reference_date) if day else None,
            city=city, district=district, is_free=is_free, max_budget=max_budget,
        )
        if prefer_district or prefer_free:
            area = _strip_district_suffix(prefer_district or "")
            matches.sort(key=lambda pair: (
                bool(area and _strip_district_suffix(pair[1]["district"]) == area)
                + bool(prefer_free and pair[1]["is_free"])
            ), reverse=True)
        return [item for item, _ in matches]

    @tool(args_schema=SearchEventsInput)
    async def search_events(
        config: RunnableConfig,
        city: str = "北京",
        keyword: Optional[str] = None,
        is_free: Optional[bool] = None,
        district: Optional[str] = None,
        category: Optional[str] = None,
        price_tier: Optional[str] = None,
        day: Optional[str] = None,
        max_budget: Optional[float] = None,
        prefer_district: Optional[str] = None,
        prefer_free: bool = False,
        limit: int = 8,
    ) -> str:
        """按城市、关键词、免费标记、城区或品类检索活跃的周末活动列表。"""
        params = _events_query_params(
            city,
            limit=60 if day or max_budget is not None or prefer_district or prefer_free else limit,
            keyword=keyword,
            is_free=is_free,
            district=district,
            category=category,
            price_tier=price_tier,
        )

        try:
            data = await _request("GET", "/api/events", tool_name="search_events", params=params)
        except ToolExecutionError as err:
            return err.to_json()

        matched = _search_items(
            _visible_events(data.get("items") or [], config), city=city, district=district, is_free=is_free,
            day=day, max_budget=max_budget, prefer_district=prefer_district, prefer_free=prefer_free,
        )
        items = [_compact_event(x) for x in matched[:limit]]
        return _dump_json(
            {
                "ok": True,
                "city": city,
                "total": len(matched) if day or max_budget is not None else data.get("total", len(matched)),
                "returned": len(items),
                "items": items,
            }
        )

    @tool(args_schema=CityOverviewInput)
    async def get_city_overview(
        config: RunnableConfig, city: str = "北京", district: Optional[str] = None,
        is_free: Optional[bool] = None, day: Optional[str] = None, max_budget: Optional[float] = None,
        prefer_district: Optional[str] = None, prefer_free: bool = False,
    ) -> str:
        """获取城市活跃总量、周末分组、临近截止活动与城区分布。条件只筛选推荐样例，不改变全市统计。"""
        try:
            data = await _request(
                "GET", "/api/events/grouped", tool_name="get_city_overview", params={"city": city}
            )
        except ToolExecutionError as err:
            return err.to_json()

        def samples(rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
            selected = _search_items(
                _visible_events(rows, config), city=city, district=district, is_free=is_free,
                day=day, max_budget=max_budget, prefer_district=prefer_district, prefer_free=prefer_free,
            )
            return [_compact_event(item) for item in selected[:limit]]

        weekends = []
        for wk in (data.get("weekends") or [])[:3]:
            tw = wk.get("weather") or {}
            weekends.append(
                {
                    "label": wk.get("label", ""),
                    "dates": wk.get("dates") or [],
                    "count": wk.get("count", 0),
                    "weather_summary": tw.get("summary", "") if isinstance(tw, dict) else "",
                    "sample_items": samples(wk.get("items") or [], 4),
                }
            )

        urgent = samples(data.get("urgent") or [], 5)
        return _dump_json(
            {
                "ok": True,
                "city": data.get("city", city),
                "has_data": data.get("has_data", True),
                "today": data.get("today", ""),
                "window_days": data.get("window_days", 15),
                "total_active": data.get("total_active", 0),
                "districts": (data.get("districts") or [])[:8],
                "weekends": weekends,
                "urgent": urgent,
            }
        )

    @tool(args_schema=WeekendWeatherInput)
    async def get_weekend_weather(city: str = "北京") -> str:
        """获取指定城市未来几日与本周末的天气预报、温度区间、降雨概率和室内外出行建议。"""
        try:
            data = await _request(
                "GET", "/api/weather", tool_name="get_weekend_weather", params={"city": city}
            )
        except ToolExecutionError as err:
            return err.to_json()

        raw_days = data.get("days") or {}
        compact_days = {}
        if isinstance(raw_days, dict):
            for k in sorted(raw_days.keys())[:5]:
                compact_days[k] = raw_days[k]

        return _dump_json(
            {
                "ok": True,
                "available": bool(data.get("available")),
                "city": data.get("city", city),
                "this_weekend": data.get("this_weekend"),
                "days": compact_days,
            }
        )

    @tool(args_schema=PlanWeekendComboInput)
    async def plan_weekend_combo(
        config: RunnableConfig,
        city: str = "北京",
        day: Literal["auto", "sat", "sun"] = "auto",
        district: Optional[str] = None,
        genre: Optional[str] = None,
        period: Optional[Literal["上午", "下午"]] = None,
        ticket_limit: Optional[float] = None,
        prefer_district: Optional[str] = None,
        prefer_free: bool = False,
        is_free: Optional[bool] = None,
        max_budget: Optional[float] = None,
    ) -> str:
        """为指定城市规划同区顺路的周末半日/一日活动组合行程，包含时间段、场馆、预算和天气提示。"""
        body: dict[str, Any] = {"city": city, "day": day}
        if district or prefer_district:
            body["district"] = district or prefer_district
        if genre:
            body["genre"] = genre

        try:
            data = await _request(
                "POST", "/api/plan/combo", tool_name="plan_weekend_combo", json_body=body
            )
        except ToolExecutionError as err:
            return err.to_json()

        # Rust treats district as a preference, has no fee filters and can
        # return Sunday for an elapsed Saturday. Only keep an intact, valid combo.
        raw_items = data.get("items") or []
        chosen_day = data.get("day") or day
        slots = weekend_slots(1, chosen_day if day == "auto" else day, reference_date)
        matches = itinerary_candidates(
            _visible_events(raw_items, config), slots, city=city, district=district, is_free=is_free,
            max_budget=max_budget, ticket_limit=ticket_limit,
        )
        scheduled = next(
            (d for d, _ in slots if all(ev["start_date"] <= d <= ev["end_date"] for _, ev in matches)),
            None,
        )
        total = ticket_total_upper_yuan([ev for _, ev in matches])
        weather = data.get("weather_summary", "")
        if (
            matches and len(matches) == len(raw_items) and scheduled
            and (not period or all(period in str(raw.get("slot")) for raw, _ in matches))
            and (not prefer_free or total == 0)
            and (day == "auto" or chosen_day == day) and data.get("city", city) == city
            and (max_budget is None or (total is not None and total <= max_budget))
        ):
            items = [
                {
                    **public_itinerary_event(ev),
                    "slot": raw.get("slot", ""),
                    "scheduled_date": scheduled,
                    "genre_label": raw.get("genre_label", ""),
                    "indoor": raw.get("indoor"),
                }
                for raw, ev in matches
            ]
            date_label = data.get("date_label") or scheduled
            district_note = data.get("district_note", "")
            budget_hint = data.get("budget_hint", "")
        else:
            params = _events_query_params(city, limit=60, district=district, is_free=is_free)
            try:
                source = await _request("GET", "/api/events", tool_name="plan_weekend_combo", params=params)
            except ToolExecutionError as err:
                return err.to_json()
            events = _visible_events(source.get("items") or [], config)
            if genre and genre != "ALL":
                events = [ev for ev in events if ev.get("genre") == genre]
            plan = plan_tot_itinerary_from_events(
                events, city=city, day=day, today=reference_date, district=district,
                is_free=is_free, max_budget=max_budget, ticket_limit=ticket_limit, period=period,
                prefer_free=prefer_free, prefer_district=prefer_district or "",
                weather_summary=weather, graph_store=getattr(rag_pipeline, "graph_store", None),
            )
            best = plan["best_branch"]
            if not best:
                return _dump_json({"ok": False, "city": city, "items": [],
                                   "error_code": plan["error_code"], "error": plan["error"]})
            items = best["slots"]
            date_label = items[0]["scheduled_date"]
            district_note = " → ".join(dict.fromkeys(it["district"] for it in items if it["district"]))
            total = best["ticket_total_upper_yuan"]
            budget_hint = ""

        if not budget_hint or max_budget is not None:
            budget_hint = "票价待核实" if total is None else f"人均全程门票不超过 ¥{total:.2f}"
        return _dump_json(
            {
                "ok": True,
                "city": city,
                "ticket_total_upper_yuan": total,
                "date_label": date_label,
                "district_note": district_note,
                "weather_summary": weather,
                "weather_tip": data.get("weather_tip", ""),
                "budget_hint": budget_hint,
                "items": items,
            }
        )

    @tool(args_schema=TriggerCityCrawlInput)
    async def trigger_city_crawl(city: str = "北京", dry_run: bool = True) -> str:
        """【受控写操作】在任务中控触发一次城市活动采集任务。仅当用户明确要求采集/更新某城市数据或库中暂无该城市活动且用户希望采集时调用。"""
        body = {"city": city, "dry_run": dry_run, "force_push": False}
        try:
            data = await _request(
                "POST",
                "/api/radar/run",
                tool_name="trigger_city_crawl",
                json_body=body,
                is_write=True,
            )
            data.setdefault("ok", True)
            return _dump_json(data)
        except ToolExecutionError as err:
            return err.to_json()

    @tool(args_schema=SendWeekendDigestInput)
    async def send_weekend_digest(
        city: str = "北京", dry_run: bool = True, refresh: bool = False
    ) -> str:
        """【受控写操作】在任务中控触发本周末精选速览任务（dry_run=false 时会向外部渠道发送推送）。仅当用户明确要求执行周末精选或发推送时调用。"""
        body = {"city": city, "dry_run": dry_run, "refresh": refresh}
        try:
            data = await _request(
                "POST",
                "/api/radar/digest",
                tool_name="send_weekend_digest",
                json_body=body,
                is_write=True,
            )
            data.setdefault("ok", True)
            return _dump_json(data)
        except ToolExecutionError as err:
            return err.to_json()

    @tool(args_schema=RequestUserLocationInput)
    async def request_user_location(
        reason: str = "为了推荐离你更近的周末活动与同区顺路行程，需要确认你当前所在城区或位置。",
        city: Optional[str] = None,
    ) -> str:
        """【人机交互弹窗】向用户申请获取位置/所在城区。仅当用户询问“附近/周边/离我近”或“帮我规划顺路行程”且上下文尚未提供用户位置与城区时调用。"""
        return _dump_json(
            {
                "ok": True,
                "interactive": True,
                "kind": "location_request",
                "reason": reason,
                "city": city or "",
            }
        )

    @tool(args_schema=AskUserClarificationInput)
    async def ask_user_clarification(
        question: str,
        reason: Optional[str] = None,
        options: list[ClarificationOptionInput] | None = None,
        allow_multiple: bool = False,
        allow_custom_input: bool = True,
        input_placeholder: str = "或直接输入你的具体想法...",
    ) -> str:
        """【人机交互弹窗】当用户需求过于宽泛或缺少关键偏好（品类、预算、室内外等）时，主动弹窗向用户提供选项并支持自由输入补充需求。"""
        return _dump_json(
            {
                "ok": True,
                "interactive": True,
                "kind": "clarification",
                "question": question,
                "reason": reason or "",
                "options": [
                    opt.model_dump() if hasattr(opt, "model_dump") else dict(opt)
                    for opt in (options or [])
                ],
                "allow_multiple": allow_multiple,
                "allow_custom_input": allow_custom_input,
                "input_placeholder": input_placeholder,
            }
        )

    @tool(args_schema=SemanticSearchEventsInput)
    async def semantic_search_events(
        config: RunnableConfig,
        query: str,
        city: str = "北京",
        district: Optional[str] = None,
        is_free: Optional[bool] = None,
        day: Optional[str] = None,
        max_budget: Optional[float] = None,
        prefer_district: Optional[str] = None,
        prefer_free: bool = False,
        limit: int = 6,
    ) -> str:
        """【Agentic RAG 语义混合检索】结合向量检索、BM25 混合召回、重排与用户画像个性化，理解口语化/模糊/氛围类活动诉求（如“雨天安静文艺去处”“适合拍照打卡”“符合我偏好的周末活动”）。"""
        index_store = (
            getattr(getattr(rag_pipeline, "retriever", None), "index_store", None)
            if rag_pipeline is not None
            else None
        )
        fallback_reason = "index_empty"
        candidate_limit = max(limit * 3, 18) if day or max_budget is not None or prefer_district or prefer_free else limit
        if index_store is not None and index_store.count_docs() > 0:
            await _ensure_index_fresh(index_store)
            try:
                res = await rag_pipeline.search(
                    query=query,
                    city=city,
                    district=district,
                    is_free=is_free,
                    user_id=user_id,
                    event_feedback=_event_feedback(config),
                    top_k=candidate_limit,
                    use_personalization=True,
                )
                matched = _search_items(
                    res.get("items") or [], city=city, district=district, is_free=is_free,
                    day=day, max_budget=max_budget, prefer_district=prefer_district, prefer_free=prefer_free,
                )
                res["items"] = matched[:limit]
                res["returned"] = len(res["items"])
                trace = res.get("rag_trace") or {}
                if trace.get("relaxed_filters"):
                    trace["constraint_note"] = "已重新核对硬条件，仅保留匹配活动。" if matched else "放宽召回后仍没有符合全部硬条件的活动。"
                return _dump_json(res)
            except Exception as exc:
                fallback_reason = "rag_error"
                logger.warning("语义检索失败，回退到关键词接口：%s", exc, exc_info=True)

        # 索引未就绪或检索异常时自动回退至结构化接口
        params = _events_query_params(
            city,
            limit=candidate_limit,
            keyword=query,
            district=district,
            is_free=is_free,
        )
        try:
            data = await _request(
                "GET", "/api/events", tool_name="semantic_search_events", params=params
            )
        except ToolExecutionError as err:
            return err.to_json()

        matched = _search_items(
            _visible_events(data.get("items") or [], config), city=city, district=district, is_free=is_free,
            day=day, max_budget=max_budget, prefer_district=prefer_district, prefer_free=prefer_free,
        )
        items = [_compact_event(x) for x in matched[:limit]]
        return _dump_json(
            {
                "ok": True,
                "city": city,
                "query": query,
                "total": len(matched) if day or max_budget is not None else data.get("total", len(matched)),
                "returned": len(items),
                "items": items,
                "rag_trace": {
                    "used_fallback": True,
                    "fallback_reason": fallback_reason,
                    "personalized": False,
                },
            }
        )

    @tool(args_schema=PlanToTItineraryInput)
    async def plan_tot_itinerary(
        config: RunnableConfig,
        city: str = "北京",
        days: int = 1,
        day: Literal["auto", "sat", "sun"] = "auto",
        district: Optional[str] = None,
        is_free: Optional[bool] = None,
        max_budget: Optional[float] = None,
        period: Optional[Literal["上午", "下午"]] = None,
        ticket_limit: Optional[float] = None,
        prefer_district: Optional[str] = None,
        prefer_free: bool = False,
        prefer_indoor: bool = False,
        theme: Optional[str] = None,
    ) -> str:
        """结合日期、预算、天气与同区关联对比多条周末行程。时段为建议排期，不代表实际开场时间；同区不保证路程短。"""
        weather_summary = ""
        try:
            w_data = await _request(
                "GET", "/api/weather", tool_name="plan_tot_itinerary", params={"city": city}
            )
            tw = w_data.get("this_weekend") or {}
            if isinstance(tw, dict):
                weather_summary = str(tw.get("summary") or "")
        except ToolExecutionError as exc:
            logger.warning("行程规划取天气失败，按无天气约束继续规划：%s", exc)

        def eligible(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
            matches = itinerary_candidates(
                items, weekend_slots(days, day, reference_date, period), city=city, district=district,
                is_free=is_free, max_budget=max_budget, ticket_limit=ticket_limit,
            )
            return [raw for raw, _ in matches]

        events: list[dict[str, Any]] = []
        graph_store = getattr(rag_pipeline, "graph_store", None) if rag_pipeline is not None else None
        index_store = (
            getattr(getattr(rag_pipeline, "retriever", None), "index_store", None)
            if rag_pipeline is not None
            else None
        )
        if index_store is not None and index_store.count_docs() > 0:
            await _ensure_index_fresh(index_store)
            try:
                rag_res = await rag_pipeline.search(
                    query=theme or f"{city} 周末 展览 市集 演出 沙龙 活动",
                    city=city,
                    district=district,
                    is_free=is_free,
                    user_id=user_id,
                    event_feedback=_event_feedback(config),
                    top_k=18,
                    use_personalization=True,
                )
                events = eligible(rag_res.get("items") or [])
            except Exception as exc:
                logger.warning("行程规划检索失败，回退到结构化接口：%s", exc, exc_info=True)

        if not events:
            params = _events_query_params(
                city, limit=24, keyword=theme, district=district, is_free=is_free
            )
            try:
                ev_data = await _request(
                    "GET", "/api/events", tool_name="plan_tot_itinerary", params=params
                )
                events = eligible(_visible_events(ev_data.get("items") or [], config))
            except ToolExecutionError as err:
                return err.to_json()

        # The model proposes extra strategies from the user's theme and the real candidates.
        # Any failure here just leaves the built-in strategies in charge.
        extra_branches: list[dict[str, Any]] = []
        if planner_llm is not None and events:
            extra_branches = await propose_branches_with_llm(
                planner_llm,
                request_text=theme or f"{city} {days} 日周末行程",
                city=city,
                days=days,
                weather_summary=weather_summary,
                candidates=events,
            )

        plan = plan_tot_itinerary_from_events(
            events,
            city=city,
            days=days,
            day=day,
            today=reference_date,
            district=district,
            is_free=is_free,
            max_budget=max_budget,
            ticket_limit=ticket_limit,
            period=period,
            prefer_district=district or prefer_district or "",
            prefer_free=is_free is True or prefer_free,
            prefer_indoor=prefer_indoor,
            weather_summary=weather_summary,
            graph_store=graph_store,
            extra_branches=extra_branches,
            theme=theme or "",
        )
        return _dump_json(plan)

    @tool(args_schema=RunPythonAnalysisInput)
    async def run_python_analysis(
        code: str,
        city: str = "北京",
        keyword: Optional[str] = None,
        is_free: Optional[bool] = None,
        limit: int = 60,
    ) -> str:
        """在安全隔离的 Python 沙箱中对真实活动数据做统计、占比、均价与预算组合计算。"""
        params = _events_query_params(
            city, limit=min(max(limit, 1), 200), keyword=keyword, is_free=is_free
        )

        try:
            data = await _request(
                "GET", "/api/events", tool_name="run_python_analysis", params=params
            )
        except ToolExecutionError as err:
            # 取数失败就如实返回错误；在空样本上算出的「统计结果」会被模型当成真实数据
            return err.to_json()

        raw_items = data.get("items") or data.get("events") or []
        events_pool = (
            [_compact_event(it) for it in raw_items if isinstance(it, dict)]
            if isinstance(raw_items, list)
            else []
        )

        # 沙箱是同步子进程调用，放到线程里跑，避免阻塞事件循环上的其它 SSE 流
        res = await asyncio.to_thread(
            run_sandboxed_python,
            code,
            events=events_pool,
            context={"city": city, "event_count": len(events_pool)},
        )
        out = res.to_dict()
        out["city"] = city
        out["event_count"] = len(events_pool)
        return _dump_json(out)

    @tool(args_schema=HandoffToAgentInput)
    async def handoff_to_agent(
        target_agent: Literal["discovery", "planner", "ops"],
        reason: str,
        context_note: str = "",
    ) -> str:
        """将当前子任务交接给更合适的专家智能体（discovery / planner / ops）继续处理。"""
        return _dump_json(
            {
                "ok": True,
                "handoff": True,
                "target_agent": target_agent,
                "reason": reason,
                "context_note": context_note,
            }
        )

    return [
        search_events,
        semantic_search_events,
        get_city_overview,
        get_weekend_weather,
        plan_weekend_combo,
        plan_tot_itinerary,
        run_python_analysis,
        handoff_to_agent,
        trigger_city_crawl,
        send_weekend_digest,
        request_user_location,
        ask_user_clarification,
    ]
