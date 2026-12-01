"""The §21.2 sweeps over in-memory fakes: what each acts on, what DR_MODE refuses, isolation."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from tests.support_corpus import NOW, TENANT, TENDER, World
from tests.support_events import SERVICE_ACCOUNT, ListEvents
from tests.support_generation import (
    FakeAuditRepo,
    FakePurgeRepo,
    FakeStore,
    FakeTx,
    FixedClock,
    make_artefact,
)
from tests.support_logs import RecordingLog
from tests.support_workflows import FakeWorkflows, engine_down

from rag.application.corpus.lifecycle import PurgeTenantCorpus
from rag.application.generation.commands import AppendAuditEntry, PurgeArtefacts
from rag.application.sweeps import sweeps as s
from rag.application.sweeps.sweeps import RenderedObject, RenderedPage
from rag.domain.corpus.tenant_lifecycle import TenantLifecycle, TenantState
from rag.domain.generation import audit
from rag.domain.generation.audit import AuditEntry, AuditEntryDraft
from rag.domain.generation.ops import FailedArtefact, QuietRun, StuckArtefact, WaitingRun
from rag.domain.shared.enums import ArtefactKind, AuditActorType, CollectionStatus
from rag.infrastructure.events.schemas import validate_published

OTHER = UUID("0a3f0000-0000-7000-8000-000000000009")
LATER = NOW + timedelta(days=30)


class Scope:
    """``bind_tenant_scope`` recording which tenant is bound while work runs."""

    def __init__(self) -> None:
        self.current: UUID | None = None
        self.bound: list[UUID] = []

    @contextmanager
    def __call__(self, tenant_id: UUID) -> Iterator[None]:
        self.current = tenant_id
        self.bound.append(tenant_id)
        try:
            yield
        finally:
            self.current = None


class Directory:
    """``TenantDirectory`` with a fixed answer; remembers the cutoff it was asked about."""

    def __init__(self, *tenants: UUID) -> None:
        self.tenants, self.asked = list(tenants), []

    async def tenants_with_work(self, sweep: str, before: datetime) -> list[UUID]:
        self.asked.append((sweep, before))
        return self.tenants


class Repo:
    """``SweepRepository``: per-tenant candidates, and what was done to them."""

    def __init__(self, scope: Scope) -> None:
        self.scope = scope
        self.pending: dict[UUID, list[StuckArtefact]] = {}
        self.stalled: dict[UUID, list[StuckArtefact]] = {}
        self.regenerations: dict[UUID, list[StuckArtefact]] = {}
        self.quiet: dict[UUID, list[QuietRun]] = {}
        self.refs: dict[UUID, set[str]] = {}
        """Per tenant: the ``content_ref`` values the database holds."""
        self.has_rows: dict[UUID, bool] = {}
        self.has_versions: dict[UUID, bool] = {}
        self.waiting: dict[UUID, list[WaitingRun]] = {}
        self.waiting_now: dict[UUID, WaitingRun | None] = {}
        """The run as a second read finds it; absent means unchanged."""
        self.failed: list[UUID] = []
        self.failed_runs: list[UUID] = []
        self.cleared: list[tuple[UUID | None, datetime]] = []
        self.set_batches: list[int] = []
        self.checkpoints: list[datetime] = []
        self.boom: set[UUID] = set()

    def _guard(self) -> None:
        if self.scope.current in self.boom:
            raise RuntimeError("tenant store down")

    async def pending_artefacts(self, tx: Any, before: datetime) -> list[StuckArtefact]:
        self._guard()
        return self.pending.get(self.scope.current, [])  # type: ignore[arg-type]

    async def pending_regenerations(self, tx: Any, before: datetime) -> list[StuckArtefact]:
        self._guard()
        return self.regenerations.get(self.scope.current, [])  # type: ignore[arg-type]

    async def fail_regeneration_run(
        self, tx: Any, run_id: UUID, now: datetime
    ) -> FailedArtefact | None:
        self.failed_runs.append(run_id)
        assert self.scope.current is not None
        return FailedArtefact(uuid4(), self.scope.current, TENDER, run_id, uuid4(), None, 3, 3)

    async def stalled_artefacts(self, tx: Any, before: datetime) -> list[StuckArtefact]:
        self._guard()
        return self.stalled.get(self.scope.current, [])  # type: ignore[arg-type]

    async def quiet_async_runs(self, tx: Any, before: datetime) -> list[QuietRun]:
        self._guard()
        return self.quiet.get(self.scope.current, [])  # type: ignore[arg-type]

    async def referenced_content_refs(self, tx: Any, section_ids: list[UUID]) -> set[str]:
        self._guard()
        return set(self.refs.get(self.scope.current, set()))  # type: ignore[arg-type]

    async def has_artefacts(self, tx: Any) -> bool:
        return self.has_rows.get(self.scope.current, True)  # type: ignore[arg-type]

    async def has_section_versions(self, tx: Any) -> bool:
        return self.has_versions.get(self.scope.current, False)  # type: ignore[arg-type]

    async def waiting_async_runs(
        self, tx: Any, before: datetime, after: UUID | None, limit: int
    ) -> list[WaitingRun]:
        self._guard()
        rows = sorted(self.waiting.get(self.scope.current, []), key=lambda r: r.run_id)  # type: ignore[arg-type]
        return [r for r in rows if after is None or r.run_id > after][:limit]

    async def waiting_async_run(self, tx: Any, run_id: UUID) -> WaitingRun | None:
        if run_id in self.waiting_now:
            return self.waiting_now[run_id]
        for rows in self.waiting.values():
            for r in rows:
                if r.run_id == run_id:
                    return r
        return None

    async def fail_artefact(
        self, tx: Any, artefact_id: UUID, now: datetime
    ) -> FailedArtefact | None:
        self.failed.append(artefact_id)
        assert self.scope.current is not None
        return FailedArtefact(
            artefact_id, self.scope.current, TENDER, uuid4(), uuid4(), "stage2", 2, 5
        )

    async def clear_idempotency_keys(self, tx: Any, before: datetime) -> int:
        self._guard()
        self.cleared.append((self.scope.current, before))
        return 3

    async def delete_orphan_retrieval_sets(self, tx: Any, before: datetime, limit: int) -> int:
        n = self.set_batches.pop(0)
        return n

    async def delete_stale_checkpoints(self, tx: Any, before: datetime) -> int:
        self._guard()
        self.checkpoints.append(before)
        return 1


class Starter:
    def __init__(self, available: bool = True, fail: bool = False) -> None:
        self.available, self.fail = available, fail
        self.started: list[str | None] = []

    async def start(self, workflow_id: str | None, run_input: Any) -> None:
        self.started.append(workflow_id)
        if self.fail:
            raise ConnectionError("temporal down")


def stuck(tender: UUID | None = TENDER) -> StuckArtefact:
    return StuckArtefact(uuid4(), tender, uuid4(), uuid4(), f"wf-{uuid4()}", {"k": "v"})


def kit(*tenants: UUID, dr_mode: bool = False) -> dict[str, Any]:
    scope = Scope()
    return {
        "scope": scope,
        "directory": Directory(*tenants),
        "clock": lambda: NOW,
        "dr_mode": dr_mode,
    }


def common(k: dict[str, Any]) -> dict[str, Any]:
    return {x: k[x] for x in ("scope", "directory", "clock", "dr_mode")}


# --- the four destructive-under-skew sweeps and the tenant purge refuse under DR_MODE ----------
def destructive(dr: bool) -> list[Any]:
    k = kit(TENANT, dr_mode=dr)
    repo, events, chain = Repo(k["scope"]), ListEvents(), AppendAuditEntry(FakeAuditRepo())
    w = World()
    purge = PurgeArtefacts(FakeTx(), FakePurgeRepo([]), chain, FakeStore(), FixedClock())
    return [
        s.OrphanPendingArtefacts(
            FakeTx(),
            repo,
            Starter(),
            events,
            chain,
            SERVICE_ACCOUNT,
            orphan_seconds=300,
            **common(k),
        ),
        s.StalledGeneratingArtefacts(
            FakeTx(), repo, events, chain, SERVICE_ACCOUNT, stalled_seconds=900, **common(k)
        ),
        s.ReclaimOrphanRetrievalSets(FakeTx(), repo, min_age_days=30, **common(k)),
        s.PurgeDueTenants(
            w.repos,
            w.tx,
            purge,
            PurgeTenantCorpus(w.tx, w.repos, soak_days=7),
            SERVICE_ACCOUNT,
            soak_days=7,
            **common(k),
        ),
    ]


@pytest.mark.parametrize("index", range(4))
async def test_dr_mode_hard_disables_the_destructive_sweeps(index: int) -> None:
    """§18.9: nothing is asked of the directory and nothing is touched."""
    sweep = destructive(True)[index]
    out = await sweep.run()
    assert out.skipped and "DR_MODE" in out.skipped and out.affected == 0
    assert sweep._directory.asked == []


async def test_non_destructive_sweeps_still_run_under_dr_mode() -> None:
    k = kit(TENANT, dr_mode=True)
    repo = Repo(k["scope"])
    out = await s.ClearIdempotencyKeys(FakeTx(), repo, ttl_seconds=3600, **common(k)).run()
    assert out.skipped is None and out.affected == 3


# --- orphan artefacts ---------------------------------------------------------------------------
def orphan(
    starter: Starter, repo: Repo, k: dict[str, Any]
) -> tuple[s.OrphanPendingArtefacts, ListEvents, FakeAuditRepo]:
    events, chain = ListEvents(), FakeAuditRepo()
    sweep = s.OrphanPendingArtefacts(
        FakeTx(),
        repo,
        starter,
        events,
        AppendAuditEntry(chain),
        SERVICE_ACCOUNT,
        orphan_seconds=300,
        **common(k),
    )
    return sweep, events, chain


async def test_orphan_sweep_does_nothing_without_a_workflow_client() -> None:
    """A verdict on an async row it could not retry would be false: left alone, nothing failed."""
    k = kit(TENANT)
    repo = Repo(k["scope"])
    repo.pending[TENANT] = [stuck()]
    sweep, events, _ = orphan(Starter(available=False), repo, k)
    out = await sweep.run()
    assert out.ok and out.affected == 0
    assert repo.failed == [] and events.events == []


async def test_orphan_restart_that_succeeds_changes_nothing_else() -> None:
    """RUN-8: Temporal absorbs the repeat under the same workflow id."""
    k = kit(TENANT)
    repo, item = Repo(k["scope"]), stuck()
    repo.pending[TENANT] = [item]
    starter = Starter()
    sweep, events, chain = orphan(starter, repo, k)
    out = await sweep.run()
    assert starter.started == [item.workflow_id] and out.affected == 0 and out.ok
    assert repo.failed == [] and events.events == [] and chain.entries == []


async def test_orphan_second_failure_fails_the_artefact_publishes_and_audits() -> None:
    k = kit(TENANT)
    repo, item = Repo(k["scope"]), stuck()
    repo.pending[TENANT] = [item]
    sweep, events, chain = orphan(Starter(fail=True), repo, k)
    out = await sweep.run()
    assert out.affected == 1 and repo.failed == [item.artefact_id]
    [event] = events.events
    assert event.type == "GenerationFailed" and event.tenant_id == TENANT
    assert event.payload["reason"] == "internal" and event.payload["sections_durable"] is True
    assert event.subject == f"tenders/{TENDER}"
    validate_published(event.type, event.payload)
    [entry] = chain.entries
    assert (entry.draft.entry_type, entry.draft.actor_type) == (
        audit.GENERATION_FAILED[0],
        AuditActorType.SERVICE_ACCOUNT,
    )
    assert entry.draft.actor_id == SERVICE_ACCOUNT
    assert k["directory"].asked[0][1] == NOW - timedelta(seconds=300)


async def test_a_stranded_regeneration_is_restarted_and_nothing_else_changes() -> None:
    k = kit(TENANT)
    repo, item = Repo(k["scope"]), stuck()
    repo.regenerations[TENANT] = [item]
    starter = Starter()
    sweep, events, chain = orphan(starter, repo, k)
    out = await sweep.run()
    assert starter.started == [item.workflow_id] and out.affected == 0 and out.ok
    assert repo.failed == [] and repo.failed_runs == [] and events.events == []


async def test_a_regeneration_that_twice_fails_to_start_fails_its_run_and_never_the_artefact() -> (
    None
):
    """WOQ-17: the artefact keeps the version it has; only the run ends, and it is announced."""
    k = kit(TENANT)
    repo, item = Repo(k["scope"]), stuck()
    repo.regenerations[TENANT] = [item]
    sweep, events, chain = orphan(Starter(fail=True), repo, k)
    out = await sweep.run()
    assert out.affected == 1
    assert repo.failed == [] and repo.failed_runs == [item.run_id]  # never fail_artefact
    [event] = events.events
    assert event.type == "GenerationFailed" and event.payload["reason"] == "internal"
    assert event.payload["generation_id"] == str(item.run_id)
    assert event.payload["sections_durable"] is True and event.tenant_id == TENANT
    validate_published(event.type, event.payload)
    [entry] = chain.entries
    assert entry.draft.entry_type == audit.GENERATION_FAILED[0]
    assert entry.draft.actor_id == SERVICE_ACCOUNT


async def test_one_stranded_regeneration_failing_does_not_hold_the_rest_back() -> None:
    k = kit(TENANT)
    repo = Repo(k["scope"])
    first, second = stuck(), stuck()
    repo.pending[TENANT], repo.regenerations[TENANT] = [first], [second]
    starter = Starter(fail=True)
    sweep, events, _ = orphan(starter, repo, k)
    out = await sweep.run()
    assert starter.started == [first.workflow_id, second.workflow_id]  # both were tried
    assert repo.failed == [first.artefact_id] and repo.failed_runs == [second.run_id]
    assert out.affected == 2 and len(events.events) == 2


# --- quiet async runs ---------------------------------------------------------------------------
async def test_quiet_async_runs_alert_per_tenant_and_change_nothing() -> None:
    k = kit(TENANT, OTHER)
    repo = Repo(k["scope"])
    since = NOW - timedelta(hours=2)
    repo.quiet[TENANT] = [QuietRun(uuid4(), uuid4(), "stage2", since)]
    repo.quiet[OTHER] = [
        QuietRun(uuid4(), uuid4(), None, since),
        QuietRun(uuid4(), uuid4(), "stage1", since),
    ]
    out = await s.QuietAsyncRuns(FakeTx(), repo, quiet_seconds=3600, **common(k)).run()
    assert (out.tenants, out.affected, out.failed_tenants) == (2, 3, 0)
    assert len(out.alerts) == 3 and not out.ok  # the runner exits 2
    assert k["directory"].asked == [(s.QUIET_ASYNC_RUNS, NOW - timedelta(seconds=3600))]
    assert repo.failed == []  # it alerts and never acts


async def test_quiet_async_runs_is_clean_when_nothing_is_quiet_and_runs_under_dr_mode() -> None:
    k = kit(TENANT, dr_mode=True)
    out = await s.QuietAsyncRuns(FakeTx(), Repo(k["scope"]), quiet_seconds=60, **common(k)).run()
    assert out.skipped is None and out.ok and out.alerts == ()  # not destructive: DR keeps alerting


async def test_a_second_run_does_not_repeat_the_first_runs_alerts() -> None:
    k = kit(TENANT)
    repo = Repo(k["scope"])
    repo.quiet[TENANT] = [QuietRun(uuid4(), uuid4(), "stage2", NOW)]
    sweep = s.QuietAsyncRuns(FakeTx(), repo, quiet_seconds=60, **common(k))
    assert len((await sweep.run()).alerts) == 1
    repo.quiet.clear()
    assert (await sweep.run()).alerts == ()


# --- zombie runs ---------------------------------------------------------------------------------
def waiting(status: str = "awaiting_outline_approval", reason: str | None = None) -> WaitingRun:
    return WaitingRun(
        uuid4(), uuid4(), f"wf-{uuid4()}", status, reason, 3, NOW - timedelta(hours=5)
    )


def zombie_sweep(k: dict[str, Any], repo: Repo, engine: FakeWorkflows) -> s.ZombieRuns:
    return s.ZombieRuns(FakeTx(), repo, engine, waiting_seconds=3600, **common(k))


async def test_zombie_runs_alert_only_where_the_workflow_is_gone_and_change_nothing() -> None:
    k = kit(TENANT, OTHER)
    repo, engine = Repo(k["scope"]), FakeWorkflows()
    alive, lost, paused_alive, paused_lost = (
        waiting(),
        waiting(),
        waiting("suspended", "tenant_suspended"),
        waiting("suspended", "quota_exhausted"),
    )
    repo.waiting[TENANT], repo.waiting[OTHER] = [alive, lost], [paused_alive, paused_lost]
    engine.live = {alive.workflow_id, paused_alive.workflow_id}
    out = await zombie_sweep(k, repo, engine).run()
    assert (out.tenants, out.affected, out.failed_tenants) == (2, 2, 0)
    assert len(out.alerts) == 2 and not out.ok  # the runner exits 2
    assert all(any(str(r.run_id) in a for a in out.alerts) for r in (lost, paused_lost))
    assert not any(str(alive.run_id) in a or str(paused_alive.run_id) in a for a in out.alerts)
    assert engine.starts == [] and engine.signals == [] and repo.failed == []  # it never acts
    assert k["directory"].asked == [(s.ZOMBIE_RUNS, NOW - timedelta(seconds=3600))]


async def test_an_alert_carries_ids_status_and_reason_and_never_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    k = kit(TENANT)
    repo, engine, rec = Repo(k["scope"]), FakeWorkflows(), RecordingLog()
    monkeypatch.setattr(s, "log", rec)
    lost = waiting("suspended", "tenant_suspended")
    repo.waiting[TENANT] = [lost]
    await zombie_sweep(k, repo, engine).run()
    [line] = rec.find("ALERT zombie_run", "warning")
    assert set(line) == {
        "tenant_id",
        "run_id",
        "artefact_id",
        "status",
        "failure_reason",
        "waiting_since",
    }
    assert (line["run_id"], line["status"], line["failure_reason"]) == (
        str(lost.run_id),
        "suspended",
        "tenant_suspended",
    )


async def test_a_run_that_moved_while_the_engine_was_asked_is_not_a_zombie() -> None:
    """It resumed (a newer version) or ended (no longer waiting) between the read and the answer."""
    k = kit(TENANT)
    repo, engine = Repo(k["scope"]), FakeWorkflows()
    resumed, ended, same = waiting(), waiting(), waiting()
    repo.waiting[TENANT] = [resumed, ended, same]
    repo.waiting_now[resumed.run_id] = replace(resumed, record_version=resumed.record_version + 1)
    repo.waiting_now[ended.run_id] = None
    out = await zombie_sweep(k, repo, engine).run()
    assert out.affected == 1 and len(out.alerts) == 1 and str(same.run_id) in out.alerts[0]


async def test_an_engine_that_cannot_answer_is_never_read_as_not_running() -> None:
    """No verdict, no alert: the sweep fails (exit 1) and the rest of the run does not try."""
    k = kit(TENANT, OTHER)
    repo, engine = Repo(k["scope"]), FakeWorkflows()
    repo.waiting[TENANT], repo.waiting[OTHER] = [waiting(), waiting()], [waiting()]
    engine.fail_probe = engine_down()
    out = await zombie_sweep(k, repo, engine).run()
    assert out.alerts == () and out.failed_tenants == 2 and not out.ok
    assert len(engine.probes) == 1  # one try; the second run's tenants do not retry the outage


async def test_with_no_engine_wired_the_sweep_gives_no_verdict_and_says_so() -> None:
    k = kit(TENANT)
    repo = Repo(k["scope"])
    repo.waiting[TENANT] = [waiting()]
    out = await zombie_sweep(k, repo, FakeWorkflows(available=False)).run()
    assert out.skipped == "no workflow client is wired" and out.ok and out.alerts == ()
    assert k["directory"].asked == []  # nothing was even listed


async def test_zombie_runs_alert_under_dr_mode_because_they_change_nothing() -> None:
    k = kit(TENANT, dr_mode=True)
    repo = Repo(k["scope"])
    repo.waiting[TENANT] = [waiting()]
    out = await zombie_sweep(k, repo, FakeWorkflows()).run()
    assert out.skipped is None and len(out.alerts) == 1


async def test_every_page_of_waiting_runs_is_asked_about(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keyset paging: no run is skipped or asked about twice."""
    monkeypatch.setattr(s.ZombieRuns, "PAGE", 2)
    k = kit(TENANT)
    repo, engine = Repo(k["scope"]), FakeWorkflows()
    runs = [waiting() for _ in range(5)]
    repo.waiting[TENANT] = runs
    out = await zombie_sweep(k, repo, engine).run()
    assert sorted(engine.probes) == sorted(r.workflow_id for r in runs)
    assert out.affected == 5


