"""The gate and signal rules of W-3, W-4, W-5, W-7 and W-8 (LLD §5.7.14, §9.4, §13.11).

Each function checks that the run is in a state the action is valid for and that the caller's
guard (``outline_version``) matches. W-3 and W-4 raise ``409 GATE_NOT_OPEN`` where the outline is
still being built, and every guard raises ``409 WORKFLOW_STATE_CONFLICT`` otherwise. Then the
function applies the run's own machine. RUN-7: the only writer of ``approved`` / ``revising`` and
of the ``outline_version`` increment is this service, and only here.
"""

from __future__ import annotations

from rag.domain.generation.run import GenerationRun
from rag.domain.shared.enums import OutlineState, RunFailureReason, RunStatus
from rag.domain.shared.errors import DomainError, ErrorCode

RESTARTABLE = frozenset(
    {RunStatus.SUSPENDED, RunStatus.AWAITING_OUTLINE_APPROVAL, RunStatus.GENERATING}
)
"""W-8: a run waiting on a person, or generating (a lost workflow shows as a quiet run)."""


NOT_YET_AT_GATE = frozenset({RunStatus.PENDING, RunStatus.OUTLINE_BUILDING})
"""W-3 and W-4: the outline is still being built, so there is nothing to approve yet."""


def conflict(detail: str) -> DomainError:
    """``409 WORKFLOW_STATE_CONFLICT``."""
    return DomainError(ErrorCode.WORKFLOW_STATE_CONFLICT, detail)


def _awaiting(run: GenerationRun, outline_version: int) -> None:
    if run.status in NOT_YET_AT_GATE:
        raise DomainError(ErrorCode.GATE_NOT_OPEN, "The outline is not ready to approve.")
    if (
        run.status is not RunStatus.AWAITING_OUTLINE_APPROVAL
        or run.outline_state is not OutlineState.READY
    ):
        raise conflict("The run is not awaiting outline approval.")
    if run.outline_version != outline_version:
        raise conflict("outline_version is not the outline the run holds.")


def already_approved(run: GenerationRun, outline_version: int) -> bool:
    """A repeat of W-3 whose first call committed but whose signal was lost (re-signal, 202)."""
    return (
        run.outline_state is OutlineState.APPROVED
        and run.outline_version == outline_version
        and run.status in {RunStatus.GENERATING, RunStatus.SUSPENDED}
    )


def already_revised(run: GenerationRun, outline_version: int) -> bool:
    """A repeat of W-4 whose first call committed but whose signal was lost (re-signal, 202).

    The row holds ``revising`` at the incremented version and the outline activity has not yet
    picked it up (it moves ``revising -> building``).
    """
    return (
        run.status is RunStatus.OUTLINE_BUILDING
        and run.outline_state is OutlineState.REVISING
        and run.outline_version == outline_version + 1
    )


def approve(run: GenerationRun, outline_version: int) -> None:
    """W-3: ``ready -> approved``, run to ``generating`` at ``stage1``."""
    _awaiting(run, outline_version)
    run.approve_outline()


def revise(run: GenerationRun, outline_version: int) -> None:
    """W-4: ``ready -> revising``, ``outline_version`` + 1, run back to ``outline_building``."""
    _awaiting(run, outline_version)
    run.revise_outline()


def cancel(run: GenerationRun) -> None:
    """W-5: a terminal run cannot be cancelled again (the caller handles ``already cancelled``)."""
    if run.is_terminal:
        raise conflict(f"The run is {run.status.value}.")
    run.cancel()


def resume(run: GenerationRun) -> None:
    """W-7: only a suspended run resumes.

    The LLD also names ``409`` where quota is still exhausted. This service holds no quota
    state and the Gateway exposes no reservation API (LD-13), so that case cannot be answered
    here: a resumed run the Gateway still refuses suspends again (§13.11).
    """
    if run.status is not RunStatus.SUSPENDED:
        raise conflict("The run is not suspended.")
    run.resume()


def require_restartable(run: GenerationRun) -> None:
    """W-8: the run is suspended, awaiting outline approval or generating.

    A ``generating`` run is restartable because the quiet-async-runs alert points an operator at
    one whose workflow may be lost. A live workflow still answers ``409`` at the start (the id is
    reused only when it is closed), so a healthy run is never started twice.
    """
    if run.status not in RESTARTABLE:
        raise conflict("The run is not suspended, awaiting outline approval or generating.")


def pause_for_freeze(run: GenerationRun) -> None:
    """A tenant freeze pauses a ``generating`` run until reactivation (workers H-4, rev 2.160).

    Only ``generating``: ``suspended`` is reachable from no other status (``RUN_TRANSITIONS``), and
    an outline-phase run keeps today's behaviour (``scope_revoked`` at its next re-resolution).
    """
    if run.status is not RunStatus.GENERATING:
        raise conflict(f"The run is {run.status.value}.")
    run.move_to(RunStatus.SUSPENDED)
    run.failure_reason = RunFailureReason.TENANT_SUSPENDED


def resumable_on_unfreeze(run: GenerationRun) -> bool:
    """Whether a tenant's reactivation may resume the run: paused by the freeze, and only that.

    A run suspended on quota stays suspended until its own restore event (LD-70).
    """
    return (
        run.status is RunStatus.SUSPENDED
        and run.failure_reason is RunFailureReason.TENANT_SUSPENDED
    )


def resumable_on_quota(run: GenerationRun) -> bool:
    """Whether the quota-restored consumer may signal the run (LD-70)."""
    return (
        run.status is RunStatus.SUSPENDED and run.failure_reason is RunFailureReason.QUOTA_EXHAUSTED
    )
