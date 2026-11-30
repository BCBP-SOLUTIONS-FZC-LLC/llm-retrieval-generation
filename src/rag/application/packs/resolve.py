"""Stage 1 (§6.1): pack resolution with the platform-default fallback (LD-14)."""

from __future__ import annotations

from uuid import UUID

from rag.application.packs.ports import PackResolver
from rag.application.retrieval.ports import NullObserver, PipelineObserver
from rag.domain.packs.profile import (
    PLATFORM_DEFAULT_BUNDLE,
    PackBundle,
    PackUnavailable,
    PackVersionNotFound,
)
from rag.domain.retrieval.plan import DegradationMarker
from rag.domain.shared.errors import DomainError, ErrorCode


async def resolve_or_default(
    resolver: PackResolver,
    tenant_id: UUID,
    observer: PipelineObserver | None = None,
    *,
    domain: str | None = None,
    pinned_version: str | None = None,
    allow_default: bool = True,
) -> tuple[PackBundle, list[DegradationMarker]]:
    """The bundle, and a marker where Tender could not answer and the default was used.

    Falls back only when Tender is unavailable (breaker open, or a failure after the retries).
    ``allow_default=False`` is for generation and extraction: output made under a substitute
    profile cannot be reproduced, so the outage is a retryable ``503 PACK_UNAVAILABLE`` instead.
    A pinned version Tender does not hold is ``404 PROFILE_VERSION_NOT_FOUND`` whatever
    ``allow_default`` says: it is final, and a default would not be that version.
    """
    obs = observer or NullObserver()
    try:
        bundle = await resolver.resolve(tenant_id, domain=domain, pinned_version=pinned_version)
        return bundle, []
    except PackVersionNotFound as exc:
        raise DomainError(
            ErrorCode.PROFILE_VERSION_NOT_FOUND, "The Domain Profile version does not exist."
        ) from exc
    except PackUnavailable as exc:
        if not allow_default:
            raise DomainError(
                ErrorCode.PACK_UNAVAILABLE, "The Domain Profile cannot be served."
            ) from exc
        obs.marker("pack", "tender_unavailable")
        return PLATFORM_DEFAULT_BUNDLE, [
            DegradationMarker("pack", "tender_unavailable", "platform_default")
        ]
