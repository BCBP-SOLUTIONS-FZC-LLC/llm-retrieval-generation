"""The dedicated queue follows the grant, with the plan as the fallback (LLD rev 2.159, rev 2.169).

Entitlements' ``feature_flags`` decide it (the plan and the grant can differ), the plan decides only
where ENT-I1 cannot be read, strict residency decides before either, and the choice is made once and
stored with the run. Each rule of the reply to Entitlements (30 November 2026) has a test here.
"""

from __future__ import annotations

from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from tests.support_logs import RecordingLog
from tests.support_workflows import TENANT, USER, WfRig
from tests.usecase.test_regeneration import a5
from tests.usecase.test_regeneration import seed as seed_doc
from tests.usecase.test_workflows import cmd, raises, xcmd

from rag.application.workflows import entitlements as ent
from rag.application.workflows.entitlements import (
    EntitlementsRefused,
    EntitlementsUnavailable,
)
from rag.domain.shared.errors import ErrorCode
from rag.domain.shared.identity import RequestIdentity, ResidencyMode

ID = RequestIdentity(tenant_id=TENANT, principal_id=USER, plan="pro")
GRANT = frozenset({ent.FLAG, "require_mfa_all_users_allowed"})


class Reader:
    """``EntitlementsReader`` with a scripted answer: flags, ``None`` (404), or an exception."""

    def __init__(self, answer: object = frozenset()) -> None:
        self.answer, self.calls = answer, []

    async def feature_flags(self, tenant_id: UUID) -> frozenset[str] | None:
        self.calls.append(tenant_id)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer  # type: ignore[return-value]


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def choice(reader: Reader | None, clock: Clock | None = None) -> ent.DedicatedQueueChoice:
    return ent.DedicatedQueueChoice(reader, clock=clock or Clock())  # type: ignore[arg-type]


# --- rule 3, 4: the grant decides, the plan does not ------------------------------------------
@pytest.mark.parametrize(
    ("plan", "answer", "dedicated"),
    [
        ("starter", GRANT, True),  # a tenant override: the grant beats a small plan
        ("pro", GRANT, True),
        ("enterprise", frozenset({"other"}), False),  # an enterprise plan with the flag removed
        ("enterprise", frozenset(), False),  # an empty array is an answer: no grant
        ("pro", frozenset({"other"}), False),
        ("enterprise", GRANT, True),
        ("enterprise", None, False),  # 404: no entitlements held, so no grant (and no fault)
        ("starter", None, False),
    ],
)
async def test_the_grant_decides_and_the_plan_does_not(
    plan: str, answer: frozenset[str] | None, dedicated: bool
) -> None:
    reader = Reader(answer)
    assert await choice(reader).choose(TENANT, plan, "standard") is dedicated
    assert reader.calls == [TENANT]


async def test_a_404_is_not_a_fault_it_raises_no_alert_and_no_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = RecordingLog()
    monkeypatch.setattr(ent, "log", rec)
    assert await choice(Reader(None)).choose(TENANT, "enterprise", "standard") is False
    assert rec.records == []


# --- rule 1, 2: strict residency wins; an unknown plan is refused before any read -------------
async def test_strict_residency_decides_before_any_read_and_stores_no_choice() -> None:
    reader = Reader(GRANT)
    assert await choice(reader).choose(TENANT, "enterprise", "strict") is None
    assert await choice(reader).choose(TENANT, "starter", "unknown-mode") is None  # not standard
    assert reader.calls == []


@pytest.mark.parametrize("plan", [None, "", "free", "premium", "model_tier"])
async def test_an_unrecognised_plan_is_refused_before_any_read(plan: str | None) -> None:
    reader = Reader(GRANT)
    with pytest.raises(Exception) as caught:  # DomainError(PLAN_NOT_RECOGNISED)
        await choice(reader).choose(TENANT, plan, "standard")
    assert getattr(caught.value, "code", None) is ErrorCode.PLAN_NOT_RECOGNISED
    assert reader.calls == []


# --- rule 8: at most 60 seconds ---------------------------------------------------------------
async def test_an_answer_is_held_for_sixty_seconds_per_tenant() -> None:
    reader, clock, other = Reader(GRANT), Clock(), uuid4()
    c = choice(reader, clock)
    assert await c.choose(TENANT, "pro", "standard") is True
    clock.now += 59
    assert await c.choose(TENANT, "pro", "standard") is True
    assert reader.calls == [TENANT]  # one read for the minute
    assert await c.choose(other, "pro", "standard") is True  # another tenant has its own entry
    assert reader.calls == [TENANT, other]
    clock.now += 2  # 61 s since the first
    reader.answer = frozenset()
    assert await c.choose(TENANT, "pro", "standard") is False  # read again, and it moved
    assert reader.calls == [TENANT, other, TENANT]


