# Reply to the Worker Pool's asks

From `llm-retrieval-generation`, 2 December 2026. Answers `llm-workers/docs/asks-of-retrieval-generation.md` (75 lines, 16 numbered asks and section 4). Every answer says what was **built** (with its test), **answered** (with the file and line it rests on), or **blocked** (with who owns the missing piece), and whether it is **pushed** or only local.

## What is pushed and what is not

| Thing | State |
|---|---|
| Tag `engine-v1.3.2` on `7d72479` (`origin/main`) | **Pushed**, 2 December. It carries 1.3.1 and 1.3.2 |
| PR #28 (engine 1.4.0, LLD rev 2.179, the completion pass) | Open, CI green, waiting for an `llm-team` approval |
| Engine 1.5.0 (`load_facts`), the FC-12 fix, LD-120 | Committed locally on a second branch, **not pushed**, not in any tag |

So the tag you can use today is `engine-v1.3.2`. **It still has the FC-12 bug** (item 2): until a later tag carries the fix, keep the grant in your real-engine harness. Items 3 and the 1.4.0 changes arrive in the next tag, after #28 and the second branch merge.

## 1. Blocking

### 1. The engine tag (FC-7): BUILT, pushed
- `engine-v1.3.2` is cut on `7d72479`. `ENGINE_API_VERSION` is `1.3.2` there (checked in `src/rag/engine/__init__.py` at that commit). It includes `domain` in the known keys (1.3.1), `dedicated_queue` (1.3.2), and `x-payer` on every Gateway call (`ee759e0`, checked: `engine-v1.3.0` does not send it).
- Pushing a tag runs nothing: `release.yml` fires only on `v1.2.3`-style tags.
- Your staged change was verified on `ee759e0`; 1.3.2 adds only `dedicated_queue` to the known keys, but please re-run on the tag as you planned.
- **Go-live order (FC-16):** (1) this tag, (2) the workers re-pin to it, (3) only then the usage feed goes live. Nothing is switched on today: the feed is built (`src/usage_feed`) but its AWS topic and queue are not provisioned (deferred), so no call is being dropped now. The pinned 1.1.0 sends no `x-payer`, so step 2 must precede step 3.
- The next tag will be **1.5.0**, after #28 and the second branch merge. It will carry 1.4.0 (`ContentIntegrityFailure`, `capability`) and 1.5.0 (`load_facts`).

### 2. `run_extraction` fails as `rag_activity` (FC-12): BUILT, local (not in the tag)
- Root cause confirmed, as you found. `CorpusTenderGate.require_open` and `require_collections_open` (`probes.py`) ran `SELECT ... FOR SHARE` on `collections`; a row lock needs `UPDATE` and `rag_activity` has `SELECT` only (`migrations/corpus/0002:233`; no later migration grants more).
- **We removed the lock rather than widen the grant.** LLD COL-14 said the lock made a closing `UPDATE` wait for an admission in flight, but the gate reads `llm_corpus` in its own transaction and the artefact is written in `llm_generation`; the two databases share no transaction, so the lock was released at the gate's own commit and held across nothing. A close that commits afterwards is caught by the archive consumer (ART-7) and a run in flight completes. LLD COL-14 is corrected and LD-120 records it (not signed off by the TL).
- Test: `tests/repository/test_i1_tender_gate_as_activity.py` runs both gate methods **as `rag_activity`** on the real corpus schema, with an open tender and a closed one (`TENDER_CLOSED`). It failed first with `InsufficientPrivilegeError: permission denied for table collections` and passes now.
- **Lock sweep.** Every `FOR UPDATE`, `FOR SHARE` and `SKIP LOCKED` in `src/rag` was checked against what `rag_activity` can do. The engine's own statements (`generation_runs`, `artefacts`, `artefact_sections`, `fact_conflicts`) are all on tables where `rag_activity` holds `UPDATE`. The gate was the only broken one. Statements in the sweeps and the outbox relay run as other roles and were not checked against `rag_activity`.
- Until the tag that carries this: keep your harness grant. After it: drop the grant and keep the extraction test.

### 3. A read of a run's facts (FC-4, WOQ-23, ADR-0003 gap 7): BUILT, local (engine 1.5.0)
- `load_facts(ctx: RunContext) -> Sequence[FactView]`, exported from `rag.engine`. `FactView(fact_key: str, value: str)` is a frozen, stdlib-only dataclass in `llm_models.workers`, so the plain types stay Temporal-safe. The contract snapshot `engine_api_v1.json` is updated (additive: 1.4.0 to 1.5.0).
- Returns the artefact's **current** facts; superseded ones are excluded. Runs in a read-only transaction under the run's tenant and takes no lock.
- A missing run, or another tenant's run, raises `RunGone`. **A terminal run raises `RunTerminal`**, copying `record_facts`. The LLD does not say whether a read of a terminal run should be refused; if you need to read facts after the run ends, tell us and we will relax it.
- Tests (`tests/repository/test_i1_load_facts.py`, real Postgres): two facts come back; after a regeneration the new facts and not the superseded; another tenant's run raises `RunGone`; a terminal run raises `RunTerminal`.
- The LLD basis is WP-16 and §6.1/§9: stage 2 receives stage 1's facts as context. The workers keep them out of Temporal history, as you wrote.

