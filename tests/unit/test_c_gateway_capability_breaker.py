"""Row 9 (x-capability, sent only when set) and row 8 (refusals do not open the embed breaker)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import httpx
import pytest

from rag.application.shared.gateway import (
    GatewayContext,
    GatewayDeadlineExceeded,
    GatewayInputTooLarge,
    GatewayQuotaRefused,
    GatewayResidencyRefused,
    GatewayUnavailable,
)
from rag.infrastructure.config import Settings
from rag.infrastructure.gateway.client import HttpModelGateway

TENANT = uuid4()
OK = {"data": [{"embedding": [1.0]}]}


def gw(handler: Any) -> HttpModelGateway:
    g = HttpModelGateway(Settings())
    g._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://gw.test")
    return g


async def _headers(ctx: GatewayContext) -> httpx.Headers:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=OK)

    await gw(handler).embed(["t"], ctx=ctx)
    return seen[0].headers


async def test_capability_header_is_sent_only_when_set() -> None:
    base = GatewayContext(plan="pro", tenant_id=TENANT, correlation_id="r:s:1")
    unset = await _headers(base)
    assert "x-capability" not in unset
    assert "x-capability" not in await _headers(
        GatewayContext(plan="pro", tenant_id=TENANT, correlation_id="r:s:1", capability="")
    )
    with_cap = await _headers(
        GatewayContext(plan="pro", tenant_id=TENANT, correlation_id="r:s:1", capability="drafting")
    )
    assert with_cap["x-capability"] == "drafting"
    # nothing else moves: the same headers minus the new one
    same = {k: v for k, v in with_cap.items() if k not in ("x-capability", "x-request-id")}
    assert same == {k: v for k, v in unset.items() if k != "x-request-id"}


def _status_handler(status: int, body: Any, calls: list[int]) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(status, json=body)

    return handler


REFUSALS = [
    (429, {}, GatewayQuotaRefused),
    (503, {"error": {"code": "residency_capacity"}}, GatewayResidencyRefused),
    (413, {}, GatewayInputTooLarge),
    (400, {"error": {"code": "context_length_exceeded"}}, GatewayInputTooLarge),
]


@pytest.mark.parametrize(("status", "body", "err"), REFUSALS)
async def test_refusals_never_open_the_breaker_and_are_not_retried(
    status: int, body: Any, err: type
) -> None:
    calls: list[int] = []
    g = gw(_status_handler(status, body, calls))
    for _ in range(7):  # past the threshold of five
        with pytest.raises(err):
            await g.embed(["t"], ctx=GatewayContext())
    assert len(calls) == 7  # one call each: no retry
    assert not g._embed_breaker.is_open


async def test_a_5xx_still_counts_and_opens_the_breaker() -> None:
    calls: list[int] = []
    g = gw(_status_handler(500, {}, calls))
    for _ in range(5):
        with pytest.raises(GatewayUnavailable):
            await g.embed(["t"], ctx=GatewayContext())
    assert g._embed_breaker.is_open
    with pytest.raises(GatewayUnavailable, match="breaker is open"):
        await g.embed(["t"], ctx=GatewayContext())


async def test_a_timeout_still_counts_and_opens_the_breaker() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    g = gw(handler)
    for _ in range(5):
        with pytest.raises(GatewayDeadlineExceeded):
            await g.embed(["t"], ctx=GatewayContext())
    assert g._embed_breaker.is_open
