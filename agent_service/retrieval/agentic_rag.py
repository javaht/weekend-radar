from __future__ import annotations

from typing import Any, Optional

from ..location import CITY_DISTRICTS, resolve_location
from .graph_rag import EventGraphStore
from .hybrid import HybridRetriever, rrf_merge_results
from .hyde import HyDEGenerator, hyde_vector_recall
from .personalization import UserProfileStore, apply_event_feedback, apply_personalization
from .reranker import Reranker
from .vector_store import RetrievedEvent

_OVERVIEW_CUES = ("概览", "分布", "有哪些区", "商圈", "全城")

_INTENT_EXPANSIONS: tuple[tuple[tuple[str, ...], str, dict[str, Any]], ...] = (
    (
        ("雨天", "下雨", "避雨", "躲雨", "室内", "冷天", "保暖"),
        "室内 美术馆 博物馆 艺术展 展厅 剧场 沙龙",
        {"indoor_hint": True},
    ),
    (
        ("安静", "文艺", "小众", "看展", "审美", "灵感"),
        "美术馆 艺术展 画展 摄影展 博物馆 文艺",
        {"indoor_hint": True},
    ),
    (
        ("拍照", "打卡", "出片", "好看"),
        "艺术展 美术馆 文创 市集 潮流 打卡",
        {},
    ),
    (
        ("程序员", "技术", "开发者", "ai", "大模型", "开源", "黑客松", "极客"),
        "技术 沙龙 AI 开发者 开源 大模型 meetup",
        {},
    ),
    (
        ("二次元", "漫展", "动漫", "cos", "同人", "谷子"),
        "漫展 二次元 动漫 同人展",
        {},
    ),
    (
        ("逛街", "摆摊", "手作", "市集", "淘货"),
        "市集 文创 手作 集市 快闪",
        {},
    ),
    (
        ("免费", "0元", "免票", "不要钱", "白嫖", "省钱"),
        "免费 免票 0元",
        {"is_free": True},
    ),
    (
        ("带娃", "亲子", "小孩", "儿童", "孩子"),
        "亲子 儿童 博物馆 科技馆 研学",
        {},
    ),
)


def rewrite_query(
    query: str,
    *,
    city: str = "",
    district: Optional[str] = None,
    is_free: Optional[bool] = None,
) -> dict[str, Any]:
    """Rewrite colloquial user queries with expanded domain keywords and implicit constraints."""
    orig = (query or "").strip()
    low = orig.lower()
    expansions: list[str] = []
    hints: dict[str, Any] = {}

    for kws, extra_terms, extra_hints in _INTENT_EXPANSIONS:
        if any(kw in low for kw in kws):
            expansions.append(extra_terms)
            hints.update(extra_hints)

    extracted_is_free = is_free
    if extracted_is_free is None and hints.get("is_free") is True:
        extracted_is_free = True

    extracted_district = (district or "").strip()
    if not extracted_district and orig:
        # Check explicit district/landmark mentions inside the query for target city
        target_city = (city or "北京").strip() or "北京"
        known = CITY_DISTRICTS.get(target_city) or []
        for d in known:
            short = d[:-1] if len(d) > 2 else d
            if d in orig or (len(short) >= 2 and short in orig):
                extracted_district = d
                break
        if not extracted_district:
            loc = resolve_location(city=target_city, area=orig)
            if loc.get("district"):
                extracted_district = str(loc["district"])

    if extracted_district:
        hints["district"] = extracted_district

    rewritten = " ".join([orig, *expansions]).strip() if expansions else orig
    return {
        "original_query": orig,
        "rewritten_query": rewritten,
        "extracted_district": extracted_district,
        "extracted_is_free": extracted_is_free,
        "hints": hints,
    }


def grade_retrieval(
    query: str,
    results: list[RetrievedEvent],
    *,
    min_results: int = 2,
    min_top_score: float = 0.25,
) -> dict[str, Any]:
    """Assess whether retrieved candidates are sufficient, weak, or empty for self-correction.

    ``min_top_score`` applies only to absolute relevance scores (cross-encoder
    ``relevance_score``). The heuristic reranker normalizes against its best candidate, so
    its top score is >= 0.52 by construction and a fixed 0.25 threshold can never fire
    there — which is intentional, since it keeps HyDE off the everyday precise-query path.
    """
    _ = query
    count = len(results)
    if count == 0:
        return {
            "grade": "empty",
            "count": 0,
            "top_score": 0.0,
            "reason": "未命中任何匹配活动",
        }

    top_score = max(
        max(float(r.rerank_score or 0.0), float(r.vec_score or 0.0), float(r.final_score or 0.0))
        for r in results
    )
    if count < min_results:
        return {
            "grade": "weak",
            "count": count,
            "top_score": round(top_score, 4),
            "reason": f"候选数量较少({count})，不足以支撑可靠回答",
        }

    if _is_absolute_score_reranker(results) and top_score < min_top_score:
        return {
            "grade": "weak",
            "count": count,
            "top_score": round(top_score, 4),
            "reason": f"Cross-Encoder 相关性偏低({top_score:.2f})",
        }

    return {
        "grade": "sufficient",
        "count": count,
        "top_score": round(top_score, 4),
        "reason": "检索结果充足且相关性良好",
    }


