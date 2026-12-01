"""The scheduled sweeps of §21.2, the quiet-async-runs alert and the tenant purge.

All are idempotent, tenant-scoped (none publishes under a system tenant, LD-19) and off the
request path. A per-tenant sweep asks a ``TenantDirectory`` which tenants have work, binds each
tenant with the injected ``scope`` and runs its statements inside that tenant's RLS, so a failure
in one tenant is logged and counted and never stops the others. Four are destructive under
restore skew and refuse to run under ``DR_MODE`` (§18.9, EVT-15); the use cases enforce it
themselves, whatever the runner does.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid5

from fastapicommon.logging import get_logger

from rag.application.corpus.events import StatusReason, collection_status_changed
from rag.application.corpus.lifecycle import PurgeTenantCorpus
from rag.application.corpus.ports import Clock, CorpusRepositories, utc_now
from rag.application.events.contracts import GenerationFailed, build_event, tender_subject
from rag.application.events.ports import WorkflowStarter
from rag.application.generation.commands import AppendAuditEntry, PurgeArtefacts
from rag.application.shared.events import EventPublisher
from rag.application.shared.ports import TransactionRunner, TxHandle
from rag.domain.generation import audit
from rag.domain.generation.audit import AuditEntryDraft, first_break
from rag.domain.generation.ops import FailedArtefact, StuckArtefact, SweepRepository, WaitingRun
from rag.domain.generation.repositories import AuditChainRepository
from rag.domain.shared.enums import AuditActorType, RunFailureReason, RunStage
from rag.domain.shared.errors import DomainError, ErrorCode

log = get_logger(__name__)

# Sweep names, as accepted by ``python -m rag.infrastructure.sweeps <name>``.
ORPHAN_ARTEFACTS = "orphan-artefacts"
STALLED_GENERATIONS = "stalled-generations"
IDEMPOTENCY_KEYS = "idempotency-keys"
RETRIEVAL_SETS = "retrieval-sets"
GRAPH_CHECKPOINTS = "graph-checkpoints"
OUTBOX = "outbox"
PROCESSED_EVENTS = "processed-events"
AUDIT_CHAIN = "audit-chain"
TENANT_PURGE = "tenant-purge"
STALLED_PROMOTIONS = "stalled-promotions"
QUIET_ASYNC_RUNS = "quiet-async-runs"
ZOMBIE_RUNS = "zombie-runs"
ORPHAN_OBJECTS = "orphan-objects"


class TenantScopeFactory(Protocol):
    """``bind_tenant_scope`` of the infrastructure: a context manager binding the RLS tenant."""

    def __call__(self, tenant_id: UUID, /) -> AbstractContextManager[None]:
        """Bind ``tenant_id`` for the block."""
        ...


class TenantDirectory(Protocol):
    """Which tenants have candidate rows for a sweep.

    Under FORCE RLS with no ``BYPASSRLS`` role, a tenant list needs a deliberate, read-only
    path: migration 0003's ``rag_sweeper`` role (tenant ids only). The sweep re-checks every row
    under the tenant's own scope, so an over-inclusive answer costs a query and nothing else.
    """

    async def tenants_with_work(self, sweep: str, before: datetime) -> list[UUID]:
        """Tenants with candidates older than ``before`` for ``sweep``."""
        ...


@dataclass(frozen=True, slots=True)
class RenderedObject:
    """A section-version object in the bucket, already recognised as one (never a diagnostic)."""

    key: str
    section_id: UUID
    version_no: int
    last_modified: datetime


@dataclass(frozen=True, slots=True)
class RenderedPage:
    """One page of a tenant's rendered objects; ``next_token`` is ``None`` on the last."""

    objects: list[RenderedObject]
    next_token: str | None


class RenderedObjectStore(Protocol):
    """The bucket as the orphan-object sweep sees it: it reads and deletes rendered objects only.

    It lists only keys of the section-version form (``section_version_key``): a diagnostic, or any
    other object under the tenant's prefix, is never returned, so the sweep cannot delete it.
    """

    async def tenants(self) -> list[UUID]:
        """Tenants that have anything in the bucket (their top-level prefixes)."""
        ...

    async def rendered_page(self, tenant_id: UUID, token: str | None, limit: int) -> RenderedPage:
        """Up to ``limit`` of the tenant's rendered objects, after ``token``."""
        ...

    async def delete_rendered(self, tenant_id: UUID, keys: list[str]) -> int:
        """Delete these keys, each of which must be a rendered object of ``tenant_id``."""
        ...


