"""COL-11 / LD-41 on a real Postgres: a lost C-I1 race resolves to the existing row, never a 500."""

# ruff: noqa: F811
from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from tests.repository.test_corpus_repositories import (  # noqa: F401  (fixtures + helpers)
    REPOS,
    Recorder,
    _seed,
    app,
    dsn,
    dsn_base,
)
from tests.support_corpus import PROFILES, TENANT

from rag.application.corpus.commands import ResolveCollectionCommand
from rag.application.corpus.resolve import ResolveOrCreateCollection
from rag.domain.corpus.collection import TENANT_WIDE

pytestmark = pytest.mark.integration


class StaleOnce:
    """The first lookup misses the row a concurrent call is about to commit (the race window)."""

    def __init__(self, real: Any) -> None:
        self._real, self._missed = real, False

    async def find_by_tender(self, *a: Any, **kw: Any) -> Any:
        if not self._missed:
            self._missed = True
            return []
        return await self._real.find_by_tender(*a, **kw)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


async def test_lost_race_on_a_different_restricted_flag_returns_the_existing_row(dsn: str) -> None:
    """The tenant-wide row is `active` at creation, so rows differing only in `restricted` meet on
    `uq_coll_active`: ON CONFLICT DO NOTHING hides it and the insert raised a bare error (500)."""
    winner = await _seed(dsn, tender=TENANT_WIDE, restricted=True)
    uc = ResolveOrCreateCollection(
        app(dsn),
        replace(REPOS, collections=StaleOnce(REPOS.collections)),
        Recorder(),
        profiles=PROFILES,
    )
    result = await uc.execute(ResolveCollectionCommand(TENANT, TENANT_WIDE, False))
    assert result.placement.collection_id == winner.id and not result.created


async def test_concurrent_resolves_of_one_tender_return_one_placement(dsn: str) -> None:
    tender = uuid4()
    results = await asyncio.gather(
        *(
            ResolveOrCreateCollection(app(dsn), REPOS, Recorder(), profiles=PROFILES).execute(
                ResolveCollectionCommand(TENANT, tender)
            )
            for _ in range(8)
        )
    )
    assert len({r.placement.collection_id for r in results}) == 1
    assert sum(r.created for r in results) == 1


async def test_concurrent_tenant_wide_resolves_with_both_flags_never_error(dsn: str) -> None:
    results = await asyncio.gather(
        *(
            ResolveOrCreateCollection(app(dsn), REPOS, Recorder(), profiles=PROFILES).execute(
                ResolveCollectionCommand(TENANT, TENANT_WIDE, bool(i % 2))
            )
            for i in range(8)
        )
    )
    assert len({r.placement.collection_id for r in results}) == 1
