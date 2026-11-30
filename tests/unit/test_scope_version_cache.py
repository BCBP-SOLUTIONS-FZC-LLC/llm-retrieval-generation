"""``ValkeyCache``'s corpus version: the half of scope-cache invalidation that lives in Valkey.

The resolver stores an entry with the version it read before it loaded its rows and serves it only
while the version is unchanged (``test_corpusscope_resolver``). These tests pin the adapter that
supplies and moves that version: it is minted on first read, joined with the platform's, never
reused after Valkey loses it, and a failure on either side is loud or safe as the case needs.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from rag.corpusscope import PLATFORM
from rag.infrastructure.cache import valkey
from rag.infrastructure.cache.valkey import ValkeyCache, scope_version_key


class FakeRedis:
    """The four commands the adapter uses; ``down`` makes every one raise."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.down = False

    def _check(self) -> None:
        if self.down:
            raise ConnectionError("valkey down")

    async def get(self, key: str) -> str | None:
        self._check()
        return self.data.get(key)

    async def mget(self, keys: tuple[str, ...]) -> list[str | None]:
        self._check()
        return [self.data.get(k) for k in keys]

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        self._check()
        if nx and key in self.data:
            return False
        self.data[key] = value
        return True


def cache_over(client: FakeRedis, failures: list[str] | None = None) -> ValkeyCache:
    cache = ValkeyCache("redis://localhost:1/0", None if failures is None else failures.append)
    cache._client = client  # type: ignore[assignment]
    return cache


async def test_the_version_is_minted_on_first_read_for_the_tenant_and_the_platform() -> None:
    client, tenant = FakeRedis(), uuid4()
    version = await cache_over(client).scope_version(tenant)
    assert version is not None
    assert set(client.data) == {scope_version_key(tenant), scope_version_key(PLATFORM)}
    assert (
        version
        == f"{client.data[scope_version_key(tenant)]}.{client.data[scope_version_key(PLATFORM)]}"
    )


async def test_it_is_stable_until_a_write_and_keys_are_tenant_prefixed() -> None:
    client, tenant = FakeRedis(), uuid4()
    cache = cache_over(client)
    first = await cache.scope_version(tenant)
    assert await cache.scope_version(tenant) == first
    assert scope_version_key(tenant).startswith(f"{tenant}:")  # §4.10: every key is tenant-prefixed


async def test_a_tenants_write_moves_its_own_version_and_nobody_elses() -> None:
    client, mine, theirs = FakeRedis(), uuid4(), uuid4()
    cache = cache_over(client)
    before_mine, before_theirs = await cache.scope_version(mine), await cache.scope_version(theirs)
    await cache.invalidate_scope(mine)
    assert await cache.scope_version(mine) != before_mine
    assert await cache.scope_version(theirs) == before_theirs


async def test_a_platform_write_moves_every_tenants_version() -> None:
    """The reference collection belongs to everyone, so its writes must reach every tenant."""
    client, a, b = FakeRedis(), uuid4(), uuid4()
    cache = cache_over(client)
    before = [await cache.scope_version(t) for t in (a, b)]
    await cache.invalidate_scope(PLATFORM)
    after = [await cache.scope_version(t) for t in (a, b)]
    assert all(x != y for x, y in zip(before, after, strict=True))


async def test_a_version_lost_to_eviction_is_never_the_old_one_again() -> None:
    """A counter would restart at the same value and revive entries made before the write."""
    client, tenant = FakeRedis(), uuid4()
    cache = cache_over(client)
    seen = {await cache.scope_version(tenant)}
    for _ in range(3):
        await cache.invalidate_scope(tenant)
        seen.add(await cache.scope_version(tenant))
        del client.data[scope_version_key(tenant)]  # Valkey drops it under memory pressure
        seen.add(await cache.scope_version(tenant))
    assert len(seen) == 7  # every version observed is new


async def test_a_flushed_valkey_mints_again_and_does_not_fail() -> None:
    client, tenant = FakeRedis(), uuid4()
    cache = cache_over(client)
    before = await cache.scope_version(tenant)
    client.data.clear()
    after = await cache.scope_version(tenant)
    assert after is not None and after != before


async def test_an_outage_is_no_version_and_the_failure_is_counted() -> None:
    """``None`` makes the resolver bypass the cache; the metric says it happened."""
    client, failures = FakeRedis(), []
    client.down = True
    assert await cache_over(client, failures).scope_version(uuid4()) is None
    assert failures == ["get"]


async def test_a_failed_invalidation_never_raises_is_counted_and_is_logged_every_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The write has committed. The 60 s TTL is then the bound, so each failure must be seen."""
    lines: list[tuple[str, dict[str, Any]]] = []

    class Rec:
        def warning(self, event: str, **fields: Any) -> None:
            lines.append((event, fields))

        def info(self, *_: Any, **__: Any) -> None: ...

    monkeypatch.setattr(valkey, "log", Rec())
    client, failures, tenant = FakeRedis(), [], uuid4()
    client.down = True
    cache = cache_over(client, failures)
    await cache.invalidate_scope(tenant)
    await cache.invalidate_scope(tenant)  # a second in the same outage: still logged
    assert failures == ["set", "set"]
    evictions = [f for e, f in lines if e == "scope_cache_eviction_failed"]
    assert evictions == [{"tenant_id": str(tenant), "error_type": "ConnectionError"}] * 2


async def test_a_half_minted_version_is_no_version() -> None:
    """If a key cannot be read back, nothing vouches for an entry."""

    class Lossy(FakeRedis):
        async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
            return True  # accepted, never stored

    assert await cache_over(Lossy()).scope_version(uuid4()) is None


async def test_a_blip_on_invalidation_is_retried_once_and_two_failures_are_logged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Blip(FakeRedis):
        def __init__(self, fail: int) -> None:
            super().__init__()
            self.fail = fail

        async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
            if self.fail:
                self.fail -= 1
                raise ConnectionError("blip")
            return await super().set(key, value, ex, nx)

    tenant, lines = uuid4(), []

    class Rec:
        def warning(self, event: str, **fields: Any) -> None:
            lines.append(event)

        def info(self, *_: Any, **__: Any) -> None: ...

    monkeypatch.setattr(valkey, "log", Rec())
    once = Blip(1)
    await cache_over(once).invalidate_scope(tenant)
    assert scope_version_key(tenant) in once.data and lines == []  # the retry landed
    twice = Blip(2)
    await cache_over(twice).invalidate_scope(tenant)
    assert scope_version_key(tenant) not in twice.data
    assert lines.count("scope_cache_eviction_failed") == 1  # beside the outage line