class S3TenantDirectory:
    """``TenantDirectory`` for the sweep whose work is in the bucket, not in a table.

    An orphan has no row, so no query can name the tenants that have one: the bucket does.
    """

    def __init__(self, store: RenderedObjectStore) -> None:
        self._store = store

    async def tenants_with_work(self, sweep: str, before: datetime) -> list[UUID]:
        """Every tenant with an object in the bucket (the sweep re-checks each under its scope)."""
        return await self._store.tenants()


@dataclass(frozen=True, slots=True)
class SweepOutcome:
    """What one run did. ``alerts`` and ``failed_tenants`` make the CronJob exit non-zero."""

    name: str
    tenants: int = 0
    affected: int = 0
    failed_tenants: int = 0
    skipped: str | None = None
    alerts: tuple[str, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        """No alert and no tenant failed."""
        return not self.alerts and not self.failed_tenants


class _PerTenantSweep:
    name: str
    destructive: bool = False

    def __init__(
        self,
        *,
        directory: TenantDirectory,
        scope: TenantScopeFactory,
        clock: Clock = utc_now,
        dr_mode: bool = False,
    ) -> None:
        self._directory, self._scope, self._clock, self._dr_mode = directory, scope, clock, dr_mode

    def _cutoff(self) -> datetime:
        raise NotImplementedError

    def _unavailable(self) -> str | None:
        return None

    async def _tenant(self, tenant_id: UUID) -> int:
        raise NotImplementedError

    async def run(self) -> SweepOutcome:
        """Run once over every tenant with work."""
        if self.destructive and self._dr_mode:
            return SweepOutcome(self.name, skipped="DR_MODE disables this sweep (§18.9)")
        if (reason := self._unavailable()) is not None:
            return SweepOutcome(self.name, skipped=reason)
        tenants = await self._directory.tenants_with_work(self.name, self._cutoff())
        affected = failed = 0
        for tenant_id in tenants:
            try:
                with self._scope(tenant_id):
                    affected += await self._tenant(tenant_id)
            except Exception:  # noqa: BLE001 - one tenant must not stop the sweep
                failed += 1
                log.exception("sweep_failed_for_tenant", sweep=self.name, tenant_id=str(tenant_id))
        return SweepOutcome(self.name, len(tenants), affected, failed)


class _AlertingSweep(_PerTenantSweep):
    """A sweep that raises an alert for what it finds and changes nothing (exit code 2)."""

    def __init__(self, **kw: object) -> None:
        super().__init__(**kw)  # type: ignore[arg-type]
        self._found: list[str] = []

    async def run(self) -> SweepOutcome:
        """Run once; every finding is an alert."""
        self._found.clear()
        out = await super().run()
        return SweepOutcome(
            out.name, out.tenants, out.affected, out.failed_tenants, out.skipped, tuple(self._found)
        )


async def _fail_and_announce(
    tx: TxHandle,
    repo: SweepRepository,
    events: EventPublisher,
    audit_append: AppendAuditEntry,
    service_account_id: UUID,
    stuck: StuckArtefact,
    now: datetime,
) -> bool:
    """Close the artefact and its run as ``failed`` / ``internal``, publish and audit it."""
    failed: FailedArtefact | None = await repo.fail_artefact(tx, stuck.artefact_id, now)
    if failed is None:
        return False
    await _announce(tx, events, audit_append, service_account_id, failed, now)
    return True


async def _announce(
    tx: TxHandle,
    events: EventPublisher,
    audit_append: AppendAuditEntry,
    service_account_id: UUID,
    failed: FailedArtefact,
    now: datetime,
) -> None:
    """Publish ``GenerationFailed`` and its audit entry for a run a sweep closed."""
    payload = GenerationFailed(
        artefact_id=str(failed.artefact_id),
        generation_id=None if failed.run_id is None else str(failed.run_id),
        tender_id=None if failed.tender_id is None else str(failed.tender_id),
        principal_id=str(failed.principal_id),
        reason=RunFailureReason.INTERNAL,
        failed_at_stage=(
            None if failed.failed_at_stage is None else RunStage(failed.failed_at_stage)
        ),
        sections_complete=failed.sections_complete,
        sections_total=failed.sections_total,
        sections_durable=failed.sections_complete > 0,
    )
    tenant_id = failed.tenant_id
    await events.publish(tx, build_event(tenant_id, tender_subject(failed.tender_id), payload))
    await audit_append(
        tx,
        AuditEntryDraft(
            tenant_id=tenant_id,
            occurred_at=now,
            entry_type=audit.GENERATION_FAILED[0],
            action=audit.GENERATION_FAILED[1],
            actor_type=AuditActorType.SERVICE_ACCOUNT,
            actor_id=service_account_id,
            artefact_id=failed.artefact_id,
            target_type="artefact",
            target_id=str(failed.artefact_id),
            source_event_type=audit.GENERATION_FAILED[0],
            source_event_id=f"swept:{failed.artefact_id}:{failed.run_id}",
            metadata={
                "generation_run_id": None if failed.run_id is None else str(failed.run_id),
                "reason": RunFailureReason.INTERNAL.value,
                "failed_at_stage": failed.failed_at_stage,
            },
        ),
    )


class OrphanPendingArtefacts(_PerTenantSweep):
    """``pending`` artefacts past ``ORPHAN_PENDING_SECONDS``: re-attempt the start once (ASYNC-2).

    A ``pending`` row is a workflow that failed to start after its shell committed. The start is
    made under the run's ``workflow_id`` from ``run_input``, which Temporal absorbs if the workflow
    in fact started (RUN-8); a second failure moves artefact and run to ``failed`` / ``internal``
    and publishes ``GenerationFailed``. Rows are never deleted. With no workflow client wired the
    sweep does nothing: failing rows it could not retry would be a false verdict.

    A regeneration (A-5) leaves the same stranded row on an artefact that stays ``complete``, so it
    is found by its run (``pending_regenerations``), started the same way, and on a second failure
    only the run fails: the artefact keeps the version it has (AS-7, workers WOQ-17).
    """

    name = ORPHAN_ARTEFACTS
    destructive = True

    def __init__(
        self,
        tx: TransactionRunner,
        repo: SweepRepository,
        starter: WorkflowStarter,
        events: EventPublisher,
        audit_append: AppendAuditEntry,
        service_account_id: UUID,
        *,
        orphan_seconds: int,
        **kw: object,
    ) -> None:
        super().__init__(**kw)  # type: ignore[arg-type]
        self._tx, self._repo, self._starter, self._events = tx, repo, starter, events
        self._audit, self._sa, self._seconds = audit_append, service_account_id, orphan_seconds

    def _cutoff(self) -> datetime:
        return self._clock() - timedelta(seconds=self._seconds)

    async def _tenant(self, tenant_id: UUID) -> int:
        stuck = await self._tx.run_in_tx(
            lambda tx: self._repo.pending_artefacts(tx, self._cutoff()), read_only=True
        )
        regenerations = await self._tx.run_in_tx(
            lambda tx: self._repo.pending_regenerations(tx, self._cutoff()), read_only=True
        )
        failed = 0
        for item in stuck:
            if await self._started(item):
                continue
            failed += await self._fail(item)
        for item in regenerations:
            if await self._started(item):
                continue
            failed += await self._fail_run_only(item)
        return failed

    async def _started(self, item: StuckArtefact) -> bool:
        if not self._starter.available:
            # no engine wired: an async row is left alone, a synchronous shell (no workflow to
            # start, ever) is failed and announced
            return not (item.workflow_id is None or (item.run_input or {}).get("synchronous"))
        try:
            await self._starter.start(item.workflow_id, item.run_input)
            return True
        except Exception:  # noqa: BLE001 - the second failure is the verdict
            log.warning("artefact_restart_failed", artefact_id=str(item.artefact_id), exc_info=True)
            return False

    async def _fail_run_only(self, item: StuckArtefact) -> int:
        """A regeneration that twice failed to start: its run fails, its artefact is untouched."""
        assert item.run_id is not None
        now = self._clock()

        async def work(tx: TxHandle) -> bool:
            failed = await self._repo.fail_regeneration_run(tx, item.run_id, now)  # type: ignore[arg-type]
            if failed is None:
                return False
            await _announce(tx, self._events, self._audit, self._sa, failed, now)
            return True

        return int(await self._tx.run_in_tx(work))

    async def _fail(self, item: StuckArtefact) -> int:
        now = self._clock()

        async def work(tx: TxHandle) -> bool:
            return await _fail_and_announce(
                tx, self._repo, self._events, self._audit, self._sa, item, now
            )

        return int(await self._tx.run_in_tx(work))


class StalledGeneratingArtefacts(_PerTenantSweep):
    """``generating`` artefacts past ``STALLED_GENERATING_SECONDS`` with no live run -> ``failed``.

    The gap a crash between §7.5's two writes leaves: a synchronous run has no workflow to recover
    it. A cancelled artefact is ``cancelled``, so this cannot reach one (ART-6). An artefact with a
    live **async** run is never touched: its workflow may wait days at a gate or a quota pause and
    writes the run only at stage edges, so quiet is normal. ``QuietAsyncRuns`` watches those.
    """

    name = STALLED_GENERATIONS
    destructive = True

    def __init__(
        self,
        tx: TransactionRunner,
        repo: SweepRepository,
        events: EventPublisher,
        audit_append: AppendAuditEntry,
        service_account_id: UUID,
        *,
        stalled_seconds: int,
        **kw: object,
    ) -> None:
        super().__init__(**kw)  # type: ignore[arg-type]
        self._tx, self._repo, self._events = tx, repo, events
        self._audit, self._sa, self._seconds = audit_append, service_account_id, stalled_seconds

    def _cutoff(self) -> datetime:
        return self._clock() - timedelta(seconds=self._seconds)

    async def _tenant(self, tenant_id: UUID) -> int:
        async def work(tx: TxHandle) -> int:
            now, failed = self._clock(), 0
            for item in await self._repo.stalled_artefacts(tx, self._cutoff()):
                failed += await _fail_and_announce(
                    tx, self._repo, self._events, self._audit, self._sa, item, now
                )
            return failed

        return await self._tx.run_in_tx(work)


class QuietAsyncRuns(_AlertingSweep):
    """Alert on async ``generating`` runs silent past ``QUIET_ASYNC_RUN_SECONDS`` (LLD P0-1).

    Silent means no write to the run row and to any of its sections. It reads the database only
    (ASYNC-5), so it cannot tell a lost workflow from a slow one; ``ZombieRuns`` is the one sweep
    that asks the engine, and it watches the runs that wait. It alerts and never acts: an operator
    decides, and W-8 restarts a ``generating`` run (a live workflow answers ``409``). Not
    destructive, so it also runs under ``DR_MODE``.
    """

    name = QUIET_ASYNC_RUNS

    def __init__(
        self, tx: TransactionRunner, repo: SweepRepository, *, quiet_seconds: int, **kw: object
    ) -> None:
        super().__init__(**kw)
        self._tx, self._repo, self._seconds = tx, repo, quiet_seconds

    def _cutoff(self) -> datetime:
        return self._clock() - timedelta(seconds=self._seconds)

    async def _tenant(self, tenant_id: UUID) -> int:
        runs = await self._tx.run_in_tx(
            lambda tx: self._repo.quiet_async_runs(tx, self._cutoff()), read_only=True
        )
        for run in runs:
            log.warning(
                "ALERT quiet_async_run",
                tenant_id=str(tenant_id),
                run_id=str(run.run_id),
                artefact_id=str(run.artefact_id),
                stage=run.current_stage,
                quiet_since=run.quiet_since.isoformat(),
            )
            self._found.append(
                f"run {run.run_id} of tenant {tenant_id} quiet since {run.quiet_since}"
            )
        return len(runs)


class WorkflowLiveness(Protocol):
    """The zombie sweep's one question to the engine (``WorkflowClient`` satisfies it)."""

    @property
    def available(self) -> bool:
        """``False`` while no engine is configured: the sweep then has no verdict to give."""
        ...

    async def is_running(self, workflow_id: str) -> bool:
        """Whether the workflow is running; raises where the engine cannot say."""
        ...


class ZombieRuns(_AlertingSweep):
    """Alert on a parked run (``suspended`` or ``awaiting_outline_approval``) with no workflow.

    A Temporal loss leaves such a run without the workflow that would resume it, and nothing else
    ever reaps it (§21.2). It alerts and never acts: restarting a lost run is an operator's
    decision, made with W-8 (§18.9). Not destructive, so it also runs under ``DR_MODE``.

    The run row cannot say whether its workflow is alive (a live one may wait thirty days at a gate
    with no write), so this is the one sweep that asks the engine, with a read-only liveness call
    that is never on a request path (a recorded deviation from LD-88 and ASYNC-5, LLD rev 2.165).
    The rules that keep an alert true:

    * Only a running workflow is live. A closed one, and an id the engine never held, are not.
    * An engine that cannot answer is never "not running": the call raises, the sweep fails (exit
      1) and nothing is alerted. After the first such failure the rest of the run does not try.
    * Before alerting, the run is read again. If its status or version moved while the engine was
      being asked, it resumed or ended, and it is not a zombie.
    * With no engine wired the sweep does nothing and says so; it gives no verdict either way.
    """

    name = ZOMBIE_RUNS
    PAGE = 100

    def __init__(
        self,
        tx: TransactionRunner,
        repo: SweepRepository,
        engine: WorkflowLiveness,
        *,
        waiting_seconds: int,
        **kw: object,
    ) -> None:
        super().__init__(**kw)
        self._tx, self._repo, self._engine, self._seconds = tx, repo, engine, waiting_seconds
        self._engine_failed = False

    def _cutoff(self) -> datetime:
        return self._clock() - timedelta(seconds=self._seconds)

    def _unavailable(self) -> str | None:
        return None if self._engine.available else "no workflow client is wired"

    async def run(self) -> SweepOutcome:
        """Run once; an engine failure in one tenant is the same failure in the rest."""
        self._engine_failed = False
        return await super().run()

    async def _tenant(self, tenant_id: UUID) -> int:
        if self._engine_failed:
            raise DomainError(
                ErrorCode.WORKFLOW_ENGINE_UNAVAILABLE, "The workflow engine could not be asked."
            )
        zombies, after = 0, None
        while True:
            page = await self._page(after)
            if not page:
                return zombies
            for run in page:
                zombies += int(await self._check(tenant_id, run))
            after = page[-1].run_id

    async def _page(self, after: UUID | None) -> list[WaitingRun]:
        before = self._cutoff()

        async def read(tx: TxHandle) -> list[WaitingRun]:
            return await self._repo.waiting_async_runs(tx, before, after, self.PAGE)

        return await self._tx.run_in_tx(read, read_only=True)

    async def _check(self, tenant_id: UUID, run: WaitingRun) -> bool:
        try:
            running = await self._engine.is_running(run.workflow_id)
        except DomainError:
            self._engine_failed = True  # no verdict; never an alert
            raise
        if running:
            return False
        now = await self._tx.run_in_tx(
            lambda tx: self._repo.waiting_async_run(tx, run.run_id), read_only=True
        )
        if now is None or (now.status, now.record_version) != (run.status, run.record_version):
            return False  # it moved while the engine was being asked
        log.warning(
            "ALERT zombie_run",
            tenant_id=str(tenant_id),
            run_id=str(run.run_id),
            artefact_id=str(run.artefact_id),
            status=run.status,
            failure_reason=run.failure_reason,
            waiting_since=run.waiting_since.isoformat(),
        )
        self._found.append(
            f"run {run.run_id} of tenant {tenant_id} {run.status} since {run.waiting_since} "
            "with no workflow: restart it with W-8 if it should go on"
        )
        return True


class OrphanRenderedObjects(_AlertingSweep):
    """Delete rendered section objects that no ``artefact_section_versions`` row references (§21.2).

    ``content_ref`` is ``NOT NULL``, so the object is written before the transaction that records
    it, and a failed transaction leaves the object behind; nothing else ever collects it. This is
    the one sweep that deletes customer content outside a purge, so it is the most guarded:

    * **Only rendered objects.** The store lists keys of the section-version form and nothing else,
      so a diagnostic or anything unrecognised under the prefix is never a candidate.
    * **An age floor.** An object younger than ``min_age_seconds`` may be between its put and its
      commit, so it is never considered.
    * **Referenced means a row holds that exact key**, read inside the tenant's own scope, and read
      again for each batch just before it is deleted.
    * **A tenant that looks wrong is not touched.** No artefact row at all (a purged tenant's
      leftovers, an unbound scope, a restore that lost the tenant), more than half of its aged
      objects unreferenced (restore skew, not failed puts), or none of them referenced while the
      tenant has section versions (whatever its size) is an alert and no deletion.
    * **Bounded.** At most ``MAX_DELETES`` per tenant per run; the next run continues.
    * Destructive, so ``DR_MODE`` disables it (§18.9): after a restore the database and the bucket
      are at different points in time, and an object the restored database has not heard of yet is
      not garbage.
    """

    name = ORPHAN_OBJECTS
    destructive = True
    PAGE = 1000
    MAX_DELETES = 5000
    SAMPLE = 20
    """Fewer aged objects than this say nothing about a ratio, so the ratio guard is not applied."""
    MAX_UNREFERENCED = 0.5

    def __init__(
        self,
        tx: TransactionRunner,
        repo: SweepRepository,
        store: RenderedObjectStore,
        *,
        min_age_seconds: int,
        **kw: object,
    ) -> None:
        super().__init__(**kw)
        self._tx, self._repo, self._store, self._seconds = tx, repo, store, min_age_seconds

    def _cutoff(self) -> datetime:
        return self._clock() - timedelta(seconds=self._seconds)

    async def _tenant(self, tenant_id: UUID) -> int:
        orphans, aged = await self._find(tenant_id)
        if not orphans:
            return 0
        if not await self._read(lambda tx: self._repo.has_artefacts(tx)):
            return self._refuse(tenant_id, len(orphans), aged, "the tenant has no artefact row")
        if aged >= self.SAMPLE and len(orphans) / aged > self.MAX_UNREFERENCED:
            return self._refuse(tenant_id, len(orphans), aged, "most of its objects look orphaned")
        if len(orphans) == aged and await self._read(
            lambda tx: self._repo.has_section_versions(tx)
        ):
            # No sample is too small for this: not one aged object is referenced, yet the tenant
            # has versions. A mis-bound scope, a lagging read or a key-form mismatch looks like it.
            return self._refuse(
                tenant_id, len(orphans), aged, "none of its aged objects is referenced"
            )
        deleted = 0
        for start in range(0, min(len(orphans), self.MAX_DELETES), self.PAGE):
            batch = orphans[start : min(start + self.PAGE, self.MAX_DELETES)]
            still = await self._unreferenced(batch)  # a row may have appeared since the listing
            if still:
                deleted += await self._store.delete_rendered(tenant_id, [o.key for o in still])
        if deleted:
            log.info("orphan_objects_deleted", tenant_id=str(tenant_id), objects=deleted)
        return deleted

    async def _read[T](self, fn: Callable[[TxHandle], Awaitable[T]]) -> T:
        return await self._tx.run_in_tx(fn, read_only=True)

    async def _unreferenced(self, objects: list[RenderedObject]) -> list[RenderedObject]:
        sections = list({o.section_id for o in objects})
        held = await self._read(lambda tx: self._repo.referenced_content_refs(tx, sections))
        return [o for o in objects if o.key not in held]

    async def _find(self, tenant_id: UUID) -> tuple[list[RenderedObject], int]:
        """``(orphans, aged objects examined)``, stopping once ``MAX_DELETES`` orphans are found."""
        cutoff, token = self._cutoff(), None
        orphans: list[RenderedObject] = []
        aged = 0
        while True:
            page = await self._store.rendered_page(tenant_id, token, self.PAGE)
            old = [o for o in page.objects if o.last_modified < cutoff]
            aged += len(old)
            orphans += await self._unreferenced(old)
            token = page.next_token
            if token is None or len(orphans) >= self.MAX_DELETES:
                return orphans, aged

    def _refuse(self, tenant_id: UUID, orphans: int, aged: int, why: str) -> int:
        log.warning(
            "ALERT orphan_objects_not_deleted",
            tenant_id=str(tenant_id),
            unreferenced=orphans,
            aged=aged,
            reason=why,
        )
        self._found.append(
            f"tenant {tenant_id}: {orphans} of {aged} aged rendered objects are unreferenced and "
            f"were not deleted ({why})"
        )
        return 0


class ClearIdempotencyKeys(_PerTenantSweep):
    """Null ``generation_runs.idempotency_key`` past ``IDEMPOTENCY_TTL_SECONDS`` (RUN-3)."""

    name = IDEMPOTENCY_KEYS

    def __init__(
        self, tx: TransactionRunner, repo: SweepRepository, *, ttl_seconds: int, **kw: object
    ) -> None:
        super().__init__(**kw)  # type: ignore[arg-type]
        self._tx, self._repo, self._ttl = tx, repo, ttl_seconds

    def _cutoff(self) -> datetime:
        return self._clock() - timedelta(seconds=self._ttl)

    async def _tenant(self, tenant_id: UUID) -> int:
        return await self._tx.run_in_tx(
            lambda tx: self._repo.clear_idempotency_keys(tx, self._cutoff())
        )


class ReclaimOrphanRetrievalSets(_PerTenantSweep):
    """Delete sets with no artefact or section version past the age floor (ART-9, API-9)."""

    name = RETRIEVAL_SETS
    destructive = True
    BATCH = 500

    def __init__(
        self, tx: TransactionRunner, repo: SweepRepository, *, min_age_days: int, **kw: object
    ) -> None:
        super().__init__(**kw)  # type: ignore[arg-type]
        self._tx, self._repo, self._days = tx, repo, min_age_days

    def _cutoff(self) -> datetime:
        return self._clock() - timedelta(days=self._days)

    async def _tenant(self, tenant_id: UUID) -> int:
        total = 0
        while True:  # batched so one transaction never holds a tenant's whole backlog
            n = await self._tx.run_in_tx(
                lambda tx: self._repo.delete_orphan_retrieval_sets(tx, self._cutoff(), self.BATCH)
            )
            total += n
            if n < self.BATCH:
                return total


class SweepGraphCheckpoints(_PerTenantSweep):
    """Delete checkpoints left by failed activities (GC-1); the normal path sweeps on completion."""

    name = GRAPH_CHECKPOINTS

    def __init__(
        self, tx: TransactionRunner, repo: SweepRepository, *, max_age_hours: int, **kw: object
    ) -> None:
        super().__init__(**kw)  # type: ignore[arg-type]
        self._tx, self._repo, self._hours = tx, repo, max_age_hours

    def _cutoff(self) -> datetime:
        return self._clock() - timedelta(hours=self._hours)

    async def _tenant(self, tenant_id: UUID) -> int:
        return await self._tx.run_in_tx(
            lambda tx: self._repo.delete_stale_checkpoints(tx, self._cutoff())
        )


class VerifyAuditChains(_PerTenantSweep):
    """Walk each tenant's chain, recompute both hashes, alert on the first break (AC-2, AC-3).

    A break is a tamper signal: it is reported, never repaired. The runner exits non-zero so the
    CronJob's failure pages. ponytail: reads a whole chain per tenant; page by ``after_seq`` with a
    stored checkpoint if chains outgrow memory.
    """

    name = AUDIT_CHAIN

    def __init__(self, tx: TransactionRunner, chain: AuditChainRepository, **kw: object) -> None:
        super().__init__(**kw)  # type: ignore[arg-type]
        self._tx, self._chain = tx, chain
        self._breaks: list[str] = []

    def _cutoff(self) -> datetime:
        return self._clock()

    async def _tenant(self, tenant_id: UUID) -> int:
        entries = await self._tx.run_in_tx(
            lambda tx: self._chain.list_chain(tx, tenant_id), read_only=True
        )
        seq = first_break(entries)
        if seq is not None:
            message = f"audit chain of tenant {tenant_id} breaks at seq {seq}"
            log.error("ALERT audit_chain_break", tenant_id=str(tenant_id), seq=seq)
            self._breaks.append(message)
            return 1
        return 0

    async def run(self) -> SweepOutcome:
        """Run once; every break is an alert."""
        self._breaks.clear()
        out = await super().run()
        return SweepOutcome(
            out.name,
            out.tenants,
            out.affected,
            out.failed_tenants,
            out.skipped,
            tuple(self._breaks),
        )


class PurgeDueTenants(_PerTenantSweep):
    """Phase two of a tenant purge, ``TENANT_PURGE_SOAK_DAYS`` after the ``purged`` row (EVT-15).

    Per tenant: the artefacts and their S3 objects first (``llm_generation``, the chain is kept,
    AC-6), then the collection rows (``llm_corpus``, the lifecycle row stays, TL-1). A failure in
    the first leaves the lifecycle row due, so the next run retries both. Valkey entries are
    emptied at phase one (``OffboardTenant``); evaluation samples (§21.1) have no store yet.
    ponytail: a tenant stays "due"
    forever (the row is permanent), so each run repeats a cheap no-op per purged tenant; add
    ``purge_completed_at`` when that count matters.
    """

    name = TENANT_PURGE
    destructive = True

    def __init__(
        self,
        repos: CorpusRepositories,
        corpus_tx: TransactionRunner,
        purge_artefacts: PurgeArtefacts,
        purge_corpus: PurgeTenantCorpus,
        service_account_id: UUID,
        *,
        soak_days: int,
        **kw: object,
    ) -> None:
        super().__init__(**kw)  # type: ignore[arg-type]
        self._repos, self._tx = repos, corpus_tx
        self._artefacts, self._corpus, self._sa, self._soak = (
            purge_artefacts,
            purge_corpus,
            service_account_id,
            soak_days,
        )

    def _cutoff(self) -> datetime:
        return self._clock() - timedelta(days=self._soak)

    async def _tenant(self, tenant_id: UUID) -> int:
        row = await self._tx.run_in_tx(
            lambda tx: self._repos.lifecycle.get(tx, tenant_id), read_only=True
        )
        if row is None or not row.soak_elapsed(self._clock(), self._soak):
            return 0
        await self._artefacts.execute(
            tenant_id=tenant_id,
            tender_id=None,
            event_id=uuid5(tenant_id, "tenant-purge"),
            service_account_id=self._sa,
            reason="tenant_purged",
        )
        return int(await self._corpus.execute(tenant_id))


class StalledPromotions(_PerTenantSweep):
    """Promotion targets stuck ``provisioning`` past the timeout -> ``migration_failed``.

    The realistic failure is Ingestion never calling C-I8, which nothing else reaches. Moves the
    target, publishes ``CollectionStatusChanged`` and alerts; the source keeps serving.
    """

    name = STALLED_PROMOTIONS

    def __init__(
        self,
        tx: TransactionRunner,
        repos: CorpusRepositories,
        events: EventPublisher,
        *,
        timeout_seconds: int,
        **kw: object,
    ) -> None:
        super().__init__(**kw)  # type: ignore[arg-type]
        self._tx, self._repos, self._events, self._seconds = tx, repos, events, timeout_seconds

    def _cutoff(self) -> datetime:
        return self._clock() - timedelta(seconds=self._seconds)

    async def _tenant(self, tenant_id: UUID) -> int:
        async def work(tx: TxHandle) -> int:
            moved = 0
            for c in await self._repos.collections.list_stalled_promotions(tx, self._cutoff()):
                failed = c.fail_migration()
                if await self._repos.collections.update(tx, failed, c.record_version) is None:
                    continue  # changed under us (C-I8 arrived): leave it
                await self._events.publish(
                    tx, collection_status_changed(c, failed, StatusReason.MIGRATION_FAILED)
                )
                log.error("ALERT promotion_timed_out", collection_id=str(c.id))
                moved += 1
            return moved

        return await self._tx.run_in_tx(work)


class OutboxPruner(Protocol):
    """``eventcommon.outbox.PostgresStore`` / ``Runner.prune_published``."""

    async def prune_published(self, older_than: timedelta, limit: int) -> int:
        """Delete up to ``limit`` published rows older than ``older_than``."""
        ...


class LedgerPruner(Protocol):
    """``eventcommon.inbox.Store`` for one consumer name."""

    async def prune(self, retention: timedelta, batch: int = ...) -> int:
        """Delete this consumer's entries older than ``retention``."""
        ...


class PrunePublishedOutbox:
    """Delete published ``outbox_events`` rows older than the window, in both databases (OBX-6).

    Dead letters are never pruned: a discarded dead letter is an event nobody received (OBX-5).
    """

    name = OUTBOX
    destructive = False
    BATCH = 1000

    def __init__(self, stores: Mapping[str, OutboxPruner], *, older_than_days: int) -> None:
        self._stores, self._older = stores, timedelta(days=older_than_days)

    async def run(self) -> SweepOutcome:
        """Prune each database's table."""
        total = 0
        for store in self._stores.values():
            while (n := await store.prune_published(self._older, self.BATCH)) > 0:
                total += n
                if n < self.BATCH:
                    break
        return SweepOutcome(self.name, tenants=0, affected=total)


class PruneProcessedEvents:
    """Prune ``processed_events`` per consumer: eight days, longer for destructive ones (EVT-16)."""

    name = PROCESSED_EVENTS
    destructive = False

    def __init__(
        self,
        ledgers: Mapping[str, LedgerPruner],
        destructive: frozenset[str],
        *,
        ordinary_days: int,
        destructive_days: int,
    ) -> None:
        self._ledgers, self._destructive = ledgers, destructive
        self._ordinary, self._long = timedelta(days=ordinary_days), timedelta(days=destructive_days)

    async def run(self) -> SweepOutcome:
        """One batched delete per consumer name."""
        total = 0
        for name, ledger in self._ledgers.items():
            total += await ledger.prune(self._long if name in self._destructive else self._ordinary)
        return SweepOutcome(self.name, tenants=0, affected=total)
