"""ENT-I1 client: ``GET /api/v1/internal/tenants/{id}/entitlements`` (Entitlements LLD rev 1.39).

The caller is this service's mesh identity, not a user: Entitlements admits the ServiceAccount
``llm-retrieval-generation`` in the namespace ``llm-rag`` (proposed: given to us on 4 December 2026,
not confirmed by Platform, PL-11) to this one route and refuses every other, and it
reads no ``x-user-id`` or ``x-tenant-roles``. The call therefore carries ``x-tenant-id`` and the
request's ids and trace, and no user identity, whatever request it is made inside. The scope that
guarantees it is bound around the one send, like ``as_llm_system``.

Answers (Entitlements LLD §5.4 and their note of 3 December 2026): ``200`` with ``feature_flags``,
always an array; ``404`` whose ``errorCode`` is ``NOT_FOUND`` (an RFC 9457 problem) where they hold
no entitlements for the tenant; any other 404, such as ``ROUTE_NOT_FOUND`` for a wrong path or base
URL, is a refusal; ``401``/``403`` where our admission is wrong. Both codes are stable in their
LLD. Nothing here retries: the caller has a 60 second cache and a fallback, and a start must not
wait on this.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID, uuid4

import httpx
from fastapicommon.context import (
    CurrentUser,
    RequestContext,
    get_request_context_or_none,
    request_context_scope,
)
from fastapicommon.problem import parse_problem
from fastapicommon.propagation import create_platform_http_client

from rag.application.workflows.entitlements import EntitlementsRefused, EntitlementsUnavailable
from rag.infrastructure.resilience import is_refusal

ENT_I1_PATH = "/api/v1/internal/tenants/{tenant}/entitlements"


@contextmanager
def as_tenant_service(tenant_id: UUID) -> Iterator[None]:
    """Send the calls made inside for ``tenant_id`` with no user identity.

    The enclosing request's id, correlation id and trace id carry over; with none (a worker) a
    fresh request id is made. ``x-user-id`` and ``x-tenant-roles`` are stamped only when set, so an
    empty user and no roles leave both off, which is the whole point.
    """
    outer = get_request_context_or_none()
    request_id = (outer.request_id if outer else "") or str(uuid4())
    context = RequestContext(
        request_id=request_id,
        correlation_id=(outer.correlation_id if outer else "") or request_id,
        user=CurrentUser(user_id="", tenant_id=str(tenant_id), roles=()),
        trace_id=outer.trace_id if outer else "",
    )
    with request_context_scope(context):
        yield


class HttpEntitlementsReader:
    """``EntitlementsReader`` over HTTP; ``transport`` is for tests."""

    def __init__(
        self,
        base_url: str,
        timeout_seconds: float = 0.8,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url, self._timeout, self._transport = base_url, timeout_seconds, transport

    async def feature_flags(self, tenant_id: UUID) -> frozenset[str] | None:
        """The tenant's flags; ``None`` for a ``404``."""
        try:
            response = await asyncio.wait_for(self._get(tenant_id), self._timeout)
        except (httpx.HTTPError, TimeoutError, OSError) as exc:
            raise EntitlementsUnavailable(type(exc).__name__) from exc
        status = response.status_code
        if status == 404:
            if _is_no_grant(response):
                return None
            raise EntitlementsRefused(status)  # a wrong path or base URL, not an answer
        if status != 200:
            if is_refusal(status):  # a 4xx: our admission, route or headers are wrong
                raise EntitlementsRefused(status)
            raise EntitlementsUnavailable(f"status {status}")
        return _flags(response)

    async def _get(self, tenant_id: UUID) -> httpx.Response:
        with as_tenant_service(tenant_id):
            async with create_platform_http_client(
                base_url=self._base_url, timeout=self._timeout, transport=self._transport
            ) as client:
                return await client.get(ENT_I1_PATH.format(tenant=tenant_id))


def _is_no_grant(response: httpx.Response) -> bool:
    """A 404 is "no grant" only when its problem ``errorCode`` is ``NOT_FOUND``; else no answer."""
    try:
        body = response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and parse_problem(body, 404).error_code == "NOT_FOUND"


def _flags(response: httpx.Response) -> frozenset[str]:
    """``feature_flags`` as a set of names. Missing, ``null`` or not an array is unreadable.

    Entitlements states the array is always present and never ``null``, so any other shape means
    the contract moved, and the answer is not taken for "no grant".
    """
    try:
        body = response.json()
    except ValueError as exc:
        raise EntitlementsUnavailable("not json") from exc
    flags = body.get("feature_flags") if isinstance(body, dict) else None
    if not isinstance(flags, list) or not all(isinstance(f, str) for f in flags):
        raise EntitlementsUnavailable("feature_flags is not an array of strings")
    return frozenset(flags)
