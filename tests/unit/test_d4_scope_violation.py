"""LLMScopeResolutionRaise input: the SCOPE-1 hole guards call the hook; a data state does not."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from uuid import uuid4

import pytest
from tests.support_scope import T0, principal, resolver, row

from rag.corpusscope import FilterError, ScopeRequest, search_filter
from rag.corpusscope.filters import mandatory_conditions, set_violation_hook
from rag.infrastructure.observability.metrics import METRIC_NAMES


@pytest.fixture
def seen() -> Iterator[list[str]]:
    calls: list[str] = []
    set_violation_hook(calls.append)
    yield calls
    set_violation_hook(None)


async def _token(generation: int | None = 4):  # type: ignore[no-untyped-def]
    c = row("tender", generation=generation)
    r, _ = resolver([c])
    return c, await r.resolve(principal("member"), ScopeRequest())


async def test_a_non_token_calls_the_hook_in_both_guards(seen: list[str]) -> None:
    c, token = await _token()
    scoped = token.collection(c.id)
    with pytest.raises(TypeError):
        mandatory_conditions("not a token", scoped)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        search_filter("not a token", c.id, now=T0)  # type: ignore[arg-type]
    assert seen == ["not_a_token", "not_a_token"]


async def test_a_collection_that_is_not_the_tokens_calls_the_hook(seen: list[str]) -> None:
    c, token = await _token()
    foreign = replace(token.collection(c.id), index_generation=99)
    with pytest.raises(FilterError, match="not the token's"):
        mandatory_conditions(token, foreign)
    assert seen == ["foreign_collection"]


async def test_no_active_generation_is_a_data_state_and_does_not_call_the_hook(
    seen: list[str],
) -> None:
    c, token = await _token(generation=None)
    with pytest.raises(FilterError, match="no active index generation"):
        search_filter(token, c.id, now=T0)
    assert seen == []


async def test_a_clean_filter_does_not_call_the_hook(seen: list[str]) -> None:
    c, token = await _token()
    search_filter(token, c.id, now=T0)
    assert seen == []
    assert uuid4() != c.id


def test_the_counter_is_registered() -> None:
    assert "scope_violation_total" in METRIC_NAMES["counter"]
