from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

from ..retrieval import (
    AgenticRAGPipeline,
    EventGraphStore,
    EventIndexStore,
    HeuristicMultiFactorReranker,
    HyDEGenerator,
    HybridRetriever,
    LocalHashEmbeddingProvider,
    grade_retrieval,
    hyde_vector_recall,
    rrf_merge_results,
)
from .run_eval import load_jsonl

DATASETS_DIR = Path(__file__).resolve().parent / "datasets"

# 24 条覆盖北京/上海/深圳多品类的标准化检索评测语料
BENCHMARK_EVENTS: list[dict[str, Any]] = [
    {
        "id": 1001,
        "name": "UCCA 当代艺术免费周末导览",
        "city": "北京",
        "district": "朝阳区",
        "venue": "798 艺术区 UCCA 尤伦斯当代艺术中心",
        "start_date": "2026-12-19",
        "end_date": "2026-12-19",
        "price_text": "免费",
        "is_free": True,
        "category": "exhibition",
        "vibe_tags": "室内,安静,文艺,免费,拍照",
        "ai_comment": "室内美术馆安静看展，适合雨天躲雨与文艺打卡",
        "url": "https://example.com/1001",
    },
    {
        "id": 1002,
        "name": "中国美术馆百年馆藏油画与雕塑展",
        "city": "北京",
        "district": "东城区",
        "venue": "中国美术馆",
        "start_date": "2026-12-19",
        "end_date": "2026-12-20",
        "price_text": "预约免费",
        "is_free": True,
        "category": "exhibition",
        "vibe_tags": "室内,美术馆,安静,亲子",
        "ai_comment": "经典馆内艺术展览，雨天避雨好去处，适合亲子艺术审美",
        "url": "https://example.com/1002",
    },
    {
        "id": 1003,
        "name": "五道口 AI 大模型与开源开发者沙龙",
        "city": "北京",
        "district": "海淀区",
        "venue": "中关村智造大街 A 座",
        "start_date": "2026-12-19",
        "end_date": "2026-12-19",
        "price_text": "免费",
        "is_free": True,
        "category": "salon",
        "vibe_tags": "技术,AI,开发者,开源,室内",
        "ai_comment": "海淀五道口程序员线下技术沙龙，讨论 Agent 与 RAG 实战",
        "url": "https://example.com/1003",
    },
    {
        "id": 1004,
        "name": "WorkBuddy Agent 工程实践交流会",
        "city": "北京",
        "district": "朝阳区",
        "venue": "望京亚洲金融大厦 C506",
        "start_date": "2026-12-19",
        "end_date": "2026-12-19",
        "price_text": "¥39",
        "is_free": False,
        "category": "salon",
        "vibe_tags": "AI,技术,程序员,望京,室内",
        "ai_comment": "朝阳望京开发者与 AI 技术交流会",
        "url": "https://example.com/1004",
    },
    {
        "id": 1005,
        "name": "三里屯周末手作文创好物市集",
        "city": "北京",
        "district": "朝阳区",
        "venue": "三里屯机电院广场",
        "start_date": "2026-12-19",
        "end_date": "2026-12-20",
        "price_text": "免费入场",
        "is_free": True,
        "category": "market",
        "vibe_tags": "市集,手作,文创,拍照,打卡",
        "ai_comment": "朝阳三里屯高颜值文创市集，适合周末逛街拍照打卡",
        "url": "https://example.com/1005",
    },
    {
        "id": 1006,
        "name": "IJOY 北京冬季二次元动漫嘉年华",
        "city": "北京",
        "district": "朝阳区",
        "venue": "国家会议中心",
        "start_date": "2026-12-20",
        "end_date": "2026-12-20",
        "price_text": "¥85",
        "is_free": False,
        "category": "expo",
        "vibe_tags": "漫展,二次元,cos,同人,室内",
        "ai_comment": "大型室内漫展，含 Cosplay 摄影区与同人谷子摊位",
        "url": "https://example.com/1006",
    },
    {
        "id": 1007,
        "name": "温榆河公园冬日草坪露营与市郊徒步",
        "city": "北京",
        "district": "朝阳区",
        "venue": "温榆河公园",
        "start_date": "2026-12-20",
        "end_date": "2026-12-20",
        "price_text": "免费",
        "is_free": True,
        "category": "outdoor",
        "vibe_tags": "户外,草坪,露营,徒步,阳光",
        "ai_comment": "户外自然草坪露营体验，适合晴天晒太阳郊游",
        "url": "https://example.com/1007",
    },
    {
        "id": 1008,
        "name": "中国科技馆青少年恐龙化石亲子研学展",
        "city": "北京",
        "district": "朝阳区",
        "venue": "中国科学技术馆",
        "start_date": "2026-12-19",
        "end_date": "2026-12-20",
        "price_text": "¥30",
        "is_free": False,
        "category": "exhibition",
        "vibe_tags": "亲子,带娃,博物馆,科普,室内",
        "ai_comment": "室内科普博物馆，非常适合周末带娃亲子研学打卡",
        "url": "https://example.com/1008",
    },
    {
        "id": 1009,
        "name": "MAO Livehouse 独立摇滚乐队冬季专场",
        "city": "北京",
        "district": "东城区",
        "venue": "五棵松/东城 Livehouse 剧场",
        "start_date": "2026-12-19",
        "end_date": "2026-12-19",
        "price_text": "¥160",
        "is_free": False,
        "category": "concert",
        "vibe_tags": "livehouse,演出,乐队,晚间,室内",
        "ai_comment": "晚间独立乐队现场演出，氛围热烈",
        "url": "https://example.com/1009",
    },
    {
        "id": 1010,
        "name": "单立人周末精品脱口秀拼盘秀",
        "city": "北京",
        "district": "西城区",
        "venue": "西单笑果剧场",
        "start_date": "2026-12-19",
        "end_date": "2026-12-20",
        "price_text": "¥120",
        "is_free": False,
        "category": "comedy",
        "vibe_tags": "脱口秀,喜剧,演出,室内",
        "ai_comment": "轻松解压的周末剧场脱口秀现场",
        "url": "https://example.com/1010",
    },
    {
        "id": 1011,
        "name": "三影堂胶片黑白摄影艺术年度展",
        "city": "北京",
        "district": "朝阳区",
        "venue": "草场地三影堂摄影艺术中心",
        "start_date": "2026-12-19",
        "end_date": "2026-12-20",
        "price_text": "免费",
        "is_free": True,
        "category": "exhibition",
        "vibe_tags": "摄影展,胶片,黑白,安静,免费,室内",
        "ai_comment": "安静小众的室内黑白胶片摄影展，免费开放",
        "url": "https://example.com/1011",
    },
    {
        "id": 1012,
        "name": "中关村 Rust 与系统编程极客 Meetup",
        "city": "北京",
        "district": "海淀区",
        "venue": "海淀创业大街车库空间",
        "start_date": "2026-12-20",
        "end_date": "2026-12-20",
        "price_text": "免费",
        "is_free": True,
        "category": "salon",
        "vibe_tags": "技术,编程,开发者,中关村,海淀",
        "ai_comment": "中关村海淀程序员编程交流聚会",
        "url": "https://example.com/1012",
    },
    {
        "id": 1013,
        "name": "国贸 ACG 同人游戏周边快闪展",
        "city": "北京",
        "district": "朝阳区",
        "venue": "国贸商城 B1 展厅",
        "start_date": "2026-12-19",
        "end_date": "2026-12-20",
        "price_text": "免费",
        "is_free": True,
        "category": "expo",
        "vibe_tags": "二次元,同人,动漫,快闪",
        "ai_comment": "二次元同人周边快闪展，免费入场",
        "url": "https://example.com/1013",
    },
    {
        "id": 1014,
        "name": "南锣鼓巷冬日创意手作快闪集市",
        "city": "北京",
        "district": "东城区",
        "venue": "东城非遗文创空间",
        "start_date": "2026-12-19",
        "end_date": "2026-12-20",
        "price_text": "免费",
        "is_free": True,
        "category": "market",
        "vibe_tags": "市集,手作,文创,拍照",
        "ai_comment": "东城手作与文创打卡集市",
        "url": "https://example.com/1014",
    },
    {
        "id": 2001,
        "name": "浦东美术馆光影沉浸式当代艺术大展",
        "city": "上海",
        "district": "浦东新区",
        "venue": "浦东美术馆",
        "start_date": "2026-12-19",
        "end_date": "2026-12-20",
        "price_text": "¥100",
        "is_free": False,
        "category": "exhibition",
        "vibe_tags": "美术馆,沉浸式,艺术展,浦东,室内",
        "ai_comment": "浦东陆家嘴必看室内沉浸式艺术大展",
        "url": "https://example.com/2001",
    },
    {
        "id": 2002,
        "name": "徐汇西岸创意文创复古市集",
        "city": "上海",
        "district": "徐汇区",
        "venue": "徐汇西岸梦中心",
        "start_date": "2026-12-19",
        "end_date": "2026-12-20",
        "price_text": "免费",
        "is_free": True,
        "category": "market",
        "vibe_tags": "西岸,市集,文创,逛街",
        "ai_comment": "上海徐汇西岸周末潮流创意市集，适合逛街",
        "url": "https://example.com/2002",
    },
    {
        "id": 2003,
        "name": "张江人工智能 Hackathon 编程马拉松",
        "city": "上海",
        "district": "浦东新区",
        "venue": "张江科学会堂",
        "start_date": "2026-12-19",
        "end_date": "2026-12-20",
        "price_text": "免费",
        "is_free": True,
        "category": "salon",
        "vibe_tags": "AI,黑客松,编程,开发者,程序员",
        "ai_comment": "面向程序员的 AI 黑客松编程比赛",
        "url": "https://example.com/2003",
    },
    {
        "id": 2004,
        "name": "静安设计周免费新锐艺术展",
        "city": "上海",
        "district": "静安区",
        "venue": "静安当代艺术中心",
        "start_date": "2026-12-19",
        "end_date": "2026-12-20",
        "price_text": "免费",
        "is_free": True,
        "category": "exhibition",
        "vibe_tags": "免费,设计展,安静,室内,躲雨",
        "ai_comment": "室内安静免费设计艺术展，适合雨天躲雨慢慢逛",
        "url": "https://example.com/2004",
    },
    {
        "id": 2005,
        "name": "上海新国际二次元动漫游戏博览会",
        "city": "上海",
        "district": "浦东新区",
        "venue": "上海新国际博览中心",
        "start_date": "2026-12-19",
        "end_date": "2026-12-20",
        "price_text": "¥128",
        "is_free": False,
        "category": "expo",
        "vibe_tags": "二次元,漫展,动漫,游戏",
        "ai_comment": "上海大型动漫游戏二次元漫展",
        "url": "https://example.com/2005",
    },
    {
        "id": 3001,
        "name": "南山科兴科学园 AI Agent 技术交流夜",
        "city": "深圳",
        "district": "南山区",
        "venue": "南山科兴科学园会议厅",
        "start_date": "2026-12-19",
        "end_date": "2026-12-19",
        "price_text": "免费",
        "is_free": True,
        "category": "salon",
        "vibe_tags": "AI,技术,开发者,南山,免费",
        "ai_comment": "深圳南山科技园技术开发者沙龙",
        "url": "https://example.com/3001",
    },
    {
        "id": 3002,
        "name": "深圳当代艺术馆城市建筑摄影美学展",
        "city": "深圳",
        "district": "福田区",
        "venue": "深圳市当代艺术与城市规划馆",
        "start_date": "2026-12-19",
        "end_date": "2026-12-20",
        "price_text": "免费",
        "is_free": True,
        "category": "exhibition",
        "vibe_tags": "摄影展,美学,室内,当代艺术",
        "ai_comment": "深圳室内摄影与艺术美学展览",
        "url": "https://example.com/3002",
    },
    {
        "id": 3003,
        "name": "OCT-LOFT 南山独立插画文创市集",
        "city": "深圳",
        "district": "南山区",
        "venue": "华侨城创意文化园",
        "start_date": "2026-12-19",
        "end_date": "2026-12-20",
        "price_text": "免费",
        "is_free": True,
        "category": "market",
        "vibe_tags": "免费,插画,文创,市集,南山",
        "ai_comment": "深圳免费独立插画与文创手作品市集",
        "url": "https://example.com/3003",
    },
]


