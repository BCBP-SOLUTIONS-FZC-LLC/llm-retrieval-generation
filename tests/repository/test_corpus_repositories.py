"""Corpus repositories, triggers and RLS against a real Postgres 19 (testcontainers).

Needs Docker; skipped otherwise. Statements run as ``rag_app`` with ``app.tenant_id`` bound
for the transaction, exactly as the service's pool does, so RLS and the role-keyed trigger
apply. The container's superuser runs the migrations and plays the "other role".
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from eventcommon.outbox import apply_schema
from pgcommon import Config, Pool, constraint_name, is_unique_violation
from pgcommon.migrate import Runner
from tests.support_corpus import NOW, PROFILE, PROFILES, TENANT, TENDER, USER

from rag.application.corpus.commands import ActivateGenerationCommand, ResolveCollectionCommand
from rag.application.corpus.generations import ActivateIndexGeneration
from rag.application.corpus.ports import CorpusRepositories
from rag.application.corpus.resolve import ResolveOrCreateCollection
from rag.application.shared.events import DomainEvent
from rag.domain.corpus.collection import PLATFORM, REFERENCE, Collection
from rag.domain.corpus.index_generation import IndexGeneration
from rag.domain.corpus.retention import RetentionPolicy
from rag.domain.corpus.tenant_lifecycle import TenantLifecycle, TenantState
from rag.domain.shared.enums import CollectionStatus as C
from rag.domain.shared.enums import IndexGenerationStatus as G
from rag.infrastructure.events.publisher import OutboxEventPublisher
from rag.infrastructure.persistence.corpus.repositories import (
    CollectionSlotConflict,
    PgCollectionRepository,
    PgGrantRepository,
    PgIndexGenerationRepository,
    PgRetentionRepository,
    PgTenantLifecycleRepository,
    PgTenantStateWatermarkRepository,
    PgTenderDepartmentsRepository,
)

pytestmark = pytest.mark.integration

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"

OTHER = UUID("0a3f0000-0000-7000-8000-000000000009")
REPOS = CorpusRepositories(
    PgCollectionRepository(),
    PgIndexGenerationRepository(),
    PgGrantRepository(),
    PgRetentionRepository(),
    PgTenantLifecycleRepository(),
    PgTenderDepartmentsRepository(),
    PgTenantStateWatermarkRepository(),
)


@pytest.fixture(scope="module")
def dsn_base() -> str:
    """A throwaway Postgres 19; skips the module when Docker is unavailable.

    ``RAG_TEST_PG_DSN_BASE`` points the tests at an existing server instead (as the generation
    repository tests allow).
    """
    external = os.environ.get("RAG_TEST_PG_DSN_BASE")
    if external:
        yield external
        return
    pytest.importorskip("testcontainers.postgres")
    from testcontainers.postgres import PostgresContainer

    try:
        container = PostgresContainer("postgres:19-alpine", username="test", password="test")
        container.start()
    except Exception as exc:  # no Docker daemon
        pytest.skip(f"Docker unavailable: {exc}")
    yield f"postgresql://test:test@{container.get_container_host_ip()}:{container.get_exposed_port(5432)}"
    container.stop()


@pytest.fixture
async def dsn(dsn_base: str) -> AsyncIterator[str]:
    """A fresh ``llm_corpus`` with every corpus migration applied and the outbox on it."""
    admin = await asyncpg.connect(f"{dsn_base}/postgres")
    await admin.execute("DROP DATABASE IF EXISTS llm_corpus_repo")
    await admin.execute("CREATE DATABASE llm_corpus_repo")
    await admin.close()
    url = f"{dsn_base}/llm_corpus_repo"
    pool = await Pool.create(Config(dsn=url, max_conns=1, min_conns=1))
    try:
        await apply_schema(pool)  # first: migration 0003 grants on the outbox (as migrate_all)
    finally:
        await pool.drain_and_close()
    await Runner(url, MIGRATIONS / "corpus").up()
    yield url


class AppTx:
    """A ``TransactionRunner`` that behaves like the service's pool: rag_app + tenant GUC."""

    def __init__(self, dsn: str, tenant: UUID | None) -> None:
        self.dsn, self.tenant = dsn, tenant

    async def run_in_tx[T](
        self, fn: Callable[[Any], Awaitable[T]], *, read_only: bool = False
    ) -> T:
        """One connection, one transaction, ``SET LOCAL ROLE rag_app``."""
        conn = await asyncpg.connect(self.dsn, statement_cache_size=0)
        try:
            async with conn.transaction():
                await conn.execute("SET LOCAL ROLE rag_app")
                if self.tenant is not None:
                    await conn.execute(
                        "SELECT set_config('app.tenant_id', $1, true)", str(self.tenant)
                    )
                return await fn(conn)
        finally:
            await conn.close()


