from __future__ import annotations

import asyncio
import unittest
from typing import Any

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from agent_service.eval.retrieval_eval import (
    BENCHMARK_EVENTS,
    evaluate_retrieval_pipelines_async,
    render_retrieval_eval_markdown,
)
from agent_service.retrieval import (
    AgenticRAGPipeline,
    EventGraphStore,
    EventIndexStore,
    HeuristicMultiFactorReranker,
    HyDEGenerator,
    HybridRetriever,
    LocalHashEmbeddingProvider,
    hyde_vector_recall,
)
from agent_service.server import app


class _MockHyDELLM:
    def __init__(self, reply: str = "", exc: Exception | None = None, delay: float = 0.0) -> None:
        self.reply = reply
        self.exc = exc
        self.delay = delay
        self.calls = 0

    async def ainvoke(self, messages: Any) -> AIMessage:
        self.calls += 1
        if self.delay > 0:
            await asyncio.sleep(self.delay)
        if self.exc is not None:
            raise self.exc
        return AIMessage(content=self.reply)


class _SpyHyDEGenerator(HyDEGenerator):
    def __init__(self, llm: Any = None) -> None:
        super().__init__(llm=llm)
        self.call_count = 0

    async def generate_hypothetical_doc(
        self,
        query: str,
        *,
        city: str = "北京",
        district: str = "",
        is_free: bool | None = None,
    ) -> dict[str, Any]:
        self.call_count += 1
        return await super().generate_hypothetical_doc(
            query, city=city, district=district, is_free=is_free
        )


