"""restore_check (LLD 18.9) and rls_check with fakes: pass, fail and cannot-answer."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from rag.infrastructure.ops import restore_check as rc
from rag.infrastructure.ops import rls_check

T = uuid4()
COLL = rc.CollectionRow(T, uuid4(), "phys", "shard", 3)


class FakeSource:
    def __init__(
        self, refs: list[str], markers: dict[UUID, int] | None = None, legacy: int = 0
    ) -> None:
        self.refs, self.markers, self.legacy = refs, markers or {}, legacy

    async def tenants(self) -> list[UUID]:
        return [T]

    async def collections(self, tenant_id: UUID) -> list[rc.CollectionRow]:
        return [COLL]

    async def content_refs(self, tenant_id: UUID) -> list[str]:
        return self.refs

    async def marker_epochs(self, tenant_id: UUID) -> tuple[dict[UUID, int], int]:
        return self.markers, self.legacy


class Points:
    def __init__(self, n: int | Exception) -> None:
        self.n = n

    async def live_points(self, collection: rc.CollectionRow) -> int:
        if isinstance(self.n, Exception):
            raise self.n
        return self.n


class Objects:
    def __init__(self, present: set[str], boom: bool = False) -> None:
        self.present, self.boom = present, boom

    async def exists(self, tenant_id: UUID, content_ref: str) -> bool:
        if self.boom:
            raise ConnectionError("s3 down")
        return content_ref in self.present


async def test_all_three_checks_pass_and_the_run_is_ok() -> None:
    r = await rc.run_checks(FakeSource(["a"], {COLL.id: 0}), Points(5), Objects({"a"}))
    assert r.findings == [] and (r.collections_checked, r.content_refs_checked) == (1, 1)
    assert r.purge_epochs_checked == 1 and r.unchecked == [] and r.ok


async def test_a_collection_epoch_ahead_of_or_equal_to_its_markers_passes() -> None:
    c = rc.CollectionRow(T, uuid4(), "phys", "shard", 3, purge_epoch=7)

    class Src(FakeSource):
        async def collections(self, tenant_id: UUID) -> list[rc.CollectionRow]:
            return [c]

    r = await rc.run_checks(Src([], {c.id: 7}), Points(1), Objects(set()))
    assert r.ok and r.purge_epochs_checked == 1


async def test_a_collection_epoch_behind_a_marker_is_a_finding() -> None:
    c = rc.CollectionRow(T, uuid4(), "phys", "shard", 3, purge_epoch=4)

    class Src(FakeSource):
        async def collections(self, tenant_id: UUID) -> list[rc.CollectionRow]:
            return [c]

    r = await rc.run_checks(Src([], {c.id: 6}), Points(1), Objects(set()))
    assert not r.ok and len(r.findings) == 1
    assert "is at 4, behind a purge marker at 6" in r.findings[0]


async def test_a_marker_for_a_collection_the_corpus_lacks_is_a_finding() -> None:
    ghost = uuid4()
    r = await rc.run_checks(FakeSource([], {ghost: 1}), Points(1), Objects(set()))
    assert not r.ok and "does not have" in r.findings[0]


async def test_markers_without_an_epoch_leave_the_run_unchecked_so_it_fails_closed() -> None:
    r = await rc.run_checks(FakeSource([], {}, legacy=3), Points(1), Objects(set()))
    assert r.legacy_markers == 3 and r.purge_epochs_checked == 0 and r.findings == []
    assert not r.ok and "3 purge markers have no epoch" in r.unchecked[0]


async def test_no_tenants_leaves_the_run_unchecked_so_it_fails_closed() -> None:
    class NoTenants(FakeSource):
        async def tenants(self) -> list[UUID]:
            return []

    r = await rc.run_checks(NoTenants([]), Points(1), Objects(set()))
    assert not r.ok and "none found" in r.unchecked[0]


async def test_a_generation_with_no_live_points_is_a_finding() -> None:
    r = await rc.run_checks(FakeSource([]), Points(0), Objects(set()))
    assert len(r.findings) == 1 and "no live points" in r.findings[0]


async def test_qdrant_that_cannot_answer_is_a_finding_not_a_pass() -> None:
    r = await rc.run_checks(FakeSource([]), Points(TimeoutError()), Objects(set()))
    assert "cannot be read (TimeoutError)" in r.findings[0]


async def test_the_unwired_probe_fails_every_collection() -> None:
    r = await rc.run_checks(FakeSource([]), rc.UnwiredPointProbe(), Objects(set()))
    assert "NotImplementedError" in r.findings[0]


async def test_a_dangling_content_ref_is_a_finding() -> None:
    r = await rc.run_checks(FakeSource(["a", "gone"]), Points(1), Objects({"a"}))
    assert r.findings == [f"s3: gone: missing (tenant {T})"]


async def test_s3_that_cannot_answer_is_a_finding() -> None:
    r = await rc.run_checks(FakeSource(["a"]), Points(1), Objects(set(), boom=True))
    assert "cannot be read (ConnectionError)" in r.findings[0]


async def test_main_rejects_arguments() -> None:
    assert await rc.main(["x"]) == 64
    assert await rls_check.main(["x"]) == 64


def row(name: str, rls: bool = True, forced: bool = True, policy: bool = True) -> dict[str, object]:
    return {"relname": name, "rls": rls, "forced": forced, "policy": policy}


def test_rls_sound_instance_has_no_violations() -> None:
    assert (
        rls_check.violations("g", [row("artefacts"), row("outbox_events", False, False, False)])
        == []
    )


@pytest.mark.parametrize(
    ("bad", "expected"),
    [
        (row("artefacts", rls=False), "g.artefacts: RLS not enabled"),
        (row("artefacts", forced=False), "g.artefacts: RLS not forced"),
        (row("artefacts", policy=False), "g.artefacts: no policy"),
        (
            row("scratch", False, False, False),
            "g.scratch: RLS not enabled, RLS not forced, no policy",
        ),
    ],
)
def test_rls_each_missing_property_is_named(bad: dict[str, object], expected: str) -> None:
    assert rls_check.violations("g", [row("sessions"), bad]) == [expected]


def test_rls_an_empty_catalog_is_a_violation() -> None:
    assert (
        "no tables seen"
        in rls_check.violations("g", [row("outbox_events", False, False, False)])[0]
    )


async def test_rls_run_checks_reports_both_halves() -> None:
    class P:
        pass

    async def chain() -> bool:
        return False

    async def fake_check(instance: str, pool: object) -> list[str]:
        return [f"{instance}: x"]

    orig = rls_check.check_database
    rls_check.check_database = fake_check  # type: ignore[assignment]
    try:
        problems, ok = await rls_check.run_checks({"a": P(), "b": P()}, chain)  # type: ignore[dict-item]
    finally:
        rls_check.check_database = orig
    assert problems == ["a: x", "b: x"] and ok is False
