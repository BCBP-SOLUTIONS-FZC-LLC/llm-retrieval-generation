# Usage feed (opt-in)

Agent Router (Gateway) -> OpenTelemetry Collector (disk queue) -> forwarder (`src/usage_feed`) -> SNS -> SQS.
Each model call becomes one `ModelCallCompleted` event whose `data` is the usage record; `backend` is the
model that answered. Delivery is at least once; the consumer drops a repeated `call_id`.

Files: `collector.yaml` (collector config), `docker-compose.yml` (the collector, pinned
`otel/opentelemetry-collector-contrib:0.110.0`, named volume `queue`), `aigw-usage.yaml` (Gateway routes =
`deploy/model-gateway/aigw.yaml` + `preserveXRequestID: true`), `../../scripts/usage-feed-e2e.sh` (the proof).

## Gateway environment

```
OTEL_EXPORTER_OTLP_ENDPOINT=http://<collector>:4318
OTEL_SERVICE_NAME=agent-router
OTEL_AIGW_SPAN_REQUEST_HEADER_ATTRIBUTES=x-tenant-id:tenant.id,x-request-id:call.id,x-residency-mode:residency,x-payer:payer,x-correlation-id:correlation.id,x-capability:capability
OPENINFERENCE_HIDE_INPUTS=true
OPENINFERENCE_HIDE_OUTPUTS=true
```

Run the Gateway with `aigw-usage.yaml`. Without `preserveXRequestID: true` (ClientTrafficPolicy `headers`)
Envoy replaces every client `x-request-id`, so `call_id` would not be the caller's id. The hide settings leave
the rerank query on the span; the collector's transform deletes it (and every other content attribute).

## Run

```
docker compose -f deploy/usage-feed/docker-compose.yml up -d        # collector on :4317/:4318
USAGE_TOPIC_ARN=<topic arn> AWS_REGION=eu-west-1 PORT=4319 .venv/bin/python -m usage_feed
```

`USAGE_FEED_ENDPOINT` is where the collector posts. The collector config defaults it to `http://usage-feed:4319`
(a service name, for a cluster); this compose file sets `http://host.docker.internal:4319` for the local run. Set
`AWS_ENDPOINT_URL` for floci. The queue directory must be a persistent volume sized to outlast the
Usage & Metering recovery time (CD-57b: 30 minutes).

Local proof names: topic `gateway-events-e2e`, queue `gateway-usage-q-e2e` (raw message delivery off: the
envelope is the SNS notification body, the record is `envelope.data`). `scripts/usage-feed-e2e.sh` creates and
deletes them, and its own containers.

## Limits observed

`scripts/usage-feed-e2e.sh` (about 4 minutes; collector on host ports 14317 and 14318 so it does not clash with
one of your own):

| Scenario | Result |
|---|---|
| Six calls (chat, embeddings, stream with usage, rerank, two chats with their own `x-request-id`) | 6 records, every field as expected; `backend` the model the stub answered, `rerank` for rerank; `usage_reported` false only for rerank |
| Content markers in prompt, embedding input, rerank query and document, answer | None found in any queue message, forwarder log, forwarder request body or collector debug output. The rerank query was on the span before the collector's transform and gone after it |
| Forwarder stopped, 3 calls, 20 s, forwarder started | 3 of 3 arrived |
| Forwarder stopped, 3 calls, collector restarted (volume kept), forwarder started | 3 of 3 arrived |
| Duplicates | 12 messages, 12 distinct `call_id`s |

Not covered: a real AWS SNS/SQS, a real model (the stub's answer is the model name), outages longer than 20 s
and the 30-minute recovery target, a disk-full queue, loss inside the Gateway before it exports, whether a
collector restart loses spans the Gateway has not yet exported, a streamed call whose upstream sends no usage chunk (unit-tested only), and a Bedrock response.
The collector needs `user: "0:0"` in the compose file: the image's own user cannot write a fresh named volume.
