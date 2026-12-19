from __future__ import annotations

import asyncio
import json
from typing import Any, Awaitable, Callable, Literal, Optional, TypeVar

import httpx
from pydantic import ValidationError

ToolErrorCode = Literal[
    "INVALID_ARGS",
    "UPSTREAM_TIMEOUT",
    "UPSTREAM_5XX",
    "UPSTREAM_4XX",
    "CONFLICT_BUSY",
    "AUTH_REQUIRED",
    "POLICY_DENIED",
    "USER_REJECTED",
    "CIRCUIT_OPEN",
    "RATE_LIMITED",
    "INTERNAL_ERROR",
]

T = TypeVar("T")


class ToolExecutionError(Exception):
    """Unified structured error raised or serialized by all agent tools."""

    def __init__(
        self,
        code: ToolErrorCode,
        message: str,
        *,
        retryable: bool = False,
        hint_for_llm: str = "",
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code: ToolErrorCode = code
        self.message = message
        self.retryable = retryable
        self.hint_for_llm = hint_for_llm
        self.status_code = status_code

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "error": self.message,
            "error_code": self.code,
            "retryable": self.retryable,
        }
        if self.hint_for_llm:
            payload["hint_for_llm"] = self.hint_for_llm
        if self.status_code is not None:
            payload["status_code"] = self.status_code
        return payload

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)


def classify_exception(
    exc: Exception,
    *,
    tool_name: str = "",
) -> ToolExecutionError:
    """Map raw network/HTTP/validation exceptions into a structured ToolExecutionError."""
    if isinstance(exc, ToolExecutionError):
        return exc

    prefix = f"{tool_name} " if tool_name else ""

    if isinstance(exc, httpx.TimeoutException):
        return ToolExecutionError(
            "UPSTREAM_TIMEOUT",
            f"{prefix}请求上游服务超时：{exc}",
            retryable=True,
            hint_for_llm="上游接口响应超时，可缩小查询范围或如实告知用户稍后重试。",
        )

    if isinstance(exc, (httpx.ConnectError, httpx.NetworkError)):
        return ToolExecutionError(
            "UPSTREAM_5XX",
            f"{prefix}无法连接本地数据服务：{exc}",
            retryable=True,
            hint_for_llm="本地数据服务暂时不可达，请告知用户检查后台服务状态。",
        )

    if isinstance(exc, httpx.HTTPStatusError):
        st = exc.response.status_code
        detail = ""
        try:
            data = exc.response.json()
            if isinstance(data, dict):
                detail = str(data.get("error") or data.get("detail") or data.get("message") or "")
        except Exception:
            detail = exc.response.text[:160].strip()

        if st in (401, 403):
            return ToolExecutionError(
                "AUTH_REQUIRED",
                detail or f"{prefix}写保护未解锁或 Token 无效 (HTTP {st})",
                retryable=False,
                status_code=st,
                hint_for_llm="写操作需要有效 X-Radar-token，请提示用户先在控制台右上角解锁写保护。",
            )
        if st == 409:
            return ToolExecutionError(
                "CONFLICT_BUSY",
                detail or "当前已有正在运行的后台任务，请稍候再试。",
                retryable=False,
                status_code=st,
                hint_for_llm="后台任务队列正忙，不要重复重试，告知用户等待当前任务结束即可。",
            )
        if st in (400, 422):
            return ToolExecutionError(
                "INVALID_ARGS",
                detail or f"{prefix}请求参数无效 (HTTP {st})",
                retryable=False,
                status_code=st,
                hint_for_llm="请检查并修正工具参数后重新尝试。",
            )
        if st == 429 or st >= 500:
            return ToolExecutionError(
                "UPSTREAM_5XX",
                detail or f"{prefix}上游服务异常 (HTTP {st})",
                retryable=True,
                status_code=st,
                hint_for_llm="上游接口临时异常，请不要重复死循环重试。",
            )
        return ToolExecutionError(
            "UPSTREAM_4XX",
            detail or f"{prefix}请求失败 (HTTP {st})",
            retryable=False,
            status_code=st,
            hint_for_llm="请核对参数或接口可用性。",
        )

    if isinstance(exc, (ValidationError, ValueError, TypeError)):
        return ToolExecutionError(
            "INVALID_ARGS",
            f"{prefix}参数校验失败：{exc}",
            retryable=False,
            hint_for_llm="请根据参数 Schema 修正输入字段类型和取值。",
        )

    return ToolExecutionError(
        "INTERNAL_ERROR",
        f"{prefix}执行异常：{exc}",
        retryable=False,
        hint_for_llm="工具内部异常，请如实向用户说明。",
    )


async def request_with_retry(
    fn: Callable[[], Awaitable[T]],
    *,
    max_retries: int = 1,
    base_delay: float = 0.25,
    allow_retry: bool = True,
    tool_name: str = "",
    circuit_breaker: Optional[Any] = None,
) -> T:
    """Invoke an async request with classified retry and optional circuit breaker protection."""
    if circuit_breaker is not None and not circuit_breaker.allow_request():
        prefix = f"{tool_name} " if tool_name else ""
        raise ToolExecutionError(
            "CIRCUIT_OPEN",
            f"{prefix}依赖服务已触发熔断保护，请稍后再试。",
            retryable=False,
            hint_for_llm="上游服务暂时熔断，请勿继续重复调用，直接向用户说明情况。",
        )

    attempts = 1 + (max(0, max_retries) if allow_retry else 0)
    last_err: Optional[ToolExecutionError] = None

    for idx in range(attempts):
        try:
            result = await fn()
            if circuit_breaker is not None:
                circuit_breaker.record_success()
            return result
        except Exception as exc:
            err = classify_exception(exc, tool_name=tool_name)
            last_err = err
            if not allow_retry or not err.retryable or idx >= attempts - 1:
                if circuit_breaker is not None and err.code in ("UPSTREAM_TIMEOUT", "UPSTREAM_5XX"):
                    circuit_breaker.record_failure()
                raise err from exc
            await asyncio.sleep(base_delay * (2**idx))

    assert last_err is not None
    raise last_err


def extract_tool_error(raw_output: str) -> Optional[dict[str, Any]]:
    """Inspect a tool JSON string and return structured error metadata if failed."""
    if not raw_output:
        return None
    try:
        data = json.loads(raw_output)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("ok") is False or data.get("error") or data.get("error_code"):
        return {
            "error": str(data.get("error") or "工具调用异常"),
            "error_code": str(data.get("error_code") or "INTERNAL_ERROR"),
            "retryable": bool(data.get("retryable", False)),
        }
    return None
