from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any, Optional

import httpx

from .config import load_agent_settings
from .location import CITY_DISTRICTS
from .retrieval import (
    AgenticRAGPipeline,
    EventGraphStore,
    EventIndexStore,
    HyDEGenerator,
    HybridRetriever,
    create_embedding_provider,
    create_reranker,
)
from .runtime.tot_planner import plan_tot_itinerary_from_events

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = "2025-03-26"
SERVER_INFO = {"name": "weekend-radar-mcp", "version": "1.0.0"}

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "semantic_search_events",
        "description": "使用 Hybrid RAG（向量 + BM25 + RRF + 重排 + 弱召回 HyDE + 轻量 GraphRAG）语义搜索周末活动。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "用户活动诉求，例如：雨天安静文艺看展"},
                "city": {"type": "string", "default": "北京"},
                "district": {"type": "string"},
                "is_free": {"type": "boolean"},
                "limit": {"type": "integer", "default": 6, "minimum": 1, "maximum": 15},
            },
            "required": ["query"],
        },
    },
    {
        "name": "search_events",
        "description": "按关键词、城区、品类、是否免费等结构化条件检索本地活动库。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "default": "北京"},
                "keyword": {"type": "string"},
                "district": {"type": "string"},
                "is_free": {"type": "boolean"},
                "category": {"type": "string"},
                "limit": {"type": "integer", "default": 8, "minimum": 1, "maximum": 20},
            },
        },
    },
    {
        "name": "get_weekend_weather",
        "description": "查询指定城市本周末天气预报、气温区间与室内外出行建议。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "default": "北京"},
            },
        },
    },
    {
        "name": "plan_tot_itinerary",
        "description": "使用轻量 ToT 束搜索规划多时段/多日顺路周末行程，自动结合天气与 GraphRAG 顺路边并输出备选对比。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "default": "北京"},
                "days": {"type": "integer", "default": 1, "minimum": 1, "maximum": 3},
                "district": {"type": "string"},
                "is_free": {"type": "boolean"},
                "prefer_indoor": {"type": "boolean", "default": False},
                "theme": {"type": "string"},
            },
        },
    },
    {
        "name": "get_city_graph_summary",
        "description": "获取指定城市的轻量 GraphRAG 活动图谱社区概览（按区县+品类聚合、热门标签与顺路关联数）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "default": "北京"},
                "district": {"type": "string", "default": ""},
            },
        },
    },
]

MCP_RESOURCES: list[dict[str, Any]] = [
    {
        "uri": "radar://cities",
        "name": "支持城市与城区预设",
        "description": "Weekend Radar 支持的 13 个城市及主要城区列表。",
        "mimeType": "application/json",
    },
    {
        "uri": "radar://graph/北京",
        "name": "北京活动图谱概览",
        "description": "北京市活跃活动的 GraphRAG 商圈/品类聚合摘要。",
        "mimeType": "application/json",
    },
]

MCP_RESOURCE_TEMPLATES: list[dict[str, Any]] = [
    {
        "uriTemplate": "radar://graph/{city}",
        "name": "指定城市活动图谱概览",
        "description": "按城市动态读取 GraphRAG 活动图谱聚合摘要。",
        "mimeType": "application/json",
    }
]

MCP_PROMPTS: list[dict[str, Any]] = [
    {
        "name": "weekend_itinerary_planner",
        "description": "生成结合天气、预算与顺路关系的周末多时段行程规划提示词。",
        "arguments": [
            {"name": "city", "description": "目标城市，如 北京", "required": True},
            {"name": "days", "description": "天数（1/2/3）", "required": False},
            {"name": "preferences", "description": "偏好（如 免费、室内、看展、带娃）", "required": False},
        ],
    }
]


def _jsonrpc_ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_err(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": code, "message": message},
    }


