from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Optional

from .guardrails import redact_secrets

logger = logging.getLogger(__name__)


@dataclass
class TraceSpan:
    span_id: str
    parent_span_id: Optional[str]
    name: str
    kind: str
    start_ms: int
    end_ms: int
    duration_ms: int
    status: str = "ok"
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
            "name": self.name,
            "kind": self.kind,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "duration_ms": self.duration_ms,
            "status": self.status,
            "attributes": self.attributes,
        }


@dataclass
class TraceRecord:
    trace_id: str
    run_id: str
    user_id: str
    city: str
    user_input: str
    status: str
    stop_reason: str
    started_at: float
    duration_ms: int
    token_usage: dict[str, int] = field(default_factory=dict)
    cache_hits: int = 0
    spans: list[TraceSpan] = field(default_factory=list)
    tool_trace: list[dict[str, Any]] = field(default_factory=list)
    final_answer: Optional[dict[str, Any]] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "run_id": self.run_id,
            "user_id": self.user_id,
            "city": self.city,
            "user_input": self.user_input,
            "status": self.status,
            "stop_reason": self.stop_reason,
            "started_at": self.started_at,
            "duration_ms": self.duration_ms,
            "token_usage": self.token_usage,
            "cache_hits": self.cache_hits,
            "spans": [s.to_dict() for s in self.spans],
            "tool_trace": list(self.tool_trace),
            "final_answer": self.final_answer,
        }


def _sanitize_value(val: Any) -> Any:
    if isinstance(val, str):
        cleaned, _ = redact_secrets(val)
        return cleaned[:500]
    if isinstance(val, dict):
        out: dict[str, Any] = {}
        for k, v in val.items():
            sk = str(k)
            if any(s in sk.lower() for s in ("key", "token", "secret", "password", "auth")):
                out[sk] = "[REDACTED]"
            else:
                out[sk] = _sanitize_value(v)
        return out
    if isinstance(val, list):
        return [_sanitize_value(x) for x in val[:20]]
    return val


