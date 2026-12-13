"""Every write to a tenant's collections drops its cached scopes, after the commit (§11.1).

A scope resolution is cached for 60 s and binds the collections, their status, the active
generation, the purge epoch and the departments' standing. A write that changes any of them must
not leave a stale entry to be served, and the drop must happen once the write is durable: before
the commit a concurrent resolution could re-cache the old state, and on a failed write there is
nothing to drop. Each use case is checked for what it drops, for whom, when, and for the cases in
which it must drop nothing.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from tests.support_corpus import (
    NOW,
    OTHER_TENANT,
    PROFILES,
    TENANT,
    TENDER,
    FakePoints,
    RecordingScope,
    World,
)

from rag.application.corpus.commands import (
    ActivateGenerationCommand,
    MigrationOutcome,
    MigrationResultCommand,
    ResolveCollectionCommand,
)
from rag.application.corpus.generations import (
    ActivateIndexGeneration,
    BumpPurgeEpoch,
    ReportMigrationResult,
)
from rag.application.corpus.lifecycle import (
    ApplyTenantState,
    ApplyTenderDepartments,
    BeginTenderPurge,
    OffboardTenant,
    RestrictTender,
)
from rag.application.corpus.resolve import ResolveOrCreateCollection
from rag.domain.corpus.collection import PLATFORM, REFERENCE, TENANT_WIDE
from rag.domain.corpus.errors import (
    CollectionFrozen,
    CollectionNotFound,
    GenerationNotVerified,
    MigrationIncomplete,
    OptimisticLockConflict,
)
from rag.domain.shared.enums import CollectionStatus as C
from rag.domain.shared.enums import IndexGenerationStatus as G

D1, D2 = uuid4(), uuid4()


def rig() -> tuple[World, RecordingScope]:
    w = World()
    return w, RecordingScope(w.tx)


# --- C-I1 -----------------------------------------------------------------------------------


def _resolve(w: World, s: RecordingScope) -> ResolveOrCreateCollection:
    return ResolveOrCreateCollection(
        w.tx, w.repos, w.events, profiles=PROFILES, clock=lambda: NOW, scope_cache=s
    )


async def test_a_new_tenant_collection_is_active_at_once_so_it_drops_the_tenants_scopes() -> None:
    w, s = rig()
    out = await _resolve(w, s).execute(ResolveCollectionCommand(TENANT, TENANT_WIDE, None))
    assert out.created
    assert s.tenants == [TENANT] and s.after_commit


async def test_a_new_tender_collection_is_provisioning_and_in_no_scope_so_it_drops_nothing() -> (
    None
):
    w, s = rig()
    out = await _resolve(w, s).execute(ResolveCollectionCommand(TENANT, TENDER, None))
    assert out.created and s.calls == []


async def test_an_existing_collection_and_a_refused_call_drop_nothing() -> None:
    w, s = rig()
    await _resolve(w, s).execute(ResolveCollectionCommand(TENANT, TENANT_WIDE, None))
    s.calls.clear()
    again = await _resolve(w, s).execute(ResolveCollectionCommand(TENANT, TENANT_WIDE, None))
    assert not again.created and s.calls == []
    await ApplyTenantState(w.tx, w.repos, w.events).execute(TENANT, "suspended")
    with pytest.raises(CollectionFrozen):  # TL-3
        await _resolve(w, s).execute(ResolveCollectionCommand(TENANT, uuid4(), None))
    assert s.calls == []


async def test_a_reference_collection_is_never_created_by_c_i1_so_nothing_is_dropped() -> None:
    from rag.domain.corpus.errors import CollectionNotProvisioned

    w, s = rig()
    with pytest.raises(CollectionNotProvisioned):
        await _resolve(w, s).execute(ResolveCollectionCommand(TENANT, REFERENCE, None))
    assert s.calls == []


# --- C-I4, C-I6, C-I8 -----------------------------------------------------------------------


def _activate(w: World, s: RecordingScope) -> ActivateIndexGeneration:
    return ActivateIndexGeneration(
        w.tx, w.repos, w.events, profiles=PROFILES, clock=lambda: NOW, scope_cache=s
    )


async def test_activation_drops_the_collections_tenant_scopes_after_the_commit() -> None:
    """A token binds the active generation, so a cutover must not be served from the cache."""
    w, s = rig()
    c = w.add_collection(status=C.ACTIVE)
    w.add_generation(c, 2, G.VERIFIED)
    await _activate(w, s).execute(ActivateGenerationCommand(TENANT, c.id, 2, c.record_version))
    assert s.tenants == [TENANT] and s.after_commit


async def test_activating_a_reference_generation_drops_the_platforms_version_for_everyone() -> None:
    """The reference collection is every tenant's: its owner is the PLATFORM sentinel."""
    w, s = rig()
    ref = w.add_collection(tenant_id=PLATFORM, tender_id=REFERENCE, status=C.ACTIVE)
    w.add_generation(ref, 2, G.VERIFIED)
    await _activate(w, s).execute(ActivateGenerationCommand(TENANT, ref.id, 2, ref.record_version))
    assert s.tenants == [PLATFORM]


