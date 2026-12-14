"""Small wiring helpers: the generation services accessor and the two pool factories."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from rag.infrastructure.config import Settings
from rag.infrastructure.persistence import pools
from rag.presentation.generation_dependencies import get_generation


def test_get_generation_returns_the_containers_generation_services() -> None:
    services = object()
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(container=SimpleNamespace(generation=services)))
    )
    assert get_generation(request) is services  # type: ignore[arg-type]


async def test_each_pool_factory_builds_its_own_database_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[tuple[str, str]] = []

    def fake_config(url: str, name: str, settings: Settings) -> tuple[str, str]:
        built.append((name, url))
        return (name, url)

    async def fake_create(config: Any) -> Any:
        return config

    monkeypatch.setattr(pools, "pool_config", fake_config)
    monkeypatch.setattr(pools.Pool, "create", staticmethod(fake_create))
    settings = Settings(
        environment="test",
        corpus_database_url="postgresql://corpus",
        generation_database_url="postgresql://generation",
    )
    assert await pools.create_corpus_pool(settings) == ("corpus", "postgresql://corpus")
    assert await pools.create_generation_pool(settings) == (
        "generation",
        "postgresql://generation",
    )
    assert built == [("corpus", "postgresql://corpus"), ("generation", "postgresql://generation")]


def test_outside_a_request_the_guc_identity_comes_from_the_bound_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No request context, or one with neither user nor tenant: fall back to the bound scope."""
    sentinel = object()
    monkeypatch.setattr(pools, "guc_set_from_context", lambda: sentinel)
    monkeypatch.setattr(pools, "get_request_context_or_none", lambda: None)
    assert pools.request_guc_provider() is sentinel
    monkeypatch.setattr(
        pools,
        "get_request_context_or_none",
        lambda: SimpleNamespace(user_id=None, tenant_id=None),
    )
    assert pools.request_guc_provider() is sentinel
