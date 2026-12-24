"""W-1 to W-8 and A-5 to A-7 over HTTP: bodies, status codes, headers, problems, SSE."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from tests.api.test_app import _api_routes
from tests.api.test_generation_api import events
from tests.support_retrieval import chunk
from tests.support_workflows import (
    SCHEMA,
    TENANT,
    TENDER,
    USER,
    WfRig,
    engine_down,
    seed_document,
)
from tests.usecase.test_regeneration import CONFLICT, seed

from rag.application.workflows.bridges import OrphanRestarter
from rag.domain.shared.enums import ArtefactKind, OutlineState, RunStatus
from rag.infrastructure.config import Settings
from rag.presentation.main import create_app
from rag.presentation.workflows_dependencies import (
    WorkflowServices,
    get_workflows,
    recipient_cap_of,
)

HEADERS = {"x-tenant-id": str(TENANT), "x-user-id": str(USER), "x-plan": "pro"}
OPERATOR = {**HEADERS, "x-tenant-roles": "platform_operator"}
W1 = {"tender_id": str(TENDER), "capability": "method_statement", "outline_gate": True}
KEY = {"Idempotency-Key": "9f3c"}


class Harness:
    """The real app over fake-backed workflow services."""

    def __init__(self, settings: Settings) -> None:
        self.rig = r = WfRig()
        r.base.dense.hits = [chunk(1, text="Crane erection access."), chunk(2)]
        r.base.lexical.hits = []
        services = WorkflowServices(
            client=r.workflows, recipient_cap=recipient_cap_of(settings),
            start=r.start, start_extraction=r.start_extraction,
            state=r.state, approve=r.approve, revise=r.revise, cancel=r.cancel, resume=r.resume,
            rematerialise=r.rematerialise, regenerate_document=r.regenerate_document,
            regenerate_section=r.regenerate_section, resolve_conflict=r.resolve_conflict,
            restarter=OrphanRestarter(r.workflows, r.queues), resumer=r.resumer,
            pause_tenant_runs=r.pause_runs, resume_tenant_runs=r.resume_runs,
        )  # fmt: skip
        self.app = create_app(settings)
        self.app.dependency_overrides[get_workflows] = lambda: services
        self.client = TestClient(self.app)

    def post(self, path: str, body: Any = None, headers: dict[str, str] | None = None) -> Any:
        return self.client.post(path, json=body, headers=headers or HEADERS)

    def get(self, path: str) -> Any:
        return self.client.get(path, headers=HEADERS)


@pytest.fixture
def h(settings: Settings) -> Iterator[Harness]:
    yield Harness(settings)


def problem(r: Any, status: int, code: str) -> dict[str, Any]:
    assert r.status_code == status, r.text
    assert r.headers["content-type"].startswith("application/problem+json")
    body = r.json()
    assert body["errorCode"] == code
    return body  # type: ignore[no-any-return]


# =============================== W-1 / W-6 ========================================================
def test_w1_202_with_the_handle_pins_and_eligibility(h: Harness) -> None:
    r = h.post("/api/v1/generations", W1, {**HEADERS, **KEY})
    assert r.status_code == 202
    body = r.json()
    assert set(body) == {
        "generation_id", "artefact_id", "status", "eligibility",
        "domain_profile_version", "language_pack_version",
    }  # fmt: skip
    assert body["status"] == "pending" and body["domain_profile_version"] == "dp-1"
    assert body["eligibility"]["state"] == "GENERATABLE"
    assert "scope" not in json.dumps(body) and "token" not in json.dumps(body)  # no ScopeToken
    assert h.rig.workflows.starts[0].workflow_id == body["artefact_id"]  # the handle's artefact


def test_w1_the_domain_and_pinned_version_reach_the_profile_read(h: Harness) -> None:
    body = {**W1, "domain": "tender", "profile_version": "v7+q2"}
    assert h.post("/api/v1/generations", body, {**HEADERS, **KEY}).status_code == 202
    assert h.rig.packs.seen[0] == {"domain": "tender", "pinned_version": "v7+q2"}


def test_w1_a_missing_pinned_version_is_a_404_problem(h: Harness) -> None:
    h.rig.packs.missing = True
    r = h.post(
        "/api/v1/generations",
        {**W1, "domain": "tender", "profile_version": "x"},
        {**HEADERS, **KEY},
    )
    assert problem(r, 404, "PROFILE_VERSION_NOT_FOUND")["status"] == 404
    assert h.rig.world.runs == {}


def test_w1_an_empty_domain_is_refused_before_anything_is_written(h: Harness) -> None:
    r = h.post("/api/v1/generations", {**W1, "domain": ""}, {**HEADERS, **KEY})
    assert r.status_code == 400 and r.json()["errorCode"] == "VALIDATION_FAILED"
    assert h.rig.world.runs == {}


@pytest.mark.parametrize("plan", [None, "free", "model_tier"])
def test_w1_a_missing_or_unknown_plan_is_a_403_problem_and_nothing_is_written(
    h: Harness, plan: str | None
) -> None:
    headers = {k: v for k, v in HEADERS.items() if k != "x-plan"} | KEY
    if plan is not None:
        headers["x-plan"] = plan
    r = h.post("/api/v1/generations", W1, headers)
    assert problem(r, 403, "PLAN_NOT_RECOGNISED")["status"] == 403
    assert h.rig.world.runs == {} and h.rig.workflows.starts == []


def test_w1_idempotency_key_is_required(h: Harness) -> None:
    r = h.post("/api/v1/generations", W1)
    assert r.status_code == 400 and r.json()["errorCode"] == "VALIDATION_FAILED"
    assert h.rig.world.runs == {}


def test_w1_recipients_over_the_cap_are_a_422_and_nothing_is_written(h: Harness) -> None:
    """F3: the cap is a setting (default 50); above it, ``422 RECIPIENTS_OVER_CAP``, no row."""
    names = [{"kind": "user", "id": f"u-{i}"} for i in range(51)]
    r = h.post("/api/v1/generations", {**W1, "recipients": names}, {**HEADERS, **KEY})
    problem(r, 422, "RECIPIENTS_OVER_CAP")
    assert h.rig.world.runs == {} and h.rig.workflows.starts == []
    at_cap = h.post(
        "/api/v1/generations",
        {**W1, "recipients": names[:50]},
        {**HEADERS, "Idempotency-Key": "k-cap"},
    )
    assert at_cap.status_code == 202  # exactly the cap is allowed
    over = {"tender_id": str(TENDER), "schema_ref": SCHEMA.ref, "recipients": names}
    problem(
        h.post("/api/v1/extractions/async", over, {**HEADERS, "Idempotency-Key": "k-w6"}),
        422,
        "RECIPIENTS_OVER_CAP",
    )


def test_w1_recipient_kind_is_user_or_department(h: Harness) -> None:
    """N8: the shape is fixed here; any other kind is refused before a run is written."""
    ok = {"kind": "department", "id": "d-1"}
    assert (
        h.post("/api/v1/generations", {**W1, "recipients": [ok]}, {**HEADERS, **KEY}).status_code
        == 202
    )
    bad = {"kind": "team", "id": "t-1"}
    r = h.post(
        "/api/v1/generations", {**W1, "recipients": [bad]}, {**HEADERS, "Idempotency-Key": "k2"}
    )
    assert r.status_code == 400 and r.json()["errorCode"] == "VALIDATION_FAILED"


def test_w1_replay_is_200_and_a_different_body_is_409(h: Harness) -> None:
    first = h.post("/api/v1/generations", W1, {**HEADERS, **KEY}).json()
    run = h.rig.world.runs[UUID(first["generation_id"])]
    h.rig.world.runs[run.id] = replace(run, status=RunStatus.GENERATING)
    again = h.post("/api/v1/generations", W1, {**HEADERS, **KEY})
    assert again.status_code == 200 and again.json()["generation_id"] == first["generation_id"]
    clash = h.post("/api/v1/generations", {**W1, "capability": "other"}, {**HEADERS, **KEY})
    problem(clash, 409, "IDEMPOTENCY_KEY_CONFLICT")


def test_w1_engine_unreachable_is_503_and_the_row_remains(h: Harness) -> None:
    h.rig.workflows.fail_start = engine_down()
    p = problem(
        h.post("/api/v1/generations", W1, {**HEADERS, **KEY}), 503, "WORKFLOW_ENGINE_UNAVAILABLE"
    )
    assert p["type"].endswith("/workflow-engine-unavailable")
    (run,) = h.rig.world.runs.values()
    assert run.status is RunStatus.PENDING  # recoverable (ASYNC-2)


def test_w1_validation_and_auth(h: Harness) -> None:
    bad = h.post("/api/v1/generations", {**W1, "capability": ""}, {**HEADERS, **KEY})
    assert bad.status_code == 400
    assert h.client.post("/api/v1/generations", json=W1, headers=KEY).status_code == 401


def test_a_nul_character_is_a_400_in_every_workflow_text_field(h: Harness) -> None:
    """#80: Postgres refuses a NUL in a text column and in the outbox jsonb (recipients), so it
    must stop at the request model, never as a late 500."""
    nul = "a\x00b"
    post = h.post
    k = {**HEADERS, **KEY}
    cases = [
        ("/api/v1/generations", {**W1, "capability": nul}, k),
        ("/api/v1/generations", {**W1, "target_ref": nul}, k),
        ("/api/v1/generations", {**W1, "recipients": [{"kind": "user", "id": nul}]}, k),
        ("/api/v1/extractions/async", {"tender_id": str(TENDER), "schema_ref": nul}, k),
        (
            "/api/v1/extractions/async",
            {"tender_id": str(TENDER), "schema_ref": "s", "target_ref": nul},
            k,
        ),
        (
            "/api/v1/extractions/async",
            {"tender_id": str(TENDER), "schema_ref": "s", "trigger_document_version_id": nul},
            k,
        ),
    ]
    for path, body, headers in cases:
        r = post(path, body, headers)
        assert r.status_code == 400 and r.json()["errorCode"] == "VALIDATION_FAILED", (path, body)
    _, run, _ = seed_document(h.rig.world, outline_version=2)
    base = f"/api/v1/generations/{run.id}"
    bad_outline = {"outline_version": 2, "sections": [{"ref": nul, "type": "intro"}]}
    assert post(f"{base}/outline", bad_outline).status_code == 400
    bad_type = {"outline_version": 2, "sections": [{"ref": "a", "type": nul}]}
    assert post(f"{base}/outline", bad_type).status_code == 400
    assert post(f"{base}/cancel", {"reason": nul}).status_code == 400
    op = f"/api/v1/operator/generations/{run.id}/rematerialise"
    tenant = {"tenant_id": str(TENANT)}
    assert post(op, {**tenant, "ticket_ref": nul}, OPERATOR).status_code == 400
    assert post(op, {**tenant, "ticket_ref": "OPS-1", "reason": nul}, OPERATOR).status_code == 400


def test_w6_has_the_same_shape_with_schema_ref(h: Harness) -> None:
    body = {"tender_id": str(TENDER), "schema_ref": SCHEMA.ref}
    assert h.post("/api/v1/extractions/async", body, HEADERS).status_code == 400  # key required
    r = h.post("/api/v1/extractions/async", body, {**HEADERS, **KEY})
    assert r.status_code == 202 and r.json()["status"] == "pending"
    assert h.rig.workflows.starts[0].workflow_type == "ExtractionWorkflow"
    assert h.post("/api/v1/extractions/async", body, {**HEADERS, **KEY}).status_code == 200
    bad = h.post(
        "/api/v1/extractions/async",
        {**body, "schema_ref": "nope"},
        {**HEADERS, "Idempotency-Key": "k2"},
    )
    problem(bad, 422, "PACK_INVALID")


# =============================== W-2 ==============================================================
def test_w2_state_body(h: Harness) -> None:
    _, run, _ = seed_document(h.rig.world, sections=3, complete=1)
    r = h.get(f"/api/v1/generations/{run.id}")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "awaiting_outline_approval"
    assert body["outline"]["state"] == "ready" and body["outline"]["version"] == 1
    assert body["progress"] == {"total": 3, "complete": 1, "gap": 0, "failed": 0}
    assert body["sections"][0]["state"] == "complete" and body["sections"][0]["evidence_tier"]
    assert body["coherence"]["verdict"] == "not_computed" and body["scope_narrowed"] is False
    assert body["established_facts"] == {}


def test_w2_unknown_generation_is_404(h: Harness) -> None:
    problem(h.get(f"/api/v1/generations/{uuid4()}"), 404, "ARTEFACT_NOT_FOUND")


# =============================== W-3, W-4, W-5, W-7 ===============================================
def test_w3_w4_gate_routes(h: Harness) -> None:
    _, run, _ = seed_document(h.rig.world, outline_version=2)
    base = f"/api/v1/generations/{run.id}"
    stale = h.post(f"{base}/outline/approve", {"outline_version": 1})
    problem(stale, 409, "WORKFLOW_STATE_CONFLICT")
    assert h.post(f"{base}/outline/approve", {}).status_code == 400  # outline_version is required
    # an outline still being built is "not ready" (GATE_NOT_OPEN), not a stale one
    _, building, _ = seed_document(
        h.rig.world, status=RunStatus.OUTLINE_BUILDING, outline_state=OutlineState.BUILDING
    )
    nb = f"/api/v1/generations/{building.id}"
    problem(h.post(f"{nb}/outline/approve", {"outline_version": 1}), 409, "GATE_NOT_OPEN")
    problem(h.post(f"{nb}/outline", {"outline_version": 1, "sections": []}), 409, "GATE_NOT_OPEN")
    rev = h.post(
        f"{base}/outline", {"outline_version": 2, "sections": [{"ref": "a", "type": "intro"}]}
    )
    assert rev.status_code == 202
    assert rev.json()["status"] == "outline_building" and rev.json()["outline_version"] == 3
    assert rev.json()["outline_state"] == "revising"


def test_w3_approve_202(h: Harness) -> None:
    _, run, _ = seed_document(h.rig.world)
    r = h.post(f"/api/v1/generations/{run.id}/outline/approve", {"outline_version": 1})
    assert r.status_code == 202 and r.json()["status"] == "generating"
    assert r.json()["outline_state"] == "approved"


def test_w5_cancel_with_and_without_a_body(h: Harness) -> None:
    _, run, _ = seed_document(h.rig.world)
    long = h.post(f"/api/v1/generations/{run.id}/cancel", {"reason": "x" * 257})
    assert long.status_code == 400  # at most 256 characters
    r = h.post(f"/api/v1/generations/{run.id}/cancel", {"reason": "superseded"})
    assert r.status_code == 202 and r.json()["status"] == "cancelled"
    _, run2, _ = seed_document(h.rig.world)
    assert h.post(f"/api/v1/generations/{run2.id}/cancel").status_code == 202  # body optional


def test_w7_resume(h: Harness) -> None:
    _, run, _ = seed_document(
        h.rig.world, status=RunStatus.SUSPENDED, outline_state=OutlineState.APPROVED
    )
    assert h.post(f"/api/v1/generations/{run.id}/resume", {"x": 1}).status_code == 400  # body is {}
    r = h.post(f"/api/v1/generations/{run.id}/resume", {})
    assert r.status_code == 202 and r.json()["status"] == "generating"
    problem(h.post(f"/api/v1/generations/{run.id}/resume", {}), 409, "WORKFLOW_STATE_CONFLICT")


def test_signal_routes_hide_a_run_outside_scope_as_404(h: Harness) -> None:
    from rag.domain.shared.errors import DomainError, ErrorCode

    _, run, _ = seed_document(h.rig.world)
    h.rig.scope.error = DomainError(ErrorCode.COLLECTION_NOT_FOUND)
    for path, body in (
        ("outline/approve", {"outline_version": 1}),
        ("outline", {"outline_version": 1}),
        ("cancel", {}),
        ("resume", {}),
    ):
        problem(h.post(f"/api/v1/generations/{run.id}/{path}", body), 404, "ARTEFACT_NOT_FOUND")


# =============================== W-8 ==============================================================
def test_w8_is_on_the_operator_prefix_and_needs_platform_operator(h: Harness) -> None:
    _, run, _ = seed_document(h.rig.world)
    path = f"/api/v1/operator/generations/{run.id}/rematerialise"
    tenant = {"tenant_id": str(TENANT)}
    problem(h.post(path, {**tenant, "ticket_ref": "OPS-1"}), 403, "OPERATOR_REQUIRED")
    assert h.post(path, tenant, OPERATOR).status_code == 400  # ticket_ref required
    assert h.post(path, {"ticket_ref": "OPS-1"}, OPERATOR).status_code == 400  # tenant_id required
    assert h.post(path, {**tenant, "ticket_ref": "T" * 129}, OPERATOR).status_code == 400
    for blank in ("   ", "\t\n", " " * 5):  # RP2c-011: used to reach the use case and answer 500
        assert h.post(path, {**tenant, "ticket_ref": blank}, OPERATOR).status_code == 400
    r = h.post(path, {**tenant, "ticket_ref": "OPS-1234", "reason": "restore"}, OPERATOR)
    assert r.status_code == 202
    body = r.json()
    assert body["generation_id"] == str(run.id) and body["workflow_id"] == run.workflow_id
    assert body["rematerialised_at"]
    problem(
        h.post(path, {**tenant, "ticket_ref": "OPS-1234"}, OPERATOR), 409, "WORKFLOW_STATE_CONFLICT"
    )


def test_w8_names_its_tenant_in_the_body_not_the_header(h: Harness) -> None:
    """API-1's one exception: a platform token carries no tenant, so the header does not decide."""
    _, run, _ = seed_document(h.rig.world)
    path = f"/api/v1/operator/generations/{run.id}/rematerialise"
    body = {"tenant_id": str(TENANT), "ticket_ref": "OPS-1"}
    no_tenant = {k: v for k, v in OPERATOR.items() if k != "x-tenant-id"}
    problem(h.post(path, {**body, "tenant_id": str(uuid4())}, no_tenant), 404, "ARTEFACT_NOT_FOUND")
    reserved = {**OPERATOR, "x-tenant-id": "00000000-0000-7000-8000-4c4c4d000003"}  # PLATFORM
    assert h.post(path, body, reserved).status_code == 202  # the header is ignored, the body wins
    other = {**OPERATOR, "x-tenant-id": str(uuid4())}
    problem(h.post(path, body, other), 409, "WORKFLOW_STATE_CONFLICT")  # same run, header ignored


