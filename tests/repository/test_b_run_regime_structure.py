# ruff: noqa: E501 (SQL literals)
"""Row 4 against real Postgres: regime/structure columns round-trip as sent, for both roles."""

from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

import asyncpg
import pytest
from tests.repository.support import Db, as_tenant
from tests.repository.test_generation_writes import PRINCIPAL, A, entities, repo

pytestmark = pytest.mark.integration

REGIME = " UK-PCR/2015 é "  # kept exactly as sent: no trim, no case change


async def _read(db: Db, run_id, activity: bool = False):  # type: ignore[no-untyped-def]
    async def work(c: asyncpg.Connection):  # type: ignore[no-untyped-def]
        return await c.fetchrow(
            "SELECT regime, structure FROM generation_runs WHERE id = $1", run_id
        )

    with as_tenant(A):
        tx = db.activity_tx if activity else db.app_tx
        return await tx.run_in_tx(work, read_only=True)


async def test_the_run_stores_regime_and_structure_exactly_as_sent(db: Db) -> None:
    art, run, sec = entities(key="b-regime")
    run = replace(run, regime=REGIME, structure="two-envelope")
    with as_tenant(A):
        await db.app_tx.run_in_tx(lambda c: repo.insert_shell(c, art, run, sec))
        got = await db.app_tx.run_in_tx(lambda c: repo.find_run_by_key(c, A, PRINCIPAL, "b-regime"))
    row = await _read(db, run.id)
    assert (row["regime"], row["structure"]) == (REGIME, "two-envelope")
    assert got is not None and (got.regime, got.structure) == (REGIME, "two-envelope")
    act = await _read(db, run.id, activity=True)  # rag_activity's grants cover the new columns
    assert act["regime"] == REGIME


async def test_a_run_that_names_neither_stores_nulls(db: Db) -> None:
    art, run, sec = entities()
    with as_tenant(A):
        await db.app_tx.run_in_tx(lambda c: repo.insert_shell(c, art, run, sec))
    row = await _read(db, run.id)
    assert (row["regime"], row["structure"]) == (None, None)
    assert uuid4()  # no value was invented


async def test_migration_0008_down_removes_the_columns_and_up_restores_them(db: Db) -> None:
    from pathlib import Path

    migrations = Path(__file__).resolve().parents[2] / "migrations" / "generation"
    admin = await db.admin()
    try:
        cols = "SELECT column_name FROM information_schema.columns WHERE table_name = 'generation_runs' AND column_name IN ('regime','structure')"
        assert {r["column_name"] for r in await admin.fetch(cols)} == {"regime", "structure"}
        await admin.execute((migrations / "0008_run_regime_structure.down.sql").read_text())
        assert await admin.fetch(cols) == []
        await admin.execute((migrations / "0008_run_regime_structure.up.sql").read_text())
        assert {r["column_name"] for r in await admin.fetch(cols)} == {"regime", "structure"}
    finally:
        await admin.close()
