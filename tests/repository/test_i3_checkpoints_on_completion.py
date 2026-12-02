"""LLD §4.5.6: checkpoints are swept on section completion (the engine, as ``rag_activity``)."""

from __future__ import annotations

from uuid import UUID

import pytest
from tests.repository import seed
from tests.repository.support import Db
from tests.repository.test_engine_writes import (
    OUTLINE,
    draft,
    one,
    scoped,
    services,
    start_run,
)

from rag.engine import documents, runs, sections

pytestmark = pytest.mark.integration

COUNT = "SELECT count(*) AS n FROM graph_checkpoints WHERE section_id = $1"


async def test_completing_a_section_deletes_its_checkpoints_and_only_its_own(db: Db) -> None:
    s, _ = services(db)
    winput, _, art = await start_run(db, gated=False)
    async with scoped(s, winput) as ctx:
        await runs.begin_stage(ctx, "outline")
        saved = await sections.save_outline(ctx, OUTLINE, gated=False)
        s1, s2, _ = (UUID(i) for i in saved.section_ids)
        conn = await db.admin()
        try:
            rset = await seed.retrieval_set(conn, winput_tenant(winput), winput_tender(winput), art)
        finally:
            await conn.close()
        for sid in (s1, s2):
            await sections.begin_section(ctx, sid)
            await documents.record_checkpoint(ctx, sid, "act-1", [("draft", 800, 1)])
            await documents.record_checkpoint(ctx, sid, "act-1", [("verify", 3, 1)])
        assert (await one(db, COUNT, s1))["n"] == 2
        await sections.save_section(ctx, s1, draft(rset))
        assert (await one(db, COUNT, s1))["n"] == 0  # completed: swept
        assert (await one(db, COUNT, s2))["n"] == 2  # another section: untouched


async def test_a_section_that_does_not_complete_keeps_its_checkpoints(db: Db) -> None:
    """A failed phase leaves its rows for the age sweep (§21.2): they are the diagnostic record."""
    s, _ = services(db)
    winput, _, _ = await start_run(db, gated=False)
    async with scoped(s, winput) as ctx:
        await runs.begin_stage(ctx, "outline")
        saved = await sections.save_outline(ctx, OUTLINE, gated=False)
        s1 = UUID(saved.section_ids[0])
        await sections.begin_section(ctx, s1)
        await documents.record_checkpoint(ctx, s1, "act-1", [("draft", 800, 1)])
        assert (await one(db, COUNT, s1))["n"] == 1


def winput_tenant(winput: dict) -> UUID:  # type: ignore[type-arg]
    return UUID(winput["tenant_id"])


def winput_tender(winput: dict) -> UUID:  # type: ignore[type-arg]
    return UUID(winput["tender_id"])
