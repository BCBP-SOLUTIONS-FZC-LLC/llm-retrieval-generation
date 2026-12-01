"""LLMCrossTenantAccessUntracked is closed by test: W-8 cannot emit without a ticket (LLD 15.3).

No counter exists for it. The route requires ``min_length=1`` and the use case refuses an empty
or whitespace-only ticket before it starts anything or writes the ``cross_tenant_access`` record.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from tests.support_workflows import WfRig, seed_document
from tests.usecase.test_workflows import OPERATOR

from rag.presentation.api.public.workflows_models import RematerialiseRequest


@pytest.mark.parametrize("ticket", ["", " ", "   ", "\t\n"])
async def test_a_blank_ticket_is_refused_and_nothing_is_emitted(ticket: str) -> None:
    r = WfRig()
    _, run, _ = seed_document(r.world)
    with pytest.raises(ValueError, match="ticket_ref is required"):
        await r.rematerialise.execute(OPERATOR, run.id, ticket, None)
    assert r.workflows.starts == []
    assert r.world.audit.entries == []


def test_the_route_body_refuses_an_empty_ticket() -> None:
    with pytest.raises(ValidationError):
        RematerialiseRequest(ticket_ref="")