class WeekendRadarMCPServer:
    """JSON-RPC 2.0 MCP server exposing Weekend Radar tools, resources, and prompts.

    Implements a **subset** of MCP ``2025-03-26`` — enough for Cursor / Claude /
    Antigravity to list and call tools, read resources and render prompts. It is NOT a full
    protocol implementation; the following are absent:

    - JSON-RPC batching (only single request objects are accepted)
    - protocol version negotiation in ``initialize`` (always answers ``2025-03-26``)
    - ``resources/subscribe``, ``resources/unsubscribe``, ``completion/complete``,
      ``logging/setLevel``
    - Streamable HTTP transport details: no ``GET /mcp`` SSE stream, no ``Mcp-Session-Id``,
      no ``DELETE`` session teardown, no ``Accept`` header validation
    - ``assert`` is used for some runtime invariants, so a malformed request raises rather
      than returning a JSON-RPC error in every case
    """

    def __init__(
        self,
        *,
        event_index: Optional[EventIndexStore] = None,
        graph_store: Optional[EventGraphStore] = None,
        rag_pipeline: Optional[AgenticRAGPipeline] = None,
        radar_api_base: Optional[str] = None,
        project_root: Optional[Path] = None,
    ) -> None:
        self.project_root = project_root or Path(__file__).resolve().parent.parent
        self.event_index = event_index
        self.graph_store = graph_store
        self.rag_pipeline = rag_pipeline
        self.radar_api_base = (
            radar_api_base or load_agent_settings(project_root=self.project_root).radar_api_base
        ).rstrip("/")
        self._owns_index = False

    async def _ensure_local_retrieval(self) -> None:
        if self.event_index is not None and self.rag_pipeline is not None:
            return
        provider = create_embedding_provider(project_root=self.project_root)
        self.event_index = EventIndexStore(embedding_provider=provider)
        self._owns_index = True
        self.graph_store = EventGraphStore(index_store=self.event_index)
        retriever = HybridRetriever(self.event_index)
        reranker = create_reranker(project_root=self.project_root)
        self.rag_pipeline = AgenticRAGPipeline(
            retriever,
            reranker,
            hyde_generator=HyDEGenerator(llm=None),
            graph_store=self.graph_store,
        )
        radar_db = self.project_root / "data" / "radar.sqlite"
        if radar_db.is_file():
            try:
                await self.event_index.sync_from_radar_db(
                    radar_db, radar_api_base=self.radar_api_base
                )
                if self.event_index.count_docs() > 0 and self.graph_store.stats().get("nodes", 0) == 0:
                    self.graph_store.rebuild_from_index()
            except Exception:
                logger.exception("MCP 独立进程同步检索索引失败")

    def close(self) -> None:
        if self._owns_index and self.event_index is not None:
            self.event_index.close()
            self._owns_index = False

    def client_config_examples(self, http_url: str = "http://127.0.0.1:8001/mcp") -> dict[str, Any]:
        return {
            "stdio": {
                "mcpServers": {
                    "weekend-radar": {
                        "command": "python3",
                        "args": ["-m", "agent_service.mcp_server"],
                        "cwd": str(self.project_root),
                    }
                }
            },
            "streamable_http": {
                "mcpServers": {
                    "weekend-radar": {
                        "url": http_url,
                    }
                }
            },
        }

    async def _fetch_weather_summary(self, city: str) -> str:
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=6.0) as client:
                resp = await client.get(
                    f"{self.radar_api_base}/api/weather", params={"city": city}
                )
                resp.raise_for_status()
                data = resp.json()
                tw = data.get("this_weekend") or {}
                if isinstance(tw, dict):
                    return str(tw.get("summary") or "")
        except Exception:
            pass
        return ""

    def _require_rag_pipeline(self) -> AgenticRAGPipeline:
        """Return the RAG pipeline or raise a JSON-RPC-friendly error.

        ``assert`` would be stripped under ``python -O`` and would surface as an
        AssertionError instead of a protocol error, so state the failure explicitly.
        """
        if self.rag_pipeline is None:
            raise ValueError("检索管道尚未就绪（rag_pipeline 未初始化），请稍后重试。")
        return self.rag_pipeline

    def _require_graph_store(self) -> EventGraphStore:
        if self.graph_store is None:
            raise ValueError("活动图谱尚未就绪（graph_store 未初始化），请稍后重试。")
        return self.graph_store

    async def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        await self._ensure_local_retrieval()

        if name == "semantic_search_events":
            query = str(args.get("query") or "").strip()
            if not query:
                raise ValueError("query 参数不能为空")
            self._require_rag_pipeline()
            return await self.rag_pipeline.search(
                query=query,
                city=str(args.get("city") or "北京"),
                district=args.get("district"),
                is_free=args.get("is_free"),
                top_k=max(1, min(15, int(args.get("limit") or 6))),
                use_personalization=False,
            )

        if name == "search_events":
            city = str(args.get("city") or "北京")
            keyword = str(args.get("keyword") or "").strip()
            district = str(args.get("district") or "").strip()
            is_free = args.get("is_free")
            category = str(args.get("category") or "").strip()
            limit = max(1, min(20, int(args.get("limit") or 8)))
            try:
                params: dict[str, Any] = {"city": city, "status": "active", "limit": limit}
                if keyword:
                    params["keyword"] = keyword
                if district:
                    params["district"] = district
                if is_free is not None:
                    params["is_free"] = "true" if is_free else "false"
                if category:
                    params["category"] = category
                async with httpx.AsyncClient(trust_env=False, timeout=8.0) as client:
                    resp = await client.get(f"{self.radar_api_base}/api/events", params=params)
                    resp.raise_for_status()
                    return resp.json()
            except Exception:
                self._require_rag_pipeline()
                return await self.rag_pipeline.search(
                    query=keyword or f"{city} 周末活动",
                    city=city,
                    district=district or None,
                    is_free=is_free,
                    top_k=limit,
                    use_personalization=False,
                )

        if name == "get_weekend_weather":
            city = str(args.get("city") or "北京")
            async with httpx.AsyncClient(trust_env=False, timeout=8.0) as client:
                resp = await client.get(f"{self.radar_api_base}/api/weather", params={"city": city})
                resp.raise_for_status()
                return resp.json()

        if name == "plan_tot_itinerary":
            city = str(args.get("city") or "北京")
            days = max(1, min(3, int(args.get("days") or 1)))
            district = str(args.get("district") or "").strip()
            is_free = args.get("is_free")
            prefer_indoor = bool(args.get("prefer_indoor", False))
            theme = str(args.get("theme") or "").strip()
            weather_summary = await self._fetch_weather_summary(city)

            self._require_rag_pipeline()
            rag_res = await self.rag_pipeline.search(
                query=theme or f"{city} 周末 展览 市集 演出 活动",
                city=city,
                district=district or None,
                is_free=is_free,
                top_k=18,
                use_personalization=False,
            )
            return plan_tot_itinerary_from_events(
                list(rag_res.get("items") or []),
                city=city,
                days=days,
                prefer_district=district,
                prefer_free=bool(is_free is True),
                prefer_indoor=prefer_indoor,
                weather_summary=weather_summary,
                graph_store=self.graph_store,
            )

        if name == "get_city_graph_summary":
            city = str(args.get("city") or "北京")
            district = str(args.get("district") or "")
            self._require_graph_store()
            return {
                "ok": True,
                **self.graph_store.get_community_summary(city=city, district=district),
                "stats": self.graph_store.stats(),
            }

        raise KeyError(f"Unknown MCP tool: {name}")

    async def handle_jsonrpc(self, payload: dict[str, Any]) -> Optional[dict[str, Any]]:
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            return _jsonrpc_err(payload.get("id") if isinstance(payload, dict) else None, -32600, "Invalid JSON-RPC 2.0 request")

        req_id = payload.get("id")
        method = str(payload.get("method") or "")
        params = payload.get("params") if isinstance(payload.get("params"), dict) else {}

        # Notifications have no id and require no response
        if method.startswith("notifications/"):
            return None

        if method == "initialize":
            return _jsonrpc_ok(
                req_id,
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "serverInfo": SERVER_INFO,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                },
            )

        if method == "ping":
            return _jsonrpc_ok(req_id, {})

        if method == "tools/list":
            return _jsonrpc_ok(req_id, {"tools": MCP_TOOLS})

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if not tool_name:
                return _jsonrpc_err(req_id, -32602, "Missing tool name")
            try:
                res = await self._call_tool(tool_name, tool_args)
                return _jsonrpc_ok(
                    req_id,
                    {
                        "content": [
                            {"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}
                        ],
                        "isError": False,
                    },
                )
            except KeyError as exc:
                return _jsonrpc_err(req_id, -32602, str(exc))
            except ValueError as exc:
                return _jsonrpc_err(req_id, -32602, str(exc))
            except Exception as exc:
                return _jsonrpc_ok(
                    req_id,
                    {
                        "content": [{"type": "text", "text": f"工具执行异常: {exc}"}],
                        "isError": True,
                    },
                )

        if method == "resources/list":
            return _jsonrpc_ok(req_id, {"resources": MCP_RESOURCES})

        if method == "resources/templates/list":
            return _jsonrpc_ok(req_id, {"resourceTemplates": MCP_RESOURCE_TEMPLATES})

        if method == "resources/read":
            uri = str(params.get("uri") or "")
            if uri == "radar://cities":
                text = json.dumps(CITY_DISTRICTS, ensure_ascii=False, indent=2)
                return _jsonrpc_ok(
                    req_id,
                    {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]},
                )
            if uri.startswith("radar://graph/"):
                await self._ensure_local_retrieval()
                city = uri[len("radar://graph/") :].strip() or "北京"
                self._require_graph_store()
                summary = {
                    **self.graph_store.get_community_summary(city=city),
                    "stats": self.graph_store.stats(),
                }
                return _jsonrpc_ok(
                    req_id,
                    {
                        "contents": [
                            {
                                "uri": uri,
                                "mimeType": "application/json",
                                "text": json.dumps(summary, ensure_ascii=False, indent=2),
                            }
                        ]
                    },
                )
            return _jsonrpc_err(req_id, -32602, f"Unknown resource URI: {uri}")

        if method == "prompts/list":
            return _jsonrpc_ok(req_id, {"prompts": MCP_PROMPTS})

        if method == "prompts/get":
            p_name = str(params.get("name") or "")
            p_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if p_name != "weekend_itinerary_planner":
                return _jsonrpc_err(req_id, -32602, f"Unknown prompt: {p_name}")
            city = str(p_args.get("city") or "北京")
            days = str(p_args.get("days") or "2")
            prefs = str(p_args.get("preferences") or "顺路、兼顾天气与性价比")
            return _jsonrpc_ok(
                req_id,
                {
                    "description": "周末多时段行程规划提示词",
                    "messages": [
                        {
                            "role": "user",
                            "content": {
                                "type": "text",
                                "text": (
                                    f"请先调用 get_weekend_weather 与 plan_tot_itinerary 工具（city={city}, days={days}），"
                                    f"再结合偏好（{prefs}）输出最优分时段行程安排与备选路线对比。"
                                ),
                            },
                        }
                    ],
                },
            )

        return _jsonrpc_err(req_id, -32601, f"Method not found: {method}")


async def run_stdio_server(server: Optional[WeekendRadarMCPServer] = None) -> None:
    mcp = server or WeekendRadarMCPServer()
    try:
        while True:
            line = await asyncio.to_thread(sys.stdin.readline)
            if not line:
                break
            raw = line.strip()
            if not raw:
                continue
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError as exc:
                resp = _jsonrpc_err(None, -32700, f"Parse error: {exc}")
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
                continue
            resp = await mcp.handle_jsonrpc(payload)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
    finally:
        mcp.close()


if __name__ == "__main__":
    asyncio.run(run_stdio_server())