def app(dsn: str, tenant: UUID | None = TENANT) -> AppTx:
    """Runner for ``tenant``."""
    return AppTx(dsn, tenant)


class ActivityTx(AppTx):
    """As ``AppTx`` but ``rag_activity``: the role the engine's corpus pool logs in under."""

    async def run_in_tx[T](
        self, fn: Callable[[Any], Awaitable[T]], *, read_only: bool = False
    ) -> T:
        """One connection, one transaction, ``SET LOCAL ROLE rag_activity``."""
        conn = await asyncpg.connect(self.dsn, statement_cache_size=0)
        try:
            async with conn.transaction():
                await conn.execute("SET LOCAL ROLE rag_activity")
                if self.tenant is not None:
                    await conn.execute(
                        "SELECT set_config('app.tenant_id', $1, true)", str(self.tenant)
                    )
                return await fn(conn)
        finally:
            await conn.close()


class Recorder:
    """Publisher that records instead of writing the outbox."""

    def __init__(self) -> None:
        self.events: list[DomainEvent] = []

    async def publish(self, tx: Any, event: DomainEvent) -> None:
        self.events.append(event)


async def _seed(
    dsn: str,
    tenant: UUID = TENANT,
    tender: UUID = TENDER,
    *,
    restricted: bool = False,
    status: C | None = None,
    **kw: Any,
) -> Collection:
    c = Collection.create(tenant_id=tenant, tender_id=tender, restricted=restricted, **kw)
    if status:
        c = replace(c, status=status)

    async def work(tx: Any) -> None:
        assert await REPOS.collections.insert(tx, c)
        await REPOS.generations.insert(
            tx,
            IndexGeneration.first(
                embedding_profile=PROFILE,
                collection_id=c.id,
                tenant_id=tenant,
                active=c.status is C.ACTIVE,
                now=NOW,
            ),
        )

    await app(dsn, tenant).run_in_tx(work)
    return c


# --- C-I1 -----------------------------------------------------------------------------------


async def test_resolve_creates_the_row_and_a_verified_generation_one(dsn: str) -> None:
    """COL-11 / IG-3: derived id stored, generation 1 verified, written by rag_app."""
    rec = Recorder()
    result = await ResolveOrCreateCollection(app(dsn), REPOS, rec, profiles=PROFILES).execute(
        ResolveCollectionCommand(TENANT, TENDER)
    )
    assert result.created and result.placement.status == "provisioning"

    async def read(tx: Any) -> tuple[Any, Any]:
        return (
            await tx.fetchrow(
                "SELECT * FROM collections WHERE id = $1", result.placement.collection_id
            ),
            await tx.fetchrow(
                "SELECT * FROM index_generations WHERE collection_id = $1",
                result.placement.collection_id,
            ),
        )

    row, gen = await app(dsn).run_in_tx(read)
    assert (row["record_version"], row["purge_epoch"], row["active_index_generation"]) == (1, 0, 1)
    assert (gen["generation"], gen["status"], gen["verified_at"] is not None) == (
        1,
        "verified",
        True,
    )


async def test_two_concurrent_first_documents_create_one_row(dsn: str) -> None:
    """COL-11: both calls compute the same primary key; one 201, one 200, one row."""
    results = await asyncio.gather(
        *(
            ResolveOrCreateCollection(app(dsn), REPOS, Recorder(), profiles=PROFILES).execute(
                ResolveCollectionCommand(TENANT, TENDER)
            )
            for _ in range(2)
        )
    )
    assert sorted(r.created for r in results) == [False, True]
    assert results[0].placement.collection_id == results[1].placement.collection_id

    async def count(tx: Any) -> int:  # the seeded reference row is not a tender's (0005)
        return int(await tx.fetchval("SELECT count(*) FROM collections WHERE type = 'tender'"))

    assert await app(dsn).run_in_tx(count) == 1


# --- RLS ------------------------------------------------------------------------------------


