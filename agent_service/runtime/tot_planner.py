from __future__ import annotations

import json
import logging
import re
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Optional

from langchain_core.messages import HumanMessage, SystemMessage

from ..location import _strip_district_suffix

logger = logging.getLogger(__name__)

_OUTDOOR_KEYWORDS = ("户外", "露营", "草坪", "徒步", "公园", "郊游", "马拉松", "骑行", "跑步", "室外")
_INDOOR_KEYWORDS = ("室内", "美术馆", "博物馆", "科技馆", "展厅", "剧场", "livehouse", "沙龙", "会议", "商场")
# No bare "-" here: weather summaries carry dates ("2026-12-21 晴 5~10℃"), so a hyphen
# keyword made every sunny day look adverse and pushed all routes indoors.
_ADVERSE_WEATHER_KEYWORDS = ("雨", "雪", "大风", "寒潮", "暴雨", "大雨", "中雨", "阵雨", "低温")

_THEME_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("exhibition", ("看展", "展览", "美术馆", "艺术展", "画展", "摄影展", "博物馆", "博物院", "特展", "文物", "文博", "展")),
    ("market", ("市集", "集市", "逛街", "跳蚤市场", "文创", "夜市")),
    ("anime", ("漫展", "二次元", "同人", "动漫", "cos", "only")),
    ("music", ("音乐", "演唱会", "livehouse", "乐队", "音乐节", "演出", "音乐会")),
    ("comedy", ("脱口秀", "喜剧", "相声", "单口", "open mic")),
    ("theater", ("话剧", "戏剧", "音乐剧", "舞台剧", "歌剧", "舞剧", "戏曲")),
    ("family", ("亲子", "儿童", "遛娃", "带娃", "恐龙", "海洋馆", "家庭")),
    ("tech", ("科技", "ai", "开发者", "黑客松", "开源", "沙龙", "峰会", "技术")),
    ("outdoor", ("户外", "徒步", "露营", "公园", "赏花", "跑步", "骑行", "郊游")),
    ("boardgame", ("桌游", "卡牌", "宝可梦", "ptcg", "剧本杀", "密室")),
)

_THEME_STOPWORDS = frozenset({
    "周末", "周六", "周日", "周五", "全天", "半天", "上午", "下午", "晚上",
    "顺路", "行程", "路线", "规划", "推荐", "活动", "优先", "帮我", "一下",
    "安排", "适合", "想去", "我想", "看看", "逛逛",
    "北京", "上海", "广州", "深圳", "杭州", "成都", "南京", "武汉",
    "西安", "苏州", "重庆", "天津", "长沙",
})


def _extract_theme_targets(theme: str) -> list[tuple[str, tuple[str, ...]]]:
    text = re.sub(r"\s+", " ", str(theme or "")).strip().lower()
    if not text:
        return []
    targets: list[tuple[str, tuple[str, ...]]] = []
    for gname, kws in _THEME_GROUPS:
        if any(kw in text for kw in kws):
            targets.append((gname, kws))
    if not targets:
        cleaned = text
        for sw in _THEME_STOPWORDS:
            cleaned = cleaned.replace(sw, " ")
        tokens = [
            tok
            for tok in re.split(r"[\s,，。、；;：:/+|]+", cleaned)
            if len(tok) >= 2 and tok not in _THEME_STOPWORDS
        ]
        for tok in dict.fromkeys(tokens):
            targets.append((f"kw:{tok}", (tok,)))
    return targets


def _build_event_blob(raw: dict[str, Any], norm: dict[str, Any]) -> str:
    return " ".join(
        str(x or "")
        for x in (
            norm.get("name"),
            norm.get("venue"),
            norm.get("category"),
            raw.get("genre"),
            raw.get("vibe_tags"),
            raw.get("ai_comment"),
            raw.get("note"),
        )
    ).lower()


def _matched_theme_targets(
    blob: str, targets: list[tuple[str, tuple[str, ...]]]
) -> set[str]:
    if not targets or not blob:
        return set()
    return {
        gname for gname, kws in targets if any(kw in blob for kw in kws)
    }


