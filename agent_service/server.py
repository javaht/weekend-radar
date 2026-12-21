from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncGenerator, Literal, Optional

import aiosqlite
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from langchain_core.tools import BaseTool
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from pydantic import BaseModel, Field

from .config import (
    AgentSettings,
    create_chat_model,
    fetch_embedding_models,
    load_agent_settings,
    load_embedding_settings,
    save_embedding_settings,
)
from .graph import (
    get_graph_mermaid,
    get_graph_run_state,
    resume_graph_stream,
    resume_graph_sync,
    run_graph_stream,
    run_graph_sync,
)
from .runtime.idempotency import IdempotencyStore
from .runtime.rbac import (
    PERMISSION_MIN_ROLE,
    ROLE_RANK,
    AgentRole,
    check_endpoint_permission,
    check_user_scope,
    parse_token_role_map,
    resolve_request_role,
)
from .runtime.resilience import ResilienceRegistry
from .location import get_suggested_districts, resolve_location, resolve_location_by_ip
from .mcp_server import WeekendRadarMCPServer
from .memory import MemoryItem, create_memory_backend
from .retrieval import (
    AgenticRAGPipeline,
    EmbeddingUnavailableError,
    EventGraphStore,
    EventIndexStore,
    HyDEGenerator,
    HybridRetriever,
    UserProfileStore,
    apply_personalization,
    create_embedding_provider,
    create_reranker,
)
from .schemas import (
    AgentChatRequest,
    AgentResumeRequest,
    AgentSyncResponse,
    EmbeddingConfigUpdateRequest,
    EmbeddingModelsRequest,
    LocationResolveRequest,
    RetrievalSearchRequest,
)
from .a2a import A2ATaskStore, WeekendRadarA2AServer
from .eval.scheduled import EvalRunStore, daily_eval_loop
from .runtime.tracing import TraceStore
from .skills import SkillRegistry
from .tools.cache import ReadOnlyToolCache
from .tools.registry import build_radar_tools

logger = logging.getLogger(__name__)

# Strong references to fire-and-forget tasks: asyncio holds only a weak reference, so an
# unreferenced task can be garbage-collected mid-flight and its exception lost.
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()


def _track_background_task(task: asyncio.Task[Any]) -> asyncio.Task[Any]:
    """Hold a reference to ``task`` and log any exception it raises."""
    _BACKGROUND_TASKS.add(task)

    def _done(t: asyncio.Task[Any]) -> None:
        _BACKGROUND_TASKS.discard(t)
        if t.cancelled():
            return
        exc = t.exception()
        if exc is not None:
            logger.warning("后台任务异常", exc_info=exc)

    task.add_done_callback(_done)
    return task


def _build_hyde_llm_factory(root: Path):
    def _factory():
        settings = load_agent_settings(project_root=root)
        if not settings.api_key_configured:
            return None
        return create_chat_model(settings, temperature=0.3)

    return _factory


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
    app.state.memory_backend = create_memory_backend()
    app.state.idempotency_store = IdempotencyStore()
    app.state.trace_store = TraceStore()
    app.state.profile_store = UserProfileStore()
    app.state.resilience = ResilienceRegistry()
    app.state.skill_registry = SkillRegistry(skills_dir=root / "skills")
    app.state.a2a_task_store = A2ATaskStore()
    app.state.a2a_server = WeekendRadarA2AServer(
        task_store=app.state.a2a_task_store,
        skill_registry=app.state.skill_registry,
    )
    app.state.project_root = root
    app.state.embedding_provider = create_embedding_provider(
        project_root=root,
        circuit_breaker=app.state.resilience.get_breaker("embedding_api"),
    )
    app.state.event_index = EventIndexStore(embedding_provider=app.state.embedding_provider)
    app.state.graph_store = EventGraphStore(index_store=app.state.event_index)
    app.state.hyde_generator = HyDEGenerator(llm_factory=_build_hyde_llm_factory(root))
    app.state.hybrid_retriever = HybridRetriever(app.state.event_index)
    app.state.reranker = create_reranker(
        project_root=root,
        circuit_breaker=app.state.resilience.get_breaker("rerank_api"),
    )
    app.state.rag_pipeline = AgenticRAGPipeline(
        app.state.hybrid_retriever,
        app.state.reranker,
        app.state.profile_store,
        hyde_generator=app.state.hyde_generator,
        graph_store=app.state.graph_store,
    )
    radar_api_base = load_agent_settings(project_root=root).radar_api_base
    app.state.mcp_server = WeekendRadarMCPServer(
        event_index=app.state.event_index,
        graph_store=app.state.graph_store,
        rag_pipeline=app.state.rag_pipeline,
        radar_api_base=radar_api_base,
        project_root=root,
    )
    try:
        await app.state.event_index.sync_from_radar_db(
            root / "data" / "radar.sqlite", radar_api_base=radar_api_base
        )
        if (
            app.state.event_index.count_docs() > 0
            and app.state.graph_store.stats().get("nodes", 0) == 0
        ):
            app.state.graph_store.rebuild_from_index()
    except Exception:
        # 索引没建起来服务照常启动，但语义检索会退化为关键词接口——必须留痕
        logger.exception("启动时同步检索索引失败，语义检索将回退到关键词接口")
    # 定时评测默认关闭：开启后每天到点用真实模型跑一遍评测集，有持续的模型调用成本
    app.state.eval_run_store = EvalRunStore()
    eval_task = None
    eval_settings = load_agent_settings(project_root=root)
    if eval_settings.eval_schedule_enabled:
        eval_task = asyncio.create_task(
            daily_eval_loop(settings=eval_settings, store=app.state.eval_run_store)
        )
        logger.info("定时评测已启用，每天 %s 执行", eval_settings.eval_schedule_time)
    try:
        yield
    finally:
        if eval_task is not None:
            eval_task.cancel()
        for store_name in (
            "memory_backend",
            "idempotency_store",
            "trace_store",
            "profile_store",
            "event_index",
            "a2a_task_store",
            "eval_run_store",
        ):
            st = getattr(app.state, store_name, None)
            if st is not None and hasattr(st, "close"):
                st.close()
        await conn.close()