### 4. The Temporal namespace per environment (FC-1): ANSWERED, blocked on Platform
- Our LLD says the namespace is `llm-generation` (LLD lines 230, 3713 and 3734). The HLD says "dedicated LLM Temporal namespaces" (plural) and names none. Our chart sets `TEMPORAL_NAMESPACE: llm-generation` for every environment and `TEMPORAL_ADDRESS` empty.
- Your chart's `llm-generation-<env>` is, in your own files, "our proposed pattern" (`values-dev.yaml` comment); the names belong to Platform (PL-9) and no document gives them. **We have not copied your proposal into our chart**, because that would be a guess that looks like an agreement. Agreed in principle: one name per environment, written in both charts. When Platform names them, we change our overlays and LLD together.
- A mismatch fails silently today. Neither chart enforces agreement.

## 2. Contract confirmations

### 5. Search attributes at start (FC-2): ANSWERED, not built
Agreed: we set `TenantId`, `RunKind`, `ArtefactId` and `RunStatus` in `start_workflow` once Platform registers them (PL-8). Setting an unregistered attribute fails the start, so we will not set them before that. We have not changed `client.py` and will add a test against the real Temporal dev server when we do.

### 6. Usage correlation id (FC-3): ANSWERED, deferred
Agreed in principle (our rev 2.170; TL-4). Waiting on the Gateway to confirm the field name; it needs an engine change and a tag. Nothing built now.

### 7. Entitlement denial must not look like quota (FC-13): ANSWERED, blocked
We do not know the status or header the Gateway uses for `ENTITLEMENT_UNAVAILABLE`, and whether it can send anything other than 429 is unverified (TL-5, deferred). We will not guess one. When the Gateway team names it, the engine types it and you map it to a retryable error with backoff and no suspension, as you proposed. Our `remaining-work.md` row 7 stays open.

### 8. `regime` and `structure` (FC-14): ANSWERED
- What the LLD says (rev 2.178): optional **opaque strings**, up to 256 characters, a NUL refused, kept exactly as sent; recorded on the run. Tender says a person sets them (OQ-123, HLD D-38).
- We found **no enumerated value set** for them in our LLD or the HLD. So we cannot confirm they are codes. **Treat them as free text** and use the payload codec as the control, recorded in your ADR-0006. We will tell you if Tender later defines a code list.

### 9. Can a run start with `tender_id` null (FC-15): ANSWERED
No. `StartGenerationCommand` (W-1) and `StartExtractionCommand` (W-6) both declare `tender_id: UUID` as required (`application/workflows/start.py:96` and `:115`). We found no other call that starts a workflow (callers: `start.py:225`, `bridges.py:75`, `operator.py:83`, the orphan sweep). A tender-less artefact is a short-form answer (R-2, A-6) and has no workflow. Our rule ART-10 (rev 2.179) also lets W-3 to W-7 handle a tender-less run defensively, but none can be created today, so a `tender_id=None` test on your side is not needed yet.

### 10. Extraction and the freeze (FC-6): CONFIRMED
`PauseTenantRuns` (`application/workflows/freeze.py:56`) pauses every `generating` async run of the tenant that has a `workflow_id` (line 77); it does not filter by run kind, so extraction is included. Intended. `resume` goes to the run's own `workflow_id`.

### 11. Things you read as built (FC-8): CONFIRMED, each checked
- Zombie sweep as an alert only: the `zombie-runs` sweep (`sweeps/runner.py:188`), automatic restart declined (ASYNC-8).
- `403 PLAN_NOT_RECOGNISED`: in the error taxonomy (`domain/shared/errors.py:21`).
- `LLMOutboxLag`: a rule in `deploy/prometheus/llm-alerts.rules.yaml:66`.
- `ProfileUnavailable` and `ProfileVersionNotFound`: engine errors (`engine/errors.py:94,105`).
- `MembershipRevoked` and the departments consumer: built (`events/consumers.py`).
- Regeneration-start recovery: built (rev 2.156; not re-read in this pass).
Your recovery of a lost run (quiet-async alert, your reconcile loop, W-8 by an operator) matches ours.

