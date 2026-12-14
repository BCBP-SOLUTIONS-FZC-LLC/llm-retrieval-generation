"""PgLexicalSearch without a database: blank query, no token, a narrowed scope, a failing store."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from tests.support_scope import principal, resolver, row

from rag.application.retrieval.ports import SearchHalfError
from rag.corpusscope import ScopeRequest
from rag.domain.retrieval.plan import StructuralFilters
from rag.infrastructure.resilience import CircuitBreaker
from rag.infrastructure.retrieval.lexical import PgLexicalSearch
from rag.infrastructure.scope.adapter import to_resolved


class _Tx:
    """A runner whose handle records the statement and arguments, or fails."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error, self.calls = error, []

    async def run_in_tx(self, fn: Any, *, read_only: bool = False) -> Any:
        if self.error:
            raise self.error
        outer = self

        class Handle:
            async def fetch(self, sql: str, *args: Any) -> list[Any]:
                outer.calls.append((sql, args))
                return []

        return await fn(Handle())


async def _scope(*rows: Any) -> Any:
    r, _ = resolver(list(rows))
    return to_resolved(await r.resolve(principal("member"), ScopeRequest()))


def _search(tx: _Tx) -> PgLexicalSearch:
    return PgLexicalSearch(tx, "document_chunks", CircuitBreaker())  # type: ignore[arg-type]


async def test_a_blank_query_finds_nothing_and_asks_no_question() -> None:
    tx = _Tx()
    found = await _search(tx).search(
        await _scope(row("tender")), "   ", limit=5, filters=StructuralFilters()
    )
    assert found == [] and tx.calls == []


async def test_a_scope_without_a_token_cannot_search() -> None:
    scope = replace(await _scope(row("tender")), handle=None)
    with pytest.raises(SearchHalfError, match="no token"):
        await _search(_Tx()).search(scope, "bolt", limit=5, filters=StructuralFilters())


async def test_a_scope_whose_collections_are_not_in_its_token_finds_nothing() -> None:
    other = (await _scope(row("tender"))).handle
    scope = replace(await _scope(row("tender")), handle=other)
    tx = _Tx()
    assert await _search(tx).search(scope, "bolt", limit=5, filters=StructuralFilters()) == []
    assert tx.calls == []


async def test_the_filters_are_passed_in_order_before_the_limit() -> None:
    tx = _Tx()
    ids = (uuid4(), uuid4())
    await _search(tx).search(
        await _scope(row("tender")),
        "bolt",
        limit=7,
        filters=StructuralFilters(document_roles=("spec",), language="en-GB", document_ids=ids),
    )
    ((_, args),) = tx.calls
    assert args[-4:] == (["spec"], "en", list(ids), 7)


async def test_a_failing_store_is_a_search_half_error() -> None:
    with pytest.raises(SearchHalfError, match="lexical search failed"):
        await _search(_Tx(RuntimeError("db down"))).search(
            await _scope(row("tender")), "bolt", limit=5, filters=StructuralFilters()
        )
