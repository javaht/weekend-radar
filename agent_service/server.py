from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator

import aiosqlite
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from .config import AgentSettings, create_chat_model, load_agent_settings
from .graph import (
    get_graph_mermaid,
    get_graph_run_state,
    resume_graph_stream,
    resume_graph_sync,
    run_graph_stream,
    run_graph_sync,
)
from .schemas import AgentChatRequest, AgentResumeRequest, AgentSyncResponse
from .tool_cache import ReadOnlyToolCache
from .tools import build_radar_tools


@asynccontextmanager
async def lifespan(app: FastAPI):
    root = Path(__file__).resolve().parent.parent
    db_path = root / "data" / "langgraph_checkpoints.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)

    conn = await aiosqlite.connect(str(db_path))
    checkpointer = AsyncSqliteSaver(conn)
    await checkpointer.setup()
    app.state.checkpointer = checkpointer
    app.state.checkpoint_conn = conn
    app.state.tool_cache = ReadOnlyToolCache()
    try:
        yield
    finally:
        await conn.close()


app = FastAPI(
    title="Weekend Radar LangGraph Agent",
    version="0.4.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _format_sse(event_name: str, payload: dict) -> str:
    return f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _missing_key_message(settings: AgentSettings) -> str:
    return (
        f"当前未配置有效的 LLM API Key（provider={settings.provider}，"
        "检测到 config.local.ini 为空或脱敏占位符）。请在「配置渠道」页填写真实密钥，"
        "或设置环境变量 RADAR_LLM_KEY 后重试。"
    )


def _format_agent_error(exc: Exception) -> str:
    raw = str(exc)
    if "401" in raw or "authentication_error" in raw.lower():
        return "LLM 网关鉴权失败（HTTP 401）：请检查 config.local.ini 或环境变量中的 API Key 是否有效。"
    return f"Agent 执行异常: {raw}"


def _extract_write_token(request: Request) -> str | None:
    token = (request.headers.get("x-radar-token") or "").strip()
    return token or None


@app.get("/api/agent/health")
async def health() -> dict:
    settings = load_agent_settings()
    tools = build_radar_tools(settings.radar_api_base)
    return {
        "ok": True,
        "engine": "langgraph-react",
        "features": [
            "langgraph_state_graph",
            "guardrails",
            "native_interrupt_resume",
            "sqlite_checkpointer",
            "context_engineering",
            "cost_latency_optimization",
        ],
        "llm": settings.safe_summary(),
        "tools": [t.name for t in tools],
    }


@app.get("/api/agent/graph")
async def graph_topology() -> dict:
    return {
        "engine": "langgraph-react",
        "mermaid": get_graph_mermaid(),
    }


@app.get("/api/agent/runs/{run_id}")
async def get_run_checkpoint(run_id: str, request: Request) -> dict:
    state = await get_graph_run_state(request.app.state.checkpointer, run_id)
    if state is None:
        raise HTTPException(status_code=404, detail="未找到该运行会话")
    return state


@app.post("/api/agent/chat")
async def chat_stream(req: AgentChatRequest, request: Request) -> StreamingResponse:
    settings = load_agent_settings()
    write_token = _extract_write_token(request)
    checkpointer = request.app.state.checkpointer
    tool_cache = request.app.state.tool_cache

    async def event_generator() -> AsyncGenerator[str, None]:
        if settings.needs_api_key:
            yield _format_sse("error", {"type": "error", "message": _missing_key_message(settings)})
            yield _format_sse("done", {"type": "done"})
            return

        llm = create_chat_model(settings)
        tools = build_radar_tools(settings.radar_api_base, write_token=write_token)
        try:
            async for ev in run_graph_stream(
                req,
                llm=llm,
                tools=tools,
                checkpointer=checkpointer,
                max_steps=settings.max_steps,
                token_budget=settings.token_budget,
                max_wall_time=settings.max_wall_time,
                context_max_tokens=settings.context_max_tokens,
                tool_cache=tool_cache,
            ):
                ev_type = str(ev.get("type") or "message")
                yield _format_sse(ev_type, ev)
        except Exception as exc:
            yield _format_sse("error", {"type": "error", "message": _format_agent_error(exc)})
            yield _format_sse("done", {"type": "done"})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/agent/chat/sync", response_model=AgentSyncResponse)
async def chat_sync(req: AgentChatRequest, request: Request) -> AgentSyncResponse:
    settings = load_agent_settings()
    if settings.needs_api_key:
        raise HTTPException(status_code=400, detail=_missing_key_message(settings))
    llm = create_chat_model(settings)
    tools = build_radar_tools(
        settings.radar_api_base, write_token=_extract_write_token(request)
    )
    try:
        return await run_graph_sync(
            req,
            llm=llm,
            tools=tools,
            checkpointer=request.app.state.checkpointer,
            max_steps=settings.max_steps,
            token_budget=settings.token_budget,
            max_wall_time=settings.max_wall_time,
            context_max_tokens=settings.context_max_tokens,
            tool_cache=request.app.state.tool_cache,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=_format_agent_error(exc))


@app.post("/api/agent/resume")
async def resume_stream(resume_req: AgentResumeRequest, request: Request) -> StreamingResponse:
    settings = load_agent_settings()
    write_token = _extract_write_token(request)
    checkpointer = request.app.state.checkpointer
    tool_cache = request.app.state.tool_cache

    async def event_generator() -> AsyncGenerator[str, None]:
        if settings.needs_api_key:
            yield _format_sse("error", {"type": "error", "message": _missing_key_message(settings)})
            yield _format_sse("done", {"type": "done"})
            return

        llm = create_chat_model(settings)
        tools = build_radar_tools(settings.radar_api_base, write_token=write_token)
        try:
            async for ev in resume_graph_stream(
                resume_req,
                llm=llm,
                tools=tools,
                checkpointer=checkpointer,
                tool_cache=tool_cache,
            ):
                ev_type = str(ev.get("type") or "message")
                yield _format_sse(ev_type, ev)
        except Exception as exc:
            yield _format_sse("error", {"type": "error", "message": _format_agent_error(exc)})
            yield _format_sse("done", {"type": "done"})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/agent/resume/sync", response_model=AgentSyncResponse)
async def resume_sync(resume_req: AgentResumeRequest, request: Request) -> AgentSyncResponse:
    settings = load_agent_settings()
    if settings.needs_api_key:
        raise HTTPException(status_code=400, detail=_missing_key_message(settings))
    llm = create_chat_model(settings)
    tools = build_radar_tools(
        settings.radar_api_base, write_token=_extract_write_token(request)
    )
    try:
        return await resume_graph_sync(
            resume_req,
            llm=llm,
            tools=tools,
            checkpointer=request.app.state.checkpointer,
            tool_cache=request.app.state.tool_cache,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=_format_agent_error(exc))
