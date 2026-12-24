from __future__ import annotations

import json
import re
from decimal import Decimal, ROUND_DOWN
from typing import Any

from ..location import CITY_DISTRICTS, _strip_district_suffix
from ..memory import GENRE_RULES

_EVENT_TOOLS = {"search_events", "semantic_search_events", "get_city_overview", "plan_weekend_combo", "plan_tot_itinerary"}
_PARTY = re.compile(r"(?<!\d)([1-9]\d?|[一二两三四五六七八九十])个?人(?!均)")
_AMOUNT = re.compile(
    r"(?:预算(?:上限)?|总共|合计|一共|人均|每人|每场|单场|每张|单张|不超过|最多|控制在|至多)"
    r"(?:预算|门票|总计|改成|改为|调整到|提高到|不超过|最多|只能|上限|为|是|在|到|:|：|￥|¥)*"
    r"(?P<amount>\d{1,6}(?:\.\d{1,2})?)(?![\d.个人场天日月号点])"
    r"|(?<![\d.])(?P<cap>\d{1,6}(?:\.\d{1,2})?)元(?:以?内|以下)"
)
_PREFER = re.compile(r"(?:尽量|最好|优先|偏好|首选|倾向|希望|最好是)(?:选|在|找|去|是|能|安排在)?$")
_NEGATIVE = re.compile(r"(?:不要|不喜欢|排除|避开|不去|别去|不在|不想去|不选|不是|不想看|不看|别推)$")
_DAY = re.compile(r"(?:星期|周|礼拜)([六日天])")


