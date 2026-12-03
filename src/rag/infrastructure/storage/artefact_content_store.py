"""S3 adapter for section text (LLD 4.1): tenant-prefixed keys, KMS context has ``tenant_id``."""

from __future__ import annotations

import asyncio
import base64
import json
import re
from datetime import UTC
from typing import Any
from uuid import UUID

import boto3  # type: ignore[import-untyped]
from botocore.config import Config  # type: ignore[import-untyped]
from botocore.exceptions import (  # type: ignore[import-untyped]
    BotoCoreError,
    ClientError,
)
from fastapicommon.logging import get_logger

from rag.application.sweeps.sweeps import RenderedObject, RenderedPage
from rag.domain.shared.errors import DomainError, ErrorCode

log = get_logger(__name__)

_DELETE_BATCH = 1000
# A hung S3 held the request until REQUEST_TIMEOUT. botocore's max_attempts counts retries, so
# 3 attempts x (2 s + 5 s) = 21 s worst case (18 s measured with a paused floci), under it.
_BOUNDS = Config(connect_timeout=2, read_timeout=5, retries={"max_attempts": 2, "mode": "standard"})


def tenant_prefix(tenant_id: UUID) -> str:
    """Every object of a tenant lives under this prefix."""
    return f"tenants/{tenant_id}/"


def artefact_prefix(tenant_id: UUID, artefact_id: UUID) -> str:
    """Every object of one artefact (ART-9 deletes by this prefix)."""
    return f"{tenant_prefix(tenant_id)}artefacts/{artefact_id}/"


def section_version_key(
    tenant_id: UUID, artefact_id: UUID, section_id: UUID, version_no: int
) -> str:
    """The ``content_ref`` an activity writes for a section version."""
    return f"{artefact_prefix(tenant_id, artefact_id)}sections/{section_id}/v{version_no}.md"


_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_SECTION_KEY = re.compile(
    rf"^artefacts/(?P<artefact>{_UUID})/sections/(?P<section>{_UUID})/v(?P<version>[1-9][0-9]*)\.md$"
)


def parse_section_key(tenant_id: UUID, key: str) -> tuple[UUID, UUID, int] | None:
    """``(artefact_id, section_id, version_no)`` of a key ``section_version_key`` could have made.

    ``None`` for anything else under the tenant's prefix (a diagnostic, a stray object, a key of
    another tenant): the orphan sweep must never take such an object for a rendered one.
    """
    prefix = tenant_prefix(tenant_id)
    if not key.startswith(prefix):
        return None
    m = _SECTION_KEY.fullmatch(key[len(prefix) :])  # fullmatch: `$` would admit a trailing newline
    if m is None:
        return None
    return UUID(m["artefact"]), UUID(m["section"]), int(m["version"])


def _unavailable() -> DomainError:
    return DomainError(
        ErrorCode.ARTEFACT_CONTENT_UNAVAILABLE, "The section content is unavailable."
    )


