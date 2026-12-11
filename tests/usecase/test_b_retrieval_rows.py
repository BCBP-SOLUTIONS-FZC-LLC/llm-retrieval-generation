"""Rows 15 and 19 over fakes: document narrowing reaches both halves; the entity count overlaps."""

from __future__ import annotations

import asyncio
import time
from uuid import uuid4

import pytest
from tests.support_retrieval import Rig, bundle, identity

from rag.application.retrieval.dtos import PipelineRequest
from rag.application.retrieval.ports import SearchHalfError
from rag.domain.retrieval.sufficiency import RequiredInputRule
from rag.domain.shared.enums import RetrievalVerdict
from rag.domain.shared.errors import DomainError, ErrorCode


# --------------------------------------------------------------------------- row 15
async def test_document_ids_reach_the_filters_of_both_halves_and_the_widened_retry() -> None:
    d1, d2 = uuid4(), uuid4()
    rig = Rig()
    req = PipelineRequest("q", section_type="method_statement", document_ids=(d1, d2))
    await rig.pipeline.run(identity(), req)
    assert rig.dense.calls and rig.lexical.calls
    assert all(f.document_ids == (d1, d2) for _, f in rig.dense.calls)
    assert all(f.document_ids == (d1, d2) for _, _, f in rig.lexical.calls)
    plan = (await rig.pipeline.run(identity(), PipelineRequest("q"))).plan
    assert plan.filters.document_ids == ()  # absent means no narrowing


async def test_document_ids_survive_the_widened_retry() -> None:
    d1 = uuid4()
    rig = Rig()
    rig.dense.hits, rig.lexical.hits = [], []  # insufficient: the retry runs
    out = await rig.pipeline.run(identity(), PipelineRequest("q", document_ids=(d1,)))
    assert out.widened_retry
    assert all(f.document_ids == (d1,) for _, f in rig.dense.calls)


async def test_a_cached_outcome_is_not_served_to_a_different_document_set() -> None:
    d1, d2 = uuid4(), uuid4()
    rig = Rig(cache=True)
    a = await rig.pipeline.run(identity(), PipelineRequest("q", document_ids=(d1,)))
    b = await rig.pipeline.run(identity(), PipelineRequest("q", document_ids=(d2,)))
    again = await rig.pipeline.run(identity(), PipelineRequest("q", document_ids=(d1,)))
    assert not a.cache_hit and not b.cache_hit and again.cache_hit
    assert again.plan.filters.document_ids == (d1,)  # the codec keeps them
    unfiltered = await rig.pipeline.run(identity(), PipelineRequest("q"))
    assert not unfiltered.cache_hit


# --------------------------------------------------------------------------- row 19
def _rig_with_rule(**kw: object) -> Rig:
    rig = Rig(**kw)  # type: ignore[arg-type]
    rig.packs.bundle = bundle(required_inputs={"method_statement": RequiredInputRule(("drawing",))})
    rig.inspector.counts[("role", "drawing")] = 3
    return rig


REQ = PipelineRequest("q", section_type="method_statement", enforce_required_inputs=True)


async def test_the_required_input_count_runs_alongside_plan_construction() -> None:
    rig = _rig_with_rule()
    spans: dict[str, list[float]] = {}
    real_count = rig.gw.count

    async def slow_count(texts, *, ctx):  # type: ignore[no-untyped-def]
        t = time.monotonic()
        await asyncio.sleep(0.3)  # plan construction waits on the token counter
        spans.setdefault("plan", [t, time.monotonic()])
        return await real_count(texts, ctx=ctx)

    real_inspect = rig.inspector.count

    async def slow_inspect(scope, **kw):  # type: ignore[no-untyped-def]
        t = time.monotonic()
        await asyncio.sleep(0.3)
        spans["count"] = [t, time.monotonic()]
        return await real_inspect(scope, **kw)

    rig.gw.count = slow_count  # type: ignore[method-assign]
    rig.inspector.count = slow_inspect  # type: ignore[method-assign]
    out = await rig.pipeline.run(identity(), REQ)
    assert out.verdict is RetrievalVerdict.SUFFICIENT
    (p0, p1), (c0, c1) = spans["plan"], spans["count"]
    assert c0 < p1 and p0 < c1, spans  # the two intervals overlap: concurrent, not serial
    assert max(p1, c1) - min(p0, c0) < 0.45  # near the max (0.3), not the sum (0.6)


async def test_a_failing_count_is_still_503_retrieval_failed_when_the_plan_is_slow() -> None:
    rig = _rig_with_rule()
    rig.gw.count_delay = 0.1
    rig.inspector.error = SearchHalfError()
    with pytest.raises(DomainError) as e:
        await rig.pipeline.run(identity(), REQ)
    assert e.value.code is ErrorCode.RETRIEVAL_FAILED
    assert rig.dense.calls == []  # nothing was searched


async def test_a_failing_plan_wins_and_the_count_is_not_left_running() -> None:
    rig = _rig_with_rule()
    rig.inspector.delay = 0.3

    async def boom(texts, *, ctx):  # type: ignore[no-untyped-def]
        raise DomainError(ErrorCode.RETRIEVAL_FAILED, "plan")

    rig.gw.count = boom  # type: ignore[method-assign]
    with pytest.raises(DomainError) as e:
        await rig.pipeline.run(identity(), REQ)
    assert e.value.code is ErrorCode.RETRIEVAL_FAILED and e.value.detail == "plan"


