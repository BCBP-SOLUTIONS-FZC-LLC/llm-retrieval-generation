"""#88: a synchronous shell no workflow will ever finish is failed by the orphan sweep."""

from __future__ import annotations

from uuid import uuid4

from tests.support_workflows import TENANT, USER, FakeWorkflows, QueueNames
from tests.usecase import test_sweeps as sw

from rag.application.workflows.bridges import OrphanRestarter
from rag.domain.generation.ops import StuckArtefact
from rag.infrastructure.config import Settings

QUEUES = QueueNames("q", "q-ent", "q-strict")


def sync_shell() -> StuckArtefact:
    return StuckArtefact(uuid4(), None, uuid4(), USER, None, {"synchronous": True})


async def run_sweep(restarter: OrphanRestarter) -> tuple[object, sw.Repo, list[str]]:
    k = sw.kit(TENANT)
    repo = sw.Repo(k["scope"])
    repo.pending[TENANT] = [sync_shell()]
    sweep, events, _ = sw.orphan(restarter, repo, k)  # type: ignore[arg-type]
    out = await sweep.run()
    return out, repo, [e.type for e in events.events]


async def test_a_sync_shell_is_failed_and_announced_and_nothing_is_started() -> None:
    engine = FakeWorkflows()
    out, repo, types = await run_sweep(OrphanRestarter(engine, QUEUES))  # type: ignore[arg-type]
    assert out.affected == 1 and len(repo.failed) == 1  # type: ignore[attr-defined]
    assert types == ["GenerationFailed"] and engine.starts == []


async def test_a_sync_shell_is_failed_even_when_no_workflow_client_is_wired() -> None:
    engine = FakeWorkflows(available=False)
    out, repo, types = await run_sweep(OrphanRestarter(engine, QUEUES))  # type: ignore[arg-type]
    assert out.skipped is None and len(repo.failed) == 1 and types == ["GenerationFailed"]  # type: ignore[attr-defined]


async def test_an_async_run_is_never_failed_while_no_engine_is_wired() -> None:
    """The other half of the rule: no engine means no verdict on a run that needs a restart."""
    engine = FakeWorkflows(available=False)
    k = sw.kit(TENANT)
    repo = sw.Repo(k["scope"])
    repo.pending[TENANT] = [
        StuckArtefact(uuid4(), uuid4(), uuid4(), USER, "wf", {"kind": "document"})
    ]
    sweep, events, _ = sw.orphan(OrphanRestarter(engine, QUEUES), repo, k)  # type: ignore[arg-type]
    await sweep.run()
    assert repo.failed == [] and events.events == []


def test_the_orphan_cutoff_stays_above_the_request_timeout() -> None:
    """A live synchronous request must never look like an orphan (config pin, #88)."""
    s = Settings()
    assert s.orphan_pending_seconds > s.request_timeout_seconds
