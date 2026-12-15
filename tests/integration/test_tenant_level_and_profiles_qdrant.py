"""A tenant-level (L1) point, and two embedding profiles in one scope, on a real Qdrant (rev 2.205).

Ingestion's tenant documents carry ``tender_id`` equal to the ``TENANT_WIDE`` sentinel. This proves
the real reader finds such a point through a token from the real resolver, and that the real dense
search sends each collection the vector of its own profile and applies each collection's weight.
Like ``test_qdrant_scope.py`` it needs Docker (or ``RAG_TEST_QDRANT_URL`` for a cluster-mode
server) and is skipped by default. The Postgres side (the lexical view) is not part of this file.
"""

from __future__ import annotations

import os
import urllib.request
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from qdrant_client import AsyncQdrantClient, models
from tests.support_scope import T0, principal, resolver, row

from rag.corpusscope import QdrantScopedReader, ScopeRequest
from rag.corpusscope.model import TENANT_WIDE
from rag.domain.retrieval.plan import StructuralFilters
from rag.infrastructure.resilience import CircuitBreaker
from rag.infrastructure.retrieval.qdrant import QdrantDenseSearch
from rag.infrastructure.scope.adapter import to_resolved

pytestmark = pytest.mark.integration

TENDER_PHYS, TENANT_PHYS = "profiles_tender", "profiles_tenant"
PROFILE_A, PROFILE_B = "a-four@1", "b-three@1"
DIM_A, DIM_B = 4, 3


@pytest.fixture(scope="module")
def qdrant_url() -> Iterator[str]:
    """A running server's URL, or a throwaway cluster-mode container (custom shard keys)."""
    if url := os.environ.get("RAG_TEST_QDRANT_URL"):
        yield url
        return
    pytest.importorskip("testcontainers.core.container")
    from testcontainers.core.container import DockerContainer
    from testcontainers.core.waiting_utils import wait_for_logs

    image = DockerContainer("qdrant/qdrant:v1.14.1").with_env("QDRANT__CLUSTER__ENABLED", "true")
    image = image.with_command("./entrypoint.sh --uri http://127.0.0.1:6335")
    with image.with_exposed_ports(6333) as container:
        wait_for_logs(container, "Qdrant HTTP listening", timeout=60)
        url = f"http://{container.get_container_host_ip()}:{container.get_exposed_port(6333)}"
        urllib.request.urlopen(f"{url}/readyz", timeout=10).read()
        yield url


def _point(coll, vector: list[float], title: str) -> models.PointStruct:  # type: ignore[no-untyped-def]
    return models.PointStruct(
        id=str(uuid4()),
        vector=vector,
        payload={
            "tenant_id": str(coll.tenant_id),
            "tender_id": str(coll.tender_id),
            "collection_id": str(coll.id),
            "index_generation": coll.active_generation,
            "is_current": True,
            "knowledge_level": "TENANT_WIDE" if coll.type == "tenant" else "TENDER_SPECIFIC",
            "document_role": "specification",
            "language": "en",
            "document_id": str(uuid4()),
            "document_version": 1,
            "text": f"chunk of {title}",
            "document_title": title,
        },
    )


@pytest.fixture
async def world(qdrant_url: str) -> AsyncIterator[dict]:  # type: ignore[type-arg]
    """A tender collection on profile A (4 numbers) and a tenant collection on profile B (3)."""
    tender = replace(
        row("tender"), physical_collection=TENDER_PHYS, active_embedding_profile=PROFILE_A
    )
    tenant = replace(
        row("tenant"), physical_collection=TENANT_PHYS, active_embedding_profile=PROFILE_B
    )
    client = AsyncQdrantClient(url=qdrant_url, check_compatibility=False)
    for coll, dim in ((tender, DIM_A), (tenant, DIM_B)):
        if await client.collection_exists(coll.physical_collection):
            await client.delete_collection(coll.physical_collection)
        await client.create_collection(
            coll.physical_collection,
            vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE),
            sharding_method=models.ShardingMethod.CUSTOM,
        )
        await client.create_shard_key(coll.physical_collection, coll.shard_key)
    tender_point = _point(tender, [1.0, 0.0, 0.0, 0.0], "Tender specification")
    tenant_point = _point(tenant, [1.0, 0.0, 0.0], "Library method statement")
    await client.upsert(TENDER_PHYS, [tender_point], shard_key_selector=tender.shard_key)
    await client.upsert(TENANT_PHYS, [tenant_point], shard_key_selector=tenant.shard_key)
    res, _ = resolver([tender, tenant])
    token = await res.resolve(principal("member"), ScopeRequest())
    reader = QdrantScopedReader(client)
    yield {
        "reader": reader,
        "token": token,
        "tender": tender,
        "tenant": tenant,
        "tenant_point": tenant_point,
        "tender_point": tender_point,
    }
    for coll in (tender, tenant):
        await client.delete_collection(coll.physical_collection)
    await reader.aclose()


async def test_the_real_reader_finds_a_point_whose_tender_id_is_the_sentinel(world) -> None:  # type: ignore[no-untyped-def]
    """Ingestion's tenant chunk shape: tender_id = TENANT_WIDE, found through a real token."""
    hits = await world["reader"].dense_search(
        world["token"], world["tenant"].id, [1.0, 0.0, 0.0], 10, now=T0
    )
    assert [h.point_id for h in hits] == [world["tenant_point"].id]
    assert hits[0].payload["tender_id"] == str(TENANT_WIDE)
    assert hits[0].payload["knowledge_level"] == "TENANT_WIDE"


async def test_two_profiles_in_one_scope_each_get_their_own_vector_and_weight(world) -> None:  # type: ignore[no-untyped-def]
    """The 4-number query goes to the tender collection, the 3-number one to the tenant's.

    A wrong-sized vector would be refused by Qdrant, so a hit from each collection shows the
    right vector reached the right one. Weights are the HLD defaults (1.00 and 0.85, rev 2.205).
    """
    search = QdrantDenseSearch(world["reader"], CircuitBreaker(), clock=lambda: T0)
    scope = to_resolved(world["token"])
    hits = await search.search(
        scope,
        {PROFILE_A: [1.0, 0.0, 0.0, 0.0], PROFILE_B: [1.0, 0.0, 0.0]},
        limit=5,
        filters=StructuralFilters(),
    )
    assert {h.collection_id: h.weight for h in hits} == {
        world["tender"].id: Decimal("1.00"),
        world["tenant"].id: Decimal("0.85"),
    }
    assert {h.document_title for h in hits} == {"Tender specification", "Library method statement"}