def _infer_indoor(ev: dict[str, Any]) -> bool:
    """Whether an event is indoors.

    An event with no indoor or outdoor signal is treated as **outdoor** (unknown), not
    indoor. Defaulting to indoor made every unlabelled event score full marks on the
    weather axis, so a rainy-day route could be filled with events whose venue type was
    never established. Callers that need a tri-state should read ``ev["indoor"]`` for the
    explicit case and treat the inferred default as unknown.
    """
    raw = ev.get("indoor")
    if isinstance(raw, bool):
        return raw
    blob = " ".join(
        str(ev.get(k) or "")
        for k in ("name", "venue", "vibe_tags", "ai_comment", "category", "note")
    ).lower()
    if any(k in blob for k in _OUTDOOR_KEYWORDS) and "室内" not in blob:
        return False
    if any(k in blob for k in _INDOOR_KEYWORDS):
        return True
    return False


_AMOUNT = r"[¥￥]?(\d{1,9}(?:\.\d{1,2})?)元?"
_TICKET_PRICE = re.compile(rf"(?:门票|票价)?[:：]?{_AMOUNT}(?:[-~～至—]{_AMOUNT})?(?:/人)?")


def _ticket_price(price: str, free_flag: Any) -> tuple[Optional[bool], Optional[int]]:
    """Return free/paid/unknown and a defensible per-person upper bound in fen."""
    flag = bool(free_flag) if free_flag in (True, False) else None
    text = re.sub(r"\s+", "", price)
    match = _TICKET_PRICE.fullmatch(text)
    if match:
        amounts = [int(Decimal(v) * 100) for v in match.groups() if v]
        if min(amounts) == 0 < max(amounts):
            return None, None
        cost = max(amounts)
    elif text in ("免费", "免票", "免费入场", "免费预约"):
        cost = 0
    else:
        # A lower bound (e.g. ¥80起) is not enough to guarantee a maximum budget.
        if flag is True and re.search(r"[¥￥]\d|\d(?:元|起)|收费|付费", text):
            return None, None
        lower = re.fullmatch(rf"{_AMOUNT}起", text)
        if flag is None and (text in ("收费", "付费", "收费（待核实）") or (lower and Decimal(lower[1]) > 0)):
            flag = False
        return flag, 0 if flag else None
    if flag is not None and flag != (cost == 0):
        return None, None
    return cost == 0, cost


def _is_adverse_weather(weather_summary: str) -> bool:
    text = (weather_summary or "").strip()
    if not text:
        return False
    return any(k in text for k in _ADVERSE_WEATHER_KEYWORDS)


def _norm_event(raw: dict[str, Any], idx: int) -> dict[str, Any]:
    raw_id = raw.get("id") if raw.get("id") is not None else raw.get("event_id")
    eid = int(raw_id) if raw_id is not None and str(raw_id).isdigit() else -(idx + 1)
    sd = str(raw.get("start_date") or "").strip()
    ed = str(raw.get("end_date") or "").strip()
    if not sd:
        # RetrievedEvent serializes the two dates as a single ISO span.
        sd, _, span_end = str(raw.get("date") or "").partition("~")
        sd, ed = sd.strip(), ed or span_end.strip()
    ed = ed or sd
    raw_price = raw.get("price")
    if raw_price in (None, ""):
        raw_price = raw.get("price_text")
    price = str(raw_price if raw_price is not None else "").strip()
    is_free, cost = _ticket_price(price, raw.get("is_free"))
    if not price and is_free:
        price = "免费"
    return {
        "id": raw_id,
        "event_id": eid,
        "start_date": sd,
        "end_date": ed,
        "_cost": cost,
        "name": str(raw.get("name") or "").strip(),
        "district": str(raw.get("district") or "").strip(),
        "venue": str(raw.get("venue") or "").strip(),
        "date": sd if sd == ed else f"{sd}~{ed}",
        "price": price or "待核实",
        "genre": str(raw.get("genre") or ""),
        "is_free": is_free,
        "category": str(raw.get("category") or "other").strip() or "other",
        "indoor": _infer_indoor(raw),
        "url": str(raw.get("url") or "").strip(),
    }


def ticket_total_upper_yuan(events: list[dict[str, Any]]) -> Optional[float]:
    costs = [ev["_cost"] for ev in events]
    return None if None in costs else sum(costs) / 100


def public_itinerary_event(ev: dict[str, Any]) -> dict[str, Any]:
    """Keep the source ID; the fallback used for internal scoring is not a real ID."""
    item = ev.copy()
    item.pop("_cost")
    if item["event_id"] < 0:
        item.pop("event_id")
    return item


