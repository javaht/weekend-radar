from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Optional

from ..runtime.guardrails import READ_ONLY_TOOLS
from ..runtime.loop_controls import hash_tool_call

DEFAULT_TOOL_TTLS: dict[str, float] = {
    "search_events": 30.0,
    "semantic_search_events": 30.0,
    "get_city_overview": 30.0,
    "plan_weekend_combo": 30.0,
    "plan_tot_itinerary": 30.0,
    "get_weekend_weather": 180.0,
}


@dataclass
class _CacheEntry:
    value: str
    expires_at: float
    city: str
    user_id: str


class ReadOnlyToolCache:
    """In-memory short-TTL cache for read-only tool calls using normalized arg hashes.

    Entries are namespaced by ``user_id`` because some cached tools personalize their
    output (``semantic_search_events`` / ``plan_tot_itinerary`` run with
    ``use_personalization=True``). Without the namespace one user's personalized ranking
    would be served to another user for the whole TTL. Keying every tool by user keeps
    that safe without a hand-maintained list of which tools are user-dependent.
    """

    def __init__(
        self,
        ttls: dict[str, float] | None = None,
        max_entries: int = 256,
    ) -> None:
        self._ttls = dict(DEFAULT_TOOL_TTLS)
        if ttls:
            self._ttls.update(ttls)
        self._max_entries = max(16, int(max_entries))
        self._entries: dict[str, _CacheEntry] = {}

    @staticmethod
    def _key(
        tool_name: str,
        tool_args: dict[str, Any] | None,
        tool_defaults: dict[str, dict[str, Any]] | None,
        user_id: str,
        event_feedback: Optional[dict[str, str]],
    ) -> str:
        uid = (user_id or "default").strip() or "default"
        snapshot = hash_tool_call("feedback", event_feedback) if event_feedback else ""
        return f"{uid}|{snapshot}|{hash_tool_call(tool_name, tool_args, tool_defaults=tool_defaults)}"

    def _purge_expired(self, now: float) -> None:
        expired = [k for k, v in self._entries.items() if v.expires_at <= now]
        for k in expired:
            del self._entries[k]

    def get(
        self,
        tool_name: str,
        tool_args: dict[str, Any] | None,
        tool_defaults: dict[str, dict[str, Any]] | None = None,
        user_id: str = "default",
        event_feedback: Optional[dict[str, str]] = None,
    ) -> Optional[str]:
        if tool_name not in READ_ONLY_TOOLS:
            return None
        key = self._key(tool_name, tool_args, tool_defaults, user_id, event_feedback)
        entry = self._entries.get(key)
        if entry is None:
            return None
        if entry.expires_at <= time.monotonic():
            del self._entries[key]
            return None
        return entry.value

    def set(
        self,
        tool_name: str,
        tool_args: dict[str, Any] | None,
        value: str,
        tool_defaults: dict[str, dict[str, Any]] | None = None,
        user_id: str = "default",
        event_feedback: Optional[dict[str, str]] = None,
    ) -> bool:
        if tool_name not in READ_ONLY_TOOLS or not value:
            return False
        ttl = float(self._ttls.get(tool_name, 0.0))
        if ttl <= 0:
            return False
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict) and parsed.get("error"):
                return False
        except Exception:
            pass

        now = time.monotonic()
        self._purge_expired(now)

        if len(self._entries) >= self._max_entries:
            oldest_key = min(
                self._entries.keys(), key=lambda k: self._entries[k].expires_at
            )
            self._entries.pop(oldest_key, None)

        city = str((tool_args or {}).get("city") or "").strip()
        key = self._key(tool_name, tool_args, tool_defaults, user_id, event_feedback)
        self._entries[key] = _CacheEntry(
            value=value,
            expires_at=now + ttl,
            city=city,
            user_id=(user_id or "default").strip() or "default",
        )
        return True

    def invalidate_city(self, city: str) -> int:
        target = (city or "").strip()
        if not target:
            removed = len(self._entries)
            self._entries.clear()
            return removed
        keys = [
            k
            for k, v in self._entries.items()
            if not v.city or v.city == target
        ]
        for k in keys:
            del self._entries[k]
        return len(keys)

    def clear(self) -> None:
        self._entries.clear()
