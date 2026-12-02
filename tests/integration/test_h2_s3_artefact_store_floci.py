"""``S3ArtefactContentStore`` against floci's real S3 API (no mock client).

The unit tests (``tests/unit/test_artefact_content_store.py``, ``test_c_engine_integrity.py``) use
a ``MagicMock`` client. This runs the real class over a real boto3 client, configured from
``Settings`` (bucket, region, endpoint) the way ``build_container`` does, against the floci in
``docker-compose.yml`` (host port 4568, bucket ``rag-artefacts`` from ``scripts/init-floci.sh``).

Skips, with a reason, when floci or the bucket is not reachable; ``RAG_TEST_FLOCI_URL`` overrides
the endpoint. Every key written lives under a throwaway tenant's prefix and is deleted afterwards.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import boto3
import pytest
from botocore.config import Config

from rag.domain.shared.errors import DomainError, ErrorCode
from rag.engine import ContentIntegrityFailure, sections
from rag.infrastructure.config import Settings
from rag.infrastructure.storage.artefact_content_store import (
    S3ArtefactContentStore,
    tenant_prefix,
)

pytestmark = pytest.mark.integration

FLOCI_URL = os.environ.get("RAG_TEST_FLOCI_URL", "http://localhost:4568")


@pytest.fixture(scope="module")
def settings() -> Settings:
    """The repo's own S3 settings, pointed at floci (credentials are the emulator's)."""
    os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
    s = Settings(s3_endpoint_url=FLOCI_URL)
    probe = boto3.client(
        "s3",
        region_name=s.s3_region,
        endpoint_url=FLOCI_URL,
        config=Config(connect_timeout=2, read_timeout=3, retries={"max_attempts": 0}),
    )
    try:
        probe.head_bucket(Bucket=s.s3_bucket)
    except Exception as exc:  # floci down, or init-floci.sh has not run
        pytest.skip(f"floci S3 / bucket {s.s3_bucket!r} not reachable at {FLOCI_URL}: {exc!r}")
    return s


@pytest.fixture
async def store(settings: Settings) -> AsyncIterator[S3ArtefactContentStore]:
    yield S3ArtefactContentStore(
        settings.s3_bucket,
        region=settings.s3_region,
        endpoint_url=settings.s3_endpoint_url,
        kms_key_id=settings.s3_kms_key_id or None,
    )


@pytest.fixture
async def tenants(store: S3ArtefactContentStore) -> AsyncIterator[tuple[UUID, UUID]]:
    a, b = uuid4(), uuid4()
    yield a, b
    for t in (a, b):
        await store.delete_prefix(t)


async def test_put_get_exists_probe_and_missing_key(
    store: S3ArtefactContentStore, tenants: tuple[UUID, UUID]
) -> None:
    tenant, _ = tenants
    artefact, section = uuid4(), uuid4()
    key = store.section_key(tenant, artefact, section, 1)
    missing = store.section_key(tenant, artefact, section, 2)

    assert await store.exists(tenant, key) is False  # nothing written yet
    await store.put(tenant, key, "Säkerhet 安全".encode())
    assert await store.exists(tenant, key) is True
    assert await store.get(tenant, key) == "Säkerhet 安全".encode()
    assert await store.exists(tenant, missing) is False  # head_object 404 is an absence
    await store.probe(tenant)  # a one-key list under the prefix answers

    with pytest.raises(DomainError) as gone:  # a get of a missing key is "unavailable"
        await store.get(tenant, missing)
    assert gone.value.code == ErrorCode.ARTEFACT_CONTENT_UNAVAILABLE


async def test_a_key_under_another_tenants_prefix_is_refused_before_s3(
    store: S3ArtefactContentStore, tenants: tuple[UUID, UUID]
) -> None:
    a, b = tenants
    foreign = store.section_key(b, uuid4(), uuid4(), 1)
    await store.put(b, foreign, b"b's text")  # it exists, in B's prefix

    with pytest.raises(DomainError) as e1:
        await store.get(a, foreign)
    assert e1.value.code == ErrorCode.ARTEFACT_CONTENT_UNAVAILABLE
    with pytest.raises(DomainError) as e2:
        await store.exists(a, foreign)
    assert e2.value.code == ErrorCode.ARTEFACT_CONTENT_UNAVAILABLE
    with pytest.raises(ValueError, match="tenant prefix"):
        await store.put(a, foreign, b"overwrite")
    assert await store.get(b, foreign) == b"b's text"  # untouched

    # the prefix is a real boundary on the listing too: A's delete reaches nothing of B's
    assert await store.delete_prefix(a) == 0
    assert await store.exists(b, foreign) is True


def _ctx(tenant: UUID, ref: str, stored: bytes, store: S3ArtefactContentStore) -> tuple[Any, UUID]:
    """The engine's ``RunContext`` with a real store; only the database reads are stood in for."""
    art, sec = uuid4(), uuid4()

    async def run_in_tx(fn: Any, read_only: bool = False) -> Any:
        return await fn(None)

    async def get_run(tx: Any, run_id: Any) -> Any:
        return SimpleNamespace(artefact_id=art)

    async def get_section(tx: Any, section_id: Any) -> Any:
        return SimpleNamespace(artefact_id=art)

    async def current_content(tx: Any, section_id: Any) -> Any:
        return ref, hashlib.sha256(stored).digest()

    services = SimpleNamespace(
        tx=SimpleNamespace(run_in_tx=run_in_tx),
        store=store,
        runs=SimpleNamespace(get_run=get_run),
        engine=SimpleNamespace(get_section=get_section, current_content=current_content),
    )
    return SimpleNamespace(services=services, tenant_id=tenant, run_id=uuid4()), sec


