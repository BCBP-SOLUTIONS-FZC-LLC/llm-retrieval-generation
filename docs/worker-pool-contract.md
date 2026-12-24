# Worker Pool contract (what retrieval-generation sends and relies on)

Source: `docs/lld/llm-lld-retrieval-generation-service.md` §9 (execution model, §9.2 input, §9.3 WP-*, §9.4 gate),
§4.3.6 (run status table), §12.3 (events), §13.3 / §13.11 (flows), §14.3, §18.9. Scope cut S-1: the workflow and
activity **logic** is the Worker Pool's (`llm-retrieval-generation-workers`, its own deployable). This service holds a Temporal client for
two calls, `start_workflow` and `signal_workflow` (LD-88), and the tables the workflow reads and writes. It never
queries a workflow (ASYNC-5). Everything marked **(assumed)** is this service's choice, not in the LLD, and must be
confirmed by the Worker Pool owner.

## 1. Start

| Argument | Value |
|---|---|
| Namespace | `llm-generation` (`TEMPORAL_NAMESPACE`). **Required outside `local`, `dev` and `test`** (one namespace per environment on the shared cluster). mTLS with `TEMPORAL_TLS_CERT_PATH` and `TEMPORAL_TLS_KEY_PATH`, the system certificate store is trusted and there is no CA path (WE-3); a certificate needs its key. The names are this service's choice until the Workflow team confirms theirs |
| Workflow type | `GenerationWorkflow` (W-1, A-5) or `ExtractionWorkflow` (W-6). Fixed by the workers LLD (LW-2) |
| `workflow_id` | `generation_runs.workflow_id` (RUN-2): `{artefact_id}` for an original, `regen:{base_version_id}` for an A-5 regeneration. Unique per tenant (`uq_run_workflow`) |
| Task queue (WP-10) **(names assumed until the platform team names the namespaces and confirms them, workers LLD PL-9)** | Six, by run kind then tier: generation `llm-generation`, `llm-generation-enterprise` (the tenant's grant, `dedicated_workflow_queue` in Entitlements' `feature_flags`, read once at run start and stored as `run_input.dedicated_queue`; **where it cannot be read, or no address is configured, `plan = enterprise`**, compared in lower case against `ENTERPRISE_PLANS`; rev 2.169), `llm-generation-strict` (any non-standard `residency_mode`; strict wins over plan); extraction (W-6, `kind = extraction`) `llm-extraction`, `llm-extraction-enterprise`, `llm-extraction-strict`. Names come from `TEMPORAL_TASK_QUEUE*`. A missing or unknown `plan` (anything but `starter`, `pro`, `enterprise`) is refused, `403 PLAN_NOT_RECOGNISED`, for every residency, before a queue is chosen (H-9, rev 2.156). **The worker follows the queue the run is on and reads neither the grant nor `dedicated_queue`** (the key is API-internal, never sent to Temporal, and is in the worker input's known keys from engine 1.3.2) |
| Id reuse / conflict policy | W-1, W-6, A-5, orphan sweep: `REJECT_DUPLICATE` + `FAIL`; `WorkflowAlreadyStarted` is treated as success (ASYNC-2). W-8 only: `ALLOW_DUPLICATE` + `FAIL` (a closed id may be reused, a live one answers `409`) |
| Timeout / retry | 2 s per call, 2 retries with backoff (0.2 s, 0.5 s); failure is `503 WORKFLOW_ENGINE_UNAVAILABLE` and leaves the run `pending` (recoverable by the orphan sweep) |
| Input | `GenerationWorkflowInput`, below. The same JSON is stored in `generation_runs.run_input`, so a lost workflow restarts with it (RUN-8). **What Temporal receives differs in one key:** the reviewer's `instruction` is replaced by `instruction_ref` (the generation run id) on every start, so the words never reach Temporal history (ASYNC-12). The Worker Pool decodes both forms with `llm_models.workers.GenerationWorkflowInput.from_dict` and reads the words back through `rag.engine.refine_instruction` |

`GenerationWorkflowInput` (JSON object; identifiers and a scope seed only, ASYNC-12 / GEN-11 / WP-9):

```
tenant_id, tender_id, principal_id, trace_id, correlation_id
artefact_id, generation_run_id, capability, target_ref, requested_mode
domain          (optional) the Domain key the request named; the profile is read for it; absent on an older run
plan, residency_mode, domain_profile_version, language_pack_version   // pinned for the run (ASYNC-3)
scope_seed { tender_id, collection_ids[], collection_types[] }        // a seed, never an authority (ASYNC-6)
kind            "document" | "extraction"
outline_gate    bool (a pack may force true)
origin          "original" | "regeneration"
regime, structure (optional, rev 2.178) opaque strings Tender sent on R-3, R-4, W-1 or W-6, kept exactly as sent and never interpreted here (API-4); top-level keys, only when sent, read by the engine as `extras["regime"]` and `extras["structure"]`
base_version_id (regeneration) , instruction (A-5: the reviewer's own words, <= 8000 chars (rev 2.178, as LLD §5.2); stored only, sent as instruction_ref)
schema_ref, trigger_document_version_id   (W-6 only)
document_ids[ uuid ]                      (W-6 only, optional, at most 100; narrows run_extraction to those documents; engine 1.10.0, rev 2.212; a worker on an older pin ignores it)
recipients[ {kind, id} ]                  // echoed on every event of the run (LD-83, provisional)
```

There are **no departments and no roles** in it (ASYNC-11). The workflow and its activities must re-read both from IAM
per section and re-resolve scope (WP-4, SCOPE-3). A-6 (section regeneration) is synchronous and never starts a workflow.
`review_context` (REGEN-3) is never in any run input.

## 2. Signals (all raised **after** the row transaction commits, LD-88)

Addressed to the run's `workflow_id`. A signal to a workflow that no longer exists is reported to the caller as `503`
(the run is a zombie; W-8 restarts it). The `zombie-runs` sweep (LLD §21.2, rev 2.165) alerts on such a run: a `suspended` or `awaiting_outline_approval` run whose workflow is not running.

| Signal (names fixed by the workers LLD, LW-2) | Payload | Raised by | What the workflow does |
|---|---|---|---|
| `approve_outline` | `{outline_version}` | W-3 | Leaves the gate wait, runs stage 1. The row is already `generating`, `outline_state = approved`, `current_stage = stage1` |
| `revise_outline` | `{outline_version (already incremented), sections: [{ref, type}]}` | W-4 | Loops to the outline activity with the edited outline (references and types only, never content). The row is already `outline_building`, `outline_state = revising`. The outline activity moves `revising -> building -> ready` and rewrites the section rows |
| `cancel` | `{reason}`: **a fixed code, never prose** (rev 2.178, Worker Pool rule C-2): `caller_requested` from W-5, `scope_revoked`, `tender_purged`; the caller's own words stay only on the `GenerationCancelled` event | W-5, and best effort after a `scope_revoked` end | Stops. The row is already `cancelled` (or `failed/scope_revoked`) and in-flight sections are already closed (AS-8). **A signal that finds the run terminal in the database must end the workflow without writing the run again** |
| `resume` | none | W-7, quota-restored consumer (ASYNC-8) | Leaves the suspended wait and continues; each section activity is idempotent (ASYNC-14). The row is already `generating` with `failure_reason` cleared |

A repeated W-3 or W-5 whose first signal was lost re-raises the signal: the workflow must treat a duplicate `approve_outline`
(same `outline_version`) and a duplicate `cancel` as no-ops.

## 3. Who writes which row (RUN-7: one writer per edge)

This service writes (always in one transaction with its event and audit entry):

| Edge | Route |
|---|---|
| `-> pending` (+ shell, `workflow_id`, `run_input`, `GenerationStarted`) | W-1, W-6, A-5 |
| `awaiting_outline_approval -> generating` (`outline_state = approved`, `current_stage = stage1`) | W-3 |
| `awaiting_outline_approval -> outline_building` (`outline_state = revising`, **`outline_version` + 1, only here**, `current_stage = outline`) | W-4 |
| `suspended -> generating` (`failure_reason` cleared) | W-7, quota consumer |
| any non-terminal `-> cancelled` (artefact `cancelled` where `pending/generating`, in-flight sections closed) | W-5 |
| any non-terminal `-> failed/scope_revoked` (artefact `failed` where live, sections closed, `GenerationFailed`) | W-3, W-4, W-5, W-7 on an empty re-resolved scope (ASYNC-15) |

The Worker Pool writes (as `rag_activity`): `pending -> outline_building`, `outline_building -> awaiting_outline_approval`
(sets `outline_state = ready`, `outline_version`, `outline_ready_at`, `gate_expires_at`), `pending -> generating` (no gate),
`generating -> suspended` (**with `failure_reason = quota_exhausted`**: the quota consumer selects on it),
`generating -> complete | failed` (a failed run always carries `failure_reason`, ck_run_failure; the vocabulary gained `schema_violation` in migration 0005, which R-4 uses, and `tenant_suspended` in migration 0006, so an activity's exhaustive switch on the reason needs both),
`awaiting_outline_approval -> failed/gate_expired` (WP-15), `current_stage` at each phase, `coherence` / `coherence_computed_at`
(WP-16), `suspended_at` (migration 0006: written on entering `suspended`, cleared on leaving it), the section rows and versions
(and a `DELETE` of a `pending` section with no version, for an outline revision; a trigger refuses any other delete),
`document_facts`, `fact_conflicts` (detection), `graph_checkpoints`, the verification rows, and the outbox rows for the events below.
The API service writes one more edge (rev 2.160, the freeze pause, workers H-4): on a tenant freeze it moves each of the
tenant's `generating` async runs to `suspended` with `failure_reason = tenant_suspended` and `suspended_at`, then freezes the
collections; on a reactivation it moves them back to `generating` (reason and `suspended_at` cleared) and raises `resume`. **No
signal marks the pause: the row is the contract.** A section whose re-resolution is empty reads the row; `suspended` with
`tenant_suspended` is a suspension, not `scope_revoked`. Only `generating` runs pause (an outline-phase run keeps today's
behaviour). The reactivation does not read IAM: the workflow re-resolves at its next section, and a lost `resume` is recovered
by its hourly row read. A run suspended on quota is never resumed by a reactivation, and a run paused by a freeze is never
resumed by a quota restore.

The artefact moves `pending -> generating` (an A-5 run: `complete -> generating`, and back to `complete` on failure, AS-7) when the
run's first stage begins, so the orphan sweep, which selects `pending` artefacts, never restarts a live gated run.

`progress_seq` of `GenerationProgressed` is the run's `record_version` as returned by the very `UPDATE` that changed the state
(the table trigger bumps it on every write); this service uses it that way, and activities must too (EVT-13).

## 4. What the workflow is expected to do (WP-*, ASYNC-*)

| # | Expectation |
|---|---|
| ASYNC-9 | Workflow code does no I/O; every read and write is an activity |
| ASYNC-10 / WP-2 | One section's graph runs inside one activity and never spans two; checkpoints are an optimisation inside it |
| ASYNC-12 / WP-9 | No generated prose, chunk text, prompt text or document content in a workflow input, signal, activity result or history. The signals above carry identifiers, versions, and (W-4) section references and types |
| ASYNC-14 | A section activity writes a version only where the section is not already `complete`; the phase activities skip every `complete` section. A restarted workflow (W-8, orphan sweep) repeats only the interrupted section's token spend |
| WP-1 | Each section is its own child workflow with one activity (independently retryable and regenerable) |
| WP-3 | Activities bind the three GUCs (`app.tenant_id` and the identity pair) from the run input before any query |
| WP-4 | Activities re-resolve scope per section; an empty scope ends the run `failed/scope_revoked` and publishes `GenerationFailed` (completed sections stay durable); a narrowed scope proceeds with `scope_narrowed` on the section version |
| WP-5 / WP-15 | The gate is the `approve_outline` / `revise_outline` / `cancel` signals plus a timer at `gate_expires_at` (`REVIEW_GATE_DAYS`); on expiry an activity fails the run `gate_expired` and publishes `GenerationFailed` |
| WP-6 / WP-7 | Bounded parent history; stage-2 fan-out bounded at `FANOUT_MAX_PER_DOCUMENT` (5) per document and 10 per tenant by a semaphore in the workflow |
| WP-8 | Schema validation failures, quota denials and residency denials are non-retryable. A quota refusal suspends the run instead of ending it (LD-70) |
| WP-10 | Honour the six task queues above; a strict-residency tenant never runs on a shared queue |
| WP-12 | Temporal availability only affects W-1, W-6, A-5 and the signal routes (`503`); R-1 to R-4, A-6 and every read are unaffected |
| WP-13 | Publish the activity timeout, heartbeat and `maximum_attempts` (`ACTIVITY_START_TO_CLOSE_SECONDS`, `ACTIVITY_HEARTBEAT_SECONDS`, `ACTIVITY_MAX_ATTEMPTS`) |
| WP-14 | A global concurrency bound across tenants (`FANOUT_MAX_GLOBAL`) is still nobody's (§20 OQ-48) |
| WP-16 | Stage 1 populates `document_facts`; the coherence pass writes `generation_runs.coherence` and surfaces (never retries) a second conflict on a key |

Events the Worker Pool publishes (via the outbox, in the transaction of the state change): `OutlineReady`,
`GenerationProgressed` (every stage transition), `SectionCompleted`, `GenerationGapReported`, `GenerationCompleted`
(and `ArtefactRegenerated` where an A-5 run mints a document version, `minted_reason` per §4.3.2; `GenerationCompleted` carries
`sections_failed` and `sections_gap`), `GenerationFailed`, `ExtractionCompleted`. Events published by **this** service for these flows: `GenerationStarted` (every admission),
`GenerationProgressed` (W-3, W-4, W-7), `GenerationCancelled` (W-5), `GenerationFailed` (`scope_revoked` on a signal route), `GenerationSuspended` (on `main` only: no `engine-v*` tag carries it yet, `engine-v1.6.0` predates it and the Worker Pool pins `engine-v1.5.0`; published by the engine's `suspend_for_quota`, in the suspend transaction; the Worker Pool publishes nothing extra, LD-121),
`SectionCompleted` with `origin = regeneration` and `superseded_version_ids` (A-6). Every event carries the originating
principal and the `recipients` from the run input.

## 5. Recovery paths that rely on this contract

* **Failed start (ASYNC-2).** The shell, run and `GenerationStarted` are committed; the run stays `pending`. A client retry with
  the same `Idempotency-Key` (W-1/W-6) or the same `base_version_id` (A-5) starts it again; the orphan sweep starts a `pending`
  *artefact* again under the same `workflow_id` from `run_input` once (`ORPHAN_PENDING_SECONDS`). The sweep also starts an A-5 run
  stranded `pending` on a `complete` artefact (found by its run), once; after a second failure it fails the run only, the
  artefact keeps its version, and `GenerationFailed` is published (rev 2.156).
* **Lost workflow (W-8, §18.9).** `POST /api/v1/operator/generations/{id}/rematerialise` (operator only, ticket required, the target `tenant_id` in the body since rev 2.207) starts the
  workflow again under the same id from `run_input` for a run `suspended`, `awaiting_outline_approval` or `generating` (a live workflow answers `409`, so a healthy run is never started twice); the new workflow
  continues from `current_stage`, re-arms the gate timer from `gate_expires_at`, and skips every `complete` section.
* **Quota restored (LD-70).** The `TenantQuotaRestored` consumer signals `resume` only for runs `suspended` with
  `failure_reason = quota_exhausted`, after re-reading the principal's memberships from IAM and re-resolving scope.
* **Signal lost after commit.** A repeat of W-3, W-4 (same `outline_version` and outline) or W-5 re-raises the signal while the
  row still reads the post-state. W-7 does not: a lost W-7 signal leaves the run `generating`, indistinguishable from a normal one,
  and an operator can restart it with W-8, which now accepts a `generating` run (§5.7.14). The quiet-async-runs sweep (§21.2,
  `QUIET_ASYNC_RUN_SECONDS`) alerts when such a run has no run or section write for an hour; the `zombie-runs` sweep
  (hourly, LLD §21.2, rev 2.165) alerts on a `suspended` / `awaiting_outline_approval` run whose workflow is not running, by asking
  the engine whether the id's latest execution is running (read-only; the one read of Temporal, a recorded deviation from LD-88). It alerts and
  never restarts: restarting is W-8, an operator's call. The workers' proposal that the sweep restart lost runs itself is open for the TL.
* **Purge and offboarding.** A tender purge and a tenant purge send a best-effort `cancel` to the live workflows of the scope
  before they delete the rows (`WorkflowCanceller`); a failed signal never blocks the erasure. A worker whose rows are gone gets
  `RunGone` from the engine and ends quietly.
* **Stalled sweep.** It acts on synchronous runs only. An async run is never failed for being quiet: its gate and quota
  suspension last up to 30 days and the workflow writes the run row only at stage edges.

## 6. The engine the Worker Pool imports (`rag.engine`, `llm_models.workers`)

The Worker Pool (`llm-retrieval-generation-workers`) is a separate repository and does not copy this service's rules. It imports **one** package from
this distribution, `rag.engine`, and the stdlib-only plain types `llm_models.workers`, pinned by git tag (workers LLD §4, WB-1..8).

| Item | Where |
|---|---|
| Public API, version `ENGINE_API_VERSION` (semantic) | `src/rag/engine/__init__.py` (`__all__`) |
| Recorded shape, compared by a contract test here and in `llm-retrieval-generation-workers` (WB-4) | `src/rag/engine/engine_api_v1.json`, regenerated with `python -m rag.engine.snapshot` |
| Current version | `ENGINE_API_VERSION` is 1.10.0 (rev 2.212): `GenerationWorkflowInput` gains `document_ids`, which `run_extraction` reads. The Worker Pool repins to `engine-v1.10.0` before a W-6 run narrows to the documents the start named |
| Metrics identity (1.2.0) | The engine's Tier 3 metrics are named `<domain>_<service>_<metric>` from the identity fastapicommon holds when `build_engine` runs, so a worker that initialises `llm-retrieval-generation-workers` first gets `llm_retrieval_generation_workers_*` and may pass `enable_metrics=True`. That flag also enables eventcommon's `platform_*` outbox metrics in the worker | `observability/prefix.py` |
| Run writes | `begin_stage`, `suspend_for_quota`, `complete_run`, `fail_run`, `run_state` (`runs.py`) |
| Outline and sections | `save_outline` (gated or not), `begin_section`, `save_section`, `save_section_gap`, `fail_section`, `load_section_text` (`sections.py`) **Engine 1.9.0, rev 2.208: `SectionDraft` takes an optional `citation_map` (`ComposedPrompt.refs`, `c-NN` to chunk id); `save_section` stores it on the version so the verdict, a replay and A-3 can resolve the phase 1 markers. A worker that does not pass it leaves its sections with none (`null`); unreleased until the next `engine-v*` tag.** |
| Facts, coherence, version | `record_facts` (supersedes first, `DF-2`), `load_facts` (rev 2.181, engine 1.5.0; rev 2.183, 1.6.0: the artefact's current facts as `FactView(fact_key, value, established_by_section_id, superseded_at)`, accepted by `refine_instruction` as it is, superseded excluded; read-only, no lock; `RunGone` for a missing or another tenant's run, `RunTerminal` for a terminal run, mirroring `record_facts`: the LLD does not say a terminal read is refused), `record_coherence`, `mint_document_version`, `record_checkpoint` (names, timings and counts only; rev 2.181: `save_section` deletes that section's checkpoint rows when it completes, so rows persist only for sections that did not complete, until the age sweep) (`documents.py`) |
| Building blocks | `load_pack` (the pinned version), `reresolve`, `retrieve` (**engine 1.8.0, rev 2.194: `section_ref` and `attempt` make the correlation id of its Gateway calls; the run's capability rides every worker call; unreleased until the next `engine-v*` tag, which also carries the no-text refusal (RP3-085)**), `compose_prompt`, `call_model` (**engine 1.7.0, rev 2.190, LD-122: screens layers 2 to 5 against the pinned pack before dispatch**), `verify`, `refine_instruction`, `run_extraction` (`blocks.py`) |
| Errors (no Temporal import, WB-7) | `RunGone`, `RunTerminal`, `QuotaRefused`, `ScopeRevoked`, `ResidencyRefused`, `SchemaViolation`, `InferenceUnavailable`, `ContentUnavailable`, `ProfileUnavailable`, `ProfileVersionNotFound`, `IamUnavailable`, `IamRefused`, `TenantAccessSuspended`, `TenantInactive`, `TenantReadOnly`, `NothingToMint`; **engine 1.4.0 (rev 2.178):** `ContentIntegrityFailure`, a subclass of `ContentUnavailable` (catch it first), raised for a digest mismatch or a `content_ref` outside the tenant prefix, permanent: fail the section at once **Engine 1.7.0 (rev 2.190, LD-122):** `ContentCheckFailed` (terminal; `.layer` and `.rule`, never the text) and `ProfileInvalid` (terminal). |
| Composition root, no application and no lifespan | `rag.engine.bootstrap.build_engine(settings)` |

Every write function takes the run's row `FOR UPDATE`, applies the domain machine, publishes its event in the same transaction,
returns without writing where the run is already terminal, and is idempotent (WB-6, WB-8). A missing row is `RunGone`, never a
failure. A quota refusal is `QuotaRefused` from every model-calling block, and every Gateway call carries
`x-correlation-id = run:section:attempt` so a retried call's cost is tied to its section. The functions run as `rag_activity`
(tested against real Postgres in `tests/repository/test_engine_writes.py`).

**Assumed, not confirmed by the Worker Pool owner:** the function names and signatures above are this service's proposal until
`llm-retrieval-generation-workers` slice 0 finalises them; an outline entry is `(ref, section_type, is_foundation)`; a document with a section that
ended without a version rolls up with that section counted as `INSUFFICIENT` and completeness `partial` (workers LLD WOQ-4).
