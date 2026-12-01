"""``python -m rag.infrastructure.sweeps retry-migration``: arguments, tenant lookup, exit codes."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from tests.support_logs import RecordingLog

from rag.application.corpus.commands import RetryMigrationCommand
from rag.application.corpus.dtos import RetryMigrationDto
from rag.domain.corpus.errors import CollectionNotFound, MigrationMismatch
from rag.infrastructure.sweeps import retry_migration as rm

T1, T2 = uuid4(), uuid4()


class _Use:
    """Owns the collection in tenant ``owner``; RLS makes every other tenant see nothing."""

    def __init__(self, owner: UUID, refuse: bool = False) -> None:
        self.owner, self.refuse = owner, refuse
        self.seen: list[UUID] = []

    async def execute(self, cmd: RetryMigrationCommand) -> RetryMigrationDto:
        self.seen.append(cmd.tenant_id)
        if cmd.tenant_id != self.owner:
            raise CollectionNotFound("x")
        if self.refuse:
            raise MigrationMismatch("Only a migration_failed promotion target can be retried.")
        return RetryMigrationDto(cmd.collection_id, "provisioning", uuid4(), 3)


class _Dir:
    async def tenants_with_failed_promotions(self) -> list[UUID]:
        return [T1, T2]


@pytest.fixture
def rec(monkeypatch: pytest.MonkeyPatch) -> RecordingLog:
    r = RecordingLog()
    monkeypatch.setattr(rm, "log", r)
    return r


async def test_the_owning_tenant_is_found_and_the_retry_is_logged_with_ids_and_ticket(
    rec: RecordingLog,
) -> None:
    cid = uuid4()
    use = _Use(T2)
    assert await rm.run_retry(use, _Dir(), cid, "TICKET-9") == 0  # type: ignore[arg-type]
    assert use.seen == [T1, T2]
    [(_, event, fields)] = [r for r in rec.records if r[1] == "operator_retry_migration"]
    assert fields["ticket"] == "TICKET-9" and fields["collection_id"] == str(cid)
    assert fields["tenant_id"] == str(T2) and "migration_id" in fields


async def test_a_refusal_exits_one_and_says_why(rec: RecordingLog) -> None:
    assert await rm.run_retry(_Use(T1, refuse=True), _Dir(), uuid4(), "T-1") == 1  # type: ignore[arg-type]
    assert any(r[1] == "operator_retry_migration_refused" for r in rec.records)


async def test_an_id_no_tenant_can_see_exits_one(rec: RecordingLog) -> None:
    assert await rm.run_retry(_Use(uuid4()), _Dir(), uuid4(), "T-1") == 1  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--collection-id", str(uuid4())],
        ["--ticket", "T-1"],
        ["--collection-id", "not-a-uuid", "--ticket", "T-1"],
        ["--collection-id", str(uuid4()), "--ticket", "  "],
        ["--collection-id", str(uuid4()), "--ticket", "T-1", "--extra", "x"],
    ],
)
def test_usage_errors_are_64(argv: list[str]) -> None:
    assert rm.parse_args(argv) is None


def test_good_arguments_parse() -> None:
    cid = uuid4()
    assert rm.parse_args(["--collection-id", str(cid), "--ticket", "T-1"]) == (cid, "T-1")


async def test_main_dispatches_and_returns_64_on_bad_usage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from rag.infrastructure.sweeps.__main__ import main

    assert await main(["retry-migration"]) == 64
    assert "usage" in capsys.readouterr().out
