#!/usr/bin/env bash
# End to end proof of the usage feed on this machine, no real AWS:
#   Agent Router -> OTel Collector (disk queue) -> forwarder -> SNS -> SQS   (floci stands in for AWS)
# Scenarios: A happy path, B no content, C forwarder outage, D collector restart, E duplicates,
# F a real OTLP/JSON body saved. Exits non-zero on any failed expectation; cleans up after itself.
#   scripts/usage-feed-e2e.sh        (needs Docker, floci on $AWS_ENDPOINT_URL, .venv with boto3)
set -u
cd "$(dirname "$0")/.."
PY=.venv/bin/python
export AWS_ENDPOINT_URL=${AWS_ENDPOINT_URL:-http://localhost:4568} AWS_REGION=eu-west-1
export AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test AWS_DEFAULT_REGION=eu-west-1
# Never reach real AWS: this script creates and deletes a topic and a queue, so it only runs against an emulator.
case "$AWS_ENDPOINT_URL" in
  http://localhost:*|http://127.0.0.1:*|http://floci:*|http://host.docker.internal:*) ;;
  *) echo "refusing to run: AWS_ENDPOINT_URL=$AWS_ENDPOINT_URL is not a local emulator" >&2; exit 2 ;;
esac
W=${E2E_WORK:-$(mktemp -d)}; mkdir -p "$W"; W=$(cd "$W" && pwd)
NET=usagefeed-e2e-net; PROJ=usagefeed-e2e; TOPIC=gateway-events-e2e; QUEUE=gateway-usage-q-e2e
export USAGE_FEED_NETWORK=$NET COMPOSE_PROJECT_NAME=$PROJ USAGE_FEED_ENDPOINT=http://host.docker.internal:4319
export COLLECTOR_HTTP_PORT=14318 COLLECTOR_GRPC_PORT=14317   # no clash with a collector of your own
DC="docker compose -f deploy/usage-feed/docker-compose.yml -f $W/override.yml"
FAILS=0; FWD_PID=""
ok()   { echo "PASS  $*"; }
bad()  { echo "FAIL  $*"; FAILS=$((FAILS+1)); }

# ---- helpers (python, boto3) -------------------------------------------------------------------
cat > "$W/sqs.py" <<'PYEOF'
import json, os, sys, time, boto3
kw = dict(endpoint_url=os.environ["AWS_ENDPOINT_URL"], region_name=os.environ["AWS_REGION"])
sns, sqs = boto3.client("sns", **kw), boto3.client("sqs", **kw)
T, Q = "gateway-events-e2e", "gateway-usage-q-e2e"
def setup():
    arn = sns.create_topic(Name=T)["TopicArn"]
    url = sqs.create_queue(QueueName=Q)["QueueUrl"]
    qarn = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    sns.subscribe(TopicArn=arn, Protocol="sqs", Endpoint=qarn, Attributes={"RawMessageDelivery": "false"})
    print(arn)
def drain(out, want, wait):  # append every message body to `out` until `want` new ones or `wait` s idle
    url = sqs.get_queue_url(QueueName=Q)["QueueUrl"]; got = 0; end = time.time() + wait
    while time.time() < end and got < want:
        for m in sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=2).get("Messages", []):
            open(out, "a").write(m["Body"].replace("\n", " ") + "\n"); got += 1
            sqs.delete_message(QueueUrl=url, ReceiptHandle=m["ReceiptHandle"])
    print(got)
def teardown():
    for a in sns.list_topics()["Topics"]:
        if a["TopicArn"].endswith(":" + T):
            for s in sns.list_subscriptions_by_topic(TopicArn=a["TopicArn"])["Subscriptions"]:
                if s["SubscriptionArn"].startswith("arn"): sns.unsubscribe(SubscriptionArn=s["SubscriptionArn"])
            sns.delete_topic(TopicArn=a["TopicArn"])
    try: sqs.delete_queue(QueueUrl=sqs.get_queue_url(QueueName=Q)["QueueUrl"])
    except Exception: pass
{"setup": setup, "drain": lambda: drain(sys.argv[2], int(sys.argv[3]), int(sys.argv[4])), "teardown": teardown}[sys.argv[1]]()
PYEOF