def _load_nearby_pairs(
    graph_store: Optional[Any], event_ids: list[int]
) -> set[tuple[int, int]]:
    """Read NEARBY pairs for the given events.

    Returns an empty set when the graph is unavailable — that is a legitimate degraded
    path (routing then falls back to district/venue matching), so a failure is logged
    rather than raised, but it must not be invisible.
    """
    if graph_store is None or len(event_ids) < 2:
        return set()
    try:
        nids = [f"event:{eid}" for eid in event_ids if eid > 0]
        if len(nids) < 2:
            return set()
        placeholders = ",".join("?" for _ in nids)
        with graph_store._get_lock():
            conn = graph_store._connect()
            try:
                rows = conn.execute(
                    f"""
                    SELECT src_id, dst_id FROM graph_edges
                    WHERE rel_type = 'NEARBY'
                      AND src_id IN ({placeholders})
                      AND dst_id IN ({placeholders})
                    """,
                    tuple(nids) + tuple(nids),
                ).fetchall()
            finally:
                graph_store._close_if_needed(conn)
        pairs: set[tuple[int, int]] = set()
        for s, d in rows:
            try:
                a = int(str(s)[6:])
                b = int(str(d)[6:])
                pairs.add((min(a, b), max(a, b)))
            except Exception:
                continue
        return pairs
    except Exception:
        logger.warning("读取 GraphRAG NEARBY 关系失败，行程规划退化为按城区/场馆匹配", exc_info=True)
        return set()


def weekend_slots(
    days: int, day: str, today: Optional[date] = None, period: Optional[str] = None
) -> list[tuple[str, str]]:
    """Match Radar's first weekend group: on Sunday only Sunday is left."""
    today = today or date.today()
    saturday = today + timedelta(days=5 - today.weekday())
    slots = []
    for offset, code, label in ((-1, "fri", "周五"), (0, "sat", "周六"), (1, "sun", "周日")):
        target = saturday + timedelta(days=offset)
        if target < today or (offset == -1 and days < 3) or day not in ("auto", code):
            continue
        for slot_period in (("晚间",) if offset == -1 else ("上午", "下午")):
            if not period or period == slot_period:
                slots.append((target.isoformat(), label + slot_period))
    return slots


