# Usage feed and the provider model map

One document with three parts.

| Part | For | Send to Commercial? |
|---|---|---|
| 1. Decisions for the TL | The TL | **No. Internal. Remove this part before anything is sent.** |
| 2. Reply to Commercial | Commercial (Usage & Metering), cc Finance and Product | Yes |
| 3. Usage record, version 1 | Commercial, for review; part of the reply | Yes |

Nothing here is sent or committed.

---

## Part 1. Decisions for the TL (internal)

### What Commercial asked, and the short answer

Commercial's note (a draft, not yet sent to us formally) asks for the exact `backend` value our usage feed sends for eight Bedrock model families, plus three questions (inference profiles, legacy ids, one-to-one). They say Finance and Product agreed that we own the right-hand side of their map.

We can answer two of the eleven now (legacy ids: none, because the service has never been deployed; one-to-one: yes, with three stated exceptions). The eight values and the inference-profile question cannot be answered until Product decides which exact Bedrock ids go in the Gateway's production routes: the Gateway records the id we configure, so the values follow from that choice. Part 2 says so and gives the rule for `backend`.

### What was built, and how it was verified

| Piece | What it is | Verified how |
|---|---|---|
| Forwarder | `src/usage_feed/`: receives the collector's OTLP/JSON, maps each model-call span to one usage record, publishes `ModelCallCompleted` to SNS (LD-117) | 15 unit tests (one over a body exactly as the collector posted it); `make ci` green (2,227 passed); the real `python -m usage_feed` entry point started, answered `/health`, returned 400 on a bad body and shut down |
| Collector config | `deploy/usage-feed/collector.yaml`: model-call spans only, content attributes deleted a second time, disk queue, retry without limit | Run end to end, below |
| Gateway routes | `deploy/usage-feed/aigw-usage.yaml`: the existing routes plus `preserveXRequestID` | Run end to end |
| End-to-end proof | `scripts/usage-feed-e2e.sh` (`make usage-feed-e2e`): Gateway, collector, forwarder, SNS, SQS on the local emulator | 6 of 6 records (`backend` is the model that answered for chat and embeddings, `rerank` for rerank); no content past the Gateway; 3 of 3 after a forwarder outage; 3 of 3 after a collector restart during one; no duplicates in 12 |
| Schema | Part 3 below, for Commercial's review | Fields checked against the real spans |

**Limits of that proof:** stand-in models, a local emulator, outages of only 20 seconds, no real AWS, no Bedrock. It shows the design works. It does not show Bedrock's behaviour.

### Three corrections to what we told Commercial earlier

1. **The span carries the tenant, request id, residency, payer, correlation id and capability only when the Gateway's header-to-span mapping is on** (`OTEL_AIGW_SPAN_REQUEST_HEADER_ATTRIBUTES`). Our earlier statements, and Commercial's HLD, say the span carries them without saying that. It does work on v1.2.0, but only with that setting.
2. **Envoy replaces every client `x-request-id` unless `preserveXRequestID` is on,** a valid v4 included. We had said only non-v4 ids are rewritten.
3. **A route's `modelNameOverride` does change `backend` for Bedrock and for rerank.** We had said it never shows on a span. That holds only for providers that report their own model (the stand-in we tested). For Bedrock (chat and embeddings) the Gateway's source at v1.2.0 records the request model, which is the override; the same for Cohere rerank. So `backend` for Bedrock is the id we configure, and the table values are our own routing choices.

### What the Gateway must be run with

```
OTEL_EXPORTER_OTLP_ENDPOINT=http://<collector>:4318
OTEL_AIGW_SPAN_REQUEST_HEADER_ATTRIBUTES=x-tenant-id:tenant.id,x-request-id:call.id,x-residency-mode:residency,x-payer:payer,x-correlation-id:correlation.id,x-capability:capability
OPENINFERENCE_HIDE_INPUTS=true
OPENINFERENCE_HIDE_OUTPUTS=true
preserveXRequestID: true            (on the client traffic policy)
```

The hide settings leave one attribute on a rerank span, `reranker.query`; the collector deletes it, and every other content attribute, before anything is published.

### Decisions for the TL

Moved to `docs/tl-decision-pack.md` (final), section A item 8 and section D: the forwarder's location, the four proposals to Commercial, the correlation id, inference profiles against strict residency, and who owns the right-hand side of Commercial's map.

### Go-live order, and why it matters

