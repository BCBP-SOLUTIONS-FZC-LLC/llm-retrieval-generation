"""LLD 16.2 ``coherence_conflict_total{fact_key}``: counted once per NEW conflict row, never for an
already-open one (``record_coherence`` does not rewrite it)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from fastapicommon.metrics import default_registry

from rag.engine import documents
from rag.engine.documents import ConflictDraft
from rag.infrastructure.observability import generation_metrics as gm


class _Tx:
    async def run_in_tx(self, work: Any) -> Any:
        return await work(object())


class _Facts:
    def __init__(self, open_keys: set[str]) -> None:
        self.open_keys, self.inserted = open_keys, []

    async def find_open(self, tx: Any, section_id: Any, key: str, *_: Any) -> Any:
        return object() if key in self.open_keys else None

    async def insert_conflict(self, tx: Any, conflict: Any) -> None:
        self.inserted.append(conflict.fact_key)


class _Engine:
    async def set_coherence(self, *_: Any) -> None: ...
    async def flag_section(self, *_: Any) -> None: ...


class _Runs:
    async def get_run(self, tx: Any, run_id: Any, lock: bool = False) -> Any:
        return SimpleNamespace(is_terminal=False, id=run_id, tenant_id=uuid4(), artefact_id=uuid4())


def _ctx(facts: _Facts) -> Any:
    services = SimpleNamespace(
        tx=_Tx(),
        runs=_Runs(),
        facts=facts,
        engine=_Engine(),
        clock=SimpleNamespace(now=lambda: None),
    )
    return SimpleNamespace(services=services, run_id=uuid4())


def _draft(key: str) -> ConflictDraft:
    return ConflictDraft(uuid4(), key, "a", "b", uuid4())


async def test_counts_only_new_conflict_rows() -> None:
    seen: list[str] = []
    gm.set_coherence_conflict_hook(seen.append)
    try:
        facts = _Facts(open_keys={"deadline"})
        res = await documents.record_coherence(
            _ctx(facts), "conflicted", [_draft("deadline"), _draft("price")]
        )
    finally:
        gm.set_coherence_conflict_hook(None)
    assert facts.inserted == ["price"] and res.conflict_count == 1
    assert seen == ["price"]  # the already-open 'deadline' is not counted


def test_registered_with_the_fact_key_label() -> None:
    assert "coherence_conflict_total" in gm.METRIC_NAMES["counter"]
    assert gm.LABELS["coherence_conflict_total"] == ["fact_key"]
    default_registry().check_custom(
        "counter",
        gm._p() + "coherence_conflict_total",
        ["fact_key"],
        "llm",
        "retrieval-generation",
    )


def test_an_unsafe_or_overlong_fact_key_is_counted_as_other() -> None:
    seen: list[str] = []
    gm.set_coherence_conflict_hook(seen.append)
    try:
        for key in ("price.total", "a b", "x" * 65, "", "k\n"):
            gm.coherence_conflict(key)
    finally:
        gm.set_coherence_conflict_hook(None)
    assert seen == ["price.total", "other", "other", "other", "other"]


def test_the_principal_hash_salt_is_a_secret_in_a_repr(monkeypatch: Any) -> None:
    from rag.infrastructure.config import Settings

    monkeypatch.setenv("PRINCIPAL_HASH_SALT", "s3cr3t-value")
    s = Settings()
    assert "s3cr3t-value" not in repr(s) and "s3cr3t-value" not in str(s.model_dump())
    assert s.principal_hash_salt.get_secret_value() == "s3cr3t-value"
