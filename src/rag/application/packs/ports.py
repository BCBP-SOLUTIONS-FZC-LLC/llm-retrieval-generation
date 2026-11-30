"""Profile resolution port (LLD §22.3, §22.9): Tender is the profile authority; we pull."""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from rag.domain.packs.profile import PackBundle


class PackResolver(Protocol):
    """Resolves the Domain Profile a request names (Tender HLD §7.3, LLD rev 2.156).

    Cache-fronted (§11.1, RET-3): a hit never leaves the process; a miss goes to Tender with a
    2 s timeout, two retries and a breaker. With ``pinned_version`` it is a pinned read of one
    published version (``ASYNC-3``), which a published version never outgrows; without, a latest
    read. Raises ``PackUnavailable`` where Tender cannot answer: an answer or search falls back to
    ``PLATFORM_DEFAULT_BUNDLE`` with a marker (LD-14), generation and extraction raise
    ``PACK_UNAVAILABLE``. Raises ``PackVersionNotFound`` where a pinned version does not exist,
    which is final everywhere.
    """

    async def resolve(
        self,
        tenant_id: UUID,
        *,
        domain: str | None = None,
        pinned_version: str | None = None,
    ) -> PackBundle:
        """The bundle for ``(tenant, domain)`` at the latest or the pinned version."""
        ...
