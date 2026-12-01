"""Tenant offboarding empties the tenant's Valkey key space on a real Valkey (§21.1).

The unit tests prove the scan pattern and the batching against a fake client. This proves a real
server honours ``SCAN MATCH`` and ``UNLINK`` the way the adapter assumes: one tenant's prefix goes,
the other tenant's entries stay. Needs Docker, or ``RAG_TEST_VALKEY_URL``.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from uuid import uuid4

import pytest

from rag.infrastructure.cache.valkey import ValkeyCache

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def valkey_url() -> Iterator[str]:
    """A running server's URL, or a throwaway container (the compose image)."""
    if url := os.environ.get("RAG_TEST_VALKEY_URL"):
        yield url
        return
    pytest.importorskip("testcontainers.core.container")
    from testcontainers.core.container import DockerContainer
    from testcontainers.core.waiting_utils import wait_for_logs

    try:
        with DockerContainer("valkey/valkey:8-alpine").with_exposed_ports(6379) as c:
            wait_for_logs(c, "Ready to accept connections", timeout=30)
            yield f"redis://{c.get_container_host_ip()}:{c.get_exposed_port(6379)}/0"
    except Exception as exc:  # no Docker daemon
        pytest.skip(f"Docker unavailable: {exc}")


async def test_evicting_one_tenant_leaves_the_other_tenants_entries(valkey_url: str) -> None:
    """Every kind of key a tenant owns goes, in volume; the other tenant's stay."""
    a, b = uuid4(), uuid4()
    cache = ValkeyCache(valkey_url)
    try:
        for tenant in (a, b):
            await cache.set(f"{tenant}:rset:abc", "set", 900)
            await cache.set(f"{tenant}:qemb:v1:embed:night work", "vector", 86_400)
            await cache.set(f"{tenant}:uctx:{uuid4()}", "ctx", 300)
        for i in range(1_100):  # more than one batch
            await cache.set(f"{a}:qref:{i}:method:v1", "q", 3_600)
        before = await cache.scope_version(a)
        assert before is not None

        assert await cache.evict_tenant(a) == 1_100 + 3 + 1  # the scope version is a key too

        assert [k async for k in cache._client.scan_iter(match=f"{a}:*")] == []
        assert len([k async for k in cache._client.scan_iter(match=f"{b}:*")]) == 3
        assert await cache.get(f"{b}:rset:abc") == "set"
        assert await cache.scope_version(a) != before  # re-minted: no old entry can match it
    finally:
        await cache.aclose()
