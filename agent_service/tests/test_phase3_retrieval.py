from __future__ import annotations

import math
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver

from agent_service.eval.retrieval_eval import (
    BENCHMARK_EVENTS,
    evaluate_retrieval_pipelines_async,
    mrr_score,
    ndcg_at_k,
    recall_at_k,
    render_retrieval_eval_markdown,
)
from agent_service.graph import run_graph_sync
from agent_service.memory import MemoryItem, SqliteMemoryBackend
from agent_service.prompts import REACT_STATIC_SYSTEM_PROMPT
from agent_service.retrieval import (
    AgenticRAGPipeline,
    CrossEncoderAPIReranker,
    EventIndexStore,
    HeuristicMultiFactorReranker,
    HybridRetriever,
    LocalHashEmbeddingProvider,
    OpenAICompatibleEmbeddingProvider,
    UserProfileStore,
    apply_personalization,
)
from agent_service.schemas import (
    AgentChatContext,
    AgentChatRequest,
    AgentStructuredAnswer,
    RecommendedEvent,
)
from agent_service.server import app
from agent_service.tools import build_radar_tools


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


class Phase3RetrievalTests(unittest.IsolatedAsyncioTestCase):
    async def test_embeddings_local_and_openai_compatible_with_fallback(self) -> None:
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

        # Fallback when remote fails
        def err_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("down", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(err_handler)) as bad_client:
            remote_bad = OpenAICompatibleEmbeddingProvider(
                "http://127.0.0.1:9999", "k", "emb", dimension=64, client=bad_client
            )
            fb = await remote_bad.embed_query("免费看展")
            self.assertEqual(len(fb), 64)
            self.assertAlmostEqual(math.sqrt(sum(x * x for x in fb)), 1.0, places=4)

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
                "evaluation_suite",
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


if __name__ == "__main__":
    unittest.main()