### 12. Trace across the API request (FC-11): ANSWERED, a TL decision
LLD §16.3 says one trace per request with the Gateway call as a remote child. It does **not** say the trace continues into the Temporal workflow or that the Temporal client carries trace context in headers. So we have not built it. The only link the LLD states is `trace_id` and `correlation_id` copied into the workflow input. **Proposed sentence for §16.3** (waiting on the TL): "The Temporal client this service starts workflows with carries the request's trace context in the Temporal headers (the SDK's tracing interceptor), so the workflow's spans continue the request's trace." With that sentence we wire it through `infrastructure/observability` and prove it on the real dev server.

### 13. `membership-rag-q`: ANSWERED, deferred
Still `proposed` in our LLD (lines 4107, 4374). It does not exist in any environment. Creating the queue and its subscription is part of AWS provisioning, which is deferred until we are production-ready; the filter on `iam.membership.events` is ours to set at that point (LLD 4374). Until then IAM's `TenantStateChanged` cannot drive the freeze pause. We do not name a date.

## 3. Engine asks

### 14. A typed error for a missing database permission: BLOCKED on the shared library
`pgcommon` has no helper that classifies SQLSTATE 42501. Our rule is to classify only through `pgcommon` (`tests/architecture/test_database_access_only_through_pgcommon.py`), so we did not add a raw SQLSTATE check. **Ask to the shared-library owner:** add `is_insufficient_privilege(exc) -> bool` (SQLSTATE 42501) beside `is_deadlock` in `pgcommon/errors.py` and re-export it. Then we add `StorePermissionDenied` to the engine (additive, in 1.5.0). The engine today maps no store errors: a raw database error reaches you, so the mapping point still has to be designed.

### 15. `CONTENT_CHECK_FAILED` (FC-10, Tender LLM-8): BLOCKED on Tender
A new failure reason is a migration of the `run_failure_reason` type plus a taxonomy entry. We will not add it until Tender says it must be told apart mid-run. Today `translate` leaves it untyped and you retry three times, as you wrote.

### 16. Engine 1.4.0: how you take it: CONFIRMED (each is as you read it)
- `ContentIntegrityFailure` is a subclass of `ContentUnavailable` (digest mismatch, or a reference outside the tenant prefix) and is **permanent**: map it non-retryable, matched before `ContentUnavailable`. Tested (`tests/unit/test_c_engine_integrity.py`) and now also on real S3 bytes (`tests/integration/test_h2_s3_artefact_store_floci.py`).
- `gateway_context` has a fourth parameter `capability=""`, sent as `x-capability` only when set.
- `PRINCIPAL_HASH_SALT` (read by `build_engine`) must equal the API pods' value, or old and new refinement rows stop sharing a cohort; an empty value keeps the unsalted hash. It is a secret to provision in `llm-workers-secrets`. We found nowhere that logs or dumps our settings object. It is a `SecretStr` field from rev 2.182 (you asked for it), so a repr or dump of `Settings` never shows it; `build_engine` reads it with `get_secret_value()` (no engine API change). Test: `tests/unit/test_h1_coherence_conflict.py::test_the_principal_hash_salt_is_a_secret_in_a_repr`.
- `project_grants=False` in `build_engine`: the worker engine writes no `collection_grants`, and no new `rag_activity` grant is needed through corpus 0008 and generation 0008. Run your real-engine harness against the new migrations before the re-pin, as you plan.
- `cancel` reason is a fixed code (`caller_requested` in the signal; the caller's own text stays on our event). The `revise_outline` token pattern (1 to 256 characters, no control characters, no leading or trailing whitespace) has **no pack-skeleton check**, and that is how it is built; we found nothing requiring one. Your choice not to validate either is fine. We can add a skeleton check if the TL wants one.

## 4. Corrections and confirmations in our repository

- **Instruction length.** `docs/worker-pool-contract.md` on this branch says 8000 (LLD §5.2). `origin/main` still says 2000 until #28 merges.
- **Fan-out (FC-17).** Corrected in `config.py` on the second branch: six settings are constants in your `tuning.py` (ADR-0004), not environment; only `FANOUT_MAX_GLOBAL` is an environment variable on your side; `fanout_max_per_tenant` is enforced by `TenantSlots` per queue. WP-14 is built there, so "nobody's" is stale.
- **Stale status lines.** Fixed in `docs/remaining-work.md` row 10 and `docs/usage-feed-and-provider-model-map.md`: `engine-v1.3.2` is now tagged; 1.4.0 is on the PR #28 branch.
- **Your edits to our reply to Tender.** The file is committed in #28. We checked that `PLAN_NOT_RECOGNISED` appears in it once. We did **not** compare your later edits line by line; please diff `docs/reply-to-tender-llm-generation-and-retrieval.md` against your copy after #28 merges.
- **Ingestion assumptions.** Noted. The collection naming and the Qdrant payload shape are assumptions on our side too (recorded in `docs/open-questions-c-i1.md`); your harness proves you and the engine agree, not that either matches Ingestion's real index. We will carry the point, including whether a payload index on `language` exists, to Ingestion.
- **Sweeping `record_checkpoint` rows (WA-13).** **Built, local, ships with the 1.5.0 tag.** `save_section` now deletes the section's checkpoint rows in the same transaction as the completion write (`engine/sections.py`, `PgEngineRepository.delete_checkpoints`); `rag_activity` holds `DELETE` on the table (migration generation 0002). A section that ends as a gap or failed keeps its rows for the age sweep (`delete_stale_checkpoints`, `ops.py:329`), as the LLD says for failed phases, and a tender purge deletes them (`repositories.py:523`). Test: `tests/repository/test_i3_checkpoints_on_completion.py` (failed first: 2 rows left after completion; passes now; another section's rows untouched; an uncompleted section keeps its rows). **Warning for your real-engine tests:** they saw checkpoint rows accumulate; after 1.5.0 the rows of a completed section are gone, so assert on them before `save_section`.
- **Erasing one person's text (Tender LLM-9).** Not built. The engine's `llm-context` call and the erasure design are open decisions (our decisions doc rows 60 and 64); they wait on the TL and Legal (D-28).