async def test_tenant_a_cannot_see_or_write_tenant_b_rows(dsn: str) -> None:
    """RLS-3 on collections: zero rows across tenants, and a foreign insert is rejected."""
    c = await _seed(dsn)

    async def visible(tx: Any) -> list[Any]:  # the reference row is every tenant's (0005)
        return list(await tx.fetch("SELECT id FROM collections WHERE type <> 'reference'"))

    assert await app(dsn, OTHER).run_in_tx(visible) == []
    assert await app(dsn, None).run_in_tx(visible) == []  # no GUC: nothing matches
    assert [r["id"] for r in await app(dsn).run_in_tx(visible)] == [c.id]

    foreign = Collection.create(tenant_id=OTHER, tender_id=uuid4(), restricted=False)

    async def insert(tx: Any) -> bool:
        return await REPOS.collections.insert(tx, foreign)

    with pytest.raises(asyncpg.PostgresError):  # WITH CHECK refuses another tenant's row
        await app(dsn).run_in_tx(insert)


async def test_every_table_isolates_by_tenant(dsn: str) -> None:
    """The uniform policy on generations, retention and lifecycle."""
    c = await _seed(dsn)

    async def fill(tx: Any) -> None:
        await REPOS.retention.insert(tx, RetentionPolicy(c.id, TENANT, 30, False, USER))
        await REPOS.lifecycle.upsert(tx, TenantLifecycle(TENANT, TenantState.FROZEN, NOW))

    await app(dsn).run_in_tx(fill)

    async def counts(tx: Any) -> list[int]:
        # the PLATFORM sentinel's generation is readable by every tenant (`platform_read`, 0009)
        platform = "WHERE tenant_id <> '00000000-0000-7000-8000-4c4c4d000003'"
        return [
            int(await tx.fetchval(f"SELECT count(*) FROM {t} {platform}"))
            for t in ("index_generations", "retention_policies", "tenant_lifecycle")
        ]

    assert await app(dsn, OTHER).run_in_tx(counts) == [0, 0, 0]
    assert await app(dsn).run_in_tx(counts) == [1, 1, 1]


async def test_the_state_watermark_refuses_an_older_time_and_isolates_by_tenant(dsn: str) -> None:
    """OQ-121: ``claim`` is one conditional upsert; strictly older loses, equal and newer win."""
    t0, t1 = NOW, NOW + timedelta(minutes=5)

    async def claim(at: datetime, tenant: UUID = TENANT) -> bool:
        async def go(tx: Any) -> bool:
            return await REPOS.state_watermarks.claim(tx, tenant, at)

        return await app(dsn, tenant).run_in_tx(go)

    async def mark(tenant: UUID) -> datetime | None:
        async def go(tx: Any) -> datetime | None:
            return await REPOS.state_watermarks.get(tx, tenant)

        return await app(dsn, tenant).run_in_tx(go)

    assert await mark(TENANT) is None
    assert await claim(t1) is True and await mark(TENANT) == t1  # the first ever inserts
    assert await claim(t0) is False and await mark(TENANT) == t1  # older: refused, unchanged
    assert await claim(t1) is True  # equal: applied
    assert await claim(t1 + timedelta(minutes=1)) is True
    assert await mark(TENANT) == t1 + timedelta(minutes=1)
    assert await mark(OTHER) is None  # RLS: the other tenant sees nothing of it
    assert await claim(t0, OTHER) is True  # and its own mark is its own
    assert await mark(TENANT) == t1 + timedelta(minutes=1)

    async def foreign(tx: Any) -> bool:
        return await REPOS.state_watermarks.claim(tx, OTHER, t1)

    with pytest.raises(asyncpg.PostgresError):  # WITH CHECK refuses a row of another tenant
        await app(dsn).run_in_tx(foreign)


async def test_two_concurrent_first_claims_for_one_tenant_are_applied_one_after_the_other(
    dsn: str,
) -> None:
    """The unique index serialises them: the older one cannot win by arriving second."""
    older, newer = NOW, NOW + timedelta(minutes=5)
    entered, release = asyncio.Event(), asyncio.Event()

    async def newer_holds_the_row(tx: Any) -> bool:
        won = await REPOS.state_watermarks.claim(tx, TENANT, newer)
        entered.set()
        await release.wait()  # still uncommitted: the older delivery must wait for it
        return won

    async def older_arrives(tx: Any) -> bool:
        await entered.wait()
        return await REPOS.state_watermarks.claim(tx, TENANT, older)

    first = asyncio.create_task(app(dsn).run_in_tx(newer_holds_the_row))
    second = asyncio.create_task(app(dsn).run_in_tx(older_arrives))
    await entered.wait()
    await asyncio.sleep(0.2)  # long enough for the older claim to be waiting on the index
    assert not second.done()
    release.set()
    assert await first is True and await second is False


