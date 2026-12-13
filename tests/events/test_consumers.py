"""The six SQS consumers over eventcommon's mock transport: tenant binding, idempotent
redelivery, unknown types, poison -> DLQ."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from eventcommon.codec import GlueDecodeCodec
from eventcommon.mock import MockConsumer, MockDLQPublisher
from pgcommon import guc_set_from_context
from tests.support_corpus import OTHER_TENANT, TENANT, TENDER
from tests.support_events import Bench, FakeLedger, FakeRuns, envelope, view
from tests.support_generation import make_artefact as _make_artefact
from tests.support_logs import RecordingLog

from rag.application.events import contracts as c
from rag.application.events.ports import SuspendedRun
from rag.domain.corpus.collection import PLATFORM
from rag.domain.shared.enums import ArtefactArchiveState, ArtefactKind, CollectionStatus
from rag.infrastructure.events import consumers as h
from rag.infrastructure.persistence.pools import request_guc_provider


def at(minute: int = 0) -> dict[str, str]:
    """IAM's ``changed_at`` (required on ``TenantStateChanged``), ``minute`` after 10:00 UTC."""
    return {"changed_at": f"2026-12-01T10:{minute:02d}:00Z"}


AT = at()


def make_artefact(**kw: Any) -> Any:
    """An artefact of the corpus tests' tender."""
    return _make_artefact(**{"tender_id": TENDER, **kw})


class Rig:
    """One consumer wired to a mock queue and a mock DLQ."""

    def __init__(
        self, bench: Bench, factory: Callable[[h.ConsumerServices, Any], h.Handler]
    ) -> None:
        self.bench = bench
        self.ledger = FakeLedger()
        self.dlq = MockDLQPublisher("dlq")
        self.queue = MockConsumer(queue_url="q")
        self.queue.set_handler(h.poison_safe(factory(bench.services, self.ledger), self.dlq))

    async def send(self, env: Any) -> None:
        await self.queue.inject(env)


def purge_payload(collection: UUID, document: UUID, version: int = 1) -> dict[str, Any]:
    return {
        "document_id": str(document),
        "document_version": version,
        "collection_id": str(collection),
    }


# --- tenant_state ---------------------------------------------------------------------------
async def test_suspension_freezes_and_a_redelivery_is_a_noop() -> None:
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.tenant_state)
    env = envelope(
        c.TENANT_STATE_CHANGED, {**AT, "status": "suspended", "cause": "TenantSuspended"}
    )
    await rig.send(env)
    assert bench.world.state.collections[col.id].status is CollectionStatus.FROZEN
    assert len(bench.world.state.events("CollectionStatusChanged")) == 1
    await rig.send(env)  # same envelope id: ledgered, so nothing runs
    assert len(bench.world.state.events("CollectionStatusChanged")) == 1
    assert uuid_of(env) in rig.ledger.done and rig.dlq.sent == []


def uuid_of(env: Any) -> UUID:
    return UUID(env.id)


async def test_offboarded_and_past_due_change_nothing() -> None:
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.tenant_state)
    for status in ("offboarded", "past_due", "cancelled", "something_new"):
        await rig.send(envelope(c.TENANT_STATE_CHANGED, {**AT, "status": status}))
    assert bench.world.state.collections[col.id].status is CollectionStatus.ACTIVE


@pytest.mark.parametrize("status", ["suspended", "trial_expired"])
async def test_a_freeze_pauses_the_runs_before_the_collections_freeze(status: str) -> None:
    """Rev 2.160: a section that re-resolves in between must find its run already paused."""
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.tenant_state)
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**AT, "status": status}))
    assert bench.pause.calls == [["active"]]  # the collection was still active when the runs paused
    assert bench.world.state.collections[col.id].status is CollectionStatus.FROZEN
    assert bench.resume.calls == []


@pytest.mark.parametrize("status", ["active", "trial"])
async def test_a_reactivation_resumes_the_runs_after_the_collections_are_served_again(
    status: str,
) -> None:
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.tenant_state)
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**AT, "status": "suspended"}))
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**AT, "status": status}))
    assert bench.world.state.collections[col.id].status is CollectionStatus.ACTIVE
    assert bench.resume.calls == [["active"]]  # the collection was served again when they resumed
    assert len(bench.pause.calls) == 1


async def test_a_status_that_changes_nothing_touches_no_run() -> None:
    bench = Bench()
    bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.tenant_state)
    for status in ("offboarded", "past_due", "cancelled", "something_new"):
        await rig.send(envelope(c.TENANT_STATE_CHANGED, {**AT, "status": status}))
    assert bench.pause.calls == [] and bench.resume.calls == []


async def test_if_the_runs_cannot_be_paused_the_collections_do_not_freeze_and_it_retries() -> None:
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    bench.pause.error = ConnectionError("generation store down")
    rig = Rig(bench, h.tenant_state)
    env = envelope(c.TENANT_STATE_CHANGED, {**AT, "status": "suspended"})
    with pytest.raises(ConnectionError):
        await rig.send(env)
    assert bench.world.state.collections[col.id].status is CollectionStatus.ACTIVE
    assert uuid_of(env) not in rig.ledger.done  # not ledgered, so the redelivery runs it again
    bench.pause.error = None
    await rig.send(env)
    assert bench.world.state.collections[col.id].status is CollectionStatus.FROZEN


async def test_if_the_runs_cannot_be_resumed_the_message_retries_after_the_collections_serve() -> (
    None
):
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.tenant_state)
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**AT, "status": "suspended"}))
    bench.resume.error = RuntimeError("no workflow engine")
    env = envelope(c.TENANT_STATE_CHANGED, {**AT, "status": "active"})
    with pytest.raises(RuntimeError):
        await rig.send(env)
    assert bench.world.state.collections[col.id].status is CollectionStatus.ACTIVE
    assert uuid_of(env) not in rig.ledger.done
    bench.resume.error = None
    await rig.send(env)  # the redelivery finds the collections served and resumes the runs
    assert uuid_of(env) in rig.ledger.done and len(bench.resume.calls) == 1