@pytest.mark.parametrize(
    "tenant",
    [
        "00000000-0000-7000-8000-4c4c4d000001",  # TENANT_WIDE
        "00000000-0000-7000-8000-4c4c4d000002",  # REFERENCE
        "00000000-0000-7000-8000-4c4c4d000003",  # PLATFORM
        "00000000-0000-0000-0000-000000000000",  # nil
        "not-a-uuid",
    ],
)
def test_w8_refuses_a_reserved_or_malformed_tenant(h: Harness, tenant: str) -> None:
    _, run, _ = seed_document(h.rig.world)
    path = f"/api/v1/operator/generations/{run.id}/rematerialise"
    r = h.post(path, {"tenant_id": tenant, "ticket_ref": "OPS-1"}, OPERATOR)
    assert r.status_code == 400, r.text


def test_w8_refuses_a_non_operator_before_it_reads_the_body(h: Harness) -> None:
    _, run, _ = seed_document(h.rig.world)
    path = f"/api/v1/operator/generations/{run.id}/rematerialise"
    problem(h.post(path, {}), 403, "OPERATOR_REQUIRED")  # an invalid body, still 403 first
    problem(h.post(path, {"tenant_id": "x"}), 403, "OPERATOR_REQUIRED")


def test_api14_no_operator_route_exists_on_the_tenant_prefix(h: Harness) -> None:
    paths = {p for p, _ in _api_routes(h.app)}
    operator = {p for p in paths if "rematerialise" in p}
    assert operator == {"/api/v1/operator/generations/{generation_id}/rematerialise"}
    assert not any(p.startswith("/api/v1/operator") for p in paths - operator)


