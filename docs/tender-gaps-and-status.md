# What the AI team needs from the Tender Service: every gap, how it was closed, where it stands

From: the AI team (Retrieval & Generation service)
To: the Tender Service team
Date: 27 November 2026
Status: draft for the AI team's review before it is sent

## How to read this

This lists every point where our service depends on the Tender Service, or where Tender depends on ours. It includes the points we consider closed. Closed does not always mean Tender agreed, so each point says **how** it was closed.

Each point has one of four statuses:

| Status | Meaning |
|---|---|
| **Confirmed by Tender** | Tender's own document says it. We name the document. |
| **Decided by us** | We made the call and built it. Tender has not confirmed it. If Tender's side differs, the "if different" line says what breaks. |
| **Assumed** | We built to a guess because nothing written exists. |
| **Open** | Waiting on Tender, or on us, and not yet answerable. |

Documents we refer to:

- **Tender's interface document**, version 0.2, dated 8 October 2026.
- **Tender's own design document**, version 0.8, dated 7 October 2026.
- **Our requirements list for Tender**, dated 19 October 2026 (40 numbered lines). It says "silence means Tender accepts it". We found no written reply to it, so we treat the lines it carries as **assumed accepted by silence**, and say so below.
- **The pack specification we wrote for Tender to build against.**
- **Our replies of 29 October 2026**, which closed two of Tender's open items.

**One fact applies to everything below:** nothing here has ever run against the real Tender Service. Every test used a stand-in that we wrote ourselves. "Built" means built and tested against our own stand-in.

The Worker Pool's own questions are tracked separately and are not in this document.

## Summary

