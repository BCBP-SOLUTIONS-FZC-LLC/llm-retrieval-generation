"""``write_schemas`` regenerates exactly the files ``schema_files`` describes, and nothing else."""

from __future__ import annotations

from pathlib import Path

from rag.application.events.contracts import PUBLISHED
from rag.infrastructure.events.schemas import schema_files, write_schemas


def test_write_schemas_writes_one_file_per_published_type_into_a_new_directory(
    tmp_path: Path,
) -> None:
    target = tmp_path / "nested" / "events"
    write_schemas(target)
    written = {p.name: p.read_text(encoding="utf-8") for p in target.iterdir()}
    assert written == schema_files() and len(written) == len(PUBLISHED)
    write_schemas(target)  # idempotent
    assert {p.name: p.read_text(encoding="utf-8") for p in target.iterdir()} == written