app = FastAPI(
    title="Weekend Radar LangGraph Agent",
    version="0.5.0",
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
    allow_origin_regex=r"^https?://(127\.0\.0\.1|localhost|100\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+)(:\d+)?$",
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


def _get_role(request: Request, context_role: Optional[str] = None) -> AgentRole:
    """Resolve the caller's role from headers only.

    ``context_role`` (the ``userRole`` field in the request body) is deliberately ignored:
    it is attacker-controlled, so trusting it would let any caller self-assign admin.
    """
    _ = context_role
    return resolve_request_role(request.headers)


def _require_permission(request: Request, permission: str) -> AgentRole:
    role = resolve_request_role(request.headers)
    dec = check_endpoint_permission(role, permission)
    if not dec.allowed:
        raise HTTPException(status_code=403, detail=dec.reason)
    return role


def _require_explicit_permission(request: Request, permission: str) -> AgentRole:
    """Permission check that does not accept the single-user default-admin fallback.

    ``resolve_request_role`` returns ``admin`` when nothing is configured and no role
    header is sent, which keeps the local single-user experience frictionless. That
    fallback must not grant access to secret-bearing endpoints, so those require the
    caller to actually assert a role (valid token in ``AGENT_RBAC_TOKENS`` or an
    explicit ``X-Agent-Role`` header).
    """
    role = _require_permission(request, permission)
    if parse_token_role_map():
        return role
    if (request.headers.get("x-agent-role") or "").strip().lower() in ("viewer", "operator", "admin"):
        return role
    raise HTTPException(
        status_code=403,
        detail=(
            f"接口 '{permission}' 需要显式身份：未配置 AGENT_RBAC_TOKENS 时，"
            "必须携带 X-Agent-Role 请求头；生产环境请配置 AGENT_RBAC_TOKENS 以启用令牌鉴权。"
        ),
    )


def _require_user_scope(request: Request, target_user_id: str) -> AgentRole:
    """Reject cross-user access on per-user data endpoints (read or write)."""
    role = resolve_request_role(request.headers)
    actor_uid = (request.headers.get("x-agent-user") or "").strip()
    scope_dec = check_user_scope(role, actor_uid, target_user_id)
    if not scope_dec.allowed:
        raise HTTPException(status_code=403, detail=scope_dec.reason)
    return role


def _client_ip(request: Request) -> str:
    """Best-effort caller IP that a reverse proxy cannot be tricked into faking.

    Behind nginx ``request.client.host`` is always the proxy's own address, which would
    put every user in one rate-limit bucket. ``X-Real-IP`` is set by nginx to
    ``$remote_addr``, overwriting anything the client sent, so it is the trustworthy
    source. ``X-Forwarded-For`` is deliberately NOT used: nginx appends to it, so a
    client-supplied value stays first in the list and would let a caller pick its own
    bucket.
    """
    real_ip = (request.headers.get("x-real-ip") or "").strip()
    if real_ip:
        return real_ip
    return request.client.host if request.client else "unknown"


def _enforce_rate_limit(request: Request, user_id: str = "") -> None:
    """Rate-limit by the caller's IP address.

    ``user_id`` is request-body data and therefore spoofable, so it must not widen the
    bucket: keying on it let any caller bypass the limiter by rotating ids.
    """
    _ = user_id
    resilience: Optional[ResilienceRegistry] = getattr(request.app.state, "resilience", None)
    if resilience is None:
        return
    rate_key = _client_ip(request) or "unknown"
    allowed, retry_after = resilience.check_chat_rate_limit(rate_key)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"请求过于频繁，已触发限流保护，请在 {retry_after:.1f} 秒后重试。",
            headers={"Retry-After": str(max(1, int(retry_after + 0.99)))},
        )


