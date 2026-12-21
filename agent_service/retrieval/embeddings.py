from __future__ import annotations

import hashlib
import math
import os
import re
from pathlib import Path
from typing import Any, Optional, Protocol

import httpx
import numpy as np

from ..config import (
    AgentSettings,
    is_local_or_private_host,
    load_agent_settings,
    load_embedding_settings,
    normalize_embedding_base_url,
)

_CJK_SPAN_RE = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_+-]*", re.IGNORECASE)

# 轻量语义同义词锚点：在本地哈希向量与 FTS5 索引词中做一致展开，提升口语表达召回
_SYNONYM_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("sem_free", ("免费", "0元", "免票", "不要钱", "公益")),
    ("sem_exhibition", ("展览", "美术馆", "艺术展", "艺术", "画展", "摄影展", "摄影", "博物馆", "看展", "文艺")),
    ("sem_tech", ("技术", "ai", "开发者", "开源", "沙龙", "大模型", "算法", "编程", "程序员", "meetup", "黑客松", "llm")),
    ("sem_indoor", ("室内", "雨天", "下雨", "避雨", "躲雨", "馆内", "冷天", "保暖", "美术馆", "博物馆", "剧场", "展厅", "沙龙", "书店")),
    ("sem_anime", ("漫展", "二次元", "动漫", "cos", "同人", "谷子", "acg")),
    ("sem_market", ("市集", "文创", "手作", "逛街", "集市", "快闪", "摊位")),
    ("sem_show", ("演出", "音乐会", "话剧", "脱口秀", "livehouse", "戏剧", "音乐", "戏剧", "喜剧")),
    ("sem_photo", ("拍照", "打卡", "出片", "潮流", "文艺", "小众", "安静", "美学")),
    ("sem_family", ("亲子", "带娃", "儿童", "家庭", "小朋友", "研学")),
    ("sem_outdoor", ("户外", "露营", "徒步", "公园", "草坪", "市郊", "骑行", "跑步")),
)


