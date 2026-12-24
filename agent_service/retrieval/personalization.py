from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Optional

from ..memory import GENRE_RULES, MemoryItem, active_memories, extract_memories_from_turn, preference_signals
from .vector_store import RetrievedEvent

_PRICE_NUM_RE = re.compile(r"(\d{2,4})\s*元?")


@dataclass
class UserProfile:
    user_id: str
    preferred_cities: dict[str, float] = field(default_factory=dict)
    preferred_districts: dict[str, float] = field(default_factory=dict)
    preferred_genres: dict[str, float] = field(default_factory=dict)
    disliked_genres: dict[str, float] = field(default_factory=dict)
    prefer_free: float = 0.0
    prefer_indoor: float = 0.0
    max_budget: Optional[int] = None
    interaction_count: int = 0
    updated_at: float = 0.0

    def __post_init__(self) -> None:
        # 旧画像可能对同一品类既喜欢又避开，读取时优先明确的否定。
        for genre in self.disliked_genres:
            self.clear_opposite(genre, liked=False)

    def clear_opposite(self, genre: str, liked: bool) -> None:
        opposite = self.disliked_genres if liked else self.preferred_genres
        opposite.pop(genre, None)
        if not liked and genre == "indoor":
            self.prefer_indoor = 0.0
        if not liked and genre == "free":
            self.prefer_free = 0.0

    @property
    def has_signal(self) -> bool:
        return bool(
            self.preferred_districts
            or self.preferred_genres
            or self.disliked_genres
            or self.prefer_free > 0.1
            or self.prefer_indoor > 0.1
            or self.max_budget is not None
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "preferred_cities": dict(self.preferred_cities),
            "preferred_districts": dict(self.preferred_districts),
            "preferred_genres": dict(self.preferred_genres),
            "disliked_genres": dict(self.disliked_genres),
            "prefer_free": round(float(self.prefer_free), 3),
            "prefer_indoor": round(float(self.prefer_indoor), 3),
            "max_budget": self.max_budget,
            "interaction_count": int(self.interaction_count),
            "updated_at": float(self.updated_at),
            "summary": self.to_context_summary(),
        }

    def to_context_summary(self, max_chars: int = 240) -> str:
        parts: list[str] = []
        if self.preferred_districts:
            top_d = sorted(
                self.preferred_districts.items(), key=lambda kv: kv[1], reverse=True
            )[:2]
            parts.append("常去城区=" + "/".join(k for k, _ in top_d))
        if self.preferred_genres:
            top_g = sorted(
                self.preferred_genres.items(), key=lambda kv: kv[1], reverse=True
            )[:3]
            parts.append("偏好品类=" + "/".join(k for k, _ in top_g))
        if self.disliked_genres:
            bad_g = sorted(
                self.disliked_genres.items(), key=lambda kv: kv[1], reverse=True
            )[:2]
            parts.append("避开=" + "/".join(k for k, _ in bad_g))
        if self.prefer_free >= 0.4:
            parts.append("偏爱免费活动")
        if self.prefer_indoor >= 0.4:
            parts.append("偏好室内场馆")
        if self.max_budget is not None:
            parts.append(f"预算≤{self.max_budget}元")
        if not parts:
            return ""
        text = "；".join(parts)
        return text[: max_chars - 3] + "..." if len(text) > max_chars else text


def infer_event_genres(event: RetrievedEvent) -> set[str]:
    blob = " ".join(
        [
            event.name,
            event.category,
            event.venue,
            event.vibe_tags,
            event.ai_comment,
            event.doc_text,
        ]
    ).lower()
    genres: set[str] = set()
    for tag, kws in GENRE_RULES.items():
        if any(kw in blob for kw in kws):
            genres.add(tag)
    return genres


def _extract_min_price(price_text: str) -> Optional[int]:
    m = _PRICE_NUM_RE.search(price_text or "")
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


