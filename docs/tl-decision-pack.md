# TL decision pack: final

**This is the only TL decision document.** It supersedes the earlier 42-item pack, `docs/tl-decisions-usage-metering-reply.md` and the "Decisions for the TL" part of `docs/usage-feed-and-provider-model-map.md`. Written 2 December 2026, after the completion passes (LLD rev 2.181). Nothing here has been signed off by the TL.

How to read it: **A** needs a TL answer. **B** are values the TL could supply that unlock more work. **C** are choices already built that the TL should confirm or reverse. **D** are not the TL's. **E** are older testing items that were deferred or documented, not built. Each item says what it is, why it matters, the options, and what I suggest. Where our records hold only a one-line summary, I say so rather than guess.

---

## A. Decisions only the TL can make

### 1. The A-8 "render" route (remaining-work row 13)
- **What it is:** A-8 is meant to turn a finished document into a file the user downloads (a PDF or Word file). Today the route exists but always answers `503 RENDERER_UNAVAILABLE`, because no renderer was built.
- **Why it's the TL's call:** the LLD lists building a renderer as a deliberately cut feature (scope cut S-6).
- **Options:** (a) build a renderer, which is real work; (b) keep the route answering 503.
- **Effect of waiting:** nothing breaks, because the route fails clearly. Callers can't download documents.
- **Suggest:** (b) until Product says exports are needed.

### 2. Who checks the safety of the generated text (row 59)
- **What it is:** after the model writes text, someone must check it for unsafe content. The HLD says Tender does it. The LLD isn't fully aligned.
- **Options:** (a) Tender does it, as the HLD says; (b) this service also does it.
- **What I did:** nothing. I follow the HLD (Tender) until Tender confirms in writing.
- **Suggest:** (a), and ask Tender to confirm in writing.

### 3. Whether the engine should call `llm-context` (row 60, Tender LLM-9)
- **What it is:** the Worker Pool uses our `rag.engine` library. There's a request that the engine call something named `llm-context`, tied to erasing one person's review text.
- **What's needed:** yes or no, and which engine version carries it.
- **Why it waits:** it needs an engine version bump that the Worker Pool must adopt, and it touches erasure, which is Legal's (D-28).

### 4. Which audit events we send (row 65)
- **What it is:** the Audit Log expects certain event types from us. Three we already match with an event. The other five have no event; they could only be recorded by writing to the Audit Log directly.
- **Options:** (a) accept the three and live without the other five; (b) publish new events for the five; (c) write directly through AL-5.
- **Who decides:** the TL with IAM.

### 5. The correlation id (TL-4, row 62)
- **What it is:** every Gateway call carries an id that ties it to its run. Commercial accepted a "platform id". The engine sends `run:section:attempt` instead.
- **Option on the table:** the platform id, plus a separate field of ours for `run:section:attempt`. The Worker Pool agrees in principle (its FC-3), and Commercial's reply of 2 December says it works for them if we send that field (they store `correlation_id` as text and do not parse it).
- **Why it waits:** the field name is ours to choose (we own the Gateway, LD-68, and the usage record), so what remains is the TL's yes and an engine change with a new tag.

### 6. What the Gateway returns when a tenant is refused (TL-5, row 7)
- **What it is:** a missing entitlement is a denial called `ENTITLEMENT_UNAVAILABLE`. Today every 429 is a quota refusal, which makes the Worker Pool suspend the run for up to 30 days.
- **What's missing:** which HTTP status or header the Gateway uses for this denial, and whether it can send anything but a 429.
- **Why I didn't build it:** I would have to guess the status.

