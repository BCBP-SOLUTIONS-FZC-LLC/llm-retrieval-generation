"""55P03 on a generation write is the typed 503 ``ARTEFACT_STORE_UNWRITABLE`` (real lock held)."""

from __future__ import annotations

from uuid import UUID

import asyncpg
import pytest
from tests.repository import seed
from tests.repository.support import Db, as_tenant

from rag.domain.shared.enums import ArtefactStatus
from rag.domain.shared.errors import DomainError, ErrorCode
from rag.infrastructure.persistence.generation.workflows import PgRunRepository

pytestmark = pytest.mark.integration

A = UUID("0a3f0000-0000-7000-8000-00000000002a")


async def _locked_elsewhere(db: Db, table: str, row_id: UUID) -> tuple[asyncpg.Connection, object]:
    """A second connection holding ``FOR UPDATE`` on the row until the test closes it."""
    other = await db.admin()
    tx = other.transaction()
    await tx.start()
    await other.fetchrow(f"SELECT id FROM {table} WHERE id = $1 FOR UPDATE", row_id)  # noqa: S608
    return other, tx


async def _graph(db: Db) -> seed.Graph:
    async def work(c: asyncpg.Connection) -> seed.Graph:
        return await seed.graph(c, A, None, kind="answer")

    with as_tenant(A):
        return await db.app_tx.run_in_tx(work)


async def test_a_row_lock_wait_that_times_out_is_artefact_store_unwritable(db: Db) -> None:
    g = await _graph(db)
    repo = PgRunRepository()
    other, tx = await _locked_elsewhere(db, "generation_runs", g.run)
    try:

        async def work(c: asyncpg.Connection) -> object:
            await c.execute("SET LOCAL lock_timeout = '200ms'")
            return await repo.get_run(c, g.run, lock=True)

        with as_tenant(A), pytest.raises(DomainError) as err:
            await db.app_tx.run_in_tx(work)
        assert err.value.code is ErrorCode.ARTEFACT_STORE_UNWRITABLE
    finally:
        await tx.rollback()  # type: ignore[attr-defined]
        await other.close()


async def test_an_unlocked_row_is_read_normally_so_the_mapping_is_only_for_the_lock(db: Db) -> None:
    g = await _graph(db)

    async def work(c: asyncpg.Connection) -> object:
        return await PgRunRepository().get_run(c, g.run, lock=True)

    with as_tenant(A):
        run = await db.app_tx.run_in_tx(work)
    assert run is not None and run.id == g.run


async def test_a_write_waiting_on_a_locked_artefact_row_is_mapped_too(db: Db) -> None:
    g = await _graph(db)
    repo = PgRunRepository()
    other, tx = await _locked_elsewhere(db, "artefacts", g.artefact)
    try:

        async def work(c: asyncpg.Connection) -> None:
            await c.execute("SET LOCAL lock_timeout = '200ms'")
            art = await repo.get_artefact(c, g.artefact)
            assert art is not None
            art.status = ArtefactStatus.FAILED
            await repo.save_artefact_status(c, art)

        with as_tenant(A), pytest.raises(DomainError) as err:
            await db.app_tx.run_in_tx(work)
        assert err.value.code is ErrorCode.ARTEFACT_STORE_UNWRITABLE
    finally:
        await tx.rollback()  # type: ignore[attr-defined]
        await other.close()