# the forwarder is the real app; the shim only saves each request body it receives (scenario F)
cat > "$W/fwd.py" <<'PYEOF'
import itertools, os, uvicorn
from eventcommon.publisher import SNSConfig, SNSPublisher
from usage_feed.app import create_app
app = create_app(SNSPublisher(SNSConfig(topic_arn=os.environ["USAGE_TOPIC_ARN"], region=os.environ["AWS_REGION"],
                                        endpoint_url=os.environ["AWS_ENDPOINT_URL"])))
n = itertools.count()
@app.middleware("http")
async def tee(request, call_next):
    body = await request.body()
    if request.url.path == "/v1/traces":
        open(os.path.join(os.environ["TEE_DIR"], f"req-{next(n):04d}.json"), "wb").write(body)
    return await call_next(request)
uvicorn.run(app, host="0.0.0.0", port=4319)
PYEOF

cat > "$W/check.py" <<'PYEOF'
# check.py <messages.jsonl> <expected.jsonl>: every expected call has a record with the right fields
import json, sys
recs = {}
for line in open(sys.argv[1]):
    d = json.loads(json.loads(line)["Message"])["data"]; recs.setdefault(d["call_id"], []).append(d)
bad = 0
for line in open(sys.argv[2]):
    e = json.loads(line); got = recs.get(e["call_id"], [])
    if not got: print("MISSING", e["call_id"]); bad += 1; continue
    r = got[0]
    for k, v in e.items():
        if r.get(k) != v: print("MISMATCH", e["call_id"], k, "expected", v, "got", r.get(k)); bad += 1
sys.exit(1 if bad else 0)
PYEOF

# ---- stub: the repo's model stub, patched in a copy so it answers with $STUB_MODEL ---------------
mkdir -p "$W/stub" "$W/tee" "$W/raw"; cp scripts/model-stub/Dockerfile "$W/stub/"
STUB_SRC=scripts/model-stub/app.py STUB_DST="$W/stub/app.py" $PY - <<'PYEOF'
import os
s = open(os.environ["STUB_SRC"]).read()
for old, new in [
    ('model = str(body.get("model", ""))', 'model = os.environ.get("STUB_MODEL") or str(body.get("model", ""))'),
    ('"model": body.get("model", ""),', '"model": os.environ.get("STUB_MODEL") or body.get("model", ""),'),
    ('WORDS = ("fake",', 'WORDS = ("ANSWERMARK7731",'),
    ("import asyncio", "import asyncio\nimport os"),
]:
    assert old in s, old
    s = s.replace(old, new, 1)
open(os.environ["STUB_DST"], "w").write(s)
PYEOF

# collector override for the test only: a raw copy of the spans to a file (positive control) and the
# debug exporter after the transform (what the collector would log)
cat > "$W/override.yml" <<EOF
services:
  collector:
    volumes:
      - $W/override-collector.yaml:/etc/otelcol/override.yaml:ro
      - $W/raw:/raw
    command: ["--config=/etc/otelcol/collector.yaml", "--config=/etc/otelcol/override.yaml"]
EOF
cat > "$W/override-collector.yaml" <<'EOF'
exporters:
  debug: { verbosity: detailed }
  file/raw: { path: /raw/raw.json }
service:
  pipelines:
    traces:
      exporters: [otlphttp/usage_feed, debug]
    traces/raw:
      receivers: [otlp]
      exporters: [file/raw]
EOF

# ---- lifecycle ---------------------------------------------------------------------------------
cleanup() {
  [ -n "$FWD_PID" ] && kill "$FWD_PID" 2>/dev/null
  docker rm -f e2e-router e2e-stub >/dev/null 2>&1
  $DC down -v >/dev/null 2>&1
  docker network rm $NET >/dev/null 2>&1
  $PY "$W/sqs.py" teardown >/dev/null 2>&1
}
trap cleanup EXIT
start_fwd() {
  USAGE_TOPIC_ARN=$ARN TEE_DIR=$W/tee PYTHONPATH=src nohup $PY "$W/fwd.py" >> "$W/forwarder.log" 2>&1 &
  FWD_PID=$!
  for _ in $(seq 1 30); do curl -sf localhost:4319/health >/dev/null && return; sleep 1; done
  bad "forwarder did not start"
}
stop_fwd() { kill "$FWD_PID" 2>/dev/null; wait "$FWD_PID" 2>/dev/null; FWD_PID=""; }

