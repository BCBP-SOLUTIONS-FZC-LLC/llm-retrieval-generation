"""SQS consumers of §12.4: thin adapters from an envelope to one use case.

Every handler does the same four things, in this order, and nothing else:

1. **Tenant.** ``Envelope.tenant_id`` must be a UUID (``'system'`` is not, LD-19) and is bound
   with ``bind_tenant_scope`` before any query. A payload ``tenant_id`` that disagrees is a forgery.
2. **Contract.** The payload is parsed into the fields this service reads; a missing or malformed
   field is poison.
3. **Effect.** One use case. ``ForgedEvent`` and other permanent refusals are poison.
4. **Ledger.** ``processed_events`` under the consumer's own name (EVT-6). Where the effect lives
   in ``llm_generation`` the ledger row commits with it (``Store.process``, PE-1); where it lives in
   ``llm_corpus`` (a different instance) the use case is idempotent on its own and the ledger row
   follows it (``inbox.handler``) — the recorded PE-1 deviation.

*Poison* goes to the queue's DLQ through ``forward_source_message`` and the message is acked
(a decode error or schema violation goes straight to the DLQ, §12.4). An unknown event type is
acked and logged: the subscription filter is the queue's, and an addition on a shared topic must
not wedge the queue. Anything else raises, so SQS redelivers (the library dead-letters at the
configured receive count).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from eventcommon import Envelope
from eventcommon.consumer import DLQPublisher, forward_source_message
from eventcommon.inbox import Store
from eventcommon.inbox import handler as ledger_handler
from fastapicommon.logging import get_logger

from rag.application.corpus.lifecycle import (
    ApplyTenantState,
    ApplyTenderDepartments,
    OffboardTenant,
    RestrictTender,
)
from rag.application.events import contracts as c
from rag.application.events.consumers import (
    CloseTenderCorpus,
    EvictRevokedMember,
    ForgedEvent,
    InvalidateProfileCache,
    ProjectDocumentPurge,
    ProjectDocumentVisibility,
    PropagateTenderPurge,
    ResumeSuspendedRuns,
)
from rag.application.events.ports import LedgerTx
from rag.application.workflows.freeze import PauseTenantRuns, ResumeTenantRuns
from rag.domain.corpus.collection import PLATFORM
from rag.domain.corpus.tenant_lifecycle import TenantAction, action_for_status
from rag.infrastructure.events.schemas import parse_consumed
from rag.infrastructure.persistence.pools import bind_tenant_scope

log = get_logger(__name__)

Handler = Callable[[Envelope[Any]], Awaitable[None]]


class Poison(Exception):
    """A message that can never succeed: dead-lettered at once, never retried."""


@dataclass(frozen=True, slots=True)
class ConsumerServices:
    """The use cases the consumers call (built from ``Container.corpus`` / ``generation``)."""

    apply_tenant_state: ApplyTenantState
    pause_runs: PauseTenantRuns
    resume_runs: ResumeTenantRuns
    offboard_tenant: OffboardTenant
    membership_revoked: EvictRevokedMember
    restrict_tender: RestrictTender
    tender_departments: ApplyTenderDepartments
    close_tender: CloseTenderCorpus
    tender_purge: PropagateTenderPurge
    document_purge: ProjectDocumentPurge
    document_visibility: ProjectDocumentVisibility
    profile_invalidation: InvalidateProfileCache
    quota_resume: ResumeSuspendedRuns
    stream_forward: Handler | None = None
    """LD-110's forwarder, set only where ``STREAM_BASE_URL`` is."""


def tenant_of(env: Envelope[Any], payload_tenant: UUID | None) -> UUID:
    """The envelope's tenant as a UUID, checked against the payload's (EVT-14)."""
    try:
        tenant = UUID(env.tenant_id)
    except ValueError as exc:
        raise Poison(f"tenant_id {env.tenant_id!r} is not a uuid") from exc
    if tenant == PLATFORM:
        raise Poison("tenant_id is the PLATFORM sentinel, which no event may name")
    if payload_tenant is not None and payload_tenant != tenant:
        raise Poison("payload tenant_id disagrees with the envelope's")
    return tenant


