"""G4a 4b: the lock-timeout default in the pool config and the 55P03 mapping of the runners."""

from __future__ import annotations

import os
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from rag.domain.shared.errors import DomainError, ErrorCode
from rag.infrastructure.config import Settings
from rag.infrastructure.persistence import transactions as tx_mod
from rag.infrastructure.persistence.corpus import transactions as corpus_tx_mod
from rag.infrastructure.persistence.corpus.transactions import CorpusTransactionRunner
from rag.infrastructure.persistence.pools import pool_config
from rag.infrastructure.persistence.transactions import PgTransactionRunner

DSN = "postgresql://rag_app_login:pw@pgbouncer:6432/llm_corpus"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in [k for k in os.environ if k.startswith("PG") or k.endswith("DATABASE_URL")]:
        monkeypatch.delenv(key)


def test_lock_timeout_defaults_to_five_seconds_when_the_environment_does_not_say() -> None:
    assert pool_config(DSN, "corpus", Settings()).lock_timeout == timedelta(seconds=5)


def test_the_environment_wins_over_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PG_LOCK_TIMEOUT", "2s")
    assert pool_config(DSN, "corpus", Settings()).lock_timeout == timedelta(seconds=2)


def test_zero_in_the_environment_turns_the_timeout_off_and_is_not_overridden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PG_LOCK_TIMEOUT", "0s")
    assert not pool_config(DSN, "corpus", Settings()).lock_timeout  # documented: 0 means unset


def test_the_statement_timeout_stays_with_the_environment() -> None:
    assert pool_config(DSN, "corpus", Settings()).statement_timeout is None


class _LockNotAvailable(Exception):
    sqlstate = "55P03"


def _raising(monkeypatch: pytest.MonkeyPatch, exc: Exception) -> None:
    async def boom(pool: Any, fn: Any, *, read_only: bool = False) -> Any:
        raise exc

    monkeypatch.setattr(tx_mod, "run_in_tx", boom)


@pytest.mark.parametrize("read_only", [False, True])
async def test_a_lock_timeout_in_a_corpus_transaction_is_503_with_retry_after_one(
    monkeypatch: pytest.MonkeyPatch, read_only: bool
) -> None:
    _raising(monkeypatch, _LockNotAvailable())
    runner = CorpusTransactionRunner(SimpleNamespace())  # type: ignore[arg-type]
    with pytest.raises(DomainError) as e:
        await runner.run_in_tx(lambda tx: None, read_only=read_only)  # type: ignore[arg-type,return-value]
    assert e.value.code is ErrorCode.SCOPE_STORE_UNAVAILABLE
    assert e.value.retry_after_seconds == 1
    assert "busy" in (e.value.detail or "")


async def test_the_base_runner_keeps_a_lock_timeout_raw_unless_given_a_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Consumers and relays keep the raw error so the queue redelivers."""
    _raising(monkeypatch, _LockNotAvailable())
    with pytest.raises(_LockNotAvailable):
        await PgTransactionRunner(SimpleNamespace()).run_in_tx(lambda tx: None)  # type: ignore[arg-type,return-value]


async def test_a_factory_maps_the_generation_side_the_same_way(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _raising(monkeypatch, _LockNotAvailable())
    runner = PgTransactionRunner(
        SimpleNamespace(),  # type: ignore[arg-type]
        lock_busy=lambda: DomainError(ErrorCode.ARTEFACT_STORE_UNWRITABLE, "busy"),
    )
    with pytest.raises(DomainError) as e:
        await runner.run_in_tx(lambda tx: None)  # type: ignore[arg-type,return-value]
    assert e.value.code is ErrorCode.ARTEFACT_STORE_UNWRITABLE


async def test_other_errors_are_untouched(monkeypatch: pytest.MonkeyPatch) -> None:
    _raising(monkeypatch, ValueError("x"))
    with pytest.raises(ValueError):
        await CorpusTransactionRunner(SimpleNamespace()).run_in_tx(lambda tx: None)  # type: ignore[arg-type,return-value]
    assert corpus_tx_mod
