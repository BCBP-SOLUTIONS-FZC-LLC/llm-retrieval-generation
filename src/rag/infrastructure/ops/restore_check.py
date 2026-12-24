"""The post-restore consistency job (LLD 18.9): run before ``DR_MODE`` is cleared. Read-only.

Asserts that (1) every collection's ``active_index_generation`` resolves to live Qdrant points
(``QdrantScopedReader.count_generation``) and (3) every ``content_ref`` resolves in S3
(``S3ArtefactContentStore.exists``) and (2) every collection's ``purge_epoch`` is at or ahead of the
highest epoch a ``retrieval_set_purges`` marker recorded for it (migration 0010). It reports and
does not repair. A marker with no epoch (written before 0010) cannot be compared: it is counted in
``legacy_markers`` and listed in ``unchecked``. A check that is not built or not wired is listed in
``unchecked`` too, and anything in ``unchecked`` makes the run exit 2, so ``DR_MODE`` is never
cleared on a partial answer.

Usage: ``python -m rag.infrastructure.ops.restore_check`` (needs the sweep DSNs, as the sweeps do).
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol
from uuid import UUID

from pgcommon import Pool, run_in_tx

MARKER_SQL = (
    "SELECT collection_id, max(purge_epoch) AS epoch, count(*) AS n, "
    "count(*) FILTER (WHERE purge_epoch IS NULL) AS no_epoch "
    "FROM retrieval_set_purges WHERE tenant_id = $1 GROUP BY collection_id"
)
UNCHECKED: tuple[str, ...] = ()  # every check of LLD 18.9 is built; kept so a future gap blocks


@dataclass(frozen=True)
class CollectionRow:
    """What the Qdrant check needs of one ``collections`` row."""

    tenant_id: UUID
    id: UUID
    physical_collection: str
    shard_key: str
    active_index_generation: int
    purge_epoch: int = 0


class Source(Protocol):
    """The Postgres side, read under each tenant's own scope (RLS)."""

    async def tenants(self) -> list[UUID]:
        """Tenants with any collection or artefact."""

    async def collections(self, tenant_id: UUID) -> list[CollectionRow]:
        """The tenant's collections."""

    async def content_refs(self, tenant_id: UUID) -> list[str]:
        """Every ``content_ref`` of the tenant's section versions."""

    async def marker_epochs(self, tenant_id: UUID) -> tuple[dict[UUID, int], int]:
        """Highest marker epoch per collection, and the count of markers with none (pre-0010)."""


class PointProbe(Protocol):
    """Live Qdrant points of a collection's active index generation."""

    async def live_points(self, collection: CollectionRow) -> int:
        """Count of current points; raise when Qdrant cannot answer."""


class ObjectProbe(Protocol):
    """Whether an S3 object exists."""

    async def exists(self, tenant_id: UUID, content_ref: str) -> bool:
        """True when the object resolves; raise when S3 cannot answer."""


@dataclass
class Report:
    """Findings (a check that failed) and what was counted. Ids and keys only, never content."""

    collections_checked: int = 0
    content_refs_checked: int = 0
    purge_epochs_checked: int = 0
    legacy_markers: int = 0
    findings: list[str] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=lambda: list(UNCHECKED))

    @property
    def ok(self) -> bool:
        """Nothing failed and nothing was left unchecked."""
        return not self.findings and not self.unchecked


async def run_checks(source: Source, points: PointProbe, objects: ObjectProbe) -> Report:
    """Run checks 1, 2 and 3 over every tenant; a probe that raises is a finding, not a pass."""
    report = Report()
    tenants = await source.tenants()
    if not tenants:
        report.unchecked.append("tenants: none found, so no check ran")
    for tenant in tenants:
        rows = await source.collections(tenant)
        epochs = {c.id: c.purge_epoch for c in rows}
        marked, legacy = await source.marker_epochs(tenant)
        report.legacy_markers += legacy
        for cid, marker_epoch in marked.items():
            report.purge_epochs_checked += 1
            have = epochs.get(cid)
            if have is None:
                report.findings.append(
                    f"purge_epoch: a purge marker names collection {cid} (tenant {tenant}), "
                    "which the corpus database does not have"
                )
            elif have < marker_epoch:
                report.findings.append(
                    f"purge_epoch: collection {cid} (tenant {tenant}) is at {have}, behind a "
                    f"purge marker at {marker_epoch}: the corpus database was restored to an "
                    "earlier point than the generation database"
                )
        for c in rows:
            report.collections_checked += 1
            try:
                n = await points.live_points(c)
            except Exception as exc:  # noqa: BLE001 - cannot answer is not "fine"
                report.findings.append(
                    f"qdrant: collection {c.id} (tenant {tenant}) generation "
                    f"{c.active_index_generation}: cannot be read ({type(exc).__name__})"
                )
                continue
            if n <= 0:
                report.findings.append(
                    f"qdrant: collection {c.id} (tenant {tenant}) generation "
                    f"{c.active_index_generation} has no live points"
                )
        for ref in await source.content_refs(tenant):
            report.content_refs_checked += 1
            try:
                found = await objects.exists(tenant, ref)
            except Exception as exc:  # noqa: BLE001
                report.findings.append(f"s3: {ref}: cannot be read ({type(exc).__name__})")
                continue
            if not found:
                report.findings.append(f"s3: {ref}: missing (tenant {tenant})")
    if report.legacy_markers:
        report.unchecked.append(
            f"purge_epoch: {report.legacy_markers} purge markers have no epoch (written before "
            "migration 0010) and cannot be compared"
        )
    return report


