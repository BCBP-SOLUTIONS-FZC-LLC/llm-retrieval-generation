"""Row 23 (workers E4): an integrity failure of a section's text is its own engine error."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from rag.engine import ContentIntegrityFailure, ContentUnavailable, sections
from rag.infrastructure.storage.artefact_content_store import tenant_prefix

TENANT = uuid4()


def _ctx(ref: str, stored: bytes, served: bytes | Exception) -> Any:
    art, sec = uuid4(), uuid4()

    async def run_in_tx(fn: Any, read_only: bool = False) -> Any:
        return await fn(None)

    async def get(tenant_id: Any, key: str) -> bytes:
        if isinstance(served, Exception):
            raise served
        return served

    async def get_run(tx: Any, run_id: Any) -> Any:
        return SimpleNamespace(artefact_id=art)

    async def get_section(tx: Any, section_id: Any) -> Any:
        return SimpleNamespace(artefact_id=art)

    async def current_content(tx: Any, section_id: Any) -> Any:
        return ref, hashlib.sha256(stored).digest()

    services = SimpleNamespace(
        tx=SimpleNamespace(run_in_tx=run_in_tx),
        store=SimpleNamespace(get=get),
        runs=SimpleNamespace(get_run=get_run),
        engine=SimpleNamespace(get_section=get_section, current_content=current_content),
    )
    return SimpleNamespace(services=services, tenant_id=TENANT, run_id=uuid4()), sec


GOOD = f"{tenant_prefix(TENANT)}artefacts/x/sections/y/v1.md"


async def test_a_digest_mismatch_is_an_integrity_failure() -> None:
    ctx, sec = _ctx(GOOD, b"original", b"tampered")
    with pytest.raises(ContentIntegrityFailure):
        await sections.load_section_text(ctx, sec)


async def test_a_ref_outside_the_tenant_prefix_is_an_integrity_failure() -> None:
    ctx, sec = _ctx("other-tenant/artefacts/x.md", b"t", b"t")
    with pytest.raises(ContentIntegrityFailure):
        await sections.load_section_text(ctx, sec)


async def test_it_is_still_a_content_unavailable_for_existing_handlers() -> None:
    assert issubclass(ContentIntegrityFailure, ContentUnavailable)
    ctx, sec = _ctx(GOOD, b"original", b"tampered")
    with pytest.raises(ContentUnavailable):
        await sections.load_section_text(ctx, sec)


async def test_a_store_outage_stays_a_plain_content_unavailable() -> None:
    ctx, sec = _ctx(GOOD, b"t", RuntimeError("s3 down"))
    with pytest.raises(ContentUnavailable) as e:
        await sections.load_section_text(ctx, sec)
    assert not isinstance(e.value, ContentIntegrityFailure)


async def test_good_bytes_are_returned() -> None:
    ctx, sec = _ctx(GOOD, b"text", b"text")
    assert await sections.load_section_text(ctx, sec) == "text"