def apply_personalization(
    candidates: list[RetrievedEvent],
    profile: Optional[UserProfile],
    *,
    alpha: float = 0.25,
) -> list[RetrievedEvent]:
    """Blend retrieval relevance with explainable user-profile affinity and re-sort."""
    if not candidates or profile is None or not profile.has_signal:
        return candidates

    w_alpha = max(0.0, min(0.5, float(alpha)))
    for ev in candidates:
        affinity = 0.25  # Neutral baseline
        reasons: list[str] = []
        ev_genres = infer_event_genres(ev)
        if ev.is_free is True or "免费" in ev.price:
            ev_genres.add("free")

        # 1. District preference
        for pref_dist, weight in profile.preferred_districts.items():
            clean_d = pref_dist.rstrip("区县市")
            if clean_d and clean_d in ev.district:
                affinity += 0.30 * min(1.0, weight)
                reasons.append(f"常去城区 {ev.district}")
                break

        # 2. Genre affinity & negative dislikes
        pos_hit = 0.0
        for g in ev_genres:
            if g in profile.preferred_genres:
                pos_hit = max(pos_hit, min(1.0, profile.preferred_genres[g]))
                reasons.append(f"符合偏好品类 {g}")
        affinity += 0.25 * pos_hit

        neg_hit = 0.0
        for g in ev_genres:
            if g in profile.disliked_genres:
                neg_hit = max(neg_hit, min(1.0, profile.disliked_genres[g]))
                reasons.append(f"命中避开品类 {g}")
        affinity -= 0.45 * neg_hit

        # 3. Free / Indoor / Budget preferences
        if profile.prefer_free >= 0.35 and "free" in ev_genres:
            affinity += 0.18 * min(1.0, profile.prefer_free)
            reasons.append("偏好免费/免票")
        if profile.prefer_indoor >= 0.35:
            if "indoor" in ev_genres:
                affinity += 0.15 * min(1.0, profile.prefer_indoor)
                reasons.append("符合室内场馆偏好")
            elif "outdoor" in ev_genres:
                affinity -= 0.15
        if profile.max_budget is not None and ev.is_free is False:
            p_num = _extract_min_price(ev.price)
            if p_num is not None:
                if p_num <= profile.max_budget:
                    affinity += 0.10
                    reasons.append(f"票价符合预算({profile.max_budget}元内)")
                else:
                    affinity -= 0.20

        ev.profile_affinity = max(0.0, min(1.0, affinity))
        base_rel = ev.rerank_score if ev.rerank_score > 0 else ev.final_score
        ev.final_score = max(
            0.0, min(1.0, (1.0 - w_alpha) * base_rel + w_alpha * ev.profile_affinity)
        )
        ev.personalization_reasons = reasons[:3]

    candidates.sort(key=lambda c: c.final_score, reverse=True)
    return candidates


def apply_event_feedback(
    candidates: list[RetrievedEvent], feedback: dict[str, str],
) -> tuple[list[RetrievedEvent], int, int]:
    """Apply one local snapshot after profile scoring, without changing shared candidates."""
    visible = []
    wanted = hidden = 0
    for ev in candidates:
        mark = feedback.get(str(ev.event_id))
        if mark == "hidden":
            hidden += 1
            continue
        if mark == "want":
            wanted += 1
            ev = replace(
                ev, final_score=min(1.0, ev.final_score + 0.10),
                personalization_reasons=["已标记想去", *ev.personalization_reasons[:2]],
            )
        visible.append(ev)
    if wanted:
        visible.sort(key=lambda ev: (ev.final_score, feedback.get(str(ev.event_id)) == "want"), reverse=True)
    return visible, wanted, hidden