async def test_integrity_digest_match_mismatch_and_foreign_ref_on_real_bytes(
    store: S3ArtefactContentStore, tenants: tuple[UUID, UUID]
) -> None:
    a, b = tenants
    key = store.section_key(a, uuid4(), uuid4(), 1)
    await store.put(a, key, b"tampered on disk")

    ctx, sec = _ctx(a, key, b"tampered on disk", store)  # digest matches the object
    assert await sections.load_section_text(ctx, sec) == "tampered on disk"

    ctx, sec = _ctx(a, key, b"the original text", store)  # the object no longer matches its digest
    with pytest.raises(ContentIntegrityFailure):
        await sections.load_section_text(ctx, sec)

    foreign = store.section_key(b, uuid4(), uuid4(), 1)  # a stored ref under B's prefix, run of A
    await store.put(b, foreign, b"x")
    ctx, sec = _ctx(a, foreign, b"x", store)
    with pytest.raises(ContentIntegrityFailure):
        await sections.load_section_text(ctx, sec)

    absent = store.section_key(a, uuid4(), uuid4(), 9)  # right prefix, object gone: retryable kind
    ctx, sec = _ctx(a, absent, b"x", store)
    with pytest.raises(Exception) as gone:
        await sections.load_section_text(ctx, sec)
    assert type(gone.value).__name__ == "ContentUnavailable"
    assert not isinstance(gone.value, ContentIntegrityFailure)


async def test_delete_prefix_removes_only_that_artefacts_objects(
    store: S3ArtefactContentStore, tenants: tuple[UUID, UUID]
) -> None:
    tenant, _ = tenants
    keep, drop = uuid4(), uuid4()
    k_keep = store.section_key(tenant, keep, uuid4(), 1)
    k_drop = store.section_key(tenant, drop, uuid4(), 1)
    await store.put(tenant, k_keep, b"k")
    await store.put(tenant, k_drop, b"d")
    assert await store.delete_prefix(tenant, drop) == 1
    assert await store.exists(tenant, k_drop) is False
    assert await store.exists(tenant, k_keep) is True
    assert tenant_prefix(tenant) in k_keep
