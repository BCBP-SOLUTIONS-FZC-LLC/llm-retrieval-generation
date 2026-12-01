"""LLMResidencyDenial input: the counter moves only for a strict tenant's residency refusal."""

from __future__ import annotations

import httpx
import pytest

from rag.application.shared.gateway import GatewayContext, GatewayResidencyRefused
from rag.infrastructure.config import Settings
from rag.infrastructure.gateway.client import HttpModelGateway
from rag.infrastructure.observability.metrics import METRIC_NAMES, residency_denial_hook


def _gw(status: int, code: str, seen: list[int]) -> HttpModelGateway:
    g = HttpModelGateway(Settings())
    g._client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(status, json={"error": {"code": code}})
        ),
        base_url="http://gw.test",
    )
    g._on_residency_denial = lambda: seen.append(1)
    return g


@pytest.mark.parametrize(
    ("mode", "code", "expected"),
    [
        ("strict", "residency_capacity", 1),
        ("standard", "residency_capacity", 0),
        ("strict", "other", 0),
    ],
)
async def test_counts_only_strict_residency_refusals(mode: str, code: str, expected: int) -> None:
    seen: list[int] = []
    g = _gw(503, code, seen)
    with pytest.raises(Exception) as err:  # noqa: PT011 - the mapped refusal or unavailable
        await g.embed(["x"], ctx=GatewayContext(residency_mode=mode))
    assert (code != "residency_capacity") or isinstance(err.value, GatewayResidencyRefused)
    assert len(seen) == expected


def test_counter_is_registered_and_hook_is_off_without_metrics() -> None:
    assert "residency_denial_total" in METRIC_NAMES["counter"]
    assert residency_denial_hook(Settings(enable_metrics=False)) is None
