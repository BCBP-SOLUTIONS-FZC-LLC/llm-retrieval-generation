"""The only Qdrant client calls of the platform (DEP-1). Each takes a token and a collection."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse

from rag.corpusscope.errors import PhysicalCollectionMissing
from rag.corpusscope.filters import _match, count_filter, search_filter
from rag.corpusscope.token import ScopeToken


@dataclass(frozen=True, slots=True)
class DenseHit:
    """One point returned by a dense search: its score and the payload fields §4.10 lists."""

    point_id: str
    score: float
    payload: dict[str, Any] = field(default_factory=dict)


class QdrantScopedReader:
    """Dense search and counts, every one behind a filter built from a ``ScopeToken``."""

    def __init__(self, client: AsyncQdrantClient) -> None:
        self._client = client

    @classmethod
    def connect(cls, url: str, api_key: str | None = None) -> QdrantScopedReader:
        """A reader over a new client (lazy: no I/O until the first call)."""
        return cls(AsyncQdrantClient(url=url, api_key=api_key, check_compatibility=False))

    async def aclose(self) -> None:
        """Close the client."""
        await self._client.close()

    async def dense_search(
        self,
        token: ScopeToken,
        collection_id: UUID,
        vector: list[float],
        limit: int,
        *,
        now: datetime,
        document_roles: tuple[str, ...] = (),
        language: str | None = None,
        document_ids: tuple[UUID, ...] = (),
    ) -> list[DenseHit]:
        """Top ``limit`` current points of one collection's active generation.

        ``document_ids`` only narrows (R-4's documents, LLD §5.7.4): one more term inside the
        mandatory compound; empty adds none.
        """
        c = token.collection(collection_id)
        flt = search_filter(
            token,
            collection_id,
            now=now,
            document_roles=document_roles,
            language=language,
            document_ids=document_ids,
        )
        try:
            response = await self._client.query_points(
                collection_name=c.physical_collection,
                query=vector,
                query_filter=flt,
                limit=limit,
                with_payload=True,
                shard_key_selector=c.shard_key,
            )
        except UnexpectedResponse as exc:
            if exc.status_code == 404:
                raise PhysicalCollectionMissing(c.id, c.type) from exc
            raise
        return [DenseHit(str(p.id), float(p.score), dict(p.payload or {})) for p in response.points]

    async def count(
        self,
        token: ScopeToken,
        collection_id: UUID,
        *,
        now: datetime,
        entity_type: str | None = None,
        document_role: str | None = None,
    ) -> int:
        """Exact count of current points matching the type or role (§6.9, RET-8)."""
        c = token.collection(collection_id)
        flt = count_filter(
            token, collection_id, now=now, entity_type=entity_type, document_role=document_role
        )
        try:
            result = await self._client.count(
                collection_name=c.physical_collection,
                count_filter=flt,
                exact=True,
                shard_key_selector=c.shard_key,
            )
        except UnexpectedResponse as exc:
            if exc.status_code == 404:
                raise PhysicalCollectionMissing(c.id, c.type) from exc
            raise
        return int(result.count)

    async def count_generation(
        self,
        physical_collection: str,
        shard_key: str,
        tenant_id: UUID,
        collection_id: UUID,
        index_generation: int,
    ) -> int:
        """Exact count of current points of one collection's one generation (§4.10, RET-8).

        For the restore check, which holds a collection row and no token. The compound is the
        mandatory one minus ``tender_id`` (the row's caller does not pass it) plus ``is_current``;
        ``tenant_id`` and ``collection_id`` keep it from counting another tenant's points that
        share the shard.
        """
        flt = models.Filter(
            must=[
                _match("tenant_id", str(tenant_id)),
                _match("collection_id", str(collection_id)),
                _match("index_generation", index_generation),
                _match("is_current", True),
            ]
        )
        try:
            result = await self._client.count(
                collection_name=physical_collection,
                count_filter=flt,
                exact=True,
                shard_key_selector=shard_key,
            )
        except UnexpectedResponse as exc:
            if exc.status_code == 404:
                raise PhysicalCollectionMissing(collection_id, "unknown") from exc
            raise
        return int(result.count)
