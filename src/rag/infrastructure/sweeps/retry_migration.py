"""Operator CLI: ``python -m rag.infrastructure.sweeps retry-migration`` (see ``USAGE``).

Moves a ``migration_failed`` promotion target back to ``provisioning`` under a fresh
``migration_id`` (``RetryMigration``). It is a CLI and never a route: an operator route needs a
gateway route and API-14. It does not call Ingestion: telling Ingestion to start a new copy is the
C-I7 call that is not built (OQ-41), so until it exists the operator informs Ingestion by hand.

Exit code: 0 done, 1 refused or not found, 64 usage. Logs ids and the ticket only (OBS-2).
"""

from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from fastapicommon.logging import get_logger

from rag.application.corpus.commands import RetryMigrationCommand
from rag.application.corpus.dtos import RetryMigrationDto
from rag.application.corpus.generations import RetryMigration
from rag.application.corpus.ports import CorpusRepositories
from rag.domain.corpus.errors import CollectionNotFound, MigrationMismatch
from rag.infrastructure.events.publisher import OutboxEventPublisher
from rag.infrastructure.persistence.corpus.repositories import (
    PgCollectionRepository,
    PgGrantRepository,
    PgIndexGenerationRepository,
    PgRetentionRepository,
    PgTenantLifecycleRepository,
    PgTenantStateWatermarkRepository,
    PgTenderDepartmentsRepository,
)
from rag.infrastructure.persistence.pools import bind_tenant_scope
from rag.infrastructure.persistence.transactions import PgTransactionRunner
from rag.infrastructure.sweeps.directory import PgTenantDirectory

log = get_logger(__name__)

USAGE = (
    "usage: python -m rag.infrastructure.sweeps retry-migration "
    "--collection-id <uuid> --ticket <ref>"
)


class _Retry(Protocol):
    async def execute(self, cmd: RetryMigrationCommand) -> RetryMigrationDto: ...


class _Tenants(Protocol):
    async def tenants_with_failed_promotions(self) -> list[UUID]: ...


def parse_args(argv: list[str]) -> tuple[UUID, str] | None:
    """``(collection_id, ticket)`` for exactly ``--collection-id <uuid> --ticket <text>``."""
    if len(argv) != 4:
        return None
    given = dict(zip(argv[0::2], argv[1::2], strict=True))
    if set(given) != {"--collection-id", "--ticket"} or not given["--ticket"].strip():
        return None
    try:
        return UUID(given["--collection-id"]), given["--ticket"].strip()
    except ValueError:
        return None


async def run_retry(use: _Retry, tenants: _Tenants, collection_id: UUID, ticket: str) -> int:
    """Find the tenant that owns the target (RLS shows it to one), retry it, report the exit code.

    The enumeration role reads only tenant ids; every candidate tenant is then tried under its own
    scope, and only the owner's RLS lets the row be seen.
    """
    for tenant_id in await tenants.tenants_with_failed_promotions():
        try:
            with bind_tenant_scope(tenant_id):
                out = await use.execute(RetryMigrationCommand(tenant_id, collection_id))
        except CollectionNotFound:
            continue
        except MigrationMismatch as exc:
            log.warning(
                "operator_retry_migration_refused",
                ticket=ticket,
                collection_id=str(collection_id),
                tenant_id=str(tenant_id),
                reason=exc.detail,
            )
            return 1
        log.info(
            "operator_retry_migration",
            ticket=ticket,
            collection_id=str(collection_id),
            tenant_id=str(tenant_id),
            migration_id=str(out.migration_id),
        )
        return 0
    log.warning(
        "operator_retry_migration_refused",
        ticket=ticket,
        collection_id=str(collection_id),
        reason="no migration_failed promotion target with this id",
    )
    return 1


async def retry_migration_cli(argv: list[str], settings: Any) -> int:
    """Wire the pools and run ``run_retry``."""
    from rag.infrastructure.sweeps.runner import open_pools

    parsed = parse_args(argv)
    if parsed is None:
        print(USAGE)
        return 64
    pools = await open_pools(settings)
    try:
        repos = CorpusRepositories(
            collections=PgCollectionRepository(),
            generations=PgIndexGenerationRepository(),
            grants=PgGrantRepository(),
            retention=PgRetentionRepository(),
            lifecycle=PgTenantLifecycleRepository(),
            tender_departments=PgTenderDepartmentsRepository(),
            state_watermarks=PgTenantStateWatermarkRepository(),
        )
        use = RetryMigration(PgTransactionRunner(pools.corpus), repos, OutboxEventPublisher())
        directory = PgTenantDirectory(pools.corpus_enum, pools.generation_enum)
        return await run_retry(use, directory, *parsed)
    finally:
        await pools.close()