async def test_reference_collection_is_readable_by_every_tenant_and_writable_by_none(
    dsn: str,
) -> None:
    """The read/write pair (§4.8.1): the PLATFORM sentinel is admitted on SELECT only.

    The row is the one migration 0005 seeds, so these tests start with it in place.
    """
    ref = Collection.create(tenant_id=TENANT, tender_id=REFERENCE, restricted=False)
    assert ref.tenant_id == PLATFORM

    async def read(tx: Any) -> Any:
        return await REPOS.collections.get(tx, ref.id)

    assert (await app(dsn, TENANT).run_in_tx(read)).id == ref.id
    assert (await app(dsn, OTHER).run_in_tx(read)).id == ref.id

    async def write(tx: Any) -> Any:
        return await tx.execute("UPDATE collections SET purge_epoch = 9 WHERE id = $1", ref.id)

    assert (await app(dsn, TENANT).run_in_tx(write)) == "UPDATE 0"  # no tenant can write it
    assert (await app(dsn, PLATFORM).run_in_tx(write)) == "UPDATE 1"  # the platform itself may

    async def forge(tx: Any) -> Any:  # a tenant cannot plant a second reference row
        return await REPOS.collections.insert(
            tx, replace(ref, id=uuid4(), tender_id=uuid4(), restricted=True)
        )

    with pytest.raises(asyncpg.PostgresError):
        await app(dsn, TENANT).run_in_tx(forge)


# --- triggers and constraints ---------------------------------------------------------------


async def test_restricted_is_immutable(dsn: str) -> None:
    """COL-2: ``trg_collection_restricted_immutable`` refuses the change with 23514."""
    c = await _seed(dsn)

    async def flip(tx: Any) -> None:
        await tx.execute("UPDATE collections SET restricted = true WHERE id = $1", c.id)

    with pytest.raises(asyncpg.CheckViolationError):
        await app(dsn).run_in_tx(flip)


async def test_record_version_bumps_on_change_and_not_on_a_no_op(dsn: str) -> None:
    """§4.8.2 / §14.1: server-side bump; the version predicate guards the write."""
    c = await _seed(dsn)

    async def work(tx: Any) -> tuple[int | None, int | None, int | None]:
        no_op = await REPOS.collections.update(tx, c, 1)
        changed = await REPOS.collections.update(tx, replace(c, status=C.ACTIVE), 1)
        stale = await REPOS.collections.update(tx, replace(c, status=C.ACTIVE), 1)
        return no_op, changed, stale

    assert await app(dsn).run_in_tx(work) == (1, 2, None)


async def test_freeze_check_constraint(dsn: str) -> None:
    """COL-12 / ck_coll_freeze: frozen without status_before_freeze is refused."""
    c = await _seed(dsn)

    async def bad(tx: Any) -> None:
        await tx.execute("UPDATE collections SET status = 'frozen' WHERE id = $1", c.id)

    with pytest.raises(asyncpg.CheckViolationError):
        await app(dsn).run_in_tx(bad)

    async def good(tx: Any) -> Collection | None:
        await REPOS.collections.update(tx, c.freeze(), 1)
        return await REPOS.collections.get(tx, c.id)

    frozen = await app(dsn).run_in_tx(good)
    assert frozen is not None and (frozen.status, frozen.status_before_freeze) == (
        C.FROZEN,
        C.PROVISIONING,
    )


async def test_promotion_rows_and_the_unique_indexes(dsn: str) -> None:
    """COL-9: original + target coexist; a second target and a second active row do not."""
    src = await _seed(dsn, status=C.ACTIVE)
    tgt = await _seed(dsn, restricted=True, promoted_from=src.id, migration_id=uuid4())

    other_target = replace(tgt, id=uuid4())

    async def dup(tx: Any) -> None:
        await REPOS.collections.insert(tx, other_target)

    with pytest.raises(CollectionSlotConflict) as slot:  # uq_coll_tender
        await app(dsn).run_in_tx(dup)
    # raised by the repository (ON CONFLICT DO NOTHING hid the database's own error), and
    # classified by pgcommon exactly like the real one
    assert is_unique_violation(slot.value) and constraint_name(slot.value) == "uq_coll_tender"

    async def two_active(tx: Any) -> None:
        await REPOS.collections.update(tx, replace(tgt, status=C.ACTIVE), 1)

    with pytest.raises(Exception) as active:  # noqa: B017 - the real database error, below
        await app(dsn).run_in_tx(two_active)  # uq_coll_active: supersede first
    assert is_unique_violation(active.value) and constraint_name(active.value) == "uq_coll_active"


