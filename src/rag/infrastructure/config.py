"""Service settings: every LLD §17 variable (exact names and defaults) plus infrastructure.

Environment variable names are the upper-cased field names. ``Settings`` extends
``fastapicommon.config.PlatformSettings`` so the platform fields (``APP_ENV``,
``OBSERVABILITY_DOMAIN``, ``PROBLEM_TYPE_BASE``, ...) come from the one base class.
"""

from __future__ import annotations

import re
from typing import Annotated, Self
from uuid import UUID

from fastapicommon.config import PlatformSettings
from pydantic import Field, SecretStr, field_validator, model_validator

import langconfig

COLLECTION_NAMESPACE_DEFAULT = "8d9d8e69-7546-4011-bf89-15ef4c822386"

# A misconfigured value must stop the process at startup, not surface later as a wrong answer:
# counts and durations are positive, shares are fractions, thresholds lie in [0, 1].
PosInt = Annotated[int, Field(gt=0)]
PosFloat = Annotated[float, Field(gt=0)]
Fraction = Annotated[float, Field(gt=0, lt=1)]
Unit = Annotated[float, Field(ge=0, le=1)]
Overfetch = Annotated[float, Field(ge=1)]


class ConfigError(RuntimeError):
    """Raised at startup when a setting would silently weaken a control."""


LOCAL_ENVIRONMENTS = ("local", "dev", "test")
# The environments the chart deploys (`APP_ENV`). Only these get the required-settings check: an
# unset `APP_ENV` is the library's empty default, which every unit test builds on.
DEPLOYED_ENVIRONMENTS = ("staging", "prod", "production")
"""Environments where the migration DSN may fall back to the application DSN."""