The forwarder rejects any span without a `payer`. The Worker Pool's current engine release sends no `x-payer`, and no tag carries it yet: `x-payer` is in the code from engine 1.3.1 (`ee759e0`, on `origin/main`), but the only tag past 1.1.0 is `engine-v1.3.0`, which does not send it (checked: `git show engine-v1.3.0:src/rag/infrastructure/gateway/client.py`). If the feed went live today, **every long-form call would produce an alert line and no record. That is silent under-billing.** The order is:
1. ~~Commit and merge the `x-payer` work~~ (done: it is on `origin/main`).
2. ~~Cut the engine tag~~ (done 2 December: `engine-v1.3.2`); the Worker Pool re-pins to it.
3. Only then switch the feed on.

We did not loosen the rule: a record without a payer cannot be billed correctly.

### Blockers, each with an owner

| Outcome needed | Owner |
|---|---|
| Which exact Bedrock model ids go in each route, per family, and which are available in the region (this fixes the table values) | Product, and whoever can give AWS access in ap-south-1 (deferred) |
| A real Bedrock call, to confirm the span shows the configured id (the source says it does) | Same AWS access (deferred) |
| The Gateway's production routes, and which models each tier gets | Us (the AI team owns the Gateway) and Product |
| The `capability` header sent on every Gateway call (the field is empty today) | Us; needs an engine change and a new tag |
| Registry framing of the events | Platform's encoder, not built |
| The topic, queue, subscription and dead-letter queue in AWS | Deferred |
| Commercial's review of the schema | Commercial |
| Outages beyond 20 seconds, the 30-minute recovery target, a disk-full queue | Not tested; needs a longer run |

---

## Part 2. Reply to Commercial

From: AI team
To: Commercial Team (Usage & Metering); cc Finance, Product
Re: your note on the `backend` values for the reconciliation model map

Thank you for the note. We cannot fill the table yet, and below we say exactly why, what we can already tell you, and what has to happen before we can. The usage record, the topic and the event we propose are in the schema below (Part 3), for your review.

### What `backend` is

`backend` is the model name the Gateway records for the call, copied character for character. It is not the Gateway's own route name. Where it comes from depends on the provider:

- **Bedrock (chat and embeddings):** Bedrock's answer carries no model name, so the Gateway records the model id configured on the route. `backend` is therefore exactly the Bedrock model id (or inference-profile id) we put in the route. We read this from the Gateway's own source at the version we run. We have not yet run it against Bedrock.
- **Providers that report the model in their answer (OpenAI-style):** the name the provider reported. We observed this on a running Gateway with stand-in models: a name with mixed case, a dot and a colon came through unchanged. Names with slashes or provider prefixes were not tested. If the provider names no model, a chat call records our own virtual model name (for example `draft`); an embedding call records an empty string on the span, and the forwarder then sends our virtual name (`embed`) as `backend` so it is never empty (rev 2.182). Neither matches a provider id, so you would report `unmapped_model`, which we think is the right outcome.
- **Rerank:** the model name configured on the route, or our virtual name `rerank` when none is configured. The Gateway version we run sends rerank to a Cohere-style backend, not through Bedrock, and rerank carries no token count.

So a route that renames the model changes `backend` for Bedrock and for rerank, and does not for a provider that reports its own name.

### Your eleven items

| Your item | Where we are |
|---|---|
| `anthropic.claude-sonnet-*` | In your proposed tier table (draft, and judge for premium), which is not yet decided. Pending: the exact Bedrock id, which needs the availability check in the region |
| `anthropic.claude-opus-*` | In your proposed table for specific premium scenarios, not decided. Pending: the exact id |
| `amazon.nova-lite-*` | Not in your proposed tier table. Pending: whether we use it at all |
| `amazon.nova-pro-*` | In your proposed table (judge), not decided. Pending: the exact id |
| `amazon.nova-premier-*` | In your proposed table (judge), not decided. Pending: the exact id |
| `meta.llama-*` | Not in your proposed tier table. Pending: whether we use it at all |
| `mistral.*` | Not in your proposed tier table. Pending: whether we use it at all |
| `cohere.*` | Not in your proposed tier table, where embeddings and rerank are self-hosted models, not provider-billed. The Gateway version we run has no Bedrock rerank route, so any rerank would go to a Cohere-style backend. Please say which of your rows rerank belongs to |
| **Inference profiles** | Not decided. If we configure an inference-profile id, `backend` carries that id exactly as configured (a profile id such as `apac.anthropic.…`, or the whole ARN if we configure an ARN), so those ids would need adding to your map. Which, if any, we use is for us to settle: a tenant with strict data residency is never served from another region, so a cross-region profile depends on the regions it spans |
| **Legacy ids** | None. The service has never been deployed, so no month you will reconcile contains any of our traffic |
| **One-to-one** | One Bedrock id configured on a route gives one `backend`, copied exactly, by construction. The exceptions are providers that report no model (our virtual name, also for embeddings since rev 2.182) and rerank, and they should show as unmapped. Your map shape (many provider ids to one backend) fits |

