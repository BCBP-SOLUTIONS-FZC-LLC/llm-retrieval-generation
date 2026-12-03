"""A staging or production process refuses to start with what would otherwise fail silently."""

from __future__ import annotations

import pytest
from pydantic import SecretStr, ValidationError
from tests.support_config import PRODUCTION

from rag.infrastructure.config import Settings


def test_a_complete_production_configuration_starts() -> None:
    Settings(**PRODUCTION)


@pytest.mark.parametrize(
    "missing",
    [
        "document_queue_url",
        "domainprofile_queue_url",
        "iam_membership_queue_url",
        "tender_queue_url",
        "usage_queue_url",
        "temporal_address",
        "s3_kms_key_id",
        "qdrant_api_key",
    ],
)
def test_a_missing_required_setting_stops_the_start(missing: str) -> None:
    with pytest.raises(ValidationError, match=missing.upper()):
        Settings(**{**PRODUCTION, missing: ""})


def test_an_empty_scope_cache_key_stops_the_start() -> None:
    with pytest.raises(ValidationError, match="SCOPE_CACHE_HMAC_KEY"):
        Settings(**{**PRODUCTION, "scope_cache_hmac_key": SecretStr("")})


def test_an_empty_salt_stops_the_start() -> None:
    with pytest.raises(ValidationError, match="PRINCIPAL_HASH_SALT"):
        Settings(**{**PRODUCTION, "principal_hash_salt": SecretStr("")})


def test_events_must_be_on() -> None:
    with pytest.raises(ValidationError, match="EVENTS_ENABLED"):
        Settings(**{**PRODUCTION, "events_enabled": False})


@pytest.mark.parametrize("peer", ["gateway_base_url", "tender_base_url", "iam_base_url"])
def test_a_peer_still_at_its_placeholder_stops_the_start(peer: str) -> None:
    default = Settings.model_fields[peer].default
    with pytest.raises(ValidationError, match="placeholder"):
        Settings(**{**PRODUCTION, peer: default})


@pytest.mark.parametrize("environment", ["", "local", "dev", "test"])
def test_other_environments_keep_their_defaults(environment: str) -> None:
    Settings(environment=environment)
