from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import httpx
import sqlite_vec

from ..location import _strip_district_suffix, event_district
from .embeddings import (
    EmbeddingProvider,
    EmbeddingUnavailableError,
    LocalHashEmbeddingProvider,
    build_event_document,
    compute_event_hash,
    tokenize_for_fts,
)

logger = logging.getLogger(__name__)

_FTS_STRIP_RE = re.compile(r'["\'()\[\]{}:*^\-+~/\\]')
_FTS_RESERVED = frozenset({"and", "or", "not", "near"})

# Rust clamps GET /api/events limit to 500; page with offset beyond that.
_RADAR_EVENTS_PAGE = 500
_GRAPH_RULES = "district-date-v1"


def _radar_db_mtime(path: Path) -> Optional[float]:
    """Newest mtime of a SQLite DB file and its WAL.

    WAL mode only bumps the main file on checkpoint, so the -wal file has to be considered too.
    """
    if not path.is_file():
        return None
    mtimes = [path.stat().st_mtime]
    wal = path.with_name(path.name + "-wal")
    if wal.is_file():
        mtimes.append(wal.stat().st_mtime)
    return max(mtimes)


# Raw Radar DB stores macro codes ("A"/"B"/"C"); map API genre (or inferred keywords)
# to readable Chinese categories so vector search and GraphRAG Category nodes stay meaningful.
GENRE_CATEGORY_MAP: dict[str, str] = {
    "expo": "展览",
    "exhibition": "展览",
    "outdoor": "户外",
    "salon": "沙龙",
    "museum": "博物馆/文博",
    "anime": "二次元/漫展",
    "concert": "演出/音乐",
    "theater": "戏剧/话剧",
    "dance": "舞蹈",
    "opera": "戏曲/歌剧",
    "comedy": "喜剧/脱口秀",
    "market": "市集",
    "family": "亲子/家庭",
    "festival": "节庆/游园",
    "sports": "运动/户外",
    "tech": "科技/沙龙",
}

_CATEGORY_KEYWORD_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("喜剧/脱口秀", ("脱口秀", "喜剧", "相声", "单口")),
    ("二次元/漫展", ("漫展", "同人", "二次元", "cos", "only", "动漫")),
    ("博物馆/文博", ("博物馆", "博物院", "文物", "古籍")),
    ("展览", ("展览", "美术馆", "艺术展", "摄影展", "画展", "特展", "艺术馆")),
    ("市集", ("市集", "集市", "跳蚤市场", "文创市集")),
    ("演出/音乐", ("演唱会", "音乐会", "livehouse", "乐队", "音乐节")),
    ("戏剧/话剧", ("话剧", "戏剧", "音乐剧", "舞台剧", "歌剧", "舞剧")),
    ("亲子/家庭", ("亲子", "儿童", "恐龙", "海洋馆")),
    ("科技/沙龙", ("ai", "开发者", "技术", "黑客松", "开源", "沙龙", "峰会", "大会")),
    ("桌游/互动", ("桌游", "卡牌", "剧本杀", "密室")),
    ("运动/户外", ("徒步", "露营", "跑步", "马拉松", "骑行", "运动")),
)


def normalize_event_category(
    raw_category: str,
    *,
    genre: str = "",
    name: str = "",
    venue: str = "",
    note: str = "",
) -> str:
    """Convert raw macro category codes (A/B/C/other/empty) into readable Chinese labels."""
    raw = str(raw_category or "").strip()
    if raw.lower() in GENRE_CATEGORY_MAP:
        return GENRE_CATEGORY_MAP[raw.lower()]
    if raw.upper() not in ("", "A", "B", "C", "OTHER", "UNKNOWN"):
        return raw
    g = str(genre or "").strip().lower()
    if g in GENRE_CATEGORY_MAP:
        return GENRE_CATEGORY_MAP[g]
    blob = f"{name} {venue} {note}".lower()
    for label, keywords in _CATEGORY_KEYWORD_RULES:
        if any(kw in blob for kw in keywords):
            return label
    upper = raw.upper()
    if upper == "B":
        return "科技/沙龙"
    if upper == "C":
        return GENRE_CATEGORY_MAP["expo"]  # 与 Rust genre_of_rich 的展会源默认值一致
    return "文化/休闲" if upper == "A" else "其他"


