"""The ``llm-system`` caller on IAM's three read routes (IAM note 2026-11-29, LLD rev 2.152, 2.155).

IAM admits this subsystem on I-8 (memberships), TAC-4 (tender access) and ``llm-context`` as the
principal ``llm-system``: ``x-user-id: llm-system``, ``x-tenant-roles: llm-system`` and
``x-tenant-id``, each header once. The person the call is about is in the path, so the headers only
say who is asking. Inside an API request the platform client would otherwise stamp the end user's
identity on the call, and outside one (a worker, a consumer) it would stamp nothing.

The scope is bound around the one HTTP send, never wider: the pool's tenant setting
(``persistence/pools.py``) and the outbox publisher read the same context, and ``llm-system`` is
not a user id they may see.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID, uuid4

from fastapicommon.context import (
    CurrentUser,
    RequestContext,
    get_request_context_or_none,
    request_context_scope,
)

LLM_SYSTEM = "llm-system"


@contextmanager
def as_llm_system(tenant_id: UUID) -> Iterator[None]:
    """Send the calls made inside as ``llm-system`` for ``tenant_id``.

    The enclosing request's id, correlation id and trace id carry over, so a trace survives; with
    no enclosing context (a worker) a fresh request id is made and the correlation id follows it.
    """
    outer = get_request_context_or_none()
    request_id = (outer.request_id if outer else "") or str(uuid4())
    context = RequestContext(
        request_id=request_id,
        correlation_id=(outer.correlation_id if outer else "") or request_id,
        user=CurrentUser(user_id=LLM_SYSTEM, tenant_id=str(tenant_id), roles=(LLM_SYSTEM,)),
        trace_id=outer.trace_id if outer else "",
    )
    with request_context_scope(context):
        yield