# =============================== A-5 ==============================================================
def test_a5_202_then_200_for_a_repeat_and_idempotency_key_is_ignored(h: Harness) -> None:
    doc = seed(h.rig)
    path = f"/api/v1/artefacts/{doc.artefact.id}/regenerate"
    body = {"base_version_id": str(doc.version.id), "instruction": "Tighten it."}
    r = h.post(path, body, {**HEADERS, **KEY})
    assert r.status_code == 202 and r.json()["status"] == "pending"
    (run,) = h.rig.world.runs.values()
    assert run.idempotency_key is None  # accepted and ignored (RUN-3 does not apply)
    assert run.workflow_id == f"regen:{doc.version.id}"
    again = h.post(path, body, {**HEADERS, "Idempotency-Key": "another"})
    assert again.status_code == 200 and again.json()["generation_id"] == r.json()["generation_id"]
    assert len(h.rig.world.runs) == 1


def test_a5_guards_and_validation(h: Harness) -> None:
    doc = seed(h.rig)
    path = f"/api/v1/artefacts/{doc.artefact.id}/regenerate"
    assert h.post(path, {}).status_code == 400  # base_version_id is required
    # review comments are A-6's: A-5's run input is stored (REGEN-3), so the field is refused
    refused = h.post(path, {"base_version_id": str(doc.version.id), "review_context": {"a": 1}})
    assert refused.status_code == 400
    problem(h.post(path, {"base_version_id": str(uuid4())}), 409, "OPTIMISTIC_LOCK_CONFLICT")
    problem(
        h.post(f"/api/v1/artefacts/{uuid4()}/regenerate", {"base_version_id": str(doc.version.id)}),
        404,
        "ARTEFACT_NOT_FOUND",
    )
    h.rig.workflows.available = False
    problem(
        h.post(path, {"base_version_id": str(doc.version.id)}), 503, "WORKFLOW_ENGINE_UNAVAILABLE"
    )


