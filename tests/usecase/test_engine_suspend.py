"""``suspend_for_quota`` over in-memory stand-ins (no Docker): the event, its guards and its shape.

The same behaviour is proved over real rows in ``tests/repository/test_engine_writes.py``; this file
keeps the event covered by ``make test`` (C-LLM-2, LD-121).
"""

from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from tests.support_generate import TENDER, Events
from tests.support_generation import TENANT, FixedClock

from llm_models.workers import GenerationWorkflowInput
from rag.domain.generation.run import GenerationRun
from rag.domain.shared.enums import (
    ArtefactOrigin,
    EligibilityState,
    GenerationMode,
    RunFailureReason,
    RunStatus,
)
from rag.domain.workflows.input import ScopeSeed, WorkflowInput
from rag.engine import runs
from rag.engine.context import RunContext
from rag.engine.errors import RunGone

PRINCIPAL = uuid4()


class Runs:
    def __init__(self, run: GenerationRun | None) -> None:
        self.run = run

    async def get_run(self, tx: Any, run_id: UUID, *, lock: bool = False) -> GenerationRun | None:
        return copy.copy(self.run)

    async def save_gate(self, tx: Any, after: GenerationRun, **_: Any) -> int:
        assert self.run is not None
        after.record_version = self.run.record_version + 1
        self.run = copy.copy(after)
        return after.record_version

    async def count_sections(self, tx: Any, artefact_id: UUID) -> tuple[int, int]:
        return 3, 8


class Engine:
    def __init__(self) -> None:
        self.marked: list[UUID] = []

    async def mark_suspended(self, tx: Any, run_id: UUID, at: Any) -> None:
        self.marked.append(run_id)


class Tx:
    async def run_in_tx(self, fn: Any, *, read_only: bool = False) -> Any:
        return await fn(None)


def make(
    *,
    status: RunStatus = RunStatus.GENERATING,
    tender: UUID | None = TENDER,
    origin: ArtefactOrigin = ArtefactOrigin.ORIGINAL,
    recipients: list[dict[str, str]] | None = None,
    missing: bool = False,
) -> tuple[RunContext, Runs, Engine, Events]:
    run_id, artefact = uuid4(), uuid4()
    run = GenerationRun(
        id=run_id,
        artefact_id=artefact,
        tenant_id=TENANT,
        principal_id=PRINCIPAL,
        requested_mode=GenerationMode.ASSISTANCE,
        effective_mode=GenerationMode.ASSISTANCE,
        eligibility_state=EligibilityState.GENERATABLE,
        domain_profile_version="dp-1",
        language_pack_version="lp-1",
        tender_id=tender,
        origin=origin,
        base_version_id=None if origin is ArtefactOrigin.ORIGINAL else uuid4(),
        workflow_id=f"wf-{artefact}",
        run_input={"correlation_id": "corr-1", "recipients": recipients or []},
        status=status,
        failure_reason=RunFailureReason.INTERNAL if status is RunStatus.FAILED else None,
    )
    body = WorkflowInput(
        tenant_id=TENANT,
        principal_id=PRINCIPAL,
        artefact_id=artefact,
        generation_run_id=run_id,
        capability="technical_proposal",
        requested_mode="assistance",
        plan="standard",
        residency_mode="standard",
        domain_profile_version="dp-1",
        language_pack_version="lp-1",
        scope_seed=ScopeSeed(tender),
        tender_id=tender,
        correlation_id="corr-1",
    ).to_dict()
    r, e, ev = Runs(None if missing else run), Engine(), Events()
    services = SimpleNamespace(tx=Tx(), runs=r, engine=e, events=ev, clock=FixedClock())
    return RunContext(services, GenerationWorkflowInput.from_dict(body)), r, e, ev  # type: ignore[arg-type]


async def test_a_generating_run_suspends_and_publishes_one_event_after_the_progress_frame() -> None:
    ctx, r, e, ev = make(recipients=[{"kind": "user", "id": "u-1"}])
    assert await runs.suspend_for_quota(ctx) is True
    assert r.run is not None and r.run.status is RunStatus.SUSPENDED
    assert r.run.failure_reason is RunFailureReason.QUOTA_EXHAUSTED and e.marked == [r.run.id]
    assert ev.types() == ["GenerationProgressed", "GenerationSuspended"]
    data = ev.events[1].payload
    assert data == {
        "artefact_id": str(r.run.artefact_id),
        "generation_id": str(r.run.id),
        "principal_id": str(PRINCIPAL),
        "reason": "quota_exhausted",
        "sections_complete": 3,
        "sections_total": 8,
        "tender_id": str(TENDER),
        "recipients": [{"kind": "user", "id": "u-1"}],
    }
    assert ev.events[1].correlation_id == "corr-1"


@pytest.mark.parametrize(
    "status",
    [RunStatus.PENDING, RunStatus.SUSPENDED, RunStatus.COMPLETE, RunStatus.FAILED],
)
async def test_a_run_that_is_not_generating_publishes_nothing(status: RunStatus) -> None:
    ctx, _, e, ev = make(status=status)
    assert await runs.suspend_for_quota(ctx) is False
    assert ev.events == [] and e.marked == []


async def test_a_regeneration_run_suspends_with_its_recipients_and_tender() -> None:
    ctx, _, _, ev = make(
        origin=ArtefactOrigin.REGENERATION, recipients=[{"kind": "department", "id": "d-9"}]
    )
    assert await runs.suspend_for_quota(ctx) is True
    data = ev.events[-1].payload
    assert ev.events[-1].type == "GenerationSuspended"
    assert data["recipients"] == [{"kind": "department", "id": "d-9"}]
    assert data["tender_id"] == str(TENDER)


async def test_a_tenderless_run_omits_tender_id_and_defaults_recipients_to_empty() -> None:
    ctx, _, _, ev = make(tender=None)
    assert await runs.suspend_for_quota(ctx) is True
    data = ev.events[-1].payload
    assert "tender_id" not in data and data["recipients"] == []


async def test_a_purged_run_is_gone_and_publishes_nothing() -> None:
    ctx, _, _, ev = make(missing=True)
    with pytest.raises(RunGone):
        await runs.suspend_for_quota(ctx)
    assert ev.events == []
