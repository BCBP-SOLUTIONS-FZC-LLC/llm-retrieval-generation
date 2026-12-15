"""Scope token guards: unknown type, empty scope, tampered or unreadable cache."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from tests.support_scope import TENANT, principal, resolver, row

from rag.corpusscope import Level, ScopeError, ScopeRequest, ScopeToken
from rag.corpusscope.errors import FilterError
from rag.corpusscope.token import PLATFORM, REFERENCE, ScopedCollection


def _collection(kind: str) -> ScopedCollection:
    return ScopedCollection(
        uuid4(), kind, Level.SEARCH, Decimal("1"), "phys", "shard", PLATFORM, REFERENCE, 1, 0
    )


def test_a_collection_of_an_unknown_type_is_refused() -> None:
    with pytest.raises(FilterError):
        _collection("archive")


def test_a_token_with_no_collections_is_refused() -> None:
    now = datetime.now(UTC)
    with pytest.raises(ScopeError, match="at least one collection"):
        ScopeToken.create(
            tenant_id=TENANT,
            principal_id=None,
            collections=(),
            level=Level.SEARCH,
            clamped=False,
            resolved_at=now,
            expires_at=now + timedelta(minutes=5),
        )


async def _cached_form() -> dict[str, object]:
    r, _ = resolver([row("tender")])
    return json.loads((await r.resolve(principal("member"), ScopeRequest())).to_json())


async def test_a_cached_token_that_is_missing_a_field_is_unreadable() -> None:
    doc = await _cached_form()
    del doc["level"]
    with pytest.raises(ScopeError, match="unreadable"):
        ScopeToken.from_json(json.dumps(doc))


async def test_a_cached_token_whose_hash_does_not_match_is_refused() -> None:
    doc = await _cached_form()
    doc["hash"] = "0" * 64
    with pytest.raises(ScopeError, match="hash check"):
        ScopeToken.from_json(json.dumps(doc))


async def test_a_cached_token_with_a_changed_collection_fails_the_hash() -> None:
    doc = await _cached_form()
    collections = doc["collections"]
    assert isinstance(collections, list)
    collections[0]["generation"] = (collections[0]["generation"] or 0) + 1
    with pytest.raises(ScopeError):
        ScopeToken.from_json(json.dumps(doc))
