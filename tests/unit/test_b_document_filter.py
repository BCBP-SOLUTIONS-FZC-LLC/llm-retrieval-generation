"""Row 15: R-4 ``document_ids`` narrow inside the store, on both halves, and only narrow."""

from __future__ import annotations

from uuid import uuid4

import pytest
from qdrant_client import models
from tests.support_scope import T0, principal, resolver, row

from rag.corpusscope import ScopeRequest, search_filter
from rag.domain.retrieval.plan import StructuralFilters
from rag.infrastructure.retrieval.lexical import build_sql

MANDATORY = {"tenant_id", "tender_id", "collection_id", "index_generation", "is_current"}


async def _token_and_row():  # type: ignore[no-untyped-def]
    c = row("tender", generation=4)
    r, _ = resolver([c])
    return await r.resolve(principal("member"), ScopeRequest()), c


def _terms(flt: models.Filter) -> dict[str, models.FieldCondition]:
    return {c.key: c for c in flt.must or [] if isinstance(c, models.FieldCondition)}


async def test_document_ids_only_add_a_term_and_every_mandatory_term_stays() -> None:
    token, c = await _token_and_row()
    d1, d2 = uuid4(), uuid4()
    plain = _terms(search_filter(token, c.id, now=T0))
    narrowed = _terms(search_filter(token, c.id, now=T0, document_ids=(d1, d2)))
    assert MANDATORY <= set(narrowed)
    for key in MANDATORY:  # none relaxed or replaced (SCOPE-2, RET-8)
        assert narrowed[key].match == plain[key].match
    match = narrowed["document_id"].match
    assert isinstance(match, models.MatchAny) and match.any == [str(d1), str(d2)]
    assert set(narrowed) == set(plain) | {"document_id"}


async def test_an_empty_document_ids_is_no_narrowing_and_adds_no_term() -> None:
    token, c = await _token_and_row()
    assert search_filter(token, c.id, now=T0, document_ids=()) == search_filter(token, c.id, now=T0)


def test_structural_filters_default_to_no_document_narrowing() -> None:
    assert StructuralFilters().document_ids == ()


@pytest.mark.parametrize("roles", [False, True])
@pytest.mark.parametrize("lang", [False, True])
def test_lexical_sql_with_documents_narrows_and_numbers_densely(roles: bool, lang: bool) -> None:
    sql = build_sql("document_chunks", with_roles=roles, with_language=lang, with_documents=True)
    n_doc = 6 + roles + lang
    assert f"c.document_id = ANY(${n_doc}::uuid[])" in sql
    assert f"LIMIT ${n_doc + 1}" in sql and f"${n_doc + 2}" not in sql
    for term in ("c.is_current", "c.tenant_id = s.tenant_id", "c.collection_id = s.collection_id"):
        assert term in sql
    assert "document_id = ANY" not in build_sql(
        "document_chunks", with_roles=roles, with_language=lang
    )