async def test_one_tenants_failure_does_not_stop_the_others_and_a_rerun_alerts_afresh() -> None:
    k = kit(TENANT, OTHER)
    repo, engine = Repo(k["scope"]), FakeWorkflows()
    repo.waiting[OTHER] = [waiting()]
    repo.boom = {TENANT}
    sweep = zombie_sweep(k, repo, engine)
    out = await sweep.run()
    assert out.failed_tenants == 1 and len(out.alerts) == 1
    repo.boom = set()
    repo.waiting.clear()
    assert (await sweep.run()).alerts == ()  # the first run's alerts are not carried over


# --- orphan rendered objects ---------------------------------------------------------------------
class Bucket:
    """``RenderedObjectStore``: per-tenant objects, paged, with what was deleted."""

    def __init__(self) -> None:
        self.objects: dict[UUID, list[RenderedObject]] = {}
        self.deleted: list[tuple[UUID, list[str]]] = []
        self.page_size: int | None = None
        self.on_delete: Any = None

    async def tenants(self) -> list[UUID]:
        return list(self.objects)

    async def rendered_page(self, tenant_id: UUID, token: str | None, limit: int) -> RenderedPage:
        size = min(limit, self.page_size or limit)
        start = int(token or 0)
        rows = self.objects.get(tenant_id, [])
        more = start + size < len(rows)
        return RenderedPage(rows[start : start + size], str(start + size) if more else None)

    async def delete_rendered(self, tenant_id: UUID, keys: list[str]) -> int:
        self.deleted.append((tenant_id, list(keys)))
        self.objects[tenant_id] = [o for o in self.objects[tenant_id] if o.key not in set(keys)]
        return len(keys)


