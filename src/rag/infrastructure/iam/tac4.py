"""TAC-4 client: the overlay grant for ``(tenant, tender, principal)`` (§4.7.2, §22.5)."""

from __future__ import annotations

from uuid import UUID

import httpx
from fastapicommon.logging import get_logger
from fastapicommon.propagation import create_platform_http_client

from rag.corpusscope import TenderAccessRefused
from rag.infrastructure.iam.system_caller import as_llm_system
from rag.infrastructure.resilience import is_refusal

log = get_logger("rag.tac4")
TAC4_PATH = "/internal/tenants/{tenant}/tenders/{tender}/acl/{user}"


class HttpTenderAccess:
    """``corpusscope.TenderAccess`` over IAM's Tender ACL service.

    Body per ``iam-lld-tender-acl-service`` §8.4 (TAC-4): ``{"has_access": true, "access_level":
    "view"|"edit"|"approve", "expires_at": ...}``, or ``{"has_access": false, "access_level":
    null}`` for a successful no-access answer, which IAM never sends as a 404 (CG-5). Anything
    else, including a non-200, raises, so the resolver refuses the request (CG-4).
    """

    def __init__(self, base_url: str, timeout_seconds: float = 0.1) -> None:
        self._base_url = base_url
        self._timeout = timeout_seconds

    async def level(self, tenant_id: UUID, tender_id: UUID, principal_id: UUID) -> str | None:
        """The held level label, or ``None``."""
        path = TAC4_PATH.format(tenant=tenant_id, tender=tender_id, user=principal_id)
        with as_llm_system(tenant_id):
            async with create_platform_http_client(
                base_url=self._base_url, timeout=self._timeout
            ) as client:
                response = await client.get(path)
        if response.status_code != 200:
            if is_refusal(response.status_code):
                # A 4xx is IAM refusing this caller (a wrong route, header or admission): retrying
                # cannot help, and it needs a person (the platform's log alert matches ALERT).
                log.error("ALERT iam_refused", route="TAC-4", status=response.status_code)
                raise TenderAccessRefused(f"TAC-4 answered {response.status_code}")
            log.warning("tac4_refused", status=response.status_code)
            raise httpx.HTTPStatusError(
                "TAC-4 refused", request=response.request, response=response
            )
        try:
            body = response.json()
        except ValueError:
            log.warning("tac4_invalid_body", status=response.status_code, why="not_json")
            raise
        if not isinstance(body, dict) or not isinstance(body.get("has_access"), bool):
            log.warning("tac4_invalid_body", status=response.status_code, why="has_access")
            raise ValueError("TAC-4 has_access is not a boolean")
        if not body["has_access"]:
            return None
        level = body.get("access_level")
        if not isinstance(level, str):
            log.warning("tac4_invalid_body", status=response.status_code, why="access_level")
            raise ValueError("TAC-4 access_level is not a string")
        return level


class UnconfiguredTenderAccess:
    """No IAM URL configured: a request naming a restricted tender is refused (CG-4)."""

    async def level(self, tenant_id: UUID, tender_id: UUID, principal_id: UUID) -> str | None:
        """Always raises."""
        raise RuntimeError("TAC-4 is not configured")