@pytest.mark.parametrize("failure", ["not_verified", "stale_version", "missing"])
async def test_a_failed_activation_drops_nothing(failure: str) -> None:
    w, s = rig()
    c = w.add_collection(status=C.ACTIVE)
    w.add_generation(c, 2, G.BUILDING if failure == "not_verified" else G.VERIFIED)
    expected = {
        "not_verified": GenerationNotVerified,
        "stale_version": OptimisticLockConflict,
        "missing": CollectionNotFound,
    }[failure]
    version = 99 if failure == "stale_version" else c.record_version
    target = uuid4() if failure == "missing" else c.id
    with pytest.raises(expected):
        await _activate(w, s).execute(ActivateGenerationCommand(TENANT, target, 2, version))
    assert s.calls == []


async def test_a_purge_epoch_bump_drops_the_collections_tenant_scopes() -> None:
    """A token binds the epoch and a retrieval set is cached under it (§11.3)."""
    w, s = rig()
    c = w.add_collection()
    await BumpPurgeEpoch(w.tx, w.repos, scope_cache=s).execute(c.id)
    assert s.tenants == [TENANT] and s.after_commit
    with pytest.raises(CollectionNotFound):
        await BumpPurgeEpoch(w.tx, w.repos, scope_cache=s).execute(uuid4())
    assert s.tenants == [TENANT]  # the unknown collection dropped nothing


async def test_a_reference_purge_epoch_bump_reaches_every_tenant_through_the_platform() -> None:
    w, s = rig()
    ref = w.add_collection(tenant_id=PLATFORM, tender_id=REFERENCE, status=C.ACTIVE)
    await BumpPurgeEpoch(w.tx, w.repos, scope_cache=s).execute(ref.id)
    assert s.tenants == [PLATFORM]


def _promotion(w: World):  # type: ignore[no-untyped-def]
    src = w.add_collection(status=C.ACTIVE)
    mid = uuid4()
    tgt = w.add_collection(
        restricted=True, status=C.PROVISIONING, promoted_from=src.id, migration_id=mid
    )
    return src, tgt, mid


def _report(w: World, s: RecordingScope, points: int = 100) -> ReportMigrationResult:
    return ReportMigrationResult(
        w.tx, w.repos, w.events, FakePoints(points), clock=lambda: NOW, scope_cache=s
    )


async def test_a_cutover_drops_the_tenants_scopes_after_the_commit() -> None:
    w, s = rig()
    _, tgt, mid = _promotion(w)
    await _report(w, s).execute(
        MigrationResultCommand(TENANT, tgt.id, mid, MigrationOutcome.COMPLETE, points_copied=100)
    )
    assert s.tenants == [TENANT] and s.after_commit


async def test_an_incomplete_or_mismatched_migration_result_drops_nothing() -> None:
    w, s = rig()
    _, tgt, mid = _promotion(w)
    with pytest.raises(MigrationIncomplete):
        await _report(w, s, points=100).execute(
            MigrationResultCommand(TENANT, tgt.id, mid, MigrationOutcome.COMPLETE, points_copied=1)
        )
    assert s.calls == []


# --- tenant and tender lifecycle ------------------------------------------------------------


def _state(w: World, s: RecordingScope) -> ApplyTenantState:
    return ApplyTenantState(w.tx, w.repos, w.events, clock=lambda: NOW, scope_cache=s)


async def test_a_freeze_and_a_reactivation_each_drop_the_tenants_scopes() -> None:
    w, s = rig()
    w.add_collection(status=C.ACTIVE)
    await _state(w, s).execute(TENANT, "suspended")
    await _state(w, s).execute(TENANT, "active")
    assert s.tenants == [TENANT, TENANT] and s.after_commit


async def test_a_status_that_changes_nothing_and_a_purged_tenants_reactivation_drop_nothing() -> (
    None
):
    w, s = rig()
    w.add_collection(status=C.ACTIVE)
    await _state(w, s).execute(TENANT, "past_due")  # IGNORE: serving continues
    assert s.calls == []
    await OffboardTenant(w.tx, w.repos, w.events, clock=lambda: NOW, scope_cache=s).execute(TENANT)
    s.calls.clear()
    await _state(w, s).execute(TENANT, "active")  # terminal: the row is purged
    assert s.calls == []


async def test_offboarding_drops_the_tenants_scopes_after_the_commit() -> None:
    w, s = rig()
    w.add_collection(status=C.ACTIVE)
    await OffboardTenant(w.tx, w.repos, w.events, clock=lambda: NOW, scope_cache=s).execute(TENANT)
    assert s.tenants == [TENANT] and s.after_commit


