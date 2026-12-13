"""G4a rulings (AN4 4a, Q2, Q3, Q4, Q26-Q29, Q33, Q40, Q44, Q50) at use-case level, on fakes."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from tests.support_corpus import NOW, OTHER_TENANT, PROFILES, TENANT, TENDER, FakePoints, World
from tests.support_logs import RecordingLog

from rag.application.corpus import generations as gens
from rag.application.corpus.commands import (
    ActivateGenerationCommand,
    MigrationOutcome,
    MigrationResultCommand,
    ResolveCollectionCommand,
    RetryMigrationCommand,
)
from rag.application.corpus.generations import (
    ActivateIndexGeneration,
    ReportMigrationResult,
    RetryMigration,
)
from rag.application.corpus.resolve import ResolveOrCreateCollection
from rag.application.sweeps import sweeps as s
from rag.domain.corpus.collection import TENANT_WIDE, derive_collection_id
from rag.domain.corpus.errors import (
    CollectionNotFound,
    CollectionSlotConflict,
    MigrationIncomplete,
    MigrationMismatch,
    OptimisticLockConflict,
)
from rag.domain.shared.enums import CollectionStatus as C
from rag.domain.shared.enums import CollectionType
from rag.domain.shared.enums import IndexGenerationStatus as G
from rag.domain.shared.errors import DomainError, ErrorCode


def _resolve(w: World) -> ResolveOrCreateCollection:
    return ResolveOrCreateCollection(w.tx, w.repos, w.events, profiles=PROFILES, clock=lambda: NOW)


def _activate(w: World) -> ActivateIndexGeneration:
    return ActivateIndexGeneration(w.tx, w.repos, w.events, profiles=PROFILES, clock=lambda: NOW)


def _promotion(w: World, status: C = C.PROVISIONING):  # type: ignore[no-untyped-def]
    src = w.add_collection(status=C.ACTIVE)
    mid = uuid4()
    tgt = w.add_collection(restricted=True, status=status, promoted_from=src.id, migration_id=mid)
    return src, tgt, mid


# --- C-I1: Q2, Q3, Q4 and the slot holder -------------------------------------------------------


async def test_q2_creation_takes_the_slot_lock_after_the_first_miss_and_before_the_insert() -> None:
    w = World()
    await _resolve(w).execute(ResolveCollectionCommand(TENANT, TENDER, None))
    assert w.state.slot_locks == [(TENANT, TENDER, CollectionType.TENDER)]


async def test_q2_an_existing_row_needs_no_lock() -> None:
    w = World()
    w.add_collection(status=C.ACTIVE)
    await _resolve(w).execute(ResolveCollectionCommand(TENANT, TENDER, None))
    assert w.state.slot_locks == []


async def test_q2_the_loser_of_the_lock_returns_the_winners_row_whatever_its_flag() -> None:
    """The second lookup, under the lock, finds the other flag's row and returns it (LD-43)."""
    w = World()
    use = _resolve(w)
    real_find = w.repos.collections.find_by_tender
    calls = 0

    async def find(tx, *a, **kw):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        if calls == 1:  # the winner commits a restricted row while we wait for the lock
            await _resolve(w).execute(ResolveCollectionCommand(TENANT, TENDER, True))
            return []
        return await real_find(tx, *a, **kw)

    w.repos.collections.find_by_tender = find  # type: ignore[method-assign]
    out = await use.execute(ResolveCollectionCommand(TENANT, TENDER, False))
    assert not out.created and out.placement.restricted is True
    assert len(w.state.collections) == 1


async def test_q3_the_flag_is_ignored_for_a_tenant_wide_collection() -> None:
    w = World()
    out = await _resolve(w).execute(ResolveCollectionCommand(TENANT, TENANT_WIDE, True))
    assert out.placement.restricted is False
    assert out.placement.collection_id == derive_collection_id(
        CollectionType.TENANT, TENANT, TENANT_WIDE, False
    )
    [row] = w.state.collections.values()
    assert row.restricted is False


