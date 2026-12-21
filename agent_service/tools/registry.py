from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Literal, Optional

import httpx
from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, Field

from .errors import ToolExecutionError, request_with_retry
from ..runtime.sandbox import run_sandboxed_python
from ..runtime.tot_planner import plan_tot_itinerary_from_events, propose_branches_with_llm

logger = logging.getLogger(__name__)


class SearchEventsInput(BaseModel):
    city: str = Field(default="北京", description="城市名称，例如：北京、上海、深圳")
    keyword: Optional[str] = Field(default=None, description="搜索关键词，例如：漫展、市集、AI、摄影")
    is_free: Optional[bool] = Field(default=None, description="是否只看免费活动")
    district: Optional[str] = Field(default=None, description="城区名称，例如：朝阳、海淀、南山")
    category: Optional[str] = Field(default=None, description="活动大类，如 exhibition / salon / expo")
    price_tier: Optional[str] = Field(default=None, description="价格档位过滤")
    limit: int = Field(default=8, ge=1, le=15, description="返回数量上限，建议 5-10")


class SemanticSearchEventsInput(BaseModel):
    query: str = Field(
        ...,
        description="自然语言语义检索需求，例如：雨天安静文艺看展、适合拍照打卡的小众市集、AI开发者线下交流",
    )
    city: str = Field(default="北京", description="城市名称，例如：北京、上海、深圳")
    district: Optional[str] = Field(default=None, description="可选城区过滤，例如：朝阳区、海淀区")
    is_free: Optional[bool] = Field(default=None, description="是否只看免费活动")
    limit: int = Field(default=6, ge=1, le=12, description="返回数量上限，建议 4-8")


class CityOverviewInput(BaseModel):
    city: str = Field(default="北京", description="城市名称，例如：北京、深圳")


class WeekendWeatherInput(BaseModel):
    city: str = Field(default="北京", description="城市名称，例如：北京、深圳")


class PlanWeekendComboInput(BaseModel):
    city: str = Field(default="北京", description="城市名称")
    day: Literal["auto", "sat", "sun"] = Field(
        default="auto", description="排期日期：auto=自动、sat=周六、sun=周日"
    )
    district: Optional[str] = Field(default=None, description="优先城区，不指定则自动同区优先")
    genre: Optional[str] = Field(default=None, description="偏好品类标签，不指定则综合推荐")


