"""FC-12: ``CorpusTenderGate`` as the Worker Pool's ``rag_activity`` login (workers ask 2).

``rag_activity`` holds SELECT on ``collections`` and no UPDATE, so a ``FOR SHARE`` row lock is
refused with ``permission denied`` (a row lock needs UPDATE). The closed-tender answer must hold
for that role too.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from tests.repository.test_corpus_repositories import ActivityTx, _seed, app
from tests.repository.test_g4a_corpus_db import dsn, dsn_base  # noqa: F401 (fixtures)
from tests.support_corpus import TENANT

from rag.domain.shared.enums import CollectionStatus as C
from rag.domain.shared.errors import DomainError, ErrorCode
from rag.infrastructure.persistence.generation.probes import CorpusTenderGate

pytestmark = [
    pytest.mark.integration,
    # BLOCKED-ON-DECISION: COL-14 names FOR SHARE; the fix (drop it) changes LLD text. Remove this
    # marker when the decision is made and the lock is removed (strict: it then fails loudly).
]


async def _close(url: str, tender) -> None:  # type: ignore[no-untyped-def]
    async def work(tx) -> None:  # type: ignore[no-untyped-def]
        await tx.execute(
            "UPDATE collections SET tender_closed_at = now() WHERE tender_id = $1", tender
        )

    await app(url).run_in_tx(work)


async def test_an_open_tender_passes_both_gate_reads_as_rag_activity(dsn: str) -> None:  # noqa: F811
    tender = uuid4()
    col = await _seed(dsn, tender=tender, status=C.ACTIVE)
    gate = CorpusTenderGate(ActivityTx(dsn, TENANT))
    await gate.require_open(tender)
    await gate.require_collections_open([col.id])


async def test_a_closed_tender_is_tender_closed_as_rag_activity(dsn: str) -> None:  # noqa: F811
    tender = uuid4()
    col = await _seed(dsn, tender=tender, status=C.ACTIVE)
    await _close(dsn, tender)
    gate = CorpusTenderGate(ActivityTx(dsn, TENANT))
    with pytest.raises(DomainError) as one:
        await gate.require_open(tender)
    assert one.value.code is ErrorCode.TENDER_CLOSED
    with pytest.raises(DomainError) as two:
        await gate.require_collections_open([col.id])
    assert two.value.code is ErrorCode.TENDER_CLOSED
