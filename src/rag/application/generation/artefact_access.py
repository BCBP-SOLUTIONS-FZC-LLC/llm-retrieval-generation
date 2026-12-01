"""The one rule for who may read or write a tender-less artefact (API-10, ART-10).

A tender-bound artefact is authorized on its tender, as before. A tender-less one (ART-1) has no
tender to route by, and its own default scope would let any member of the tenant read it, so it
is authorized on the collections its retrieval sets recorded (chunks and named, never merely
resolved ones). None recorded (pending, refused, failed): only ``created_by`` passes. There is no
creator exemption where collections are recorded: a revoked grant is a 404 for the creator too.
Every branch fails closed; a scope-store outage is the scope port's own 503, never a pass.
"""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from rag.application.shared.ports import TransactionRunner
from rag.application.shared.scope import ScopeAuthorizer, ScopeTarget
from rag.domain.generation.access import RecordedCollections
from rag.domain.shared.enums import GrantLevel
from rag.domain.shared.errors import DomainError, ErrorCode
from rag.domain.shared.identity import RequestIdentity


class RecordedCollectionsReader(Protocol):
    """The one repository read the rule needs; runs under the tenant's RLS."""

    async def recorded_collection_ids(self, tx: object, artefact_id: UUID) -> RecordedCollections:
        """Chunk collections and recorded filters of every retrieval set of the artefact."""
        ...


def artefact_not_found() -> DomainError:
    """``404 ARTEFACT_NOT_FOUND``: absent, ungranted and revoked look the same (CG-8, LD-62)."""
    return DomainError(ErrorCode.ARTEFACT_NOT_FOUND, "The artefact was not found.")


async def require_artefact_access(
    tx: TransactionRunner,
    reader: RecordedCollectionsReader,
    scope: ScopeAuthorizer,
    identity: RequestIdentity,
    *,
    artefact_id: UUID,
    tender_id: UUID | None,
    created_by: UUID | None,
    level: GrantLevel,
    hide_level_refusal: bool = True,
) -> None:
    """Return if the caller may act on the artefact at ``level``; else ``ARTEFACT_NOT_FOUND``.

    ``GRANT_LEVEL_INSUFFICIENT`` on a tender-less artefact is the same 404 (CG-8); on a tender-bound
    one and for ``SCOPE_STORE_UNAVAILABLE`` it passes through unchanged.
    """
    target = ScopeTarget(tender_id=tender_id)
    if tender_id is None:
        recorded = await tx.run_in_tx(
            lambda t: reader.recorded_collection_ids(t, artefact_id), read_only=True
        )
        ids = recorded.target()
        if ids is None:
            raise artefact_not_found()
        if ids:
            target = ScopeTarget(collection_ids=ids)
        elif created_by is None or identity.principal_id != created_by:
            raise artefact_not_found()
    try:
        await scope.require_level(identity, target, level)
    except DomainError as exc:
        if exc.code is ErrorCode.COLLECTION_NOT_FOUND or (
            hide_level_refusal
            and tender_id is None
            and exc.code is ErrorCode.GRANT_LEVEL_INSUFFICIENT
        ):
            raise artefact_not_found() from exc  # CG-8: ungranted looks exactly like absent
        raise
