"""Row 53: the committed DBML equals a fresh generation from the migrated schema (needs Docker)."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]


def test_committed_dbml_is_fresh(dsn_base: str) -> None:
    spec = importlib.util.spec_from_file_location("gen_dbml", ROOT / "scripts" / "gen_dbml.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fresh = mod.render(asyncio.run(mod.migrated_schemas(dsn_base)))
    assert mod.OUT.read_text() == fresh, "stale: run python scripts/gen_dbml.py"
