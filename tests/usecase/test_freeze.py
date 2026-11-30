"""A tenant's freeze and reactivation as their async runs see them (workers A3 and H-4, rev 2.160).

A freeze pauses a ``generating`` async run in the state a quota refusal uses, with its own reason;
a reactivation resumes exactly those. Nothing else moves: not an outline-phase run, not a run
suspended on quota, not a terminal run, not a synchronous run, not another tenant's.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from tests.support_workflows import (
    TENANT,
    USER,
    WfRig,
    engine_down,
    make_run,
    seed_document,
)

from rag.application.events.ports import SuspendedRun
from rag.domain.shared.enums import OutlineState, RunFailureReason, RunStatus
from rag.domain.shared.errors import DomainError, ErrorCode
from rag.domain.workflows import gate


def doc(r: WfRig, status: RunStatus, **kw: object):  # noqa: ANN202
    return seed_document(r.world, status=status, outline_state=OutlineState.APPROVED, **kw)


def stored(r: WfRig, run_id: object):  # noqa: ANN202
    return r.world.runs[run_id]  # type: ignore[index]


def progress(r: WfRig) -> list[dict[str, object]]:
    return [e.payload for e in r.world.events if e.type == "GenerationProgressed"]


# --- the pause --------------------------------------------------------------------------------


async def test_a_freeze_pauses_a_generating_run_on_its_own_reason_and_says_so() -> None:
    r = WfRig()
    _, run, _ = doc(r, RunStatus.GENERATING, complete=1)
    assert await r.pause_runs.execute() == 1
    paused = stored(r, run.id)
    assert (paused.status, paused.failure_reason) == (
        RunStatus.SUSPENDED,
        RunFailureReason.TENANT_SUSPENDED,
    )
    (event,) = progress(r)
    assert event["run_status"] == "suspended" and event["reason"] == "tenant_suspended"
    assert event["progress_seq"] == paused.record_version  # ordered by the very write (EVT-13)
    assert r.workflows.signals == []  # the row is the whole contract: no signal marks a pause


async def test_a_pause_repeated_by_a_redelivery_changes_nothing() -> None:
    r = WfRig()
    doc(r, RunStatus.GENERATING)
    assert await r.pause_runs.execute() == 1
    assert await r.pause_runs.execute() == 0
    assert len(progress(r)) == 1


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (RunStatus.AWAITING_OUTLINE_APPROVAL, None),
        (RunStatus.OUTLINE_BUILDING, None),
        (RunStatus.SUSPENDED, RunFailureReason.QUOTA_EXHAUSTED),
        (RunStatus.COMPLETE, None),
        (RunStatus.PENDING, None),
    ],
)
async def test_a_freeze_pauses_only_generating_runs(
    status: RunStatus, reason: RunFailureReason | None
) -> None:
    r = WfRig()
    _, run, _ = doc(r, status, failure_reason=reason)
    before = stored(r, run.id)
    assert await r.pause_runs.execute() == 0
    assert stored(r, run.id) == before and progress(r) == []


async def test_a_synchronous_run_is_never_paused_and_neither_is_another_tenants() -> None:
    r = WfRig()
    r.runs.tenant = TENANT
    _, sync, _ = doc(r, RunStatus.GENERATING, workflow_id=None)  # a draft in its own request
    _, theirs, _ = doc(r, RunStatus.GENERATING, tenant_id=uuid4())
    _, mine, _ = doc(r, RunStatus.GENERATING)
    assert await r.pause_runs.execute() == 1
    assert stored(r, sync.id).status is RunStatus.GENERATING
    assert stored(r, theirs.id).status is RunStatus.GENERATING
    assert stored(r, mine.id).status is RunStatus.SUSPENDED


async def test_a_run_that_moved_between_the_listing_and_the_pause_is_left_alone() -> None:
    r = WfRig()
    _, run, _ = doc(r, RunStatus.GENERATING)
    real = r.runs.get_run

    async def cancelled_first(tx, run_id, *, lock=False):  # noqa: ANN001, ANN202
        r.world.runs[run_id] = make_run(
            r.world.artefacts[run.artefact_id], id=run_id, status=RunStatus.CANCELLED
        )
        return await real(tx, run_id, lock=lock)

    r.runs.get_run = cancelled_first  # type: ignore[method-assign]
    assert await r.pause_runs.execute() == 0
    assert stored(r, run.id).status is RunStatus.CANCELLED and progress(r) == []


# --- the resume -------------------------------------------------------------------------------


async def test_a_reactivation_resumes_what_a_freeze_paused_and_signals_it() -> None:
    r = WfRig()
    _, run, _ = doc(r, RunStatus.GENERATING)
    await r.pause_runs.execute()
    assert await r.resume_runs.execute() == 1
    resumed = stored(r, run.id)
    assert (resumed.status, resumed.failure_reason) == (RunStatus.GENERATING, None)
    assert r.workflows.signals == [(run.workflow_id, "resume", None)]  # after the row committed
    last = progress(r)[-1]
    assert last["run_status"] == "generating" and "reason" not in last  # absent when not paused


async def test_a_reactivation_never_resumes_a_run_suspended_on_quota() -> None:
    r = WfRig()
    _, quota, _ = doc(r, RunStatus.SUSPENDED, failure_reason=RunFailureReason.QUOTA_EXHAUSTED)
    assert await r.resume_runs.execute() == 0
    assert stored(r, quota.id).status is RunStatus.SUSPENDED and r.workflows.signals == []


async def test_a_run_a_freeze_paused_is_not_resumed_by_a_quota_restore() -> None:
    """Both directions: each reason has exactly one way back (LD-70, rev 2.160)."""
    r = WfRig()
    _, run, _ = doc(r, RunStatus.SUSPENDED, failure_reason=RunFailureReason.TENANT_SUSPENDED)
    assert not gate.resumable_on_quota(stored(r, run.id))
    assert gate.resumable_on_unfreeze(stored(r, run.id))
    await r.resumer.resume(SuspendedRun(run.id, run.artefact_id, run.principal_id))
    assert r.workflows.signals == [] and r.directory.calls == []
    assert stored(r, run.id).status is RunStatus.SUSPENDED


async def test_a_cancelled_run_is_not_resumed_and_a_repeat_changes_nothing() -> None:
    r = WfRig()
    _, run, _ = doc(r, RunStatus.GENERATING)
    await r.pause_runs.execute()
    r.world.runs[run.id] = make_run(
        r.world.artefacts[run.artefact_id], id=run.id, status=RunStatus.CANCELLED
    )
    assert await r.resume_runs.execute() == 0
    _, again, _ = doc(r, RunStatus.GENERATING)
    await r.pause_runs.execute()
    assert await r.resume_runs.execute() == 1
    assert await r.resume_runs.execute() == 0  # nothing left to resume
    assert stored(r, again.id).status is RunStatus.GENERATING


async def test_with_no_workflow_engine_nothing_is_resumed_and_the_message_retries() -> None:
    r = WfRig()
    _, run, _ = doc(r, RunStatus.GENERATING)
    await r.pause_runs.execute()
    r.workflows.available = False
    with pytest.raises(DomainError) as caught:
        await r.resume_runs.execute()
    assert caught.value.code is ErrorCode.WORKFLOW_ENGINE_UNAVAILABLE
    assert stored(r, run.id).status is RunStatus.SUSPENDED  # not flipped to a state nothing follows


async def test_a_lost_signal_delays_a_resume_and_never_holds_the_others_back() -> None:
    r = WfRig()
    _, first, _ = doc(r, RunStatus.GENERATING)
    _, second, _ = doc(r, RunStatus.GENERATING)
    await r.pause_runs.execute()
    r.workflows.fail_signal = engine_down()
    assert await r.resume_runs.execute() == 2  # both rows resumed; the workflow reads them hourly
    assert {stored(r, first.id).status, stored(r, second.id).status} == {RunStatus.GENERATING}


async def test_more_runs_than_one_page_are_all_paused_and_all_resumed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import rag.application.workflows.freeze as freeze

    monkeypatch.setattr(freeze, "BATCH", 2)
    r = WfRig()
    ids = [doc(r, RunStatus.GENERATING)[1].id for _ in range(5)]
    assert await r.pause_runs.execute() == 5
    assert {stored(r, i).status for i in ids} == {RunStatus.SUSPENDED}
    assert await r.resume_runs.execute() == 5
    assert {stored(r, i).status for i in ids} == {RunStatus.GENERATING}
    assert USER  # the principal is untouched: nothing here reads IAM
    assert r.directory.calls == []
