"""#102 on A-5, A-6, A-7 and W-2..W-7: a tender-less artefact needs the collections it came from.

A non-entitled member gets 404 and nothing is written; an entitled one is let through.
"""

from __future__ import annotations

from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from tests.support_workflows import TENANT, USER, WfRig, seed_document
from tests.usecase.test_regeneration import Doc, a5, a6, open_conflict, seed

from rag.application.workflows.signals import OutlineEdit
from rag.domain.generation.access import RecordedCollections
from rag.domain.shared.enums import ArtefactKind, ConflictResolution, RunStatus
from rag.domain.shared.errors import DomainError, ErrorCode
from rag.domain.shared.identity import RequestIdentity

COL_A, COL_B = uuid4(), uuid4()
OTHER = UUID("0a3f0000-0000-7000-8000-0000000000b2")
CREATOR = RequestIdentity(tenant_id=TENANT, principal_id=USER, plan="pro")
COLLEAGUE = RequestIdentity(tenant_id=TENANT, principal_id=OTHER, plan="pro")


def tenderless(r: WfRig, doc: Doc, recorded: RecordedCollections | None) -> None:
    r.world.artefacts[doc.artefact.id] = replace(r.world.artefacts[doc.artefact.id], tender_id=None)
    if recorded is not None:
        r.world.recorded[doc.artefact.id] = recorded


def writes(r: WfRig) -> tuple[int, int, int, int]:
    w = r.world
    return len(w.runs), len(w.events), len(w.audit.entries), len(r.workflows.starts)


async def code_of(coro) -> ErrorCode | None:  # noqa: ANN001
    try:
        await coro
    except DomainError as exc:
        return exc.code
    return None


BUILT_FROM_A = RecordedCollections(chunk_collection_ids=(COL_A,))


# --- A-5 / A-6 / A-7 --------------------------------------------------------------------------
async def test_a5_non_entitled_member_gets_404_and_nothing_is_written() -> None:
    r = WfRig()
    doc = seed(r, kind=ArtefactKind.ANSWER)
    tenderless(r, doc, BUILT_FROM_A)
    r.scope.granted = {COL_B}
    before = writes(r)
    assert (
        await code_of(r.regenerate_document.execute(COLLEAGUE, a5(doc)))
        is ErrorCode.ARTEFACT_NOT_FOUND
    )
    assert writes(r) == before == (0, 0, 0, 0)


async def test_a5_entitled_member_is_checked_at_generate_level_and_let_through() -> None:
    r = WfRig()
    doc = seed(r, kind=ArtefactKind.ANSWER)
    tenderless(r, doc, BUILT_FROM_A)
    r.scope.granted = {COL_A}
    # past the access check the answer is refused for another reason (A-5 is for documents)
    assert (
        await code_of(r.regenerate_document.execute(COLLEAGUE, a5(doc)))
        is not ErrorCode.ARTEFACT_NOT_FOUND
    )
    assert (
        r.scope.calls[0][1].collection_ids == (COL_A,) and r.scope.calls[0][2].value == "generate"
    )


async def test_a5_a_revoked_creator_is_404_too() -> None:
    r = WfRig()
    doc = seed(r, kind=ArtefactKind.ANSWER)
    tenderless(r, doc, BUILT_FROM_A)
    r.scope.granted = {COL_B}
    assert (
        await code_of(r.regenerate_document.execute(CREATOR, a5(doc)))
        is ErrorCode.ARTEFACT_NOT_FOUND
    )
    assert writes(r) == (0, 0, 0, 0)


async def test_a5_nothing_recorded_only_the_creator_passes() -> None:
    r = WfRig()
    doc = seed(r, kind=ArtefactKind.ANSWER)
    tenderless(r, doc, None)
    r.scope.granted = {COL_A}
    assert (
        await code_of(r.regenerate_document.execute(COLLEAGUE, a5(doc)))
        is ErrorCode.ARTEFACT_NOT_FOUND
    )
    assert writes(r) == (0, 0, 0, 0)
    assert (
        await code_of(r.regenerate_document.execute(CREATOR, a5(doc)))
        is not ErrorCode.ARTEFACT_NOT_FOUND
    )


async def test_a5_scope_store_outage_is_503() -> None:
    r = WfRig()
    doc = seed(r, kind=ArtefactKind.ANSWER)
    tenderless(r, doc, BUILT_FROM_A)
    r.scope.error = DomainError(ErrorCode.SCOPE_STORE_UNAVAILABLE)
    assert (
        await code_of(r.regenerate_document.execute(COLLEAGUE, a5(doc)))
        is ErrorCode.SCOPE_STORE_UNAVAILABLE
    )
    assert writes(r) == (0, 0, 0, 0)


async def test_a6_non_entitled_member_gets_404_and_nothing_is_written() -> None:
    r = WfRig()
    doc = seed(r, kind=ArtefactKind.ANSWER)
    tenderless(r, doc, BUILT_FROM_A)
    r.scope.granted = {COL_B}
    assert (
        await code_of(r.regenerate_section.execute(COLLEAGUE, a6(doc)))
        is ErrorCode.ARTEFACT_NOT_FOUND
    )
    assert writes(r) == (0, 0, 0, 0) and r.world.completions == []


