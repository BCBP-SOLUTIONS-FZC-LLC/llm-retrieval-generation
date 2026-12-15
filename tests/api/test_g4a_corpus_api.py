"""G4a rulings at the HTTP edge: reserved callers (Q1/Q22), strict types (Q7, Q32, Q48), codes."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from tests.api.test_corpus_routes import INTERNAL, Harness
from tests.api.test_corpus_routes import h as h  # noqa: F401  (the fixture)
from tests.support_corpus import OTHER_TENANT, TENANT, TENDER
from tests.usecase.test_g4a_corpus import _promotion

from rag.domain.corpus.collection import PLATFORM, REFERENCE, RESERVED_TENANTS, TENANT_WIDE
from rag.domain.shared.enums import CollectionStatus as C

RESOLVE = "/api/v1/internal/collections/resolve"


def test_the_reserved_ids_are_the_sentinels_and_the_nil_uuid() -> None:
    assert RESERVED_TENANTS == {PLATFORM, REFERENCE, TENANT_WIDE, UUID(int=0)}


@pytest.mark.parametrize("reserved", sorted(RESERVED_TENANTS, key=str))
def test_q1_q22_a_reserved_id_as_the_caller_on_c_i1_is_401_and_writes_nothing(
    h: Harness, reserved: UUID
) -> None:
    r = h.client.post(
        RESOLVE, json={"tender_id": str(TENDER)}, headers={"x-tenant-id": str(reserved)}
    )
    assert r.status_code == 401 and r.json()["errorCode"] == "UNAUTHORIZED"
    assert h.world.state.collections == {} and h.world.state.outbox == []


def test_q1_a_real_second_tenant_still_resolves(h: Harness) -> None:
    r = h.client.post(
        RESOLVE, json={"tender_id": str(TENDER)}, headers={"x-tenant-id": str(OTHER_TENANT)}
    )
    assert r.status_code == 201


def test_q22_the_platform_id_is_still_accepted_where_the_ruling_keeps_it(h: Harness) -> None:
    """Only C-I1 refuses the sentinels: C-I2 answers (404 for an unknown id, not 401)."""
    r = h.client.get(
        f"/api/v1/internal/collections/{uuid4()}", headers={"x-tenant-id": str(PLATFORM)}
    )
    assert r.status_code == 404


@pytest.mark.parametrize("flag", ["yes", 1, 0, "true", "false"])
def test_q7_tender_restricted_must_be_a_json_boolean(h: Harness, flag: object) -> None:
    r = h.client.post(
        RESOLVE, json={"tender_id": str(TENDER), "tender_restricted": flag}, headers=INTERNAL
    )
    assert r.status_code == 400 and r.json()["errorCode"] == "VALIDATION_FAILED"
    assert h.world.state.collections == {}


@pytest.mark.parametrize("flag", [True, False, None])
def test_q7_a_json_boolean_or_null_works(h: Harness, flag: object) -> None:
    r = h.client.post(
        RESOLVE, json={"tender_id": str(TENDER), "tender_restricted": flag}, headers=INTERNAL
    )
    assert r.status_code == 201


@pytest.mark.parametrize("version", ["2", 2.0, True, 0, -1])
def test_q32_the_activation_version_is_a_strict_integer(h: Harness, version: object) -> None:
    c = h.world.add_collection(status=C.PROVISIONING)
    r = h.client.post(
        f"/api/v1/internal/collections/{c.id}/index-generations/1/activate",
        json={"record_version": version},
        headers=INTERNAL,
    )
    assert r.status_code == 400 and r.json()["errorCode"] == "VALIDATION_FAILED"
    assert h.world.state.collections[c.id].status is C.PROVISIONING


@pytest.mark.parametrize("n", [2**31, 2**40, -1, 0])
def test_q33_a_generation_beyond_int32_is_404_not_500(h: Harness, n: int) -> None:
    c = h.world.add_collection(status=C.PROVISIONING)
    r = h.client.post(
        f"/api/v1/internal/collections/{c.id}/index-generations/{n}/activate",
        json={"record_version": 1},
        headers=INTERNAL,
    )
    assert r.status_code == 404 and r.json()["errorCode"] == "COLLECTION_NOT_FOUND"


@pytest.mark.parametrize("points", [True, "5", 3.0, 2**70, -1])
def test_q48_points_copied_is_a_strict_bounded_integer(h: Harness, points: object) -> None:
    _, tgt, mid = _promotion(h.world)
    r = h.client.post(
        f"/api/v1/internal/collections/{tgt.id}/migration-result",
        json={"migration_id": str(mid), "result": "complete", "points_copied": points},
        headers=INTERNAL,
    )
    assert r.status_code == 400 and r.json()["errorCode"] == "VALIDATION_FAILED"
    assert h.world.state.collections[tgt.id].status is C.PROVISIONING


def test_q28_superseded_is_404_and_an_incomplete_target_is_409_migration_incomplete(
    h: Harness,
) -> None:
    gone = h.world.add_collection(status=C.SUPERSEDED, tender_id=uuid4())
    r = h.client.post(
        f"/api/v1/internal/collections/{gone.id}/index-generations/1/activate",
        json={"record_version": 1},
        headers=INTERNAL,
    )
    assert (r.status_code, r.json()["errorCode"]) == (404, "COLLECTION_NOT_FOUND")
    _, tgt, _ = _promotion(h.world)
    r = h.client.post(
        f"/api/v1/internal/collections/{tgt.id}/index-generations/1/activate",
        json={"record_version": tgt.record_version},
        headers=INTERNAL,
    )
    assert (r.status_code, r.json()["errorCode"]) == (409, "MIGRATION_INCOMPLETE")


def test_rev_2_204_the_tenant_sentinel_as_tender_id_creates_an_active_tenant_collection(
    h: Harness,
) -> None:
    """Tenant-level documents (L1): C-I1 needs no new route, and ``restricted`` stays false."""
    headers = {"x-tenant-id": str(TENANT)}
    first = h.client.post(RESOLVE, json={"tender_id": str(TENANT_WIDE)}, headers=headers)
    assert first.status_code == 201
    body = first.json()
    assert (body["type"], body["knowledge_level"], body["status"]) == (
        "tenant",
        "TENANT_WIDE",
        "active",
    )
    assert body["restricted"] is False and body["active_index_generation"] == 1
    assert body["embedding_profile"] and body["embedding_dimension"]  # the generation is active now
    again = h.client.post(
        RESOLVE, json={"tender_id": str(TENANT_WIDE), "tender_restricted": True}, headers=headers
    )  # only a tender can be restricted (COL-7)
    assert again.status_code == 200
    assert (
        again.json()["collection_id"] == body["collection_id"]
        and again.json()["restricted"] is False
    )
    assert h.client.post(RESOLVE, json={}, headers=headers).status_code == 400  # LD-97
