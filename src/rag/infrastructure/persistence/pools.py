"""Pool factories for the two Postgres instances (§4.1), via ``pgcommon.Pool``."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from dataclasses import replace
from datetime import timedelta
from uuid import UUID

from fastapicommon.context import get_request_context_or_none
from fastapicommon.logging import get_logger
from pgcommon import (
    Config,
    ConfigWarning,
    GUCSet,
    Pool,
    StructlogLogger,
    config_from_env,
    guc_set_from_context,
    with_guc_set,
)

from rag.domain.corpus.collection import PLATFORM, RESERVED_TENANTS
from rag.infrastructure.config import Settings

log = get_logger(__name__)

DEFAULT_LOCK_TIMEOUT = timedelta(seconds=5)
"""Code default of ``PG_LOCK_TIMEOUT`` (the chart sets the same 5 s): a deployment that forgets the
variable keeps the protection. ``PG_LOCK_TIMEOUT=0s`` in the environment turns it off."""

# ``config_from_env`` also assembles a DSN from DATABASE_URL / PG_HOST / PG_USER ...; ours come
# from Settings (two databases, their own variable names), so warnings about those are noise.
_DSN_WARNING_KEYS = frozenset(
    {"DATABASE_URL", "PG_USER/PG_DBNAME", "PG_HOST", "PG_PORT", "PG_PASSWORD", "PG_SSLMODE"}
)
_warned: set[tuple[str, str]] = set()


_operator_target: ContextVar[GUCSet | None] = ContextVar("rag_operator_target", default=None)
"""The identity an operator route binds for one call (W-8, API-1 exception); ``None`` elsewhere."""


def request_guc_provider() -> GUCSet | None:
    """GUC identity for the current request, from the platform ``RequestContext``.

    An operator route that names its target tenant in the body (``operator_target_scope``) wins
    over the header: the platform token carries no tenant, so whatever the gateway sends there
    must not decide the binding (W-8).

    Outside a request (an event consumer, a sweep) it falls back to the scope bound by
    ``bind_tenant_scope`` / the eventcommon consumer, and is ``None`` when neither exists, so no
    GUC is bound and RLS (``NULLIF(..., '')``) matches nothing. An inconsistent set (user without
    tenant) is returned as is: ``pgcommon`` validates it on acquire and raises an
    ``IDENTITY_ERRORS`` member, which ``presentation.errors`` answers as 401.
    """
    target = _operator_target.get()
    if target is not None:
        return target
    context = get_request_context_or_none()
    if context is None or not (context.user_id or context.tenant_id):
        return guc_set_from_context()
    return GUCSet(
        user_id=context.user_id or "",
        tenant_id=context.tenant_id or "",
        tenant_roles=context.roles,
    )


def _log_warnings_once(warnings: list[ConfigWarning]) -> None:
    """The library asks for every warning to be logged at startup, once (a typo'd tuning value)."""
    for w in warnings:
        if w.key in _DSN_WARNING_KEYS or (w.key, w.reason) in _warned:
            continue
        _warned.add((w.key, w.reason))
        log.warning("pgcommon_config_warning", key=w.key, reason=w.reason)


def pool_config(
    dsn: str,
    name: str,
    settings: Settings,
    *,
    max_conns: int | None = None,
    min_conns: int | None = None,
    guc: bool = True,
    pgbouncer: bool = True,
) -> Config:
    """The ``pgcommon.Config`` of every pool this service opens; nothing else builds one.

    Tuning (``PG_STATEMENT_TIMEOUT``, ``PG_LOCK_TIMEOUT``, ``PG_ACQUIRE_TIMEOUT``,
    ``PG_SLOW_QUERY_THRESHOLD``, ``PG_MAX_CONN_LIFETIME`` and the rest of the library's ``PG_*``
    variables) is parsed and validated by ``pgcommon.config_from_env``, which replaces a bad value
    with a safe default and a warning, logged once. What stays ours, because it is a security or
    topology decision and not tuning: the DSN (two databases, their own variable names), the pool
    name and size (``PG_MAX_CONNS`` must equal PgBouncer's pool size, so a typo fails at startup
    instead of becoming a default), PgBouncer mode (read leniently by the library, asserted as
    exactly ``true`` by ``assert_isolation_config``) and the tenant GUC provider.
    """
    base, warnings = config_from_env()
    _log_warnings_once(warnings)
    return replace(
        base,
        lock_timeout=base.lock_timeout
        if "PG_LOCK_TIMEOUT" in os.environ
        else DEFAULT_LOCK_TIMEOUT,  # the statement timeout is left to the environment
        dsn=dsn,
        pool_name=name,
        max_conns=max_conns if max_conns is not None else settings.pg_max_conns,
        min_conns=min_conns
        if min_conns is not None
        else (base.min_conns if "PG_MIN_CONNS" in os.environ else None),
        pgbouncer_mode=pgbouncer,
        guc_provider=request_guc_provider if guc else None,
        logger=StructlogLogger(),
    )


async def create_corpus_pool(settings: Settings) -> Pool:
    """Pool for ``llm_corpus`` (primary)."""
    return await Pool.create(pool_config(settings.corpus_database_url, "corpus", settings))


async def create_generation_pool(settings: Settings) -> Pool:
    """Pool for ``llm_generation``."""
    return await Pool.create(pool_config(settings.generation_database_url, "generation", settings))


@contextmanager
def bind_tenant_scope(tenant_id: UUID) -> Iterator[None]:
    """Bind ``tenant_id`` for every pool query in the block (RLS, §4.8.1), outside a request.

    Consumers bind the validated envelope tenant, sweeps the tenant they iterate. Nothing here
    trusts the caller: a ``UUID`` is required, so ``'system'`` (SYSTEM_TENANT_ID) cannot get in,
    and the PLATFORM sentinel is refused: the shared reference rows belong to it, ``tenant_write``
    admits the bound tenant, so an event or workflow input naming it would otherwise act on them.
    """
    if not isinstance(tenant_id, UUID):
        raise TypeError(f"tenant_id must be a UUID, got {type(tenant_id).__name__}")
    if tenant_id == PLATFORM:
        raise ValueError("the PLATFORM sentinel is not a tenant that can be bound")
    with with_guc_set(GUCSet(tenant_id=str(tenant_id))):
        yield


class ContextTenantBinder:
    """``TenantBinder`` over ``bind_tenant_scope``: the stream producer's own tenant binding."""

    def bind(self, tenant_id: UUID) -> AbstractContextManager[None]:
        """Bind ``tenant_id`` for every pool query in the block (LD-23)."""
        return bind_tenant_scope(tenant_id)


@contextmanager
def operator_target_scope(user_id: UUID, tenant_id: UUID) -> Iterator[None]:
    """Bind ``tenant_id`` for every pool query in the block, as ``user_id`` (W-8, LLD API-1).

    The one place a request body picks the RLS tenant. The caller has already asserted
    ``platform_operator``; this refuses a sentinel or the nil uuid, which are never a tenant, so a
    body cannot reach the shared reference rows (``tenant_write`` admits the bound tenant). No role
    is bound: nothing in the database reads ``app.tenant_roles``, and a later policy that did must
    not see the operator role as a role inside the tenant.
    """
    if tenant_id in RESERVED_TENANTS:
        raise ValueError(
            "a reserved tenant id cannot be bound"
        )  # the body validator answers 400 first
    token = _operator_target.set(GUCSet(user_id=str(user_id), tenant_id=str(tenant_id)))
    try:
        yield
    finally:
        _operator_target.reset(token)