OLD, YOUNG = NOW - timedelta(days=3), NOW - timedelta(minutes=5)


def obj(age: datetime = OLD, tenant: UUID = TENANT) -> RenderedObject:
    section = uuid4()
    return RenderedObject(
        f"tenants/{tenant}/artefacts/{uuid4()}/sections/{section}/v1.md", section, 1, age
    )


def sweep_of(k: dict[str, Any], repo: Repo, bucket: Bucket, **kw: Any) -> s.OrphanRenderedObjects:
    return s.OrphanRenderedObjects(
        FakeTx(),
        repo,
        bucket,
        min_age_seconds=86400,
        **{**common(k), "directory": s.S3TenantDirectory(bucket)},
        **kw,
    )


async def test_orphan_objects_deletes_only_aged_unreferenced_rendered_objects() -> None:
    k = kit()
    repo, bucket = Repo(k["scope"]), Bucket()
    kept, orphan, young = obj(), obj(), obj(YOUNG)
    bucket.objects[TENANT] = [kept, orphan, young]
    repo.refs[TENANT] = {kept.key}
    out = await sweep_of(k, repo, bucket).run()
    assert bucket.deleted == [(TENANT, [orphan.key])]  # not the referenced one, not the young one
    assert (out.tenants, out.affected, out.failed_tenants) == (1, 1, 0) and out.ok


