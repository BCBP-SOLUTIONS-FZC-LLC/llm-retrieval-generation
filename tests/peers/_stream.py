"""Helpers of the stream-gateway peer test: real envelopes, real tickets, a real SSE reader."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any
from uuid import uuid4

import httpx
from eventcommon import Envelope, new_envelope

SOURCE = "llm-retrieval-generation"
ROUTE = "/api/v1/internal/events"
# The gateway reads the caller from the mesh certificate header (caller_identity.go), which the
# mesh sidecar adds in a real deployment: `<namespace>/<service account>` of the SPIFFE URI.
MESH_CERT = {
    "X-Forwarded-Client-Cert": "By=spiffe://cluster.local/ns/x/sa/y;"
    "URI=spiffe://cluster.local/ns/llm-retrieval-generation/sa/llm-retrieval-generation"
}


def envelope(
    tenant: str, payload: dict[str, Any], event_type: str = "GenerationProgressed"
) -> Envelope[Any]:
    """A real ``Envelope`` as the outbox makes it (``new_envelope``)."""
    return new_envelope(event_type, SOURCE, payload, tenant_id=tenant)


def to_user(user: str, **extra: Any) -> dict[str, Any]:
    """A payload that names its reader, as routing.yaml says every listed event must."""
    return {"recipients": [{"kind": "user", "id": user}], **extra}


def system_headers(tenant: str, role: str, *, mesh: bool = False) -> dict[str, str]:
    headers = {
        "x-user-id": role,
        "x-tenant-roles": role,
        "x-tenant-id": tenant,
        "content-type": "application/json",
    }
    return {**headers, **MESH_CERT} if mesh else headers


async def post(base: str, env: Envelope[Any], headers: dict[str, str]) -> httpx.Response:
    async with httpx.AsyncClient(base_url=base, timeout=10) as client:
        return await client.post(ROUTE, content=env.to_json(), headers=headers)


async def mint_ticket(client: httpx.AsyncClient, tenant: str, user: str) -> str:
    response = await client.post(
        "/api/v1/stream/tickets", headers={"x-user-id": user, "x-tenant-id": tenant}
    )
    assert response.status_code == 201, response.text
    return str(response.json()["ticket"])


class Sse:
    """One user's open SSE stream; ``frames`` are the ``(event, id, data)`` it has received."""

    def __init__(self, base: str, tenant: str, user: str) -> None:
        self.base, self.tenant, self.user = base, tenant, user
        self.frames: list[dict[str, str]] = []
        self._opened = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def _run(self) -> None:
        async with httpx.AsyncClient(base_url=self.base, timeout=None) as client:
            ticket = await mint_ticket(client, self.tenant, self.user)
            async with client.stream("GET", "/api/v1/stream", params={"ticket": ticket}) as resp:
                assert resp.status_code == 200
                self._opened.set()
                frame: dict[str, str] = {}
                async for line in resp.aiter_lines():
                    if line == "":
                        if frame:
                            self.frames.append(frame)
                        frame = {}
                    elif not line.startswith(":"):
                        key, _, value = line.partition(": ")
                        frame[key] = frame.get(key, "") + value

    async def __aenter__(self) -> Sse:
        self._task = asyncio.create_task(self._run())
        await asyncio.wait_for(self._opened.wait(), 10)
        await asyncio.sleep(0.5)  # the gateway starts reading the user's stream after the headers
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self._task is not None
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError, httpx.HTTPError):
            await self._task

    async def settle(self, seconds: float = 2.5) -> list[dict[str, str]]:
        await asyncio.sleep(seconds)
        return self.frames


def ids() -> tuple[str, str]:
    return str(uuid4()), str(uuid4())
