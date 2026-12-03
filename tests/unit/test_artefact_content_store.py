"""S3 content store: tenant prefix enforcement, KMS context, batched prefix delete (ART-9)."""

from __future__ import annotations

import base64
import json
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError

from rag.domain.shared.errors import DomainError, ErrorCode
from rag.infrastructure.storage import artefact_content_store as acs

TENANT, ARTEFACT, SECTION = uuid4(), uuid4(), uuid4()


def _store(client: Any, kms: str | None = None) -> acs.S3ArtefactContentStore:
    return acs.S3ArtefactContentStore("bkt", kms_key_id=kms, client=client)


def test_keys_live_under_the_tenant_and_artefact_prefix() -> None:
    """Section and diagnostic keys sit under ``tenants/<t>/artefacts/<a>/``."""
    s = _store(MagicMock())
    key = s.section_key(TENANT, ARTEFACT, SECTION, 3)
    assert key == f"tenants/{TENANT}/artefacts/{ARTEFACT}/sections/{SECTION}/v3.md"
    assert s.diagnostic_key(TENANT, ARTEFACT, "d.json").endswith("/diagnostics/d.json")
    assert key.startswith(acs.artefact_prefix(TENANT, ARTEFACT))


@pytest.mark.asyncio
async def test_get_returns_the_object_bytes() -> None:
    """A key inside the prefix is read."""
    client = MagicMock()
    client.get_object.return_value = {"Body": MagicMock(read=lambda: b"text")}
    key = acs.tenant_prefix(TENANT) + "x"
    assert await _store(client).get(TENANT, key) == b"text"
    client.get_object.assert_called_once_with(Bucket="bkt", Key=key)


@pytest.mark.asyncio
async def test_get_refuses_a_foreign_key_and_maps_s3_errors() -> None:
    """Outside the prefix, and any client error, are ``ARTEFACT_CONTENT_UNAVAILABLE``."""
    client = MagicMock()
    with pytest.raises(DomainError) as foreign:
        await _store(client).get(TENANT, f"tenants/{uuid4()}/x")
    assert foreign.value.code == ErrorCode.ARTEFACT_CONTENT_UNAVAILABLE
    client.get_object.assert_not_called()
    client.get_object.side_effect = ClientError({"Error": {"Code": "500"}}, "GetObject")
    with pytest.raises(DomainError) as failed:
        await _store(client).get(TENANT, acs.tenant_prefix(TENANT) + "x")
    assert failed.value.code == ErrorCode.ARTEFACT_CONTENT_UNAVAILABLE


@pytest.mark.asyncio
async def test_put_without_kms_and_with_kms_context() -> None:
    """KMS puts carry the tenant in the encryption context; a foreign key is refused."""
    plain = MagicMock()
    key = acs.tenant_prefix(TENANT) + "k"
    await _store(plain).put(TENANT, key, b"d")
    plain.put_object.assert_called_once_with(Bucket="bkt", Key=key, Body=b"d")
    kms = MagicMock()
    await _store(kms, "alias/k").put(TENANT, key, b"d")
    extra = kms.put_object.call_args.kwargs
    assert extra["ServerSideEncryption"] == "aws:kms"
    assert extra["SSEKMSKeyId"] == "alias/k"
    assert json.loads(base64.b64decode(extra["SSEKMSEncryptionContext"])) == {
        "tenant_id": str(TENANT)
    }
    with pytest.raises(ValueError, match="tenant prefix"):
        await _store(plain).put(TENANT, "tenants/other/k", b"d")


@pytest.mark.asyncio
async def test_delete_prefix_raises_when_s3_reports_a_per_key_error() -> None:
    """Quiet mode puts failures in the body: a purge must not count them as deleted."""
    client = MagicMock()
    client.get_paginator.return_value.paginate.return_value = [{"Contents": [{"Key": "k1"}]}]
    client.delete_objects.return_value = {"Errors": [{"Key": "k1", "Code": "AccessDenied"}]}
    with pytest.raises(DomainError):
        await _store(client).delete_prefix(TENANT, ARTEFACT)


@pytest.mark.asyncio
async def test_delete_prefix_batches_and_counts() -> None:
    """Pages are deleted in batches of 1000; the count is the objects removed."""
    client = MagicMock()
    pages = [{"Contents": [{"Key": f"k{i}"} for i in range(1500)]}, {}]
    client.get_paginator.return_value.paginate.return_value = pages
    assert await _store(client).delete_prefix(TENANT, ARTEFACT) == 1500
    assert client.delete_objects.call_count == 2
    client.get_paginator.return_value.paginate.assert_called_with(
        Bucket="bkt", Prefix=acs.artefact_prefix(TENANT, ARTEFACT)
    )
    await _store(client).delete_prefix(TENANT)
    assert client.get_paginator.return_value.paginate.call_args.kwargs["Prefix"] == (
        acs.tenant_prefix(TENANT)
    )


# --- the orphan-object sweep's reads and deletes (§21.2) --------------------------------------
from datetime import UTC, datetime  # noqa: E402

OTHER_TENANT = uuid4()
KEY = acs.section_version_key(TENANT, ARTEFACT, SECTION, 3)


def test_parse_section_key_is_the_inverse_of_the_key_a_section_version_gets() -> None:
    assert acs.parse_section_key(TENANT, KEY) == (ARTEFACT, SECTION, 3)


