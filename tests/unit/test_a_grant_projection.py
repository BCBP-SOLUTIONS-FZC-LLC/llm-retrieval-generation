"""CG-11 / LD-21: the resolver hands each TAC-4 answer to an optional projector, best effort."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

import pytest
from tests.support_scope import TENANT, USER, DictCache, FakeStore, FakeTac4, principal, row

from rag.corpusscope import Level, ScopeNotFound, ScopeRequest, ScopeResolver
from rag.corpusscope.errors import TenderAccessUnavailable


class Projector:
    """Records calls; ``mode`` makes it fail or hang."""

    def __init__(self, mode: str = "ok") -> None:
        self.calls: list[tuple[UUID, UUID, UUID, Level | None]] = []
        self.batches: list[Mapping[UUID, tuple[Level | None, datetime]]] = []
        self.mode = mode
        self.running = self.peak = 0

    async def project(
        self,
        tenant_id: UUID,
        principal_id: UUID,
        answers: Mapping[UUID, tuple[Level | None, datetime]],
    ) -> None:
        self.batches.append(answers)
        for collection_id, (level, _) in answers.items():
            self.calls.append((tenant_id, collection_id, principal_id, level))
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            if self.mode == "fail":
                raise ConnectionError("db down")
            if self.mode == "hang":
                await asyncio.sleep(3600)
        finally:
            self.running -= 1


def build(rows, tac4, projector, cache=None) -> ScopeResolver:
    return ScopeResolver(
        store=FakeStore(rows),
        tac4=tac4,
        cache=cache,
        projector=projector,
        store_timeout_seconds=0.5,
    )


async def drain(r: ScopeResolver) -> None:
    await asyncio.gather(*list(r._projections), return_exceptions=True)


async def test_tac4_answer_is_projected_with_the_local_level() -> None:
    c = row("tender", restricted=True)
    p = Projector()
    r = build([c], FakeTac4({c.tender_id: "view"}), p)
    await r.resolve(principal("member"), ScopeRequest(tender_id=c.tender_id))
    await drain(r)
    assert p.calls == [(TENANT, c.id, USER, Level.ANSWER)]


async def test_no_access_is_projected_as_none_even_though_the_request_is_404() -> None:
    c = row("tender", restricted=True)
    p = Projector()
    r = build([c], FakeTac4({c.tender_id: None}), p)
    with pytest.raises(ScopeNotFound):
        await r.resolve(principal("member"), ScopeRequest(tender_id=c.tender_id))
    await drain(r)
    assert p.calls == [(TENANT, c.id, USER, None)]


async def test_scope_cache_hit_does_not_project() -> None:
    c = row("tender", restricted=True)
    p = Projector()
    r = build([c], FakeTac4({c.tender_id: "edit"}), p, DictCache())
    req = ScopeRequest(tender_id=c.tender_id)
    await r.resolve(principal("member"), req)
    await drain(r)
    await r.resolve(principal("member"), req)  # served from the scope cache
    await drain(r)
    assert len(p.calls) == 1


async def test_unreadable_tac4_does_not_project() -> None:
    c = row("tender", restricted=True)
    tac4, p = FakeTac4({c.tender_id: "view"}), Projector()
    tac4.error = True
    r = build([c], tac4, p)
    with pytest.raises(TenderAccessUnavailable):
        await r.resolve(principal("member"), ScopeRequest(tender_id=c.tender_id))
    await drain(r)
    assert p.calls == []


async def test_unknown_label_and_ordinary_collections_are_not_projected() -> None:
    odd, plain = row("tender", restricted=True), row("tender")
    p = Projector()
    r = build([odd, plain], FakeTac4({odd.tender_id: "owner"}), p)
    await r.resolve(principal("member"), ScopeRequest(collection_ids=(plain.id,)))
    with pytest.raises(ScopeNotFound):
        await r.resolve(principal("member"), ScopeRequest(tender_id=odd.tender_id))
    await drain(r)
    assert p.calls == [
        (TENANT, odd.id, USER, None)
    ]  # unknown label confers nothing: like no access
    # (the ordinary tender never reached TAC-4 and left no call)


async def test_no_projector_is_fine() -> None:
    c = row("tender", restricted=True)
    r = build([c], FakeTac4({c.tender_id: "view"}), None)
    token = await r.resolve(principal("member"), ScopeRequest(tender_id=c.tender_id))
    assert token.level is Level.ANSWER


@pytest.mark.parametrize("mode", ["fail", "hang"])
async def test_a_failing_or_hanging_projector_never_fails_or_delays_the_request(mode: str) -> None:
    c = row("tender", restricted=True)
    r = build([c], FakeTac4({c.tender_id: "view"}), Projector(mode))
    token = await asyncio.wait_for(
        r.resolve(principal("member"), ScopeRequest(tender_id=c.tender_id)), 1
    )
    assert token.level is Level.ANSWER
    await r.aclose()


async def test_projection_is_bounded_four_at_a_time_and_32_live_then_dropped() -> None:
    """Best effort: never queue without bound, never slow the authoritative read."""
    c = row("tender", restricted=True)
    p = Projector("hang")
    r = build([c], FakeTac4({c.tender_id: "view"}), p)
    for _ in range(40):
        await asyncio.wait_for(
            r.resolve(principal("member"), ScopeRequest(tender_id=c.tender_id)), 1
        )
    await asyncio.sleep(0.05)
    assert len(r._projections) == 32  # the other 8 were dropped, not queued
    assert p.peak == 4  # the semaphore, not the task count, bounds the writes
    await r.aclose()


async def test_aclose_cancels_and_awaits_the_live_projections() -> None:
    c = row("tender", restricted=True)
    p = Projector("hang")
    r = build([c], FakeTac4({c.tender_id: "view"}), p)
    await r.resolve(principal("member"), ScopeRequest(tender_id=c.tender_id))
    await asyncio.sleep(0)
    tasks = list(r._projections)
    assert tasks and not any(t.done() for t in tasks)
    await r.aclose()
    assert all(t.done() for t in tasks) and not r._projections


async def test_one_resolution_is_one_projector_call_for_all_its_answers() -> None:
    a, b = row("tender", restricted=True), row("tender", restricted=True)
    p = Projector()
    r = build([a, b], FakeTac4({a.tender_id: "view", b.tender_id: "edit"}), p)
    await r.resolve(principal("member"), ScopeRequest(collection_ids=(a.id, b.id)))
    await drain(r)
    assert len(p.batches) == 1
    assert {k: v[0] for k, v in p.batches[0].items()} == {a.id: Level.ANSWER, b.id: Level.GENERATE}


async def test_each_answer_carries_the_time_it_was_read() -> None:
    c = row("tender", restricted=True)
    p = Projector()
    r = build([c], FakeTac4({c.tender_id: "view"}), p)
    await r.resolve(principal("member"), ScopeRequest(tender_id=c.tender_id))
    await drain(r)
    ((_, at),) = p.batches[0].values()
    assert at.tzinfo is not None
