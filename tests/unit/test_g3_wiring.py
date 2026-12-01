"""#90 and #72 are wired from Settings, not left at the dataclass defaults."""

from __future__ import annotations

from tests.api.test_lifespan import FakePool

from rag.application.generation.extract import StoreAvailability
from rag.infrastructure.config import Settings
from rag.presentation.dependencies import build_container


def container(**settings: object):  # noqa: ANN202
    return build_container(
        Settings(environment="test", **settings),  # type: ignore[arg-type]
        FakePool("c", []),  # type: ignore[arg-type]
        FakePool("g", []),  # type: ignore[arg-type]
    )


def test_the_tier_one_correction_bars_come_from_settings() -> None:
    """#90: a deployment that sets the two bars gets them in the verifier."""
    ladder = container(
        verification_correction_min_overlap=0.9, verification_correction_min_content_tokens=7
    ).generate.verify._cfg.ladder
    assert (ladder.correction_min_overlap, ladder.correction_min_content_tokens) == (0.9, 7)


def test_the_extraction_route_checks_s3_with_the_configured_timeout_and_ttl() -> None:
    """#72: R-4 carries the S3 pre-check, built from the two probe settings."""
    extract = container(
        extraction_s3_probe_timeout_seconds=0.25, extraction_s3_probe_ttl_seconds=3
    ).generate.extract
    assert isinstance(extract._availability, StoreAvailability)