# --- tenant_state: IAM's queues are not ordered, so changed_at orders the deliveries (OQ-121) ----
async def test_a_late_suspension_after_a_newer_reactivation_changes_nothing() -> None:
    """ADV-9: suspended 10:00, active 10:05, then a late suspended 10:02: still served."""
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.tenant_state)
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**at(0), "status": "suspended"}))
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**at(5), "status": "active"}))
    pauses, resumes = len(bench.pause.calls), len(bench.resume.calls)
    late = envelope(c.TENANT_STATE_CHANGED, {**at(2), "status": "suspended"})
    await rig.send(late)
    assert bench.world.state.collections[col.id].status is CollectionStatus.ACTIVE
    assert (len(bench.pause.calls), len(bench.resume.calls)) == (pauses, resumes)  # no run touched
    assert uuid_of(late) in rig.ledger.done and rig.dlq.sent == []  # acked, not retried or parked


async def test_a_late_reactivation_after_a_newer_suspension_leaves_the_tenant_frozen() -> None:
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.tenant_state)
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**at(5), "status": "suspended"}))
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**at(2), "status": "active"}))
    assert bench.world.state.collections[col.id].status is CollectionStatus.FROZEN
    assert bench.resume.calls == []  # the runs the newer freeze paused stay paused


async def test_adv9_a_replay_after_its_ledger_entry_is_gone_is_not_executed() -> None:
    """ADV-9, EVT-16: the ledger no longer holds the event, and the watermark still refuses it."""
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.tenant_state)
    old = envelope(c.TENANT_STATE_CHANGED, {**at(0), "status": "suspended"})
    await rig.send(old)
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**at(5), "status": "active"}))
    pauses = len(bench.pause.calls)
    rig.ledger.done.clear()  # the entry aged out: replay protection by the ledger alone is gone
    await rig.send(old)  # the broker delivers the same message again
    assert bench.world.state.collections[col.id].status is CollectionStatus.ACTIVE
    assert len(bench.pause.calls) == pauses and rig.dlq.sent == []


async def test_two_deliveries_with_the_same_changed_at_are_both_applied() -> None:
    """Two of IAM's watermark classes can share a value; the later arrival is not the older one."""
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.tenant_state)
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**at(3), "status": "suspended"}))
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**at(3), "status": "active"}))
    assert bench.world.state.collections[col.id].status is CollectionStatus.ACTIVE
    assert len(bench.resume.calls) == 1


async def test_a_status_that_changes_nothing_here_does_not_make_an_older_restore_stale() -> None:
    """suspended(10:00), past_due(10:09), then active(10:05): IAM's state was active at 10:05."""
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.tenant_state)
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**at(0), "status": "suspended"}))
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**at(9), "status": "past_due"}))
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**at(5), "status": "active"}))
    assert bench.world.state.collections[col.id].status is CollectionStatus.ACTIVE


async def test_a_delivery_without_changed_at_is_poison() -> None:
    bench = Bench()
    bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.tenant_state)
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {"status": "suspended"}))
    assert len(rig.dlq.sent) == 1 and "changed_at" in rig.dlq.sent[0].reason
    assert bench.pause.calls == []


async def test_a_changed_at_without_an_offset_is_poison() -> None:
    """It cannot be ordered against IAM's UTC times, and comparing it would raise."""
    bench = Bench()
    rig = Rig(bench, h.tenant_state)
    payload = {"status": "suspended", "changed_at": "2026-12-01T10:00:00"}
    await rig.send(envelope(c.TENANT_STATE_CHANGED, payload))
    assert len(rig.dlq.sent) == 1 and "timezone" in rig.dlq.sent[0].reason
    assert bench.pause.calls == []


async def test_a_dropped_delivery_is_logged_with_ids_and_times_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bench = Bench()
    rig = Rig(bench, h.tenant_state)
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**at(5), "status": "active"}))
    log = RecordingLog()
    monkeypatch.setattr(h, "log", log)
    late = envelope(c.TENANT_STATE_CHANGED, {**at(2), "status": "suspended", "cause": "secret"})
    await rig.send(late)
    [(level, _, fields)] = [r for r in log.records if r[1] == "tenant_state_stale_dropped"]
    assert level == "warning" and fields == {
        "tenant_id": str(TENANT),
        "event_id": str(late.id),
        "status": "suspended",
        "changed_at": "2026-12-01T10:02:00+00:00",
    }


async def test_a_freeze_overtaken_by_a_newer_restore_after_its_runs_paused_resumes_them() -> None:
    """The race: the freeze passed the staleness check, then a newer restore applied before it."""
    from dataclasses import replace

    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    inner = bench.services.pause_runs

    class Overtaken:
        async def execute(self) -> int:
            paused = await inner.execute()
            # the newer restore lands between this freeze's check and its transaction
            await bench.services.apply_tenant_state.execute(
                TENANT, "active", None, datetime(2026, 12, 1, 10, 5, tzinfo=UTC)
            )
            return paused

    bench.services = replace(bench.services, pause_runs=Overtaken())  # type: ignore[arg-type]
    rig = Rig(bench, h.tenant_state)
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**at(2), "status": "suspended"}))
    assert bench.world.state.collections[col.id].status is CollectionStatus.ACTIVE
    assert (
        len(bench.resume.calls) == 1
    )  # nothing froze the tenant, so nothing keeps its runs paused


async def test_a_freeze_overtaken_by_a_newer_freeze_does_not_resume_the_runs() -> None:
    """If the newer change is itself a freeze, the runs it paused must stay paused."""
    from dataclasses import replace

    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    inner = bench.services.pause_runs

    class Overtaken:
        async def execute(self) -> int:
            paused = await inner.execute()
            await bench.services.apply_tenant_state.execute(
                TENANT, "trial_expired", None, datetime(2026, 12, 1, 10, 5, tzinfo=UTC)
            )
            return paused

    bench.services = replace(bench.services, pause_runs=Overtaken())  # type: ignore[arg-type]
    rig = Rig(bench, h.tenant_state)
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**at(2), "status": "suspended"}))
    assert bench.world.state.collections[col.id].status is CollectionStatus.FROZEN
    assert bench.resume.calls == []