async def test_generation_transition_trigger(dsn: str) -> None:
    """IG-5: verified -> active only; skipped or reversed steps and wrong roles are 23514."""
    c = await _seed(dsn)

    async def skip(tx: Any) -> None:
        await tx.execute(
            "UPDATE index_generations SET status = 'retired' WHERE collection_id = $1", c.id
        )

    with pytest.raises(asyncpg.CheckViolationError):
        await app(dsn).run_in_tx(skip)

    async def insert_building(tx: Any) -> None:
        await REPOS.generations.insert(
            tx, IndexGeneration(c.id, 2, TENANT, "e", "c", G.BUILDING, NOW, verified_at=NOW)
        )

    with pytest.raises(asyncpg.CheckViolationError):  # IG-3: created registered, verified or active
        await app(dsn).run_in_tx(insert_building)

    # A superuser is a member of every role, so it would pass the membership check: a plain role
    # that is neither rag_app nor rag_activity stands in for "another service".
    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'outsider') "
            "THEN CREATE ROLE outsider NOLOGIN; END IF; END $$"
        )
        await admin.execute("GRANT SELECT, INSERT ON index_generations TO outsider")
        await admin.execute("SET ROLE outsider")
        await admin.execute("SELECT set_config('app.tenant_id', $1, false)", str(TENANT))
        with pytest.raises(asyncpg.PostgresError, match="by outsider"):
            await admin.execute(
                "INSERT INTO index_generations (collection_id, generation, tenant_id, "
                "embedding_profile, chunker_version, status, verified_at) "
                "VALUES ($1, 5, $2, 'e', 'c', 'verified', now())",
                c.id,
                TENANT,
            )
    finally:
        await admin.close()


async def test_purged_tenant_lifecycle_is_terminal(dsn: str) -> None:
    """TL-1: ``trg_tl_purged_terminal`` refuses UPDATE and DELETE of a purged row."""

    async def purge(tx: Any) -> None:
        await REPOS.lifecycle.upsert(tx, TenantLifecycle(TENANT, TenantState.FROZEN, NOW))
        await REPOS.lifecycle.upsert(tx, TenantLifecycle(TENANT, TenantState.PURGED, NOW))

    await app(dsn).run_in_tx(purge)

    async def undo(tx: Any) -> None:
        await REPOS.lifecycle.upsert(tx, TenantLifecycle(TENANT, TenantState.FROZEN, NOW))

    with pytest.raises(asyncpg.CheckViolationError):
        await app(dsn).run_in_tx(undo)

    async def delete(tx: Any) -> None:
        await REPOS.lifecycle.delete(tx, TENANT)

    with pytest.raises(asyncpg.CheckViolationError):
        await app(dsn).run_in_tx(delete)


# --- C-I4 with the real outbox --------------------------------------------------------------


async def test_activation_writes_state_and_event_row_in_one_transaction(dsn: str) -> None:
    """EVT-8 / IG-1: the outbox row is on the same connection; a retry adds none."""
    c = await _seed(dsn, status=C.ACTIVE)

    async def register(tx: Any) -> None:
        await REPOS.generations.insert(
            tx,
            IndexGeneration(c.id, 2, TENANT, PROFILE, "c-1.9.0", G.VERIFIED, NOW, verified_at=NOW),
        )

    await app(dsn).run_in_tx(register)
    use = ActivateIndexGeneration(app(dsn), REPOS, OutboxEventPublisher(), profiles=PROFILES)
    first = await use.execute(ActivateGenerationCommand(TENANT, c.id, 2, 1))
    assert (first.active_index_generation, first.previous) == (2, 1)
    again = await use.execute(ActivateGenerationCommand(TENANT, c.id, 2, 99))
    assert again.active_index_generation == 2

    admin = await asyncpg.connect(dsn)
    rows = await admin.fetch("SELECT event_type FROM outbox_events")
    states = await admin.fetch(
        "SELECT generation, status FROM index_generations WHERE collection_id = $1 "
        "ORDER BY generation",
        c.id,
    )
    await admin.close()
    assert [r["event_type"] for r in rows] == ["IndexGenerationActivated"]
    assert [(r["generation"], r["status"]) for r in states] == [(1, "retired"), (2, "active")]


