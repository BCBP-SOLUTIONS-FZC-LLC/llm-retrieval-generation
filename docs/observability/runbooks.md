# Runbooks: llm-retrieval-generation alerts

One runbook per alert rule, named as LLD 16.4 names them (`LLM*`, LD-102; they were `Rag*` before). The rules are in `deploy/prometheus/llm-alerts.rules.yaml`, tested with `promtool` (`scripts/promtool-test.sh`) and rendered by the Helm chart when `prometheusRule.enabled` is set; metrics and the rules are **off by default** ([README](README.md)). Which of the 21 alerts of 16.4 have a rule, and what the others wait for, is in [`alert-coverage.md`](alert-coverage.md). Entries whose name is not one of the 21 (`LLMSweepJobFailed`, `LLMCacheFailureRate`, `LLMScopeStoreUnavailable`, `LLMAuditChainBreak`, `LLMStalledGenerations`, `LLMQuietAsyncRuns`, `LLMZombieRuns`, `LLMOrphanObjects`, `LLMScopeCacheEvictionFailed`, `LLMEntitlementsRefused`, `LLMPurgeIncomplete`, `LLMGatewayUnavailable`, `LLMWorkflowEngineUnavailable`, `LLMStreamFirstFrameSlow`) are this service's own, not final, and have no rule yet except `LLMSweepJobFailed` (the Job exit code), `LLMAuditChainBreak` (the verifier Job, SEV-1) and `LLMCacheFailureRate`, and `LLMScopeResolutionRaise` and `LLMSweepStale` (LLD names) are written. Each entry says what to watch (logs, database state, sweep exit codes) and which metric it uses.

Common starting points:

- Logs: structured JSON on stdout; follow `trace_id` and `request_id`. Content is never logged, so debug from ids in the database.
- Health: `GET /health`, `/live`, `/ready`. `/ready` returns 503 when `EVENTS_ENABLED=true` and an outbox relay has not yet polled successfully or has not completed a store round trip within `3 x OUTBOX_POLL_INTERVAL + 30 s` (`Relays.ready`); `/ready` is also 503 whenever `llm_corpus` or `llm_generation` does not accept a write transaction on its primary (an outage, a hung database, or a read-only standby) within 0.6 s: look for the `not_ready` log (`failed` names the databases, `causes` the exception types) and `ready_again`; the answer is cached for 1 s. `/live` and `/health` are unaffected, so a stalled relay or an outage leaves rotation without a restart. A relay hung inside a publish is bounded by `OUTBOX_PUBLISH_TIMEOUT`, not detected by the probe.
- Database: connect **direct to Postgres** as the DDL role for diagnosis (`docker compose exec postgres psql -U rag_admin -d llm_generation` locally); the app role cannot see other tenants' rows by design.
- Sweeps: `python -m rag.infrastructure.sweeps <name>`; exit `0` clean or skipped, `1` a tenant failed, `2` an alert, `64` usage.

## Availability

### LLMServiceUnavailable

**Meaning.** No replica is healthy.

**Triage.**
1. Pod status and recent restarts; check `/live`.
2. Startup refuses deliberately for bad configuration: `PG_BOUNCER_MODE` not exactly `true` (`ConfigError`), an unknown `APP_ENV`, a metrics domain outside the platform registry, an unreachable database at the initial pool ping (`pgcommon: initial ping failed`).
3. A migration was not applied before the new image: look for missing-relation errors from the first request.

**Mitigate.** Roll back the deploy or fix the named setting.

## Isolation

### LLMRLSViolation

See [`runbook-rls-cross-tenant.md`](../runbook-rls-cross-tenant.md).

### LLMScopeStoreUnavailable

Requests answering `503 SCOPE_STORE_UNAVAILABLE`. See [`runbook-scope-store-unavailable.md`](../runbook-scope-store-unavailable.md).

## Events

### LLMOutboxDeadLetters

