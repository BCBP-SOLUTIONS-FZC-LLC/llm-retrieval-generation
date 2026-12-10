# Completion score (a counted sheet, not an estimate)

Written 2 December 2026, before the second completion pass. Every figure below is counted from the item lists in this file; none is a rough guess. Statuses come from `docs/remaining-work.md` (row numbers), the LLD §16.4 alert table, LLD §16.2 and the triage reports of 2 December.

**Rule for what may be built:** only what the LLD, the HLD or the repository states. A value no document gives (a threshold, a budget, a probe tenant, a network destination, a peer's contract) is **BLOCKED-ON-INPUT**; it is never filled in. An item owned by another team or by infrastructure is **EXCLUDED** from the denominator. An item closed by a recorded decision or a pinning test counts as **resolved**.

The score weights are those of the earlier estimate: code 50%, readiness 25%, verification 25%. The earlier figures (67%, about 80%, 86 to 88%) were estimates (readiness in particular was a rough count of built items) and do not reproduce from this sheet; this sheet replaces them.

## Part A. Code (weight 50%)

Universe: the 232 in-scope LLD rule ids (239 less 8 that are not code, counted at the 1 December scan), plus the 40 open code-level items that scan found (26 behaviour gaps, 6 LLD-deferred features, 4 decisions, 4 others), less the 4 rule ids that were then not built or partial counted inside the 232. Formula used before and kept: `(built rule ids + resolved open items) / (built rule ids + open items found)` = `(228 + resolved) / 268`.

Resolved of the 40, now: 18 of the 26 behaviour-gap rows (rows 1, 2, 4, 5, 6, 8, 9, 11, 12, 14, 15, 18, 19, 23, 24, 25 done; rows 20 and 21 closed by decision). The 6 deferred and 4 decision items are unchanged.

**Now: (228 + 18) / 268 = 91.8%.**

Still open in this part, with the missing input: row 7 (the Gateway's refusal signal), row 10 (engine tags: the user's go), rows 16 and 17 (Tender's condition shape and a language source), row 22 (`last_indexed_at` from Ingestion, a replica DSN), row 26 (IAM's recording of a cross-tenant read), row 13 (a decision), row 3 (Ingestion's C-I7 and C-I10).

**Grounded ceiling: 91.8%.** Nothing in this part can be built without an assumed contract. Row 51 (dead code) is not one of the 40 and does not move this figure.

## Part B. Operational readiness (weight 25%)

Universe: the 21 alerts of §16.4, the metrics of §16.2 that this repository owns and that are not yet built, and rows 29 to 41 of `docs/remaining-work.md`. Excluded (not ours): `LLMRetryCapHit` (Worker Pool), the metrics llm-retrieval-generation-workers or eventcommon already own (`section_duration_seconds`, `workflow_activity_retries_total`, `retry_cap_hit_total`, `event_published_total`, `event_consumed_total`), the two metrics the LLD names no metric for (sweep `last_successful_run`, the malformed-event count: already served by `kube_cronjob_status_last_successful_time` and `platform_messages_failed_total`), and row 38 (Platform).

| Group | Items in the denominator | Resolved now | Open, with the missing input |
|---|---|---|---|
| Alerts | 20 (21 less `LLMRetryCapHit`) | 13: the 12 built (`LLMRetrievalFailedVerdict`, `LLMScopeResolutionRaise`, `LLMEvidenceTierNotComputedRate`, `LLMRerankSkipRate`, `LLMOutboxLag`, `LLMOutboxDeadLetters`, `LLMServiceUnavailable`, `LLMSweepStale`, `LLMConsumerDLQDepth`, `LLMClaimOutcomeDoubling`, `LLMResidencyDenial`, `LLMMalformedEventRate`) and `LLMCrossTenantAccessUntracked` (closed by a test) | `LLMRefinerEditRate` (D-34 number; OQ-22), `LLMPurgeQueueAge` (no SQS age metric exists; CloudWatch or a new gauge, neither stated), `LLMRLSViolation` (probe tenant, suite subset, cadence), `LLMVerificationCostShare` (cost budget), `LLMGroundednessLeftTail` (definition of the tail), `LLMGroundednessAbsolute` (calibration, D-23 and D-26), `LLMRecallBelowSLO` (golden set, D-23) |
| Metrics (§16.2) | 6 | 0 | `coherence_conflict_total` (**buildable**); `sections_per_document` (no type or buckets), `retrieval_duration_seconds` whole-request form (no labels; decision), `availability_ratio` (no formula), `eval_recall_at_20` and `groundedness_score` (D-23, D-26), `refiner_edit_rate` (OQ-22) |
| Deploy rows 29 to 41 | 12 (13 less row 38) | 6 (rows 29, 32, 33, 34, 35, 41) | row 30 (the Prometheus Operator is not stated for the target cluster), row 31 (Platform's Temporal address), row 36 (probe tenant), row 37 (destinations not named), row 39 (the tag-based build, support window and distribution job need a first v1.0.0 and the Worker Pool's repository), row 40 (Dependabot disabled on purpose, org policy) |

**Now: 19 / 38 = 50.0%.**

Grounded ceiling: `coherence_conflict_total` is buildable (+1). Row 40 is already decided (deliberately disabled, commit 69fde78, CHANGELOG): counted resolved once the stale README and `.claude/operations.md` wording is fixed (+1). **21 / 38 = 55.3%.** The rest is blocked on the inputs named above.

## Part C. Verification against real or emulated components (weight 25%)

Universe: 11 components. A component counts when a test in the repository runs against the real or an emulated instance (its scope is noted). A fake does not count.

| Component | Now | Test | Can be added from the repository? |
|---|---|---|---|
| Postgres 19 | yes | `tests/e2e`, `tests/integration/test_migrations.py` | already |
| Qdrant | yes | `tests/integration/test_qdrant_scope.py` and others | already |
| Valkey | yes (tenant eviction only) | `tests/integration/test_valkey_tenant_eviction.py` | already |
| Temporal | yes (the client adapter only) | `tests/integration/test_temporal_real_server.py` | already |
| Gateway (Agent Router) | yes (in front of a stub model only) | `tests/gateway/` (not run by CI) | already |
| SNS and SQS | yes (the usage-feed forwarder only) | `scripts/usage-feed-e2e.sh` | already; a relay round trip adds depth, not a component |
| S3 | no (a mock client) | `tests/unit/test_artefact_content_store.py` | **yes**: floci exposes S3 and `scripts/init-floci.sh` creates the bucket |
| A real embedding, rerank and chat model | no (run once by hand, no test) | none | **yes, if the local model stack runs**: `make gateway-up-vllm` and `gateway-up-ollama` exist |
| Tender | no | fakes, assumed contract | no |
| IAM | no | fakes, assumed contract | no |
| Ingestion | no | assumed contract | no |

**Now: 6 / 11 = 54.5%.** **Grounded ceiling: 8 / 11 = 72.7%** (S3 on floci; a real local model, only if the stack runs and the `[DONE]` and `finish_reason` checks pass per backend, otherwise 7 / 11 = 63.6%).

## Overall

| | Now | Grounded ceiling |
|---|---|---|
| Code (50%) | 91.8% | 91.8% |
| Readiness (25%) | 50.0% | 55.3% |
| Verification (25%) | 54.5% | 72.7% (63.6% without the real model) |
| **Overall** | **0.5 × 91.8 + 0.25 × 50.0 + 0.25 × 54.5 = 72.0%** | **0.5 × 91.8 + 0.25 × 55.3 + 0.25 × 72.7 = 77.9%** (76.3% without the real model) |

**The grounded ceiling is about 78%, below the 86 to 88% the earlier estimate promised.** The difference is readiness: the earlier 85% counted seven alerts, ten metrics, network egress and a probe as buildable, and each of those needs a value or a contract no document gives. Closing the gap needs the inputs below, not more work.

## Inputs that would move the score (each is someone's to give)

| Input | From | Moves |
|---|---|---|
| The D-34 threshold, the cost budget number, the tail definition, the calibration and golden set (D-23, D-26), OQ-22 | TL, Tender | up to 5 alerts (Part B) |
| An SQS queue-age signal (CloudWatch or a gauge) for `LLMPurgeQueueAge` | TL, Platform | 1 alert |
| A probe tenant, the suite subset, the cadence and the signal for `LLMRLSViolation` | TL, IAM, Platform | 1 alert, row 36 |
| Types, labels and buckets for `sections_per_document`, `retrieval_duration_seconds` (whole), `availability_ratio` | TL (LLD addition) | 3 metrics |
| Whether the target cluster runs the Prometheus Operator; the Temporal address; egress destinations | Platform | rows 30, 31, 37 |
| The Gateway's refusal signal for `ENTITLEMENT_UNAVAILABLE`; IAM's recording of a cross-tenant read; Ingestion's `last_indexed_at` | Gateway team, IAM, Ingestion | rows 7, 26, 22 |
| Tender's contracts, IAM's, Ingestion's | those teams | 3 verification components |

If the TL accepts a specific value for an item above (and says so), it moves from blocked to buildable and the sheet is recomputed.

## Result of the second pass (2 December 2026, after the builders)

Every grounded item was built and checked; the ceiling above was reached.

| Item | Result | Evidence |
|---|---|---|
| `coherence_conflict_total{fact_key}` | built | `tests/unit/test_h1_coherence_conflict.py` (2 tests, seen failing first); §16.2 text in LLD rev 2.180 |
| Row 40 (Dependabot) | resolved: deliberately disabled, wording corrected | README, `.claude/operations.md`; commit 69fde78 and CHANGELOG line recorded the decision |
| S3 verified | yes, on floci's S3 (not real AWS KMS or IAM) | `tests/integration/test_h2_s3_artefact_store_floci.py` (4 tests, passed twice) |
| A real model verified | yes: vLLM CPU embed (384) and rerank; Ollama chat with `[DONE]` and `finish_reason` `stop` and `length`; Ollama embed (768). Not vLLM chat, not Bedrock | `tests/realmodel/` (11 tests; they skip without `REALMODEL_GATEWAY_URL`; run with `make test-realmodel`) |
| Relay to SNS to SQS to a consumer | verified on floci (a redelivered id applied once) | `tests/integration/test_h2_events_floci_roundtrip.py` (2 tests) |

| | Start of the pass | After the pass |
|---|---|---|
| Code (50%) | 91.8% | 91.8% |
| Readiness (25%) | 50.0% (19 / 38) | 55.3% (21 / 38) |
| Verification (25%) | 54.5% (6 / 11) | 72.7% (8 / 11) |
| **Overall** | **72.0%** | **77.9%** |

The remaining distance to 86% is the blocked list above: each item there needs a value or contract that a person or team has not given. Nothing was filled in.