# =============================== A-6 ==============================================================
def a6_path(doc: Any, ref: str = "sec-1") -> str:
    return f"/api/v1/artefacts/{doc.artefact.id}/sections/{ref}/regenerate"


def test_a6_streams_like_r3_and_the_verdict_names_both_versions(h: Harness) -> None:
    doc = seed(h.rig)
    r = h.post(
        a6_path(doc), {"base_version_id": str(doc.sv1.id), "instruction": "Cite the restriction."}
    )
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    ev = events(r.text)
    assert [e for e, _ in ev] == ["draft", "draft", "verdict"]
    v = ev[-1][1]
    assert v["prior_section_version_id"] == str(doc.sv1.id) and v["section_version_id"]
    assert v["artefact_version_id"] is None and v["version_no"] is None  # REGEN-8
    assert v["evidence_tier"] and v["groundedness"]["tiers_run"]  # REGEN-7
    assert "delta" not in json.dumps(v)  # the verdict carries no generated text (API-13)


def test_a6_a_stale_base_is_an_http_409_before_any_frame(h: Harness) -> None:
    doc = seed(h.rig)
    r = h.post(a6_path(doc), {"base_version_id": str(uuid4())})
    problem(r, 409, "OPTIMISTIC_LOCK_CONFLICT")
    assert not r.headers["content-type"].startswith("text/event-stream")