@dataclass(frozen=True)
class _RequestRuntime:
    """Per-request LLM client and tool set; cross-request stores stay on app.state."""

    settings: AgentSettings
    llm: Any
    tools: list[BaseTool]


def _build_request_runtime(
    request: Request,
    *,
    settings: Optional[AgentSettings] = None,
    user_id: str = "default",
) -> _RequestRuntime:
    """Assemble the LLM client and tools for one request.

    Tools close over user_id / write_token, so they are rebuilt per request — including on resume,
    where user_id has to come from the checkpoint (see _resume_user_id) or personalization resets
    to the default user.
    """
    settings = settings or load_agent_settings()
    resilience: Optional[ResilienceRegistry] = getattr(request.app.state, "resilience", None)
    llm = create_chat_model(settings)
    tools = build_radar_tools(
        settings.radar_api_base,
        write_token=_extract_write_token(request),
        rag_pipeline=request.app.state.rag_pipeline,
        user_id=user_id,
        circuit_breaker=resilience.get_breaker("radar_api") if resilience else None,
        planner_llm=llm,
    )
    return _RequestRuntime(settings=settings, llm=llm, tools=tools)


def _require_runtime(request: Request, *, user_id: str = "default") -> _RequestRuntime:
    """_build_request_runtime for non-streaming entry points, which answer 400 without an API key."""
    settings = load_agent_settings()
    if settings.needs_api_key:
        raise HTTPException(status_code=400, detail=_missing_key_message(settings))
    return _build_request_runtime(request, settings=settings, user_id=user_id)


def _chat_run_kwargs(
    request: Request, rt: _RequestRuntime, *, user_role: Optional[str] = None
) -> dict[str, Any]:
    """Run arguments shared by every entry point that starts a chat run."""
    st = request.app.state
    return {
        "llm": rt.llm,
        "tools": rt.tools,
        "checkpointer": st.checkpointer,
        "max_steps": rt.settings.max_steps,
        "max_tool_calls": rt.settings.max_tool_calls,
        "token_budget": rt.settings.token_budget,
        "max_wall_time": rt.settings.max_wall_time,
        "context_max_tokens": rt.settings.context_max_tokens,
        "tool_cache": st.tool_cache,
        "memory_backend": st.memory_backend,
        "idempotency_store": st.idempotency_store,
        "trace_store": st.trace_store,
        "profile_store": st.profile_store,
        "user_role": user_role,
        "skill_registry": st.skill_registry,
    }


def _resume_run_kwargs(request: Request, rt: _RequestRuntime) -> dict[str, Any]:
    """Run arguments shared by every entry point that resumes an interrupted run."""
    st = request.app.state
    return {
        "llm": rt.llm,
        "tools": rt.tools,
        "checkpointer": st.checkpointer,
        "tool_cache": st.tool_cache,
        "memory_backend": st.memory_backend,
        "idempotency_store": st.idempotency_store,
        "trace_store": st.trace_store,
        "profile_store": st.profile_store,
        "skill_registry": st.skill_registry,
    }


async def _resume_user_id(request: Request, run_id: str) -> str:
    """User who started the run, read from its checkpoint; personalization must follow them on resume."""
    try:
        state = await get_graph_run_state(request.app.state.checkpointer, run_id)
    except Exception:
        logger.warning("读取暂停会话的 user_id 失败，恢复后按 default 用户处理", exc_info=True)
        return "default"
    return str((state or {}).get("user_id") or "default")


async def _sync_index_safely(index: Any, radar_db: Path, radar_api_base: str) -> None:
    """Background index sync after an embedding config change; failures must still surface in logs."""
    try:
        await index.sync_from_radar_db(radar_db, radar_api_base=radar_api_base)
    except Exception:
        logger.exception("后台同步检索索引失败")


