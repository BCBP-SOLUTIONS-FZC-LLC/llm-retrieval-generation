"""Our TAC-4 client (``HttpTenderAccess``) against the real iam-tender-acl container.

Seeding: grants are INSERTed by SQL on the peer database ``tender_acl`` (superuser, bypasses RLS)
because TAC-2 needs a real active membership in iam-org-membership (422 GRANTEE_NOT_ACTIVE_MEMBER
otherwise) and that seeding is not this file's job. Revocation uses the peer's own TAC-3 route
(``DELETE``), except in the cache test, which soft-deletes by SQL on purpose (no cache DEL).
Every test uses fresh uuid4 tenant, tender and user ids and deletes its rows.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest
import pytest_asyncio

from rag.corpusscope.resolver import TAC4_LEVELS
from rag.infrastructure.iam.tac4 import HttpTenderAccess

LLM = {"x-user-id": "llm-system", "x-tenant-roles": "llm-system"}


class Acl:
    """Seed and clean ``tender_acl_entries`` for one tenant."""

    def __init__(self, conn: asyncpg.Connection, tenant: UUID) -> None:
        self.conn, self.tenant = conn, tenant

    async def grant(self, tender: UUID, user: UUID, level: str) -> None:
        await self.conn.execute(
            "INSERT INTO tender_acl_entries (tenant_id, tender_id, user_id, tenant_membership_id,"
            " access_level, granted_by) VALUES ($1,$2,$3,$4,$5::tender_acl_level,$6)",
            self.tenant, tender, user, uuid4(), level, uuid4(),
        )  # fmt: skip

    async def soft_delete_sql(self, tender: UUID, user: UUID) -> None:
        await self.conn.execute(
            "UPDATE tender_acl_entries SET deleted_at = now() WHERE tenant_id=$1 AND tender_id=$2"
            " AND user_id=$3",
            self.tenant, tender, user,
        )  # fmt: skip


@pytest_asyncio.fixture
async def acl(peer_dsn: Callable[[str], str]) -> AsyncIterator[Acl]:
    conn = await asyncpg.connect(peer_dsn("tender_acl"), timeout=5)
    tenant = uuid4()
    try:
        yield Acl(conn, tenant)
    finally:
        await conn.execute("DELETE FROM tender_acl_entries WHERE tenant_id=$1", tenant)
        await conn.close()


@pytest.fixture
def client(peer_url: Callable[[str], str]) -> HttpTenderAccess:
    # 5 s, not the 0.1 s production default: the image runs under amd64 emulation.
    return HttpTenderAccess(peer_url("tender-acl"), timeout_seconds=5.0)


async def _raw(
    peer_url: Callable[[str], str], tenant: UUID, path: str, headers: dict[str, str], **kw: object
) -> httpx.Response:
    async with httpx.AsyncClient(base_url=peer_url("tender-acl"), timeout=5) as c:
        return await c.request(
            kw.pop("method", "GET"),  # type: ignore[arg-type]
            path.format(t=tenant),
            headers={"x-tenant-id": str(tenant), **headers},
            **kw,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("level", ["view", "edit", "approve"])
async def test_seeded_user_gets_the_level_label_and_our_mapping(
    acl: Acl, client: HttpTenderAccess, level: str
) -> None:
    tender, user = uuid4(), uuid4()
    await acl.grant(tender, user, level)
    got = await client.level(acl.tenant, tender, user)
    assert got == level
    assert got in TAC4_LEVELS  # the resolver maps it (view->ANSWER, edit/approve->GENERATE)


async def test_unseeded_user_is_none_not_404(acl: Acl, client: HttpTenderAccess) -> None:
    assert await client.level(acl.tenant, uuid4(), uuid4()) is None


async def test_other_tenant_header_sees_no_grant(acl: Acl, client: HttpTenderAccess) -> None:
    """The client sends x-tenant-id = the path tenant; a grant of another tenant is invisible."""
    tender, user = uuid4(), uuid4()
    await acl.grant(tender, user, "view")
    assert await client.level(uuid4(), tender, user) is None


async def test_revoked_via_tac3_reads_as_no_access_at_once(
    acl: Acl, client: HttpTenderAccess, peer_url: Callable[[str], str]
) -> None:
    """Revoke through the peer's own TAC-3 route (it DELs the cache after commit)."""
    tender, user = uuid4(), uuid4()
    await acl.grant(tender, user, "edit")
    assert await client.level(acl.tenant, tender, user) == "edit"  # warms the cache
    r = await _raw(
        peer_url,
        acl.tenant,
        f"/api/v1/tenants/{{t}}/tenders/{tender}/acl/{user}",
        {"x-user-id": str(uuid4()), "x-tenant-roles": "tender_admin"},
        method="DELETE",
        json={"record_version": 1},
    )
    assert r.status_code == 204, r.text
    assert await client.level(acl.tenant, tender, user) is None


