from __future__ import annotations

import os
import re
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Optional, Protocol

import httpx

MemoryKind = Literal["preference", "fact", "experience"]

_GREETING_ONLY_RE = re.compile(
    r"^(你好啊?|嗨|哈喽|hello|hi|在吗|谢谢|多谢|拜拜|再见|你是谁|你能做什么)[！!。.?？~\s]*$",
    re.IGNORECASE,
)

_CITIES = (
    "北京", "上海", "广州", "深圳", "杭州", "成都", "武汉",
    "南京", "西安", "重庆", "苏州", "天津", "长沙",
)
_DISTRICTS = (
    "朝阳", "海淀", "东城", "西城", "丰台", "石景山", "通州", "昌平",
    "浦东", "静安", "徐汇", "黄浦", "长宁", "杨浦",
    "南山", "福田", "罗湖", "宝安", "龙岗",
    "西湖", "滨江", "余杭", "武侯", "锦江", "天河", "越秀",
)
_POSITIVE_GENRE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?:喜欢|偏好|爱看|想看|常去|优先).{0,8}(免费|0元|免票)"), "偏好免费/免票活动"),
    (re.compile(r"(?:喜欢|偏好|爱看|想看|优先).{0,8}(室内|避雨|美术馆|博物馆)"), "偏好室内场馆或美术馆展览"),
    (re.compile(r"(?:喜欢|偏好|爱看|想看|常去).{0,8}(漫展|二次元|同人|动漫|cos)", re.I), "喜欢漫展/二次元活动"),
    (re.compile(r"(?:喜欢|偏好|爱看|想看|常去).{0,8}(市集|文创)"), "喜欢市集/文创活动"),
    (re.compile(r"(?:喜欢|偏好|爱看|想看|常去).{0,8}(展览|艺术展|摄影展|画展)"), "喜欢艺术/主题展览"),
    (re.compile(r"(?:喜欢|偏好|爱看|想看|常去).{0,8}(技术|沙龙|开源|AI|开发者)", re.I), "关注技术沙龙与开源活动"),
    (re.compile(r"(?:喜欢|偏好|爱看|想看|常去).{0,8}(演出|livehouse|音乐会|脱口秀|话剧)", re.I), "关注线下演出活动"),
]
_NEGATIVE_GENRE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?:不喜欢|不想看|别推|不看|排除).{0,6}(话剧|音乐剧)"), "不喜欢话剧/音乐剧"),
    (re.compile(r"(?:不喜欢|不想看|别推|不看|排除).{0,6}(脱口秀|相声)"), "不喜欢脱口秀/相声"),
    (re.compile(r"(?:不喜欢|不想看|别推|不看|排除).{0,6}(户外|室外)"), "不喜欢户外活动"),
    (re.compile(r"(?:不喜欢|不想看|别推|不看|排除).{0,6}(漫展|二次元)"), "不喜欢漫展类活动"),
]
_RESIDENCE_RE = re.compile(
    r"(?:我在|常住|住在|坐标|base在?)\s*(北京|上海|广州|深圳|杭州|成都|武汉|南京|西安|重庆|苏州|天津|长沙)"
)
_BUDGET_RE = re.compile(r"(?:预算|门票|票价).{0,6}?(\d{2,4})\s*(?:元|块)?(?:以内|以下)")


@dataclass
class MemoryItem:
    id: str
    user_id: str
    kind: MemoryKind
    content: str
    city: str = ""
    confidence: float = 0.8
    source: str = "dialogue"
    created_at: float = 0.0
    updated_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "kind": self.kind,
            "content": self.content,
            "city": self.city,
            "confidence": round(float(self.confidence), 3),
            "source": self.source,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class MemoryBackend(Protocol):
    async def recall(
        self, user_id: str, query: str, *, city: str = "", limit: int = 5
    ) -> list[MemoryItem]: ...

    async def retain(self, user_id: str, items: list[MemoryItem]) -> int: ...

    async def list_memories(
        self, user_id: str, *, limit: int = 50
    ) -> list[MemoryItem]: ...

    async def delete_memory(self, user_id: str, memory_id: str) -> bool: ...

    def backend_name(self) -> str: ...


def _norm_memory_key(kind: str, content: str, city: str) -> str:
    clean = re.sub(r"\s+", "", content.strip().lower())
    return f"{kind}:{city.strip()}:{clean}"