@app.get("/api/agent/health")
async def health(request: Request) -> dict:
    settings = load_agent_settings()
    tools = build_radar_tools(settings.radar_api_base)
    st = request.app.state
    mem_backend = getattr(st, "memory_backend", None)
    event_index = getattr(st, "event_index", None)
    graph_store = getattr(st, "graph_store", None)

    # Report what is actually wired up rather than a hardcoded capability list: a feature
    # that is never probed cannot tell a caller whether it is working, only that the
    # string was typed into the source.
    components = {
        "langgraph_state_graph": True,
        "sqlite_checkpointer": getattr(st, "checkpointer", None) is not None,
        "long_term_memory": mem_backend is not None,
        "idempotency_recovery": getattr(st, "idempotency_store", None) is not None,
        "end_to_end_tracing": getattr(st, "trace_store", None) is not None,
        "hybrid_rag_search": getattr(st, "hybrid_retriever", None) is not None,
        "hyde_retrieval": getattr(st, "hyde_generator", None) is not None,
        "lightweight_graph_rag": graph_store is not None,
        "user_profile_personalization": getattr(st, "profile_store", None) is not None,
        "rate_limit_circuit_breaker": getattr(st, "resilience", None) is not None,
        "dynamic_skills": getattr(st, "skill_registry", None) is not None,
        "mcp_server": getattr(st, "mcp_server", None) is not None,
        "a2a_protocol": getattr(st, "a2a_server", None) is not None,
        "sandbox_code_execution": any(t.name == "run_python_analysis" for t in tools),
    }

    return {
        "ok": True,
        "engine": "langgraph-react",
        # Names of the wired components, for callers that only need the list.
        "features": [name for name, ok in components.items() if ok],
        # Full detail, including which ones are missing (e.g. during a degraded start).
        "components": components,
        "subagents": ["discovery", "planner", "ops"],
        "skills_count": (
            len(request.app.state.skill_registry.list_skills())
            if getattr(request.app.state, "skill_registry", None) is not None
            else 0
        ),
        "memory_backend": mem_backend.backend_name() if mem_backend else "sqlite",
        "index_docs": event_index.count_docs() if event_index else 0,
        "graph_stats": graph_store.stats() if graph_store is not None else {"nodes": 0, "edges": 0},
        "resilience": (
            request.app.state.resilience.snapshot()
            if getattr(request.app.state, "resilience", None) is not None
            else {}
        ),
        "llm": settings.safe_summary(),
        "tools": [t.name for t in tools],
    }


@app.get("/api/agent/profile")
async def get_user_profile(request: Request, user_id: str = "default") -> dict:
    _require_user_scope(request, user_id)
    store: UserProfileStore = request.app.state.profile_store
    return store.get_profile(user_id).to_dict()


@app.delete("/api/agent/profile")
async def delete_user_profile(request: Request, user_id: str = "default") -> dict:
    _require_user_scope(request, user_id)
    store: UserProfileStore = request.app.state.profile_store
    deleted = store.delete_profile(user_id)
    return {"ok": True, "user_id": user_id, "deleted": deleted}


@app.post("/api/agent/retrieval/sync")
async def sync_retrieval_index(request: Request) -> dict:
    _require_permission(request, "retrieval:sync")
    root = Path(__file__).resolve().parent.parent
    index: EventIndexStore = request.app.state.event_index
    graph_store: Optional[EventGraphStore] = getattr(request.app.state, "graph_store", None)
    try:
        stats = await index.sync_from_radar_db(
            root / "data" / "radar.sqlite",
            radar_api_base=load_agent_settings(project_root=root).radar_api_base,
        )
    except EmbeddingUnavailableError as exc:
        raise HTTPException(status_code=503, detail=f"检索索引同步失败：{exc}")
    if graph_store is not None and index.count_docs() > 0 and graph_store.stats().get("nodes", 0) == 0:
        graph_store.rebuild_from_index()
    return {
        "ok": True,
        **stats,
        "graph_stats": graph_store.stats() if graph_store is not None else {"nodes": 0, "edges": 0},
    }


@app.get("/api/agent/retrieval/graph/summary")
async def get_retrieval_graph_summary(
    request: Request, city: str = "北京", district: str = ""
) -> dict:
    graph_store: Optional[EventGraphStore] = getattr(request.app.state, "graph_store", None)
    if graph_store is None:
        return {
            "ok": False,
            "city": city,
            "district": district,
            "total_events": 0,
            "nearby_pairs": 0,
            "communities": [],
            "summary_text": "图谱存储未初始化。",
            "stats": {"nodes": 0, "edges": 0},
        }
    summary = graph_store.get_community_summary(city=city, district=district)
    return {"ok": True, **summary, "stats": graph_store.stats()}


@app.post("/api/agent/retrieval/search")
async def search_retrieval_index(req: RetrievalSearchRequest, request: Request) -> dict:
    if req.mode in ("agentic", "hybrid_hyde", "hybrid_hyde_graph"):
        rag: AgenticRAGPipeline = request.app.state.rag_pipeline
        return await rag.search(
            query=req.query,
            city=req.city,
            district=req.district,
            is_free=req.is_free,
            user_id=req.user_id,
            top_k=req.top_k,
            use_personalization=bool(req.user_id),
            enable_hyde=True,
            enable_graph_rag=(req.mode != "hybrid_hyde"),
        )
    retriever: HybridRetriever = request.app.state.hybrid_retriever
    results = await retriever.search(
        req.query,
        city=req.city,
        district=req.district or "",
        is_free=req.is_free,
        top_k=req.top_k,
        mode=req.mode,
    )
    if req.user_id:
        profile = request.app.state.profile_store.get_profile(req.user_id)
        results = apply_personalization(results, profile)
    return {
        "ok": True,
        "city": req.city,
        "query": req.query,
        "mode": req.mode,
        "returned": len(results),
        "items": [r.to_dict() for r in results],
    }