@pytest.mark.parametrize(
    "key",
    [
        f"tenants/{TENANT}/artefacts/{ARTEFACT}/diagnostics/run-raw.json",  # kept with the artefact
        f"tenants/{TENANT}/artefacts/{ARTEFACT}/sections/{SECTION}/v0.md",  # no version zero
        f"tenants/{TENANT}/artefacts/{ARTEFACT}/sections/{SECTION}/v03.md",  # not our spelling
        f"tenants/{TENANT}/artefacts/{ARTEFACT}/sections/{SECTION}/v3.md.bak",
        f"tenants/{TENANT}/artefacts/{ARTEFACT}/sections/{SECTION}/v3.md/extra",
        f"tenants/{TENANT}/artefacts/{ARTEFACT}/sections/not-a-uuid/v3.md",
        f"tenants/{TENANT}/artefacts/{ARTEFACT}/sections/{SECTION}/../v3.md",
        f"tenants/{TENANT}/other/{ARTEFACT}/sections/{SECTION}/v3.md",
        f"x/tenants/{TENANT}/artefacts/{ARTEFACT}/sections/{SECTION}/v3.md",
        f"tenants/{OTHER_TENANT}/artefacts/{ARTEFACT}/sections/{SECTION}/v3.md",  # another tenant
        f"tenants/{TENANT}/artefacts/{ARTEFACT}/sections/{SECTION}/v3.md\n",  # `$` would admit it
        "",
    ],
)
def test_parse_section_key_recognises_nothing_but_a_rendered_object(key: str) -> None:
    assert acs.parse_section_key(TENANT, key) is None


@pytest.mark.asyncio
async def test_a_page_keeps_only_rendered_objects_and_reports_the_continuation() -> None:
    client = MagicMock()
    stamp = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    client.list_objects_v2.return_value = {
        "Contents": [
            {"Key": KEY, "LastModified": stamp},
            {
                "Key": f"tenants/{TENANT}/artefacts/{ARTEFACT}/diagnostics/x.json",
                "LastModified": stamp,
            },
            {"Key": f"tenants/{TENANT}/artefacts/{ARTEFACT}/stray", "LastModified": stamp},
        ],
        "IsTruncated": True,
        "NextContinuationToken": "tok-2",
    }
    page = await _store(client).rendered_page(TENANT, "tok-1", 500)
    assert [(o.key, o.section_id, o.version_no, o.last_modified) for o in page.objects] == [
        (KEY, SECTION, 3, stamp)
    ]
    assert page.next_token == "tok-2"
    client.list_objects_v2.assert_called_once_with(
        Bucket="bkt",
        Prefix=f"tenants/{TENANT}/artefacts/",  # the tenant's own, never a wider prefix
        MaxKeys=500,
        ContinuationToken="tok-1",
    )


@pytest.mark.asyncio
async def test_the_last_page_has_no_token_and_a_naive_timestamp_is_taken_as_utc() -> None:
    client = MagicMock()
    client.list_objects_v2.return_value = {
        "Contents": [{"Key": KEY, "LastModified": datetime(2026, 11, 1, 12, 0)}],
        "IsTruncated": False,
        "NextContinuationToken": "stale",
    }
    page = await _store(client).rendered_page(TENANT, None, 10)
    assert page.next_token is None and page.objects[0].last_modified.tzinfo is UTC
    assert "ContinuationToken" not in client.list_objects_v2.call_args.kwargs
    client.list_objects_v2.return_value = {}  # an empty prefix
    assert (await _store(client).rendered_page(TENANT, None, 10)).objects == []


@pytest.mark.asyncio
async def test_tenants_are_the_uuid_prefixes_and_nothing_else() -> None:
    client = MagicMock()
    client.get_paginator.return_value.paginate.return_value = [
        {"CommonPrefixes": [{"Prefix": f"tenants/{TENANT}/"}, {"Prefix": "tenants/not-a-tenant/"}]},
        {"CommonPrefixes": [{"Prefix": f"tenants/{OTHER_TENANT}/"}]},
        {},
    ]
    assert await _store(client).tenants() == [TENANT, OTHER_TENANT]
    client.get_paginator.return_value.paginate.assert_called_once_with(
        Bucket="bkt", Prefix="tenants/", Delimiter="/"
    )


@pytest.mark.asyncio
async def test_delete_rendered_refuses_a_key_that_is_not_a_rendered_object_of_the_tenant() -> None:
    client = MagicMock()
    for bad in (
        f"tenants/{TENANT}/artefacts/{ARTEFACT}/diagnostics/x.json",
        f"tenants/{OTHER_TENANT}/artefacts/{ARTEFACT}/sections/{SECTION}/v1.md",
    ):
        with pytest.raises(ValueError):
            await _store(client).delete_rendered(TENANT, [KEY, bad])  # one bad key spoils the batch
    client.delete_objects.assert_not_called()  # nothing was deleted, the good key included


@pytest.mark.asyncio
async def test_delete_rendered_deletes_in_batches_of_a_thousand() -> None:
    client = MagicMock()
    keys = [acs.section_version_key(TENANT, ARTEFACT, uuid4(), 1) for _ in range(2500)]
    assert await _store(client).delete_rendered(TENANT, keys) == 2500
    sizes = [len(c.kwargs["Delete"]["Objects"]) for c in client.delete_objects.call_args_list]
    assert sizes == [1000, 1000, 500]


@pytest.mark.asyncio
async def test_a_failed_delete_in_quiet_mode_is_not_counted_as_deleted() -> None:
    client = MagicMock()
    client.delete_objects.return_value = {"Errors": [{"Key": KEY, "Code": "AccessDenied"}]}
    other = acs.section_version_key(TENANT, ARTEFACT, uuid4(), 1)
    assert await _store(client).delete_rendered(TENANT, [KEY, other]) == 1
