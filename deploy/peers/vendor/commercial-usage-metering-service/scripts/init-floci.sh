#!/usr/bin/env bash
# Local SNS/SQS for docker compose (floci). Mirrors LLD §7.1:
#   produced topic  usage-events
#   owned queues    gateway-usage-q, entitlement-usage-q, tenant-usage-q,
#                   membership-usage-q, each with a -dlq (maxReceiveCount 5)
#   upstream topics gateway-events (the AI team's, B-71), entitlement-events,
#                   iam-tenant-events, iam-membership-events — created here so the
#                   subscriptions exist locally; in AWS they belong to their owners.
#   Glue registry   usage-events with one schema per produced event, named
#                   after the event type (the codec resolves them by name).
set -euo pipefail

REGION="${FLOCI_DEFAULT_REGION:-ap-south-1}"
ACCOUNT="${FLOCI_DEFAULT_ACCOUNT_ID:-000000000000}"
aws_() { aws --region "$REGION" "$@"; }

topic_arn() { echo "arn:aws:sns:${REGION}:${ACCOUNT}:$1"; }

for t in usage-events gateway-events entitlement-events iam-tenant-events iam-membership-events; do
  aws_ sns create-topic --name "$t" >/dev/null
done

subscribe() { # queue topic [filter-policy-json]
  local q="$1" topic="$2" filter="${3:-}"
  local dlq_url dlq_arn q_url q_arn
  dlq_url=$(aws_ sqs create-queue --queue-name "${q}-dlq" --query QueueUrl --output text)
  dlq_arn=$(aws_ sqs get-queue-attributes --queue-url "$dlq_url" --attribute-names QueueArn --query Attributes.QueueArn --output text)
  q_url=$(aws_ sqs create-queue --queue-name "$q" \
    --attributes "{\"RedrivePolicy\":\"{\\\"deadLetterTargetArn\\\":\\\"${dlq_arn}\\\",\\\"maxReceiveCount\\\":\\\"5\\\"}\"}" \
    --query QueueUrl --output text)
  q_arn=$(aws_ sqs get-queue-attributes --queue-url "$q_url" --attribute-names QueueArn --query Attributes.QueueArn --output text)
  # JSON form: the AWS CLI's shorthand parser rejects an inline JSON FilterPolicy
  # (floci 2.6's CLI), and JSON is accepted by every version.
  local attrs
  attrs=$(python3 -c 'import json,sys; a={"RawMessageDelivery": "true"}
if sys.argv[1]: a["FilterPolicy"] = sys.argv[1]
print(json.dumps(a))' "$filter")
  aws_ sns subscribe --topic-arn "$(topic_arn "$topic")" --protocol sqs \
    --notification-endpoint "$q_arn" --attributes "$attrs" >/dev/null
}

# The topics may carry other event types; only ours are delivered (B-70).
# entitlement-usage-q filters on the wire type `tenant_entitlements_changed`,
# not the LLD/AsyncAPI message name; the PascalCase name would drop every
# message (R-6, Entitlements domain/event.go:15).
subscribe gateway-usage-q     gateway-events '{"EventType":["ModelCallCompleted"]}'
subscribe entitlement-usage-q entitlement-events '{"EventType":["tenant_entitlements_changed"]}'
subscribe tenant-usage-q      iam-tenant-events
subscribe membership-usage-q  iam-membership-events

# Glue registry usage-events: the schema name is the event type; the files
# are mounted from internal/adapter/outbound/eventbus/schemas.
SCHEMAS=/etc/floci/init/schemas
aws_ glue create-registry --registry-name usage-events >/dev/null 2>&1 || true
register() { # file event-type
  local def
  # Compact JSON, as the codec looks the version up by exact definition.
  def=$(python3 -c 'import json,sys; print(json.dumps(json.load(open(sys.argv[1])), separators=(",", ":")))' "$SCHEMAS/$1") \
    || { echo "floci: cannot compact $1 (python3 needed)" >&2; exit 1; }
  aws_ glue create-schema --registry-id RegistryName=usage-events --schema-name "$2" \
    --data-format JSON --compatibility BACKWARD --schema-definition "$def" >/dev/null 2>&1 \
  || aws_ glue register-schema-version --schema-id RegistryName=usage-events,SchemaName="$2" \
       --schema-definition "$def" >/dev/null
}
register tenant_quota_warning.json  TenantQuotaWarning
register tenant_quota_exceeded.json TenantQuotaExceeded
register tenant_quota_restored.json TenantQuotaRestored
register usage_period_closed.json   UsagePeriodClosed

echo "floci: usage-metering topics, queues and Glue schemas ready"
