#!/usr/bin/env bash
# Floci ready-hook — provisions the user-profile-signatures S3 bucket, the
# iam.user.events SNS topic, this service's one inbound SQS queue, the
# downstream fan-out queues owned by consuming services, and the Glue Schema
# Registry + all 5 schemas. Runs automatically on container start via the
# volume mount to /etc/floci/init/ready.d/.
#
#   S3 (LLD §8.7):
#   - user-profile-signatures — approver signature objects
#
#   OUTBOUND (this service publishes):
#   - iam.user.events SNS topic — UserProvisioned, UserUpdated,
#     UserAvailabilityChanged, UserDeleted via platform-events transactional
#     outbox
#
#   DOWNSTREAM SUBSCRIBERS (owned by other services; created here for local dev):
#   - user-audit-q / -dlq         — Audit Log Service        (all event types)
#   - user-authz-q / -dlq         — AuthZ Enrichment          filter: UserUpdated, UserAvailabilityChanged, UserDeleted
#   - user-wf-q / -dlq            — Workflow Service          filter: UserAvailabilityChanged, UserDeleted
#   - delegation-cascade-q / -dlq — Delegation Service        filter: UserStatusChanged
#
#   INBOUND (this service consumes):
#   - tenant-lifecycle-user-profile-q / -dlq — TenantOffboarded (GAP-02),
#       published in production by iam-realm-provisioner on
#       iam.tenant.events — no SNS topic/subscription is modeled here since
#       there's no local producer; send directly to exercise the consumer:
#         aws --endpoint-url http://localhost:4566 --region ap-south-1 sqs send-message \
#           --queue-url <tenant-lifecycle-q-url> --message-body \
#           '{"id":"...","type":"TenantOffboarded","source":"iam-realm-provisioner",
#             "specversion":"1","tenant_id":"...","time":"...","data":null}'
#   - delegation-ended-user-profile-q / -dlq — DelegationEnded (Gap 7 Option C),
#       published in production by iam-delegation on iam.delegation.events — SNS
#       subscription is provisioned by iam-delegation (topic owner); queue created
#       here so the DelegationEventConsumer can be exercised locally (INFRA-2 fix).
#
#   GLUE SCHEMA REGISTRY (LLD §7.3.1):
#   - iam-events registry — 5 schemas, one per published event type,
#     registered from the same JSON Schema Draft-07 files eventbus.GlueCodec
#     ships, so GLUE_REGISTRY_NAME can stay set in docker-compose.yml and the
#     app runs with the real Glue wire-format codec locally — floci includes
#     Glue Schema Registry in its free tier (unlike LocalStack Community,
#     which gated it behind Pro), so there's no NoopCodec fallback needed
#     for local dev.
#
# Matches api/asyncapi.yaml. The docker-compose `floci` service mounts this
# repo's internal/eventschema/ directory read-only at /etc/floci/init/schemas
# so this script can read the schema definitions straight from source — one
# place to update when a schema changes.

set -euo pipefail

AWS_REGION=ap-south-1
AWS_ACCOUNT=000000000000
MAX_RECEIVES=5
SCHEMAS_DIR=/etc/floci/init/schemas

# The AWS CLI baked into the floci compat image defaults AWS_DEFAULT_REGION
# to us-east-1 regardless of FLOCI_DEFAULT_REGION — pin both region env vars
# so every `aws` call below lands in ap-south-1.
export AWS_DEFAULT_REGION="$AWS_REGION"
export AWS_REGION="$AWS_REGION"

topic_arn() { printf 'arn:aws:sns:%s:%s:%s' "$AWS_REGION" "$AWS_ACCOUNT" "$1"; }
queue_arn() { printf 'arn:aws:sqs:%s:%s:%s' "$AWS_REGION" "$AWS_ACCOUNT" "$1"; }

# ── Helper: provision queue + DLQ (no SNS subscription) ──────────────────────
provision_queue() {
  local queue="$1"
  local dlq="${queue}-dlq"

  aws sqs create-queue --queue-name "$dlq" >/dev/null

  local attrs
  attrs=$(mktemp)
  cat >"$attrs" <<EOF
{
  "RedrivePolicy": "{\"deadLetterTargetArn\":\"$(queue_arn "$dlq")\",\"maxReceiveCount\":\"${MAX_RECEIVES}\"}"
}
EOF
  aws sqs create-queue --queue-name "$queue" --attributes "file://$attrs" >/dev/null
  rm -f "$attrs"

  echo "  Queue: $(aws sqs get-queue-url --queue-name "$queue" --output text)"
  echo "  DLQ:   $(aws sqs get-queue-url --queue-name "$dlq" --output text)"
}

# ── Helper: provision queue + DLQ + SNS subscription with optional filter ─────
# $1 = queue name
# $2 = SNS filter policy JSON (empty string = no filter)
# $3 = FilterPolicyScope: "MessageAttribute" (default) or "MessageBody"
#      MessageAttribute (default): filter keys match SNS message attributes
#        (EventType, TenantID, Source, EventID, Subject).
#      MessageBody: filter keys match fields in the raw JSON envelope body
#        (type, tenant_id, data.*, etc.). Use this when filtering on payload
#        fields not promoted to message attributes (e.g. data.changed_fields).
#        Requires RawMessageDelivery=true — the filter is applied to the same
#        JSON the consumer receives, so the body IS the platform-events envelope.
# RawMessageDelivery=true so consumers receive the event envelope directly,
# not wrapped in an SNS notification object.
provision_subscriber() {
  local queue="$1"
  local filter_policy="$2"
  local filter_scope="${3:-}"

  provision_queue "$queue"

  local queue_arn_val
  queue_arn_val=$(queue_arn "$queue")

  local sub_arn
  sub_arn=$(aws sns subscribe \
    --topic-arn "$TOPIC_ARN" \
    --protocol sqs \
    --notification-endpoint "$queue_arn_val" \
    --attributes RawMessageDelivery=true \
    --query SubscriptionArn --output text)

  if [ -n "$filter_policy" ]; then
    local attrs
    attrs=$(mktemp)
    printf '%s' "$filter_policy" >"$attrs"
    aws sns set-subscription-attributes \
      --subscription-arn "$sub_arn" \
      --attribute-name FilterPolicy \
      --attribute-value "file://$attrs" >/dev/null
    rm -f "$attrs"
    if [ -n "$filter_scope" ]; then
      aws sns set-subscription-attributes \
        --subscription-arn "$sub_arn" \
        --attribute-name FilterPolicyScope \
        --attribute-value "$filter_scope" >/dev/null
    fi
    echo "  Subscribed: $queue  filter=$filter_policy${filter_scope:+ scope=$filter_scope}"
  else
    echo "  Subscribed: $queue  (no filter — receives all event types)"
  fi
}

