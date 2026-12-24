from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Iterator

from langchain_core.messages import BaseMessage
from langchain_core.tools import BaseTool
from pydantic_core import PydanticUndefined

from ..schemas import AgentStructuredAnswer, RecommendedEvent

_CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_WHITESPACE_RE = re.compile(r"\s+")


def extract_tool_defaults(tools: list[BaseTool]) -> dict[str, dict[str, Any]]:
    """从 LangChain 工具的 args_schema 中提取非空标量默认值，用于调用去重归一化。"""
    defaults_map: dict[str, dict[str, Any]] = {}
    for tool in tools:
        schema = getattr(tool, "args_schema", None)
        if schema is None:
            continue
        fields = getattr(schema, "model_fields", None)
        if not isinstance(fields, dict):
            continue
        tool_defaults: dict[str, Any] = {}
        for fname, field_info in fields.items():
            default = getattr(field_info, "default", PydanticUndefined)
            if default is PydanticUndefined or default is None:
                continue
            if isinstance(default, (str, int, float, bool)):
                tool_defaults[fname] = default.strip() if isinstance(default, str) else default
        if tool_defaults:
            defaults_map[tool.name] = tool_defaults
    return defaults_map


def _normalize_value(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k in sorted(value.keys(), key=lambda x: str(x)):
            nv = _normalize_value(value[k])
            if nv is None or nv == "":
                continue
            cleaned[str(k)] = nv
        return cleaned
    if isinstance(value, list):
        return [_normalize_value(item) for item in value]
    return value


def normalize_tool_args(
    tool_args: dict[str, Any] | None,
    defaults: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """归一化工具参数：去首尾空白、忽略空值与默认值、按键排序。"""
    if not isinstance(tool_args, dict):
        return {}

    normalized: dict[str, Any] = {}
    defaults = defaults or {}
    for key in sorted(tool_args.keys(), key=lambda x: str(x)):
        s_key = str(key)
        val = _normalize_value(tool_args[key])
        if val is None or val == "":
            continue
        if s_key in defaults:
            default_val = defaults[s_key]
            # 严格校验类型一致，避免 Python 中 False == 0 或 True == 1 误删布尔参数
            if type(val) is type(default_val) and val == default_val:
                continue
        normalized[s_key] = val
    return normalized


def hash_tool_call(
    tool_name: str,
    tool_args: dict[str, Any] | None,
    tool_defaults: dict[str, dict[str, Any]] | None = None,
) -> str:
    """生成规范化的工具调用哈希键，避免同工具同语义参数反复调用。"""
    defaults = (tool_defaults or {}).get(tool_name)
    normalized = normalize_tool_args(tool_args, defaults=defaults)
    serialized = json.dumps(
        normalized,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:16]
    return f"{tool_name}:{digest}"


def _truncate_head_tail(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    if max_chars <= 40:
        return text[:max_chars]
    omitted = len(text) - max_chars
    marker = f"...[已压缩省略 {omitted} 字符]..."
    # 若提示标记占位偏大，迭代调整省略字符估算
    for _ in range(2):
        avail = max_chars - len(marker)
        if avail <= 10:
            return text[:max_chars]
        head_len = int(avail * 0.7)
        tail_len = avail - head_len
        omitted = len(text) - head_len - tail_len
        marker = f"...[已压缩省略 {omitted} 字符]..."
    avail = max_chars - len(marker)
    if avail <= 0:
        return text[:max_chars]
    head_len = int(avail * 0.7)
    tail_len = avail - head_len
    return text[:head_len] + marker + (text[-tail_len:] if tail_len > 0 else "")


def _prune_event_item(item: Any) -> Any:
    if not isinstance(item, dict):
        return item
    pruned: dict[str, Any] = {}
    for k, v in item.items():
        if v is None or v == "":
            continue
        if k == "ai_comment" and isinstance(v, str) and len(v) > 80:
            pruned[k] = v[:77] + "..."
        else:
            pruned[k] = v
    return pruned


def compress_observation(
    tool_name: str,
    raw_output: str,
    max_chars: int = 2400,
) -> str:
    """压缩送入上下文的工具观察结果（保留关键结构，原始完整文本仍由 state.observations 保存用于护栏校验）。

    ``tool_name`` is accepted for call-site readability and future per-tool strategies;
    the current implementation is shape-driven (it inspects the JSON keys) and does not
    branch on it.
    """
    _ = tool_name
    text = raw_output or ""
    if max_chars <= 0:
        return ""

    try:
        data = json.loads(text)
    except Exception:
        return _truncate_head_tail(text, max_chars)

    if not isinstance(data, dict):
        compact = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        return _truncate_head_tail(compact, max_chars)

    cleaned = dict(data)
    for list_key in ("items", "urgent"):
        if isinstance(cleaned.get(list_key), list):
            cleaned[list_key] = [_prune_event_item(x) for x in cleaned[list_key]]

    if isinstance(cleaned.get("weekends"), list):
        new_weekends = []
        for wk in cleaned["weekends"]:
            if isinstance(wk, dict):
                wk_copy = dict(wk)
                if isinstance(wk_copy.get("sample_items"), list):
                    wk_copy["sample_items"] = [
                        _prune_event_item(x) for x in wk_copy["sample_items"]
                    ]
                new_weekends.append(wk_copy)
            else:
                new_weekends.append(wk)
        cleaned["weekends"] = new_weekends

    compact = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))
    if len(compact) <= max_chars:
        return compact

    # 优先从 items 列表尾部裁剪条目并标注 omitted_items，保留最靠前的高相关结果
    if isinstance(cleaned.get("items"), list) and len(cleaned["items"]) > 1:
        items = list(cleaned["items"])
        omitted = 0
        while len(items) > 1:
            items.pop()
            omitted += 1
            cleaned["items"] = items
            cleaned["omitted_items"] = omitted
            candidate = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))
            if len(candidate) <= max_chars:
                return candidate
        compact = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))

    # 卡片从原始观察回填，模型只需活动编号、排期和选择依据；备选路线保留名称与评分。
    if isinstance(cleaned.get("best_branch"), dict):
        if cleaned.get("plan_steps"):
            cleaned["omitted_plan_steps"] = len(cleaned.pop("plan_steps"))
        best = cleaned["best_branch"]
        for slot in best.get("slots") or []:
            if isinstance(slot, dict):
                for key in ("url", "start_date", "end_date"):
                    slot.pop(key, None)
                if slot.get("event_id") is not None:
                    slot.pop("id", None)
        for branch in cleaned.get("alternatives") or []:
            if isinstance(branch, dict) and branch.get("events"):
                branch.pop("slots", None)
        compact = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))
        if len(compact) <= max_chars:
            return compact
        if cleaned.get("alternatives"):
            cleaned["omitted_alternatives"] = len(cleaned.pop("alternatives"))
            compact = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))

    return _truncate_head_tail(compact, max_chars)