async def test_the_sweep_finds_its_tenants_in_the_bucket_and_binds_each() -> None:
    """An orphan has no row to name its tenant, so the bucket does (``S3TenantDirectory``)."""
    k = kit()
    repo, bucket = Repo(k["scope"]), Bucket()
    bucket.objects = {TENANT: [obj(tenant=TENANT)], OTHER: [obj(tenant=OTHER)]}
    await sweep_of(k, repo, bucket).run()
    assert k["scope"].bound == [TENANT, OTHER]
    assert [t for t, _ in bucket.deleted] == [TENANT, OTHER]


async def test_an_object_whose_row_appeared_after_the_listing_is_not_deleted() -> None:
    """The reference is read again for each batch, just before it is deleted."""
    k = kit()
    repo, bucket = Repo(k["scope"]), Bucket()
    late, orphan = obj(), obj()
    bucket.objects[TENANT] = [late, orphan]
    real = repo.referenced_content_refs
    calls = 0

    async def row_lands_after_the_first_read(tx: Any, ids: list[UUID]) -> set[str]:
        nonlocal calls
        calls += 1
        if calls == 2:  # the re-check
            repo.refs[TENANT] = {late.key}
        return await real(tx, ids)

    repo.referenced_content_refs = row_lands_after_the_first_read  # type: ignore[method-assign]
    await sweep_of(k, repo, bucket).run()
    assert bucket.deleted == [(TENANT, [orphan.key])]


