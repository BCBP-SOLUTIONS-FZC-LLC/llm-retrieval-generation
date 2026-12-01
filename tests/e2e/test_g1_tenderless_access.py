"""#102 end to end: a SECOND USER of the same tenant, over the real app and a real RLS Postgres.

The artefact reads run the production routes, use cases, pools and SQL. Only the scope resolver is
scripted per user (grants are IAM's and Ingestion's, not this test's subject).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from uuid import UUID, uuid4

import asyncpg
import pytest

from rag.application.shared.scope import ScopeTarget
from rag.domain.shared.enums import GrantLevel
from rag.domain.shared.errors import DomainError, ErrorCode
from rag.domain.shared.identity import RequestIdentity
from rag.presentation.generation_dependencies import build_generation_services, get_generation
from tests.e2e.conftest import TENANT_A, TENANT_B, USER, Stack, identity
from tests.repository import seed
from tests.support_generation import FakeStore

pytestmark = pytest.mark.e2e

SECOND_USER = UUID("0a3f0000-0000-7000-8000-0000000000c2")
ROUTES = ["", "/versions", "/sections", "/render?version_no=1&format=pdf"]


class UserScope:
    """Grants per user; an empty grant set is an empty scope; ``down`` is a store outage."""

    def __init__(self) -> None:
        self.grants: dict[UUID, set[UUID]] = {}
        self.down = False
        self.seen: list[ScopeTarget] = []

    async def require_level(
        self, identity: RequestIdentity, target: ScopeTarget, level: GrantLevel
    ) -> None:
        self.seen.append(target)
        if self.down:
            raise DomainError(ErrorCode.SCOPE_STORE_UNAVAILABLE)
        granted = self.grants.get(identity.principal_id or UUID(int=0), set())
        if not granted or not set(target.collection_ids) <= granted:
            raise DomainError(ErrorCode.COLLECTION_NOT_FOUND)


def seed_answer(stack: Stack, tenant: UUID, *, with_set: bool = True) -> tuple[UUID, UUID]:
    """A tender-less answer created by ``USER``; returns (artefact id, its chunk collection)."""

    async def run() -> tuple[UUID, UUID]:
        c = await asyncpg.connect(stack.admin_dsns["generation"])
        try:
            if with_set:
                g = await seed.graph(c, tenant, None, kind="answer")
                return g.artefact, g.collection
            art: UUID = await c.fetchval(
                "INSERT INTO artefacts (tenant_id, tender_id, kind, capability, created_by, status)"
                " VALUES ($1, NULL, 'answer', 'technical_proposal', $2, 'pending') RETURNING id",
                tenant,
                seed.USER,
            )
            return art, uuid4()
        finally:
            await c.close()

    return asyncio.run(run())


@pytest.fixture
def wired(make_stack: Callable[..., Stack]) -> tuple[Stack, UserScope]:
    stack = make_stack()
    scope = UserScope()
    container = stack.app.state.container
    services = build_generation_services(
        container.settings, container.generation_tx, scope=scope, store=FakeStore()
    )
    stack.app.dependency_overrides[get_generation] = lambda: services
    return stack, scope


def get(stack: Stack, aid: UUID, suffix: str, user: UUID, tenant: UUID = TENANT_A) -> int:
    return stack.client.get(
        f"/api/v1/artefacts/{aid}{suffix}", headers=identity(tenant, "member", user=user)
    ).status_code


@pytest.mark.parametrize("suffix", ROUTES)
def test_a_second_user_without_the_collections_gets_404_and_one_with_them_gets_the_answer(
    wired: tuple[Stack, UserScope], suffix: str
) -> None:
    stack, scope = wired
    aid, coll = seed_answer(stack, TENANT_A)
    scope.grants = {USER: {coll}, SECOND_USER: {uuid4()}}  # the colleague holds other documents
    ok = 503 if "render" in suffix else 200  # A-8 is the reserved renderer 503 after the checks
    assert get(stack, aid, suffix, USER) == ok
    assert get(stack, aid, suffix, SECOND_USER) == 404
    scope.grants[SECOND_USER] = {coll}  # IAM now entitles the colleague
    assert get(stack, aid, suffix, SECOND_USER) == ok


def test_the_creator_who_lost_the_collections_is_404_too(wired: tuple[Stack, UserScope]) -> None:
    stack, scope = wired
    aid, coll = seed_answer(stack, TENANT_A)
    scope.grants = {USER: {coll}}
    assert get(stack, aid, "", USER) == 200
    scope.grants = {USER: {uuid4()}}  # revoked: there is no creator exemption (API-10)
    assert get(stack, aid, "", USER) == 404


def test_nothing_recorded_the_creator_alone_can_read(wired: tuple[Stack, UserScope]) -> None:
    stack, scope = wired
    aid, coll = seed_answer(stack, TENANT_A, with_set=False)
    scope.grants = {USER: {coll}, SECOND_USER: {coll}}
    assert get(stack, aid, "", SECOND_USER) == 404
    assert get(stack, aid, "", USER) == 200  # created_by is seed.USER, which is the e2e USER


def test_a_scope_store_outage_is_503_not_a_pass(wired: tuple[Stack, UserScope]) -> None:
    stack, scope = wired
    aid, coll = seed_answer(stack, TENANT_A)
    scope.grants, scope.down = {SECOND_USER: {coll}}, True
    assert get(stack, aid, "", SECOND_USER) == 503


def test_another_tenant_cannot_see_it_whatever_its_scope_says(
    wired: tuple[Stack, UserScope],
) -> None:
    stack, scope = wired
    aid, coll = seed_answer(stack, TENANT_A)
    scope.grants = {SECOND_USER: {coll}, USER: {coll}}  # a hostile scope that lists it
    assert get(stack, aid, "", SECOND_USER, TENANT_B) == 404  # RLS: the row is not there
    assert get(stack, aid, "", USER, TENANT_B) == 404
