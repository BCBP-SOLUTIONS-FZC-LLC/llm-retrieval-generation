"""ISO-19 (rev 2.179), end to end: a second member of the tenant, without the grants on the
collections a tender-less answer was built from, gets 404 on A-1 to A-9 and W-2 to W-7, and a
write route writes nothing (ART-10).

Extends ``test_g1_tenderless_access`` (A-1, A-2, A-4, A-8 reads): this file adds A-3, A-5 to A-7,
A-9 and W-2 to W-7. Real app, real RLS Postgres; only the scope resolver is scripted per user.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest

from rag.application.retrieval.record import RecordRetrievalSet
from rag.infrastructure.persistence.generation.probes import CorpusTenderGate
from rag.infrastructure.persistence.generation.repositories import (
    PgQueryRefinementRepository,
    PgRetrievalSetRepository,
)
from rag.presentation.generate_dependencies import build_generate_services
from rag.presentation.generation_dependencies import build_generation_services, get_generation
from rag.presentation.retrieval_dependencies import RetrievalServices
from rag.presentation.workflows_dependencies import build_workflow_services, get_workflows
from tests.e2e.conftest import TENANT_A, TENANT_B, Stack, identity
from tests.e2e.test_g1_tenderless_access import SECOND_USER, UserScope
from tests.repository import seed
from tests.support_generate import Store, StreamGateway
from tests.support_retrieval import FakeScopeProvider, Rig
from tests.support_workflows import Directory, FakeWorkflows

pytestmark = pytest.mark.e2e

OWNER = seed.USER
TABLES = (
    "artefacts",
    "artefact_versions",
    "artefact_sections",
    "artefact_section_versions",
    "generation_runs",
    "fact_conflicts",
    "document_facts",
    "instruction_refinements",
    "artefact_audit_chain",
    "outbox_events",
)


def wire_all(stack: Stack, scope: UserScope) -> tuple[FakeWorkflows, Store]:
    """Production services over the real pools; the scope, store, Gateway and engine scripted."""
    c = stack.app.state.container
    store, client, gw = Store(), FakeWorkflows(), StreamGateway()
    rig = Rig(gateway=gw)  # fake retrieval backends: Qdrant, lexical index, Gateway, Tender
    retrieval = RetrievalServices(
        search=None,  # type: ignore[arg-type]
        classify=None,  # type: ignore[arg-type]
        required_input=None,  # type: ignore[arg-type]
        pipeline=rig.pipeline,
        recorder=RecordRetrievalSet(
            c.generation_tx,
            PgRetrievalSetRepository(),
            PgQueryRefinementRepository(),
            principal_hash_salt=c.settings.principal_hash_salt,
        ),
        gateway=gw,
        tokens=gw,
        packs=rig.packs,
        _closers=(),  # type: ignore[arg-type]
    )
    generate = build_generate_services(
        c.settings,
        c.generation_tx,
        c.corpus_tx,
        retrieval,
        SimpleNamespace(adapter=FakeScopeProvider(), cache=None),  # type: ignore[arg-type]
        store,
    )
    workflows = build_workflow_services(
        c.settings, c.generation_tx, generate, retrieval, scope, store,
        CorpusTenderGate(c.corpus_tx), client=client, directory=Directory(),
    )  # fmt: skip
    generation = build_generation_services(c.settings, c.generation_tx, scope=scope, store=store)
    stack.app.dependency_overrides[get_generation] = lambda: generation
    stack.app.dependency_overrides[get_workflows] = lambda: workflows
    return client, store


@pytest.fixture
def wired(make_stack: Callable[..., Stack]) -> tuple[Stack, UserScope, FakeWorkflows, Store]:
    stack = make_stack()
    scope = UserScope()
    client, store = wire_all(stack, scope)
    return stack, scope, client, store


def seed_world(stack: Stack, tenant: UUID = TENANT_A) -> dict[str, Any]:
    """A tender-less answer with its run, retrieval set, section, version and a fact conflict."""

    async def run() -> dict[str, Any]:
        c = await asyncpg.connect(stack.admin_dsns["generation"])
        try:
            g = await seed.graph(c, tenant, None, kind="answer")
            conflict = await seed.facts_and_refinements(c, g)
            return {"g": g, "conflict": conflict}
        finally:
            await c.close()

    return asyncio.run(run())


def request(stack: Stack, w: dict[str, Any], route: str, user: Any, tenant: UUID = TENANT_A) -> Any:
    """One call to ``route`` of the seeded world as ``user``."""
    g = w["g"]
    a, r = f"/api/v1/artefacts/{g.artefact}", f"/api/v1/generations/{g.run}"
    method, path, body = {
        "A-3": ("GET", f"{a}/versions/1", None),
        "A-5": ("POST", f"{a}/regenerate", {"base_version_id": str(g.version)}),
        "A-6": (
            "POST",
            f"{a}/sections/{g.section}/regenerate",
            {"base_version_id": str(g.version)},
        ),
        "A-7": (
            "POST",
            f"{a}/sections/{g.section}/fact-conflict-resolution",
            {"conflict_id": str(w["conflict"]), "resolution": "dismiss"},
        ),
        "A-9": ("GET", f"{a}/sections/{g.section}/versions/1/content", None),
        "W-2": ("GET", r, None),
        "W-3": ("POST", f"{r}/outline/approve", {"outline_version": 1}),
        "W-4": ("POST", f"{r}/outline", {"outline_version": 1, "sections": []}),
        "W-5": ("POST", f"{r}/cancel", {}),
        "W-7": ("POST", f"{r}/resume", {}),
    }[route]
    headers = {**identity(tenant, "member", user=user), "x-plan": "pro"}
    return stack.client.request(method, path, json=body, headers=headers)


# route -> what the entitled creator gets: a positive control that is not a 404 of the same kind.
# A-7 is a short-form artefact (REGEN-4): there are no conflicts to resolve, so the control is
# FACT_CONFLICT_NOT_FOUND, a different code from the ARTEFACT_NOT_FOUND the stranger gets.
GRANTED = {
    "A-3": (200, None),
    "A-5": (202, None),
    "A-6": (200, None),  # an SSE stream
    "A-7": (404, "FACT_CONFLICT_NOT_FOUND"),
    "A-9": (200, None),
    "W-2": (200, None),
    "W-3": (409, "WORKFLOW_STATE_CONFLICT"),
    "W-4": (409, "WORKFLOW_STATE_CONFLICT"),
    "W-5": (409, "WORKFLOW_STATE_CONFLICT"),
    "W-7": (409, "WORKFLOW_STATE_CONFLICT"),
}
WRITES = ("A-5", "A-6", "A-7", "W-3", "W-4", "W-5", "W-7")


def code(response: Any) -> str | None:
    """The problem's ``errorCode``; ``None`` for a success (an SSE stream is not JSON)."""
    if response.headers["content-type"].startswith("application/problem+json"):
        return str(response.json()["errorCode"])
    return None


