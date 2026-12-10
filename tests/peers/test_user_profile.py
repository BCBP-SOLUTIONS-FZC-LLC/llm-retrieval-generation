"""Our ``HttpUserContext`` (llm-context, layer 3) against the real iam-user-profile container.

Seeding (all through the peer's own routes, no SQL): ``POST /api/v1/internal/users`` as
``iam-system`` (identity), ``PUT /api/v1/users/{id}/llm-preferences`` as the user (preferred model,
tone, templates, context documents). Every test uses fresh uuid4 tenant and user ids and deletes
its user with ``DELETE /api/v1/internal/users/{id}`` (iam-system).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from uuid import UUID, uuid4

import httpx
import pytest

from rag.application.generation.ports import UserContext
from rag.domain.shared.identity import RequestIdentity
from rag.infrastructure.iam.llm_context import HttpUserContext

SYSTEM = {"x-user-id": "iam-system", "x-tenant-roles": "iam-system"}


def _llm_system(tenant: UUID) -> dict[str, str]:
    return {"x-user-id": "llm-system", "x-tenant-roles": "llm-system", "x-tenant-id": str(tenant)}


class Seeded:
    def __init__(self, base: str, tenant: UUID, user: UUID) -> None:
        self.base, self.tenant, self.user = f"{base}/api/v1", tenant, user

    def raw(
        self, tenant: UUID | None = None, user: UUID | None = None, **headers: str
    ) -> httpx.Response:
        h = headers or _llm_system(tenant or self.tenant)
        return httpx.get(
            f"{self.base}/internal/users/{user or self.user}/llm-context", headers=h, timeout=10
        )

    def identity(self, tenant: UUID | None = None, user: UUID | None = None) -> RequestIdentity:
        return RequestIdentity(tenant or self.tenant, user or self.user)


@pytest.fixture
async def seeded(peer_url: Callable[[str], str]) -> AsyncIterator[Seeded]:
    base = peer_url("user-profile")
    tenant, user = uuid4(), uuid4()
    s = Seeded(base, tenant, user)
    tid = {"x-tenant-id": str(tenant)}
    r = httpx.post(
        f"{s.base}/internal/users",
        headers={**SYSTEM, **tid, "Idempotency-Key": str(uuid4())},
        json={
            "user_id": str(user),
            "tenant_id": str(tenant),
            "email": f"u{user}@example.io",
            "display_name": "Alice",
            "job_title": "Engineer",
        },
        timeout=10,
    )
    assert r.status_code == 200, r.text
    r = httpx.put(
        f"{s.base}/users/{user}/llm-preferences",
        headers={"x-user-id": str(user), "x-tenant-roles": "member", **tid},
        json={
            "preferred_model": "claude-opus-4-7",
            "writing_tone": "formal",
            "templates": ["t1"],
            "context_documents": ["d1"],
            "expected_version": 1,
        },
        timeout=10,
    )
    assert r.status_code == 200, r.text
    yield s
    httpx.delete(f"{s.base}/internal/users/{user}", headers={**SYSTEM, **tid}, timeout=10)


async def test_real_llm_context_is_parsed_into_layer_3_text(seeded: Seeded, peer_url) -> None:  # type: ignore[no-untyped-def]
    """PASSED expected: the real body (display_name, job_title, writing_tone, templates,
    context_documents, preferred_model) becomes our layer-3 text; caller is llm-system."""
    got = await HttpUserContext(peer_url("user-profile")).get(seeded.identity())
    assert got == UserContext(
        "Name: Alice\nJob title: Engineer\nPreferred tone: formal\nTemplate: t1\n"
        "Context document: d1",
        "claude-opus-4-7",
    )


def test_control_real_body_shape_and_llm_system_is_admitted(seeded: Seeded) -> None:
    """Control: llm-system is admitted (200) and the body has exactly the documented keys."""
    r = seeded.raw()
    assert r.status_code == 200
    assert set(r.json()) == {
        "user_id", "preferred_model", "writing_tone", "templates", "context_documents",
        "credentials", "display_name", "job_title", "locale", "timezone", "deleted",
    }  # fmt: skip
    # every field our client reads is present with the type it expects
    body = r.json()
    assert isinstance(body["templates"], list) and isinstance(body["context_documents"], list)


def test_control_admission_and_header_rules(seeded: Seeded) -> None:
    """Control: a plain member is 403, missing tenant header is 401."""
    member = seeded.raw(
        **{
            "x-user-id": str(seeded.user),
            "x-tenant-roles": "member",
            "x-tenant-id": str(seeded.tenant),
        }
    )
    assert member.status_code == 403
    assert (
        seeded.raw(**{"x-user-id": "llm-system", "x-tenant-roles": "llm-system"}).status_code == 401
    )


async def test_unknown_user_is_a_defaults_object_our_client_reads_as_none(
    seeded: Seeded, peer_url
) -> None:  # type: ignore[no-untyped-def]
    """The peer never 404s (200 + empty defaults); our 404 branch is not reached but the
    result is the same: layer 3 is None."""
    unknown = uuid4()
    r = seeded.raw(user=unknown)
    assert r.status_code == 200
    assert r.json()["preferred_model"] == "" and r.json()["templates"] == []
    assert (
        await HttpUserContext(peer_url("user-profile")).get(seeded.identity(user=unknown)) is None
    )


async def test_wrong_tenant_is_a_defaults_object_not_a_404(seeded: Seeded, peer_url) -> None:  # type: ignore[no-untyped-def]
    """RLS hides the user under another tenant: 200 + defaults, so layer 3 is None."""
    other = uuid4()
    r = seeded.raw(tenant=other)
    assert r.status_code == 200 and r.json()["display_name"] == ""
    assert (
        await HttpUserContext(peer_url("user-profile")).get(seeded.identity(tenant=other)) is None
    )


async def test_deleted_user_does_not_reach_the_prompt(seeded: Seeded, peer_url) -> None:  # type: ignore[no-untyped-def]
    """A deleted user contributes no layer 3. The peer answers 200 with the scrubbed row and
    ``deleted: true`` (iam-user-profile PR #80); our client reads the flag, not the name."""
    d = httpx.delete(
        f"{seeded.base}/internal/users/{seeded.user}",
        headers={**SYSTEM, "x-tenant-id": str(seeded.tenant)},
        timeout=10,
    )
    assert d.status_code in (200, 204)
    got = await HttpUserContext(peer_url("user-profile")).get(seeded.identity())
    assert got is None


async def test_control_deleted_user_is_flagged_and_scrubbed(seeded: Seeded, peer_url) -> None:  # type: ignore[no-untyped-def]
    """Control: what the peer really returns for a deleted user: the flag, and the placeholder."""
    httpx.delete(
        f"{seeded.base}/internal/users/{seeded.user}",
        headers={**SYSTEM, "x-tenant-id": str(seeded.tenant)},
        timeout=10,
    )
    body = seeded.raw().json()
    assert body["deleted"] is True and body["display_name"] == "Deleted user"
    assert await HttpUserContext(peer_url("user-profile")).get(seeded.identity()) is None


def test_control_a_live_user_is_not_deleted(seeded: Seeded) -> None:
    assert seeded.raw().json()["deleted"] is False