**Why the eight families are pending.** The values depend on which exact model ids go in the Gateway's production routes, which Product has not yet decided, and on which models are available in the region, which needs AWS access we do not have yet. They no longer depend on seeing what Bedrock returns: the Gateway records the id we configure. When the routes exist we will send each value, and confirm with a real Bedrock call that the span shows the configured id.

**Two differences between your list and your own proposed tier table,** worth settling before the values are sent: the tier table names Claude Haiku and Amazon Nova Micro, which are not in your list (so `anthropic.claude-haiku-*` and `amazon.nova-micro-*` would be unmapped), and it names `bge-m3` and `bge-reranker-v2-m3` as self-hosted models, which are not on the Bedrock invoice at all. We have not confirmed that table; it is marked "not yet decided".

### The feed, and what we propose

The path is as you decided: the Gateway, an OpenTelemetry Collector with a disk-backed queue, a small forwarder of ours, an SNS topic, and your SQS queue with its dead-letter queue.

We built it and ran it end to end locally, with stand-in models and a local queue emulator:
- Six calls produced six records. For chat and embeddings `backend` is the model that answered, and for rerank it is the virtual name `rerank`.
- No prompt, answer or document text reached the topic.
- A forwarder outage of 20 seconds lost nothing (3 of 3 records arrived), and neither did a collector restart during one (3 of 3).
- Twelve records had twelve distinct call ids; we saw no duplicates.

**We propose, for your review:**
- **Topic `gateway-events`.** With your rule that a queue is `<topic>-<consumer>-q`, your queue is then `gateway-usage-q`, the name in your note. Your queues are created by your team, as in your design.
- **Event type `ModelCallCompleted`,** one event per model call. The event sets the message attribute `EventType` to it, so a filter on that works.
- **An added field, `usage_reported`.** It is false when the provider gave no token count (a streamed answer with no usage, and every rerank), so you can tell "zero tokens" from "not reported".
- **`residency` kept in the record.** It is in the field list in §10.2 of your HLD but not in the stored-field list. Please say which you want.

### What we have not verified

- A real Bedrock call, to confirm that the span shows the configured id (the Gateway's source says it does).
- Outages longer than 20 seconds, and your 30-minute recovery target.
- Registry framing. Events are plain JSON today, and the framing waits for the platform's encoder, which is not built.
- The topic, queue and subscription in AWS. None exists yet.
- The `capability` field is empty: we do not send it yet.
- Long-form generation calls come from a separate service and do not yet carry the payer. Until they do, those calls would produce no record, so we will not switch the feed on before then.

### What we need to happen

1. **Your review of the schema:** the topic, the event type, `usage_reported` and `residency`.
2. **To know how rerank is billed.** The Gateway gives us no token count for it. If you need rerank reconciled, we need to know the billing unit.
3. **Nothing to be guessed in the map.** We will send real values only when we have them. Until then the right-hand side is open, which your `unmapped_model` handling already makes safe.

---

## Part 3. Usage record, version 1 (draft for review by Usage & Metering)

From: AI team
To: Usage & Metering (Commercial)

This is the per-call usage record the AI team sends, the topic and event it travels on, and where each field comes from. It follows Commercial HLD v0.48 §10.2. Everything marked **proposal** is for you to accept or change before it ships. Everything marked **observed** was read off a running Gateway (Agent Router v1.2.0, local, with stand-in models). Nothing here has been run against Bedrock.

### Transport

| Item | Value |
|---|---|
| Path | Gateway trace span, to an OpenTelemetry Collector with a disk-backed queue, to a small forwarder, to an SNS topic, to your SQS queue with a dead-letter queue (your decision on the transport) |
| Topic | `gateway-events` (**proposal**). With your naming rule (`<topic>-<consumer>-q`), your queue is then `gateway-usage-q`, which is the name in your note |
| Event type | `ModelCallCompleted` (**proposal**). One event per model call |
| Message attributes | The event sets the SNS attribute `EventType` to `ModelCallCompleted` and `TenantID` to the tenant, so a filter on either works |
| Envelope | The platform event envelope. `tenant_id` is the tenant. The record below is the envelope's `data` |
| Framing | Plain JSON today. Registry framing waits for the platform's encoder, which is not built. The framing will change to the registry framing when the encoder exists |
| Delivery | At least once. A repeated record has the same `call_id`, and you drop it on that |

### Fields

| Field | Type | Source | Notes |
|---|---|---|---|
| `call_id` | string (a uuid v4 as our service sends it; passed through unchanged) | request header `x-request-id`, set by the AI team's service on every Gateway call | **Observed:** the Gateway replaces every client id, even a valid v4, unless it is told to keep it. We run it so that it keeps the id |
| `tenant_id` | string | request header `x-tenant-id` | |
| `payer` | string (`tenant` or `platform`) | request header `x-payer` | Required. A span without it is rejected, not guessed. The value is passed through as sent; the AI team's service sends only `tenant` or `platform` |
| `task_class` | string | the virtual model name the caller sent (`draft`, `extract`, `embed`, `rerank`, `judge`, `refine-query`, `refine-instruction`) | Same value as `model_profile`; no separate header is sent |
| `capability` | string, free text | request header `x-capability` | Empty when not sent. **Not sent today** |
| `correlation_id` | string | request header `x-correlation-id` | Empty when not sent. The long-form value is still undecided on our side |
| `model_profile` | string | the virtual model name | Same as `task_class` |
| `backend` | string | the model name the Gateway records for the call, **copied character for character** | See below |
| `tokens_in` | integer | span `llm.token_count.prompt` | 0 when not reported |
| `tokens_out` | integer | span `llm.token_count.completion` | 0 for embeddings and rerank, and when not reported |
| `timestamp` | string, ISO 8601 UTC | span end time | Milliseconds, `Z` suffix |
| `residency` | string | request header `x-residency-mode` | In your §10.2 list, not in your stored-field list at §12. Say which you want |
| `usage_reported` | boolean | derived | **Proposal.** `false` when the provider gave no token count (a streamed answer with no usage chunk, and every rerank). Lets you tell "zero tokens" from "not reported" |

### What `backend` is

`backend` is the model name the Gateway records for the call (and, where it records none, our virtual name), taken from the span attribute `llm.model_name` (chat), `embedding.model_name` (embeddings) or `reranker.model_name` (rerank).

**From the Gateway's own source, at the version we run:**
- **Bedrock chat and embeddings:** Bedrock's answer carries no model name, so the recorded name is the model id set on the route (the route's override, or our virtual name when none). `backend` is therefore exactly the Bedrock model id or inference-profile id we configure, or the whole ARN if we configure an ARN.
- **Rerank:** the route's configured name, or the virtual name. The version we run has no Bedrock rerank route; rerank goes to a Cohere-style backend.
- **Providers that report the model in their answer:** that name, and our virtual name if they report none.

