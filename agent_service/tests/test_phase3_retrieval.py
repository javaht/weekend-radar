from __future__ import annotations

import json
import math
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver

from agent_service.config import (
    fetch_embedding_models,
    load_embedding_settings,
    normalize_embedding_base_url,
    save_embedding_settings,
)

from agent_service.eval.retrieval_eval import (
    BENCHMARK_EVENTS,
    evaluate_retrieval_pipelines_async,
    mrr_score,
    ndcg_at_k,
    recall_at_k,
    render_retrieval_eval_markdown,
)
from agent_service.graph import resume_graph_sync, run_graph_sync
from agent_service.graph.nodes import _safe_retain_memories, make_input_guard_node
from agent_service.memory import MemoryItem, SqliteMemoryBackend
from agent_service.retrieval.vector_store import RetrievedEvent
from agent_service.prompts import REACT_STATIC_SYSTEM_PROMPT
from agent_service.retrieval import (
    AgenticRAGPipeline,
    CrossEncoderAPIReranker,
    EmbeddingUnavailableError,
    EventIndexStore,
    HeuristicMultiFactorReranker,
    HybridRetriever,
    LocalHashEmbeddingProvider,
    OpenAICompatibleEmbeddingProvider,
    UserProfileStore,
    apply_personalization,
    create_reranker,
)
from agent_service.schemas import (
    AgentChatContext,
    AgentChatRequest,
    AgentResumeRequest,
    AgentStructuredAnswer,
    RecommendedEvent,
)
from agent_service.server import app
from agent_service.tools import build_radar_tools
from agent_service.tools.cache import ReadOnlyToolCache


class _FakeStructuredRunner:
    def __init__(self, result: Any) -> None:
        self._result = result

    async def ainvoke(self, messages: Any) -> Any:
        return self._result


class _FakeChatModel:
    def __init__(self, tool_responses: list[AIMessage], structured_result: Any) -> None:
        self._tool_responses = list(tool_responses)
        self._structured_result = structured_result
        self.tool_call_history: list[list[Any]] = []

    def bind_tools(self, tools: list[Any]) -> "_FakeBoundModel":
        return _FakeBoundModel(self)

    def with_structured_output(
        self, schema: Any, method: str = "function_calling"
    ) -> _FakeStructuredRunner:
        return _FakeStructuredRunner(self._structured_result)


class _FakeBoundModel:
    def __init__(self, parent: _FakeChatModel) -> None:
        self._parent = parent

    async def ainvoke(self, messages: Any) -> AIMessage:
        self._parent.tool_call_history.append(list(messages))
        if self._parent._tool_responses:
            return self._parent._tool_responses.pop(0)
        return AIMessage(content="完成。")


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _make_radar_db(path: Path, *, district: str = "") -> None:
    c = sqlite3.connect(str(path))
    c.execute(
        """
        CREATE TABLE events (
            id INTEGER PRIMARY KEY, name TEXT, start_date TEXT, end_date TEXT,
            venue TEXT, price_text TEXT, is_free INTEGER, category TEXT, url TEXT,
            note TEXT, city TEXT, district TEXT, short_title TEXT, vibe_tags TEXT,
            ai_comment TEXT, status TEXT
        )
        """
    )
    c.execute(
        "INSERT INTO events VALUES (9001,'测试深圳科技展','2026-12-19','2026-12-19','南山科兴','免费',1,'exhibition','https://ex.com/9001','','深圳',?,'','AI,室内','免费室内科技展','active')",
        (district,),
    )
    c.commit()
    c.close()


def _add_radar_event(path: Path, event_id: int, name: str) -> None:
    c = sqlite3.connect(str(path))
    c.execute(
        "INSERT INTO events VALUES (?,?,'2026-12-20','2026-12-20','深圳湾公园','免费',1,'outdoor',?,'','深圳','','','亲子','户外活动','active')",
        (event_id, name, f"https://ex.com/{event_id}"),
    )
    c.commit()
    c.close()