# --- tenant binding -------------------------------------------------------------------------
async def test_the_events_tenant_is_bound_around_the_use_case() -> None:
    """The pool provider (outside a request) must yield the validated envelope tenant."""
    seen: list[Any] = []
    bench = Bench()
    original = bench.services.apply_tenant_state

    class Spy:
        async def is_stale(self, *a: Any) -> bool:
            return await original.is_stale(*a)

        async def execute(self, tenant: UUID, status: str, *rest: Any) -> Any:
            seen.append((tenant, guc_set_from_context(), request_guc_provider()))
            return await original.execute(tenant, status, *rest)

    from dataclasses import replace

    bench.services = replace(bench.services, apply_tenant_state=Spy())  # type: ignore[arg-type]
    rig = Rig(bench, h.tenant_state)
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**AT, "status": "active"}))
    [(tenant, ctx, provided)] = seen
    assert tenant == TENANT and ctx.tenant_id == str(TENANT) and provided == ctx
    assert request_guc_provider() is None  # and the binding does not leak past the handler


@pytest.mark.parametrize("tenant", ["system", "not-a-uuid"])
async def test_a_tenant_that_is_not_a_uuid_is_poison(tenant: str) -> None:
    """LD-19: ``'system'`` would crash every ``::uuid`` policy."""
    bench = Bench()
    rig = Rig(bench, h.tenant_state)
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**AT, "status": "suspended"}, tenant=tenant))
    assert len(rig.dlq.sent) == 1 and "uuid" in rig.dlq.sent[0].reason
    assert rig.ledger.done == set()


async def test_a_payload_tenant_that_disagrees_with_the_envelope_is_poison() -> None:
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.tenant_state)
    await rig.send(
        envelope(
            c.TENANT_STATE_CHANGED, {**AT, "status": "suspended", "tenant_id": str(OTHER_TENANT)}
        )
    )
    assert len(rig.dlq.sent) == 1
    assert bench.world.state.collections[col.id].status is CollectionStatus.ACTIVE


# --- unknown, malformed ---------------------------------------------------------------------
async def test_an_unknown_type_is_acked_and_logged_not_dead_lettered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = RecordingLog()
    monkeypatch.setattr(h, "log", rec)
    rig = Rig(Bench(), h.tenant_state)
    await rig.send(envelope("TenantSomethingElse", {"x": 1}))
    assert rig.dlq.sent == []
    [fields] = rec.find("ignoring_event_type_on_queue", "info")
    assert fields["event_type"] == "TenantSomethingElse"


async def test_a_payload_missing_a_field_goes_straight_to_the_dlq_with_the_original_body() -> None:
    rig = Rig(Bench(), h.tenant_state)
    env = envelope(c.TENANT_STATE_CHANGED, {"cause": "no status"})
    await rig.send(env)
    [sent] = rig.dlq.sent
    assert env.id.encode() in sent.body and sent.reason.startswith("poison")
    assert rig.ledger.done == set()


async def test_a_transient_failure_propagates_so_sqs_redelivers() -> None:
    bench = Bench()
    rig = Rig(bench, h.tenant_state)

    class Down:
        async def is_stale(self, *a: Any) -> bool:
            return False

        async def execute(self, *a: Any) -> None:
            raise ConnectionError("llm_corpus unreachable")

    from dataclasses import replace

    bench.services = replace(bench.services, apply_tenant_state=Down())  # type: ignore[arg-type]
    rig.queue.set_handler(h.poison_safe(h.tenant_state(bench.services, rig.ledger), rig.dlq))  # type: ignore[arg-type]
    with pytest.raises(ConnectionError):
        await rig.send(envelope(c.TENANT_STATE_CHANGED, {**AT, "status": "suspended"}))
    assert rig.dlq.sent == [] and rig.ledger.done == set()


# --- tenant_offboarding ---------------------------------------------------------------------
async def test_offboarding_is_phase_one_only_and_alerts(monkeypatch: pytest.MonkeyPatch) -> None:
    """EVT-15: collections to purging, lifecycle purged; nothing deleted, nothing in S3 touched."""
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    artefact = make_artefact()
    bench.artefacts.append(artefact)
    rec = RecordingLog()
    monkeypatch.setattr(h, "log", rec)
    rig = Rig(bench, h.tenant_offboarding)
    await rig.send(envelope(c.TENANT_MEMBERSHIPS_PURGED, {"actor_id": "iam"}))
    assert bench.world.state.collections[col.id].status is CollectionStatus.PURGING
    assert bench.world.state.lifecycle[TENANT].purged
    assert bench.purge_repo.artefacts == [artefact] and bench.store.deleted == []
    [alert] = rec.find("ALERT tenant_offboarding_phase_one_applied", "error")
    assert alert["tenant_id"] == str(TENANT)


# --- membership (one IAM queue, two event types) ---------------------------------------------
async def test_the_one_iam_queue_routes_each_event_type_to_its_handler() -> None:
    """CD-44: ``membership-rag-q`` carries both; the type decides, the ledger name is shared."""
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.membership)
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**AT, "status": "suspended", "cause": "x"}))
    assert bench.world.state.collections[col.id].status is CollectionStatus.FROZEN
    await rig.send(envelope(c.TENANT_MEMBERSHIPS_PURGED, {"actor_id": "iam"}))
    assert bench.world.state.collections[col.id].status is CollectionStatus.PURGING
    assert bench.world.state.lifecycle[TENANT].purged and rig.dlq.sent == []


USER_ID = UUID("0a3f0000-0000-7000-8000-0000000000b1")


def revoked(user: object = USER_ID, tenant: UUID = TENANT, **extra: Any) -> Any:
    return envelope(c.MEMBERSHIP_REVOKED, {"user_id": str(user), **extra}, tenant)


