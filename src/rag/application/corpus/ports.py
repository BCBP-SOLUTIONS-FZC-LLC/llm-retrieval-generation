"""Outbound ports of the corpus module (in addition to the domain's repository ports)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from rag.application.corpus.dtos import ModelCatalogueDto
from rag.domain.corpus.collection import Collection
from rag.domain.corpus.repositories import (
    CollectionRepository,
    GrantRepository,
    IndexGenerationRepository,
    RetentionRepository,
    TenantLifecycleRepository,
    TenantStateWatermarkRepository,
    TenderDepartmentsRepository,
)
from rag.domain.shared.identity import RequestIdentity

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    """The default ``Clock``."""
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class CorpusRepositories:
    """The repositories of ``llm_corpus``; all are used with one transaction handle."""

    collections: CollectionRepository
    generations: IndexGenerationRepository
    grants: GrantRepository
    retention: RetentionRepository
    lifecycle: TenantLifecycleRepository
    tender_departments: TenderDepartmentsRepository
    state_watermarks: TenantStateWatermarkRepository


class ScopeResolver(Protocol):
    """Which collections the caller may see (§6.2 scope resolution; ``corpusscope`` implements it).

    P-1, P-2, P-3 and P-6 find a collection only through this port, so an absent and an
    ungranted collection are both ``404`` (CG-8). Status filtering (COL-10) is the resolver's.
    """

    async def visible_collection_ids(
        self, identity: RequestIdentity, *, only: UUID | None = None
    ) -> tuple[UUID, ...]:
        """Ids in the caller's resolved scope; with ``only``, ``()`` or ``(only,)``."""
        ...


class ScopeInvalidator(Protocol):
    """Drops the tenant's cached scope resolutions after a write to its collections (§11.1).

    Called once the write has committed, never inside the transaction, and never raises: a failure
    is the adapter's to log, and the cache's 60 s TTL is then the bound.
    """

    async def invalidate_scope(self, tenant_id: UUID) -> None:
        """Make every resolution cached for ``tenant_id`` before now a miss."""
        ...


class TenantCacheEvictor(Protocol):
    """Drops every cache entry of a purged tenant (§21.1, "What a tenant purge covers").

    Valkey keys are tenant-prefixed without exception (§4.10, §11.1), so the tenant's whole set is
    its ``{tenant_id}:`` prefix. Never raises: the offboarding has committed, and the longest TTL
    (24 h, the query embedding) is the bound where the eviction fails.
    """

    async def evict_tenant(self, tenant_id: UUID) -> int:
        """Delete every entry under the tenant's prefix; the number deleted (0 on a failure)."""
        ...


class PointCounter(Protocol):
    """Counts a tender's points in its source collection (Qdrant read, §5.7.16 C-I8)."""

    async def count_tender_points(self, source: Collection) -> int:
        """Points of ``source.tender_id`` in ``source``'s physical collection."""
        ...


class ModelCatalogue(Protocol):
    """The Model Gateway's catalogue; this service holds no model list of its own (C-M1)."""

    async def list_models(self) -> ModelCatalogueDto:
        """Raises ``DomainError(INFERENCE_UNAVAILABLE)`` where the catalogue cannot be read."""
        ...
