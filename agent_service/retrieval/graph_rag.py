from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from typing import Any, Optional

from ..location import _strip_district_suffix, event_district
from .vector_store import EventIndexStore, RetrievedEvent, event_index_fields, normalize_event_category

_TAG_SPLIT_RE = re.compile(r"[,，、/|;\s]+")

# SQLite caps the number of bound parameters per statement (999 on older builds, 32766
# since 3.32). An `IN (...)` list built from a whole city's event ids can exceed the
# lower limit, so long id lists are executed in chunks.
_MAX_SQL_PARAMS = 500


def _chunked(items: list[Any], size: int = _MAX_SQL_PARAMS) -> list[list[Any]]:
    """Split ``items`` into batches that fit inside SQLite's parameter limit."""
    return [items[i : i + size] for i in range(0, len(items), size)]


def _split_tags(raw_tags: Any) -> list[str]:
    if not raw_tags:
        return []
    if isinstance(raw_tags, list):
        items = [str(x).strip() for x in raw_tags]
    else:
        items = [x.strip() for x in _TAG_SPLIT_RE.split(str(raw_tags))]
    out: list[str] = []
    seen: set[str] = set()
    for t in items:
        if not t or len(t) > 24:
            continue
        low = t.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append(t)
    return out


def _date_span(attrs: dict[str, Any]) -> Optional[tuple[date, date]]:
    start = str(attrs.get("start_date") or "").strip()
    end = str(attrs.get("end_date") or "").strip() or start
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        return None
    return (first, last) if first <= last else None


_UNAVAILABLE_VENUE = re.compile(
    r"报名后|报名确认|待核实|待定|待公布|见详情|见链接|未指定|未标明|线上|未知|具体地点|全城|多地|online|tbd|unknown",
    re.I,
)


def _parse_event_id_from_node(node_id: str) -> Optional[int]:
    if not node_id.startswith("event:"):
        return None
    raw = node_id[6:]
    if raw.isdigit():
        return int(raw)
    return None


