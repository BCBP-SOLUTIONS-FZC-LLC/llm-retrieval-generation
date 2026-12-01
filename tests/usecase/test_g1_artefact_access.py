"""#102: a tender-less artefact is authorized on the collections its sets recorded (ART-10).

Hostile reading: a second member, a revoked creator, an unreadable record, a scope-store outage.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from tests.support_generation import (
    USER,
    FakeReadRepo,
    FakeRetrievalRepo,
    FakeScope,
    FakeStore,
    FakeTx,
    identity,
    make_artefact,
    make_retrieval_view,
    make_section,
    make_section_version,
    make_version,
)

from rag.application.generation.queries import (
    GetArtefact,
    GetRetrievalSet,
    GetSectionVersionContent,
    GetVersion,
    ListSections,
    ListVersions,
    RenderArtefact,
)
from rag.application.shared.scope import ScopeTarget
from rag.domain.generation.access import RecordedCollections
from rag.domain.generation.retrieval import RetrievalSetView
from rag.domain.shared.enums import ArtefactKind, GrantLevel
from rag.domain.shared.errors import DomainError, ErrorCode
from rag.domain.shared.identity import RequestIdentity

COL_A, COL_B, COL_RESOLVED_ONLY = uuid4(), uuid4(), uuid4()
OTHER = UUID("0a3f0000-0000-7000-8000-0000000000b2")


def colleague() -> RequestIdentity:
    return RequestIdentity(tenant_id=identity().tenant_id, principal_id=OTHER)


class GrantScope(FakeScope):
    """Grants exactly ``granted``; an empty ``granted`` is an empty scope (SCOPE-6)."""

    def __init__(self, granted: set[UUID], outage: bool = False) -> None:
        super().__init__(
            DomainError(ErrorCode.SCOPE_STORE_UNAVAILABLE) if outage else None, granted=granted
        )


class Rig:
    def __init__(self, scope: GrantScope, recorded: RecordedCollections | None) -> None:
        self.repo, self.tx, self.scope, self.store = FakeReadRepo(), FakeTx(), scope, FakeStore()
        self.art = make_artefact(tender_id=None, kind=ArtefactKind.ANSWER, created_by=USER)
        sec = make_section(self.art.id, 1, tender_section_ref=None)
        self.sv = make_section_version(sec.id, uuid4(), b"text")
        self.art.current_version_id = make_version(self.art.id, 1).id
        self.repo.artefacts[self.art.id] = self.art
        self.repo.versions = [make_version(self.art.id, 1)]
        self.repo.sections, self.repo.section_versions = [sec], [self.sv]
        self.sec = sec
        self.store.objects[self.sv.content_ref] = b"text"
        if recorded is not None:
            self.repo.recorded[self.art.id] = recorded

    def routes(self) -> dict[str, Callable[[RequestIdentity], Awaitable[object]]]:
        a, t, r, s = self.art.id, self.tx, self.repo, self.scope
        return {
            "A-1": lambda i: GetArtefact(t, r, s).execute(i, a),
            "A-2": lambda i: ListVersions(t, r, s).execute(i, a),
            "A-3": lambda i: GetVersion(t, r, s).execute(i, a, 1),
            "A-4": lambda i: ListSections(t, r, s).execute(i, a),
            "A-8": lambda i: RenderArtefact(t, r, s).execute(i, a),
            "A-9": lambda i: GetSectionVersionContent(t, r, s, self.store).execute(
                i, a, str(self.sec.id), 1
            ),
        }


ROUTES = ["A-1", "A-2", "A-3", "A-4", "A-8", "A-9"]
BUILT_FROM_A = RecordedCollections(chunk_collection_ids=(COL_A, COL_A))


def _outcome(code: ErrorCode | None, err: DomainError | None) -> ErrorCode | None:
    return None if err is None else err.code


async def _run(rig: Rig, route: str, who: RequestIdentity) -> DomainError | None:
    try:
        await rig.routes()[route](who)
    except DomainError as exc:
        return exc
    return None


@pytest.mark.parametrize("route", ROUTES)
async def test_non_entitled_member_gets_404_on_every_read(route: str) -> None:
    rig = Rig(GrantScope({COL_B}), BUILT_FROM_A)  # the colleague holds B, the answer came from A
    err = await _run(rig, route, colleague())
    assert err is not None and err.code is ErrorCode.ARTEFACT_NOT_FOUND
    assert rig.scope.calls[-1][1] == ScopeTarget(collection_ids=(COL_A,))
    assert rig.scope.calls[-1][2] is GrantLevel.ANSWER


@pytest.mark.parametrize("route", ROUTES)
async def test_entitled_member_who_is_not_the_creator_passes_the_check(route: str) -> None:
    rig = Rig(GrantScope({COL_A}), BUILT_FROM_A)
    err = await _run(rig, route, colleague())
    # A-8 always ends 503 RENDERER_UNAVAILABLE after the check; every other route is 200
    assert (err.code if err else None) is (
        ErrorCode.RENDERER_UNAVAILABLE if route == "A-8" else None
    )


@pytest.mark.parametrize("route", ROUTES)
async def test_revoked_creator_gets_404_there_is_no_creator_exemption(route: str) -> None:
    rig = Rig(GrantScope({COL_B}), BUILT_FROM_A)
    err = await _run(rig, route, identity())  # identity() is the creator
    assert err is not None and err.code is ErrorCode.ARTEFACT_NOT_FOUND


@pytest.mark.parametrize("route", ROUTES)
async def test_nothing_recorded_only_the_creator_passes(route: str) -> None:
    rig = Rig(GrantScope({COL_A}), None)  # a pending shell, a refusal, a failed run
    err = await _run(rig, route, colleague())
    assert err is not None and err.code is ErrorCode.ARTEFACT_NOT_FOUND
    assert rig.scope.calls == []  # a stranger never reaches the scope store
    own = await _run(rig, route, identity())
    assert (own.code if own else None) is (
        ErrorCode.RENDERER_UNAVAILABLE if route == "A-8" else None
    )


async def test_nothing_recorded_creator_with_an_empty_scope_still_gets_404() -> None:
    rig = Rig(GrantScope(set()), None)
    err = await _run(rig, "A-1", identity())
    assert err is not None and err.code is ErrorCode.ARTEFACT_NOT_FOUND


@pytest.mark.parametrize("route", ROUTES)
async def test_scope_store_outage_is_the_503_never_a_pass(route: str) -> None:
    rig = Rig(GrantScope({COL_A}, outage=True), BUILT_FROM_A)
    err = await _run(rig, route, colleague())
    assert err is not None and err.code is ErrorCode.SCOPE_STORE_UNAVAILABLE


async def test_named_collections_count_and_resolved_ones_do_not() -> None:
    rec = RecordedCollections(
        chunk_collection_ids=(COL_A,),
        filter_sets=(
            {"collection_ids": [str(COL_B)], "resolved_collection_ids": [str(COL_RESOLVED_ONLY)]},
        ),
    )
    rig = Rig(GrantScope({COL_A, COL_B}), rec)  # holds A and B, not the merely resolved one
    assert await _run(rig, "A-1", colleague()) is None
    assert rig.scope.calls[-1][1].collection_ids == tuple(sorted((COL_A, COL_B)))


@pytest.mark.parametrize(
    "filter_sets",
    [
        ({"collection_ids": ["not-a-uuid"]},),
        ({"collection_ids": "oops"},),
        ({"collection_ids": [str(COL_A), None]},),
    ],
)
async def test_an_unreadable_record_is_404_for_everyone_even_the_creator(
    filter_sets: tuple[dict[str, object], ...],
) -> None:
    rig = Rig(GrantScope({COL_A}), RecordedCollections((COL_A,), filter_sets))
    for who in (identity(), colleague()):
        err = await _run(rig, "A-1", who)
        assert err is not None and err.code is ErrorCode.ARTEFACT_NOT_FOUND


async def test_a_tender_bound_artefact_is_still_checked_on_its_tender() -> None:
    rig = Rig(GrantScope({COL_A}), BUILT_FROM_A)
    tender = uuid4()
    rig.repo.artefacts[rig.art.id] = make_artefact(id=rig.art.id, tender_id=tender)
    # tender-bound: the scope double only knows collections, an empty target passes through it
    rig.scope = GrantScope({COL_A})
    await GetArtefact(rig.tx, rig.repo, rig.scope).execute(colleague(), rig.art.id)
    assert rig.scope.calls[-1][1] == ScopeTarget(tender_id=tender)


# --- #59: R-5 also checks the resolved collections ----------------------------------------------
def _set(*, chunks: bool, resolved: object, named: list[str] | None = None) -> RetrievalSetView:
    v = make_retrieval_view(COL_A)
    fs: dict[str, object] = {"collection_ids": named or []}
    if resolved is not ...:
        fs["resolved_collection_ids"] = resolved
    return RetrievalSetView(
        replace(v.retrieval_set, filter_set=fs), v.chunks if chunks else (), v.purges
    )


async def _r5(view: RetrievalSetView, scope: GrantScope) -> DomainError | None:
    try:
        await GetRetrievalSet(FakeTx(), FakeRetrievalRepo(view), scope).execute(
            colleague(), view.retrieval_set.id
        )
    except DomainError as exc:
        return exc
    return None


async def test_r5_zero_chunk_set_with_resolved_collections_the_caller_cannot_see_is_404() -> None:
    err = await _r5(_set(chunks=False, resolved=[str(COL_B)]), GrantScope({COL_A}))
    assert err is not None and err.code is ErrorCode.RETRIEVAL_SET_NOT_FOUND


async def test_r5_only_the_unused_resolved_collection_is_ungranted_is_404() -> None:
    view = _set(chunks=True, resolved=[str(COL_A), str(COL_RESOLVED_ONLY)])
    err = await _r5(view, GrantScope({COL_A}))  # chunks are from A, which the caller holds
    assert err is not None and err.code is ErrorCode.RETRIEVAL_SET_NOT_FOUND


async def test_r5_full_grants_pass_and_the_target_has_every_kind() -> None:
    scope = GrantScope({COL_A, COL_B})
    view = _set(chunks=True, resolved=[str(COL_B)], named=[str(COL_A)])
    assert await _r5(view, scope) is None
    assert set(scope.calls[-1][1].collection_ids) == {COL_A, COL_B}


@pytest.mark.parametrize("resolved", ["oops", ["not-a-uuid"], [str(COL_A), 7]])
async def test_r5_malformed_resolved_list_is_404(resolved: object) -> None:
    err = await _r5(_set(chunks=True, resolved=resolved), GrantScope({COL_A}))
    assert err is not None and err.code is ErrorCode.RETRIEVAL_SET_NOT_FOUND


async def test_r5_a_set_recorded_before_the_key_existed_still_reads() -> None:
    assert await _r5(_set(chunks=True, resolved=...), GrantScope({COL_A})) is None
