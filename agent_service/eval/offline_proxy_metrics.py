"""Offline *proxy* metrics for the retrieval benchmark — NOT RAGAS.

These four numbers are cheap, deterministic, zero-LLM stand-ins that keep CI fast and
hermetic. They are deliberately NOT comparable to published RAGAS results:

- context_precision: Average Precision over the labelled relevant ids
- context_recall:    fraction of relevant ids retrieved
- faithfulness:      substring match of answer fields against the retrieved contexts
- answer_relevancy:  local hash-vector cosine plus bigram overlap with the query

The last two are the weak ones: faithfulness is a rule check that a synthesized-from-context
answer passes by construction, and answer_relevancy reuses the same synonym table the
retriever uses, so it measures lexical overlap rather than relevance.

For real RAGAS numbers use ``ragas_official.py``, which runs the actual ``ragas`` package
against the model. This module keeps the historical ``RAGASScores`` / ``ragas_score`` names
only so existing reports and the scheduled evaluator keep working; read them as
"proxy metric", not "RAGAS".
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Literal, Optional

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from ..config import create_chat_model, load_agent_settings
from ..retrieval import (
    AgenticRAGPipeline,
    EmbeddingProvider,
    EventGraphStore,
    EventIndexStore,
    HeuristicMultiFactorReranker,
    HyDEGenerator,
    HybridRetriever,
    LocalHashEmbeddingProvider,
)
from .retrieval_eval import BENCHMARK_EVENTS
from .run_eval import load_jsonl

DATASETS_DIR = Path(__file__).resolve().parent / "datasets"
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_QUOTED_RE = re.compile(r"[《「\"']([^》」\"'\n]{2,40})[》」\"']")


class RAGASScores(BaseModel):
    context_precision: float = Field(ge=0.0, le=1.0)
    context_recall: float = Field(ge=0.0, le=1.0)
    faithfulness: float = Field(ge=0.0, le=1.0)
    answer_relevancy: float = Field(ge=0.0, le=1.0)
    ragas_score: float = Field(ge=0.0, le=1.0)
    details: dict[str, Any] = Field(default_factory=dict)


def compute_context_precision(retrieved_ids: list[int], relevant_ids: set[int]) -> float:
    """Average Precision (AP@K) rewarding relevant contexts ranked earlier."""
    if not retrieved_ids or not relevant_ids:
        return 0.0
    hits = 0
    precision_sum = 0.0
    for idx, eid in enumerate(retrieved_ids, start=1):
        if eid in relevant_ids:
            hits += 1
            precision_sum += hits / idx
    denom = min(len(relevant_ids), len(retrieved_ids))
    return round(precision_sum / max(1, denom), 4) if hits > 0 else 0.0


def compute_context_recall(retrieved_ids: list[int], ground_truth_ids: set[int]) -> float:
    """Fraction of ground-truth relevant contexts covered by the retrieved set."""
    if not ground_truth_ids:
        return 1.0
    retrieved_set = set(retrieved_ids)
    covered = sum(1 for eid in ground_truth_ids if eid in retrieved_set)
    return round(covered / len(ground_truth_ids), 4)


def _norm_text(text: str) -> str:
    return re.sub(r"\s+", "", (text or "").lower())


def _extract_atomic_claims(answer: dict[str, Any]) -> list[tuple[str, str]]:
    """Extract (claim_type, claim_text) tuples from an AgentStructuredAnswer dict."""
    claims: list[tuple[str, str]] = []
    recs = answer.get("recommendations") or []
    for rec in recs:
        if not isinstance(rec, dict):
            continue
        name = str(rec.get("name") or "").strip()
        if name:
            claims.append(("event_name", name))
        venue = str(rec.get("venue") or "").strip()
        if venue:
            claims.append(("venue", venue))
        district = str(rec.get("district") or "").strip()
        if district:
            claims.append(("district", district))
        price = str(rec.get("price") or "").strip()
        if price and price != "待核实":
            claims.append(("price", price))
        url = str(rec.get("url") or "").strip()
        if url:
            claims.append(("url", url))

    summary = str(answer.get("summary") or "").strip()
    for match in _QUOTED_RE.finditer(summary):
        quoted = match.group(1).strip()
        if len(quoted) >= 4:
            claims.append(("quoted_fact", quoted))
    return claims


def _verify_claims_offline(
    claims: list[tuple[str, str]],
    contexts: list[dict[str, Any]],
) -> tuple[float, dict[str, Any]]:
    if not claims:
        return 1.0, {"supported": 0, "total": 0, "unsupported": [], "source": "rule"}
    if not contexts:
        return 0.0, {
            "supported": 0,
            "total": len(claims),
            "unsupported": [c[1] for c in claims],
            "source": "rule",
        }

    ctx_blob = _norm_text(
        " ".join(
            " ".join(
                str(ctx.get(k) or "")
                for k in ("name", "district", "venue", "price", "url", "ai_comment", "vibe_tags", "category")
            )
            for ctx in contexts
        )
    )
    ctx_names = {_norm_text(str(ctx.get("name") or "")) for ctx in contexts if ctx.get("name")}
    ctx_urls = {str(ctx.get("url") or "").strip() for ctx in contexts if ctx.get("url")}

    supported = 0
    unsupported: list[str] = []
    for c_type, c_val in claims:
        norm_val = _norm_text(c_val)
        ok = False
        if c_type == "url":
            ok = c_val in ctx_urls
        elif c_type == "event_name":
            ok = any(norm_val == n or norm_val in n or n in norm_val for n in ctx_names if n)
        else:
            ok = bool(norm_val) and (norm_val in ctx_blob)
        if ok:
            supported += 1
        else:
            unsupported.append(f"{c_type}:{c_val}")

    score = round(supported / max(1, len(claims)), 4)
    return score, {
        "supported": supported,
        "total": len(claims),
        "unsupported": unsupported,
        "source": "rule",
    }


async def compute_faithfulness(
    answer: dict[str, Any],
    contexts: list[dict[str, Any]],
    *,
    llm: Any = None,
) -> tuple[float, dict[str, Any]]:
    """Verify factual claims in `answer` against retrieved `contexts` (heuristic or LLM-backed)."""
    claims = _extract_atomic_claims(answer)
    if llm is None or not claims:
        return _verify_claims_offline(claims, contexts)

    claim_texts = [f"{k}: {v}" for k, v in claims]
    ctx_lines = [
        f"- {c.get('name', '')} | {c.get('district', '')} | {c.get('venue', '')} | {c.get('price', '')} | {c.get('url', '')}"
        for c in contexts[:10]
    ]
    prompt = (
        "请逐条核验以下事实陈述是否被检索上下文支持，只输出 JSON："
        '{"supported_count": int, "unsupported": [str]}\n\n'
        f"上下文：\n" + "\n".join(ctx_lines) + "\n\n"
        f"陈述：\n" + "\n".join(f"- {t}" for t in claim_texts)
    )
    try:
        resp = await llm.ainvoke(
            [
                SystemMessage(content="你是严谨的事实核查器，只返回合法 JSON。"),
                HumanMessage(content=prompt),
            ]
        )
        raw = str(getattr(resp, "content", resp) or "").strip()
        fm = _JSON_FENCE_RE.search(raw)
        if fm:
            raw = fm.group(1).strip()
        data = json.loads(raw)
        sup = max(0, min(len(claims), int(data.get("supported_count", 0))))
        unsup = [str(x) for x in (data.get("unsupported") or [])]
        return round(sup / len(claims), 4), {
            "supported": sup,
            "total": len(claims),
            "unsupported": unsup,
            "source": "llm",
        }
    except Exception:
        return _verify_claims_offline(claims, contexts)


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


async def compute_answer_relevancy(
    query: str,
    answer: dict[str, Any],
    embedding_provider: EmbeddingProvider,
) -> float:
    """Measure semantic + intent alignment between query and synthesized answer."""
    q = (query or "").strip()
    summary = str(answer.get("summary") or "").strip()
    rec_names = " ".join(
        str(r.get("name") or "") for r in (answer.get("recommendations") or [])[:4] if isinstance(r, dict)
    )
    ans_text = f"{summary} {rec_names}".strip()
    if not q or not ans_text:
        return 0.0

    q_vec = await embedding_provider.embed_query(q)
    a_vec = await embedding_provider.embed_query(ans_text)
    cos = _cosine(q_vec, a_vec)

    # Blend with Chinese bigram overlap for robustness under LocalHashEmbeddingProvider
    def _bigrams(s: str) -> set[str]:
        clean = _norm_text(s)
        return {clean[i : i + 2] for i in range(max(0, len(clean) - 1))} if len(clean) >= 2 else ({clean} if clean else set())

    qb = _bigrams(q)
    ab = _bigrams(ans_text)
    overlap = (len(qb & ab) / len(qb)) if qb else 0.0
    return round(min(1.0, 0.65 * cos + 0.35 * overlap), 4)


def _synthesize_grounded_answer(query: str, contexts: list[dict[str, Any]]) -> dict[str, Any]:
    if not contexts:
        return {
            "summary": f"暂未检索到与「{query}」直接匹配的活动。",
            "recommendations": [],
        }
    top = contexts[:3]
    recs = [
        {
            "name": str(c.get("name") or ""),
            "district": str(c.get("district") or ""),
            "venue": str(c.get("venue") or ""),
            "price": str(c.get("price") or ""),
            "url": str(c.get("url") or ""),
        }
        for c in top
    ]
    names = "、".join(f"「{r['name']}」" for r in recs if r["name"])
    tags_hint = "、".join(
        dict.fromkeys(
            t.strip()
            for c in top
            for t in str(c.get("vibe_tags") or "").split(",")
            if t.strip()
        )
    )
    summary = f"针对「{query}」，为你精选推荐：{names}。"
    if tags_hint:
        summary += f" 涵盖特色：{tags_hint}。"
    return {"summary": summary, "recommendations": recs}


async def evaluate_ragas_async(
    *,
    mode: Literal["offline", "live"] = "offline",
    dataset_path: Path | None = None,
) -> dict[str, Any]:
    """Run RAGAS-aligned 4-metric evaluation over the retrieval eval benchmark."""
    path = dataset_path or (DATASETS_DIR / "retrieval_eval.jsonl")
    queries = load_jsonl(path)

    emb_provider: EmbeddingProvider = LocalHashEmbeddingProvider(dimension=256)
    llm = None
    if mode == "live":
        settings = load_agent_settings()
        if settings.api_key_configured:
            llm = create_chat_model(settings, temperature=0.0)

    index_store = EventIndexStore(db_path=":memory:", embedding_provider=emb_provider)
    graph_store = EventGraphStore(index_store=index_store)
    hyde_gen = HyDEGenerator(llm=llm)
    try:
        await index_store.sync_events(BENCHMARK_EVENTS)
        retriever = HybridRetriever(index_store)
        reranker = HeuristicMultiFactorReranker()
        rag = AgenticRAGPipeline(
            retriever,
            reranker,
            hyde_generator=hyde_gen,
            graph_store=graph_store,
        )

        case_results: list[dict[str, Any]] = []
        cp_list: list[float] = []
        cr_list: list[float] = []
        fa_list: list[float] = []
        ar_list: list[float] = []

        for q_row in queries:
            query = str(q_row["query"])
            city = str(q_row.get("city") or "北京")
            rel_map = {int(k): int(v) for k, v in (q_row.get("relevance") or {}).items()}
            rel_ids = {eid for eid, g in rel_map.items() if g > 0}
            high_rel_ids = {eid for eid, g in rel_map.items() if g >= 2} or rel_ids

            rag_res = await rag.search(
                query, city=city, top_k=6, use_personalization=False
            )
            contexts = list(rag_res.get("items") or [])
            retrieved_ids = [int(c["id"]) for c in contexts]
            answer = _synthesize_grounded_answer(query, contexts)

            cp = compute_context_precision(retrieved_ids, rel_ids)
            cr = compute_context_recall(retrieved_ids, high_rel_ids)
            fa, fa_detail = await compute_faithfulness(answer, contexts, llm=llm)
            ar = await compute_answer_relevancy(query, answer, emb_provider)
            avg = round((cp + cr + fa + ar) / 4.0, 4)

            scores = RAGASScores(
                context_precision=cp,
                context_recall=cr,
                faithfulness=fa,
                answer_relevancy=ar,
                ragas_score=avg,
                details=fa_detail,
            )
            cp_list.append(cp)
            cr_list.append(cr)
            fa_list.append(fa)
            ar_list.append(ar)
            case_results.append(
                {
                    "id": str(q_row.get("id") or ""),
                    "query": query,
                    "city": city,
                    **scores.model_dump(),
                }
            )

        n = max(1, len(case_results))
        avg_cp = round(sum(cp_list) / n, 4)
        avg_cr = round(sum(cr_list) / n, 4)
        avg_fa = round(sum(fa_list) / n, 4)
        avg_ar = round(sum(ar_list) / n, 4)
        return {
            "mode": mode,
            "query_count": len(case_results),
            "averages": {
                "context_precision": avg_cp,
                "context_recall": avg_cr,
                "faithfulness": avg_fa,
                "answer_relevancy": avg_ar,
                "ragas_score": round((avg_cp + avg_cr + avg_fa + avg_ar) / 4.0, 4),
            },
            "cases": case_results,
        }
    finally:
        index_store.close()


def render_ragas_markdown(report: dict[str, Any]) -> str:
    av = report.get("averages") or {}
    lines = [
        f"# Weekend Radar 离线代理指标报告（mode={report['mode']}, 查询={report['query_count']}条）",
        "",
        "> 这些是零 LLM 的**代理指标**，不是 RAGAS，数值不可与公开 RAGAS 结果对比。",
        "> 真实 RAGAS 请运行 `python3 -m agent_service.eval.ragas_official`。",
        "",
        "| 代理指标 | 分数 |",
        "| --- | ---: |",
        f"| Context Precision (AP@K) | {av.get('context_precision', 0.0):.3f} |",
        f"| Context Recall (召回占比) | {av.get('context_recall', 0.0):.3f} |",
        f"| Faithfulness (子串规则) | {av.get('faithfulness', 0.0):.3f} |",
        f"| Answer Relevancy (哈希余弦+bigram) | {av.get('answer_relevancy', 0.0):.3f} |",
        f"| **代理综合均分** | **{av.get('ragas_score', 0.0):.3f}** |",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the offline proxy metrics (zero-LLM; not RAGAS)"
    )
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--output", type=str, default="")
    parser.add_argument("--min-faithfulness", type=float, default=0.0)
    parser.add_argument("--min-context-precision", type=float, default=0.0)
    parser.add_argument("--min-context-recall", type=float, default=0.0)
    parser.add_argument("--min-answer-relevancy", type=float, default=0.0)
    args = parser.parse_args(argv)

    report = asyncio.run(evaluate_ragas_async(mode=args.mode))
    text = (
        json.dumps(report, ensure_ascii=False, indent=2)
        if args.json
        else render_ragas_markdown(report)
    )
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    print(text)

    av = report["averages"]
    failed = (
        (args.min_faithfulness > 0 and av["faithfulness"] < args.min_faithfulness)
        or (args.min_context_precision > 0 and av["context_precision"] < args.min_context_precision)
        or (args.min_context_recall > 0 and av["context_recall"] < args.min_context_recall)
        or (args.min_answer_relevancy > 0 and av["answer_relevancy"] < args.min_answer_relevancy)
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