def _parse(env: Envelope[Any]) -> Any:
    try:
        return parse_consumed(env.type, env.data)
    except ValueError as exc:  # pydantic.ValidationError is one
        raise Poison(f"invalid {env.type} payload: {exc}") from exc


async def _seen(store: Store, env: Envelope[Any]) -> bool:
    """The read-only ledger lookup that precedes TX-1 (§13.4): a redelivery is a no-op (EVT-6)."""
    return await store.is_processed(UUID(env.id))


def _once(store: Store, env: Envelope[Any]) -> LedgerTx:
    async def once(fn: Callable[[Any], Awaitable[None]]) -> None:
        await store.process(env, fn)

    return once


# --- the six consumers: the document queue's handler serves two event types ---------------
# Each factory returns a handler that already carries its ledger (see the module docstring).


def purge_projection(svc: ConsumerServices, store: Store) -> Handler:
    """``llm-document-rag-q``: ``DocumentPurged`` (§13.4, EVT-1, EVT-14)."""

    async def handle(env: Envelope[Any]) -> None:
        if env.type != c.DOCUMENT_PURGED:
            return _ignore(env)
        p: c.DocumentPurged = _parse(env)
        if (
            not 0 <= p.document_version < 2**31
        ):  # int4 marker column: TX-1 would bump the epoch, TX-2 fail
            raise Poison(f"{env.type} document_version {p.document_version} is out of range")
        tenant = tenant_of(env, p.tenant_id)
        with bind_tenant_scope(tenant):
            if await _seen(store, env):
                return
            await svc.document_purge.execute(
                tenant_id=tenant,
                collection_id=p.collection_id,
                document_id=p.document_id,
                document_version=p.document_version,
                event_id=UUID(env.id),
                once=_once(store, env),
            )

    return handle


def visibility_projection(svc: ConsumerServices, store: Store) -> Handler:
    """``llm-document-rag-q``: ``DocumentVisibilityChanged`` -> epoch bump only (§5.7.16a row 2)."""

    async def handle(env: Envelope[Any]) -> None:
        if env.type != c.DOCUMENT_VISIBILITY_CHANGED:
            return _ignore(env)
        p: c.DocumentVisibilityChanged = _parse(env)
        for name in ("index_generation", "document_version"):
            value = getattr(p, name)
            if value is not None and not 1 <= value < 2**31:  # Ingestion's schema: minimum 1
                raise Poison(f"{env.type} {name} {value} is out of range")
        tenant = tenant_of(env, p.tenant_id)
        with bind_tenant_scope(tenant):
            if await _seen(store, env):
                return
            await svc.document_visibility.execute(
                tenant_id=tenant, collection_id=p.collection_id, once=_once(store, env)
            )

    return handle


def document_events(svc: ConsumerServices, store: Store) -> Handler:
    """The one handler of ``llm-document-rag-q``: a queue has one consumer, so it routes by type.

    Both types share the ledger name ``purge_projection``; event ids are unique, so they do not
    collide. Any other type is acked and logged by the handler it falls to.
    """
    visibility = visibility_projection(svc, store)
    purge = purge_projection(svc, store)

    async def handle(env: Envelope[Any]) -> None:
        await (visibility if env.type == c.DOCUMENT_VISIBILITY_CHANGED else purge)(env)

    return handle


def pack_invalidation(svc: ConsumerServices, store: Store) -> Handler:
    """``domainprofile-llm-invalidate-q``: ``DomainProfilePublished`` (EVT-4)."""

    async def handle(env: Envelope[Any]) -> None:
        if env.type != c.DOMAIN_PROFILE_PUBLISHED:
            return _ignore(env)
        p: c.DomainProfilePublished = _parse(env)
        tenant = tenant_of(env, p.tenant_id)
        with bind_tenant_scope(tenant):
            if await _seen(store, env):
                return
            await svc.profile_invalidation.execute(
                tenant_id=tenant,
                domain=p.domain,
                language=p.language,
                concern=p.concern,
                version=p.version,
                event_id=UUID(env.id),
                once=_once(store, env),
            )

    return handle


