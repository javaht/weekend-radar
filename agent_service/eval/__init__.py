from __future__ import annotations

from typing import Any

from .judge import HeuristicJudge, JudgeVerdict, LLMJudge, evaluate_rules

__all__ = [
    "HeuristicJudge",
    "JudgeVerdict",
    "LLMJudge",
    "evaluate_rules",
    "evaluate_suite",
    "load_jsonl",
    "render_eval_markdown",
]


def __getattr__(name: str) -> Any:
    if name in ("evaluate_suite", "load_jsonl", "render_eval_markdown"):
        from . import run_eval

        return getattr(run_eval, name)
    raise AttributeError(name)
