from __future__ import annotations

import uuid
from typing import Any, Optional

import httpx


class A2AClient:
    """Lightweight async A2A client for discovering remote Agent Cards and delegating tasks.

    Reference client for this project's A2A server. It has no production callers yet —
    only the test suite uses it — so treat it as an example of how to call the server
    rather than a maintained dependency.
    """

    def __init__(
        self,
        *,
        timeout: float = 30.0,
        headers: Optional[dict[str, str]] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.timeout = timeout
        self.headers = dict(headers or {})
        self.transport = transport

    def _make_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=self.timeout,
            headers=self.headers,
            transport=self.transport,
        )

    async def discover(self, base_url: str) -> dict[str, Any]:
        url = base_url.rstrip("/") + "/.well-known/agent.json"
        async with self._make_client() as client:
            res = await client.get(url)
            res.raise_for_status()
            return res.json()

    async def send_message(
        self,
        rpc_url: str,
        text: str,
        *,
        task_id: Optional[str] = None,
        data: Optional[dict[str, Any]] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        parts: list[dict[str, Any]] = []
        if text:
            parts.append({"kind": "text", "text": text})
        if isinstance(data, dict) and data:
            parts.append({"kind": "data", "data": data})
        msg: dict[str, Any] = {
            "role": "user",
            "messageId": uuid.uuid4().hex[:12],
            "parts": parts,
        }
        if task_id:
            msg["taskId"] = task_id
        params: dict[str, Any] = {"message": msg}
        if task_id:
            params["taskId"] = task_id
        if metadata:
            params["metadata"] = metadata
        payload = {
            "jsonrpc": "2.0",
            "id": uuid.uuid4().hex[:8],
            "method": "message/send",
            "params": params,
        }
        async with self._make_client() as client:
            res = await client.post(rpc_url, json=payload)
            res.raise_for_status()
            return res.json()

    async def get_task(self, rpc_url: str, task_id: str) -> dict[str, Any]:
        payload = {
            "jsonrpc": "2.0",
            "id": uuid.uuid4().hex[:8],
            "method": "tasks/get",
            "params": {"id": task_id},
        }
        async with self._make_client() as client:
            res = await client.post(rpc_url, json=payload)
            res.raise_for_status()
            return res.json()

    async def cancel_task(self, rpc_url: str, task_id: str) -> dict[str, Any]:
        payload = {
            "jsonrpc": "2.0",
            "id": uuid.uuid4().hex[:8],
            "method": "tasks/cancel",
            "params": {"id": task_id},
        }
        async with self._make_client() as client:
            res = await client.post(rpc_url, json=payload)
            res.raise_for_status()
            return res.json()
