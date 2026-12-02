# Reply to Commercial: your review of the usage feed v1

**Draft, not sent.** From: AI team. To: Commercial (Usage & Metering); cc Finance, Product.
Re: your reply of 2 December 2026 (`2026-12-02-ai-team-usage-feed-reply.md`) to our usage record v1 and our note on the `backend` values.

Thank you for the review. We made the one change you asked for, we agree with your four answers, and below are the answers to your four questions, with what we tested and what we did not.

## 1. The change you asked for: done

An embedding span can come back from the Gateway with no model name, which gave `backend = ""`. The forwarder now sends the span's virtual name (`embed`) as `backend` in that case, as chat already does (`draft`) and rerank (`rerank`). You will see it as `unmapped_model`, as you described.

If a span has neither a model name nor a virtual name, the forwarder sends no record: it rejects the span and raises an alert line with the call id and the missing field. We do not guess a value.

**Tested:** a unit test that failed before the change and passes now (an embedding span with no model name gives `embed`; a span with neither is rejected). The full local run of the feed (Gateway, collector, forwarder, topic, queue on an emulator) passes after the change: 6 of 6 records with every field as expected, no prompt or answer text past the Gateway, 3 of 3 records after a forwarder outage and after a collector restart, and no duplicates in 12 messages.

## 2. Your four proposals: noted as accepted

| Item | What we do |
|---|---|
| Topic `gateway-events`, your queue `gateway-usage-q` | Configuration only, as you say. |
| Event type `ModelCallCompleted` with the `EventType` message attribute | The publisher library sets the `EventType` attribute on every message from the envelope type (read in its source). This forwarder publishes only `ModelCallCompleted`; we will not publish another type from it without that attribute, and the attribute is always set by the library. **Tested:** on a local emulator, a queue subscribed with the filter policy `EventType = ModelCallCompleted` received a message carrying that value and did not receive one carrying another. That test set the attribute by hand; we did not run the forwarder's own message through a filter policy. |
| `usage_reported` (boolean) | We send it. Treat it as informational until you read it. |
| `residency` kept in the record | Kept. |

## 3. Things that already match, and one condition

- **`payer` required, no guessing.** Your order (merge, tag, switch the feed on last) is ours. The release that sends `x-payer` is tagged (`engine-v1.3.2`, and `engine-v1.5.0` since). The Worker Pool's re-pin to it is not merged yet, so the feed stays off. We will tell you when the re-pin is merged; keep `INGEST_REQUIRE_PAYER` off until then.
- **`call_id` unchanged.** It is the caller's request id passed through unchanged **only where the Gateway routes set `preserveXRequestID`**. Our local routes do. The production routes do not exist yet; we state this as a condition, not a fact about production.
- `tenant_id`, envelope with the record as `data`, plain JSON until the registry encoder exists, and `residency`, `capability` and `correlation_id` as free text: as you wrote.

## 4. Your questions

1. **Task classes.** Your own HLD (v0.48, §10.2) already lists the seven names we send: `draft`, `extract`, `embed`, `rerank`, `judge`, `refine-query`, `refine-instruction`. Our record carries `task_class` with that value, equal to `model_profile`; a test pins the seven to your list. So the mapping from our side is the identity. Your `TASK_CLASS_MAP` is empty until you tell us what categories it should map to (for example for reporting): please send that list. We will not invent it.
2. **Rerank.** Agreed: it has no token count from us, so it adds nothing to a tenant's tokens. The billing unit for rerank has to come from Finance and Billing; we are not the source.
3. **Gateway traffic metric.** `gen_ai_server_request_duration_seconds`. Its `_count` is the request volume. The Gateway also exposes `gen_ai_client_token_usage`. Labels include `gen_ai_operation_name` (`chat`, `embeddings` or `rerank`), `gen_ai_request_model`, `gen_ai_backend` and `gen_ai_provider_name`. **Checked** on a running Gateway (v1.2.0) with a stand-in model, for chat, embeddings and rerank; **not** checked with Bedrock. The Gateway serves these on its admin port at `/metrics`. Your "feed silent" alert needs those metrics scraped in production, and that scraping is not set up yet (it depends on the platform's monitoring stack); we will tell you when it is.
4. **`correlation_id` for long-form calls.** Agreed in principle: the platform id in `correlation_id`, with `run:section:attempt` in a separate field of the record. The change is on the engine side and needs a new engine tag, so we give no date. We will name the field when it lands; until then nothing is needed from you, and you store `correlation_id` as text.

## 5. The `backend` values

We agree with your reading. The right-hand side of your map stays open until Product fixes the exact Bedrock ids and the region check is done; `unmapped_model` makes the gap safe.

- Your two points for Finance and Product are taken: Claude Haiku and Nova Micro are not in our list, and `bge-m3` and `bge-reranker-v2-m3` are self-hosted, so they are not on the Bedrock invoice and each unlisted id will show as `unmapped_model` until added. We pass this to Product.
- If an inference-profile id (`apac.…`) or an ARN is configured, `backend` carries it exactly. It needs its own key in `PROVIDER_MODEL_MAP`; suffix-wildcard keys are fine.

We will send the values as soon as the routes exist, with the confirmation from a real Bedrock call.

## 6. What we did not do

- A real Bedrock call: no routes and no AWS access yet, so the `backend` values for your eight families are open.
- The topic, queue, subscription and dead-letter queue in AWS are not provisioned; everything above ran against a local emulator.
- Registry framing of the events, outages longer than 20 seconds, and the 30-minute recovery target are not tested.
