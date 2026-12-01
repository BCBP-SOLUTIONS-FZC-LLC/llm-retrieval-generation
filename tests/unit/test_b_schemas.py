"""Request-model bounds of rows 4, 6 and 14: regime/structure, outline tokens, instruction cap."""

from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic import ValidationError

from rag.presentation.api.public.generation_models import DraftRequest, ExtractRequest
from rag.presentation.api.public.workflows_models import (
    OutlineEntryBody,
    RegenerateDocumentRequest,
    RegenerateSectionRequest,
    StartExtractionRequest,
    StartGenerationRequest,
)

T = str(uuid4())
OPAQUE = " Regime: UK/Public Contracts 2015 é "  # kept exactly as sent (API-4)

STARTS = [
    (DraftRequest, {"tender_id": T, "tender_section_ref": "s", "section_type": "t"}),
    (ExtractRequest, {"tender_id": T, "schema_ref": "s"}),
    (StartGenerationRequest, {"tender_id": T, "capability": "c"}),
    (StartExtractionRequest, {"tender_id": T, "schema_ref": "s"}),
]


@pytest.mark.parametrize(("model", "base"), STARTS)
def test_regime_and_structure_are_optional_and_kept_exactly_as_sent(model, base) -> None:  # type: ignore[no-untyped-def]
    omitted = model(**base)
    assert omitted.regime is None and omitted.structure is None
    sent = model(**base, regime=OPAQUE, structure="a" * 256)
    assert (sent.regime, sent.structure) == (OPAQUE, "a" * 256)  # no strip, no case change


@pytest.mark.parametrize(("model", "base"), STARTS)
@pytest.mark.parametrize("field", ["regime", "structure"])
def test_regime_and_structure_refuse_nul_and_over_256(model, base, field) -> None:  # type: ignore[no-untyped-def]
    for bad in ("a\x00b", "a" * 257):
        with pytest.raises(ValidationError):
            model(**base, **{field: bad})


@pytest.mark.parametrize("ref", ["1", "1.2.3", "sec-4.2", "OPS-1", "a_b", "tender:1:x", "a" * 256])
def test_outline_ref_and_type_accept_the_token_pattern(ref: str) -> None:
    got = OutlineEntryBody(ref=ref, type=ref)
    assert (got.ref, got.type) == (ref, ref)


@pytest.mark.parametrize(
    "ok", ["é", "a b", "a/b", "1. Scope #2", "نطاق العمل", "Ünïcode ref", "x" * 256, "a\u00a0b"]
)
def test_outline_ref_and_type_accept_real_pack_headings(ok: str) -> None:
    got = OutlineEntryBody(ref=ok, type=ok)
    assert (got.ref, got.type) == (ok, ok)


@pytest.mark.parametrize(
    "bad", ["", " ", " a", "a ", "a\n", "\na", "a\nb", "a\x00", "\x00", "a\tb", "a\x7fb", "a" * 257]
)
def test_outline_ref_and_type_refuse_control_chars_edge_space_empty_and_257(bad: str) -> None:
    with pytest.raises(ValidationError):
        OutlineEntryBody(ref=bad, type="intro")
    with pytest.raises(ValidationError):
        OutlineEntryBody(ref="sec-1", type=bad)


@pytest.mark.parametrize("model", [RegenerateDocumentRequest, RegenerateSectionRequest])
def test_regeneration_instruction_is_capped_at_8000_as_the_lld_says(model) -> None:  # type: ignore[no-untyped-def]
    base = {"base_version_id": str(uuid4())}
    assert model(**base, instruction="x" * 8000).instruction == "x" * 8000
    with pytest.raises(ValidationError):
        model(**base, instruction="x" * 8001)