def test_a6_a_fact_conflict_is_a_single_verdict_frame_carrying_the_choice(h: Harness) -> None:
    doc = seed(h.rig)
    h.rig.gw.instruction_text = CONFLICT
    r = h.post(a6_path(doc), {"base_version_id": str(doc.sv1.id), "instruction": "Use a hoist."})
    ev = events(r.text)
    assert [e for e, _ in ev] == ["verdict"]
    c = ev[0][1]["fact_conflict"]
    assert c["fact_key"] == "access_method" and c["established_value"] == "crane"
    assert c["instruction_value"] == "hoist" and c["conflict_id"]
    assert sorted(c["choices"]) == ["dismiss", "keep_established", "update_fact"]
    assert "section_version_id" not in ev[0][1]


def test_a6_validation(h: Harness) -> None:
    doc = seed(h.rig)
    assert h.post(a6_path(doc), {}).status_code == 400
    assert h.post(a6_path(doc), {"base_version_id": "nope"}).status_code == 400
    long = {"base_version_id": str(doc.sv1.id), "instruction": "x" * 8001}  # LLD §5.2: 8,000
    assert h.post(a6_path(doc), long).status_code == 400
    nul = {"base_version_id": str(doc.sv1.id), "instruction": "a\x00b"}
    assert h.post(a6_path(doc), nul).status_code == 400  # #110
    rcp = {"base_version_id": str(doc.sv1.id), "recipients": [{"kind": "user", "id": "a\x00b"}]}
    assert h.post(a6_path(doc), rcp).status_code == 400  # #80: a NUL in the outbox jsonb
    assert h.post(a6_path(doc, "a%00b"), {"base_version_id": str(doc.sv1.id)}).status_code == 400
    huge = {"base_version_id": str(doc.sv1.id), "review_context": {"c": "y" * 9000}}
    assert h.post(a6_path(doc), huge).status_code == 400  # REGEN-3 input is bounded
    problem(
        h.post(a6_path(doc, "missing"), {"base_version_id": str(doc.sv1.id)}),
        404,
        "ARTEFACT_NOT_FOUND",
    )


