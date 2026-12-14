"""G2 #43 and #67: a missing physical collection is an answer about one collection."""

from __future__ import annotations

import pytest
from tests.support_corpus import PROFILE
from tests.support_scope import T0, row
from tests.unit.test_retrieval_wiring import MissingStub, scope_of

from rag.application.retrieval.ports import SearchHalfError
from rag.domain.retrieval.plan import StructuralFilters
from rag.infrastructure.resilience import CircuitBreaker
from rag.infrastructure.retrieval.qdrant import QdrantDenseSearch, QdrantPointInspector


async def test_67_a_search_over_only_an_unindexed_tenant_collection_is_empty() -> None:
    """A tenant collection is created `active` before any document: no vectors, no corpus."""
    scope = await scope_of(row("tenant"))
    (own,) = scope.collections
    breaker = CircuitBreaker()
    search = QdrantDenseSearch(MissingStub(scope, own.id), breaker, clock=lambda: T0)  # type: ignore[arg-type]
    for _ in range(6):
        assert (
            await search.search(scope, {PROFILE: [0.1]}, limit=5, filters=StructuralFilters()) == []
        )
    assert not breaker.is_open


async def test_67_the_required_input_count_of_an_unindexed_tenant_collection_is_zero() -> None:
    scope = await scope_of(row("tenant"))
    (own,) = scope.collections
    reader = MissingStub(scope, own.id)
    inspector = QdrantPointInspector(reader, CircuitBreaker())  # type: ignore[arg-type]
    assert await inspector.count(scope, document_role="drawing") == 0


@pytest.mark.parametrize("what", ["search", "count"])
async def test_43_five_missing_tender_collections_never_open_the_breaker(what: str) -> None:
    """A missing tender collection faults its request, never the shared breaker."""
    scope = await scope_of(row("tender"))
    (own,) = scope.collections
    breaker = CircuitBreaker()
    reader = MissingStub(scope, own.id)
    search = QdrantDenseSearch(reader, breaker)  # type: ignore[arg-type]
    inspector = QdrantPointInspector(reader, breaker)  # type: ignore[arg-type]
    for _ in range(6):
        with pytest.raises(SearchHalfError):
            if what == "search":
                await search.search(scope, {PROFILE: [0.1]}, limit=5, filters=StructuralFilters())
            else:
                await inspector.count(scope, document_role="drawing")
    assert not breaker.is_open


async def test_43_a_tender_missing_collection_does_not_cut_off_another_tenants_search() -> None:
    """The shared breaker stays closed, so a healthy scope searched next still gets its hits."""
    from tests.unit.test_retrieval_wiring import payload

    from rag.corpusscope import DenseHit

    broken = await scope_of(row("tender"))
    healthy = await scope_of(row("tender"))
    (bad,) = broken.collections
    (good,) = healthy.collections
    reader = MissingStub(broken, bad.id)
    reader.types[good.id] = "tender"
    reader.hits = {good.id: [DenseHit("1", 0.5, payload(1))]}
    breaker = CircuitBreaker()
    search = QdrantDenseSearch(reader, breaker, clock=lambda: T0)  # type: ignore[arg-type]
    for _ in range(6):
        with pytest.raises(SearchHalfError):
            await search.search(broken, {PROFILE: [0.1]}, limit=5, filters=StructuralFilters())
    hits = await search.search(healthy, {PROFILE: [0.1]}, limit=5, filters=StructuralFilters())
    assert [h.chunk_id for h in hits] == ["v1:1"]


async def test_43_five_real_qdrant_errors_still_open_the_breaker() -> None:
    scope = await scope_of(row("tender"))
    (own,) = scope.collections
    reader = MissingStub(scope)
    reader.error = RuntimeError("qdrant down")
    breaker = CircuitBreaker()
    search = QdrantDenseSearch(reader, breaker)  # type: ignore[arg-type]
    for _ in range(5):
        with pytest.raises(SearchHalfError):
            await search.search(scope, {PROFILE: [0.1]}, limit=5, filters=StructuralFilters())
    assert breaker.is_open and own


def test_43_the_entity_count_has_its_own_breaker() -> None:
    """R-7 counts cannot open the breaker the dense search uses (built wiring, not a fake)."""
    from tests.api.test_lifespan import FakePool

    from rag.infrastructure.config import Settings
    from rag.presentation.dependencies import build_container

    c = build_container(Settings(), FakePool("c", []), FakePool("g", []))  # type: ignore[arg-type]
    dense = c.retrieval.pipeline._dense._breaker  # type: ignore[attr-defined]
    counts = c.retrieval.required_input._checker._inspector._breaker  # type: ignore[attr-defined]
    assert dense is not counts