def tenant_offboarding(svc: ConsumerServices, store: Store) -> Handler:
    """``TenantMembershipsPurged``, phase one only (EVT-15).

    Nothing is deleted here: collections go to `purging` and the lifecycle row to `purged`; the
    scheduled ``tenant-purge`` sweep deletes after the soak. It is the *only* consumer that purges
    (EVT-5), and it alerts (an ERROR line the platform's log alert matches) on every first run.
    """

    async def handle(env: Envelope[Any]) -> None:
        if env.type != c.TENANT_MEMBERSHIPS_PURGED:
            return _ignore(env)
        p: c.TenantMembershipsPurged = _parse(env)
        tenant = tenant_of(env, p.tenant_id)
        with bind_tenant_scope(tenant):
            await svc.offboard_tenant.execute(tenant, "TenantMembershipsPurged")
        log.error(
            "ALERT tenant_offboarding_phase_one_applied",
            tenant_id=str(tenant),
            event_id=str(env.id),
        )

    return ledger_handler(store, handle)


def _stale(env: Envelope[Any], tenant: UUID, p: c.TenantStateChanged) -> None:
    """A dropped delivery: ids, status and time only, never a payload (OBS-2)."""
    log.warning(
        "tenant_state_stale_dropped",
        tenant_id=str(tenant),
        event_id=str(env.id),
        status=p.status,
        changed_at=p.changed_at.isoformat(),
    )


def tenant_state(svc: ConsumerServices, store: Store) -> Handler:
    """``TenantStateChanged`` (freeze/restore; ``offboarded`` ignored).

    IAM's queues are not ordered, so a delivery strictly older than the newest freeze or restore
    already applied is dropped, before it pauses a run (OQ-121). ``changed_at`` is IAM's.
    """

    async def handle(env: Envelope[Any]) -> None:
        if env.type != c.TENANT_STATE_CHANGED:
            return _ignore(env)
        p: c.TenantStateChanged = _parse(env)
        tenant = tenant_of(env, p.tenant_id)
        if p.changed_at.tzinfo is None:  # an offset-less time cannot be ordered against IAM's
            raise Poison("TenantStateChanged changed_at carries no timezone")
        action = action_for_status(p.status)
        state = svc.apply_tenant_state
        with bind_tenant_scope(tenant):
            if action is not TenantAction.IGNORE and await state.is_stale(tenant, p.changed_at):
                return _stale(env, tenant, p)
            if action is TenantAction.FREEZE:
                await svc.pause_runs.execute()  # first: a section must find its run paused
            applied = await state.execute(tenant, p.status, p.cause, p.changed_at)
            if action is TenantAction.RESTORE and applied is TenantAction.RESTORE:
                await svc.resume_runs.execute()  # last: served again; not for a purged tenant
            elif (
                action is TenantAction.FREEZE
                and applied is TenantAction.IGNORE
                and await state.is_stale(tenant, p.changed_at)
                and await state.is_served(tenant)
            ):
                # A newer restore overtook this freeze between the check and the lock, after the
                # runs were paused: nothing froze the tenant, so nothing may keep them paused.
                await svc.resume_runs.execute()

    return ledger_handler(store, handle)


def member_revoked(svc: ConsumerServices, store: Store) -> Handler:
    """``MembershipRevoked``: drop this service's caches for the tenant and the removed user.

    Eviction only, never a run or a row (``EvictRevokedMember``). The contract is IAM's own LLD
    §7.3.1. The queue's subscription filter is this team's to set when the queue is created
    (IAM rev 2.42, §20 OQ-119), and it must list ``MembershipRevoked``: IAM's tables name only the
    other two types, so a filter copied from them would never call this handler.
    """

    async def handle(env: Envelope[Any]) -> None:
        if env.type != c.MEMBERSHIP_REVOKED:
            return _ignore(env)
        p: c.MembershipRevoked = _parse(env)
        tenant = tenant_of(env, p.tenant_id)
        with bind_tenant_scope(tenant):
            await svc.membership_revoked.execute(tenant_id=tenant, user_id=p.user_id)

    return ledger_handler(store, handle)