| # | Topic | Status | What we need from Tender |
|---|---|---|---|
| 1 | Which route serves packs, and what it returns | **Open** (our client and our own spec disagree) | Say which service and which routes |
| 2 | The fields we read from a pack | **Assumed** | Confirm each field exists |
| 3 | Two new pack fields: an outline per capability, and document-wide fact keys | **Open** | Confirm names and where they sit |
| 4 | Six Language Pack fields | **Assumed** (by silence) | Confirm or object |
| 5 | Who validates a pack | **Decided by us** (closed) | Nothing |
| 6 | Cache invalidation on a profile publish | **Assumed** (by silence) | Confirm the event shape |
| 7 | `TenderRestricted` | **Confirmed by Tender** (design) | Nothing, once it ships |
| 8 | A restriction flag on the document handover | **Assumed** | Say whether Tender will add it |
| 9 | `TenderPurged` and `TenderDocumentPurged` | **Assumed** | Confirm they are added to the catalogue |
| 10 | Terminal outcomes: declined, won, lost, withdrawn | Names **confirmed by Tender**; behaviour **decided by us** | Confirm what we do on each |
| 11 | Which departments own a tender | **Open, blocking** | Supply them |
| 12 | Erasure reaches both copies of generated text | **Assumed** | Confirm |
| 13 | Who may read a restricted tender | **Confirmed by Tender** in principle | Nothing |
| 14 | What Tender sends on every call | **Assumed** (by silence), one part **confirmed** | Confirm |
| 15 | Review comments on the regeneration request | **Confirmed by Tender** (their proposal) | Confirm the exact shape |
| 16 | Extraction: handle, event, result in one call | **Decided by us** (Tender's proposal) | Confirm |
| 17 | Streaming and two-phase answers | **Decided by us** | Confirm Tender will build the client |
| 18 | Who renders documents | **Confirmed by Tender** | Nothing |
| 19 | Safety check on generated text | **Decided by us** | Confirm Tender runs it |
| 20 | Event format, names and failure handling | **Confirmed by Tender** | Nothing |
| 21 | Recipients, correlation and generation id on events | **Decided by us**, shape accepted by Tender per our record | Confirm |
| 22 | Evidence grade values | **Decided by us** | Confirm the display mapping |
| 23 | Pausing a run when quota runs out | **Decided by us** | Consume the new field |
| 24 | A regenerated section: which event | **Open** (mismatch with Tender's catalogue) | Say which event Tender reads |
| 25 | Corpus-wide conflict report | **Decided by us** (deferred) | Nothing unless wanted |
| 26 | Progress to the browser | **Decided by us**, Tender has not confirmed | Confirm |
| 27 | Who creates a tender's collection | **Confirmed by Tender** (their proposal, agreed) | Nothing |
| 28 | The Workflow Engine | **Assumed** | Confirm |
| 29 | Error format | **Decided by us**, on an assumption | Branch on the new fields |
| 30 | Access errors shown to a user | **Decided by us** | Optional wording on Tender's screen |

---

## A. Packs: the Domain Profile and the Language Pack

### 1. Which route serves packs, and what it returns

- **What it is.** Before every search or generation we need the tenant's pack, pinned at one version for the life of a run.
- **Who owes what.** Tender (or the Domain Profile Service) serves it. We call it.
- **Status: Route settled, body open (updated 2026-11-30).** Tender HLD v0.12 (§7.3) fixes the routes: `GET /api/v1/internal/tenants/{tenant_id}/domains/{domain}/profile` and the same path ending in `/{concern}`, a pinned read with `version`, a latest read, `404 PROFILE_VERSION_NOT_FOUND` and `503`. The client is on that route since LLD rev 2.156 (engine 1.3.0).
  - Built: the route, the pinned read, the typed 404 and 503, and `domain` (and `profile_version` for a generation) on the generation and extraction requests.
  - Not built: the body. The client's codec still reads our old wrapper (`domain_profile` and `language_pack`); Tender's flat object of 20 concerns cannot be decoded until its LLD names the inner fields of 17 of them. Until then a real answer is `PackUnavailable`, which fails closed.
- **If different.** Every search would fall back to the platform default profile, marked degraded; generation and extraction would answer `503 PACK_UNAVAILABLE`.
- **We need.** Nothing now: Tender is in its HLD phase and we ask nothing of it. We read the inner fields when its LLD names them.

### 2. The fields we read from a pack

- **What it is.** We list every field we read: version stamps, eligibility per capability, capability ids, compliance-typed flags, disclaimers, section types with order and foundation flag, the system skeleton, tenant overrides, mandatory clauses, required-input rules, per-section retrieval settings, vocabulary, failure policy, completeness threshold, extraction schemas, taxonomy, content-safety settings for prompts, and a platform default profile.
- **Status: Assumed.** Our records say Tender builds against our specification. We found no Tender document that lists these fields one by one.
- **If different.** Each missing field changes one named behaviour, for example a missing mandatory-clause list means the completeness check has nothing to check.
- **We need.** Tender to confirm, field by field, which exist.

### 3. Two new pack fields (added in the latest release of our engine)

- **What it is.** The worker service needs two things from a pack, and neither is in the specification we wrote.
  - **An outline per capability.** A list of sections for each capability, each with a reference, a section type and a flag that marks foundation sections.
  - **Fact keys.** The document-wide fact names that the first stage captures and the final consistency pass compares.
- **Status: Open.**
  - `fact_keys` is in our specification, at the top level of the profile. Our code reads it inside `domain_profile`. The two must be reconciled (see item 1).
  - The outline per capability is in no specification. The worker team proposed the name `outline_skeletons` (a map from capability to a list of `{ref, section_type, is_foundation}`). Tender has not seen it.
  - Our reader rejects malformed values (at most 200 sections per outline and 500 fact keys) and treats a missing value as empty.
- **How it was closed.** The names are our proposal. They are in code and tested only against our stand-in.
- **If different.** With no outline, a long-form run cannot start (the worker refuses it as an internal error). With no fact keys, the consistency pass has nothing to compare.
- **We need.** Where the outline per capability lives in the pack, its name and shape, and whether `fact_keys` is correct as written.

### 4. Six Language Pack fields

- **What it is.** We require: the language tag, tone and register directives, preferred terminology with the terms it replaces, disclaimer wording per disclaimer name, the phrasing of each mandatory clause per section type, and date, number and currency conventions.
- **Status: Assumed (by silence).** We defined these to our needs and told Tender to object if the shape cannot carry them. We found no objection and no confirmation.
- **Left out on purpose.** Section heading labels (Tender renders them) and lexical analyser settings (Ingestion's).
- **If different.** Disclaimers, clause checks and date handling would fail for that language.
- **We need.** Confirm or object.

### 5. Who validates a pack

- **Status: Decided by us (closed).** We reject a pack ourselves: a skeleton that takes more than 15% of the model's context window, or a profile whose generation and judging model profiles are identical, is refused with `422` and the code `PACK_INVALID`.
- **Why.** We did not know whether Tender validates at publication, so we do not rely on it.
- **We need.** Nothing. Tender's own validation is welcome but optional.

### 6. Cache invalidation on a profile publish

- **What it is.** When a profile is published, the cached copy must be dropped.
- **Status: Assumed (by silence).** Tender's interface document proposes a `DomainProfilePublished` event and asks us whether it is one event per Domain-level publish or one per tenant. We answered in our requirements list: one event per Domain-level change, marked as affecting all tenants, and a tenant event for a tenant override. We consume it. No reply is recorded.
- **If different.** Stale packs keep serving until they expire, or are dropped too often.
- **We need.** Confirm the shape.

### Also on packs

- **Version rule.** A run pins the version it resolved and keeps it until it ends. A later publish changes the next run, never a running one. This matches Tender's interface document, which pins a deliverable to the version it was created under. **Confirmed by both sides.**
- **Fallback.** When no pack resolves we fall back to a platform default profile, marked as degraded. Our specification names it `default`. **Decided by us.** We need Tender to confirm that such a profile exists.
- **Two assumptions inside the pack.** (a) The strings in a required-input rule are entity keys from the taxonomy, and those are the entity types Ingestion tags documents with. (b) The source-authority order ranks the role `unknown` last. Both are **assumed**. If (a) is wrong, every entity reads as unresolved. If (b) is wrong, fact conflicts treat `unknown` as an ordinary role.

---

## B. Events Tender publishes to us

### 7. `TenderRestricted`

- **Status: Confirmed by Tender.** Tender's interface document and design document both list it, with `tender_id` and `restricted_at`. It is sent once and cannot be undone, and Tender can re-send it for every restricted tender of a tenant. We consume it idempotently.
- **What we do.** The tender's collection moves to a grant check at query time.
- **Note.** Tender's interface document marks the queue and the delete events as "proposed", so we have not seen it live.
- **We need.** Nothing beyond it shipping.

### 8. A restriction flag on the document handover

- **What it is.** When a document is handed to Ingestion, a `tender_restricted` flag tells Ingestion which corpus it belongs in.
- **Status: Assumed.** Tender's interface document lists the flag in the handover payload as a proposal. We heard second-hand (through Ingestion, on 23 October 2026) that Tender holds it as an assumption and has not committed.
- **How it is handled.** Our side treats the flag as optional. Absent behaves as false, and the `TenderRestricted` event stays the authority. We never guess `true`.
- **If different.** A document of a restricted tender can arrive before the restriction event. It is placed as ordinary and moved when the event arrives, so access is never wrong, only the physical placement lags.
- **We need.** Whether Tender will add the flag.

### 9. `TenderPurged` and `TenderDocumentPurged`

- **What it is.** A tender removed by retention or by a tenant leaving, or one document version deleted.
- **Status: Assumed.** Tender's interface document proposes both, on the condition that we agree. We agreed and built the consumer. Tender's design document (version 0.8) lists no purge event, so they are not yet in Tender's catalogue.
- **How it was closed.** On a working assumption that Tender adds them.
- **What we do.** On `TenderPurged` the tender's collection moves to "purging", and we delete the generated record. The collection row is kept.
- **If different.** A tender deleted on its own leaves its collection active and its documents searchable.
- **We need.** Confirm both events are in the catalogue and their payloads.

### 10. Terminal outcomes

- **What it is.** A tender reaches declined, won, lost or withdrawn.
- **Status.** The names `TenderDeclined`, `TenderWon`, `TenderLost` and `TenderWithdrawn` are **confirmed** in Tender's design document. The behaviour is **decided by us**.
- **What we do.** On any of the four we archive the tender's generated record read-only and refuse regeneration on it (a closed tender answers `409`). A withdrawn tender is archived and never purged.
- **If different.** If Tender expects these to be reversible, or expects withdrawn to delete, our archive is wrong.
- **We need.** Confirm the behaviour on each.

### 11. Which departments own a tender (blocking)

- **What it is.** For an ordinary (not restricted) tender, a user may search its documents only if one of their departments owns the tender's work. We need the list of owning departments.
- **Who owes it.** Tender. It is Tender's own domain state, and we proposed no way to carry it.
- **Status: Open, and blocking.** Our design records this as "Tender's", but in the code nothing writes the list. We checked: collections are created with an empty list and no code path sets it. The access check compares the caller's departments with that list, so **today nobody can search an ordinary tender's collection**. Restricted tenders use a different check and are not affected.
- **We need.** Tender to supply the owning departments for each tender, by whatever interface Tender chooses, and to keep them current when work is reassigned. Without it the most common case cannot be built.

### 12. Erasure reaches both copies

- **What it is.** Tender stores the document versions a user sees. We also keep our own copy of the generated record while a tender is open, archive it when the tender closes, and delete it on `TenderPurged`.
- **Status: Assumed.** We kept our copy because regeneration and the audit trail need it. The assumption is that when an erasure request arrives, it reaches **both** copies.
- **If different.** An erasure leaves our copy behind.
- **We need.** Confirm that an erasure request, or a tenant leaving, results in `TenderPurged` or the tenant purge reaching us.

### 13. Who may read a restricted tender

- **Status: Confirmed by Tender in principle.** Tender's interface document independently states that restricted-tender scope comes from the restriction event and a grant check at query time, because no grant event reaches us. The IAM team's Tender access service owns grants.
- **What we do.** For a restricted tender we check the caller's grant with that service on each request, cached for 60 seconds, and only when the request names the tender.
- **Bound.** After a revocation, access can last up to about 90 seconds in the worst case (our 60 seconds plus the access service's own 30).
- **Open on IAM's side, not Tender's:** permission for our service to call that check is assumed and will be tested at the first real integration.

---

## C. Calls Tender makes to us

Endpoints (all under `/api/v1`): `POST /generations`, `POST /generations/{id}/outline/approve`, `POST /generations/{id}/outline` (revise), `POST /generations/{id}/cancel`, `POST /generations/{id}/resume`, `POST /artefacts/{id}/regenerate`, `POST /artefacts/{id}/sections/{section_ref}/regenerate`, `POST /extractions`, `POST /extractions/async`, `POST /classification/propose`, `POST /sections/drafts`, `POST /search`, `POST /answers`, `POST /required-input-checks`.

### 14. What Tender sends on every call

- **Status.** Tender's interface document **confirms** these: the tenant explicit and never in a body, the originating user or the tenant's automation principal, and `traceparent`, `x-request-id` and the Tender's trace id as the correlation value (all marked settled there). Tender also **proposes** sending `regime` and `structure` on every call, as values it owns, and we accepted that. Everything else here is **assumed accepted by silence** from our requirements list:
  - the tenant in the `x-tenant-id` header;
  - an `Idempotency-Key` on every start call, so a repeat after a lost reply starts no second run;
  - `recipients` on every call that starts a run, regeneration included, as a list of `{kind, id}` where `kind` is `user` or `department` (any other value is refused);
  - `tender_section_ref` as plain text, and `section_type` taken from the profile;
  - `trigger_document_version_id` on extraction when a document version triggered it;
  - the `outline_version` the reviewer saw when approving an outline, sent also for an automatic approval, and a stale version is refused with `409`;
  - outline edits and cancels go through our routes, never through the Workflow Engine.
- **`recipients`.** Closed on 29 October 2026: our record says Tender accepts the shape as we defined it. We do not hold Tender's own wording of that reply. Separately, the owner of the shared relay must declare `recipients` as the recipient field (Tender's design document carries this as an open item).
- **If different.** A missing or differently shaped recipient means a progress event reaches no browser.
- **We need.** Confirm each of the assumed lines, and confirm the 29 October acceptance in writing.

### 15. Review comments on the regeneration request

- **Status: Confirmed by Tender** (their proposal, our agreement). Tender proposed that the review context travels on the regeneration request, and we adopted it. We **removed** our own read from Tender and its failure mode.
- **Shape.** For each comment: its body, the passage it quotes, its thread, whether it is resolved, whether a person or the system wrote it, and the outcome that returned the work. We use it for that request only and store none of it.
- **If different.** If Tender cannot carry this on the request, a read route from Tender comes back, which is a new dependency.
- **We need.** Confirm the exact comment shape.

### 16. Extraction: a handle, an event, the result in one call

- **Status: Decided by us**, following Tender's proposal. We publish `ExtractionCompleted` (identifiers only), and the result is read in one call. The result carries per field: the key, the extracts with their document version and locator, the interpretation, and an outcome of found, not applicable or not found. A field gap says why: `not_applicable` where the profile marks the field conditional and the condition is false, `no_supporting_evidence` otherwise. We use the profile's source-authority order to choose one interpretation where sources conflict.
- **If different.** Key Tender Information cannot be stored or shown.
- **We need.** Confirm the event and the result shape.

### 17. Streaming and two-phase answers

- **Status: Decided by us.** Answers and drafts stream as Server-Sent Events, one media type on every path. Phase one is an unverified draft. Its citations are not actionable until the `verdict` frame arrives.
- **What Tender confirmed.** Its interface document says the entry points and their schemas belong to us, and that its own browser progress comes from the stream gateway, not from this stream.
- **What remains.** Whether Tender's client will implement the two-phase reconciliation. We found no confirmation.
- **If different.** If Tender shows phase one as final, unverified citations look verified. If Tender cannot consume this stream, the transport changes.
- **We need.** Confirm Tender builds the client as described.

### 18. Who renders documents

- **Status: Confirmed by Tender.** Tender's interface document leaves rendering to Tender. We return structured content, and the render route returns `503 RENDERER_UNAVAILABLE`. It reopens only if Tender asks us to render.

### 19. Safety check on generated text

- **Status: Decided by us.** We screen the prompt only. We run no check on the generated text, because it passes a human review before anyone acts on it, and the check belongs where that review happens, which is Tender. The record column for the check is always written "not run".
- **If different.** If Tender runs no such check, generated text reaches reviewers unchecked.
- **We need.** Confirm Tender runs output safety.

---

## D. Events we publish to Tender

### 20. Event format, names and failure handling

- **Status: Confirmed by Tender.** The topic `llm.generation.events` (and `llm.document.events`, which Ingestion publishes), type names in PascalCase, the registry header on every payload, and dead-lettering at the fourth receive (the queue's redrive limit of five is the backstop). We ship the types as listed, and Tender uses them as shipped.
- **Our side.** We wrote the encoder for the registry header ourselves, because the shared library leaves it to each service.
- **We need.** Nothing.

### 21. Recipients, correlation and generation id on events

- **Status: Decided by us.** Every progress event carries `recipients` (copied from the request, never guessed), the originating principal and the correlation value echoed from the request. A draft and an extraction carry a stable `generation_id`. Tender's interface document asked for all of this.
- **If different.** A progress event reaches no browser.
- **We need.** Confirm (see item 14).

### 22. Evidence grade values

- **Status: Decided by us.** The four values in order, lowest first: `NOT_COMPUTED`, `INSUFFICIENT`, `PARTIAL`, `SUPPORTED`. "Not computed" is kept distinct from "good enough". Tender's interface document names no values, so nothing contradicts them. Tender maps them to display.
- **If different.** The values would be renegotiated and the stored enum migrated.
- **We need.** Confirm the mapping.

### 23. Pausing a run when quota runs out

- **Status: Decided by us.** A paused run is announced with `GenerationProgressed` carrying `run_status` of `suspended` and an optional `reason` of `quota_exhausted`. Tender's interface document asked for a quota-suspension signal and says it does not carry the type yet.
- **Open on another team:** the Worker Pool must publish at the moment it pauses a run.
- **We need.** Tender to consume the field and show the run as paused until `TenantQuotaRestored` resumes it.

### 24. A regenerated section: which event (open mismatch)

- **What it is.** When one section is regenerated, which event does Tender read?
- **Our decision.** A section regeneration publishes `SectionCompleted` with `origin` set to `regeneration` and a list `superseded_version_ids`, because each section edit would otherwise create a document version. `ArtefactRegenerated` is published only when a document version is created.
- **Tender's catalogue.** Tender's interface document expects `ArtefactRegenerated` carrying `section_id` and names no `superseded_version_ids`. Tender says it uses types as shipped, but we do not have its confirmation that it will read `SectionCompleted` for this.
- **Status: Open.**
- **If different.** An approved document stays shown after a section edit has replaced it.
- **We need.** Which event Tender reads, and confirmation that it keys approval on the document version id and shows an older version as replaced.

### 25. Corpus-wide conflict report

- **Status: Decided by us (deferred).** Not part of the first release. Tender's list of events it consumes names no such type, so there is no consumer. The check that compares fact keys across the evidence of one generation stays. It reopens if Tender asks for a corpus-wide report.

### 26. Progress to the browser

- **What it is.** Tender no longer relays progress. A forwarder in our own service posts our events, unchanged, to the Workflow Stream Gateway.
- **Status: Decided by us.** This follows the Workflow team's answer on 25 November 2026 (they will not carry our events in their own consumer) and the high-level design change that moved the relay. It is **planned, not built**. Tender has not confirmed it, and the gateway refuses our calls until the Platform team registers our service account's namespace.
- **If different.** The design document still says "Tender relays progress" in several places until it is updated.
- **We need.** Tender to confirm it no longer relays progress.

---

## E. How the two services fit together

### 27. Who creates a tender's collection

- **Status: Confirmed by Tender** (their proposal, our agreement). Ingestion creates the collection on the first document of a tender, and stamps each entry with the collection id, tender id and tenant id. We write our own collection rows and filter on all three. Tender calls nothing before ingestion. A tender with no collection or no activated index returns an empty result and a gap report, never an error.
- **We need.** Nothing.

### 28. The Workflow Engine

- **Status: Assumed.** From the Workflow team's note of 19 October 2026: Tender starts the deliverable's engine instance and completes its tickets from our events. We call the engine for nothing, and our long runs execute inside our own service. The tickets belong to the deliverable, never to sections.
- **If different.** Tickets do not move unless Tender completes them.
- **We need.** Tender to confirm it completes the tickets from our events under the tenant's automation principal.

### 29. Error format

- **Status: Decided by us, on an assumption.** Every error is an RFC 9457 problem in the platform library's shape. Branch on `status` and `errorCode`, which is upper snake case. The assumption is that the platform confirms that shape as canonical. If not, the codes are renamed and Tender's handling changes.
- **We need.** Handle by `errorCode`, and treat an unknown `reason` on `GenerationFailed` as `internal`.

### 30. Access errors shown to a user

- **Status: Decided by us.** A collection the user may not see and one that does not exist both return `404 COLLECTION_NOT_FOUND`, because we cannot confirm existence without leaking it.
- **Cost.** A user who can see the tender in Tender's own screen still gets a not-found.
- **We need.** Optional: Tender may word its own screen, for example "you do not have access to search this tender's documents". No message about this has been sent. It reopens if Tender raises it as a product problem.

---

## Please confirm

1. Which service serves packs, the routes, and the response body (item 1).
2. That each pack field exists (items 2, 4), including where the outline per capability and the fact keys live (item 3).
3. The shape of the profile-published event (item 6) and that a `default` profile exists.
4. Whether the restriction flag will be added to the document handover (item 8).
5. That `TenderPurged` and `TenderDocumentPurged` are in your catalogue, with their payloads (item 9).
6. The behaviour on declined, won, lost and withdrawn (item 10).
7. **The owning departments of each tender, and how you will keep them current (item 11). This blocks ordinary-tender search.**
8. That an erasure reaches both copies (item 12).
9. The lines in our 19 October requirements list, and the 29 October recipient shape, in writing (item 14).
10. The review-comment shape (item 15), the extraction event and result (item 16).
11. That you build the two-phase streaming client (item 17).
12. That you run the safety check on generated text (item 19).
13. The evidence grade display mapping (item 22), and handling of the paused state (item 23).
14. Which event you read for a regenerated section (item 24).
15. That you no longer relay progress to the browser (item 26).
16. That you complete the Workflow Engine tickets from our events (item 28).