def event_index_fields(raw: dict[str, Any]) -> tuple[str, str, str]:
    """共享索引与独立建图的字段口径。冲突的两处地址留在原备注，不取任意一处。"""
    note = str(raw.get("note") or "")
    venue = str(raw.get("venue") or "").strip()
    if "场馆信息冲突" in note:
        venue, district = "", ""
    else:
        district = event_district(str(raw.get("city") or ""), str(raw.get("district") or ""), venue)
    category = normalize_event_category(
        str(raw.get("category") or ""), genre=str(raw.get("genre") or ""),
        name=str(raw.get("name") or ""), venue=venue, note=note,
    )
    return venue, district, category


async def _fetch_api_enrichments(
    radar_api_base: str,
    cities: set[str],
    *,
    http_client: Optional[httpx.AsyncClient] = None,
) -> Optional[dict[int, dict[str, str]]]:
    """Fetch event id -> {district, genre} from GET /api/events for each city.

    Rust derives district (from venue / note / name) and genre when serializing, while the raw DB
    columns are often empty or macro codes (A/B/C). Returns None when the API cannot be reached.
    """
    enriched: dict[int, dict[str, str]] = {}
    owned_client = http_client is None
    client = http_client or httpx.AsyncClient(trust_env=False, timeout=10.0)
    try:
        for city in sorted(c for c in cities if c):
            offset = 0
            while True:
                resp = await client.get(
                    f"{radar_api_base.rstrip('/')}/api/events",
                    params={
                        "city": city,
                        "status": "active",
                        "limit": _RADAR_EVENTS_PAGE,
                        "offset": offset,
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                items = data.get("items") if isinstance(data, dict) else None
                if not isinstance(items, list) or not items:
                    break
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    dist = str(item.get("district") or "").strip()
                    genre = str(item.get("genre") or "").strip().lower()
                    try:
                        ev_id = int(item.get("id"))
                    except (TypeError, ValueError):
                        continue
                    if dist or genre:
                        enriched[ev_id] = {"district": dist, "genre": genre}
                if len(items) < _RADAR_EVENTS_PAGE:
                    break
                offset += len(items)
        return enriched
    except Exception as exc:
        logger.warning(
            "Radar API 不可达（%s），检索索引暂用原始城区与类别列，下次检索时重试",
            type(exc).__name__,
        )
        return None
    finally:
        if owned_client:
            await client.aclose()


@dataclass
class RetrievedEvent:
    event_id: int
    name: str
    city: str = ""
    district: str = ""
    venue: str = ""
    date: str = ""
    price: str = ""
    is_free: Optional[bool] = None
    category: str = ""
    url: str = ""
    ai_comment: str = ""
    vibe_tags: str = ""
    doc_text: str = ""
    bm25_score: float = 0.0
    bm25_rank: Optional[int] = None
    vec_score: float = 0.0
    vec_rank: Optional[int] = None
    rrf_score: float = 0.0
    rerank_score: float = 0.0
    profile_affinity: float = 0.0
    final_score: float = 0.0
    matched_channels: list[str] = field(default_factory=list)
    rerank_reasons: list[str] = field(default_factory=list)
    personalization_reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.event_id,
            "name": self.name,
            "city": self.city,
            "district": self.district,
            "venue": self.venue,
            "date": self.date,
            "price": self.price,
            "is_free": self.is_free,
            "category": self.category,
            "url": self.url,
            "ai_comment": self.ai_comment,
            "vibe_tags": self.vibe_tags,
            "scores": {
                "bm25": round(self.bm25_score, 4),
                "vector": round(self.vec_score, 4),
                "rrf": round(self.rrf_score, 5),
                "rerank": round(self.rerank_score, 4),
                "profile_affinity": round(self.profile_affinity, 4),
                "final": round(self.final_score, 4),
            },
            "matched_channels": list(self.matched_channels),
            "rerank_reasons": list(self.rerank_reasons),
            "personalization_reasons": list(self.personalization_reasons),
        }


def _format_date_span(start_date: str, end_date: str) -> str:
    sd = (start_date or "").strip()
    ed = (end_date or "").strip()
    return sd if not ed or ed == sd else f"{sd}~{ed}"


def _build_fts_match_query(query: str) -> str:
    fts_tokens = tokenize_for_fts(query).split()
    safe_terms: list[str] = []
    seen: set[str] = set()
    for tok in fts_tokens:
        cleaned = _FTS_STRIP_RE.sub("", tok).strip()
        if not cleaned or cleaned.lower() in _FTS_RESERVED:
            continue
        if cleaned in seen:
            continue
        seen.add(cleaned)
        safe_terms.append(f'"{cleaned}"')
        if len(safe_terms) >= 24:
            break
    return " OR ".join(safe_terms)


class EventIndexStore:
    """SQLite-vec + FTS5 hybrid event index with incremental SHA-256 sync."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        embedding_provider: Optional[EmbeddingProvider] = None,
        graph_store: Optional[Any] = None,
    ) -> None:
        if db_path is None:
            root = Path(__file__).resolve().parent.parent.parent
            target = root / "data" / "event_index.sqlite"
            target.parent.mkdir(parents=True, exist_ok=True)
            self._db_path = str(target)
        else:
            self._db_path = str(db_path)
            if self._db_path != ":memory:":
                Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)

        self.embedding_provider: EmbeddingProvider = (
            embedding_provider or LocalHashEmbeddingProvider()
        )
        self.graph_store: Optional[Any] = graph_store
        self._mem_conn: Optional[sqlite3.Connection] = None
        self._mem_lock = threading.RLock()
        self._vec_dim = int(self.embedding_provider.dimension)
        # Source tracking for lazy freshness checks (see ensure_fresh)
        self._radar_db_path: Optional[str] = None
        self._radar_api_base: Optional[str] = None
        self._radar_http_client: Optional[httpx.AsyncClient] = None
        self._last_sync_mtime: Optional[float] = None
        self._derived_refresh_pending = False
        self._last_fresh_check: Optional[float] = None
        if self._db_path == ":memory:":
            self._mem_conn = self._open_raw_connection()
        self._init_schema()

    def _open_raw_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=10.0, check_same_thread=False)
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        return conn

    def _connect(self) -> sqlite3.Connection:
        if self._mem_conn is not None:
            return self._mem_conn
        return self._open_raw_connection()

    def _close_if_needed(self, conn: sqlite3.Connection) -> None:
        if self._mem_conn is None:
            conn.close()

    def close(self) -> None:
        if self._mem_conn is not None:
            try:
                self._mem_conn.close()
            except Exception:
                pass
            self._mem_conn = None

    def __del__(self) -> None:
        self.close()

    def _init_schema(self) -> None:
        dim = int(self.embedding_provider.dimension)
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS index_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS event_docs (
                    event_id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    city TEXT DEFAULT '',
                    district TEXT DEFAULT '',
                    venue TEXT DEFAULT '',
                    start_date TEXT DEFAULT '',
                    end_date TEXT DEFAULT '',
                    price_text TEXT DEFAULT '',
                    is_free INTEGER,
                    category TEXT DEFAULT '',
                    url TEXT DEFAULT '',
                    ai_comment TEXT DEFAULT '',
                    vibe_tags TEXT DEFAULT '',
                    doc_text TEXT NOT NULL,
                    fts_text TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_event_docs_city ON event_docs(city)"
            )
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS event_fts USING fts5(
                    event_id UNINDEXED,
                    city UNINDEXED,
                    district UNINDEXED,
                    fts_text
                )
                """
            )
            row = conn.execute(
                "SELECT value FROM index_meta WHERE key = 'embedding_dim'"
            ).fetchone()
            prov_row = conn.execute(
                "SELECT value FROM index_meta WHERE key = 'embedding_provider'"
            ).fetchone()
            prev_dim = int(row[0]) if row and str(row[0]).isdigit() else None
            prev_prov = str(prov_row[0]) if prov_row else None
            cur_prov = getattr(self.embedding_provider, "provider_name", "local-hash")
            if (prev_dim is not None and prev_dim != dim) or (
                prev_prov is not None and prev_prov != cur_prov
            ):
                conn.execute("DROP TABLE IF EXISTS event_vec")
                conn.execute("UPDATE event_docs SET content_hash = ''")

            conn.execute(
                f"""
                CREATE VIRTUAL TABLE IF NOT EXISTS event_vec USING vec0(
                    event_id INTEGER PRIMARY KEY,
                    embedding float[{dim}]
                )
                """
            )
            conn.execute(
                "INSERT OR REPLACE INTO index_meta(key, value) VALUES ('embedding_dim', ?)",
                (str(dim),),
            )
            conn.execute(
                "INSERT OR REPLACE INTO index_meta(key, value) VALUES ('embedding_provider', ?)",
                (cur_prov,),
            )
            self._vec_dim = dim
            conn.commit()
        finally:
            self._close_if_needed(conn)

    def count_docs(self, city: str = "") -> int:
        with self._mem_lock:
            conn = self._connect()
            try:
                clean_city = (city or "").strip()
                if clean_city:
                    row = conn.execute(
                        "SELECT COUNT(*) FROM event_docs WHERE city = ?", (clean_city,)
                    ).fetchone()
                else:
                    row = conn.execute("SELECT COUNT(*) FROM event_docs").fetchone()
                return int(row[0]) if row and row[0] is not None else 0
            finally:
                self._close_if_needed(conn)

    async def sync_events(
        self,
        events: list[dict[str, Any]],
        *,
        prune_missing: bool = False,
    ) -> dict[str, int]:
        """Incrementally index events by SHA-256 content_hash into docs, FTS5, and sqlite-vec."""
        conn = self._connect()
        try:
            refresh_graph = self.graph_store is not None and prune_missing and not conn.execute(
                "SELECT 1 FROM index_meta WHERE key = 'graph_rules' AND value = ?", (_GRAPH_RULES,)
            ).fetchone()
            existing_hashes = {
                int(r[0]): str(r[1] or "")
                for r in conn.execute("SELECT event_id, content_hash FROM event_docs").fetchall()
            }
        finally:
            self._close_if_needed(conn)

        to_upsert: list[tuple[dict[str, Any], int, str, str, str]] = []
        skipped = 0
        incoming_ids: set[int] = set()

        prepared_events: list[dict[str, Any]] = []
        for raw in events:
            ev_dict = dict(raw)
            venue, district, category = event_index_fields(raw)
            ev_dict.update(venue=venue, district=district, category=category)
            prepared_events.append(ev_dict)

        for raw in prepared_events:
            raw_id = raw.get("id") if raw.get("id") is not None else raw.get("event_id")
            if raw_id is None:
                continue
            ev_id = int(raw_id)
            incoming_ids.add(ev_id)
            c_hash = compute_event_hash(raw)
            if existing_hashes.get(ev_id) == c_hash:
                skipped += 1
                continue
            doc_text = build_event_document(raw)
            fts_text = tokenize_for_fts(doc_text)
            to_upsert.append((raw, ev_id, doc_text, fts_text, c_hash))

        vectors: list[list[float]] = []
        if to_upsert:
            texts = [item[2] for item in to_upsert]
            vectors = await self.embedding_provider.embed_texts(texts)

            actual_dim = len(vectors[0]) if vectors and vectors[0] else self._vec_dim
            if actual_dim != self._vec_dim:
                conn_dim = self._connect()
                try:
                    with conn_dim:
                        conn_dim.execute("DROP TABLE IF EXISTS event_vec")
                        conn_dim.execute("UPDATE event_docs SET content_hash = ''")
                        conn_dim.execute(
                            f"""
                            CREATE VIRTUAL TABLE IF NOT EXISTS event_vec USING vec0(
                                event_id INTEGER PRIMARY KEY,
                                embedding float[{actual_dim}]
                            )
                            """
                        )
                        conn_dim.execute(
                            "INSERT OR REPLACE INTO index_meta(key, value) VALUES ('embedding_dim', ?)",
                            (str(actual_dim),),
                        )
                        self._vec_dim = actual_dim
                finally:
                    self._close_if_needed(conn_dim)

                if skipped > 0:
                    # Re-embed all incoming events so none remain missing from rebuilt vec0 table
                    to_upsert = []
                    skipped = 0
                    for raw in prepared_events:
                        raw_id = raw.get("id") if raw.get("id") is not None else raw.get("event_id")
                        if raw_id is None:
                            continue
                        ev_id = int(raw_id)
                        c_hash = compute_event_hash(raw)
                        doc_text = build_event_document(raw)
                        fts_text = tokenize_for_fts(doc_text)
                        to_upsert.append((raw, ev_id, doc_text, fts_text, c_hash))
                    vectors = await self.embedding_provider.embed_texts(
                        [item[2] for item in to_upsert]
                    )

        now = time.time()
        removed = 0
        removed_ids: list[int] = []
        conn = self._connect()
        try:
            with conn:
                if prune_missing:
                    stale_ids = [eid for eid in existing_hashes if eid not in incoming_ids]
                    for eid in stale_ids:
                        conn.execute("DELETE FROM event_docs WHERE event_id = ?", (eid,))
                        conn.execute("DELETE FROM event_fts WHERE event_id = ?", (eid,))
                        conn.execute("DELETE FROM event_vec WHERE event_id = ?", (eid,))
                        removed += 1
                        removed_ids.append(eid)

                for (raw, ev_id, doc_text, fts_text, c_hash), vec in zip(to_upsert, vectors):
                    is_free_raw = raw.get("is_free")
                    is_free_int = (
                        1 if is_free_raw in (True, 1) else (0 if is_free_raw in (False, 0) else None)
                    )
                    price_text = str(raw.get("price_text") or raw.get("price") or "")
                    vibe_raw = raw.get("vibe_tags") or ""
                    vibe_str = (
                        ",".join(str(x) for x in vibe_raw if x)
                        if isinstance(vibe_raw, list)
                        else str(vibe_raw)
                    )
                    city_val = str(raw.get("city") or "").strip()
                    dist_val = str(raw.get("district") or "").strip()

                    conn.execute(
                        """
                        INSERT INTO event_docs (
                            event_id, name, city, district, venue, start_date, end_date,
                            price_text, is_free, category, url, ai_comment, vibe_tags,
                            doc_text, fts_text, content_hash, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(event_id) DO UPDATE SET
                            name = excluded.name,
                            city = excluded.city,
                            district = excluded.district,
                            venue = excluded.venue,
                            start_date = excluded.start_date,
                            end_date = excluded.end_date,
                            price_text = excluded.price_text,
                            is_free = excluded.is_free,
                            category = excluded.category,
                            url = excluded.url,
                            ai_comment = excluded.ai_comment,
                            vibe_tags = excluded.vibe_tags,
                            doc_text = excluded.doc_text,
                            fts_text = excluded.fts_text,
                            content_hash = excluded.content_hash,
                            updated_at = excluded.updated_at
                        """,
                        (
                            ev_id,
                            str(raw.get("name") or ""),
                            city_val,
                            dist_val,
                            str(raw.get("venue") or ""),
                            str(raw.get("start_date") or ""),
                            str(raw.get("end_date") or ""),
                            price_text,
                            is_free_int,
                            str(raw.get("category") or ""),
                            str(raw.get("url") or ""),
                            str(raw.get("ai_comment") or ""),
                            vibe_str,
                            doc_text,
                            fts_text,
                            c_hash,
                            now,
                        ),
                    )
                    conn.execute("DELETE FROM event_fts WHERE event_id = ?", (ev_id,))
                    conn.execute(
                        "INSERT INTO event_fts(event_id, city, district, fts_text) VALUES (?, ?, ?, ?)",
                        (ev_id, city_val, dist_val, fts_text),
                    )
                    conn.execute("DELETE FROM event_vec WHERE event_id = ?", (ev_id,))
                    conn.execute(
                        "INSERT INTO event_vec(event_id, embedding) VALUES (?, ?)",
                        (ev_id, sqlite_vec.serialize_float32(vec)),
                    )
            total = conn.execute("SELECT COUNT(*) FROM event_docs").fetchone()[0]
        finally:
            self._close_if_needed(conn)

        if self.graph_store is not None:
            upserted_raws = [item[0] for item in to_upsert]
            # 图谱规则变化不一定改变文档 hash。首次全量源同步重算旧边，不重嵌入未变文档。
            if refresh_graph:
                self.graph_store.sync_events(prepared_events, removed_event_ids=removed_ids)
                conn = self._connect()
                try:
                    with conn:
                        conn.execute(
                            "INSERT OR REPLACE INTO index_meta(key, value) VALUES ('graph_rules', ?)",
                            (_GRAPH_RULES,),
                        )
                finally:
                    self._close_if_needed(conn)
            elif upserted_raws or removed_ids:
                self.graph_store.sync_events(
                    upserted_raws, removed_event_ids=removed_ids
                )
            elif int(total) > 0 and self.graph_store.stats().get("nodes", 0) == 0:
                self.graph_store.rebuild_from_index()

        return {
            "indexed": len(to_upsert),
            "skipped": skipped,
            "removed": removed,
            "total": int(total),
        }

    async def sync_from_radar_db(
        self,
        radar_db_path: str | Path | None = None,
        *,
        radar_api_base: Optional[str] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> dict[str, int]:
        """Read active events from Weekend Radar's data/radar.sqlite and sync the index.

        With radar_api_base, each event's district comes from the Radar API, which derives it at
        read time (the raw column is usually empty). If the API is unreachable the raw columns are
        used and ensure_fresh() re-syncs later. Raises EmbeddingUnavailableError when the remote
        embedding fails, leaving the index untouched instead of writing foreign-space vectors.
        """
        if radar_db_path is None:
            root = Path(__file__).resolve().parent.parent.parent
            target = root / "data" / "radar.sqlite"
        else:
            target = Path(radar_db_path)

        if not target.is_file():
            return {"indexed": 0, "skipped": 0, "removed": 0, "total": self.count_docs()}

        src_mtime = _radar_db_mtime(target)
        src = sqlite3.connect(str(target), timeout=10.0)
        try:
            src.row_factory = sqlite3.Row
            rows = src.execute(
                """
                SELECT id, name, start_date, end_date, venue, price_text, is_free,
                       category, url, note, city, district, short_title, vibe_tags, ai_comment
                FROM events
                WHERE status = 'active'
                """
            ).fetchall()
            events = [dict(r) for r in rows]
        except Exception:
            logger.warning("读取 Radar 活动库失败，检索索引未更新：%s", target, exc_info=True)
            return {"indexed": 0, "skipped": 0, "removed": 0, "total": self.count_docs()}
        finally:
            src.close()

        derived_ok = True
        if radar_api_base:
            cities = {str(ev.get("city") or "").strip() for ev in events}
            enriched = await _fetch_api_enrichments(
                radar_api_base, cities, http_client=http_client
            )
            if enriched is None:
                derived_ok = False
            else:
                for ev in events:
                    try:
                        info = enriched.get(int(ev.get("id")))
                    except (TypeError, ValueError):
                        info = None
                    if info:
                        api_dist = event_district(str(ev.get("city") or ""), info["district"])
                        if api_dist:
                            ev["district"] = api_dist
                        if info.get("genre"):
                            ev["genre"] = info["genre"]

        stats = await self.sync_events(events, prune_missing=True)
        self._radar_db_path = str(target)
        base = (radar_api_base or "").strip().rstrip("/")
        self._radar_api_base = base or None
        self._radar_http_client = http_client
        self._last_sync_mtime = src_mtime
        self._derived_refresh_pending = not derived_ok
        return stats

    async def ensure_fresh(self, *, min_interval: float = 60.0) -> Optional[dict[str, int]]:
        """Re-sync when the radar DB changed since the last sync, or derived fields are still pending.

        A cheap stat()-based check throttled by min_interval, so tools can call it before searching.
        Returns the sync stats when a sync ran, None when the index was already fresh or has never
        been synced from a radar DB (e.g. in-memory test indexes).
        """
        if self._radar_db_path is None:
            return None
        now_monotonic = time.monotonic()
        if (
            self._last_fresh_check is not None
            and now_monotonic - self._last_fresh_check < min_interval
        ):
            return None
        self._last_fresh_check = now_monotonic

        mtime = _radar_db_mtime(Path(self._radar_db_path))
        if mtime is None:
            return None
        if (
            not self._derived_refresh_pending
            and self._last_sync_mtime is not None
            and mtime <= self._last_sync_mtime
        ):
            return None
        return await self.sync_from_radar_db(
            self._radar_db_path,
            radar_api_base=self._radar_api_base,
            http_client=self._radar_http_client,
        )

    def get_events_by_ids(self, event_ids: list[int]) -> dict[int, RetrievedEvent]:
        """Hydrate RetrievedEvent objects from event_docs for a list of event IDs."""
        clean_ids = [int(eid) for eid in dict.fromkeys(event_ids)]
        if not clean_ids:
            return {}
        with self._mem_lock:
            conn = self._connect()
            try:
                placeholders = ",".join("?" for _ in clean_ids)
                rows = conn.execute(
                    f"""
                    SELECT event_id, name, city, district, venue,
                           start_date, end_date, price_text, is_free,
                           category, url, ai_comment, vibe_tags, doc_text
                    FROM event_docs
                    WHERE event_id IN ({placeholders})
                    """,
                    tuple(clean_ids),
                ).fetchall()
            finally:
                self._close_if_needed(conn)
        out: dict[int, RetrievedEvent] = {}
        for row in rows:
            ev = self._row_to_event(row)
            out[ev.event_id] = ev
        return out

    @staticmethod
    def _row_to_event(row: tuple[Any, ...]) -> RetrievedEvent:
        is_free_raw = row[8]
        is_free_val: Optional[bool] = (
            True if is_free_raw == 1 else (False if is_free_raw == 0 else None)
        )
        price_str = str(row[7] or "").strip()
        if not price_str and is_free_val is True:
            price_str = "免费"
        return RetrievedEvent(
            event_id=int(row[0]),
            name=str(row[1] or ""),
            city=str(row[2] or ""),
            district=str(row[3] or ""),
            venue=str(row[4] or ""),
            date=_format_date_span(str(row[5] or ""), str(row[6] or "")),
            price=price_str,
            is_free=is_free_val,
            category=str(row[9] or ""),
            url=str(row[10] or ""),
            ai_comment=str(row[11] or ""),
            vibe_tags=str(row[12] or ""),
            doc_text=str(row[13] or ""),
        )

    @staticmethod
    def _matches_filters(
        ev: RetrievedEvent,
        *,
        city: str = "",
        district: str = "",
        is_free: Optional[bool] = None,
    ) -> bool:
        clean_city = (city or "").strip()
        if clean_city and ev.city != clean_city:
            return False
        clean_dist = _strip_district_suffix(district or "")
        if clean_dist and clean_dist != _strip_district_suffix(ev.district):
            return False
        if is_free is not None and ev.is_free is not is_free:
            return False
        return True

    async def vector_search(
        self,
        query: str,
        *,
        city: str = "",
        district: str = "",
        is_free: Optional[bool] = None,
        top_k: int = 20,
    ) -> list[RetrievedEvent]:
        total = await asyncio.to_thread(self.count_docs)
        if total == 0:
            return []

        try:
            q_vec = await self.embedding_provider.embed_query(query)
        except EmbeddingUnavailableError:
            # 远端 embedding 故障：宁可只靠 BM25 通道，也不用另一个向量空间的向量去比距离
            logger.warning("向量检索不可用（embedding 服务故障），本次仅由 BM25 通道召回")
            return []
        has_filters = bool((city or "").strip() or (district or "").strip() or is_free is not None)
        k_fetch = min(total, max(top_k * 5, 48) if has_filters else max(1, top_k))

        # The KNN scan is synchronous sqlite work; run it off the event loop so a large
        # index does not stall other SSE streams sharing this process.
        def _knn() -> list[Any]:
            conn = self._connect()
            try:
                return conn.execute(
                    """
                    SELECT d.event_id, d.name, d.city, d.district, d.venue,
                           d.start_date, d.end_date, d.price_text, d.is_free,
                           d.category, d.url, d.ai_comment, d.vibe_tags, d.doc_text,
                           v.distance
                    FROM event_vec v
                    JOIN event_docs d ON d.event_id = v.event_id
                    WHERE v.embedding MATCH ? AND k = ?
                    ORDER BY v.distance ASC
                    """,
                    (sqlite_vec.serialize_float32(q_vec), k_fetch),
                ).fetchall()
            finally:
                self._close_if_needed(conn)

        rows = await asyncio.to_thread(_knn)

        results: list[RetrievedEvent] = []
        for row in rows:
            ev = self._row_to_event(row[:14])
            if not self._matches_filters(
                ev, city=city, district=district, is_free=is_free
            ):
                continue
            dist = float(row[14])
            # Vectors are L2-normalized: cosine_sim = 1 - d^2 / 2
            sim = max(0.0, min(1.0, 1.0 - (dist * dist) / 2.0))
            ev.vec_score = sim
            ev.vec_rank = len(results) + 1
            ev.final_score = sim
            ev.matched_channels = ["vector"]
            results.append(ev)
            if len(results) >= top_k:
                break
        return results

    def bm25_search(
        self,
        query: str,
        *,
        city: str = "",
        district: str = "",
        is_free: Optional[bool] = None,
        top_k: int = 20,
    ) -> list[RetrievedEvent]:
        match_expr = _build_fts_match_query(query)
        if not match_expr:
            return []

        conn = self._connect()
        try:
            total = conn.execute("SELECT COUNT(*) FROM event_docs").fetchone()[0]
            if total == 0:
                return []
            rows = conn.execute(
                """
                SELECT d.event_id, d.name, d.city, d.district, d.venue,
                       d.start_date, d.end_date, d.price_text, d.is_free,
                       d.category, d.url, d.ai_comment, d.vibe_tags, d.doc_text,
                       bm25(event_fts) AS raw_bm25
                FROM event_fts
                JOIN event_docs d ON d.event_id = event_fts.event_id
                WHERE event_fts MATCH ?
                ORDER BY raw_bm25 ASC
                LIMIT ?
                """,
                (match_expr, max(top_k * 5, 50)),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        finally:
            self._close_if_needed(conn)

        results: list[RetrievedEvent] = []
        raw_scores: list[float] = []
        for row in rows:
            ev = self._row_to_event(row[:14])
            if not self._matches_filters(
                ev, city=city, district=district, is_free=is_free
            ):
                continue
            # SQLite FTS5 bm25() returns negative values where more negative = better match
            pos_bm25 = max(0.0, -float(row[14]))
            ev.bm25_score = pos_bm25
            raw_scores.append(pos_bm25)
            ev.matched_channels = ["bm25"]
            results.append(ev)
            if len(results) >= top_k:
                break

        max_raw = max(raw_scores) if raw_scores else 1.0
        denom = max(max_raw, 1e-6)
        for idx, ev in enumerate(results, start=1):
            ev.bm25_rank = idx
            ev.final_score = ev.bm25_score / denom
        return results