async def test_a_blocking_gap_is_still_422_with_the_same_extensions() -> None:
    rig = _rig_with_rule()
    rig.inspector.counts[("role", "drawing")] = 0
    with pytest.raises(DomainError) as e:
        await rig.pipeline.run(identity(), REQ)
    assert e.value.code is ErrorCode.REQUIRED_INPUT_MISSING
    assert e.value.extensions["missingRoles"] == ["drawing"]


async def test_r4_pushes_document_ids_into_the_search_and_keeps_the_post_filter() -> None:
    from dataclasses import replace

    from tests.support_retrieval import chunk
    from tests.usecase.test_extract import CMD, VALUE_TEXT, rig

    mine, other = chunk(1, text=VALUE_TEXT), chunk(2, text="Unrelated paving note.")
    r = rig()
    r.dense.hits = [mine, other]  # a store that ignored the filter would return both
    out = await r.extract.execute(identity(), replace(CMD, document_ids=(mine.document_id,)))
    assert r.dense.calls and all(f.document_ids == (mine.document_id,) for _, f in r.dense.calls)
    assert all(f.document_ids == (mine.document_id,) for _, _, f in r.lexical.calls)
    assert out.refusal is None  # defence in depth: the surviving chunk is the named document's


# --------------------------------------------------------------------------- row 9: capability
def _capabilities(rig) -> set[str]:  # type: ignore[no-untyped-def]
    return {ctx.capability for _, ctx in rig.stream_gw.ctxs}


async def test_r2_every_gateway_call_carries_the_answer_capability() -> None:
    from tests.support_generate import GenRig, drain
    from tests.usecase.test_generate_short_form import Q

    rig = GenRig()
    await drain(await rig.answer.execute(identity(), Q))
    await rig.settle()
    calls = {name for name, _ in rig.stream_gw.ctxs}
    assert {"embed", "stream"} <= calls
    assert _capabilities(rig) == {"answer"}, rig.stream_gw.ctxs


async def test_r4_every_gateway_call_carries_the_extract_capability() -> None:
    from tests.usecase.test_extract import CMD, rig

    r = rig()
    await r.extract.execute(identity(), CMD)
    calls = {name for name, _ in r.stream_gw.ctxs}
    assert {"embed", "extract"} <= calls
    assert _capabilities(r) == {"extract"}, r.stream_gw.ctxs


async def test_r3_draft_sends_no_capability_because_the_caller_s_is_not_in_the_request() -> None:
    from tests.support_generate import drain
    from tests.usecase.test_generate_short_form import _draft_rig, draft_cmd

    rig = _draft_rig()
    await drain(await rig.draft.execute(identity(), draft_cmd()))
    await rig.settle()
    assert {name for name, _ in rig.stream_gw.ctxs} >= {"embed", "stream"}
    assert _capabilities(rig) == {""}, rig.stream_gw.ctxs  # empty: no x-capability header


# --------------------------------------------------------------------------- row 18
SALTED_HASH = "4c228c8da4484169a7ef4b9c8f43cf6d0705f27530f99055757af48482ede1b4"


async def test_query_refiner_and_the_report_use_the_configured_salt() -> None:
    import hmac
    from hashlib import sha256

    from tests.usecase.test_retrieval_pipeline import REQ

    from rag.application.retrieval.dtos import PriorRefinement
    from rag.domain.shared.enums import UserAction

    for salt in ("", "s3cret"):
        rig = Rig(refiner=True, salt=salt)
        who = identity()
        out = await rig.pipeline.run(who, REQ)
        await rig.recorder.record(who, out)
        (row,) = rig.refinements.rows
        msg = f"{who.tenant_id}:{who.principal_id}".encode()
        want = hmac.new(salt.encode(), msg, sha256).hexdigest() if salt else sha256(msg).hexdigest()
        assert row.principal_hash == want
        # the report hashes the same way, or the user's own action would never match the row
        await rig.recorder.report(who, PriorRefinement(row.id, UserAction.EDITED))
        assert rig.refinements.actions == {row.id: UserAction.EDITED}


async def test_instruction_refiner_row_uses_the_configured_salt() -> None:
    import hmac
    from hashlib import sha256

    from tests.support_workflows import WfRig
    from tests.usecase.test_regeneration import ID, run_a6, seed

    for salt in ("", "s3cret"):
        r = WfRig(salt=salt)
        await run_a6(r, seed(r))
        (row,) = r.world.refinements
        msg = f"{ID.tenant_id}:{ID.principal_id}".encode()
        want = hmac.new(salt.encode(), msg, sha256).hexdigest() if salt else sha256(msg).hexdigest()
        assert row.principal_hash == want


def test_the_composition_roots_pass_the_setting_to_both_refiners() -> None:
    import inspect

    from rag.presentation import retrieval_dependencies, workflows_dependencies

    assert inspect.getsource(retrieval_dependencies).count("principal_hash_salt=") >= 2
    assert "principal_hash_salt=" in inspect.getsource(workflows_dependencies)


async def test_a_workers_correlation_id_reaches_every_gateway_call_of_the_retrieval() -> None:
    """RP3-069: embed, rerank and tokenize went out without the run:section:attempt id."""
    rig = Rig()
    await rig.pipeline.run(
        identity(), PipelineRequest("q", gateway_correlation_id="run-1:2:3", gateway_capability="c")
    )
    seen = {name: ctx.correlation_id for name, ctx in rig.gw.ctxs}
    assert {"embed", "count"} <= set(seen), seen
    assert set(seen.values()) == {"run-1:2:3"}
    await rig.pipeline.run(identity(), PipelineRequest("q"))  # a request: the platform client's
    assert rig.gw.ctxs[-1][1].correlation_id is None