@app.get("/api/agent/embedding/config")
async def get_embedding_config(request: Request) -> dict:
    _require_permission(request, "embedding:read")
    root = getattr(request.app.state, "project_root", None) or Path(__file__).resolve().parent.parent
    emb = load_embedding_settings(project_root=root)
    provider = getattr(request.app.state, "embedding_provider", None)
    reranker = getattr(request.app.state, "reranker", None)
    index = getattr(request.app.state, "event_index", None)
    return {
        "ok": True,
        **emb.safe_summary(),
        "provider_name": getattr(provider, "provider_name", "local-hash"),
        "reranker_name": getattr(reranker, "reranker_name", "heuristic-multifactor"),
        "active_dimension": int(getattr(provider, "dimension", 256) or 256),
        "index_docs": index.count_docs() if index is not None else 0,
    }


@app.get("/api/agent/embedding/secret")
async def reveal_embedding_secret(request: Request) -> dict:
    _require_explicit_permission(request, "embedding:secret")
    root = getattr(request.app.state, "project_root", None) or Path(__file__).resolve().parent.parent
    emb = load_embedding_settings(project_root=root)
    return {
        "value": emb.api_key,
        "configured": emb.key_configured,
    }


@app.put("/api/agent/embedding/config")
async def update_embedding_config(
    req: EmbeddingConfigUpdateRequest, request: Request
) -> dict:
    _require_permission(request, "embedding:write")
    # Swapping the provider tears down the shared index and replaces several app.state
    # fields. Concurrent PUTs would interleave (one closing the index another just
    # installed), so serialize the whole swap.
    lock: asyncio.Lock = _embedding_config_lock(request)
    async with lock:
        return await _update_embedding_config_locked(req, request)