def recall_at_k(ranked_ids: list[int], relevant_ids: set[int], k: int) -> float:
    if not relevant_ids:
        return 0.0
    hits = sum(1 for eid in ranked_ids[:k] if eid in relevant_ids)
    return hits / len(relevant_ids)


def mrr_score(ranked_ids: list[int], relevant_ids: set[int]) -> float:
    for idx, eid in enumerate(ranked_ids, start=1):
        if eid in relevant_ids:
            return 1.0 / idx
    return 0.0


def ndcg_at_k(ranked_ids: list[int], relevance_map: dict[int, int], k: int) -> float:
    if not relevance_map:
        return 0.0

    def _dcg(ids: list[int]) -> float:
        score = 0.0
        for idx, eid in enumerate(ids[:k], start=1):
            rel = relevance_map.get(eid, 0)
            if rel > 0:
                score += (2**rel - 1) / math.log2(idx + 1)
        return score

    ideal_ids = sorted(relevance_map.keys(), key=lambda x: relevance_map[x], reverse=True)
    idcg = _dcg(ideal_ids)
    if idcg <= 0.0:
        return 0.0
    return _dcg(ranked_ids) / idcg


async def evaluate_retrieval_pipelines_async(
    dataset_path: Path | None = None,
) -> dict[str, Any]:
    path = dataset_path or (DATASETS_DIR / "retrieval_eval.jsonl")
    queries = load_jsonl(path)

    index_store = EventIndexStore(
        db_path=":memory:",
        embedding_provider=LocalHashEmbeddingProvider(dimension=256),
    )
    graph_store = EventGraphStore(index_store=index_store)
    hyde_gen = HyDEGenerator(llm=None)
    try:
        await index_store.sync_events(BENCHMARK_EVENTS)
        retriever = HybridRetriever(index_store)
        reranker = HeuristicMultiFactorReranker()
        agentic = AgenticRAGPipeline(
            retriever,
            reranker,
            hyde_generator=hyde_gen,
            graph_store=graph_store,
        )

        modes = (
            "bm25",
            "vector",
            "hybrid",
            "hybrid_rerank",
            "hybrid_rerank + hyde",
            "hybrid_rerank + hyde + graph_rag",
            "agentic_rag",
        )
        metrics_by_mode: dict[str, dict[str, float]] = {}
        hyde_triggers: dict[str, int] = {}

        for mode in modes:
            r5_list: list[float] = []
            r10_list: list[float] = []
            mrr_list: list[float] = []
            ndcg5_list: list[float] = []
            ndcg10_list: list[float] = []
            lat_list: list[float] = []
            mode_hyde_triggers = 0

            for q_row in queries:
                query = str(q_row["query"])
                city = str(q_row.get("city") or "北京")
                rel_map = {int(k): int(v) for k, v in (q_row.get("relevance") or {}).items()}
                rel_set = {eid for eid, grade in rel_map.items() if grade > 0}

                t0 = time.monotonic()
                if mode in ("bm25", "vector", "hybrid"):
                    hits = await retriever.search(query, city=city, top_k=10, mode=mode)
                    ranked_ids = [h.event_id for h in hits]
                elif mode == "hybrid_rerank":
                    hits = await retriever.search(query, city=city, top_k=12, mode="hybrid")
                    hits = await reranker.rerank(query, hits, top_k=10)
                    ranked_ids = [h.event_id for h in hits]
                elif mode == "hybrid_rerank + hyde":
                    base_hits = await retriever.search(query, city=city, top_k=12, mode="hybrid")
                    hits = await reranker.rerank(query, base_hits, top_k=12)
                    grade_info = grade_retrieval(query, hits)
                    if grade_info["grade"] in ("weak", "empty"):
                        mode_hyde_triggers += 1
                        hyde_hits, _ = await hyde_vector_recall(
                            hyde_gen, index_store, query, city=city, top_k=12
                        )
                        if hyde_hits:
                            fused = rrf_merge_results(
                                [("hybrid", base_hits, 1.0), ("hyde", hyde_hits, 0.7)],
                                top_k=12,
                            )
                            hits = await reranker.rerank(query, fused, top_k=10)
                    ranked_ids = [h.event_id for h in hits[:10]]
                elif mode == "hybrid_rerank + hyde + graph_rag":
                    base_hits = await retriever.search(query, city=city, top_k=12, mode="hybrid")
                    hits = await reranker.rerank(query, base_hits, top_k=12)
                    grade_info = grade_retrieval(query, hits)
                    if grade_info["grade"] in ("weak", "empty"):
                        mode_hyde_triggers += 1
                        hyde_hits, _ = await hyde_vector_recall(
                            hyde_gen, index_store, query, city=city, top_k=12
                        )
                        if hyde_hits:
                            base_hits = rrf_merge_results(
                                [("hybrid", base_hits, 1.0), ("hyde", hyde_hits, 0.7)],
                                top_k=12,
                            )
                            hits = await reranker.rerank(query, base_hits, top_k=12)
                    graph_hits = graph_store.expand_candidates(
                        hits[:5], city=city, query=query, top_k=12
                    )
                    if graph_hits:
                        fused_g = rrf_merge_results(
                            [("base", base_hits, 1.0), ("graph", graph_hits, 0.45)],
                            top_k=15,
                        )
                        hits = await reranker.rerank(query, fused_g, top_k=10)
                    ranked_ids = [h.event_id for h in hits[:10]]
                else:
                    rag_res = await agentic.search(
                        query, city=city, top_k=10, use_personalization=False
                    )
                    if (rag_res.get("rag_trace") or {}).get("hyde_used"):
                        mode_hyde_triggers += 1
                    ranked_ids = [int(it["id"]) for it in (rag_res.get("items") or [])]

                lat_list.append((time.monotonic() - t0) * 1000.0)
                r5_list.append(recall_at_k(ranked_ids, rel_set, 5))
                r10_list.append(recall_at_k(ranked_ids, rel_set, 10))
                mrr_list.append(mrr_score(ranked_ids, rel_set))
                ndcg5_list.append(ndcg_at_k(ranked_ids, rel_map, 5))
                ndcg10_list.append(ndcg_at_k(ranked_ids, rel_map, 10))

            n = max(1, len(queries))
            metrics_by_mode[mode] = {
                "recall@5": round(sum(r5_list) / n, 4),
                "recall@10": round(sum(r10_list) / n, 4),
                "mrr": round(sum(mrr_list) / n, 4),
                "ndcg@5": round(sum(ndcg5_list) / n, 4),
                "ndcg@10": round(sum(ndcg10_list) / n, 4),
                "avg_latency_ms": round(sum(lat_list) / n, 2),
                "hyde_triggers": mode_hyde_triggers,
            }
            if mode_hyde_triggers > 0 or "hyde" in mode or mode == "agentic_rag":
                hyde_triggers[mode] = mode_hyde_triggers

        return {
            "corpus_size": len(BENCHMARK_EVENTS),
            "query_count": len(queries),
            "graph_stats": graph_store.stats(),
            "hyde_triggers": hyde_triggers,
            "pipelines": metrics_by_mode,
        }
    finally:
        index_store.close()