def itinerary_candidates(
    events: list[dict[str, Any]],
    slots: Optional[list[tuple[str, str]]],
    *,
    city: str,
    district: Optional[str],
    is_free: Optional[bool],
    max_budget: Optional[float],
    ticket_limit: Optional[float] = None,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Apply hard filters after retrieval. Only undated searches may omit the slot window."""
    required = (district or "").strip()
    caps = [cap for cap in (max_budget, ticket_limit) if cap is not None]
    limit = int(Decimal(str(min(caps))) * 100) if caps else None
    candidates = []
    for idx, raw in enumerate(events):
        ev = _norm_event(raw, idx)
        if not ev["name"] or (raw.get("city") and raw["city"] != city):
            continue
        if required and ev["district"] not in (required, _strip_district_suffix(required)):
            if _strip_district_suffix(ev["district"]) != required:
                continue
        if is_free is not None and ev["is_free"] is not is_free:
            continue
        if limit is not None and (ev["_cost"] is None or ev["_cost"] > limit):
            continue
        if slots is None:
            candidates.append((raw, ev))
            continue
        try:
            start = date.fromisoformat(ev["start_date"]).isoformat()
            end = date.fromisoformat(ev["end_date"]).isoformat()
        except ValueError:
            continue
        if any(start <= target <= end for target, _ in slots):
            ev["start_date"], ev["end_date"] = start, end
            candidates.append((raw, ev))
    return candidates


def _schedule(
    ordered: list[dict[str, Any]], slots: list[tuple[str, str]], max_budget: Optional[float]
) -> list[dict[str, Any]]:
    """Assign each event once. Keep cheaper options so a flexible event cannot block a fixed one."""
    limit = None if max_budget is None else int(Decimal(str(max_budget)) * 100)
    # At most five slots. For a given occupancy and strategy rank sum, only
    # the cheapest assignment can help later. Without a budget, rank alone matters.
    states = {(0, 0): (0, (), ())}
    for rank, ev in enumerate(ordered):
        previous = list(states.items())
        for i, (target, _) in enumerate(slots):
            if not ev["start_date"] <= target <= ev["end_date"]:
                continue
            for (mask, priority), (spent, ranks, positions) in previous:
                if mask & (1 << i):
                    continue
                cost = spent + ev["_cost"] if limit is not None else 0
                if limit is not None and cost > limit:
                    continue
                key = (mask | (1 << i), priority + rank if limit is not None else 0)
                candidate = (cost, ranks + (rank,), positions + (i,))
                if key not in states or candidate < states[key]:
                    states[key] = candidate

    def preference(state):
        (_, priority), (_, ranks, positions) = state
        dates = {slots[i][0] for i in positions}
        return -len(dates), -len(ranks), priority, ranks, positions

    _, (_, ranks, positions) = min(states.items(), key=preference)
    return [
        {"slot": slots[i][1], "scheduled_date": slots[i][0], **ordered[rank]}
        for i, rank in sorted(zip(positions, ranks))
    ]


def _evaluate_branch(
    picked: list[dict[str, Any]],
    *,
    prefer_district: str,
    prefer_free: bool,
    prefer_indoor: bool,
    adverse_weather: bool,
    nearby_pairs: set[tuple[int, int]],
    theme_targets: Optional[list[tuple[str, tuple[str, ...]]]] = None,
    theme_hits: Optional[dict[int, set[str]]] = None,
) -> tuple[float, dict[str, float], list[str], Optional[str]]:
    if not picked:
        empty_bd = {"geo": 0.0, "weather": 0.0, "constraint": 0.0, "diversity": 0.0}
        if theme_targets:
            empty_bd["theme"] = 0.0
        return 0.0, empty_bd, [], "无可用活动"

    n = len(picked)
    # 1. Geo compactness (0-30)
    dists = [e["district"] for e in picked if e["district"] and e["district"] != "未知城区"]
    if n >= 2:
        same_dist_pairs = 0
        nearby_hits = 0
        total_pairs = 0
        for i in range(n):
            for j in range(i + 1, n):
                total_pairs += 1
                a, b = picked[i], picked[j]
                if a["district"] and a["district"] != "未知城区" and a["district"] == b["district"]:
                    same_dist_pairs += 1
                pair_key = (min(a["event_id"], b["event_id"]), max(a["event_id"], b["event_id"]))
                if pair_key in nearby_pairs:
                    nearby_hits += 1
        geo = 16.0 * (same_dist_pairs / max(1, total_pairs)) + 14.0 * (
            nearby_hits / max(1, total_pairs)
        )
    else:
        geo = 20.0 if dists else 12.0

    # 2. Weather comfort (0-25)
    indoor_cnt = sum(1 for e in picked if e["indoor"])
    outdoor_cnt = n - indoor_cnt
    if adverse_weather or prefer_indoor:
        weather = 25.0 * (indoor_cnt / n) - 8.0 * outdoor_cnt
    else:
        weather = 22.0
    weather = max(0.0, min(25.0, weather))

    # 3. Constraint alignment (0-25)
    c_score = 12.0
    if prefer_district:
        d_hits = sum(1 for e in picked if prefer_district in e["district"])
        c_score += 8.0 * (d_hits / n)
    else:
        c_score += 4.0
    if prefer_free:
        f_hits = sum(1 for e in picked if e["is_free"])
        c_score += 8.0 * (f_hits / n)
    else:
        f_hits = sum(1 for e in picked if e["is_free"])
        c_score += 4.0 * (f_hits / n)
    c_score = max(0.0, min(25.0, c_score))

    # 4. Category diversity (0-20)
    uniq_cats = len({e["category"] for e in picked})
    diversity = min(20.0, 20.0 * (uniq_cats / max(1, min(n, 3))))

    breakdown = {
        "geo": round(geo, 1),
        "weather": round(weather, 1),
        "constraint": round(c_score, 1),
        "diversity": round(diversity, 1),
    }

    # 5. Optional theme relevance (0-20), only added when caller supplies a theme
    theme_score = 0.0
    if theme_targets:
        hits_map = theme_hits or {}
        matched_cnt = sum(1 for e in picked if hits_map.get(e["event_id"]))
        covered: set[str] = set()
        for e in picked:
            covered.update(hits_map.get(e["event_id"], ()))
        theme_score = round(
            12.0 * (matched_cnt / n) + 8.0 * (len(covered) / len(theme_targets)),
            1,
        )
        breakdown["theme"] = theme_score

    total = round(sum(breakdown.values()), 1)

    highlights: list[str] = []
    if n > 1 and len(dists) == n and len(set(dists)) == 1:
        highlights.append(f"全程{dists[0]}同区，交通时间待确认")
    elif len(dists) < n:
        highlights.append("部分活动城区待核实")
    if indoor_cnt == n:
        highlights.append("全室内舒适")
    if sum(1 for e in picked if e["is_free"]) == n:
        highlights.append("全程免费")
    elif sum(1 for e in picked if e["is_free"]) > 0:
        highlights.append("含免费活动")
    if uniq_cats >= min(n, 2) and n >= 2:
        highlights.append("体验多元")
    if theme_targets and theme_score >= 12.0:
        highlights.append("契合主题需求")

    pruned_reason: Optional[str] = None
    if adverse_weather and outdoor_cnt > 0:
        pruned_reason = f"天气不佳（含 {outdoor_cnt} 场户外活动），已剪枝降权"
    elif total < 42.0:
        pruned_reason = f"综合评分偏低（{total:.1f}分）"
    return total, breakdown, highlights, pruned_reason


def _order_for_branch(
    candidates: list[dict[str, Any]],
    strategy: str,
    *,
    prefer_district: str,
    nearby_pairs: set[tuple[int, int]],
    branch: Optional[dict[str, Any]] = None,
    theme_hits: Optional[dict[int, set[str]]] = None,
) -> list[dict[str, Any]]:
    if not candidates:
        return []

    hits_map = theme_hits or {}
    has_theme_match = any(hits_map.get(e["event_id"]) for e in candidates)

    def _theme_tier(ev: dict[str, Any]) -> int:
        if not has_theme_match:
            return 0
        return 0 if hits_map.get(ev["event_id"]) else 1

    def _prioritize_coverage(ordered: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # Rank the whole pool: truncating before date assignment can hide the
        # only Sunday event, or the only pair affordable together.
        if not has_theme_match and strategy != "value_diverse":
            return ordered
        first, rest = [], []
        covered: set[str] = set()
        for ev in ordered:
            hits = hits_map.get(ev["event_id"], set()) if has_theme_match else {ev["category"]}
            (rest if hits.issubset(covered) else first).append(ev)
            covered.update(hits)
        return first + rest

    if strategy == "llm":
        # A model-proposed strategy: rank by the preferences it declared, most important first.
        spec = branch or {}
        focus = str(spec.get("prefer_district") or "")
        want_free = bool(spec.get("prefer_free"))
        want_indoor = bool(spec.get("prefer_indoor"))

        def _rank(e: dict[str, Any]) -> tuple[int, ...]:
            rank = [_theme_tier(e), 0 if (focus and focus in e["district"]) else 1]
            if want_free:
                rank.append(0 if e["is_free"] else 1)
            if want_indoor:
                rank.append(0 if e["indoor"] else 1)
            rank.append(0 if (prefer_district and prefer_district in e["district"]) else 1)
            return tuple(rank)

        ordered = sorted(candidates, key=_rank)
        return _prioritize_coverage(ordered)

    if strategy == "geo_compact":
        # Anchor on preferred district or densest district, then pull NEARBY graph neighbors
        pool = [e for e in candidates if _theme_tier(e) == 0] if has_theme_match else candidates
        dist_counts: dict[str, int] = {}
        for ev in pool:
            d = ev["district"]
            if d and d != "未知城区":
                dist_counts[d] = dist_counts.get(d, 0) + 1
        anchor_dist = prefer_district or (
            max(dist_counts, key=lambda k: dist_counts[k]) if dist_counts else ""
        )
        ordered = sorted(
            candidates,
            key=lambda e: (
                _theme_tier(e),
                0 if (anchor_dist and anchor_dist in e["district"]) else 1,
                0 if e["indoor"] else 1,
                0 if e["is_free"] else 1,
            ),
        )
        anchor_id = ordered[0]["event_id"]
        rest = sorted(
            ordered[1:],
            key=lambda e: (
                _theme_tier(e),
                0 if (min(anchor_id, e["event_id"]), max(anchor_id, e["event_id"])) in nearby_pairs else 1,
                0 if (anchor_dist and anchor_dist in e["district"]) else 1,
                0 if e["indoor"] else 1,
            ),
        )
        return _prioritize_coverage([ordered[0], *rest])

    if strategy == "weather_comfort":
        ordered = sorted(
            candidates,
            key=lambda e: (
                _theme_tier(e),
                0 if e["indoor"] else 1,
                0 if (prefer_district and prefer_district in e["district"]) else 1,
                0 if e["is_free"] else 1,
            ),
        )
        return _prioritize_coverage(ordered)

    # value_diverse: prioritize theme match + free + diverse categories
    base = sorted(
        candidates,
        key=lambda e: (
            _theme_tier(e),
            0 if e["is_free"] else 1,
            0 if (prefer_district and prefer_district in e["district"]) else 1,
            0 if e["indoor"] else 1,
        ),
    )
    return _prioritize_coverage(base)


DEFAULT_BRANCH_DEFS: list[tuple[str, str]] = [
    ("geo_compact", "同区优先路线"),
    ("weather_comfort", "全室内舒适避雨路线"),
    ("value_diverse", "高性价比多元体验路线"),
]

# An LLM-proposed strategy is a fixed shape so it can be validated before use:
# a label plus the selection preferences the deterministic picker already understands.
MAX_LLM_BRANCHES = 3


def _clean_label(raw: Any) -> str:
    return re.sub(r"[\s\r\n]+", " ", str(raw or "")).strip()


def normalize_llm_branches(raw: Any, *, limit: int = MAX_LLM_BRANCHES) -> list[dict[str, Any]]:
    """Validate the model's proposed strategies.

    Anything malformed is dropped rather than repaired: an unparseable proposal must
    not silently turn into a strategy the model never intended. A strategy without a
    usable label is dropped too — the label is what says what the strategy is.
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return []
    if isinstance(raw, dict):
        raw = raw.get("strategies") or raw.get("branches") or []
    if not isinstance(raw, list):
        return []

    out: list[dict[str, Any]] = []
    seen_labels: set[str] = set()
    # Cap the number of accepted strategies, not the number of raw items: a valid
    # proposal must not be lost because it followed malformed ones.
    for item in raw:
        if len(out) >= max(1, limit):
            break
        if not isinstance(item, dict):
            continue
        label = _clean_label(item.get("label") or item.get("name"))
        if not label or len(label) > 24 or label in seen_labels:
            continue
        seen_labels.add(label)
        focus = item.get("focus")
        if not isinstance(focus, str) or not focus.strip():
            # The prompt asks the model for "focus"; accept the normalised name too.
            focus = item.get("prefer_district")
        prefer_district = ""
        if isinstance(focus, str):
            prefer_district = re.sub(r"[\s\r\n]+", " ", focus).strip()[:12]
        out.append(
            {
                "id": f"llm_{len(out) + 1}",
                "label": label,
                "rationale": _clean_label(item.get("rationale"))[:80],
                "prefer_district": prefer_district,
                "prefer_free": item.get("prefer_free") is True,
                "prefer_indoor": item.get("prefer_indoor") is True,
            }
        )
    return out


LLM_BRANCH_PROMPT = """你是周末行程规划策略师。根据用户需求与候选活动，提出 {n} 条互不相同的行程「组队思路」。
每条思路只用一句话说明侧重，不要排列具体活动（具体活动由系统按思路挑选）。

返回 JSON，格式：
{{"strategies": [{{"label": "思路名（12字以内）", "rationale": "一句话说明为什么这样组队", "focus": "优先城区，没有就留空", "prefer_free": false, "prefer_indoor": false}}]}}

约束：
- 至多 {n} 条，彼此侧重必须不同。
- focus 只能填候选活动里出现过的城区；不确定就留空。
- prefer_free / prefer_indoor 只有在该思路确实以它为首要目标时才为 true。"""


def _candidate_digest(candidates: list[dict[str, Any]], limit: int = 18) -> str:
    lines = []
    seen_names: set[str] = set()
    for idx, raw in enumerate(candidates):
        if not isinstance(raw, dict):
            continue
        ev = _norm_event(raw, idx)
        if not ev["name"] or ev["name"] in seen_names:
            continue
        seen_names.add(ev["name"])
        flags = []
        if ev["is_free"]:
            flags.append("免费")
        if ev["indoor"]:
            flags.append("室内")
        lines.append(
            f"- {ev['name']}｜{ev['category']}｜{ev['district'] or '城区未知'}｜{'/'.join(flags) or '付费/户外'}"
        )
        if len(lines) >= limit:
            break
    return "\n".join(lines)


async def propose_branches_with_llm(
    llm: Any,
    *,
    request_text: str,
    city: str,
    days: int,
    weather_summary: str,
    candidates: list[dict[str, Any]],
    n: int = MAX_LLM_BRANCHES,
) -> list[dict[str, Any]]:
    """Ask the model for itinerary strategies; empty list when it cannot provide any.

    The proposals are strategies only. Which events make up each strategy, and how
    it scores, is decided afterwards by the deterministic selection and scoring code.
    """
    if llm is None or not candidates:
        return []
    request = re.sub(r"\s+", " ", str(request_text or "")).strip()[:200]
    user_msg = (
        f"城市：{city}\n天数：{max(1, min(3, int(days)))}\n"
        f"天气：{weather_summary or '未知'}\n用户需求：{request or '安排一个轻松的周末行程'}\n\n"
        f"候选活动：\n{_candidate_digest(candidates)}"
    )
    prompt = LLM_BRANCH_PROMPT.format(n=n)
    try:
        resp = await llm.ainvoke(
            [
                SystemMessage(content=prompt),
                HumanMessage(content=user_msg),
            ]
        )
    except Exception:
        # Built-in strategies still run without model proposals, so this is a degraded
        # path rather than a failure — but a silent one would hide a broken planner LLM.
        logger.warning("模型提议行程策略失败，仅使用内置策略", exc_info=True)
        return []
    content = getattr(resp, "content", resp)
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") if isinstance(part, dict) else str(part) for part in content
        )
    return normalize_llm_branches(content, limit=n)


