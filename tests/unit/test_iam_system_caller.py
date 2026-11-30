"""The three IAM reads go out as ``llm-system`` (IAM note 2026-11-29, LLD rev 2.155).

These run the real platform HTTP client (so its header hook is what is under test) over an
in-memory transport. Inside an API request the end user's identity must not reach IAM; outside one
(a worker) the headers must still be there; the scope must not outlive the call.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapicommon.context import (
    CurrentUser,
    RequestContext,
    get_request_context_or_none,
    request_context_scope,
)
from fastapicommon.propagation import create_platform_http_client as real_client

import rag.infrastructure.iam.llm_context as llm_context_mod
import rag.infrastructure.iam.principals as principals_mod
import rag.infrastructure.iam.tac4 as tac4_mod
from rag.domain.shared.identity import RequestIdentity, ResidencyMode
from rag.infrastructure.iam.llm_context import HttpUserContext
from rag.infrastructure.iam.principals import HttpPrincipalDirectory
from rag.infrastructure.iam.tac4 import HttpTenderAccess

TENANT = UUID("11111111-1111-4111-8111-111111111111")
PRINCIPAL = UUID("22222222-2222-4222-8222-222222222222")
TENDER = UUID("33333333-3333-4333-8333-333333333333")
Handler = Callable[[httpx.Request], httpx.Response]


def _wire(monkeypatch: pytest.MonkeyPatch, module: Any, handler: Handler) -> list[httpx.Request]:
    """Run ``module``'s client over ``handler`` with the real header hook; return what it sent."""
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(
        module,
        "create_platform_http_client",
        lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw),
    )
    return seen


def _assert_system_caller(request: httpx.Request) -> None:
    """Each identity header once, with the ``llm-system`` values and the path's tenant."""
    for name, value in (
        ("x-user-id", "llm-system"),
        ("x-tenant-roles", "llm-system"),
        ("x-tenant-id", str(TENANT)),
    ):
        assert request.headers.get_list(name) == [value], name


def _end_user_request() -> RequestContext:
    return RequestContext(
        request_id="req-1",
        correlation_id="corr-1",
        user=CurrentUser(user_id=str(uuid4()), tenant_id=str(TENANT), roles=("tender_admin",)),
    )


def _identity() -> RequestIdentity:
    return RequestIdentity(
        tenant_id=TENANT,
        principal_id=PRINCIPAL,
        roles=frozenset({"member"}),
        departments=(),
        plan=None,
        residency_mode=ResidencyMode.STANDARD,
    )


async def _memberships() -> None:
    directory = HttpPrincipalDirectory("http://iam.test")
    await directory.identity_for(TENANT, PRINCIPAL, plan=None, residency_mode="standard")


async def _tac4() -> None:
    assert await HttpTenderAccess("http://iam.test").level(TENANT, TENDER, PRINCIPAL) is None


async def _llm_context() -> None:
    await HttpUserContext("http://iam.test").get(_identity())


CALLS: dict[str, tuple[Any, Callable[[], Any], Callable[[], httpx.Response]]] = {
    "I-8": (principals_mod, _memberships, lambda: httpx.Response(200, json={"roles": ["member"]})),
    "TAC-4": (tac4_mod, _tac4, lambda: httpx.Response(200, json={"has_access": False})),
    "llm-context": (llm_context_mod, _llm_context, lambda: httpx.Response(200, json={})),
}


@pytest.mark.parametrize("route", sorted(CALLS))
async def test_a_worker_call_carries_the_system_caller_headers(
    monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    module, call, response = CALLS[route]
    seen = _wire(monkeypatch, module, lambda request: response())

    assert get_request_context_or_none() is None
    await call()

    (request,) = seen
    _assert_system_caller(request)
    request_id = request.headers.get_list("x-request-id")
    assert len(request_id) == 1 and request.headers.get_list("x-correlation-id") == request_id
    assert get_request_context_or_none() is None  # the scope did not outlive the call


@pytest.mark.parametrize("route", sorted(CALLS))
async def test_an_api_call_replaces_the_end_users_identity_and_keeps_its_trace(
    monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    module, call, response = CALLS[route]
    seen = _wire(monkeypatch, module, lambda request: response())
    outer = _end_user_request()

    with request_context_scope(outer):
        await call()
        assert get_request_context_or_none() is outer  # the end user is back after the call

    (request,) = seen
    _assert_system_caller(request)
    assert request.headers.get_list("x-request-id") == ["req-1"]
    assert request.headers.get_list("x-correlation-id") == ["corr-1"]


async def test_the_subject_of_each_call_is_in_the_path_not_the_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[httpx.Request] = []
    for route in sorted(CALLS):
        module, call, response = CALLS[route]
        seen = _wire(monkeypatch, module, lambda request, r=response: r())
        await call()
        sent += seen

    assert len(sent) == len(CALLS)
    for request in sent:
        assert str(PRINCIPAL) in request.url.path
        assert str(PRINCIPAL) not in "".join(request.headers.values())