# =============================== A-7 ==============================================================
def a7_path(doc: Any, ref: str = "sec-1") -> str:
    return f"/api/v1/artefacts/{doc.artefact.id}/sections/{ref}/fact-conflict-resolution"


def test_a7_resolve_then_a_409_for_the_second_reviewer(h: Harness) -> None:
    doc = seed(h.rig)
    h.rig.gw.instruction_text = CONFLICT
    ev = events(
        h.post(a6_path(doc), {"base_version_id": str(doc.sv1.id), "instruction": "hoist"}).text
    )
    cid = ev[0][1]["fact_conflict"]["conflict_id"]
    ok = h.post(a7_path(doc), {"conflict_id": cid, "resolution": "update_fact"})
    assert ok.status_code == 200
    assert ok.json() == {
        "conflict_id": cid,
        "resolution": "update_fact",
        "proceeds": True,
        "flagged_section_ids": [str(doc.s2.id)],
    }
    second = h.post(a7_path(doc), {"conflict_id": cid, "resolution": "keep_established"})
    assert problem(second, 409, "WORKFLOW_STATE_CONFLICT")["resolution"] == "update_fact"


def test_a7_validation_and_not_found(h: Harness) -> None:
    doc = seed(h.rig)
    assert (
        h.post(a7_path(doc), {"conflict_id": str(uuid4()), "resolution": "maybe"}).status_code
        == 400
    )
    problem(
        h.post(a7_path(doc), {"conflict_id": str(uuid4()), "resolution": "dismiss"}),
        404,
        "FACT_CONFLICT_NOT_FOUND",
    )
    draft = seed(h.rig, kind=ArtefactKind.SECTION_DRAFT, facts=False)
    problem(
        h.post(a7_path(draft), {"conflict_id": str(uuid4()), "resolution": "dismiss"}),
        404,
        "FACT_CONFLICT_NOT_FOUND",
    )
