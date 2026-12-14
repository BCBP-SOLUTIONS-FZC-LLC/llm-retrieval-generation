# Alert coverage: LLD 16.4's 21 alerts

Rules: `deploy/prometheus/llm-alerts.rules.yaml`. Tests: `deploy/prometheus/tests/alerts.test.yaml` (`scripts/promtool-test.sh`, `prom/prometheus:v2.55.1`). The SLI recording rules (16.1) are in `deploy/prometheus/llm-slo.rules.yaml`, the dashboard in `deploy/grafana/llm-retrieval-generation-slo.json` (written, not loaded into Grafana).

| Alert | State | Input, or what is missing |
|---|---|---|
| `LLMRetrievalFailedVerdict` | written, tested | `retrieval_verdict_total{verdict="failed"}` |
| `LLMEvidenceTierNotComputedRate` | written, tested | `evidence_tier_total` (API and Worker Pool prefixes) |
| `LLMRerankSkipRate` | written, tested | `rerank_skipped_total`; denominator assumed (`retrieval_stage_duration_seconds_count{stage="rerank"}`) |
| `LLMClaimOutcomeDoubling` | written, tested | `claim_outcome_total`; "rate" read as share of claims |
| `LLMOutboxLag` | written, tested | `platform_outbox_oldest_pending_age_seconds`, falling back to the deprecated `platform_outbox_oldest_pending_age` (eventcommon 0.5+) |
| `LLMOutboxDeadLetters` | written, tested, caveat | counts `platform_dlq_messages_total{operation="outbox_publish"}` (1 h window); no gauge of the table, so a row that stays unseen is missed |
| `LLMServiceUnavailable` | written, tested | `platform_http_requests_total` (`error_class`) |
| `LLMConsumerDLQDepth` | written, tested | `platform_dlq_depth{queue}` |
| `LLMVerificationCostShare` | NOT written, BLOCKED-ON-DECISION | The LLD gives "its cost budget" no number. Question: what share of tokens may tier 2 and 3 take over 24 h? (`verification_tier_total` and `tokens_total` exist) |
| `LLMGroundednessLeftTail` | NOT written, BLOCKED-ON-DECISION | The LLD gives no number for "shifting". Question: which bands (`groundedness_band_total` has `<0.50`, `0.50-0.70`, `0.70-0.95`, `>=0.95`) and what week-on-week change? |
| `LLMScopeResolutionRaise` | written, tested | `scope_violation_total{reason}`, incremented by `corpusscope.filters.set_violation_hook` just before the SCOPE-1 guards raise (`not_a_token`, `foreign_collection`); "no active index generation" is a data state and is not counted; window 5 m assumed; API pods only |
| `LLMResidencyDenial` | written, tested, caveat | `residency_denial_total` (gateway client, `strict` only, no labels); window 1 h assumed; assumes the Gateway's `residency_capacity` code means a residency refusal |
| `LLMRetryCapHit` | NOT built here: owned by llm-retrieval-generation-workers | the retry loop is the Worker Pool's (this repo stores only `auto_retry_count`); its counter and rule belong in that repo |
| `LLMMalformedEventRate` | written, tested, caveat | eventcommon's `platform_messages_failed_total{reason="malformed"}` (no new metric); window 1 h assumed |
| `LLMSweepStale` | written, tested, caveat | `kube_cronjob_status_last_successful_time`, twice each CronJob's chart schedule (the schedules are the chart's proposed ones: assumption); **assumes kube-state-metrics**; all 13 sweeps have a CronJob; a never-succeeded CronJob has no series |
| `LLMCrossTenantAccessUntracked` | CLOSED-BY-TEST (no rule, no counter) | structurally unreachable: the W-8 route body has `min_length=1` on `ticket_ref` and `operator.py` refuses an empty or whitespace-only ticket before it starts the workflow or writes `cross_tenant_access`; no other `admin_readonly` read exists here. Pinned by `tests/unit/test_d4_w8_ticket.py`; a counter would stay zero |
| `LLMRLSViolation` | NOT written | a probe: the 19.5 suite run continuously against production under a probe tenant (`ops/rls_check` is a drill, not that probe) |
| `LLMPurgeQueueAge` | NOT written | SQS `ApproximateAgeOfOldestMessage` on the purge queue (CloudWatch, the platform's exporter) |
| `LLMRefinerEditRate` | NOT written | calibration: the D-34 threshold, and the metric (`refiner_edit_rate`, OQ-22) |
| `LLMGroundednessAbsolute` | NOT written | inactive pending calibration (D-23, D-26) |
| `LLMRecallBelowSLO` | NOT written | inactive pending the golden set (D-23); gauge `eval_recall_at_20` not built |

Also written, not one of the 21: `LLMAuditChainBreak` (SEV-1, HLD 15.5: a failed `audit-chain` verifier Job, `kube_job_status_failed`, **assumes kube-state-metrics**; it pages on a verifier crash as well as on a chain break, and `LLMSweepJobFailed` excludes that Job so one failure is one page; the page clears only when the failed Job is deleted, and a verifier that never runs gives no series, which `LLMSweepStale` covers).

Also written, not one of the 21: `LLMSweepJobFailed` (`kube_job_status_failed`; **assumes kube-state-metrics**), which covers every sweep except the audit-chain verifier (quiet runs, zombie runs and the rest: a failed Job; the verifier has `LLMAuditChainBreak`), while `LLMSweepStale` covers a sweep that stops succeeding.

Also written, not one of the 21: `LLMCacheFailureRate` (`cache_failure_total{op}`; the LLD gives no severity or threshold, so sev3 and 10 min sustained are an assumption, a TL decision).

Assumptions: the `service="retrieval-generation"` label of the platform series is `settings.app_name` (verified on a local `/metrics`); the rules carry no namespace label (rev 2.185), so they match the Jobs in any namespace, the proposed `llm-retrieval-generation` included; a counter's first increment after a deploy may not register in `increase()` (a series that starts at 1), so `LLMRetrievalFailedVerdict` can miss the first failed verdict after a restart.