async def test_a_tenant_with_no_artefact_row_is_an_alert_and_nothing_is_deleted() -> None:
    """A purged tenant's leftovers, an unbound scope and a restore all look like this."""
    k = kit()
    repo, bucket = Repo(k["scope"]), Bucket()
    bucket.objects[TENANT] = [obj(), obj()]
    repo.has_rows[TENANT] = False
    out = await sweep_of(k, repo, bucket).run()
    assert bucket.deleted == [] and len(out.alerts) == 1 and not out.ok and out.affected == 0
    assert "no artefact row" in out.alerts[0]


async def test_a_tenant_whose_objects_mostly_look_orphaned_is_an_alert_not_a_clean_up() -> None:
    """Restore skew, not failed puts: after enough objects to mean something, over half refuses."""
    k = kit()
    repo, bucket = Repo(k["scope"]), Bucket()
    objects = [obj() for _ in range(20)]
    bucket.objects[TENANT] = objects
    repo.refs[TENANT] = {o.key for o in objects[:9]}  # 11 of 20 unreferenced: over a half
    out = await sweep_of(k, repo, bucket).run()
    assert bucket.deleted == [] and len(out.alerts) == 1 and "most of its objects" in out.alerts[0]


async def test_exactly_half_unreferenced_is_cleaned_and_a_small_tenant_is_never_ratio_guarded() -> (
    None
):
    k = kit()
    repo, bucket = Repo(k["scope"]), Bucket()
    objects = [obj() for _ in range(20)]
    bucket.objects[TENANT] = objects
    repo.refs[TENANT] = {o.key for o in objects[:10]}  # 10 of 20: not over a half
    await sweep_of(k, repo, bucket).run()
    assert len(bucket.deleted[0][1]) == 10
    bucket.deleted.clear()
    bucket.objects[OTHER] = [obj(tenant=OTHER), obj(tenant=OTHER)]  # all orphaned, but only two
    out = await sweep_of(k, repo, bucket).run()
    assert (OTHER, 2) in [(t, len(ks)) for t, ks in bucket.deleted] and out.ok


