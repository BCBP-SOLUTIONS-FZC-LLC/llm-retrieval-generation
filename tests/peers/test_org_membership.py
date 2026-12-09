"""Our I-8 client (``HttpPrincipalDirectory``) against the real iam-org-membership container.

Seeding is through the peer's own routes (I-1 create tenant, I-3 add member, P-10 assign department,
I-4 suspend member, I-5 delete member), all with fresh uuid4 ids. The one SQL seed is
``test_a_suspended_tenant_...``: no internal route here moves a tenant to ``suspended`` (and I-8 is
cached by the peer, so the row is changed before the first read), so it updates
``org_membership.tenants`` as the peer database superuser. Tenants have no delete route and stay
(unique ids, nothing reads them again); members are removed by I-5 where the test made them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest

from rag.domain.shared.errors import TenantNotActiveError
from rag.infrastructure.iam.principals import HttpPrincipalDirectory

SYSTEM = {"x-user-id": "iam-system", "x-tenant-roles": "iam-system"}
ENGINEERING = "ENGINEERING"


@dataclass
class Seed:
    base: str
    tenant: UUID
    owner: UUID
    member: UUID
    department: UUID  # the ENGINEERING system department, active for the tenant from I-1

    def headers(self, **extra: str) -> dict[str, str]:
        return {**SYSTEM, "x-tenant-id": str(self.tenant), **extra}


def _ok(response: httpx.Response, *statuses: int) -> httpx.Response:
    assert response.status_code in statuses, (response.status_code, response.text)
    return response


@pytest.fixture
def seed(peer_url: Callable[[str], str]) -> Iterator[Seed]:
    """A trial tenant, its owner, one extra plain member (I-3), and the ENGINEERING department."""
    base = peer_url("org-membership")
    tenant, owner, member = uuid4(), uuid4(), uuid4()
    with httpx.Client(base_url=base, timeout=10) as http:
        _ok(
            http.post(
                "/api/v1/internal/tenants",
                headers={**SYSTEM, "x-tenant-id": str(tenant)},
                json={
                    "tenant_id": str(tenant),
                    "name": "peer test",
                    "slug": f"peer-{tenant.hex[:12]}",
                    "plan": "pro",
                    "owner_user_id": str(owner),
                },
            ),
            201,
        )
        owner_headers = {
            "x-user-id": str(owner),
            "x-tenant-roles": "tenant_owner",
            "x-tenant-id": str(tenant),
        }
        listing = _ok(http.get(f"/api/v1/tenants/{tenant}/departments", headers=owner_headers), 200)
        department = UUID(
            next(d["department_id"] for d in listing.json()["items"] if d["code"] == ENGINEERING)
        )
        _ok(
            http.post(
                f"/api/v1/internal/tenants/{tenant}/members",
                headers={**SYSTEM, "x-tenant-id": str(tenant)},
                json={"user_id": str(member)},
            ),
            201,
        )
        s = Seed(base, tenant, owner, member, department)
        yield s
        http.delete(f"/api/v1/internal/tenants/{tenant}/members/{member}", headers=s.headers())


def _assign(seed: Seed, level: str) -> None:
    headers = {
        "x-user-id": str(seed.owner),
        "x-tenant-roles": "tenant_owner",
        "x-tenant-id": str(seed.tenant),
    }
    with httpx.Client(base_url=seed.base, timeout=10) as http:
        _ok(
            http.put(
                f"/api/v1/tenants/{seed.tenant}/departments/{seed.department}"
                f"/members/{seed.member}",
                headers=headers,
                json={"level": level},
            ),
            200,
        )


async def _identity(seed: Seed, user: UUID | None = None, tenant: UUID | None = None):  # type: ignore[no-untyped-def]
    return await HttpPrincipalDirectory(seed.base).identity_for(
        tenant or seed.tenant, user or seed.member, plan="pro", residency_mode="standard"
    )


def _raw(seed: Seed, user: UUID, *, query_tenant: UUID, headers: dict[str, str]) -> httpx.Response:
    return httpx.get(
        f"{seed.base}/api/v1/internal/users/{user}/memberships",
        params={"tenant_id": str(query_tenant)},
        headers=headers,
        timeout=10,
    )


LLM_SYSTEM = {"x-user-id": "llm-system", "x-tenant-roles": "llm-system"}


async def test_an_active_member_reads_roles_and_role_level_departments(seed: Seed) -> None:
    _assign(seed, "approver")
    identity = await _identity(seed)
    assert identity.roles == {"member"}
    assert [(d.department_id, d.role) for d in identity.departments] == [
        (seed.department, "approver")
    ]


async def test_the_owner_reads_the_tenant_owner_role_and_no_departments(seed: Seed) -> None:
    identity = await _identity(seed, user=seed.owner)
    assert identity.roles == {"member", "tenant_owner"}
    assert identity.departments == ()


def test_the_real_i8_body_has_the_field_names_our_parser_reads(seed: Seed) -> None:
    """Control: ``roles``, ``departments[].department_id|code|role_level``, ``status`` etc."""
    _assign(seed, "reviewer")
    body = _raw(
        seed,
        seed.member,
        query_tenant=seed.tenant,
        headers={**LLM_SYSTEM, "x-tenant-id": str(seed.tenant)},
    ).json()
    assert {"roles", "departments", "status", "subscription_status", "read_only", "plan"} <= set(
        body
    )
    assert set(body["departments"][0]) == {"department_id", "code", "role_level"}
    assert "role" not in body["departments"][0]  # the old body's field is gone


def test_llm_system_is_admitted_on_i8_and_another_role_is_not(seed: Seed) -> None:
    """Control: llm-system 200; an unlisted role 403 (our client maps that to IamRefusedError)."""
    base = {"x-tenant-id": str(seed.tenant)}
    admitted = _raw(seed, seed.member, query_tenant=seed.tenant, headers={**LLM_SYSTEM, **base})
    assert admitted.status_code == 200
    other = _raw(
        seed,
        seed.member,
        query_tenant=seed.tenant,
        headers={"x-user-id": "llm-system", "x-tenant-roles": "other", **base},
    )
    assert (other.status_code, other.json()["errorCode"]) == (403, "FORBIDDEN")
    assert other.json()["detail"] == "internal route requires iam-system role"


async def test_a_suspended_member_reads_nothing(seed: Seed) -> None:
    """Peer returns roles and departments with status suspended; our client empties them."""
    _assign(seed, "approver")
    with httpx.Client(base_url=seed.base, timeout=10) as http:
        _ok(
            http.patch(
                f"/api/v1/internal/tenants/{seed.tenant}/members/{seed.member}",
                headers=seed.headers(),
                json={"status": "suspended", "record_version": 1},
            ),
            200,
        )
    raw = _raw(
        seed,
        seed.member,
        query_tenant=seed.tenant,
        headers={**LLM_SYSTEM, "x-tenant-id": str(seed.tenant)},
    )
    assert (raw.status_code, raw.json()["status"]) == (200, "suspended")
    assert raw.json()["departments"] and raw.json()["roles"]  # the peer does not empty them
    identity = await _identity(seed)
    assert identity.roles == frozenset() and identity.departments == ()


async def test_an_unknown_user_is_an_empty_identity(seed: Seed) -> None:
    raw = _raw(
        seed,
        uuid4(),
        query_tenant=seed.tenant,
        headers={**LLM_SYSTEM, "x-tenant-id": str(seed.tenant)},
    )
    assert (raw.status_code, raw.json()["detail"]) == (404, "no active membership in this tenant")
    identity = await _identity(seed, user=uuid4())
    assert identity.roles == frozenset() and identity.departments == ()


async def test_a_member_of_another_tenant_is_an_empty_identity(seed: Seed) -> None:
    identity = await _identity(seed, tenant=uuid4())
    assert identity.roles == frozenset() and identity.departments == ()


async def test_a_removed_member_is_an_empty_identity(seed: Seed) -> None:
    """I-5 delete, then I-8: the fixture's own cleanup repeats the delete harmlessly."""
    _assign(seed, "approver")
    with httpx.Client(base_url=seed.base, timeout=10) as http:
        _ok(
            http.delete(
                f"/api/v1/internal/tenants/{seed.tenant}/members/{seed.member}",
                headers=seed.headers(),
            ),
            200,
        )
    identity = await _identity(seed)
    assert identity.roles == frozenset() and identity.departments == ()


def test_the_query_tenant_must_match_the_header_tenant(seed: Seed) -> None:
    """Control on the real peer: header tenant X with query tenant T answers T's membership.

    Nothing on our side depends on it (``as_llm_system`` sets the header from the same tenant), but
    it is recorded: the peer does not reject a header/query tenant mismatch on I-8.
    """
    raw = _raw(
        seed,
        seed.member,
        query_tenant=seed.tenant,
        headers={**LLM_SYSTEM, "x-tenant-id": str(uuid4())},
    )
    assert raw.status_code == 200
    assert raw.json()["tenant_id"] == str(seed.tenant)


async def test_a_suspended_tenant_is_tenant_not_active(
    seed: Seed, peer_dsn: Callable[[str], str]
) -> None:
    """SQL seed (no route suspends a tenant): status suspended before the peer's first I-8 read."""
    conn = await asyncpg.connect(peer_dsn("org_membership"))
    try:
        await conn.execute(
            "UPDATE tenants SET status='suspended', suspension_source='operator' WHERE id=$1",
            seed.tenant,
        )
    finally:
        await conn.close()
    with pytest.raises(TenantNotActiveError) as caught:
        await _identity(seed)
    assert caught.value.subscription_status == "suspended"
