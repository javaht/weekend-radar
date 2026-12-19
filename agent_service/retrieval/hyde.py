from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Callable, Optional

from langchain_core.messages import HumanMessage

from .vector_store import EventIndexStore, RetrievedEvent

HYDE_PROMPT_TEMPLATE = (
    "你是周末活动检索助手。请根据用户需求生成一段 60~120 字的“理想周末活动描述”，"
    "用于向量相似度召回。要求：\n"
    "1. 只输出一段中文纯文本，不要标题、编号、引号或 Markdown。\n"
    "2. 自然融入可能的场馆类型、活动品类、氛围特点和标签关键词。\n"
    "3. 贴合城市/区域/预算约束。\n\n"
    "城市：{city}\n"
    "区域约束：{district_hint}\n"
    "预算约束：{price_hint}\n"
    "用户需求：{query}\n"
    "理想活动描述："
)

_MARKDOWN_NOISE_RE = re.compile(r"[#*`>\[\]]+")
_MULTI_WS_RE = re.compile(r"\s+")

_HYDE_SCENARIO_RULES: tuple[tuple[tuple[str, ...], str, str, str], ...] = (
    (
        ("雨天", "下雨", "避雨", "躲雨", "室内", "冷天", "保暖"),
        "室内美术馆或博物馆",
        "exhibition 艺术展览",
        "室内,安静,避雨,文艺,打卡",
    ),
    (
        ("安静", "文艺", "小众", "看展", "审美", "灵感", "画展", "油画", "雕塑"),
        "当代艺术馆或画廊空间",
        "exhibition 当代艺术展",
        "安静,文艺,小众,室内,拍照",
    ),
    (
        ("摄影", "胶片", "黑白", "相机"),
        "摄影艺术中心或美学展馆",
        "exhibition 摄影展",
        "摄影展,胶片,安静,室内,美学",
    ),
    (
        ("拍照", "打卡", "出片", "好看", "颜值"),
        "艺术园区展厅或创意街区",
        "exhibition/market 艺术展与文创市集",
        "拍照,打卡,文创,艺术,周末",
    ),
    (
        ("程序员", "技术", "开发者", "ai", "大模型", "开源", "黑客松", "极客", "编程", "rust", "agent", "rag"),
        "科技园会议厅或创客空间",
        "salon 技术开发者沙龙与 Meetup",
        "AI,技术,开发者,开源,室内",
    ),
    (
        ("二次元", "漫展", "动漫", "cos", "同人", "谷子", "acg", "游戏"),
        "大型会展中心或商场展厅",
        "expo 二次元动漫游戏漫展",
        "二次元,漫展,cos,同人,室内",
    ),
    (
        ("逛街", "摆摊", "手作", "市集", "淘货", "集市", "插画", "复古"),
        "文创园区广场或创意街区",
        "market 手作文创好物市集",
        "市集,手作,文创,逛街,拍照",
    ),
    (
        ("带娃", "亲子", "小孩", "儿童", "孩子", "科普", "研学", "博物馆", "恐龙"),
        "科技馆或博物馆展厅",
        "exhibition 亲子科普研学展",
        "亲子,带娃,博物馆,科普,室内",
    ),
    (
        ("livehouse", "乐队", "摇滚", "音乐", "晚间", "晚上", "演出", "现场"),
        "Livehouse 或剧场空间",
        "concert 独立乐队现场演出",
        "livehouse,演出,乐队,晚间,室内",
    ),
    (
        ("脱口秀", "喜剧", "搞笑", "轻松", "解压", "开心"),
        "城市剧场或小剧场",
        "comedy 周末精品脱口秀拼盘秀",
        "脱口秀,喜剧,演出,轻松,室内",
    ),
    (
        ("户外", "露营", "草坪", "徒步", "晒太阳", "郊游", "公园", "阳光"),
        "城市郊野公园草坪",
        "outdoor 草坪露营与徒步活动",
        "户外,露营,草坪,徒步,阳光",
    ),
    (
        ("约会", "情侣", "浪漫", "放松", "周末去哪", "好去处"),
        "美术馆展厅或文创街区",
        "exhibition/market 艺术展与潮流市集",
        "室内,文艺,拍照,打卡,周末",
    ),
)


def _clean_hypothetical_text(raw: Any, *, max_chars: int = 140) -> str:
    if raw is None:
        return ""
    if hasattr(raw, "content"):
        content = getattr(raw, "content")
    else:
        content = raw
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        text = "".join(parts)
    else:
        text = str(content)

    text = _MARKDOWN_NOISE_RE.sub("", text).strip()
    text = text.strip("“”\"'‘’")
    text = _MULTI_WS_RE.sub(" ", text).strip()
    for prefix in ("理想活动描述：", "理想活动描述:", "活动描述：", "活动描述:"):
        if text.startswith(prefix):
            text = text[len(prefix) :].strip()
    if len(text) > max_chars:
        cut = text[:max_chars]
        for sep in ("。", "！", "；", "，"):
            idx = cut.rfind(sep)
            if idx >= max_chars // 2:
                cut = cut[: idx + 1]
                break
        text = cut.strip()
    return text