**Observed on a running Gateway, with stand-in models:**
- The name came through character for character (a mixed-case name with a dot and a colon was unchanged). Other forms, such as provider prefixes with slashes, were not tested.
- **If the provider names no model**, the Gateway records the virtual name (`draft`) for chat and an empty string for embeddings. **The forwarder sends the virtual name (`embed`) as `backend` for embeddings too** (rev 2.182, at Commercial's request: an empty `backend` goes to their DLQ). Neither matches a provider id, so you would report `unmapped_model`, which is the safe outcome. A span with no model name and no virtual name is not sent: it is rejected and alerted with its call id.
- A route that renames the model does not change `backend` when the provider reports its own name. For Bedrock and rerank it does, as above.
- Rerank carries no token count. If you need rerank reconciled, we need to know what it is billed in.
- The Gateway's backend resource name is **not** `backend`. It exists only as a metrics label.

**Not verified:** a real Bedrock call. The source says the span shows the configured id; a call would confirm it, including for an inference-profile id. The right-hand side of your `PROVIDER_MODEL_MAP` also waits on which exact ids Product approves for the routes.

### What the Gateway is run with

We run the Gateway with the settings that keep the caller's request id and the tenant headers on every call, and that keep prompt and answer text off the span. Without them, `call_id` would not be the caller's id and the tenant headers would be missing from the span. No content reaches the topic: the one attribute that can still carry text, a rerank query, is deleted before the record is made.

### Behaviour you can rely on

- A span with no `call.id`, `tenant.id` or `payer`, or with neither a model name nor a virtual name for `backend`, produces no record and an alert line with the call id and the field names, never a value.
- `call_id` is the caller's request id passed through unchanged **only where the Gateway routes set `preserveXRequestID`** (`deploy/usage-feed/aigw-usage.yaml` does; the production routes do not exist yet).
- A publish failure is retried by the collector's queue, so a record is delayed, not lost, while the queue lasts.
- The forwarder is stateless. It writes nothing but the topic.

### What is still open

| Item | Needed from |
|---|---|
| The `backend` values for each Bedrock family, and whether inference profiles are used | Which exact ids go in the routes (a decision not yet made), and availability in the region |
| Topic name, event type and the `usage_reported` field | Your review |
| `residency` in the stored record or not | You |
| Registry framing | The platform's encoder |
| Where each of these components runs in the cluster, and the queue size | Deferred until the platform exists |
