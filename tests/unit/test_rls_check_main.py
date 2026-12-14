"""rls_check: the catalog read over a fake pool, and the CLI's exit codes."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from rag.infrastructure.ops import rls_check as rls


async def test_check_database_runs_the_catalog_query_and_reports_violations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    class Tx:
        async def fetch(self, sql: str) -> list[dict[str, Any]]:
            seen.append(sql)
            return []

    async def run_in_tx(pool: Any, fn: Any, *, read_only: bool = False) -> Any:
        return await fn(Tx())

    monkeypatch.setattr(rls, "run_in_tx", run_in_tx)
    problems = await rls.check_database("llm_corpus", object())  # type: ignore[arg-type]
    assert seen and "no tables seen" in problems[0]  # an empty catalog is itself a finding


async def test_the_cli_refuses_arguments() -> None:
    assert await rls.main(["--fix"]) == 64


def _wire(
    monkeypatch: pytest.MonkeyPatch, problems: list[str], chain_ok: bool, skipped: str | None = None
) -> None:
    from rag.infrastructure.sweeps import runner

    async def open_pools(settings: Any) -> Any:
        async def close() -> None: ...

        return SimpleNamespace(corpus=1, generation=2, close=close)

    async def run_sweep(settings: Any, name: str, pools: Any) -> Any:
        assert name == "audit-chain"
        return SimpleNamespace(ok=chain_ok, skipped=skipped)

    async def run_checks(pools: Any, verify_chain: Any) -> tuple[list[str], bool]:
        return problems, await verify_chain()

    monkeypatch.setattr(runner, "open_pools", open_pools)
    monkeypatch.setattr(runner, "run_sweep", run_sweep)
    monkeypatch.setattr(rls, "run_checks", run_checks)
    monkeypatch.setattr("fastapicommon.logging.configure_logging", lambda level: None)


async def test_the_cli_exits_0_when_rls_and_the_chain_hold(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _wire(monkeypatch, [], True)
    assert await rls.main([]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "rls_violations": [],
        "audit_chain_verified": True,
    }


@pytest.mark.parametrize(
    ("problems", "chain_ok", "skipped"),
    [(["llm_corpus.t: no policy"], True, None), ([], False, None), ([], True, "not leader")],
    ids=["a violation", "a broken chain", "a skipped chain verifies nothing"],
)
async def test_the_cli_exits_2_on_a_violation_or_an_unverified_chain(
    monkeypatch: pytest.MonkeyPatch, problems: list[str], chain_ok: bool, skipped: str | None
) -> None:
    _wire(monkeypatch, problems, chain_ok, skipped)
    assert await rls.main([]) == 2