async def test_q4_a_slot_conflict_on_insert_returns_the_row_found_on_the_reread() -> None:
    w = World()
    other = w.add_collection(status=C.ACTIVE, restricted=True)
    real_find = w.repos.collections.find_by_tender
    calls = 0

    async def find(tx, *a, **kw):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        return [] if calls <= 2 else await real_find(tx, *a, **kw)  # misses, then the re-read hits

    async def insert(tx, c):  # type: ignore[no-untyped-def]
        raise CollectionSlotConflict

    w.repos.collections.find_by_tender = find  # type: ignore[method-assign]
    w.repos.collections.insert = insert  # type: ignore[method-assign]
    out = await _resolve(w).execute(ResolveCollectionCommand(TENANT, TENDER, False))
    assert out.placement.collection_id == other.id and not out.created


@pytest.mark.parametrize("status", [C.MIGRATION_FAILED, C.SUPERSEDED])
async def test_a_slot_held_by_a_dead_row_is_409_never_500(status: C) -> None:
    w = World()
    w.add_collection(status=status, restricted=True)
    # a migration_failed row holds the slot against every flag; a superseded one holds its own id
    for flag in (True, False, None) if status is C.MIGRATION_FAILED else (True,):
        with pytest.raises(DomainError) as e:
            await _resolve(w).execute(ResolveCollectionCommand(TENANT, TENDER, flag))
        assert e.value.code is ErrorCode.COLLECTION_SLOT_UNAVAILABLE
    assert w.state.events("CollectionProvisioned") == []
    assert len(w.state.collections) == 1


# --- C-I4: Q26/Q31/Q35, Q27, Q28/Q29/Q45, Q33 ---------------------------------------------------


async def test_q26_the_collection_row_is_locked_before_anything_is_decided() -> None:
    w = World()
    c = w.add_collection(status=C.PROVISIONING)
    await _activate(w).execute(ActivateGenerationCommand(TENANT, c.id, 1, c.record_version))
    assert w.state.locked == [c.id]


async def test_q27_a_repeat_returns_the_generation_its_activation_retired() -> None:
    w = World()
    c = w.add_collection(status=C.ACTIVE)
    for n in (2, 3):
        w.add_generation(c, n, G.VERIFIED)
    use = _activate(w)
    v = w.state.collections[c.id].record_version
    await use.execute(ActivateGenerationCommand(TENANT, c.id, 3, v))  # retires 1
    v = w.state.collections[c.id].record_version
    out2 = await use.execute(ActivateGenerationCommand(TENANT, c.id, 2, v))  # retires 3
    assert out2.previous == 3
    repeat = await use.execute(ActivateGenerationCommand(TENANT, c.id, 2, 1))
    assert repeat.previous == 3  # not the highest retired below 2 (which is 1)


@pytest.mark.parametrize("n", [0, -1, 2**31, 2**40])
async def test_q33_a_generation_outside_int32_is_404_without_touching_the_database(n: int) -> None:
    w = World()
    c = w.add_collection(status=C.PROVISIONING)
    with pytest.raises(CollectionNotFound):
        await _activate(w).execute(ActivateGenerationCommand(TENANT, c.id, n, 1))
    assert w.state.locked == []


async def test_q28_activating_a_superseded_collection_is_404() -> None:
    w = World()
    c = w.add_collection(status=C.SUPERSEDED)
    with pytest.raises(CollectionNotFound):
        await _activate(w).execute(ActivateGenerationCommand(TENANT, c.id, 1, 1))
    assert w.state.events() == []


@pytest.mark.parametrize("status", [C.PROVISIONING, C.MIGRATION_FAILED])
async def test_q29_q45_an_incomplete_promotion_target_is_409_migration_incomplete(
    status: C,
) -> None:
    w = World()
    _, tgt, _ = _promotion(w, status)
    w.state.generations[(tgt.id, 1)] = replace(w.state.generations[(tgt.id, 1)], status=G.VERIFIED)
    with pytest.raises(MigrationIncomplete) as e:
        await _activate(w).execute(ActivateGenerationCommand(TENANT, tgt.id, 1, tgt.record_version))
    assert e.value.code is ErrorCode.MIGRATION_INCOMPLETE
    assert w.state.collections[tgt.id].status is status and w.state.events() == []