def counts(stack: Stack) -> dict[str, int]:
    out = {
        t: stack.sql("generation", f"SELECT count(*) AS n FROM {t}")[0]["n"] for t in TABLES[:-1]
    }
    out["outbox_events"] = stack.sql("generation", "SELECT count(*) AS n FROM outbox_events")[0][
        "n"
    ]
    return out


@pytest.mark.parametrize("route", list(GRANTED))
def test_iso19_a_second_member_without_the_grants_gets_404_and_the_creator_does_not(
    wired: tuple[Stack, UserScope, FakeWorkflows, Store], route: str
) -> None:
    stack, scope, _, store = wired
    w = seed_world(stack)
    g = w["g"]
    store.objects[f"tenants/{g.tenant}/artefacts/{g.artefact}/sections/{g.section}/v1.md"] = (
        g.content
    )
    scope.grants = {OWNER: {g.collection}, SECOND_USER: {uuid4()}}  # the colleague: other documents

    stranger = request(stack, w, route, SECOND_USER)
    assert stranger.status_code == 404 and code(stranger) == "ARTEFACT_NOT_FOUND"

    status, expected = GRANTED[route]
    owner = request(stack, w, route, OWNER)
    if status is not None:
        assert owner.status_code == status
    assert code(owner) != "ARTEFACT_NOT_FOUND"
    if expected is not None:
        assert code(owner) == expected

    # IAM now entitles the colleague, on a fresh answer (the creator's write moved the first)
    w2 = seed_world(stack)
    scope.grants[SECOND_USER] = {w2["g"].collection}
    assert code(request(stack, w2, route, SECOND_USER)) != "ARTEFACT_NOT_FOUND"


def test_iso19_a_write_route_refused_for_the_stranger_writes_nothing(
    wired: tuple[Stack, UserScope, FakeWorkflows, Store],
) -> None:
    stack, scope, client, _ = wired
    w = seed_world(stack)
    g = w["g"]
    scope.grants = {OWNER: {g.collection}, SECOND_USER: {uuid4()}}
    before = counts(stack)
    for route in WRITES:
        assert request(stack, w, route, SECOND_USER).status_code == 404, route
    assert counts(stack) == before  # no row in any generation table, no outbox event, no audit
    assert client.starts == [] and client.signals == []  # and the engine was never touched
    run = stack.sql("generation", "SELECT status FROM generation_runs")[0]
    assert run["status"] == "pending"  # a refused stranger cannot end somebody else's run


def test_iso19_another_tenant_gets_404_on_every_route_whatever_its_scope_says(
    wired: tuple[Stack, UserScope, FakeWorkflows, Store],
) -> None:
    stack, scope, _, _ = wired
    w = seed_world(stack)
    scope.grants = {SECOND_USER: {w["g"].collection}, OWNER: {w["g"].collection}}  # hostile scope
    for route in GRANTED:
        assert request(stack, w, route, SECOND_USER, TENANT_B).status_code == 404, route
