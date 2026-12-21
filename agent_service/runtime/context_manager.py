from __future__ import annotations

import re
from typing import Any

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from .loop_controls import compress_observation, estimate_tokens
from ..prompts import REACT_STATIC_SYSTEM_PROMPT, build_runtime_context_text
from ..schemas import ChatHistoryItem

_KNOWN_CITIES = (
    "北京", "上海", "广州", "深圳", "杭州", "成都", "武汉",
    "南京", "西安", "重庆", "苏州", "天津", "长沙",
)
_PREF_KEYWORDS = (
    "免费", "0元", "免票", "室内", "户外", "下雨", "预算",
    "漫展", "市集", "展览", "沙龙", "演出", "博览会",
)
_QUOTED_TITLE_RE = re.compile(r"[《「\"']([^》」\"'\n]{2,28})[》」\"']")


def summarize_dropped_history(
    dropped_items: list[ChatHistoryItem],
    max_chars: int = 420,
) -> str:
    """Zero-LLM deterministic summary for early turns trimmed out of the history window."""
    if not dropped_items:
        return ""

    combined = "\n".join(it.content.strip() for it in dropped_items if it.content.strip())
    cities = [c for c in _KNOWN_CITIES if c in combined]
    prefs = [p for p in _PREF_KEYWORDS if p in combined]
    titles: list[str] = []
    for m in _QUOTED_TITLE_RE.finditer(combined):
        t = m.group(1).strip()
        if t and t not in titles:
            titles.append(t)
        if len(titles) >= 3:
            break

    recent_user_asks: list[str] = []
    for it in reversed(dropped_items):
        if it.role == "user":
            snippet = it.content.strip().replace("\n", " ")[:40]
            if snippet:
                recent_user_asks.append(snippet)
            if len(recent_user_asks) >= 2:
                break
    recent_user_asks.reverse()

    parts: list[str] = [f"早期共省略 {len(dropped_items)} 条历史消息"]
    if cities:
        parts.append("提及城市：" + "/".join(cities[:4]))
    if prefs:
        parts.append("关注条件：" + "/".join(prefs[:5]))
    if titles:
        parts.append("提及活动：" + "、".join(titles))
    if recent_user_asks:
        parts.append("早期提问：" + "；".join(recent_user_asks))

    summary = "[早期对话摘要] " + " | ".join(parts)
    if len(summary) > max_chars:
        return summary[: max_chars - 3] + "..."
    return summary


def build_budgeted_history(
    history: list[ChatHistoryItem],
    max_history_tokens: int = 2200,
) -> tuple[list[BaseMessage], str]:
    """Keep newest turns within token budget and summarize earlier dropped turns."""
    clean_items = [item for item in history if item.content.strip()]
    if not clean_items:
        return [], ""

    kept_reversed: list[ChatHistoryItem] = []
    used_tokens = 0
    budget = max(128, int(max_history_tokens))

    for item in reversed(clean_items):
        item_tokens = estimate_tokens(item.content) + 6
        # Always keep at least the latest turn (up to 2 messages) for immediate continuity
        if len(kept_reversed) >= 2 and (used_tokens + item_tokens) > budget:
            break
        kept_reversed.append(item)
        used_tokens += item_tokens

    kept_items = list(reversed(kept_reversed))
    dropped_count = len(clean_items) - len(kept_items)
    dropped_items = clean_items[:dropped_count] if dropped_count > 0 else []
    history_summary = summarize_dropped_history(dropped_items)

    msgs: list[BaseMessage] = []
    for item in kept_items:
        if item.role == "user":
            msgs.append(HumanMessage(content=item.content.strip()))
        else:
            msgs.append(AIMessage(content=item.content.strip()))
    return msgs, history_summary


def build_initial_messages(
    user_input: str,
    history: list[ChatHistoryItem],
    *,
    today: str,
    weekday: str,
    city: str,
    active_tab: str,
    memories_text: str = "",
    profile_summary: str = "",
    page_summary: str | None = None,
    filters: dict[str, Any] | None = None,
    user_location: dict[str, Any] | None = None,
    max_history_tokens: int = 2200,
    reasoning_plan_text: str = "",
    skills_context_text: str = "",
    subagent_directive: str = "",
    plan_mode_note: str = "",
) -> list[BaseMessage]:
    """Assemble KV-cache friendly messages: static SystemMessage first, dynamic context last."""
    kept_history, history_summary = build_budgeted_history(
        history, max_history_tokens=max_history_tokens
    )
    runtime_ctx = build_runtime_context_text(
        today=today,
        weekday=weekday,
        city=city,
        active_tab=active_tab,
        history_summary=history_summary,
        memories_text=memories_text,
        profile_summary=profile_summary,
        page_summary=page_summary,
        filters=filters,
        user_location=user_location,
        reasoning_plan_text=reasoning_plan_text,
        skills_context_text=skills_context_text,
        subagent_directive=subagent_directive,
        plan_mode_note=plan_mode_note,
    )
    current_human = HumanMessage(
        content=f"{runtime_ctx}\n\n【用户消息】\n{user_input.strip()}"
    )
    return [
        SystemMessage(content=REACT_STATIC_SYSTEM_PROMPT),
        *kept_history,
        current_human,
    ]