class EventGraphStore:
    """Lightweight SQLite knowledge graph for local multi-hop expansion and city summaries."""

    def __init__(
        self,
        index_store: Optional[EventIndexStore] = None,
        db_path: str | Path | None = None,
        *,
        max_nearby_per_event: int = 6,
    ) -> None:
        self.index_store = index_store
        self.max_nearby_per_event = max(1, int(max_nearby_per_event))
        self._own_mem_conn: Optional[sqlite3.Connection] = None
        self._own_lock = threading.RLock()
        self._db_path = ""

        if index_store is not None:
            self._db_path = getattr(index_store, "_db_path", "")
            index_store.graph_store = self
        else:
            if db_path is None:
                root = Path(__file__).resolve().parent.parent.parent
                target = root / "data" / "event_index.sqlite"
                target.parent.mkdir(parents=True, exist_ok=True)
                self._db_path = str(target)
            else:
                self._db_path = str(db_path)
                if self._db_path != ":memory:":
                    Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
            if self._db_path == ":memory:":
                self._own_mem_conn = sqlite3.connect(
                    ":memory:", timeout=10.0, check_same_thread=False
                )

        self._init_schema()

    def _get_lock(self) -> threading.RLock:
        if self.index_store is not None and hasattr(self.index_store, "_mem_lock"):
            return self.index_store._mem_lock
        return self._own_lock

    def _connect(self) -> sqlite3.Connection:
        if self.index_store is not None:
            return self.index_store._connect()
        if self._own_mem_conn is not None:
            return self._own_mem_conn
        return sqlite3.connect(self._db_path, timeout=10.0, check_same_thread=False)

    def _close_if_needed(self, conn: sqlite3.Connection) -> None:
        if self.index_store is not None:
            self.index_store._close_if_needed(conn)
        elif self._own_mem_conn is None:
            conn.close()

    def close(self) -> None:
        if self._own_mem_conn is not None:
            try:
                self._own_mem_conn.close()
            except Exception:
                pass
            self._own_mem_conn = None

    def _init_schema(self) -> None:
        with self._get_lock():
            conn = self._connect()
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS graph_nodes (
                        node_id TEXT PRIMARY KEY,
                        node_type TEXT NOT NULL,
                        label TEXT NOT NULL,
                        city TEXT DEFAULT '',
                        attrs_json TEXT DEFAULT '{}',
                        updated_at REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_graph_nodes_type_city ON graph_nodes(node_type, city)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_graph_nodes_label ON graph_nodes(label)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS graph_edges (
                        src_id TEXT NOT NULL,
                        dst_id TEXT NOT NULL,
                        rel_type TEXT NOT NULL,
                        weight REAL DEFAULT 1.0,
                        attrs_json TEXT DEFAULT '{}',
                        PRIMARY KEY (src_id, dst_id, rel_type)
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_graph_edges_dst_rel ON graph_edges(dst_id, rel_type)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_graph_edges_rel ON graph_edges(rel_type)"
                )
                conn.commit()
            finally:
                self._close_if_needed(conn)

    def _refresh_nearby_buckets(
        self,
        conn: sqlite3.Connection,
        buckets: set[tuple[str, str]],
    ) -> None:
        for city, district in buckets:
            if not city or not district:
                continue
            rows = conn.execute(
                """
                SELECT node_id, attrs_json
                FROM graph_nodes
                WHERE node_type = 'Event' AND city = ?
                """,
                (city,),
            ).fetchall()

            bucket_events: list[tuple[str, str, date, date]] = []
            for nid, attrs_raw in rows:
                try:
                    attrs = json.loads(attrs_raw or "{}")
                except Exception:
                    attrs = {}
                if str(attrs.get("district") or "").strip() != district:
                    continue
                span = _date_span(attrs)
                if span:
                    bucket_events.append((str(nid), str(attrs.get("venue") or "").strip(), *span))

            bucket_ids = [b[0] for b in bucket_events]
            for chunk in _chunked(bucket_ids):
                placeholders = ",".join("?" for _ in chunk)
                conn.execute(
                    f"DELETE FROM graph_edges WHERE rel_type = 'NEARBY' AND src_id IN ({placeholders})",
                    tuple(chunk),
                )
                conn.execute(
                    f"DELETE FROM graph_edges WHERE rel_type = 'NEARBY' AND dst_id IN ({placeholders})",
                    tuple(chunk),
                )

            if len(bucket_events) < 2:
                continue

            edge_rows: list[tuple[str, str, float, str]] = []
            for idx, (nid_a, venue_a, sd_a, ed_a) in enumerate(bucket_events):
                candidates: list[tuple[float, str, bool]] = []
                for jdx, (nid_b, venue_b, sd_b, ed_b) in enumerate(bucket_events):
                    if idx == jdx:
                        continue
                    same_venue = bool(venue_a and venue_b and venue_a == venue_b)
                    # 同场馆另有 AT_VENUE；仅同城、同区且日期确定重叠时建立候选边。
                    if sd_a > ed_b or sd_b > ed_a:
                        continue
                    w = 1.0 if same_venue else 0.85
                    candidates.append((w, nid_b, same_venue))
                candidates.sort(key=lambda x: (-x[0], x[1]))
                for w, nid_b, same_venue in candidates[: self.max_nearby_per_event]:
                    meta = json.dumps(
                        {"same_venue": same_venue, "district": district},
                        ensure_ascii=False,
                    )
                    edge_rows.append((nid_a, nid_b, w, meta))
                    edge_rows.append((nid_b, nid_a, w, meta))

            # One executemany per bucket instead of two executes per edge.
            if edge_rows:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO graph_edges(src_id, dst_id, rel_type, weight, attrs_json)
                    VALUES (?, ?, 'NEARBY', ?, ?)
                    """,
                    edge_rows,
                )

    @staticmethod
    def _prune_orphan_entities(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            DELETE FROM graph_nodes
            WHERE node_type IN ('Venue', 'District', 'Category', 'Tag')
              AND node_id NOT IN (SELECT dst_id FROM graph_edges WHERE src_id LIKE 'event:%')
            """
        )
        conn.execute(
            """
            DELETE FROM graph_edges
            WHERE src_id NOT IN (SELECT node_id FROM graph_nodes)
               OR dst_id NOT IN (SELECT node_id FROM graph_nodes)
            """
        )

    def sync_events(
        self,
        events: list[dict[str, Any]],
        *,
        removed_event_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        """Incrementally upsert/delete Event, Venue, District, Category, Tag nodes and edges."""
        now = time.time()
        removed_ids = [int(eid) for eid in (removed_event_ids or [])]
        affected_buckets: set[tuple[str, str]] = set()

        with self._get_lock():
            conn = self._connect()
            try:
                with conn:
                    # Collect old buckets before removing stale/updated events
                    target_event_ids = set(removed_ids)
                    for raw in events:
                        raw_id = (
                            raw.get("id")
                            if raw.get("id") is not None
                            else raw.get("event_id")
                        )
                        if raw_id is not None:
                            target_event_ids.add(int(raw_id))

                    if target_event_ids:
                        ev_node_ids = [f"event:{eid}" for eid in target_event_ids]
                        for chunk in _chunked(ev_node_ids):
                            placeholders = ",".join("?" for _ in chunk)
                            prev_rows = conn.execute(
                                f"SELECT city, attrs_json FROM graph_nodes WHERE node_id IN ({placeholders})",
                                tuple(chunk),
                            ).fetchall()
                            for prev_city, prev_attrs_raw in prev_rows:
                                try:
                                    prev_attrs = json.loads(prev_attrs_raw or "{}")
                                except Exception:
                                    prev_attrs = {}
                                pd = str(prev_attrs.get("district") or "").strip()
                                pc = str(prev_city or "").strip()
                                if pc and pd:
                                    affected_buckets.add((pc, pd))

                            conn.execute(
                                f"DELETE FROM graph_edges WHERE src_id IN ({placeholders}) OR dst_id IN ({placeholders})",
                                tuple(chunk) + tuple(chunk),
                            )
                            conn.execute(
                                f"DELETE FROM graph_nodes WHERE node_id IN ({placeholders})",
                                tuple(chunk),
                            )

                    for raw in events:
                        raw_id = (
                            raw.get("id")
                            if raw.get("id") is not None
                            else raw.get("event_id")
                        )
                        if raw_id is None:
                            continue
                        ev_id = int(raw_id)
                        ev_nid = f"event:{ev_id}"
                        name = str(raw.get("name") or "").strip()
                        city = str(raw.get("city") or "").strip()
                        venue, district, category = event_index_fields(raw)
                        if (
                            not city or _UNAVAILABLE_VENUE.search(venue)
                            or venue in {city, city + "市", district, city + district,
                                         city + "市" + district, _strip_district_suffix(district), "-", "—", "N/A"}
                        ):
                            venue = ""
                        start_date = str(raw.get("start_date") or "").strip()
                        end_date = str(raw.get("end_date") or "").strip()
                        is_free_raw = raw.get("is_free")
                        is_free_val = (
                            True
                            if is_free_raw in (True, 1)
                            else (False if is_free_raw in (False, 0) else None)
                        )
                        tags = _split_tags(raw.get("vibe_tags"))

                        ev_attrs = json.dumps(
                            {
                                "event_id": ev_id,
                                "district": district,
                                "venue": venue,
                                "category": category,
                                "start_date": start_date,
                                "end_date": end_date,
                                "is_free": is_free_val,
                                "tags": tags,
                            },
                            ensure_ascii=False,
                        )
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO graph_nodes(node_id, node_type, label, city, attrs_json, updated_at)
                            VALUES (?, 'Event', ?, ?, ?, ?)
                            """,
                            (ev_nid, name, city, ev_attrs, now),
                        )

                        dist_nid = ""
                        if district:
                            dist_nid = f"district:{city}:{district}"
                            conn.execute(
                                """
                                INSERT OR REPLACE INTO graph_nodes(node_id, node_type, label, city, attrs_json, updated_at)
                                VALUES (?, 'District', ?, ?, '{}', ?)
                                """,
                                (dist_nid, district, city, now),
                            )
                            conn.execute(
                                """
                                INSERT OR REPLACE INTO graph_edges(src_id, dst_id, rel_type, weight, attrs_json)
                                VALUES (?, ?, 'IN_DISTRICT', 1.0, '{}')
                                """,
                                (ev_nid, dist_nid),
                            )
                            if city:
                                affected_buckets.add((city, district))

                        if venue:
                            venue_nid = f"venue:{city}:{district}:{venue}"
                            conn.execute(
                                """
                                INSERT OR REPLACE INTO graph_nodes(node_id, node_type, label, city, attrs_json, updated_at)
                                VALUES (?, 'Venue', ?, ?, '{}', ?)
                                """,
                                (venue_nid, venue, city, now),
                            )
                            conn.execute(
                                """
                                INSERT OR REPLACE INTO graph_edges(src_id, dst_id, rel_type, weight, attrs_json)
                                VALUES (?, ?, 'AT_VENUE', 1.0, '{}')
                                """,
                                (ev_nid, venue_nid),
                            )
                            if dist_nid:
                                conn.execute(
                                    """
                                    INSERT OR REPLACE INTO graph_edges(src_id, dst_id, rel_type, weight, attrs_json)
                                    VALUES (?, ?, 'IN_DISTRICT', 0.8, '{}')
                                    """,
                                    (venue_nid, dist_nid),
                                )

                        if category:
                            cat_nid = f"category:{category}"
                            conn.execute(
                                """
                                INSERT OR REPLACE INTO graph_nodes(node_id, node_type, label, city, attrs_json, updated_at)
                                VALUES (?, 'Category', ?, '', '{}', ?)
                                """,
                                (cat_nid, category, now),
                            )
                            conn.execute(
                                """
                                INSERT OR REPLACE INTO graph_edges(src_id, dst_id, rel_type, weight, attrs_json)
                                VALUES (?, ?, 'HAS_CATEGORY', 1.0, '{}')
                                """,
                                (ev_nid, cat_nid),
                            )

                        for tag in tags:
                            tag_nid = f"tag:{tag}"
                            conn.execute(
                                """
                                INSERT OR REPLACE INTO graph_nodes(node_id, node_type, label, city, attrs_json, updated_at)
                                VALUES (?, 'Tag', ?, '', '{}', ?)
                                """,
                                (tag_nid, tag, now),
                            )
                            conn.execute(
                                """
                                INSERT OR REPLACE INTO graph_edges(src_id, dst_id, rel_type, weight, attrs_json)
                                VALUES (?, ?, 'HAS_TAG', 0.9, '{}')
                                """,
                                (ev_nid, tag_nid),
                            )

                    if affected_buckets:
                        self._refresh_nearby_buckets(conn, affected_buckets)
                    if target_event_ids:
                        self._prune_orphan_entities(conn)
            finally:
                self._close_if_needed(conn)

        return self.stats()

    def rebuild_from_index(self) -> dict[str, Any]:
        """Rebuild graph_nodes and graph_edges from event_docs in the attached EventIndexStore."""
        if self.index_store is None:
            return self.stats()

        with self._get_lock():
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT event_id, name, city, district, venue, start_date, end_date,
                           is_free, category, vibe_tags
                    FROM event_docs
                    """
                ).fetchall()
                with conn:
                    conn.execute("DELETE FROM graph_edges")
                    conn.execute("DELETE FROM graph_nodes")
            finally:
                self._close_if_needed(conn)

        events = [
            {
                "id": int(r[0]),
                "name": str(r[1] or ""),
                "city": str(r[2] or ""),
                "district": str(r[3] or ""),
                "venue": str(r[4] or ""),
                "start_date": str(r[5] or ""),
                "end_date": str(r[6] or ""),
                "is_free": r[7],
                "category": str(r[8] or ""),
                "vibe_tags": str(r[9] or ""),
            }
            for r in rows
        ]
        return self.sync_events(events)

    def stats(self) -> dict[str, Any]:
        with self._get_lock():
            conn = self._connect()
            try:
                total_nodes = int(
                    conn.execute("SELECT COUNT(*) FROM graph_nodes").fetchone()[0] or 0
                )
                total_edges = int(
                    conn.execute("SELECT COUNT(*) FROM graph_edges").fetchone()[0] or 0
                )
                by_node_type = {
                    str(r[0]): int(r[1])
                    for r in conn.execute(
                        "SELECT node_type, COUNT(*) FROM graph_nodes GROUP BY node_type"
                    ).fetchall()
                }
                by_rel_type = {
                    str(r[0]): int(r[1])
                    for r in conn.execute(
                        "SELECT rel_type, COUNT(*) FROM graph_edges GROUP BY rel_type"
                    ).fetchall()
                }
                return {
                    "nodes": total_nodes,
                    "edges": total_edges,
                    "by_node_type": by_node_type,
                    "by_rel_type": by_rel_type,
                }
            finally:
                self._close_if_needed(conn)

    def expand_candidates(
        self,
        seed_events: list[RetrievedEvent],
        *,
        city: str = "",
        district: str = "",
        is_free: Optional[bool] = None,
        query: str = "",
        hints: Optional[dict[str, Any]] = None,
        top_k: int = 12,
    ) -> list[RetrievedEvent]:
        """Local 1-2 hop graph expansion + query-entity seeded lookup."""
        if self.index_store is None:
            return []

        clean_city = (city or "").strip()
        clean_q = (query or "").strip()
        low_q = clean_q.lower()
        scores: dict[int, float] = defaultdict(float)
        reasons_map: dict[int, list[str]] = defaultdict(list)

        def _add_reason(eid: int, text: str) -> None:
            if text and text not in reasons_map[eid] and len(reasons_map[eid]) < 3:
                reasons_map[eid].append(text)

        with self._get_lock():
            conn = self._connect()
            try:
                # Path A: Local 1-2 hop expansion from top 4 seed events
                for seed_idx, seed in enumerate(seed_events[:4]):
                    seed_nid = f"event:{seed.event_id}"
                    seed_scale = 1.0 / (1.0 + 0.25 * seed_idx)
                    seed_dist = event_district(seed.city, seed.district)

                    # 1-hop NEARBY (same district + overlapping dates, not routing evidence)
                    nearby_rows = conn.execute(
                        """
                        SELECT dst_id, weight FROM graph_edges
                        WHERE src_id = ? AND rel_type = 'NEARBY'
                        """,
                        (seed_nid,),
                    ).fetchall()
                    for dst_id, w in nearby_rows:
                        nb_eid = _parse_event_id_from_node(str(dst_id))
                        if nb_eid is None or nb_eid == seed.event_id:
                            continue
                        scores[nb_eid] += 0.85 * float(w or 1.0) * seed_scale
                        _add_reason(nb_eid, "图谱关联: 同区且日期重叠")

                    # 2-hop via shared Venue
                    venue_rows = conn.execute(
                        """
                        SELECT e2.src_id, n.label
                        FROM graph_edges e1
                        JOIN graph_edges e2 ON e1.dst_id = e2.dst_id AND e2.rel_type = 'AT_VENUE'
                        JOIN graph_nodes n ON n.node_id = e1.dst_id
                        WHERE e1.src_id = ? AND e1.rel_type = 'AT_VENUE'
                          AND e2.src_id != ?
                        """,
                        (seed_nid, seed_nid),
                    ).fetchall()
                    for nb_nid, v_label in venue_rows:
                        nb_eid = _parse_event_id_from_node(str(nb_nid))
                        if nb_eid is None:
                            continue
                        scores[nb_eid] += 0.95 * seed_scale
                        _add_reason(nb_eid, f"图谱关联: 同场馆({v_label})")

                    # 2-hop via shared Tags (capped per seed->neighbor pair)
                    tag_rows = conn.execute(
                        """
                        SELECT e2.src_id, n.label
                        FROM graph_edges e1
                        JOIN graph_edges e2 ON e1.dst_id = e2.dst_id AND e2.rel_type = 'HAS_TAG'
                        JOIN graph_nodes n ON n.node_id = e1.dst_id
                        WHERE e1.src_id = ? AND e1.rel_type = 'HAS_TAG'
                          AND e2.src_id != ?
                        """,
                        (seed_nid, seed_nid),
                    ).fetchall()
                    shared_tags_by_ev: dict[int, list[str]] = defaultdict(list)
                    for nb_nid, t_label in tag_rows:
                        nb_eid = _parse_event_id_from_node(str(nb_nid))
                        if nb_eid is None:
                            continue
                        lbl = str(t_label or "")
                        if lbl and lbl not in shared_tags_by_ev[nb_eid]:
                            shared_tags_by_ev[nb_eid].append(lbl)
                    for nb_eid, t_list in shared_tags_by_ev.items():
                        capped = min(len(t_list), 2)
                        scores[nb_eid] += 0.55 * capped * seed_scale
                        _add_reason(nb_eid, f"图谱关联: 共享标签({'/'.join(t_list[:3])})")

                    # 2-hop via shared Category within same District
                    if seed_dist:
                        cat_rows = conn.execute(
                            """
                            SELECT e2.src_id, n_cat.label, n_ev.attrs_json
                            FROM graph_edges e1
                            JOIN graph_edges e2 ON e1.dst_id = e2.dst_id AND e2.rel_type = 'HAS_CATEGORY'
                            JOIN graph_nodes n_cat ON n_cat.node_id = e1.dst_id
                            JOIN graph_nodes n_ev ON n_ev.node_id = e2.src_id
                            WHERE e1.src_id = ? AND e1.rel_type = 'HAS_CATEGORY'
                              AND e2.src_id != ? AND n_ev.city = ?
                            """,
                            (seed_nid, seed_nid, seed.city),
                        ).fetchall()
                        for nb_nid, c_label, attrs_raw in cat_rows:
                            nb_eid = _parse_event_id_from_node(str(nb_nid))
                            if nb_eid is None:
                                continue
                            try:
                                nb_attrs = json.loads(attrs_raw or "{}")
                            except Exception:
                                nb_attrs = {}
                            if str(nb_attrs.get("district") or "").strip() != seed_dist:
                                continue
                            scores[nb_eid] += 0.50 * seed_scale
                            _add_reason(nb_eid, f"图谱关联: 同区同品类({c_label})")

                # Path B: Entity-seeded lookup from query + hints
                if low_q or hints:
                    if clean_city:
                        entity_rows = conn.execute(
                            """
                            SELECT node_id, node_type, label
                            FROM graph_nodes
                            WHERE node_type IN ('Category', 'Tag')
                               OR (node_type IN ('District', 'Venue') AND city = ?)
                            """,
                            (clean_city,),
                        ).fetchall()
                    else:
                        entity_rows = conn.execute(
                            """
                            SELECT node_id, node_type, label
                            FROM graph_nodes
                            WHERE node_type IN ('District', 'Venue', 'Category', 'Tag')
                            """
                        ).fetchall()

                    hint_dist = str((hints or {}).get("district") or "").strip()
                    matched_entities: list[tuple[str, str, str, float]] = []
                    for ent_nid, ent_type, ent_label in entity_rows:
                        lbl = str(ent_label or "").strip()
                        if not lbl or len(lbl) < 2:
                            continue
                        low_lbl = lbl.lower()
                        is_match = False
                        if ent_type == "District":
                            short = _strip_district_suffix(lbl)
                            is_match = (
                                (bool(hint_dist) and _strip_district_suffix(hint_dist) == short)
                                or (low_lbl in low_q)
                                or (len(short) >= 2 and short.lower() in low_q)
                            )
                            w = 0.45
                        elif ent_type == "Venue":
                            is_match = low_lbl in low_q
                            w = 0.90
                        elif ent_type == "Tag":
                            is_match = low_lbl in low_q
                            w = 0.70
                        else:  # Category
                            is_match = low_lbl in low_q
                            w = 0.60
                        if is_match:
                            matched_entities.append((str(ent_nid), str(ent_type), lbl, w))

                    ent_labels_by_ev: dict[int, list[str]] = defaultdict(list)
                    rel_of_type = {
                        "Venue": "AT_VENUE",
                        "District": "IN_DISTRICT",
                        "Category": "HAS_CATEGORY",
                        "Tag": "HAS_TAG",
                    }
                    # Batch the incoming-edge lookup by rel_type instead of one query per
                    # matched entity (that was N+1 against a graph of this size).
                    by_rel: dict[str, list[tuple[str, str, float]]] = defaultdict(list)
                    for ent_nid, ent_type, lbl, w in matched_entities:
                        by_rel[rel_of_type[ent_type]].append((ent_nid, lbl, w))

                    for rel, ent_specs in by_rel.items():
                        nid_to_spec = {nid: (lbl, w) for nid, lbl, w in ent_specs}
                        for chunk in _chunked(list(nid_to_spec.keys())):
                            placeholders = ",".join("?" for _ in chunk)
                            inc_rows = conn.execute(
                                f"""
                                SELECT src_id, dst_id FROM graph_edges
                                WHERE rel_type = ? AND dst_id IN ({placeholders})
                                """,
                                (rel, *chunk),
                            ).fetchall()
                            for src_nid, dst_nid in inc_rows:
                                lbl, w = nid_to_spec[str(dst_nid)]
                                eid = _parse_event_id_from_node(str(src_nid))
                                if eid is None:
                                    continue
                                scores[eid] += w
                                if lbl not in ent_labels_by_ev[eid]:
                                    ent_labels_by_ev[eid].append(lbl)
                    for eid, labels in ent_labels_by_ev.items():
                        _add_reason(eid, f"图谱实体命中: {'/'.join(labels[:3])}")
            finally:
                self._close_if_needed(conn)

        if not scores:
            return []

        hydrated = self.index_store.get_events_by_ids(list(scores.keys()))
        max_score = max(scores.values()) or 1.0
        candidates: list[RetrievedEvent] = []
        for eid, raw_score in scores.items():
            ev = hydrated.get(eid)
            if ev is None:
                continue
            if not self.index_store._matches_filters(
                ev, city=clean_city, district=district, is_free=is_free
            ):
                continue
            norm = min(1.0, raw_score / max_score)
            ev.final_score = norm
            ev.matched_channels = ["graph"]
            ev.rerank_reasons = list(reasons_map.get(eid, []))
            candidates.append(ev)

        candidates.sort(key=lambda e: (e.final_score, e.name), reverse=True)
        return candidates[: max(1, int(top_k))]

    def get_community_summary(
        self,
        city: str = "北京",
        *,
        district: str = "",
        max_communities: int = 8,
    ) -> dict[str, Any]:
        """Aggregate District + Category communities with popular tags and nearby links."""
        clean_city = (city or "北京").strip() or "北京"
        clean_dist = (district or "").strip()

        with self._get_lock():
            conn = self._connect()
            try:
                ev_rows = conn.execute(
                    """
                    SELECT node_id, label, attrs_json
                    FROM graph_nodes
                    WHERE node_type = 'Event' AND city = ?
                    """,
                    (clean_city,),
                ).fetchall()

                events_by_nid: dict[str, dict[str, Any]] = {}
                unknown_count = 0
                for nid, label, attrs_raw in ev_rows:
                    try:
                        attrs = json.loads(attrs_raw or "{}")
                    except Exception:
                        attrs = {}
                    ev_dist = event_district(clean_city, str(attrs.get("district") or ""))
                    if clean_dist and _strip_district_suffix(clean_dist) != _strip_district_suffix(ev_dist):
                        continue
                    if not ev_dist:
                        unknown_count += 1
                        continue
                    events_by_nid[str(nid)] = {
                        "name": str(label or ""),
                        "district": ev_dist,
                        "category": normalize_event_category(str(attrs.get("category") or "")),
                        "is_free": attrs.get("is_free"),
                        "tags": list(attrs.get("tags") or []),
                    }

                nearby_pairs = 0
                nearby_by_nid: Counter[str] = Counter()
                if events_by_nid:
                    nids = list(events_by_nid.keys())
                    nb_rows: list[Any] = []
                    # 只按起点分批，终点可能在另一批中。
                    for chunk in _chunked(nids):
                        placeholders = ",".join("?" for _ in chunk)
                        nb_rows.extend(
                            conn.execute(
                                f"""
                                SELECT src_id, dst_id FROM graph_edges
                                WHERE rel_type = 'NEARBY'
                                  AND src_id IN ({placeholders})
                                """,
                                tuple(chunk),
                            ).fetchall()
                        )
                    seen_pairs: set[tuple[str, str]] = set()
                    for s, d in nb_rows:
                        if d not in events_by_nid:
                            continue
                        pair = (min(str(s), str(d)), max(str(s), str(d)))
                        if pair not in seen_pairs:
                            seen_pairs.add(pair)
                            nearby_by_nid[str(s)] += 1
                            nearby_by_nid[str(d)] += 1
                    nearby_pairs = len(seen_pairs)
            finally:
                self._close_if_needed(conn)

        groups: dict[tuple[str, str], dict[str, Any]] = {}
        for nid, info in events_by_nid.items():
            key = (info["district"], info["category"])
            grp = groups.setdefault(
                key,
                {
                    "district": info["district"],
                    "category": info["category"],
                    "event_count": 0,
                    "free_count": 0,
                    "tags": Counter(),
                    "sample_events": [],
                    "nearby_links": 0,
                },
            )
            grp["event_count"] += 1
            if info["is_free"] is True:
                grp["free_count"] += 1
            for t in info["tags"]:
                grp["tags"][t] += 1
            if info["name"] and len(grp["sample_events"]) < 3:
                grp["sample_events"].append(info["name"])
            grp["nearby_links"] += nearby_by_nid.get(nid, 0)

        sorted_groups = sorted(
            groups.values(),
            key=lambda g: (-g["event_count"], -g["free_count"], g["district"], g["category"]),
        )[: max(1, int(max_communities))]

        communities: list[dict[str, Any]] = []
        snippet_parts: list[str] = []
        for g in sorted_groups:
            top_tags = [t for t, _ in g["tags"].most_common(4)]
            comm = {
                "district": g["district"],
                "category": g["category"],
                "event_count": g["event_count"],
                "free_count": g["free_count"],
                "top_tags": top_tags,
                "sample_events": g["sample_events"],
                "nearby_links": g["nearby_links"],
            }
            communities.append(comm)
            tag_note = f"（热门标签：{'/'.join(top_tags[:3])}）" if top_tags else ""
            snippet_parts.append(
                f"{g['district']}·{g['category']} {g['event_count']} 场{tag_note}"
            )

        scope = f"{clean_city}{clean_dist}" if clean_dist else clean_city
        total = len(events_by_nid) + unknown_count
        if total:
            summary_text = (
                f"{scope}活动图谱概览（共 {total} 场，{unknown_count} 场城区待确认，"
                f"{nearby_pairs} 组同区且日期重叠，实际距离待核实）"
            )
            if snippet_parts:
                summary_text += "：" + "；".join(snippet_parts[:5])
        else:
            summary_text = f"{scope}暂无已构建的活动图谱数据。"

        return {
            "city": clean_city,
            "district": clean_dist,
            "total_events": total,
            "unknown_district_count": unknown_count,
            "nearby_pairs": nearby_pairs,
            "communities": communities,
            "summary_text": summary_text,
        }