async def test_a_revoked_member_drops_the_tenants_scopes_and_the_users_context() -> None:
    """Eviction of this service's own caches: IAM's I-8 cache is IAM's and is not touched."""
    bench = Bench()
    rig = Rig(bench, h.membership)
    await rig.send(revoked(actor_id="00000000-0000-0000-0000-000000000001"))
    assert bench.members.user_entries == [(TENANT, USER_ID)]
    assert bench.members.scope_drops == [TENANT]
    assert rig.dlq.sent == [] and rig.ledger.done  # ledgered under the queue's one name


async def test_a_revocation_changes_no_collection_no_run_and_no_row() -> None:
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    before = dict(bench.world.state.collections)
    rig = Rig(bench, h.membership)
    await rig.send(revoked())
    assert bench.world.state.collections == before and col.id in before
    assert bench.world.state.lifecycle == {} and bench.world.state.outbox == []
    assert bench.runs.resumed == [] and bench.pause.calls == [] and bench.resume.calls == []


async def test_a_redelivered_revocation_is_a_noop() -> None:
    bench = Bench()
    rig = Rig(bench, h.membership)
    env = revoked()
    await rig.send(env)
    await rig.send(env)
    assert bench.members.scope_drops == [TENANT]  # the ledger stopped the second


async def test_a_failing_user_context_cache_does_not_fail_the_message_or_skip_the_scopes() -> None:
    """The entry expires in 300 s anyway; the scope drop matters more, so it still runs."""
    bench = Bench()
    bench.members.fail_user_context = True
    rig = Rig(bench, h.membership)
    await rig.send(revoked())
    assert bench.members.scope_drops == [TENANT] and rig.dlq.sent == []


@pytest.mark.parametrize(
    "env",
    [
        envelope(c.MEMBERSHIP_REVOKED, {"user_id": "not-a-uuid"}),
        envelope(c.MEMBERSHIP_REVOKED, {}),
        envelope(c.MEMBERSHIP_REVOKED, {"user_id": str(USER_ID), "tenant_id": str(uuid4())}),
        envelope(c.MEMBERSHIP_REVOKED, {"user_id": str(USER_ID)}, tenant="system"),
    ],
    ids=["bad user id", "no user id", "forged tenant", "system tenant"],
)
async def test_a_revocation_that_can_never_succeed_is_dead_lettered_and_evicts_nothing(
    env: Any,
) -> None:
    bench = Bench()
    rig = Rig(bench, h.membership)
    await rig.send(env)
    assert len(rig.dlq.sent) == 1
    assert bench.members.user_entries == [] and bench.members.scope_drops == []


async def test_the_other_membership_types_still_reach_their_handlers_beside_it() -> None:
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.membership)
    await rig.send(revoked())
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**AT, "status": "suspended"}))
    assert bench.world.state.collections[col.id].status is CollectionStatus.FROZEN
    assert bench.members.scope_drops == [
        TENANT
    ]  # the revocation's alone: a freeze evicts none here


# --- tender_lifecycle -----------------------------------------------------------------------
async def test_tender_restricted_promotes_once() -> None:
    bench = Bench()
    bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.tender_lifecycle)
    env = envelope(c.TENDER_RESTRICTED, {"tender_id": str(TENDER)})
    await rig.send(env)
    await rig.send(env)
    assert len(bench.world.state.events("CollectionPromoted")) == 1


async def test_tender_purged_moves_the_collection_and_deletes_the_artefacts() -> None:
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    mine, other = make_artefact(), make_artefact(tender_id=uuid4())
    bench.artefacts.extend([mine, other])
    rig = Rig(bench, h.tender_lifecycle)
    await rig.send(envelope(c.TENDER_PURGED, {"tender_id": str(TENDER)}))
    assert bench.world.state.collections[col.id].status is CollectionStatus.PURGING
    assert [a.id for a in bench.purge_repo.artefacts] == [other.id]
    assert [e.draft.entry_type for e in bench.chain.entries] == ["llm.artefact.purged"]
    assert bench.store.deleted == [(TENANT, mine.id)]


@pytest.mark.parametrize("outcome", sorted(c.TENDER_TERMINAL_TYPES))
async def test_a_terminal_outcome_archives_and_the_first_one_wins(outcome: str) -> None:
    """ART-7 / COL-14: closed once, artefacts archived once, a later outcome changes nothing."""
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    art, free = make_artefact(), make_artefact(tender_id=None, kind=ArtefactKind.ANSWER)
    bench.artefacts.extend([art, free])
    rig = Rig(bench, h.tender_lifecycle)
    await rig.send(envelope(outcome, {"tender_id": str(TENDER)}))
    closed_at = bench.world.state.collections[col.id].tender_closed_at
    assert closed_at is not None
    assert art.archive_state is ArtefactArchiveState.ARCHIVED
    assert free.archive_state is ArtefactArchiveState.LIVE  # ART-8
    [entry] = bench.chain.entries
    assert (entry.draft.entry_type, entry.draft.artefact_id) == ("llm.artefact.archived", art.id)
    await rig.send(envelope("TenderLost", {"tender_id": str(TENDER)}))
    assert len(bench.chain.entries) == 1
    assert bench.world.state.collections[col.id].tender_closed_at == closed_at
    assert bench.artefacts == [art, free]  # archived, never deleted


async def test_other_tender_types_are_ignored() -> None:
    rig = Rig(Bench(), h.tender_lifecycle)
    await rig.send(envelope("TenderReceived", {"tender_id": str(TENDER)}))
    await rig.send(envelope("TenderWon", {"tender_id": str(TENDER)}))  # Contracted follows it
    assert rig.dlq.sent == []


# --- TenderDepartmentsChanged ---------------------------------------------------------------
D1, D2, D3 = (UUID(int=n) for n in (101, 102, 103))


