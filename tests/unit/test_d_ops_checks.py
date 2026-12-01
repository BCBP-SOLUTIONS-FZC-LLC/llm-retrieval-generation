"""restore_check (LLD 18.9) and rls_check with fakes: pass, fail and cannot-answer."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from rag.infrastructure.ops import restore_check as rc
from rag.infrastructure.ops import rls_check

T = uuid4()
COLL = rc.CollectionRow(T, uuid4(), "phys", "shard", 3)


class FakeSource:
    def __init__(self, refs: list[str]) -> None:
        self.refs = refs

    async def tenants(self) -> list[UUID]:
        return [T]

    async def collections(self, tenant_id: UUID) -> list[rc.CollectionRow]:
        return [COLL]

    async def content_refs(self, tenant_id: UUID) -> list[str]:
        return self.refs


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


async def test_all_checks_pass_but_the_unbuilt_purge_epoch_check_still_blocks() -> None:
    r = await rc.run_checks(FakeSource(["a"]), Points(5), Objects({"a"}))
    assert r.findings == [] and (r.collections_checked, r.content_refs_checked) == (1, 1)
    assert r.unchecked and not r.ok  # exit 2 until check (2) exists (LLD names no column)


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
