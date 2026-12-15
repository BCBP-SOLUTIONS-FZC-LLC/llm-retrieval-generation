"""Engine section writes: a run or section that is gone, a terminal run, a lost gate write."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from rag.domain.shared.enums import OutlineState, SectionState
from rag.engine import sections
from rag.engine.errors import RunGone
from rag.engine.sections import GapDraft, SectionDraft

ARTEFACT = uuid4()


class _Tx:
    async def run_in_tx(self, fn: Any, *, read_only: bool = False) -> Any:
        return await fn(object())


def _run(**kw: Any) -> Any:
    base: dict[str, Any] = {
        "artefact_id": ARTEFACT,
        "tenant_id": uuid4(),
        "is_terminal": False,
        "created_at": None,
        "gate_expires_at": None,
        "outline_state": OutlineState.NONE if hasattr(OutlineState, "NONE") else None,
        "outline_version": None,
        "status": "running",
        "record_version": 1,
        "outline_written": lambda now: None,
    }
    return SimpleNamespace(**(base | kw))


def _section(**kw: Any) -> Any:
    base: dict[str, Any] = {"artefact_id": ARTEFACT, "id": uuid4(), "state": SectionState.PENDING}
    return SimpleNamespace(**(base | kw))


def _ctx(run: Any = None, section: Any = None, **engine: Any) -> Any:
    async def get_run(tx: Any, run_id: Any, lock: bool = False) -> Any:
        return run

    async def get_section(tx: Any, section_id: Any, lock: bool = False) -> Any:
        return section

    services = SimpleNamespace(
        tx=_Tx(),
        runs=SimpleNamespace(get_run=get_run, **engine.pop("runs", {})),
        engine=SimpleNamespace(get_section=get_section, **engine),
        clock=SimpleNamespace(now=lambda: datetime(2026, 12, 15, tzinfo=UTC)),
        review_gate_days=1,
    )
    return SimpleNamespace(services=services, run_id=uuid4(), tenant_id=uuid4(), input=None)


async def test_a_run_that_is_gone_cannot_begin_or_load_a_section() -> None:
    with pytest.raises(RunGone):
        await sections.begin_section(_ctx(run=None), uuid4())
    with pytest.raises(RunGone):
        await sections.load_section_text(_ctx(run=None), uuid4())


async def test_a_terminal_run_skips_the_section_and_a_missing_section_is_gone() -> None:
    assert await sections.begin_section(_ctx(run=_run(is_terminal=True)), uuid4()) is False
    with pytest.raises(RunGone):
        await sections.begin_section(_ctx(run=_run(), section=None), uuid4())


async def test_a_section_already_generating_is_taken_over_by_the_retry() -> None:
    async def done(tx: Any, section_id: Any, created: Any) -> bool:
        return False

    ctx = _ctx(
        run=_run(), section=_section(state=SectionState.GENERATING), section_done_in_run=done
    )
    assert await sections.begin_section(ctx, uuid4()) is True


_DRAFT = SectionDraft.__new__(SectionDraft)
_GAP = GapDraft("no_input")


@pytest.mark.parametrize(
    "call",
    [
        lambda ctx, sid: sections.save_section(ctx, sid, _DRAFT),
        lambda ctx, sid: sections.save_section_gap(ctx, sid, _GAP),
        lambda ctx, sid: sections.fail_section(ctx, sid, "internal"),
    ],
    ids=["save_section", "save_section_gap", "fail_section"],
)
async def test_a_section_write_refuses_a_missing_section_and_skips_a_closed_one(call: Any) -> None:
    with pytest.raises(RunGone):
        await call(_ctx(run=_run(), section=None), uuid4())
    other_artefact = _section(artefact_id=uuid4())
    with pytest.raises(RunGone):
        await call(_ctx(run=_run(), section=other_artefact), uuid4())
    terminal = await call(_ctx(run=_run(is_terminal=True), section=_section()), uuid4())
    assert terminal.skipped_terminal is True
    settled = await call(_ctx(run=_run(), section=_section(state=SectionState.COMPLETE)), uuid4())
    assert settled.skipped_terminal is True


async def test_a_gate_write_that_loses_its_row_lock_fails_loudly() -> None:
    async def replace_outline(tx: Any, artefact_id: Any, tenant_id: Any, entries: Any) -> list[Any]:
        return []

    async def list_sections(tx: Any, artefact_id: Any) -> list[Any]:
        return []

    async def save_gate(tx: Any, run: Any, **kw: Any) -> None:
        return None

    ctx = _ctx(
        run=_run(),
        replace_outline=replace_outline,
        list_sections=list_sections,
        runs={"save_gate": save_gate},
    )
    with pytest.raises(RuntimeError, match="changed under its own lock"):
        await sections.save_outline(ctx, [], gated=True)
