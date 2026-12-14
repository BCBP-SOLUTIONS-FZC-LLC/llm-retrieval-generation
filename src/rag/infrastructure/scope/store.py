"""``CollectionStore`` over ``llm_corpus``: the resolver's one read (§6.2 steps 2, 6; §4.9)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from rag.application.shared.ports import TransactionRunner, TxHandle
from rag.corpusscope import CollectionRow

_SQL = """
SELECT c.id, c.tenant_id, c.type, c.tender_id, c.restricted, c.status, c.physical_collection,
       c.shard_key, c.purge_epoch, c.weight_override,
       COALESCE(td.department_ids, c.owning_departments) AS owning_departments,
       COALESCE(td.shared_department_ids, '{}') AS shared_departments,
       c.restricted_announced_at,
       CASE WHEN c.type = 'reference' THEN c.active_index_generation
            ELSE (SELECT g.generation FROM index_generations g
                  WHERE g.collection_id = c.id AND g.status = 'active') END AS active_generation,
       ag.embedding_profile AS active_embedding_profile
FROM collections c
LEFT JOIN index_generations ag ON ag.collection_id = c.id AND ag.status = 'active'
LEFT JOIN tender_departments td
       ON td.tenant_id = c.tenant_id AND td.tender_id = c.tender_id AND c.type = 'tender'
WHERE c.tenant_id = $1 OR c.type = 'reference'
"""
"""A Tender with a row in ``tender_departments`` takes its departments from there, an empty list
included (it revokes every department); one with none keeps ``collections.owning_departments``.
A restricted row never reads them: the resolver sends it to TAC-4 (CG-4, COL-8)."""
"""The generation number of a reference row comes from the collection's own column (set with the
first activation, §5.7.17); every other row needs an ``active`` row. The active generation's
embedding profile is read from that row for every type: migration ``0009`` lets a tenant session
read the PLATFORM generations (``platform_read``), so a reference collection is embedded under its
own profile (OQ-128)."""


def _row(r: Any) -> CollectionRow:
    weight = r["weight_override"]
    return CollectionRow(
        id=r["id"],
        tenant_id=r["tenant_id"],
        type=str(r["type"]),
        tender_id=r["tender_id"],
        restricted=r["restricted"],
        status=str(r["status"]),
        physical_collection=r["physical_collection"],
        shard_key=r["shard_key"],
        purge_epoch=int(r["purge_epoch"]),
        active_generation=r["active_generation"],
        weight_override=None if weight is None else float(weight),
        owning_departments=tuple(r["owning_departments"]),
        shared_departments=tuple(r["shared_departments"]),
        restricted_announced_at=r["restricted_announced_at"],
        active_embedding_profile=r["active_embedding_profile"],
    )


class PgCollectionStore:
    """Reads on the primary through the corpus runner, tenant GUC bound by the pool (SCOPE-10)."""

    def __init__(self, tx: TransactionRunner) -> None:
        self._tx = tx

    async def load(self, tenant_id: UUID) -> list[CollectionRow]:
        """The tenant's rows plus the platform reference rows, any status."""

        async def work(tx: TxHandle) -> list[CollectionRow]:
            return [_row(r) for r in await tx.fetch(_SQL, tenant_id)]

        return await self._tx.run_in_tx(work, read_only=True)