async def test_active_generations_is_none_until_one_is_activated_and_follows_the_reference(
    dsn: str,
) -> None:
    """#9 / SCOPE-12: the column is never NULL and says 1 before any activation; the active row
    is the truth. A reference row's generations are hidden from a tenant (PLATFORM tenant), so
    its column is the answer."""
    provisioning = await _seed(dsn, status=C.PROVISIONING)  # generation 1 exists, not active
    active = await _seed(dsn, tender=uuid4(), status=C.ACTIVE)  # generation 1 active
    admin = await asyncpg.connect(dsn)
    ref = Collection.create(tenant_id=TENANT, tender_id=REFERENCE, restricted=False)
    await admin.execute("SELECT set_config('app.tenant_id', $1, false)", str(PLATFORM))
    await admin.execute("SET ROLE rag_app")
    await REPOS.collections.insert(admin, ref)
    await admin.close()

    async def read(tx: Any) -> dict[Any, Any]:
        return await REPOS.collections.active_generations(
            tx, [provisioning.id, active.id, ref.id, uuid4()]
        )

    got = await app(dsn, TENANT).run_in_tx(read)
    assert got == {provisioning.id: None, active.id: 1, ref.id: ref.active_index_generation}


# --- other repository behaviour -------------------------------------------------------------


async def test_purge_epoch_and_close_tender_and_retention_roundtrip(dsn: str) -> None:
    """C-I6 atomic increment, COL-14 once-only close, P-6 version-guarded update."""
    c = await _seed(dsn)

    async def work(tx: Any) -> tuple[Any, ...]:
        epochs = [await REPOS.collections.bump_purge_epoch(tx, c.id) for _ in range(2)]
        closed = await REPOS.collections.close_tender(tx, TENANT, TENDER, NOW)
        again = await REPOS.collections.close_tender(tx, TENANT, TENDER, NOW)
        made = await REPOS.retention.insert(tx, RetentionPolicy(c.id, TENANT, 30, False, USER))
        dup = await REPOS.retention.insert(tx, RetentionPolicy(c.id, TENANT, 31, False, USER))
        stale = await REPOS.retention.update(tx, replace(made, retain_days=60), 7)  # type: ignore[arg-type]
        ok = await REPOS.retention.update(tx, replace(made, retain_days=60), 1)  # type: ignore[arg-type]
        return epochs, closed, again, dup, stale, ok.record_version if ok else None  # type: ignore[union-attr]

    epochs, closed, again, dup, stale, version = await app(dsn).run_in_tx(work)
    assert (epochs, closed, again, dup, stale, version) == ([1, 2], 1, 0, None, None, 2)


async def test_tenant_row_deletion_handles_the_promotion_foreign_key(dsn: str) -> None:
    """§21.1 phase two: targets before sources; leaves tenant_lifecycle; spares other tenants."""
    src = await _seed(dsn, status=C.ACTIVE)
    await _seed(dsn, restricted=True, promoted_from=src.id, migration_id=uuid4())
    mine = await _seed(dsn, tender=uuid4())
    theirs = await _seed(dsn, tenant=OTHER)

    async def purge(tx: Any) -> int:
        await REPOS.retention.insert(tx, RetentionPolicy(mine.id, TENANT, 30, False, USER))
        await REPOS.lifecycle.upsert(tx, TenantLifecycle(TENANT, TenantState.PURGED, NOW))
        return await REPOS.collections.delete_tenant_rows(tx, TENANT)

    assert await app(dsn).run_in_tx(purge) == 3

    async def left(tx: Any) -> tuple[int, int]:
        return (
            int(await tx.fetchval("SELECT count(*) FROM collections WHERE type <> 'reference'")),
            int(await tx.fetchval("SELECT count(*) FROM tenant_lifecycle")),
        )

    assert await app(dsn).run_in_tx(left) == (0, 1)
    assert await app(dsn, OTHER).run_in_tx(left) == (1, 0)
    assert theirs.id  # the other tenant's row survived


async def test_lookup_by_tender_skips_superseded_and_lists_by_tenant_exclude_platform(
    dsn: str,
) -> None:
    """The repository lookups the use cases rely on."""
    src = await _seed(dsn, status=C.ACTIVE)

    async def supersede(tx: Any) -> None:
        await REPOS.collections.update(tx, src.supersede(), 1)

    await app(dsn).run_in_tx(supersede)
    assert (
        await app(dsn).run_in_tx(
            lambda tx: REPOS.collections.find_by_tender(tx, TENANT, TENDER, src.type)
        )
        == []
    )
    rows = await app(dsn).run_in_tx(lambda tx: REPOS.collections.list_by_tenant(tx, TENANT))
    assert [r.status for r in rows] == [C.SUPERSEDED]


