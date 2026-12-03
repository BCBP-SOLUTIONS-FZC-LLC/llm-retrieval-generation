"""#35 on a real Postgres 19: ``retention_policy_history``, append-only, isolated, rag_app only.

Written as a hostile reader would: a second tenant, a rag_app that tries UPDATE and DELETE, a
rag_activity that tries INSERT and SELECT, a rolled-back P-6 write, and the trigger reached by a
role that has the privilege (the owner) so it is shown to hold on its own.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from tests.repository.test_corpus_repositories import (
    OTHER,
    REPOS,
    ActivityTx,
    AppTx,
    _seed,
    app,
)
from tests.repository.test_corpus_repositories import dsn as dsn  # noqa: F401  (the fixture)
from tests.repository.test_corpus_repositories import dsn_base as dsn_base  # noqa: F401
from tests.support_corpus import TENANT, USER, FakeScope, identity

from rag.application.corpus.commands import PutRetentionCommand
from rag.application.corpus.retention import PutRetention
from rag.domain.corpus.errors import OptimisticLockConflict
from rag.domain.corpus.retention import RetentionChange

pytestmark = pytest.mark.integration

COLS = (
    "collection_id, tenant_id, changed_by, previous_retain_days, previous_legal_hold, "
    "retain_days, legal_hold, record_version"
)
ADMIN = identity("tenant_admin")


async def _history(dsn: str, tenant: UUID | None = TENANT) -> list[tuple[Any, ...]]:
    async def read(tx: Any) -> list[tuple[Any, ...]]:
        rows = await tx.fetch(
            f"SELECT {COLS} FROM retention_policy_history ORDER BY record_version"
        )
        return [tuple(r) for r in rows]

    return await app(dsn, tenant).run_in_tx(read)


async def _admin(dsn: str, sql: str, *a: Any) -> Any:
    c = await asyncpg.connect(dsn)
    try:
        return await c.fetchval(sql, *a)
    finally:
        await c.close()


async def _put(dsn: str, cid: UUID, days: int, hold: bool, version: int | None = None) -> None:
    await PutRetention(app(dsn), REPOS, FakeScope(cid)).execute(
        PutRetentionCommand(ADMIN, cid, days, hold, version)
    )


# --- one row per change, previous values, same transaction -----------------------------------


async def test_one_row_per_change_with_the_previous_values(dsn: str) -> None:
    c = await _seed(dsn)
    await _put(dsn, c.id, 30, False)
    await _put(dsn, c.id, 60, True, 1)
    assert await _history(dsn) == [
        (c.id, TENANT, USER, None, None, 30, False, 1),
        (c.id, TENANT, USER, 30, False, 60, True, 2),
    ]
    assert await _admin(dsn, "SELECT count(*) FROM retention_policy_history WHERE id IS NULL") == 0


async def test_a_refused_write_writes_no_row(dsn: str) -> None:
    c = await _seed(dsn)
    await _put(dsn, c.id, 30, False)
    for version in (None, 9):  # a policy exists without a version; a stale version
        with pytest.raises(OptimisticLockConflict):
            await _put(dsn, c.id, 90, True, version)
    assert len(await _history(dsn)) == 1


class _FailsAfterWork(AppTx):
    """Runs the work in the transaction, then raises: the commit never happens."""

    async def run_in_tx[T](
        self, fn: Callable[[Any], Awaitable[T]], *, read_only: bool = False
    ) -> T:
        async def work(tx: Any) -> T:
            await fn(tx)
            raise RuntimeError("the commit did not happen")

        return await super().run_in_tx(work)


async def test_a_rolled_back_write_leaves_neither_the_policy_nor_a_history_row(dsn: str) -> None:
    c = await _seed(dsn)
    with pytest.raises(RuntimeError):
        await PutRetention(_FailsAfterWork(dsn, TENANT), REPOS, FakeScope(c.id)).execute(
            PutRetentionCommand(ADMIN, c.id, 30, False)
        )
    assert await _history(dsn) == []
    assert await _admin(dsn, "SELECT count(*) FROM retention_policies") == 0


# --- append-only ------------------------------------------------------------------------------


async def test_rag_app_cannot_update_or_delete_a_history_row(dsn: str) -> None:
    c = await _seed(dsn)
    await _put(dsn, c.id, 30, False)
    for sql in (
        "UPDATE retention_policy_history SET retain_days = 1",
        "UPDATE retention_policy_history SET legal_hold = true, tenant_id = tenant_id",
        "DELETE FROM retention_policy_history",
        "TRUNCATE retention_policy_history",
    ):

        async def attempt(tx: Any, sql: str = sql) -> None:
            await tx.execute(sql)

        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await app(dsn).run_in_tx(attempt)
    assert len(await _history(dsn)) == 1


async def test_the_trigger_refuses_update_and_delete_even_for_a_role_that_has_the_privilege(
    dsn: str,
) -> None:
    """The owner (here the superuser) holds UPDATE and DELETE, so only the trigger can stop it."""
    c = await _seed(dsn)
    await _put(dsn, c.id, 30, False)
    for sql in (
        "UPDATE retention_policy_history SET retain_days = 1",
        "DELETE FROM retention_policy_history",
    ):
        conn = await asyncpg.connect(dsn)
        try:
            with pytest.raises(asyncpg.CheckViolationError, match="append-only"):
                await conn.execute(sql)
        finally:
            await conn.close()
    assert len(await _history(dsn)) == 1


async def test_grants_are_select_and_insert_to_rag_app_and_nothing_else(dsn: str) -> None:
    c = await asyncpg.connect(dsn)
    try:

        async def has(role: str, priv: str) -> bool:
            return bool(
                await c.fetchval(
                    "SELECT has_table_privilege($1, 'retention_policy_history', $2)", role, priv
                )
            )

        assert [p for p in ("SELECT", "INSERT") if await has("rag_app", p)] == ["SELECT", "INSERT"]
        for priv in ("UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
            assert not await has("rag_app", priv), priv
        for role in ("rag_activity", "public"):
            for priv in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                assert not await has(role, priv), (role, priv)
        assert not await c.fetchval(
            "SELECT count(*) FROM pg_roles WHERE rolname = 'rag_sweeper' AND "
            "has_table_privilege('rag_sweeper', 'retention_policy_history', 'SELECT')"
        )
        flags = await c.fetchrow(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
            "WHERE relname = 'retention_policy_history'"
        )
        assert tuple(flags) == (True, True)
    finally:
        await c.close()


async def test_rag_activity_can_neither_insert_nor_read(dsn: str) -> None:
    c = await _seed(dsn)
    change = RetentionChange(c.id, TENANT, USER, 30, False, 1)

    async def insert(tx: Any) -> None:
        await REPOS.retention.record_change(tx, change)

    async def read(tx: Any) -> None:
        await tx.fetch("SELECT * FROM retention_policy_history")

    for fn in (insert, read):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await ActivityTx(dsn, TENANT).run_in_tx(fn)


# --- tenant isolation -------------------------------------------------------------------------


async def test_tenant_b_cannot_see_tenant_a_rows(dsn: str) -> None:
    c = await _seed(dsn)
    await _put(dsn, c.id, 30, False)
    assert len(await _history(dsn, TENANT)) == 1
    assert await _history(dsn, OTHER) == []
    assert await _history(dsn, None) == []  # no tenant bound: nothing, not everything


async def test_tenant_b_cannot_write_a_row_for_tenant_a_or_with_no_tenant(dsn: str) -> None:
    c = await _seed(dsn)
    forged = RetentionChange(c.id, TENANT, uuid4(), 1, True, 1)

    async def insert(tx: Any) -> None:
        await REPOS.retention.record_change(tx, forged)

    for tenant in (OTHER, None):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):  # WITH CHECK
            await app(dsn, tenant).run_in_tx(insert)
    assert await _history(dsn) == []


async def test_tenant_a_cannot_write_a_row_labelled_as_tenant_b(dsn: str) -> None:
    c = await _seed(dsn)
    forged = RetentionChange(c.id, OTHER, uuid4(), 1, True, 1)

    async def insert(tx: Any) -> None:
        await REPOS.retention.record_change(tx, forged)

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await app(dsn, TENANT).run_in_tx(insert)
    assert await _history(dsn, OTHER) == []


async def test_a_history_row_outlives_its_policy_row_being_deleted_with_the_collection(
    dsn: str,
) -> None:
    """No foreign key: the tenant purge's DELETE of collections must not be blocked by history."""
    c = await _seed(dsn)
    await _put(dsn, c.id, 30, False)
    n = await _admin(
        dsn,
        "SELECT count(*) FROM pg_constraint WHERE conrelid = 'retention_policy_history'::regclass "
        "AND contype = 'f'",
    )
    assert n == 0