TENANT=$($PY -c 'import uuid;print(uuid.uuid4())')
uuid() { $PY -c 'import uuid;print(uuid.uuid4())'; }
hdr() { echo -H "x-tenant-id:$TENANT" -H x-residency-mode:eu -H x-payer:payer-9 -H x-correlation-id:corr-77 \
        -H x-capability:draft-cap -H content-type:application/json -H "x-request-id:$1"; }
GW=localhost:1975
exp() { echo "{\"call_id\":\"$1\",\"tenant_id\":\"$TENANT\",\"payer\":\"payer-9\",\"capability\":\"draft-cap\",\"correlation_id\":\"corr-77\",\"residency\":\"eu\",\"backend\":\"$2\",\"tokens_in\":$3,\"tokens_out\":$4,\"usage_reported\":$5}" >> "$6"; }
chat() { # chat <id> <prompt-text> <expected-file>
  curl -s $GW/v1/chat/completions $(hdr "$1") -d "{\"model\":\"draft\",\"messages\":[{\"role\":\"user\",\"content\":\"$2\"}]}" >> "$W/responses.txt"
  exp "$1" model-X-1.2:Q "$(echo "$2" | wc -w | tr -d ' ')" 5 true "$3"; }
drain() { $PY "$W/sqs.py" drain "$W/messages.jsonl" "$1" "$2"; }

# ---- bring up ----------------------------------------------------------------------------------
ARN=$($PY "$W/sqs.py" setup) || exit 2
echo "topic $ARN"
docker build -q -t usage-e2e-stub "$W/stub" >/dev/null || exit 2
$DC up -d >/dev/null || exit 2
docker run -d --name e2e-stub --network $NET --network-alias model-stub -e STUB_MODEL=model-X-1.2:Q usage-e2e-stub >/dev/null
start_fwd
run_router() {
  docker rm -f e2e-router >/dev/null 2>&1
  docker run -d --name e2e-router --network $NET -p 1975:1975 -v "$PWD/deploy/usage-feed:/config:ro" \
    -e OTEL_EXPORTER_OTLP_ENDPOINT=http://collector:4318 -e OTEL_SERVICE_NAME=agent-router \
    -e OTEL_AIGW_SPAN_REQUEST_HEADER_ATTRIBUTES='x-tenant-id:tenant.id,x-request-id:call.id,x-residency-mode:residency,x-payer:payer,x-correlation-id:correlation.id,x-capability:capability' \
    -e OPENINFERENCE_HIDE_INPUTS=true -e OPENINFERENCE_HIDE_OUTPUTS=true \
    envoyproxy/ai-gateway-cli:v1.2.0 run /config/aigw-usage.yaml >/dev/null
  for _ in $(seq 1 40); do curl -sf $GW/v1/models >/dev/null && return 0; sleep 1; done; return 1
}
run_router || { # flaky download of envoy seen once: retry
  echo "router retry"; run_router || { bad "router did not start"; exit 1; }; }
sleep 5

# ---- A + B: the six calls, with markers ---------------------------------------------------------
echo "== A happy path"
EXA=$W/expected-A.jsonl; : > "$EXA"
ID1=$(uuid); ID2=$(uuid); ID3=$(uuid); ID4=$(uuid); ID6=$(uuid)
chat "$ID1" "PROMPTMARK4411 hello there" "$EXA"
curl -s $GW/v1/embeddings $(hdr "$ID2") -d '{"model":"embed","input":"EMBMARK5522 hello"}' >> "$W/responses.txt"
exp "$ID2" model-X-1.2:Q 2 0 true "$EXA"
curl -s $GW/v1/chat/completions $(hdr "$ID3") -d '{"model":"draft","stream":true,"stream_options":{"include_usage":true},"messages":[{"role":"user","content":"STREAMMARK6633 go"}]}' >> "$W/responses.txt"
exp "$ID3" model-X-1.2:Q 2 5 true "$EXA"
curl -s $GW/cohere/v2/rerank $(hdr "$ID4") -d '{"model":"rerank","query":"RERANKQMARK7744 hello","documents":["RERANKDOCMARK8855 world","other"],"top_n":2}' >> "$W/responses.txt"
exp "$ID4" rerank 0 0 false "$EXA"
chat not-a-uuid-123 "NONV4MARK9966 x" "$EXA"
chat "$ID6" "V4MARK1177 x" "$EXA"
sleep 10
N=$(drain 6 60); echo "records on queue: $N (expected 6)"
[ "$N" = 6 ] && $PY "$W/check.py" "$W/messages.jsonl" "$EXA" && ok "A: 6 records, every field as expected" || bad "A"
$PY - "$W/messages.jsonl" <<'PYEOF'
import json, sys
for line in open(sys.argv[1]):
    print(json.dumps(json.loads(json.loads(line)["Message"])["data"], sort_keys=True))
