from __future__ import annotations

import logging
import re
from typing import Any, Optional

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from ..prompts import build_structured_synthesis_instruction
from ..runtime.loop_controls import TokenBudget
from ..runtime.reasoning import strip_think_tags
from ..schemas import AgentStructuredAnswer, AnswerSelection
from .state import emit_event, extract_text

logger = logging.getLogger(__name__)

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def parse_json_answer(raw_text: str) -> AgentStructuredAnswer:
    cleaned, _ = strip_think_tags(raw_text)
    text = cleaned.strip()
    fence_match = _JSON_FENCE_RE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()

    try:
        return AgentStructuredAnswer.model_validate_json(text)
    except Exception:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            return AgentStructuredAnswer.model_validate_json(text[start : end + 1])
        raise


def coerce_structured_answer(result: Any) -> AgentStructuredAnswer:
    if isinstance(result, AgentStructuredAnswer):
        return result
    if hasattr(result, "model_dump"):
        return AgentStructuredAnswer.model_validate(result.model_dump())
    if isinstance(result, dict):
        return AgentStructuredAnswer.model_validate(result)
    if isinstance(result, str):
        return parse_json_answer(result)
    raise TypeError(f"Unsupported structured output type: {type(result)!r}")


_DEGRADE_REASONS = {
    "json_mode": "结构化输出不可用，已回退到 JSON 模式合成",
    "draft": "LLM 未能生成结构化回答，已降级为对话中的结论草稿",
    "placeholder": "LLM 未能生成结构化回答，本次仅返回占位提示",
}


async def synthesize_structured_answer(
    llm: Any,
    messages: list[BaseMessage],
    user_message: str,
    draft_text: str = "",
    *,
    budget: Optional[TokenBudget] = None,
) -> tuple[AgentStructuredAnswer, dict[str, Any]]:
    """Convert ReAct conversation + tool observations into a validated AgentStructuredAnswer.

    Returns ``(answer, meta)``. ``meta["fallback"]`` is None when structured output succeeded,
    "json_mode" after the JSON-prompted retry, and "draft" / "placeholder" when no structured answer
    could be produced at all — callers must not report that as a clean completion.
    """
    synthesis_instruction = build_structured_synthesis_instruction(
        user_message, json_mode=False
    )
    synthesis_messages = [*messages, HumanMessage(content=synthesis_instruction)]

    last_error = ""
    if hasattr(llm, "with_structured_output"):
        try:
            structured_llm = llm.with_structured_output(
                AnswerSelection, method="function_calling"
            )
            raw_structured = None
            if hasattr(structured_llm, "astream"):
                try:
                    prev_summary = ""
                    last_chunk = None
                    async for chunk in structured_llm.astream(synthesis_messages):
                        last_chunk = chunk
                        curr_summary = ""
                        if isinstance(chunk, dict):
                            curr_summary = str(chunk.get("summary") or "")
                        elif hasattr(chunk, "summary"):
                            curr_summary = str(getattr(chunk, "summary") or "")
                        if curr_summary and curr_summary.startswith(prev_summary):
                            delta = curr_summary[len(prev_summary) :]
                            if delta:
                                emit_event({"type": "token", "delta": delta})
                            prev_summary = curr_summary
                    raw_structured = last_chunk
                except Exception as exc:
                    logger.info("结构化流式合成失败，改用一次性调用：%s", exc)
                    raw_structured = None

            if raw_structured is None:
                raw_structured = await structured_llm.ainvoke(synthesis_messages)

            answer = coerce_structured_answer(raw_structured)
            if budget is not None:
                budget.record_llm_call(
                    AIMessage(content=answer.model_dump_json()),
                    synthesis_messages,
                )
            return answer, {"fallback": None, "reason": "", "error": ""}
        except Exception as exc:
            last_error = str(exc)
            logger.warning("结构化合成失败，回退到 JSON 模式：%s", exc, exc_info=True)

    try:
        json_instruction = build_structured_synthesis_instruction(
            user_message, json_mode=True
        )
        fallback_messages = [*messages, HumanMessage(content=json_instruction)]
        ai_msg = await llm.ainvoke(fallback_messages)
        if budget is not None:
            budget.record_llm_call(ai_msg, fallback_messages)
        raw_text = extract_text(getattr(ai_msg, "content", ai_msg))
        answer = parse_json_answer(raw_text)
        return answer, {"fallback": "json_mode", "reason": _DEGRADE_REASONS["json_mode"], "error": last_error}
    except Exception as exc:
        logger.warning(
            "JSON 模式合成也失败，降级为草稿/占位回答：%s", exc, exc_info=True
        )
        last_error = str(exc)

    fallback = "draft" if (draft_text or "").strip() else "placeholder"
    return (
        AgentStructuredAnswer(
            summary=draft_text or "已完成信息检索，但未能生成结构化结果，请换个问法再试。",
            recommendations=[],
            weather_tip=None,
            follow_up_questions=[],
        ),
        {"fallback": fallback, "reason": _DEGRADE_REASONS[fallback], "error": last_error},
    )
