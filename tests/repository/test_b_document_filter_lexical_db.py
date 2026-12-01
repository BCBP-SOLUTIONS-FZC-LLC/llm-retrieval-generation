"""Row 15 on the lexical half against a real Postgres: ``document_ids`` narrow, never widen."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID, uuid4

import asyncpg
import pytest
from tests.repository.test_corpus_repositories import AppTx
from tests.repository.test_retrieval_repositories import (  # noqa: F401
    OTHER,
    dsn,  # noqa: F401
    seed_collection,
    token_for,
)
from tests.support_corpus import NOW, TENANT, TENDER

from rag.domain.retrieval.plan import StructuralFilters
from rag.domain.retrieval.scope import ResolvedScope, ScopedCollectionInfo
from rag.domain.shared.enums import GrantLevel
from rag.infrastructure.resilience import CircuitBreaker
from rag.infrastructure.retrieval.lexical import PgLexicalSearch

pytestmark = pytest.mark.integration


async def _chunk(conn_dsn: str, c, n: int, doc: UUID, *, tenant=None, current=True) -> None:  # type: ignore[no-untyped-def]
    conn = await asyncpg.connect(conn_dsn)
    await conn.execute(
        "INSERT INTO document_chunks VALUES ($1,$2,$3,$4,$5,$6,$7,1,'Doc','specification','en',"
        "NULL,NULL,NULL,'crane erection',to_tsvector('simple','crane erection'))",
        f"v{n}:{n}", tenant or c.tenant_id, c.tender_id, c.id, 1, current, doc,
    )  # fmt: skip
    await conn.close()


async def test_lexical_document_ids_narrow_within_the_compound(dsn: str) -> None:  # noqa: F811
    mine = await seed_collection(dsn, TENANT, TENDER)
    theirs = await seed_collection(dsn, OTHER, TENDER)
    da, db = uuid4(), uuid4()
    await _chunk(dsn, mine, 1, da)
    await _chunk(dsn, mine, 2, da)
    await _chunk(dsn, mine, 3, db)
    await _chunk(dsn, mine, 4, da, current=False)  # RET-8 holds under the narrowing
    await _chunk(dsn, theirs, 5, da)  # same document id, another tenant
    token = token_for(mine)
    scope = ResolvedScope(
        TENANT, None,
        (ScopedCollectionInfo(mine.id, "tender", GrantLevel.SEARCH, Decimal("1.00"), 1, 0),),
        (TENDER,), GrantLevel.SEARCH, False, token.resolution_hash, NOW, NOW, handle=token,
    )  # fmt: skip
    search = PgLexicalSearch(AppTx(dsn, TENANT), "document_chunks", CircuitBreaker())

    async def ids(*docs: UUID) -> set[str]:
        got = await search.search(
            scope, "crane", limit=10, filters=StructuralFilters(document_ids=docs)
        )
        return {h.chunk_id for h in got}

    assert await ids(da) == {"v1:1", "v2:2"}
    assert await ids(db) == {"v3:3"}
    assert await ids(da, db) == {"v1:1", "v2:2", "v3:3"}
    assert await ids(uuid4()) == set()
    assert await ids() == {"v1:1", "v2:2", "v3:3"}  # empty: no narrowing
