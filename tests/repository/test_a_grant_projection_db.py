"""CG-11 / P-3 against a real Postgres 19: the projector writes as rag_app, under RLS."""

# ruff: noqa: F811
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from tests.repository.test_corpus_repositories import (  # noqa: F401  (fixtures + helpers)
    OTHER,
    REPOS,
    ActivityTx,
    _seed,
    app,
    dsn,
    dsn_base,
)
from tests.support_corpus import TENANT, USER, identity

from rag.application.corpus.commands import ListGrantsQuery
from rag.application.corpus.queries import ListGrants
from rag.corpusscope import Level
from rag.infrastructure.persistence.corpus.grant_projector import PgGrantProjector

pytestmark = pytest.mark.integration


class AllVisible:
    """A resolver stand-in for P-3's own scope read (the projection is not authorization)."""

    async def visible_collection_ids(self, identity: Any, *, only: UUID | None = None) -> tuple:
        return (only,) if only else ()


T1 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
T2 = T1 + timedelta(seconds=5)


def ans(
    c: Any,
    level: Level | None,
    at: datetime = T1,
) -> dict:  # type: ignore[type-arg]
    return {c.id: (level, at)}


async def _rows(dsn: str, tenant: UUID) -> list[Any]:
    async def work(tx: Any) -> list[Any]:
        return list(await tx.fetch("SELECT * FROM collection_grants"))

    return await app(dsn, tenant).run_in_tx(work)


async def test_p3_returns_the_projected_entry_with_a_real_freshness(dsn: str) -> None:
    c = await _seed(dsn, restricted=True)
    await PgGrantProjector(app(dsn)).project(TENANT, USER, ans(c, Level.ANSWER))
    page = await ListGrants(app(dsn), REPOS, AllVisible(), bound_seconds=60).execute(
        ListGrantsQuery(identity("tenant_admin"), c.id, 100, 0)
    )
    assert [(e.subject_id, e.level, e.source) for e in page.entries] == [
        (USER, "answer", "iam_overlay")
    ]
    assert page.as_of is not None and page.bound_seconds == 60


async def test_second_answer_updates_the_one_row_and_no_access_retires_it(dsn: str) -> None:
    c = await _seed(dsn, restricted=True)
    p = PgGrantProjector(app(dsn))
    await p.project(TENANT, USER, ans(c, Level.ANSWER))
    await p.project(TENANT, USER, ans(c, Level.GENERATE, T2))
    (row,) = await _rows(dsn, TENANT)
    assert row["level"] == "generate" and row["granted_by"] is None and row["deleted_at"] is None
    await p.project(TENANT, USER, ans(c, None, T2 + timedelta(seconds=1)))
    (row,) = await _rows(dsn, TENANT)
    assert row["deleted_at"] is not None


async def test_tenant_b_cannot_see_or_write_tenant_a_rows(dsn: str) -> None:
    c = await _seed(dsn, restricted=True)
    await PgGrantProjector(app(dsn)).project(TENANT, USER, ans(c, Level.ANSWER))
    assert await _rows(dsn, OTHER) == []  # RLS read
    # B's session asking to write A's tenant_id is refused by WITH CHECK; the projector swallows it
    await PgGrantProjector(app(dsn, OTHER)).project(TENANT, uuid4(), ans(c, Level.ANSWER))
    assert len(await _rows(dsn, TENANT)) == 1


async def test_rag_activity_cannot_write_the_table(dsn: str) -> None:
    c = await _seed(dsn, restricted=True)
    with pytest.raises(asyncpg.InsufficientPrivilegeError):

        async def work(tx: Any) -> None:
            await tx.execute(
                "INSERT INTO collection_grants (collection_id, tenant_id, subject_type, "
                "subject_id, level) VALUES ($1, $2, 'user', $3, 'answer')",
                c.id,
                TENANT,
                USER,
            )

        await ActivityTx(dsn, TENANT).run_in_tx(work)


async def test_a_failing_write_never_raises(dsn: str) -> None:
    class Broken:
        async def run_in_tx(self, fn: Any, *, read_only: bool = False) -> None:
            raise ConnectionError("down")

    await PgGrantProjector(Broken()).project(TENANT, USER, {uuid4(): (Level.ANSWER, T1)})  # type: ignore[arg-type]