async def test_a_restriction_drops_the_scopes_whichever_way_it_lands() -> None:
    """The announcement switches authorization (COL-8); a redelivery drops them again."""
    w, s = rig()
    w.add_collection(status=C.ACTIVE)
    use = RestrictTender(
        w.tx, w.repos, w.events, profiles=PROFILES, clock=lambda: NOW, scope_cache=s
    )
    await use.execute(TENANT, TENDER)
    await use.execute(TENANT, TENDER)
    assert s.tenants == [TENANT, TENANT] and s.after_commit


async def test_a_tender_purge_drops_the_scopes_and_so_does_a_redelivery() -> None:
    """A crash between the commit and the eviction leaves a redelivery that moves nothing."""
    w, s = rig()
    w.add_collection(status=C.ACTIVE)
    use = BeginTenderPurge(w.tx, w.repos, w.events, scope_cache=s)
    assert await use.execute(TENANT, TENDER) == 1
    assert await use.execute(TENANT, TENDER) == 0
    assert s.tenants == [TENANT, TENANT] and s.after_commit


async def test_a_department_list_drops_the_scopes_stored_or_not() -> None:
    """A redelivery stores nothing and cannot be told from an older version: both evict."""
    w, s = rig()
    w.add_collection(status=C.ACTIVE)
    use = ApplyTenderDepartments(w.tx, w.repos, w.events, scope_cache=s)
    assert await use.execute(TENANT, TENDER, 2, [(D1, "working"), (D2, "shared")])
    assert not await use.execute(TENANT, TENDER, 1, [(D1, "working")])  # older: not stored
    assert not await use.execute(TENANT, TENDER, 2, [(D1, "working")])  # a redelivery
    assert s.tenants == [TENANT] * 3 and s.after_commit


async def test_a_purged_tender_and_a_purged_tenant_store_no_list() -> None:
    w, s = rig()
    w.add_collection(status=C.ACTIVE)
    await BeginTenderPurge(w.tx, w.repos, w.events).execute(TENANT, TENDER)
    use = ApplyTenderDepartments(w.tx, w.repos, w.events, scope_cache=s)
    assert not await use.execute(TENANT, TENDER, 5, [(D1, "working")])
    await OffboardTenant(w.tx, w.repos, w.events, clock=lambda: NOW).execute(TENANT)
    assert not await use.execute(TENANT, uuid4(), 1, [(D1, "working")])
    assert (await use.execute(OTHER_TENANT, uuid4(), 1, [(D1, "working")])) is True
    assert w.state.departments.keys() == {(OTHER_TENANT, next(iter(w.state.departments))[1])}


async def test_without_a_cache_every_use_case_still_works() -> None:
    """``scope_cache=None`` is no Valkey configured (the resolver then has nothing to serve)."""
    w = World()
    c = w.add_collection(status=C.ACTIVE)
    await BumpPurgeEpoch(w.tx, w.repos).execute(c.id)
    await ApplyTenantState(w.tx, w.repos, w.events).execute(TENANT, "suspended")
    await ApplyTenderDepartments(w.tx, w.repos, w.events).execute(TENANT, TENDER, 1, [])


class RecordingTenantCache:
    """A ``TenantCacheEvictor`` that notes whether the offboarding had committed when it ran."""

    def __init__(self, w: World) -> None:
        self.w, self.tenants, self.purged_first = w, [], []

    async def evict_tenant(self, tenant_id: UUID) -> int:
        self.tenants.append(tenant_id)
        self.purged_first.append(
            all(c.status is C.PURGING for c in self.w.state.collections.values())
        )
        return 3


async def test_offboarding_empties_the_tenants_cache_after_the_commit() -> None:
    """§21.1: Valkey entries are one of the five stores a tenant purge covers."""
    w, s = rig()
    w.add_collection(status=C.ACTIVE)
    cache = RecordingTenantCache(w)
    await OffboardTenant(
        w.tx, w.repos, w.events, clock=lambda: NOW, scope_cache=s, tenant_cache=cache
    ).execute(TENANT)
    assert cache.tenants == [TENANT] and cache.purged_first == [True]  # committed first


async def test_offboarding_without_a_cache_still_works() -> None:
    w, s = rig()
    w.add_collection(status=C.ACTIVE)
    await OffboardTenant(w.tx, w.repos, w.events, clock=lambda: NOW, scope_cache=s).execute(TENANT)
    assert s.tenants == [TENANT]


async def test_a_repeat_offboarding_empties_the_cache_again() -> None:
    """A redelivery is idempotent, and so is the eviction (keys written since are dropped too)."""
    w, s = rig()
    w.add_collection(status=C.ACTIVE)
    cache = RecordingTenantCache(w)
    use = OffboardTenant(w.tx, w.repos, w.events, clock=lambda: NOW, tenant_cache=cache)
    await use.execute(TENANT)
    await use.execute(TENANT)
    assert cache.tenants == [TENANT, TENANT]
