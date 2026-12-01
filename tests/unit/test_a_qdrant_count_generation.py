"""``QdrantScopedReader.count_generation``: exact live points of one collection generation."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from qdrant_client.http.exceptions import UnexpectedResponse

from rag.corpusscope import PhysicalCollectionMissing, QdrantScopedReader


class FakeClient:
    def __init__(self, count: int = 7, status: int | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._count, self._status = count, status

    async def count(self, **kw: Any) -> Any:
        self.calls.append(kw)
        if self._status is not None:
            raise UnexpectedResponse(self._status, "x", b"", None)  # type: ignore[arg-type]
        return SimpleNamespace(count=self._count)


async def test_count_generation_sends_the_compound_filter_with_is_current_exact_and_shard() -> None:
    fake, tenant, coll = FakeClient(7), uuid4(), uuid4()
    n = await QdrantScopedReader(fake).count_generation("phys", "shard-a", tenant, coll, 3)  # type: ignore[arg-type]
    assert n == 7
    (call,) = fake.calls
    assert call["collection_name"] == "phys" and call["exact"] is True
    assert call["shard_key_selector"] == "shard-a"
    got = {c.key: c.match.value for c in call["count_filter"].must}
    assert got == {
        "tenant_id": str(tenant),
        "collection_id": str(coll),
        "index_generation": 3,
        "is_current": True,
    }


async def test_a_missing_physical_collection_is_the_typed_error() -> None:
    with pytest.raises(PhysicalCollectionMissing):
        await QdrantScopedReader(FakeClient(status=404)).count_generation(  # type: ignore[arg-type]
            "phys", "s", uuid4(), uuid4(), 1
        )


async def test_other_qdrant_errors_propagate() -> None:
    with pytest.raises(UnexpectedResponse):
        await QdrantScopedReader(FakeClient(status=500)).count_generation(  # type: ignore[arg-type]
            "phys", "s", uuid4(), uuid4(), 1
        )
