from __future__ import annotations

import configparser
import ipaddress
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import httpx
from langchain_openai import ChatOpenAI

_VER_SUFFIX_RE = re.compile(r"/v\d+$")
_PLACEHOLDER_SECRET_RE = re.compile(r"^(\{\{.*\}\}|\*+)$")
_EMBEDDING_ENDPOINTS_RE = re.compile(
    r"/(?:embeddings?|rerank|chat/completions|models)$", re.IGNORECASE
)

PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "magic": {
        "base_url": "http://127.0.0.1:3425",
        "model": "gpt-4o-mini",
        "env_keys": ("RADAR_LLM_KEY",),
        "use_key_file": True,
    },
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "env_keys": ("RADAR_LLM_KEY", "OPENAI_API_KEY"),
        "use_key_file": False,
    },
    "deepseek": {
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "env_keys": ("RADAR_LLM_KEY", "DEEPSEEK_API_KEY"),
        "use_key_file": False,
    },
    "siliconflow": {
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "deepseek-ai/DeepSeek-V3",
        "env_keys": ("RADAR_LLM_KEY", "SILICONFLOW_API_KEY"),
        "use_key_file": False,
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "model": "openai/gpt-4o-mini",
        "env_keys": ("RADAR_LLM_KEY", "OPENROUTER_API_KEY"),
        "use_key_file": False,
    },
    "dashscope": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "env_keys": ("RADAR_LLM_KEY", "DASHSCOPE_API_KEY"),
        "use_key_file": False,
    },
    "zhipu": {
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4-flash",
        "env_keys": ("RADAR_LLM_KEY", "ZHIPU_API_KEY"),
        "use_key_file": False,
    },
    "ollama": {
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5:7b",
        "env_keys": ("RADAR_LLM_KEY",),
        "use_key_file": False,
    },
    "custom": {
        "base_url": "",
        "model": "gpt-4o-mini",
        "env_keys": ("RADAR_LLM_KEY", "OPENAI_API_KEY"),
        "use_key_file": False,
    },
}


def normalize_openai_base_url(base_url: str) -> str:
    """Normalize base_url to an OpenAI SDK compatible base URL ending with /v<n>."""
    cleaned = (base_url or "").strip().rstrip("/")
    if not cleaned:
        return ""
    if cleaned.endswith("/chat/completions"):
        cleaned = cleaned[: -len("/chat/completions")].rstrip("/")
    if _VER_SUFFIX_RE.search(cleaned):
        return cleaned
    return f"{cleaned}/v1"


def normalize_embedding_base_url(base_url: str) -> str:
    """Normalize user-entered embedding URL (e.g. /v1/embedding or /v1/embeddings) to base /v<n>."""
    cleaned = (base_url or "").strip().rstrip("/")
    if not cleaned:
        return ""
    cleaned = _EMBEDDING_ENDPOINTS_RE.sub("", cleaned).rstrip("/")
    return normalize_openai_base_url(cleaned)


def is_local_or_private_host(url: str) -> bool:
    """Return True when url points to localhost or private/CGNAT IP space."""
    host = (urlparse(url).hostname or "").strip().lower()
    if not host:
        return False
    if host in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        return False