class UserProfileStore:
    """SQLite-backed personalized user profile store built from memories & interactions."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            root = Path(__file__).resolve().parent.parent.parent
            target = root / "data" / "agent_profiles.sqlite"
            target.parent.mkdir(parents=True, exist_ok=True)
            self._db_path = str(target)
        else:
            self._db_path = str(db_path)
            if self._db_path != ":memory:":
                Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)

        self._mem_conn: Optional[sqlite3.Connection] = None
        if self._db_path == ":memory:":
            self._mem_conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        if self._mem_conn is not None:
            return self._mem_conn
        return sqlite3.connect(self._db_path, timeout=10.0)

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
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_profiles (
                    user_id TEXT PRIMARY KEY,
                    profile_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.commit()
        finally:
            self._close_if_needed(conn)

    def get_profile(self, user_id: str) -> UserProfile:
        uid = (user_id or "default").strip() or "default"
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT profile_json FROM user_profiles WHERE user_id = ?", (uid,)
            ).fetchone()
            if not row:
                return UserProfile(user_id=uid)
            data = json.loads(row[0])
            return UserProfile(
                user_id=uid,
                preferred_cities=dict(data.get("preferred_cities") or {}),
                preferred_districts=dict(data.get("preferred_districts") or {}),
                preferred_genres=dict(data.get("preferred_genres") or {}),
                disliked_genres=dict(data.get("disliked_genres") or {}),
                prefer_free=float(data.get("prefer_free") or 0.0),
                prefer_indoor=float(data.get("prefer_indoor") or 0.0),
                max_budget=data.get("max_budget"),
                interaction_count=int(data.get("interaction_count") or 0),
                updated_at=float(data.get("updated_at") or 0.0),
            )
        except Exception:
            return UserProfile(user_id=uid)
        finally:
            self._close_if_needed(conn)

    def save_profile(self, profile: UserProfile) -> None:
        profile.updated_at = time.time()
        payload = json.dumps(profile.to_dict(), ensure_ascii=False)
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO user_profiles(user_id, profile_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        profile_json = excluded.profile_json,
                        updated_at = excluded.updated_at
                    """,
                    (profile.user_id, payload, profile.updated_at),
                )
        finally:
            self._close_if_needed(conn)

    def delete_profile(self, user_id: str) -> bool:
        uid = (user_id or "default").strip() or "default"
        conn = self._connect()
        try:
            with conn:
                cur = conn.execute(
                    "DELETE FROM user_profiles WHERE user_id = ?", (uid,)
                )
                return cur.rowcount > 0
        finally:
            self._close_if_needed(conn)

    @staticmethod
    def _apply_memories(profile: UserProfile, memories: list[MemoryItem]) -> None:
        # 同一信号重复同步取强度上限，不累计词频；反向声明和预算以后一次为准。
        for mem in sorted(memories, key=lambda m: m.updated_at):
            if mem.kind == "experience":
                continue
            signals = preference_signals(mem.content, stored=True)
            conf = max(0.5, min(1.0, float(mem.confidence or 0.8)))
            if mem.city and mem.kind == "fact":
                cities = profile.preferred_cities
                cities[mem.city] = max(cities.get(mem.city, 0.0), round(0.25 * conf, 3))
            if signals.district:
                districts = profile.preferred_districts
                districts[signals.district] = max(districts.get(signals.district, 0.0), round(0.45 * conf, 3))
            for genre, liked in signals.genres.items():
                profile.clear_opposite(genre, liked)
                if liked and genre == "free":
                    profile.prefer_free = max(profile.prefer_free, round(0.65 * conf, 3))
                    continue
                if liked and genre == "indoor":
                    profile.prefer_indoor = max(profile.prefer_indoor, round(0.65 * conf, 3))
                target = profile.preferred_genres if liked else profile.disliked_genres
                target[genre] = max(target.get(genre, 0.0), round(0.5 * conf, 3))
            if signals.budget is not None:
                profile.max_budget = signals.budget

    def context_for_turn(
        self, user_id: str, query: str, recalled: list[MemoryItem]
    ) -> tuple[str, list[MemoryItem]]:
        """只读视图：当前要求覆盖画像，画像覆盖可能过时的召回结果。"""
        profile = self.get_profile(user_id)
        current = preference_signals(query, current=True)
        for genre, liked in current.genres.items():
            profile.clear_opposite(genre, liked)
        if current.budget is not None and current.budget != profile.max_budget:
            profile.max_budget = None

        known = dict.fromkeys(profile.preferred_genres, True)
        known.update(dict.fromkeys(profile.disliked_genres, False))
        if profile.prefer_free:
            known["free"] = True
        known.update(current.genres)
        budget = current.budget if current.budget is not None else profile.max_budget
        visible = active_memories(recalled, known, budget)
        if not profile.updated_at:
            # 仅有记忆、还没有画像的用户仍可获得本轮摘要，不回写。
            self._apply_memories(profile, visible)
        return profile.to_context_summary(), visible

    def sync_from_memories(
        self, user_id: str, memories: list[MemoryItem]
    ) -> UserProfile:
        profile = self.get_profile(user_id)
        self._apply_memories(profile, memories)
        self.save_profile(profile)
        return profile

    def record_turn_interaction(
        self,
        user_id: str,
        *,
        city: str = "",
        query: str = "",
        district: str = "",
        memories: Optional[list[MemoryItem]] = None,
    ) -> UserProfile:
        # 旧调用方只传 query 时也走相同的显式偏好提取，不按词频、定位或默认城市加权。
        if memories is None:
            memories = extract_memories_from_turn(user_id, query, city, [])
        profile = self.get_profile(user_id)
        profile.interaction_count += 1
        self._apply_memories(profile, memories)
        self.save_profile(profile)
        return profile