class S3ArtefactContentStore:
    """``ArtefactContentStore`` over boto3 (sync client, run in a worker thread)."""

    def __init__(
        self,
        bucket: str,
        *,
        region: str | None = None,
        endpoint_url: str | None = None,
        kms_key_id: str | None = None,
        client: Any = None,
    ) -> None:
        self._bucket = bucket
        self._kms_key_id = kms_key_id or None
        self._s3 = client or boto3.client(
            "s3",
            region_name=region or None,
            endpoint_url=endpoint_url or None,
            config=_BOUNDS,
        )

    def section_key(
        self, tenant_id: UUID, artefact_id: UUID, section_id: UUID, version_no: int
    ) -> str:
        """The ``content_ref`` of a section version (``ArtefactContentStore`` port)."""
        return section_version_key(tenant_id, artefact_id, section_id, version_no)

    def diagnostic_key(self, tenant_id: UUID, artefact_id: UUID, name: str) -> str:
        """``<artefact prefix>diagnostics/<name>``: deleted with the artefact (ART-9)."""
        return f"{artefact_prefix(tenant_id, artefact_id)}diagnostics/{name}"

    async def get(self, tenant_id: UUID, content_ref: str) -> bytes:
        """Read ``content_ref``, refusing any key outside the tenant's prefix."""
        if not content_ref.startswith(tenant_prefix(tenant_id)):
            log.error("content_ref_outside_tenant_prefix")
            raise _unavailable()
        try:
            obj = await asyncio.to_thread(self._s3.get_object, Bucket=self._bucket, Key=content_ref)
            data: bytes = await asyncio.to_thread(obj["Body"].read)
        except (ClientError, BotoCoreError) as exc:
            log.error("artefact_content_read_failed", error=type(exc).__name__)
            raise _unavailable() from exc
        return data

    async def exists(self, tenant_id: UUID, content_ref: str) -> bool:
        """Whether the object is there (``head_object``): the restore check and sweeps reuse it.

        ``False`` only for a missing object; any other failure is ``ARTEFACT_CONTENT_UNAVAILABLE``
        (an outage is not an absence). A key outside the tenant's prefix is refused as ``get`` does.
        """
        if not content_ref.startswith(tenant_prefix(tenant_id)):
            log.error("content_ref_outside_tenant_prefix")
            raise _unavailable()
        try:
            await asyncio.to_thread(self._s3.head_object, Bucket=self._bucket, Key=content_ref)
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code")) in {"404", "NoSuchKey", "NotFound"}:
                return False
            log.error("artefact_content_head_failed", error=type(exc).__name__)
            raise _unavailable() from exc
        except BotoCoreError as exc:
            log.error("artefact_content_head_failed", error=type(exc).__name__)
            raise _unavailable() from exc
        return True

    async def probe(self, tenant_id: UUID) -> None:
        """Raise unless the tenant's prefix answers a one-key list: R-4's pre-dispatch check (#72).

        A list, not a head: it needs no object to exist, and it exercises the same ``ListBucket``
        grant the sweeps use on this prefix. Raises whatever boto raised; the caller maps it.
        """
        await asyncio.to_thread(
            self._s3.list_objects_v2,
            Bucket=self._bucket,
            Prefix=tenant_prefix(tenant_id),
            MaxKeys=1,
        )

    async def put(self, tenant_id: UUID, key: str, data: bytes) -> None:
        """Write under the tenant prefix, SSE-KMS with ``tenant_id`` in the encryption context."""
        if not key.startswith(tenant_prefix(tenant_id)):
            raise ValueError("key is outside the tenant prefix")
        extra: dict[str, str] = {}
        if self._kms_key_id:
            context = json.dumps({"tenant_id": str(tenant_id)}, separators=(",", ":"))
            extra = {
                "ServerSideEncryption": "aws:kms",
                "SSEKMSKeyId": self._kms_key_id,
                "SSEKMSEncryptionContext": base64.b64encode(context.encode()).decode(),
            }
        await asyncio.to_thread(
            self._s3.put_object, Bucket=self._bucket, Key=key, Body=data, **extra
        )

    async def delete_prefix(self, tenant_id: UUID, artefact_id: UUID | None = None) -> int:
        """Delete every object under the artefact's (or the tenant's) prefix."""
        prefix = (
            tenant_prefix(tenant_id)
            if artefact_id is None
            else artefact_prefix(tenant_id, artefact_id)
        )
        return await asyncio.to_thread(self._delete_prefix_sync, prefix)

    # --- the orphan-object sweep (§21.2): read and delete rendered objects only ----------------

    async def tenants(self) -> list[UUID]:
        """Tenants with a top-level prefix in the bucket."""
        return await asyncio.to_thread(self._tenants_sync)

    def _tenants_sync(self) -> list[UUID]:
        found: list[UUID] = []
        pages = self._s3.get_paginator("list_objects_v2").paginate(
            Bucket=self._bucket, Prefix="tenants/", Delimiter="/"
        )
        for page in pages:
            for p in page.get("CommonPrefixes", []):
                try:
                    found.append(UUID(p["Prefix"][len("tenants/") :].rstrip("/")))
                except ValueError:
                    continue  # not a tenant's prefix: none of this service's business
        return found

    async def rendered_page(self, tenant_id: UUID, token: str | None, limit: int) -> RenderedPage:
        """One page of the tenant's objects; only the rendered ones are returned."""
        return await asyncio.to_thread(self._rendered_page_sync, tenant_id, token, limit)

    def _rendered_page_sync(self, tenant_id: UUID, token: str | None, limit: int) -> RenderedPage:
        args: dict[str, Any] = {
            "Bucket": self._bucket,
            "Prefix": f"{tenant_prefix(tenant_id)}artefacts/",
            "MaxKeys": limit,
        }
        if token:
            args["ContinuationToken"] = token
        response = self._s3.list_objects_v2(**args)
        objects: list[RenderedObject] = []
        for o in response.get("Contents", []):
            parsed = parse_section_key(tenant_id, o["Key"])
            if parsed is None:
                continue
            _, section_id, version_no = parsed
            stamp = o["LastModified"]
            objects.append(
                RenderedObject(
                    o["Key"],
                    section_id,
                    version_no,
                    stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC),
                )
            )
        more = response.get("NextContinuationToken") if response.get("IsTruncated") else None
        return RenderedPage(objects, more)

    async def delete_rendered(self, tenant_id: UUID, keys: list[str]) -> int:
        """Delete rendered objects of this tenant; any other key is refused, not skipped."""
        for key in keys:
            if parse_section_key(tenant_id, key) is None:
                raise ValueError("not a rendered object of this tenant")
        return await asyncio.to_thread(self._delete_keys_sync, keys)

    def _delete_keys_sync(self, keys: list[str]) -> int:
        deleted = 0
        for start in range(0, len(keys), _DELETE_BATCH):
            batch = [{"Key": k} for k in keys[start : start + _DELETE_BATCH]]
            response = self._s3.delete_objects(
                Bucket=self._bucket, Delete={"Objects": batch, "Quiet": True}
            )
            failed = len(response.get("Errors", ())) if isinstance(response, dict) else 0
            if failed:  # Quiet mode reports failures in the body, not as an exception
                log.warning("rendered_object_delete_failed", objects=failed)
            deleted += len(batch) - failed
        return deleted

    def _delete_prefix_sync(self, prefix: str) -> int:
        deleted = 0
        pages = self._s3.get_paginator("list_objects_v2").paginate(
            Bucket=self._bucket, Prefix=prefix
        )
        for page in pages:
            keys = [{"Key": o["Key"]} for o in page.get("Contents", [])]
            for start in range(0, len(keys), _DELETE_BATCH):
                batch = keys[start : start + _DELETE_BATCH]
                response = self._s3.delete_objects(
                    Bucket=self._bucket, Delete={"Objects": batch, "Quiet": True}
                )
                errors = response.get("Errors", ()) if isinstance(response, dict) else ()
                if errors:  # Quiet mode reports per-key failures in the body, not as an exception
                    log.warning("prefix_object_delete_failed", objects=len(errors))
                    raise _unavailable()
                deleted += len(batch)
        return deleted