class Phase3RetrievalTests(unittest.IsolatedAsyncioTestCase):
    async def test_embeddings_local_and_openai_compatible_and_unavailable(self) -> None:
        local = LocalHashEmbeddingProvider(dimension=256)
        v_rain, v_museum, v_camp = await local.embed_texts(
            [
                "雨天安静文艺看展",
                "室内美术馆当代艺术展览",
                "郊外草坪露营徒步登山",
            ]
        )
        self.assertEqual(len(v_rain), 256)
        self.assertAlmostEqual(math.sqrt(sum(x * x for x in v_rain)), 1.0, places=4)
        self.assertGreater(_cosine(v_rain, v_museum), _cosine(v_rain, v_camp))

        # Mock remote /v1/embeddings endpoint
        def ok_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": 0, "embedding": [1.0, 0.0, 0.0, 0.0]},
                        {"index": 1, "embedding": [0.0, 3.0, 4.0, 0.0]},
                    ]
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as client:
            remote = OpenAICompatibleEmbeddingProvider(
                "http://127.0.0.1:9999", "k", "text-embedding-3-small", dimension=4, client=client
            )
            vecs = await remote.embed_texts(["a", "b"])
            self.assertEqual(len(vecs), 2)
            self.assertAlmostEqual(vecs[1][1], 0.6, places=4)
            self.assertAlmostEqual(vecs[1][2], 0.8, places=4)

        # When the remote fails the provider must refuse instead of handing back hash vectors:
        # a same-dimension vector from another space would silently corrupt the index
        def err_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("down", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(err_handler)) as bad_client:
            remote_bad = OpenAICompatibleEmbeddingProvider(
                "http://127.0.0.1:9999", "k", "emb", dimension=64, client=bad_client
            )
            with self.assertRaises(EmbeddingUnavailableError):
                await remote_bad.embed_query("免费看展")

    async def test_remote_embedding_failure_degrades_to_bm25_and_keeps_index_clean(self) -> None:
        def ok_handler(request: httpx.Request) -> httpx.Response:
            inputs = json.loads(request.content)["input"]
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": i, "embedding": [1.0, 0.0, 0.0, 0.0]} for i in range(len(inputs))
                    ]
                },
            )

        def err_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("down", request=request)

        sample = BENCHMARK_EVENTS[:4]
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(err_handler)) as bad_client,
            httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as ok_client,
        ):
            # Write path: a failing remote leaves the index untouched rather than storing foreign vectors
            failing = OpenAICompatibleEmbeddingProvider(
                "http://127.0.0.1:9999", "k", "emb", dimension=4, client=bad_client
            )
            store = EventIndexStore(db_path=":memory:", embedding_provider=failing)
            try:
                with self.assertRaises(EmbeddingUnavailableError):
                    await store.sync_events(sample)
                self.assertEqual(store.count_docs(), 0)

                # Read path: once the remote goes down, the vector channel drops out and BM25 carries the search
                remote = OpenAICompatibleEmbeddingProvider(
                    "http://127.0.0.1:9999", "k", "emb", dimension=4, client=ok_client
                )
                store.embedding_provider = remote
                await store.sync_events(sample)
                remote._client = bad_client
                self.assertEqual(await store.vector_search("艺术展", top_k=3), [])

                hits = await HybridRetriever(store).search("艺术展", top_k=5)
                self.assertTrue(hits)
                self.assertTrue(all(h.matched_channels == ["bm25"] for h in hits))
                self.assertTrue(all(h.vec_score == 0.0 for h in hits))
            finally:
                store.close()

    async def test_sync_takes_derived_district_from_radar_api_and_refreshes_on_source_change(
        self,
    ) -> None:
        seen_params: list[dict[str, str]] = []

        def api_handler(request: httpx.Request) -> httpx.Response:
            seen_params.append(dict(request.url.params))
            return httpx.Response(
                200,
                json={
                    "total": 1,
                    "items": [{"id": 9001, "name": "测试深圳科技展", "district": "南山区"}],
                },
            )

        with tempfile.TemporaryDirectory() as tmp:
            rdb = Path(tmp) / "radar.sqlite"
            _make_radar_db(rdb)  # raw district column is empty
            store = EventIndexStore(
                db_path=":memory:", embedding_provider=LocalHashEmbeddingProvider(dimension=64)
            )
            api_client = httpx.AsyncClient(transport=httpx.MockTransport(api_handler))
            try:
                stats = await store.sync_from_radar_db(
                    rdb, radar_api_base="http://127.0.0.1:8000", http_client=api_client
                )
                self.assertEqual(stats["indexed"], 1)
                self.assertEqual(
                    seen_params,
                    [{"city": "深圳", "status": "active", "limit": "500", "offset": "0"}],
                )
                # District comes from the API's read-time derivation, not the empty raw column
                self.assertEqual(store.get_events_by_ids([9001])[9001].district, "南山区")
                self.assertFalse(store._derived_refresh_pending)

                # Source unchanged -> the freshness check is a no-op
                self.assertIsNone(await store.ensure_fresh(min_interval=0))

                # Rust crawls a new event -> the DB file changes -> next check re-syncs incrementally
                _add_radar_event(rdb, 9002, "测试深圳户外市集")
                future = time.time() + 5
                os.utime(rdb, (future, future))
                refreshed = await store.ensure_fresh(min_interval=0)
                self.assertEqual(refreshed["indexed"], 1)
                self.assertEqual(store.count_docs(), 2)

                # Throttled: another change inside min_interval waits for the next check
                _add_radar_event(rdb, 9003, "测试深圳亲子活动")
                self.assertIsNone(await store.ensure_fresh(min_interval=3600))
                self.assertEqual(store.count_docs(), 2)
            finally:
                await api_client.aclose()
                store.close()

    async def test_sync_falls_back_to_raw_columns_while_radar_api_is_down(self) -> None:
        def err_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("down", request=request)

        with tempfile.TemporaryDirectory() as tmp:
            rdb = Path(tmp) / "radar.sqlite"
            _make_radar_db(rdb, district="福田区")
            store = EventIndexStore(
                db_path=":memory:", embedding_provider=LocalHashEmbeddingProvider(dimension=64)
            )
            try:
                async with httpx.AsyncClient(transport=httpx.MockTransport(err_handler)) as bad_client:
                    stats = await store.sync_from_radar_db(
                        rdb, radar_api_base="http://127.0.0.1:8000", http_client=bad_client
                    )
                self.assertEqual(stats["indexed"], 1)
                self.assertEqual(store.get_events_by_ids([9001])[9001].district, "福田区")

                # Usable, but flagged as missing derived fields so the next freshness check retries
                self.assertTrue(store._derived_refresh_pending)
                store._radar_api_base = None  # retry without the API to keep this test offline
                with patch.object(
                    store, "sync_from_radar_db", wraps=store.sync_from_radar_db
                ) as resync:
                    self.assertIsNotNone(await store.ensure_fresh(min_interval=0))
                self.assertEqual(resync.call_count, 1)
                self.assertFalse(store._derived_refresh_pending)
            finally:
                store.close()

    async def test_sqlite_vec_fts5_incremental_sync_and_radar_db(self) -> None:
        store = EventIndexStore(
            db_path=":memory:",
            embedding_provider=LocalHashEmbeddingProvider(dimension=128),
        )
        try:
            sample = BENCHMARK_EVENTS[:6]
            s1 = await store.sync_events(sample)
            self.assertEqual(s1["indexed"], 6)
            self.assertEqual(s1["total"], 6)

            # Second sync skips all unchanged docs
            s2 = await store.sync_events(sample)
            self.assertEqual(s2["indexed"], 0)
            self.assertEqual(s2["skipped"], 6)

            # Modify 1 doc -> only 1 re-indexed
            modified = [dict(sample[0], ai_comment="新增亮点导览"), *sample[1:]]
            s3 = await store.sync_events(modified)
            self.assertEqual(s3["indexed"], 1)
            self.assertEqual(s3["skipped"], 5)

            vec_hits = await store.vector_search("雨天美术馆艺术展", city="北京", is_free=True, top_k=5)
            self.assertTrue(len(vec_hits) >= 1)
            self.assertTrue(all(h.is_free is True for h in vec_hits))

            bm25_hits = store.bm25_search("AI 开源开发者沙龙", city="北京", top_k=5)
            self.assertTrue(any(h.event_id == 1003 for h in bm25_hits))

            # Sync from temporary radar.sqlite
            with tempfile.TemporaryDirectory() as tmp:
                rdb = Path(tmp) / "radar.sqlite"
                c = sqlite3.connect(str(rdb))
                c.execute(
                    """
                    CREATE TABLE events (
                        id INTEGER PRIMARY KEY, name TEXT, start_date TEXT, end_date TEXT,
                        venue TEXT, price_text TEXT, is_free INTEGER, category TEXT, url TEXT,
                        note TEXT, city TEXT, district TEXT, short_title TEXT, vibe_tags TEXT,
                        ai_comment TEXT, status TEXT
                    )
                    """
                )
                c.execute(
                    "INSERT INTO events VALUES (9001,'测试深圳科技展','2026-12-19','2026-12-19','南山科兴','免费',1,'exhibition','https://ex.com/9001','','深圳','南山区','','AI,室内','免费室内科技展','active')"
                )
                c.commit()
                c.close()

                s_db = await store.sync_from_radar_db(rdb)
                self.assertEqual(s_db["indexed"], 1)
                self.assertEqual(s_db["total"], 1)
        finally:
            store.close()

    async def test_memory_negation_and_temporary_requests_do_not_boost_genres(self) -> None:
        memories = SqliteMemoryBackend(":memory:")
        profiles = UserProfileStore(":memory:")
        self.addCleanup(memories.close)
        self.addCleanup(profiles.close)
        for query in ("喜欢展览但不喜欢市集/漫展", "这周末我在海淀，想看免费室内市集，预算50元以内"):
            await _safe_retain_memories(memories, profiles, "u", query, "北京", "海淀区", [])
        profile = profiles.record_turn_interaction("u", query="不喜欢市集和漫展")
        self.assertEqual(profile.interaction_count, 3)
        self.assertEqual(set(profile.preferred_genres), {"exhibition"})
        self.assertEqual(set(profile.disliked_genres), {"market", "anime"})
        self.assertFalse(profile.preferred_cities or profile.preferred_districts)
        self.assertFalse(profile.prefer_free or profile.prefer_indoor)
        self.assertIsNone(profile.max_budget)
        self.assertEqual(len(await memories.list_memories("u")), 3)
        ranked = apply_personalization([RetrievedEvent(1, "市集"), RetrievedEvent(2, "讲座")], profile)
        self.assertEqual([e.event_id for e in ranked], [2, 1])

    async def test_memory_corrections_supersede_history_without_relearning_on_recall(self) -> None:
        memories = SqliteMemoryBackend(":memory:")
        profiles = UserProfileStore(":memory:")
        self.addCleanup(memories.close)
        self.addCleanup(profiles.close)
        guard = make_input_guard_node(memory_backend=memories, profile_store=profiles)
        await _safe_retain_memories(memories, profiles, "u", "喜欢市集，不喜欢漫展，预算100元以内", "北京", "", [])
        correction = "我不再喜欢市集，现在喜欢漫展，预算提高到300元"
        preview = await guard({"user_id": "u", "user_input": correction})
        self.assertFalse(preview["memories_text"] or preview["profile_summary"])
        self.assertEqual(profiles.get_profile("u").max_budget, 100)
        await _safe_retain_memories(memories, profiles, "u", correction, "北京", "", [])
        saved = profiles.get_profile("u")
        self.assertEqual(saved.max_budget, 300)
        self.assertEqual(set(saved.preferred_genres), {"anime"})
        self.assertEqual(set(saved.disliked_genres), {"market"})
        for _ in range(2):
            ctx = await guard({"user_id": "u", "user_input": "有什么活动？"})
            self.assertEqual(ctx["profile_summary"], saved.to_context_summary())
            self.assertIn("300", ctx["memories_text"])
            self.assertNotIn("100", ctx["memories_text"])
            self.assertNotIn("不喜欢漫展", ctx["memories_text"])
            self.assertEqual(len(ctx["recalled_memories"]), 3)
        self.assertEqual(profiles.get_profile("u"), saved)
        self.assertEqual(len(await memories.list_memories("u")), 6)

    async def test_budget_only_profile_filters_stale_recall_and_ranks_by_new_limit(self) -> None:
        profiles = UserProfileStore(":memory:")
        self.addCleanup(profiles.close)
        old = MemoryItem("old", "u", "preference", "预算100元以内")
        profiles.sync_from_memories("u", [old])
        profile = profiles.sync_from_memories("u", [MemoryItem("new", "u", "preference", "预算300元以内")])
        self.assertTrue(profile.has_signal)
        self.assertFalse(profile.prefer_free)
        self.assertEqual(profiles.context_for_turn("u", "有什么活动？", [old]), ("预算≤300元", []))
        paid = RetrievedEvent(1, "讲座", price="200元", is_free=False)
        apply_personalization([paid], profile)
        self.assertGreater(paid.profile_affinity, 0.25)

    async def test_hybrid_reranker_agentic_rag_and_personalization(self) -> None:
        index_store = EventIndexStore(
            db_path=":memory:",
            embedding_provider=LocalHashEmbeddingProvider(dimension=256),
        )
        profile_store = UserProfileStore(db_path=":memory:")
        try:
            await index_store.sync_events(BENCHMARK_EVENTS)
            retriever = HybridRetriever(index_store)

            # Cross-Encoder API reranker contract + fallback
            def rerank_handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {"index": 1, "relevance_score": 0.96},
                            {"index": 0, "relevance_score": 0.72},
                        ]
                    },
                )

            cands = await retriever.search("看展", city="北京", top_k=4, mode="hybrid")
            self.assertGreaterEqual(len(cands), 2)
            async with httpx.AsyncClient(transport=httpx.MockTransport(rerank_handler)) as rc:
                ce = CrossEncoderAPIReranker(
                    "http://127.0.0.1:9999", "key", "bge-reranker", client=rc
                )
                reranked = await ce.rerank("看展", list(cands), top_k=2)
                self.assertEqual(reranked[0].event_id, cands[1].event_id)
                self.assertAlmostEqual(reranked[0].rerank_score, 0.96, places=2)

            # Agentic RAG self-corrective relaxation when strict district + is_free yields empty
            rag = AgenticRAGPipeline(
                retriever, HeuristicMultiFactorReranker(), profile_store=profile_store
            )
            res = await rag.search(
                "西城区 免费 脱口秀", city="北京", district="西城区", is_free=True, top_k=5
            )
            self.assertTrue(res["ok"])
            self.assertGreater(res["returned"], 0)
            self.assertTrue(res["rag_trace"]["used_fallback"])
            self.assertTrue(res["rag_trace"]["relaxed_filters"])

            # UserProfile built from memories boosts朝阳免费室内展 and penalizes话剧/户外
            profile_store.sync_from_memories(
                "u_pref",
                [
                    MemoryItem("m1", "u_pref", "preference", "喜欢朝阳区免费室内展览", city="北京", confidence=0.9),
                    MemoryItem("m2", "u_pref", "preference", "不喜欢户外露营和话剧", city="北京", confidence=0.9),
                ],
            )
            raw_list = await retriever.search("展览", city="北京", top_k=10, mode="hybrid")
            personalized = apply_personalization(list(raw_list), profile_store.get_profile("u_pref"))
            top_ids = [e.event_id for e in personalized[:3]]
            self.assertTrue(1001 in top_ids or 1011 in top_ids)
            by_id = {e.event_id: e for e in personalized}
            if 1007 in by_id:
                self.assertGreater(by_id[1001].profile_affinity, by_id[1007].profile_affinity)
            self.assertTrue(any(personalized[0].personalization_reasons))
        finally:
            index_store.close()
            profile_store.close()

    async def test_event_feedback_reranks_once_before_top_k_and_undo_restores_order(self) -> None:
        index = EventIndexStore(db_path=":memory:", embedding_provider=LocalHashEmbeddingProvider(dimension=256))
        self.addCleanup(index.close)
        profiles = UserProfileStore(db_path=":memory:")
        self.addCleanup(profiles.close)
        # Same name and date, different IDs. Only explicitly marked events may change.
        await index.sync_events([{**BENCHMARK_EVENTS[0], "id": i} for i in (1, 2, 3)])
        rag = AgenticRAGPipeline(HybridRetriever(index), HeuristicMultiFactorReranker(), profiles)
        args = {"query": "当代艺术导览", "user_id": "alice", "top_k": 3}
        original = await rag.search(**args)
        first, second, last = original["items"]
        marks = {str(first["id"]): "hidden", str(last["id"]): "want"}
        for _ in range(2):
            result = await rag.search(**args, event_feedback=marks)
            self.assertEqual([it["id"] for it in result["items"]], [last["id"], second["id"]])
            boosted = result["items"][0]
            self.assertEqual(boosted["personalization_reasons"], ["已标记想去"])
            self.assertAlmostEqual(boosted["scores"]["final"], min(1, last["scores"]["final"] + 0.1), places=3)
            self.assertEqual(result["rag_trace"]["feedback_hidden"], 1)
        one = await rag.search(**{**args, "top_k": 1}, event_feedback=marks)
        self.assertEqual(one["items"][0]["id"], last["id"])
        self.assertEqual((await rag.search(**args, event_feedback={}))["items"], original["items"])
        self.assertFalse(profiles.get_profile("alice").has_signal)
        self.assertEqual(profiles.get_profile("alice").interaction_count, 0)

    async def test_hidden_event_cannot_reenter_via_itinerary_fallback(self) -> None:
        index = EventIndexStore(db_path=":memory:", embedding_provider=LocalHashEmbeddingProvider(dimension=128))
        self.addCleanup(index.close)
        event = {**BENCHMARK_EVENTS[0], "start_date": "2026-12-19", "end_date": "2026-12-19"}
        await index.sync_events([event])
        rag = AgenticRAGPipeline(HybridRetriever(index), HeuristicMultiFactorReranker())
        paths = []

        def handler(req: httpx.Request) -> httpx.Response:
            paths.append(req.url.path)
            return httpx.Response(200, json={"items": [event]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            tools = build_radar_tools(client=client, rag_pipeline=rag, reference_date=date(2026, 12, 18))
            by_name = {tool.name: tool for tool in tools}
            config = {"configurable": {"event_feedback": {"1001": "hidden"}}}
            search = await by_name["semantic_search_events"].ainvoke({"query": "艺术导览"}, config=config)
            self.assertEqual(json.loads(search)["items"], [])
            self.assertNotIn("/api/events", paths)
            plan = await by_name["plan_tot_itinerary"].ainvoke({"day": "sat"}, config=config)
            self.assertIn("/api/events", paths)
            self.assertFalse(json.loads(plan)["best_branch"])

    async def test_event_feedback_checkpoint_owner_cache_and_structured_fallback(self) -> None:
        cache = ReadOnlyToolCache()
        marks = {"1001": "hidden"}
        event = BENCHMARK_EVENTS[0]
        transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"items": [event]}))
        async with httpx.AsyncClient(transport=transport) as client:
            for owner, expected, cached in [(None, [], False), ("bob", [], True), ("alice", [1001], False)]:
                llm = _FakeChatModel([
                    AIMessage(content="", tool_calls=[{"id": "clarify", "name": "ask_user_clarification",
                              "args": {"question": "看什么活动？"}}]),
                    AIMessage(content="", tool_calls=[{"id": "find", "name": "semantic_search_events",
                              "args": {"query": "当代艺术导览", "city": "北京"}}]),
                    AIMessage(content="完成"),
                ], AgentStructuredAnswer(summary="完成"))
                cp = MemorySaver()
                kwargs = dict(llm=llm, tools=build_radar_tools(client=client, user_id="alice"),
                              checkpointer=cp, tool_cache=cache)
                paused = await run_graph_sync(AgentChatRequest(
                    message="推荐活动", context=AgentChatContext(userId="alice", eventFeedback=marks),
                ), **kwargs)
                self.assertEqual(paused.status, "interrupted")
                resumed = await resume_graph_sync(AgentResumeRequest(
                    run_id=paused.run_id, decision="clarify", custom_input="看展",
                    context=AgentChatContext(userId=owner, eventFeedback={}) if owner else None,
                ), **kwargs)
                self.assertEqual(resumed.status, "completed")
                self.assertTrue(resumed.trace[-1].ok, resumed.trace[-1])
                self.assertEqual(resumed.trace[-1].cache_hit, cached)
                checkpoint = await cp.aget({"configurable": {"thread_id": paused.run_id}})
                obs = json.loads(checkpoint["channel_values"]["observations"][-1])
                self.assertEqual([it["id"] for it in obs["items"]], expected)

    async def test_agent_integration_uses_semantic_rag_and_keeps_kv_cache_static(self) -> None:
        index_store = EventIndexStore(
            db_path=":memory:",
            embedding_provider=LocalHashEmbeddingProvider(dimension=256),
        )
        mem_backend = SqliteMemoryBackend(db_path=":memory:")
        profile_store = UserProfileStore(db_path=":memory:")
        try:
            await index_store.sync_events(BENCHMARK_EVENTS)
            await mem_backend.retain(
                "u_rag",
                [
                    MemoryItem(
                        "m_r1",
                        "u_rag",
                        "preference",
                        "偏好朝阳区免费室内艺术展",
                        city="北京",
                        confidence=0.9,
                    )
                ],
            )
            rag = AgenticRAGPipeline(
                HybridRetriever(index_store),
                HeuristicMultiFactorReranker(),
                profile_store=profile_store,
            )
            tools = build_radar_tools(
                "http://127.0.0.1:8000", rag_pipeline=rag, user_id="u_rag"
            )
            fake_llm = _FakeChatModel(
                tool_responses=[
                    AIMessage(
                        content="调用语义检索工具。",
                        tool_calls=[
                            {
                                "id": "call_sem_1",
                                "name": "semantic_search_events",
                                "args": {"query": "雨天安静文艺看展", "city": "北京"},
                            }
                        ],
                    ),
                    AIMessage(content="已找到适合雨天看展的去处。"),
                ],
                structured_result=AgentStructuredAnswer(
                    summary="推荐去 UCCA 当代艺术免费周末导览，室内安静避雨。",
                    recommendations=[
                        RecommendedEvent(
                            name="UCCA 当代艺术免费周末导览",
                            date="2026-12-19",
                            district="朝阳区",
                            venue="798 艺术区 UCCA 尤伦斯当代艺术中心",
                            price="免费",
                            reason="契合雨天室内文艺需求与朝阳区偏好",
                            url="https://example.com/1001",
                        )
                    ],
                ),
            )
            resp = await run_graph_sync(
                AgentChatRequest(
                    message="雨天找个安静文艺看展的地方",
                    context=AgentChatContext(city="北京", userId="u_rag"),
                ),
                llm=fake_llm,
                tools=tools,
                checkpointer=MemorySaver(),
                memory_backend=mem_backend,
                profile_store=profile_store,
            )
            self.assertEqual(resp.status, "completed")
            self.assertEqual(resp.trace[0].tool_name, "semantic_search_events")
            self.assertTrue(resp.trace[0].ok)
            self.assertEqual(len(resp.answer.recommendations), 1)
            # Static system prompt stays untouched; profile_summary injected into dynamic HumanMessage
            sent_msgs = fake_llm.tool_call_history[0]
            self.assertIsInstance(sent_msgs[0], SystemMessage)
            self.assertEqual(sent_msgs[0].content, REACT_STATIC_SYSTEM_PROMPT)
            self.assertIn("用户画像摘要", sent_msgs[-1].content)
        finally:
            index_store.close()
            mem_backend.close()
            profile_store.close()

    async def test_retrieval_eval_metrics_and_five_pipeline_ablation(self) -> None:
        self.assertAlmostEqual(recall_at_k([1, 2, 3], {2, 4}, 3), 0.5)
        self.assertAlmostEqual(mrr_score([9, 2, 1], {1, 2}), 0.5)
        self.assertAlmostEqual(ndcg_at_k([1, 2], {1: 3, 2: 2}, 2), 1.0, places=4)

        report = await evaluate_retrieval_pipelines_async()
        self.assertEqual(report["query_count"], 20)
        pipes = report["pipelines"]
        for name in ("bm25", "vector", "hybrid", "hybrid_rerank", "agentic_rag"):
            self.assertIn(name, pipes)
        self.assertGreaterEqual(pipes["hybrid_rerank"]["recall@5"], 0.75)
        self.assertGreaterEqual(pipes["agentic_rag"]["ndcg@5"], 0.7)
        md = render_retrieval_eval_markdown(report)
        self.assertIn("hybrid_rerank", md)
        self.assertIn("agentic_rag", md)

    def test_fastapi_phase3_profile_and_retrieval_endpoints_smoke(self) -> None:
        with TestClient(app) as client:
            h = client.get("/api/agent/health").json()
            for feat in (
                "hybrid_rag_search",
                "user_profile_personalization",
            ):
                self.assertIn(feat, h["features"])
            self.assertIn("semantic_search_events", h["tools"])

            sync_res = client.post("/api/agent/retrieval/sync")
            self.assertEqual(sync_res.status_code, 200)
            self.assertTrue(sync_res.json()["ok"])

            search_res = client.post(
                "/api/agent/retrieval/search",
                json={"query": "免费展览", "city": "北京", "top_k": 3, "mode": "agentic"},
            )
            self.assertEqual(search_res.status_code, 200)
            self.assertTrue(search_res.json()["ok"])

            prof_res = client.get("/api/agent/profile?user_id=smoke_profile")
            self.assertEqual(prof_res.status_code, 200)
            self.assertEqual(prof_res.json()["user_id"], "smoke_profile")

    async def test_embedding_config_persistence_batching_dim_adapt_and_models_fetch(self) -> None:
        self.assertEqual(
            normalize_embedding_base_url("https://api.siliconflow.cn/v1/embedding"),
            "https://api.siliconflow.cn/v1",
        )
        self.assertEqual(
            normalize_embedding_base_url("http://100.89.91.18:3425"),
            "http://100.89.91.18:3425/v1",
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config.ini").write_text(
                "[llm]\nprovider = deepseek\n\n[embedding]\nbase_url =\nmodel =\nkey =\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                saved = save_embedding_settings(
                    base_url="https://api.siliconflow.cn/v1/embedding",
                    model="BAAI/bge-m3",
                    rerank_model="BAAI/bge-reranker-v2-m3",
                    api_key="sk-secret-emb-key",
                    project_root=root,
                )
                self.assertEqual(saved.base_url, "https://api.siliconflow.cn/v1")
                self.assertEqual(saved.model, "BAAI/bge-m3")
                self.assertEqual(saved.rerank_model, "BAAI/bge-reranker-v2-m3")
                self.assertEqual(saved.api_key, "sk-secret-emb-key")
                self.assertTrue(saved.key_configured)
                self.assertNotIn("sk-secret-emb-key", (root / "config.ini").read_text(encoding="utf-8"))
                self.assertIn("sk-secret-emb-key", (root / "config.local.ini").read_text(encoding="utf-8"))

                reranker = create_reranker(project_root=root)
                self.assertEqual(reranker.reranker_name, "cross-encoder:BAAI/bge-reranker-v2-m3")

                # Mask *** must NOT overwrite real secret
                after_mask = save_embedding_settings(api_key="***", project_root=root)
                self.assertEqual(after_mask.api_key, "sk-secret-emb-key")

                # clear_key removes secret cleanly
                cleared = save_embedding_settings(clear_key=True, project_root=root)
                self.assertEqual(cleared.api_key, "")
                self.assertFalse(cleared.key_configured)

            # Test batching (70 texts -> 32 + 32 + 6) + dynamic dim adaptation (256 -> 8)
            batch_sizes: list[int] = []

            def batch_handler(request: httpx.Request) -> httpx.Response:
                if str(request.url).endswith("/models"):
                    return httpx.Response(
                        200,
                        json={
                            "data": [
                                {"id": "deepseek-chat"},
                                {"id": "BAAI/bge-reranker-v2-m3"},
                                {"id": "BAAI/bge-m3"},
                                {"id": "group/bge"},
                            ]
                        },
                    )
                body = request.content.decode("utf-8")
                import json

                payload = json.loads(body)
                inp = payload["input"]
                batch_sizes.append(len(inp))
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {"index": idx, "embedding": [1.0 if j == (idx % 8) else 0.0 for j in range(8)]}
                            for idx in range(len(inp))
                        ]
                    },
                )

            async with httpx.AsyncClient(transport=httpx.MockTransport(batch_handler)) as client:
                with patch.dict(os.environ, {}, clear=True):
                    models_res = await fetch_embedding_models(
                        base_url="http://100.89.91.18:3425",
                        api_key="k",
                        project_root=root,
                        client=client,
                    )
                    self.assertTrue(models_res["ok"])
                    # Embedding models sorted ahead of chat/rerank models; rerank_models sorted with rerankers first
                    self.assertEqual(models_res["models"][:2], ["BAAI/bge-m3", "group/bge"])
                    self.assertEqual(models_res["rerank_models"][0], "BAAI/bge-reranker-v2-m3")

                provider = OpenAICompatibleEmbeddingProvider(
                    "http://100.89.91.18:3425",
                    "k",
                    "group/bge",
                    batch_size=32,
                    client=client,
                )
                vecs = await provider.embed_texts([f"doc {i}" for i in range(70)])
                self.assertEqual(batch_sizes, [32, 32, 6])
                self.assertEqual(len(vecs), 70)
                self.assertEqual(len(vecs[0]), 8)

                # EventIndexStore dynamically adapts vec0 dimension from initial 1024 to actual 8
                idx_store = EventIndexStore(
                    db_path=root / "dyn_index.sqlite",
                    embedding_provider=OpenAICompatibleEmbeddingProvider(
                        "http://100.89.91.18:3425",
                        "k",
                        "group/bge",
                        batch_size=32,
                        client=client,
                    ),
                )
                try:
                    stats = await idx_store.sync_events(BENCHMARK_EVENTS[:3])
                    self.assertEqual(stats["indexed"], 3)
                    self.assertEqual(idx_store._vec_dim, 8)
                    hits = await idx_store.vector_search("美术馆", city="北京", top_k=3)
                    self.assertGreaterEqual(len(hits), 1)
                finally:
                    idx_store.close()

    def test_fastapi_embedding_config_endpoints_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config.ini").write_text(
                "[embedding]\nbase_url =\nmodel =\nkey =\n", encoding="utf-8"
            )
            (root / "data").mkdir(parents=True, exist_ok=True)
            with TestClient(app) as client:
                orig_root = app.state.project_root
                orig_index = app.state.event_index
                orig_prov = app.state.embedding_provider
                try:
                    app.state.project_root = root
                    tmp_idx = EventIndexStore(
                        db_path=root / "event_index.sqlite",
                        embedding_provider=LocalHashEmbeddingProvider(dimension=256),
                    )
                    app.state.event_index = tmp_idx

                    with patch.dict(os.environ, {}, clear=True):
                        put_res = client.put(
                            "/api/agent/embedding/config",
                            json={
                                "base_url": "https://api.siliconflow.cn/v1",
                                "model": "BAAI/bge-m3",
                                "rerank_model": "BAAI/bge-reranker-v2-m3",
                                "key": "sk-api-test-key",
                            },
                        )
                        self.assertEqual(put_res.status_code, 200)
                        data = put_res.json()
                        self.assertEqual(data["model"], "BAAI/bge-m3")
                        self.assertEqual(data["rerank_model"], "BAAI/bge-reranker-v2-m3")
                        self.assertEqual(data["reranker_name"], "cross-encoder:BAAI/bge-reranker-v2-m3")
                        self.assertEqual(data["key"], "***")
                        self.assertTrue(data["key_configured"])
                        self.assertEqual(data["provider_name"], "openai-compatible:BAAI/bge-m3")

                        # /secret must not accept the single-user default-admin fallback:
                        # without an explicit role it is refused even though nothing is configured.
                        anon_res = client.get("/api/agent/embedding/secret")
                        self.assertEqual(anon_res.status_code, 403)

                        sec_res = client.get(
                            "/api/agent/embedding/secret",
                            headers={"X-Agent-Role": "admin"},
                        )
                        self.assertEqual(sec_res.status_code, 200)
                        self.assertEqual(sec_res.json()["value"], "sk-api-test-key")

                        # A non-admin role still cannot read the key
                        viewer_res = client.get(
                            "/api/agent/embedding/secret",
                            headers={"X-Agent-Role": "viewer"},
                        )
                        self.assertEqual(viewer_res.status_code, 403)

                        get_res = client.get("/api/agent/embedding/config")
                        self.assertEqual(get_res.status_code, 200)
                        self.assertEqual(get_res.json()["key"], "***")
                finally:
                    if getattr(app.state, "event_index", None) is not None and app.state.event_index is not orig_index:
                        app.state.event_index.close()
                    app.state.project_root = orig_root
                    app.state.event_index = orig_index
                    app.state.embedding_provider = orig_prov
                    if getattr(app.state, "hybrid_retriever", None) is not None:
                        app.state.hybrid_retriever.index_store = orig_index
                    app.state.reranker = create_reranker(project_root=orig_root)
                    if getattr(app.state, "rag_pipeline", None) is not None:
                        app.state.rag_pipeline.reranker = app.state.reranker


if __name__ == "__main__":
    unittest.main()