### 7. Should the trace continue into the Temporal workflow? (Worker Pool ask 12)
- **What it is:** LLD §16.3 says one trace per request, with the Gateway call as a remote child. It does not say the trace carries into the workflow. The Worker Pool asks that our Temporal client carry trace context in its headers.
- **What's needed:** the TL accepts this sentence for §16.3, or declines: "The Temporal client this service starts workflows with carries the request's trace context in the Temporal headers (the SDK's tracing interceptor), so the workflow's spans continue the request's trace."
- **Effect:** with it, I wire it through the observability layer and prove it on the real Temporal dev server. Without it, only `trace_id` in the workflow input links the two.

### 8. TL-1, TL-2, TL-6 and UF-5 (the Usage and Metering reply)
- **TL-1, the fail-closed ceiling:** accept the outcome only ("a missing token ceiling fails closed"), and verify the mechanism before agreeing (can the stock rate-limit service read a per-request ceiling from Entitlements?). Our records hold no more detail than that.
- **TL-2, the Valkey owner for the Rate Limit Service:** name who owns it. Commercial needs a name.
- **TL-6, was the 23 November draft sent?** Only the TL knows. If it was never sent, the reply is the first Commercial sees of those items.
- **UF-5:** confirm that we own the right-hand side of Commercial's provider-model map (their note says Finance and Product agreed; nothing recorded shows the TL accepted). Confirm before the reply goes out.
- **Also confirm (already decided, for the record):** the usage-feed forwarder lives in this repository (`src/usage_feed`, UF-1) and the AI team owns the Gateway allow-list API (TL-7, LD-68). The four proposals sent to Commercial (UF-2: topic `gateway-events`, event type `ModelCallCompleted`, a `usage_reported` field, `residency` kept in the record) are **accepted** in Commercial's draft reply of 2 December (a draft, not sent). It adds one change we made: `backend` is never empty for embeddings.

### 9. Where the engine tag stands (decided with you, for the record)
- `engine-v1.3.2` was cut and pushed on 2 December. The next tag, 1.5.0, follows the merge of PR #28 and the second branch. No TL action, unless the TL wants a different tag scheme.

---

## B. Decisions that would unlock more work

I couldn't build these because a number or definition is missing, and the rule is not to guess. Each is the TL's (or a named team's) to supply. When a value arrives I build the item and recompute `docs/completion-score.md`.

| Item | What it is | What's missing |
|---|---|---|
| `LLMRefinerEditRate` | Alert when users edit refined queries too often | the threshold (D-34 says "a threshold" with no number), plus OQ-22 |
| `LLMVerificationCostShare` | Alert when verification spend runs away | the cost budget number |
| `LLMGroundednessLeftTail` | Alert when answer quality shifts for the worse | a definition of "shifting" and which scores are "the tail" |
| `LLMGroundednessAbsolute` | Alert when quality drops below a floor | the floor, which needs calibration (D-23, D-26) |
| `LLMRecallBelowSLO` | Alert when search recall drops | the golden test set (D-23) |
| `LLMPurgeQueueAge` | Alert when a data purge stalls | a signal for the age of the oldest purge message; the events library exports none |
| `LLMRLSViolation` | A continuous check that one tenant can't see another's data | a probe tenant, which tests to run, how often, and who creates the tenant |
| Three metrics | `sections_per_document`, whole-request `retrieval_duration_seconds`, `availability_ratio` | the LLD gives no type, labels or formula |
| Typed permission error | The engine can't tell a permission error from `rag_activity` from any other store failure | the shared library needs `pgcommon.is_insufficient_privilege` (SQLSTATE 42501); the shared-library owner adds it |
| `CONTENT_CHECK_FAILED` | A failure reason the workers could tell apart mid-run | Tender saying whether it must be told apart (it is a migration of `run_failure_reason`) |

---

## C. Choices I made that the TL should confirm or reverse

These are already built. They follow the LLD where it speaks and use my judgement where it doesn't. All are recorded in `docs/completion-pass-decisions.md` and LD-119 and LD-120.

### 1. Answers with no citation
- **What happens:** if the model writes text with no citation, verification can "correct" it by finding a similar chunk, and the answer still reaches the top evidence tier (SUPPORTED).
- **Why it matters:** it is the case you would see if an instruction hidden in a document made the model ignore citations.
- **Caveat:** two tests show this, but they use a fake judge that always scores 0.9. I haven't proven it against a real judge.
- **Question:** should an uncited sentence count as unsupported instead?

### 2. Answers built only from reference documents
- **What happens:** anyone in the tenant can read such an answer, but nobody (the creator included) can regenerate it or approve its run.
- **Why:** opening writes to everyone would let one colleague act on another's run. I closed that after a security review.
- **Question:** should the creator be allowed to regenerate or approve their own?

### 3. Retention history after a tenant is purged (RP-7)
- **What happens:** the log of retention-policy changes is kept after a purge. It holds only ids and day counts, no content. This matches how the audit chain is treated.
- **Question:** or should offboarding erase it? That would need an exception to the append-only rule and Legal's input.

### 4. Values the LLD doesn't state, in alerts already in PR #28
- `LLMCacheFailureRate` is not an LLD alert. I gave it severity 3 and a 10-minute window.
- `LLMResidencyDenial` uses a 1-hour window. The LLD only says "any occurrence".
- Other alerts use windows the LLD doesn't state (`LLMScopeResolutionRaise` 5 minutes, `LLMMalformedEventRate` and `LLMOutboxDeadLetters` 1 hour, `LLMSweepStale` per-sweep intervals taken from the chart's proposed schedules).
- **Question:** keep them labelled as assumptions, or remove them?

### 5. The tender gate takes no row lock (LD-120)
- **What happens:** the old rule said the gate locked the tender row so a closing tender would wait for an admission in flight. The two databases share no transaction, so the lock held across nothing, and it made every `run_extraction` fail in production (the worker role cannot lock a row it may only read). I removed the lock and corrected the LLD. A close that commits after the check is caught by the archive consumer.
- **Question:** the TL confirms. If admission must truly block a concurrent close, that needs a design that spans both databases, not a lock.

### 6. A missing tenant check on C-I4 and C-I5
- **What happens:** these two routes rely on the database's row-level security for the tenant check, not on a check in the code.
- **Why I didn't add one:** I don't know which tenant Ingestion sends when it activates a reference collection. A wrong guard could break reference loading.
- **Needed:** Ingestion confirms which tenant it sends. Then I add the check.

### 7. Smaller items
- `close_in_flight` has no production caller, but it states LLD rule AS-8 and has a test. I kept it.
- The new `coherence_conflict_total` metric counts only conflicts found by the coherence check, not those found when a user regenerates. Should it count both?
- The metric's `fact_key` label is bounded to 1 to 64 characters of `[A-Za-z0-9_.:-]`, anything else counts as `other`, because the engine takes the key from the Worker Pool unchecked.
- `load_facts` (engine 1.5.0) refuses a terminal run with `RunTerminal`, copying `record_facts`. The LLD doesn't say a terminal read must be refused.
- `regime` and `structure` are free text (opaque strings up to 256 characters). I found no value list for them.
- Completed sections now delete their checkpoint rows in the completion transaction (LLD §4.5.6); failed and gap sections keep theirs for the age sweep.
- `PRINCIPAL_HASH_SALT` is a plain string today; I can make it a `SecretStr` if the TL wants.

---

## D. Not the TL's

- **Legal:** deleting one person's data (D-28), and a tenant purge that hits a legal hold.
- **Product:** whether a strict-residency tenant may use a cross-region inference profile (our default: no); which exact Bedrock model ids go in each route (this fixes the values in Commercial's map).
- **Platform:** the Temporal address and per-environment namespace names (PL-9), search-attribute registration (PL-8), which network destinations to allow, whether the cluster runs the Prometheus Operator, and creating the `membership-rag-q` queue.
- **Other teams:** Tender's, IAM's, Ingestion's and the Gateway team's contracts; IAM's recording of a cross-tenant read; Ingestion's `last_indexed_at` and replica DSN.
- **You:** the `llm-team` approval for PR #28, and whether to push the second branch.

---

## E. Older testing items that were deferred or documented, not built

These came from manual testing. Everything else from that earlier list was built or already done (see `docs/completion-pass-decisions.md`, section 1).

| Item | Outcome | What would settle it |
|---|---|---|
| #1: working out who may see what is too slow for large accounts | **Deferred** | a 2,000-collection load test to choose between the options |
| #44: 28% of answers degraded under 50 simultaneous searches | **Deferred** | a capacity test, after the two fixes already built |
| #56: identical simultaneous searches each do the full work | **Deferred** | a load test; coalescing helps only one user repeating a query |
| #22 and #23: timing and outage differences reveal a restricted collection | **Documented**: an accepted residual risk beside CG-8 | the TL accepts the risk, or asks for a fix |
| #24: refused requests are never cached, so probing is expensive | **Documented**: relies on an edge rate limit owned outside this repository | Platform confirms the edge limit |
| #71: who calls the document-role proposal route | **Left to Tender** | Tender names the caller |

---

*Where each decision is recorded: LLD LD-119 and LD-120, `docs/completion-pass-decisions.md`, `docs/completion-score.md` (what each blocked item would move), `docs/remaining-work.md` (the 77 rows).*

## F. Decided by the user on 3 December 2026 (pending TL sign-off)

The user took these four decisions on the advisor's suggestions. They are the user's, not the TL's: the TL confirms or reverses each. HLD v0.32 (a separate PR in the HLD repository) is drafted from them.

| # | Decision | What changed |
|---|---|---|
| 1 | **Grant authority:** the HLD follows what is built. Ordinary tenders resolve from departments and roles, restricted tenders from a live IAM read; authorization never reads the grant table (a diagnostic copy for P-3). | HLD §5.2, §7.2, D-27 and new D-41 (reversal trigger: IAM declines TAC-4 access, TAC-5 is built, or Tender's mapping differs). LLD LD-21 and CG-11 point to it. |
| 2 | **Coherence conflicts:** surface only, never regenerate. | HLD §8.4 and new D-42 (reversal trigger: the quota and cost of the extra generation are agreed). The Worker Pool LLD already says this. |
| 3 | **Gateway config and shared models live in this repository.** We run the stock Agent Router image; the route configuration is ours and is kept under `deploy/model-gateway/` (local stand-ins today, production routes not written: they need Product's Bedrock ids and AWS access). `llm_models` and `rag.engine` ship from this repository, pinned by git tag `engine-vX.Y.Z`; there is no separate `llm-models` repository. | HLD §18.2; `.claude/CLAUDE.md` corrected. LD-69 already said so. |
| 4 | **Audit-chain alert:** SEV-1, as its own alert. | Built: `LLMAuditChainBreak` (LLD §16.4 paragraph, rev 2.189). A failed verifier Job cannot tell a chain break from a verifier crash, so a crash pages too; the runbook says so. |