PYEOF

echo "== B no content"
MARKERS="PROMPTMARK4411 EMBMARK5522 STREAMMARK6633 RERANKQMARK7744 RERANKDOCMARK8855 ANSWERMARK7731 NONV4MARK9966 V4MARK1177"
$DC logs collector > "$W/collector.log" 2>&1
grep -c ANSWERMARK7731 "$W/responses.txt" | sed 's/^/control: ANSWERMARK in client responses: /'
for m in $MARKERS; do
  for f in messages.jsonl forwarder.log collector.log tee/*; do
    grep -q "$m" "$W/$f" 2>/dev/null && { bad "B: $m found in $f"; }
  done
  grep -q "$m" "$W/raw/raw.json" 2>/dev/null && echo "control: $m is in the collector's RAW input (pre-transform)"
done
[ $FAILS = 0 ] && ok "B: no marker in SQS bodies, forwarder log, tee'd requests, collector debug log"

# ---- F ------------------------------------------------------------------------------------------
echo "== F"
SAMPLE=$(ls "$W"/tee/req-*.json | head -1); cp "$SAMPLE" "$W/sample-otlp.json"
$PY - "$W/sample-otlp.json" <<'PYEOF'
import json, sys
b = json.load(open(sys.argv[1]))
for r in b["resourceSpans"]:
    for sc in r["scopeSpans"]:
        for sp in sc["spans"]:
            a = {x["key"]: x["value"] for x in sp["attributes"]}
            print(sp["name"], sorted(a)) if a.get("openinference.span.kind", {}).get("stringValue") == "LLM" else None
PYEOF

# ---- C: forwarder outage --------------------------------------------------------------------------
echo "== C forwarder outage"
EXC=$W/expected-C.jsonl; : > "$EXC"; stop_fwd
for i in 1 2 3; do chat "$(uuid)" "outage call $i" "$EXC"; done
sleep 20; start_fwd
N=$(drain 3 90); echo "records after restart: $N (expected 3)"
[ "$N" = 3 ] && $PY "$W/check.py" "$W/messages.jsonl" "$EXC" && ok "C" || bad "C"

# ---- D: collector restart during the outage --------------------------------------------------------
echo "== D collector restart"
EXD=$W/expected-D.jsonl; : > "$EXD"; stop_fwd
for i in 1 2 3; do chat "$(uuid)" "restart call $i" "$EXD"; done
sleep 10   # past the Gateway's export delay and the collector's batch timeout: the batch is in the queue
docker restart "$($DC ps -q collector)" >/dev/null
sleep 5; start_fwd
N=$(drain 3 120); echo "records after restart: $N (expected 3)"
[ "$N" = 3 ] && $PY "$W/check.py" "$W/messages.jsonl" "$EXD" && ok "D" || bad "D"

# ---- E: duplicates ----------------------------------------------------------------------------------
echo "== E duplicates"
drain 100 15 >/dev/null
$PY - "$W/messages.jsonl" <<'PYEOF'
import collections, json, sys
c = collections.Counter(json.loads(json.loads(l)["Message"])["data"]["call_id"] for l in open(sys.argv[1]))
print("messages", sum(c.values()), "distinct call_ids", len(c), "duplicated", {k: v for k, v in c.items() if v > 1})
PYEOF

echo "work dir: $W"
[ $FAILS = 0 ] && echo "ALL PASS" || echo "$FAILS FAILED"
exit $((FAILS > 0))
