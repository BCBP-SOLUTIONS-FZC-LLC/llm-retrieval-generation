"""G4b at the use-case level: retention history (#35), frozen/purging P-6 (#6), P-1 bound (#5)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest
from tests.support_corpus import TENANT, USER, FakeCollections, FakeScope, World, identity

from rag.application.corpus import queries
from rag.application.corpus.commands import (
    CollectionQuery,
    ListCollectionsQuery,
    ListGrantsQuery,
    PutRetentionCommand,
)
from rag.application.corpus.queries import GetCollection, ListCollections, ListGrants
from rag.application.corpus.retention import GetRetention, PutRetention
from rag.domain.corpus.errors import ListTimedOut, OptimisticLockConflict
from rag.domain.shared.enums import CollectionStatus as C
from rag.domain.shared.errors import DomainError, ErrorCode

ADMIN = identity("tenant_admin")


def _rows(w: World) -> list[tuple[Any, ...]]:
    return [
        (
            h.collection_id,
            h.changed_by,
            h.previous_retain_days,
            h.previous_legal_hold,
            h.retain_days,
            h.legal_hold,
            h.record_version,
        )
        for h in w.state.retention_history
    ]


# --- #35: one history row per change, in the policy's transaction ----------------------------


async def test_35_create_and_update_each_append_one_row_with_the_previous_values() -> None:
    w = World()
    c = w.add_collection()
    use = PutRetention(w.tx, w.repos, FakeScope(c.id))
    await use.execute(PutRetentionCommand(ADMIN, c.id, 30, False))
    assert _rows(w) == [(c.id, USER, None, None, 30, False, 1)]
    await use.execute(PutRetentionCommand(ADMIN, c.id, 60, True, record_version=1))
    assert _rows(w)[1:] == [(c.id, USER, 30, False, 60, True, 2)]
    assert len(w.state.retention_history) == 2
    assert {h.tenant_id for h in w.state.retention_history} == {TENANT}


async def test_35_a_refused_write_leaves_no_row() -> None:
    """A stale version, a missing version, a duplicate first write and a platform collection."""
    w = World()
    c = w.add_collection()
    use = PutRetention(w.tx, w.repos, FakeScope(c.id))
    await use.execute(PutRetentionCommand(ADMIN, c.id, 30, False))
    for cmd in (
        PutRetentionCommand(ADMIN, c.id, 90, True),  # exists, no version
        PutRetentionCommand(ADMIN, c.id, 90, True, record_version=7),  # stale
    ):
        with pytest.raises(OptimisticLockConflict):
            await use.execute(cmd)
    assert len(w.state.retention_history) == 1
    other = w.add_collection(tenant_id=UUID(int=5))
    with pytest.raises(DomainError):
        await PutRetention(w.tx, w.repos, FakeScope(other.id)).execute(
            PutRetentionCommand(ADMIN, other.id, 30, False)
        )
    assert len(w.state.retention_history) == 1


async def test_35_a_failure_after_the_history_write_rolls_the_row_back() -> None:
    w = World()
    c = w.add_collection()

    use = PutRetention(w.tx, w.repos, FakeScope(c.id))
    real = w.repos.retention.record_change

    async def then_fail(tx: Any, change: Any) -> None:
        await real(tx, change)
        raise RuntimeError("commit failed")

    w.repos.retention.record_change = then_fail  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        await use.execute(PutRetentionCommand(ADMIN, c.id, 30, False))
    assert w.state.retention_history == [] and w.state.retention == {}


# --- #6: P-6 on a frozen / purging collection ------------------------------------------------


@pytest.mark.parametrize(
    ("status", "code", "http"),
    [(C.FROZEN, ErrorCode.COLLECTION_FROZEN, 409), (C.PURGING, ErrorCode.COLLECTION_PURGING, 410)],
)
async def test_6_a_retention_write_on_a_frozen_or_purging_collection_is_refused(
    status: C, code: ErrorCode, http: int
) -> None:
    w = World()
    c = w.add_collection(status=status)
    use = PutRetention(w.tx, w.repos, FakeScope(c.id))
    for cmd in (
        PutRetentionCommand(ADMIN, c.id, 30, False),
        PutRetentionCommand(ADMIN, c.id, 30, False, record_version=1),
    ):
        with pytest.raises(DomainError) as e:
            await use.execute(cmd)
        assert e.value.code is code
    assert w.state.retention == {} and w.state.retention_history == []


@pytest.mark.parametrize("status", [C.ACTIVE, C.PROVISIONING, C.MIGRATION_FAILED])
async def test_6_other_statuses_still_write(status: C) -> None:
    w = World()
    c = w.add_collection(status=status)
    res = await PutRetention(w.tx, w.repos, FakeScope(c.id)).execute(
        PutRetentionCommand(ADMIN, c.id, 30, False)
    )
    assert res.created


@pytest.mark.parametrize("status", [C.FROZEN, C.PURGING])
async def test_6_reads_are_unchanged_on_a_frozen_or_purging_collection(status: C) -> None:
    w = World()
    c = w.add_collection(status=status)
    scope = FakeScope(c.id)
    me = identity("tenant_admin")
    assert await ListCollections(w.tx, w.repos, scope).execute(ListCollectionsQuery(me, 10, 0))
    assert (await GetCollection(w.tx, w.repos, scope).execute(CollectionQuery(me, c.id))).id == c.id
    await ListGrants(w.tx, w.repos, scope, bound_seconds=60).execute(
        ListGrantsQuery(me, c.id, 10, 0)
    )
    # the policy read (C-I5, which GET retention maps to) answers 404 only because none exists
    with pytest.raises(DomainError) as e:
        await GetRetention(w.tx, w.repos).execute(c.id)
    assert "no retention policy" in e.value.detail


# --- #5: the P-1 list read is bounded ---------------------------------------------------------


class _Hangs(FakeCollections):
    async def list_by_ids(self, *a: Any, **k: Any) -> Any:
        await asyncio.sleep(3600)


async def test_5_a_list_read_that_never_returns_is_a_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(queries, "LIST_TIMEOUT_SECONDS", 0.05)
    w = World()
    c = w.add_collection()
    repos = replace(w.repos, collections=_Hangs())
    with pytest.raises(ListTimedOut):
        await ListCollections(w.tx, repos, FakeScope(c.id)).execute(
            ListCollectionsQuery(ADMIN, 10, 0)
        )


def test_5_the_default_bound_is_three_seconds() -> None:
    assert queries.LIST_TIMEOUT_SECONDS == 3