Domain events are being lost to dead letters. See [`runbook-outbox-dead-letter.md`](../runbook-outbox-dead-letter.md).

### LLMConsumerDLQDepth

**Meaning.** Messages reached a queue's DLQ at the fourth receive.

**Triage.**
1. Which queue (`llm-document-rag-q`, `domainprofile-llm-invalidate-q`, `membership-rag-q`, `tender-rag-q`, `usage-rag-q`) and why: the consumer forwards **poison** (a non-UUID tenant such as `system`, a schema violation, a forged event) and acknowledges it; an unknown type is acknowledged and logged.
2. A handler that raises is redelivered, not dead-lettered by us; the queue's own redrive policy (five receives) is the backstop.
3. For a payload the producer changed, compare with `schemas/events/` and `api/asyncapi.yaml`.

**Mitigate.** Fix the producer or the handler; redrive from the DLQ once fixed.

## Data integrity

### LLMAuditChainBreak

**Rule (SEV-1, HLD 15.5).** The `audit-chain` verifier CronJob's Job failed (`kube_job_status_failed`, assumes kube-state-metrics). The verifier exits 2 on a chain break (a tamper signal, never self-healed) and 1 when a tenant could not be checked, and a failed Job cannot tell them apart, so a verifier crash, or a Job killed by its deadline or an out-of-memory, pages too: read `kubectl logs job/<job_name>` first. The page stays until the failed Job is deleted (`failedJobsHistoryLimit` keeps it and later clean runs do not remove it), which is intended for a tamper signal. A verifier that never runs or whose Job was deleted gives no series, so no page: [`LLMSweepStale`](#llmsweepstale) covers that. `LLMSweepJobFailed` excludes this Job, so one failure is one page. Then follow [`runbook-audit-chain-break.md`](../runbook-audit-chain-break.md).

### LLMStalledGenerations

**Meaning.** Artefacts stuck in `generating` or `pending`. The stalled sweep acts on **synchronous** runs only; an async run is never failed for being quiet (see `LLMQuietAsyncRuns`).

**Triage.**
1. Run `python -m rag.infrastructure.sweeps stalled-generations` and `orphan-artefacts` and read the outcome (`affected`, `failed_tenants`).
2. The orphan sweep needs a workflow engine to restart runs; with `TEMPORAL_ADDRESS` unset it **skips** (never a false verdict).
3. A long-form run with no Worker Pool will sit `pending` — that is the known gap, not an incident.
4. The sweep also restarts a stranded A-5 run on a `complete` artefact and, after a second failure, fails the run only.

### LLMQuietAsyncRuns

**Meaning.** The `quiet-async-runs` sweep (CronJob, every 15 minutes, exit code `2`) found a `generating` async run whose row and every section have had no write for `QUIET_ASYNC_RUN_SECONDS` (default 3,600). It reads the database only, so it cannot tell a lost workflow from a slow one. It alerts and changes nothing.

