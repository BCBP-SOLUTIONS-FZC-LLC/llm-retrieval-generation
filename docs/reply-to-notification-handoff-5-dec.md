# Reply to Notification: generation-event hand-off of 5 December 2026

5 December 2026. Retrieval and Generation, LLD rev 2.186. SENT; Notification answered (see the end). Answers are from the code (`src/rag/application/events/contracts.py`, `src/rag/engine/*`) and the LLM HLD v0.33 (`llm-hld-docs`).

## C-LLM-1: Notification as a consumer

Agreed in principle. The consumer list is the HLD's to change (§12.1, §12.2); the queue is recorded in LLD §12.1 (rev 2.186). **LLM HLD v0.33 (merged 5 December 2026, for TL sign-off) now lists Notification as a consumer in §12.1 and §12.2 and adds `GenerationSuspended`.** Nothing in this service changes: we publish to `llm-generation-events` and do not own the subscription. Your queue name `llm-generation-notification-q` fits the pattern. We do not set the topic policy; that is Platform's.

## Confirmations on the payload

| # | Reply |
|---|---|
| 1 | **Your assumption is wrong.** `recipients` is an array of `{kind, id}` objects, `kind` being `user` or `department` (anything else is refused at request time). It can be empty. It is never an email address. Ids are strings; we do not promise they are platform user UUIDs, because they are echoed from the request that started the run. Notification must **expand `department` recipients itself** (Tender owns `tender_departments`; we mirror it, but the event carries the department id, not its members). The shape is ours and Tender accepted it on 29 October 2026 (LLD §5.7, OQ-68). |
| 2 | **No, it is optional** (`tender_id: str \| null`) on all four. Generation is Tender-bound in practice, but the schema allows null. Treat null as "no deep link to a tender". |
| 3 | `generation_id` is optional on `GenerationCompleted` and `GenerationFailed`, and **absent on `OutlineReady` and `ArtefactRegenerated`**. Every event carries `artefact_id`. `GenerationCompleted` and `ArtefactRegenerated` carry `artefact_version_id` and `version_no`. **Your collapse key `(tenant, user, run)` has no run id on two of the four events.** Where `generation_id` is present (`GenerationSuspended`, `GenerationProgressed`, usually `GenerationCompleted` and `GenerationFailed`) it is the run key. On `OutlineReady` and `ArtefactRegenerated`, `artefact_id` is the best key available, but one artefact can have several runs (A-5), so a collapse on it can merge a regeneration with the original run. `ArtefactRegenerated` is a document-version regeneration and is not a run. |
| 4 | **Yes, already.** `GenerationFailed.reason` is an enum: `scope_revoked`, `quota_exhausted`, `inference_unavailable`, `residency_capacity`, `artefact_store_unwritable`, `gate_expired`, `schema_violation`, `tenant_suspended`, `internal`. It also carries `failed_at_stage` (`outline`, `stage1`, `stage2`, `coherence`, `extract`) and section counts. No prose. Your suggested four (`quota`, `verification`, `input`, `system`) are not our values; map ours. The enum can grow, so treat an unknown value as `internal`. |
| 5 | **Yes, once per presented outline.** `OutlineReady` is published each time the outline activity writes the outline to the gate, including after a reviewer's edit loops back; `outline_version` increases. A redelivered write publishes nothing. |

**Envelope.** The publisher is `eventcommon`, which reserves and sets the `EventType`, `TenantID`, `Source`, `EventID` and `Subject` SNS message attributes. `EventType` is the event name. **Automation mode:** no `OutlineReady` is emitted when the run has no gate (the profile declares none) or for a regeneration (`save_outline` with `gated=false`: no run edge, no event).

## C-LLM-2: quota suspension

**Accepted: `GenerationSuspended`.** Built and merged to `main` on 5 December 2026 (PR #36). It is published on `llm.generation.events` in the same transaction as the `generating -> suspended` write, once per suspension. Fields: `artefact_id`, `generation_id`, `principal_id`, `reason` (`quota_exhausted` today), `sections_complete`, `sections_total`, `tender_id` (optional), `recipients` (`{kind, id}`, as above). Identifiers only. Resumption has no event; completion or failure follows. Schema: `schemas/events/generation_suspended.json`. The service has never been deployed to any environment, so nothing publishes it yet. It is the fifth type in the `EventType` filter on your queue, as HLD v0.33 §12.1 records. The existing `GenerationProgressed` frame with `reason: quota_exhausted` still goes out as before.

## Also for Notification

- `OutlineReady.gate_expires_at` is an RFC 3339 string. The gate timer is the Worker Pool's; when an expiry fails the run with `gate_expired` through the engine, you receive `GenerationFailed`. That timer behaviour is our reading of the LLD, not confirmed by the Worker Pool.
- Content is never in these events (identifiers, counts and status only).

## Notification's answer (5 December 2026)

Folded into Notification HLD v0.18.

- **Filter:** `llm-generation-notification-q` filters the five types `OutlineReady`, `GenerationCompleted`, `ArtefactRegenerated`, `GenerationFailed` and `GenerationSuspended`.
- **Departments:** Notification expands `kind: department` through Org & Membership, which needs a department filter on its internal members route; Notification is raising that with IAM. Until IAM has it, department recipients are counted as unresolved and not notified.
- **Collapse keys:** `artefact_id` for `OutlineReady`; `artefact_version_id` for completed and regenerated; `generation_id` for failed and suspended, falling back to `artefact_id`.
- **Failure reasons:** the nine `reason` values map to user guidance; an unknown value is treated as `internal`.

**Open, owed to Notification:**

1. Tell them when Retrieval & Generation first deploys to staging, so they can test against real events. Nothing is deployed to any environment today.
2. Tell them when the Worker Pool owner confirms the gate-expiry behaviour (the gate timer fails the run `gate_expired`). Not yet asked of the Worker Pool owner.
