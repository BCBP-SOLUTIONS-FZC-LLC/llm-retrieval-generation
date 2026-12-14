"""A-1..A-9 over HTTP: every route reaches its use case and maps a domain error to its status."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from tests.support_generation import (
    TENANT,
    FakeRetrievalRepo,
    FakeScope,
    FakeTx,
    denied,
    make_retrieval_view,
)

from rag.application.generation.queries import GetRetrievalSet
from rag.domain.shared.errors import DomainError, ErrorCode
from rag.infrastructure.config import Settings
from rag.presentation.generation_dependencies import get_generation
from rag.presentation.main import create_app

AID = uuid4()
HEADERS = {"x-tenant-id": str(uuid4()), "x-user-id": str(uuid4())}
BASE = f"/api/v1/artefacts/{AID}"

ROUTES = [
    ("get_artefact", BASE),
    ("list_versions", f"{BASE}/versions?limit=5&offset=0"),
    ("get_version", f"{BASE}/versions/2"),
    ("list_sections", f"{BASE}/sections"),
    ("render_artefact", f"{BASE}/render?version_no=1&format=pdf"),
    ("get_section_content", f"{BASE}/sections/intro/versions/1/content"),
]


def _client(settings: Settings, use_case: str, error: ErrorCode) -> tuple[TestClient, Any]:
    services = MagicMock()
    execute = AsyncMock(side_effect=DomainError(error, "x"))
    getattr(services, use_case).execute = execute
    app = create_app(settings)
    app.dependency_overrides[get_generation] = lambda: services
    return TestClient(app), execute


@pytest.mark.parametrize(("use_case", "path"), ROUTES)
def test_artefact_routes_call_their_use_case_and_map_not_found(
    settings: Settings, use_case: str, path: str
) -> None:
    """The use case runs with the caller's identity; ARTEFACT_NOT_FOUND is 404 (CG-8)."""
    client, execute = _client(settings, use_case, ErrorCode.ARTEFACT_NOT_FOUND)
    response = client.get(path, headers=HEADERS)
    assert response.status_code == 404
    assert response.json()["errorCode"] == "ARTEFACT_NOT_FOUND"
    execute.assert_awaited_once()
    assert execute.await_args.args[0].tenant_id == __import__("uuid").UUID(HEADERS["x-tenant-id"])


def test_render_is_the_reserved_503(settings: Settings) -> None:
    """A-8: RENDERER_UNAVAILABLE after the scope and artefact checks (S-6)."""
    client, _ = _client(settings, "render_artefact", ErrorCode.RENDERER_UNAVAILABLE)
    assert client.get(f"{BASE}/render", headers=HEADERS).status_code == 503


@pytest.mark.parametrize(
    "path",
    [
        f"{BASE}/versions/0",
        f"{BASE}/versions?limit=0",
        f"{BASE}/versions?offset=-1",
        f"{BASE}/versions?offset={2**63}",
    ],
)
def test_bad_path_and_query_values_are_rejected_before_the_use_case(
    settings: Settings, path: str
) -> None:
    """Version numbers start at 1, limits at 1, offsets at 0."""
    client, execute = _client(settings, "get_version", ErrorCode.ARTEFACT_NOT_FOUND)
    assert client.get(path, headers=HEADERS).status_code == 400
    execute.assert_not_awaited()


def test_artefact_routes_require_identity(settings: Settings) -> None:
    """No gateway headers: 401, never the use case."""
    client, execute = _client(settings, "get_artefact", ErrorCode.ARTEFACT_NOT_FOUND)
    assert client.get(BASE).status_code == 401
    execute.assert_not_awaited()


def _r5_client(settings: Settings, scope: FakeScope, repo: FakeRetrievalRepo) -> TestClient:
    """The real app, R-5 backed by the real use case over fakes."""
    services = MagicMock()
    services.get_retrieval_set = GetRetrievalSet(FakeTx(), repo, scope)
    app = create_app(settings)
    app.dependency_overrides[get_generation] = lambda: services
    return TestClient(app)


async def _purge_first_chunk(repo: FakeRetrievalRepo, view: Any) -> None:
    first = view.chunks[0]
    await repo.purge_for_document(
        None,
        tenant_id=TENANT,
        collection_id=first.collection_id,
        document_id=first.document_id,
        document_version=first.document_version,
        event_id=uuid4(),
    )


async def test_r5_marks_a_purged_chunk_beside_an_intact_one_and_rechecks_scope(
    settings: Settings,
) -> None:
    """RS-1: the purged chunk is flagged with its excerpt kept; the active one is not."""
    view = make_retrieval_view()
    repo, scope = FakeRetrievalRepo(view), FakeScope()
    await _purge_first_chunk(repo, view)
    client = _r5_client(settings, scope, repo)
    headers = {"x-tenant-id": str(TENANT), "x-user-id": str(uuid4())}
    response = client.get(f"/api/v1/retrieval-sets/{view.retrieval_set.id}", headers=headers)
    assert response.status_code == 200
    chunks = {c["chunk_id"]: (c["purged"], c["excerpt"]) for c in response.json()["chunks"]}
    assert chunks == {"dv1:1": (True, "excerpt 1"), "dv2:2": (False, "excerpt 2")}
    assert len(response.json()["purges"]) == 1
    client.get(f"/api/v1/retrieval-sets/{view.retrieval_set.id}", headers=headers)
    assert len(scope.calls) == 2  # the authorizer ran on every read, not once