def extract_requirements(text: str, city: str, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """Extract only explicit current-turn signals; a clarification or plan revision updates that turn."""
    result = dict(previous or {})
    hard = dict(result.get("hard", {}))
    prefer = dict(result.get("prefer", {}))
    text = re.sub(r"\s+", "", text).lower()

    def assign(key: str, value: Any, pos: int, end: int) -> None:
        before, after = text[:pos], text[end:]
        if _NEGATIVE.search(before):
            return
        soft = _PREFER.search(before) or after.startswith(("优先", "最好", "为主", "也行", "更好"))
        (prefer if soft else hard)[key] = value
        (hard if soft else prefer).pop(key, None)

    cities = [name for name in CITY_DISTRICTS if name in text]
    if len(cities) == 1 and cities[0] != hard.get("city"):
        hard["city"] = cities[0]
        hard.pop("district", None)
        prefer.pop("district", None)
    districts = []
    for district in CITY_DISTRICTS.get(hard.get("city", city), []):
        short = _strip_district_suffix(district)
        label = district if district in text else short
        if len(label) >= 2 and label in text and not _NEGATIVE.search(text[:text.index(label)]):
            districts.append((district, label))
    if len(districts) == 1 and len(cities) <= 1:
        district, label = districts[0]
        pos = text.index(label)
        assign("district", district, pos, pos + len(label))
    if re.search(r"不限城区|不限区域|全城都行|城区不限|区域不限", text):
        hard.pop("district", None)

    days = list(_DAY.finditer(text))
    if len(days) == 1 and not re.search(r"[上下](?:个)?(?:周|星期|礼拜)|周六[和或、/到至]日", text):
        match = days[0]
        assign("day", "sat" if match[1] == "六" else "sun", match.start(), match.end())
    elif len(days) > 1 or re.search(r"两天|两日|哪天都行", text):
        hard.pop("day", None)
    periods = [p for p in ("上午", "下午") if p in text]
    if len(periods) == 1 and "晚上" not in text:
        pos = text.index(periods[0])
        assign("period", periods[0], pos, pos + 2)

    free = re.search(r"免费|免票|不要钱|(?<!\d)0元", text)
    if re.search(r"不限票价|不限价格|不用免费|不必免费|不要求免费|免费[或和]收费|收费免费都", text):
        hard.pop("is_free", None)
    elif re.search(r"只(?:看|要|找)(?:收费|付费)|不要免费", text):
        hard["is_free"] = False
    elif free:
        assign("is_free", True, free.start(), free.end())
        if re.search(r"(?:付费|收费)也(?:行|可)|免费或\d", text):
            hard.pop("is_free", None)
            prefer["is_free"] = True

    party = _PARTY.search(text)
    if party:
        number = party[1].replace("两", "二")
        result["party_size"] = int(number) if number.isdigit() else "一二三四五六七八九十".index(number) + 1
    if re.search(r"预算不限|不限预算|取消预算", text):
        for key in ("max_budget", "ticket_limit"):
            hard.pop(key, None)
            prefer[key] = None
        result.pop("total_budget", None)
    for amount in _AMOUNT.finditer(text):
        if re.match(r"(?:元)?(?:起|以上|左右|上下|到|[-~～])", text[amount.end():]):
            continue
        value = float(amount["amount"] or amount["cap"])
        clause = re.split(r"[,，。；;]", text[:amount.end()])[-1]
        if re.search(r"每场|单场|每张|单张", clause):
            assign("ticket_limit", value, amount.start(), amount.end())
        else:
            assign("max_budget", value, amount.start(), amount.end())
            result.pop("total_budget", None)
            if "max_budget" in hard and result.get("party_size") and not re.search(r"人均|每人|一人", clause):
                result["total_budget"] = value
    if "total_budget" in result:
        per_person = Decimal(str(result["total_budget"])) / result["party_size"]
        hard["max_budget"] = float(per_person.quantize(Decimal("0.01"), rounding=ROUND_DOWN))

    # Descriptive signals are ranking hints, not proof of opening hours or venue suitability.
    topics = []
    for words in (*GENRE_RULES.values(), ("看展",), ("约会", "情侣"), ("亲子", "带娃"), ("安静", "不要太吵")):
        for word in words:
            if word in text and not _NEGATIVE.search(text[:text.index(word)]):
                topics.append("安静" if word == "不要太吵" else word)
                break
    if topics:
        prefer["topics"] = list(dict.fromkeys(topics))
    result.update(hard=hard, prefer=prefer)
    return result


def requirement_hint(requirements: dict[str, Any]) -> str:
    if not requirements.get("hard") and not requirements.get("prefer") and not requirements.get("party_size"):
        return ""
    return (
        "【本轮结构化需求】hard 为明确条件，prefer 只影响排序，可用备选。max_budget 是人均全程门票上限，"
        "ticket_limit 是单场上限，均已按人数折算，不要重复除。时段是建议排期，未查到实际场次时请说明需核实。\n"
        + json.dumps(requirements, ensure_ascii=False, separators=(",", ":"))
    )


def apply_requirements(name: str, args: dict[str, Any], requirements: dict[str, Any]) -> dict[str, Any]:
    """Bind before policy, deduplication and cache lookup. Never rewrite a write tool."""
    hard = requirements.get("hard", {})
    prefer = requirements.get("prefer", {})
    if name not in _EVENT_TOOLS:
        if name == "get_weekend_weather" and hard.get("city"):
            return {**args, "city": hard["city"]}
        return args
    bound = dict(args)
    for key in ("city", "district", "day", "is_free", "max_budget", "ticket_limit", "period"):
        if key in hard:
            bound[key] = hard[key]
        elif key in prefer:
            bound.pop(key, None)
    if prefer.get("district"):
        bound["prefer_district"] = prefer["district"]
    if prefer.get("is_free"):
        bound["prefer_free"] = True
    topics = prefer.get("topics", [])
    if name.startswith("plan_"):
        if name == "plan_tot_itinerary":
            if "室内" in topics:
                bound["prefer_indoor"] = True
            if topics and not bound.get("theme"):
                bound["theme"] = " ".join(topics)
        if "ticket_limit" in hard and "max_budget" not in hard:
            bound.pop("max_budget", None)
    else:
        bound.pop("period", None)
        ticket_limit = bound.pop("ticket_limit", None)
        if ticket_limit is not None:
            bound["max_budget"] = min(ticket_limit, hard.get("max_budget", ticket_limit))
        if name == "semantic_search_events":
            query = str(bound.get("query") or "")
            hints = [*topics, prefer.get("district"), "免费" if prefer.get("is_free") else None]
            bound["query"] = " ".join([query, *(s for s in hints if s and s not in query)]).strip()
    return bound