class HyDEAndGraphRAGTests(unittest.IsolatedAsyncioTestCase):
    async def test_hyde_generator_llm_and_fallback(self) -> None:
        long_text = (
            "```理想活动描述：这是一场位于北京朝阳区798艺术区美术馆的周末室内当代艺术展览，"
            "主打安静文艺与免费导览体验，适合雨天避雨打卡拍照与好友同行。"
            "场馆交通便利，展厅光影柔和，并提供丰富的当代艺术作品讲解与文创周边体验内容。"
            "额外超长尾巴文本用于验证截断逻辑，应当在安全长度附近被干净截断而不留下残缺符号。"
            "继续填充一些文字确保超出140个字符上限。```"
        )
        llm_ok = _MockHyDELLM(reply=long_text)
        gen = HyDEGenerator(llm=llm_ok, max_chars=120)
        res = await gen.generate_hypothetical_doc(
            "雨天安静看展", city="北京", district="朝阳区", is_free=True
        )
        self.assertEqual(res["source"], "llm")
        self.assertFalse(res["hypothetical_doc"].startswith("```"))
        self.assertLessEqual(len(res["hypothetical_doc"]), 120)
        self.assertEqual(llm_ok.calls, 1)

        # Error fallback
        gen_err = HyDEGenerator(llm=_MockHyDELLM(exc=RuntimeError("gateway down")))
        res_err = await gen_err.generate_hypothetical_doc("程序员AI沙龙", city="北京")
        self.assertEqual(res_err["source"], "heuristic_fallback")
        self.assertIn("北京", res_err["hypothetical_doc"])
        self.assertGreaterEqual(len(res_err["hypothetical_doc"]), 50)

        # Timeout fallback
        gen_to = HyDEGenerator(llm=_MockHyDELLM(reply="不会返回", delay=1.2), timeout=0.5)
        res_to = await gen_to.generate_hypothetical_doc("周末带娃科普", city="北京")
        self.assertEqual(res_to["source"], "heuristic_fallback")
        self.assertIn("科普", res_to["hypothetical_doc"])

        # Vector recall tagging
        store = EventIndexStore(
            db_path=":memory:", embedding_provider=LocalHashEmbeddingProvider(dimension=256)
        )
        try:
            await store.sync_events(BENCHMARK_EVENTS[:6])
            hits, meta = await hyde_vector_recall(
                gen_err, store, "AI 大模型开源聚会", city="北京", top_k=3
            )
            self.assertEqual(meta["source"], "heuristic_fallback")
            self.assertTrue(len(hits) > 0)
            for ev in hits:
                self.assertIn("hyde", ev.matched_channels)
        finally:
            store.close()

    async def test_hyde_only_triggers_on_weak_or_empty(self) -> None:
        store = EventIndexStore(
            db_path=":memory:", embedding_provider=LocalHashEmbeddingProvider(dimension=256)
        )
        graph_store = EventGraphStore(index_store=store)
        spy = _SpyHyDEGenerator(llm=None)
        try:
            await store.sync_events(BENCHMARK_EVENTS)
            retriever = HybridRetriever(store)
            reranker = HeuristicMultiFactorReranker()
            pipeline = AgenticRAGPipeline(
                retriever,
                reranker,
                hyde_generator=spy,
                graph_store=graph_store,
            )

            # Case 1: exact high-confidence match -> HyDE MUST NOT trigger (0 extra latency)
            res_strong = await pipeline.search(
                "五道口 AI 大模型与开源开发者沙龙",
                city="北京",
                top_k=5,
                use_personalization=False,
            )
            self.assertEqual(spy.call_count, 0)
            self.assertFalse(res_strong["rag_trace"]["hyde_used"])
            self.assertEqual(res_strong["rag_trace"]["grade_history"][0], "sufficient")

            # Case 2: empty initial retrieval (no events in 房山区) -> HyDE triggers
            res_empty = await pipeline.search(
                "安静看展",
                city="北京",
                district="房山区",
                top_k=5,
                use_personalization=False,
            )
            self.assertEqual(spy.call_count, 1)
            self.assertTrue(res_empty["rag_trace"]["hyde_used"])
            self.assertEqual(res_empty["rag_trace"]["hyde_source"], "heuristic_fallback")
            self.assertTrue(bool(res_empty["rag_trace"]["hyde_doc"]))
            self.assertEqual(res_empty["rag_trace"]["grade_history"][0], "empty")

            # Case 3: explicit weak grade from grade_retrieval -> HyDE triggers
            from unittest.mock import patch

            with patch(
                "agent_service.retrieval.agentic_rag.grade_retrieval",
                return_value={"grade": "weak", "count": 1, "top_score": 0.15, "reason": "test weak"},
            ):
                res_weak = await pipeline.search(
                    "雨天避雨",
                    city="北京",
                    top_k=5,
                    use_personalization=False,
                )
            self.assertEqual(spy.call_count, 2)
            self.assertTrue(res_weak["rag_trace"]["hyde_used"])
            self.assertEqual(res_weak["rag_trace"]["grade_history"][0], "weak")
        finally:
            store.close()

    async def test_graph_rag_nodes_edges_incremental_sync_and_prune(self) -> None:
        store = EventIndexStore(
            db_path=":memory:", embedding_provider=LocalHashEmbeddingProvider(dimension=256)
        )
        graph_store = EventGraphStore(index_store=store, max_nearby_per_event=2)
        try:
            sample = [
                {
                    "id": i,
                    "name": f"朝阳艺术活动{i}",
                    "city": "北京",
                    "district": "朝阳区",
                    "venue": "798 艺术区" if i <= 2 else f"场馆{i}",
                    "start_date": "2026-12-19",
                    "end_date": "2026-12-20",
                    "is_free": i % 2 == 0,
                    "category": "exhibition",
                    "vibe_tags": "室内,安静,免费" if i % 2 == 0 else "室内,文艺",
                }
                for i in range(1, 6)
            ]
            await store.sync_events(sample)
            st = graph_store.stats()
            for ntype in ("Event", "Venue", "District", "Category", "Tag"):
                self.assertIn(ntype, st["by_node_type"])
                self.assertGreater(st["by_node_type"][ntype], 0)
            for rtype in ("AT_VENUE", "IN_DISTRICT", "HAS_CATEGORY", "HAS_TAG", "NEARBY"):
                self.assertIn(rtype, st["by_rel_type"])
                self.assertGreater(st["by_rel_type"][rtype], 0)

            # Verify max_nearby_per_event cap (note bidirectional insert can still add reverse edges,
            # so test direct outgoing edges from node 1 are bounded)
            conn = store._connect()
            out_cnt = conn.execute(
                "SELECT COUNT(*) FROM graph_edges WHERE src_id = 'event:1' AND rel_type = 'NEARBY'"
            ).fetchone()[0]
            self.assertGreater(out_cnt, 0)
            self.assertLessEqual(out_cnt, 4)

            # Incremental update: rename event 1 and change district
            updated = dict(sample[0])
            updated["name"] = "海淀更新活动1"
            updated["district"] = "海淀区"
            await store.sync_events([updated])
            row = conn.execute(
                "SELECT label, attrs_json FROM graph_nodes WHERE node_id = 'event:1'"
            ).fetchone()
            self.assertEqual(row[0], "海淀更新活动1")
            self.assertIn("海淀区", row[1])

            # Prune missing events (keep only id 1 and 2)
            await store.sync_events([updated, sample[1]], prune_missing=True)
            remaining_events = conn.execute(
                "SELECT COUNT(*) FROM graph_nodes WHERE node_type = 'Event'"
            ).fetchone()[0]
            self.assertEqual(remaining_events, 2)
        finally:
            store.close()

    async def test_graph_requires_local_evidence_and_overlapping_dates(self) -> None:
        store = EventIndexStore(db_path=":memory:")
        self.addCleanup(store.close)
        graph = EventGraphStore(index_store=store)
        base = dict(city="北京", name="中关村主题展", category="exhibition",
                    start_date="2026-12-19", district="未知城区", venue="报名后通知")
        sample = [
            dict(base, id=1, venue="中关村创业大街"),
            dict(base, id=2, venue="北京市海淀区一号馆"),
            dict(base, id=3, venue="中关村创业大街", start_date="2026-12-20"),
            dict(base, id=4, district="海淀", start_date=""),
            dict(base, id=5, district="海淀区", start_date=""),
            dict(base, id=6, district="浦东新区"),
            dict(base, id=7, venue="海淀区、朝阳区多地"),
            dict(base, id=8, venue="线上"),
            dict(base, id=9, district="海淀区", venue="中关村", note="场馆信息冲突（待核实）：中关村 / 三里屯"),
            dict(base, id=10, venue="中关村·三里屯"),
        ]
        await store.sync_events(sample)
        ids = [row["id"] for row in sample]
        events = store.get_events_by_ids(ids)
        self.assertEqual([events[i].district for i in ids], ["海淀区"] * 5 + [""] * 5)
        self.assertIn("海淀区", events[1].doc_text)
        self.assertFalse(events[9].venue)
        self.assertEqual(graph.stats()["by_node_type"]["Venue"], 3)
        summary = graph.get_community_summary("北京")
        self.assertEqual((summary["total_events"], summary["unknown_district_count"]), (10, 5))
        self.assertEqual(summary["nearby_pairs"], 1)
        self.assertEqual([g["district"] for g in summary["communities"]], ["海淀区"])
        self.assertNotIn("顺路", summary["summary_text"])
        expanded = graph.expand_candidates([events[1]])
        reasons = {e.event_id: " ".join(e.rerank_reasons) for e in expanded}
        self.assertIn("日期重叠", reasons[2])
        self.assertIn("同场馆", reasons[3])
        self.assertNotIn("日期重叠", reasons[3])
        self.assertFalse(any(
            "同场馆" in reason for event in graph.expand_candidates([events[4]])
            for reason in event.rerank_reasons
        ))

        # Simulate an old rule's edge: normal source sync should fix it even when all hashes match.
        store._connect().execute(
            "INSERT INTO graph_edges(src_id, dst_id, rel_type) VALUES ('event:1','event:3','NEARBY')"
        )
        stats = await store.sync_events(sample, prune_missing=True)
        self.assertEqual(stats["indexed"], 0)
        self.assertEqual(graph.get_community_summary("北京")["nearby_pairs"], 1)

    async def test_graph_same_district_category_is_city_scoped(self) -> None:
        store = EventIndexStore(db_path=":memory:")
        self.addCleanup(store.close)
        graph = EventGraphStore(index_store=store)
        base = dict(name="周末活动", district="高新区", category="expo")
        await store.sync_events([dict(base, id=1, city="成都"), dict(base, id=2, city="西安")])
        self.assertEqual(graph.expand_candidates([store.get_events_by_ids([1])[1]]), [])
        await store.sync_events([dict(base, id=1, city="成都", district="未知", category="concert")])
        summary = graph.get_community_summary("成都")
        self.assertEqual(summary["communities"], [])
        self.assertEqual(summary["unknown_district_count"], 1)
        self.assertNotIn("暂无", summary["summary_text"])

    async def test_graph_rag_local_multihop_and_global_community_summary(self) -> None:
        store = EventIndexStore(
            db_path=":memory:", embedding_provider=LocalHashEmbeddingProvider(dimension=256)
        )
        graph_store = EventGraphStore(index_store=store)
        try:
            await store.sync_events(BENCHMARK_EVENTS)
            hydrated = store.get_events_by_ids([1001])
            self.assertIn(1001, hydrated)
            seed = [hydrated[1001]]

            expanded = graph_store.expand_candidates(
                seed, city="北京", query="798 当代艺术", top_k=8
            )
            self.assertTrue(len(expanded) > 0)
            exp_ids = {ev.event_id for ev in expanded}
            # Same district/date/tag neighbors in Beijing (e.g. 1004/1005/1011) should appear
            self.assertTrue(exp_ids & {1002, 1004, 1005, 1011})
            self.assertTrue(all("graph" in ev.matched_channels for ev in expanded))
            self.assertTrue(any(ev.rerank_reasons for ev in expanded))

            summary = graph_store.get_community_summary("北京")
            self.assertEqual(summary["city"], "北京")
            self.assertGreater(summary["total_events"], 0)
            self.assertGreater(summary["nearby_pairs"], 0)
            self.assertTrue(len(summary["communities"]) > 0)
            self.assertIn("北京活动图谱概览", summary["summary_text"])
        finally:
            store.close()

    async def test_retrieval_eval_includes_hyde_and_graph_rag_ablation(self) -> None:
        report = await evaluate_retrieval_pipelines_async()
        pipes = report["pipelines"]
        for name in (
            "bm25",
            "vector",
            "hybrid",
            "hybrid_rerank",
            "hybrid_rerank + hyde",
            "hybrid_rerank + hyde + graph_rag",
            "agentic_rag",
        ):
            self.assertIn(name, pipes)
        self.assertGreater(report["graph_stats"]["nodes"], 0)
        self.assertGreater(report["graph_stats"]["edges"], 0)
        self.assertGreaterEqual(pipes["hybrid_rerank + hyde"]["recall@5"], 0.85)
        self.assertGreaterEqual(pipes["hybrid_rerank + hyde + graph_rag"]["recall@5"], 0.85)
        self.assertGreaterEqual(pipes["hybrid_rerank + hyde + graph_rag"]["mrr"], 0.85)
        self.assertGreaterEqual(pipes["hybrid_rerank + hyde + graph_rag"]["ndcg@5"], 0.85)
        md = render_retrieval_eval_markdown(report)
        self.assertIn("hybrid_rerank + hyde", md)
        self.assertIn("hybrid_rerank + hyde + graph_rag", md)
        self.assertIn("图谱规模", md)

    def test_fastapi_graph_summary_and_health_features(self) -> None:
        with TestClient(app) as client:
            h = client.get("/api/agent/health").json()
            self.assertIn("hyde_retrieval", h["features"])
            self.assertIn("lightweight_graph_rag", h["features"])
            self.assertIn("graph_stats", h)

            sync_res = client.post("/api/agent/retrieval/sync")
            self.assertEqual(sync_res.status_code, 200)
            sync_data = sync_res.json()
            self.assertTrue(sync_data["ok"])
            self.assertIn("graph_stats", sync_data)

            graph_res = client.get("/api/agent/retrieval/graph/summary?city=北京")
            self.assertEqual(graph_res.status_code, 200)
            gd = graph_res.json()
            self.assertTrue(gd["ok"])
            self.assertEqual(gd["city"], "北京")
            self.assertIn("summary_text", gd)
            self.assertIn("stats", gd)

            search_res = client.post(
                "/api/agent/retrieval/search",
                json={
                    "query": "免费展览",
                    "city": "北京",
                    "top_k": 3,
                    "mode": "hybrid_hyde_graph",
                },
            )
            self.assertEqual(search_res.status_code, 200)
            sd = search_res.json()
            self.assertTrue(sd["ok"])
            self.assertIn("graph_rag_used", sd["rag_trace"])
            self.assertIn("hyde_used", sd["rag_trace"])

    async def test_normalize_event_category_replaces_raw_abc_in_index_and_graph(self) -> None:
        from agent_service.retrieval.vector_store import normalize_event_category

        self.assertEqual(normalize_event_category("A", genre="expo"), "展览")
        self.assertEqual(normalize_event_category("B", genre="tech"), "科技/沙龙")
        self.assertEqual(
            normalize_event_category("A", name="单口喜剧开放麦", venue="喜番club"),
            "喜剧/脱口秀",
        )
        self.assertEqual(normalize_event_category("C"), "展览")
        self.assertEqual(normalize_event_category("exhibition"), "展览")
        self.assertEqual(normalize_event_category("CONCERT"), "演出/音乐")
        self.assertEqual(normalize_event_category("市集"), "市集")

        store = EventIndexStore(
            db_path=":memory:", embedding_provider=LocalHashEmbeddingProvider(dimension=128)
        )
        graph_store = EventGraphStore(index_store=store)
        try:
            await store.sync_events(
                [
                    {
                        "id": 9001,
                        "name": "UCCA当代艺术展",
                        "city": "北京",
                        "district": "朝阳区",
                        "venue": "UCCA美术馆",
                        "category": "A",
                        "genre": "expo",
                    },
                    {
                        "id": 9002,
                        "name": "AI开发者沙龙",
                        "city": "北京",
                        "district": "海淀区",
                        "venue": "中关村",
                        "category": "B",
                    },
                ]
            )
            hydrated = store.get_events_by_ids([9001, 9002])
            self.assertEqual(hydrated[9001].category, "展览")
            self.assertEqual(hydrated[9002].category, "科技/沙龙")
            conn = store._connect()
            try:
                cats = {
                    r[0]
                    for r in conn.execute(
                        "SELECT label FROM graph_nodes WHERE node_type = 'Category'"
                    ).fetchall()
                }
            finally:
                store._close_if_needed(conn)
            self.assertEqual(cats, {"展览", "科技/沙龙"})
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