async def test_a_small_tenant_with_versions_and_no_referenced_object_is_an_alert() -> None:
    """Whatever its size: not one aged object referenced, though the tenant has versions."""
    k = kit()
    repo, bucket = Repo(k["scope"]), Bucket()
    bucket.objects[TENANT] = [obj(), obj(), obj()]
    repo.has_versions[TENANT] = True
    out = await sweep_of(k, repo, bucket).run()
    assert bucket.deleted == [] and len(out.alerts) == 1 and "none of its aged" in out.alerts[0]
    repo.has_versions[TENANT] = False  # a tenant that never completed a section: failed puts only
    out = await sweep_of(k, repo, bucket).run()
    assert len(bucket.deleted[0][1]) == 3 and out.ok


async def test_orphans_are_found_across_pages_and_capped_per_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Four pages of three, and a cap of seven a run: the next run takes the rest."""
    monkeypatch.setattr(s.OrphanRenderedObjects, "PAGE", 3)
    monkeypatch.setattr(s.OrphanRenderedObjects, "MAX_DELETES", 7)
    k = kit()
    repo, bucket = Repo(k["scope"]), Bucket()
    bucket.page_size = 3
    objects = [obj() for _ in range(40)]
    bucket.objects[TENANT] = list(objects)
    orphans = {o.key for o in objects[::3]}  # 14 spread over the pages: a third of them
    repo.refs[TENANT] = {o.key for o in objects} - orphans
    first = await sweep_of(k, repo, bucket).run()
    assert first.affected == 7 and first.ok  # the cap, not the 14 there are
    second = await sweep_of(k, repo, bucket).run()
    assert second.affected == 7
    gone = {key for _, keys in bucket.deleted for key in keys}
    assert gone == orphans and len(bucket.objects[TENANT]) == 26  # only orphans, all of them


async def test_orphan_objects_are_disabled_under_dr_mode_and_isolate_tenant_failures() -> None:
    k = kit(dr_mode=True)
    repo, bucket = Repo(k["scope"]), Bucket()
    bucket.objects[TENANT] = [obj()]
    out = await sweep_of(k, repo, bucket).run()
    assert out.skipped and "DR_MODE" in out.skipped and bucket.deleted == []
    k = kit()
    repo, bucket = Repo(k["scope"]), Bucket()
    bucket.objects = {TENANT: [obj()], OTHER: [obj(tenant=OTHER)]}
    repo.boom = {TENANT}
    out = await sweep_of(k, repo, bucket).run()
    assert out.failed_tenants == 1 and [t for t, _ in bucket.deleted] == [OTHER]


# --- stalled generations ------------------------------------------------------------------------
async def test_stalled_generations_fail_internal_with_event_and_chain_entry() -> None:
    k = kit(TENANT, OTHER)
    repo, events, chain = Repo(k["scope"]), ListEvents(), FakeAuditRepo()
    repo.stalled[TENANT], repo.stalled[OTHER] = [stuck(), stuck()], [stuck(None)]
    sweep = s.StalledGeneratingArtefacts(
        FakeTx(),
        repo,
        events,
        AppendAuditEntry(chain),
        SERVICE_ACCOUNT,
        stalled_seconds=900,
        **common(k),
    )
    out = await sweep.run()
    assert out.tenants == 2 and out.affected == 3 and len(events.events) == 3
    assert {e.tenant_id for e in events.events} == {TENANT, OTHER}
    assert k["directory"].asked[0][1] == NOW - timedelta(seconds=900)
    # each tenant's artefact was processed with that tenant bound
    assert k["scope"].bound == [TENANT, OTHER]


# --- the small ones -----------------------------------------------------------------------------
async def test_idempotency_keys_are_cleared_past_the_ttl_per_tenant() -> None:
    k = kit(TENANT, OTHER)
    repo = Repo(k["scope"])
    out = await s.ClearIdempotencyKeys(FakeTx(), repo, ttl_seconds=3600, **common(k)).run()
    assert out.affected == 6 and [t for t, _ in repo.cleared] == [TENANT, OTHER]
    assert {b for _, b in repo.cleared} == {NOW - timedelta(hours=1)}


async def test_orphan_retrieval_sets_are_reclaimed_in_batches_until_a_short_one() -> None:
    k = kit(TENANT)
    repo = Repo(k["scope"])
    repo.set_batches = [500, 500, 3]
    out = await s.ReclaimOrphanRetrievalSets(FakeTx(), repo, min_age_days=30, **common(k)).run()
    assert out.affected == 1003 and repo.set_batches == []
    assert k["directory"].asked[0][1] == NOW - timedelta(days=30)


async def test_checkpoints_use_their_own_age_floor() -> None:
    k = kit(TENANT)
    repo = Repo(k["scope"])
    out = await s.SweepGraphCheckpoints(FakeTx(), repo, max_age_hours=24, **common(k)).run()
    assert out.affected == 1 and repo.checkpoints == [NOW - timedelta(hours=24)]


async def test_one_failing_tenant_is_counted_and_never_stops_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = RecordingLog()
    monkeypatch.setattr(s, "log", rec)
    k = kit(TENANT, OTHER)
    repo = Repo(k["scope"])
    repo.boom = {TENANT}
    out = await s.ClearIdempotencyKeys(FakeTx(), repo, ttl_seconds=60, **common(k)).run()
    assert out.failed_tenants == 1 and out.affected == 3 and not out.ok
    [failure] = rec.find("sweep_failed_for_tenant", "error")
    assert failure["tenant_id"] == str(TENANT)


# --- audit chain verifier -----------------------------------------------------------------------
async def chain_of(tenant: UUID, n: int) -> list[AuditEntry]:
    repo, out = FakeAuditRepo(), []
    for i in range(n):
        draft = AuditEntryDraft(
            tenant,
            NOW,
            "llm.generation.completed",
            "create",
            AuditActorType.SERVICE_ACCOUNT,
            SERVICE_ACCOUNT,
            uuid4(),
            "x",
            f"evt-{i}",
            metadata={"i": i},
        )
        e = await repo.append(None, draft)
        assert e is not None
        out.append(e)
    return out


class Chains:
    def __init__(self, scope: Scope, chains: dict[UUID, list[AuditEntry]]) -> None:
        self.scope, self.chains = scope, chains

    async def append(self, tx: Any, draft: Any) -> Any:
        raise AssertionError("the verifier never writes")

    async def list_chain(self, tx: Any, tenant_id: UUID, *, after_seq: int = 0) -> list[AuditEntry]:
        assert self.scope.current == tenant_id
        return [e for e in self.chains[tenant_id] if e.seq > after_seq]


async def test_the_verifier_is_quiet_on_an_intact_chain_and_alerts_on_the_first_break(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC-2 / AC-3: a flipped hash and a deleted entry are both breaks; it pages, never repairs."""
    good, bad_hash, gap = (
        await chain_of(TENANT, 4),
        await chain_of(OTHER, 4),
        await chain_of(uuid4(), 4),
    )
    bad_hash[2] = replace(bad_hash[2], payload_hash=b"\x00" * 32)
    del gap[1]
    rec = RecordingLog()
    monkeypatch.setattr(s, "log", rec)
    k = kit(TENANT, OTHER, gap[0].draft.tenant_id)
    chains = Chains(k["scope"], {TENANT: good, OTHER: bad_hash, gap[0].draft.tenant_id: gap})
    out = await s.VerifyAuditChains(FakeTx(), chains, **common(k)).run()  # type: ignore[arg-type]
    assert len(out.alerts) == 2 and not out.ok and "seq 3" in out.alerts[0]
    assert "seq 3" in out.alerts[1]  # the gap shows at the first entry after the deleted one
    alerts = rec.find("ALERT audit_chain_break", "error")
    assert [a["seq"] for a in alerts] == [3, 3]
    assert {a["tenant_id"] for a in alerts} == {str(OTHER), str(gap[0].draft.tenant_id)}
    # a second run does not accumulate the first run's alerts
    k2 = kit(TENANT)
    sweep = s.VerifyAuditChains(FakeTx(), Chains(k2["scope"], {TENANT: good}), **common(k2))  # type: ignore[arg-type]
    clean = await sweep.run()
    assert clean.ok and clean.alerts == ()


