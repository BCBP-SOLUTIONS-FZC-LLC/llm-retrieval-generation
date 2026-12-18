"""The stream frame models in the OpenAPI document describe the frames the routes really send."""

from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

from rag.application.generation.frames import (
    Citation,
    CompletenessOut,
    FactConflictOut,
    GroundednessOut,
)
from rag.application.generation.frames import (
    DraftFrame as DraftData,
)
from rag.application.generation.frames import (
    VerdictFrame as VerdictData,
)
from rag.domain.generation.eligibility import EligibilityVerdict
from rag.domain.shared.enums import (
    ClaimOutcome,
    CompletenessVerdict,
    DeliveryState,
    EligibilityState,
    EvidenceTier,
    GenerationMode,
)
from rag.presentation.api.public.sse import verdict_json
from rag.presentation.api.public.stream_models import DraftFrame, VerdictFrame
from rag.presentation.api_responses import STREAM_ROUTES, declare_responses

ELIGIBILITY = EligibilityVerdict(
    EligibilityState.GENERATABLE, GenerationMode.ASSISTANCE, GenerationMode.ASSISTANCE, False, "v1"
)


def _minimal() -> VerdictData:
    return VerdictData(
        artefact_id=uuid4(),
        generation_id=uuid4(),
        retrieval_set_id=None,
        evidence_tier=EvidenceTier.NOT_COMPUTED,
        eligibility=ELIGIBILITY,
        delivery=DeliveryState.NOT_APPLICABLE,
    )


def _full() -> VerdictData:
    return VerdictData(
        artefact_id=uuid4(),
        generation_id=uuid4(),
        retrieval_set_id=uuid4(),
        evidence_tier=EvidenceTier.SUPPORTED,
        eligibility=ELIGIBILITY,
        delivery=DeliveryState.DELIVERED,
        artefact_version_id=uuid4(),
        version_no=1,
        citations=(Citation(1, ClaimOutcome.SUPPORTED, ("a",), ("b",), 1),),
        groundedness=GroundednessOut(1, 0, 0, 0, (1,)),
        completeness=CompletenessOut(CompletenessVerdict.COMPLETE, ()),
        degradation_markers=({"stage": "pack", "reason": "x"},),
        refusal={"reason": "insufficient_evidence"},
        disclaimer_ref="d",
        replay=True,
        section_version_id=uuid4(),
        section_version_no=2,
        prior_section_version_id=uuid4(),
        citation_map={"c-01": "chunk"},
        fact_conflict=FactConflictOut(uuid4(), "k", "a", uuid4(), "b"),
    )


def test_a_minimal_and_a_full_verdict_validate_with_no_undocumented_member() -> None:
    for frame in (_minimal(), _full()):
        VerdictFrame.model_validate(verdict_json(frame))  # extra="forbid": a new key fails here


def test_prior_section_version_is_sent_on_a_6_only() -> None:
    full = _full()  # a document version and a section version: an R-3 shaped verdict
    assert "prior_section_version_id" not in verdict_json(full)
    a6 = replace(full, artefact_version_id=None, version_no=None)  # REGEN-8: no document version
    body = verdict_json(a6)
    assert body["prior_section_version_id"] == str(a6.prior_section_version_id)
    assert body["section_version_no"] == 2 and body["version_no"] is None


def test_the_draft_frame_data_validates() -> None:
    DraftFrame.model_validate({"delta": "x", "citation_refs": ["c-01"]})
    assert DraftData("x").delta == "x"


def test_the_three_stream_routes_declare_event_stream_and_the_frame_schemas() -> None:
    doc = {
        "paths": {
            path: {method: {"responses": {"200": {"description": "ok"}}}}
            for method, path in STREAM_ROUTES
        }
    }
    declare_responses(doc)
    for method, path in STREAM_ROUTES:
        content = doc["paths"][path][method]["responses"]["200"]["content"]
        assert set(content) == {"text/event-stream"}
        assert set(content["text/event-stream"]["x-sse-events"]) == {"draft", "verdict", "error"}
    answers = doc["paths"]["/api/v1/answers"]["post"]["responses"]["200"]["description"]
    drafts = doc["paths"]["/api/v1/sections/drafts"]["post"]["responses"]["200"]["description"]
    assert "bounded at 12 s" in answers and "GENERATION_ANSWER_DEADLINE_SECONDS" in answers
    assert "bounded at 40 s" in drafts and "GENERATION_DRAFT_DEADLINE_SECONDS" in drafts
    names = doc["components"]["schemas"]
    assert {"DraftFrame", "VerdictFrame", "Problem"} <= set(names)