def plan_tot_itinerary_from_events(
    events: list[dict[str, Any]],
    *,
    city: str = "北京",
    days: int = 1,
    day: str = "auto",
    today: Optional[date] = None,
    district: Optional[str] = None,
    is_free: Optional[bool] = None,
    max_budget: Optional[float] = None,
    ticket_limit: Optional[float] = None,
    period: Optional[str] = None,
    prefer_district: str = "",
    prefer_free: bool = False,
    prefer_indoor: bool = False,
    weather_summary: str = "",
    graph_store: Optional[Any] = None,
    beam_width: int = 3,
    extra_branches: Optional[list[dict[str, Any]]] = None,
    theme: str = "",
) -> dict[str, Any]:
    """Rank strategies under hard date, district, fee and total ticket budget constraints.

    ``prefer_*`` remain soft preferences. ``max_budget`` is per person in yuan
    for the complete trip, using the upper end of closed ticket price ranges.
    """
    clean_city = (city or "北京").strip() or "北京"
    days = 1 if day != "auto" else max(1, min(3, int(days)))
    slots = weekend_slots(days, day, today, period)
    candidates = itinerary_candidates(
        events, slots, city=clean_city, district=district, is_free=is_free,
        max_budget=max_budget, ticket_limit=ticket_limit,
    )
    if days == 1 and slots:
        # As in Rust combo, auto chooses the busier day, preferring Saturday on ties.
        target = max(
            dict.fromkeys(d for d, _ in slots),
            key=lambda d: sum(ev["start_date"] <= d <= ev["end_date"] for _, ev in candidates),
        )
        slots = [s for s in slots if s[0] == target]
        candidates = [(raw, ev) for raw, ev in candidates if ev["start_date"] <= target <= ev["end_date"]]
    adverse_weather = _is_adverse_weather(weather_summary)
    theme_targets = _extract_theme_targets(theme)

    dedup: list[dict[str, Any]] = []
    theme_hits: dict[int, set[str]] = {}
    seen_ids: set[int] = set()
    seen_sessions: set[tuple[str, ...]] = set()
    for raw, norm in candidates:
        session = (norm["name"], norm["venue"], norm["start_date"], norm["end_date"])
        if norm["event_id"] in seen_ids or session in seen_sessions:
            continue
        seen_ids.add(norm["event_id"])
        seen_sessions.add(session)
        dedup.append(norm)
        if theme_targets:
            hits = _matched_theme_targets(_build_event_blob(raw, norm), theme_targets)
            if hits:
                theme_hits[norm["event_id"]] = hits

    nearby_pairs = _load_nearby_pairs(graph_store, [e["event_id"] for e in dedup])

    built_in: list[dict[str, Any]] = [
        {"id": bid, "label": label, "source": "builtin"}
        for bid, label in DEFAULT_BRANCH_DEFS[: max(1, int(beam_width))]
    ]
    # Model proposals never replace the built-in strategies; they are explored in addition.
    # Every strategy is scored against the user's constraints, not against its own
    # preferences, so a proposal cannot earn points just by declaring them.
    valid_extras = normalize_llm_branches(extra_branches or [])
    known_districts = {e["district"] for e in dedup if e["district"] and e["district"] != "未知城区"}
    for spec in valid_extras:
        if spec["prefer_district"] and spec["prefer_district"] not in known_districts:
            spec["prefer_district"] = ""
        spec["source"] = "llm"
    branches = built_in + [
        {"id": spec["id"], "label": spec["label"], "source": "llm", "spec": spec}
        for spec in valid_extras
    ]

    evaluated: list[dict[str, Any]] = []
    explored_nodes = 0
    for br in branches:
        bid = br["id"]
        is_llm = br["source"] == "llm"
        ordered = _order_for_branch(
            dedup,
            "llm" if is_llm else bid,
            prefer_district=(prefer_district or "").strip(),
            nearby_pairs=nearby_pairs,
            branch=br.get("spec") if is_llm else None,
            theme_hits=theme_hits if theme_targets else None,
        )
        picked = _schedule(ordered, slots, max_budget)
        if not picked:
            continue
        explored_nodes += len(ordered) + 1
        total, breakdown, highlights, pruned_reason = _evaluate_branch(
            picked,
            prefer_district=(prefer_district or "").strip(),
            prefer_free=prefer_free,
            prefer_indoor=prefer_indoor,
            adverse_weather=adverse_weather,
            nearby_pairs=nearby_pairs,
            theme_targets=theme_targets,
            theme_hits=theme_hits if theme_targets else None,
        )
        evaluated.append(
            {
                "id": bid,
                "label": br["label"],
                "source": br["source"],
                "rationale": br.get("spec", {}).get("rationale", "") if is_llm else "",
                "total_score": total,
                "breakdown": breakdown,
                "highlights": highlights,
                "slots": [public_itinerary_event(ev) for ev in picked],
                "ticket_total_upper_yuan": ticket_total_upper_yuan(picked),
                "pruned_reason": pruned_reason,
                "events": [s["name"] for s in picked],
            }
        )

    evaluated.sort(key=lambda b: (0 if b["pruned_reason"] is None else 1, -b["total_score"]))
    best = evaluated[0] if evaluated else None
    pruned_count = 0
    alternatives: list[dict[str, Any]] = []
    has_indoor_survivor = any(b["pruned_reason"] is None for b in evaluated)

    for br in evaluated[1:]:
        is_pruned = bool(br["pruned_reason"]) and (
            has_indoor_survivor or br["total_score"] < 42.0
        )
        if is_pruned:
            pruned_count += 1
        alternatives.append(
            {
                "id": br["id"],
                "label": br["label"],
                "source": br["source"],
                "rationale": br["rationale"],
                "total_score": br["total_score"],
                "breakdown": br["breakdown"],
                "status": "pruned" if is_pruned else "alternative",
                "reason": br["pruned_reason"] or (" · ".join(br["highlights"]) or "可作为备选方案"),
                "events": br["events"],
                "slots": br["slots"],
                "ticket_total_upper_yuan": br["ticket_total_upper_yuan"],
            }
        )

    llm_won = bool(best) and best["source"] == "llm"
    plan_steps = [
        {"id": 1, "title": "确认城市、天气与出行约束", "status": "done"},
        {"id": 2, "title": f"筛选 {len(dedup)} 场候选活动与同区关联", "status": "done"},
        {
            "id": 3,
            "title": (
                f"模型提出 {len(valid_extras)} 条组队思路，ToT 束搜索展开 "
                f"{len(evaluated)} 条路径并剪枝 {pruned_count} 条"
                if valid_extras
                else f"ToT 束搜索展开 {len(evaluated)} 条路径并剪枝 {pruned_count} 条"
            ),
            "status": "done",
        },
        {"id": 4, "title": "选出最优方案并生成备选对比" if best else "没有符合约束的行程", "status": "done"},
    ]

    return {
        "ok": best is not None,
        **({} if best else {
            "error_code": "NO_FEASIBLE_ITINERARY",
            "error": "候选中没有符合本周末日期、城区及票价约束的活动，请确认日期或调整条件。",
        }),
        "city": clean_city,
        "days": days,
        "day": day,
        "max_budget": max_budget,
        "weather_summary": weather_summary,
        "adverse_weather": adverse_weather,
        "strategy": "tot-beam-search",
        "plan_steps": plan_steps,
        "best_branch": (
            {
                "id": best["id"],
                "label": best["label"],
                "source": best["source"],
                "rationale": best["rationale"],
                "total_score": best["total_score"],
                "breakdown": best["breakdown"],
                "highlights": best["highlights"],
                "slots": best["slots"],
                "ticket_total_upper_yuan": best["ticket_total_upper_yuan"],
            }
            if best
            else None
        ),
        "alternatives": alternatives,
        "tree_stats": {
            "explored_nodes": explored_nodes,
            "surviving_branches": max(0, len(evaluated) - pruned_count),
            "pruned_branches": pruned_count,
            "llm_proposed_branches": len(valid_extras),
            "llm_branch_won": llm_won,
            "best_score": best["total_score"] if best else 0.0,
        },
    }
