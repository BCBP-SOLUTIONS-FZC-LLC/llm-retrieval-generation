"""Migration ``0005_reference_seed``: the reference collection exists before the first request.

C-I1 refuses to create one (COL-3), so without the seed a search against reference scope finds no
row. The seed hardcodes the id and placement in SQL; the domain derives them. These tests fail if
the two ever drift, and pin the rest of what the file promises: the row is readable by every tenant
and writable by none, it is idempotent, and it leaves the generation guard switched on.
"""

# ruff: noqa: F811  (the corpus fixtures are imported, then used as arguments)

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from tests.repository.test_corpus_repositories import (  # noqa: F401  (fixtures)
    OTHER,
    TENANT,
    app,
    dsn,
    dsn_base,
)

from rag.corpusscope import Level, ScopeRequest, ScopeResolver
from rag.domain.corpus.collection import PLATFORM, REFERENCE, Collection
from rag.domain.corpus.index_generation import INITIAL_GENERATION, UNSPECIFIED_CHUNKER
from rag.infrastructure.scope.store import PgCollectionStore

pytestmark = pytest.mark.integration

SEED = Path(__file__).resolve().parents[2] / "migrations" / "corpus" / "0005_reference_seed.up.sql"
EXPECTED = Collection.create(tenant_id=PLATFORM, tender_id=REFERENCE, restricted=False)


async def _read(dsn: str, tenant: UUID, sql: str) -> list[Any]:
    async def run(tx: Any) -> list[Any]:
        return list(await tx.fetch(sql))

    return await app(dsn, tenant).run_in_tx(run)


async def test_the_seeded_row_is_the_one_the_domain_derives(dsn: str) -> None:
    """The SQL carries a literal id and placement; ``Collection.create`` is the authority."""
    (row,) = await _read(dsn, TENANT, "SELECT * FROM collections WHERE type = 'reference'")
    assert row["id"] == EXPECTED.id
    assert (row["tenant_id"], row["tender_id"], row["restricted"]) == (PLATFORM, REFERENCE, False)
    assert (row["physical_collection"], row["shard_key"]) == (
        EXPECTED.physical_collection,
        EXPECTED.shard_key,
    )
    assert (row["status"], row["active_index_generation"]) == ("active", INITIAL_GENERATION)
    assert row["purge_epoch"] == 0 and row["owning_departments"] == []


async def test_the_seeded_generation_is_active_and_verified(dsn: str) -> None:
    """IG-3: generation 1 of a reference collection is created directly ``active``."""

    async def read(tx: Any) -> Any:
        return await tx.fetchrow(
            "SELECT * FROM index_generations WHERE collection_id = $1", EXPECTED.id
        )

    # A reference generation carries the PLATFORM tenant: migration 0009's `platform_read` lets a
    # tenant session read it (SELECT only), so its profile is known (OQ-128).
    seen = await app(dsn, TENANT).run_in_tx(read)
    assert seen is not None and seen["embedding_profile"] == "en-nomic-embed-text@1"
    row = await app(dsn, PLATFORM).run_in_tx(read)
    assert (row["generation"], row["status"], row["tenant_id"]) == (1, "active", PLATFORM)
    assert row["verified_at"] is not None and row["activated_at"] is not None
    assert (row["embedding_profile"], row["chunker_version"]) == (
        "en-nomic-embed-text@1",
        UNSPECIFIED_CHUNKER,
    )


async def test_every_tenant_sees_it_with_its_active_generation_and_none_can_write_it(
    dsn: str,
) -> None:
    for tenant in (TENANT, OTHER):
        rows = await PgCollectionStore(app(dsn, tenant)).load(tenant)
        (ref,) = [r for r in rows if r.type == "reference"]
        assert (ref.id, ref.status, ref.active_generation) == (EXPECTED.id, "active", 1)
        assert ref.active_embedding_profile == "en-nomic-embed-text@1"

    async def write(tx: Any) -> str:
        return str(
            await tx.execute("UPDATE collections SET purge_epoch = 9 WHERE type = 'reference'")
        )

    assert await app(dsn, TENANT).run_in_tx(write) == "UPDATE 0"

    async def write_generation(tx: Any) -> str:
        # `platform_read` is SELECT only: the tenant policy still decides every write
        return str(await tx.execute("UPDATE index_generations SET chunker_version = 'x'"))

    assert await app(dsn, TENANT).run_in_tx(write_generation) == "UPDATE 0"


