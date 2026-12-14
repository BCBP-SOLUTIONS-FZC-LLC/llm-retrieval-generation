"""Dense search and entity counts over Qdrant, through ``corpusscope`` only (DEP-1, SCOPE-1)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapicommon.logging import get_logger

from rag.application.retrieval.ports import SearchHalfError, half_failure
from rag.corpusscope import (
    DenseHit,
    PhysicalCollectionMissing,
    QdrantScopedReader,
    ScopeToken,
)
from rag.corpusscope.model import TYPE_REFERENCE, TYPE_TENANT
from rag.domain.retrieval.candidate import Candidate
from rag.domain.retrieval.plan import StructuralFilters
from rag.domain.retrieval.scope import ResolvedScope
from rag.infrastructure.resilience import CircuitBreaker

SEARCH_TIMEOUT = 0.2  # §14.3: Qdrant search and the entity count, no retry
LOG_EVERY_SECONDS = 60.0
log = get_logger(__name__)
_last_missing_logged = float("-inf")


def _not_loaded(missing: PhysicalCollectionMissing) -> bool:
    """Whether a missing vector collection is an empty corpus (SCOPE-12); logged once a minute.

    A ``reference`` collection exists as a row for every tenant from the start (migration ``0005``)
    but is loaded only when the platform decides to (COL-3, COL-5); a ``tenant`` collection is
    created ``active`` before any document is indexed (#67). Both are empty until then. A tender
    collection that has an active generation and no vectors is an Ingestion inconsistency: it is
    a fault for the request, never a failure of Qdrant, so the caller raises it after the breaker.
    Logged at most once a minute: it is true of every search until something is loaded.
    """
    global _last_missing_logged  # noqa: PLW0603 - a process-wide throttle, like the cache's
    if missing.collection_type not in (TYPE_REFERENCE, TYPE_TENANT):
        return False
    now = time.monotonic()
    if now - _last_missing_logged >= LOG_EVERY_SECONDS:
        _last_missing_logged = now
        log.warning(
            f"{missing.collection_type}_collection_not_loaded",
            collection_id=str(missing.collection_id),
        )
    return True


def _token(scope: ResolvedScope) -> ScopeToken:
    handle = scope.handle
    if not isinstance(handle, ScopeToken):
        raise SearchHalfError("the scope carries no token")
    return handle


def to_candidate(hit: DenseHit, collection_id: UUID, weight: Any) -> Candidate | None:
    """A point as a candidate; a point missing a field §4.10 requires is dropped, not guessed."""
    p = hit.payload
    try:
        return Candidate(
            chunk_id=str(p.get("chunk_id") or hit.point_id),
            document_id=UUID(str(p["document_id"])),
            document_version=int(p["document_version"]),
            collection_id=collection_id,
            text=str(p["text"]),
            document_title=str(p["document_title"]),
            document_role=str(p["document_role"]),
            language=str(p.get("language") or "und"),
            weight=weight,
            heading_path=p.get("heading_path"),
            clause_ref=p.get("clause_ref"),
            parent_chunk_id=p.get("parent_chunk_id"),
            source_half="dense",
        )
    except KeyError, ValueError, TypeError:
        return None


class QdrantDenseSearch:
    """``DenseSearch``: one search per searchable collection, concurrent, behind the breaker.

    Any failure is ``SearchHalfError`` (the pipeline falls to lexical-only).
    """

    def __init__(
        self,
        reader: QdrantScopedReader | None,
        breaker: CircuitBreaker,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._reader, self._breaker, self._clock = reader, breaker, clock

    async def search(
        self,
        scope: ResolvedScope,
        vectors: Mapping[str, list[float]],
        *,
        limit: int,
        filters: StructuralFilters,
    ) -> list[Candidate]:
        """Top ``limit`` current points, best first.

        Each collection is searched with the vector of its own embedding profile; one whose profile
        has no vector is left out (the pipeline has marked it).
        """
        reader = self._reader
        if reader is None:
            raise SearchHalfError("the vector store is not configured")
        token, now, weights = _token(scope), self._clock(), scope.weights()

        faulty: list[PhysicalCollectionMissing] = []

        async def fan_out() -> list[tuple[UUID, list[DenseHit]]]:
            async def one(cid: UUID, vector: list[float]) -> tuple[UUID, list[DenseHit]]:
                try:
                    hits = await reader.dense_search(
                        token,
                        cid,
                        vector,
                        limit,
                        now=now,
                        document_roles=filters.document_roles,
                        language=filters.language,
                        # only when set: the reader's keyword exists for that case alone
                        **({"document_ids": filters.document_ids} if filters.document_ids else {}),
                    )
                except PhysicalCollectionMissing as missing:
                    if not _not_loaded(missing):
                        faulty.append(missing)  # an answer about one collection (#43)
                    return cid, []
                return cid, hits

            return list(
                await asyncio.gather(
                    *(
                        one(c.id, vectors[ref])
                        for c in scope.searchable
                        if (ref := c.embedding_profile) is not None and ref in vectors
                    )
                )
            )

        try:
            per_collection = await self._breaker.call(
                lambda: asyncio.wait_for(fan_out(), SEARCH_TIMEOUT)
            )
        except Exception as exc:
            raise half_failure("dense search failed", exc) from exc
        if faulty:  # after the breaker: it is not an outage of the store every tenant shares
            raise SearchHalfError("a collection has no vector collection") from faulty[0]
        scored: list[tuple[float, Candidate]] = []
        for cid, hits in per_collection:
            for hit in hits:
                cand = to_candidate(hit, cid, weights[cid])
                if cand is not None:
                    scored.append((hit.score, cand))
        scored.sort(key=lambda t: (-t[0], t[1].chunk_id))
        return [c for _, c in scored[:limit]]


class QdrantPointInspector:
    """``PointInspector``: scoped counts for the required-input check (§6.9).

    The 200 ms timeout is the dense search's (§14.3); the breaker is the inspector's own (#43), so a
    failing count cannot open the one the search uses.
    """

    def __init__(
        self,
        reader: QdrantScopedReader | None,
        breaker: CircuitBreaker,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._reader, self._breaker, self._clock = reader, breaker, clock

    async def count(
        self,
        scope: ResolvedScope,
        *,
        entity_type: str | None = None,
        document_role: str | None = None,
    ) -> int:
        """Current points of that type or role; ``SearchHalfError`` where the count cannot run."""
        reader = self._reader
        if reader is None:
            raise SearchHalfError("the vector store is not configured")
        token, now = _token(scope), self._clock()

        faulty: list[PhysicalCollectionMissing] = []

        async def total() -> int:
            async def one(cid: UUID) -> int:
                try:
                    return await reader.count(
                        token, cid, now=now, entity_type=entity_type, document_role=document_role
                    )
                except PhysicalCollectionMissing as missing:
                    if not _not_loaded(missing):
                        faulty.append(missing)  # an answer about one collection (#43)
                    return 0

            return sum(await asyncio.gather(*(one(c.id) for c in scope.searchable)))

        try:
            counted = await self._breaker.call(lambda: asyncio.wait_for(total(), SEARCH_TIMEOUT))
        except Exception as exc:
            raise SearchHalfError("point count failed") from exc
        if faulty:
            raise SearchHalfError("a collection has no vector collection") from faulty[0]
        return counted
