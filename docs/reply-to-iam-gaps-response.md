# Reply to IAM's response to the AI team's gap file

From: AI team (Retrieval and Generation service, the API)
To: IAM team
Re: your response to items 1 to 4

Thank you for the quick answer. We checked each point against IAM's merged code and against our own service. For each item below: what we found, then what we need from you. Where we could not find something, we say where we looked, so you can point us to it if we missed it.

One point first, because it affects item 1. The changes your response cites (#78 on Org & Membership, #34 on Tender ACL, #78 on User Profile) admit the **Worker Pool** (`llm-workers`, namespace `llm-workers`). They do not admit our API service. The two have different identities and both need admitting.

## 1. Admit our API on I-8, TAC-4 and `llm-context`

**What we found**
- **Org & Membership:** the authorization policy and network policy admit the Worker Pool's ServiceAccount in namespace `llm-workers` on `GET */memberships`. We found no entry for `llm-retrieval-generation` or namespace `tender-app`, and no `llmApiCaller` setting anywhere in the chart.
- **Tender ACL:** the same. Nothing for our API.
- **User Profile:** the placeholder is still in the values (`app.kubernetes.io/name: rag-generation`), and its documents still call it a placeholder.
- We also looked at the other open change on each of these three (the "Tender gap fix") and found nothing for our API in it.

**Consequence.** Until our API is admitted, its calls to these three routes are not admitted in a cluster. They are sent correctly (each header once, from one shared context), but no policy names us.

**Our identity, for your charts**

| Item | Value |
|---|---|
| Caller identity | `llm-system`, on all three routes, and nothing else |
| Namespace | **UNVERIFIED (3 Dec 2026): `tender-app` is withdrawn; Platform assigns the namespace (Tender TND-Q66).** Earlier text said `tender-app` (shared with the Tender Service, so the namespace alone does not identify our API) |
| ServiceAccount | `llm-retrieval-generation` |
| Pod label | `app.kubernetes.io/name: llm-retrieval-generation` (API pods only; our migration and sweep jobs use the same ServiceAccount but do not carry the label, and must not be admitted) |
| Istio principal | **UNVERIFIED:** `cluster.local/ns/<namespace>/sa/llm-retrieval-generation`, namespace pending Platform (was `tender-app`) |
| Egress | TCP 8080 to `iam-org-membership`, `iam-tender-acl`, `iam-user-profile` in namespace `iam` |

**What we need to happen**
1. Our API (the identity above) admitted on I-8, TAC-4 and `llm-context`, alongside the Worker Pool. The User Profile placeholder `rag-generation` in `ai` is replaced by it.
2. To know when that is in place. We will not treat item 1 as done before then.
3. To understand how admission works on Tender ACL and User Profile. They appear to have only a network policy and no authorization policy. We need to know whether the `llm-system` header is checked in code.

## 2. Audit Log: entries from this service

**What we found**
- The two audit queues (`llm-generation-audit-q`, `llm-index-audit-q`) and the eight `llm.*` entry types exist in the Audit Log change that is not yet merged. They are not in the merged code. The tiers match what we proposed. Thank you.
- We could not find the numbering "vocabulary 159 to 166" you mention, and the Audit Log LLD does not yet describe the LLM queues.
- Dropping `llm-document-audit-q` is fine for us. One correction to the reason: `llm-document-events` is a real topic. Ingestion publishes it and we consume it (`DocumentPurged`). We did not say it does not exist. If the Audit Log wants those events, that is a question for Ingestion.

**Your question: please confirm the five event names.** We can confirm three. The other five are not events we publish.

| Entry type | Our event | Topic | What we can say |
|---|---|---|---|
| `llm.generation.completed` | `GenerationCompleted` | `llm-generation-events` | Confirmed. |
| `llm.generation.failed` | `GenerationFailed` | `llm-generation-events` | Confirmed. |
| `llm.generation.cancelled` | `GenerationCancelled` | `llm-generation-events` | Confirmed. We publish it, although LLM HLD §9.4 does not list it. |
| `llm.section.regenerated` | none of that name | | A regeneration is `SectionCompleted` with the payload field `origin` set to `regeneration`. A first-time section is also `SectionCompleted`. |
| `llm.fact_conflict.resolved` | none | | A record in our own audit store, not an event. |
| `llm.section.flagged` | none | | Same. |
| `llm.artefact.archived` | none | | Same. |
| `llm.artefact.purged` | none | | Same. |

So five of the eight types cannot arrive over the bus today, whatever the mapping. Our event type names are PascalCase.

**What your mapper will do with our events.** As we read the mapper, it looks only at the topic and the envelope type, and neither queue has an event-type filter:

| Our event | Topic | Result |
|---|---|---|
| `GenerationCompleted` | generation | `llm.generation.completed` |
| `GenerationFailed` | generation | `llm.generation.failed` |
| `GenerationCancelled` | generation | `llm.generation.cancelled` |
| `SectionCompleted` | generation | `llm.unknown` (the mapper does not read `origin`) |
| `GenerationStarted`, `GenerationGapReported`, `OutlineReady`, `GenerationProgressed`, `ExtractionCompleted`, `ArtefactRegenerated` | generation | `llm.unknown` |
| `IndexGenerationActivated`, `CollectionProvisioned`, `CollectionPromoted`, `CollectionStatusChanged`, `ProfileCacheRefreshed` | index | `llm.unknown` |
| `IndexGenerationFailed`, `CorpusConflictDetected` | index | declared, not published today |

Progress and section events are frequent, so this would be a large stream of `llm.unknown` rows at `security_3y`, with your unknown-type alarm firing. We do not think that is what you want.

**What we need to happen.** We have not started building anything for the five types we do not publish, and will not until these are settled.
1. **The two audit queues in place, so that our events arrive.** Today they exist only in a change that is not yet in the code IAM has merged, so nothing arrives.
2. **Only the types that are meant to arrive reach each queue.** Today every type on our two topics reaches the mapper, and anything unrecognised becomes `llm.unknown`. For reference, our publisher sets the SNS message attribute `EventType` to the envelope type on every event, so a filter on that attribute is possible. We need to know which types each queue is meant to receive.
3. **A decision on `llm.section.regenerated`.** It cannot be told apart from a first-time `SectionCompleted` by type alone, only by the payload field `origin`. We need to know whether it is meant to be recorded, and if so how it will be recognised.
4. **A decision on the other four** (`fact_conflict.resolved`, `section.flagged`, `artefact.archived`, `artefact.purged`). They exist only as records in our own store. The routes we can see are: IAM does not record them; we publish new events for them (a decision for our TL, a sizeable change, and a tenant purge would produce one entry per artefact); or they are written directly through AL-5, which would need our service admitted there. We need to know which outcome is wanted.
5. **How a cross-tenant read by our operator route is recorded.** It carries the operator, the tenants and a ticket reference. `llm.cross_tenant_access` is not in your taxonomy; only `security.cross_tenant_access`, by direct write on AL-5, exists.

## 3. Gateway route and the operator `jwt_authn`

**Deferred.** Both parts depend on the platform edge, which does not exist for us yet: the gateway our route attaches to, and the operator `jwt_authn` provider. Your answer is clear (each service owns its own route; the operator provider is the Platform team's), and we have nothing more to ask until the platform edge exists. We will pick this up then.

**One correction to our own gap file.** We listed our public routes as `/api/v1/generations`, `/api/v1/retrieval` and `/api/v1/collections`. There is no `/api/v1/retrieval`. Our public prefixes are:

`/api/v1/answers`, `/api/v1/artefacts`, `/api/v1/classification`, `/api/v1/collections`, `/api/v1/extractions`, `/api/v1/generations`, `/api/v1/required-input-checks`, `/api/v1/retrieval-sets`, `/api/v1/search`, `/api/v1/sections`, and the operator route `/api/v1/operator`.

`/api/v1/internal/*` and `/api/internal/models` stay inside the cluster. Our own route listed only four of these prefixes and now lists all of them.

**What we need to happen.** Nothing for now.

## 4. Worker Pool items and the `membership-rag-q` row

**What we found.** IAM's AsyncAPI lists `membership-rag-q` with two types (`TenantMembershipsPurged`, `TenantStateChanged`) and describes the queue as proposed. `MembershipRevoked` is not in the row. We could not see the fix your response describes.

**What we need to happen.** Nothing. The queue, its dead-letter queue and the subscription filter are ours to create, and the filter will list all three types. We note the table does not yet list `MembershipRevoked`.

## What we need to happen, in order

1. Our API admitted on I-8, TAC-4 and `llm-context` (ServiceAccount `llm-retrieval-generation`, namespace `tender-app`, label `app.kubernetes.io/name: llm-retrieval-generation`), and to know when it is in place.
2. The audit queues in place, so that our events arrive.
3. The audit queues receiving only the event types that are meant to arrive, and to know which those are.
4. A decision on `llm.section.regenerated`.
5. A decision on the four types we do not publish.
6. To know how our operator cross-tenant reads are recorded.

Deferred until the platform edge exists: item 3 (gateway route and the operator `jwt_authn`).

Everything above comes from IAM's merged code and from our own service. Whether anything is deployed cannot be read from code, and we make no claim about it.
