from __future__ import annotations

import asyncio
from copy import copy
from typing import Literal, Optional

from .vector_store import EventIndexStore, RetrievedEvent

RetrievalMode = Literal["hybrid", "bm25", "vector"]


class HybridRetriever:
    """Parallel FTS5 BM25 + sqlite-vec retrieval with Reciprocal Rank Fusion (RRF)."""

    def __init__(
        self,
        index_store: EventIndexStore,
        *,
        rrf_k: int = 60,
        bm25_weight: float = 0.45,
        vec_weight: float = 0.55,
    ) -> None:
        self.index_store = index_store
        self.rrf_k = max(1, int(rrf_k))
        self.bm25_weight = float(bm25_weight)
        self.vec_weight = float(vec_weight)

    async def search(
        self,
        query: str,
        *,
        city: str = "",
        district: str = "",
        is_free: Optional[bool] = None,
        top_k: int = 10,
        mode: RetrievalMode = "hybrid",
    ) -> list[RetrievedEvent]:
        clean_q = (query or "").strip()
        if not clean_q:
            return []

        limit = max(1, int(top_k))
        if mode == "bm25":
            return self.index_store.bm25_search(
                clean_q, city=city, district=district, is_free=is_free, top_k=limit
            )
        if mode == "vector":
            return await self.index_store.vector_search(
                clean_q, city=city, district=district, is_free=is_free, top_k=limit
            )

        candidate_k = max(limit * 2, 20)
        if getattr(self.index_store, "_mem_conn", None) is not None:
            bm25_res = self.index_store.bm25_search(
                clean_q,
                city=city,
                district=district,
                is_free=is_free,
                top_k=candidate_k,
            )
            vec_res = await self.index_store.vector_search(
                clean_q,
                city=city,
                district=district,
                is_free=is_free,
                top_k=candidate_k,
            )
        else:
            bm25_res, vec_res = await asyncio.gather(
                asyncio.to_thread(
                    self.index_store.bm25_search,
                    clean_q,
                    city=city,
                    district=district,
                    is_free=is_free,
                    top_k=candidate_k,
                ),
                self.index_store.vector_search(
                    clean_q,
                    city=city,
                    district=district,
                    is_free=is_free,
                    top_k=candidate_k,
                ),
            )

        merged: dict[int, RetrievedEvent] = {}
        for rank, item in enumerate(bm25_res, start=1):
            ev = copy(item)
            ev.matched_channels = ["bm25"]
            ev.rerank_reasons = []
            ev.personalization_reasons = []
            ev.bm25_rank = rank
            ev.rrf_score = self.bm25_weight / (self.rrf_k + rank)
            merged[ev.event_id] = ev

        for rank, item in enumerate(vec_res, start=1):
            rrf_delta = self.vec_weight / (self.rrf_k + rank)
            if item.event_id in merged:
                ev = merged[item.event_id]
                ev.vec_score = item.vec_score
                ev.vec_rank = rank
                ev.rrf_score += rrf_delta
                if "vector" not in ev.matched_channels:
                    ev.matched_channels.append("vector")
            else:
                ev = copy(item)
                ev.matched_channels = ["vector"]
                ev.rerank_reasons = []
                ev.personalization_reasons = []
                ev.vec_rank = rank
                ev.rrf_score = rrf_delta
                merged[ev.event_id] = ev

        # Normalize RRF relative to theoretical max single-rank dual-channel score
        max_possible = (self.bm25_weight + self.vec_weight) / (self.rrf_k + 1)
        ranked = sorted(
            merged.values(),
            key=lambda e: (e.rrf_score, e.vec_score, e.bm25_score),
            reverse=True,
        )
        for ev in ranked:
            ev.final_score = min(1.0, ev.rrf_score / max(max_possible, 1e-6))
        return ranked[:limit]