async def test_an_active_promotion_target_still_takes_c_i4() -> None:
    w = World()
    src = w.add_collection(status=C.SUPERSEDED)  # after the cutover
    tgt = w.add_collection(
        restricted=True, status=C.ACTIVE, promoted_from=src.id, migration_id=uuid4()
    )
    w.add_generation(tgt, 2, G.VERIFIED)
    out = await _activate(w).execute(
        ActivateGenerationCommand(TENANT, tgt.id, 2, tgt.record_version)
    )
    assert out.active_index_generation == 2


# --- C-I8: Q40, Q44, Q50 -----------------------------------------------------------------------


async def test_q40_the_failure_reason_is_logged_with_ids_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = RecordingLog()
    monkeypatch.setattr(gens, "log", rec)
    w = World()
    _, tgt, mid = _promotion(w)
    use = ReportMigrationResult(w.tx, w.repos, w.events, FakePoints(0), clock=lambda: NOW)
    await use.execute(
        MigrationResultCommand(TENANT, tgt.id, mid, MigrationOutcome.FAILED, reason="x" * 300)
    )
    [(_, event, fields)] = [r for r in rec.records if r[1] == "promotion_failed"]
    assert fields == {
        "collection_id": str(tgt.id),
        "migration_id": str(mid),
        "reason": "x" * 120,
    }


async def test_q44_a_source_of_another_tender_is_a_mismatch_not_a_500() -> None:
    w = World()
    src = w.add_collection(status=C.ACTIVE, tender_id=uuid4())
    mid = uuid4()
    tgt = w.add_collection(
        restricted=True, status=C.PROVISIONING, promoted_from=src.id, migration_id=mid
    )
    use = ReportMigrationResult(w.tx, w.repos, w.events, FakePoints(5), clock=lambda: NOW)
    with pytest.raises(MigrationMismatch):
        await use.execute(
            MigrationResultCommand(TENANT, tgt.id, mid, MigrationOutcome.COMPLETE, points_copied=5)
        )
    assert w.state.collections[src.id].status is C.ACTIVE


async def test_q50_a_slow_point_count_fails_the_cutover_with_503_and_changes_nothing() -> None:
    w = World()
    src, tgt, mid = _promotion(w)

    class Hung:
        async def count_tender_points(self, source: object) -> int:
            await asyncio.sleep(30)
            return 0

    use = ReportMigrationResult(
        w.tx, w.repos, w.events, Hung(), clock=lambda: NOW, count_timeout_seconds=0.05
    )
    with pytest.raises(DomainError) as e:
        await use.execute(
            MigrationResultCommand(TENANT, tgt.id, mid, MigrationOutcome.COMPLETE, points_copied=5)
        )
    assert e.value.code is ErrorCode.SCOPE_STORE_UNAVAILABLE
    assert w.state.collections[src.id].status is C.ACTIVE
    assert w.state.collections[tgt.id].status is C.PROVISIONING and w.state.events() == []


def test_q50_the_default_count_bound_is_three_seconds() -> None:
    assert gens.POINT_COUNT_TIMEOUT_SECONDS == 3.0


# --- 4a: RetryMigration -------------------------------------------------------------------------


def _retry(w: World) -> RetryMigration:
    return RetryMigration(w.tx, w.repos, w.events)


async def test_4a_a_failed_target_goes_back_to_provisioning_with_a_fresh_migration_id() -> None:
    w = World()
    src, tgt, old = _promotion(w, C.MIGRATION_FAILED)
    out = await _retry(w).execute(RetryMigrationCommand(TENANT, tgt.id))
    row = w.state.collections[tgt.id]
    assert row.status is C.PROVISIONING and row.migration_id not in (None, old)
    assert out.migration_id == row.migration_id and out.status == "provisioning"
    [ev] = w.state.events("CollectionStatusChanged")
    assert ev.payload["from_status"] == "migration_failed"
    assert ev.payload["to_status"] == "provisioning"
    assert ev.payload["reason"] == "migration_retried"
    assert w.state.collections[src.id].status is C.ACTIVE
    assert w.state.locked == [tgt.id, src.id]


