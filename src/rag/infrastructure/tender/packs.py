"""Domain Profile resolution against the Domain Profile Service (Tender HLD §7.3, LLD rev 2.156).

Tender is the profile authority and we pull. A hit in the Valkey cache never leaves the process
(RET-3). A miss calls the service with a 2 s timeout and two retries with backoff behind a breaker,
the whole read bounded at 2.5 s.

Route: ``GET /api/v1/internal/tenants/{tenant_id}/domains/{domain}/profile``, with ``version`` on a
pinned read (generation reads pinned, search, answers and extraction read the latest). The latest
read sends no ``held_version``: our cache entry expires, so no held copy remains to revalidate
against a ``304``. Sending both would be a ``400``. The tenant header is sent beside the path
tenant; which identity headers the service admits (TE-6) is Tender's to say.

Outcomes: a ``200`` is decoded; a ``404`` ``PROFILE_VERSION_NOT_FOUND`` on a pinned read is
``PackVersionNotFound``, final, never retried and never counted against the breaker; a ``5xx``, a
timeout, ``408`` and ``429`` are retried and then ``PackUnavailable``; any other ``4xx`` is a fault
on our side (a wrong route, header or Domain), not retried and alerted, and also
``PackUnavailable``. Open breaker is ``PackUnavailable`` as well. Answers and search fall back to
the platform default profile with a marker; generation and extraction never do.

The body is not settled: ``pack_codec`` still reads our old assumed wrapper, and Tender's flat
object of 20 concerns cannot be decoded until its LLD names the inner fields of 17 of them (LLD
rev 2.151). Until then a real answer is ``PackUnavailable("unreadable")``, which fails closed.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx
from fastapicommon.logging import get_logger
from fastapicommon.propagation import create_platform_http_client

from rag.application.retrieval.ports import KeyValueCache
from rag.domain.packs.profile import (
    PackBundle,
    PackCache,
    PackUnavailable,
    PackVersionNotFound,
    is_domain_key,
)
from rag.domain.retrieval.text import digest
from rag.infrastructure.resilience import BreakerOpen, CircuitBreaker, is_refusal
from rag.infrastructure.tender.pack_codec import bundle_from_dict, bundle_to_dict

log = get_logger("rag.packs")
PROFILE_PATH = "/api/v1/internal/tenants/{tenant}/domains/{domain}/profile"
VERSION_NOT_FOUND = "PROFILE_VERSION_NOT_FOUND"
TIMEOUT_SECONDS = 2.0
TOTAL_DEADLINE_SECONDS = 2.5
"""The whole fetch, retries and backoff included: three 2 s attempts used to be 6.4 s (#48)."""
BACKOFF_SECONDS = (0.1, 0.3)


def _says_version_not_found(response: httpx.Response) -> bool:
    """Whether the answer's problem document carries ``PROFILE_VERSION_NOT_FOUND``.

    Read by value, not by member name: problem documents are ``fastapicommon``'s to spell
    (``tests/architecture/test_problems_only_through_fastapicommon.py``), and the code string is
    unique to this answer.
    """
    try:
        body = response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and VERSION_NOT_FOUND in body.values()


class HttpPackResolver:
    """``PackResolver`` over the Domain Profile Service, cache-fronted by a ``PackCache``."""

    def __init__(
        self,
        base_url: str,
        cache: PackCache | None,
        *,
        backoff: tuple[float, ...] = BACKOFF_SECONDS,
    ) -> None:
        self._base_url, self._cache, self._backoff = base_url, cache, backoff
        self._breaker = CircuitBreaker(name="tender_packs")
        self._client: httpx.AsyncClient | None = None

    async def aclose(self) -> None:
        """Close the HTTP client."""
        if self._client is not None:
            await self._client.aclose()

    async def resolve(
        self,
        tenant_id: UUID,
        *,
        domain: str | None = None,
        pinned_version: str | None = None,
    ) -> PackBundle:
        """The cached bundle, else the service's.

        Raises ``PackUnavailable``, or ``PackVersionNotFound`` for a pinned version that is absent.
        """
        if not domain or not is_domain_key(domain):
            # The Domain is a path segment and part of the cache key: with none, or one that is
            # not a key (``..`` would climb a path level), there is nothing safe to ask.
            raise PackUnavailable("the request names no usable Domain")
        if self._cache is not None:
            hit = await self._cache.get(tenant_id, domain, pinned_version)
            if hit is not None:
                return hit
        body = await self._fetch(tenant_id, domain, pinned_version)
        if body is None:
            raise PackVersionNotFound(f"no profile version {pinned_version}")
        try:
            bundle = bundle_from_dict(body)
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise PackUnavailable("Tender returned an unreadable pack") from exc
        if self._cache is not None:
            await self._cache.put(tenant_id, domain, pinned_version, bundle)
        return bundle

    async def _fetch(
        self, tenant_id: UUID, domain: str, version: str | None
    ) -> dict[str, Any] | None:
        """The profile body, or ``None`` where a pinned version does not exist."""
        if self._client is None:
            self._client = create_platform_http_client(base_url=self._base_url)
        client = self._client
        # The Domain comes from a request: it is one path segment, whatever characters it holds.
        path = PROFILE_PATH.format(tenant=tenant_id, domain=quote(domain, safe=""))
        params = {"version": version} if version else {}

        async def once() -> dict[str, Any] | None:
            response = await client.get(
                path,
                params=params,
                headers={"x-tenant-id": str(tenant_id)},
                timeout=TIMEOUT_SECONDS,
            )
            if response.status_code == 404 and version and _says_version_not_found(response):
                return None  # an answer, not a failure
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError("profile body is not an object")
            return data

        async def with_retries() -> dict[str, Any] | None | _Refused:
            for delay in (*self._backoff, None):
                try:
                    return await once()
                except (httpx.HTTPError, ValueError) as exc:
                    if isinstance(exc, httpx.HTTPStatusError) and is_refusal(
                        exc.response.status_code
                    ):
                        # The service answered. A refusal says something about this request (an
                        # unknown Domain comes from a user), never about the service's health, so
                        # it must not count against the breaker every tenant shares.
                        return _Refused(exc.response.status_code)
                    if delay is None:
                        raise
                    await asyncio.sleep(delay)
            raise AssertionError("unreachable")

        try:
            answer = await self._breaker.call(
                lambda: asyncio.wait_for(with_retries(), TOTAL_DEADLINE_SECONDS)
            )
        except (BreakerOpen, httpx.HTTPError, ValueError, TimeoutError) as exc:
            log.warning("pack_resolution_failed", reason=type(exc).__name__)
            raise PackUnavailable("Tender cannot resolve the pack") from exc
        if isinstance(answer, _Refused):
            if answer.status in (401, 403):  # our own identity refused: a person must look
                log.error("ALERT profile_refused", status=answer.status)
            else:
                log.warning("pack_resolution_refused", status=answer.status)
            raise PackUnavailable("Tender refused the profile request")
        return answer


@dataclass(frozen=True, slots=True)
class _Refused:
    """A 4xx the service answered with (not a failure of the service)."""

    status: int


def pack_key(tenant_id: UUID, identity: str, version: str | None) -> str:
    """``{tenant}:pack:{identity-hash}:{version}``; ``current`` is the latest-read entry (§11.1).

    ``identity`` is the caller's Domain key (R-3, R-6 ``domain_profile_ref``, R-7): hashed, so a key
    listing shows no caller text (#57). Writes and the publish invalidation both come through here.
    """
    return f"{tenant_id}:pack:{digest(identity)}:{version or 'current'}"


class ValkeyPackCache:
    """``PackCache`` over a string cache: ``{tenant}:pack:{identity}:{version}``, 1 h (§11.1).

    A bundle is stored under the requested version (``current`` when none) and under its own
    version, so a run's pinned read hits after any earlier read of that version.
    """

    def __init__(self, cache: KeyValueCache, ttl_seconds: int = 3600) -> None:
        self._cache, self._ttl = cache, ttl_seconds

    async def get(self, tenant_id: UUID, identity: str, version: str | None) -> PackBundle | None:
        """The cached bundle; a corrupt entry is a miss."""
        raw = await self._cache.get(pack_key(tenant_id, identity, version))
        if raw is None:
            return None
        try:
            return bundle_from_dict(json.loads(raw))
        except ValueError, KeyError, TypeError, AttributeError:
            return None

    async def put(
        self, tenant_id: UUID, identity: str, version: str | None, bundle: PackBundle
    ) -> None:
        """Store under the requested and the bundle's own version."""
        raw = json.dumps(bundle_to_dict(bundle))
        own = bundle.domain_profile.version
        for v in {version, own}:
            await self._cache.set(pack_key(tenant_id, identity, v), raw, self._ttl)