## 5. What you can do now

- Re-pin to **`engine-v1.3.2`**, apply your staged patch, run `make ci` and `make real-engine-test`. Keep the harness grant until the fix tag.
- Do not switch the usage feed on before the re-pin.
- Wait for **1.5.0** for `load_facts`, `ContentIntegrityFailure`, `capability` and the FC-12 fix.
- Not ours to wait on: the namespace names (Platform PL-9), search-attribute registration (Platform PL-8), the Gateway's entitlement signal and the correlation field, Tender's call on `CONTENT_CHECK_FAILED`.

## What we need from you
- Say whether a read of a terminal run in `load_facts` should be allowed (item 3).
- Say whether you want `PRINCIPAL_HASH_SALT` as a `SecretStr` (item 16).
- Diff `reply-to-tender-llm-generation-and-retrieval.md` after #28 merges (section 4).

## Follow-up: your notes of 2 December (`docs/outbound-notes.md`)

- **FC-18 (`refine_instruction` reads fields `FactView` lacks): built, engine 1.6.0, not in a tag yet.** You are right: the refiner reads `superseded_at` and, to name a conflict, `established_by_section_id` (`domain/generation/instruction.py`, `application/generation/refiner.py`). We took your second option: `load_facts` returns the richer `FactView(fact_key, value, established_by_section_id, superseded_at)` (`superseded_at` is always `None`, current facts only), and `refine_instruction` accepts it directly through a structural `FactLike`, so you build no domain row. Test: `tests/unit/test_i4_factview_in_the_refiner.py` (failed first), plus `tests/repository/test_i1_load_facts.py`. Additive, so 1.5.0 callers keep working except that code which constructs a `FactView` itself needs the new field (you only receive it). The tag is `engine-v1.6.0` once the change merges.
- **A completed section needs no checkpoint row: confirmed.** The table is a write-only diagnostic record (LLD §4.5.6, GC-3), and `save_section` deletes a section's rows at completion. Writing one only for a section that does not complete matches that.
- **FC-5 (corpus login reads `tender_departments`): confirmed.** The table and its grants are in `migrations/corpus/0004`; no later migration changes them.
- **Items 1 to 5 of your engine note:** `load_facts` (built), the typed permission error (blocked: the shared `pgcommon` needs `is_insufficient_privilege`), `CONTENT_CHECK_FAILED` (blocked on Tender), the tags (`engine-v1.5.0` cut), and FC-12 (fixed by reading without a lock): all answered above.
- **FC-1, FC-2, FC-3, FC-6, FC-8, FC-9, FC-11:** answered in sections 1 to 4 above. FC-6: a resume goes to the run's own `workflow_id`, so it reaches the extraction workflow for an extraction run.
- **Model Gateway: a distinct capacity signal.** We run the Gateway (LD-68) and do not know of a distinct capacity refusal in Agent Router v1.2.0; we have not checked its source for one, so we cannot say whether one is planned. We will look when load shedding is designed and tell you.
- **IAM: the one reply you owe** (the workers read `TenantStateChanged` only through our consumer on `membership-rag-q`) is yours to send; it matches our design (the queue is still proposed, deferred with AWS provisioning).
- **Platform items** (network policy labels, UI sign-in, names, burn-rate alerts) are not ours.