async def test_the_held_answers_are_bounded_and_the_oldest_goes_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ent, "MAX_TENANTS", 2)
    reader, a, b, c_ = Reader(GRANT), uuid4(), uuid4(), uuid4()
    c = choice(reader)
    for tenant in (a, b, c_):
        await c.choose(tenant, "pro", "standard")
    reader.calls.clear()
    await c.choose(c_, "pro", "standard")
    await c.choose(b, "pro", "standard")
    assert reader.calls == []  # b and c are still held
    await c.choose(a, "pro", "standard")
    assert reader.calls == [a]  # a was dropped to make room


# --- rule 5: unreadable -> the last answer if under ten minutes, else the plan ----------------
@pytest.mark.parametrize(
    "failure", [EntitlementsUnavailable("timeout"), EntitlementsUnavailable("status 503")]
)
async def test_an_unreadable_answer_uses_the_last_one_held_if_it_is_recent(
    failure: Exception,
) -> None:
    reader, clock = Reader(GRANT), Clock()
    c = choice(reader, clock)
    assert await c.choose(TENANT, "starter", "standard") is True  # held: dedicated
    reader.answer = failure
    clock.now += 61  # past the cache, inside the ten minutes
    assert await c.choose(TENANT, "starter", "standard") is True  # not the plan's False
    clock.now += 600  # now over ten minutes since that answer
    assert await c.choose(TENANT, "starter", "standard") is False  # the plan's


async def test_with_nothing_held_the_plan_decides_and_the_fallback_is_not_remembered() -> None:
    reader, clock = Reader(EntitlementsUnavailable("down")), Clock()
    c = choice(reader, clock)
    assert await c.choose(TENANT, "enterprise", "standard") is True
    assert await c.choose(TENANT, "pro", "standard") is False
    assert len(reader.calls) == 2  # a fallback is not an answer: every start tries again
    reader.answer = GRANT  # and the first real answer takes over
    assert await c.choose(TENANT, "pro", "standard") is True


async def test_a_malformed_answer_counts_as_unreadable_never_as_no_grant() -> None:
    """``feature_flags`` missing or not an array never happens by contract, so it is a fault."""
    reader = Reader(EntitlementsUnavailable("feature_flags is not an array"))
    assert await choice(reader).choose(TENANT, "enterprise", "standard") is True  # the plan's


