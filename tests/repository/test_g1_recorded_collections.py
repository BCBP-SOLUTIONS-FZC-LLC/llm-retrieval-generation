# ruff: noqa: E501 (SQL literals)
"""#102 on real Postgres: the SQL behind the tender-less access rule, as ``rag_app`` under RLS."""

from __future__ import annotations

import json
from uuid import UUID, uuid4

import asyncpg
import pytest
from tests.repository import seed
from tests.repository.support import Db, as_tenant

from rag.infrastructure.persistence.generation.repositories import PgArtefactReadRepository
from rag.infrastructure.persistence.generation.workflows import PgRunRepository

pytestmark = pytest.mark.integration

A = UUID("0a3f0000-0000-7000-8000-00000000001a")
B = UUID("0a3f0000-0000-7000-8000-00000000001b")


async def _answer(db: Db, tenant: UUID) -> seed.Graph:
    async def work(c: asyncpg.Connection) -> seed.Graph:
        return await seed.graph(c, tenant, None, kind="answer")

    with as_tenant(tenant):
        return await db.app_tx.run_in_tx(work)


async def _second_set(db: Db, tenant: UUID, artefact: UUID, filter_set: object) -> None:
    async def work(c: asyncpg.Connection) -> None:
        await c.execute(
            "INSERT INTO retrieval_sets (tenant_id, artefact_id, verdict, scope_resolution_hash, "
            "grant_level_applied, filter_set, index_generations, profile_source, applied_profile, "
            "reranker_ran, budget_allocation, domain_profile_version, language_pack_version) "
            "VALUES ($1, $2, 'sufficient', 'sha256:1c', 'answer', $3::jsonb, '{}'::jsonb, "
            "'section_type', '{}'::jsonb, true, '{}'::jsonb, 'dp-1', 'lp-1')",
            tenant,
            artefact,
            json.dumps(filter_set),
        )

    with as_tenant(tenant):
        await db.app_tx.run_in_tx(work)


async def _recorded(db: Db, tenant: UUID, artefact: UUID, repo: object | None = None):  # noqa: ANN202
    repo = repo or PgArtefactReadRepository()
    with as_tenant(tenant):
        return await db.app_tx.run_in_tx(
            lambda c: repo.recorded_collection_ids(c, artefact),  # type: ignore[attr-defined]
            read_only=True,
        )


async def test_chunk_and_named_collections_are_the_target_and_resolved_ones_are_not(db: Db) -> None:
    g = await _answer(db, A)
    named, resolved = uuid4(), uuid4()
    await _second_set(
        db,
        A,
        g.artefact,
        {"collection_ids": [str(named)], "resolved_collection_ids": [str(resolved)]},
    )
    rec = await _recorded(db, A, g.artefact)
    assert rec.target() == tuple(sorted({g.collection, named}))
    assert resolved not in (rec.target() or ())


async def test_the_workflow_repository_reads_the_same_rows(db: Db) -> None:
    g = await _answer(db, A)
    assert (await _recorded(db, A, g.artefact, PgRunRepository())).target() == (g.collection,)


async def test_a_second_tenant_sees_an_empty_record_so_only_a_creator_could_pass(db: Db) -> None:
    g = await _answer(db, A)
    rec = await _recorded(db, B, g.artefact)  # RLS: tenant A's rows are simply not there
    assert rec.chunk_collection_ids == () and rec.filter_sets == () and rec.target() == ()


async def test_no_sets_at_all_is_an_empty_target(db: Db) -> None:
    async def shell(c: asyncpg.Connection) -> UUID:
        return await c.fetchval(  # type: ignore[no-any-return]
            "INSERT INTO artefacts (tenant_id, tender_id, kind, capability, created_by, status) "
            "VALUES ($1, NULL, 'answer', 'technical_proposal', $2, 'pending') RETURNING id",
            A,
            seed.USER,
        )

    with as_tenant(A):
        art = await db.app_tx.run_in_tx(shell)
    assert (await _recorded(db, A, art)).target() == ()


@pytest.mark.parametrize(
    "bad", [{"collection_ids": ["not-a-uuid"]}, {"collection_ids": "oops"}, [1]]
)
async def test_an_unreadable_recorded_filter_is_unverifiable_never_a_pass(
    db: Db, bad: object
) -> None:
    g = await _answer(db, A)
    await _second_set(db, A, g.artefact, bad)
    assert (await _recorded(db, A, g.artefact)).target() is None
