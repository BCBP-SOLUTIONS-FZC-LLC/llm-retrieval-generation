"""Repository reads of rows that are not there, and the section lookup that finds a version."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import asyncpg
import pytest
from tests.repository.support import Db, as_tenant
from tests.repository.test_generation_repositories import TENDER_1, A, seeded

from rag.infrastructure.persistence.generation.ops import PgSweepRepository
from rag.infrastructure.persistence.generation.regeneration import (
    PgFactRepository,
    PgRegenerationRepository,
)

pytestmark = pytest.mark.integration


async def test_reads_of_absent_rows_are_none_or_empty(db: Db) -> None:
    regen, facts, sweeps = PgRegenerationRepository(), PgFactRepository(), PgSweepRepository()

    async def work(c: asyncpg.Connection) -> None:
        assert await regen.get_section(c, uuid4(), "intro") is None
        assert await regen.lock_section(c, uuid4()) is None
        assert await regen.get_version(c, uuid4()) is None
        assert await facts.get_conflict(c, uuid4()) is None
        assert await facts.find_resolved(c, uuid4(), "deadline", "2026-12-31") is None
        assert await sweeps.referenced_content_refs(c, []) == set()
        assert await sweeps.referenced_content_refs(c, [uuid4()]) == set()
        assert await sweeps.has_section_versions(c) is False
        assert await sweeps.has_artefacts(c) is False
        assert await sweeps.waiting_async_run(c, uuid4()) is None
        assert await sweeps.delete_orphan_retrieval_sets(c, datetime.now(UTC), 10) == 0

    with as_tenant(A):
        await db.app_tx.run_in_tx(work)


async def test_a_seeded_tenant_has_artefacts_and_section_versions_and_a_current_section(
    db: Db,
) -> None:
    g = await seeded(db, A, TENDER_1)
    regen, sweeps = PgRegenerationRepository(), PgSweepRepository()

    async def work(c: asyncpg.Connection) -> None:
        assert await sweeps.has_artefacts(c) is True
        assert await sweeps.has_section_versions(c) is True
        refs = await sweeps.referenced_content_refs(c, [g.section])
        assert len(refs) == 1
        found = await regen.get_section(c, g.artefact, str(g.section))
        assert found is not None
        section, version = found
        assert section.id == g.section
        assert version is not None and version.id == g.section_version
        assert (await regen.lock_section(c, g.section)) is not None
        assert isinstance(g.version, UUID) and await regen.get_version(c, g.version) is not None

    with as_tenant(A):
        await db.app_tx.run_in_tx(work)