def departments_env(
    version: object, *pairs: tuple[UUID, str], tender: UUID = TENDER, tenant: UUID = TENANT
) -> Any:
    body = [{"department_id": str(d), "relation": r} for d, r in pairs]
    return envelope(
        c.TENDER_DEPARTMENTS_CHANGED,
        {"tender_id": str(tender), "version": version, "departments": body},
        tenant,
    )


def held(bench: Bench, tender: UUID = TENDER, tenant: UUID = TENANT) -> Any:
    return bench.world.state.departments.get((tenant, tender))


async def test_working_and_shared_departments_are_stored_apart() -> None:
    bench = Bench()
    rig = Rig(bench, h.tender_lifecycle)
    await rig.send(departments_env(1, (D1, "working"), (D2, "shared"), (D1, "shared")))
    assert held(bench) == (1, (D1,))
    assert bench.world.state.shared_departments[(TENANT, TENDER)] == (D2,)  # D1 counts as working
    assert rig.dlq.sent == []


async def test_chain_seq_from_tender_v015_is_tolerated_and_version_still_decides() -> None:
    """Tender HLD v0.15 adds ``chain_seq``: additive, ``version`` stays the ordering key."""
    bench = Bench()
    rig = Rig(bench, h.tender_lifecycle)
    env = departments_env(4, (D1, "working"))
    env.data["chain_seq"] = 99
    await rig.send(env)
    assert held(bench) == (4, (D1,))
    assert rig.dlq.sent == []


async def test_the_highest_version_wins_and_an_older_or_equal_one_changes_nothing() -> None:
    bench = Bench()
    rig = Rig(bench, h.tender_lifecycle)
    await rig.send(departments_env(5, (D1, "working")))
    await rig.send(departments_env(3, (D2, "working")))  # arrives late
    await rig.send(departments_env(5, (D3, "working")))  # same version, other list
    assert held(bench) == (5, (D1,))
    await rig.send(departments_env(6, (D2, "shared")))
    assert held(bench) == (6, ())
    assert bench.world.state.shared_departments[(TENANT, TENDER)] == (D2,)


async def test_a_redelivery_of_the_same_event_is_a_noop() -> None:
    bench = Bench()
    rig = Rig(bench, h.tender_lifecycle)
    env = departments_env(2, (D1, "working"))
    await rig.send(env)
    await rig.send(env)
    assert held(bench) == (2, (D1,))


async def test_an_empty_list_is_an_answer_that_takes_every_department_away() -> None:
    bench = Bench()
    rig = Rig(bench, h.tender_lifecycle)
    await rig.send(departments_env(1, (D1, "working")))
    await rig.send(departments_env(2))
    assert held(bench) == (2, ())  # a row with no departments, not a missing row


async def test_an_unknown_relation_is_skipped_and_logged_never_dead_lettered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import rag.application.corpus.lifecycle as lifecycle

    log = RecordingLog()
    monkeypatch.setattr(lifecycle, "log", log)
    bench = Bench()
    rig = Rig(bench, h.tender_lifecycle)
    await rig.send(departments_env(1, (D1, "working"), (D2, "observer"), (D3, "shared")))
    assert held(bench) == (1, (D1,))
    assert bench.world.state.shared_departments[(TENANT, TENDER)] == (D3,)
    assert rig.dlq.sent == []
    assert [f["relation"] for f in log.find("tender_department_relation_skipped")] == ["observer"]


async def test_a_late_departments_event_for_a_purged_tenant_stores_nothing() -> None:
    """The tenant is purged and its collections are gone: no collection shows it, the row does."""
    from tests.support_corpus import NOW

    from rag.domain.corpus.tenant_lifecycle import TenantLifecycle, TenantState

    bench = Bench()
    rig = Rig(bench, h.tender_lifecycle)
    bench.world.state.lifecycle[TENANT] = TenantLifecycle(TENANT, TenantState.PURGED, NOW)
    await rig.send(departments_env(1, (D1, "working")))
    assert held(bench) is None and rig.dlq.sent == []


@pytest.mark.parametrize(
    "env",
    [
        departments_env("not-a-number", (D1, "working")),
        departments_env(0, (D1, "working")),
        departments_env(-4, (D1, "working")),
        departments_env(2**63, (D1, "working")),  # beyond the bigint column
        envelope(
            c.TENDER_DEPARTMENTS_CHANGED,
            {"tender_id": str(TENDER), "version": 1, "departments": [{"department_id": "x"}]},
        ),
        envelope(c.TENDER_DEPARTMENTS_CHANGED, {"version": 1, "departments": []}),
        envelope(
            c.TENDER_DEPARTMENTS_CHANGED,
            {"tender_id": str(TENDER), "version": 1, "departments": [], "tenant_id": str(uuid4())},
        ),  # the payload names another tenant than the envelope (EVT-14)
    ],
    ids=[
        "text version",
        "zero",
        "negative",
        "too large",
        "bad department id",
        "no tender",
        "forged tenant",
    ],
)
async def test_a_payload_that_can_never_succeed_is_dead_lettered_and_stores_nothing(
    env: Any,
) -> None:
    bench = Bench()
    rig = Rig(bench, h.tender_lifecycle)
    await rig.send(env)
    assert len(rig.dlq.sent) == 1
    assert bench.world.state.departments == {}


async def test_an_event_naming_the_platform_sentinel_is_dead_lettered_and_acts_on_nothing() -> None:
    """The shared reference rows belong to PLATFORM; no event may bind or act as that tenant."""
    bench = Bench()
    rig = Rig(bench, h.tender_lifecycle)
    body = {"tender_id": str(TENDER), "version": 1}
    await rig.send(envelope(c.TENDER_DEPARTMENTS_CHANGED, body, tenant=PLATFORM))
    assert len(rig.dlq.sent) == 1
    assert bench.world.state.departments == {}


