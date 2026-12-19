from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional, Protocol

import httpx

from ..config import (
    is_local_or_private_host,
    load_embedding_settings,
    normalize_embedding_base_url,
)
from .embeddings import tokenize_chinese_and_english
from .vector_store import RetrievedEvent

_INDOOR_RE_WORDS = (
    "室内", "美术馆", "博物馆", "展览", "艺术展", "画展", "剧场",
    "沙龙", "书店", "大厦", "会议中心", "博览中心", "livehouse",
)
_OUTDOOR_WORDS = ("公园", "露营", "徒步", "草坪", "户外", "登山", "骑行")


class Reranker(Protocol):
    reranker_name: str

    async def rerank(
        self,
        query: str,
        candidates: list[RetrievedEvent],
        *,
        top_k: int = 8,
        hints: dict[str, Any] | None = None,
    ) -> list[RetrievedEvent]: ...


class HeuristicMultiFactorReranker:
    """Zero-dependency multi-factor reranker scoring lexical, intent, and completeness signals."""

    reranker_name = "heuristic-multifactor"

    async def rerank(
        self,
        query: str,
        candidates: list[RetrievedEvent],
        *,
        top_k: int = 8,
        hints: dict[str, Any] | None = None,
    ) -> list[RetrievedEvent]:
        if not candidates:
            return []

        q_lower = (query or "").strip().lower()
        q_tokens = {
            t
            for t in tokenize_chinese_and_english(
                q_lower, expand_synonyms=True, include_unigrams=False
            )
            if len(t) >= 2
        }
        hint_dict = hints or {}
        want_free = bool(hint_dict.get("is_free")) or any(
            k in q_lower for k in ("免费", "0元", "免票", "不要钱")
        )
        want_indoor = bool(hint_dict.get("indoor_hint")) or any(
            k in q_lower for k in ("室内", "雨天", "下雨", "避雨", "躲雨", "冷天", "安静")
        )
        target_district = str(hint_dict.get("district") or "").strip().rstrip("区县市")

        base_vals = [
            (c.rrf_score if c.rrf_score > 0 else max(c.vec_score, c.final_score))
            for c in candidates
        ]
        max_base = max(base_vals) if base_vals else 1.0
        denom = max(max_base, 1e-6)

        for item, base_raw in zip(candidates, base_vals):
            base_norm = base_raw / denom
            score = 0.52 * base_norm
            reasons: list[str] = []

            title_lower = item.name.lower()
            doc_lower = item.doc_text.lower() or f"{title_lower} {item.venue.lower()} {item.ai_comment.lower()}"

            if q_tokens:
                title_hits = sum(1 for t in q_tokens if t in title_lower)
                doc_hits = sum(1 for t in q_tokens if t in doc_lower)
                title_cov = min(1.0, title_hits / max(1, min(len(q_tokens), 4)))
                doc_cov = min(1.0, doc_hits / max(1, min(len(q_tokens), 6)))
                score += 0.16 * doc_cov + 0.12 * title_cov
                if title_hits > 0:
                    reasons.append("标题高度匹配查询词")
                elif doc_hits > 0:
                    reasons.append("活动描述契合查询")

            if len(item.matched_channels) >= 2:
                score += 0.06
                reasons.append("双路检索共同命中")

            if want_free:
                if item.is_free is True or "免费" in item.price:
                    score += 0.12
                    reasons.append("符合免费/免票诉求")
                elif item.is_free is False:
                    score -= 0.08

            if want_indoor:
                if any(w in doc_lower for w in _INDOOR_RE_WORDS):
                    score += 0.12
                    reasons.append("室内场馆适宜避雨/安静体验")
                elif any(w in doc_lower for w in _OUTDOOR_WORDS):
                    score -= 0.10

            if target_district and target_district in item.district:
                score += 0.10
                reasons.append(f"位于目标区域 {item.district}")

            if item.url and item.venue and "待核实" not in item.venue:
                score += 0.04

            item.rerank_score = max(0.0, min(1.0, score))
            item.final_score = item.rerank_score
            item.rerank_reasons = reasons

        ranked = sorted(
            candidates,
            key=lambda c: (c.rerank_score, c.rrf_score, c.vec_score),
            reverse=True,
        )
        return ranked[: max(1, int(top_k))]