def test_r5_revoked_grant_and_unknown_set_are_the_same_404(settings: Settings) -> None:
    """CG-8: a caller whose grant is gone cannot tell the set from one that never existed."""
    view = make_retrieval_view()
    headers = {"x-tenant-id": str(TENANT), "x-user-id": str(uuid4())}
    revoked = _r5_client(settings, FakeScope(denied()), FakeRetrievalRepo(view)).get(
        f"/api/v1/retrieval-sets/{view.retrieval_set.id}", headers=headers
    )
    absent = _r5_client(settings, FakeScope(), FakeRetrievalRepo(view)).get(
        f"/api/v1/retrieval-sets/{uuid4()}", headers=headers
    )
    assert revoked.status_code == absent.status_code == 404
    assert revoked.json()["errorCode"] == absent.json()["errorCode"] == "RETRIEVAL_SET_NOT_FOUND"


def test_r5_requires_identity(settings: Settings) -> None:
    """No gateway headers: 401, and the scope is never consulted."""
    view = make_retrieval_view()
    scope = FakeScope()
    client = _r5_client(settings, scope, FakeRetrievalRepo(view))
    assert client.get(f"/api/v1/retrieval-sets/{view.retrieval_set.id}").status_code == 401
    assert scope.calls == []


@pytest.mark.parametrize(
    "path",
    [
        f"{BASE}/versions/{2**31}",
        f"{BASE}/render?version_no={2**31}",
        f"{BASE}/sections/a%00b/versions/1/content",
        f"{BASE}/sections/intro/versions/{2**31}/content",
        f"{BASE}/render?format=a%00b",
    ],
)
def test_nul_and_out_of_range_numbers_are_400_before_the_use_case(
    settings: Settings, path: str
) -> None:
    """#103/#104: refused at the edge, not a 500 from Postgres (int4 range, NUL)."""
    client, execute = _client(settings, "get_version", ErrorCode.ARTEFACT_NOT_FOUND)
    response = client.get(path, headers=HEADERS)
    assert response.status_code == 400
    assert response.json()["errorCode"] == "VALIDATION_FAILED"
    execute.assert_not_awaited()


def _ok_client(settings: Settings, use_case: str, payload: Any) -> TestClient:
    services = MagicMock()
    getattr(services, use_case).execute = AsyncMock(return_value=payload)
    app = create_app(settings)
    app.dependency_overrides[get_generation] = lambda: services
    return TestClient(app)


def test_a_version_page_and_a_section_page_are_returned_as_the_use_case_gave_them(
    settings: Settings,
) -> None:
    page = {"items": [], "total": 0, "limit": 100, "offset": 0}
    for use_case, path in (
        ("list_versions", f"{BASE}/versions"),
        ("list_sections", f"{BASE}/sections"),
    ):
        response = _ok_client(settings, use_case, page).get(path, headers=HEADERS)
        assert response.status_code == 200, response.text
        assert response.json() == page


def test_a_section_version_content_is_returned(settings: Settings) -> None:
    content = {
        "section_version_id": str(uuid4()),
        "version_no": 1,
        "origin": "generated",
        "content_type": "text/markdown",
        "content": "# Scope",
        "retrieval_set_id": str(uuid4()),
        "evidence_tier": "supported",
    }
    response = _ok_client(settings, "get_section_content", content).get(
        f"{BASE}/sections/intro/versions/1/content", headers=HEADERS
    )
    assert response.status_code == 200, response.text
    assert response.json()["content"] == "# Scope"


def test_a_version_detail_is_returned(settings: Settings) -> None:
    detail = {
        "id": str(uuid4()),
        "version_no": 2,
        "origin": "generated",
        "generation_run_id": str(uuid4()),
        "evidence_tier": "supported",
        "completeness": "complete",
        "sections": [],
        "model_profile_id": "draft",
        "prompt_hash": "abc",
        "domain_profile_version": "1",
        "language_pack_version": "1",
        "parser_version": "1",
        "chunker_version": "1",
        "instruction": None,
        "instruction_refinement_id": None,
        "review_context_read": False,
        "review_context_ref": None,
        "degradation_markers": [],
        "delivery": "ready",
        "eligibility": {
            "state": "eligible",
            "requested_mode": "standard",
            "effective_mode": "standard",
            "clamped": False,
            "clamp_reason": None,
            "profile_version": "1",
        },
        "superseded_by_section_edit": False,
        "disclaimer_ref": None,
    }
    response = _ok_client(settings, "get_version", detail).get(
        f"{BASE}/versions/2", headers=HEADERS
    )
    assert response.status_code == 200, response.text
    assert response.json()["version_no"] == 2
