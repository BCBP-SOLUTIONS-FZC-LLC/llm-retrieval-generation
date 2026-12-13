"""G2 #43/#67 against a real Qdrant: a collection with no vectors yet is an empty corpus."""

from __future__ import annotations

from dataclasses import replace

import pytest
from qdrant_client import AsyncQdrantClient
from tests.integration.test_qdrant_scope import qdrant_url  # noqa: F401
from tests.support_corpus import PROFILE
from tests.support_scope import T0, principal, resolver, row

from rag.application.retrieval.ports import SearchHalfError
from rag.corpusscope import QdrantScopedReader, ScopeRequest
from rag.domain.retrieval.plan import StructuralFilters
from rag.infrastructure.resilience import CircuitBreaker
from rag.infrastructure.retrieval.qdrant import QdrantDenseSearch, QdrantPointInspector
from rag.infrastructure.scope.adapter import to_resolved

pytestmark = pytest.mark.integration


async def _scope(kind: str):  # type: ignore[no-untyped-def]
    mine = replace(row(kind, generation=1), physical_collection="g2_never_created")
    r, _ = resolver([mine])
    return to_resolved(await r.resolve(principal("member"), ScopeRequest()))


async def test_an_active_tenant_collection_with_no_qdrant_collection_searches_to_nothing(  # type: ignore[no-untyped-def]
    qdrant_url,  # noqa: F811
) -> None:
    client = AsyncQdrantClient(url=qdrant_url, check_compatibility=False)
    reader = QdrantScopedReader(client)
    scope = await _scope("tenant")
    breaker = CircuitBreaker()
    for _ in range(6):
        assert (
            await QdrantDenseSearch(reader, breaker, clock=lambda: T0).search(  # type: ignore[arg-type]
                scope, {PROFILE: [1.0, 0.0, 0.0, 0.0]}, limit=5, filters=StructuralFilters()
            )
            == []
        )
        assert (
            await QdrantPointInspector(reader, CircuitBreaker(), clock=lambda: T0).count(scope) == 0
        )  # type: ignore[arg-type]
    assert not breaker.is_open
    await client.close()


async def test_a_tender_collection_without_vectors_is_a_fault_for_its_request_only(  # type: ignore[no-untyped-def]
    qdrant_url,  # noqa: F811
) -> None:
    client = AsyncQdrantClient(url=qdrant_url, check_compatibility=False)
    scope = await _scope("tender")
    breaker = CircuitBreaker()
    search = QdrantDenseSearch(QdrantScopedReader(client), breaker, clock=lambda: T0)  # type: ignore[arg-type]
    for _ in range(6):
        with pytest.raises(SearchHalfError):
            await search.search(
                scope, {PROFILE: [1.0, 0.0, 0.0, 0.0]}, limit=5, filters=StructuralFilters()
            )
    assert not breaker.is_open  # six real 404s from Qdrant, none counted against everyone
    await client.close()
