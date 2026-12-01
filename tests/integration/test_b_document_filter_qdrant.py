"""Row 15 against a real Qdrant: ``document_ids`` narrow inside the mandatory compound, never widen.

Built on ``search_filter`` and the raw client (the reader's ``dense_search`` needs a keyword that
lives in ``corpusscope/qdrant.py``, not in this file's owner's area). Same cluster-mode container
as ``test_qdrant_scope.py``; needs Docker or ``RAG_TEST_QDRANT_URL``.
"""

from __future__ import annotations

from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from qdrant_client import AsyncQdrantClient, models
from tests.integration.test_qdrant_scope import PHYSICAL, VECTOR, qdrant_url  # noqa: F401
from tests.support_scope import OTHER_TENANT, T0, TENANT, principal, resolver, row

from rag.corpusscope import ScopeRequest, search_filter

pytestmark = pytest.mark.integration

DOC_A, DOC_B = uuid4(), uuid4()


def _pt(coll, doc: UUID, *, tenant=None, current=True):  # type: ignore[no-untyped-def]
    return models.PointStruct(
        id=str(uuid4()),
        vector=VECTOR,
        payload={
            "tenant_id": str(tenant or coll.tenant_id),
            "tender_id": str(coll.tender_id),
            "collection_id": str(coll.id),
            "index_generation": coll.active_generation,
            "is_current": current,
            "document_id": str(doc),
        },
    )


async def test_a_search_narrowed_to_one_document_returns_only_its_current_points(  # type: ignore[no-untyped-def]
    qdrant_url,  # noqa: F811
) -> None:
    name = f"{PHYSICAL}_docs"
    mine = replace(row("tender", generation=2), physical_collection=name)
    theirs = replace(row("tender", tenant=OTHER_TENANT, generation=1), physical_collection=name)
    client = AsyncQdrantClient(url=qdrant_url, check_compatibility=False)
    if await client.collection_exists(name):
        await client.delete_collection(name)
    await client.create_collection(
        name,
        vectors_config=models.VectorParams(size=4, distance=models.Distance.COSINE),
        sharding_method=models.ShardingMethod.CUSTOM,
    )
    try:
        for c in (mine, theirs):
            await client.create_shard_key(name, c.shard_key)
        a1, a2, b1 = _pt(mine, DOC_A), _pt(mine, DOC_A), _pt(mine, DOC_B)
        stale_a = _pt(mine, DOC_A, current=False)  # RET-8 still holds under the narrowing
        foreign_same_doc = _pt(mine, DOC_A, tenant=OTHER_TENANT)  # same doc id, other tenant
        theirs_a = _pt(theirs, DOC_A)
        await client.upsert(
            name, [a1, a2, b1, stale_a, foreign_same_doc], shard_key_selector=mine.shard_key
        )
        await client.upsert(name, [theirs_a], shard_key_selector=theirs.shard_key)
        r, _ = resolver([mine])
        token = await r.resolve(principal("member"), ScopeRequest())

        async def ids(**kw) -> set[str]:  # type: ignore[no-untyped-def]
            got = await client.query_points(
                name,
                query=VECTOR,
                query_filter=search_filter(token, mine.id, now=T0, **kw),
                limit=50,
                with_payload=True,
                shard_key_selector=mine.shard_key,
            )
            assert all(p.payload["tenant_id"] == str(TENANT) for p in got.points)
            return {str(p.id) for p in got.points}

        assert await ids(document_ids=(DOC_A,)) == {str(a1.id), str(a2.id)}
        assert await ids(document_ids=(DOC_B,)) == {str(b1.id)}
        assert await ids(document_ids=(DOC_A, DOC_B)) == {str(p.id) for p in (a1, a2, b1)}
        assert await ids(document_ids=(uuid4(),)) == set()  # unknown document: nothing, no widening
        assert await ids(document_ids=()) == {
            str(p.id) for p in (a1, a2, b1)
        }  # empty: no narrowing
        assert str(theirs_a.id) not in await ids(document_ids=(DOC_A,))
    finally:
        await client.delete_collection(name)
        await client.close()
