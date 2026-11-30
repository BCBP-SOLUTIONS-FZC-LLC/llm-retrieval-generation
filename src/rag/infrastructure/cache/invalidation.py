"""Valkey eviction for the event consumers (§11.1): tenant-prefixed keys, SCAN never KEYS."""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any, Protocol
from uuid import UUID

from rag.infrastructure.iam.llm_context import user_context_key
from rag.infrastructure.tender.packs import pack_key


class _Valkey(Protocol):
    def delete(self, *keys: str) -> Awaitable[Any]: ...


class ValkeyProfileCache:
    """``ProfileCache``: drop ``{tenant}:pack:{domain}:current``, the latest-read entry.

    ``ValkeyPackCache`` stores a bundle under the version asked for (``current`` for a latest read)
    and under its own version. Only ``current`` goes stale on a publish: a published version never
    changes (Tender HLD §7.3), so a pinned entry stays right, and a run's pin lives in its row
    (EVT-4). ``language`` and ``concern`` ride the event but select nothing here: a profile has one
    compound version (§7.4) and no per-language read. The version dropped is not recorded in the
    key, so the answer is always ``None``.
    """

    def __init__(self, client: _Valkey) -> None:
        self._c = client

    async def invalidate(
        self, tenant_id: UUID, domain: str, language: str, concern: str
    ) -> str | None:
        """Drop the tenant's latest entry for the Domain (idempotent); the version is unknown."""
        await self._c.delete(pack_key(tenant_id, domain, None))
        return None


class ValkeyPlacementCache:
    """``PlacementCache``: ``DEL {tenant}:coll:{id}`` on a purge-epoch bump (§11.1)."""

    def __init__(self, client: _Valkey) -> None:
        self._c = client

    async def evict(self, tenant_id: UUID, collection_id: UUID) -> None:
        """Delete the one key."""
        await self._c.delete(f"{tenant_id}:coll:{collection_id}")


class ValkeyUserContextCache:
    """``UserContextCache``: ``DEL {tenant}:llmctx:{user}`` on a removed membership."""

    def __init__(self, client: _Valkey) -> None:
        self._c = client

    async def evict(self, tenant_id: UUID, user_id: UUID) -> None:
        """Delete the one key."""
        await self._c.delete(user_context_key(tenant_id, user_id))
