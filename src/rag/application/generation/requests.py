"""Commands of the three synchronous generation routes (R-2, R-3, R-4) after validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from rag.application.retrieval.dtos import PriorRefinement
from rag.application.retrieval.scope import ScopeSpec
from rag.domain.shared.enums import GenerationMode


@dataclass(frozen=True, slots=True)
class AnswerCommand:
    """R-2. ``scope.tender_id`` is optional: an answer may stand free of a tender (ART-1)."""

    question: str
    scope: ScopeSpec = field(default_factory=ScopeSpec)
    requested_mode: GenerationMode = GenerationMode.ASSISTANCE
    idempotency_key: str | None = None
    correlation_id: str = ""
    prior: PriorRefinement | None = None


@dataclass(frozen=True, slots=True)
class DraftCommand:
    """R-3. ``tender_section_ref`` is opaque (ART-4, MD-29)."""

    tender_id: UUID
    tender_section_ref: str
    section_type: str
    scope: ScopeSpec = field(default_factory=ScopeSpec)
    user_prompt: str = ""
    requested_mode: GenerationMode = GenerationMode.ASSISTANCE
    idempotency_key: str | None = None
    correlation_id: str = ""
    prior: PriorRefinement | None = None
    domain: str | None = None
    """The Domain key the profile is read for (Tender HLD TND-D126)."""
    profile_version: str | None = None
    """The Deliverable's pinned profile version: a generation reads that version, not the latest."""
    regime: str | None = None
    structure: str | None = None
    """Tender's own values (LD-83): recorded on the run as sent, never interpreted."""


@dataclass(frozen=True, slots=True)
class ExtractCommand:
    """R-4. ``document_ids`` narrow within the resolved scope; the trigger is echoed (LD-84)."""

    tender_id: UUID
    schema_ref: str
    scope: ScopeSpec = field(default_factory=ScopeSpec)
    document_ids: tuple[UUID, ...] = ()
    trigger_document_version_id: str | None = None
    idempotency_key: str | None = None
    correlation_id: str = ""
    domain: str | None = None
    """The Domain key the profile is read for; an extraction reads the latest version."""
    regime: str | None = None
    structure: str | None = None
    """Tender's own values (LD-83): recorded on the run as sent, never interpreted."""
