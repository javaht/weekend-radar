from __future__ import annotations

import json
from typing import Any, Literal, Optional

import httpx
from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, Field


class SearchEventsInput(BaseModel):
    city: str = Field(default="北京", description="城市名称，例如：北京、上海、深圳")
    keyword: Optional[str] = Field(default=None, description="搜索关键词，例如：漫展、市集、AI、摄影")
    is_free: Optional[bool] = Field(default=None, description="是否只看免费活动")
    district: Optional[str] = Field(default=None, description="城区名称，例如：朝阳、海淀、南山")
    category: Optional[str] = Field(default=None, description="活动大类，如 exhibition / salon / expo")
    price_tier: Optional[str] = Field(default=None, description="价格档位过滤")
    limit: int = Field(default=8, ge=1, le=15, description="返回数量上限，建议 5-10")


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


def summarize_tool_observation(tool_name: str, raw_output: str) -> str:
    """Create a short Chinese 1-line summary for UI ReAct trace display."""
    try:
        data = json.loads(raw_output)
    except Exception:
        snippet = raw_output.strip().replace("\n", " ")
        return snippet[:100] + ("..." if len(snippet) > 100 else "")

    if isinstance(data, dict) and data.get("error"):
        return f"调用返回异常：{data['error']}"

    if tool_name == "search_events":
        total = data.get("total", 0)
        returned = data.get("returned", 0)
        return f"匹配到 {total} 条活动，返回前 {returned} 条"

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

    return "工具执行完成"


def build_radar_tools(
    radar_api_base: str = "http://127.0.0.1:8000",
    client: httpx.AsyncClient | None = None,
    write_token: str | None = None,
) -> list[BaseTool]:
    """Build LangChain @tool functions backed by the local Weekend Radar HTTP API."""
    base = radar_api_base.rstrip("/")

    async def _request(
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        is_write: bool = False,
    ) -> dict[str, Any]:
        url = f"{base}{path}"
        headers: dict[str, str] = {}
        if is_write and write_token:
            headers["X-Radar-token"] = write_token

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
        params: dict[str, Any] = {
            "city": city,
            "status": "active",
            "limit": max(1, min(int(limit), 15)),
        }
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

        try:
            data = await _request("GET", "/api/events", params=params)
        except Exception as exc:
            return _dump_json({"error": f"查询活动失败: {exc}"})

        items = [_compact_event(x) for x in (data.get("items") or [])]
        return _dump_json(
            {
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
            data = await _request("GET", "/api/events/grouped", params={"city": city})
        except Exception as exc:
            return _dump_json({"error": f"获取城市概览失败: {exc}"})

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
            data = await _request("GET", "/api/weather", params={"city": city})
        except Exception as exc:
            return _dump_json({"error": f"查询天气失败: {exc}"})

        raw_days = data.get("days") or {}
        compact_days = {}
        if isinstance(raw_days, dict):
            for k in sorted(raw_days.keys())[:5]:
                compact_days[k] = raw_days[k]

        return _dump_json(
            {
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
            data = await _request("POST", "/api/plan/combo", json_body=body)
        except Exception as exc:
            return _dump_json({"error": f"生成周末行程失败: {exc}"})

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
        """【受控写操作】在任务中控触发一次城市活动采集任务。仅当用户明确要求采集/刷新某城市数据或库中暂无该城市活动且用户希望采集时调用。"""
        body = {"city": city, "dry_run": dry_run, "force_push": False}
        try:
            data = await _request("POST", "/api/radar/run", json_body=body, is_write=True)
            return _dump_json(data)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 409:
                return _dump_json({"error": "当前已有正在运行的后台任务，请稍候再试。"})
            detail = exc.response.text[:200]
            return _dump_json({"error": f"触发采集失败 (HTTP {exc.response.status_code}): {detail}"})
        except Exception as exc:
            return _dump_json({"error": f"触发采集失败: {exc}"})

    @tool(args_schema=SendWeekendDigestInput)
    async def send_weekend_digest(
        city: str = "北京", dry_run: bool = True, refresh: bool = False
    ) -> str:
        """【受控写操作】在任务中控触发本周末精选速览任务（dry_run=false 时会向外部渠道发送推送）。仅当用户明确要求执行周末精选或发推送时调用。"""
        body = {"city": city, "dry_run": dry_run, "refresh": refresh}
        try:
            data = await _request("POST", "/api/radar/digest", json_body=body, is_write=True)
            return _dump_json(data)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 409:
                return _dump_json({"error": "当前已有正在运行的后台任务，请稍候再试。"})
            detail = exc.response.text[:200]
            return _dump_json({"error": f"触发周末精选失败 (HTTP {exc.response.status_code}): {detail}"})
        except Exception as exc:
            return _dump_json({"error": f"触发周末精选失败: {exc}"})

    return [
        search_events,
        get_city_overview,
        get_weekend_weather,
        plan_weekend_combo,
        trigger_city_crawl,
        send_weekend_digest,
    ]