async def test_a_tenant_with_no_collection_of_its_own_still_resolves_the_reference(
    dsn: str,
) -> None:
    """The point of the seed: the first search against reference scope finds a row (SCOPE-9)."""
    from tests.support_scope import FakeTac4, principal

    resolver = ScopeResolver(
        store=PgCollectionStore(app(dsn, TENANT)), tac4=FakeTac4(), store_timeout_seconds=5.0
    )
    token = await resolver.resolve(principal("tender_admin"), ScopeRequest())
    assert [c.id for c in token.collections] == [EXPECTED.id]
    assert token.level is Level.SEARCH  # reference is read-only for everyone


async def test_running_the_seed_again_changes_nothing(dsn: str) -> None:
    conn = await asyncpg.connect(dsn)
    try:
        # 0009 refuses the placeholder 0005 wrote, so the re-run carries the ref 0009 gave the row
        seed = SEED.read_text().replace(
            "'unspecified', 'unspecified'", "'en-nomic-embed-text@1', 'unspecified'"
        )
        await conn.execute(seed)
        await conn.execute(seed)
        counts = [
            await conn.fetchval(f"SELECT count(*) FROM {t}")  # noqa: S608
            for t in ("collections", "index_generations")
        ]
    finally:
        await conn.close()
    assert counts == [1, 1]


async def test_the_generation_guard_is_back_on_and_still_refuses_an_outsider(dsn: str) -> None:
    """The seed switches the trigger off for one insert; it must not leave it off (IG-3)."""
    conn = await asyncpg.connect(dsn)
    try:
        enabled = await conn.fetchval(
            "SELECT tgenabled::text FROM pg_trigger WHERE tgname = 'trg_generation_transition'"
        )
        assert enabled == "O"  # 'O': fires in origin mode, i.e. enabled
        await conn.execute("SET ROLE rag_owner")
        await conn.execute("SELECT set_config('app.tenant_id', $1, false)", str(PLATFORM))
        with pytest.raises(asyncpg.CheckViolationError):  # rag_owner is not one of our roles
            await conn.execute(
                "INSERT INTO index_generations (collection_id, generation, tenant_id, "
                "embedding_profile, chunker_version, status, verified_at, activated_at) "
                "VALUES ($1, 2, $2, 'x', 'x', 'active', now(), now())",
                EXPECTED.id,
                PLATFORM,
            )
    finally:
        await conn.close()


def statements(sql: str) -> list[str]:
    """What the runner's split mode sends: a chunk after every ';', comment-only chunks skipped."""
    out = []
    for chunk in sql.split(";"):
        if any(line.strip() and not line.strip().startswith("--") for line in chunk.split("\n")):
            out.append(chunk + ";")
    return out


async def test_the_seed_is_atomic_when_the_runner_splits_it_after_every_semicolon(dsn: str) -> None:
    """``x-multi-statement`` makes the runner run each chunk alone: the file must still hold.

    The seed has already run once in the fixture; the down file removes it, and the up file is then
    sent chunk by chunk, as that mode does, with one chunk forced to fail halfway. The trigger must
    be enabled afterwards and no half of the seed may remain.
    """
    conn = await asyncpg.connect(dsn)
    try:
        down = SEED.with_name("0005_reference_seed.down.sql").read_text()
        for chunk in statements(down):
            await conn.execute(chunk)
        chunks = statements(SEED.read_text())
        failing = next(i for i, c in enumerate(chunks) if "INTO index_generations" in c)
        with pytest.raises(asyncpg.PostgresError):
            for i, chunk in enumerate(chunks):
                await conn.execute("SELECT 1/0;" if i == failing else chunk)
        await conn.execute("ROLLBACK;")  # what closing the connection does
        enabled = await conn.fetchval(
            "SELECT tgenabled::text FROM pg_trigger WHERE tgname = 'trg_generation_transition'"
        )
        assert enabled == "O"
        assert await conn.fetchval("SELECT count(*) FROM collections WHERE type = 'reference'") == 0
    finally:
        await conn.close()


async def test_the_database_refuses_the_placeholder_profile(dsn: str) -> None:
    """``ck_gen_profile_real`` (0009): no path can write ``unspecified`` or an empty ref."""
    conn = await asyncpg.connect(dsn)
    try:
        for bad in ("unspecified", ""):
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute(
                    "INSERT INTO index_generations (collection_id, generation, tenant_id, "
                    "embedding_profile, chunker_version, status) "
                    "VALUES ($1, 9, $2, $3, 'x', 'registered')",
                    EXPECTED.id,
                    PLATFORM,
                    bad,
                )
    finally:
        await conn.close()
