"""GEN-3 store probe and the COL-14 tender gate: small reads the admission path needs."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from uuid import UUID

from fastapicommon.logging import get_logger
from pgcommon import AcquireTimeoutError

from rag.application.shared.ports import TransactionRunner, TxHandle
from rag.domain.shared.errors import DomainError, ErrorCode

log = get_logger("rag.persistence.probe")

PROBE_TIMEOUT_SECONDS = 0.1
"""The default bound; ``STORE_PROBE_TIMEOUT_SECONDS`` overrides it."""


class PgStoreProbe:
    """``StoreProbe``: ``llm_generation`` must accept a write transaction (GEN-3).

    100 ms a try, one retry on a timeout or error, no breaker: the failure is wanted (§14.3). The
    100 ms times the query only, from the moment a connection is held: the wait for a pool
    connection is not part of it (rev 2.196). A read-only primary (an answer, never retried) or
    an unreachable server answers ``503 ARTEFACT_STORE_UNWRITABLE`` before a token is spent. A pool
    that stays saturated until its own ``PG_ACQUIRE_TIMEOUT`` is another answer: ``503
    ARTEFACT_STORE_BUSY`` with ``Retry-After``, not retried here (the wait was already long).
    """

    def __init__(
        self, tx: TransactionRunner, timeout_seconds: float = PROBE_TIMEOUT_SECONDS
    ) -> None:
        self._tx = tx
        self._timeout = timeout_seconds

    async def require_writable(self) -> None:
        """Raise ``ARTEFACT_STORE_UNWRITABLE`` unless a read-write transaction opens."""

        async def probe(tx: TxHandle) -> str:
            async with asyncio.timeout(self._timeout):  # the query only, not the connection wait
                return str(await tx.fetchval("SELECT current_setting('transaction_read_only')"))

        state = ""
        for attempt in (1, 2):  # one retry: a hiccup must not read as a dead store
            try:
                state = await self._tx.run_in_tx(probe)
                break
            except AcquireTimeoutError as exc:
                log.warning("store_probe_pool_busy")
                raise DomainError(
                    ErrorCode.ARTEFACT_STORE_BUSY,
                    "The artefact store is busy; retry shortly.",
                    retry_after_seconds=1,
                ) from exc
            except Exception as exc:
                log.warning("store_probe_failed", attempt=attempt, error_type=type(exc).__name__)
                if attempt == 2:
                    raise DomainError(
                        ErrorCode.ARTEFACT_STORE_UNWRITABLE, "The artefact store is not writable."
                    ) from exc
        if state != "off":
            raise DomainError(
                ErrorCode.ARTEFACT_STORE_UNWRITABLE, "The artefact store is not writable."
            )


class CorpusTenderGate:
    """``TenderGate``: a tender with ``tender_closed_at`` takes no new work (COL-14, ART-7).

    A plain read of ``llm_corpus`` in its own transaction (a transaction cannot span the two
    instances, so no lock could hold across the artefact write, and the worker's ``rag_activity``
    role has SELECT only on ``collections``: a row lock needs UPDATE). A close that commits
    afterwards is caught by the archive consumer, which makes the artefact read-only (ART-7) and
    lets a run in flight complete (COL-14, rev 2.181).
    """

    def __init__(self, corpus_tx: TransactionRunner) -> None:
        self._tx = corpus_tx

    async def require_open(self, tender_id: UUID) -> None:
        """Raise ``409 TENDER_CLOSED`` where any collection of the tender is closed."""

        async def closed(tx: TxHandle) -> bool:
            row = await tx.fetchval(
                "SELECT 1 FROM collections WHERE tender_id = $1 AND tender_closed_at IS NOT NULL "
                "LIMIT 1",
                tender_id,
            )
            return row is not None

        if await self._tx.run_in_tx(closed):
            raise DomainError(ErrorCode.TENDER_CLOSED, "The tender has closed.")

    async def require_collections_open(self, collection_ids: Sequence[UUID]) -> None:
        """Raise ``409 TENDER_CLOSED`` where a named collection belongs to a closed tender."""

        async def closed(tx: TxHandle) -> bool:
            row = await tx.fetchval(
                "SELECT 1 FROM collections WHERE id = ANY($1::uuid[]) "
                "AND tender_closed_at IS NOT NULL LIMIT 1",
                list(collection_ids),
            )
            return row is not None

        if await self._tx.run_in_tx(closed):
            raise DomainError(ErrorCode.TENDER_CLOSED, "The tender has closed.")
