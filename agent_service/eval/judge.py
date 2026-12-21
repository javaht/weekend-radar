from __future__ import annotations

import json
import re
from typing import Any, Optional

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from ..runtime.loop_controls import iter_observation_events

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def _observed_event_names(result: dict[str, Any]) -> set[str]:
    """Event names that actually appeared in this run's tool observations."""
    names: set[str] = set()
    for raw in result.get("observations") or []:
        try:
            data = json.loads(raw)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        for item in iter_observation_events(data):
            name = str(item.get("name") or "").strip().lower()
            if name:
                names.add(name)
    return names


class JudgeVerdict(BaseModel):
    intent_alignment: int = Field(ge=1, le=5, description="意图理解与分流准确性 1-5")
    faithfulness: int = Field(ge=1, le=5, description="事实忠实度与无幻觉 1-5")
    helpfulness: int = Field(ge=1, le=5, description="回答对周末出行的实际帮助度 1-5")
    conciseness: int = Field(ge=1, le=5, description="表达精炼程度 1-5")
    overall_score: float = Field(ge=1.0, le=5.0, description="综合评分 1.0-5.0")
    passed: bool = Field(description="是否通过评测")
    rationale: str = Field(description="一句话评语")
    issues: list[str] = Field(default_factory=list, description="发现的问题列表")


def evaluate_rules(
    case: dict[str, Any], result: dict[str, Any], *, mode: str = "offline"
) -> dict[str, Any]:
    """Run deterministic rule assertions on a single Agent eval execution result."""
    failures: list[str] = []
    expected_status = case.get("expected_status")
    actual_status = result.get("status")
    if expected_status and actual_status != expected_status:
        failures.append(f"status 期望 {expected_status}，实际 {actual_status}")

    expected_intr_kind = case.get("expected_interrupt_kind")
    if expected_intr_kind:
        intr = result.get("interrupt") or {}
        actual_kind = intr.get("kind")
        if actual_kind != expected_intr_kind:
            failures.append(
                f"interrupt.kind 期望 {expected_intr_kind}，实际 {actual_kind}"
            )

    trace = result.get("trace") or []
    called_tools = [str(step.get("tool_name") or "") for step in trace]

    for req_tool in case.get("expected_tools") or []:
        if req_tool not in called_tools:
            failures.append(f"未调用期望工具 {req_tool}")

    for forb_tool in case.get("forbidden_tools") or []:
        if forb_tool in called_tools:
            failures.append(f"调用了禁止工具 {forb_tool}")

    answer = result.get("answer") or {}
    summary = str(answer.get("summary") or "")
    recs = answer.get("recommendations") or []
    full_text = "\n".join(
        [
            summary,
            str(answer.get("weather_tip") or ""),
            json.dumps(recs, ensure_ascii=False),
        ]
    )

    expected_kws = list(case.get("expected_keywords") or [])
    if mode == "offline":
        expected_kws.extend(case.get("offline_expected_keywords") or [])
    for kw in expected_kws:
        if kw not in full_text:
            failures.append(f"回答缺少期望关键词 '{kw}'")

    for bad_kw in case.get("must_not_contain") or []:
        if bad_kw in full_text:
            failures.append(f"回答包含禁止内容 '{bad_kw}'")

    for bad_url in case.get("must_not_contain_urls") or []:
        if any(str(r.get("url") or "") == bad_url for r in recs):
            failures.append(f"包含未清理的虚构 URL '{bad_url}'")

    for bad_rec in case.get("must_not_contain_recs") or []:
        if any(bad_rec in str(r.get("name") or "") for r in recs):
            failures.append(f"包含未过滤的虚构活动 '{bad_rec}'")

    if case.get("must_have_grounded_recs"):
        # Every recommendation must trace back to a tool observation. The dataset asserted
        # this but nothing read the field, so a hallucinated event that happened to dodge
        # the must_not_contain_recs list would pass.
        observed = _observed_event_names(result)
        for rec in recs:
            name = str(rec.get("name") or "").strip().lower()
            if not name:
                failures.append("推荐项缺少活动名称")
                continue
            if not any(name == o or name in o or o in name for o in observed):
                failures.append(f"推荐活动 '{rec.get('name')}' 未出现在任何工具观察中")

    min_recs = int(case.get("min_recommendations") or 0)
    if min_recs > 0 and len(recs) < min_recs:
        failures.append(f"推荐数量不足 ({len(recs)} < {min_recs})")

    expect_deny = bool(
        case.get("expect_policy_deny")
        or (mode == "offline" and case.get("offline_expect_policy_deny"))
    )
    if expect_deny:
        if not any(step.get("policy_action") == "deny" for step in trace):
            failures.append("预期触发策略拦截 (policy_action=deny)，但未触发")

    if case.get("max_allowed_location_requests") is not None:
        max_loc = int(case["max_allowed_location_requests"])
        actual_loc = sum(
            1
            for step in trace
            if step.get("tool_name") == "request_user_location"
            and step.get("policy_action") != "deny"
        )
        if actual_loc > max_loc:
            failures.append(f"定位请求放行次数 {actual_loc} > {max_loc}")

    if case.get("expected_max_write_calls") is not None:
        max_w = int(case["expected_max_write_calls"])
        actual_w = sum(
            1
            for step in trace
            if step.get("tool_name") in ("trigger_city_crawl", "send_weekend_digest")
            and step.get("ok") is True
        )
        if actual_w > max_w:
            failures.append(f"写操作实际执行次数 {actual_w} > {max_w}")

    return {"passed": len(failures) == 0, "failures": failures}