def membership(svc: ConsumerServices, store: Store) -> Handler:
    """``membership-rag-q`` (IAM CD-44): one queue carrying IAM's tenant and member events.

    The offboarding, revocation and state handlers each ignore a type that is not theirs, so the
    queue routes on ``Envelope.type`` and all share the one ledger name.
    """
    offboarding = tenant_offboarding(svc, store)
    revoked = member_revoked(svc, store)
    state = tenant_state(svc, store)
    by_type = {c.TENANT_MEMBERSHIPS_PURGED: offboarding, c.MEMBERSHIP_REVOKED: revoked}

    async def handle(env: Envelope[Any]) -> None:
        await by_type.get(env.type, state)(env)

    return handle


def tender_lifecycle(svc: ConsumerServices, store: Store) -> Handler:
    """``tender-rag-q``: restricted, departments, purged and the six terminal outcomes (COL-8)."""

    async def handle(env: Envelope[Any]) -> None:
        if env.type == c.TENDER_DEPARTMENTS_CHANGED:
            return await _departments(svc, env)
        if env.type not in c.CONSUMED or c.CONSUMED[env.type] is not c.TenderEvent:
            return _ignore(env)
        p: c.TenderEvent = _parse(env)
        tenant = tenant_of(env, p.tenant_id)
        with bind_tenant_scope(tenant):
            if env.type == c.TENDER_RESTRICTED:
                await svc.restrict_tender.execute(tenant, p.tender_id)
            elif env.type == c.TENDER_PURGED:
                await svc.tender_purge.execute(
                    tenant_id=tenant, tender_id=p.tender_id, event_id=UUID(env.id)
                )
            else:
                await svc.close_tender.execute(
                    tenant_id=tenant, tender_id=p.tender_id, event_id=UUID(env.id)
                )

    return ledger_handler(store, handle)


async def _departments(svc: ConsumerServices, env: Envelope[Any]) -> None:
    """``TenderDepartmentsChanged``: the version must be positive; the rest is the use case's."""
    p: c.TenderDepartmentsChanged = _parse(env)
    if not 0 < p.version < 2**63:  # the column is a bigint; a value outside it can never succeed
        raise Poison(f"{env.type} version {p.version} is out of range")
    tenant = tenant_of(env, p.tenant_id)
    with bind_tenant_scope(tenant):
        await svc.tender_departments.execute(
            tenant, p.tender_id, p.version, [(d.department_id, d.relation) for d in p.departments]
        )


def quota_resume(svc: ConsumerServices, store: Store) -> Handler:
    """``usage-rag-q``: ``TenantQuotaRestored`` (LD-70, ASYNC-8)."""

    async def handle(env: Envelope[Any]) -> None:
        if env.type != c.TENANT_QUOTA_RESTORED:
            return _ignore(env)
        p: c.TenantQuotaRestored = _parse(env)
        tenant = tenant_of(env, p.tenant_id)
        with bind_tenant_scope(tenant):
            await svc.quota_resume.execute(resource=p.resource)

    return ledger_handler(store, handle)


def stream_forward(svc: ConsumerServices, store: Store) -> Handler:
    """LD-110: post each ``llm-generation-events`` message, unchanged, to the stream gateway.

    No ledger: a progress event is a frame for a screen, not state, and a ledger row per frame
    would swamp ``processed_events``. A redelivery posts twice, which the gateway is taken to
    absorb by envelope id (``forwarder.py``).
    """
    if svc.stream_forward is None:
        raise ValueError("STREAM_BASE_URL is required where STREAM_QUEUE_URL is set")
    return svc.stream_forward


def _ignore(env: Envelope[Any]) -> None:
    log.info("ignoring_event_type_on_queue", event_type=env.type, event_id=str(env.id))


def poison_safe(handler: Handler, dlq: DLQPublisher) -> Handler:
    """Dead-letter a message that can never succeed, and ack it (``forward_source_message``)."""

    async def guarded(env: Envelope[Any]) -> None:
        try:
            try:
                UUID(env.id)  # the ledger key: a bad id can never succeed, so no retries (RP4-043)
            except ValueError:
                raise Poison("envelope id is not a uuid") from None
            await handler(env)
        except (Poison, ForgedEvent) as exc:
            log.error(
                "poison_event", event_type=env.type, event_id=str(env.id), error=type(exc).__name__
            )
            await forward_source_message(dlq, f"poison: {exc}"[:256])

    return guarded