class TraceStore:
    """SQLite-backed end-to-end trace waterfall store."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            root = Path(__file__).resolve().parents[2]
            target = root / "data" / "agent_traces.sqlite"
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
                CREATE TABLE IF NOT EXISTS agent_traces (
                    trace_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    city TEXT NOT NULL,
                    status TEXT NOT NULL,
                    stop_reason TEXT NOT NULL,
                    duration_ms INTEGER NOT NULL,
                    total_tokens INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_traces_created ON agent_traces(created_at DESC)"
            )
            conn.commit()
        finally:
            self._close_if_needed(conn)

    def save_trace(self, record: TraceRecord) -> None:
        sanitized = record.to_dict()
        sanitized["user_input"] = _sanitize_value(record.user_input)
        for sp in sanitized.get("spans", []):
            sp["attributes"] = _sanitize_value(sp.get("attributes") or {})
        sanitized["tool_trace"] = _sanitize_value(record.tool_trace or [])
        if record.final_answer is not None:
            sanitized["final_answer"] = _sanitize_value(record.final_answer)
        payload_json = json.dumps(sanitized, ensure_ascii=False)
        total_tokens = int(record.token_usage.get("total_tokens") or 0)

        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO agent_traces (
                        trace_id, run_id, user_id, city, status, stop_reason,
                        duration_ms, total_tokens, payload_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(trace_id) DO UPDATE SET
                        status = excluded.status,
                        stop_reason = excluded.stop_reason,
                        duration_ms = excluded.duration_ms,
                        total_tokens = excluded.total_tokens,
                        payload_json = excluded.payload_json
                    """,
                    (
                        record.trace_id,
                        record.run_id,
                        record.user_id,
                        record.city,
                        record.status,
                        record.stop_reason,
                        int(record.duration_ms),
                        total_tokens,
                        payload_json,
                        record.started_at,
                    ),
                )
        finally:
            self._close_if_needed(conn)

    def get_trace(self, trace_id: str) -> Optional[dict[str, Any]]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT payload_json FROM agent_traces WHERE trace_id = ?",
                (trace_id,),
            ).fetchone()
            if not row:
                return None
            return json.loads(row[0])
        finally:
            self._close_if_needed(conn)

    def list_traces(
        self, *, limit: int = 30, user_id: Optional[str] = None
    ) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            if user_id:
                rows = conn.execute(
                    """
                    SELECT trace_id, run_id, user_id, city, status, stop_reason,
                           duration_ms, total_tokens, created_at, payload_json
                    FROM agent_traces
                    WHERE user_id = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (user_id, max(1, int(limit))),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT trace_id, run_id, user_id, city, status, stop_reason,
                           duration_ms, total_tokens, created_at, payload_json
                    FROM agent_traces
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (max(1, int(limit)),),
                ).fetchall()

            items: list[dict[str, Any]] = []
            for r in rows:
                user_input = ""
                span_count = 0
                prompt_tokens = 0
                cached_tokens = 0
                try:
                    p = json.loads(r[9])
                    user_input = str(p.get("user_input") or "")
                    span_count = len(p.get("spans") or [])
                    tu = p.get("token_usage") or {}
                    if isinstance(tu, dict):
                        prompt_tokens = int(tu.get("prompt_tokens") or 0)
                        cached_tokens = int(tu.get("cached_tokens") or 0)
                except Exception:
                    # A single corrupt payload must not hide the whole trace list, but it
                    # should be visible: silently showing zeros makes a broken row look
                    # like a run that never called a model.
                    logger.warning(
                        "Trace %s 的 payload_json 解析失败，列表项字段降级为 0", r[0], exc_info=True
                    )
                items.append(
                    {
                        "trace_id": r[0],
                        "run_id": r[1],
                        "user_id": r[2],
                        "city": r[3],
                        "status": r[4],
                        "stop_reason": r[5],
                        "duration_ms": r[6],
                        "total_tokens": r[7],
                        "prompt_tokens": prompt_tokens,
                        "cached_tokens": cached_tokens,
                        "created_at": r[8],
                        "user_input": user_input,
                        "span_count": span_count,
                    }
                )
            return items
        finally:
            self._close_if_needed(conn)


class RunTracer:
    """In-run span collector with optional OpenTelemetry forwarding."""

    def __init__(
        self,
        *,
        trace_id: str | None = None,
        run_id: str = "",
        user_id: str = "default",
        city: str = "北京",
        user_input: str = "",
    ) -> None:
        self.trace_id = trace_id or uuid.uuid4().hex[:16]
        self.run_id = run_id
        self.user_id = user_id or "default"
        self.city = city or "北京"
        self.user_input = user_input
        self.started_at = time.time()
        self._t0 = time.monotonic()
        self.spans: list[TraceSpan] = []
        self._root_span_id = uuid.uuid4().hex[:12]
        self._otel_tracer = self._maybe_get_otel_tracer()

    @staticmethod
    def _maybe_get_otel_tracer() -> Any:
        if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip():
            return None
        try:
            from opentelemetry import trace

            return trace.get_tracer("weekend-radar.agent")
        except Exception:
            return None

    def _rel_ms(self) -> int:
        return max(0, int((time.monotonic() - self._t0) * 1000))

    @contextmanager
    def span(
        self,
        name: str,
        *,
        kind: str = "node",
        attributes: dict[str, Any] | None = None,
    ) -> Iterator[dict[str, Any]]:
        span_id = uuid.uuid4().hex[:12]
        start_ms = self._rel_ms()
        attrs = dict(attributes or {})
        status = "ok"
        otel_cm = (
            self._otel_tracer.start_as_current_span(name)
            if self._otel_tracer is not None
            else None
        )
        if otel_cm is not None:
            otel_cm.__enter__()
        try:
            yield attrs
        except Exception as exc:
            status = "error"
            attrs["error"] = str(exc)
            raise
        finally:
            if otel_cm is not None:
                try:
                    otel_cm.__exit__(None, None, None)
                except Exception:
                    pass
            end_ms = self._rel_ms()
            self.spans.append(
                TraceSpan(
                    span_id=span_id,
                    parent_span_id=self._root_span_id,
                    name=name,
                    kind=kind,
                    start_ms=start_ms,
                    end_ms=end_ms,
                    duration_ms=max(0, end_ms - start_ms),
                    status=status,
                    attributes=attrs,
                )
            )

    def record_span(
        self,
        name: str,
        *,
        kind: str = "tool",
        duration_ms: int = 0,
        status: str = "ok",
        attributes: dict[str, Any] | None = None,
        parent_span_id: Optional[str] = None,
    ) -> None:
        """Append a completed span.

        Spans are a flat list: every call sites records after the work is done, so there
        is no open parent to attach to, and ``parent_span_id`` defaults to the run root.
        Pass ``parent_span_id`` explicitly when a caller does know the enclosing span
        (e.g. tool spans inside an agent step). Timing still nests correctly because
        ``start_ms`` is derived from ``duration_ms``.
        """
        end_ms = self._rel_ms()
        dur = max(0, int(duration_ms))
        start_ms = max(0, end_ms - dur)
        self.spans.append(
            TraceSpan(
                span_id=uuid.uuid4().hex[:12],
                parent_span_id=parent_span_id or self._root_span_id,
                name=name,
                kind=kind,
                start_ms=start_ms,
                end_ms=end_ms,
                duration_ms=dur,
                status=status,
                attributes=dict(attributes or {}),
            )
        )

    def build_record(
        self,
        *,
        status: str,
        stop_reason: str,
        token_usage: dict[str, int] | None = None,
        cache_hits: int = 0,
        tool_trace: list[dict[str, Any]] | None = None,
        final_answer: Optional[dict[str, Any]] = None,
    ) -> TraceRecord:
        return TraceRecord(
            trace_id=self.trace_id,
            run_id=self.run_id,
            user_id=self.user_id,
            city=self.city,
            user_input=self.user_input,
            status=status,
            stop_reason=stop_reason,
            started_at=self.started_at,
            duration_ms=self._rel_ms(),
            token_usage=dict(token_usage or {}),
            cache_hits=cache_hits,
            spans=list(self.spans),
            tool_trace=list(tool_trace or []),
            final_answer=dict(final_answer) if isinstance(final_answer, dict) else None,
        )
