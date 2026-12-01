"""Row 18: ONE ``principal_hash``; no salt keeps today's value, a salt makes it an HMAC (QR-3)."""

from __future__ import annotations

from uuid import UUID

from rag.domain.generation.refinement import principal_hash

T = UUID("0a3f0000-0000-7000-8000-000000000001")
P = UUID("0a3f0000-0000-7000-8000-0000000000b2")
# computed with hashlib / hmac over f"{tenant}:{principal}", outside the code under test
LEGACY = "0c1ae5e85a34924f89721c619c4266569136b99b8c967447936c692456fb78ea"
LEGACY_NO_PRINCIPAL = "021167deefe370a953620e489a2e7fa26321ab0a4d550e5f20f046e14026089b"
SALTED = "4c228c8da4484169a7ef4b9c8f43cf6d0705f27530f99055757af48482ede1b4"  # key b"s3cret"


def test_no_salt_returns_exactly_the_value_the_public_tenant_id_salt_gave() -> None:
    assert principal_hash(T, P, "") == LEGACY
    assert principal_hash(T, P) == LEGACY
    assert principal_hash(T, None, "") == LEGACY_NO_PRINCIPAL


def test_a_salt_makes_it_hmac_sha256_over_the_same_message() -> None:
    assert principal_hash(T, P, "s3cret") == SALTED
    assert principal_hash(T, P, "other") != SALTED and SALTED != LEGACY
    assert principal_hash(T, P, "s3cret") == principal_hash(T, P, "s3cret")  # cohorts still work


def test_there_is_one_definition() -> None:
    from rag.application.generation import refiner as g
    from rag.application.retrieval import refiner as r

    assert g.principal_hash is principal_hash and r.principal_hash is principal_hash
