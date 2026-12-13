"""Rules the LLD states that no test named: one test each, citing the rule id."""

from __future__ import annotations

import dataclasses

import pytest

from rag.application.events import contracts as c
from rag.application.verification.verify import (
    VerificationConfig,
    VerificationRequest,
    VerifySection,
)
from rag.domain.shared.enums import ClaimOutcome, EvidenceTier
from rag.domain.verification.ports import Entailment
from rag.domain.verification.tiers import EvidenceChunk
from rag.infrastructure.events import schemas

CHUNKS = [EvidenceChunk("k1", "crane erection requires an approved lifting plan")]


class Low:
    async def score(self, claim: str, passage: EvidenceChunk) -> Entailment:
        return Entailment(0.0, "judge-small")


async def test_adv3_a_claim_only_the_user_context_asserts_is_not_evidence() -> None:
    """ADV-3, GEN-5: user context is not admissible, so its claim scores unsupported, never cited.

    The retention bond appears only in what the caller typed. The verifier is given the retrieval
    set alone (it has no user-context input at all), so an uncited statement of it is unsupported
    and the section is insufficient.
    """
    assert "user_context" not in {f.name for f in dataclasses.fields(VerificationRequest)}
    verifier = VerifySection(VerificationConfig(tier0_sample_rate=0.0), rand=lambda: 0.5)
    request = VerificationRequest(
        text="The retention bond is 10 percent of the contract sum.",
        evidence=CHUNKS,
        refs={"c-01": "k1"},
        entailer=Low(),
    )
    result = await verifier.execute(request)
    assert [c_.outcome for c_ in result.claims] == [ClaimOutcome.UNSUPPORTED]
    assert result.tier is EvidenceTier.INSUFFICIENT


UUID = "0a3f0000-0000-7000-8000-000000000001"
REQUIRED: dict[str, object] = {
    "document_id": UUID,
    "document_version": 1,
    "collection_id": UUID,
    "domain": "construction",
    "language": "en",
    "concern": "regime",
    "version": 1,
    "user_id": UUID,
    "resource": "tokens",
    "status": "active",
    "changed_at": "2026-12-01T10:00:00Z",
    "tender_id": UUID,
    "document_version_id": UUID,
    "is_current": True,
    "reason": "hidden",
}


def _minimal(event_type: str) -> dict[str, object]:
    """A payload carrying exactly the fields the contract requires."""
    try:
        schemas.parse_consumed(event_type, {})
    except ValueError as exc:
        found = {str(e["loc"][0]): REQUIRED[str(e["loc"][0])] for e in exc.errors()}  # type: ignore[attr-defined]
        if event_type == c.DOMAIN_PROFILE_PUBLISHED:
            found["version"] = "v1"  # a published profile's version is an opaque string
        return found
    return {}


@pytest.mark.parametrize("event_type", sorted(c.CONSUMED))
def test_ci4_every_consumed_type_reads_its_fields_and_ignores_an_added_one(event_type: str) -> None:
    """CI-4: a field a producer adds later does not break the consumer (the unknown-field trap)."""
    data = _minimal(event_type)
    base = schemas.parse_consumed(event_type, data)
    assert isinstance(base, c.CONSUMED[event_type])
    assert schemas.parse_consumed(event_type, {**data, "added_by_a_newer_producer": 1}) == base


@pytest.mark.parametrize(
    "ref", ["sec-1", "3.2.1", "§ 4 – Bonds", "00000000-0000-0000-0000-000000000000", "A/B/C"]
)
def test_api4_a_section_reference_from_the_caller_is_kept_exactly_as_sent(ref: str) -> None:
    """API-4, ART-4: the Tender's section reference is an opaque identifier, never interpreted.

    It is not parsed as a uuid, number or path, not trimmed or case-folded: what Tender sent is
    what the artefact section records.
    """
    from rag.presentation.api.public.generation_models import DraftRequest

    body = DraftRequest.model_validate(
        {
            "tender_id": "0a3f0000-0000-7000-8000-000000000001",
            "tender_section_ref": ref,
            "section_type": "method_statement",
        }
    )
    assert body.tender_section_ref == ref
