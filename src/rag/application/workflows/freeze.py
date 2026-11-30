"""A tenant's freeze and reactivation, as its async runs see them (workers A3 and H-4, rev 2.160).

``TenantStateChanged`` freezes a tenant's collections (``ApplyTenantState``). Before this, the next
re-resolution of every run of that tenant came back empty and the run ended ``scope_revoked``.
Now a ``generating`` run pauses instead, in the same state a quota refusal uses, and a
reactivation resumes it.

The order is the point. On a freeze the runs pause first and the collections freeze after, in
two transactions on two databases: a section that re-resolves in between must find its run already
``suspended``, or it sees an empty scope and ends the run ``scope_revoked``. A redelivery between
the two repeats the first harmlessly. On a reactivation it is the other way round: collections
first, then the runs.

The run row is the whole contract. No signal marks a pause: the workflow reads the row at its next
boundary (the workers' proposal). A resume does raise ``resume``, and a lost one is recovered by
the workflow's hourly read of the row.

Only ``generating`` runs pause: ``suspended`` is reachable from no other status. A run waiting at
the outline gate, or building its outline, keeps today's behaviour. A run suspended on quota is
never touched by a reactivation; it waits for its own restore event.
"""

from __future__ import annotations

import copy
from uuid import UUID

from fastapicommon.logging import get_logger

from rag.application.shared.ports import TxHandle
from rag.application.workflows.common import RunActions
from rag.application.workflows.ports import SIGNAL_RESUME
from rag.domain.generation.run import GenerationRun
from rag.domain.shared.enums import RunFailureReason, RunStatus
from rag.domain.shared.errors import DomainError, ErrorCode
from rag.domain.workflows import gate

log = get_logger(__name__)
BATCH = 100


async def _page(
    a: RunActions, status: RunStatus, reason: RunFailureReason | None, after: UUID | None
) -> list[UUID]:
    """One page of the tenant's async runs in ``status`` (and ``reason``), after ``after``."""

    async def read(tx: TxHandle) -> list[UUID]:
        return await a.runs.async_run_ids(
            tx, status=status, failure_reason=reason, after=after, limit=BATCH
        )

    return await a.tx.run_in_tx(read, read_only=True)


class PauseTenantRuns:
    """Pause every ``generating`` async run of the tenant bound to the transaction."""

    def __init__(self, actions: RunActions) -> None:
        self._a = actions

    async def execute(self) -> int:
        """Runs paused. A repeat finds none, so it is safe to redeliver."""
        paused, after = 0, None
        while True:
            ids = await _page(self._a, RunStatus.GENERATING, None, after)
            if not ids:
                return paused
            for run_id in ids:
                paused += int(await self._pause(run_id))
            after = ids[-1]

    async def _pause(self, run_id: UUID) -> bool:
        a = self._a

        async def work(tx: TxHandle) -> bool:
            run = await a.runs.get_run(tx, run_id, lock=True)
            if run is None or run.status is not RunStatus.GENERATING or run.workflow_id is None:
                return False  # it moved on, or it is not an async run
            before_status, before_version = run.status, run.record_version
            after = copy.copy(run)
            gate.pause_for_freeze(after)
            version = await a.runs.save_gate(
                tx, after, expected_status=before_status, expected_record_version=before_version
            )
            if version is None:
                return False  # another writer moved it first; its outcome stands
            after.record_version = version
            await a.publish_progress(tx, after)
            return True

        return await a.tx.run_in_tx(work)


class ResumeTenantRuns:
    """Resume every run a freeze paused, for the tenant bound to the transaction."""

    def __init__(self, actions: RunActions) -> None:
        self._a = actions

    async def execute(self) -> int:
        """Runs resumed. Raises where no workflow client is wired, so the message retries."""
        if not self._a.workflows.available:
            raise DomainError(
                ErrorCode.WORKFLOW_ENGINE_UNAVAILABLE, "No workflow engine is configured."
            )
        resumed, after = 0, None
        while True:
            ids = await _page(
                self._a, RunStatus.SUSPENDED, RunFailureReason.TENANT_SUSPENDED, after
            )
            if not ids:
                return resumed
            for run_id in ids:
                resumed += int(await self._resume(run_id))
            after = ids[-1]

    async def _resume(self, run_id: UUID) -> bool:
        a = self._a

        async def work(tx: TxHandle) -> GenerationRun | None:
            run = await a.runs.get_run(tx, run_id, lock=True)
            if run is None or not gate.resumable_on_unfreeze(run):
                return None  # not paused by a freeze any more (cancelled, or resumed already)
            before_status, before_version = run.status, run.record_version
            after = copy.copy(run)
            gate.resume(after)  # back to generating; the reason and suspended_at are cleared
            version = await a.runs.save_gate(
                tx, after, expected_status=before_status, expected_record_version=before_version
            )
            if version is None:
                return None
            after.record_version = version
            await a.publish_progress(tx, after)
            return after

        resumed = await a.tx.run_in_tx(work)
        if resumed is None:
            return False
        try:
            await a.signal(resumed, SIGNAL_RESUME)  # after the row committed (LD-88)
        except DomainError:
            # The row says generating, and the workflow reads it at least hourly: a lost signal
            # only delays the resume, and one run must not hold the others back.
            log.warning("freeze_resume_signal_failed", run_id=str(run_id))
        return True
