# Decisions taken in the completion pass

Every open decision in the earlier TL pack (42 items), `docs/open-questions-c-i1.md` (54 questions), the Usage and Metering decisions (8), the usage-feed note (5) and the items that blocked the builders, with the outcome of each. **The TL's current decisions are in `docs/tl-decision-pack.md` (final); this file records what was decided and built, with the outcome of each older item.**

**Status of these decisions:** decided by the orchestrator in the completion pass (LLD revision 2.179, LD-119), after a read-only analysis of each item against the code and the LLD, and an advisor review. **Not signed off by the TL.** Where an item is extreme (legal, owned by another team, or whose wrong answer leaks tenant data and has no safe default), it is left to a named person and nothing is decided here.

Outcome words: **BUILT** (code and tests, with the agent that built it), **DONE EARLIER** (found already done in code; evidence in the analysis), **DOCUMENTED** (the LLD or a document is corrected, no code), **DEFERRED** (decided to wait, with the reason), **DECLINED** (decided not to do it, with the reason), **LEFT TO** (extreme or another team's: a named person decides).

The full analysis, with the five labelled paragraphs per item (status verified against the code, options, recommendation, class, scope), is kept with the working papers.

## 1. The TL decision pack (42 items)

| # | Title (short) | Outcome |
|---|---|---|
| 102 | A tender-less artefact is readable and writable by any member | **BUILT** (G1): the artefact's collections are those of its retrieval sets (chunks and named ids, not the resolved list); checked at `answer` level for reads and `generate` level for A-5 to A-7 and the workflow routes; 404 for everyone else; only the creator passes when nothing is recorded. Side effect recorded: a colleague with a wider scope who regenerates can lock the creator out (fail closed) |
| 59 | A saved retrieval set with no named collections can be opened by anyone | **BUILT** (G1): R-5 also checks the resolved collections |
| 22 | A timing difference reveals that a restricted collection exists | **DOCUMENTED**: an accepted residual risk beside CG-8 |
| 23 | During an identity outage a restricted and a missing collection answer differently | **DOCUMENTED**, decided with #22 |
| 57 | Raw question text is stored in cache key names | **BUILT** (G2) for the keys still raw (embedding, refined query, pack key); the retrieval-set key was **DONE EARLIER** |
| 24 | Refused requests are never cached, so probing is expensive | **DOCUMENTED**: relies on an edge rate limit owned outside this repository (a peer assumption) |
| 1 | Working out who may see what is too slow for large accounts | **DEFERRED**: needs a 2,000-collection load test to choose between the options |
| 43 | One broken collection degrades search for every customer | **BUILT** (G2), step one: the entity-count inspector has its own breaker, and a missing collection no longer counts against the shared Qdrant breaker |
| 64 | The required-input check can overload search with one request | **BUILT** (G2): identical counts are de-duplicated; no cap |
| 44 | 28% of answers degraded under 50 simultaneous searches | **DEFERRED**: a capacity test, to run after #43 and #64 |
| 56 | Identical simultaneous searches each do the full work | **DEFERRED**: coalescing helps only one user repeating a query (the cache key includes the principal); a load test decides |
| 5 | Two waits have no time limit | **BUILT** (G2: Valkey socket timeouts) and (G4b: a bounded P-1 list read) |
| 48 | Tender problems are hard to tell apart and each slows search | **BUILT** (G2), minimal: total deadline first; no new marker or cache |
| 72 | The extraction route does not check S3 before spending money | **BUILT** (G3): a cached probe before any Gateway call |
| 88 | A request that crashed can stay pending forever | **BUILT** (G1), the missing parts: the sync-shell test, the sweep runs without a workflow client, the timing relation is pinned |
| 63 | The required-input check says nothing is missing when it could not read the rules | **BUILT** (G2): an optional `domain` on R-7; when a domain was asked for and its pack cannot be read, `503 PACK_UNAVAILABLE`; with no domain, today's default pack. Tender must send `domain` |
| 74 | Extracted values can point at the wrong source | **BUILT** (G3), phase one: the corrected value is applied; unsupported strings and numbers become gaps (HLD); dates and booleans stay values with `verified: false`. Phase two (a real date and boolean check) **DEFERRED** |
| 65 | The required-input check counts points search would discard | **BUILT** (G2) |
| 90 | A wrong citation can be corrected and lift the evidence tier | **BUILT** (G3): a correction needs overlap 0.75 and 5 content tokens (settings; unmeasured defaults, the conservative direction) |
| 67 | A search over only empty collections returns an error | **BUILT** (G2) if reproducible, else recorded as not reproduced |
| 92 | Empty or cut-off model answers are accepted | **DONE EARLIER** |
| 89 | A not-enough-evidence result is remembered for 15 minutes | **DONE EARLIER** |
| 47 | Every search stores a record, even a repeated one | **BUILT** (G2), the verdict half: the verdict no longer depends on `limit`; record reuse on a cache hit **DEFERRED** |
| 49 | A purge is not seen by cached results for up to 60 seconds | **DONE EARLIER** (the corpus-version eviction); the 60-second access bound is the LLD's stated limit |
| 94 | A failed answer or draft does not publish a failed event | **BUILT** (G1): `GenerationFailed` on a sync failure (the Audit Log and Tender will now receive it for short-form runs) |
| 98 | A blocked draft sets a gap but tells nobody | **BUILT** (G1): `GenerationGapReported` for the required-input case |
| 35 | Changing a retention policy or a legal hold leaves no trace | **BUILT** (G4b): an append-only history table written in the same transaction (a new migration); no event until the Audit Log asks |
| 75 | A repeated extraction with a different trigger is silently ignored | **BUILT** (G3), the R-4 hash; the event field (`or ""`) is an open question for Tender |
| 6 | Frozen and purged accounts can still use the public routes | **BUILT** (G4b), narrowed: P-6 writes answer `409 COLLECTION_FROZEN` and `410 COLLECTION_PURGING`; reads unchanged; no global middleware (a suspended tenant gets no requests anyway) |
| 28 | The table behind the grants route is never filled | **DONE EARLIER** in this pass (the projection, hardened after two independent reviews) |
| 30 | The grants route refuses some admins | **BUILT** (G4b), half: `tenant_owner` allowed on P-3 and P-6 (HLD: same access as `tenant_admin`); the other half (an admin without a grant on a restricted tender) stays a 404, because bypassing it would reveal who holds access |
| 69 | The document-role proposal route can be abused to spend quota | **BUILT** (G2): blank content refused, a 60-second cache keyed by a hash; the rate limit is the edge's |
| 71 | Who is supposed to call the document-role proposal route | **LEFT TO** Tender: recorded as a peer assumption |
| 77 | Extraction failure handling | **DONE EARLIER** (the orphan-objects sweep) |
| 93 | A metric called block that blocks nothing | **DONE EARLIER** |
| 97 | The section draft route ignores two fields | **DONE EARLIER** in this pass (`regime`, `structure`) |
| 106 | A database outage on a read returns a cannot-write code | **DONE EARLIER** |
| 113 | You cannot see which instruction produced which version | **DONE EARLIER** |
| 114 | Repeating a conflicting instruction creates duplicate open conflicts | **DONE EARLIER** (no unique index, so concurrent duplicates are not ruled out) |
| 50 | Cache failures were silent | **BUILT** (D3): a warning alert and a runbook paragraph; the metric added to LLD §16.2 |
| 9 | The collection list shows generation 1 for a collection that has none | **DONE EARLIER** |
| 108 | The LLD contradicts itself on the document's overall tier | **DONE EARLIER** |

## 2. The C-I1 open questions (54)

Built by agent G4a unless stated.

| Questions | Outcome |
|---|---|
| Q1, Q22 (a reserved tenant id as the caller on C-I1) | **BUILT**: `401 UNAUTHORIZED` ("x-tenant-id is not a tenant"), C-I1 only |
| Q2 (two live rows when the restricted flags differ) | **BUILT**, only if the LLD confirms it is a defect (LD-43 deliberately returns the other flag's row): an advisory lock per tenant, tender and type |
| Q3 (the flag on a non-tender type) | **BUILT**: ignored |
| Q4 (a slot conflict answers a bare 500) | **BUILT** in this pass, with the missing use-case test; the slot held by a failed or superseded collection now answers the new `409 COLLECTION_SLOT_UNAVAILABLE` (a new code, LD-118, which Ingestion must be told) |
| Q5 (unknown body fields) | **DECLINED**: unknown fields stay ignored, for forward compatibility |
| Q7 (flag values), Q32 and Q48 (converted numbers) | **BUILT**: `StrictBool` and `StrictInt` |
| Q9 (body size) | **LEFT TO** Platform (the edge) |
| Q12 (the generated specs lack 201 and 410) | **BUILT** (orchestrator) |
| Q13, Q20, Q23, Q24, Q25, Q30, Q47, Q54 | **DOCUMENTED** (LLD wording corrected; Q47 and Q49 are library behaviour) |
| Q14 (outbox bookkeeping) | **LEFT TO** the library owner |
| Q15 (`/ready`) | **DONE EARLIER** |
| Q17 (a superseded-only slot answers 500) | **BUILT** via Q4's new code |
| Q21 (lock and statement timeout) | **BUILT** (4b below) |
| Q26, Q31, Q35 (C-I4 reads the collection without a lock) | **BUILT**: lock first; the documented 409 with `recordVersion`; the LLD sentence "no locking is needed" is corrected |
| Q27 (a lower generation repeats the previous one) | **BUILT**: the previous generation comes from `retired_at` |
| Q28, Q29, Q45 (activating a superseded row or an incomplete promotion target) | **BUILT**: a superseded row answers 404; a `provisioning` or `migration_failed` target answers `409 MIGRATION_INCOMPLETE` |
| Q33 (a generation above 32 bits) | **BUILT**: 404 |
| Q37 (a tenant purge deletes a policy under legal hold) | **LEFT TO** Legal: nothing built; an alert and an audit line are the only recommendation |
| Q40 (the failure reason is dropped) | **BUILT**: logged (ids and reason only) |
| Q41 (count the target's points too) | **DEFERRED** (medium, needs Ingestion's count contract) |
| Q42 (the write fence) | **LEFT OPEN** by decision (OQ-41) |
| Q44 (a source of another tender) | **BUILT** if it is the one-line guard AN4 describes, else recorded unreachable |
| Q46 (a retry keeps its `migration_id`) | **BUILT** with 4a: a fresh id |
| Q50 (a slow Qdrant count holds locks) | **BUILT**: a 3-second cap |
| Q51 (compose Qdrant is single-node) | **BUILT** (orchestrator) |
| Q6, Q8, Q10, Q11, Q16, Q18, Q19, Q34, Q36, Q38, Q39, Q43, Q49, Q52, Q53 | **DECLINED** or not a defect: keep as is (the reason per item is in the analysis) |

## 3. The usage-metering reply (8) and the usage-feed note (5)

| Item | Outcome |
|---|---|
| TL-1 the fail-closed ceiling | **LEFT TO** the TL: accept the outcome only; verify the mechanism before agreeing |
| TL-2 the Valkey owner for the Rate Limit Service | **LEFT TO** the TL to name an owner |
| TL-3 the forwarder owner | **DONE EARLIER**: the forwarder is built here; the reply's "not implemented" is stale |
| TL-4 the correlation id (platform id plus a separate field) | **DEFERRED**: needs the Worker Pool and an engine tag |
| TL-5 the fail-closed denial `ENTITLEMENT_UNAVAILABLE` | **DEFERRED**: the Gateway's status or header for it is unverified |
| TL-6 whether the 23 November draft was sent | **LEFT TO** the TL: a fact only they know |
| TL-7 who owns the allow-list API | **DOCUMENTED**: the AI team owns the Gateway (LD-68), so it owns this; the build is infrastructure and deferred |
| TL-8 the embed breaker counts refusals | **DONE EARLIER** in this pass (engine 1.4.0) |
| UF-1 where the forwarder lives | **DECIDED**: this repository (`src/usage_feed`, `deploy/usage-feed`) |
| UF-2 the four proposals (topic, event type, `usage_reported`, `residency`) | **DECIDED**: sent to Commercial as proposals |
| UF-3 the correlation id | = TL-4: **DEFERRED** |
| UF-4 inference profiles against strict residency | **LEFT TO** Product: the default is no cross-region for a strict tenant |
| UF-5 ownership of the right-hand side of Commercial's map | **LEFT TO** the TL: confirm before the reply goes |

## 4. Items that blocked the builders, and the open rows

| Item | Outcome |
|---|---|
| 4a the `migration_failed` retry | **BUILT** (G4a): the reason `migration_retried`, an operator CLI (never a route), a fresh `migration_id`, the stalled-promotion sweep keyed on the last transition. It does nothing end to end until Ingestion's C-I7 call exists |
| 4b `lock_timeout` | **BUILT** (G4a, G1): a 5-second code default for local runs (the chart already sets it); SQLSTATE 55P03 becomes the typed 503 (corpus: `SCOPE_STORE_UNAVAILABLE` with `Retry-After`; generation: `ARTEFACT_STORE_UNWRITABLE`) |
| Row 59, output content safety | **LEFT TO** the TL and Tender: stay with HLD v0.29 (Tender's) until Tender confirms in writing |
| Row 60, `llm-context` in the engine | **DEFERRED**: an additive engine bump the Worker Pool must adopt; not before the tag question is settled |
| Row 61, auto-restart of a lost run | **DECLINED**: ASYNC-8 forbids an automatic transition; the alert stays |
| Row 62, the correlation id | = TL-4 |
| Row 63, the citing-sections read | **DEFERRED** until Tender states the caller and whether it wants offered or cited |
| Row 64, erasure and restore | **LEFT TO** Legal (D-28): nothing built |
| Row 67, the forwarder location | = UF-1 |
| Row 2, the retry route | = 4a |
| Row 20, the placement cache | **DECLINED**: version-keyed invalidation is not airtight today and the only reader is a one-row primary-key lookup |
| Row 21, a Valkey outage answers 200, not 206 | **DECLINED**: a cache outage is not a degradation of the result; the LLD sentence is ambiguous and is clarified |
| Row 33, the sweeps as CronJobs | **DOCUMENTED**: the chart's topology stands; the LLD text is corrected |
| Row 13, A-8 render | **LEFT TO** the TL: a renderer is a scope cut (S-6); the route stays `503 RENDERER_UNAVAILABLE` |

## 5. Decisions taken in the second half (1 December), with the advisor, not signed off by the TL

| Item | Outcome |
|---|---|
| Retention history after a tenant purge (RP-7) | **KEPT**: the history table survives a purge, as `artefact_audit_chain` does (AC-6, AC-1). It holds ids and day counts only. Erasure on offboarding would need a purge-time exception to RP-6: left to Legal with D-28 |
| An answer built only from reference collections | **FIXED (a regression from #102, not a decision)**: the resolver gives a reference-only scope the level `search`, so the creator got 404 on their own answer. `CorpusScopeAdapter.require_level` now judges the level on non-reference collections only (§6.2); a target of reference collections alone passes up to `answer` only; `generate` is still refused (an automated review showed that passing it would let a colleague act on another member's reference-only run). Test in `tests/isolation/test_scope_adapter.py` |
| Ungranted-at-level on a tender-less artefact | **404** (CG-8), not 403. On W-3 to W-7 a creator who is only downgraded is hidden as 404 but the run is **not** ended (ASYNC-15 is for lost access); test pinned |
| C-I4 and C-I5 tenant guard | **NOT ADDED**: the tenant a reference activation sends is Ingestion's contract and unconfirmed; a guard on `tenant_id` could break reference loading. RLS and mesh authentication stand; recorded as an open assumption |
| P-6 on a frozen or purging collection | **KEPT, documented**: the scope resolver lists active collections only (COL-10, SCOPE-11), so a quiescent frozen collection answers 404 and the 409/410 refusals are reached by a race |
| `LLMScopeResolutionRaise` | **BUILT (D4)**: counts the corpusscope guards that refuse a filter not built from the token (the SCOPE-1 hole); a missing active generation is a data state and is not counted |
| `LLMSweepStale` | **BUILT (D4)**: `kube_cronjob_status_last_successful_time` older than twice the chart schedule; assumes kube-state-metrics |
| Cache-failure alert | **BUILT (D4)**: sev3, `cache_failure_total` rate above zero for 10 minutes; both numbers are assumptions |
| `LLMCrossTenantAccessUntracked` | **CLOSED BY TEST**: the path is unreachable (empty ticket refused before emit); a test pins the refusal; no counter |
| `LLMRetryCapHit` | **LEFT TO llm-retrieval-generation-workers**: the retry loop is theirs; not built here |
