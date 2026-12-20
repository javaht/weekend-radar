from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional


class A2ATaskStore:
    """Thread-safe SQLite store for A2A tasks, history, artifacts, and interrupt metadata."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            root = Path(__file__).resolve().parents[2]
            target = root / "data" / "a2a_tasks.sqlite"
            target.parent.mkdir(parents=True, exist_ok=True)
            self._db_path = str(target)
        else:
            self._db_path = str(db_path)
            if self._db_path != ":memory:":
                Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._mem_conn: Optional[sqlite3.Connection] = None
        if self._db_path == ":memory:":
            self._mem_conn = sqlite3.connect(
                ":memory:", timeout=10.0, check_same_thread=False
            )
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        if self._mem_conn is not None:
            return self._mem_conn
        conn = sqlite3.connect(self._db_path, timeout=10.0, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _close_if_needed(self, conn: sqlite3.Connection) -> None:
        if self._mem_conn is None:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS a2a_tasks (
                        task_id TEXT PRIMARY KEY,
                        context_id TEXT NOT NULL,
                        state TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_a2a_tasks_updated ON a2a_tasks(updated_at DESC)"
                )
                conn.commit()
            finally:
                self._close_if_needed(conn)

    def save_task(self, task: dict[str, Any]) -> dict[str, Any]:
        task_id = str(task["id"])
        context_id = str(task.get("contextId") or task_id)
        status = task.get("status") or {}
        state = str(status.get("state") or "submitted")
        now = time.time()
        payload = json.dumps(task, ensure_ascii=False)
        with self._lock:
            conn = self._connect()
            try:
                existing = conn.execute(
                    "SELECT created_at FROM a2a_tasks WHERE task_id = ?", (task_id,)
                ).fetchone()
                created_at = float(existing[0]) if existing else now
                conn.execute(
                    """
                    INSERT INTO a2a_tasks(task_id, context_id, state, payload_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(task_id) DO UPDATE SET
                        context_id = excluded.context_id,
                        state = excluded.state,
                        payload_json = excluded.payload_json,
                        updated_at = excluded.updated_at
                    """,
                    (task_id, context_id, state, payload, created_at, now),
                )
                conn.commit()
            finally:
                self._close_if_needed(conn)
        return task

    def get_task(self, task_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT payload_json FROM a2a_tasks WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
            finally:
                self._close_if_needed(conn)
        if not row:
            return None
        try:
            return json.loads(row[0])
        except Exception:
            return None

    def list_tasks(self, limit: int = 30, state: Optional[str] = None) -> list[dict[str, Any]]:
        lim = max(1, min(100, int(limit)))
        with self._lock:
            conn = self._connect()
            try:
                if state:
                    rows = conn.execute(
                        "SELECT payload_json FROM a2a_tasks WHERE state = ? ORDER BY updated_at DESC LIMIT ?",
                        (state, lim),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT payload_json FROM a2a_tasks ORDER BY updated_at DESC LIMIT ?",
                        (lim,),
                    ).fetchall()
            finally:
                self._close_if_needed(conn)
        out: list[dict[str, Any]] = []
        for (raw,) in rows:
            try:
                out.append(json.loads(raw))
            except Exception:
                continue
        return out

    def count_tasks(self) -> int:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT COUNT(*) FROM a2a_tasks").fetchone()
            finally:
                self._close_if_needed(conn)
        return int(row[0]) if row else 0

    def close(self) -> None:
        with self._lock:
            if self._mem_conn is not None:
                try:
                    self._mem_conn.close()
                except Exception:
                    pass
                self._mem_conn = None
