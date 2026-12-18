"""The shapes of the two stream frames, for the OpenAPI document only (LLD §5.6, LLM-FE-Q18).

The routes stream ``text/event-stream`` and build each frame in ``sse.py``; these models describe
the data of the ``draft`` and ``verdict`` events so a client generated from the spec can read
them. ``tests/unit/test_stream_models.py`` validates the real frames against them with no extra
members allowed, so a field added to ``verdict_json`` and not here fails the build.
"""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict

from rag.presentation.api.public.generation_models import EligibilityBody


class _Frame(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DraftFrame(_Frame):
    """``event: draft``, phase 1: a prose delta with provisional citation markers (``c-NN``)."""

    delta: str
    citation_refs: list[str]


class VerdictCitation(_Frame):
    """One claim's resolved provenance."""

    claim_ordinal: int
    outcome: str
    cited_chunk_ids: list[str]
    corrected_chunk_ids: list[str]
    tier_decided: int


class VerdictGroundedness(_Frame):
    """Claim counts and the verification tiers that ran."""

    supported: int
    unsupported: int
    miscited: int
    gaps: int
    tiers_run: list[int]


class VerdictCompleteness(_Frame):
    """The completeness verdict and the items it found missing."""

    verdict: str
    missed_items: list[str]


class VerdictFactConflict(_Frame):
    """A surfaced fact conflict (A-6 only): the choice A-7 takes."""

    conflict_id: UUID
    fact_key: str
    established_value: str
    established_by_section_id: UUID
    instruction_value: str
    choices: list[str]


class VerdictFrame(_Frame):
    """``event: verdict``: the one terminal frame, with no generated text (``GEN-1``)."""

    artefact_id: UUID
    generation_id: UUID
    artefact_version_id: UUID | None
    version_no: int | None
    retrieval_set_id: UUID | None
    citations: list[VerdictCitation]
    groundedness: VerdictGroundedness
    completeness: VerdictCompleteness
    evidence_tier: str
    eligibility: EligibilityBody
    degradation_markers: list[dict[str, str]]
    delivery: str
    disclaimer_ref: str | None = None
    refusal: dict[str, str] | None = None
    replay: bool | None = None
    section_version_id: UUID | None = None
    section_version_no: int | None = None
    citation_map: dict[str, str] | None = None
    prior_section_version_id: UUID | None = None
    fact_conflict: VerdictFactConflict | None = None


SSE_DESCRIPTION = (
    "Server-Sent Events. `draft` frames (phase 1, repeated), then exactly one `verdict` or one "
    "`error` (a problem detail). `: heartbeat` comment lines arrive every 15 s while a stage holds "
    "the connection. The status commits at the first byte (API-6); a refusal before it is an "
    "ordinary problem response. The `data:` of each frame is one JSON object, described by "
    "`x-sse-events`."
)
