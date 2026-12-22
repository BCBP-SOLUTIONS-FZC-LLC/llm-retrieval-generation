"""restore_check live adapters (LLD 18.9): checks 1 and 3 over their live probes."""

from __future__ import annotations

from uuid import uuid4

from rag.infrastructure.ops import restore_check as rc


class FakeReader:
    def __init__(self, n: int) -> None:
        self.n = n
        self.args: tuple[object, ...] = ()

    async def count_generation(self, *args: object) -> int:
        self.args = args
        return self.n


async def test_qdrant_probe_counts_the_active_generation_through_the_reader() -> None:
    reader = FakeReader(7)
    c = rc.CollectionRow(uuid4(), uuid4(), "phys", "shard", 3)
    assert await rc.QdrantPointProbe(reader).live_points(c) == 7
    assert reader.args == ("phys", "shard", c.tenant_id, c.id, 3)


async def test_a_wired_probe_and_store_leave_nothing_unchecked() -> None:
    class Src:
        async def tenants(self) -> list:
            return [uuid4()]

        async def collections(self, t):  # type: ignore[no-untyped-def]
            return [rc.CollectionRow(t, uuid4(), "p", "s", 1)]

        async def content_refs(self, t) -> list:  # type: ignore[no-untyped-def]
            return []

        async def marker_epochs(self, t):  # type: ignore[no-untyped-def]
            return {}, 0

    r = await rc.run_checks(Src(), rc.QdrantPointProbe(FakeReader(2)), None)  # type: ignore[arg-type]
    assert r.collections_checked == 1 and not r.findings
    assert r.unchecked == [] and r.ok
