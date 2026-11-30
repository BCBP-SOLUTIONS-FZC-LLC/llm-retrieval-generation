"""Which queue a long run starts on: the tenant's grant, the plan as fallback (LLD rev 2.159).

Commercial Entitlements decides who has a dedicated workflow queue: ``"dedicated_workflow_queue"``
in ENT-I1's ``feature_flags``, which is the plan's defaults combined with the tenant's own flags, so
the grant and the plan can differ. Workflow Execution reads the same field. This module is the
whole of that rule on our side, in the order the reply to Entitlements (30 November 2026) fixed:

1. Strict residency wins. It is our own input, so no read is made for it.
2. A missing or unknown plan is refused before any read (``RunStarter.require_plan``).
3. ENT-I1 says ``dedicated_workflow_queue``: the enterprise queue. It does not: the shared queue.
4. A ``404`` is no grant: the shared queue. It is not a fault.
5. A timeout, a ``5xx`` or an unreadable answer: the last answer held for the tenant if it is under
   ten minutes old, else the plan (``enterprise`` takes the enterprise queue).
6. A ``401`` or ``403`` is handled like rule 5 and raises an alert: our admission is wrong, and it
   must never read as "no grant", which would put a tenant on the wrong queue unnoticed.
7. The choice is made once, at run start, and stored with the run (``run_input.dedicated_queue``),
   so a restart or a W-8 rematerialise reuses it and never reads ENT-I1 again.
8. The answer is cached per tenant for at most 60 seconds, in this process.

With no address configured there is no ENT-I1 to read: every choice is the plan's, with no alert
(dev has no mesh, and Entitlements does not admit us there).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol
from uuid import UUID

from fastapicommon.logging import get_logger

from rag.domain.workflows.ids import ENTERPRISE_PLANS, require_known_plan

log = get_logger(__name__)

FLAG = "dedicated_workflow_queue"
CACHE_SECONDS = 60.0
"""A held answer is served without a read for this long (rule 8)."""
STALE_SECONDS = 600.0
"""A held answer is served when ENT-I1 cannot be read, for this long (rule 5)."""
MAX_TENANTS = 10_000
"""Bound on the held answers, the oldest going first; a tenant that falls out is read again."""


class EntitlementsUnavailable(Exception):  # noqa: N818
    """ENT-I1 could not answer: a timeout, a ``5xx``, an unreachable host or an unreadable body."""


class EntitlementsRefused(Exception):  # noqa: N818
    """ENT-I1 refused this caller (a ``4xx`` but ``404``): our admission is wrong."""

    def __init__(self, status: int) -> None:
        super().__init__(f"ENT-I1 answered {status}")
        self.status = status


class EntitlementsReader(Protocol):
    """ENT-I1: the tenant's effective feature flags."""

    async def feature_flags(self, tenant_id: UUID) -> frozenset[str] | None:
        """The flags; ``None`` for a ``404`` (no entitlements held, no grant).

        Raises ``EntitlementsUnavailable`` or ``EntitlementsRefused``.
        """
        ...


class DedicatedQueueChoice:
    """Decides, once per run start, whether a standard-residency tenant gets its dedicated queue."""

    def __init__(
        self,
        reader: EntitlementsReader | None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._reader, self._clock = reader, clock
        self._held: dict[UUID, tuple[bool, float]] = {}

    async def choose(self, tenant_id: UUID, plan: str | None, residency_mode: str) -> bool | None:
        """``True``: the enterprise queue. ``False``: the shared one. ``None``: strict residency.

        ``None`` is not stored: the queue then follows residency alone, whatever the grant says.
        """
        if residency_mode != "standard":
            return None
        by_plan = require_known_plan(plan) in ENTERPRISE_PLANS
        if self._reader is None:
            return by_plan
        now = self._clock()
        held = self._held.get(tenant_id)
        if held is not None and now - held[1] < CACHE_SECONDS:
            return held[0]
        try:
            flags = await self._reader.feature_flags(tenant_id)
        except EntitlementsRefused as exc:
            log.error("ALERT entitlements_refused", status=exc.status, tenant_id=str(tenant_id))
            return self._fallback(held, now, by_plan, "refused")
        except EntitlementsUnavailable:
            log.warning("entitlements_unavailable")
            return self._fallback(held, now, by_plan, "unavailable")
        granted = flags is not None and FLAG in flags  # a 404 is no grant, not a fault
        self._remember(tenant_id, granted, now)
        return granted

    def _fallback(
        self, held: tuple[bool, float] | None, now: float, by_plan: bool, why: str
    ) -> bool:
        """The last answer if it is recent enough, else the plan. Neither is held as an answer."""
        if held is not None and now - held[1] < STALE_SECONDS:
            log.warning("dedicated_queue_from_last_answer", why=why)
            return held[0]
        log.warning("dedicated_queue_from_plan", why=why)
        return by_plan

    def _remember(self, tenant_id: UUID, granted: bool, now: float) -> None:
        self._held.pop(tenant_id, None)  # re-inserted below, so the order is by last answer
        if len(self._held) >= MAX_TENANTS:
            self._held.pop(next(iter(self._held)))  # the one answered longest ago
        self._held[tenant_id] = (granted, now)