async def test_each_tender_and_each_tenant_has_its_own_list() -> None:
    bench = Bench()
    rig = Rig(bench, h.tender_lifecycle)
    other_tender = uuid4()
    await rig.send(departments_env(1, (D1, "working")))
    await rig.send(departments_env(1, (D2, "working"), tender=other_tender))
    await rig.send(departments_env(9, (D3, "working"), tenant=OTHER_TENANT))
    assert held(bench) == (1, (D1,))
    assert held(bench, other_tender) == (1, (D2,))
    assert held(bench, TENDER, OTHER_TENANT) == (9, (D3,))


async def test_a_late_event_after_a_tender_purge_does_not_bring_its_list_back() -> None:
    bench = Bench()
    bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.tender_lifecycle)
    await rig.send(departments_env(1, (D1, "working")))
    await rig.send(envelope(c.TENDER_PURGED, {"tender_id": str(TENDER)}))
    await rig.send(departments_env(2, (D2, "working")))  # a redelivery of something older
    assert held(bench) is None
    other = uuid4()  # a Tender with no collection yet still takes its list
    await rig.send(departments_env(1, (D3, "working"), tender=other))
    assert held(bench, other) == (1, (D3,))


async def test_a_tender_purge_deletes_its_list_and_only_its_list() -> None:
    bench = Bench()
    bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.tender_lifecycle)
    other_tender = uuid4()
    await rig.send(departments_env(1, (D1, "working")))
    await rig.send(departments_env(1, (D2, "working"), tender=other_tender))
    await rig.send(envelope(c.TENDER_PURGED, {"tender_id": str(TENDER)}))
    assert held(bench) is None
    assert held(bench, other_tender) == (1, (D2,))


async def test_a_late_reactivation_for_a_purged_tenant_resumes_no_run() -> None:
    from tests.support_corpus import NOW

    from rag.domain.corpus.tenant_lifecycle import TenantLifecycle, TenantState

    bench = Bench()
    bench.world.add_collection(status=CollectionStatus.ACTIVE)
    bench.world.state.lifecycle[TENANT] = TenantLifecycle(TENANT, TenantState.PURGED, NOW)
    rig = Rig(bench, h.tenant_state)
    await rig.send(envelope(c.TENANT_STATE_CHANGED, {**AT, "status": "active"}))
    assert bench.resume.calls == []  # the tenant is gone: no run is flipped or signalled


# --- purge_projection -----------------------------------------------------------------------
async def test_document_purge_bumps_the_epoch_then_marks_each_citing_set_once() -> None:
    """§13.4 / EVT-1: epoch first, markers second; the ledger row comes with the markers (PE-1)."""
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    doc = uuid4()
    citing, other = view(col.id, doc), view(col.id, uuid4())
    bench.retrieval.views = {v.retrieval_set.id: v for v in (citing, other)}
    rig = Rig(bench, h.purge_projection)
    env = envelope(c.DOCUMENT_PURGED, purge_payload(col.id, doc))
    await rig.send(env)
    assert bench.world.state.collections[col.id].purge_epoch == 1
    assert bench.cache.evicted == [(TENANT, col.id)]
    [marker] = bench.retrieval.views[citing.retrieval_set.id].purges  # one row per set
    assert len(marker.chunk_ids) == 2 and marker.purged_document_id == doc
    assert bench.retrieval.views[other.retrieval_set.id].purges == ()
    assert uuid_of(env) in rig.ledger.done
    await rig.send(env)  # redelivery: the read-only ledger lookup acks it, no second bump
    assert bench.world.state.collections[col.id].purge_epoch == 1


async def test_a_tx2_failure_leaves_the_bump_and_the_redelivery_completes_the_markers() -> None:
    """PE-2: the ledger row is written in TX-2 only, so TX-1 + failed TX-2 retries safely."""
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    doc = uuid4()
    v = view(col.id, doc)
    bench.retrieval.views = {v.retrieval_set.id: v}
    rig = Rig(bench, h.purge_projection)
    rig.ledger.fail_next_effect = True
    env = envelope(c.DOCUMENT_PURGED, purge_payload(col.id, doc))
    with pytest.raises(RuntimeError):
        await rig.send(env)
    assert bench.world.state.collections[col.id].purge_epoch == 1 and rig.ledger.done == set()
    await rig.send(env)
    assert rig.ledger.done == {uuid_of(env)}
    assert len({p.event_id for p in bench.retrieval.views[v.retrieval_set.id].purges}) == 1


async def test_a_purge_whose_version_cannot_be_stored_is_poison_before_any_write() -> None:
    """RP4-141: 2**31 passed TX-1 (the epoch bump), failed TX-2 on the int column and was retried,
    bumping the epoch on every redelivery."""
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.purge_projection)
    for bad in (2**31, -1):
        await rig.send(envelope(c.DOCUMENT_PURGED, purge_payload(col.id, uuid4(), bad)))
    assert len(rig.dlq.sent) == 2 and all(m.reason.startswith("poison") for m in rig.dlq.sent)
    assert bench.world.state.collections[col.id].purge_epoch == 0 and bench.cache.evicted == []
    assert rig.ledger.done == set()


async def test_an_envelope_id_that_is_not_a_uuid_is_poison_not_a_retry() -> None:
    """RP4-043: UUID(env.id) raised ValueError, which looked transient: three minutes to the DLQ."""
    from dataclasses import replace

    bench = Bench()
    rig = Rig(bench, h.purge_projection)
    env = envelope(c.DOCUMENT_PURGED, purge_payload(uuid4(), uuid4()))
    await rig.send(replace(env, id="not-a-uuid-at-all"))
    [sent] = rig.dlq.sent
    assert sent.reason.startswith("poison") and rig.ledger.done == set()


async def test_a_forged_purge_naming_another_tenants_collection_is_refused() -> None:
    """EVT-14: under the claimed tenant that collection is not visible / not theirs."""
    bench = Bench()
    victim = bench.world.add_collection(status=CollectionStatus.ACTIVE, tenant_id=OTHER_TENANT)
    rig = Rig(bench, h.purge_projection)
    await rig.send(envelope(c.DOCUMENT_PURGED, purge_payload(victim.id, uuid4())))
    assert len(rig.dlq.sent) == 1
    assert bench.world.state.collections[victim.id].purge_epoch == 0
    assert rig.ledger.done == set()


