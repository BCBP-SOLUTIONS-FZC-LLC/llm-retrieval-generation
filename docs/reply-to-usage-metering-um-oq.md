# AI Team Reply to Commercial: Usage & Metering Hand-off and Open Items

| Field | Value |
| --- | --- |
| Purpose | Respond to the Usage & Metering hand-off of 30 November 2026, and consolidate the other items open between the AI team and Commercial |
| Audience | Commercial Team: Usage & Metering, Entitlements and Billing |
| From | AI team (Retrieval and Generation, which also owns and operates the Model Gateway, LD-68, LD-102) |
| Date | 30 November 2026 |
| In reply to | "Usage & Metering: Open Items Hand-off to the AI Team", 30 November 2026 (HLD v0.73, CD-62; Usage & Metering LLD 0.2; Entitlements LLD 1.31) |
| Status | Draft, pending approval by the AI team lead |

## Scope and basis

This reply answers each of the ten items in the hand-off, then lists the remaining items that are
open between our teams. For each item it states what is built, what is not, who owns it, and what
would close it.

Two limits apply. First, we hold the hand-off note but not Usage & Metering LLD 0.2, Entitlements
LLD 1.31 or HLD v0.73; where an answer depends on one of them, it says so. Second, the Rate Limit
Service and the Model Gateway are not implemented in the repository this team maintains for
Retrieval and Generation. Where we respond on their behalf we do so as their owner, and we state
what we have not verified. **This reply commits no delivery dates.**

## Summary of responses

| Item | Subject | Response | Owner | Status |
| --- | --- | --- | --- | --- |
| UM-OQ-16 | Fail closed on a missing token ceiling | Accepted as the target outcome (section 1). Not implemented; the implementation path is not yet confirmed | AI team (Gateway) | Open |
| UM-OQ-14 | `unlimited` means no limit | Accepted. Not implemented. To be enabled together with UM-OQ-16, and only after Entitlements PR #16 is deployed | AI team (Gateway) | Open |
| AI-V1 | `maxmemory-policy noeviction` on the rate-limit Valkey | Agreed in principle. The team has no infrastructure owner able to confirm the setting | To be assigned | Open |
| AI-V2 | Read-only ACL user for Usage & Metering | Agreed in principle, with credentials delivered through OpenBao. Same ownership gap | To be assigned | Open |
| AI-V3 | Token counter TTL | Accepted: at least 7 days after the period ends. Not implemented | AI team (Gateway) | Open |
| UM-OQ-11 | Allow-list configuration API | Not yet assessed: we do not hold LLD §18.2. We will respond or counter-propose once we do | AI team (Gateway) | Open |
| UM-OQ-12 | Usage feed | Partially implemented (section 2). No decision is requested of Commercial | AI team | Open |
| UM-OQ-13 | Provider usage export | Not an AI team decision: it rests with Commercial and Finance | Commercial, Finance | Not ours |
| CD-60 | Rate-limit deployment model | We hold no evidence on which to decide. Requires the platform edge owner | To be assigned | Open |
| AI-1 | Cluster measurement | Not performed: this team has no cluster available | AI team | Open |

## 1. Fail-closed contract (UM-OQ-16, UM-OQ-14, AI-V1, AI-V3)

The AI team accepts the following as the target behaviour:

1. When a tenant's ceiling key is missing, the Rate Limit Service refreshes once immediately, by
   discarding any local cache and reading Valkey again.
2. If the key is still missing, it denies the call with reason `ENTITLEMENT_UNAVAILABLE`, as a
   retryable error, and counts the denial in a metric.
3. It raises an alert when a ceiling has been missing for more than 5 minutes for any tenant, or for
   more than 10 tenants at once.

The value `unlimited` is read as no limit: the call is admitted and the counter continues to
increment.

None of this is implemented, and we have not run the Rate Limit Service against the Entitlements key. **The implementation path is not yet confirmed**: it requires the Rate Limit Service to read a per-request ceiling from a key that Entitlements writes and to keep monthly counters under the agreed key names, and we have not established that it can do so without custom code. Fail-closed will be introduced with a per-environment switch back to fail-open, because under fail-closed a single external writer decides whether every tenant can call a model.
Two conditions govern its introduction:

- **Sequencing.** Fail-closed is not enabled before Entitlements PR #16 is deployed. Until then,
  Entitlements deletes the key for unlimited tenants, and fail-closed would refuse every such tenant.
- **Separation from CD-57.** When the Rate Limit Service itself is unreachable, the Gateway continues
  to fail open with its SEV-2 alert. That is a distinct condition and is kept separate.

