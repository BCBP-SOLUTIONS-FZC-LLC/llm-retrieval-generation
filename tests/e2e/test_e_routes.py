"""Hosted routes no earlier e2e test exercised, through the real app over a real RLS Postgres.

One happy path and one refusal each. External peers are stand-ins (Gateway, Qdrant, the lexical
index, Tender's pack, the workflow engine, S3 and the per-user scope): the database, RLS, outbox,
request context and every use case are the production ones.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest

from rag.application.retrieval.classify import ProposeClassification
from rag.application.retrieval.record import RecordRetrievalSet
from rag.application.retrieval.search import SearchDocuments
from rag.domain.retrieval.sufficiency import RequiredInputRule
from rag.domain.shared.errors import DomainError, ErrorCode
from rag.infrastructure.persistence.generation.probes import CorpusTenderGate
from rag.infrastructure.persistence.generation.repositories import (
    PgQueryRefinementRepository,
    PgRetrievalSetRepository,
)
from rag.presentation.generate_dependencies import build_generate_services, get_generate
from rag.presentation.generation_dependencies import build_generation_services, get_generation
from rag.presentation.retrieval_dependencies import RetrievalServices, get_retrieval
from rag.presentation.workflows_dependencies import build_workflow_services, get_workflows
from tests.e2e.conftest import TENANT_A, TENANT_B, Stack, identity, internal
from tests.e2e.test_e_iso19 import OWNER, seed_world
from tests.e2e.test_g1_tenderless_access import SECOND_USER, UserScope
from tests.support_generate import SCHEMA, Store, StreamGateway
from tests.support_retrieval import Rig, bundle
from tests.support_workflows import Directory, FakeWorkflows

pytestmark = pytest.mark.e2e

TENDER = UUID("0a3f0000-0000-7000-8000-0000000000d1")


class World:
    """The stack with every public route wired over stand-in peers."""

    def __init__(self, stack: Stack) -> None:
        c = stack.app.state.container
        self.stack, self.scope = stack, UserScope()
        self.store, self.client, self.gw = Store(), FakeWorkflows(), StreamGateway()
        self.rig = Rig(gateway=self.gw)
        self.rig.packs.bundle = bundle(
            extraction_schemas={SCHEMA.ref: SCHEMA},
        )
        recorder = RecordRetrievalSet(
            c.generation_tx, PgRetrievalSetRepository(), PgQueryRefinementRepository(),
            principal_hash_salt=c.settings.principal_hash_salt,
        )  # fmt: skip
        retrieval = RetrievalServices(
            search=SearchDocuments(self.rig.pipeline, recorder),
            classify=ProposeClassification(self.gw, self.rig.packs, 1.0),
            required_input=self.rig.required,
            pipeline=self.rig.pipeline,
            recorder=recorder,
            gateway=self.gw,
            tokens=self.gw,
            packs=self.rig.packs,
            _closers=(),  # type: ignore[arg-type]
        )
        generate = build_generate_services(
            c.settings, c.generation_tx, c.corpus_tx, retrieval,
            SimpleNamespace(adapter=self.rig.provider, cache=None), self.store,
        )  # type: ignore[arg-type]  # fmt: skip
        workflows = build_workflow_services(
            c.settings, c.generation_tx, generate, retrieval, self.scope, self.store,
            CorpusTenderGate(c.corpus_tx), client=self.client, directory=Directory(),
        )  # fmt: skip
        generation = build_generation_services(
            c.settings, c.generation_tx, scope=self.scope, store=self.store
        )
        o = stack.app.dependency_overrides
        o[get_retrieval], o[get_generate] = lambda: retrieval, lambda: generate
        o[get_workflows], o[get_generation] = lambda: workflows, lambda: generation

    def call(self, method: str, path: str, body: Any = None, *roles: str, **kw: Any) -> Any:
        tenant = kw.pop("tenant", TENANT_A)
        headers = {**identity(tenant, *(roles or ("member",)), **kw), "x-plan": "pro"}
        return self.stack.client.request(method, path, json=body, headers=headers)


@pytest.fixture
def w(make_stack: Callable[..., Stack]) -> World:
    return World(make_stack())


def problem(r: Any, status: int, code: str) -> None:
    """A problem+json answer: the status AND the error code (not FastAPI's unknown-route 404)."""
    assert r.status_code == status, r.text
    assert r.headers["content-type"].startswith("application/problem+json"), r.text
    assert r.json()["errorCode"] == code, r.text


def n(stack: Stack, instance: str, table: str) -> int:
    return int(stack.sql(instance, f"SELECT count(*) AS n FROM {table}")[0]["n"])


def corpus_sql(stack: Stack, work: Callable[[asyncpg.Connection], Any]) -> Any:
    """Run ``work`` on a superuser connection to the corpus database."""

    async def run() -> Any:
        conn = await asyncpg.connect(stack.admin_dsns["corpus"])
        try:
            return await work(conn)
        finally:
            await conn.close()

    return asyncio.run(run())


def placement(stack: Stack, tender: UUID = TENDER) -> dict[str, Any]:
    r = stack.client.post(
        "/api/v1/internal/collections/resolve",
        json={"tender_id": str(tender)},
        headers=internal(TENANT_A),
    )
    assert r.status_code in (200, 201), r.text
    body: dict[str, Any] = r.json()
    return body


# --- P-3 -----------------------------------------------------------------------------------------


def test_p3_grants_lists_for_an_admin_and_refuses_a_member_and_a_stranger(stack: Stack) -> None:
    cid = placement(stack)["collection_id"]
    stack.scope.ids = (UUID(cid),)
    url = f"/api/v1/collections/{cid}/grants"
    ok = stack.client.get(url, headers=identity(TENANT_A, "tenant_admin"))
    assert ok.status_code == 200 and ok.json()["authoritative"] is False
    assert ok.json()["entries"] == []
    problem(stack.client.get(url, headers=identity(TENANT_A, "member")), 403, "FORBIDDEN")
    other = stack.client.get(url, headers=identity(TENANT_B, "tenant_admin"))
    problem(other, 404, "COLLECTION_NOT_FOUND")  # RLS: another tenant never sees the row


# --- C-I4 and ISO-17 "by C-I4" -------------------------------------------------------------------


def test_ci4_activates_a_verified_generation_and_replays(stack: Stack) -> None:
    p = placement(stack)
    cid = p["collection_id"]

    async def verified_two(c: asyncpg.Connection) -> None:
        await c.execute(
            "INSERT INTO index_generations (collection_id, generation, tenant_id, "
            "embedding_profile, chunker_version, status, verified_at) "
            "VALUES ($1, 2, $2, 'en-nomic-embed-text@1', 'c', 'verified', now())",
            UUID(cid),
            TENANT_A,
        )

    corpus_sql(stack, verified_two)
    url = f"/api/v1/internal/collections/{cid}/index-generations/2/activate"
    r = stack.client.post(url, json={"record_version": p["record_version"]}, headers=internal())
    assert r.status_code == 200, r.text
    assert r.json()["active_index_generation"] == 2
    states = stack.sql("corpus", "SELECT generation, status FROM index_generations ORDER BY 1")
    assert [(x["generation"], x["status"]) for x in states][-1] == (2, "active")
    events = stack.sql("corpus", "SELECT event_type FROM outbox_events")
    assert "IndexGenerationActivated" in [e["event_type"] for e in events]


@pytest.mark.parametrize("state", ["registered", "building"])
def test_iso17_ci4_refuses_a_generation_that_is_not_verified(stack: Stack, state: str) -> None:
    """ISO-17 by C-I4: 409 GENERATION_NOT_VERIFIED and nothing activates."""
    p = placement(stack)
    cid = p["collection_id"]

    async def make(c: asyncpg.Connection) -> None:
        await c.execute(
            "INSERT INTO index_generations (collection_id, generation, tenant_id, "
            "embedding_profile, chunker_version, status) "
            "VALUES ($1, 2, $2, 'e', 'c', 'registered')",
            UUID(cid),
            TENANT_A,
        )
        if state == "building":
            await c.execute("UPDATE index_generations SET status = 'building' WHERE generation = 2")

    corpus_sql(stack, make)
    before = n(stack, "corpus", "outbox_events")
    url = f"/api/v1/internal/collections/{cid}/index-generations/2/activate"
    r = stack.client.post(url, json={"record_version": p["record_version"]}, headers=internal())
    problem(r, 409, "GENERATION_NOT_VERIFIED")
    status = stack.sql("corpus", "SELECT status FROM index_generations WHERE generation = 2")
    assert status[0]["status"] == state and n(stack, "corpus", "outbox_events") == before


def test_ci4_unknown_collection_is_404(stack: Stack) -> None:
    url = f"/api/v1/internal/collections/{uuid4()}/index-generations/2/activate"
    problem(
        stack.client.post(url, json={"record_version": 1}, headers=internal()),
        404,
        "COLLECTION_NOT_FOUND",
    )


# --- C-I8 ----------------------------------------------------------------------------------------


def promotion(stack: Stack) -> tuple[str, UUID, UUID]:
    """A tender with an active original and a provisioning promotion target; (target, mig, src)."""
    from rag.domain.corpus.collection import Collection
    from rag.domain.shared.enums import CollectionStatus as C
    from rag.infrastructure.persistence.corpus.repositories import PgCollectionRepository

    src = placement(stack)
    mig = uuid4()

    async def make(c: asyncpg.Connection) -> UUID:
        await c.execute("UPDATE index_generations SET status = 'active', activated_at = now()")
        await c.execute(
            "UPDATE collections SET status = 'active' WHERE id = $1", UUID(src["collection_id"])
        )
        target = Collection.create(
            tenant_id=TENANT_A, tender_id=TENDER, restricted=True,
            promoted_from=UUID(src["collection_id"]), migration_id=mig,
        )  # fmt: skip
        assert target.status is C.PROVISIONING
        await c.execute("SELECT set_config('app.tenant_id', $1, false)", str(TENANT_A))
        await c.execute("SET ROLE rag_app")
        await PgCollectionRepository().insert(c, target)
        await c.execute(
            "INSERT INTO index_generations (collection_id, generation, tenant_id, "
            "embedding_profile, chunker_version, status, verified_at) "
            "VALUES ($1, 1, $2, 'e', 'c', 'verified', now())",
            target.id,
            TENANT_A,
        )
        return target.id

    return str(corpus_sql(stack, make)), mig, UUID(src["collection_id"])


def test_ci8_complete_cuts_over_and_a_wrong_migration_id_is_refused(stack: Stack) -> None:
    target, mig, src = promotion(stack)
    url = f"/api/v1/internal/collections/{target}/migration-result"
    wrong = stack.client.post(
        url,
        json={"migration_id": str(uuid4()), "result": "complete", "points_copied": 0},
        headers=internal(),
    )
    problem(wrong, 409, "MIGRATION_MISMATCH")
    r = stack.client.post(
        url,
        json={"migration_id": str(mig), "result": "complete", "points_copied": 0},
        headers=internal(),
    )
    assert r.status_code == 200 and r.json()["status"] == "active", r.text
    rows = {
        str(x["id"]): x["status"] for x in stack.sql("corpus", "SELECT id, status FROM collections")
    }
    assert rows[target] == "active" and rows[str(src)] == "superseded"  # exactly one serves (COL-9)


def test_ci8_unknown_collection_is_404(stack: Stack) -> None:
    url = f"/api/v1/internal/collections/{uuid4()}/migration-result"
    body = {"migration_id": str(uuid4()), "result": "failed", "reason": "x"}
    problem(stack.client.post(url, json=body, headers=internal()), 404, "COLLECTION_NOT_FOUND")


# --- R-5 -----------------------------------------------------------------------------------------


def test_r5_retrieval_set_is_served_to_the_entitled_and_404_to_a_stranger(w: World) -> None:
    world = seed_world(w.stack)
    g = world["g"]
    w.scope.grants = {OWNER: {g.collection}, SECOND_USER: {uuid4()}}
    url = f"/api/v1/retrieval-sets/{g.retrieval_set}"
    ok = w.call("GET", url, user=OWNER)
    assert ok.status_code == 200 and ok.json()["id"] == str(g.retrieval_set)
    problem(w.call("GET", url, user=SECOND_USER), 404, "RETRIEVAL_SET_NOT_FOUND")
    problem(
        w.call("GET", f"/api/v1/retrieval-sets/{uuid4()}", user=OWNER),
        404,
        "RETRIEVAL_SET_NOT_FOUND",
    )
    problem(w.call("GET", url, user=OWNER, tenant=TENANT_B), 404, "RETRIEVAL_SET_NOT_FOUND")


# --- R-1, R-6, R-7 -------------------------------------------------------------------------------

SEARCH = {"query": "crane access", "scope": {"tender_id": str(TENDER)}}


def test_r1_search_records_one_retrieval_set_and_a_refused_scope_records_none(w: World) -> None:
    ok = w.call("POST", "/api/v1/search", SEARCH)
    assert ok.status_code == 200 and ok.json()["verdict"]["verdict"] == "sufficient"
    assert n(w.stack, "generation", "retrieval_sets") == 1
    w.rig.provider.error = DomainError(ErrorCode.COLLECTION_NOT_FOUND)
    problem(w.call("POST", "/api/v1/search", SEARCH), 404, "COLLECTION_NOT_FOUND")
    assert n(w.stack, "generation", "retrieval_sets") == 1
    problem(w.call("POST", "/api/v1/search", {"query": "  "}), 400, "VALIDATION_FAILED")


def test_r6_classification_proposes_a_role_and_refuses_blank_content(w: World) -> None:
    w.gw.extract_text = '{"proposed_role":"drawing","confidence":0.8}'
    ok = w.call("POST", "/api/v1/classification/propose", {"content": "General arrangement"})
    assert ok.status_code == 200, ok.text
    assert n(w.stack, "generation", "outbox_events") == 0  # stateless: writes and emits nothing
    blank = w.call("POST", "/api/v1/classification/propose", {"content": " "})
    problem(blank, 400, "VALIDATION_FAILED")


def test_r7_required_input_gap_report_and_an_unreadable_pack_is_503(w: World) -> None:
    w.rig.packs.bundle = bundle(
        required_inputs={"method_statement": RequiredInputRule(("drawing",))}
    )
    body = {"section_types": ["method_statement"]}
    ok = w.call("POST", "/api/v1/required-input-checks", body)
    assert ok.status_code == 200 and "method_statement" in ok.json()["per_section"]
    w.rig.packs.down = True
    named = w.call("POST", "/api/v1/required-input-checks", {**body, "domain": "civil"})
    problem(named, 503, "PACK_UNAVAILABLE")


# --- R-2, R-3, R-4 -------------------------------------------------------------------------------


def test_r2_answer_streams_and_writes_the_artefact_and_a_refused_scope_writes_nothing(
    w: World,
) -> None:
    ok = w.call("POST", "/api/v1/answers", {"question": "What access?", "scope": {}})
    assert ok.status_code == 200 and "event: verdict" in ok.text, ok.text
    assert n(w.stack, "generation", "artefacts") == 1
    assert n(w.stack, "generation", "artefact_versions") == 1
    # LLM-FE-Q8 / Q2: the verdict names the section's own number and the marker map, and the map
    # is what the real jsonb column holds
    frame = next(
        json.loads(x[len("data: ") :])
        for x in ok.text.split("event: verdict\n", 1)[1].splitlines()
        if x.startswith("data: ")
    )
    assert frame["section_version_no"] == 1 and frame["section_version_id"]
    stored = w.stack.sql("generation", "SELECT citation_map FROM artefact_section_versions")
    assert len(stored) == 1 and frame["citation_map"] == json.loads(stored[0]["citation_map"])
    assert frame["citation_map"]  # at least one c-NN marker
    w.rig.provider.error = DomainError(ErrorCode.COLLECTION_NOT_FOUND)
    problem(
        w.call("POST", "/api/v1/answers", {"question": "What access?", "scope": {}}),
        404,
        "COLLECTION_NOT_FOUND",
    )
    assert n(w.stack, "generation", "artefacts") == 1


def test_r3_draft_streams_and_a_refused_scope_writes_nothing(w: World) -> None:
    body = {
        "tender_id": str(TENDER),
        "tender_section_ref": "sec-4.2",
        "section_type": "method_statement",
        "scope": {"tender_id": str(TENDER)},
    }
    ok = w.call("POST", "/api/v1/sections/drafts", body)
    assert ok.status_code == 200 and "event: verdict" in ok.text, ok.text
    assert n(w.stack, "generation", "artefact_sections") == 1
    w.rig.provider.error = DomainError(ErrorCode.COLLECTION_NOT_FOUND)
    problem(w.call("POST", "/api/v1/sections/drafts", body), 404, "COLLECTION_NOT_FOUND")
    assert n(w.stack, "generation", "artefacts") == 1


def test_r4_extraction_returns_fields_and_an_undeclared_schema_is_422(w: World) -> None:
    body = {"tender_id": str(TENDER), "schema_ref": SCHEMA.ref, "scope": {"tender_id": str(TENDER)}}
    ok = w.call("POST", "/api/v1/extractions", body)
    assert ok.status_code == 200, ok.text
    bad = w.call("POST", "/api/v1/extractions", {**body, "schema_ref": "not-declared"})
    problem(bad, 422, "PACK_INVALID")


# --- W-1, W-6, W-8 -------------------------------------------------------------------------------

KEY = {"Idempotency-Key": "k-1"}


def start(w: World, path: str, body: dict[str, Any], key: str | None = "k-1") -> Any:
    headers = {
        **identity(TENANT_A, "member"),
        "x-plan": "pro",
        **({"Idempotency-Key": key} if key else {}),
    }
    return w.stack.client.post(path, json=body, headers=headers)


def test_w1_starts_a_run_once_per_key_and_a_refusal_starts_nothing(w: World) -> None:
    body = {
        "tender_id": str(TENDER),
        "capability": "method_statement",
        "scope": {"tender_id": str(TENDER)},
    }
    first = start(w, "/api/v1/generations", body)
    assert first.status_code == 202, first.text
    assert (
        n(w.stack, "generation", "generation_runs") == 1
        and len({s.workflow_id for s in w.client.starts}) == 1
    )
    again = start(w, "/api/v1/generations", body)
    assert (
        again.status_code == 200 and again.json()["generation_id"] == first.json()["generation_id"]
    )
    assert (
        n(w.stack, "generation", "generation_runs") == 1
    )  # RUN-3: the key replays, never restarts
    problem(start(w, "/api/v1/generations", body, key=None), 400, "VALIDATION_FAILED")
    w.rig.provider.error = DomainError(ErrorCode.COLLECTION_NOT_FOUND)
    problem(start(w, "/api/v1/generations", body, key="k-2"), 404, "COLLECTION_NOT_FOUND")
    assert (
        n(w.stack, "generation", "generation_runs") == 1
    )  # RUN-3: the key replays, never restarts
    assert (
        len({s.workflow_id for s in w.client.starts}) == 1
    )  # one workflow id, whatever the retries


def test_w6_starts_an_async_extraction_and_a_refused_scope_starts_nothing(w: World) -> None:
    body = {"tender_id": str(TENDER), "schema_ref": SCHEMA.ref, "scope": {"tender_id": str(TENDER)}}
    ok = start(w, "/api/v1/extractions/async", body)
    assert ok.status_code == 202, ok.text
    assert (
        n(w.stack, "generation", "generation_runs") == 1
        and len({s.workflow_id for s in w.client.starts}) == 1
    )
    w.rig.provider.error = DomainError(ErrorCode.COLLECTION_NOT_FOUND)
    problem(start(w, "/api/v1/extractions/async", body, key="k-2"), 404, "COLLECTION_NOT_FOUND")
    assert n(w.stack, "generation", "generation_runs") == 1


def test_w8_operator_restarts_a_lost_run_audited_and_others_are_refused(w: World) -> None:
    g = seed_world(w.stack)["g"]
    w.stack.sql(
        "generation",
        "UPDATE generation_runs SET status = 'generating', workflow_id = 'wf-1', "
        'run_input = \'{"kind": "generation", "plan": "pro"}\'::jsonb WHERE id = $1',
        g.run,
    )
    url = f"/api/v1/operator/generations/{g.run}/rematerialise"
    body = {"tenant_id": str(TENANT_A), "ticket_ref": "OPS-1"}
    problem(w.call("POST", url, body, "member"), 403, "OPERATOR_REQUIRED")
    problem(
        w.call("POST", url, {}, "member"), 403, "OPERATOR_REQUIRED"
    )  # before the body is validated
    assert w.client.starts == []
    problem(
        w.call(
            "POST",
            f"/api/v1/operator/generations/{uuid4()}/rematerialise",
            body,
            "platform_operator",
        ),
        404,
        "ARTEFACT_NOT_FOUND",
    )
    # API-1's one exception, on the real RLS pool: the body's tenant binds, never the header's.
    for reserved in (
        "00000000-0000-7000-8000-4c4c4d000003",
        "00000000-0000-0000-0000-000000000000",
    ):
        r = w.call("POST", url, {**body, "tenant_id": reserved}, "platform_operator")
        assert r.status_code == 400, r.text  # a sentinel or the nil uuid is never a tenant
    other = {**body, "tenant_id": str(TENANT_B)}
    problem(w.call("POST", url, other, "platform_operator"), 404, "ARTEFACT_NOT_FOUND")  # RLS
    problem(
        w.call("POST", url, other, "platform_operator", tenant=TENANT_A), 404, "ARTEFACT_NOT_FOUND"
    )  # a header naming the run's tenant does not make another tenant's body see it
    assert w.client.starts == []
    before = n(w.stack, "generation", "artefact_audit_chain")
    ok = w.call("POST", url, body, "platform_operator", tenant=None)  # no x-tenant-id at all
    assert ok.status_code == 202, ok.text
    assert [s.workflow_id for s in w.client.starts] == ["wf-1"] and w.client.starts[0].restart
    assert n(w.stack, "generation", "artefact_audit_chain") == before + 1  # ASYNC-8: audited