async def test_a_purge_for_a_missing_collection_is_refused_too() -> None:
    rig = Rig(Bench(), h.purge_projection)
    await rig.send(envelope(c.DOCUMENT_PURGED, purge_payload(uuid4(), uuid4())))
    assert len(rig.dlq.sent) == 1


async def test_a_placement_cache_failure_never_fails_the_purge() -> None:
    bench = Bench()
    bench.cache.fail_evict = True
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.purge_projection)
    await rig.send(envelope(c.DOCUMENT_PURGED, purge_payload(col.id, uuid4())))
    assert bench.world.state.collections[col.id].purge_epoch == 1 and rig.dlq.sent == []


# --- visibility_projection / document_events ------------------------------------------------
def visibility_payload(collection: UUID, **extra: Any) -> dict[str, Any]:
    """Ingestion's required fields (schemas/events/document_visibility_changed.json)."""
    return {
        "collection_id": str(collection),
        "document_id": str(uuid4()),
        "document_version_id": str(uuid4()),
        "is_current": False,
        "reason": "hidden",
        "changed_at": "2026-12-13T10:00:00Z",
        **extra,
    }


async def test_visibility_change_bumps_the_epoch_once_and_writes_no_marker() -> None:
    """§5.7.16a row 2: epoch only, ledger row after it; a redelivery is a no-op (EVT-6)."""
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    v = view(col.id, uuid4())
    bench.retrieval.views = {v.retrieval_set.id: v}
    rig = Rig(bench, h.visibility_projection)
    env = envelope(
        c.DOCUMENT_VISIBILITY_CHANGED, visibility_payload(col.id, tender_id=str(uuid4()))
    )
    await rig.send(env)
    assert bench.world.state.collections[col.id].purge_epoch == 1
    assert bench.cache.evicted == [(TENANT, col.id)]
    assert bench.retrieval.views[v.retrieval_set.id].purges == ()  # no retrieval_set_purges row
    assert rig.ledger.done == {uuid_of(env)} and rig.dlq.sent == []
    await rig.send(env)
    assert bench.world.state.collections[col.id].purge_epoch == 1


async def test_a_visibility_ledger_failure_leaves_the_bump_and_the_redelivery_finishes() -> None:
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.visibility_projection)
    rig.ledger.fail_next_effect = True
    env = envelope(c.DOCUMENT_VISIBILITY_CHANGED, visibility_payload(col.id))
    with pytest.raises(RuntimeError):
        await rig.send(env)
    assert bench.world.state.collections[col.id].purge_epoch == 1 and rig.ledger.done == set()
    await rig.send(env)
    assert rig.ledger.done == {uuid_of(env)}


async def test_a_visibility_change_naming_another_tenants_collection_is_refused() -> None:
    bench = Bench()
    victim = bench.world.add_collection(status=CollectionStatus.ACTIVE, tenant_id=OTHER_TENANT)
    rig = Rig(bench, h.visibility_projection)
    await rig.send(envelope(c.DOCUMENT_VISIBILITY_CHANGED, visibility_payload(victim.id)))
    assert len(rig.dlq.sent) == 1
    assert bench.world.state.collections[victim.id].purge_epoch == 0 and rig.ledger.done == set()


async def test_a_visibility_change_for_a_missing_collection_is_refused_too() -> None:
    rig = Rig(Bench(), h.visibility_projection)
    await rig.send(envelope(c.DOCUMENT_VISIBILITY_CHANGED, visibility_payload(uuid4())))
    assert len(rig.dlq.sent) == 1 and rig.ledger.done == set()


async def test_a_visibility_payload_tenant_that_disagrees_is_refused() -> None:
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.visibility_projection)
    payload = visibility_payload(col.id, tenant_id=str(OTHER_TENANT))
    await rig.send(envelope(c.DOCUMENT_VISIBILITY_CHANGED, payload))
    assert len(rig.dlq.sent) == 1 and bench.world.state.collections[col.id].purge_epoch == 0


@pytest.mark.parametrize(
    "bad",
    [
        {"collection_id": "not-a-uuid"},
        {"document_version_id": None},
        {"is_current": "maybe"},
        {"changed_at": "yesterday"},
        {"document_version": 2**31},
        {"document_version": 0},
        {"index_generation": -1},
    ],
)
async def test_a_malformed_visibility_payload_is_poison_before_any_write(
    bad: dict[str, Any],
) -> None:
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.visibility_projection)
    payload = {**visibility_payload(col.id), **bad}
    await rig.send(envelope(c.DOCUMENT_VISIBILITY_CHANGED, payload))
    [sent] = rig.dlq.sent
    assert sent.reason.startswith("poison") and rig.ledger.done == set()
    assert bench.world.state.collections[col.id].purge_epoch == 0 and bench.cache.evicted == []


async def test_a_visibility_payload_missing_a_required_field_is_poison() -> None:
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.visibility_projection)
    payload = visibility_payload(col.id)
    del payload["reason"]
    await rig.send(envelope(c.DOCUMENT_VISIBILITY_CHANGED, payload))
    assert len(rig.dlq.sent) == 1 and bench.world.state.collections[col.id].purge_epoch == 0


async def test_visibility_handler_ignores_other_types_and_extra_fields_and_new_reasons() -> None:
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.visibility_projection)
    await rig.send(envelope(c.DOCUMENT_PURGED, purge_payload(col.id, uuid4())))
    assert bench.world.state.collections[col.id].purge_epoch == 0 and rig.ledger.done == set()
    extra = visibility_payload(col.id, reason="some_future_reason", role_version=3, more="x")
    await rig.send(envelope(c.DOCUMENT_VISIBILITY_CHANGED, extra))  # additionalProperties: true
    assert bench.world.state.collections[col.id].purge_epoch == 1 and rig.dlq.sent == []