def _deterministic_hypothetical_doc(
    query: str,
    *,
    city: str = "北京",
    district: str = "",
    is_free: Optional[bool] = None,
    min_chars: int = 50,
    max_chars: int = 140,
) -> str:
    """Zero-LLM deterministic hypothetical weekend event document builder (60~120 chars)."""
    clean_q = (query or "").strip()
    low = clean_q.lower()
    target_city = (city or "北京").strip() or "北京"
    target_dist = (district or "").strip()

    venues: list[str] = []
    categories: list[str] = []
    tags: list[str] = []
    for kws, venue, cat, tag_str in _HYDE_SCENARIO_RULES:
        if any(kw in low for kw in kws):
            if venue not in venues:
                venues.append(venue)
            if cat not in categories:
                categories.append(cat)
            for t in tag_str.split(","):
                if t and t not in tags:
                    tags.append(t)

    if not venues:
        venues.append("美术馆、创意园区或城市文化空间")
        categories.append("exhibition 精选展览与周末活动")
        tags.extend(["室内", "文艺", "打卡", "周末"])

    free_hint = is_free is True or any(
        kw in low for kw in ("免费", "0元", "免票", "不要钱", "省钱")
    )
    price_desc = "免费入场或预约免费" if free_hint else "票价亲民适中"
    if free_hint and "免费" not in tags:
        tags.insert(0, "免费")

    loc_desc = f"{target_city}{target_dist}" if target_dist else target_city
    venue_desc = "、".join(venues[:2])
    cat_desc = "，或".join(categories[:2])
    tag_desc = "、".join(tags[:6])

    doc = (
        f"这是一场位于{loc_desc}{venue_desc}举办的周末{cat_desc}，"
        f"精准契合「{clean_q}」需求，{price_desc}。"
        f"现场氛围标签：{tag_desc}，适合周末沉浸体验与好友同行。"
    )
    if len(doc) < min_chars:
        doc += "场馆交通便利，配套完善，提供高质量的线下休闲与文化互动内容。"
    return _clean_hypothetical_text(doc, max_chars=max_chars)


class HyDEGenerator:
    """Hypothetical Document Embeddings (HyDE) generator with deterministic fallback."""

    def __init__(
        self,
        llm: Any = None,
        *,
        llm_factory: Optional[Callable[[], Any]] = None,
        timeout: float = 8.0,
        min_chars: int = 50,
        max_chars: int = 140,
    ) -> None:
        self.llm = llm
        self.llm_factory = llm_factory
        self.timeout = max(0.5, float(timeout))
        self.min_chars = int(min_chars)
        self.max_chars = int(max_chars)

    def _resolve_llm(self) -> Any:
        if self.llm is not None:
            return self.llm
        if self.llm_factory is not None:
            try:
                return self.llm_factory()
            except Exception:
                return None
        return None

    async def generate_hypothetical_doc(
        self,
        query: str,
        *,
        city: str = "北京",
        district: str = "",
        is_free: Optional[bool] = None,
    ) -> dict[str, Any]:
        t0 = time.monotonic()
        clean_q = (query or "").strip()
        target_city = (city or "北京").strip() or "北京"
        clean_dist = (district or "").strip()
        district_hint = clean_dist or "全城均可"
        price_hint = (
            "免费/免票" if is_free is True else ("收费亦可" if is_free is False else "不限预算")
        )

        active_llm = self._resolve_llm()
        if active_llm is not None and clean_q:
            prompt = HYDE_PROMPT_TEMPLATE.format(
                city=target_city,
                district_hint=district_hint,
                price_hint=price_hint,
                query=clean_q,
            )
            try:
                resp = await asyncio.wait_for(
                    active_llm.ainvoke([HumanMessage(content=prompt)]),
                    timeout=self.timeout,
                )
                text = _clean_hypothetical_text(resp, max_chars=self.max_chars)
                if len(text) >= 15:
                    return {
                        "hypothetical_doc": text,
                        "source": "llm",
                        "elapsed_ms": int((time.monotonic() - t0) * 1000),
                    }
            except Exception:
                pass

        fallback_text = _deterministic_hypothetical_doc(
            clean_q,
            city=target_city,
            district=clean_dist,
            is_free=is_free,
            min_chars=self.min_chars,
            max_chars=self.max_chars,
        )
        return {
            "hypothetical_doc": fallback_text,
            "source": "heuristic_fallback",
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }


async def hyde_vector_recall(
    hyde_gen: HyDEGenerator,
    index_store: EventIndexStore,
    query: str,
    *,
    city: str = "北京",
    district: str = "",
    is_free: Optional[bool] = None,
    top_k: int = 15,
) -> tuple[list[RetrievedEvent], dict[str, Any]]:
    """Generate a hypothetical event doc via HyDE and run secondary vector recall."""
    hyde_meta = await hyde_gen.generate_hypothetical_doc(
        query, city=city, district=district, is_free=is_free
    )
    hypo_doc = str(hyde_meta.get("hypothetical_doc") or "").strip()
    if not hypo_doc:
        return [], hyde_meta

    hits = await index_store.vector_search(
        hypo_doc,
        city=city,
        district=district,
        is_free=is_free,
        top_k=max(1, int(top_k)),
    )
    for ev in hits:
        if "hyde" not in ev.matched_channels:
            ev.matched_channels.append("hyde")
    return hits, hyde_meta
