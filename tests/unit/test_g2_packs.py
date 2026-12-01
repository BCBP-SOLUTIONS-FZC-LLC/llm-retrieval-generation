"""G2 #48: one overall deadline on a Tender pack read."""

from __future__ import annotations

import asyncio
import time
from uuid import uuid4

import httpx
import pytest

from rag.domain.packs.profile import PackUnavailable
from rag.infrastructure.tender import packs
from rag.infrastructure.tender.packs import HttpPackResolver


async def test_48_a_slow_tender_is_bounded_by_the_total_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """3 attempts x 2 s (and backoff) used to be 6.4 s: now the whole fetch has one bound."""
    monkeypatch.setattr(packs, "TOTAL_DEADLINE_SECONDS", 0.2)
    calls = 0

    async def slow(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.15)
        return httpx.Response(503)

    r = HttpPackResolver("http://tender.test", None, backoff=(0.05, 0.05))
    r._client = httpx.AsyncClient(
        transport=httpx.MockTransport(slow), base_url="http://tender.test"
    )
    started = time.monotonic()
    with pytest.raises(PackUnavailable):
        await r.resolve(uuid4(), domain="civil")
    assert time.monotonic() - started < 0.5 and calls < 3  # cut off, not run to the end


def test_48_the_total_deadline_is_above_one_attempt_and_below_the_old_worst_case() -> None:
    assert packs.TIMEOUT_SECONDS < packs.TOTAL_DEADLINE_SECONDS < 6.0
