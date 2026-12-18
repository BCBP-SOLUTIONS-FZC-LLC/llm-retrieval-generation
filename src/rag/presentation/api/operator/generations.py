"""W-8 ``POST /api/v1/operator/generations/{id}/rematerialise`` (§5.7.14, §18.9, API-14).

The operator prefix is the only one whose gateway route asserts ``platform_operator``; the use
case re-checks it. The body's ``tenant_id`` names the tenant whose run is restarted and the tenant
binding (RLS) is that value, not ``x-tenant-id``, which a platform-realm token does not carry
(API-1, the one exception): a run of another tenant is a ``404``.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from rag.domain.shared.identity import RequestIdentity
from rag.infrastructure.persistence.pools import operator_target_scope
from rag.presentation.api.public.workflows_models import (
    RematerialiseRequest,
    RematerialiseResponse,
)
from rag.presentation.identity import OperatorCaller, get_extra_identity, require_operator
from rag.presentation.workflows_dependencies import WorkflowServices, get_workflows

router = APIRouter(prefix="/api/v1/operator", tags=["operator"])

Operator = Annotated[OperatorCaller, Depends(require_operator)]
Services = Annotated[WorkflowServices, Depends(get_workflows)]


@router.post(
    "/generations/{generation_id}/rematerialise",
    response_model=RematerialiseResponse,
    status_code=202,
)
async def rematerialise(
    generation_id: UUID, body: RematerialiseRequest, operator: Operator, services: Services
) -> RematerialiseResponse:
    """W-8: start a lost run's workflow again from the run row; audited, ticket required."""
    extra = get_extra_identity()
    identity = RequestIdentity(
        tenant_id=body.tenant_id,
        principal_id=operator.user_id,
        roles=frozenset(operator.roles),
        departments=extra.departments,
        plan=extra.plan,
        feature_flags=extra.feature_flags,
        residency_mode=extra.residency_mode,
    )
    with operator_target_scope(operator.user_id, body.tenant_id):
        result = await services.rematerialise.execute(
            identity, generation_id, body.ticket_ref, body.reason
        )
    return RematerialiseResponse.of(result)
