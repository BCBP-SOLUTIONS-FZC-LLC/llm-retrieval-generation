"""Ports for the archive consumer (ART-7) and the scheduled sweeps (§21.2) over ``llm_generation``.

Every method runs on the transaction handle of the caller, inside the tenant's RLS: a sweep binds
one tenant, then calls these, so each statement is already scoped to it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

type Tx = Any


@dataclass(frozen=True, slots=True)
class ArchivableArtefact:
    """A live artefact of a closing tender."""

    id: UUID
    tender_id: UUID


@dataclass(frozen=True, slots=True)
class StuckArtefact:
    """An artefact a sweep found stuck, with its latest run (``None`` when it has none)."""

    artefact_id: UUID
    tender_id: UUID | None
    run_id: UUID | None
    principal_id: UUID | None
    workflow_id: str | None
    run_input: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class QuietRun:
    """An async run in ``generating`` whose row and sections have been silent too long."""

    run_id: UUID
    artefact_id: UUID
    current_stage: str | None
    quiet_since: datetime


@dataclass(frozen=True, slots=True)
class WaitingRun:
    """An async run parked in ``suspended`` or ``awaiting_outline_approval`` (zombie sweep).

    ``record_version`` and ``status`` let the sweep tell, on a second read, whether the run moved
    while it was asking the engine (a run that resumed is not a zombie).
    """

    run_id: UUID
    artefact_id: UUID
    workflow_id: str
    status: str
    failure_reason: str | None
    record_version: int
    waiting_since: datetime


@dataclass(frozen=True, slots=True)
class FailedArtefact:
    """What ``fail_artefact`` closed: the figures ``GenerationFailed`` carries."""

    artefact_id: UUID
    tenant_id: UUID
    tender_id: UUID | None
    run_id: UUID | None
    principal_id: UUID
    failed_at_stage: str | None
    sections_complete: int
    sections_total: int


class ArtefactArchiveRepository(Protocol):
    """ART-7: the tender's artefacts become read-only."""

    async def list_live_for_tender(
        self, tx: Tx, tenant_id: UUID, tender_id: UUID
    ) -> list[ArchivableArtefact]:
        """Artefacts of the tender whose ``archive_state`` is still ``live``."""
        ...

    async def mark_archived(self, tx: Tx, artefact_id: UUID, at: datetime) -> bool:
        """``archive_state = archived`` where still live; ``False`` when it already was."""
        ...


class SweepRepository(Protocol):
    """The statements of the generation-side sweeps (§21.2)."""

    async def pending_artefacts(self, tx: Tx, before: datetime) -> list[StuckArtefact]:
        """``status = 'pending'`` and created before ``before`` (``idx_artefacts_pending``)."""
        ...

    async def pending_regenerations(self, tx: Tx, before: datetime) -> list[StuckArtefact]:
        """``pending`` regeneration runs created before ``before``, on a ``complete`` artefact.

        An A-5 regeneration commits its run ``pending`` on an artefact that stays ``complete``, so
        ``pending_artefacts`` never sees it. Only a run with a workflow: a section regeneration
        (A-6) runs in the request and has none.
        """
        ...

    async def stalled_artefacts(self, tx: Tx, before: datetime) -> list[StuckArtefact]:
        """``status = 'generating'``, not updated since ``before``, with no live run.

        A live run with a ``workflow_id`` is never stalled here: its workflow waits for days at a
        gate or a quota pause, and writes the run only at stage edges. ``quiet_async_runs`` watches
        those.
        """
        ...

    async def quiet_async_runs(self, tx: Tx, before: datetime) -> list[QuietRun]:
        """Async ``generating`` runs with no run or section write since ``before``."""
        ...

    async def waiting_async_runs(
        self, tx: Tx, before: datetime, after: UUID | None, limit: int
    ) -> list[WaitingRun]:
        """Async runs in ``suspended`` or ``awaiting_outline_approval``, untouched since ``before``.

        Keyset-paged by run id: ``after`` is the last id of the previous page. A run with no
        ``workflow_id`` is synchronous and never waits, so it is not listed. Quota pauses and
        freeze pauses (``tenant_suspended``) are listed too: each has a workflow, and each is as
        lost as any other when it has none.
        """
        ...

    async def waiting_async_run(self, tx: Tx, run_id: UUID) -> WaitingRun | None:
        """The run again, if it is still ``suspended`` or ``awaiting_outline_approval``."""
        ...

    async def referenced_content_refs(self, tx: Tx, section_ids: list[UUID]) -> set[str]:
        """Every ``content_ref`` that a version of one of ``section_ids`` holds.

        The orphan-object sweep's one question about the database: is this object referenced? Read
        by section (``uq_section_version`` leads with it), inside the tenant's RLS.
        """
        ...

    async def has_artefacts(self, tx: Tx) -> bool:
        """Whether the bound tenant has any artefact row (guards against an empty read)."""
        ...

    async def has_section_versions(self, tx: Tx) -> bool:
        """Whether the bound tenant has any section version row (a guard against an empty read)."""
        ...

    async def fail_artefact(
        self, tx: Tx, artefact_id: UUID, now: datetime
    ) -> FailedArtefact | None:
        """Artefact and its non-terminal run to ``failed`` / ``internal``; ``None`` if it moved."""
        ...

    async def fail_regeneration_run(
        self, tx: Tx, run_id: UUID, now: datetime
    ) -> FailedArtefact | None:
        """A ``pending`` regeneration run to ``failed`` / ``internal``; the artefact is not touched.

        The artefact keeps its current version (AS-7). ``None`` if the run moved on.
        """
        ...

    async def clear_idempotency_keys(self, tx: Tx, before: datetime) -> int:
        """Set ``idempotency_key`` NULL on runs created before ``before``; rows changed (RUN-3)."""
        ...

    async def delete_orphan_retrieval_sets(self, tx: Tx, before: datetime, limit: int) -> int:
        """Delete sets with no artefact, no section version, created before ``before``."""
        ...

    async def delete_stale_checkpoints(self, tx: Tx, before: datetime) -> int:
        """Delete checkpoints created before ``before`` whose section is no longer generating."""
        ...
