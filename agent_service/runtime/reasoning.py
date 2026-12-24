from __future__ import annotations

import re
from typing import Any, Literal, Optional

ReasoningMode = Literal["direct", "cot", "tot"]

_THINK_BLOCK_RE = re.compile(r"<think>([\s\S]*?)</think>", re.IGNORECASE)
_THINK_OPEN = "<think>"
_THINK_CLOSE = "</think>"

_PLAN_VERBS = ("规划", "安排", "行程", "路线", "方案", "组合", "串起来", "串联", "怎么逛", "怎么玩")
_MULTI_SLOT_CUES = (
    "周五", "周六", "周日", "两天", "两日", "三天", "全天", "全日", "一日", "半日",
    "对比", "备选", "几个方案", "多条路线", "顺路", "兼顾", "完整行程",
)

_CONSTRAINT_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("weather", ("雨", "下雨", "避雨", "室内", "户外", "冷", "雪", "大风", "天气", "晒太阳")),
    ("budget", ("免费", "0元", "免票", "预算", "省钱", "便宜", "不要钱", "性价比")),
    ("area", ("朝阳", "海淀", "东城", "西城", "丰台", "浦东", "徐汇", "静安", "南山", "福田", "附近", "周边", "同区", "顺路")),
    ("category", ("展览", "看展", "美术馆", "博物馆", "漫展", "市集", "演出", "脱口秀", "沙龙", "黑客松", "摄影", "露营", "音乐")),
    ("audience", ("带娃", "亲子", "情侣", "约会", "独行", "朋友", "安静", "文艺", "拍照", "打卡")),
)


