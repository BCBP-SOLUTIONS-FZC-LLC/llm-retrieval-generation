"""G2 #5: a hung Valkey is a miss within Settings.valkey_timeout_ms, never a hung request."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest

from rag.infrastructure.cache.valkey import ValkeyCache, build_cache
from rag.infrastructure.config import Settings

TIMEOUT_MS = 100


@pytest.fixture
async def silent_port() -> AsyncIterator[int]:
    """A TCP listener that accepts and never answers."""
    held: list[asyncio.StreamWriter] = []

    async def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        held.append(writer)  # keep the connection open; say nothing

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        for w in held:
            w.close()
        server.close()
        await server.wait_closed()


async def test_a_listener_that_never_answers_is_a_fast_failure_on_every_operation(
    silent_port: int,
) -> None:
    failures: list[str] = []
    cache = ValkeyCache(
        f"redis://127.0.0.1:{silent_port}/0", failures.append, timeout_ms=TIMEOUT_MS
    )
    tenant = uuid4()

    async def timed(coro) -> float:  # type: ignore[no-untyped-def]
        started = time.monotonic()
        await asyncio.wait_for(coro, 5)  # a hang fails the test instead of the run
        return time.monotonic() - started

    try:
        assert await asyncio.wait_for(cache.get("k"), 5) is None
        for coro in (
            cache.get("k"),
            cache.set("k", "v", 5),
            cache.scope_version(tenant),
            cache.invalidate_scope(tenant),
        ):
            assert await timed(coro) < 1.0  # about the timeout (invalidate retries once)
    finally:
        await cache.aclose()
    assert failures.count("get") >= 3 and "set" in failures  # every one counted as a failure


def test_the_built_cache_takes_its_timeout_from_settings() -> None:
    cache = build_cache(Settings(valkey_url="redis://localhost:1/0", valkey_timeout_ms=321))
    assert cache is not None
    kwargs = cache._client.connection_pool.connection_kwargs
    assert kwargs["socket_timeout"] == kwargs["socket_connect_timeout"] == 0.321
