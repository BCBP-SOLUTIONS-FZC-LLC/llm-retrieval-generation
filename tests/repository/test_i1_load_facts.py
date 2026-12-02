"""``load_facts`` (workers ask 3, LLD WP-16, §9) against real Postgres as ``rag_activity``."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from tests.repository.support import Db, as_tenant
from tests.repository.test_engine_writes import OUTLINE, scoped, services, start_run

from rag.engine import documents, runs, sections
from rag.engine.context import run_scope
from rag.engine.errors import RunGone, RunTerminal

pytestmark = pytest.mark.integration


async def _first_section(ctx) -> UUID:  # type: ignore[no-untyped-def]
    await runs.begin_stage(ctx, "outline")
    saved = await sections.save_outline(ctx, OUTLINE, gated=True)
    return UUID(saved.section_ids[0])


async def test_load_facts_returns_current_facts_and_drops_superseded_ones(db: Db) -> None:
    from rag.engine import load_facts  # the export under test

    s, _ = services(db)
    winput, _, _ = await start_run(db, gated=True)
    async with scoped(s, winput) as ctx:
        s1 = await _first_section(ctx)
        assert await load_facts(ctx) == ()
        await documents.record_facts(
            ctx,
            [documents.FactDraft("client", "Acme", s1), documents.FactDraft("year", "2027", s1)],
        )
        got = await load_facts(ctx)
        assert [(f.fact_key, f.value) for f in got] == [("client", "Acme"), ("year", "2027")]
        assert all(f.established_by_section_id == s1 and f.superseded_at is None for f in got)
        # a regeneration: record_facts supersedes the old value of the key
        await documents.record_facts(ctx, [documents.FactDraft("client", "Acme Ltd", s1)])
        got = await load_facts(ctx)
        assert [(f.fact_key, f.value) for f in got] == [("client", "Acme Ltd"), ("year", "2027")]


async def test_load_facts_of_another_tenants_run_is_run_gone(db: Db) -> None:
    from rag.engine import load_facts

    s, _ = services(db)
    winput, _, _ = await start_run(db, gated=True)
    other = uuid4()
    with as_tenant(other):
        async with run_scope(s, {**winput, "tenant_id": str(other)}) as ctx:
            with pytest.raises(RunGone):
                await load_facts(ctx)


async def test_load_facts_of_a_terminal_run_is_run_terminal_like_record_facts(db: Db) -> None:
    from rag.engine import load_facts

    s, _ = services(db)
    winput, _, _ = await start_run(db, gated=True, status="cancelled")
    async with scoped(s, winput) as ctx:
        with pytest.raises(RunTerminal):
            await load_facts(ctx)