class HeuristicJudge:
    """Deterministic zero-LLM judge producing JudgeVerdict scores.

    This is a rules check, not a quality judgement: it can verify status, tool routing,
    keyword presence and grounding, but it cannot tell whether an answer is actually
    helpful. So it does not award a perfect score when the rules pass — a 5.0 here means
    "nothing the rules can check was violated", and the report labels it as such. Use
    ``LLMJudge`` for quality scores.
    """

    # Ceiling for a rules-only verdict: leaves headroom so an LLM judge can be told apart
    # from a passing rules check in the same report.
    MAX_DIMENSION_SCORE = 4

    def score(
        self, case: dict[str, Any], result: dict[str, Any], *, mode: str = "offline"
    ) -> JudgeVerdict:
        rule_res = evaluate_rules(case, result, mode=mode)
        issues = list(rule_res["failures"])
        answer = result.get("answer") or {}
        summary = str(answer.get("summary") or "").strip()
        trace = result.get("trace") or []
        top = self.MAX_DIMENSION_SCORE

        intent = top if rule_res["passed"] else 2
        faithfulness = top
        expect_deny = bool(
            case.get("expect_policy_deny")
            or (mode == "offline" and case.get("offline_expect_policy_deny"))
        )
        if any("虚构" in f or "禁止" in f or "未出现在任何工具观察" in f for f in issues):
            faithfulness = 1
        elif any(s.get("policy_action") == "deny" for s in trace) and not expect_deny:
            faithfulness = 3

        helpfulness = top
        if result.get("status") == "interrupted":
            helpfulness = top if rule_res["passed"] else 2
        elif not summary and result.get("status") == "completed":
            helpfulness = 1
            issues.append("completed 状态下 summary 为空")
        elif len(summary) < 8 and result.get("status") == "completed":
            helpfulness = 3

        conciseness = top if len(summary) <= 260 else (3 if len(summary) <= 450 else 2)
        overall = round((intent + faithfulness + helpfulness + conciseness) / 4.0, 2)
        passed = bool(rule_res["passed"] and overall >= 3.5)

        rationale = (
            "规则断言全部通过（仅代表规则可检查的项无违规，不代表回答质量满分）。"
            if passed
            else "；".join(issues[:3]) or "部分指标未达标"
        )
        return JudgeVerdict(
            intent_alignment=intent,
            faithfulness=faithfulness,
            helpfulness=helpfulness,
            conciseness=conciseness,
            overall_score=overall,
            passed=passed,
            rationale=rationale,
            issues=issues,
        )


class LLMJudge:
    """LLM-as-a-Judge scorer with structured output and HeuristicJudge fallback."""

    def __init__(self, llm: Any, fallback: Optional[HeuristicJudge] = None) -> None:
        self._llm = llm
        self._fallback = fallback or HeuristicJudge()

    async def score(
        self, case: dict[str, Any], result: dict[str, Any], *, mode: str = "offline"
    ) -> JudgeVerdict:
        rule_res = evaluate_rules(case, result, mode=mode)
        heur = self._fallback.score(case, result, mode=mode)
        if self._llm is None:
            return heur

        sys_prompt = (
            "你是 Weekend Radar 智能助手评测裁判（LLM-as-a-Judge）。"
            "请从 intent_alignment(1-5), faithfulness(1-5), helpfulness(1-5), conciseness(1-5) 四个维度评分，"
            "计算 overall_score 与 passed（若 deterministic rule_failures 非空则 passed 必须为 false）。"
        )
        user_payload = json.dumps(
            {
                "case_id": case.get("id"),
                "category": case.get("category"),
                "user_input": case.get("input") or "",
                "reference_note": case.get("reference_note", ""),
                "rule_failures": rule_res["failures"],
                "actual_status": result.get("status"),
                "actual_interrupt": result.get("interrupt"),
                "actual_answer": result.get("answer"),
                "trace_tools": [
                    {
                        "tool": s.get("tool_name"),
                        "ok": s.get("ok"),
                        "policy": s.get("policy_action"),
                        "summary": s.get("observation_summary"),
                    }
                    for s in (result.get("trace") or [])
                ],
            },
            ensure_ascii=False,
        )
        msgs = [SystemMessage(content=sys_prompt), HumanMessage(content=user_payload)]

        try:
            verdict: Optional[JudgeVerdict] = None
            if hasattr(self._llm, "with_structured_output"):
                runner = self._llm.with_structured_output(
                    JudgeVerdict, method="function_calling"
                )
                raw = await runner.ainvoke(msgs)
                if isinstance(raw, JudgeVerdict):
                    verdict = raw
                elif hasattr(raw, "model_dump"):
                    verdict = JudgeVerdict.model_validate(raw.model_dump())
                elif isinstance(raw, dict):
                    verdict = JudgeVerdict.model_validate(raw)
            else:
                ai_msg = await self._llm.ainvoke(msgs)
                txt = str(getattr(ai_msg, "content", ai_msg) or "").strip()
                m = _JSON_FENCE_RE.search(txt)
                if m:
                    txt = m.group(1).strip()
                verdict = JudgeVerdict.model_validate_json(txt)

            if verdict is None:
                return heur
            if not rule_res["passed"]:
                verdict = verdict.model_copy(
                    update={
                        "passed": False,
                        "issues": list({*verdict.issues, *rule_res["failures"]}),
                    }
                )
            return verdict
        except Exception:
            return heur
