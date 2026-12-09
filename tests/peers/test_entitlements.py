"""ENT-I1 (``HttpEntitlementsReader``) against the real commercial-entitlements container.

INFRASTRUCTURE EMULATION, NOT CONTRACT: in production the mesh sidecar stamps the caller's
principal on the call; our client sends neither ``x-service-token`` nor ``X-Forwarded-Client-Cert``.
The compose peer has no ``ENT_I1_READ_PRINCIPALS`` set (so the XFCC path is off), so ``_mesh``
below is a tiny local reverse proxy that forwards to the real peer and adds ``x-service-token``
(the dev admission its middleware.go ``internalServiceRequired`` documents). Our client is the
real, unmodified class, pointed at the proxy. Nothing else is altered by the proxy.

Seeding: the not-found case needs no seed (fresh uuid4 tenant, no snapshot). The existing-tenant
case inserts one ``entitlement_snapshots`` row by SQL on ``commercial_entitlements`` (the peer has
no internal route that creates a snapshot without a live org-membership/catalog tenant; its own
first-read compute is not exercised here) and deletes it afterwards. SQL as the peer's superuser.
"""

from __future__ import annotations

import json
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest

from rag.application.workflows.entitlements import EntitlementsRefused
from rag.infrastructure.entitlements.client import ENT_I1_PATH, HttpEntitlementsReader

TIMEOUT = 8.0


@pytest.fixture(scope="module")
def _mesh(peer_url: Callable[[str], str]) -> Iterator[str]:
    """Mesh-sidecar emulation: forward to the real peer, adding ``x-service-token``."""
    upstream = peer_url("entitlements")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            headers = {
                k: v for k, v in self.headers.items() if k.lower() not in ("host", "connection")
            }
            headers["x-service-token"] = "mesh-sidecar-emulation"
            r = httpx.get(upstream + self.path, headers=headers, timeout=TIMEOUT)
            body = r.content
            self.send_response(r.status_code)
            self.send_header("content-type", r.headers.get("content-type", "application/json"))
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:  # silence
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture
async def snapshot(peer_dsn: Callable[[str], str]) -> AsyncIterator[Callable[..., object]]:
    """Insert a snapshot for a fresh tenant (SQL); every one is deleted at teardown."""
    dsn = peer_dsn("commercial_entitlements")
    made: list[UUID] = []

    async def make(flags: list[str]) -> UUID:
        tenant = uuid4()
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute(
                "insert into entitlement_snapshots (tenant_id, plan, feature_flags) "
                "values ($1, 'enterprise', $2::jsonb)",
                tenant,
                json.dumps(flags),
            )
        finally:
            await conn.close()
        made.append(tenant)
        return tenant

    yield make
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute("delete from entitlement_snapshots where tenant_id = any($1)", made)
    finally:
        await conn.close()


def _get(base: str, tenant: UUID, path: str = ENT_I1_PATH) -> httpx.Response:
    return httpx.get(
        base + path.format(tenant=tenant), headers={"x-tenant-id": str(tenant)}, timeout=TIMEOUT
    )


async def test_unknown_tenant_is_not_found_and_our_client_reads_it_as_no_grant(_mesh: str) -> None:
    tenant = uuid4()
    raw = _get(_mesh, tenant)  # the real shape, for the record
    assert raw.status_code == 404 and raw.json()["errorCode"] == "NOT_FOUND"
    assert raw.json()["detail"] == "no entitlement snapshot for tenant"
    assert await HttpEntitlementsReader(_mesh, TIMEOUT).feature_flags(tenant) is None


async def test_existing_tenant_flags_are_parsed(
    _mesh: str, snapshot: Callable[..., object]
) -> None:
    tenant = await snapshot(["dedicated_workflow_queue", "x"])  # type: ignore[misc]
    raw = _get(_mesh, tenant)
    assert raw.status_code == 200
    body = raw.json()
    assert isinstance(body["feature_flags"], list)
    assert {"tenant_id", "plan_code", "state", "model_tier", "limits", "cause"} <= body.keys()
    flags = await HttpEntitlementsReader(_mesh, TIMEOUT).feature_flags(tenant)
    assert flags == frozenset({"dedicated_workflow_queue", "x"})


async def test_existing_tenant_with_no_flags_is_an_empty_set_not_none(
    _mesh: str, snapshot: Callable[..., object]
) -> None:
    tenant = await snapshot([])  # type: ignore[misc]
    assert await HttpEntitlementsReader(_mesh, TIMEOUT).feature_flags(tenant) == frozenset()


async def test_a_wrong_route_is_route_not_found_and_a_refusal_not_no_grant(_mesh: str) -> None:
    """Base URL with a wrong prefix: the real peer answers 404 ROUTE_NOT_FOUND."""
    wrong = f"{_mesh}/wrong"
    tenant = uuid4()
    raw = _get(wrong, tenant)
    assert raw.status_code == 404 and raw.json()["errorCode"] == "ROUTE_NOT_FOUND"
    with pytest.raises(EntitlementsRefused):
        await HttpEntitlementsReader(wrong, TIMEOUT).feature_flags(tenant)


async def test_control_without_the_sidecar_the_peer_refuses_our_client_with_401(
    peer_url: Callable[[str], str],
) -> None:
    """Control: our unmodified client straight at the peer (no sidecar) is a 401 refusal."""
    base, tenant = peer_url("entitlements"), uuid4()
    raw = _get(base, tenant)
    assert raw.status_code == 401 and raw.json()["errorCode"] == "UNAUTHORIZED"
    with pytest.raises(EntitlementsRefused):
        await HttpEntitlementsReader(base, TIMEOUT).feature_flags(tenant)
