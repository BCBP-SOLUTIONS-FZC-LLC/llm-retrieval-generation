"""#94 and #98: a failed synchronous run says so, a blocked draft reports its gap (same tx)."""

from __future__ import annotations

import pytest
from tests.support_generate import GenRig, drain
from tests.support_generation import FixedClock
from tests.support_retrieval import identity
from tests.usecase.test_generate_short_form import Q, draft_cmd

from rag.application.generation.commands import AppendAuditEntry
from rag.application.generation.flow import Admitted, RequiredInputGap, RunLifecycle
from rag.application.shared.gateway import GatewayUnavailable
from rag.domain.packs.generation import ContentRule
from rag.domain.shared.enums import RunFailureReason, RunStatus, SectionState
from rag.domain.shared.errors import DomainError, ErrorCode


def with_events(rig: GenRig) -> GenRig:
    """The rig's lifecycle, publishing to its outbox the way the composed service does."""
    rig.engine._lifecycle = RunLifecycle(  # noqa: SLF001
        rig.gen_tx, rig.repo, AppendAuditEntry(rig.audit_repo), FixedClock(), events=rig.events
    )
    return rig


async def test_94_a_sync_answer_that_fails_publishes_generation_failed_once() -> None:
    rig = with_events(GenRig())
    rig.stream_gw.fail_after = (1, GatewayUnavailable("dropped"))
    await drain(await rig.answer.execute(identity(), Q))
    await rig.settle()
    failed = [e for e in rig.events.events if e.type == "GenerationFailed"]
    assert len(failed) == 1 and rig.repo.run.status is RunStatus.FAILED
    p = failed[0].payload
    assert p["reason"] == RunFailureReason.INFERENCE_UNAVAILABLE.value
    assert p["generation_id"] == str(rig.repo.run.id) and p["artefact_id"] == str(
        rig.repo.run.artefact_id
    )
    assert (p["sections_complete"], p["sections_total"], p["sections_durable"]) == (0, 1, False)
    assert "tender_id" not in p  # a free-standing answer has none (ART-1)
    assert rig.events.types() == ["GenerationStarted", "GenerationFailed"]


async def test_94_a_cancel_before_dispatch_publishes_no_failure() -> None:
    rig = with_events(GenRig(packs_kw={"content_rules": (ContentRule("inj", r"crane erection"),)}))
    with pytest.raises(DomainError):
        await rig.answer.execute(identity(), Q)
    assert "GenerationFailed" not in rig.events.types()  # cancellation is not a failure


async def test_94_the_store_failure_at_completion_is_a_failure_too() -> None:
    rig = with_events(GenRig())
    rig.store.fail_put = True
    await drain(await rig.answer.execute(identity(), Q))
    await rig.settle()
    assert rig.events.types().count("GenerationFailed") == 1


async def test_98_a_blocked_draft_publishes_one_gap_report_with_the_missing_roles() -> None:
    rig = with_events(GenRig())
    with pytest.raises(DomainError) as exc:
        await rig.draft.execute(identity(), draft_cmd())  # the rule needs a drawing
    assert exc.value.code is ErrorCode.REQUIRED_INPUT_MISSING
    (section,) = rig.repo.sections.values()
    assert section.state is SectionState.GAP
    gaps = [e for e in rig.events.events if e.type == "GenerationGapReported"]
    assert len(gaps) == 1
    p = gaps[0].payload
    assert p["section_ref"] == "sec-4.2" and p["blocking"] is True
    assert p["missing_roles"] == ["drawing"] and "GenerationFailed" not in rig.events.types()


async def test_98_other_refusals_publish_no_gap() -> None:
    rig = with_events(GenRig(packs_kw={"content_rules": (ContentRule("inj", r"crane erection"),)}))
    with pytest.raises(DomainError) as exc:
        await rig.answer.execute(identity(), Q)
    assert exc.value.code is ErrorCode.CONTENT_CHECK_FAILED
    assert "GenerationGapReported" not in rig.events.types()


class Spy(RunLifecycle):
    """Hands over the admitted run instead of closing it, so the test can close it itself."""

    seen: Admitted | None = None

    async def cancel_quietly(self, a: Admitted, reason: str, **kw: object) -> None:
        self.seen = a


async def test_98_cancel_with_a_gap_writes_the_gap_and_publishes_in_one_transaction() -> None:
    rig = GenRig()
    spy = Spy(
        rig.gen_tx, rig.repo, AppendAuditEntry(rig.audit_repo), FixedClock(), events=rig.events
    )
    rig.engine._lifecycle = spy  # noqa: SLF001
    with pytest.raises(DomainError):
        await rig.draft.execute(identity(), draft_cmd())
    assert spy.seen is not None
    gap = RequiredInputGap(("drawing",), ("e1",), ("c1",))
    await spy.cancel(
        spy.seen, "required_input_missing", gap_reason="required_input_missing", gap=gap
    )
    (event,) = [e for e in rig.events.events if e.type == "GenerationGapReported"]
    assert event.payload["missing_roles"] == ["drawing"] and event.payload["blocking"] is True
    assert event.payload["unresolved_entities"] == ["e1"] and event.payload[
        "empty_collections"
    ] == ["c1"]
    (section,) = rig.repo.sections.values()
    assert section.state is SectionState.GAP and rig.repo.run.status is RunStatus.CANCELLED


async def test_98_a_free_standing_answer_has_no_section_ref_so_no_gap_event() -> None:
    rig = GenRig(packs_kw={"content_rules": (ContentRule("inj", r"crane erection"),)})
    spy = Spy(
        rig.gen_tx, rig.repo, AppendAuditEntry(rig.audit_repo), FixedClock(), events=rig.events
    )
    rig.engine._lifecycle = spy  # noqa: SLF001
    with pytest.raises(DomainError):
        await rig.answer.execute(identity(), Q)  # a free-standing answer: no Tender section ref
    assert spy.seen is not None and spy.seen.section.tender_section_ref is None
    await spy.cancel(
        spy.seen,
        "required_input_missing",
        gap_reason="required_input_missing",
        gap=RequiredInputGap(("d",)),
    )
    assert "GenerationGapReported" not in rig.events.types()


async def test_98_the_gap_is_read_from_the_error_extensions_and_tolerates_junk() -> None:
    err = DomainError(
        ErrorCode.REQUIRED_INPUT_MISSING,
        "x",
        extensions={"missingRoles": ["a"], "unresolvedEntities": ["e"], "emptyCollections": ["c"]},
    )
    g = RequiredInputGap.from_error(err)
    assert (g.missing_roles, g.unresolved_entities, g.empty_collections) == (("a",), ("e",), ("c",))
    junk = RequiredInputGap.from_error(DomainError(ErrorCode.REQUIRED_INPUT_MISSING, "x"))
    assert junk.missing_roles == ()
