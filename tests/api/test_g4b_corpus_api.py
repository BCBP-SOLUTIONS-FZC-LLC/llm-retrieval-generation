"""G4b rulings at the HTTP edge: tenant_owner (#30), frozen/purging P-6 (#6), the P-1 bound (#5)."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from tests.api.test_corpus_routes import Harness, public
from tests.api.test_corpus_routes import h as h  # noqa: F401  (the fixture)
from tests.support_corpus import OTHER_TENANT, FakeCollections

from rag.application.corpus import queries
from rag.domain.shared.enums import CollectionStatus as C

P3, P6 = "/api/v1/collections/{}/grants", "/api/v1/collections/{}/retention"


def _call(h: Harness, route: str, cid: Any, roles: tuple[str, ...]) -> Any:
    if route == P6:
        return h.client.put(route.format(cid), json={"retain_days": 30}, headers=public(*roles))
    return h.client.get(route.format(cid), headers=public(*roles))


# --- #30: tenant_owner is an admin; nobody else new; no scope bypass --------------------------


@pytest.mark.parametrize("route", [P3, P6])
def test_30_tenant_owner_passes_and_tenant_admin_still_does(h: Harness, route: str) -> None:
    c = h.world.add_collection()
    h.scope.ids = (c.id,)
    ok = (200,) if route == P3 else (201,)
    assert _call(h, route, c.id, ("tenant_owner",)).status_code in ok
    h2 = h.world.add_collection(tender_id=uuid4())
    h.scope.ids = (h2.id,)
    assert _call(h, route, h2.id, ("tenant_admin",)).status_code in ok


@pytest.mark.parametrize("route", [P3, P6])
@pytest.mark.parametrize("roles", [("member",), (), ("viewer", "member"), ("tenant_owner_x",)])
def test_30_a_plain_member_and_look_alikes_get_403_and_write_nothing(
    h: Harness, route: str, roles: tuple[str, ...]
) -> None:
    c = h.world.add_collection()
    h.scope.ids = (c.id,)
    r = _call(h, route, c.id, roles)
    assert (r.status_code, r.json()["errorCode"]) == (403, "FORBIDDEN")
    assert h.world.state.retention == {} and h.world.state.retention_history == []


def test_30_tender_admin_is_as_before_p3_yes_p6_no(h: Harness) -> None:
    c = h.world.add_collection()
    h.scope.ids = (c.id,)
    assert _call(h, P3, c.id, ("tender_admin",)).status_code == 200
    assert _call(h, P6, c.id, ("tender_admin",)).status_code == 403


@pytest.mark.parametrize("route", [P3, P6])
def test_30_a_tenant_owner_with_no_grant_on_the_collection_still_gets_404(
    h: Harness, route: str
) -> None:
    """No bypass of the restricted-tender grant (CG-8): out of scope is the same 404 as absent."""
    c = h.world.add_collection(restricted=True)
    h.scope.ids = ()
    for cid in (c.id, uuid4()):
        r = _call(h, route, cid, ("tenant_owner",))
        assert (r.status_code, r.json()["errorCode"]) == (404, "COLLECTION_NOT_FOUND")
    assert h.world.state.retention == {} and h.world.state.retention_history == []


@pytest.mark.parametrize("route", [P3, P6])
def test_30_a_second_tenants_collection_is_not_reachable_by_the_owner(
    h: Harness, route: str
) -> None:
    other = h.world.add_collection(tenant_id=OTHER_TENANT)
    h.scope.ids = ()  # the resolver gives this tenant nothing of the other tenant's
    r = _call(h, route, other.id, ("tenant_owner",))
    assert r.status_code == 404
    h.scope.ids = (other.id,)  # even if a scope bug listed it, P-6 refuses the write
    if route == P6:
        r = _call(h, route, other.id, ("tenant_owner",))
        assert (r.status_code, r.json()["errorCode"]) == (403, "GRANT_LEVEL_INSUFFICIENT")
        assert h.world.state.retention == {} and h.world.state.retention_history == []


# --- #6 ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "http", "code"),
    [(C.FROZEN, 409, "COLLECTION_FROZEN"), (C.PURGING, 410, "COLLECTION_PURGING")],
)
def test_6_p6_on_a_frozen_or_purging_collection_and_reads_unchanged(
    h: Harness, status: C, http: int, code: str
) -> None:
    c = h.world.add_collection()
    h.scope.ids = (c.id,)
    url = P6.format(c.id)
    assert (
        h.client.put(url, json={"retain_days": 30}, headers=public("tenant_admin")).status_code
        == 201
    )
    h.world.state.collections[c.id] = replace(
        c, status=status, status_before_freeze=C.ACTIVE if status is C.FROZEN else None
    )
    for body in ({"retain_days": 60}, {"retain_days": 60, "record_version": 1}):
        r = h.client.put(url, json=body, headers=public("tenant_admin"))
        assert (r.status_code, r.json()["errorCode"]) == (http, code)
    assert (
        h.world.state.retention[c.id].retain_days == 30
        and len(h.world.state.retention_history) == 1
    )
    admin = public("tenant_admin")
    assert h.client.get("/api/v1/collections", headers=admin).status_code == 200
    assert h.client.get(f"/api/v1/collections/{c.id}", headers=admin).status_code == 200
    assert h.client.get(P3.format(c.id), headers=admin).status_code == 200
    internal = {"x-tenant-id": admin["x-tenant-id"]}
    got = h.client.get(f"/api/v1/internal/collections/{c.id}/retention", headers=internal)
    assert (got.status_code, got.json()["retain_days"]) == (200, 30)


# --- #5 ----------------------------------------------------------------------------------------


def test_5_p1_that_never_answers_is_503_request_timeout_within_the_bound(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Hangs(FakeCollections):
        async def list_by_ids(self, *a: Any, **k: Any) -> Any:
            await asyncio.sleep(3600)

    monkeypatch.setattr(queries, "LIST_TIMEOUT_SECONDS", 0.2)
    c = h.world.add_collection()
    h.scope.ids = (c.id,)
    h.world.repos = replace(h.world.repos, collections=Hangs())
    t0 = time.monotonic()
    r = h.client.get("/api/v1/collections", headers=public("member"))
    assert (r.status_code, r.json()["errorCode"]) == (503, "REQUEST_TIMEOUT")
    assert time.monotonic() - t0 < 2
