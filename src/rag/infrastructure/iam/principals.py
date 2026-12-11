"""IAM principal re-read for the quota-restored consumer and the engine (ASYNC-11, §22.5).

``GET /api/v1/internal/users/:id/memberships?tenant_id=`` (I-8, ``iam-lld-org-membership-service``),
called as ``llm-system`` (IAM note 2026-11-29): the tenant is a query parameter; the body carries
``roles``, ``departments: [{department_id, code, role_level}]``, the membership ``status`` and
the tenant's ``subscription_status`` and ``read_only`` among other fields.

The outcomes (LLD rev 2.152, 2.153), every one of them failing closed:

* ``404`` problem document with IAM's ``errorCode`` ``MEMBER_NOT_FOUND`` (any other 404 is an
  outage that alerts, below), or a membership whose ``status`` is anything but ``active``
  (``suspended``, or a value we do not know): an identity with no roles and no departments. It
  reads at most ``search`` on a tenant-wide or reference collection, and every caller here (the
  engine's re-read, the quota resume) needs ``generate``, so the run ends ``scope_revoked``. A
  caller that needed less would have to refuse this identity itself.
* ``subscription_status`` ``suspended``, ``trial_expired``, ``offboarded`` or ``cancelled`` (and
  ``read_only``): ``TenantNotActiveError`` carrying that status. An unknown status is IAM's contract
  moving under us, so it alerts as ``IamRefusedError`` rather than ending runs for good; a missing
  one means an IAM that predates the field, and is logged once.
* a ``4xx`` other than ``404``, ``408`` and ``429``: ``IamRefusedError``, no retry, an alert.
* a ``5xx``, a timeout, an unreachable host, an unreadable body or a ``404`` that is not
  ``MEMBER_NOT_FOUND`` (a wrong URL, logged as an alert): ``IamOutageError``. Never read
  as "not a member": an empty department list built from an outage would end live runs.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import httpx
from fastapicommon.logging import get_logger
from fastapicommon.problem import problem_from_response
from fastapicommon.propagation import create_platform_http_client

from rag.domain.shared.errors import IamOutageError, IamRefusedError, TenantNotActiveError
from rag.domain.shared.identity import DepartmentRole, RequestIdentity, ResidencyMode
from rag.infrastructure.iam.system_caller import as_llm_system
from rag.infrastructure.resilience import is_refusal

log = get_logger("rag.principals")
TIMEOUT_SECONDS = 1.0

_SERVING = frozenset({"trial", "active", "past_due"})
_STOPPED = frozenset({"suspended", "trial_expired", "offboarded", "cancelled"})
_state: dict[str, bool] = {"missing_status_logged": False}


def _unreadable() -> IamOutageError:
    return IamOutageError("The principal's memberships cannot be read.")


def _check_tenant(body: dict[str, Any]) -> None:
    """Raise where IAM says the tenant does not admit work."""
    status = body.get("subscription_status")
    if status is None:
        if not _state["missing_status_logged"]:
            _state["missing_status_logged"] = True
            log.warning("iam_subscription_status_missing")
        if body.get("read_only") is True:
            raise TenantNotActiveError("cancelled")
        return
    if not isinstance(status, str) or status not in _SERVING | _STOPPED:
        log.error("ALERT iam_unknown_subscription_status", route="I-8")
        raise IamRefusedError("The identity service answered an unknown subscription status.")
    if status in _STOPPED:
        raise TenantNotActiveError(status)
    if body.get("read_only") is True:  # read_only is true iff cancelled; trust the flag either way
        raise TenantNotActiveError("cancelled")


MEMBER_NOT_FOUND = "MEMBER_NOT_FOUND"
"""IAM's ``errorCode`` for "no active membership in this tenant". Observed on the real
org-membership service (peer test); its swagger gives the 404 but not the code (an assumption)."""


def _is_member_not_found(response: httpx.Response) -> bool:
    """Whether a 404 is IAM saying the principal is not a member, not some other 404.

    A wrong URL, a proxy or a service without the route also answers 404. Read as "not a member"
    it ends every run ``scope_revoked`` (RP1-034); any other 404 is an alerted outage instead.
    """
    try:
        problem = problem_from_response(response)  # None unless application/problem+json
    except ValueError, AttributeError, TypeError:
        return False
    return problem is not None and problem.error_code == MEMBER_NOT_FOUND


class HttpPrincipalDirectory:
    """``PrincipalDirectory`` over IAM."""

    def __init__(self, base_url: str) -> None:
        self._base_url = base_url

    async def identity_for(
        self, tenant_id: UUID, principal_id: UUID, *, plan: str | None, residency_mode: str
    ) -> RequestIdentity:
        """The principal's current roles and departments, inside ``tenant_id``."""
        try:
            with as_llm_system(tenant_id):
                async with create_platform_http_client(
                    base_url=self._base_url, timeout=TIMEOUT_SECONDS
                ) as client:
                    response = await client.get(
                        f"/api/v1/internal/users/{principal_id}/memberships",
                        params={"tenant_id": str(tenant_id)},
                    )
            if response.status_code == 404 and _is_member_not_found(response):
                body: dict[str, Any] = {}
            else:
                response.raise_for_status()
                body = response.json()
            if not isinstance(body, dict):
                raise ValueError("memberships is not an object")
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:  # not IAM's member answer: a wrong URL or route
                log.error("ALERT iam_unexpected_404", route="I-8")
                raise _unreadable() from exc
            if is_refusal(exc.response.status_code):
                log.error("ALERT iam_refused", route="I-8", status=exc.response.status_code)
                raise IamRefusedError("The identity service refused this caller.") from exc
            log.warning("memberships_unavailable", status=exc.response.status_code)
            raise _unreadable() from exc
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("memberships_unavailable", error=type(exc).__name__)
            raise _unreadable() from exc
        _check_tenant(body)
        try:
            departments = tuple(
                DepartmentRole(UUID(str(d["department_id"])), str(d["role_level"]))
                for d in body.get("departments") or []
            )
            roles = frozenset(str(r) for r in body.get("roles") or [])
        except (ValueError, KeyError, TypeError) as exc:
            log.warning("memberships_unavailable", error=type(exc).__name__)
            raise _unreadable() from exc
        status = body.get("status")
        if status is not None and status != "active":  # anything but active reads nothing
            departments, roles = (), frozenset()
        return RequestIdentity(
            tenant_id=tenant_id,
            principal_id=principal_id,
            roles=roles,
            departments=departments,
            plan=plan,
            residency_mode=(
                ResidencyMode.STANDARD if residency_mode == "standard" else ResidencyMode.STRICT
            ),
        )


class UnavailablePrincipalDirectory:
    """No IAM URL configured: nothing can be re-read, so nothing is resumed (fail closed)."""

    async def identity_for(
        self, tenant_id: UUID, principal_id: UUID, *, plan: str | None, residency_mode: str
    ) -> RequestIdentity:
        """Always refused: a missing address is a configuration fault, and a retry cannot fix it."""
        raise IamRefusedError("The identity service is not configured.")
