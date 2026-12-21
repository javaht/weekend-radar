from __future__ import annotations

import functools
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Literal, Optional, TypeVar

ToolExecState = Literal["acquired", "in_progress", "completed"]

_F = TypeVar("_F", bound=Callable[..., Any])


def _serialized(fn: _F) -> _F:
    """Serialize a store operation on the shared :memory: connection.

    File-backed stores open a private connection per call, so the lock is uncontended
    there; it only matters for the single shared in-memory connection.
    """

    @functools.wraps(fn)
    def wrapper(self: "IdempotencyStore", *args: Any, **kwargs: Any) -> Any:
        with self._mem_lock:
            return fn(self, *args, **kwargs)

    return wrapper  # type: ignore[return-value]


class IdempotencyStore:
    """SQLite-backed idempotency guard for write tools and HITL resume requests."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        stale_in_progress_seconds: float = 120.0,
    ) -> None:
        if db_path is None:
            root = Path(__file__).resolve().parents[2]
            target = root / "data" / "agent_idempotency.sqlite"
            target.parent.mkdir(parents=True, exist_ok=True)
            self._db_path = str(target)
        else:
            self._db_path = str(db_path)
            if self._db_path != ":memory:":
                Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)

        self.stale_in_progress_seconds = stale_in_progress_seconds
        self._mem_conn: Optional[sqlite3.Connection] = None
        # A shared :memory: connection is reachable from every thread, so guard it; the
        # file-backed path opens a private connection per call and needs no lock.
        self._mem_lock = threading.RLock()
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

    @_serialized
    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tool_executions (
                    exec_key TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_json TEXT DEFAULT '',
                    ok INTEGER DEFAULT 1,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS resume_requests (
                    idempotency_key TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    status TEXT NOT NULL,
                    response_json TEXT DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.commit()
        finally:
            self._close_if_needed(conn)

    @_serialized
    def try_begin_tool(
        self, exec_key: str, run_id: str, tool_name: str
    ) -> tuple[ToolExecState, Optional[tuple[str, bool]]]:
        now = time.time()
        conn = self._connect()
        try:
            with conn:
                try:
                    conn.execute(
                        """
                        INSERT INTO tool_executions (
                            exec_key, run_id, tool_name, status, result_json, ok, created_at, updated_at
                        ) VALUES (?, ?, ?, 'in_progress', '', 1, ?, ?)
                        """,
                        (exec_key, run_id, tool_name, now, now),
                    )
                    return "acquired", None
                except sqlite3.IntegrityError:
                    row = conn.execute(
                        "SELECT status, result_json, ok, updated_at FROM tool_executions WHERE exec_key = ?",
                        (exec_key,),
                    ).fetchone()
                    if not row:
                        return "in_progress", None
                    status, result_json, ok_int, updated_at = row
                    if status == "completed":
                        return "completed", (str(result_json or ""), bool(ok_int))
                    if (now - float(updated_at)) >= self.stale_in_progress_seconds:
                        # Take over only if the row is still the stale one we just read. Without
                        # the updated_at guard two callers reading the same stale row would both
                        # win the UPDATE and run the write tool twice.
                        cur = conn.execute(
                            """
                            UPDATE tool_executions
                            SET status = 'in_progress', updated_at = ?
                            WHERE exec_key = ? AND status = 'in_progress' AND updated_at = ?
                            """,
                            (now, exec_key, float(updated_at)),
                        )
                        if cur.rowcount == 1:
                            return "acquired", None
                        return "in_progress", None
                    return "in_progress", None
        finally:
            self._close_if_needed(conn)

    @_serialized
    def finish_tool(self, exec_key: str, result_json: str, ok: bool) -> None:
        now = time.time()
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    """
                    UPDATE tool_executions
                    SET status = 'completed', result_json = ?, ok = ?, updated_at = ?
                    WHERE exec_key = ?
                    """,
                    (result_json, 1 if ok else 0, now, exec_key),
                )
        finally:
            self._close_if_needed(conn)

    @_serialized
    def fail_tool(self, exec_key: str) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    "DELETE FROM tool_executions WHERE exec_key = ? AND status = 'in_progress'",
                    (exec_key,),
                )
        finally:
            self._close_if_needed(conn)

    @_serialized
    def try_begin_resume(
        self, idempotency_key: str, run_id: str, decision: str
    ) -> tuple[ToolExecState, Optional[dict[str, Any]]]:
        if not idempotency_key:
            return "acquired", None
        now = time.time()
        conn = self._connect()
        try:
            with conn:
                try:
                    conn.execute(
                        """
                        INSERT INTO resume_requests (
                            idempotency_key, run_id, decision, status, response_json, created_at, updated_at
                        ) VALUES (?, ?, ?, 'in_progress', '', ?, ?)
                        """,
                        (idempotency_key, run_id, decision, now, now),
                    )
                    return "acquired", None
                except sqlite3.IntegrityError:
                    row = conn.execute(
                        "SELECT status, response_json, updated_at FROM resume_requests WHERE idempotency_key = ?",
                        (idempotency_key,),
                    ).fetchone()
                    if not row:
                        return "in_progress", None
                    status, resp_json, updated_at = row
                    if status == "completed" and resp_json:
                        try:
                            return "completed", json.loads(resp_json)
                        except Exception:
                            return "completed", None
                    if (now - float(updated_at)) >= self.stale_in_progress_seconds:
                        # Same guarded takeover as try_begin_tool: only the caller whose
                        # UPDATE actually changed the row may proceed.
                        cur = conn.execute(
                            """
                            UPDATE resume_requests
                            SET status = 'in_progress', updated_at = ?
                            WHERE idempotency_key = ? AND status = 'in_progress' AND updated_at = ?
                            """,
                            (now, idempotency_key, float(updated_at)),
                        )
                        if cur.rowcount == 1:
                            return "acquired", None
                        return "in_progress", None
                    return "in_progress", None
        finally:
            self._close_if_needed(conn)

    @_serialized
    def finish_resume(self, idempotency_key: str, response_dict: dict[str, Any]) -> None:
        if not idempotency_key:
            return
        now = time.time()
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    """
                    UPDATE resume_requests
                    SET status = 'completed', response_json = ?, updated_at = ?
                    WHERE idempotency_key = ?
                    """,
                    (json.dumps(response_dict, ensure_ascii=False), now, idempotency_key),
                )
        finally:
            self._close_if_needed(conn)

    @_serialized
    def clear_resume(self, idempotency_key: str) -> None:
        if not idempotency_key:
            return
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    "DELETE FROM resume_requests WHERE idempotency_key = ? AND status = 'in_progress'",
                    (idempotency_key,),
                )
        finally:
            self._close_if_needed(conn)