class SqliteMemoryBackend:
    """Zero-dependency SQLite long-term memory backend with confidence reinforcement."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            root = Path(__file__).resolve().parent.parent
            target = root / "data" / "agent_memory.sqlite"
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

    def backend_name(self) -> str:
        return "sqlite"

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
                CREATE TABLE IF NOT EXISTS agent_memories (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    content TEXT NOT NULL,
                    norm_key TEXT NOT NULL,
                    city TEXT DEFAULT '',
                    confidence REAL DEFAULT 0.8,
                    source TEXT DEFAULT 'dialogue',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(user_id, norm_key)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_memories_user ON agent_memories(user_id, updated_at DESC)"
            )
            conn.commit()
        finally:
            self._close_if_needed(conn)

    async def retain(self, user_id: str, items: list[MemoryItem]) -> int:
        uid = (user_id or "default").strip() or "default"
        if not items:
            return 0
        now = time.time()
        conn = self._connect()
        saved = 0
        try:
            with conn:
                for it in items:
                    content = (it.content or "").strip()
                    if not content:
                        continue
                    city = (it.city or "").strip()
                    norm_key = _norm_memory_key(it.kind, content, city)
                    mem_id = it.id or uuid.uuid4().hex[:12]
                    c_at = it.created_at or now
                    u_at = it.updated_at or now
                    conn.execute(
                        """
                        INSERT INTO agent_memories (
                            id, user_id, kind, content, norm_key, city,
                            confidence, source, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(user_id, norm_key) DO UPDATE SET
                            confidence = MIN(1.0, agent_memories.confidence + 0.05),
                            updated_at = excluded.updated_at,
                            source = excluded.source
                        """,
                        (
                            mem_id,
                            uid,
                            it.kind,
                            content,
                            norm_key,
                            city,
                            float(it.confidence),
                            it.source,
                            c_at,
                            u_at,
                        ),
                    )
                    saved += 1
        finally:
            self._close_if_needed(conn)
        return saved

    async def recall(
        self, user_id: str, query: str, *, city: str = "", limit: int = 5
    ) -> list[MemoryItem]:
        uid = (user_id or "default").strip() or "default"
        all_items = await self.list_memories(uid, limit=80)
        if not all_items:
            return []

        q_lower = (query or "").strip().lower()
        q_tokens = {
            tok
            for tok in re.findall(r"[\u4e00-\u9fff]{2,}|[a-z0-9]{2,}", q_lower)
        }
        target_city = (city or "").strip()
        now = time.time()

        scored: list[tuple[float, MemoryItem]] = []
        for item in all_items:
            score = float(item.confidence) * 1.5
            if target_city and (not item.city or item.city == target_city):
                score += 1.2 if item.city == target_city else 0.4
            elif target_city and item.city and item.city != target_city:
                score -= 0.6

            c_lower = item.content.lower()
            if q_tokens:
                overlap = sum(1 for t in q_tokens if t in c_lower)
                score += overlap * 0.9
            if item.kind == "preference":
                score += 0.35
            elif item.kind == "experience":
                score += 0.25

            age_days = max(0.0, (now - (item.updated_at or now)) / 86400.0)
            score += max(0.0, 0.4 - age_days * 0.02)
            scored.append((score, item))

        scored.sort(key=lambda pair: (pair[0], pair[1].updated_at), reverse=True)
        return [item for _, item in scored[: max(1, limit)]]

    async def list_memories(
        self, user_id: str, *, limit: int = 50
    ) -> list[MemoryItem]:
        uid = (user_id or "default").strip() or "default"
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT id, user_id, kind, content, city, confidence, source, created_at, updated_at
                FROM agent_memories
                WHERE user_id = ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (uid, max(1, int(limit))),
            ).fetchall()
            return [
                MemoryItem(
                    id=r[0],
                    user_id=r[1],
                    kind=r[2],
                    content=r[3],
                    city=r[4] or "",
                    confidence=float(r[5]),
                    source=r[6] or "dialogue",
                    created_at=float(r[7]),
                    updated_at=float(r[8]),
                )
                for r in rows
            ]
        finally:
            self._close_if_needed(conn)

    async def delete_memory(self, user_id: str, memory_id: str) -> bool:
        uid = (user_id or "default").strip() or "default"
        conn = self._connect()
        try:
            with conn:
                cur = conn.execute(
                    "DELETE FROM agent_memories WHERE user_id = ? AND id = ?",
                    (uid, memory_id),
                )
                return cur.rowcount > 0
        finally:
            self._close_if_needed(conn)


class HindsightMemoryBackend:
    """Adapter for self-hosted/cloud Hindsight (https://github.com/hindsightai/hindsight)."""

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str = "",
        bank_prefix: str = "weekend-radar",
        client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._base_url = base_url.strip().rstrip("/")
        self._api_key = api_key.strip()
        self._bank_prefix = bank_prefix.strip() or "weekend-radar"
        self._client = client

    def backend_name(self) -> str:
        return "hindsight"

    def _bank_id(self, user_id: str) -> str:
        safe_uid = re.sub(r"[^a-zA-Z0-9_-]", "_", (user_id or "default").strip())
        return f"{self._bank_prefix}:{safe_uid}"

    def _headers(self) -> dict[str, str]:
        hdrs = {"Content-Type": "application/json"}
        if self._api_key:
            hdrs["Authorization"] = f"Bearer {self._api_key}"
        return hdrs

    async def _req(
        self, method: str, path: str, *, json_body: Any = None, params: dict[str, Any] | None = None
    ) -> Any:
        url = f"{self._base_url}{path}"
        if self._client is not None:
            resp = await self._client.request(
                method, url, json=json_body, params=params, headers=self._headers()
            )
            resp.raise_for_status()
            return resp.json() if resp.content else {}
        async with httpx.AsyncClient(trust_env=False, timeout=5.0) as local_client:
            resp = await local_client.request(
                method, url, json=json_body, params=params, headers=self._headers()
            )
            resp.raise_for_status()
            return resp.json() if resp.content else {}

    async def recall(
        self, user_id: str, query: str, *, city: str = "", limit: int = 5
    ) -> list[MemoryItem]:
        bank = self._bank_id(user_id)
        q_text = f"{city} {query}".strip() if city else query.strip()
        try:
            data = await self._req(
                "POST",
                f"/v1/default/banks/{bank}/memories/recall",
                json_body={"query": q_text or "用户偏好", "max_tokens": 600},
            )
        except Exception:
            return []

        raw_list = []
        if isinstance(data, dict):
            raw_list = data.get("results") or data.get("memories") or []
        out: list[MemoryItem] = []
        now = time.time()
        for idx, row in enumerate(raw_list[: max(1, limit)]):
            if not isinstance(row, dict):
                continue
            txt = str(row.get("text") or row.get("content") or "").strip()
            if not txt:
                continue
            raw_kind = str(row.get("type") or row.get("kind") or "fact").lower()
            kind: MemoryKind = (
                "experience"
                if "exp" in raw_kind
                else ("preference" if "pref" in raw_kind else "fact")
            )
            out.append(
                MemoryItem(
                    id=str(row.get("id") or f"hs-{idx}"),
                    user_id=user_id,
                    kind=kind,
                    content=txt,
                    city=city,
                    confidence=float(row.get("score") or row.get("confidence") or 0.85),
                    source="hindsight",
                    created_at=now,
                    updated_at=now,
                )
            )
        return out

    async def retain(self, user_id: str, items: list[MemoryItem]) -> int:
        if not items:
            return 0
        bank = self._bank_id(user_id)
        payload = {
            "items": [
                {
                    "content": it.content,
                    "context": f"kind={it.kind}; city={it.city or 'all'}",
                }
                for it in items
                if it.content.strip()
            ]
        }
        try:
            await self._req("POST", f"/v1/default/banks/{bank}/memories", json_body=payload)
            return len(payload["items"])
        except Exception:
            return 0

    async def list_memories(
        self, user_id: str, *, limit: int = 50
    ) -> list[MemoryItem]:
        bank = self._bank_id(user_id)
        try:
            data = await self._req(
                "GET", f"/v1/default/banks/{bank}/memories", params={"limit": limit}
            )
        except Exception:
            return []
        rows = data.get("items") or data.get("memories") or [] if isinstance(data, dict) else []
        now = time.time()
        return [
            MemoryItem(
                id=str(r.get("id") or idx),
                user_id=user_id,
                kind="fact",
                content=str(r.get("text") or r.get("content") or ""),
                source="hindsight",
                created_at=now,
                updated_at=now,
            )
            for idx, r in enumerate(rows)
            if isinstance(r, dict) and (r.get("text") or r.get("content"))
        ]

    async def delete_memory(self, user_id: str, memory_id: str) -> bool:
        bank = self._bank_id(user_id)
        try:
            await self._req("DELETE", f"/v1/default/banks/{bank}/memories/{memory_id}")
            return True
        except Exception:
            return False


def create_memory_backend(db_path: str | Path | None = None) -> MemoryBackend:
    """Create HindsightMemoryBackend when HINDSIGHT_BASE_URL is set, else SqliteMemoryBackend."""
    hs_url = os.environ.get("HINDSIGHT_BASE_URL", "").strip()
    if hs_url:
        return HindsightMemoryBackend(
            hs_url,
            api_key=os.environ.get("HINDSIGHT_API_KEY", "").strip(),
            bank_prefix=os.environ.get("HINDSIGHT_BANK_PREFIX", "weekend-radar").strip(),
        )
    return SqliteMemoryBackend(db_path=db_path)


def extract_memories_from_turn(
    user_id: str,
    user_message: str,
    city: str,
    trace: list[dict[str, Any]],
) -> list[MemoryItem]:
    """Deterministic zero-LLM extractor capturing preferences, facts, and HITL experiences."""
    text = (user_message or "").strip()
    if not text or _GREETING_ONLY_RE.match(text):
        return []

    now = time.time()
    uid = (user_id or "default").strip() or "default"
    target_city = (city or "").strip()
    items: list[MemoryItem] = []

    def _add(kind: MemoryKind, content: str, item_city: str = "", conf: float = 0.85, source: str = "dialogue") -> None:
        items.append(
            MemoryItem(
                id=uuid.uuid4().hex[:12],
                user_id=uid,
                kind=kind,
                content=content,
                city=item_city,
                confidence=conf,
                source=source,
                created_at=now,
                updated_at=now,
            )
        )

    res_match = _RESIDENCE_RE.search(text)
    if res_match:
        home_city = res_match.group(1)
        _add("fact", f"常住或常关注城市：{home_city}", item_city=home_city, conf=0.92)

    for d in _DISTRICTS:
        if d in text and any(w in text for w in ("喜欢", "偏好", "住在", "我在", "常去", "在")):
            _add("preference", f"常去或偏好城区：{d}区", item_city=target_city, conf=0.82)
            break

    for pat, label in _POSITIVE_GENRE_PATTERNS:
        if pat.search(text):
            _add("preference", label, item_city=target_city, conf=0.86)

    for pat, label in _NEGATIVE_GENRE_PATTERNS:
        if pat.search(text):
            _add("preference", label, item_city=target_city, conf=0.88)

    budget_m = _BUDGET_RE.search(text)
    if budget_m:
        _add("preference", f"单场活动预算偏好：{budget_m.group(1)} 元以内", item_city=target_city, conf=0.84)

    for step in trace or []:
        if not isinstance(step, dict):
            continue
        appr = step.get("approval_status")
        t_name = str(step.get("tool_name") or "")
        t_args = step.get("tool_args") if isinstance(step.get("tool_args"), dict) else {}
        if appr == "edited" and t_args.get("dry_run") is True:
            _add(
                "experience",
                f"执行 {t_name} 时用户将参数改为 dry_run=true（优先试跑）",
                item_city=str(t_args.get("city") or target_city),
                conf=0.92,
                source="hitl",
            )
        elif appr == "rejected":
            _add(
                "experience",
                f"用户曾拒绝直接执行 {t_name}，触发写操作前需谨慎确认",
                item_city=str(t_args.get("city") or target_city),
                conf=0.88,
                source="hitl",
            )

    return items


def format_memories_for_context(
    items: list[MemoryItem], max_chars: int = 420
) -> str:
    """Format recalled memories as a compact bullet list for dynamic prompt context."""
    if not items:
        return ""
    kind_labels = {"preference": "偏好", "fact": "事实", "experience": "经验"}
    lines: list[str] = []
    total_len = 0
    for it in items:
        tag = kind_labels.get(it.kind, "记忆")
        city_prefix = f"[{it.city}] " if it.city else ""
        line = f"  · [{tag}] {city_prefix}{it.content}"
        if total_len + len(line) + 1 > max_chars:
            break
        lines.append(line)
        total_len += len(line) + 1
    return "\n".join(lines)
