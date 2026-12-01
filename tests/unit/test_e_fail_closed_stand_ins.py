"""The fail-closed stand-ins and the system clock: they must refuse, never default open."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from rag.application.generation.clock import SystemClock
from rag.application.shared.scope import ScopeTarget
from rag.domain.corpus.collection import Collection
from rag.domain.shared.enums import GrantLevel
from rag.domain.shared.errors import DomainError, ErrorCode
from rag.domain.shared.identity import RequestIdentity
from rag.infrastructure.corpus_placeholders import FailClosedScopeResolver, UnavailablePointCounter
from rag.infrastructure.unwired_scope import UnwiredScopeAuthorizer

WHO = RequestIdentity(uuid4(), uuid4(), frozenset({"member"}))


def test_the_system_clock_is_timezone_aware_utc() -> None:
    now = SystemClock().now()
    assert now.tzinfo is UTC and abs((datetime.now(UTC) - now).total_seconds()) < 5


async def test_the_fail_closed_resolver_sees_no_collection_even_when_one_is_named() -> None:
    resolver = FailClosedScopeResolver()
    assert await resolver.visible_collection_ids(WHO) == ()
    assert await resolver.visible_collection_ids(WHO, only=uuid4()) == ()


async def test_the_unavailable_point_counter_is_503_never_a_guessed_count() -> None:
    source = Collection.create(tenant_id=WHO.tenant_id, tender_id=uuid4(), restricted=False)
    with pytest.raises(DomainError) as info:
        await UnavailablePointCounter().count_tender_points(source)
    assert info.value.code is ErrorCode.SCOPE_STORE_UNAVAILABLE


@pytest.mark.parametrize("level", list(GrantLevel))
async def test_the_unwired_authorizer_refuses_every_level(level: GrantLevel) -> None:
    with pytest.raises(DomainError) as info:
        await UnwiredScopeAuthorizer().require_level(WHO, ScopeTarget(tender_id=uuid4()), level)
    assert info.value.code is ErrorCode.SCOPE_STORE_UNAVAILABLE
