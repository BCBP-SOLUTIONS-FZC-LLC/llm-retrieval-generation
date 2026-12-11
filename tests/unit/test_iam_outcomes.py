"""What IAM's answers become (LLD rev 2.152, 2.153): the I-8 memberships read and TAC-4.

Every case runs the real platform HTTP client over an in-memory transport. The TAC-4 cases run
through a real ``ScopeResolver`` too, because its own 100 ms limit and one retry decide what an
outage looks like. The last tests join the pieces: an identity read, the resolver, the adapter and
the engine's ``translate``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapicommon.propagation import create_platform_http_client as real_client
from tests.support_scope import DEPT_A, FakeStore, principal, row

import rag.infrastructure.iam.principals as principals_mod
import rag.infrastructure.iam.tac4 as tac4_mod
from rag.corpusscope import (
    Level,
    ScopeLevelInsufficient,
    ScopeNotFound,
    ScopeRequest,
    ScopeResolver,
    ScopeStoreUnavailable,
    TenderAccessRefused,
    TenderAccessUnavailable,
)
from rag.domain.shared.errors import (
    DomainError,
    ErrorCode,
    IamOutageError,
    IamRefusedError,
    TenantNotActiveError,
)
from rag.engine import blocks as engine_blocks
from rag.engine.errors import (
    IamRefused,
    IamUnavailable,
    ScopeRevoked,
    TenantAccessSuspended,
    TenantInactive,
    TenantReadOnly,
)
from rag.infrastructure.iam.principals import HttpPrincipalDirectory, UnavailablePrincipalDirectory
from rag.infrastructure.iam.tac4 import HttpTenderAccess
from rag.infrastructure.scope.adapter import to_domain_error, to_principal

TENANT = UUID("11111111-1111-4111-8111-111111111111")
PRINCIPAL = UUID("22222222-2222-4222-8222-222222222222")
DEPARTMENT = UUID("44444444-4444-4444-8444-444444444444")
Handler = Callable[[httpx.Request], httpx.Response]


def _over(monkeypatch: pytest.MonkeyPatch, module: Any, handler: Any) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    async def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        result = handler(request)
        return await result if asyncio.iscoroutine(result) else result  # type: ignore[no-any-return]

    monkeypatch.setattr(
        module,
        "create_platform_http_client",
        lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw),
    )
    return seen


def _body(**changes: Any) -> dict[str, Any]:
    """An I-8 body the way IAM's note describes it."""
    body: dict[str, Any] = {
        "user_id": str(PRINCIPAL),
        "tenant_id": str(TENANT),
        "roles": ["member", "tender_admin"],
        "status": "active",
        "subscription_status": "active",
        "read_only": False,
        "plan": "pro",
        "departments": [
            {"department_id": str(DEPARTMENT), "code": "ENG", "role_level": "approver"}
        ],
    }
    body.update(changes)
    return body


async def _read(monkeypatch: pytest.MonkeyPatch, handler: Any) -> Any:
    _over(monkeypatch, principals_mod, handler)
    return await HttpPrincipalDirectory("http://iam.test").identity_for(
        TENANT, PRINCIPAL, plan="pro", residency_mode="standard"
    )


# --- I-8: the body -------------------------------------------------------------------------


async def test_an_active_member_is_read_with_roles_and_role_level_departments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity = await _read(monkeypatch, lambda r: httpx.Response(200, json=_body()))
    assert identity.roles == {"member", "tender_admin"}
    assert [(d.department_id, d.role) for d in identity.departments] == [(DEPARTMENT, "approver")]