class PgSource:
    """``Source`` over the app pools (RLS: one tenant's rows per read) and the enumeration pools."""

    def __init__(
        self, corpus: Pool, generation: Pool, corpus_enum: Pool, generation_enum: Pool
    ) -> None:
        self._c, self._g, self._ce, self._ge = corpus, generation, corpus_enum, generation_enum

    async def tenants(self) -> list[UUID]:
        """Tenants named by a collection or an artefact (the sweeper role sees those ids only)."""

        async def ids(sql: str, pool: Pool) -> set[UUID]:
            async def read(tx: Any) -> set[UUID]:
                return {r["tenant_id"] for r in await tx.fetch(sql)}

            return await run_in_tx(pool, read, read_only=True)

        both = await ids("SELECT DISTINCT tenant_id FROM collections", self._ce)
        both |= await ids("SELECT DISTINCT tenant_id FROM artefacts", self._ge)
        return sorted(both)

    async def collections(self, tenant_id: UUID) -> list[CollectionRow]:
        """The tenant's collections, read under its own scope."""
        from rag.infrastructure.persistence.pools import bind_tenant_scope

        async def read(tx: Any) -> list[CollectionRow]:
            rows = await tx.fetch(
                "SELECT id, tenant_id, physical_collection, shard_key, active_index_generation, "
                "purge_epoch FROM collections WHERE tenant_id = $1 ORDER BY id",
                tenant_id,
            )
            return [CollectionRow(**dict(r)) for r in rows]

        with bind_tenant_scope(tenant_id):
            return await run_in_tx(self._c, read, read_only=True)

    async def content_refs(self, tenant_id: UUID) -> list[str]:
        """The tenant's section-version ``content_ref`` values, under its own scope."""
        from rag.infrastructure.persistence.pools import bind_tenant_scope

        async def read(tx: Any) -> list[str]:
            rows = await tx.fetch(
                "SELECT content_ref FROM artefact_section_versions WHERE tenant_id = $1", tenant_id
            )
            return [r["content_ref"] for r in rows]

        with bind_tenant_scope(tenant_id):
            return await run_in_tx(self._g, read, read_only=True)

    async def marker_epochs(self, tenant_id: UUID) -> tuple[dict[UUID, int], int]:
        """The tenant's purge markers, read under its own scope (RLS)."""
        from rag.infrastructure.persistence.pools import bind_tenant_scope

        async def read(tx: Any) -> tuple[dict[UUID, int], int]:
            rows = await tx.fetch(MARKER_SQL, tenant_id)
            legacy = sum(r["n"] if r["collection_id"] is None else r["no_epoch"] for r in rows)
            return {
                r["collection_id"]: int(r["epoch"])
                for r in rows
                if r["collection_id"] is not None and r["epoch"] is not None
            }, int(legacy)

        with bind_tenant_scope(tenant_id):
            return await run_in_tx(self._g, read, read_only=True)


class QdrantPointProbe:
    """``PointProbe`` over ``QdrantScopedReader.count_generation`` (corpusscope: DEP-1)."""

    def __init__(self, reader: Any) -> None:
        self._reader = reader

    async def live_points(self, collection: CollectionRow) -> int:
        """Exact count of the collection's current points at its active index generation."""
        return int(
            await self._reader.count_generation(
                collection.physical_collection,
                collection.shard_key,
                collection.tenant_id,
                collection.id,
                collection.active_index_generation,
            )
        )


class UnwiredPointProbe:
    """Kept for a run with no Qdrant URL: raising makes every collection a finding (exit 2)."""

    async def live_points(self, collection: CollectionRow) -> int:
        """Always raises."""
        raise NotImplementedError("no Qdrant reader is wired")


async def main(argv: list[str]) -> int:
    """CLI: exit 0 when every check passed, 2 when one failed or was not run, 64 on usage."""
    if argv:
        print("usage: python -m rag.infrastructure.ops.restore_check")
        return 64
    from fastapicommon.logging import configure_logging

    from rag.infrastructure.config import Settings
    from rag.infrastructure.storage.artefact_content_store import S3ArtefactContentStore
    from rag.infrastructure.sweeps.runner import open_pools

    configure_logging("INFO")
    settings = Settings()
    pools = await open_pools(settings)
    from rag.corpusscope.qdrant import QdrantScopedReader

    reader = (
        QdrantScopedReader.connect(settings.qdrant_url, settings.qdrant_api_key or None)
        if settings.qdrant_url
        else None
    )
    try:
        store = S3ArtefactContentStore(
            settings.s3_bucket,
            region=settings.s3_region,
            endpoint_url=settings.s3_endpoint_url,
            kms_key_id=settings.s3_kms_key_id,
        )
        report = await run_checks(
            PgSource(pools.corpus, pools.generation, pools.corpus_enum, pools.generation_enum),
            QdrantPointProbe(reader) if reader else UnwiredPointProbe(),
            store,  # S3ArtefactContentStore.exists is the ObjectProbe (head_object)
        )
    finally:
        await pools.close()
    print(json.dumps({**asdict(report), "ok": report.ok}, indent=2, default=str))
    return 0 if report.ok else 2


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
