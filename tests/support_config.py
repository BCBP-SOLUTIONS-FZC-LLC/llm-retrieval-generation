"""A production configuration that satisfies every required setting."""

from __future__ import annotations

from typing import Any

from pydantic import SecretStr

PRODUCTION: dict[str, Any] = {
    "environment": "prod",
    "events_enabled": True,
    "generation_topic_arn": "arn:aws:sns:eu-west-1:1:g",
    "index_topic_arn": "arn:aws:sns:eu-west-1:1:i",
    "document_queue_url": "http://q/document",
    "domainprofile_queue_url": "http://q/domainprofile",
    "iam_membership_queue_url": "http://q/membership",
    "tender_queue_url": "http://q/tender",
    "usage_queue_url": "http://q/usage",
    "temporal_address": "temporal:7233",
    "s3_kms_key_id": "alias/rag",
    "qdrant_api_key": "k",
    "principal_hash_salt": SecretStr("salt"),
    "scope_cache_hmac_key": SecretStr("scope-key"),
    "gateway_base_url": "http://gateway.llm:1975",
    "tender_base_url": "http://tender.tender:8080",
    "iam_base_url": "http://iam.iam:8080",
}