# --- rule 6: refused -> the same fallback, and an alert ---------------------------------------
@pytest.mark.parametrize("status", [401, 403, 400])
async def test_a_refusal_alerts_and_is_never_read_as_no_grant(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    rec = RecordingLog()
    monkeypatch.setattr(ent, "log", rec)
    reader = Reader(EntitlementsRefused(status))
    c = choice(reader)
    assert await c.choose(TENANT, "enterprise", "standard") is True  # plan, not "no grant"
    assert await c.choose(TENANT, "starter", "standard") is False
    alerts = rec.find("ALERT entitlements_refused", "error")
    assert [a["status"] for a in alerts] == [status, status]


async def test_a_refusal_after_a_good_answer_uses_that_answer_while_it_is_recent() -> None:
    reader, clock = Reader(GRANT), Clock()
    c = choice(reader, clock)
    await c.choose(TENANT, "starter", "standard")
    reader.answer = EntitlementsRefused(403)
    clock.now += 61
    assert await c.choose(TENANT, "starter", "standard") is True


# --- no address configured --------------------------------------------------------------------
async def test_with_no_reader_the_plan_decides_without_an_alert(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = RecordingLog()
    monkeypatch.setattr(ent, "log", rec)
    c = choice(None)
    assert await c.choose(TENANT, "enterprise", "standard") is True
    assert await c.choose(TENANT, "pro", "standard") is False
    assert rec.records == []


# --- rule 7: made once at start and stored with the run ---------------------------------------
async def test_w1_stores_the_choice_and_starts_on_its_queue() -> None:
    r = WfRig(entitlements=Reader(GRANT))
    handle = await r.start.execute(ID, cmd())  # a pro plan with the grant
    run = r.world.runs[handle.generation_id]
    assert run.run_input["dedicated_queue"] is True  # type: ignore[index]
    assert r.workflows.starts[0].task_queue == "q-ent"


async def test_w1_the_grant_can_move_an_enterprise_plan_to_the_shared_queue() -> None:
    r = WfRig(entitlements=Reader(frozenset()))
    handle = await r.start.execute(replace(ID, plan="enterprise"), cmd())
    assert r.world.runs[handle.generation_id].run_input["dedicated_queue"] is False  # type: ignore[index]
    assert r.workflows.starts[0].task_queue == "q"


async def test_w6_stores_it_too_and_uses_the_extraction_queues() -> None:
    r = WfRig(entitlements=Reader(GRANT))
    handle = await r.start_extraction.execute(ID, xcmd())
    assert r.world.runs[handle.generation_id].run_input["dedicated_queue"] is True  # type: ignore[index]
    assert r.workflows.starts[0].task_queue == "llm-extraction-enterprise"


async def test_a5_stores_it_and_starts_on_its_queue() -> None:
    r = WfRig(entitlements=Reader(GRANT))
    doc = seed_doc(r)
    await r.regenerate_document.execute(ID, a5(doc))
    (run,) = r.world.runs.values()
    assert run.run_input["dedicated_queue"] is True  # type: ignore[index]
    assert r.workflows.starts[0].task_queue == "q-ent"


async def test_strict_residency_starts_on_the_strict_queue_and_stores_no_choice() -> None:
    reader = Reader(GRANT)
    r = WfRig(entitlements=reader)
    handle = await r.start.execute(replace(ID, residency_mode=ResidencyMode.STRICT), cmd())
    assert "dedicated_queue" not in r.world.runs[handle.generation_id].run_input  # type: ignore[operator]
    assert r.workflows.starts[0].task_queue == "q-strict" and reader.calls == []


async def test_a_restart_reuses_the_stored_choice_and_never_reads_again() -> None:
    """W-8 and the orphan sweep: a flag changed since must not move a run that is going."""
    reader = Reader(GRANT)
    r = WfRig(entitlements=reader)
    handle = await r.start.execute(ID, cmd())
    run = r.world.runs[handle.generation_id]
    reader.answer, reader.calls = frozenset(), []  # the grant is withdrawn afterwards
    queue = r.queues.for_input(run.run_input)
    assert queue == "q-ent" and reader.calls == []  # still the enterprise queue, no read
    reader.answer = EntitlementsUnavailable("down")
    assert r.queues.for_input(run.run_input) == "q-ent"


async def test_a_run_from_before_the_choice_was_stored_follows_its_plan_as_it_always_did() -> None:
    r = WfRig()
    base = {"plan": "enterprise", "residency_mode": "standard", "kind": "document"}
    assert r.queues.for_input(base) == "q-ent"
    assert r.queues.for_input({**base, "plan": "pro"}) == "q"
    assert r.queues.for_input({**base, "dedicated_queue": "yes"}) == "q-ent"  # not a bool: ignored
    assert r.queues.for_input({**base, "dedicated_queue": False}) == "q"
    assert (
        r.queues.for_input({**base, "residency_mode": "strict", "dedicated_queue": True})
        == "q-strict"
    )


async def test_an_unrecognised_plan_is_refused_before_the_grant_is_read_or_a_row_made() -> None:
    reader = Reader(GRANT)
    r = WfRig(entitlements=reader)
    await raises(r.start.execute(replace(ID, plan="free"), cmd()), ErrorCode.PLAN_NOT_RECOGNISED)
    assert reader.calls == [] and r.world.runs == {} and r.workflows.starts == []


async def test_the_choice_never_rides_to_temporal() -> None:
    """The start names its queue; the stored choice is the API's, read back on a restart."""
    r = WfRig(entitlements=Reader(GRANT))
    handle = await r.start.execute(ID, cmd())
    assert "dedicated_queue" in r.world.runs[handle.generation_id].run_input  # type: ignore[operator]
    from rag.domain.workflows.input import for_wire

    assert "dedicated_queue" not in for_wire(r.world.runs[handle.generation_id].run_input)  # type: ignore[arg-type]


async def test_a_replayed_start_does_not_change_the_stored_choice() -> None:
    reader = Reader(GRANT)
    r = WfRig(entitlements=reader)
    first = await r.start.execute(ID, cmd())
    reader.answer = frozenset()
    r.choice._held.clear()  # the cache would otherwise hide the change
    replay = await r.start.execute(ID, cmd())
    assert replay.replayed and replay.generation_id == first.generation_id
    assert r.world.runs[first.generation_id].run_input["dedicated_queue"] is True  # type: ignore[index]
