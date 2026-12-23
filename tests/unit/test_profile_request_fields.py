"""``domain`` and ``profile_version`` on the generation and extraction requests (Tender TND-D126).

Optional on every route that starts a generation or an extraction, so Tender can send them when it
is ready; a generation also takes the Deliverable's pinned ``profile_version``. R-4 reads the
latest and takes only ``domain``; W-6 takes the version and ``document_ids`` too (Tender's reply of
9 December 2026, item F4). They also ride the run input to the worker.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ValidationError

from llm_models.workers import GenerationWorkflowInput
from rag.domain.workflows.input import ScopeSeed, WorkflowInput
from rag.presentation.api.public.generation_models import DraftRequest, ExtractRequest
from rag.presentation.api.public.workflows_models import (
    RegenerateDocumentRequest,
    RegenerateSectionRequest,
    StartExtractionRequest,
    StartGenerationRequest,
)

ONE = uuid4()
GENERATIONS: list[tuple[type[BaseModel], dict[str, Any]]] = [
    (DraftRequest, {"tender_id": ONE, "tender_section_ref": "s", "section_type": "t"}),
    (StartGenerationRequest, {"tender_id": ONE, "capability": "c"}),
    (RegenerateDocumentRequest, {"base_version_id": ONE}),
    (RegenerateSectionRequest, {"base_version_id": ONE}),
]
EXTRACTIONS: list[tuple[type[BaseModel], dict[str, Any]]] = [
    (ExtractRequest, {"tender_id": ONE, "schema_ref": "x"}),
    (StartExtractionRequest, {"tender_id": ONE, "schema_ref": "x"}),
]


@pytest.mark.parametrize(("model", "base"), GENERATIONS)
def test_a_generation_request_takes_the_domain_and_the_pinned_version(
    model: type[BaseModel], base: dict[str, Any]
) -> None:
    body = model(**base, domain="tender", profile_version="v7+q2")
    assert (body.domain, body.profile_version) == ("tender", "v7+q2")  # type: ignore[attr-defined]
    bare = model(**base)
    assert (bare.domain, bare.profile_version) == (None, None)  # type: ignore[attr-defined]


@pytest.mark.parametrize(("model", "base"), EXTRACTIONS)
def test_an_extraction_request_takes_the_domain(
    model: type[BaseModel], base: dict[str, Any]
) -> None:
    assert model(**base, domain="tender").domain == "tender"  # type: ignore[attr-defined]
    assert model(**base).domain is None  # type: ignore[attr-defined]


def test_r4_reads_the_latest_profile_and_takes_no_version() -> None:
    assert not hasattr(ExtractRequest(tender_id=ONE, schema_ref="x"), "profile_version")


def test_w6_takes_the_pinned_version_and_the_documents() -> None:
    docs = [uuid4(), uuid4()]
    body = StartExtractionRequest(
        tender_id=ONE, schema_ref="x", profile_version="v7+q2", document_ids=docs
    )
    assert (body.profile_version, body.document_ids) == ("v7+q2", docs)
    bare = StartExtractionRequest(tender_id=ONE, schema_ref="x")
    assert (bare.profile_version, bare.document_ids) == (None, [])
    with pytest.raises(ValidationError):
        StartExtractionRequest(tender_id=ONE, schema_ref="x", document_ids=[uuid4()] * 101)


@pytest.mark.parametrize(("model", "base"), GENERATIONS + EXTRACTIONS)
@pytest.mark.parametrize("good", ["tender", "civil.eng-2", "9x", "x" * 256])
def test_a_domain_key_is_accepted(model: type[BaseModel], base: dict[str, Any], good: str) -> None:
    assert model(**base, domain=good).domain == good  # type: ignore[attr-defined]


@pytest.mark.parametrize(("model", "base"), GENERATIONS + EXTRACTIONS)
@pytest.mark.parametrize(
    "bad", ["", "a\x00b", "x" * 257, "..", ".", "../x", "a/b", "a:b", "x?y", "x#z", "a b", "-x"]
)
def test_the_domain_is_a_key_never_a_path_or_a_delimiter(
    model: type[BaseModel], base: dict[str, Any], bad: str
) -> None:
    with pytest.raises(ValidationError):
        model(**base, domain=bad)


@pytest.mark.parametrize(("model", "base"), GENERATIONS)
@pytest.mark.parametrize("bad", ["", "a\x00b", "x" * 257])
def test_the_pinned_version_is_a_short_text_with_no_nul(
    model: type[BaseModel], base: dict[str, Any], bad: str
) -> None:
    with pytest.raises(ValidationError):
        model(**base, profile_version=bad)


def test_a5_still_refuses_what_it_never_accepted() -> None:
    with pytest.raises(ValidationError):
        RegenerateDocumentRequest(base_version_id=ONE, domain="tender", review_context={})  # type: ignore[call-arg]


def _input(**kw: Any) -> WorkflowInput:
    return WorkflowInput(
        tenant_id=UUID(int=1),
        principal_id=UUID(int=2),
        artefact_id=UUID(int=3),
        generation_run_id=UUID(int=4),
        capability="c",
        requested_mode="assistance",
        plan=None,
        residency_mode="standard",
        domain_profile_version="dp-1",
        language_pack_version="lp-1",
        scope_seed=ScopeSeed(None),
        **kw,
    )


def test_the_run_input_carries_the_domain_only_when_there_is_one() -> None:
    assert "domain" not in _input().to_dict()  # the stored shape of every older run is unchanged
    wire = _input(domain="tender").to_dict()
    assert wire["domain"] == "tender"
    decoded = GenerationWorkflowInput.from_dict(wire)
    assert decoded.domain == "tender" and decoded.extras == {}  # a field, not also an "extra"


def test_the_run_input_carries_the_documents_only_when_there_are_some() -> None:
    assert "document_ids" not in _input().to_dict()
    docs = (UUID(int=7), UUID(int=8))
    wire = _input(document_ids=docs).to_dict()
    assert wire["document_ids"] == [str(d) for d in docs]
    decoded = GenerationWorkflowInput.from_dict(wire)
    assert decoded.document_ids == tuple(str(d) for d in docs) and decoded.extras == {}
    assert GenerationWorkflowInput.from_dict(_input().to_dict()).document_ids == ()


def test_a_stored_input_from_before_the_field_reads_as_no_domain() -> None:
    assert GenerationWorkflowInput.from_dict(_input().to_dict()).domain is None


def test_the_domain_is_a_short_identifier_in_the_run_input() -> None:
    from rag.domain.generation.exceptions import InvariantViolation

    with pytest.raises(InvariantViolation):
        _input(domain="x" * 600)