class CrossEncoderAPIReranker:
    """OpenAI/Jina/SiliconFlow-compatible /v1/rerank client with heuristic fallback."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        *,
        timeout: float = 10.0,
        client: Optional[httpx.AsyncClient] = None,
        fallback: Optional[HeuristicMultiFactorReranker] = None,
        circuit_breaker: Optional[Any] = None,
    ) -> None:
        self._base_url = normalize_embedding_base_url(base_url)
        self._api_key = (api_key or "").strip()
        self._model = model.strip()
        self._timeout = max(2.0, float(timeout))
        self._client = client
        self._fallback = fallback or HeuristicMultiFactorReranker()
        self._circuit_breaker = circuit_breaker
        self.reranker_name = f"cross-encoder:{self._model}"

    async def rerank(
        self,
        query: str,
        candidates: list[RetrievedEvent],
        *,
        top_k: int = 8,
        hints: dict[str, Any] | None = None,
    ) -> list[RetrievedEvent]:
        if not candidates:
            return []

        docs = [c.doc_text or f"{c.name} {c.district} {c.venue} {c.ai_comment}" for c in candidates]
        url = f"{self._base_url}/rerank"
        hdrs = {"Content-Type": "application/json"}
        if self._api_key:
            hdrs["Authorization"] = f"Bearer {self._api_key}"
        body = {
            "model": self._model,
            "query": query,
            "documents": docs,
            "top_n": min(len(docs), max(1, int(top_k))),
        }

        if self._circuit_breaker is not None and not self._circuit_breaker.allow_request():
            return await self._fallback.rerank(
                query, candidates, top_k=top_k, hints=hints
            )

        try:
            if self._client is not None:
                resp = await self._client.post(url, json=body, headers=hdrs)
                resp.raise_for_status()
                data = resp.json()
            else:
                trust_env = not is_local_or_private_host(self._base_url)
                async with httpx.AsyncClient(
                    trust_env=trust_env, timeout=self._timeout
                ) as local_client:
                    resp = await local_client.post(url, json=body, headers=hdrs)
                    resp.raise_for_status()
                    data = resp.json()

            rows = data.get("results") or []
            if not rows:
                raise ValueError("Empty rerank results")

            reranked: list[RetrievedEvent] = []
            seen_idx: set[int] = set()
            for r in rows:
                idx = int(r.get("index", -1))
                if idx < 0 or idx >= len(candidates) or idx in seen_idx:
                    continue
                seen_idx.add(idx)
                item = candidates[idx]
                rel = float(r.get("relevance_score", r.get("score", 0.0)))
                item.rerank_score = max(0.0, min(1.0, rel))
                item.final_score = item.rerank_score
                item.rerank_reasons = [f"Cross-Encoder ({self._model}) 精排"]
                reranked.append(item)

            reranked.sort(key=lambda c: c.rerank_score, reverse=True)
            if self._circuit_breaker is not None:
                self._circuit_breaker.record_success()
            return reranked[: max(1, int(top_k))]
        except Exception:
            if self._circuit_breaker is not None:
                self._circuit_breaker.record_failure()
            return await self._fallback.rerank(
                query, candidates, top_k=top_k, hints=hints
            )


def create_reranker(
    *,
    project_root: Optional[Path] = None,
    circuit_breaker: Optional[Any] = None,
) -> Reranker:
    """Create CrossEncoderAPIReranker from env or [embedding].rerank_model, else heuristic."""
    model = os.environ.get("AGENT_RERANK_MODEL", "").strip()
    base_url = os.environ.get("AGENT_RERANK_BASE_URL", "").strip()
    api_key = os.environ.get("AGENT_RERANK_API_KEY", "").strip()
    if model and base_url:
        return CrossEncoderAPIReranker(
            base_url=base_url,
            api_key=api_key,
            model=model,
            circuit_breaker=circuit_breaker,
        )

    emb = load_embedding_settings(project_root=project_root)
    if emb.rerank_model and emb.base_url:
        return CrossEncoderAPIReranker(
            base_url=emb.base_url,
            api_key=emb.api_key,
            model=emb.rerank_model,
            circuit_breaker=circuit_breaker,
        )
    return HeuristicMultiFactorReranker()