def _embedding_config_lock(request: Request) -> asyncio.Lock:
    lock = getattr(request.app.state, "embedding_config_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        request.app.state.embedding_config_lock = lock
    return lock


async def _update_embedding_config_locked(
    req: EmbeddingConfigUpdateRequest, request: Request
) -> dict:
    root = getattr(request.app.state, "project_root", None) or Path(__file__).resolve().parent.parent
    prev_provider = getattr(request.app.state, "embedding_provider", None)
    prev_name = getattr(prev_provider, "provider_name", "")

    emb = save_embedding_settings(
        base_url=req.base_url,
        model=req.model,
        rerank_model=req.rerank_model,
        api_key=req.key,
        clear_key=req.clear_key,
        project_root=root,
    )
    resilience: Optional[ResilienceRegistry] = getattr(request.app.state, "resilience", None)
    new_provider = create_embedding_provider(
        project_root=root,
        circuit_breaker=resilience.get_breaker("embedding_api") if resilience else None,
    )
    new_name = getattr(new_provider, "provider_name", "local-hash")
    new_reranker = create_reranker(
        project_root=root,
        circuit_breaker=resilience.get_breaker("rerank_api") if resilience else None,
    )
    request.app.state.reranker = new_reranker
    if getattr(request.app.state, "rag_pipeline", None) is not None:
        request.app.state.rag_pipeline.reranker = new_reranker

    emb_changed = (
        new_name != prev_name
        or req.key is not None
        or req.clear_key
        or req.base_url is not None
        or req.resync
    )
    sync_stats: Optional[dict[str, int]] = None
    radar_db = root / "data" / "radar.sqlite"

    if emb_changed:
        old_index = getattr(request.app.state, "event_index", None)
        index_db_path = getattr(old_index, "_db_path", None)
        if old_index is not None and hasattr(old_index, "close"):
            old_index.close()
        active_index = EventIndexStore(db_path=index_db_path, embedding_provider=new_provider)
        new_graph = EventGraphStore(index_store=active_index)
        request.app.state.embedding_provider = new_provider
        request.app.state.event_index = active_index
        request.app.state.graph_store = new_graph
        if getattr(request.app.state, "hybrid_retriever", None) is not None:
            request.app.state.hybrid_retriever.index_store = active_index
        if getattr(request.app.state, "rag_pipeline", None) is not None:
            request.app.state.rag_pipeline.graph_store = new_graph
        if getattr(request.app.state, "mcp_server", None) is not None:
            request.app.state.mcp_server.event_index = active_index
            request.app.state.mcp_server.graph_store = new_graph
            request.app.state.mcp_server.rag_pipeline = request.app.state.rag_pipeline
        radar_api_base = load_agent_settings(project_root=root).radar_api_base
        if req.resync:
            try:
                sync_stats = await active_index.sync_from_radar_db(
                    radar_db, radar_api_base=radar_api_base
                )
            except EmbeddingUnavailableError as exc:
                raise HTTPException(
                    status_code=503,
                    detail=f"Embedding 配置已保存，但新向量模型调用失败、索引未重建：{exc}",
                )
            if active_index.count_docs() > 0 and new_graph.stats().get("nodes", 0) == 0:
                new_graph.rebuild_from_index()
        else:
            _track_background_task(
                asyncio.create_task(
                    _sync_index_safely(active_index, radar_db, radar_api_base)
                )
            )
    else:
        active_index = getattr(request.app.state, "event_index", None)

    return {
        "ok": True,
        **emb.safe_summary(),
        "provider_name": new_name,
        "reranker_name": getattr(new_reranker, "reranker_name", "heuristic-multifactor"),
        "active_dimension": int(getattr(new_provider, "dimension", 256) or 256),
        "index_docs": active_index.count_docs() if active_index is not None else 0,
        "sync_stats": sync_stats,
    }


@app.post("/api/agent/embedding/models")
async def list_embedding_models(req: EmbeddingModelsRequest, request: Request) -> dict:
    root = getattr(request.app.state, "project_root", None) or Path(__file__).resolve().parent.parent
    return await fetch_embedding_models(
        base_url=req.base_url or "",
        api_key=req.key or "",
        project_root=root,
    )


@app.get("/api/agent/location/districts")
async def list_city_districts(city: str = "北京") -> dict:
    clean_city = (city or "北京").strip() or "北京"
    return {
        "city": clean_city,
        "districts": get_suggested_districts(clean_city, limit=12),
    }


@app.post("/api/agent/location/resolve")
async def resolve_agent_location(req: LocationResolveRequest) -> dict:
    return resolve_location(
        city=req.city,
        lat=req.lat,
        lon=req.lon,
        district=req.district,
        area=req.area,
        source=req.source,
    )


@app.get("/api/agent/location/ip")
async def resolve_agent_location_by_ip(request: Request) -> dict:
    xff = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    real_ip = (request.headers.get("x-real-ip") or "").strip()
    client_host = request.client.host if request.client else ""
    client_ip = xff or real_ip or client_host
    return await resolve_location_by_ip(client_ip)


@app.get("/api/agent/graph")
async def graph_topology() -> dict:
    return {
        "engine": "langgraph-react",
        "mermaid": get_graph_mermaid(),
    }


@app.get("/api/agent/mcp/info")
async def mcp_info(request: Request) -> dict:
    mcp_srv: WeekendRadarMCPServer = request.app.state.mcp_server
    base_url = str(request.base_url).rstrip("/")
    from .mcp_server import MCP_PROMPTS, MCP_RESOURCES, MCP_RESOURCE_TEMPLATES, MCP_TOOLS, PROTOCOL_VERSION, SERVER_INFO

    return {
        "ok": True,
        "protocol_version": PROTOCOL_VERSION,
        "server": SERVER_INFO,
        "tools": [t["name"] for t in MCP_TOOLS],
        "resources": [r["uri"] for r in MCP_RESOURCES],
        "resource_templates": [t["uriTemplate"] for t in MCP_RESOURCE_TEMPLATES],
        "prompts": [p["name"] for p in MCP_PROMPTS],
        "client_configs": mcp_srv.client_config_examples(http_url=f"{base_url}/mcp"),
    }


@app.post("/mcp")
async def mcp_http_endpoint(request: Request) -> Response:
    _require_permission(request, "retrieval:read")
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            status_code=400,
            content={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
        )
    mcp_srv: WeekendRadarMCPServer = request.app.state.mcp_server
    resp = await mcp_srv.handle_jsonrpc(body)
    if resp is None:
        return Response(status_code=204)
    return JSONResponse(content=resp)


@app.get("/api/agent/skills")
async def list_agent_skills(request: Request, include_body: bool = False) -> dict:
    _require_permission(request, "skills:read")
    reg: SkillRegistry = request.app.state.skill_registry
    items = reg.list_skills(include_body=include_body)
    return {"ok": True, "skills_dir": str(reg.skills_dir), "count": len(items), "items": items}


@app.post("/api/agent/skills/reload")
async def reload_agent_skills(request: Request) -> dict:
    _require_permission(request, "skills:write")
    reg: SkillRegistry = request.app.state.skill_registry
    count = reg.reload()
    return {"ok": True, "count": count, "items": reg.list_skills()}


@app.put("/api/agent/skills/{skill_name}")
async def update_agent_skill(skill_name: str, request: Request) -> dict:
    _require_permission(request, "skills:write")
    body = await request.json()
    enabled = bool(body.get("enabled", True))
    reg: SkillRegistry = request.app.state.skill_registry
    spec = reg.set_enabled(skill_name, enabled)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"未找到技能：{skill_name}")
    return {"ok": True, "skill": spec.to_dict()}


