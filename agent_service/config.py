from __future__ import annotations

import configparser
import ipaddress
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from langchain_openai import ChatOpenAI

_VER_SUFFIX_RE = re.compile(r"/v\d+$")
_PLACEHOLDER_SECRET_RE = re.compile(r"^(\{\{.*\}\}|\*+)$")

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
    token_budget: int = 24000
    max_wall_time: float = 90.0
    context_max_tokens: int = 8000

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
            "token_budget": self.token_budget,
            "max_wall_time": self.max_wall_time,
            "context_max_tokens": self.context_max_tokens,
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
    token_budget = max(2000, _int_cfg("AGENT_TOKEN_BUDGET", "token_budget", 24000))
    max_wall_time = max(10.0, _float_cfg("AGENT_MAX_WALL_TIME", "max_wall_time", 90.0))
    context_max_tokens = max(
        2000, _int_cfg("AGENT_CONTEXT_MAX_TOKENS", "context_max_tokens", 8000)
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
        token_budget=token_budget,
        max_wall_time=max_wall_time,
        context_max_tokens=context_max_tokens,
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
    if settings.base_url and is_local_or_private_host(settings.base_url):
        kwargs["http_client"] = httpx.Client(trust_env=False, timeout=settings.timeout)
        kwargs["http_async_client"] = httpx.AsyncClient(trust_env=False, timeout=settings.timeout)
    return ChatOpenAI(**kwargs)