# --- tender_departments (TenderDepartmentsChanged, rev 2.160) ---------------------------------
DEPT_A, DEPT_B, DEPT_C = (UUID(int=n) for n in (201, 202, 203))


async def _apply(
    dsn: str,
    version: int,
    *ids: UUID,
    tenant: UUID = TENANT,
    tender: UUID = TENDER,
    shared: tuple[UUID, ...] = (),
) -> bool:
    return await app(dsn, tenant).run_in_tx(  # type: ignore[no-any-return]
        lambda tx: REPOS.tender_departments.apply(tx, tenant, tender, version, tuple(ids), shared)
    )


async def _row(dsn: str, tenant: UUID = TENANT, tender: UUID = TENDER) -> Any:
    async def read(tx: Any) -> Any:
        return await tx.fetchrow(
            "SELECT version, department_ids FROM tender_departments WHERE tender_id = $1", tender
        )

    return await app(dsn, tenant).run_in_tx(read)


async def test_only_a_strictly_higher_version_replaces_the_list(dsn: str) -> None:
    assert await _apply(dsn, 3, DEPT_A) is True  # the first one inserts
    assert await _apply(dsn, 3, DEPT_B) is False  # equal: a redelivery
    assert await _apply(dsn, 2, DEPT_B) is False  # older
    row = await _row(dsn)
    assert (row["version"], list(row["department_ids"])) == (3, [DEPT_A])
    assert await _apply(dsn, 4, DEPT_B, DEPT_C) is True
    assert list((await _row(dsn))["department_ids"]) == [DEPT_B, DEPT_C]
    assert await _apply(dsn, 5) is True  # an empty list is an answer
    assert list((await _row(dsn))["department_ids"]) == []


async def test_a_version_below_one_is_refused_by_the_table(dsn: str) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        await _apply(dsn, 0, DEPT_A)


async def test_tender_departments_isolate_by_tenant_and_refuse_a_foreign_write(dsn: str) -> None:
    await _apply(dsn, 1, DEPT_A)
    assert await _row(dsn, OTHER) is None  # tenant B sees nothing of tenant A's row
    assert await _row(dsn, None) is None  # no GUC: nothing matches
    with pytest.raises(asyncpg.PostgresError):  # WITH CHECK refuses another tenant's row
        await app(dsn).run_in_tx(
            lambda tx: REPOS.tender_departments.apply(tx, OTHER, TENDER, 1, (DEPT_A,))
        )
    assert await _apply(dsn, 1, DEPT_B, tenant=OTHER) is True  # each tenant has its own row
    assert list((await _row(dsn))["department_ids"]) == [DEPT_A]


async def test_rag_activity_reads_the_departments_and_can_write_none(dsn: str) -> None:
    """The engine's scope re-resolution runs the store query as rag_activity."""
    await _apply(dsn, 1, DEPT_A)
    read = lambda tx: tx.fetchval("SELECT count(*) FROM tender_departments")  # noqa: E731
    assert await ActivityTx(dsn, TENANT).run_in_tx(read) == 1
    for sql in (
        "INSERT INTO tender_departments (tenant_id, tender_id, version) "
        f"VALUES ('{TENANT}', '{uuid4()}', 1)",
        "UPDATE tender_departments SET version = 9",
        "DELETE FROM tender_departments",
    ):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await ActivityTx(dsn, TENANT).run_in_tx(lambda tx, q=sql: tx.execute(q))  # type: ignore[misc]


async def test_the_scope_store_reads_departments_as_rag_app_and_as_rag_activity(dsn: str) -> None:
    from rag.infrastructure.scope.store import PgCollectionStore

    c = await _seed(dsn, status=C.ACTIVE)
    for runner in (app(dsn), ActivityTx(dsn, TENANT)):
        (row,) = [r for r in await PgCollectionStore(runner).load(TENANT) if r.id == c.id]
        assert row.owning_departments == ()  # no row yet: the column answers
    await _apply(dsn, 1, DEPT_A, shared=(DEPT_B,))
    for runner in (app(dsn), ActivityTx(dsn, TENANT)):
        (row,) = [r for r in await PgCollectionStore(runner).load(TENANT) if r.id == c.id]
        assert row.owning_departments == (DEPT_A,) and row.shared_departments == (DEPT_B,)
    await _apply(dsn, 2)  # an empty list revokes every department
    (row,) = [r for r in await PgCollectionStore(app(dsn)).load(TENANT) if r.id == c.id]
    assert row.owning_departments == ()


