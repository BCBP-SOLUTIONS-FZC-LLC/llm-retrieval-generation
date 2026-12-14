"""``EVENTS_ENABLED`` registers the relays and consumers as one lifespan worker."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from rag.infrastructure.config import Settings
from rag.presentation import events_dependencies as ed
from rag.presentation.events_dependencies import start_event_workers
from rag.presentation.main import create_app


def test_events_are_off_by_default_so_a_replica_without_aws_starts() -> None:
    app = create_app(Settings(environment="test", enable_tracing=False))
    assert app.state.worker_starters == []


def test_enabling_events_registers_one_worker() -> None:
    app = create_app(
        Settings(
            environment="test",
            enable_tracing=False,
            events_enabled=True,
            generation_topic_arn="arn:aws:sns:eu-west-1:000000000000:llm-generation-events",
            index_topic_arn="arn:aws:sns:eu-west-1:000000000000:llm-index-events",
        )
    )
    assert app.state.worker_starters == [start_event_workers]


class _Stoppable:
    """A relays or consumers stand-in that records when it was stopped."""

    def __init__(self, name: str, log: list[str]) -> None:
        self.name, self.log = name, log

    def ready(self) -> bool:
        return True

    async def stop(self) -> None:
        self.log.append(self.name)


class _Valkey:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def aclose(self) -> None:
        self.log.append("valkey")


async def _start(
    monkeypatch: pytest.MonkeyPatch, *, enable_metrics: bool
) -> tuple[Any, list[str], list[str]]:
    """Run ``start_event_workers`` with the relays, consumers and metrics replaced."""
    stops: list[str] = []
    metrics_calls: list[str] = []
    relays = _Stoppable("relays", stops)
    seen: dict[str, Any] = {}

    def fake_redis(url: str, **kwargs: Any) -> _Valkey:
        seen["url"], seen["timeout"] = url, kwargs["socket_timeout"]
        return _Valkey(stops)

    monkeypatch.setattr(ed, "start_relays", lambda settings, pools: relays)
    monkeypatch.setattr(ed, "build_consumer_services", lambda *_: object())
    monkeypatch.setattr(ed, "start_consumers", lambda *_: _Stoppable("consumers", stops))
    monkeypatch.setattr(ed.Redis, "from_url", staticmethod(fake_redis))
    monkeypatch.setattr(
        ed.metrics,
        "metrics_identity_from_env",
        lambda domain, name: metrics_calls.append(name) or name,
    )
    monkeypatch.setattr(ed.metrics, "init_metrics", lambda identity: metrics_calls.append("init"))
    settings = Settings(
        environment="test",
        enable_tracing=False,
        enable_metrics=enable_metrics,
        valkey_url="redis://valkey:6379",
        valkey_timeout_ms=250,
    )
    container = SimpleNamespace(settings=settings, generation_pool=object(), corpus_pool=object())
    app = SimpleNamespace(state=SimpleNamespace(container=container))
    stop = await start_event_workers(app)  # type: ignore[arg-type]
    assert seen == {"url": "redis://valkey:6379", "timeout": 0.25}
    assert app.state.relay_ready == relays.ready
    await stop()
    return app, stops, metrics_calls


async def test_starting_the_event_workers_stops_consumers_then_relays_then_valkey(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, stops, metrics_calls = await _start(monkeypatch, enable_metrics=False)
    assert stops == ["consumers", "relays", "valkey"]
    assert metrics_calls == []


async def test_the_platform_metrics_are_initialised_when_metrics_are_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, metrics_calls = await _start(monkeypatch, enable_metrics=True)
    assert metrics_calls == [Settings(environment="test").app_name, "init"]
