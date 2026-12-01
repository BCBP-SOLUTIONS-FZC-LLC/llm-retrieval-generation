# ruff: noqa: F811
"""ISO-10 and ISO-17 of LLD 19.5 against a real Postgres, as the non-superuser service roles."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import uuid4

import asyncpg
import pytest
from tests.repository.test_corpus_repositories import (  # noqa: F401 - fixtures and helpers
    REPOS,
    ActivityTx,
    _apply,
    _seed,
    app,
    dsn,
    dsn_base,
)
from tests.support_corpus import TENANT, TENDER, USER, FakePoints
from tests.support_scope import DEPT_A, FakeTac4

from rag.application.corpus.commands import MigrationOutcome, MigrationResultCommand
from rag.application.corpus.generations import ReportMigrationResult
from rag.corpusscope import Principal, ScopeNotFound, ScopeRequest, ScopeResolver
from rag.domain.corpus.errors import MigrationIncomplete
from rag.domain.shared.enums import CollectionStatus as C
from rag.infrastructure.events.publisher import OutboxEventPublisher
from rag.infrastructure.scope.store import PgCollectionStore

pytestmark = pytest.mark.integration


async def _resolved(dsn: str) -> list[Any]:
    """The collection ids a member's search for the tender resolves, through the real store."""
    r = ScopeResolver(
        store=PgCollectionStore(app(dsn)), tac4=FakeTac4({TENDER: "edit"}), cache=None
    )
    who = Principal(TENANT, USER, frozenset({"member"}), (DEPT_A,))
    try:
        token = await r.resolve(who, ScopeRequest(tender_id=TENDER))
    except ScopeNotFound:
        return []
    return [c.id for c in token.collections if c.type == "tender"]


async def test_iso10_a_promotion_resolves_exactly_one_collection_at_every_instant(dsn: str) -> None:
    """ISO-10 / COL-9: the original before cutover, the target after, never both, never neither."""
    await _apply(dsn, 1, DEPT_A)
    src = await _seed(dsn, status=C.ACTIVE)
    tgt = await _seed(dsn, restricted=True, promoted_from=src.id, migration_id=uuid4())
    assert tgt.status is C.PROVISIONING
    assert await _resolved(dsn) == [src.id]  # copy running: only the original serves

    mid = tgt.migration_id
    assert mid is not None

    def report(points: int) -> ReportMigrationResult:
        return ReportMigrationResult(app(dsn), REPOS, OutboxEventPublisher(), FakePoints(points))

    short = MigrationResultCommand(TENANT, tgt.id, mid, MigrationOutcome.COMPLETE, points_copied=3)
    with pytest.raises(MigrationIncomplete):  # the source holds 10 points, only 3 were copied
        await report(10).execute(short)
    assert await _resolved(dsn) == [src.id]  # a refused cutover leaves the original serving
    full = replace(short, points_copied=10)
    await report(10).execute(full)  # the real C-I8 cutover
    assert await _resolved(dsn) == [tgt.id]  # after: the target alone, never the superseded row
    await report(10).execute(full)  # a replay changes nothing
    assert await _resolved(dsn) == [tgt.id]


@pytest.mark.parametrize("old", ["registered", "building", "failed", "retired"])
@pytest.mark.parametrize("role", ["rag_app", "rag_activity", "outsider"])
async def test_iso17_a_generation_that_is_not_verified_cannot_become_active(
    dsn: str, role: str, old: str
) -> None:
    """ISO-17 / IG-5: refused for each of this service's two roles and for any other role."""
    c = await _seed(dsn, status=C.ACTIVE)
    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'outsider') "
            "THEN CREATE ROLE outsider NOLOGIN; END IF; END $$"
        )
        await admin.execute("GRANT SELECT, UPDATE ON index_generations TO outsider")
        # a second, non-active generation row in the state under test (the trigger is bypassed by
        # inserting it as the superuser into a terminal-compatible state, then forcing the state)
        await admin.execute(
            "ALTER TABLE index_generations DISABLE TRIGGER trg_generation_transition"
        )
        await admin.execute(
            "INSERT INTO index_generations (collection_id, generation, tenant_id, "
            "embedding_profile, chunker_version, status, verified_at, failed_checks) "
            "VALUES ($1, 2, $2, 'e', 'c', $3, now(), '[]'::jsonb)",
            c.id,
            TENANT,
            old,
        )
        await admin.execute(
            "ALTER TABLE index_generations ENABLE TRIGGER trg_generation_transition"
        )
        await admin.execute(f"SET ROLE {role}")
        await admin.execute("SELECT set_config('app.tenant_id', $1, false)", str(TENANT))
        # rag_activity holds no UPDATE on the table at all: refused by the grant, not the trigger
        refused = asyncpg.PostgresError if role == "rag_activity" else asyncpg.CheckViolationError
        with pytest.raises(refused):
            await admin.execute(
                "UPDATE index_generations SET status = 'active' "
                "WHERE collection_id = $1 AND generation = 2",
                c.id,
            )
        await admin.execute("RESET ROLE")
        status = await admin.fetchval(
            "SELECT status FROM index_generations WHERE collection_id = $1 AND generation = 2",
            c.id,
        )
        assert status == old
    finally:
        await admin.close()


async def test_iso17_verified_to_active_is_refused_to_a_role_that_is_not_this_services(
    dsn: str,
) -> None:
    """LD-66: the one legal edge still belongs to rag_app / rag_activity alone."""
    c = await _seed(dsn, status=C.PROVISIONING)  # generation 1 is verified
    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'outsider') "
            "THEN CREATE ROLE outsider NOLOGIN; END IF; END $$"
        )
        await admin.execute("GRANT SELECT, UPDATE ON index_generations TO outsider")
        await admin.execute("SET ROLE outsider")
        await admin.execute("SELECT set_config('app.tenant_id', $1, false)", str(TENANT))
        with pytest.raises(asyncpg.CheckViolationError, match="refused for outsider"):
            await admin.execute(
                "UPDATE index_generations SET status = 'active' WHERE collection_id = $1", c.id
            )
    finally:
        await admin.close()
    c = await _seed(dsn, tender=uuid4(), status=C.PROVISIONING)
    await app(dsn).run_in_tx(  # rag_app may take the edge
        lambda tx: tx.execute(
            "UPDATE index_generations SET status = 'active' WHERE collection_id = $1", c.id
        )
    )
    c = await _seed(dsn, tender=uuid4(), status=C.PROVISIONING)
    with pytest.raises(asyncpg.InsufficientPrivilegeError):  # rag_activity holds no UPDATE grant
        await ActivityTx(dsn, TENANT).run_in_tx(
            lambda tx: tx.execute(
                "UPDATE index_generations SET status = 'active' WHERE collection_id = $1", c.id
            )
        )
