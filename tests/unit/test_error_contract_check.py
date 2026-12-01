"""CI-5: the error contract check passes on the repository and fails on each kind of drift."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "error_contract_check.py"


@pytest.fixture
def chk():  # type: ignore[no-untyped-def]
    """The checker as a module."""
    spec = importlib.util.spec_from_file_location("error_contract_check", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["error_contract_check"] = module
    spec.loader.exec_module(module)
    return module


def test_repository_agrees(chk) -> None:  # type: ignore[no-untyped-def]
    """§24, the route map, the enum and the generated OpenAPI agree."""
    assert chk.check() == []


def _mutated(chk, tmp_path, monkeypatch, edit):  # type: ignore[no-untyped-def]
    data = json.loads(chk.MAP.read_text())
    edit(data)
    path = tmp_path / "error_contract.json"
    path.write_text(json.dumps(data))
    monkeypatch.setattr(chk, "MAP", path)
    return chk.check()


def test_a_code_dropped_from_the_map_is_found(chk, tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """§24 lists the route, the map does not."""

    def edit(d: dict) -> None:
        d["routes"]["A-1"]["codes"]["404"] = []

    found = _mutated(chk, tmp_path, monkeypatch, edit)
    assert any("ARTEFACT_NOT_FOUND: §24 lists A-1" in line for line in found)


def test_a_code_added_to_the_map_only_is_found(chk, tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """The map has a route that §24 does not list."""

    def edit(d: dict) -> None:
        d["routes"]["R-1"]["codes"]["409"] = ["TENDER_CLOSED"]

    found = _mutated(chk, tmp_path, monkeypatch, edit)
    assert any("TENDER_CLOSED: the route map has R-1, §24 does not" in line for line in found)


def test_an_unknown_code_is_found(chk, tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """A code that is in the map and in neither §24 nor the enum."""

    def edit(d: dict) -> None:
        d["routes"]["R-1"]["codes"]["409"] = ["NOT_A_CODE"]

    found = _mutated(chk, tmp_path, monkeypatch, edit)
    assert any("NOT_A_CODE: in the route map, not in §24" in line for line in found)


def test_a_stale_openapi_is_found(chk, tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """An OpenAPI document that lacks a documented code."""
    data = json.loads(chk.SWAGGER.read_text())
    data["paths"]["/api/v1/artefacts/{artefact_id}"]["get"]["responses"].pop("404")
    path = tmp_path / "swagger.json"
    path.write_text(json.dumps(data))
    monkeypatch.setattr(chk, "SWAGGER", path)
    assert any("A-1: ARTEFACT_NOT_FOUND is not documented under 404" in x for x in chk.check())