def _is_absolute_score_reranker(results: list[RetrievedEvent]) -> bool:
    """True when scores came from a cross-encoder (absolute relevance), not normalization.

    The heuristic reranker never emits a cross-encoder marker, so that marker is a
    reliable discriminator.
    """
    return any(
        any("Cross-Encoder" in reason for reason in (r.rerank_reasons or []))
        for r in results
    )


class AgenticRAGPipeline:
    """Self-corrective Agentic RAG: Query Rewrite -> Hybrid Search -> Rerank -> HyDE (on weak) -> GraphRAG -> Retry -> Personalize."""

    def __init__(
        self,
        retriever: HybridRetriever,
        reranker: Reranker,
        profile_store: Optional[UserProfileStore] = None,
        *,
        hyde_generator: Optional[HyDEGenerator] = None,
        graph_store: Optional[EventGraphStore] = None,
    ) -> None:
        self.retriever = retriever
        self.reranker = reranker
        self.profile_store = profile_store
        self.hyde_generator = hyde_generator
        self.graph_store = graph_store

    async def search(
        self,
        query: str,
        *,
        city: str = "北京",
        district: Optional[str] = None,
        is_free: Optional[bool] = None,
        user_id: Optional[str] = None,
        event_feedback: Optional[dict[str, str]] = None,
        top_k: int = 6,
        use_personalization: bool = True,
        max_retries: int = 2,
        enable_hyde: bool = True,
        enable_graph_rag: bool = True,
        include_graph_summary: bool = False,
    ) -> dict[str, Any]:
        target_city = (city or "北京").strip() or "北京"
        rw = rewrite_query(query, city=target_city, district=district, is_free=is_free)
        active_query = rw["rewritten_query"] or rw["original_query"]
        # 仅将调用方显式指定的 district / is_free 作为硬过滤，从文本推断的维度作为 Rerank 软加权提示
        eff_district = (district or "").strip()
        eff_is_free = is_free
        hints = dict(rw["hints"])

        queries_tried: list[str] = [active_query]
        relaxed_filters: list[str] = []
        grade_history: list[str] = []
        used_fallback = False
        hyde_used = False
        hyde_source = ""
        hyde_doc = ""
        graph_rag_used = False
        graph_added_count = 0

        cand_k = max(int(top_k) * 3, 15)
        raw = await self.retriever.search(
            active_query,
            city=target_city,
            district=eff_district,
            is_free=eff_is_free,
            top_k=cand_k,
            mode="hybrid",
        )
        ranked = await self.reranker.rerank(
            active_query, raw, top_k=cand_k, hints=hints
        )
        grade_info = grade_retrieval(active_query, ranked)
        grade_history.append(grade_info["grade"])

        # HyDE: strictly triggered only when initial retrieval grade is weak or empty
        if (
            enable_hyde
            and self.hyde_generator is not None
            and grade_info["grade"] in ("weak", "empty")
        ):
            hyde_hits, hyde_meta = await hyde_vector_recall(
                self.hyde_generator,
                self.retriever.index_store,
                rw["original_query"],
                city=target_city,
                district=eff_district,
                is_free=eff_is_free,
                top_k=cand_k,
            )
            hyde_used = True
            hyde_source = str(hyde_meta.get("source") or "")
            hyde_doc = str(hyde_meta.get("hypothetical_doc") or "")
            if hyde_doc:
                queries_tried.append(f"[HyDE] {hyde_doc}")
            if hyde_hits:
                fused = rrf_merge_results(
                    [("hybrid", raw, 1.0), ("hyde", hyde_hits, 0.7)],
                    top_k=cand_k,
                )
                ranked = await self.reranker.rerank(
                    active_query, fused, top_k=cand_k, hints=hints
                )
                raw = fused
                grade_info = grade_retrieval(active_query, ranked)
                grade_history.append(grade_info["grade"])

        # Lightweight GraphRAG: local 1-2 hop expansion + query-entity lookup
        if enable_graph_rag and self.graph_store is not None:
            graph_hits = self.graph_store.expand_candidates(
                ranked[:5],
                city=target_city,
                district=eff_district,
                is_free=eff_is_free,
                query=rw["original_query"],
                hints=hints,
                top_k=cand_k,
            )
            if graph_hits:
                graph_rag_used = True
                prev_ids = {ev.event_id for ev in raw}
                graph_added_count = sum(
                    1 for ev in graph_hits if ev.event_id not in prev_ids
                )
                fused_graph = rrf_merge_results(
                    [("base", raw, 1.0), ("graph", graph_hits, 0.45)],
                    top_k=cand_k,
                )
                ranked = await self.reranker.rerank(
                    active_query, fused_graph, top_k=cand_k, hints=hints
                )
                raw = fused_graph
                if grade_info["grade"] in ("weak", "empty"):
                    grade_info = grade_retrieval(active_query, ranked)
                    grade_history.append(grade_info["grade"])

        # Self-correction step 1: relax strict district / free filter if results are weak or empty
        if grade_info["grade"] in ("empty", "weak") and max_retries >= 1:
            if eff_district or eff_is_free is not None:
                if eff_district:
                    relaxed_filters.append("district")
                if eff_is_free is not None:
                    relaxed_filters.append("is_free")
                used_fallback = True
                raw_retry = await self.retriever.search(
                    active_query,
                    city=target_city,
                    district="",
                    is_free=None,
                    top_k=cand_k,
                    mode="hybrid",
                )
                ranked_retry = await self.reranker.rerank(
                    active_query, raw_retry, top_k=cand_k, hints=hints
                )
                if len(ranked_retry) >= len(ranked):
                    ranked = ranked_retry
                grade_info = grade_retrieval(active_query, ranked)
                grade_history.append(grade_info["grade"])

        # The caller's explicit district / is_free are hard constraints. Relaxed results do
        # not satisfy them, so say so in the payload: without this the model can present
        # out-of-district or paid events as if they matched what the user asked for.
        constraint_note = ""
        if relaxed_filters:
            parts: list[str] = []
            if "district" in relaxed_filters and eff_district:
                parts.append(f"城区（用户要求 {eff_district}）")
            if "is_free" in relaxed_filters and eff_is_free is not None:
                parts.append("免费" if eff_is_free else "付费")
            if parts:
                constraint_note = (
                    f"以下结果未满足用户指定的{'、'.join(parts)}条件，"
                    "回答时必须说明这是放宽条件后的替代推荐，不得当作符合原条件的活动。"
                )

        # Self-correction step 2: broaden to city-wide featured events if still empty
        if grade_info["grade"] == "empty" and max_retries >= 2:
            used_fallback = True
            broad_q = f"{target_city} 热门 展览 活动 推荐"
            queries_tried.append(broad_q)
            raw_broad = await self.retriever.search(
                broad_q,
                city=target_city,
                district="",
                is_free=None,
                top_k=cand_k,
                mode="hybrid",
            )
            ranked = await self.reranker.rerank(
                broad_q, raw_broad, top_k=cand_k, hints=hints
            )
            grade_info = grade_retrieval(broad_q, ranked)
            grade_history.append(grade_info["grade"])

        personalized = False
        if use_personalization and self.profile_store is not None and user_id:
            profile = self.profile_store.get_profile(user_id)
            if profile.has_signal:
                ranked = apply_personalization(ranked, profile)
                personalized = True

        wanted = hidden = 0
        if use_personalization and event_feedback:
            ranked, wanted, hidden = apply_event_feedback(ranked, event_feedback)
            personalized = personalized or bool(wanted or hidden)

        final_items = ranked[: max(1, int(top_k))]
        response: dict[str, Any] = {
            "ok": True,
            "city": target_city,
            "query": rw["original_query"],
            "rewritten_query": active_query,
            # ``total`` is the number of candidates after fusion and rerank, not the number
            # of events matching the query in the index — say so in the key name.
            "candidate_count": len(ranked),
            "returned": len(final_items),
            "items": [it.to_dict() for it in final_items],
            "rag_trace": {
                "queries_tried": queries_tried,
                "relaxed_filters": relaxed_filters,
                "constraint_note": constraint_note,
                "grade_history": grade_history,
                "used_fallback": used_fallback,
                "hyde_used": hyde_used,
                "hyde_source": hyde_source,
                "hyde_doc": hyde_doc,
                "graph_rag_used": graph_rag_used,
                "graph_added_count": graph_added_count,
                "personalized": personalized,
                "feedback_wanted": wanted,
                "feedback_hidden": hidden,
                "reranker": self.reranker.reranker_name,
            },
        }
        want_summary = include_graph_summary or any(
            cue in rw["original_query"] for cue in _OVERVIEW_CUES
        )
        if want_summary and self.graph_store is not None:
            response["graph_summary"] = self.graph_store.get_community_summary(
                target_city, district=eff_district
            )
        return response