def _extract_message_text(obj: Any) -> str:
    if obj is None:
        return ""
    if isinstance(obj, str):
        return obj
    content = getattr(obj, "content", None)
    if isinstance(content, str):
        base = content
    elif isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        base = "".join(parts)
    else:
        base = str(obj)
    tool_calls = getattr(obj, "tool_calls", None)
    if tool_calls:
        try:
            base += json.dumps(tool_calls, ensure_ascii=False)
        except Exception:
            base += str(tool_calls)
    return base


def estimate_tokens(text_or_messages: Any) -> int:
    """按 CJK 与非 CJK 比例近似估算 token 数（供网关不返回 usage 时兜底）。"""
    if isinstance(text_or_messages, (list, tuple)):
        text = "\n".join(_extract_message_text(m) for m in text_or_messages)
    else:
        text = _extract_message_text(text_or_messages)
    if not text:
        return 0
    cjk_count = len(_CJK_RE.findall(text))
    non_cjk = max(0, len(text) - cjk_count)
    return max(1, cjk_count + (non_cjk + 3) // 4)


def _cached_tokens(value: Any) -> int:
    """Read a provider-reported cache count. Purely informational, so anything odd reads as 0."""
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


@dataclass
class TokenBudget:
    """Run 级程序化 token 成本控制器，防止长循环或重试导致账单失控。"""

    max_total_tokens: int = 524288
    reserve_for_synthesis: int = 3000
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_calls: int = 0
    # Input tokens served from the provider's prompt cache, as reported by the model.
    # It measures whether the cache-friendly prompt layout actually hits; it cannot make it hit.
    cached_tokens: int = 0

    def record_llm_call(
        self,
        ai_msg: Any,
        input_messages: list[BaseMessage] | None = None,
    ) -> int:
        prompt = 0
        completion = 0
        total = 0
        cached = 0
        cache_reported = False

        usage = getattr(ai_msg, "usage_metadata", None)
        if isinstance(usage, dict):
            prompt = int(usage.get("input_tokens") or 0)
            completion = int(usage.get("output_tokens") or 0)
            total = int(usage.get("total_tokens") or (prompt + completion))
            input_details = usage.get("input_token_details")
            if isinstance(input_details, dict) and "cache_read" in input_details:
                cached = _cached_tokens(input_details.get("cache_read"))
                cache_reported = True

        if total <= 0 or not cache_reported:
            resp_meta = getattr(ai_msg, "response_metadata", None)
            if isinstance(resp_meta, dict):
                token_usage = resp_meta.get("token_usage") or resp_meta.get("usage")
                if isinstance(token_usage, dict):
                    if total <= 0:
                        prompt = int(token_usage.get("prompt_tokens") or token_usage.get("input_tokens") or 0)
                        completion = int(token_usage.get("completion_tokens") or token_usage.get("output_tokens") or 0)
                        total = int(token_usage.get("total_tokens") or (prompt + completion))
                    if not cache_reported:
                        prompt_details = token_usage.get("prompt_tokens_details")
                        if isinstance(prompt_details, dict):
                            cached = _cached_tokens(
                                prompt_details.get("cached_tokens")
                            ) or _cached_tokens(prompt_details.get("cache_read_tokens"))
                        if cached <= 0:
                            cached = _cached_tokens(
                                token_usage.get("prompt_cache_hit_tokens")
                            ) or _cached_tokens(token_usage.get("cached_tokens"))

        if total <= 0:
            prompt = estimate_tokens(input_messages or [])
            completion = estimate_tokens(ai_msg)
            total = prompt + completion
            self.estimated_calls += 1

        self.prompt_tokens += max(0, prompt)
        self.completion_tokens += max(0, completion)
        self.total_tokens += max(0, total)
        self.cached_tokens += max(0, cached)
        return total

    def can_continue_loop(self) -> bool:
        if self.max_total_tokens <= 0:
            return True
        loop_ceiling = max(0, self.max_total_tokens - max(0, self.reserve_for_synthesis))
        return self.total_tokens < loop_ceiling

    def can_synthesize(self) -> bool:
        if self.max_total_tokens <= 0:
            return True
        return self.total_tokens < self.max_total_tokens

    @property
    def remaining_tokens(self) -> int:
        if self.max_total_tokens <= 0:
            return 0
        return max(0, self.max_total_tokens - self.total_tokens)

    def usage_summary(self) -> dict[str, int]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "max_total_tokens": self.max_total_tokens,
            "remaining_tokens": self.remaining_tokens,
            "estimated_calls": self.estimated_calls,
            "cached_tokens": self.cached_tokens,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_total_tokens": self.max_total_tokens,
            "reserve_for_synthesis": self.reserve_for_synthesis,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "estimated_calls": self.estimated_calls,
            "cached_tokens": self.cached_tokens,
        }

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any] | None,
        *,
        default_max_total_tokens: int = 524288,
    ) -> "TokenBudget":
        if not isinstance(data, dict) or not data:
            return cls(max_total_tokens=default_max_total_tokens)

        def _int(key: str, fallback: int) -> int:
            # ``or`` would rewrite an explicit 0 into the fallback: max_total_tokens=0 means
            # "no budget limit" and reserve_for_synthesis=0 means "no synthesis reserve",
            # so only a missing or None value may fall back.
            raw = data.get(key)
            if raw is None:
                return fallback
            try:
                return int(raw)
            except (TypeError, ValueError):
                return fallback

        return cls(
            max_total_tokens=_int("max_total_tokens", default_max_total_tokens),
            reserve_for_synthesis=_int("reserve_for_synthesis", 3000),
            prompt_tokens=_int("prompt_tokens", 0),
            completion_tokens=_int("completion_tokens", 0),
            total_tokens=_int("total_tokens", 0),
            estimated_calls=_int("estimated_calls", 0),
            cached_tokens=_int("cached_tokens", 0),
        )


