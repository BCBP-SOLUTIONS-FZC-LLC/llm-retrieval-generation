"""LLD 18.1: the two startup assertions, refused at boot with an error that names the cause."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import APIRouter, Depends, FastAPI

from rag.infrastructure.config import ConfigError, Settings
from rag.presentation import main
from rag.presentation.identity import require_tenant
from rag.presentation.main import (
    anonymous_routes,
    assert_pools_carry_guc_provider,
    assert_routes_authenticated,
    create_app,
)


def _app_with(*, protected: bool) -> FastAPI:
    app = FastAPI()
    router = APIRouter()

    @router.get("/api/internal/models")  # C-M1: exempt by name
    async def models() -> dict[str, str]:
        return {}

    if protected:

        @router.get("/api/v1/guarded", dependencies=[Depends(require_tenant)])
        async def guarded() -> dict[str, str]:
            return {}

    else:

        @router.get("/api/v1/open-door")
        async def open_door() -> dict[str, str]:
            return {}

    app.include_router(router)
    return app


def test_unprotected_route_is_named_and_refused() -> None:
    app = _app_with(protected=False)
    assert anonymous_routes(app) == ["/api/v1/open-door"]
    with pytest.raises(ConfigError, match="/api/v1/open-door"):
        assert_routes_authenticated(app)


def test_protected_app_passes_and_cm1_is_exempt() -> None:
    assert_routes_authenticated(_app_with(protected=True))


def test_create_app_refuses_to_start_with_an_unprotected_route(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    rogue = APIRouter()

    @rogue.get("/api/v1/rogue")
    async def rogue_route() -> dict[str, str]:
        return {}

    monkeypatch.setattr(main.models_internal, "router", rogue)
    with pytest.raises(ConfigError, match="/api/v1/rogue"):
        create_app(settings)


def test_create_app_with_the_real_routes_starts(settings: Settings) -> None:
    create_app(settings)


class _Cfg:
    def __init__(self, provider: Any) -> None:
        self.guc_provider = provider


class _Pool:
    def __init__(self, provider: Any) -> None:
        self._config = _Cfg(provider)


def test_pool_without_guc_provider_is_refused() -> None:
    with pytest.raises(ConfigError, match="llm_generation"):
        assert_pools_carry_guc_provider(
            {"llm_corpus": _Pool(lambda: None), "llm_generation": _Pool(None)}
        )


def test_pools_with_guc_provider_pass() -> None:
    assert_pools_carry_guc_provider(
        {"llm_corpus": _Pool(lambda: None), "llm_generation": _Pool(lambda: None)}
    )


def test_pool_without_readable_config_is_refused() -> None:
    with pytest.raises(ConfigError, match="llm_corpus"):
        assert_pools_carry_guc_provider({"llm_corpus": object()})