def _clean_secret(value: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned or _PLACEHOLDER_SECRET_RE.match(cleaned):
        return ""
    return cleaned


def _read_magic_key_file(key_file: str) -> str:
    path_str = key_file.strip() or "~/.config/magpie/caller-keys.json"
    path = Path(path_str).expanduser()
    if not path.is_file():
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    sec = _clean_secret(str(item.get("secret", "")))
                    if sec:
                        return sec
    except Exception:
        return ""
    return ""


@dataclass(frozen=True)
class AgentSettings:
    provider: str
    model: str
    base_url: str
    api_key: str
    temperature: float
    timeout: float
    max_tokens: int
    radar_api_base: str
    max_steps: int
    max_tool_calls: int = 50
    token_budget: int = 524288
    max_wall_time: float = 90.0
    # Compaction threshold, not a claim about the model's window. 256k exceeds the real
    # context of most models this project targets (64k-128k), so with the default the
    # compactor never runs and an over-long conversation fails at the gateway instead of
    # being trimmed here. Set AGENT_CONTEXT_MAX_TOKENS to your model's actual
    # window minus the reply budget.
    context_max_tokens: int = 262144
    reasoning_effort: str = "auto"
    # 定时评测（LLM-as-a-Judge）：每天 eval_schedule_time 跑一次 live 评测并入库
    eval_schedule_enabled: bool = False
    eval_schedule_time: str = "03:30"
    eval_alert_drop: float = 0.3
    eval_alert_cooldown_hours: int = 24

    @property
    def needs_api_key(self) -> bool:
        return self.provider != "ollama" and not self.api_key

    def safe_summary(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "base_url": self.base_url,
            "api_key_configured": bool(self.api_key),
            "radar_api_base": self.radar_api_base,
            "max_steps": self.max_steps,
            "max_tool_calls": self.max_tool_calls,
            "token_budget": self.token_budget,
            "max_wall_time": self.max_wall_time,
            "context_max_tokens": self.context_max_tokens,
            "reasoning_effort": self.reasoning_effort,
            "eval_schedule_enabled": self.eval_schedule_enabled,
            "eval_schedule_time": self.eval_schedule_time,
            "eval_alert_drop": self.eval_alert_drop,
            "eval_alert_cooldown_hours": self.eval_alert_cooldown_hours,
        }


def load_agent_settings(project_root: Path | None = None) -> AgentSettings:
    """Load LLM and runtime settings from config.ini + config.local.ini + env overrides."""
    root = project_root or Path(__file__).resolve().parent.parent
    cp = configparser.ConfigParser(interpolation=None)
    for fname in ("config.ini", "config.local.ini"):
        cfg_path = root / fname
        if cfg_path.is_file():
            cp.read(cfg_path, encoding="utf-8")

    llm_sec = cp["llm"] if "llm" in cp else {}

    provider = (
        os.environ.get("RADAR_LLM_PROVIDER")
        or llm_sec.get("provider", "deepseek")
        or "deepseek"
    ).strip().lower()
    preset = PROVIDER_PRESETS.get(provider, PROVIDER_PRESETS["custom"])

    raw_base = (
        os.environ.get("RADAR_LLM_BASE_URL")
        or llm_sec.get("base_url", "")
        or preset["base_url"]
    ).strip()
    base_url = normalize_openai_base_url(raw_base)

    model = (
        os.environ.get("RADAR_LLM_MODEL")
        or llm_sec.get("model", "")
        or preset["model"]
    ).strip()

    api_key = _clean_secret(os.environ.get("RADAR_LLM_KEY") or llm_sec.get("key", ""))
    if not api_key:
        for env_name in preset["env_keys"]:
            val = _clean_secret(os.environ.get(env_name, ""))
            if val:
                api_key = val
                break
    if not api_key and (preset["use_key_file"] or provider == "magic"):
        api_key = _read_magic_key_file(llm_sec.get("key_file", ""))

    def _float_cfg(env_key: str, cfg_key: str, default: float) -> float:
        raw = os.environ.get(env_key) or llm_sec.get(cfg_key, "")
        try:
            return float(raw) if str(raw).strip() else default
        except ValueError:
            return default

    def _int_cfg(env_key: str, cfg_key: str, default: int) -> int:
        raw = os.environ.get(env_key) or llm_sec.get(cfg_key, "")
        try:
            return int(raw) if str(raw).strip() else default
        except ValueError:
            return default

    temperature = _float_cfg("AGENT_TEMPERATURE", "temperature", 0.2)
    timeout = max(5.0, _float_cfg("AGENT_LLM_TIMEOUT", "timeout", 60.0))
    max_tokens = max(512, _int_cfg("AGENT_MAX_TOKENS", "max_tokens", 4096))
    radar_api_base = (
        os.environ.get("RADAR_API_BASE") or "http://127.0.0.1:8000"
    ).strip().rstrip("/")
    max_steps = max(1, min(10, _int_cfg("AGENT_MAX_STEPS", "max_steps", 5)))
    max_tool_calls = max(1, min(200, _int_cfg("AGENT_MAX_TOOL_CALLS", "max_tool_calls", 50)))
    token_budget = max(2000, _int_cfg("AGENT_TOKEN_BUDGET", "token_budget", 524288))
    max_wall_time = max(10.0, _float_cfg("AGENT_MAX_WALL_TIME", "max_wall_time", 90.0))
    context_max_tokens = max(
        2000, _int_cfg("AGENT_CONTEXT_MAX_TOKENS", "context_max_tokens", 262144)
    )
    raw_effort = (
        os.environ.get("AGENT_REASONING_EFFORT") or llm_sec.get("reasoning_effort", "")
    ).strip().lower()
    reasoning_effort = (
        raw_effort if raw_effort in ("auto", "off", "low", "medium", "high") else "auto"
    )

    def _bool_cfg(env_key: str, cfg_key: str, default: bool) -> bool:
        raw = (os.environ.get(env_key) or llm_sec.get(cfg_key, "")).strip().lower()
        if not raw:
            return default
        return raw in ("1", "true", "yes", "on")

    def _hhmm_cfg(env_key: str, cfg_key: str, default: str) -> str:
        raw = (os.environ.get(env_key) or llm_sec.get(cfg_key, "")).strip()
        if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", raw):
            return default
        hh, mm = raw.split(":")
        return f"{int(hh):02d}:{mm}"

    eval_schedule_enabled = _bool_cfg("AGENT_EVAL_SCHEDULE_ENABLED", "eval_schedule_enabled", False)
    eval_schedule_time = _hhmm_cfg("AGENT_EVAL_SCHEDULE_TIME", "eval_schedule_time", "03:30")
    # 分数与上一次相比下降超过该幅度即标记告警；Judge 满分 5.0，默认 0.3 分
    eval_alert_drop = max(
        0.0, min(5.0, _float_cfg("AGENT_EVAL_ALERT_DROP", "eval_alert_drop", 0.3))
    )
    eval_alert_cooldown_hours = max(
        1, _int_cfg("AGENT_EVAL_ALERT_COOLDOWN_HOURS", "eval_alert_cooldown_hours", 24)
    )

    return AgentSettings(
        provider=provider,
        model=model,
        base_url=base_url,
        api_key=api_key,
        temperature=temperature,
        timeout=timeout,
        max_tokens=max_tokens,
        radar_api_base=radar_api_base,
        max_steps=max_steps,
        max_tool_calls=max_tool_calls,
        token_budget=token_budget,
        max_wall_time=max_wall_time,
        context_max_tokens=context_max_tokens,
        reasoning_effort=reasoning_effort,
        eval_schedule_enabled=eval_schedule_enabled,
        eval_schedule_time=eval_schedule_time,
        eval_alert_drop=eval_alert_drop,
        eval_alert_cooldown_hours=eval_alert_cooldown_hours,
    )


def create_chat_model(settings: AgentSettings, temperature: float | None = None) -> ChatOpenAI:
    """Create a ChatOpenAI instance configured for local or remote OpenAI-compatible gateways."""
    kwargs: dict[str, Any] = {
        "model": settings.model,
        "api_key": settings.api_key or "not-needed",
        "temperature": settings.temperature if temperature is None else temperature,
        "timeout": settings.timeout,
        "max_retries": 1,
        "max_tokens": settings.max_tokens,
        "stream_usage": True,
    }
    if settings.base_url:
        kwargs["base_url"] = settings.base_url
    if settings.reasoning_effort in ("low", "medium", "high"):
        kwargs["model_kwargs"] = {"reasoning_effort": settings.reasoning_effort}
    if settings.base_url and is_local_or_private_host(settings.base_url):
        kwargs["http_client"] = httpx.Client(trust_env=False, timeout=settings.timeout)
        kwargs["http_async_client"] = httpx.AsyncClient(trust_env=False, timeout=settings.timeout)
    return ChatOpenAI(**kwargs)


LOCAL_INI_HEADER = (
    "# ============================================================\n"
    "#  本机私有配置覆盖（已被 .gitignore 忽略，绝不提交）\n"
    "#  这里放真实 API Key、内网网关地址这类不能进公开仓库的值。\n"
    "#  加载顺序: 内置默认值 → config.ini → config.local.ini（本文件最后覆盖）\n"
    "# ============================================================\n\n"
)


@dataclass(frozen=True)
class EmbeddingSettings:
    base_url: str
    model: str
    api_key: str
    rerank_model: str = ""
    dimension: Optional[int] = None
    timeout: float = 20.0

    @property
    def key_configured(self) -> bool:
        return bool(self.api_key)

    def safe_summary(self) -> dict[str, Any]:
        return {
            "base_url": self.base_url,
            "model": self.model,
            "rerank_model": self.rerank_model,
            "key": "***" if self.key_configured else "",
            "key_configured": self.key_configured,
            "dimension": self.dimension,
        }


def load_embedding_settings(project_root: Path | None = None) -> EmbeddingSettings:
    """Load [embedding] settings from config.ini + config.local.ini + env overrides."""
    root = project_root or Path(__file__).resolve().parent.parent
    cp = configparser.ConfigParser(interpolation=None)
    for fname in ("config.ini", "config.local.ini"):
        cfg_path = root / fname
        if cfg_path.is_file():
            cp.read(cfg_path, encoding="utf-8")

    emb_sec = cp["embedding"] if "embedding" in cp else {}
    raw_base = (
        os.environ.get("AGENT_EMBEDDING_BASE_URL")
        or emb_sec.get("base_url", "")
        or ""
    ).strip()
    base_url = normalize_embedding_base_url(raw_base)
    model = (
        os.environ.get("AGENT_EMBEDDING_MODEL")
        or emb_sec.get("model", "")
        or ""
    ).strip()
    rerank_model = (
        os.environ.get("AGENT_RERANK_MODEL")
        or emb_sec.get("rerank_model", "")
        or ""
    ).strip()
    api_key = _clean_secret(
        os.environ.get("AGENT_EMBEDDING_API_KEY")
        or emb_sec.get("key", "")
        or ""
    )
    dim_raw = (
        os.environ.get("AGENT_EMBEDDING_DIM")
        or emb_sec.get("dimension", "")
        or ""
    ).strip()
    dim = int(dim_raw) if dim_raw.isdigit() else None
    return EmbeddingSettings(
        base_url=base_url,
        model=model,
        api_key=api_key,
        rerank_model=rerank_model,
        dimension=dim,
    )


def _upsert_ini_section_keys(
    path: Path,
    section: str,
    updates: dict[str, str],
    *,
    create_header: str = "",
) -> None:
    """Line-preserving INI updater that keeps unrelated comments and sections intact."""
    if not updates:
        return
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(create_header, encoding="utf-8")

    raw_text = path.read_text(encoding="utf-8")
    lines = raw_text.splitlines(keepends=True)
    out: list[str] = []
    cur_section: Optional[str] = None
    seen_keys: set[str] = set()
    section_found = False

    def _flush_missing(target_list: list[str]) -> None:
        for k, v in updates.items():
            if k not in seen_keys:
                rhs = f" {v}" if v != "" else ""
                target_list.append(f"{k} ={rhs}\n")
                seen_keys.add(k)

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if cur_section == section:
                _flush_missing(out)
            cur_section = stripped[1:-1].strip()
            if cur_section == section:
                section_found = True
            out.append(line)
            continue

        if cur_section == section and "=" in line and not stripped.startswith(("#", ";")):
            lhs, _ = line.split("=", 1)
            k_name = lhs.strip()
            if k_name in updates:
                val = updates[k_name]
                rhs = f" {val}" if val != "" else ""
                out.append(f"{lhs.rstrip()} ={rhs}\n")
                seen_keys.add(k_name)
                continue

        out.append(line)

    if cur_section == section:
        _flush_missing(out)
    elif not section_found:
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        if out and out[-1].strip():
            out.append("\n")
        out.append(f"[{section}]\n")
        _flush_missing(out)

    path.write_text("".join(out), encoding="utf-8")


def save_embedding_settings(
    *,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
    rerank_model: Optional[str] = None,
    api_key: Optional[str] = None,
    clear_key: bool = False,
    project_root: Path | None = None,
) -> EmbeddingSettings:
    """Persist [embedding] config: base_url/model/rerank_model -> config.ini, key -> config.local.ini only."""
    root = project_root or Path(__file__).resolve().parent.parent
    ini_path = root / "config.ini"
    local_path = root / "config.local.ini"

    public_updates: dict[str, str] = {}
    if base_url is not None:
        clean_base = normalize_embedding_base_url(base_url) if base_url.strip() else ""
        public_updates["base_url"] = clean_base
    if model is not None:
        public_updates["model"] = model.strip()
    if rerank_model is not None:
        public_updates["rerank_model"] = rerank_model.strip()

    if public_updates:
        _upsert_ini_section_keys(ini_path, "embedding", public_updates)
        # If config.local.ini already overrides [embedding] base_url/model/rerank_model, update it there too
        if local_path.is_file():
            cp_local = configparser.ConfigParser(interpolation=None)
            cp_local.read(local_path, encoding="utf-8")
            if "embedding" in cp_local:
                local_override = {
                    k: v for k, v in public_updates.items() if k in cp_local["embedding"]
                }
                if local_override:
                    _upsert_ini_section_keys(
                        local_path, "embedding", local_override, create_header=LOCAL_INI_HEADER
                    )

    if clear_key:
        _upsert_ini_section_keys(
            local_path, "embedding", {"key": ""}, create_header=LOCAL_INI_HEADER
        )
    elif api_key is not None:
        cleaned_key = _clean_secret(api_key)
        if cleaned_key:
            _upsert_ini_section_keys(
                local_path, "embedding", {"key": cleaned_key}, create_header=LOCAL_INI_HEADER
            )

    return load_embedding_settings(project_root=root)


def _is_rerank_model_id(model_id: str) -> bool:
    low = model_id.lower()
    return any(kw in low for kw in ("rerank", "bge-reranker", "gte-rerank"))


def _is_embedding_model_id(model_id: str) -> bool:
    low = model_id.lower()
    if _is_rerank_model_id(low):
        return False
    return any(
        kw in low
        for kw in ("bge", "embed", "m3", "e5", "gte", "jina", "nomic", "vector")
    )


async def fetch_embedding_models(
    *,
    base_url: str = "",
    api_key: str = "",
    project_root: Path | None = None,
    client: Optional[httpx.AsyncClient] = None,
) -> dict[str, Any]:
    """Fetch available models from /models and return embedding & rerank lists sorted by role."""
    saved = load_embedding_settings(project_root=project_root)
    eff_base = normalize_embedding_base_url(base_url) if base_url.strip() else saved.base_url
    submitted_key = _clean_secret(api_key)
    eff_key = submitted_key or saved.api_key

    if not eff_base:
        return {
            "ok": False,
            "models": [],
            "rerank_models": [],
            "count": 0,
            "current": saved.model,
            "current_rerank": saved.rerank_model,
            "note": "请先填写接口地址 (base_url)",
        }

    url = f"{eff_base}/models"
    headers = {"Content-Type": "application/json"}
    if eff_key:
        headers["Authorization"] = f"Bearer {eff_key}"

    try:
        if client is not None:
            resp = await client.get(url, headers=headers)
        else:
            trust_env = not is_local_or_private_host(url)
            async with httpx.AsyncClient(trust_env=trust_env, timeout=12.0) as local_client:
                resp = await local_client.get(url, headers=headers)
        if resp.status_code != 200:
            return {
                "ok": False,
                "models": [],
                "rerank_models": [],
                "count": 0,
                "current": saved.model,
                "current_rerank": saved.rerank_model,
                "note": f"网关返回 HTTP {resp.status_code}：{resp.text[:160]}",
            }
        data = resp.json()
        raw_ids: list[str] = []
        seen: set[str] = set()
        for item in data.get("data") or []:
            if isinstance(item, dict) and item.get("id"):
                mid = str(item["id"]).strip()
                if mid and mid not in seen:
                    seen.add(mid)
                    raw_ids.append(mid)

        emb_first = [m for m in raw_ids if _is_embedding_model_id(m)]
        rerank_first = [m for m in raw_ids if _is_rerank_model_id(m)]
        others = [
            m
            for m in raw_ids
            if not _is_embedding_model_id(m) and not _is_rerank_model_id(m)
        ]
        ordered_emb = emb_first + others + rerank_first
        ordered_rerank = rerank_first + others + emb_first
        note = f"Embedding {len(emb_first)} 个 · Rerank {len(rerank_first)} 个已分别置顶"
        return {
            "ok": bool(raw_ids),
            "models": ordered_emb,
            "rerank_models": ordered_rerank,
            "count": len(raw_ids),
            "embedding_count": len(emb_first),
            "rerank_count": len(rerank_first),
            "current": saved.model,
            "current_rerank": saved.rerank_model,
            "note": note if raw_ids else "接口返回为空模型列表",
        }
    except Exception as exc:
        return {
            "ok": False,
            "models": [],
            "rerank_models": [],
            "count": 0,
            "current": saved.model,
            "current_rerank": saved.rerank_model,
            "note": f"请求 /models 失败：{exc}",
        }