# ── Helper: register a Glue schema (idempotent create-registry, then create-schema) ─
register_schema() {
  local file="$1" name="$2"
  aws glue create-schema \
    --registry-id "RegistryName=iam-events" \
    --schema-name "$name" \
    --data-format JSON \
    --compatibility BACKWARD \
    --schema-definition "file://${SCHEMAS_DIR}/${file}" >/dev/null
  echo "Glue schema $name created (from $(basename "$file"))"
}

# ── S3 (LLD §8.7) ──────────────────────────────────────────────────────────────
aws s3 mb s3://user-profile-signatures >/dev/null
echo "Bucket user-profile-signatures created"

# ── Outbound SNS topic ────────────────────────────────────────────────────────
# Name matches api/asyncapi.yaml channels.iamUserEvents.address.
TOPIC_ARN=$(aws sns create-topic --name iam.user.events --query TopicArn --output text)
echo "SNS topic: $TOPIC_ARN"

# ── Inbound queues (this service consumes) ────────────────────────────────────
echo ""
echo "==> Inbound (this service consumes):"

# TenantOffboarded from iam-realm-provisioner (GAP-02 / ScrubTenant).
# SNS subscription provisioned by iam-realm-provisioner (topic owner).
provision_queue "tenant-lifecycle-user-profile-q"

# DelegationEnded from iam-delegation (Gap 7 Option C / DelegationEventConsumer).
# SNS subscription provisioned by iam-delegation (topic owner, iam.delegation.events).
# INFRA-2 fix: queue was wired in main.go (DELEGATION_EVENTS_QUEUE_URL) but never
# created here, so DelegationEventConsumer could not be exercised in local dev.
provision_queue "delegation-ended-user-profile-q"

# ── Downstream fan-out subscribers ────────────────────────────────────────────
# SNS filter policies use the EventType MessageAttribute (PascalCase) that the
# outbox stamped on each SNS publish call — matching api/asyncapi.yaml.

echo ""
echo "==> Downstream subscribers (Audit, AuthZ, Workflow):"

# Audit Log — all five event types, no filter (immutable audit trail)
provision_subscriber "user-audit-q" ""

# AuthZ Enrichment — needs to know about changes that affect authorization context
provision_subscriber "user-authz-q" \
  '{"EventType":["UserUpdated","UserAvailabilityChanged","UserDeleted"]}'

# Workflow Service — reroute/hold on availability or deletion
provision_subscriber "user-wf-q" \
  '{"EventType":["UserAvailabilityChanged","UserDeleted"]}'

# Delegation Service — disabled-delegate cascade (DLG-D26 / Bug 2).
# UserStatusChanged is emitted co-transactionally with every status change.
# Cutover complete (DLG-AL-GAP-003): iam-delegation's feat/user-status-changed-cascade
# consumer is deployed; filter narrowed to UserStatusChanged only.
provision_subscriber "delegation-cascade-q" \
  '{"EventType":["UserStatusChanged"]}'

# ── Glue Schema Registry — registered LAST, deliberately ─────────────────────
# The floci healthcheck (docker-compose.yml) polls for the last schema
# registered here (UserDeleted) to decide the container is "healthy" and
# unblock this service's own `depends_on: condition: service_healthy`.
# Registering Glue after every S3/SNS/SQS resource above (not before) makes
# that healthcheck a true signal that the FULL provisioning run has actually
# completed, matching iam-org-membership's/iam-delegation's
# scripts/init-floci.sh ordering.
aws glue create-registry --registry-name iam-events >/dev/null
echo "Glue registry iam-events created"

register_schema user_provisioned.json          UserProvisioned
register_schema user_updated.json              UserUpdated
register_schema user_status_changed.json       UserStatusChanged
register_schema user_availability_changed.json UserAvailabilityChanged
register_schema user_deleted.json              UserDeleted

echo ""
echo "Floci init complete."
echo ""
echo "Resources:"
echo "  S3 bucket    : user-profile-signatures"
echo "  Glue registry: iam-events (5 schemas)"
echo "  SNS topic    : $TOPIC_ARN"
echo "  Inbound  q   : tenant-lifecycle-user-profile-q     (TenantOffboarded — from iam-realm-provisioner)"
echo "  Inbound  q   : delegation-ended-user-profile-q     (DelegationEnded  — from iam-delegation)"
echo "  Subscriber   : user-audit-q          (all events — no filter)"
echo "  Subscriber   : user-authz-q          (UserUpdated, UserAvailabilityChanged, UserDeleted)"
echo "  Subscriber   : user-wf-q             (UserAvailabilityChanged, UserDeleted)"
echo "  Subscriber   : delegation-cascade-q  (UserStatusChanged)"
