"""restore_check: the Postgres source over fake pools, the unwired probe, the CLI exit codes."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from rag.infrastructure.ops import restore_check as rc


class _Tx:
    def __init__(self, pool: str) -> None:
        self.pool = pool

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        if "FROM collections" in sql and "DISTINCT" in sql:
            return [{"tenant_id": T2}, {"tenant_id": T1}]
        if "FROM artefacts" in sql:
            return [{"tenant_id": T1}]
        if "FROM retrieval_set_purges" in sql:
            return [
                {"collection_id": COLLECTION, "epoch": 3, "n": 3, "no_epoch": 1},
                {"collection_id": None, "epoch": None, "n": 3, "no_epoch": 3},
            ]
        if "FROM collections" in sql:
            return [
                {
                    "id": COLLECTION,
                    "tenant_id": args[0],
                    "physical_collection": "phys",
                    "shard_key": "shard",
                    "active_index_generation": 4,
                    "purge_epoch": 5,
                }
            ]
        return [{"content_ref": "tenants/t/a/s/1"}]


T1, T2, COLLECTION = sorted([uuid4(), uuid4()])[0], sorted([uuid4(), uuid4()])[1], uuid4()


async def _run_in_tx(pool: str, fn: Any, *, read_only: bool = False) -> Any:
    return await fn(_Tx(pool))


async def test_the_postgres_source_lists_tenants_collections_and_content_refs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rc, "run_in_tx", _run_in_tx)
    source = rc.PgSource("c", "g", "ce", "ge")  # type: ignore[arg-type]
    assert await source.tenants() == sorted({T1, T2})
    (row,) = await source.collections(T1)
    assert (row.id, row.tenant_id, row.active_index_generation) == (COLLECTION, T1, 4)
    assert await source.content_refs(T1) == ["tenants/t/a/s/1"]
    assert row.purge_epoch == 5
    assert await source.marker_epochs(T1) == (
        {COLLECTION: 3},
        4,
    )  # 1 old row in a mixed group + 3 with no collection


async def test_an_unwired_probe_always_raises() -> None:
    row = rc.CollectionRow(uuid4(), uuid4(), "phys", "shard", 1)
    with pytest.raises(NotImplementedError):
        await rc.UnwiredPointProbe().live_points(row)


async def test_the_cli_refuses_arguments() -> None:
    assert await rc.main(["--now"]) == 64


def _wire(monkeypatch: pytest.MonkeyPatch, report: rc.Report, qdrant_url: str) -> None:
    from rag.corpusscope import qdrant
    from rag.infrastructure.config import Settings
    from rag.infrastructure.storage import artefact_content_store
    from rag.infrastructure.sweeps import runner

    closed: list[bool] = []

    async def open_pools(settings: Any) -> Any:
        return SimpleNamespace(
            corpus=1,
            generation=2,
            corpus_enum=3,
            generation_enum=4,
            close=lambda: _closed(closed),
        )

    async def _closed(flag: list[bool]) -> None:
        flag.append(True)

    async def run_checks(source: Any, points: Any, objects: Any) -> rc.Report:
        return report

    monkeypatch.setattr(runner, "open_pools", open_pools)
    monkeypatch.setattr(rc, "run_checks", run_checks)
    monkeypatch.setattr(artefact_content_store, "S3ArtefactContentStore", lambda *a, **k: object())
    monkeypatch.setattr(qdrant.QdrantScopedReader, "connect", classmethod(lambda c, *a: object()))
    monkeypatch.setattr(rc, "PgSource", lambda *a: object())
    monkeypatch.setattr(
        "rag.infrastructure.config.Settings",
        lambda: Settings(environment="test", qdrant_url=qdrant_url),
    )
    monkeypatch.setattr("fastapicommon.logging.configure_logging", lambda level: None)


@pytest.mark.parametrize("qdrant_url", ["http://qdrant:6333", ""])
async def test_the_cli_exits_2_on_a_finding_and_prints_the_report(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], qdrant_url: str
) -> None:
    _wire(monkeypatch, rc.Report(collections_checked=3, findings=["x"]), qdrant_url)
    assert await rc.main([]) == 2
    printed = json.loads(capsys.readouterr().out)
    assert printed["collections_checked"] == 3 and printed["ok"] is False


async def test_the_cli_exits_0_when_nothing_failed_and_nothing_is_unchecked(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _wire(monkeypatch, rc.Report(), "http://qdrant:6333")
    assert await rc.main([]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
