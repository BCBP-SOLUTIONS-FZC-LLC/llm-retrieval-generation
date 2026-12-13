"""Migration 0007 (projected grants have no granter): the down restores NOT NULL honestly."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import asyncpg
import pytest
from pgcommon.migrate import Runner
from tests.repository.test_corpus_repositories import _seed, dsn, dsn_base  # noqa: F401
from tests.support_corpus import TENANT, USER

pytestmark = pytest.mark.integration

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "corpus"


async def _grants(url: str) -> list[asyncpg.Record]:
    conn = await asyncpg.connect(url)
    try:
        return list(await conn.fetch("SELECT granted_by FROM collection_grants"))
    finally:
        await conn.close()


async def test_down_deletes_projected_rows_and_restores_not_null(dsn: str) -> None:  # noqa: F811
    c = await _seed(dsn, restricted=True)
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(
            "INSERT INTO collection_grants (collection_id, tenant_id, subject_type, subject_id, "
            "level) VALUES ($1, $2, 'user', $3, 'answer')",  # projected: granted_by NULL
            c.id,
            TENANT,
            USER,
        )
        await conn.execute(
            "INSERT INTO collection_grants (collection_id, tenant_id, subject_type, subject_id, "
            "level, granted_by, source) VALUES ($1, $2, 'user', $3, 'answer', $4, 'manual')",
            c.id,
            TENANT,
            uuid4(),
            uuid4(),
        )
    finally:
        await conn.close()
    assert len(await _grants(dsn)) == 2

    await Runner(dsn, MIGRATIONS).down(3)  # 0009 (profile), 0008 (retention history), 0007

    assert [r["granted_by"] is not None for r in await _grants(dsn)] == [True]
    conn = await asyncpg.connect(dsn)
    try:
        nullable = await conn.fetchval(
            "SELECT is_nullable FROM information_schema.columns "
            "WHERE table_name = 'collection_grants' AND column_name = 'granted_by'"
        )
        forced = await conn.fetchval(
            "SELECT relforcerowsecurity FROM pg_class WHERE relname = 'collection_grants'"
        )
    finally:
        await conn.close()
    assert nullable == "NO" and forced is True  # FORCE RLS is back on
