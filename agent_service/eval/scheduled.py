"""Scheduled LLM-as-a-Judge evaluation.

Runs the live agent suite once a day with the real model, scores every case with
``LLMJudge`` (rule checks + heuristic judge stay as the gate and the fallback),
stores each run next to the agent traces, and flags a run when the average judge
score drops against the previous one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from ..config import AgentSettings, create_chat_model
from .judge import HeuristicJudge, LLMJudge
from .ragas_official import evaluate_ragas_official_async
from .run_eval import evaluate_suite_async

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "agent_traces.sqlite"


class EvalRunStore:
    """SQLite-backed history of scheduled evaluation runs (``eval_runs`` table)."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            db_path = DEFAULT_DB_PATH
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

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS eval_runs (
                    run_id TEXT PRIMARY KEY,
                    created_at REAL NOT NULL,
                    total INTEGER NOT NULL,
                    passed INTEGER NOT NULL,
                    pass_rate REAL NOT NULL,
                    avg_judge_score REAL NOT NULL,
                    alert INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS ix_eval_runs_created ON eval_runs(created_at DESC)")
            conn.commit()
        finally:
            self._close_if_needed(conn)

    def save_run(self, summary: dict[str, Any], *, created_at: float | None = None) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO eval_runs (
                        run_id, created_at, total, passed, pass_rate,
                        avg_judge_score, alert, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(run_id) DO UPDATE SET
                        created_at = excluded.created_at,
                        total = excluded.total,
                        passed = excluded.passed,
                        pass_rate = excluded.pass_rate,
                        avg_judge_score = excluded.avg_judge_score,
                        alert = excluded.alert,
                        payload_json = excluded.payload_json
                    """,
                    (
                        str(summary["run_id"]),
                        float(created_at if created_at is not None else time.time()),
                        int(summary["total"]),
                        int(summary["passed"]),
                        float(summary["pass_rate"]),
                        float(summary["avg_judge_score"]),
                        1 if summary.get("alert") else 0,
                        json.dumps(summary, ensure_ascii=False),
                    ),
                )
        finally:
            self._close_if_needed(conn)

    def list_runs(self, *, limit: int = 30) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT run_id, created_at, total, passed, pass_rate,
                       avg_judge_score, alert, payload_json
                FROM eval_runs ORDER BY created_at DESC LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
            return [self._row_to_item(r) for r in rows]
        finally:
            self._close_if_needed(conn)

    def latest(self) -> Optional[dict[str, Any]]:
        runs = self.list_runs(limit=1)
        return runs[0] if runs else None

    @staticmethod
    def _row_to_item(row: tuple[Any, ...]) -> dict[str, Any]:
        try:
            summary = json.loads(row[7])
        except Exception:
            summary = {}
        return {
            "run_id": row[0],
            "created_at": row[1],
            "total": row[2],
            "passed": row[3],
            "pass_rate": row[4],
            "avg_judge_score": row[5],
            "alert": bool(row[6]),
            "summary": summary,
        }


def decide_alert(
    current_score: float,
    previous: Optional[dict[str, Any]],
    *,
    drop_threshold: float,
    cooldown_hours: int,
    now: float | None = None,
) -> bool:
    """Alert when the score fell by more than ``drop_threshold`` since the previous run.

    The first run has nothing to compare against, so it never alerts. A cooldown keeps a
    persistent regression from re-alerting on every run.
    """
    if not previous:
        return False
    prev_score = float(previous.get("avg_judge_score") or 0.0)
    if prev_score - current_score <= drop_threshold:
        return False
    prev_alert = bool(previous.get("alert"))
    if not prev_alert:
        return True
    now_ts = time.time() if now is None else now
    return now_ts - float(previous.get("created_at") or 0.0) >= cooldown_hours * 3600


async def run_scheduled_eval(
    *,
    settings: AgentSettings,
    store: EvalRunStore,
    live_llm: Any = None,
    judge_llm: Any = None,
    run_ragas: bool = True,
    ragas_runner: Any = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Run the live suite once, judge it, store it and return the stored summary.

    ``ragas_runner`` lets tests stub the official RAGAS pass; ``run_ragas=False`` skips it.
    """
    now_ts = time.time() if now is None else now
    previous = store.latest()

    judge_model = judge_llm if judge_llm is not None else create_chat_model(settings)
    report = await evaluate_suite_async(
        suite="all",
        mode="live",
        use_judge=True,
        judge_llm=judge_model,
        live_llm=live_llm,
    )

    # Official RAGAS over the retrieval benchmark. It is a separate score from the
    # judge score below, and a failure here must not discard the judge run.
    ragas_report: Optional[dict[str, Any]] = None
    if run_ragas:
        run_ragas_official = ragas_runner or evaluate_ragas_official_async
        try:
            ragas_report = await run_ragas_official(settings=settings)
        except Exception:
            logger.exception("定时评测：官方 RAGAS 指标执行失败，本次跳过")

    alert = decide_alert(
        float(report["avg_judge_score"]),
        previous,
        drop_threshold=settings.eval_alert_drop,
        cooldown_hours=settings.eval_alert_cooldown_hours,
        now=now_ts,
    )

    summary = {
        "run_id": datetime.fromtimestamp(now_ts).strftime("eval-%Y%m%d-%H%M%S"),
        "mode": "live",
        "total": report["total"],
        "passed": report["passed"],
        "failed": report["failed"],
        "pass_rate": report["pass_rate"],
        "avg_judge_score": report["avg_judge_score"],
        "by_category": report["by_category"],
        "previous_avg_judge_score": (previous or {}).get("avg_judge_score"),
        "alert": alert,
        "alert_threshold": settings.eval_alert_drop,
        "failures": [
            {
                "id": f.get("id"),
                "suite": f.get("suite"),
                "category": f.get("category"),
                "rule_failures": f.get("rule_failures"),
                "judge": f.get("judge"),
            }
            for f in report.get("failures", [])
        ],
    }
    if ragas_report is not None:
        summary["ragas"] = {
            "ragas_version": ragas_report["ragas_version"],
            "total": ragas_report["total"],
            "averages": ragas_report["averages"],
            "ragas_score": ragas_report["ragas_score"],
            "errors": ragas_report["errors"],
        }
    store.save_run(summary, created_at=now_ts)
    if alert:
        logger.warning(
            "定时评测分数下降：%.2f → %.2f（阈值 %.2f），失败 %d 条",
            float((previous or {}).get("avg_judge_score") or 0.0),
            summary["avg_judge_score"],
            settings.eval_alert_drop,
            summary["failed"],
        )
    else:
        logger.info(
            "定时评测完成：通过率 %.1f%%，Judge 均分 %.2f，失败 %d 条",
            summary["pass_rate"] * 100,
            summary["avg_judge_score"],
            summary["failed"],
        )
    if ragas_report is not None:
        logger.info(
            "官方 RAGAS：均分 %s，各指标 %s",
            ragas_report["ragas_score"],
            ragas_report["averages"],
        )
    return summary


def seconds_until(hhmm: str, now: datetime | None = None) -> float:
    """Seconds from ``now`` until the next local wall-clock ``HH:MM``."""
    current = now or datetime.now()
    hh, mm = (int(x) for x in hhmm.split(":"))
    target = current.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if target <= current:
        target += timedelta(days=1)
    return max(1.0, (target - current).total_seconds())


async def daily_eval_loop(
    *,
    settings: AgentSettings,
    store: EvalRunStore,
    run_once: Optional[Any] = None,
    clock: Optional[Any] = None,
) -> None:
    """Sleep until the next ``eval_schedule_time``, evaluate, repeat. Never raises."""
    execute = run_once or run_scheduled_eval
    while True:
        try:
            wait = seconds_until(settings.eval_schedule_time, clock() if clock else None)
            await asyncio.sleep(wait)
            await execute(settings=settings, store=store)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("定时评测执行失败，将在下一个周期重试")