**Treatment of the denial.** The specification calls the denial retryable but does not give its HTTP
status, and how it is treated decides what happens to a long-form run. Our Gateway client reads
HTTP `429` as a quota refusal, and the Worker Pool then suspends the run as `quota_exhausted` for up
to 30 days, waiting for `TenantQuotaRestored`. A missing ceiling is a fault, not an exhausted quota,
and no restoring event would arrive for it. The AI team will therefore ensure that the denial is
recognisable as `ENTITLEMENT_UNAVAILABLE`, is not treated by our clients as a quota refusal, is
retried with backoff, and does not count toward any circuit breaker shared across tenants. The HTTP
status that carries it depends on what the Gateway can return, and we will confirm it once that is
established. No action is needed from Commercial.

**Counter TTL (AI-V3).** Each month's counter is to be retained for at least 7 days after its
period ends, with the expiry set atomically with the first increment so that no counter can exist
without one. This is not yet implemented.

**Metric name.** The name of the denial-count metric has not been chosen. It will be sent to
Commercial when the behaviour is implemented, as requested.

**Eviction policy (AI-V1).** We agree that an evicted ceiling must not silently refuse a tenant, and
that the memory alert should fire before the Valkey fills. The team does not operate that Valkey and
cannot confirm the setting.

## 2. Usage feed (UM-OQ-12)

The status against the five points raised:

| Point | Status |
| --- | --- |
| `x-payer` on every record | **Implemented in code; not merged or deployed.** Every Gateway call made by this service, and every call made by a worker through its engine, carries the tenant, so `x-payer` is `tenant` on all of them. **For the Worker Pool this starts only when it moves to an engine release that contains the change: the release it runs today sends no `x-payer`, and the new release has not yet been tagged.** The value `platform` is defined for calls with no tenant (reference-collection work and re-index campaigns), but nothing this service initiates currently runs without a tenant, so it is not yet sent |
| `x-correlation-id` on long-form calls | **Implemented in code, not merged or deployed, with a value that differs from the one previously accepted.** Within a request, the platform's `x-correlation-id` is sent. For the calls of a long-form run the engine currently sends `{run id}:{section}:{attempt}`, so that the cost of a retried call can be reconciled to its section (workers LLD G-14). Commercial's reply of 13 November (CD-57c) accepted the platform `x-correlation-id`. **The AI team proposes to send the run's platform `x-correlation-id` on those calls, as accepted, and to carry `{run id}:{section}:{attempt}` in a separate field of the usage record, which the AI team defines. This leaves the accepted value unchanged and keeps the retry linkage. No action is needed from Commercial.** The change requires the Worker Pool's agreement |
| Topic name and schema | Not implemented and not yet chosen. Both will be sent to Commercial for review when they exist |
| Batching format | Not decided. The reply of 13 November fixes the shape of the path: a collector with a disk-backed queue, a forwarder, an SNS topic, and an SQS queue with a dead-letter queue for Usage & Metering, framed under the platform event conventions. The batching within it remains open |
| Forwarder ownership | The AI team is responsible for the forwarder (CD-11, CD-57). Not implemented |

The `capability` header on every Gateway call is also not yet implemented. `capability` is free text,
as agreed, and Usage & Metering accepts values it has not seen.

For reference, an earlier measurement: each call exports one span carrying the tenant, the call
identifier, token counts and the model that answered, with prompt and answer text suppressed. When
exported directly to its destination, the span is dropped after a few seconds of outage. Exported
through a collector with a disk-backed queue, the records survived an outage of about 40 seconds that
included a restart of the collector. The collector has no exporter for SNS or SQS, which is why a
forwarder is required. The usage record's schema, including the field above, will be sent for review.

## 3. Other open items between the AI team and Commercial

These are drawn from the AI team's open-question register (LLD §20) and its draft response of
23 November 2026 on ENT-D3 and BL-OQ-19, the substance of which is restated here. Items covered in
sections 1 and 2 are not repeated.