@app.get("/.well-known/agent.json")
@app.get("/.well-known/agent-card.json")
async def a2a_agent_card(request: Request) -> dict:
    a2a_srv: WeekendRadarA2AServer = request.app.state.a2a_server
    base_url = str(request.base_url).rstrip("/")
    return a2a_srv.build_agent_card(base_url)


@app.get("/api/agent/a2a/info")
async def a2a_info(request: Request) -> dict:
    a2a_srv: WeekendRadarA2AServer = request.app.state.a2a_server
    base_url = str(request.base_url).rstrip("/")
    return {
        "ok": True,
        "agent_card_url": f"{base_url}/.well-known/agent.json",
        "rpc_url": f"{base_url}/a2a",
        "task_count": a2a_srv.task_store.count_tasks(),
        "card": a2a_srv.build_agent_card(base_url),
    }


@app.post("/a2a")
async def a2a_rpc_endpoint(request: Request) -> Response:
    _require_permission(request, "a2a:use")
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            status_code=400,
            content={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
        )

    a2a_srv: WeekendRadarA2AServer = request.app.state.a2a_server
    role = _get_role(request, None)

    async def _run_chat(chat_req: AgentChatRequest) -> AgentSyncResponse:
        rt = _require_runtime(request, user_id=chat_req.context.userId or "a2a-client")
        return await run_graph_sync(chat_req, **_chat_run_kwargs(request, rt, user_role=role))

    async def _resume(resume_req: AgentResumeRequest) -> AgentSyncResponse:
        rt = _require_runtime(
            request, user_id=await _resume_user_id(request, resume_req.run_id)
        )
        return await resume_graph_sync(resume_req, **_resume_run_kwargs(request, rt))

    if isinstance(body, dict) and body.get("method") == "message/stream":
        async def _a2a_sse() -> AsyncGenerator[str, None]:
            async for ev in a2a_srv.stream_jsonrpc(
                body, run_chat_fn=_run_chat, resume_fn=_resume
            ):
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            _a2a_sse(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    resp = await a2a_srv.handle_jsonrpc(
        body, run_chat_fn=_run_chat, resume_fn=_resume
    )
    if resp is None:
        return Response(status_code=204)
    return JSONResponse(content=resp)


@app.get("/api/agent/runs/{run_id}")
async def get_run_checkpoint(run_id: str, request: Request) -> dict:
    state = await get_graph_run_state(request.app.state.checkpointer, run_id)
    if state is None:
        raise HTTPException(status_code=404, detail="未找到该运行会话")
    # A checkpoint holds the full transcript (user input, tool args, answer), so it is
    # scoped to the run's owner rather than readable by anyone who knows the run_id.
    _require_user_scope(request, str(state.get("user_id") or "default"))
    return state


class CreateMemoryRequest(BaseModel):
    user_id: str = Field(default="default", max_length=64)
    content: str = Field(min_length=1, max_length=200)
    kind: Literal["preference", "fact", "constraint", "experience"] = "preference"
    city: str = Field(default="", max_length=32)


@app.get("/api/agent/memory")
async def list_user_memories(
    request: Request, user_id: str = "default", limit: int = 30
) -> dict:
    _require_user_scope(request, user_id)
    backend = request.app.state.memory_backend
    items = await backend.list_memories(user_id, limit=max(1, min(100, limit)))
    return {
        "user_id": user_id,
        "backend": backend.backend_name(),
        "items": [it.to_dict() for it in items],
    }


@app.post("/api/agent/memory")
async def create_user_memory(req: CreateMemoryRequest, request: Request) -> dict:
    _require_user_scope(request, req.user_id)
    content = req.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="记忆内容不能为空")
    now = time.time()
    item = MemoryItem(
        id=f"manual-{uuid.uuid4().hex[:12]}",
        user_id=req.user_id,
        kind=req.kind,
        content=content,
        city=req.city.strip(),
        confidence=0.95,
        source="manual",
        created_at=now,
        updated_at=now,
    )
    backend = request.app.state.memory_backend
    await backend.retain(req.user_id, [item])
    profile_store: UserProfileStore = request.app.state.profile_store
    profile = profile_store.sync_from_memories(req.user_id, [item])
    return {"ok": True, "item": item.to_dict(), "profile": profile.to_dict()}


@app.delete("/api/agent/memory/{memory_id}")
async def delete_user_memory(
    memory_id: str, request: Request, user_id: str = "default"
) -> dict:
    _require_user_scope(request, user_id)
    backend = request.app.state.memory_backend
    deleted = await backend.delete_memory(user_id, memory_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="未找到该记忆条目")
    return {"ok": True, "deleted": memory_id}


