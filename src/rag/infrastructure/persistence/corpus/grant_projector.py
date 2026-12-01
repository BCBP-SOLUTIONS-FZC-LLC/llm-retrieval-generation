"""``corpusscope.GrantProjector`` over ``collection_grants`` (CG-11, LD-21): P-3's only source.

Written best effort as ``rag_app`` by the API's resolver, one transaction per resolution, under RLS
(the pool binds the tenant with ``SET LOCAL``). Never read for authorization (CG-2, CG-11). It is
wired only where ``build_container(project_grants=True)``: the API app. The Worker Pool engine
builds its container with the flag off, and its ``rag_activity`` role has no grant on the table.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from fastapicommon.logging import get_logger

from rag.application.shared.ports import TransactionRunner, TxHandle
from rag.corpusscope import Level

log = get_logger(__name__)

_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"

# ``granted_by`` stays NULL: TAC-4 does not say who granted (migration 0007). ``expires_at`` too.
# The tenant is the transaction's GUC and the collection must be that tenant's: ``uq_grant_active``
# is global and the FK is not RLS-filtered, so an unchecked insert would let tenant B take (and
# probe) the slot of tenant A's collection. ``projected_at`` is the time TAC-4 was read; an older
# answer never overwrites a newer one (the conflict ``WHERE``), nor re-opens a row a newer answer
# retired (the ``NOT EXISTS``). Only ``iam_overlay`` rows are ever touched.
_UPSERT = f"""
INSERT INTO collection_grants (collection_id, tenant_id, subject_type, subject_id, level,
                               projected_at)
SELECT c.id, c.tenant_id, 'user', $2, $3::grant_level, $4
FROM collections c
WHERE c.id = $1 AND c.tenant_id = {_TENANT}
  AND NOT EXISTS (
    SELECT 1 FROM collection_grants g
    WHERE g.collection_id = c.id AND g.subject_type = 'user' AND g.subject_id = $2
      AND g.source = 'iam_overlay' AND g.deleted_at IS NOT NULL AND g.projected_at > $4)
ON CONFLICT (collection_id, subject_type, subject_id) WHERE deleted_at IS NULL
DO UPDATE SET level = EXCLUDED.level, projected_at = EXCLUDED.projected_at
WHERE collection_grants.source = 'iam_overlay'
  AND collection_grants.projected_at <= EXCLUDED.projected_at
"""
_REVOKE = f"""
UPDATE collection_grants SET deleted_at = now(), projected_at = $3
WHERE collection_id = $1 AND subject_type = 'user' AND subject_id = $2 AND deleted_at IS NULL
  AND source = 'iam_overlay' AND tenant_id = {_TENANT} AND projected_at <= $3
"""

_WARN_EVERY_SECONDS = 60.0
_WARN_TENANTS_MAX = 1024


class PgGrantProjector:
    """Records the last overlay answers for ``(collection, user)``; never raises.

    ponytail: no tombstone, so a no-access answer that lands before any row exists cannot stop an
    older grant answer arriving after it; the next uncached resolution corrects it.
    """

    def __init__(self, tx: TransactionRunner, *, timeout_seconds: float = 1.0) -> None:
        self._tx, self._timeout = tx, timeout_seconds
        self._warned: dict[UUID, float] = {}

    async def project(
        self,
        tenant_id: UUID,
        principal_id: UUID,
        answers: Mapping[UUID, tuple[Level | None, datetime]],
    ) -> None:
        """Upsert each ``(level, answered_at)``, or for a ``None`` level soft-delete the row.

        ``tenant_id`` is for the log line only: the row's tenant is the transaction's.
        """

        async def work(tx: TxHandle) -> None:
            for collection_id, (level, at) in answers.items():
                if level is None:
                    await tx.execute(_REVOKE, collection_id, principal_id, at)
                else:
                    await tx.execute(_UPSERT, collection_id, principal_id, level.label, at)

        try:
            await asyncio.wait_for(self._tx.run_in_tx(work), self._timeout)
        except Exception as exc:  # best effort: ids only, never content (OBS-2)
            self._warn(tenant_id, exc)

    def _warn(self, tenant_id: UUID, exc: Exception) -> None:
        """At most one line per tenant per minute: an outage must not flood the log."""
        now = time.monotonic()
        if now - self._warned.get(tenant_id, -_WARN_EVERY_SECONDS) < _WARN_EVERY_SECONDS:
            return
        if len(self._warned) >= _WARN_TENANTS_MAX:
            self._warned.clear()
        self._warned[tenant_id] = now
        log.warning("grant_projection_failed", tenant_id=str(tenant_id), error=type(exc).__name__)