| Service | Item | Position | Owner |
| --- | --- | --- | --- |
| Usage & Metering | OQ-95 | Three points remain open in our register: lossless delivery of the usage feed (section 2); per-tenant limit changes without a restart; and whether the quota window is a calendar month or the billing period. The hand-off moves the token limit to the Entitlements ceiling key, read per request, which may resolve the second and third for tokens. We have not confirmed this against the Usage & Metering LLD | Usage & Metering, AI team |
| Usage & Metering | OQ-114 | Four cluster tests have not been run, as no Gateway cluster is available: a changed limit taking effect through Envoy Gateway within 60 seconds (AI-1); the rate-limit service unavailable with fail-open (AI-3); the usage feed through the Gateway (AI-4); and the combined limit (AI-5). Fail-open is Commercial's decision (CD-57a) and stands | AI team, with the platform edge owner |
| Usage & Metering | OQ-112 | Which models belong to each `model_tier`, and who owns that mapping. The Commercial HLD states that Usage & Metering renders each tenant's tier into the Gateway allow-list and that the tier contents are owed by Product (BIZ-4). We hold no mapping, so the `plans` field on our model-list route remains unfilled | Product, Usage & Metering |
| Usage & Metering | OQ-99 | The rule that every call counts toward the tenant, with two categories attributed to the platform, is approved (CD-40). Untested: that the Gateway can count per tenant and per platform from the `payer` header. This requires the cluster described under OQ-114 | AI team |
| Usage & Metering | OQ-98 | A run suspended on quota resumes on receipt of `TenantQuotaRestored`. We have assumed that the event is emitted only after the new limit is in force, that `usage-rag-q` delivers it, and a value for the payload's `resource` field. **Please state the `resource` value.** Until then we act on both `tokens` and `llm_tokens` | Usage & Metering |
| Worker Pool | C-1 (workers' question C-1 to Commercial) | The Worker Pool does not read Entitlements: it follows the queue a run starts on, chosen by the API (section 3, Entitlements C-1). The workers will treat C-1 as closed once Commercial confirms that nothing remains open on its side and the Entitlements admission is deployed; it is not closed before then. Please confirm | Commercial |
| Worker Pool | Tenant suspension (`TenantStateChanged` with status `suspended`) | A live long-form run is now paused when its tenant is suspended, and failed with `tenant_suspended` if the tenant stays suspended for 30 days (the Worker Pool side is built; the API side that records the pause is merged and not yet deployed). The event is emitted by IAM Organisation & Membership, which derives it from tenant-lifecycle events; its LLD lists Billing's domain events among its sources. If a suspension that Commercial causes reaches IAM through those events, it will pause running generations. Please confirm that this is the intended effect, and whether Commercial emits any other suspension signal that should do the same | Commercial, IAM |
| Worker Pool | Longest quota suspension (workers WOQ-7) | A run suspended on quota waits at most 30 days from the moment it is suspended, after which it fails with `quota_exhausted`; the figure is a starting value that no team has contradicted. A token counter is monthly (`{YYYY-MM}`), so a window can run up to 31 days. Please state the longest time that can pass between a quota refusal and `TenantQuotaRestored`, and we will set the wait above it | Commercial, Worker Pool |
| Worker Pool | Gateway call identifiers (workers G-14) | Every Gateway call by a worker currently carries `x-correlation-id = run:section:attempt`, so a retried call's cost is tied to its section. Section 2 proposes to move it into a separate field of the usage record. The workers also treat a quota refusal as non-retryable, which is why the treatment of the fail-closed denial (section 1) matters | Worker Pool, AI team |
| Entitlements | C-1 | The dedicated-queue answers have been accepted and sent. Outstanding for Entitlements: deploy the admission in each environment and notify us. Outstanding on our side: confirmation from Platform that the mesh sidecar is enabled on `tender-app`; no owner is yet assigned. The ENT-I1 client address remains empty in every environment until both conditions hold | Entitlements; AI team side to be assigned |
| Entitlements | ENT-I1 contract | The client was built from Entitlements' note, not from its LLD: the route, `feature_flags` as an always-present array, `404` as no grant, and the request headers. Please advise if any differ | Entitlements |
| Entitlements | ENT-D3 Q1, Q4 | Availability of Bedrock models in `ap-south-1` and their exact identifiers: **deferred**. The Gateway has not been run against Bedrock, so no model can be stated as available. Requires AWS access in `ap-south-1` | Platform |
| Entitlements | ENT-D3 Q2 | English and Arabic evaluation of the draft and judge pairs: **deferred**. No evaluation set exists; it depends on Q1, and real tenant text cannot be used without consent. One pair in the proposed table conflicts with a rule stated in our earlier draft | Product, Tender, Commercial |
| Entitlements | ENT-D3 Q3 | Routing for the Opus profile (`draft-premium-max`): a rule is proposed; two of the four questions are for Tender and Product. Until resolved it is routed to no plan | Product |
| Billing | PD-LLM-1 R-1, R-2, R-4 | The same three matters as ENT-D3 Q1, Q2 and Q3. We recommend that PD-LLM-1 remain unapproved, and that no allow-list be rendered, until Q1 and Q2 have real results, since otherwise models never called would appear on a customer's allow-list | Platform, Product |
| Billing | BL-OQ-19 | The token add-on go-live gate is **not proven**: parts have been shown without a cluster (OQ-114 above), and the end-to-end test through the Gateway has not been run. `FEATURE_TOKEN_ADDONS=false` should remain. As the hand-off moves the token limit to the ceiling key, please advise whether this changes what the gate requires | Platform, then AI team |

## 4. Requests to Commercial

1. The Usage & Metering LLD 0.2 sections cited in the hand-off (§8.4.1, §18.2, §18.2.1, §18.3), so
   that UM-OQ-11 and the metric names can be answered from the text.
2. The deployment date of Entitlements PR #16 in each environment, since it gates fail-closed.
3. The `resource` value carried by `TenantQuotaRestored` (section 3, OQ-98).
4. The owner of the tier-to-model mapping (section 3, OQ-112).
