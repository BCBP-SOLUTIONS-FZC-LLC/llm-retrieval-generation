"""CG-11: the grant projector is API-only, and its failure line is rate limited per tenant."""

from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from tests.api.test_lifespan import FakePool

from rag.corpusscope import Level
from rag.infrastructure.config import Settings
from rag.infrastructure.persistence.corpus import grant_projector
from rag.infrastructure.persistence.corpus.grant_projector import PgGrantProjector
from rag.presentation.dependencies import build_container
from rag.presentation.scope_dependencies import build_scope_services

SRC = Path(__file__).resolve().parents[2] / "src" / "rag"


def _pool() -> Any:
    return FakePool("c", [])


def test_build_scope_services_defaults_to_no_projector() -> None:
    assert build_scope_services(Settings(), _pool()).adapter._resolver.projector is None


def test_build_scope_services_projects_when_asked() -> None:
    s = build_scope_services(Settings(), _pool(), project_grants=True)
    assert isinstance(s.adapter._resolver.projector, PgGrantProjector)


def test_a_default_container_has_no_projector_and_the_api_one_has() -> None:
    engine = build_container(Settings(), _pool(), _pool())
    assert engine.scope.adapter._resolver.projector is None
    api = build_container(Settings(), _pool(), _pool(), project_grants=True)
    assert api.scope.adapter._resolver.projector is not None


def _flag(path: str) -> bool:
    calls = [
        n
        for n in ast.walk(ast.parse((SRC / path).read_text()))
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "build_container"
    ]
    (call,) = calls
    (kw,) = [k for k in call.keywords if k.arg == "project_grants"]
    assert isinstance(kw.value, ast.Constant)
    return bool(kw.value.value)


def test_the_api_app_projects_and_the_engine_bootstrap_says_no_explicitly() -> None:
    assert _flag("presentation/main.py") is True
    assert _flag("engine/bootstrap.py") is False


class _Down:
    async def run_in_tx(self, fn: Any, *, read_only: bool = False) -> None:
        raise ConnectionError("down")


async def test_the_failure_warning_is_one_line_per_tenant_per_minute(monkeypatch: Any) -> None:
    lines: list[dict[str, Any]] = []

    class Log:
        def warning(self, event: str, **kw: Any) -> None:
            lines.append({"event": event, **kw})

    monkeypatch.setattr(grant_projector, "log", Log())
    p = PgGrantProjector(_Down())  # type: ignore[arg-type]
    a, b, answers = uuid4(), uuid4(), {uuid4(): (Level.ANSWER, datetime.now(UTC))}
    for _ in range(5):
        await p.project(a, uuid4(), answers)
    await p.project(b, uuid4(), answers)
    assert [x["tenant_id"] for x in lines] == [str(a), str(b)]
    assert all(set(x) == {"event", "tenant_id", "error"} for x in lines)  # ids only (OBS-2)


def test_only_the_api_wiring_can_construct_a_projector_or_enable_it() -> None:
    """The projector must never reach the Worker Pool container (CG-11: rag_activity cannot write).

    Walks the syntax tree of every module under src/ (comments and docstrings do not count):
    ``PgGrantProjector`` may be referenced only where the flag-gated wiring builds it, and a call
    passing the literal ``project_grants=True`` may appear only in the API app factory.
    """
    import ast
    import pathlib

    src = pathlib.Path(__file__).resolve().parents[2] / "src"
    named: set[str] = set()
    enabled: set[str] = set()
    for path in src.rglob("*.py"):
        rel = str(path.relative_to(src))
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Name | ast.Attribute):
                if getattr(node, "id", getattr(node, "attr", "")) == "PgGrantProjector":
                    named.add(rel)
            if isinstance(node, ast.alias) and node.name == "PgGrantProjector":
                named.add(rel)
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if (
                        kw.arg == "project_grants"
                        and isinstance(kw.value, ast.Constant)
                        and kw.value.value is True
                    ):
                        enabled.add(rel)
    allowed = {
        "rag/infrastructure/persistence/corpus/grant_projector.py",
        "rag/presentation/scope_dependencies.py",
    }
    assert named <= allowed, named
    assert enabled == {"rag/presentation/main.py"}, enabled
