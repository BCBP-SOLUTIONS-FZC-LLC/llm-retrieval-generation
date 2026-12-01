"""rls_check on a real, migrated Postgres: passes on the schema, fails when RLS is switched off."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import pytest
from pgcommon import Config, Pool
from pgcommon.migrate import Runner
from tests.repository.test_corpus_repositories import dsn_base  # noqa: F401  (fixture)

from rag.infrastructure.ops.rls_check import check_database
from rag.infrastructure.persistence.migrate import apply_library_schemas

pytestmark = pytest.mark.integration
MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


@pytest.fixture(params=["corpus", "generation"])
async def migrated(
    request: pytest.FixtureRequest,
    dsn_base: str,  # noqa: F811
) -> AsyncIterator[tuple[str, str, Pool]]:
    name: str = request.param
    admin = await asyncpg.connect(f"{dsn_base}/postgres")
    db = f"llm_d_rlscheck_{name}"
    await admin.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
    await admin.execute(f"CREATE DATABASE {db}")
    await admin.close()
    url = f"{dsn_base}/{db}"
    pool = await Pool.create(Config(dsn=url, max_conns=2, min_conns=1))
    try:
        await apply_library_schemas(pool, name)
        await Runner(url, MIGRATIONS / name).up()
        yield name, url, pool
    finally:
        await pool.drain_and_close()


async def _exec(url: str, sql: str) -> None:
    conn = await asyncpg.connect(url)
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


async def test_passes_on_the_migrated_schema(migrated: tuple[str, str, Pool]) -> None:
    name, _, pool = migrated
    assert await check_database(name, pool) == []


async def test_fails_on_a_scratch_table_and_when_rls_is_disabled(
    migrated: tuple[str, str, Pool],
) -> None:
    name, url, pool = migrated
    await _exec(url, "CREATE TABLE scratch_no_rls (tenant_id uuid)")
    assert await check_database(name, pool) == [
        f"{name}.scratch_no_rls: RLS not enabled, RLS not forced, no policy"
    ]
    await _exec(url, "DROP TABLE scratch_no_rls")
    table = "collections" if name == "corpus" else "artefacts"
    await _exec(url, f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    assert await check_database(name, pool) == [f"{name}.{table}: RLS not enabled"]
    await _exec(
        url,
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY; "
        f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY",
    )
    assert await check_database(name, pool) == [f"{name}.{table}: RLS not forced"]