class EmbeddingProvider(Protocol):
    dimension: int
    provider_name: str

    async def embed_texts(self, texts: list[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...


def tokenize_chinese_and_english(
    text: str,
    *,
    expand_synonyms: bool = True,
    include_unigrams: bool = True,
) -> list[str]:
    """Tokenize Chinese/English text into unigrams, bigrams, trigrams, ASCII words, and synonym anchors."""
    clean = (text or "").strip().lower()
    if not clean:
        return []

    tokens: list[str] = []
    for span in _CJK_SPAN_RE.findall(clean):
        n = len(span)
        if include_unigrams:
            for ch in span:
                tokens.append(ch)
        if n >= 2:
            for i in range(n - 1):
                tokens.append(span[i : i + 2])
        if n >= 3:
            for i in range(n - 2):
                tokens.append(span[i : i + 3])

    for tok in _ASCII_TOKEN_RE.findall(clean):
        if len(tok) >= 2 or tok.isdigit():
            tokens.append(tok)

    if expand_synonyms:
        for anchor, kws in _SYNONYM_GROUPS:
            if any(kw in clean for kw in kws):
                # Inject semantic anchor twice so local vector projection captures concept similarity
                tokens.append(anchor)
                tokens.append(anchor)

    return tokens


def tokenize_for_fts(text: str) -> str:
    """Build space-separated Chinese ngram + ASCII + semantic anchor tokens for SQLite FTS5."""
    tokens = tokenize_chinese_and_english(
        text, expand_synonyms=True, include_unigrams=True
    )
    # Deduplicate while preserving frequency signal lightly (cap repeats at 2)
    counts: dict[str, int] = {}
    out: list[str] = []
    for t in tokens:
        cnt = counts.get(t, 0)
        if cnt < 2:
            out.append(t)
            counts[t] = cnt + 1
    return " ".join(out)


def build_event_document(event: dict[str, Any]) -> str:
    """Construct rich searchable text representation for an event record."""
    name = str(event.get("name") or "").strip()
    short_title = str(event.get("short_title") or "").strip()
    city = str(event.get("city") or "").strip()
    district = str(event.get("district") or "").strip()
    venue = str(event.get("venue") or "").strip()
    category = str(event.get("category") or "").strip()
    genre = str(event.get("genre") or "").strip()
    vibe_tags = event.get("vibe_tags") or ""
    if isinstance(vibe_tags, list):
        vibe_str = " ".join(str(x) for x in vibe_tags if x)
    else:
        vibe_str = str(vibe_tags).strip()
    ai_comment = str(event.get("ai_comment") or "").strip()
    note = str(event.get("note") or "").strip()
    is_free = event.get("is_free")
    price_text = str(event.get("price_text") or event.get("price") or "").strip()
    price_label = "免费 免票 0元" if is_free in (True, 1) else price_text

    parts = [
        name,
        short_title,
        f"{city} {district}".strip(),
        venue,
        category,
        genre,
        vibe_str,
        price_label,
        ai_comment,
        note,
    ]
    return " | ".join(p for p in parts if p)


def compute_event_hash(event: dict[str, Any]) -> str:
    """Deterministic SHA-256 content hash for incremental index updates."""
    doc = build_event_document(event)
    payload = "|".join(
        [
            str(event.get("id") or event.get("event_id") or ""),
            str(event.get("start_date") or ""),
            str(event.get("end_date") or ""),
            str(event.get("url") or ""),
            doc,
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _l2_normalize(vec: np.ndarray) -> list[float]:
    norm = float(np.linalg.norm(vec))
    if norm <= 1e-12:
        # Non-zero fallback unit vector so vec0 never divides by zero
        out = np.zeros_like(vec, dtype=np.float32)
        if len(out) > 0:
            out[0] = 1.0
        return out.tolist()
    return (vec / norm).astype(np.float32).tolist()


class LocalHashEmbeddingProvider:
    """Zero-dependency signed-hash semantic embedding provider backed by numpy."""

    def __init__(self, dimension: int = 256) -> None:
        self.dimension = max(32, int(dimension))
        self.provider_name = "local-hash"

    def _embed_one(self, text: str) -> list[float]:
        tokens = tokenize_chinese_and_english(
            text, expand_synonyms=True, include_unigrams=True
        )
        vec = np.zeros(self.dimension, dtype=np.float32)
        if not tokens:
            return _l2_normalize(vec)

        tf: dict[str, int] = {}
        for tok in tokens:
            tf[tok] = tf.get(tok, 0) + 1

        for tok, count in tf.items():
            # Longer n-grams and semantic anchors carry higher salience
            length_bonus = 1.8 if tok.startswith("sem_") else (1.4 if len(tok) >= 2 else 0.7)
            weight = (1.0 + math.log(count)) * length_bonus
            digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
            raw_int = int.from_bytes(digest, "little", signed=False)
            bucket = raw_int % self.dimension
            sign = 1.0 if ((raw_int >> 63) & 1) == 0 else -1.0
            vec[bucket] += sign * weight

        return _l2_normalize(vec)

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        return self._embed_one(text)


def _infer_default_dim(model: str) -> int:
    low = (model or "").lower()
    if any(k in low for k in ("bge-m3", "group/bge", "bge-large", "text-embedding-v3")):
        return 1024
    if any(k in low for k in ("bge-base", "nomic")):
        return 768
    if "bge-small" in low:
        return 512
    if "text-embedding-3-large" in low:
        return 3072
    return 1536


class EmbeddingUnavailableError(RuntimeError):
    """Remote embedding call failed or its circuit breaker is open.

    Raised instead of silently substituting vectors from another space: a same-dimension hash vector
    is not comparable with the indexed ones, so callers must degrade (e.g. BM25-only retrieval) or
    abort the write rather than mix spaces.
    """


class OpenAICompatibleEmbeddingProvider:
    """OpenAI-compatible /v1/embeddings provider with batching.

    Raises EmbeddingUnavailableError when the remote service fails or its breaker is open; the
    caller decides how to degrade.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        *,
        dimension: Optional[int] = None,
        timeout: float = 20.0,
        batch_size: int = 32,
        client: Optional[httpx.AsyncClient] = None,
        circuit_breaker: Optional[Any] = None,
    ) -> None:
        self._base_url = normalize_embedding_base_url(base_url)
        self._api_key = (api_key or "").strip()
        self._model = (model or "text-embedding-3-small").strip()
        self._client = client
        self._timeout = max(3.0, float(timeout))
        self._batch_size = max(1, min(64, int(batch_size)))
        self._explicit_dimension = dimension
        self.dimension = int(dimension or _infer_default_dim(self._model))
        self._circuit_breaker = circuit_breaker
        self.provider_name = f"openai-compatible:{self._model}"

    def _headers(self) -> dict[str, str]:
        hdrs = {"Content-Type": "application/json"}
        if self._api_key:
            hdrs["Authorization"] = f"Bearer {self._api_key}"
        return hdrs

    async def _call_batch(
        self, local_or_injected: httpx.AsyncClient, batch: list[str]
    ) -> list[list[float]]:
        url = f"{self._base_url}/embeddings"
        body: dict[str, Any] = {"model": self._model, "input": batch}
        if self._explicit_dimension and "text-embedding-3" in self._model:
            body["dimensions"] = self._explicit_dimension

        resp = await local_or_injected.post(url, json=body, headers=self._headers())
        resp.raise_for_status()
        data = resp.json()

        rows = sorted(data.get("data") or [], key=lambda r: int(r.get("index", 0)))
        if len(rows) != len(batch):
            raise ValueError("Embedding response count mismatch")

        vectors: list[list[float]] = []
        for row in rows:
            arr = np.asarray(row["embedding"], dtype=np.float32)
            self.dimension = int(arr.shape[0])
            vectors.append(_l2_normalize(arr))
        return vectors

    async def _call_remote(self, texts: list[str]) -> list[list[float]]:
        all_vectors: list[list[float]] = []
        if self._client is not None:
            for i in range(0, len(texts), self._batch_size):
                all_vectors.extend(
                    await self._call_batch(self._client, texts[i : i + self._batch_size])
                )
            return all_vectors

        trust_env = not is_local_or_private_host(self._base_url)
        async with httpx.AsyncClient(
            trust_env=trust_env, timeout=self._timeout
        ) as local_client:
            for i in range(0, len(texts), self._batch_size):
                all_vectors.extend(
                    await self._call_batch(local_client, texts[i : i + self._batch_size])
                )
        return all_vectors

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if self._circuit_breaker is not None and not self._circuit_breaker.allow_request():
            raise EmbeddingUnavailableError(
                f"embedding 熔断器处于 open 状态，暂不请求模型 {self._model}"
            )
        try:
            vectors = await self._call_remote(texts)
            if self._circuit_breaker is not None:
                self._circuit_breaker.record_success()
            return vectors
        except Exception as exc:
            if self._circuit_breaker is not None:
                self._circuit_breaker.record_failure()
            raise EmbeddingUnavailableError(
                f"远端 embedding 调用失败（模型 {self._model}）：{exc}"
            ) from exc

    async def embed_query(self, text: str) -> list[float]:
        vecs = await self.embed_texts([text])
        return vecs[0] if vecs else [0.0] * self.dimension


def create_embedding_provider(
    settings: Optional[AgentSettings] = None,
    *,
    project_root: Optional[Path] = None,
    circuit_breaker: Optional[Any] = None,
) -> EmbeddingProvider:
    """Create remote OpenAI-compatible provider from [embedding] config/env, else LocalHashEmbeddingProvider.

    A configured ``model`` with no reachable ``base_url`` raises instead of silently
    falling back to hash vectors: the two live in incompatible vector spaces, so a silent
    fallback writes hash vectors into an index that may already hold remote ones (and the
    reverse), which AGENTS.md forbids. Leaving ``model`` empty is the supported way to ask
    for hash vectors.
    """
    emb = load_embedding_settings(project_root=project_root)
    if emb.model:
        base_url = emb.base_url
        api_key = emb.api_key
        if not base_url:
            cfg = settings or load_agent_settings(project_root=project_root)
            base_url = cfg.base_url
            api_key = api_key or cfg.api_key
        if base_url:
            return OpenAICompatibleEmbeddingProvider(
                base_url=base_url,
                api_key=api_key,
                model=emb.model,
                dimension=emb.dimension,
                timeout=emb.timeout,
                circuit_breaker=circuit_breaker,
            )
        raise EmbeddingUnavailableError(
            f"已配置 embedding 模型 '{emb.model}'，但 [embedding] base_url 与 [llm] base_url 均为空，"
            "无法确定向量服务地址。为避免把本地哈希向量写入远端向量索引，本次启动中止；"
            "请补全 base_url，或清空 model 以明确使用本地哈希向量。"
        )

    local_dim = int(emb.dimension) if emb.dimension else 256
    return LocalHashEmbeddingProvider(dimension=local_dim)