# --- outbox and ledger --------------------------------------------------------------------------
class Pruner:
    def __init__(self, *batches: int) -> None:
        self.batches, self.calls = list(batches), []

    async def prune_published(self, older_than: timedelta, limit: int) -> int:
        self.calls.append((older_than, limit))
        return self.batches.pop(0) if self.batches else 0


async def test_published_outbox_rows_are_pruned_in_both_databases_and_dead_letters_are_not() -> (
    None
):
    corpus, generation = Pruner(1000, 4), Pruner(0)
    out = await s.PrunePublishedOutbox(
        {"corpus": corpus, "generation": generation}, older_than_days=7
    ).run()
    assert out.affected == 1004 and corpus.calls[0] == (timedelta(days=7), 1000)
    assert len(corpus.calls) == 2 and len(generation.calls) == 1


class Ledger:
    def __init__(self) -> None:
        self.retention: timedelta | None = None

    async def prune(self, retention: timedelta, batch: int = 0) -> int:
        self.retention = retention
        return 2


async def test_destructive_consumers_keep_their_ledger_rows_longer_evt_16() -> None:
    from rag.application.events.contracts import DESTRUCTIVE_CONSUMERS

    ledgers = {
        n: Ledger() for n in ("purge_projection", "pack_invalidation", "membership", "quota_resume")
    }
    out = await s.PruneProcessedEvents(
        ledgers, DESTRUCTIVE_CONSUMERS, ordinary_days=8, destructive_days=90
    ).run()
    assert out.affected == 8
    assert ledgers["pack_invalidation"].retention == timedelta(days=8)
    assert ledgers["quota_resume"].retention == timedelta(days=8)
    assert ledgers["purge_projection"].retention == timedelta(days=90)
    assert ledgers["membership"].retention == timedelta(days=90)


# --- tenant purge, phase two --------------------------------------------------------------------
def purge_world(
    changed_at: datetime,
) -> tuple[s.PurgeDueTenants, World, FakePurgeRepo, FakeStore, dict[str, Any]]:
    k = kit(TENANT)
    k["clock"] = lambda: LATER
    w = World()
    col = w.add_collection(status=CollectionStatus.PURGING)
    reference = w.add_collection(status=CollectionStatus.ACTIVE, tenant_id=OTHER, tender_id=uuid4())
    assert reference.id in w.state.collections
    w.state.lifecycle[TENANT] = TenantLifecycle(TENANT, TenantState.PURGED, changed_at, "x")
    repo = FakePurgeRepo(
        [
            make_artefact(),
            make_artefact(
                tender_id=None,
                kind=ArtefactKind.ANSWER,
            ),
        ]
    )
    store, chain = FakeStore(), FakeAuditRepo()
    purge = PurgeArtefacts(FakeTx(), repo, AppendAuditEntry(chain), store, FixedClock())
    sweep = s.PurgeDueTenants(
        w.repos,
        w.tx,
        purge,
        PurgeTenantCorpus(w.tx, w.repos, soak_days=7, clock=lambda: LATER),
        SERVICE_ACCOUNT,
        soak_days=7,
        **common(k),
    )
    assert col.id in w.state.collections
    return sweep, w, repo, store, k


