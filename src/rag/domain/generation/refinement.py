"""``query_refinements`` (LLD §4.6.1): one row per refiner call, whatever the outcome."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from uuid import UUID

from rag.domain.shared.enums import RefinerOutcome


def principal_hash(tenant_id: UUID, principal_id: UUID | None, salt: str = "") -> str:
    """The one-way hash of the user on both refinement tables (§4.6.1 QR-3, §4.6.2).

    No ``salt`` (nothing configured): ``sha256("{tenant}:{principal}")``, the value written before
    a salt existed, so nothing changes for a deployment that sets none. With a ``salt``:
    HMAC-SHA256 keyed by it over the same message, so cohorts still group and a user cannot be
    re-derived from the public ids. The salt is a secret: never log it.
    """
    msg = f"{tenant_id}:{principal_id}".encode()
    if not salt:
        return hashlib.sha256(msg).hexdigest()
    return hmac.new(salt.encode(), msg, hashlib.sha256).hexdigest()


@dataclass(frozen=True, slots=True)
class QueryRefinement:
    """What the Query Refiner returned (§6.5), as stored for the golden-set dataset (REF-1).

    ``refined_query`` and the lists are empty where the refiner degraded. The original query
    is always retained (MD-33). ``principal_hash`` is a per-tenant salted one-way hash (QR-3).
    """

    id: UUID
    tenant_id: UUID
    principal_hash: str
    original_query: str
    pack_version: str
    refiner_version: str
    latency_ms: int
    outcome: RefinerOutcome
    refined_query: str | None = None
    intent: str | None = None
    exact_terms: tuple[str, ...] = ()
    preferred_roles: tuple[str, ...] = ()
    section_type: str | None = None
    retrieval_set_id: UUID | None = None