def evaluate_retrieval_pipelines(dataset_path: Path | None = None) -> dict[str, Any]:
    return asyncio.run(evaluate_retrieval_pipelines_async(dataset_path=dataset_path))


def render_retrieval_eval_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# Weekend Radar 智能检索质量消融评测（语料={report['corpus_size']}条, 查询={report['query_count']}条）",
        "",
        "| 检索管线 | Recall@5 | Recall@10 | MRR | NDCG@5 | NDCG@10 | 平均耗时 | HyDE触发 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for mode, m in report.get("pipelines", {}).items():
        ht = int(m.get("hyde_triggers", 0))
        lines.append(
            f"| {mode} | {m['recall@5']:.3f} | {m['recall@10']:.3f} | {m['mrr']:.3f} | "
            f"{m['ndcg@5']:.3f} | {m['ndcg@10']:.3f} | {m['avg_latency_ms']:.2f}ms | {ht} |"
        )
    gs = report.get("graph_stats") or {}
    if gs:
        lines.append("")
        lines.append(
            f"图谱规模：{gs.get('nodes', 0)} 个节点 / {gs.get('edges', 0)} 条边"
            f"（节点分布：{gs.get('by_node_type', {})}；边分布：{gs.get('by_rel_type', {})}）"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run retrieval quality ablation evaluation")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--output", type=str, default="")
    parser.add_argument("--min-recall5", type=float, default=0.0)
    parser.add_argument("--min-ndcg5", type=float, default=0.0)
    args = parser.parse_args(argv)

    report = evaluate_retrieval_pipelines()
    text = (
        json.dumps(report, ensure_ascii=False, indent=2)
        if args.json
        else render_retrieval_eval_markdown(report)
    )
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    print(text)
    target = (
        report.get("pipelines", {}).get("hybrid_rerank + hyde + graph_rag")
        or report.get("pipelines", {}).get("hybrid_rerank")
        or {}
    )
    if args.min_recall5 > 0 and float(target.get("recall@5", 0.0)) < args.min_recall5:
        return 1
    if args.min_ndcg5 > 0 and float(target.get("ndcg@5", 0.0)) < args.min_ndcg5:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
