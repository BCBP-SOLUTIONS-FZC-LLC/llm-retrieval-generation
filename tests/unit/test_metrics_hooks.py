"""The three metric hooks: off without metrics or a registry, counting when on."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapicommon.metrics import MetricsNotInitializedError

from rag.infrastructure.config import Settings
from rag.infrastructure.observability import metrics as m


class _Counter:
    def __init__(self) -> None:
        self.labelled: list[dict[str, str]] = []
        self.plain = 0

    def labels(self, **labels: str) -> _Counter:
        self.labelled.append(labels)
        return self

    def inc(self) -> None:
        self.plain += 1


@pytest.fixture(autouse=True)
def _fresh_caches() -> Iterator[None]:
    for fn in (m._cache_failures, m._residency_denials, m._scope_violations):  # noqa: SLF001
        fn.cache_clear()
    yield
    for fn in (m._cache_failures, m._residency_denials, m._scope_violations):  # noqa: SLF001
        fn.cache_clear()


def _on() -> Settings:
    return Settings(environment="test", enable_metrics=True)


def _not_ready(*_: Any, **__: Any) -> Any:
    raise MetricsNotInitializedError("test_metric")


def test_the_cache_failure_hook_counts_by_operation(monkeypatch: pytest.MonkeyPatch) -> None:
    counter = _Counter()
    monkeypatch.setattr(m, "new_counter", lambda *a, **k: counter)
    hook = m.cache_failure_hook(_on())
    assert hook is not None
    hook("get")
    assert counter.labelled == [{"op": "get"}]
    assert counter.plain == 1


def test_the_cache_failure_hook_is_off_without_metrics_or_a_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert m.cache_failure_hook(Settings(environment="test", enable_metrics=False)) is None
    monkeypatch.setattr(m, "new_counter", _not_ready)
    assert m.cache_failure_hook(_on()) is None


def test_the_residency_hook_counts_a_denial(monkeypatch: pytest.MonkeyPatch) -> None:
    counter = _Counter()
    monkeypatch.setattr(m, "new_counter", lambda *a, **k: counter)
    hook = m.residency_denial_hook(_on())
    assert hook is not None
    hook()
    assert counter.plain == 1


def test_the_residency_hook_is_off_without_a_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "new_counter", _not_ready)
    assert m.residency_denial_hook(_on()) is None


def test_the_scope_violation_hook_counts_by_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    counter = _Counter()
    installed: list[Any] = []
    monkeypatch.setattr(m, "new_counter", lambda *a, **k: counter)
    monkeypatch.setattr(m, "set_violation_hook", installed.append)
    m.install_scope_violation_hook(_on())
    installed[0]("empty_scope")
    assert counter.labelled == [{"reason": "empty_scope"}]


def test_the_scope_violation_hook_is_not_installed_without_metrics_or_a_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    installed: list[Any] = []
    monkeypatch.setattr(m, "set_violation_hook", installed.append)
    m.install_scope_violation_hook(Settings(environment="test", enable_metrics=False))
    monkeypatch.setattr(m, "new_counter", _not_ready)
    m.install_scope_violation_hook(_on())
    assert installed == []
