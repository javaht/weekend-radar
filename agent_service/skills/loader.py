from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

_FRONTMATTER_RE = re.compile(r"^---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", re.DOTALL)
_EXPLICIT_SKILL_RE = re.compile(r"(?:^|\s)/([a-zA-Z0-9][a-zA-Z0-9_-]{1,48})(?=\s|$|[，。！？、])")


def _parse_scalar(raw: str) -> Any:
    val = raw.strip()
    if not val:
        return ""
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    low = val.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        return [
            _parse_item(part)
            for part in inner.split(",")
            if part.strip()
        ]
    try:
        return int(val)
    except ValueError:
        return val


def _parse_item(raw: str) -> str:
    s = raw.strip()
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1].strip()
    return s


def parse_skill_markdown(text: str) -> tuple[dict[str, Any], str]:
    """Zero-dependency parser for SKILL.md YAML-like frontmatter and Markdown body."""
    raw = text.lstrip("\ufeff")
    match = _FRONTMATTER_RE.match(raw)
    if not match:
        return {}, raw.strip()

    meta_text = match.group(1)
    body = raw[match.end() :].strip()
    meta: dict[str, Any] = {}
    current_list_key: Optional[str] = None

    for raw_line in meta_text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_list_key is not None:
            existing = meta.setdefault(current_list_key, [])
            if isinstance(existing, list):
                existing.append(_parse_item(stripped[2:]))
            continue
        if ":" not in stripped:
            current_list_key = None
            continue
        key, rest = stripped.split(":", 1)
        key = key.strip().lower()
        rest = rest.strip()
        if not rest:
            meta[key] = []
            current_list_key = key
        else:
            meta[key] = _parse_scalar(rest)
            current_list_key = None

    return meta, body


