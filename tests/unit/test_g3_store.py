"""G3: the S3 store's ``exists`` (head_object) and ``probe`` (prefix list), over a fake client."""

from __future__ import annotations

from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError

from rag.domain.shared.errors import DomainError, ErrorCode
from rag.infrastructure.storage import artefact_content_store as acs

TENANT = uuid4()


def _store(client: MagicMock) -> acs.S3ArtefactContentStore:
    return acs.S3ArtefactContentStore("bkt", client=client)


def _err(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code}}, "HeadObject")


async def test_exists_is_true_when_head_object_answers() -> None:
    c = MagicMock()
    key = acs.tenant_prefix(TENANT) + "a"
    assert await _store(c).exists(TENANT, key) is True
    c.head_object.assert_called_once_with(Bucket="bkt", Key=key)


@pytest.mark.parametrize("code", ["404", "NoSuchKey", "NotFound"])
async def test_exists_is_false_for_a_missing_object(code: str) -> None:
    c = MagicMock()
    c.head_object.side_effect = _err(code)
    assert await _store(c).exists(TENANT, acs.tenant_prefix(TENANT) + "a") is False


async def test_exists_raises_unavailable_on_any_other_failure_and_refuses_foreign_keys() -> None:
    c = MagicMock()
    c.head_object.side_effect = _err("403")
    with pytest.raises(DomainError) as e:
        await _store(c).exists(TENANT, acs.tenant_prefix(TENANT) + "a")
    assert e.value.code is ErrorCode.ARTEFACT_CONTENT_UNAVAILABLE
    c2 = MagicMock()
    with pytest.raises(DomainError):
        await _store(c2).exists(TENANT, f"tenants/{uuid4()}/a")
    c2.head_object.assert_not_called()


async def test_probe_lists_one_key_under_the_tenant_prefix_and_propagates_failure() -> None:
    c = MagicMock()
    await _store(c).probe(TENANT)
    c.list_objects_v2.assert_called_once_with(
        Bucket="bkt", Prefix=acs.tenant_prefix(TENANT), MaxKeys=1
    )
    c.list_objects_v2.side_effect = _err("AccessDenied")
    with pytest.raises(ClientError):
        await _store(c).probe(TENANT)
