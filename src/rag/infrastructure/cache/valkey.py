"""Valkey-backed string cache (§11). Every failure is a miss: correctness never depends on it."""

from __future__ import annotations

import time
from collections.abc import Callable
from uuid import UUID, uuid4

import redis.asyncio as redis
from fastapicommon.logging import get_logger

from rag.corpusscope import PLATFORM
from rag.infrastructure.config import Settings
from rag.infrastructure.observability.metrics import cache_failure_hook

log = get_logger("rag.cache")
LOG_EVERY_SECONDS = 60.0


def scope_version_key(tenant_id: UUID) -> str:
    """The tenant's corpus version (§11.1), tenant-prefixed like every key (§4.10)."""
    return f"{tenant_id}:scopever"


class ValkeyCache:
    """Satisfies ``corpusscope.ScopeCache`` and the application's ``KeyValueCache``.

    The connection is lazy (no I/O at construction). Keys are tenant-prefixed by the callers
    (§4.10); a Valkey outage bypasses to the source (§11.4).
    """

    def __init__(
        self,
        url: str,
        on_failure: Callable[[str], None] | None = None,
        *,
        timeout_ms: int = 250,
    ) -> None:
        # A hung Valkey is a miss within the bound, not a hung request (#5): connect and read.
        seconds = timeout_ms / 1000
        self._client: redis.Redis = redis.from_url(
            url,
            decode_responses=True,
            socket_connect_timeout=seconds,
            socket_timeout=seconds,
        )
        self._on_failure = on_failure
        self._down = False
        self._last_logged = float("-inf")
        self._logged = False

    def _failed(self, op: str, exc: Exception) -> None:
        """Count every failure; log the first after a healthy spell (an outage is never silent)."""
        if self._on_failure:
            self._on_failure(op)
        if self._down:
            return
        self._down = True
        now = time.monotonic()
        if now - self._last_logged >= LOG_EVERY_SECONDS:  # a flapping Valkey must not flood
            self._last_logged = now
            self._logged = True
            log.warning("cache_unavailable", op=op, error_type=type(exc).__name__)
        else:
            self._logged = False

    def _ok(self) -> None:
        if self._down:
            self._down = False
            if self._logged:  # a recovery line only for an outage that was announced
                log.info("cache_recovered")

    async def get(self, key: str) -> str | None:
        """The value, or ``None`` on a miss or any error."""
        try:
            value = await self._client.get(key)
        except Exception as exc:
            self._failed("get", exc)
            return None
        self._ok()
        return value if isinstance(value, str) else None

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        """Best-effort store with a TTL."""
        try:
            await self._client.set(key, value, ex=ttl_seconds)
        except Exception as exc:
            self._failed("set", exc)
        else:
            self._ok()

    async def scope_version(self, tenant_id: UUID) -> str | None:
        """The tenant's corpus version, minted on first read; ``None`` where Valkey fails.

        It joins the tenant's own version and the platform's, because the reference collection
        belongs to every tenant and a write to it must reach all of them. Versions are random and
        never reused: a counter would let an entry made before a write match again after Valkey
        evicted the key under memory pressure, and a fresh random value cannot.
        """
        keys = (scope_version_key(tenant_id), scope_version_key(PLATFORM))
        try:
            versions = await self._client.mget(keys)
            if any(v is None for v in versions):  # first read, or a key was evicted or flushed
                for key, held in zip(keys, versions, strict=True):
                    if held is None:
                        await self._client.set(key, uuid4().hex, nx=True)
                versions = await self._client.mget(keys)
        except Exception as exc:
            self._failed("get", exc)
            return None
        self._ok()
        parts = [v for v in versions if isinstance(v, str) and v]
        return ".".join(parts) if len(parts) == len(keys) else None

    async def evict_tenant(self, tenant_id: UUID) -> int:
        """Delete every key under ``{tenant_id}:`` (§21.1); the number deleted, 0 on a failure.

        Every key is tenant-prefixed (§4.10), so the full-uuid prefix reaches this tenant's entries
        and no other tenant's. ``SCAN`` and ``UNLINK`` in batches, never ``KEYS``. Never raises:
        the offboarding has committed, so a failure is logged every time and the longest TTL
        (24 h, the query embedding) is the bound.
        """
        deleted = 0
        try:
            batch: list[str] = []
            async for key in self._client.scan_iter(match=f"{tenant_id}:*", count=500):
                batch.append(key)
                if len(batch) >= 500:
                    deleted += int(await self._client.unlink(*batch))
                    batch = []
            if batch:
                deleted += int(await self._client.unlink(*batch))
        except Exception as exc:
            self._failed("evict_tenant", exc)
            log.warning(
                "tenant_cache_eviction_failed",
                tenant_id=str(tenant_id),
                deleted=deleted,
                error_type=type(exc).__name__,
            )
            return deleted
        self._ok()
        return deleted

    async def invalidate_scope(self, tenant_id: UUID) -> None:
        """Move the corpus version on, so no cached scope resolution is served (§11.1).

        ``PLATFORM`` moves the platform's version, which every tenant's version includes. Called
        **after** the write committed. Never raises: the write has happened and must not be failed
        by a cache. A failure is logged every time (it is the one place a revoked scope can outlive
        the write) and the entry's own 60 s TTL is then the bound.
        """
        try:
            try:
                await self._client.set(scope_version_key(tenant_id), uuid4().hex)
            except Exception:  # noqa: BLE001 - one more try: a blip should not cost 60 s of stale scope
                await self._client.set(scope_version_key(tenant_id), uuid4().hex)
        except Exception as exc:
            self._failed("set", exc)
            log.warning(
                "scope_cache_eviction_failed",
                tenant_id=str(tenant_id),
                error_type=type(exc).__name__,
            )
        else:
            self._ok()

    async def aclose(self) -> None:
        """Close the connection pool."""
        try:
            await self._client.aclose()
        except Exception:  # noqa: S110
            pass


def build_cache(settings: Settings) -> ValkeyCache | None:
    """``None`` where no Valkey URL is configured (every cache then bypasses to source)."""
    if not settings.valkey_url:
        return None
    return ValkeyCache(
        settings.valkey_url,
        cache_failure_hook(settings),
        timeout_ms=settings.valkey_timeout_ms,
    )