def _as_str_list(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    if isinstance(val, str) and val.strip():
        return [p.strip() for p in re.split(r"[,，、\s]+", val) if p.strip()]
    return []


@dataclass
class SkillSpec:
    name: str
    title: str
    description: str
    triggers: list[str] = field(default_factory=list)
    preferred_agent: str = ""
    suggested_tools: list[str] = field(default_factory=list)
    priority: int = 50
    body: str = ""
    path: str = ""
    enabled: bool = True

    def to_dict(self, include_body: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "triggers": list(self.triggers),
            "preferred_agent": self.preferred_agent,
            "suggested_tools": list(self.suggested_tools),
            "priority": self.priority,
            "enabled": self.enabled,
            "path": self.path,
        }
        if include_body:
            data["body"] = self.body
        return data


class SkillRegistry:
    """Dynamic file-backed registry for SKILL.md modules with progressive disclosure."""

    def __init__(self, skills_dir: Path | str | None = None) -> None:
        if skills_dir is not None:
            self.skills_dir = Path(skills_dir)
        else:
            env_dir = (os.environ.get("AGENT_SKILLS_DIR") or "").strip()
            if env_dir:
                self.skills_dir = Path(env_dir)
            else:
                self.skills_dir = Path(__file__).resolve().parents[2] / "skills"
        self._lock = threading.RLock()
        self._skills: dict[str, SkillSpec] = {}
        self._disabled_overrides: set[str] = set()
        self.reload()

    def reload(self) -> int:
        """Scan skills_dir for SKILL.md files and atomically refresh the in-memory index."""
        loaded: dict[str, SkillSpec] = {}
        if self.skills_dir.is_dir():
            for skill_file in sorted(self.skills_dir.rglob("SKILL.md")):
                if skill_file.name.startswith("._"):
                    continue
                try:
                    content = skill_file.read_text(encoding="utf-8")
                    meta, body = parse_skill_markdown(content)
                except Exception:
                    continue
                name = str(meta.get("name") or skill_file.parent.name).strip()
                if not name:
                    continue
                title = str(meta.get("title") or name).strip()
                description = str(meta.get("description") or "").strip()
                triggers = _as_str_list(meta.get("triggers"))
                preferred_agent = str(meta.get("preferred_agent") or "").strip().lower()
                if preferred_agent not in ("", "discovery", "planner", "ops"):
                    preferred_agent = ""
                suggested_tools = _as_str_list(meta.get("suggested_tools"))
                try:
                    priority = int(meta.get("priority", 50))
                except (TypeError, ValueError):
                    priority = 50
                raw_enabled = meta.get("enabled", True)
                enabled = bool(raw_enabled) and (name not in self._disabled_overrides)
                loaded[name] = SkillSpec(
                    name=name,
                    title=title,
                    description=description,
                    triggers=triggers,
                    preferred_agent=preferred_agent,
                    suggested_tools=suggested_tools,
                    priority=priority,
                    body=body,
                    path=str(skill_file),
                    enabled=enabled,
                )
        with self._lock:
            self._skills = loaded
            return len(self._skills)

    def list_skills(self, include_body: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            ordered = sorted(
                self._skills.values(),
                key=lambda s: (-s.priority, s.name),
            )
            return [s.to_dict(include_body=include_body) for s in ordered]

    def get_skill(self, name: str) -> Optional[SkillSpec]:
        key = (name or "").strip()
        with self._lock:
            return self._skills.get(key)

    def set_enabled(self, name: str, enabled: bool) -> Optional[SkillSpec]:
        key = (name or "").strip()
        with self._lock:
            spec = self._skills.get(key)
            if spec is None:
                return None
            spec.enabled = bool(enabled)
            if spec.enabled:
                self._disabled_overrides.discard(key)
            else:
                self._disabled_overrides.add(key)
            return spec

    def match_skills(
        self,
        user_input: str,
        *,
        explicit_skills: Iterable[str] | None = None,
        max_skills: int = 2,
    ) -> list[SkillSpec]:
        """Match relevant enabled skills by explicit /skill-name, explicit list, or triggers."""
        text = (user_input or "").strip()
        low = text.lower()

        requested: set[str] = set()
        if explicit_skills:
            for item in explicit_skills:
                if item and str(item).strip():
                    requested.add(str(item).strip().lower())
        for m in _EXPLICIT_SKILL_RE.finditer(text):
            requested.add(m.group(1).strip().lower())

        scored: list[tuple[int, SkillSpec]] = []
        with self._lock:
            candidates = [s for s in self._skills.values() if s.enabled]

        for spec in candidates:
            score = 0
            if spec.name.lower() in requested:
                score += 1000
            for trig in spec.triggers:
                t_low = trig.strip().lower()
                if t_low and t_low in low:
                    score += 100 + len(t_low) * 2
            if score > 0:
                score += spec.priority
                scored.append((score, spec))

        scored.sort(key=lambda pair: (-pair[0], pair[1].name))
        return [spec for _, spec in scored[: max(1, int(max_skills))]]

    def format_progressive_context(self, matched: list[SkillSpec]) -> str:
        """Progressive disclosure: catalog + full SOP body for matched skills only.

        Nothing is injected when no skill matches, so the model never sees the catalog on its own —
        a skill is activated by a trigger keyword or an explicit ``/skill-name`` in the user message.
        """
        with self._lock:
            enabled = sorted(
                (s for s in self._skills.values() if s.enabled),
                key=lambda s: (-s.priority, s.name),
            )
        if not enabled:
            return ""
        if not matched:
            return ""

        lines: list[str] = ["【动态加载技能（Skills 渐进式披露）】"]
        catalog = "、".join(f"/{s.name}" for s in enabled[:10])
        lines.append(f"- 可用技能目录：{catalog}")
        for spec in matched:
            tools_str = "、".join(spec.suggested_tools) if spec.suggested_tools else "按需选择"
            lines.append(f"- 已激活技能：`{spec.name}`（{spec.title} | 推荐工具：{tools_str}）")
            if spec.body:
                lines.append(spec.body[:1200])
        return "\n".join(lines)