def classify_reasoning_mode(
    user_input: str,
    *,
    city: str = "北京",
    filters: Optional[dict[str, Any]] = None,
    user_location: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Zero-LLM deterministic complexity router returning direct / cot / tot + execution plan."""
    text = (user_input or "").strip()
    low = text.lower()
    if not text or len(text) <= 4:
        return {"mode": "direct", "reason": "", "plan_steps": [], "prompt_hint": ""}

    has_plan_verb = any(v in text for v in _PLAN_VERBS)
    has_multi_slot = any(c in text for c in _MULTI_SLOT_CUES)

    if has_plan_verb and has_multi_slot:
        target_city = (city or "北京").strip() or "北京"
        steps = [
            {"id": 1, "title": "核实周末天气与出行条件", "tool": "get_weekend_weather", "status": "pending"},
            {"id": 2, "title": "检索候选活动池（含同区顺路关系）", "tools": ["semantic_search_events", "search_events"], "status": "pending"},
            {"id": 3, "title": "ToT 束搜索展开多条路线并评估剪枝", "tool": "plan_tot_itinerary", "status": "pending"},
            {"id": 4, "title": "汇总行程规划结果与取舍", "status": "pending"},
        ]
        hint = (
            "【本轮执行计划（Plan-and-Execute + ToT）】\n"
            f"1. 用户需要 {target_city} 多时段/顺路组合行程，请优先调用 `plan_tot_itinerary`（按需并行调用 `get_weekend_weather`）。\n"
            "2. 周五晚+周六+周日传 `days=3`，两日传 `days=2`；半日/单日传 `days=1`，指定周六或周日另传 `day=sat` 或 `day=sun`。城区、免费要求与人均全程门票上限分别传 `district`、`is_free`、`max_budget`。\n"
            "3. 仅根据可行路线给出分时段安排和备选对比；没有可行方案时说明原因，不擅自放宽限制。"
        )
        return {
            "mode": "tot",
            "reason": "检测到多时段行程规划或路线权衡需求",
            "plan_steps": steps,
            "prompt_hint": hint,
        }

    matched_constraints: list[str] = []
    for label, kws in _CONSTRAINT_GROUPS:
        if any(kw in low for kw in kws):
            matched_constraints.append(label)
    if isinstance(filters, dict) and any(v not in (None, "", []) for v in filters.values()):
        if "filter" not in matched_constraints:
            matched_constraints.append("filter")
    if isinstance(user_location, dict) and user_location.get("district"):
        if "area" not in matched_constraints:
            matched_constraints.append("area")

    if len(matched_constraints) >= 2:
        steps = [
            {"id": 1, "title": f"拆解 {len(matched_constraints)} 项约束条件", "status": "done"},
            {"id": 2, "title": "检索并核对符合约束的真实活动", "tools": ["semantic_search_events", "search_events"], "status": "pending"},
            {"id": 3, "title": "按匹配度权衡并整理结论", "status": "pending"},
        ]
        hint = (
            "【本轮推理引导（自适应 CoT）】\n"
            f"检测到多约束条件（{', '.join(matched_constraints)}）：请先拆解并在工具返回结果中逐项核对时间/天气/区域/预算/主题匹配情况，再给出最终推荐与取舍理由。"
        )
        return {
            "mode": "cot",
            "reason": f"检测到 {len(matched_constraints)} 项组合约束",
            "plan_steps": steps,
            "prompt_hint": hint,
        }

    return {"mode": "direct", "reason": "", "plan_steps": [], "prompt_hint": ""}


def strip_think_tags(text: str) -> tuple[str, str]:
    """Strip <think>...</think> (and trailing unclosed <think>...) blocks from text."""
    raw = text or ""
    if "<think>" not in raw.lower():
        return raw, ""

    reasoning_parts: list[str] = []

    def _collect(match: re.Match[str]) -> str:
        inner = (match.group(1) or "").strip()
        if inner:
            reasoning_parts.append(inner)
        return ""

    cleaned = _THINK_BLOCK_RE.sub(_collect, raw)

    low_clean = cleaned.lower()
    open_idx = low_clean.find(_THINK_OPEN)
    if open_idx != -1:
        tail = cleaned[open_idx + len(_THINK_OPEN) :].strip()
        if tail:
            reasoning_parts.append(tail)
        cleaned = cleaned[:open_idx]

    return cleaned.strip(), "\n".join(reasoning_parts).strip()


def extract_chunk_reasoning_delta(chunk: Any) -> str:
    """Safely extract explicit reasoning_content deltas from DeepSeek/OpenAI streaming chunks."""
    if chunk is None:
        return ""
    add_kw = getattr(chunk, "additional_kwargs", None)
    if isinstance(add_kw, dict):
        for key in ("reasoning_content", "reasoning", "thinking"):
            val = add_kw.get(key)
            if isinstance(val, str) and val:
                return val
    direct = getattr(chunk, "reasoning_content", None)
    if isinstance(direct, str) and direct:
        return direct
    return ""


class ReasoningStreamParser:
    """Incremental parser separating <think>...</think> and reasoning_content from visible text."""

    def __init__(self) -> None:
        self._buf = ""
        self._in_think = False

    def feed(self, content_delta: str, reasoning_delta: str = "") -> tuple[str, str]:
        content_out: list[str] = []
        reasoning_out: list[str] = []

        if reasoning_delta:
            reasoning_out.append(reasoning_delta)

        if content_delta:
            self._buf += content_delta
            while self._buf:
                if not self._in_think:
                    low = self._buf.lower()
                    idx = low.find(_THINK_OPEN)
                    if idx != -1:
                        if idx > 0:
                            content_out.append(self._buf[:idx])
                        self._buf = self._buf[idx + len(_THINK_OPEN) :]
                        self._in_think = True
                        continue
                    # Hold back possible partial "<think" prefix
                    keep = self._partial_prefix_len(low, _THINK_OPEN)
                    if keep > 0:
                        if len(self._buf) > keep:
                            content_out.append(self._buf[:-keep])
                        self._buf = self._buf[-keep:]
                        break
                    content_out.append(self._buf)
                    self._buf = ""
                else:
                    low = self._buf.lower()
                    idx = low.find(_THINK_CLOSE)
                    if idx != -1:
                        if idx > 0:
                            reasoning_out.append(self._buf[:idx])
                        self._buf = self._buf[idx + len(_THINK_CLOSE) :]
                        self._in_think = False
                        continue
                    keep = self._partial_prefix_len(low, _THINK_CLOSE)
                    if keep > 0:
                        if len(self._buf) > keep:
                            reasoning_out.append(self._buf[:-keep])
                        self._buf = self._buf[-keep:]
                        break
                    reasoning_out.append(self._buf)
                    self._buf = ""

        return "".join(content_out), "".join(reasoning_out)

    def flush(self) -> tuple[str, str]:
        if not self._buf:
            return "", ""
        leftover = self._buf
        self._buf = ""
        if self._in_think:
            self._in_think = False
            return "", leftover
        return leftover, ""

    @staticmethod
    def _partial_prefix_len(text: str, tag: str) -> int:
        max_len = min(len(text), len(tag) - 1)
        for length in range(max_len, 0, -1):
            if text.endswith(tag[:length]):
                return length
        return 0
