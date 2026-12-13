"""Use cases invoked by the tenant and tender lifecycle consumers (§12.4, §13.5, §13.8, §21.1).

They are plain, idempotent use cases. Envelope validation (EVT-14), the ``processed_events``
ledger and the tenant GUC are the events slice's; the repositories filter on the tenant
explicitly as well, so a tenant's rows are the only ones touched.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from fastapicommon.logging import get_logger

from rag.application.corpus.events import (
    StatusReason,
    collection_promoted,
    collection_provisioned,
    collection_status_changed,
)
from rag.application.corpus.ports import (
    Clock,
    CorpusRepositories,
    ScopeInvalidator,
    TenantCacheEvictor,
    utc_now,
)
from rag.application.shared.embedding import ProfileCatalogue
from rag.application.shared.events import EventPublisher
from rag.application.shared.ports import TransactionRunner, TxHandle
from rag.domain.corpus.collection import COLLECTION_NAMESPACE, Collection
from rag.domain.corpus.errors import OptimisticLockConflict
from rag.domain.corpus.index_generation import IndexGeneration
from rag.domain.corpus.tenant_lifecycle import (
    TenantAction,
    TenantLifecycle,
    TenantState,
    action_for_status,
)
from rag.domain.shared.enums import CollectionStatus, CollectionType

log = get_logger(__name__)
DEPARTMENT_RELATIONS = frozenset({"working", "shared"})
"""The relations Tender sends (HLD v0.14 §13.5); any other is skipped, not an error."""

_FROZEN_OR_LIVE = {
    CollectionStatus.PROVISIONING,
    CollectionStatus.ACTIVE,
    CollectionStatus.MIGRATION_FAILED,
}


class _Base:
    def __init__(
        self,
        tx: TransactionRunner,
        repos: CorpusRepositories,
        events: EventPublisher,
        *,
        clock: Clock = utc_now,
        scope_cache: ScopeInvalidator | None = None,
    ) -> None:
        self._tx, self._r, self._events, self._clock = tx, repos, events, clock
        self._scope_cache = scope_cache

    async def _scope_changed(self, tenant_id: UUID) -> None:
        """After the commit: the tenant's cached scope resolutions are stale (§11.1).

        ``None`` is no cache configured. The call never raises (``ScopeInvalidator``).
        """
        if self._scope_cache is not None:
            await self._scope_cache.invalidate_scope(tenant_id)

    async def _move(
        self, tx: TxHandle, before: Collection, after: Collection, reason: StatusReason
    ) -> None:
        if await self._r.collections.update(tx, after, before.record_version) is None:
            raise OptimisticLockConflict("The collection changed; the consumer retries.")
        await self._events.publish(tx, collection_status_changed(before, after, reason))


class ApplyTenantState(_Base):
    """``tenant_state`` consumer: freeze, or restore ``status_before_freeze`` (COL-12, TL-2)."""

    async def is_stale(self, tenant_id: UUID, changed_at: datetime) -> bool:
        """Say whether this delivery is older than the newest freeze or restore applied (OQ-121).

        Strictly older: an equal time is not stale.

        A read, for the consumer to ask before it pauses any run. ``execute`` decides again under
        the tenant's lock, so a race between two deliveries is settled there, not here.
        """

        async def read(tx: TxHandle) -> bool:
            mark = await self._r.state_watermarks.get(tx, tenant_id)
            return mark is not None and changed_at < mark

        return await self._tx.run_in_tx(read, read_only=True)

    async def is_served(self, tenant_id: UUID) -> bool:
        """Say whether the tenant is neither frozen nor purged (no ``tenant_lifecycle`` row)."""

        async def read(tx: TxHandle) -> bool:
            return await self._r.lifecycle.get(tx, tenant_id) is None

        return await self._tx.run_in_tx(read, read_only=True)

    async def execute(
        self,
        tenant_id: UUID,
        status: str,
        cause: str | None = None,
        changed_at: datetime | None = None,
    ) -> TenantAction:
        """Apply IAM's ``status``; ``past_due``, ``cancelled`` and ``offboarded`` change nothing.

        ``changed_at`` is IAM's time of the change. IAM's queues are not ordered, and its
        ``changed_at`` is monotonic per tenant (Org & Membership LLD EVT-16), so a delivery
        strictly older than the newest freeze or restore applied is dropped, and an equal one is
        applied (OQ-121). Only a freeze or a restore moves the watermark: a status that changes
        nothing here must not make an older restore stale. ``None`` skips the guard.

        The action returned is the one that was applied: ``IGNORE`` for a purged tenant, whose row
        is terminal, and for a stale delivery, so a caller that follows a reactivation (the runs
        it paused) does not act for a tenant that is gone or for a change that did not happen.
        """
        action = action_for_status(status)
        if action is TenantAction.IGNORE:
            return action

        async def work(tx: TxHandle) -> bool:
            row = await self._r.lifecycle.get(tx, tenant_id, lock=True)
            if row is not None and row.purged:  # terminal: a late reactivation changes nothing
                return False
            if changed_at is not None and not await self._r.state_watermarks.claim(
                tx, tenant_id, changed_at
            ):
                return False  # older than what is applied: the newer delivery's outcome stands
            rows = await self._r.collections.list_by_tenant(tx, tenant_id)
            if action is TenantAction.FREEZE:
                for c in rows:
                    if c.status in _FROZEN_OR_LIVE:
                        await self._move(tx, c, c.freeze(), StatusReason.TENANT_SUSPENDED)
                frozen = (
                    row.refreeze(cause)
                    if row
                    else TenantLifecycle(tenant_id, TenantState.FROZEN, self._clock(), cause)
                )
                await self._r.lifecycle.upsert(tx, frozen)
            else:
                for c in rows:
                    if c.status is CollectionStatus.FROZEN:
                        await self._move(tx, c, c.restore(), StatusReason.TENANT_REACTIVATED)
                if row is not None:
                    await self._r.lifecycle.delete(tx, tenant_id)
            return True

        applied = await self._tx.run_in_tx(work)
        if applied:  # a freeze or a restore (a redelivery too: `work` is True on a repeat)
            await self._scope_changed(tenant_id)
        return action if applied else TenantAction.IGNORE


class OffboardTenant(_Base):
    """``tenant_offboarding`` phase one: collections to `purging`, lifecycle to `purged` (EVT-15).

    After the commit it also drops every Valkey entry of the tenant (§21.1): cached retrieval sets,
    refined queries and query embeddings are tenant content, and would otherwise outlive the tenant
    by their TTL, up to 24 hours.

    Reference collections are never the tenant's, so they are excluded (SCOPE-9). No row is
    deleted here: phase two is ``PurgeTenantCorpus`` after the soak.
    """

    def __init__(
        self,
        tx: TransactionRunner,
        repos: CorpusRepositories,
        events: EventPublisher,
        *,
        clock: Clock = utc_now,
        scope_cache: ScopeInvalidator | None = None,
        tenant_cache: TenantCacheEvictor | None = None,
    ) -> None:
        super().__init__(tx, repos, events, clock=clock, scope_cache=scope_cache)
        self._tenant_cache = tenant_cache

    async def execute(self, tenant_id: UUID, cause: str | None = None) -> None:
        """One transaction; a repeat changes nothing and keeps the first ``changed_at``."""

        async def work(tx: TxHandle) -> None:
            for c in await self._r.collections.list_by_tenant(tx, tenant_id):
                if c.status not in {CollectionStatus.PURGING, CollectionStatus.SUPERSEDED}:
                    await self._move(tx, c, c.begin_purge(), StatusReason.PURGE_STARTED)
            row = await self._r.lifecycle.get(tx, tenant_id, lock=True)
            if row is not None and row.purged:
                return
            now = self._clock()
            purged = (
                row.purge(now, cause)
                if row
                else TenantLifecycle(tenant_id, TenantState.PURGED, now, cause)
            )
            await self._r.lifecycle.upsert(tx, purged)

        await self._tx.run_in_tx(work)
        await self._scope_changed(tenant_id)
        if self._tenant_cache is not None:  # every entry, the scope version included
            await self._tenant_cache.evict_tenant(tenant_id)


class PurgeTenantCorpus:
    """``tenant_offboarding`` phase two: delete the rows once the soak has elapsed (§21.1, TL-4)."""

    def __init__(
        self,
        tx: TransactionRunner,
        repos: CorpusRepositories,
        *,
        soak_days: int,
        dr_mode: bool = False,
        clock: Clock = utc_now,
    ) -> None:
        self._tx, self._r = tx, repos
        self._soak_days, self._dr_mode, self._clock = soak_days, dr_mode, clock

    async def execute(self, tenant_id: UUID) -> bool:
        """Delete collections and dependants, leaving ``tenant_lifecycle``; ``False`` if not due.

        Disabled by ``DR_MODE`` like the other destructive jobs (EVT-15).
        """
        if self._dr_mode:
            return False

        async def work(tx: TxHandle) -> bool:
            row = await self._r.lifecycle.get(tx, tenant_id, lock=True)
            if row is None or not row.soak_elapsed(self._clock(), self._soak_days):
                return False
            await self._r.collections.delete_tenant_rows(tx, tenant_id)
            return True

        return await self._tx.run_in_tx(work)


class RestrictionOutcome(StrEnum):
    """What a ``TenderRestricted`` delivery did."""

    CREATED_RESTRICTED = "created_restricted"
    PROMOTION_STARTED = "promotion_started"
    ALREADY_RESTRICTED = "already_restricted"
    ANNOUNCED_ONLY = "announced_only"


class RestrictTender(_Base):
    """``tender_lifecycle`` consumer, ``TenderRestricted``: announce and promote (COL-7, COL-8)."""

    def __init__(
        self,
        tx: TransactionRunner,
        repos: CorpusRepositories,
        events: EventPublisher,
        *,
        profiles: ProfileCatalogue,
        namespace: UUID = COLLECTION_NAMESPACE,
        clock: Clock = utc_now,
        scope_cache: ScopeInvalidator | None = None,
    ) -> None:
        super().__init__(tx, repos, events, clock=clock, scope_cache=scope_cache)
        self._namespace, self._profiles = namespace, profiles

    async def execute(self, tenant_id: UUID, tender_id: UUID) -> RestrictionOutcome:
        """One transaction; a redelivery is a no-op through ``uq_coll_tender`` (LD-33).

        Every outcome may have changed authorization (the announcement switches it, COL-8), so the
        tenant's cached scopes are dropped whichever one it was.
        """
        outcome = await self._tx.run_in_tx(lambda tx: self._run(tx, tenant_id, tender_id))
        await self._scope_changed(tenant_id)
        return outcome

    async def _run(self, tx: TxHandle, tenant_id: UUID, tender_id: UUID) -> RestrictionOutcome:
        rows = await self._r.collections.find_by_tender(
            tx, tenant_id, tender_id, CollectionType.TENDER, lock=True
        )
        source = next((c for c in rows if not c.restricted), None)
        has_restricted = any(c.restricted for c in rows)
        now = self._clock()

        if source is None:
            if has_restricted:
                return RestrictionOutcome.ALREADY_RESTRICTED
            # Restriction arrived before any document: one restricted row, no promotion (LD-43).
            created = Collection.create(
                tenant_id=tenant_id, tender_id=tender_id, restricted=True, namespace=self._namespace
            )
            if await self._r.collections.insert(tx, created):
                await self._first_generation(tx, created, now, self._profiles.default_ref)
                await self._events.publish(tx, collection_provisioned(created))
            return RestrictionOutcome.CREATED_RESTRICTED

        announced = source.announce_restricted(now)  # authorization switches here (COL-8)
        if announced is not source:
            version = await self._r.collections.update(tx, announced, source.record_version)
            if version is None:
                raise OptimisticLockConflict("The collection changed; the consumer retries.")
        if has_restricted:
            return RestrictionOutcome.ALREADY_RESTRICTED
        if source.status not in {CollectionStatus.ACTIVE, CollectionStatus.PROVISIONING}:
            return RestrictionOutcome.ANNOUNCED_ONLY

        target = Collection.create(
            tenant_id=tenant_id,
            tender_id=tender_id,
            restricted=True,
            namespace=self._namespace,
            promoted_from=source.id,
            migration_id=uuid4(),
        )
        if not await self._r.collections.insert(tx, target):
            return RestrictionOutcome.ALREADY_RESTRICTED
        # The target will hold the source's copied vectors, so it takes the source's profile, not
        # today's default; C-I8 activates it without C-I4's checks (OQ-128).
        held = await self._r.generations.get_active(tx, source.id) or await self._r.generations.get(
            tx, source.id, 1
        )
        profile = held.embedding_profile if held else self._profiles.default_ref
        await self._first_generation(tx, target, now, profile)
        await self._events.publish(tx, collection_promoted(target))
        return RestrictionOutcome.PROMOTION_STARTED

    async def _first_generation(
        self, tx: TxHandle, c: Collection, now: datetime, profile: str
    ) -> None:
        await self._r.generations.insert(
            tx,
            IndexGeneration.first(
                collection_id=c.id,
                tenant_id=c.tenant_id,
                active=False,
                now=now,
                embedding_profile=profile,
            ),
        )


class BeginTenderPurge(_Base):
    """``tender_lifecycle`` consumer, ``TenderPurged``: to `purging`, never deleted (COL-13)."""

    async def execute(self, tenant_id: UUID, tender_id: UUID) -> int:
        """Rows moved; a repeat moves none."""

        async def work(tx: TxHandle) -> int:
            moved = 0
            rows = await self._r.collections.find_by_tender(
                tx, tenant_id, tender_id, CollectionType.TENDER, lock=True
            )
            for c in rows:
                if c.status is not CollectionStatus.PURGING:
                    await self._move(tx, c, c.begin_purge(), StatusReason.PURGE_STARTED)
                    moved += 1
            await self._r.tender_departments.delete_for_tender(tx, tenant_id, tender_id)
            return moved

        moved = await self._tx.run_in_tx(work)
        # Always: a redelivery after a crash between the commit and the eviction moves nothing and
        # must still evict. The drop is idempotent and a purge is rare.
        await self._scope_changed(tenant_id)
        return moved


class ApplyTenderDepartments(_Base):
    """``tender_lifecycle`` consumer, ``TenderDepartmentsChanged``: highest version wins (COL-6).

    ``working`` departments act on the Tender and ``shared`` ones may only search it (Tender HLD
    v0.14 §6.3), so the two are stored apart; a department in both counts as working. Any other
    relation is skipped and logged. The list is stored whatever the Tender's state: a
    restricted Tender's scope never reads it, because grants alone decide that (CG-4). A Tender
    whose collections are all ``purging`` was purged: its list is not stored again.
    """

    async def execute(
        self,
        tenant_id: UUID,
        tender_id: UUID,
        version: int,
        departments: Iterable[tuple[UUID, str]],
    ) -> bool:
        """``True`` where the list was stored; ``False`` for a repeat or an older version."""
        kept: dict[str, dict[UUID, None]] = {"working": {}, "shared": {}}
        for department_id, relation in departments:
            if relation in DEPARTMENT_RELATIONS:
                kept[relation][department_id] = None
            else:
                log.warning("tender_department_relation_skipped", relation=relation[:32])
        ids = tuple(kept["working"])
        shared = tuple(d for d in kept["shared"] if d not in kept["working"])

        async def work(tx: TxHandle) -> bool:
            rows = await self._r.collections.find_by_tender(
                tx, tenant_id, tender_id, CollectionType.TENDER, lock=False
            )
            if rows and all(c.status is CollectionStatus.PURGING for c in rows):
                return False  # a purged Tender: a late or redelivered event must not bring it back
            lifecycle = await self._r.lifecycle.get(tx, tenant_id)
            if lifecycle is not None and lifecycle.purged:
                return False  # a purged tenant, whose Tender may have no collection left to show it
            stored = await self._r.tender_departments.apply(
                tx, tenant_id, tender_id, version, ids, shared
            )
            if not stored:  # a repeat is normal; an older version is not worth hiding
                log.info(
                    "tender_departments_not_applied",
                    tender_id=str(tender_id),
                    version=version,
                )
            return stored

        stored = await self._tx.run_in_tx(work)
        # Always, for the same reason as a Tender purge: a redelivery stores nothing, and cannot be
        # told from an older version, so both evict (the standing of departments, CG-1).
        await self._scope_changed(tenant_id)
        return stored


class CloseTender(_Base):
    """``tender_lifecycle`` consumer, a terminal outcome: set ``tender_closed_at`` once (COL-14)."""

    async def execute(self, tenant_id: UUID, tender_id: UUID) -> int:
        """Rows closed, whatever their status; a later outcome closes none."""
        return await self._tx.run_in_tx(
            lambda tx: self._r.collections.close_tender(tx, tenant_id, tender_id, self._clock())
        )