async def test_a7_non_entitled_member_gets_404_and_resolves_nothing() -> None:
    r = WfRig()
    doc = seed(r, kind=ArtefactKind.ANSWER)
    tenderless(r, doc, BUILT_FROM_A)
    c = open_conflict(r, doc)
    r.scope.granted = {COL_B}
    err = await code_of(
        r.resolve_conflict.execute(
            COLLEAGUE, doc.artefact.id, "sec-1", c.id, ConflictResolution.KEEP_ESTABLISHED
        )
    )
    assert err is ErrorCode.ARTEFACT_NOT_FOUND
    assert r.world.conflicts[c.id].resolution is None and r.world.audit.entries == []
    r.scope.granted = {COL_A}
    err = await code_of(  # past the check: an answer has no conflicts (REGEN-4)
        r.resolve_conflict.execute(
            COLLEAGUE, doc.artefact.id, "sec-1", c.id, ConflictResolution.KEEP_ESTABLISHED
        )
    )
    assert err is ErrorCode.FACT_CONFLICT_NOT_FOUND


# --- W-2 .. W-7 on a tender-less run ----------------------------------------------------------
def tenderless_run(r: WfRig, recorded: RecordedCollections | None, **kw: object):  # noqa: ANN202
    art, run, secs = seed_document(r.world, **kw)  # type: ignore[arg-type]
    r.world.artefacts[art.id] = replace(
        r.world.artefacts[art.id], tender_id=None, kind=ArtefactKind.ANSWER
    )
    r.world.runs[run.id] = replace(run, tender_id=None)
    if recorded is not None:
        r.world.recorded[art.id] = recorded
    return art, run


def actions(r: WfRig):  # noqa: ANN202
    edit = OutlineEdit(outline_version=1, sections=())
    return {
        "W-2": lambda who, run: r.state.execute(who, run.id),
        "W-3": lambda who, run: r.approve.execute(who, run.id, 1),
        "W-4": lambda who, run: r.revise.execute(who, run.id, edit),
        "W-5": lambda who, run: r.cancel.execute(who, run.id, "no"),
        "W-7": lambda who, run: r.resume.execute(who, run.id),
    }


@pytest.mark.parametrize("route", ["W-2", "W-3", "W-4", "W-5", "W-7"])
async def test_w_non_entitled_member_gets_404_and_the_run_is_untouched(route: str) -> None:
    r = WfRig()
    _, run = tenderless_run(r, BUILT_FROM_A)
    r.scope.granted = {COL_B}
    before = (writes(r), r.world.runs[run.id])
    assert await code_of(actions(r)[route](COLLEAGUE, run)) is ErrorCode.ARTEFACT_NOT_FOUND
    assert (writes(r), r.world.runs[run.id]) == before  # a stranger cannot end the run either


@pytest.mark.parametrize("route", ["W-2", "W-5"])
async def test_w_entitled_member_passes(route: str) -> None:
    r = WfRig()
    _, run = tenderless_run(r, BUILT_FROM_A)
    r.scope.granted = {COL_A}
    assert await code_of(actions(r)[route](COLLEAGUE, run)) is None


@pytest.mark.parametrize("route", ["W-2", "W-5"])
async def test_w_nothing_recorded_only_the_creator(route: str) -> None:
    r = WfRig()
    _, run = tenderless_run(r, None)
    r.scope.granted = {COL_A}
    assert await code_of(actions(r)[route](COLLEAGUE, run)) is ErrorCode.ARTEFACT_NOT_FOUND
    assert r.world.runs[run.id].status is RunStatus.AWAITING_OUTLINE_APPROVAL
    assert await code_of(actions(r)[route](CREATOR, run)) is None


async def test_w_a_revoked_creator_ends_the_run_scope_revoked_as_asyncs_15() -> None:
    r = WfRig()
    _, run = tenderless_run(r, BUILT_FROM_A)
    r.scope.granted = {COL_B}
    assert await code_of(r.approve.execute(CREATOR, run.id, 1)) is ErrorCode.ARTEFACT_NOT_FOUND
    assert r.world.runs[run.id].status is RunStatus.FAILED


@pytest.mark.parametrize("route", ["W-2", "W-5"])
async def test_w_scope_store_outage_is_503(route: str) -> None:
    r = WfRig()
    _, run = tenderless_run(r, BUILT_FROM_A)
    r.scope.error = DomainError(ErrorCode.SCOPE_STORE_UNAVAILABLE)
    assert await code_of(actions(r)[route](CREATOR, run)) is ErrorCode.SCOPE_STORE_UNAVAILABLE
    assert r.world.runs[run.id].status is RunStatus.AWAITING_OUTLINE_APPROVAL


async def test_w_a_creator_only_downgraded_is_hidden_but_the_run_is_not_ended() -> None:
    r = WfRig()
    _, run = tenderless_run(r, BUILT_FROM_A)
    r.scope.error = DomainError(ErrorCode.GRANT_LEVEL_INSUFFICIENT)
    before = r.world.runs[run.id].status
    assert await code_of(r.approve.execute(CREATOR, run.id, 1)) is ErrorCode.ARTEFACT_NOT_FOUND
    assert r.world.runs[run.id].status is before  # downgraded is not revoked (ASYNC-15)