# --- defects 3, 4, 5 -------------------------------------------------------------------------


async def test_an_older_answer_committing_last_never_overwrites_a_newer_one(dsn: str) -> None:
    c = await _seed(dsn, restricted=True)
    p = PgGrantProjector(app(dsn))
    await p.project(TENANT, USER, ans(c, Level.GENERATE, T2))
    await p.project(TENANT, USER, ans(c, Level.ANSWER, T1))  # read first, committed last
    (row,) = await _rows(dsn, TENANT)
    assert row["level"] == "generate" and row["projected_at"] == T2


async def test_an_older_no_access_never_retires_a_newer_grant(dsn: str) -> None:
    c = await _seed(dsn, restricted=True)
    p = PgGrantProjector(app(dsn))
    await p.project(TENANT, USER, ans(c, Level.ANSWER, T2))
    await p.project(TENANT, USER, ans(c, None, T1))
    (row,) = await _rows(dsn, TENANT)
    assert row["deleted_at"] is None and row["level"] == "answer"


async def test_an_older_grant_never_resurrects_a_newer_revocation(dsn: str) -> None:
    c = await _seed(dsn, restricted=True)
    p = PgGrantProjector(app(dsn))
    await p.project(TENANT, USER, ans(c, Level.ANSWER, T1))
    await p.project(TENANT, USER, ans(c, None, T2))
    await p.project(TENANT, USER, ans(c, Level.GENERATE, T1 + timedelta(seconds=1)))
    rows = await _rows(dsn, TENANT)
    assert [r["deleted_at"] is not None for r in rows] == [True]  # still one row, still retired


async def _manual_row(dsn: str, c: Any) -> None:
    async def work(tx: Any) -> None:
        await tx.execute(
            "INSERT INTO collection_grants (collection_id, tenant_id, subject_type, subject_id, "
            "level, granted_by, source, projected_at) VALUES ($1, $2, 'user', $3, 'answer', $4, "
            "'manual', $5)",
            c.id,
            TENANT,
            USER,
            uuid4(),
            T1 - timedelta(days=1),
        )

    await app(dsn).run_in_tx(work)


async def test_a_row_of_another_source_survives_revoke_and_upsert(dsn: str) -> None:
    c = await _seed(dsn, restricted=True)
    await _manual_row(dsn, c)
    p = PgGrantProjector(app(dsn))
    await p.project(TENANT, USER, ans(c, None, T2))
    (row,) = await _rows(dsn, TENANT)
    assert row["deleted_at"] is None and row["source"] == "manual"
    await p.project(TENANT, USER, ans(c, Level.GENERATE, T2))
    (row,) = await _rows(dsn, TENANT)
    assert row["level"] == "answer" and row["source"] == "manual" and row["deleted_at"] is None


async def test_tenant_b_projecting_onto_tenant_a_collection_leaves_no_row(dsn: str) -> None:
    """The unique index is global and the FK is not RLS-filtered: B must not claim A's slot."""
    c = await _seed(dsn, restricted=True)
    b = uuid4()
    await PgGrantProjector(app(dsn, OTHER)).project(OTHER, b, ans(c, Level.ANSWER))
    assert await _rows(dsn, OTHER) == [] and await _rows(dsn, TENANT) == []
    # ... and it never blocked A's own projection of the same (collection, subject)
    await PgGrantProjector(app(dsn)).project(TENANT, b, ans(c, Level.GENERATE))
    (row,) = await _rows(dsn, TENANT)
    assert row["subject_id"] == b and row["level"] == "generate"


async def test_one_resolution_is_one_transaction(dsn: str) -> None:
    a, b = await _seed(dsn, restricted=True), await _seed(dsn, tender=uuid4(), restricted=True)
    await PgGrantProjector(app(dsn)).project(
        TENANT, USER, {a.id: (Level.ANSWER, T1), b.id: (Level.GENERATE, T1)}
    )
    assert {r["level"] for r in await _rows(dsn, TENANT)} == {"answer", "generate"}