def compact_messages_for_llm(
    messages: list[BaseMessage],
    max_context_tokens: int = 262144,
    stale_tool_max_chars: int = 600,
) -> tuple[list[BaseMessage], dict[str, int]]:
    """Non-destructively compact older ToolMessages/history when approaching context token limit.

    ``max_context_tokens`` is a threshold for when to start trimming, not a statement about
    the model's real window: the default (256k) is above the window of most models this
    project targets, so compaction effectively never triggers unless the caller passes a
    realistic limit. See ``AgentSettings.context_max_tokens``.
    """
    est = estimate_tokens(messages)
    if est <= max_context_tokens or not messages:
        return list(messages), {
            "compacted_tool_msgs": 0,
            "dropped_history_msgs": 0,
            "estimated_tokens": est,
        }

    # Find latest AIMessage index so current/latest step's ToolMessages stay uncompressed
    last_ai_idx = -1
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], AIMessage):
            last_ai_idx = i
            break

    compacted_tool_msgs = 0
    working: list[BaseMessage] = []
    for idx, msg in enumerate(messages):
        if (
            isinstance(msg, ToolMessage)
            and last_ai_idx != -1
            and idx < last_ai_idx
            and isinstance(msg.content, str)
            and len(msg.content) > stale_tool_max_chars
        ):
            compressed = compress_observation(
                getattr(msg, "name", "") or "",
                msg.content,
                max_chars=stale_tool_max_chars,
            )
            working.append(
                ToolMessage(
                    content=compressed,
                    tool_call_id=msg.tool_call_id,
                    name=getattr(msg, "name", None),
                )
            )
            compacted_tool_msgs += 1
        else:
            working.append(msg)

    est = estimate_tokens(working)
    dropped_history_msgs = 0

    if est > max_context_tokens:
        # Preserve SystemMessage at index 0 and the active turn from the latest HumanMessage onward
        last_human_idx = 0
        for i in range(len(working) - 1, 0, -1):
            if isinstance(working[i], HumanMessage):
                last_human_idx = i
                break

        prefix = working[:1] if isinstance(working[0], SystemMessage) else []
        start_hist = len(prefix)
        middle = list(working[start_hist:last_human_idx])
        tail = list(working[last_human_idx:])

        # Drop whole turns, never individual messages: an AIMessage carrying tool_calls must
        # keep its ToolMessages, otherwise the next model call fails on an orphaned
        # tool_call_id. A turn is a HumanMessage plus everything up to the next HumanMessage.
        turns = _split_into_turns(middle)
        while turns and estimate_tokens([*prefix, *_flatten(turns), *tail]) > max_context_tokens:
            dropped = turns.pop(0)
            dropped_history_msgs += len(dropped)

        working = [*prefix, *_flatten(turns), *tail]
        est = estimate_tokens(working)

    return working, {
        "compacted_tool_msgs": compacted_tool_msgs,
        "dropped_history_msgs": dropped_history_msgs,
        "estimated_tokens": est,
    }


def _split_into_turns(messages: list[BaseMessage]) -> list[list[BaseMessage]]:
    """Group messages into turns that must be dropped together.

    A turn starts at a HumanMessage and absorbs everything up to the next one, so an
    AIMessage with tool_calls always stays paired with its ToolMessages. Messages before
    the first HumanMessage (e.g. an orphaned AI turn from an earlier compaction) form
    their own leading group and are dropped first.
    """
    turns: list[list[BaseMessage]] = []
    current: list[BaseMessage] = []
    for msg in messages:
        if isinstance(msg, HumanMessage) and current:
            turns.append(current)
            current = []
        current.append(msg)
    if current:
        turns.append(current)
    return turns


def _flatten(turns: list[list[BaseMessage]]) -> list[BaseMessage]:
    return [msg for turn in turns for msg in turn]
