"""Rows 4, 5 and 6 over fakes: regime/structure on the run, the cancel code, the outline token."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from tests.support_generate import SCHEMA, GenRig, drain
from tests.support_retrieval import chunk, identity
from tests.support_workflows import TENDER, WfRig, seed_document
from tests.usecase.test_extract import CMD as EXTRACT_CMD
from tests.usecase.test_generate_short_form import _draft_rig, draft_cmd
from tests.usecase.test_workflows import ID, cmd, raises, xcmd

from rag.application.workflows.signals import CANCEL_CODE_CALLER, OutlineEdit, OutlineEntry
from rag.domain.shared.errors import ErrorCode

REGIME = " UK-PCR/2015 é "  # opaque: kept exactly as sent, spaces and all
STRUCTURE = "two-envelope"


# --------------------------------------------------------------------------- row 4: W-1 / W-6
async def test_w1_records_regime_and_structure_on_the_run_and_in_run_input() -> None:
    r = WfRig()
    h = await r.start.execute(ID, cmd(regime=REGIME, structure=STRUCTURE))
    run = r.world.runs[h.generation_id]
    assert (run.regime, run.structure) == (REGIME, STRUCTURE)
    assert run.run_input["regime"] == REGIME and run.run_input["structure"] == STRUCTURE  # type: ignore[index]


async def test_w1_without_them_leaves_both_null_and_out_of_run_input() -> None:
    r = WfRig()
    h = await r.start.execute(ID, cmd())
    run = r.world.runs[h.generation_id]
    assert (run.regime, run.structure) == (None, None)
    assert "regime" not in run.run_input and "structure" not in run.run_input  # type: ignore[operator]


async def test_w1_a_different_regime_under_the_same_key_is_not_a_replay() -> None:
    r = WfRig()
    await r.start.execute(ID, cmd(regime="a"))
    await raises(r.start.execute(ID, cmd(regime="b")), ErrorCode.IDEMPOTENCY_KEY_CONFLICT)


async def test_w6_records_regime_and_structure_on_the_run_and_in_run_input() -> None:
    r = WfRig()
    h = await r.start_extraction.execute(ID, xcmd(regime=REGIME, structure=STRUCTURE))
    run = r.world.runs[h.generation_id]
    assert (run.regime, run.structure) == (REGIME, STRUCTURE)
    assert run.run_input["regime"] == REGIME and run.run_input["structure"] == STRUCTURE  # type: ignore[index]


# --------------------------------------------------------------------------- row 4: R-3 / R-4
async def test_r3_records_regime_and_structure_on_the_run() -> None:
    rig = _draft_rig()
    await drain(await rig.draft.execute(identity(), draft_cmd(regime=REGIME, structure=STRUCTURE)))
    await rig.settle()
    run = rig.repo.run
    assert (run.regime, run.structure) == (REGIME, STRUCTURE)
    assert run.run_input["regime"] == REGIME  # type: ignore[index]


async def test_r4_records_regime_and_structure_on_the_run() -> None:
    r = GenRig()
    r.dense.hits = [chunk(1, text="Contract value EUR 4,820,000 excluding VAT."), chunk(2)]
    r.lexical.hits = []
    await r.extract.execute(identity(), replace(EXTRACT_CMD, regime=REGIME, structure=STRUCTURE))
    run = r.repo.run
    assert (run.regime, run.structure) == (REGIME, STRUCTURE)
    assert run.run_input["structure"] == STRUCTURE  # type: ignore[index]
    assert SCHEMA.ref  # the schema was the pack's; nothing else changed


# --------------------------------------------------------------------------- row 5: cancel
@pytest.mark.parametrize(
    "words",
    ["The tender was withdrawn by Acme Ltd, ring Jo on 0123", "x" * 400, "", None],
)
async def test_w5_the_signal_carries_only_the_fixed_code_never_the_callers_words(
    words: str | None,
) -> None:
    r = WfRig()
    _, run, _ = seed_document(r.world)
    await r.cancel.execute(ID, run.id, words)
    (sig,) = r.workflows.signals
    assert sig == (run.workflow_id, "cancel", {"reason": CANCEL_CODE_CALLER})
    assert CANCEL_CODE_CALLER == "caller_requested"
    if words:  # nothing the caller wrote is anywhere in what was sent
        assert words[:20] not in json.dumps(sig[2])
    # the caller's words are still ours: stored on the GenerationCancelled event
    assert r.world.events[0].payload["reason"] == (words or "")[:256]


async def test_w5_a_repeat_cancel_re_raises_the_lost_signal_with_the_code_too() -> None:
    r = WfRig()
    _, run, _ = seed_document(r.world)
    await r.cancel.execute(ID, run.id, "first words")
    await r.cancel.execute(ID, run.id, "second words")
    assert [s[2] for s in r.workflows.signals] == [{"reason": CANCEL_CODE_CALLER}] * 2


# --------------------------------------------------------------------------- row 6: outline
@pytest.mark.parametrize("ref", ["a b", "a/b", "é", "1. Scope #2", "نطاق"])
async def test_w4_the_use_case_accepts_real_pack_headings(ref: str) -> None:
    r = WfRig()
    _, run, _ = seed_document(r.world, outline_version=2)
    await r.revise.execute(ID, run.id, OutlineEdit(2, (OutlineEntry(ref, ref),)))
    assert len(r.workflows.signals) == 1


@pytest.mark.parametrize("ref", ["", "a" * 257, " a", "a ", "a\nb", "a\x00", "a\tb"])
async def test_w4_the_use_case_refuses_a_ref_or_type_outside_the_pattern(ref: str) -> None:
    r = WfRig()
    _, run, _ = seed_document(r.world, outline_version=2)
    for edit in (
        OutlineEdit(2, (OutlineEntry(ref, "intro"),)),
        OutlineEdit(2, (OutlineEntry("sec-1", ref),)),
    ):
        await raises(r.revise.execute(ID, run.id, edit), ErrorCode.WORKFLOW_STATE_CONFLICT)
    assert r.workflows.signals == []


# --------------------------------------------------------------------------- F2: legacy hash
LEGACY_W1_HASH = "332c7ec067914ae4e5070b5d2809f13f70f654f72135399a59390cb7c29b1e48"
"""Computed with ``request_hash`` as it stands in git HEAD (before regime/structure existed) over
``("generation", TENDER, "method_statement", None, [], [], "assistance", True)``."""


async def test_w1_a_request_without_regime_or_structure_keeps_its_legacy_hash() -> None:
    from rag.application.generation.flow import request_hash, tender_value_parts

    assert tender_value_parts(None, None) == ()
    r = WfRig()
    await r.start.execute(ID, cmd())
    (run,) = r.world.runs.values()
    assert run.request_hash == LEGACY_W1_HASH
    parts = ("generation", TENDER, "method_statement", None, [], [], "assistance", True)
    assert request_hash(*parts, *tender_value_parts(None, None)) == LEGACY_W1_HASH
    assert request_hash(*parts, *tender_value_parts("r", None)) != LEGACY_W1_HASH