async def test_expired_grant_reads_as_no_access(acl: Acl, client: HttpTenderAccess) -> None:
    tender, user = uuid4(), uuid4()
    await acl.grant(tender, user, "view")
    await acl.conn.execute(
        "UPDATE tender_acl_entries SET expires_at = now() - interval '1 minute'"
        " WHERE tenant_id=$1 AND tender_id=$2",
        acl.tenant,
        tender,
    )
    assert await client.level(acl.tenant, tender, user) is None


async def test_response_body_shape_matches_what_the_client_parses(
    acl: Acl, peer_url: Callable[[str], str]
) -> None:
    tender, user, other = uuid4(), uuid4(), uuid4()
    await acl.grant(tender, user, "approve")
    path = f"/internal/tenants/{{t}}/tenders/{tender}/acl/"
    yes = await _raw(peer_url, acl.tenant, path + str(user), LLM)
    no = await _raw(peer_url, acl.tenant, path + str(other), LLM)
    assert yes.status_code == 200 and yes.json()["has_access"] is True
    assert yes.json()["access_level"] == "approve"
    assert no.status_code == 200 and no.json() == {"has_access": False}


async def test_llm_system_is_admitted_on_tac4_and_nowhere_else(
    acl: Acl, peer_url: Callable[[str], str]
) -> None:
    """Admission control (app layer): llm-system on TAC-4 only, as iam's llmSystemAllowedRoutes."""
    tender = uuid4()
    ok = await _raw(
        peer_url, acl.tenant, f"/internal/tenants/{{t}}/tenders/{tender}/acl/{uuid4()}", LLM
    )
    assert ok.status_code == 200
    tac5 = await _raw(
        peer_url, acl.tenant, "/internal/tenants/{t}/acl/batch-check", LLM,
        method="POST", json={"items": []},
    )  # fmt: skip
    tac1 = await _raw(peer_url, acl.tenant, f"/api/v1/tenants/{{t}}/tenders/{tender}/acl", LLM)
    assert (tac5.status_code, tac5.json()["errorCode"]) == (403, "INSUFFICIENT_ROLE")
    assert (tac1.status_code, tac1.json()["errorCode"]) == (403, "INSUFFICIENT_ROLE")


async def test_sentinel_uuid_principal_is_also_admitted(
    acl: Acl, peer_url: Callable[[str], str]
) -> None:
    r = await _raw(
        peer_url, acl.tenant, f"/internal/tenants/{{t}}/tenders/{uuid4()}/acl/{uuid4()}",
        {"x-user-id": "00000000-0000-0000-0000-0000000000d1"},
    )  # fmt: skip
    assert r.status_code == 200


async def test_cache_staleness_after_sql_revoke_measured(
    acl: Acl, client: HttpTenderAccess
) -> None:
    """A revoke that bypasses TAC-3 (SQL: no cache DEL) stays readable by our client.

    Our client never sends ``?strong=true``; the peer documents a 30 s TTL. Measured once here.
    The ``?strong=true`` read, sent only by this test, sees the revoke at once.
    """
    tender, user = uuid4(), uuid4()
    await acl.grant(tender, user, "view")
    assert await client.level(acl.tenant, tender, user) == "view"  # cached now
    start = time.monotonic()
    await acl.soft_delete_sql(tender, user)
    assert await client.level(acl.tenant, tender, user) == "view"  # stale, from the cache
    async with httpx.AsyncClient(timeout=5) as c:
        strong = await c.get(
            f"{client._base_url}/internal/tenants/{acl.tenant}/tenders/{tender}/acl/{user}",
            params={"strong": "true"},
            headers={"x-tenant-id": str(acl.tenant), **LLM},
        )
    assert strong.json() == {"has_access": False}
    # the strong read re-warmed the cache with the negative answer; measure on a fresh key
    t2, u2 = uuid4(), uuid4()
    await acl.grant(t2, u2, "view")
    assert await client.level(acl.tenant, t2, u2) == "view"
    start = time.monotonic()
    await acl.soft_delete_sql(t2, u2)
    stale_for = None
    while time.monotonic() - start < 40:
        if await client.level(acl.tenant, t2, u2) is None:
            stale_for = time.monotonic() - start
            break
        await asyncio.sleep(1)
    print(f"\nTAC-4 stale-read window after SQL revoke: {stale_for} s")
    assert stale_for is not None and 5 <= stale_for <= 35