async def test_a_list_that_arrives_before_the_collection_applies_once_it_exists(dsn: str) -> None:
    from rag.infrastructure.scope.store import PgCollectionStore

    await _apply(dsn, 1, DEPT_A)  # the Deliverable is created, no document yet
    assert [r for r in await PgCollectionStore(app(dsn)).load(TENANT) if r.type == "tender"] == []
    c = await _seed(dsn, status=C.ACTIVE)  # C-I1 creates it with the first document
    (row,) = [r for r in await PgCollectionStore(app(dsn)).load(TENANT) if r.id == c.id]
    assert row.owning_departments == (DEPT_A,)


async def test_the_store_never_leaks_one_tenders_list_to_another_tender_or_tenant(
    dsn: str,
) -> None:
    from rag.infrastructure.scope.store import PgCollectionStore

    mine = await _seed(dsn, status=C.ACTIVE)
    other_tender = await _seed(dsn, tender=uuid4(), status=C.ACTIVE)
    theirs = await _seed(dsn, tenant=OTHER, status=C.ACTIVE)
    await _apply(dsn, 1, DEPT_A)  # only for TENDER, only in TENANT
    rows = {r.id: r for r in await PgCollectionStore(app(dsn)).load(TENANT)}
    assert rows[mine.id].owning_departments == (DEPT_A,)
    assert rows[other_tender.id].owning_departments == ()
    assert theirs.id not in rows


async def test_working_members_get_their_role_level_shared_ones_search_and_others_none(
    dsn: str,
) -> None:
    from tests.support_scope import FakeTac4, principal

    from rag.corpusscope import Level, ScopeRequest, ScopeResolver
    from rag.infrastructure.scope.store import PgCollectionStore

    c = await _seed(dsn, status=C.ACTIVE)
    resolver = ScopeResolver(
        store=PgCollectionStore(app(dsn)), tac4=FakeTac4(), store_timeout_seconds=5.0
    )
    await _apply(dsn, 1, DEPT_A, shared=(DEPT_B,))  # DEPT_A works on it, DEPT_B has it shared
    for department, level in ((DEPT_A, Level.GENERATE), (DEPT_B, Level.SEARCH)):
        token = await resolver.resolve(
            principal("tender_admin", departments=(department,)), ScopeRequest()
        )
        assert c.id in [x.id for x in token.collections]
        assert token.level is level  # a shared department searches and acts on nothing
    # a member of some other department has the reference collection only, never the Tender
    token = await resolver.resolve(principal("tender_admin", departments=(DEPT_C,)), ScopeRequest())
    assert c.id not in [x.id for x in token.collections]
    await _apply(dsn, 2)  # the list is emptied
    token = await resolver.resolve(principal("tender_admin", departments=(DEPT_A,)), ScopeRequest())
    assert c.id not in [x.id for x in token.collections]


async def test_a_restricted_tender_never_reads_its_departments(dsn: str) -> None:
    from tests.support_scope import FakeTac4, principal

    from rag.corpusscope import ScopeRequest, ScopeResolver
    from rag.infrastructure.scope.store import PgCollectionStore

    c = await _seed(dsn, restricted=True, status=C.ACTIVE)
    await _apply(dsn, 1, DEPT_A)  # a list for a restricted Tender: stored, never read
    resolver = ScopeResolver(
        store=PgCollectionStore(app(dsn)), tac4=FakeTac4(), store_timeout_seconds=5.0
    )
    token = await resolver.resolve(principal("tender_admin", departments=(DEPT_A,)), ScopeRequest())
    assert c.id not in [x.id for x in token.collections]  # only the reference collection is left


async def test_a_tender_purge_and_a_tenant_purge_delete_the_lists(dsn: str) -> None:
    from rag.application.corpus.lifecycle import BeginTenderPurge

    await _seed(dsn, status=C.ACTIVE)
    other = uuid4()
    await _seed(dsn, tender=other, status=C.ACTIVE)
    await _apply(dsn, 1, DEPT_A)
    await _apply(dsn, 1, DEPT_B, tender=other)
    await _apply(dsn, 1, DEPT_C, tenant=OTHER)
    await BeginTenderPurge(app(dsn), REPOS, Recorder()).execute(TENANT, TENDER)
    assert await _row(dsn) is None  # the purged Tender's list is gone
    assert await _row(dsn, TENANT, other) is not None  # another Tender's list stays
    await app(dsn).run_in_tx(lambda tx: REPOS.collections.delete_tenant_rows(tx, TENANT))
    assert await _row(dsn, TENANT, other) is None  # phase two of a tenant purge
    assert await _row(dsn, OTHER) is not None  # another tenant's list stays