**Triage.**
1. The log line `ALERT quiet_async_run` names `tenant_id`, `run_id`, `artefact_id`, `stage` and `quiet_since`.
2. Is a long stage the cause? A stage 2 of many sections at five in parallel can run an hour; a tenant waiting for a slot, the facts step and the coherence pass also write no section. Raise `QUIET_ASYNC_RUN_SECONDS` if the alert is the pattern and not an incident.
3. Is the Worker Pool up (pods polling the run's queue, `llm-generation*` or `llm-extraction*`)? Temporal's UI shows the workflow under the run's `workflow_id` (`generation_runs.workflow_id`).
4. A workflow that is gone: restart it with W-8 (`POST /api/v1/operator/generations/{id}/rematerialise`, operator only, ticket required, the run's `tenant_id` in the body). It accepts a `generating` run; a live workflow answers `409`, so a healthy run is never started twice, and the new workflow continues from `current_stage` and skips every finished section.

### LLMZombieRuns

**Meaning.** The `zombie-runs` sweep (CronJob, hourly, exit code `2`) found a run parked in `suspended` or `awaiting_outline_approval` for `ZOMBIE_RUN_SECONDS` (default 3,600) whose workflow is not running: Temporal lost it, or it ended without the row hearing. Nothing else would ever reap it. It alerts and changes nothing (LLD §21.2, rev 2.165).

**Triage.**
1. The log line `ALERT zombie_run` names `tenant_id`, `run_id`, `artefact_id`, `status`, `failure_reason` and `waiting_since`. A run `suspended` with `tenant_suspended` or `quota_exhausted` is lost like any other: its pause would never end.
2. **Exit code 1, no alert, is not this.** It means the engine could not answer (the sweep never reads that as "not running") or a tenant failed: check `TEMPORAL_ADDRESS`, the namespace and the cluster before anything else.
3. A workflow that is gone and should go on: restart it with W-8 (`POST /api/v1/operator/generations/{id}/rematerialise`, operator only, ticket required, the run's `tenant_id` in the body). It continues from `current_stage` and re-arms the gate timer from `gate_expires_at`. A run nobody wants: cancel it (W-5).
4. Is it a pattern after a Temporal restore? Check the namespace first: a restore to an earlier point loses every workflow created after it, and the rows still say what they said.
5. The workers propose that the sweep restart lost runs itself; this LLD keeps it a human decision (open for the TL, rev 2.165).

### LLMOrphanObjects

**Meaning.** The `orphan-objects` sweep (CronJob, daily, exit code `2`) refused to delete a tenant's rendered section objects: `ALERT orphan_objects_not_deleted` with `unreferenced`, `aged` and a `reason`. It deletes nothing in that case. The reasons: *the tenant has no artefact row* (a purged tenant's leftovers, an unbound scope, or a restore that lost the tenant) and *most of its objects look orphaned* (over half of at least 20 aged objects, which is restore skew and not failed puts).

**Triage.**
1. Is a restore in progress or recent? Set `DR_MODE=true` (it disables this sweep) and follow the restore runbook: an object the restored database has not heard of yet is not garbage.
2. Purged tenant: `tenant_lifecycle` in `llm_corpus` says `purged` and the objects remain, so the purge's S3 step failed: re-run the tenant purge, do not delete by hand under this alert.
3. Otherwise compare a sample of the keys with `artefact_section_versions.content_ref` for the tenant. Nothing is deleted until a person has looked.
4. A clean run logs `orphan_objects_deleted` with a count and no alert: failed puts, collected after `ORPHAN_OBJECT_MIN_AGE_SECONDS` (24 h).

### LLMScopeCacheEvictionFailed

**Meaning.** `scope_cache_eviction_failed` (a warning, once per failed eviction): a collection write committed but Valkey could not drop the tenant's cached scope resolutions, so a stale scope can be served for up to the cache's 60 s (LLD §11.2). Most often Valkey is down, which also bypasses every cache.

**Triage.** Valkey reachable from the API pods? A burst of these around a freeze, a purge or a cutover is the case that matters; a steady trickle with Valkey up is a bug. `cache_unavailable` and the cache-failure metric tell the same story from the other side.

### LLMEntitlementsRefused

**Meaning.** `ALERT entitlements_refused`: ENT-I1 answered `401`, `403` or another `4xx`, so Entitlements is not admitting this service. Runs start on the last answer held for the tenant or on the plan, and never on "no grant" (LLD rev 2.159, 2.169). Only possible once `ENTITLEMENTS_BASE_URL` is set.

**Triage.** The mesh sidecar on the proposed Kubernetes namespace `llm-retrieval-generation` (LLD §20 OQ-118), the ServiceAccount `llm-retrieval-generation` and the pod label `app.kubernetes.io/name: llm-retrieval-generation`, and whether Entitlements has deployed its admission in this environment. Clear `ENTITLEMENTS_BASE_URL` to go back to the plan alone while it is fixed. `entitlements_unavailable` (a warning) is the same path for a timeout or a `5xx`.

### LLMOutboxLag

**Built (rev 2.160).** `deploy/helm/templates/prometheusrule.yaml`, off by default (`prometheusRule.enabled`): `platform_outbox_oldest_pending_age_seconds` (or the deprecated `platform_outbox_oldest_pending_age`, emitted until its sunset) above `prometheusRule.outboxOldestPendingSeconds` (300) for 2 minutes, severity sev3. The gauge is eventcommon's and is set by the relay, which runs only in the API pods, so it needs the ServiceMonitor on. It does not fire if the metric is not scraped at all.

**Meaning.** Events the Worker Pool wrote (`OutlineReady`, `SectionCompleted`, `GenerationCompleted`, ...) wait in `llm_generation.outbox_events`: the outbox relay runs only in the API pods (`rag_activity` may insert and nothing else), so worker events stop when the API pods are down.

**Triage (both databases: each has its own outbox and relay).** Alert on the age of the oldest unpublished row, not on a count.

**Meaning (general).** Unpublished rows are accumulating: the relay is down, SNS is unreachable, or `EVENTS_ENABLED` is false.

**Triage.**
1. `SELECT count(*), min(created_at) FROM outbox_events WHERE published_at IS NULL;` on **both** `llm_corpus` and `llm_generation` (each has its own outbox and relay).
2. Is `EVENTS_ENABLED=true` on the replicas? With it false nothing relays, silently.
3. `last_error` and `attempts` on the oldest rows; check `GENERATION_TOPIC_ARN` / `INDEX_TOPIC_ARN` and SNS reachability.
4. `/ready` goes 503 once a relay stops polling (a database or loop failure); a growing backlog with `/ready` still 200 points at SNS or a bad ARN, not the relay loop.

**Mitigate.** Fix the cause; the relay drains the backlog on its own. A row that exhausts `OUTBOX_MAX_ATTEMPTS` moves to `outbox_dead_letters`.

### LLMPurgeIncomplete

**Meaning.** A tender purge or tenant offboarding did not finish.

**Triage.**
1. `python -m rag.infrastructure.sweeps tenant-purge` (phase two) and `stalled-promotions`.
2. `DR_MODE=true` disables the tenant purge and the four destructive sweeps (orphan artefacts, stalled generations, retrieval sets, orphan objects) in the use case itself — confirm it is not set.
3. Known gap: tenant purge does not yet reach Valkey keys or evaluation samples (§21.1).

## Dependencies

### LLMGatewayUnavailable

**Meaning.** Model calls are failing.

**Behaviour.** Retrieval serves lexical-only with a degradation marker; generation answers `503`; a quota or residency refusal is surfaced as such and **never retried**. Token counting falls back to an over-estimate.

**Triage.** Gateway health and route configuration (this team owns the Gateway); `GATEWAY_BASE_URL`; the routes the client calls (`/v1/embeddings`, `/cohere/v2/rerank`, `/v1/chat/completions`, `/tokenize`, `/v1/models`) — all but `/v1/models` were confirmed against Agent Router v1.2.0 with `make test-gateway`, and the route configuration in use must still serve them (OQ-92/93).

### LLMWorkflowEngineUnavailable

**Meaning.** `503 WORKFLOW_ENGINE_UNAVAILABLE` on W-1, W-3..W-7, A-5.

**Triage.** `TEMPORAL_ADDRESS` set and reachable? Runs admitted before the outage stay `pending`; a repeat of the same `Idempotency-Key` (W-1/W-6) or `base_version_id` (A-5) starts them. A signal lost after a committed gate transition is recoverable by an operator through W-8 once the run is `generating` (alerted by `LLMQuietAsyncRuns`); before this revision it was **unrecoverable from here** for W-7 (W-8 refuses a `generating` run) — escalate to the Worker Pool owners.

## Performance

### LLMStreamFirstFrameSlow

`first_frame_latency_seconds` and `answer_first_token_seconds` rising. Check Gateway latency first (draft deadline 12 s for answers, 40 s for drafts), then retrieval stage durations (`retrieval_stage_duration_seconds` by `stage`), then PgBouncer saturation (`PG_MAX_CONNS` must equal the pool size).

## Quality and sweeps

### LLMRetrievalFailedVerdict

**Meaning.** A retrieval ended with verdict `failed`: both search halves (dense and lexical) were down (MD-14). Rule: any `llm_retrieval_generation_retrieval_verdict_total{verdict="failed"}` in 5 minutes, SEV-2.

**Triage.** `degradation_marker_total{stage="search"}` by reason; Qdrant reachability from the pods; the lexical store (Ingestion's table in the `llm_corpus` instance); the `retrieval_failed` log lines carry ids only.

### LLMEvidenceTierNotComputedRate

**Meaning.** More than 5% of sections over 15 minutes had evidence tier `NOT_COMPUTED`: verification is silently unavailable (SEV-3). Counted from `evidence_tier_total` of the API and of the Worker Pool.

**Triage.** Model Gateway availability for the verification calls (`tokens_total` by `task_class`), `claim_outcome_total`, the Worker Pool's logs; a Language Pack or Domain Profile with no verification settings.

### LLMRerankSkipRate

**Meaning.** More than 10% of rerank attempts over 15 minutes were skipped or failed, refusals excluded (`quota_refused`, `residency_refused` are a tenant's state). The denominator is the rerank stage's observation count (an assumption: the LLD names none). SEV-3.

**Triage.** `rerank_skipped_total` by `reason`; Gateway rerank route and the self-hosted reranker's capacity; a rise in `rerank` stage latency.

### LLMClaimOutcomeDoubling

**Meaning.** The share of `miscited` plus `unsupported` claims is more than double the same share a week earlier (HLD 15.5, SEV-3). The share, not the count, so a volume change does not fire it (an assumption).

**Triage.** A model profile or prompt change in the last week; `groundedness_band_total` by band; `verification_tier_total`; the packs published by Tender.

### LLMMalformedEventRate

**Meaning.** `platform_messages_failed_total{reason="malformed"}` rose in the last hour (SEV-3, LLD 16.4, rule written at D3). A message arrived on one of our queues that was not a valid envelope; the event library deletes it rather than dead-lettering it (LLD 12.2), so this counter is the only evidence it came. The 1 h window is an assumption: the LLD says "any occurrence" and gives none.

**Triage.** `by (queue)` on the counter says which queue; the `consumer` logs around the time; who publishes to that queue (a publisher that skipped `new_envelope`, or a subscription with raw message delivery on). Nothing can be replayed: ask the publisher to resend after the fix. A payload that is a valid envelope but fails our schema is a different path (`Poison`, to the DLQ, `LLMConsumerDLQDepth`).

### LLMResidencyDenial

**Meaning.** `llm_retrieval_generation_residency_denial_total` (or the `llm_retrieval_generation_workers_` twin) rose in the last hour (SEV-2, LLD 16.4, rule written at D3). The Gateway answered `residency_capacity` to a call made for a tenant whose `x-residency-mode` is `strict`, so a strict tenant's request failed (`503 RESIDENCY_CAPACITY`) because no in-region capacity was available. A compliance event, not a capacity one: the request is never served out of region. The counter has no tenant label (OBS-2); find the tenant from the `gateway_refused` log and the run's `failure_reason`. Assumed: the Gateway answers `residency_capacity` only for a residency refusal (peer contract, `docs/implementation-plan.md`).

**Triage.** In-region model capacity at the Gateway (its route configuration, not in this repo); whether the refusal is one tenant or all strict tenants; `degradation_marker_total{reason="residency_refused"}` for the rerank leg. Tell the security owner; do not relax the tenant's mode.

### LLMSweepJobFailed

**Meaning.** A sweep CronJob's Job failed (`kube_job_status_failed`). Exit 2 is an alert the sweep raises (quiet async runs, zombie runs; an audit-chain break has its own SEV-1 rule, [`LLMAuditChainBreak`](#llmauditchainbreak), and this rule excludes that Job); exit 1 is a tenant that failed. This rule cannot tell them apart. **Assumes kube-state-metrics is installed on the platform.** Severity sev2 is proposed, not the LLD's (the LLD makes audit integrity SEV-1).

**Triage.** `kubectl logs job/<job_name>` for the sweep's outcome line, then the entry for that sweep: [`LLMAuditChainBreak`](#llmauditchainbreak), [`LLMQuietAsyncRuns`](#llmquietasyncruns), [`LLMZombieRuns`](#llmzombieruns).

### LLMScopeResolutionRaise

**Meaning.** `llm_retrieval_generation_scope_violation_total{reason}` rose in the last 5 minutes (SEV-1, LLD 16.4: "structurally impossible; firing means `SCOPE-1` has a hole"). A guard in `corpusscope/filters.py` fired just before raising: `not_a_token` (a filter was asked for from something that is not a `ScopeToken`, `TypeError`) or `foreign_collection` (a collection that is not the token's, `FilterError`). A `FilterError` for "no active index generation" is a data state and is **not** counted. Window of 5 minutes is an assumption (the LLD says "any occurrence"). Counted in the API pods only: the hook is installed where the API builds its observer, not in the Worker Pool.

**Triage.** Page on-call and the security owner; the LLD freezes deploys on this alert. Find the caller from the traceback in the logs (the guard raises, so the request failed closed: no filter was built). Treat it as a code defect in whoever called `search_filter`, `count_filter`, `delete_filter`, `scroll_filter` or `mandatory_conditions` with a non-token or a collection from another token, until shown otherwise. Do not clear it by restarting.

### LLMSweepStale

**Meaning.** A sweep CronJob's `kube_cronjob_status_last_successful_time` is older than twice its schedule (SEV-3, LLD 16.4). The audit-chain verifier silently not running is indistinguishable from the chain being intact, so a stale `audit-chain` matters most. The schedules are the chart's **proposed** ones (`deploy/helm/values.yaml`, `cronjobs`), so the thresholds are an assumption: 10 min `stalled-generations`; 20 min `stalled-promotions`; 30 min `quiet-async-runs`, `tenant-purge`; 1 h `orphan-artefacts`; 2 h `zombie-runs`, `idempotency-keys`; 48 h the six daily sweeps. All thirteen sweeps have a CronJob. **Assumes kube-state-metrics** (as `LLMSweepJobFailed`). A CronJob that has never succeeded has no series and is not seen; a suspended one fires.

**Triage.** `kubectl get cronjob,job -n <namespace>` (proposed `llm-retrieval-generation`): suspended? Jobs failing (then `LLMSweepJobFailed` also fires: read the Job's logs and the sweep's own entry)? Jobs not being created (cluster, quota, `startingDeadlineSeconds: 300` missed)? A per-sweep advisory lock makes an overlapping run skip, so a long previous run can starve the next. If the schedule in the chart was changed, change the matching number in `llm-alerts.rules.yaml`.

### LLMCacheFailureRate

**Meaning.** `llm_retrieval_generation_cache_failure_total{op}` has been rising for 10 minutes (sev3). Not an LLD alert: the LLD gives no severity or threshold, so sev3 and "any rate for 10 minutes" are an assumption (TL decision). Valkey is failing and the cache is bypassed, so every search pays the source and a stale scope can be served after a missed eviction.

**Triage.** Valkey reachable from the API pods, its memory and connection limits, `op` (`get` or `set`). See [`LLMScopeCacheEvictionFailed`](#llmscopecacheevictionfailed), which reports the same outage from the eviction side.