async def test_tenant_purge_phase_two_deletes_after_the_soak_and_keeps_the_lifecycle_row() -> None:
    sweep, w, repo, store, k = purge_world(NOW)  # 30 days ago > 7
    out = await sweep.run()
    assert out.affected == 1 and repo.artefacts == [] and store.deleted == [(TENANT, None)]
    assert [c.tenant_id for c in w.state.collections.values()] == [OTHER]  # the tenant's rows only
    assert w.state.lifecycle[TENANT].purged  # permanent (TL-1)
    assert k["directory"].asked[0][1] == LATER - timedelta(days=7)


async def test_tenant_purge_waits_out_the_soak() -> None:
    sweep, w, repo, store, _ = purge_world(LATER - timedelta(days=2))
    out = await sweep.run()
    assert out.affected == 0 and len(repo.artefacts) == 2 and len(w.state.collections) == 2


async def test_a_failed_artefact_purge_leaves_the_corpus_rows_for_the_next_run() -> None:
    """Generation first; the lifecycle row stays due, so both halves retry together."""
    sweep, w, repo, store, _ = purge_world(NOW)

    async def boom(*a: Any, **kw: Any) -> None:
        raise RuntimeError("llm_generation down")

    repo.delete_artefact_trees = boom  # type: ignore[method-assign]
    out = await sweep.run()
    assert out.failed_tenants == 1 and len(w.state.collections) == 2


# --- stalled promotions -------------------------------------------------------------------------
async def test_a_promotion_that_never_heard_from_ingestion_moves_to_migration_failed() -> None:
    k = kit(TENANT)
    k["clock"] = lambda: LATER
    w = World()
    source = w.add_collection(status=CollectionStatus.ACTIVE)
    target = w.add_collection(
        restricted=True,
        promoted_from=source.id,
        status=CollectionStatus.PROVISIONING,
        tender_id=uuid4(),
    )
    fresh = w.add_collection(restricted=True, promoted_from=source.id, tender_id=uuid4())
    fresh = replace(
        fresh, created_at=LATER - timedelta(hours=1), updated_at=LATER - timedelta(hours=1)
    )
    w.state.collections[fresh.id] = fresh
    sweep = s.StalledPromotions(w.tx, w.repos, w.events, timeout_seconds=86400, **common(k))
    out = await sweep.run()
    assert out.affected == 1
    assert w.state.collections[target.id].status is CollectionStatus.MIGRATION_FAILED
    assert w.state.collections[fresh.id].status is CollectionStatus.PROVISIONING
    assert w.state.collections[source.id].status is CollectionStatus.ACTIVE  # keeps serving
    [event] = w.state.events("CollectionStatusChanged")
    assert event.payload["reason"] == "migration_failed"


# --- the runner's plumbing ----------------------------------------------------------------------
def test_directory_has_a_query_for_every_per_tenant_sweep() -> None:
    from rag.infrastructure.sweeps.directory import _CORPUS, _GENERATION
    from rag.infrastructure.sweeps.runner import CORPUS_SWEEPS, NAMES

    per_tenant = set(NAMES) - {
        s.OUTBOX,
        s.PROCESSED_EVENTS,
        s.ORPHAN_OBJECTS,
    }  # the bucket lists its own
    assert per_tenant == set(_GENERATION) | set(_CORPUS) and set(_CORPUS) == CORPUS_SWEEPS


def test_lock_key_is_stable_distinct_and_a_signed_bigint() -> None:
    from rag.infrastructure.sweeps.runner import NAMES, lock_key

    keys = {n: lock_key(n) for n in NAMES}
    assert len(set(keys.values())) == len(NAMES) and keys == {n: lock_key(n) for n in NAMES}
    assert all(-(2**63) <= k < 2**63 for k in keys.values())


async def test_a_run_that_cannot_take_the_lock_skips_and_the_holder_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from rag.infrastructure.sweeps import runner

    class Conn:
        def __init__(self, free: bool) -> None:
            self.free, self.sql = free, []

        async def fetchval(self, sql: str, key: int) -> bool:
            self.sql.append(sql)
            return self.free

    async def fake_run_in_tx(pool: Any, fn: Any) -> Any:
        return await fn(pool)

    monkeypatch.setattr(runner, "run_in_tx", fake_run_in_tx)

    class Swept:
        ran = False

        async def run(self) -> s.SweepOutcome:
            Swept.ran = True
            return s.SweepOutcome("x", affected=1)

    held = await runner.run_exclusive(Conn(False), "x", Swept())  # type: ignore[arg-type]
    assert held.skipped and not Swept.ran
    free_conn = Conn(True)
    assert (await runner.run_exclusive(free_conn, "x", Swept())).affected == 1  # type: ignore[arg-type]
    assert "pg_try_advisory_xact_lock" in free_conn.sql[0]  # transaction-scoped: PgBouncer-safe


async def test_the_cli_rejects_an_unknown_sweep_and_the_runner_requires_enumeration_dsns() -> None:
    from rag.infrastructure.config import Settings
    from rag.infrastructure.sweeps.__main__ import main
    from rag.infrastructure.sweeps.runner import open_pools

    assert await main(["nope"]) == 64
    with pytest.raises(RuntimeError, match="rag_sweeper"):
        await open_pools(Settings())  # without them a tenant list silently comes back empty
    with pytest.raises(RuntimeError, match="at least 2"):
        await open_pools(
            Settings(
                corpus_sweep_database_url="postgresql://sweeper@h/llm_corpus",
                generation_sweep_database_url="postgresql://sweeper@h/llm_generation",
                sweep_pool_max_conns=1,
            )
        )
