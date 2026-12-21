from __future__ import annotations

import asyncio
from copy import copy
from typing import Literal, Optional

from .vector_store import EventIndexStore, RetrievedEvent

RetrievalMode = Literal["hybrid", "bm25", "vector"]


def rrf_merge_results(
    channels: list[tuple[str, list[RetrievedEvent], float]],
    *,
    rrf_k: int = 60,
    top_k: int = 20,
) -> list[RetrievedEvent]:
    """Merge multiple ranked RetrievedEvent lists using weighted Reciprocal Rank Fusion (RRF)."""
    k = max(1, int(rrf_k))
    limit = max(1, int(top_k))
    merged: dict[int, RetrievedEvent] = {}
    max_possible = 0.0

    for chan_name, items, weight in channels:
        w = float(weight)
        if not items or w <= 0.0:
            continue
        max_possible += w / (k + 1)
        for rank, item in enumerate(items, start=1):
            rrf_delta = w / (k + rank)
            if item.event_id in merged:
                ev = merged[item.event_id]
                if item.bm25_score > ev.bm25_score:
                    ev.bm25_score = item.bm25_score
                if item.bm25_rank is not None and (
                    ev.bm25_rank is None or item.bm25_rank < ev.bm25_rank
                ):
                    ev.bm25_rank = item.bm25_rank
                if item.vec_score > ev.vec_score:
                    ev.vec_score = item.vec_score
                if item.vec_rank is not None and (
                    ev.vec_rank is None or item.vec_rank < ev.vec_rank
                ):
                    ev.vec_rank = item.vec_rank
                ev.rrf_score += rrf_delta
                for ch in (item.matched_channels or [chan_name]):
                    if ch and ch not in ev.matched_channels:
                        ev.matched_channels.append(ch)
                if chan_name and chan_name not in ev.matched_channels:
                    ev.matched_channels.append(chan_name)
                for r in item.rerank_reasons:
                    if r and r not in ev.rerank_reasons:
                        ev.rerank_reasons.append(r)
                for pr in item.personalization_reasons:
                    if pr and pr not in ev.personalization_reasons:
                        ev.personalization_reasons.append(pr)
            else:
                ev = copy(item)
                ev.matched_channels = list(item.matched_channels)
                if not ev.matched_channels and chan_name:
                    ev.matched_channels = [chan_name]
                elif chan_name and chan_name not in ev.matched_channels:
                    ev.matched_channels.append(chan_name)
                ev.rerank_reasons = list(item.rerank_reasons)
                ev.personalization_reasons = list(item.personalization_reasons)
                ev.rrf_score = rrf_delta
                merged[ev.event_id] = ev

    denom = max(max_possible, 1e-6)
    ranked = sorted(
        merged.values(),
        key=lambda e: (e.rrf_score, e.vec_score, e.bm25_score),
        reverse=True,
    )
    for ev in ranked:
        ev.final_score = min(1.0, ev.rrf_score / denom)
    return ranked[:limit]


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
            return await asyncio.to_thread(
                self.index_store.bm25_search,
                clean_q,
                city=city,
                district=district,
                is_free=is_free,
                top_k=limit,
            )
        if mode == "vector":
            return await self.index_store.vector_search(
                clean_q, city=city, district=district, is_free=is_free, top_k=limit
            )

        candidate_k = max(limit * 2, 20)
        # A shared :memory: connection must not be used from two threads at once, so the
        # in-memory index runs the channels sequentially; file-backed indexes run them
        # concurrently, each off the event loop.
        if getattr(self.index_store, "_mem_conn", None) is not None:
            bm25_res = await asyncio.to_thread(
                self.index_store.bm25_search,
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

        # Keep clean single-source channel lists before RRF merging
        return rrf_merge_results(
            [
                ("bm25", bm25_res, self.bm25_weight),
                ("vector", vec_res, self.vec_weight),
            ],
            rrf_k=self.rrf_k,
            top_k=limit,
        )
