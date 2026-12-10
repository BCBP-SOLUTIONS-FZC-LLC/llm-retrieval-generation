"""Our stream forwarder (LD-110/LD-116) against the real Workflow Stream Gateway.

Real container, real Valkey, real routing.yaml; the client under test is the real
``StreamGatewayForwarder``. No seeding is needed: tenants, users and events are fresh uuid4 values
per test (streams live in the gateway's Valkey and expire; no other agent reads these ids).
Tickets and SSE use the gateway's own public routes (``POST /api/v1/stream/tickets``,
``GET /api/v1/stream``).

Gateway source (commit 67c7bca): ``middleware/internalauth.go`` (role ``iam-system`` in
x-tenant-roles, else 401), ``caller_identity.go`` (the caller is the SPIFFE URI of
``X-Forwarded-Client-Cert``), ``usecase/fanout.go`` (caller check, ``recipients`` required).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import pytest

from rag.infrastructure.events.consumers import Poison
from rag.infrastructure.stream.forwarder import StreamGatewayForwarder

from ._stream import Sse, envelope, ids, post, system_headers, to_user

pytestmark = pytest.mark.asyncio

PAYLOAD = {"artefact_id": str(uuid4()), "sections_done": 2}  # a progress event as we publish it


@pytest.fixture
def base(peer_url: Callable[[str], str]) -> str:
    return peer_url("stream-gateway")


# (a) our forwarder, as it is


@pytest.fixture
def via_mesh(peer_url: Callable[[str], str]) -> str:
    """The gateway behind a test double of the mesh sidecar (stamps our SPIFFE identity)."""
    return peer_url("mesh-proxy")


@pytest.mark.xfail(
    strict=True,
    reason="FINDING D1: gateway answers 401 problem+json 'missing or invalid internal caller "
    "identity' to our role llm-system (it needs iam-system); the forwarder raises Poison. "
    "Fixed by gateway PR #15 (INTERNAL_CALLER_ROLES): pin the image that carries it, then "
    "remove this marker",
)
async def test_forwarder_gets_a_2xx_for_a_progress_event(via_mesh: str) -> None:
    """With the mesh identity present, the only thing left in the way is the role (D1)."""
    tenant, user = ids()
    await StreamGatewayForwarder(via_mesh).forward(envelope(tenant, to_user(user, **PAYLOAD)))


async def test_forwarder_is_really_refused_with_401_and_parks_the_event(base: str) -> None:
    """Control for the finding: what the forwarder really does today (with recipients present)."""
    tenant, user = ids()
    with pytest.raises(Poison, match="refused the event with 401"):
        await StreamGatewayForwarder(base).forward(envelope(tenant, to_user(user, **PAYLOAD)))


async def test_forwarder_event_without_recipients_is_also_401_not_400(base: str) -> None:
    """Our payload (no ``recipients``) never reaches the payload check: the role check is first."""
    tenant, _ = ids()
    with pytest.raises(Poison, match="401"):
        await StreamGatewayForwarder(base).forward(envelope(tenant, dict(PAYLOAD)))


# (b) what the gateway really returns, per caller role and payload


def _problem(response: Any) -> dict[str, Any]:
    return dict(json.loads(response.text))


async def test_llm_system_with_recipients_is_401(base: str) -> None:
    tenant, user = ids()
    r = await post(base, envelope(tenant, to_user(user)), system_headers(tenant, "llm-system"))
    assert r.status_code == 401
    assert _problem(r)["detail"] == "missing or invalid internal caller identity"


async def test_llm_system_without_recipients_is_401(base: str) -> None:
    tenant, _ = ids()
    r = await post(base, envelope(tenant, dict(PAYLOAD)), system_headers(tenant, "llm-system"))
    assert r.status_code == 401
    assert _problem(r)["code"] == "unauthorized"


async def test_iam_system_with_recipients_but_no_mesh_certificate_is_403(base: str) -> None:
    tenant, user = ids()
    r = await post(base, envelope(tenant, to_user(user)), system_headers(tenant, "iam-system"))
    assert r.status_code == 403
    assert _problem(r)["detail"] == "the caller may not publish events for this source"


async def test_iam_system_with_mesh_certificate_but_no_recipients_is_400(base: str) -> None:
    tenant, _ = ids()
    r = await post(
        base, envelope(tenant, dict(PAYLOAD)), system_headers(tenant, "iam-system", mesh=True)
    )
    assert r.status_code == 400
    assert "recipients is required" in _problem(r)["detail"]


async def test_iam_system_with_mesh_certificate_and_empty_recipients_is_200_and_dropped(
    base: str,
) -> None:
    tenant, user = ids()
    env = envelope(tenant, {"recipients": [], **PAYLOAD})
    async with Sse(base, tenant, user) as sse:
        r = await post(base, env, system_headers(tenant, "iam-system", mesh=True))
        frames = await sse.settle()
    assert r.status_code == 200 and r.text == ""
    assert frames == []  # accepted, delivered to nobody


async def test_iam_system_with_mesh_certificate_and_recipients_is_200(base: str) -> None:
    tenant, user = ids()
    r = await post(
        base, envelope(tenant, to_user(user)), system_headers(tenant, "iam-system", mesh=True)
    )
    assert r.status_code == 200


# (c) control: the gateway delivers an accepted event to the named user's SSE stream


async def test_accepted_event_shows_on_the_users_sse_stream(base: str) -> None:
    tenant, user = ids()
    env = envelope(tenant, to_user(user, **PAYLOAD))
    async with Sse(base, tenant, user) as sse:
        r = await post(base, env, system_headers(tenant, "iam-system", mesh=True))
        frames = await sse.settle()
    assert r.status_code == 200
    (frame,) = frames
    assert frame["event"] == "llm.GenerationProgressed"
    assert json.loads(frame["data"])["id"] == str(env.id)


async def test_event_for_another_user_is_not_on_this_users_stream(base: str) -> None:
    tenant, user = ids()
    other = str(uuid4())
    async with Sse(base, tenant, user) as sse:
        await post(
            base, envelope(tenant, to_user(other)), system_headers(tenant, "iam-system", mesh=True)
        )
        frames = await sse.settle()
    assert frames == []


# (d) redelivery of the same envelope id


@pytest.mark.xfail(
    strict=True,
    reason="FINDING D3: gateway does not de-duplicate by envelope id: both POSTs answer 200 and "
    "the user's SSE stream gets two frames for the one envelope id",
)
async def test_redelivered_envelope_is_one_sse_frame(base: str) -> None:
    tenant, user = ids()
    env = envelope(tenant, to_user(user, **PAYLOAD))
    async with Sse(base, tenant, user) as sse:
        for _ in range(2):
            r = await post(base, env, system_headers(tenant, "iam-system", mesh=True))
            assert r.status_code == 200
        frames = await sse.settle()
    assert len(frames) == 1


async def test_redelivered_envelope_really_makes_two_frames_with_different_ids(base: str) -> None:
    tenant, user = ids()
    env = envelope(tenant, to_user(user, **PAYLOAD))
    async with Sse(base, tenant, user) as sse:
        for _ in range(2):
            r = await post(base, env, system_headers(tenant, "iam-system", mesh=True))
            assert r.status_code == 200
        frames = await sse.settle()
    assert len(frames) == 2
    assert {json.loads(f["data"])["id"] for f in frames} == {str(env.id)}
    assert frames[0]["id"] != frames[1]["id"]  # the SSE ids are stream positions, not envelope ids