@pytest.mark.parametrize("status", ["trial", "active", "past_due"])
async def test_a_tenant_that_admits_work_is_read(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    body = _body(subscription_status=status)
    assert (await _read(monkeypatch, lambda r: httpx.Response(200, json=body))).roles


@pytest.mark.parametrize("status", ["suspended", "trial_expired", "offboarded", "cancelled"])
async def test_a_tenant_that_admits_no_work_raises_with_its_status(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    body = _body(subscription_status=status, read_only=status == "cancelled")
    with pytest.raises(TenantNotActiveError) as caught:
        await _read(monkeypatch, lambda r: httpx.Response(200, json=body))
    assert caught.value.subscription_status == status
    assert caught.value.code is ErrorCode.TENANT_NOT_ACTIVE
    assert caught.value.extensions == {}  # the status never reaches an RFC 9457 response


async def test_the_read_only_flag_alone_is_a_cancelled_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(TenantNotActiveError) as caught:
        await _read(monkeypatch, lambda r: httpx.Response(200, json=_body(read_only=True)))
    assert caught.value.subscription_status == "cancelled"


async def test_an_unknown_subscription_status_alerts_and_is_not_a_terminal_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = _body(subscription_status="frozen")
    with pytest.raises(IamRefusedError):
        await _read(monkeypatch, lambda r: httpx.Response(200, json=body))


async def test_a_missing_subscription_status_skips_the_tenant_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = _body()
    del body["subscription_status"], body["read_only"]
    assert (await _read(monkeypatch, lambda r: httpx.Response(200, json=body))).roles


async def test_a_suspended_member_reads_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    identity = await _read(
        monkeypatch, lambda r: httpx.Response(200, json=_body(status="suspended"))
    )
    assert identity.roles == frozenset() and identity.departments == ()


@pytest.mark.parametrize("status", ["removed", "invited", "deactivated", "", "SUSPENDED"])
async def test_any_membership_that_is_not_active_reads_nothing(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    """An allowlist, not a denylist: a status IAM adds later must not keep the roles."""
    identity = await _read(monkeypatch, lambda r: httpx.Response(200, json=_body(status=status)))
    assert identity.roles == frozenset() and identity.departments == ()


async def test_a_membership_with_no_status_keeps_what_it_has(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = _body()
    del body["status"]  # an IAM that predates the field
    assert (await _read(monkeypatch, lambda r: httpx.Response(200, json=body))).roles


MEMBER_NOT_FOUND = {
    "errorCode": "MEMBER_NOT_FOUND",
    "detail": "no active membership in this tenant",
}
PROBLEM = {"content-type": "application/problem+json"}


def member_not_found() -> httpx.Response:
    return httpx.Response(404, json=MEMBER_NOT_FOUND, headers=PROBLEM)


async def test_a_member_that_is_not_found_reads_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    identity = await _read(monkeypatch, lambda r: member_not_found())
    assert identity.roles == frozenset() and identity.departments == ()


@pytest.mark.parametrize(
    "answer",
    [
        lambda: httpx.Response(404, json={"errorCode": "ROUTE_NOT_FOUND"}, headers=PROBLEM),
        lambda: httpx.Response(404, json=MEMBER_NOT_FOUND),  # right code, not a problem document
        lambda: httpx.Response(404),  # a proxy or a wrong path
        lambda: httpx.Response(404, text="<html>not found</html>"),
        lambda: httpx.Response(404, json=["MEMBER_NOT_FOUND"], headers=PROBLEM),
    ],
)
async def test_a_404_that_is_not_iams_member_answer_is_an_outage_not_a_non_member(
    monkeypatch: pytest.MonkeyPatch, answer: Callable[[], httpx.Response]
) -> None:
    """RP1-034: a wrong URL read as 'not a member', so every run would end scope_revoked."""
    with pytest.raises(IamOutageError):  # retryable and alerted; never an empty identity
        await _read(monkeypatch, lambda r: answer())


# --- I-8: the failures ---------------------------------------------------------------------


@pytest.mark.parametrize("status", [400, 401, 403, 409])
async def test_a_refusal_is_not_retried_and_never_an_outage(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    seen = _over(monkeypatch, principals_mod, lambda r: httpx.Response(status))
    with pytest.raises(IamRefusedError) as caught:
        await HttpPrincipalDirectory("http://iam.test").identity_for(
            TENANT, PRINCIPAL, plan=None, residency_mode="standard"
        )
    assert not isinstance(caught.value, IamOutageError) and len(seen) == 1
    assert caught.value.code is ErrorCode.SCOPE_STORE_UNAVAILABLE  # the API's answer is unchanged


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503])
async def test_a_server_failure_or_a_try_later_is_an_outage(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    with pytest.raises(IamOutageError):
        await _read(monkeypatch, lambda r: httpx.Response(status))


def _times_out(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("slow", request=request)


def _unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("no route", request=request)


@pytest.mark.parametrize("fail", [_times_out, _unreachable])
async def test_a_timeout_or_an_unreachable_host_is_an_outage(
    monkeypatch: pytest.MonkeyPatch, fail: Handler
) -> None:
    with pytest.raises(IamOutageError):
        await _read(monkeypatch, fail)


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, json=["a list"]),
        httpx.Response(200, json=_body(departments=[{"role_level": "approver"}])),
        httpx.Response(200, json=_body(departments=[{"department_id": "x", "role_level": "a"}])),
    ],
)
async def test_an_unreadable_body_is_an_outage_never_an_empty_identity(
    monkeypatch: pytest.MonkeyPatch, answer: httpx.Response
) -> None:
    with pytest.raises(IamOutageError):
        await _read(monkeypatch, lambda r: answer)


async def test_with_no_iam_address_the_read_is_refused_not_retried() -> None:
    with pytest.raises(IamRefusedError):
        await UnavailablePrincipalDirectory().identity_for(
            TENANT, PRINCIPAL, plan=None, residency_mode="standard"
        )


# --- TAC-4 through the real resolver -------------------------------------------------------

TENDER = uuid4()


def _resolver(tac4: HttpTenderAccess, timeout: float = 0.5) -> ScopeResolver:
    restricted = row("tender", tender=TENDER, restricted=True)
    return ScopeResolver(store=FakeStore([restricted]), tac4=tac4, store_timeout_seconds=timeout)  # type: ignore[arg-type]


async def _resolve(tac4: HttpTenderAccess, timeout: float = 0.5) -> Any:
    return await _resolver(tac4, timeout).resolve(
        principal("member"), ScopeRequest(tender_id=TENDER)
    )


async def test_tac4_grants_and_no_access_still_work(monkeypatch: pytest.MonkeyPatch) -> None:
    _over(monkeypatch, tac4_mod, lambda r: httpx.Response(200, json={"has_access": True,
          "access_level": "edit", "expires_at": None}))  # fmt: skip
    assert (await _resolve(HttpTenderAccess("http://iam.test"))).level is Level.GENERATE
    _over(monkeypatch, tac4_mod, lambda r: httpx.Response(200, json={"has_access": False}))
    with pytest.raises(ScopeNotFound):  # no access is an answer, not an outage
        await _resolve(HttpTenderAccess("http://iam.test"))


@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_tac4_refusal_is_raised_at_once_and_is_not_an_outage(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    seen = _over(monkeypatch, tac4_mod, lambda r: httpx.Response(status))
    with pytest.raises(TenderAccessRefused) as caught:
        await _resolve(HttpTenderAccess("http://iam.test"))
    assert not isinstance(caught.value, ScopeStoreUnavailable) and len(seen) == 1  # no retry


@pytest.mark.parametrize("status", [500, 503, 429])
async def test_tac4_server_failure_is_a_tender_access_outage_after_one_retry(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    seen = _over(monkeypatch, tac4_mod, lambda r: httpx.Response(status))
    with pytest.raises(TenderAccessUnavailable):
        await _resolve(HttpTenderAccess("http://iam.test"))
    assert len(seen) == 2


async def test_tac4_unreadable_body_is_an_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    _over(monkeypatch, tac4_mod, lambda r: httpx.Response(200, content=b"<html>"))
    with pytest.raises(TenderAccessUnavailable):
        await _resolve(HttpTenderAccess("http://iam.test"))


async def test_a_slow_tac4_is_an_outage_even_when_the_resolver_limit_fires_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The client and the resolver both default to 100 ms; either may win the race."""

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return httpx.Response(200, json={"has_access": False})

    _over(monkeypatch, tac4_mod, slow)
    for client_limit in (0.05, 5.0):  # the client's timeout fires first, then the resolver's
        with pytest.raises(TenderAccessUnavailable):
            await _resolve(HttpTenderAccess("http://iam.test", client_limit), timeout=0.05)


# --- the adapter and the engine ------------------------------------------------------------


def test_the_scope_adapter_tells_a_tac4_outage_and_refusal_from_a_store_outage() -> None:
    assert isinstance(to_domain_error(TenderAccessUnavailable("x")), IamOutageError)
    assert isinstance(to_domain_error(TenderAccessRefused("x")), IamRefusedError)
    store = to_domain_error(ScopeStoreUnavailable("x"))
    assert store.code is ErrorCode.SCOPE_STORE_UNAVAILABLE
    assert not isinstance(store, (IamOutageError, IamRefusedError))  # a store outage stays raw


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (IamOutageError(), IamUnavailable),
        (IamRefusedError(), IamRefused),
        (TenantNotActiveError("suspended"), TenantAccessSuspended),
        (TenantNotActiveError("trial_expired"), TenantInactive),
        (TenantNotActiveError("offboarded"), TenantInactive),
        (TenantNotActiveError("cancelled"), TenantReadOnly),
        (TenantNotActiveError("something_new"), TenantInactive),
    ],
)
def test_translate_names_each_iam_outcome(raised: Exception, expected: type[Exception]) -> None:
    got = engine_blocks.translate(raised)
    assert isinstance(got, expected) and str(got) == str(expected())


def test_a_plain_store_outage_or_plain_inactive_tenant_is_not_renamed() -> None:
    for plain in (
        DomainError(ErrorCode.SCOPE_STORE_UNAVAILABLE),
        DomainError(ErrorCode.TENANT_NOT_ACTIVE),
    ):
        assert engine_blocks.translate(plain) is plain


# --- an identity that reads nothing ends the run scope_revoked -----------------------------


async def _revoked_for(monkeypatch: pytest.MonkeyPatch, rows: list[Any], answer: Any) -> Exception:
    """Read an identity from IAM, resolve it at the run's level, and name what the engine raises."""
    identity = await _read(monkeypatch, lambda r: answer)
    assert identity.roles == frozenset() and identity.departments == ()
    resolver = ScopeResolver(store=FakeStore(rows), tac4=tac4_mod_stub(), store_timeout_seconds=0.5)
    with pytest.raises((ScopeNotFound, ScopeLevelInsufficient)) as caught:
        await resolver.resolve(to_principal(identity), ScopeRequest(), required=Level.GENERATE)
    return engine_blocks.translate(to_domain_error(caught.value))


def tac4_mod_stub() -> Any:
    class Never:
        async def level(self, *args: Any) -> str | None:
            raise AssertionError("an unnamed request never asks TAC-4")

    return Never()


@pytest.mark.parametrize("member", ["not_found", "suspended"])
@pytest.mark.parametrize(
    "rows",
    [
        [],
        [row("tender", departments=(DEPT_A,))],
        [row("reference")],
        [row("tenant"), row("reference"), row("tender", departments=(DEPT_A,))],
    ],
    ids=["no collections", "tender only", "reference only", "tenant, reference and tender"],
)
async def test_a_member_that_reads_nothing_ends_scope_revoked_whatever_collections_exist(
    monkeypatch: pytest.MonkeyPatch, member: str, rows: list[Any]
) -> None:
    answer = (
        member_not_found()
        if member == "not_found"
        else httpx.Response(200, json=_body(status="suspended"))
    )
    assert isinstance(await _revoked_for(monkeypatch, rows, answer), ScopeRevoked)
