from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal, Mapping, Optional

AgentRole = Literal["viewer", "operator", "admin"]

ROLE_RANK: dict[AgentRole, int] = {
    "viewer": 1,
    "operator": 2,
    "admin": 3,
}

_VIEWER_TOOLS = frozenset(
    {
        "search_events",
        "semantic_search_events",
        "get_city_overview",
        "get_weekend_weather",
        "plan_weekend_combo",
        "plan_tot_itinerary",
        "run_python_analysis",
        "handoff_to_agent",
        "request_user_location",
        "ask_user_clarification",
    }
)
_OPERATOR_EXTRA_TOOLS = frozenset({"trigger_city_crawl", "send_weekend_digest"})

ROLE_ALLOWED_TOOLS: dict[AgentRole, frozenset[str]] = {
    "viewer": _VIEWER_TOOLS,
    "operator": _VIEWER_TOOLS | _OPERATOR_EXTRA_TOOLS,
    "admin": _VIEWER_TOOLS | _OPERATOR_EXTRA_TOOLS,
}

PERMISSION_MIN_ROLE: dict[str, AgentRole] = {
    "chat:use": "viewer",
    "retrieval:read": "viewer",
    "retrieval:sync": "operator",
    # traces:read = own traces; traces:all = any user's traces (enforced on the trace
    # endpoints). Per-user memory/profile access is governed by check_user_scope, not by
    # a permission string, so there is no memory:admin entry — a permission no endpoint
    # checks would advertise access that is not actually gated.
    "traces:read": "operator",
    "traces:all": "admin",
    "embedding:read": "viewer",
    "embedding:write": "admin",
    "embedding:secret": "admin",
    "skills:read": "viewer",
    "skills:write": "operator",
    "a2a:use": "viewer",
}


@dataclass(frozen=True)
class RBACDecision:
    allowed: bool
    role: AgentRole
    reason: str = ""
    required_role: Optional[AgentRole] = None


def normalize_role(raw: str | None, default: AgentRole = "admin") -> AgentRole:
    val = (raw or "").strip().lower()
    if val in ("viewer", "operator", "admin"):
        return val  # type: ignore[return-value]
    return default


def parse_token_role_map(raw: str | None = None) -> dict[str, AgentRole]:
    """Parse AGENT_RBAC_TOKENS env var in format 'tok1:admin,tok2:operator,tok3:viewer'."""
    src = raw if raw is not None else os.environ.get("AGENT_RBAC_TOKENS", "")
    mapping: dict[str, AgentRole] = {}
    for entry in (src or "").split(","):
        item = entry.strip()
        if not item or ":" not in item:
            continue
        tok, role_str = item.rsplit(":", 1)
        tok = tok.strip()
        role_low = role_str.strip().lower()
        if tok and role_low in ("viewer", "operator", "admin"):
            mapping[tok] = role_low  # type: ignore[assignment]
    return mapping


def _extract_token_from_headers(headers: Mapping[str, str]) -> str:
    lower = {str(k).lower(): str(v) for k, v in headers.items()}
    tok = (lower.get("x-radar-token") or "").strip()
    if tok:
        return tok
    auth = (lower.get("authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def resolve_request_role(
    headers: Mapping[str, str],
    *,
    token_map: Optional[dict[str, AgentRole]] = None,
    default_role: Optional[AgentRole] = None,
) -> AgentRole:
    """Resolve caller role from RBAC token map (strict) or X-Agent-Role header (single-user mode)."""
    active_map = token_map if token_map is not None else parse_token_role_map()
    lower = {str(k).lower(): str(v) for k, v in headers.items()}

    if active_map:
        token = _extract_token_from_headers(lower)
        if token and token in active_map:
            return active_map[token]
        if default_role is not None:
            return default_role
        return normalize_role(os.environ.get("AGENT_RBAC_DEFAULT_ROLE"), default="viewer")

    explicit_hdr = lower.get("x-agent-role", "").strip().lower()
    if explicit_hdr in ("viewer", "operator", "admin"):
        return explicit_hdr  # type: ignore[return-value]
    if default_role is not None:
        return default_role
    return normalize_role(os.environ.get("AGENT_RBAC_DEFAULT_ROLE"), default="admin")


def check_tool_permission(role: AgentRole, tool_name: str) -> RBACDecision:
    allowed_set = ROLE_ALLOWED_TOOLS.get(role, _VIEWER_TOOLS)
    if tool_name in allowed_set:
        return RBACDecision(allowed=True, role=role)
    if tool_name in _OPERATOR_EXTRA_TOOLS:
        return RBACDecision(
            allowed=False,
            role=role,
            required_role="operator",
            reason=f"当前角色 ({role}) 无权调用写操作工具 '{tool_name}'（需要 operator 或 admin 权限）。",
        )
    return RBACDecision(
        allowed=False,
        role=role,
        required_role="admin",
        reason=f"当前角色 ({role}) 无权调用工具 '{tool_name}'。",
    )


def check_endpoint_permission(role: AgentRole, permission: str) -> RBACDecision:
    min_role = PERMISSION_MIN_ROLE.get(permission, "admin")
    if ROLE_RANK[role] >= ROLE_RANK[min_role]:
        return RBACDecision(allowed=True, role=role)
    return RBACDecision(
        allowed=False,
        role=role,
        required_role=min_role,
        reason=f"权限不足：接口需要 {min_role} 角色，当前为 {role}。",
    )


def check_user_scope(
    role: AgentRole, actor_user_id: str, target_user_id: str
) -> RBACDecision:
    """Decide whether ``actor_user_id`` may touch ``target_user_id``'s data.

    An empty actor is NOT treated as "same user": it means the caller did not identify
    itself, so it may only reach the shared ``default`` bucket. Otherwise any caller
    could read another user's data simply by omitting the ``X-Agent-User`` header.
    """
    if ROLE_RANK[role] >= ROLE_RANK["admin"]:
        return RBACDecision(allowed=True, role=role)
    actor = (actor_user_id or "").strip()
    target = (target_user_id or "default").strip() or "default"
    if not actor:
        if target == "default":
            return RBACDecision(allowed=True, role=role)
        return RBACDecision(
            allowed=False,
            role=role,
            required_role="admin",
            reason=(
                f"权限不足：未提供 X-Agent-User 身份标识，仅可访问 default 用户的数据，"
                f"不可访问 {target}。"
            ),
        )
    if actor == target:
        return RBACDecision(allowed=True, role=role)
    return RBACDecision(
        allowed=False,
        role=role,
        required_role="admin",
        reason=f"权限不足：当前角色 ({role}) 仅可操作本人 ({actor}) 的数据，不可访问 {target}。",
    )
