"""G4a on a real Postgres 19: locks, concurrency, the updated_at clock, the sweeper's grants."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from eventcommon.outbox import apply_schema
from pgcommon import Config, Pool
from pgcommon.migrate import Runner
from tests.repository.test_corpus_repositories import (
    OTHER,
    REPOS,
    Recorder,
    _seed,
    app,
)
from tests.support_corpus import NOW, PROFILE, PROFILES, TENANT, TENDER

from rag.application.corpus.commands import (
    ActivateGenerationCommand,
    ResolveCollectionCommand,
    RetryMigrationCommand,
)
from rag.application.corpus.generations import (
    ActivateIndexGeneration,
    BumpPurgeEpoch,
    RetryMigration,
)
from rag.application.corpus.resolve import ResolveOrCreateCollection
from rag.application.sweeps import sweeps as s
from rag.domain.corpus.errors import CollectionNotFound, OptimisticLockConflict
from rag.domain.corpus.index_generation import IndexGeneration
from rag.domain.shared.enums import CollectionStatus as C
from rag.domain.shared.enums import IndexGenerationStatus as G
from rag.domain.shared.errors import DomainError, ErrorCode
from rag.infrastructure.config import Settings
from rag.infrastructure.events.publisher import OutboxEventPublisher
from rag.infrastructure.persistence.corpus.transactions import CorpusTransactionRunner
from rag.infrastructure.persistence.pools import bind_tenant_scope, pool_config
from rag.infrastructure.sweeps.directory import PgTenantDirectory

pytestmark = pytest.mark.integration

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


@pytest.fixture(scope="module")
def dsn_base() -> Iterator[str]:
    """A throwaway Postgres 19 (or ``RAG_TEST_PG_DSN_BASE``); skips without Docker."""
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
    host, port = container.get_container_host_ip(), container.get_exposed_port(5432)
    yield f"postgresql://test:test@{host}:{port}"
    container.stop()


@pytest.fixture
async def dsn(dsn_base: str) -> AsyncIterator[str]:
    """A fresh ``llm_corpus`` with every corpus migration and the outbox applied."""
    admin = await asyncpg.connect(f"{dsn_base}/postgres")
    await admin.execute("DROP DATABASE IF EXISTS llm_corpus_g4a")
    await admin.execute("CREATE DATABASE llm_corpus_g4a")
    await admin.close()
    url = f"{dsn_base}/llm_corpus_g4a"
    pool = await Pool.create(Config(dsn=url, max_conns=1, min_conns=1))
    try:
        await apply_schema(pool)
    finally:
        await pool.drain_and_close()
    await Runner(url, MIGRATIONS / "corpus").up()
    yield url


PW = "pw"


async def _login_pool(dsn: str, role: str, group: str, **cfg: Any) -> Pool:
    admin = await asyncpg.connect(dsn)
    await admin.execute(
        f"DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{role}') THEN "
        f"CREATE ROLE {role} LOGIN PASSWORD '{PW}' IN ROLE {group}; END IF; END $$"
    )
    await admin.close()
    host_db = dsn.split("@", 1)[1]
    return await Pool.create(
        pool_config(f"postgresql://{role}:{PW}@{host_db}", role, Settings(), max_conns=4, **cfg)
    )


async def _admin(dsn: str) -> asyncpg.Connection:
    return await asyncpg.connect(dsn)


async def _count(dsn: str, sql: str, *a: Any) -> int:
    c = await _admin(dsn)
    try:
        return int(await c.fetchval(sql, *a))
    finally:
        await c.close()


async def _register(dsn: str, c: Any, *numbers: int) -> None:
    async def work(tx: Any) -> None:
        for n in numbers:
            await REPOS.generations.insert(
                tx,
                IndexGeneration(
                    c.id, n, c.tenant_id, PROFILE, "chunk", G.VERIFIED, NOW, verified_at=NOW
                ),
            )

    await app(dsn, c.tenant_id).run_in_tx(work)


async def _promotion_pair(
    dsn: str, tenant: UUID = TENANT, tender: UUID | None = None
) -> tuple[Any, Any]:
    tender = tender or uuid4()
    src = await _seed(dsn, tenant, tender, status=C.ACTIVE)
    tgt = await _seed(
        dsn, tenant, tender, restricted=True, status=C.MIGRATION_FAILED,
        promoted_from=src.id, migration_id=uuid4(),
    )  # fmt: skip
    return src, tgt


# --- Q2: concurrent C-I1 calls with different flags -------------------------------------------


async def test_q2_concurrent_first_documents_with_different_flags_leave_one_live_row(
    dsn: str,
) -> None:
    tenders = [uuid4() for _ in range(8)]
    calls = [
        ResolveOrCreateCollection(app(dsn), REPOS, Recorder(), profiles=PROFILES).execute(
            ResolveCollectionCommand(TENANT, t, flag)
        )
        for t in tenders
        for flag in (True, False)
    ]
    results = await asyncio.gather(*calls)
    assert sum(r.created for r in results) == len(tenders)  # one creator per tender
    for i, t in enumerate(tenders):
        a, b = results[2 * i], results[2 * i + 1]
        assert a.placement.collection_id == b.placement.collection_id
        assert await _count(dsn, "SELECT count(*) FROM collections WHERE tender_id = $1", t) == 1


# --- Q26/Q31/Q35: racing C-I4 -------------------------------------------------------------------


async def test_q26_two_simultaneous_activations_one_200_one_409_with_the_version_never_500(
    dsn: str,
) -> None:
    cols = []
    for _ in range(6):
        c = await _seed(dsn, tender=uuid4(), status=C.ACTIVE)
        await _register(dsn, c, 2, 3)
        cols.append(c)
    outcomes = await asyncio.gather(
        *(
            ActivateIndexGeneration(
                app(dsn), REPOS, OutboxEventPublisher(), profiles=PROFILES
            ).execute(ActivateGenerationCommand(TENANT, c.id, n, 1))
            for c in cols
            for n in (2, 3)
        ),
        return_exceptions=True,
    )
    for i, c in enumerate(cols):
        pair = outcomes[2 * i : 2 * i + 2]
        oks = [o for o in pair if not isinstance(o, BaseException)]
        losers = [o for o in pair if isinstance(o, BaseException)]
        assert len(oks) == 1 and len(losers) == 1, pair
        assert isinstance(losers[0], OptimisticLockConflict)
        assert losers[0].extensions["recordVersion"] == oks[0].record_version
        assert (
            await _count(
                dsn,
                "SELECT count(*) FROM index_generations "
                "WHERE collection_id = $1 AND status = 'active'",
                c.id,
            )
            == 1
        )


# --- Q27: the repeat's previous, on real timestamps ---------------------------------------------


async def test_q27_a_repeat_returns_the_generation_its_activation_retired(dsn: str) -> None:
    c = await _seed(dsn, status=C.ACTIVE)
    await _register(dsn, c, 2, 3)
    use = ActivateIndexGeneration(app(dsn), REPOS, OutboxEventPublisher(), profiles=PROFILES)
    await use.execute(ActivateGenerationCommand(TENANT, c.id, 3, 1))  # retires 1
    second = await use.execute(ActivateGenerationCommand(TENANT, c.id, 2, 2))  # retires 3
    assert second.previous == 3
    repeat = await use.execute(ActivateGenerationCommand(TENANT, c.id, 2, 99))
    assert repeat.previous == 3  # the old rule gave 1


# --- 4b: a real row lock held by a second connection ---------------------------------------------


async def test_4b_a_row_lock_outlasting_lock_timeout_is_503_busy_and_other_rows_still_answer(
    dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PG_LOCK_TIMEOUT", "400ms")
    held = await _seed(dsn, tender=uuid4(), status=C.ACTIVE)
    other = await _seed(dsn, tender=uuid4(), status=C.ACTIVE)
    pool = await _login_pool(dsn, "rag_app_login", "rag_app")
    holder = await _admin(dsn)
    tx = holder.transaction()
    await tx.start()
    await holder.execute("SELECT 1 FROM collections WHERE id = $1 FOR UPDATE", held.id)
    try:
        use = BumpPurgeEpoch(CorpusTransactionRunner(pool), REPOS)
        with bind_tenant_scope(TENANT):
            started = asyncio.get_running_loop().time()
            with pytest.raises(DomainError) as e:
                await use.execute(held.id)
            waited = asyncio.get_running_loop().time() - started
            assert e.value.code is ErrorCode.SCOPE_STORE_UNAVAILABLE
            assert e.value.retry_after_seconds == 1 and "busy" in (e.value.detail or "")
            assert 0.3 < waited < 3.0
            assert (await use.execute(other.id)).purge_epoch == 1  # another row is unaffected
    finally:
        await tx.rollback()
        await holder.close()
        await pool.drain_and_close()
    assert await _count(dsn, "SELECT purge_epoch FROM collections WHERE id = $1", held.id) == 0


# --- 4a: the clock of the stalled-promotions sweep ----------------------------------------------


async def _age(dsn: str, cid: UUID, days: int = 3) -> None:
    """Back-date a row: the touch trigger is switched off, as only a test would."""
    c = await _admin(dsn)
    try:
        await c.execute("ALTER TABLE collections DISABLE TRIGGER trg_touch_updated_at")
        await c.execute(
            "UPDATE collections SET created_at = now() - make_interval(days => $2), "
            "updated_at = now() - make_interval(days => $2) WHERE id = $1",
            cid,
            days,
        )
        await c.execute("ALTER TABLE collections ENABLE TRIGGER trg_touch_updated_at")
    finally:
        await c.close()


class _Dir:
    async def tenants_with_work(self, sweep: str, before: object) -> list[UUID]:
        return [TENANT]


def _sweep(dsn: str) -> s.StalledPromotions:
    return s.StalledPromotions(
        app(dsn), REPOS, OutboxEventPublisher(), timeout_seconds=3600,
        directory=_Dir(), scope=lambda t: nullcontext(),
    )  # fmt: skip


async def test_4a_the_touch_trigger_stamps_a_status_move_and_a_retried_target_is_not_stalled(
    dsn: str,
) -> None:
    assert (
        await _count(
            dsn,
            "SELECT count(*) FROM pg_trigger WHERE tgrelid = 'collections'::regclass "
            "AND tgname = 'trg_touch_updated_at' AND NOT tgisinternal",
        )
        == 1
    )
    src, tgt = await _promotion_pair(dsn)
    await _age(dsn, tgt.id)
    out = await RetryMigration(app(dsn), REPOS, OutboxEventPublisher()).execute(
        RetryMigrationCommand(TENANT, tgt.id)
    )
    assert out.status == "provisioning" and out.migration_id != tgt.migration_id
    assert (
        await _count(
            dsn,
            "SELECT count(*) FROM collections "
            "WHERE id = $1 AND updated_at > now() - interval '1 minute'",
            tgt.id,
        )
        == 1
    )
    assert (await _sweep(dsn).run()).affected == 0  # not failed again at once
    assert (
        await _count(
            dsn, "SELECT count(*) FROM collections WHERE id=$1 AND status='provisioning'", tgt.id
        )
        == 1
    )
    await _age(dsn, tgt.id)  # control: genuinely stalled, the sweep still catches it
    assert (await _sweep(dsn).run()).affected == 1
    assert (
        await _count(
            dsn,
            "SELECT count(*) FROM collections WHERE id=$1 AND status='migration_failed'",
            tgt.id,
        )
        == 1
    )
    assert src.id


async def test_4a_the_retry_event_is_in_the_outbox_in_the_same_transaction(dsn: str) -> None:
    _, tgt = await _promotion_pair(dsn)
    await RetryMigration(app(dsn), REPOS, OutboxEventPublisher()).execute(
        RetryMigrationCommand(TENANT, tgt.id)
    )
    c = await _admin(dsn)
    rows = await c.fetch("SELECT event_type, payload FROM outbox_events")
    await c.close()
    assert [r["event_type"] for r in rows] == ["CollectionStatusChanged"]
    assert '"migration_retried"' in rows[0]["payload"]


async def test_4a_another_tenant_cannot_retry_it_rls(dsn: str) -> None:
    _, tgt = await _promotion_pair(dsn)
    with pytest.raises(CollectionNotFound):
        await RetryMigration(app(dsn, OTHER), REPOS, Recorder()).execute(
            RetryMigrationCommand(OTHER, tgt.id)
        )
    assert (
        await _count(
            dsn,
            "SELECT count(*) FROM collections WHERE id=$1 AND status='migration_failed'",
            tgt.id,
        )
        == 1
    )


async def test_4a_the_sweeper_role_can_still_enumerate_both_directory_queries(dsn: str) -> None:
    """rag_sweeper has no grant on updated_at, so the directory stays on created_at (a superset)."""
    _, tgt = await _promotion_pair(dsn)
    c = await _admin(dsn)
    await c.execute("UPDATE collections SET status = 'provisioning' WHERE id = $1", tgt.id)
    await c.close()
    await _age(dsn, tgt.id)
    pool = await _login_pool(dsn, "rag_sweeper_login", "rag_sweeper", guc=False)
    try:
        d = PgTenantDirectory(pool, pool)
        from datetime import UTC, datetime

        assert await d.tenants_with_work(s.STALLED_PROMOTIONS, datetime.now(UTC)) == [TENANT]
        c = await _admin(dsn)
        await c.execute("UPDATE collections SET status = 'migration_failed' WHERE id = $1", tgt.id)
        await c.close()
        assert await d.tenants_with_failed_promotions() == [TENANT]
    finally:
        await pool.drain_and_close()


# --- C-I1 slot holders on the real database -------------------------------------------------------


@pytest.mark.parametrize("status", [C.MIGRATION_FAILED, C.SUPERSEDED])
async def test_a_slot_held_by_a_dead_row_is_409_on_the_real_database(dsn: str, status: C) -> None:
    await _seed(dsn, tender=TENDER, restricted=True, status=status)
    with pytest.raises(DomainError) as e:
        await ResolveOrCreateCollection(app(dsn), REPOS, Recorder(), profiles=PROFILES).execute(
            ResolveCollectionCommand(TENANT, TENDER, True)
        )
    assert e.value.code is ErrorCode.COLLECTION_SLOT_UNAVAILABLE


def test_unused() -> None:
    assert replace and timedelta