@app.get("/api/agent/traces")
async def list_agent_traces(
    request: Request, limit: int = 20, user_id: Optional[str] = None
) -> dict:
    role = _require_permission(request, "traces:read")
    trace_store: TraceStore = request.app.state.trace_store
    # Traces carry full prompts and tool arguments, so a non-admin caller may only list
    # their own; without an X-Agent-User identity they get nothing rather than everyone's.
    # Listing across users is the separate "traces:all" permission.
    if ROLE_RANK[role] < ROLE_RANK[PERMISSION_MIN_ROLE["traces:all"]]:
        actor_uid = (request.headers.get("x-agent-user") or "").strip()
        if not actor_uid:
            return {"items": []}
        user_id = actor_uid
    items = trace_store.list_traces(limit=max(1, min(100, limit)), user_id=user_id)
    return {"items": items}


@app.get("/api/agent/traces/{trace_id}")
async def get_agent_trace(trace_id: str, request: Request) -> dict:
    role = _require_permission(request, "traces:read")
    trace_store: TraceStore = request.app.state.trace_store
    item = trace_store.get_trace(trace_id)
    if item is None:
        raise HTTPException(status_code=404, detail="未找到对应链路追踪记录")
    if ROLE_RANK[role] < ROLE_RANK[PERMISSION_MIN_ROLE["traces:all"]]:
        actor_uid = (request.headers.get("x-agent-user") or "").strip()
        if not actor_uid or str(item.get("user_id") or "") != actor_uid:
            raise HTTPException(status_code=403, detail="权限不足：仅可查看本人的链路追踪记录。")
    return item


@app.get("/api/agent/eval/runs")
async def list_eval_runs(request: Request, limit: int = 20) -> dict:
    """History of scheduled LLM-as-a-Judge runs, newest first."""
    _require_permission(request, "traces:read")
    store: EvalRunStore = request.app.state.eval_run_store
    settings = load_agent_settings()
    return {
        "schedule": {
            "enabled": settings.eval_schedule_enabled,
            "time": settings.eval_schedule_time,
            "alert_drop": settings.eval_alert_drop,
            "alert_cooldown_hours": settings.eval_alert_cooldown_hours,
        },
        "items": store.list_runs(limit=max(1, min(100, limit))),
    }


@app.post("/api/agent/chat")
async def chat_stream(req: AgentChatRequest, request: Request) -> StreamingResponse:
    _enforce_rate_limit(request, req.context.userId or "")
    role = _get_role(request, req.context.userRole)
    settings = load_agent_settings()

    async def event_generator() -> AsyncGenerator[str, None]:
        if settings.needs_api_key:
            yield _format_sse("error", {"type": "error", "message": _missing_key_message(settings)})
            yield _format_sse("done", {"type": "done"})
            return

        rt = _build_request_runtime(
            request, settings=settings, user_id=req.context.userId or "default"
        )
        try:
            async for ev in run_graph_stream(req, **_chat_run_kwargs(request, rt, user_role=role)):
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
    _enforce_rate_limit(request, req.context.userId or "")
    role = _get_role(request, req.context.userRole)
    rt = _require_runtime(request, user_id=req.context.userId or "default")
    try:
        return await run_graph_sync(req, **_chat_run_kwargs(request, rt, user_role=role))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=_format_agent_error(exc))


@app.post("/api/agent/resume")
async def resume_stream(resume_req: AgentResumeRequest, request: Request) -> StreamingResponse:
    _enforce_rate_limit(request, "")
    settings = load_agent_settings()
    if not resume_req.idempotencyKey:
        hdr_key = (request.headers.get("idempotency-key") or "").strip()
        if hdr_key:
            resume_req.idempotencyKey = hdr_key

    async def event_generator() -> AsyncGenerator[str, None]:
        if settings.needs_api_key:
            yield _format_sse("error", {"type": "error", "message": _missing_key_message(settings)})
            yield _format_sse("done", {"type": "done"})
            return

        rt = _build_request_runtime(
            request,
            settings=settings,
            user_id=await _resume_user_id(request, resume_req.run_id),
        )
        try:
            async for ev in resume_graph_stream(resume_req, **_resume_run_kwargs(request, rt)):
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
    _enforce_rate_limit(request, "")
    settings = load_agent_settings()
    if settings.needs_api_key:
        raise HTTPException(status_code=400, detail=_missing_key_message(settings))
    if not resume_req.idempotencyKey:
        hdr_key = (request.headers.get("idempotency-key") or "").strip()
        if hdr_key:
            resume_req.idempotencyKey = hdr_key
    rt = _build_request_runtime(
        request,
        settings=settings,
        user_id=await _resume_user_id(request, resume_req.run_id),
    )
    try:
        return await resume_graph_sync(resume_req, **_resume_run_kwargs(request, rt))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=_format_agent_error(exc))