async def test_purge_handler_ignores_a_visibility_event() -> None:
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.purge_projection)
    await rig.send(envelope(c.DOCUMENT_VISIBILITY_CHANGED, visibility_payload(col.id)))
    assert bench.world.state.collections[col.id].purge_epoch == 0 and rig.ledger.done == set()


async def test_the_document_queue_handler_routes_both_types_and_acks_the_rest() -> None:
    """One queue, one consumer: ``document_events`` is what ``runtime.QUEUES`` registers."""
    bench = Bench()
    col = bench.world.add_collection(status=CollectionStatus.ACTIVE)
    rig = Rig(bench, h.document_events)
    await rig.send(envelope(c.DOCUMENT_VISIBILITY_CHANGED, visibility_payload(col.id)))
    await rig.send(envelope(c.DOCUMENT_PURGED, purge_payload(col.id, uuid4())))
    await rig.send(envelope("DocumentSomethingElse", {}))
    assert bench.world.state.collections[col.id].purge_epoch == 2
    assert len(rig.ledger.done) == 2 and rig.dlq.sent == []


# --- pack_invalidation ----------------------------------------------------------------------
async def test_a_profile_publication_clears_the_cache_and_emits_one_refreshed_event() -> None:
    """EVT-4: cache only; the signal is enqueued with the ledger row, once."""
    bench = Bench()
    rig = Rig(bench, h.pack_invalidation)
    payload = {"domain": "civil", "language": "en", "concern": "sections", "version": "4.2.0"}
    env = envelope(c.DOMAIN_PROFILE_PUBLISHED, payload)
    await rig.send(env)
    await rig.send(env)
    assert bench.cache.invalidated == [(TENANT, "civil", "en", "sections")]
    [event] = bench.events.events
    assert event.type == c.PROFILE_CACHE_REFRESHED and event.tenant_id == TENANT
    assert event.payload == {
        "profile_ref": "dp-civil-en",
        "domain": "civil",
        "language": "en",
        "concern": "sections",
        "from_version": "4.1.0",
        "to_version": "4.2.0",
        "triggered_by_event_id": env.id,
    }
    from rag.infrastructure.events.schemas import validate_published

    validate_published(event.type, event.payload)


# --- quota_resume ---------------------------------------------------------------------------
def suspended(n: int) -> list[SuspendedRun]:
    return [SuspendedRun(uuid4(), uuid4(), uuid4()) for _ in range(n)]


async def test_tokens_restored_resumes_in_batches_and_a_repeat_resumes_nothing_twice() -> None:
    bench = Bench()
    bench.runs.runs = suspended(5)
    rig = Rig(bench, h.quota_resume)
    env = envelope(c.TENANT_QUOTA_RESTORED, {"resource": "tokens", "cause": "window_reset"})
    await rig.send(env)
    assert sorted(bench.runs.resumed) == sorted(r.run_id for r in bench.runs.runs)
    assert bench.runs.pages == 3  # 2 + 2 + 1
    await rig.send(env)
    assert len(bench.runs.resumed) == 5


async def test_a_glue_framed_usage_and_metering_envelope_decodes_and_resumes() -> None:
    """Usage & Metering's sample (``tenant_quota_restored_glue_envelope.json``, pinned by their
    ``TestQuotaRestoredGlueEnvelope_Sample``): ``data`` is base64 of a Glue-framed JSON payload and
    ``dataschema`` is set, so ``usage-rag-q`` needs ``GlueDecodeCodec`` (runtime ``glue=True``)."""
    sample = json.loads(Path("tests/data/tenant_quota_restored_glue_envelope.json").read_text())
    assert sample["type"] == c.TENANT_QUOTA_RESTORED and sample["dataschema"]
    decoded = await GlueDecodeCodec().decode(sample["dataschema"], base64.b64decode(sample["data"]))
    payload = json.loads(decoded)
    assert payload["resource"] == "llm_tokens" and payload["cause"] == "limit_raised"
    bench = Bench()
    bench.runs.runs = suspended(2)
    rig = Rig(bench, h.quota_resume)
    await rig.send(envelope(c.TENANT_QUOTA_RESTORED, payload, tenant=sample["tenant_id"]))
    assert len(bench.runs.resumed) == 2


async def test_limit_raised_cause_resumes_like_any_other_cause() -> None:
    """A token add-on emits ``cause = limit_raised`` (Commercial AI-6); the cause is never read."""
    bench = Bench()
    bench.runs.runs = suspended(5)
    rig = Rig(bench, h.quota_resume)
    env = envelope(c.TENANT_QUOTA_RESTORED, {"resource": "tokens", "cause": "limit_raised"})
    await rig.send(env)
    assert sorted(bench.runs.resumed) == sorted(r.run_id for r in bench.runs.runs)
    await rig.send(env)
    assert len(bench.runs.resumed) == 5


async def test_only_the_tokens_resource_acts() -> None:
    bench = Bench()
    bench.runs.runs = suspended(3)
    rig = Rig(bench, h.quota_resume)
    await rig.send(envelope(c.TENANT_QUOTA_RESTORED, {"resource": "storage"}))
    assert bench.runs.resumed == [] and rig.ledger.done  # acked and ledgered, nothing to do


async def test_without_a_workflow_client_the_message_retries_instead_of_being_ledgered() -> None:
    bench = Bench()
    bench.runs = FakeRuns(suspended(2), available=False)
    from dataclasses import replace

    from tests.support_generation import FakeTx

    from rag.application.events.consumers import ResumeSuspendedRuns

    bench.services = replace(
        bench.services, quota_resume=ResumeSuspendedRuns(FakeTx(), bench.runs, bench.runs, 2)
    )
    rig = Rig(bench, h.quota_resume)
    from rag.domain.shared.errors import DomainError

    with pytest.raises(DomainError):
        await rig.send(envelope(c.TENANT_QUOTA_RESTORED, {"resource": "tokens"}))
    assert rig.ledger.done == set() and rig.dlq.sent == []
