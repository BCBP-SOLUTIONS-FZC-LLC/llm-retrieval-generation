"""The ENT-I1 client: what it sends, and how it reads each answer Entitlements can give.

Entitlements admits this service by its mesh identity and reads no user identity, so the call must
carry the tenant and the request's ids and nothing about a user, even when it is made inside a
request that has one. Every answer is either flags, "no grant" (a 404), "cannot say" or "refused".
"""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapicommon.context import CurrentUser, RequestContext, request_context_scope

from rag.application.workflows.entitlements import EntitlementsRefused, EntitlementsUnavailable
from rag.infrastructure.entitlements.client import ENT_I1_PATH, HttpEntitlementsReader

TENANT = uuid4()


class Server:
    """A ``MockTransport`` that records each request and answers as scripted."""

    def __init__(self, response: httpx.Response | Exception) -> None:
        self.response, self.requests = response, []

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            if isinstance(self.response, Exception):
                raise self.response
            return self.response

        return httpx.MockTransport(handle)

    def reader(self, **kw: Any) -> HttpEntitlementsReader:
        return HttpEntitlementsReader("http://ent.invalid", transport=self.transport(), **kw)


def ok(body: Any) -> httpx.Response:
    return httpx.Response(200, json=body)


async def test_it_reads_the_feature_flags_of_the_tenants_entitlements() -> None:
    server = Server(
        ok({"feature_flags": ["dedicated_workflow_queue", "x"], "plan": "enterprise", "extra": 1})
    )
    flags = await server.reader().feature_flags(TENANT)
    assert flags == frozenset({"dedicated_workflow_queue", "x"})
    (request,) = server.requests
    assert request.method == "GET" and request.url.path == ENT_I1_PATH.format(tenant=TENANT)


async def test_an_empty_array_is_an_answer_and_a_404_is_no_grant() -> None:
    assert await Server(ok({"feature_flags": []})).reader().feature_flags(TENANT) == frozenset()
    no_grant = httpx.Response(404, json={"errorCode": "NOT_FOUND"})
    assert await Server(no_grant).reader().feature_flags(TENANT) is None


# --- what is sent: the tenant, the request's ids, and no user ------------------------------------
async def test_it_sends_the_tenant_and_a_request_id_and_no_user_identity() -> None:
    server = Server(ok({"feature_flags": []}))
    await server.reader().feature_flags(TENANT)
    headers = server.requests[0].headers
    assert headers["x-tenant-id"] == str(TENANT)
    assert headers["x-request-id"] and headers["x-correlation-id"]  # a fresh one outside a request
    assert "x-user-id" not in headers and "x-tenant-roles" not in headers


async def test_inside_a_users_request_the_users_identity_is_not_forwarded_but_the_ids_are() -> None:
    server = Server(ok({"feature_flags": []}))
    context = RequestContext(
        request_id="req-7",
        correlation_id="corr-7",
        user=CurrentUser(user_id="u-123", tenant_id=str(uuid4()), roles=("tender_admin", "member")),
        trace_id="",
    )
    with request_context_scope(context):
        await server.reader().feature_flags(TENANT)
    headers = server.requests[0].headers
    assert (headers["x-request-id"], headers["x-correlation-id"]) == ("req-7", "corr-7")
    assert headers["x-tenant-id"] == str(TENANT)  # the tenant asked about, not the context's
    assert "x-user-id" not in headers and "x-tenant-roles" not in headers
    assert "u-123" not in repr(dict(headers)) and "tender_admin" not in repr(dict(headers))


async def test_the_users_context_is_restored_after_the_call() -> None:
    """The scope is bound around the one send, so the pool's tenant setting and the outbox never
    see it (the same rule as ``as_llm_system``)."""
    from fastapicommon.context import get_user_id

    server = Server(ok({"feature_flags": []}))
    context = RequestContext(
        request_id="r", correlation_id="c", user=CurrentUser("u-1", str(TENANT), ("member",))
    )
    with request_context_scope(context):
        await server.reader().feature_flags(TENANT)
        assert get_user_id() == "u-1"


# --- the answers ---------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404, json={"errorCode": "ROUTE_NOT_FOUND"}),  # a wrong path or base URL
        httpx.Response(404, json={"code": "NOT_FOUND"}),  # the old, wrong field name
        httpx.Response(404),  # no body
        httpx.Response(404, text="<html>not found</html>"),  # not JSON
        httpx.Response(404, json=["NOT_FOUND"]),  # not an object
    ],
)
async def test_a_404_that_is_not_not_found_is_a_refusal_not_no_grant(
    response: httpx.Response,
) -> None:
    with pytest.raises(EntitlementsRefused) as caught:
        await Server(response).reader().feature_flags(TENANT)
    assert caught.value.status == 404


@pytest.mark.parametrize("status", [401, 403, 400, 405, 410, 422])
async def test_a_4xx_but_404_is_a_refusal_of_this_caller(status: int) -> None:
    with pytest.raises(EntitlementsRefused) as caught:
        await Server(httpx.Response(status)).reader().feature_flags(TENANT)
    assert caught.value.status == status


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
async def test_a_5xx_and_the_retry_later_statuses_are_cannot_say(status: int) -> None:
    with pytest.raises(EntitlementsUnavailable):
        await Server(httpx.Response(status)).reader().feature_flags(TENANT)


@pytest.mark.parametrize(
    "body",
    [
        {},  # missing
        {"feature_flags": None},  # null: the contract says never
        {"feature_flags": "dedicated_workflow_queue"},  # a string is not an array
        {"feature_flags": {"dedicated_workflow_queue": True}},
        {"feature_flags": ["ok", 3]},  # an entry that is not a name
        ["feature_flags"],
        None,
        "x",
    ],
)
async def test_an_answer_without_a_readable_array_is_cannot_say_never_no_grant(body: Any) -> None:
    with pytest.raises(EntitlementsUnavailable):
        await Server(ok(body)).reader().feature_flags(TENANT)


async def test_a_body_that_is_not_json_is_cannot_say() -> None:
    with pytest.raises(EntitlementsUnavailable):
        await Server(httpx.Response(200, content=b"<html>")).reader().feature_flags(TENANT)


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("slow"),
        httpx.ConnectTimeout("slow"),
        httpx.RemoteProtocolError("closed"),
    ],
)
async def test_an_unreachable_or_slow_entitlements_is_cannot_say(error: Exception) -> None:
    with pytest.raises(EntitlementsUnavailable):
        await Server(error).reader().feature_flags(TENANT)


async def test_it_gives_up_at_its_own_deadline_not_the_transports() -> None:
    """A start waits on this: the whole call is bounded by the configured timeout."""

    class Hang(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(30)
            raise AssertionError("unreachable")

    reader = HttpEntitlementsReader("http://ent.invalid", 0.05, transport=Hang())
    with pytest.raises(EntitlementsUnavailable):
        await asyncio.wait_for(reader.feature_flags(TENANT), 2)


async def test_it_makes_one_attempt_and_never_retries() -> None:
    server = Server(httpx.Response(503))
    with pytest.raises(EntitlementsUnavailable):
        await server.reader().feature_flags(TENANT)
    assert len(server.requests) == 1
