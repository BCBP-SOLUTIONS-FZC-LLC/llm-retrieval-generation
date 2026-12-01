# Reply to Tender: Classification, Automation Identity and Open Contract Points

| Field | Value |
| --- | --- |
| Purpose | The LLM subsystem's answers to Tender's note `tender-llm-generation-and-retrieval.md` (Tender LLM-1 to LLM-9) |
| Audience | Tender Service |
| Raised by | LLM subsystem. Each team writes its own section below: Retrieval and Generation (this file's first section), Worker Pool, Ingestion |
| Status | Retrieval and Generation and Worker Pool answered; Ingestion section to be added by that team |

Each team appends one section headed `## Reply: <service>` and answers only its own items, naming the owner for the rest. Items are written as **Tender LLM-n**.

## Reply: Retrieval and Generation service

Answers for the parts this service owns. The Workflow team once sent a separate LLM-1 to LLM-8 list, so a bare number is ambiguous. Everything below describes the service as it stands on its main branch and in its LLD. Nothing here is a commitment or a date. The Worker Pool and Ingestion answer their own parts in their own sections.

Status labels: **Built** (on main), **Planned** (designed, not built), **Position** (our view; a decision is needed from our TL before it binds), **Not ours** (owner named), **Open** (not defined yet).

| Item | Our answer in one line | Status |
| --- | --- | --- |
| Tender LLM-1 | Answered by Tender: a person sets both, with the Key Tender Information suggestion only. We build nothing new | Closed |
| Tender LLM-2 | A run is scoped to whoever calls the start route; Tender must send the identity it wants scoped | Built, one assumption to confirm |
| Tender LLM-3 | The `TenderDepartmentsChanged` consumer is built; the progress forwarder is not | Built / Planned |
| Tender LLM-4 | The output check is Tender's; we run input screening only and never receive a result | Built |
| Tender LLM-5 | We have no expiry; an expired item leaves evidence only when Ingestion hides or purges it | Open, partly not ours |
| Tender LLM-6 | No such read exists; the data to build one is recorded | Position |
| Tender LLM-7 | Unsupported claims and fact conflicts each have a signal; the contradicting-instruction case is long-form only | Built |
| Tender LLM-8 | All four codes exist with those statuses; on long-form runs they surface as run state, not HTTP | Built, with a caveat |
| Tender LLM-9 | Review context is never stored; person-level erasure is undefined; tenant departure has a signal | Built / Open |

### Tender LLM-1: Regime and Structure proposal

- **Answered by Tender:** Regime and Structure are set by a person, with the Key Tender Information suggestion only. That is option D.
- **What it means here:** nothing new is built on our side: no proposal route and no event. Key Tender Information is the result of structured extraction (R-4 and W-6), which Tender already stores. We keep recording the `regime` and `structure` Tender sends on a request, and we never classify them. The only classification we offer stays the document role (`POST /api/v1/classification/propose`).
- **Ingestion:** option C does not arise.

### Tender LLM-2: Automation identity

- **What a run stores:** the run stores `principal_id`, the user id of the caller of the start route, as the gateway injects it. It does not store the caller's headers.
- **What it does with it:** every call this service makes to IAM goes out as `llm-system`, with that principal in the path. On every section the run re-reads that principal's departments and roles from IAM; nothing is carried in the run's input (ASYNC-11). If the re-read fails, the run ends `scope_revoked`.
- **What follows for Tender:** the run is scoped to whoever calls the start route. If Tender's model is "the person who started the run is the one whose access scopes it", Tender must call the start route with that person's identity. If Tender calls it as the automation principal, the run is scoped to that principal's grants.
- **Assumption to confirm:** our LLD (AUTH-3) describes the automation principal as the caller, a real per-tenant principal in IAM, which is not the model in your item. We record your sentence as an assumption and have not changed AUTH-3. Please confirm which identity Tender sends on an Automation run.
- **Not ours:** the per-section IAM calls are made by the Worker Pool through our engine; the Worker Pool confirms that part.

### Tender LLM-3: `TenderDepartmentsChanged` and the progress forwarder

- **Consumer: built.** It reads `TenderDepartmentsChanged` from our Tender queue, keeps the highest version for each Tender, and the scope store joins it for ordinary Tenders. A department the Tender is shared with can search and acts on nothing.
- **Progress forwarder: planned, not built.** The design is a forwarder of ours that reads our generation events and posts each one, unchanged, to the stream gateway's internal events route. The gateway refuses our calls until the platform team admits our service account. Until it exists there is no live progress on this path. No date.

### Tender LLM-4: Output check

- The output check on generated text is Tender's, where the review happens. We call no content-safety service on the write path, and our version rows carry `content_check = not_run`.
- No result comes back to us, so there is nothing to carry. Tender can fetch the text of a section version (`GET /api/v1/artefacts/{id}/sections/{ref}/versions/{no}/content`) and check it before storing it as its own version.
- `422 CONTENT_CHECK_FAILED` is raised by our **input** screening only, on the assembled prompt, before any model call. It names the layer and the rule and never the text.
- If Tender wants its verdict recorded on our version row, we offer no way to do that today. Tell us if you need it.

### Tender LLM-5: Tenant-level library documents

- **Our reading, please confirm:** a library document is a document in a `tenant` collection (one level up from a Tender's own collection). Retrieval reaches it through the same hybrid pipeline when the caller's resolved scope includes that collection. Which tenant collections a caller reaches is decided by scope resolution, not by this reply.
- **Expiry: open.** Our model has no notion of a document expiring. Documents, chunks and the index are Ingestion's. A document stops being offered when Ingestion hides it (supersede or delete) or erases it (`DocumentPurged`). **Not ours:** if an item must leave evidence on a date, Ingestion owns how that happens. We have not designed a filter for it.

### Tender LLM-6: Sections that cite a document version

- **Not available today:** there is no route that lists them. The purge consumer matches the same data internally, but only after a purge has been announced.
- **What we record:** the evidence offered to each section version (by document and document version), and, per claim, which chunks it cited. A report is kept per section version, so both are recoverable. Offered and cited differ, and a read would have to say which it means.
- **Position:** a read keyed by collection (or Tender), document and document version is feasible from rows we already hold. The key must include the collection, because a document version is an ordinal per document per Tender. It would be a new route and needs our TL's decision. No date.

### Tender LLM-7: Unsupported statements and contradicting instructions

- **Unsupported statements: built.** Every verified claim has an outcome of `supported`, `unsupported`, `miscited` or `gap`. The outcome is in the verdict frame and in the version's groundedness report (`GET /api/v1/artefacts/{id}/versions/{no}`).
- **A regeneration instruction that contradicts an earlier fact: built, long-form only.** It is surfaced as a choice and never applied silently. The verdict frame carries a `fact_conflict` with the fact key, the established value and the instruction's value; Tender resolves it with `POST /api/v1/artefacts/{id}/sections/{ref}/fact-conflict-resolution` (`keep_established`, `update_fact` or `dismiss`). The check needs document-wide fact keys, so a short-form section draft has none (REGEN-4).

### Tender LLM-8: Error codes

All four exist with these statuses, and each is final for the request that got it; a changed request can succeed.

| Code | Status | Where it is an HTTP response |
| --- | --- | --- |
| `CONTENT_CHECK_FAILED` | 422 | R-2, R-3, R-4, A-6, before the first frame |
| `REQUIRED_INPUT_MISSING` | 422 | R-3, A-6, before the first frame. A customer action: read the gap report (R-7) |
| `EXTRACTION_SCHEMA_VIOLATION` | 422 | R-4 |
| `GENERATION_NOT_PERMITTED` | 403 | R-2, R-3, R-4, A-5, A-6, W-1, W-3, W-4, W-6, W-7 |

**Caveat for the mapping:** on a long-form run these are not HTTP statuses. A schema violation on W-6 ends the run `failed` with `failure_reason = schema_violation`; a required-input gap on W-1 is recorded on the section. How the other two surface mid-run is not verified here and belongs to the Worker Pool's answer.

### Tender LLM-9: Erasure, tenant departure and restore

- **Review context: never stored.** It is prompt input for that one request on A-6 (A-5 does not accept it), and it is not in the run input or the workflow history.
- **What is stored:** the reviewer's own instruction text, in `instruction_refinements` (`original_instruction`, `refined_instruction`), keyed by a salted hash of the person, and on a long-form regeneration in the run's stored input. Erasing one person's data is **open** (our LLD decision D-28): no erasure route or key scope exists.
- **Tenant departure:** IAM's `TenantMembershipsPurged` starts it. Phase one moves the tenant's collections to `purging` and refuses new work at once. Phase two deletes our rows after a soak period (7 days by default).
- **Restore: open.** No read reports our state for a restore. Please say what Tender needs to learn: that a run was lost, that artefacts are missing, or something else.

### Asked of Tender

1. **Tender LLM-2:** which identity does Tender send on an Automation run, the person's or the automation principal's?
2. **Tender LLM-5:** is a library document a document in a `tenant` collection?
3. **Tender LLM-9:** what does Tender mean by a restore, and what must the read report?

## Reply: Worker Pool (`llm-workers`)

Answers for the parts the Worker Pool owns: the durable workflows that run generation and extraction for the API service, and the activities that call the engine. Written from the Worker Pool repository (LLD rev 0.16, `docs/lld-traceability.md`) and the engine it pins. Nothing here is a commitment or a date. Items that belong to Retrieval and Generation or Ingestion are named, not answered.

Status labels: **Built** (in the Worker Pool's main tree, tested), **Staged** (built and tested, waits for an engine tag; not in the pinned build), **Position** (our view), **Not ours** (owner named), **Open**.

| Item | Our answer in one line | Status |
| --- | --- | --- |
| Tender LLM-1 | Not ours: no classification runs in the Worker Pool | Not ours (Retrieval and Generation) |
| Tender LLM-2 | Each section re-reads the run's principal from IAM as `llm-system`; the run is scoped to that principal | Built, the IAM headers Staged |
| Tender LLM-3 | We do not run the consumer or the forwarder | Not ours (Retrieval and Generation) |
| Tender LLM-4 | We run no content-safety check on generated text; we verify grounding only, through the engine | Built |
| Tender LLM-5 | Not ours | Not ours (Ingestion, Retrieval and Generation) |
| Tender LLM-6 | Not ours: the Worker Pool keeps no document or citation index | Not ours (Retrieval and Generation) |
| Tender LLM-7 | A contradicting instruction is caught by the coherence pass after the sections are written, not when the instruction arrives | Built, with a limit |
| Tender LLM-8 | Mid-run, none of the four codes is an HTTP status; each ends as a run or section state, and two of them are not told apart | Built, with caveats |
| Tender LLM-9 | The Worker Pool never holds the reviewer's words; a purge ends a live run quietly; a restore restarts runs from their rows | Built |

### Tender LLM-2: Automation identity (the Worker Pool's part)

- **Who the run is scoped to.** The run input carries `principal_id`, the user the API stored when the start route was called. The Worker Pool adds no identity of its own. Before the first stage (`check_scope`) and again **before every section**, the activity re-resolves that principal's scope through the engine. Nothing about roles or departments travels in the run input or in Temporal history (WS-2).
- **How IAM is called.** The engine makes the IAM calls, as the principal `llm-system`, with the run's principal in the path and the tenant in `x-tenant-id`. IAM admits the Worker Pool on three read routes only (memberships, the Tender ACL check and `llm-context`). **Status:** IAM's three changes are merged and enabled in its dev, staging and production values (checked in its repositories on 1 December 2026; deployment cannot be read from a repository). The pinned engine (`engine-v1.1.0`) does not set these headers yet. The engine version that does (commit `ee759e0`, API 1.3.1; the tag `engine-v1.3.0` exists and has the same errors but not the `domain` field the Worker Pool's staged change needs; the tag to pin is not yet chosen) is built against in a staged change.
- **What the Worker Pool does with the answer** (staged with that engine): a suspended membership or `404 member_not_found` ends the run `scope_revoked`. An IAM outage is retried and never read as "not a member". An inactive or read-only tenant ends the run `scope_revoked`. A suspended tenant whose run row is not yet paused is waited out for 600 seconds, then the run fails `tenant_suspended`. With the pinned engine today an empty scope ends the run `scope_revoked` and an IAM failure is an untyped retry.
- **What follows for Tender.** This repeats the Retrieval and Generation reply: the run is scoped to whoever the start route was called as. If Tender calls it as the automation principal, the run is scoped to that principal's grants in IAM. The Worker Pool does not change this and has no view on which identity Tender should send.
- **Freshness.** IAM caches a membership read for up to 330 seconds, so a removal can take that long to stop a section.

### Tender LLM-4: Output check

The Worker Pool runs no content-safety or output check on generated text and sends no result anywhere. Each section is verified for grounding by the engine's verifier (claims supported by the evidence offered); that result is written by the engine on the section version. A section that fails for any reason ends `failed`, and a section with a gap ends `gap`; both are counted on `GenerationCompleted` as `sections_failed` and `sections_gap`. Whether Tender checks the text before storing it is Tender's; the read is the Retrieval and Generation service's (see its LLM-4).

### Tender LLM-7: A regeneration instruction that contradicts an earlier fact

- **Rule (Tender's own agreement, 27 November 2026, closed).** The run keeps the established fact fixed, records the conflict, and shows it on the finished document. Tender records an unsupported-statement gap on the section. No person is asked mid-run.
- **How it works in the workers.** Each run captures the foundation sections' facts, then a coherence pass compares the value each written section states. A difference is written by the engine as a conflict and the document's coherence is recorded as `conflicted`. A conflict already open on the same section, key and values is not written twice. The Worker Pool never reads the reviewer's words (see LLM-9): it passes the engine a reference.
- **A limit to know.** The conflict is found **after** the section is written, by comparing values. It is not found when the instruction arrives: the refiner is given no facts today. So the instruction's effect is visible on the finished document, not before. Tested against the fake engine and, for the writes, on real Postgres; the comparison itself has not run against a real model.
- **The signal itself** (`fact_conflict` in the verdict frame, the resolution route) is Retrieval and Generation's: see its LLM-7.

### Tender LLM-8: Error codes, mid-run

The four codes are HTTP answers of the API service. A long-form run is asynchronous, so the Worker Pool cannot return one. What each becomes, from the code (read, not all tested end to end):

| Code | What happens in a run |
| --- | --- |
| `EXTRACTION_SCHEMA_VIOLATION` | The engine raises a schema violation. It is never retried, and the run ends `failed` with `failure_reason = schema_violation` (an extraction, a foundation section or a section: any of them ends the whole run). Tested |
| `REQUIRED_INPUT_MISSING` | A section whose required input is missing ends as a **gap** (`required_input_missing`), not a failure: the engine records it on the section and the document completes with that section as `gap` (counted in `sections_gap`). Read from the engine's code; not run in the Worker Pool's tests |
| `CONTENT_CHECK_FAILED` | Raised by the engine while it composes the prompt. The engine exports no typed error for it, so the Worker Pool treats it as an unknown failure: the activity is retried up to three times, then the section fails `internal` (a foundation section fails the run `internal`). **It is not told apart** from other internal failures except by the metric `llm_workers_activity_failures_total{error_type="Internal"}`. Position: if Tender needs it distinct, the engine must export a typed error and the API a failure reason; the reason enum is the API's. Read from the code; not tested |
| `GENERATION_NOT_PERMITTED` | Eligibility and plan are decided at admission, by the API. The Worker Pool has no eligibility check of its own. A run whose access disappears mid-run ends `scope_revoked`; a plan the API cannot read is refused before the run starts (`403 PLAN_NOT_RECOGNISED`, the API's, WQ-7) |

Other end states a run can reach, which Tender's mapping may meet: `quota_exhausted` (after a wait of up to 30 days; the run is suspended in between), `residency_capacity`, `inference_unavailable`, `artefact_store_unwritable`, `gate_expired`, `tenant_suspended` (a frozen tenant, after up to 30 days) and `internal`.

### Tender LLM-9: Erasure, tenant departure and restore (the Worker Pool's part)

- **Review context and the reviewer's words.** The Worker Pool never holds them. The run input carries `instruction_ref` (the run's own id), never the words; the words are in the API's database and the engine reads them by that id. Nothing readable goes into Temporal history: inputs, signals, results, failures and heartbeats carry identifiers, enums and counts, and the payloads are encrypted by a codec. A test (`test_no_content_in_history.py`) scans histories, failures and logs for a canary string. Review context on A-6 does not pass through the Worker Pool at all.
- **Erasing one person's text.** Not ours: it is the API's open item (its D-28). The Worker Pool holds nothing to erase.
- **Tenant departure and purge during a run.** A purge or an offboarding sends a best-effort `cancel` to live workflows, then the API deletes the rows. A workflow whose rows are gone ends **quietly** (`RunGone`: a metric, no failure, no page). Nothing is written onto a cancelled or erased run. The signal that starts the purge is the API's (`TenantMembershipsPurged`, see its LLM-9).
- **Restore.** The Worker Pool holds no state: the run's row is the truth. After a restore of the database, or the loss of Temporal, an operator restarts each run that is `generating`, `suspended` or `awaiting_outline_approval` through the API's restart route (W-8); the new workflow reads the row, skips finished sections and continues. **The drill that proves this has never been run** (it needs a cluster). A run still `pending` is not covered by W-8; the client's repeat of the start, or the API's orphan sweep, starts it. What Tender can learn about a restore is the API's read (see its LLM-9); from the Worker Pool's side the answer is "which runs have a row in a running state and no open workflow".

### Not ours

LLM-1 (classification), LLM-3 (the consumer and the progress forwarder), LLM-5 (library documents and expiry) and LLM-6 (a read of Sections that cite a document version) belong to Retrieval and Generation and Ingestion; their sections answer them.