async def test_4a_a_late_complete_from_the_dead_attempt_is_a_migration_mismatch() -> None:
    w = World()
    _, tgt, old = _promotion(w, C.MIGRATION_FAILED)
    await _retry(w).execute(RetryMigrationCommand(TENANT, tgt.id))
    use = ReportMigrationResult(w.tx, w.repos, w.events, FakePoints(0), clock=lambda: NOW)
    with pytest.raises(MigrationMismatch):
        await use.execute(
            MigrationResultCommand(TENANT, tgt.id, old, MigrationOutcome.COMPLETE, points_copied=0)
        )


@pytest.mark.parametrize("status", [C.PROVISIONING, C.ACTIVE, C.SUPERSEDED, C.FROZEN])
async def test_4a_only_a_migration_failed_target_is_retried(status: C) -> None:
    w = World()
    _, tgt, _ = _promotion(w, status)
    with pytest.raises(MigrationMismatch):
        await _retry(w).execute(RetryMigrationCommand(TENANT, tgt.id))
    assert w.state.events() == []


async def test_4a_not_a_promotion_target_and_unknown_ids_are_refused() -> None:
    w = World()
    plain = w.add_collection(status=C.MIGRATION_FAILED)
    with pytest.raises(MigrationMismatch):
        await _retry(w).execute(RetryMigrationCommand(TENANT, plain.id))
    with pytest.raises(CollectionNotFound):
        await _retry(w).execute(RetryMigrationCommand(TENANT, uuid4()))


@pytest.mark.parametrize("src_status", [C.SUPERSEDED, C.PURGING, C.FROZEN])
async def test_4a_a_source_that_is_no_longer_active_makes_the_retry_moot(src_status: C) -> None:
    w = World()
    src, tgt, _ = _promotion(w, C.MIGRATION_FAILED)
    w.state.collections[src.id] = replace(src, status=src_status, status_before_freeze=None)
    if src_status is C.FROZEN:
        w.state.collections[src.id] = replace(src, status=src_status, status_before_freeze=C.ACTIVE)
    with pytest.raises(MigrationMismatch):
        await _retry(w).execute(RetryMigrationCommand(TENANT, tgt.id))
    assert w.state.collections[tgt.id].status is C.MIGRATION_FAILED and w.state.events() == []


async def test_4a_a_freshly_retried_target_is_not_stalled_again_at_once() -> None:
    w = World()
    _, tgt, _ = _promotion(w, C.MIGRATION_FAILED)
    later = NOW + timedelta(days=3)
    w.state.now = later  # the updated_at trigger stamps the retry
    await _retry(w).execute(RetryMigrationCommand(TENANT, tgt.id))
    sweep = s.StalledPromotions(
        w.tx,
        w.repos,
        w.events,
        timeout_seconds=3600,
        directory=_Directory(),
        scope=lambda t: _Noop(),
        clock=lambda: later + timedelta(minutes=1),
    )
    out = await sweep.run()
    assert out.affected == 0 and w.state.collections[tgt.id].status is C.PROVISIONING


class _Directory:
    async def tenants_with_work(self, sweep: str, before: object) -> list:  # type: ignore[type-arg]
        return [TENANT]


class _Noop:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *a: object) -> None:
        return None


async def test_4a_another_tenants_target_is_not_found() -> None:
    w = World()
    _, tgt, _ = _promotion(w, C.MIGRATION_FAILED)
    row = w.state.collections[tgt.id]
    w.state.collections[tgt.id] = replace(row, tenant_id=OTHER_TENANT)
    # the fake has no RLS; the use case still checks the row belongs to the caller
    with pytest.raises(CollectionNotFound):
        await _retry(w).execute(RetryMigrationCommand(TENANT, tgt.id))


def test_unused_imports_guard() -> None:
    assert OptimisticLockConflict
