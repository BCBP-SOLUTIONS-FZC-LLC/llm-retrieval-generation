"""Ports of ``corpusscope``: collection store, TAC-4, scope cache."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Protocol
from uuid import UUID

from rag.corpusscope.model import CollectionRow, Level


class CollectionStore(Protocol):
    """Reads ``collections`` and active generations from the PRIMARY (SCOPE-10)."""

    async def load(self, tenant_id: UUID) -> list[CollectionRow]:
        """Every row of ``tenant_id`` plus the PLATFORM reference rows, whatever their status.

        Runs in one read transaction under RLS with the tenant GUC bound. Raises on an
        unreachable store; the resolver turns that into ``ScopeStoreUnavailable``.
        """
        ...


class TenderAccess(Protocol):
    """TAC-4: the overlay grant for ``(tenant, tender, principal)`` (CG-1, CG-11)."""

    async def level(self, tenant_id: UUID, tender_id: UUID, principal_id: UUID) -> str | None:
        """``view`` / ``edit`` / ``approve``, or ``None`` for a successful no-access answer (CG-5).

        Raises where unreachable or unintelligible.
        """
        ...


class ScopeCache(Protocol):
    """A string cache with a TTL. A failing cache must behave as a miss, never raise."""

    async def get(self, key: str) -> str | None:
        """The value, or ``None``."""
        ...

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        """Store ``value`` for ``ttl_seconds``."""
        ...

    async def scope_version(self, tenant_id: UUID) -> str | None:
        """The tenant's current corpus version, or ``None`` where it cannot be read.

        An opaque token that changes whenever the tenant's collections change (§11.1). A resolution
        is cached with the version read *before* it loaded its rows and served only while the
        version is unchanged, so an entry that raced a write is never served. ``None`` means the
        cache cannot vouch for an entry: the resolver then neither reads nor writes it.
        """
        ...


class GrantProjector(Protocol):
    """Records TAC-4 answers for diagnosis (CG-11, P-3). Never an authority (CG-2).

    Supplied only by the API wiring (``project_grants=True``), where the pool is ``rag_app``. The
    Worker Pool's engine passes none: its role has no grant on the table. Best effort: the resolver
    neither awaits it nor reads its result, and an error here changes nothing about a resolution.
    """

    async def project(
        self,
        tenant_id: UUID,
        principal_id: UUID,
        answers: Mapping[UUID, tuple[Level | None, datetime]],
    ) -> None:
        """Record one resolution's answers together: collection id to ``(level, answered_at)``.

        ``level`` is ``answer`` or ``generate``, or ``None`` for access that is gone;
        ``answered_at`` is when TAC-4 was read, and an older answer never overwrites a newer one.
        The tenant is the transaction's, not an argument's: ``tenant_id`` is for logging only.
        """
        ...