def _event_fingerprint(item: dict[str, Any]) -> str:
    ev_id = item.get("id")
    if ev_id is None:
        ev_id = item.get("event_id")
    if ev_id is not None and str(ev_id).strip():
        return f"event:id:{ev_id}"
    name = str(item.get("name") or "").strip().lower()
    if name:
        return f"event:name:{name}"
    return ""


def observation_event_id(item: dict[str, Any]) -> int | None:
    # Search tools use id; itinerary slots use event_id.
    value = item.get("event_id", item.get("id"))
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 19:
        value = int(value)
    return value if type(value) is int and value > 0 else None


def iter_observation_events(data: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield every event dict inside one tool observation, across all shapes tools return them in.

    Single place that knows where events live in a tool result (list tools, city overview, ToT
    itinerary). Convergence tracking, output grounding, partial-result assembly and compression all
    read through it, so a new result shape only has to be registered here once.
    """
    for list_key in ("items", "urgent"):
        arr = data.get(list_key)
        if isinstance(arr, list):
            for item in arr:
                if isinstance(item, dict):
                    yield item

    weekends = data.get("weekends")
    if isinstance(weekends, list):
        for wk in weekends:
            if isinstance(wk, dict) and isinstance(wk.get("sample_items"), list):
                for item in wk["sample_items"]:
                    if isinstance(item, dict):
                        yield item

    # New plans carry slot records on every branch; older alternatives have only titles.
    alternatives = data.get("alternatives")
    for branch in [data.get("best_branch"), *(alternatives if isinstance(alternatives, list) else [])]:
        if not isinstance(branch, dict):
            continue
        if branch.get("slots"):
            yield from (slot for slot in branch["slots"] if isinstance(slot, dict))
            continue
        for name in branch.get("events") or []:
            if isinstance(name, str) and name.strip():
                yield {"name": name}


def extract_observation_fingerprints(
    tool_name: str,
    raw_output: str,
    ok: bool,
) -> set[str]:
    """从单次工具输出中抽取增量信息指纹，用于判断步骤是否产生了实质性新进展。"""
    if not ok or not raw_output:
        return set()
    try:
        data = json.loads(raw_output)
    except Exception:
        return set()
    if not isinstance(data, dict):
        return set()
    if data.get("error") or data.get("policy_denied") or data.get("rejected_by_user"):
        return set()

    fps: set[str] = set()
    for item in iter_observation_events(data):
        fp = _event_fingerprint(item)
        if fp:
            fps.add(fp)

    if tool_name == "get_weekend_weather" and data.get("available"):
        city = str(data.get("city") or "").strip()
        tw = data.get("this_weekend") if isinstance(data.get("this_weekend"), dict) else {}
        summary = str(tw.get("summary") or "").strip()
        days_keys = ",".join(sorted(data.get("days").keys())) if isinstance(data.get("days"), dict) else ""
        fps.add(f"weather:{city}:{summary}:{days_keys}")

    if tool_name == "get_city_overview":
        total_active = int(data.get("total_active") or 0)
        if total_active > 0:
            city = str(data.get("city") or "").strip()
            fps.add(f"overview:{city}:{total_active}")

    if tool_name in ("trigger_city_crawl", "send_weekend_digest"):
        city = str(data.get("city") or "").strip()
        dry_run = bool(data.get("dry_run"))
        msg = str(data.get("message") or "").strip()
        fps.add(f"task:{tool_name}:{city}:{dry_run}:{msg}")

    if tool_name == "run_python_analysis" and data.get("ok"):
        # 沙箱结果不含活动列表：以计算结果本身作为「新信息」指纹，重复同一计算才算无进展
        try:
            result_key = json.dumps(
                data.get("result"), ensure_ascii=False, sort_keys=True, default=str
            )
        except Exception:
            result_key = ""
        if result_key:
            digest = hashlib.sha256(result_key.encode("utf-8")).hexdigest()[:16]
            fps.add(f"analysis:{digest}")

    if tool_name == "handoff_to_agent" and data.get("handoff"):
        fps.add(f"handoff:{str(data.get('target_agent') or '').strip().lower()}")

    return fps


@dataclass
class ConvergenceTracker:
    """轻量收敛状态跟踪器：记录已知信息指纹、无进展连击次数与近期思考文本。

    Failed steps are counted separately from no-progress steps: a failed tool call is an
    error the model may legitimately retry with corrected arguments, so treating it as
    "no new information" would cut the loop off before it can recover. The separate
    ``failed_streak`` still bounds that retrying.
    """

    known_fingerprints: list[str] = field(default_factory=list)
    no_progress_streak: int = 0
    recent_thoughts: list[str] = field(default_factory=list)
    failed_streak: int = 0

    def record_step(
        self,
        thought: str,
        step_observations: list[tuple[str, str, bool]],
    ) -> int:
        known_set = set(self.known_fingerprints)
        step_fps: set[str] = set()
        any_failed = False
        for tool_name, raw_output, ok in step_observations:
            if not ok:
                any_failed = True
            step_fps |= extract_observation_fingerprints(tool_name, raw_output, ok)

        new_fps = sorted(step_fps - known_set)
        if new_fps:
            self.known_fingerprints.extend(new_fps)
            self.no_progress_streak = 0
            self.failed_streak = 0
        elif any_failed:
            # A failed attempt is not evidence of spinning; the model may fix its args
            # and retry. Only repeated failures with nothing new are a dead end.
            self.failed_streak += 1
        else:
            self.no_progress_streak += 1

        norm_thought = _WHITESPACE_RE.sub(" ", (thought or "").strip().lower())
        if norm_thought:
            self.recent_thoughts.append(norm_thought)
            if len(self.recent_thoughts) > 4:
                self.recent_thoughts = self.recent_thoughts[-4:]

        return len(new_fps)

    def to_dict(self) -> dict[str, Any]:
        return {
            "known_fingerprints": list(self.known_fingerprints),
            "no_progress_streak": self.no_progress_streak,
            "recent_thoughts": list(self.recent_thoughts),
            "failed_streak": self.failed_streak,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ConvergenceTracker":
        if not isinstance(data, dict) or not data:
            return cls()
        return cls(
            known_fingerprints=list(data.get("known_fingerprints") or []),
            no_progress_streak=int(data.get("no_progress_streak") or 0),
            recent_thoughts=list(data.get("recent_thoughts") or []),
            failed_streak=int(data.get("failed_streak") or 0),
        )


@dataclass(frozen=True)
class ConvergenceResult:
    is_converging: bool
    reason: str = ""


def is_converging(
    tracker: ConvergenceTracker,
    max_no_progress_steps: int = 2,
    thought_similarity_threshold: float = 0.88,
    max_failed_steps: int = 3,
) -> ConvergenceResult:
    """判断循环是否仍在有效收敛：连续无新增信息或高度重复空转则返回 False 触发提前退出。

    Failures get their own, looser budget (``max_failed_steps``): a single failed tool call
    is usually a bad argument the model can correct, so it must not stop the loop the way a
    genuinely redundant step does. Only repeated failures with nothing new are a dead end.
    """
    if max_no_progress_steps > 0 and tracker.no_progress_streak >= max_no_progress_steps:
        return ConvergenceResult(
            is_converging=False,
            reason=f"连续 {tracker.no_progress_streak} 轮未获取到新的有效信息，提前收敛并基于已有结果作答。",
        )

    if max_failed_steps > 0 and tracker.failed_streak >= max_failed_steps:
        return ConvergenceResult(
            is_converging=False,
            reason=f"连续 {tracker.failed_streak} 轮工具调用失败且无新增信息，停止重试并基于已有结果作答。",
        )

    if tracker.no_progress_streak >= 1 and len(tracker.recent_thoughts) >= 2:
        prev, curr = tracker.recent_thoughts[-2], tracker.recent_thoughts[-1]
        if prev and curr:
            ratio = SequenceMatcher(None, prev, curr).ratio()
            if ratio >= thought_similarity_threshold:
                return ConvergenceResult(
                    is_converging=False,
                    reason="相邻轮次推理语义高度重复且无新增有效信息，提前收敛退出循环。",
                )

    return ConvergenceResult(is_converging=True, reason="")


def build_partial_result(
    observations: list[str],
    draft_text: str = "",
    reason: str = "",
) -> AgentStructuredAnswer:
    """无需再次调用 LLM，直接从已有工具结果中确定性组装部分可用成果（partial_result）。"""
    from .guardrails import redact_secrets, sanitize_structured_answer

    recs: list[RecommendedEvent] = []
    seen_events: set[int | str] = set()
    weather_tip: str | None = None
    action_notes: list[str] = []

    def _add_event(item: dict[str, Any]) -> None:
        if len(recs) >= 4:
            return
        name = str(item.get("name") or "").strip()
        if not name:
            return
        event_id = observation_event_id(item)
        key = event_id or name.casefold()
        if key in seen_events:
            return
        seen_events.add(key)
        reason_text = (
            str(item.get("ai_comment") or "").strip()
            or str(item.get("slot") or "").strip()
            or "已检索到的相关周末活动"
        )
        recs.append(RecommendedEvent(event_id=event_id, name=name, reason=reason_text))

    for raw in observations:
        try:
            data = json.loads(raw)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue

        for item in iter_observation_events(data):
            _add_event(item)

        if weather_tip is None:
            tw = data.get("this_weekend")
            if isinstance(tw, dict) and tw.get("summary"):
                weather_tip = str(tw["summary"]).strip()
            elif data.get("weather_tip"):
                weather_tip = str(data["weather_tip"]).strip()
            elif data.get("weather_summary"):
                weather_tip = str(data["weather_summary"]).strip()

        if data.get("ok") and isinstance(data.get("message"), str) and data["message"].strip():
            msg_txt = data["message"].strip()
            tags: list[str] = []
            city_val = str(data.get("city") or "").strip()
            if city_val:
                tags.append(city_val)
            if "dry_run" in data:
                tags.append("试跑" if data.get("dry_run") else "正式")
            note = f"{msg_txt}（{' · '.join(tags)}）" if tags else msg_txt
            if note not in action_notes:
                action_notes.append(note)

    parts: list[str] = []
    clean_reason = (reason or "").strip()
    if clean_reason:
        parts.append(clean_reason)

    clean_draft = (draft_text or "").strip()
    if clean_draft:
        parts.append(clean_draft)

    if action_notes:
        parts.extend(action_notes)

    if recs and weather_tip:
        parts.append(f"已为你整理检索到的 {len(recs)} 项活动和周末天气提示。")
    elif recs:
        parts.append(f"已为你整理检索到的 {len(recs)} 项参考活动。")
    elif weather_tip:
        parts.append(f"已获取周末天气信息：{weather_tip}")
    elif not parts:
        parts.append("本轮检索提前结束，暂未收集到完整活动数据，建议稍后重试或换个条件。")

    summary, _ = redact_secrets(" ".join(parts))
    raw_answer = AgentStructuredAnswer(
        summary=summary,
        recommendations=recs,
        weather_tip=weather_tip,
        follow_up_questions=(
            ["换个关键词或城区再试试？"] if (not recs and not action_notes) else []
        ),
    )
    sanitized, _ = sanitize_structured_answer(raw_answer, observations)
    return sanitized