class Settings(PlatformSettings):
    """All configuration of the service. Defaults are LLD §17's design defaults (CFG-1)."""

    # --- platform overrides -------------------------------------------------------------
    app_name: str = "retrieval-generation"
    problem_type_base: str = "https://errors.bcbp.io"
    # §17: must exceed R-4's 90 s synchronous budget.
    request_timeout_seconds: PosFloat = 120.0
    # The platform metrics registry carries the "llm" domain from fastapicommon 0.6.0 (LLD OQ-103);
    # create_platform_app raises on any configured domain outside it, even with metrics off, so an
    # older library refuses OBSERVABILITY_DOMAIN=llm. Metrics stay off by default: set
    # OBSERVABILITY_DOMAIN=llm and ENABLE_METRICS=true to serve /metrics (Tier-3 names are
    # llm_retrieval_generation_*, LLD §16).
    enable_metrics: bool = False

    # --- LLD §17 ------------------------------------------------------------------------
    scope_token_ttl_seconds: PosInt = 600
    scope_cache_ttl_seconds: PosInt = 60
    grant_read_timeout_ms: PosInt = 100
    refiner_query_deadline_ms: PosInt = 150
    refiner_instruction_deadline_ms: PosInt = 3000
    rerank_deadline_ms: PosInt = 90
    rerank_max_in: PosInt = 20
    rerank_max_seq_tokens: PosInt = 256
    rrf_k: PosInt = 60
    context_output_reserve_fraction: Fraction = 0.25
    context_user_input_max_fraction: Fraction = 0.10
    provenance_excerpt_chars: PosInt = 240
    completeness_partial_threshold: Unit = 0.70
    # The nine settings below (to replica_lag_window_seconds) are declared and read by nothing in
    # this service (docs/remaining-work.md row 41). They stay as the LLD 17 variables. The Worker
    # Pool does NOT read the first six from the environment: its `tuning.py` holds the same
    # values as constants (its ADR-0004), so changing one here changes nothing there. Only
    # `FANOUT_MAX_GLOBAL` is an environment variable of the Worker Pool (its chart sets it to the
    # fleet cap per queue, WP-14, built there).
    fanout_max_per_document: PosInt = 5  # a constant in the Worker Pool's tuning.py (WP-7)
    activity_start_to_close_seconds: PosInt = 600  # a constant in the Worker Pool (WP-13)
    activity_heartbeat_seconds: PosInt = 30  # a constant in the Worker Pool (WP-13)
    activity_max_attempts: PosInt = 3  # a constant in the Worker Pool (WP-13)
    fanout_max_per_tenant: PosInt = 10  # enforced by the Worker Pool's TenantSlots, per queue
    # The cross-tenant bound (WP-14) is built in the Worker Pool as FANOUT_MAX_GLOBAL, a fleet cap
    # per queue; this copy is read by nothing here.
    fanout_max_global: PosInt = 100
    review_gate_days: PosInt = 30
    conflict_report_max: PosInt = (
        50  # deferred: LD-64 (the corpus-wide conflict check is not built)
    )
    refinement_retention_days: PosInt | None = None  # intentionally unset (D-28, OQ-20)
    dr_mode: bool = False
    promotion_timeout_seconds: PosInt = 86400
    tenant_purge_soak_days: PosInt = 7
    collection_namespace: str = COLLECTION_NAMESPACE_DEFAULT
    orphan_pending_seconds: PosInt = 300
    retrieval_set_orphan_min_age_days: PosInt = 30
    stalled_generating_seconds: PosInt = 900
    quiet_async_run_seconds: PosInt = 3600
    zombie_run_seconds: PosInt = 3600
    orphan_object_min_age_seconds: Annotated[int, Field(ge=3600)] = 86400
    """Floor of an hour: below it an object between its put and its commit could be deleted."""
    groundedness_partial_threshold: Unit = 0.70
    groundedness_supported_threshold: Unit = 0.95
    idempotency_ttl_seconds: PosInt = 3600
    sse_heartbeat_seconds: PosInt = 15
    page_limit_default: PosInt = 100
    page_limit_max: PosInt = 500
    extraction_sync_timeout_seconds: PosInt = 90
    # deferred: no replica routing is built, lexical reads use the primary (LLD 4.9;
    # docs/implementation-plan.md, slice 3 deviation 8)
    replica_lag_window_seconds: PosInt = 30

    # --- retrieval slice (design defaults, CFG-1; not LLD §17 variables) ---------------------
    refiner_query_enabled: bool = True  # flag ``llm.refiner.query`` (§10.5); on by default
    refiner_instruction_enabled: bool = True  # flag ``llm.refiner.instruction`` (§10.5)
    # The profile NEW generations get (a catalogue ref, "<id>@<version>"); interim, OQ-128. The
    # catalogue is a versioned JSON file shipped with the service; the path overrides it.
    embedding_profile: str = "en-nomic-embed-text@1"
    embedding_profiles_path: str = ""
    generation_context_window_tokens: PosInt = 128_000  # assumption: the Gateway catalogue has none
    mean_chunk_tokens: PosInt = 350
    candidate_overfetch: Overfetch = 1.5
    # --- generation slice (design defaults, CFG-1; the §8.1 routing figures are "carried in §17")
    verify_span_overlap: Unit = 0.60  # tier 1 below this routes to tier 2
    verify_entail_supported: Unit = 0.70  # tier 2 at or above: supported
    verify_entail_unsupported: Unit = 0.40  # tier 2 below: unsupported; between: tier 3
    verify_tier0_disagreement: Unit = 0.20  # tier 0 above this routes the claims up
    verify_tier0_sample_rate: Unit = 0.10  # the share of non-compliance sections diffed
    generation_answer_deadline_seconds: PosFloat = 12.0  # Gateway call: 2x the 6 s target (§14.3)
    generation_draft_deadline_seconds: PosFloat = 40.0  # 2x the 20 s target
    # GEN-3 writability probe (§14.3): no retry. Bounded so it stays a fast refusal (no inf).
    store_probe_timeout_seconds: Annotated[float, Field(gt=0, le=5, allow_inf_nan=False)] = 0.1
    # Not carried by the resolved scope yet (index_generations holds the chunker version).
    pipeline_parser_version: str = "unrecorded"
    pipeline_chunker_version: str = "unrecorded"
    # Ingestion's lexical table is not in this repo (DEP-5): its name is an assumption.
    lexical_chunks_table: str = "document_chunks"
    # Language routing is not built (LLD §5.7.16a row 5): a language with no langconfig entry, and
    # a pack with no language, are normalised as this one. Must be a configured language.
    lexical_default_language: str = "en"

    # --- Postgres: two instances (§4.1), PgBouncer transaction mode (§18.2) ---------------
    corpus_database_url: str = "postgresql://rag_app@localhost:5432/llm_corpus"
    generation_database_url: str = "postgresql://rag_app@localhost:5432/llm_generation"
    # DDL-privileged role, direct to Postgres, never through PgBouncer (advisory lock is
    # session-scoped). Empty: fall back to the application DSN.
    corpus_migration_database_url: str = ""
    generation_migration_database_url: str = ""
    # Kept a string on purpose: pgcommon parses booleans leniently and a typo silently turns
    # transaction-local GUCs into session-scoped ones (a cross-tenant leak). Exactly "true".
    pg_bouncer_mode: str = "true"
    # Must equal PgBouncer's pool_size for the db/user pair (§18.2).
    pg_max_conns: PosInt = 10
    # LLD §18.1 runs eventcommon.apply_schema from the init container, not every replica.
    outbox_apply_schema_on_startup: bool = False
    # Directory holding corpus/ and generation/ migration sets; empty: the repo's migrations/.
    migrations_dir: str = ""

    # --- other stores and peers ---------------------------------------------------------
    valkey_url: str = "redis://localhost:6379/0"
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str = ""
    s3_bucket: str = "rag-artefacts"
    s3_region: str = "eu-west-1"
    s3_endpoint_url: str = ""
    s3_kms_key_id: str = ""
    # Empty: no engine is wired, the async entry points answer 503 WORKFLOW_ENGINE_UNAVAILABLE and
    # the orphan sweep / quota consumer refuse rather than report (fail closed, like every port).
    temporal_address: str = ""
    temporal_namespace: str = "llm-generation"  # LLD §9.1
    temporal_task_queue: str = "llm-generation"
    # WP-10: dedicated queues for enterprise-tier and strict-residency tenants (names are ours).
    temporal_task_queue_enterprise: str = "llm-generation-enterprise"
    temporal_task_queue_strict: str = "llm-generation-strict"
    temporal_task_queue_extraction: str = "llm-extraction"
    temporal_task_queue_extraction_enterprise: str = "llm-extraction-enterprise"
    temporal_task_queue_extraction_strict: str = "llm-extraction-strict"
    # mTLS to the cluster (the Workflow Engine team's, workers LLD WF-3). All empty: no TLS (local).
    # A cert needs its key. The system certificate store is trusted (no CA path, WE-3).
    # One client cert per caller.
    temporal_tls_cert_path: str = ""
    temporal_tls_key_path: str = ""
    gateway_base_url: str = "http://model-gateway.internal"
    tender_base_url: str = "http://tender.internal"
    iam_base_url: str = "http://iam.internal"
    """Org & Membership (I-8); also the fallback for the two below when one route fronts all IAM."""
    tender_acl_base_url: str = ""
    """IAM's Tender ACL service (TAC-4); empty uses ``iam_base_url``."""
    user_profile_base_url: str = ""
    """IAM's User Profile service (``llm-context``); empty uses ``iam_base_url``."""
    entitlements_base_url: str = ""
    """Commercial Entitlements (ENT-I1), read at a long run's start to choose its queue. Empty means
    the plan alone decides, with no alert. Set it in an environment only once Entitlements has
    deployed its admission of this service there and Platform has confirmed the mesh sidecar on
    the Kubernetes namespace ``llm-retrieval-generation`` (LLD OQ-118): until then every call would
    be refused."""
    entitlements_timeout_ms: PosInt = 800
    """ENT-I1 client timeout: short, because a run start waits on it (one read, no retry)."""
    # Most recipients one start call (W-1, W-6, A-5, A-6) may name, 422 above it (Tender's reply of
    # 9 December 2026, F3). The per-plan values override the default; A-6 takes the plan where
    # the header is present, else the default. 1000 is the request model's own bound
    # (domain/workflows/recipient_cap.py).
    recipient_cap: Annotated[int, Field(ge=1, le=1000)] = 50
    recipient_cap_starter: Annotated[int, Field(ge=1, le=1000)] | None = None
    recipient_cap_pro: Annotated[int, Field(ge=1, le=1000)] | None = None
    recipient_cap_enterprise: Annotated[int, Field(ge=1, le=1000)] | None = None
    # The Model Gateway's wire details live here, not in the code, so a different gateway is a
    # configuration change. The task classes (the seven virtual model names) are the contract and
    # stay constants. Defaults are Agent Router's (it serves rerank as Cohere's v2 API).
    gateway_chat_path: str = "/v1/chat/completions"
    gateway_embeddings_path: str = "/v1/embeddings"
    gateway_rerank_path: str = "/cohere/v2/rerank"
    gateway_tokenize_path: str = "/tokenize"
    gateway_models_path: str = "/v1/models"
    gateway_tenant_header: str = "x-tenant-id"
    gateway_residency_header: str = "x-residency-mode"
    gateway_plan_header: str = "x-plan"
    gateway_preferred_model_header: str = "x-preferred-model"

    # --- events: relay, consumers, sweeps (§12, §18.3, §21.2) -----------------------------------
    # Off by default so a replica without AWS (tests, local) starts. When true the relays and
    # every consumer whose queue URL is set run in process (EVT-8).
    # Outbox and SQS tuning is not here: it is eventcommon's own OUTBOX_* / SQS_* variables, parsed
    # by ``infrastructure/events/config.py`` (poll interval, batch size, attempts, publish timeout,
    # concurrency, handler timeout, ...). Settings holds topology and the redrive threshold.
    events_enabled: bool = False
    aws_region: str = "eu-west-1"
    aws_endpoint_url: str = ""  # an emulator (LocalStack) for CI and local runs
    generation_topic_arn: str = ""  # llm-generation-events
    index_topic_arn: str = ""  # llm-index-events
    document_queue_url: str = ""  # llm-document-rag-q
    domainprofile_queue_url: str = ""  # domainprofile-llm-invalidate-q
    iam_membership_queue_url: str = (
        ""  # membership-rag-q: TenantStateChanged + TenantMembershipsPurged + MembershipRevoked
    )
    tender_queue_url: str = ""  # tender-rag-q
    usage_queue_url: str = ""  # usage-rag-q
    # LD-110: the progress forwarder. The queue name is ours and assumed; both must be set to run.
    stream_queue_url: str = ""  # llm-generation-stream-q, a subscriber of llm-generation-events
    stream_base_url: str = ""  # the Workflow Stream Gateway; route in forwarder.py
    # LD-86: a message dead-letters at the fourth receive. eventcommon forwards a message whose
    # receive count *exceeds* this value, so 3 makes the fourth receive the one that is
    # forwarded; the queue's own redrive policy (five) is the backstop.
    sqs_max_receive_count: PosInt = 3
    quota_resume_batch_size: PosInt = 10  # LD-70: a value the LLD leaves open
    # QR-3 (LLD §4.6.1): the secret salt of ``principal_hash`` on the refinement tables. Empty keeps
    # the unsalted hash of tenant and principal (a deployment that sets none is no worse than
    # before); set, the hash is a keyed HMAC, so a cohort can still be counted but a principal
    # cannot be re-identified from the table alone. Never log it.
    # Keys a MAC on every scope-cache entry: without it, anyone who can write to Valkey can forge a
    # scope (the token's own hash is an unkeyed SHA-256). Empty only for local runs; required when
    # deployed.
    scope_cache_hmac_key: SecretStr = SecretStr("")
    principal_hash_salt: SecretStr = SecretStr("")  # a secret (QR-3): never shown in a repr or dump
    # Completion-pass settings (rev 2.179), each a design default and not an LLD §17 variable.
    # #5: the Valkey socket connect and read timeout, so a hung cache is a miss in milliseconds, not
    # the request timeout. Must stay far below ``request_timeout_seconds``.
    valkey_timeout_ms: PosInt = 250
    # #72: R-4 checks S3 before it spends model money; the probe result is cached per process.
    extraction_s3_probe_timeout_seconds: PosFloat = 1.0
    extraction_s3_probe_ttl_seconds: PosInt = 10
    # #90: a tier-1 correction is applied only at or above this span overlap and with at least this
    # many content tokens. UNMEASURED defaults (like LLD §8.1's other thresholds): tightening is
    # the conservative direction, because a wrong correction lifts the evidence tier.
    verification_correction_min_overlap: Fraction = 0.75
    verification_correction_min_content_tokens: PosInt = 5
    # This service's own service-account id on system-initiated audit entries (§4.6.3, OQ-108).
    service_account_id: str = "00000000-0000-7000-8000-4c4c4d000010"
    processed_events_retention_days: PosInt = 8
    destructive_ledger_retention_days: PosInt = 90  # EVT-16: longer than any effect horizon
    outbox_prune_older_than_days: PosInt = 7
    graph_checkpoint_max_age_hours: PosInt = 24
    # Sweeps (§18.8): their own small pools, never the request pools. The enumeration DSNs log
    # in as a member of ``rag_sweeper`` (migration 0003): the only role that may list tenants.
    sweep_pool_max_conns: PosInt = 2
    corpus_sweep_database_url: str = ""
    generation_sweep_database_url: str = ""

    @field_validator(
        "gateway_chat_path",
        "gateway_embeddings_path",
        "gateway_rerank_path",
        "gateway_tokenize_path",
        "gateway_models_path",
    )
    @classmethod
    def _gateway_path(cls, value: str) -> str:
        if not value.startswith("/") or " " in value:
            raise ValueError("must be an absolute URL path such as /v1/embeddings")
        return value

    @field_validator(
        "gateway_tenant_header",
        "gateway_residency_header",
        "gateway_plan_header",
        "gateway_preferred_model_header",
    )
    @classmethod
    def _gateway_header(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9-]+", value):
            raise ValueError("must be an HTTP header name (letters, digits and hyphens)")
        return value.lower()

    @field_validator("lexical_default_language")
    @classmethod
    def _lexical_language_is_configured(cls, value: str) -> str:
        if value not in langconfig.languages():
            raise ValueError(f"must be one of {langconfig.languages()}")
        return value

    @field_validator("collection_namespace")
    @classmethod
    def _namespace_is_a_uuid(cls, value: str) -> str:
        UUID(value)  # collection ids are UUIDv5 over this namespace; a bad one fails every C-I1
        return value

    @field_validator(
        "corpus_database_url",
        "generation_database_url",
        "corpus_migration_database_url",
        "generation_migration_database_url",
        "corpus_sweep_database_url",
        "generation_sweep_database_url",
    )
    @classmethod
    def _dsn_is_postgres(cls, value: str) -> str:
        if value and not value.startswith(("postgresql://", "postgres://")):
            raise ValueError("must be a postgresql:// DSN (or empty where it is optional)")
        return value

    def _missing_when_deployed(self) -> list[str]:
        """What a staging or production process must have, so a missing key stops the start.

        Left optional, each of these fails silently: an unset queue URL skips that consumer (a
        freeze, a purge or a revocation is never consumed), no Temporal address makes every async
        route answer 503, and no KMS key drops the object encryption context.
        """
        queues = {
            "DOCUMENT_QUEUE_URL": self.document_queue_url,
            "DOMAINPROFILE_QUEUE_URL": self.domainprofile_queue_url,
            "IAM_MEMBERSHIP_QUEUE_URL": self.iam_membership_queue_url,
            "TENDER_QUEUE_URL": self.tender_queue_url,
            "USAGE_QUEUE_URL": self.usage_queue_url,
        }
        required = {
            "TEMPORAL_ADDRESS": self.temporal_address,
            "S3_KMS_KEY_ID": self.s3_kms_key_id,
            "QDRANT_API_KEY": self.qdrant_api_key,
            "PRINCIPAL_HASH_SALT": self.principal_hash_salt.get_secret_value(),
            "SCOPE_CACHE_HMAC_KEY": self.scope_cache_hmac_key.get_secret_value(),
        }
        problems = [
            f"{name} is required in {self.environment!r}" for name, v in required.items() if not v
        ]
        if not self.events_enabled:
            problems.append(f"EVENTS_ENABLED must be true in {self.environment!r}")
        problems.extend(
            f"{name} is required in {self.environment!r}" for name, v in queues.items() if not v
        )
        defaults = type(self).model_fields
        for name in ("gateway_base_url", "tender_base_url", "iam_base_url"):
            if getattr(self, name) == defaults[name].default:
                problems.append(f"{name.upper()} still has its placeholder default")
        return problems

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        problems: list[str] = []
        if not (self.corpus_database_url and self.generation_database_url):
            problems.append("CORPUS_DATABASE_URL and GENERATION_DATABASE_URL are required")
        if self.page_limit_default > self.page_limit_max:
            problems.append("PAGE_LIMIT_DEFAULT must not exceed PAGE_LIMIT_MAX")
        if self.request_timeout_seconds <= self.extraction_sync_timeout_seconds:
            problems.append(
                "REQUEST_TIMEOUT_SECONDS must exceed EXTRACTION_SYNC_TIMEOUT_SECONDS (§17)"
            )
        if self.context_output_reserve_fraction + self.context_user_input_max_fraction >= 1:
            problems.append("the context output reserve and user-input shares must sum to below 1")
        if self.verify_entail_unsupported > self.verify_entail_supported:
            problems.append("VERIFY_ENTAIL_UNSUPPORTED must not exceed VERIFY_ENTAIL_SUPPORTED")
        if self.groundedness_partial_threshold > self.groundedness_supported_threshold:
            problems.append(
                "GROUNDEDNESS_PARTIAL_THRESHOLD must not exceed ..._SUPPORTED_THRESHOLD"
            )
        if self.events_enabled and not (self.generation_topic_arn and self.index_topic_arn):
            problems.append("EVENTS_ENABLED requires GENERATION_TOPIC_ARN and INDEX_TOPIC_ARN")
        if self.environment in DEPLOYED_ENVIRONMENTS:
            problems.extend(self._missing_when_deployed())
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def tender_acl_url(self) -> str:
        """Where TAC-4 is called: its own service, else the shared IAM address."""
        return self.tender_acl_base_url or self.iam_base_url

    def user_profile_url(self) -> str:
        """Where ``llm-context`` is read: its own service, else the shared IAM address."""
        return self.user_profile_base_url or self.iam_base_url

    def migration_dsn(self, instance: str) -> str:
        """The DDL DSN for ``"corpus"`` or ``"generation"``.

        Outside ``local`` / ``dev`` / ``test`` it must be set: the application DSN goes through
        PgBouncer, and the migration runner's advisory lock is session-scoped.
        """
        app, migration = {
            "corpus": (self.corpus_database_url, self.corpus_migration_database_url),
            "generation": (self.generation_database_url, self.generation_migration_database_url),
        }[instance]
        if not migration and self.environment not in LOCAL_ENVIRONMENTS:
            raise ConfigError(
                f"{instance.upper()}_MIGRATION_DATABASE_URL is required when APP_ENV is "
                f"{self.environment!r}: the application DSN goes through PgBouncer"
            )
        return migration or app


def assert_isolation_config(settings: Settings) -> None:
    """Refuse to start unless ``PG_BOUNCER_MODE`` is exactly ``"true"`` (§4.8.1, §18.1, ISO-11).

    With a GUC provider set and ``pgbouncer_mode`` false, pgcommon injects the tenant GUC
    session-scoped and PgBouncer hands that backend to the next client with ``app.tenant_id``
    still bound. The match is exact: ``"True"`` and ``"yes"`` fail.
    """
    if settings.pg_bouncer_mode != "true":
        raise ConfigError(
            f"PG_BOUNCER_MODE must be exactly 'true' (got {settings.pg_bouncer_mode!r}): "
            "any other value leaves tenant GUCs session-scoped behind PgBouncer"
        )