class PlanToTItineraryInput(BaseModel):
    city: str = Field(default="北京", description="目标城市名称，例如：北京、上海、深圳")
    days: int = Field(
        default=1,
        ge=1,
        le=3,
        description="规划天数：1=半日/单日（周六），2=周六+周日，3=周五晚+周六+周日",
    )
    district: Optional[str] = Field(default=None, description="优先城区，不指定则自动同区优先")
    is_free: Optional[bool] = Field(default=None, description="是否偏好免费活动")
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

    @tool(args_schema=SearchEventsInput)
    async def search_events(
        city: str = "北京",
        keyword: Optional[str] = None,
        is_free: Optional[bool] = None,
        district: Optional[str] = None,
        category: Optional[str] = None,
        price_tier: Optional[str] = None,
        limit: int = 8,
    ) -> str:
        """按城市、关键词、免费标记、城区或品类检索活跃的周末活动列表。"""
        params = _events_query_params(
            city,
            limit=max(1, min(int(limit), 15)),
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

        items = [_compact_event(x) for x in (data.get("items") or [])]
        return _dump_json(
            {
                "ok": True,
                "city": city,
                "total": data.get("total", len(items)),
                "returned": len(items),
                "items": items,
            }
        )

    @tool(args_schema=CityOverviewInput)
    async def get_city_overview(city: str = "北京") -> str:
        """获取指定城市的活动概览，包括活跃总量、各周末场次分组、临近截止活动和城区分布。"""
        try:
            data = await _request(
                "GET", "/api/events/grouped", tool_name="get_city_overview", params={"city": city}
            )
        except ToolExecutionError as err:
            return err.to_json()

        weekends = []
        for wk in (data.get("weekends") or [])[:3]:
            tw = wk.get("weather") or {}
            weekends.append(
                {
                    "label": wk.get("label", ""),
                    "dates": wk.get("dates") or [],
                    "count": wk.get("count", 0),
                    "weather_summary": tw.get("summary", "") if isinstance(tw, dict) else "",
                    "sample_items": [_compact_event(x) for x in (wk.get("items") or [])[:4]],
                }
            )

        urgent = [_compact_event(x) for x in (data.get("urgent") or [])[:5]]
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
        city: str = "北京",
        day: Literal["auto", "sat", "sun"] = "auto",
        district: Optional[str] = None,
        genre: Optional[str] = None,
    ) -> str:
        """为指定城市规划同区顺路的周末半日/一日活动组合行程，包含时间段、场馆、预算和天气提示。"""
        body: dict[str, Any] = {"city": city, "day": day}
        if district:
            body["district"] = district
        if genre:
            body["genre"] = genre

        try:
            data = await _request(
                "POST", "/api/plan/combo", tool_name="plan_weekend_combo", json_body=body
            )
        except ToolExecutionError as err:
            return err.to_json()

        items = []
        for it in (data.get("items") or [])[:5]:
            sd = str(it.get("start_date") or "")
            ed = str(it.get("end_date") or "")
            items.append(
                {
                    "slot": it.get("slot") or "",
                    "name": it.get("name") or "",
                    "date": sd if not ed or ed == sd else f"{sd}~{ed}",
                    "district": it.get("district") or "",
                    "venue": it.get("venue") or "",
                    "price": it.get("price") or "",
                    "genre_label": it.get("genre_label") or "",
                    "indoor": it.get("indoor"),
                    "url": it.get("url") or "",
                }
            )

        return _dump_json(
            {
                "ok": True,
                "city": data.get("city", city),
                "date_label": data.get("date_label", ""),
                "district_note": data.get("district_note", ""),
                "weather_summary": data.get("weather_summary", ""),
                "weather_tip": data.get("weather_tip", ""),
                "budget_hint": data.get("budget_hint", ""),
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
        query: str,
        city: str = "北京",
        district: Optional[str] = None,
        is_free: Optional[bool] = None,
        limit: int = 6,
    ) -> str:
        """【Agentic RAG 语义混合检索】结合向量检索、BM25 混合召回、重排与用户画像个性化，理解口语化/模糊/氛围类活动诉求（如“雨天安静文艺去处”“适合拍照打卡”“符合我偏好的周末活动”）。"""
        index_store = (
            getattr(getattr(rag_pipeline, "retriever", None), "index_store", None)
            if rag_pipeline is not None
            else None
        )
        fallback_reason = "index_empty"
        if index_store is not None and index_store.count_docs() > 0:
            await _ensure_index_fresh(index_store)
            try:
                res = await rag_pipeline.search(
                    query=query,
                    city=city,
                    district=district,
                    is_free=is_free,
                    user_id=user_id,
                    top_k=max(1, min(int(limit), 12)),
                    use_personalization=True,
                )
                return _dump_json(res)
            except Exception as exc:
                fallback_reason = "rag_error"
                logger.warning("语义检索失败，回退到关键词接口：%s", exc, exc_info=True)

        # 索引未就绪或检索异常时自动回退至结构化接口
        params = _events_query_params(
            city,
            limit=max(1, min(int(limit), 12)),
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

        items = [_compact_event(x) for x in (data.get("items") or [])]
        return _dump_json(
            {
                "ok": True,
                "city": city,
                "query": query,
                "total": data.get("total", len(items)),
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
        city: str = "北京",
        days: int = 1,
        district: Optional[str] = None,
        is_free: Optional[bool] = None,
        prefer_indoor: bool = False,
        theme: Optional[str] = None,
    ) -> str:
        """【Plan-and-Execute + 轻量 ToT 束搜索】展开多条周末行程候选路径（同区极近顺路 / 全室内避雨 / 高性价比多元），结合天气与 GraphRAG 顺路边评分剪枝，输出最优方案与备选对比。"""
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
                    top_k=18,
                    use_personalization=True,
                )
                events = list(rag_res.get("items") or [])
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
                events = list(ev_data.get("items") or [])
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
            prefer_district=district or "",
            prefer_free=bool(is_free is True),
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
