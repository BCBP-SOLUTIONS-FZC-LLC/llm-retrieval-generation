#!/usr/bin/env bash
# Floci ready-hook — provisions iam-audit-log's local AWS topology
# (LLD §7.1, §7.3.1, §15.4). Mounted at /etc/floci/init/ready.d/. Floci is
# the LocalStack-compatible emulator every sibling IAM service uses (the
# LLD's "init-localstack.sh" — same role, sibling tooling).
#
# Creates:
#   14 SNS topics      — the consumed topics (owned by other services in
#                        production; created here so local dev can publish)
#   14 SQS queues+DLQs — <topic-short>-audit-q / -dlq, maxReceiveCount=5,
#                        each subscribed catch-all (no filter, AL-EVT-2)
#                        with RawMessageDelivery=true, except usage-audit-q,
#                        filtered to the audited EventTypes (D-33)
#   1 S3 bucket        — iam-audit-archive, Object Lock enabled (§15.4)
#   6 Glue registries  — iam-auth-events … iam-serviceaccount-events,
#                        read-only for this service (it registers nothing);
#                        created LAST so the compose healthcheck (which polls
#                        the last registry) signals full provisioning.
set -euo pipefail

AWS_REGION=ap-south-1
BUCKET=iam-audit-archive
export AWS_DEFAULT_REGION="$AWS_REGION"
export AWS_REGION="$AWS_REGION"

echo "[init-floci] provisioning iam-audit-log topology..."

create_queue_with_dlq() {
  local base="$1" dlq_url dlq_arn queue_url attrs_file
  dlq_url=$(aws sqs create-queue --queue-name "${base}-dlq" --query QueueUrl --output text)
  dlq_arn=$(aws sqs get-queue-attributes --queue-url "$dlq_url" --attribute-names QueueArn --query Attributes.QueueArn --output text)
  attrs_file=$(mktemp)
  cat > "$attrs_file" <<JSON
{"RedrivePolicy": "{\"deadLetterTargetArn\":\"$dlq_arn\",\"maxReceiveCount\":\"5\"}"}
JSON
  queue_url=$(aws sqs create-queue --queue-name "$base" --attributes "file://$attrs_file" --query QueueUrl --output text)
  rm -f "$attrs_file"
  echo "$queue_url"
}

# SNS filter policy per queue (must equal config.Queue.FilterPolicy; checked by
# test/unit/queue_catalog_test.go). Empty = catch-all (AL-EVT-2). D-33:
# usage-audit-q takes only the quota types, never UsagePeriodClosed.
filter_policy_for() {
  case "$1" in
    usage-audit-q) echo '{"EventType":["TenantQuotaWarning","TenantQuotaExceeded","TenantQuotaRestored"]}' ;;
    *) echo "" ;;
  esac
}

subscribe_queue() {
  local topic_arn="$1" queue_url="$2" queue_name="$3" queue_arn sub_arn policy
  queue_arn=$(aws sqs get-queue-attributes --queue-url "$queue_url" --attribute-names QueueArn --query Attributes.QueueArn --output text)
  sub_arn=$(aws sns subscribe --topic-arn "$topic_arn" --protocol sqs --notification-endpoint "$queue_arn" --query SubscriptionArn --output text)
  # RawMessageDelivery=true is required by platform-events' consumer.
  aws sns set-subscription-attributes --subscription-arn "$sub_arn" --attribute-name RawMessageDelivery --attribute-value true >/dev/null
  policy=$(filter_policy_for "$queue_name")
  if [ -n "$policy" ]; then
    aws sns set-subscription-attributes --subscription-arn "$sub_arn" --attribute-name FilterPolicy --attribute-value "$policy" >/dev/null
  fi
}

# topic (SNS name) : queue : env var
PAIRS="
iam-auth-events:auth-audit-q:AUTH_AUDIT_QUEUE_URL
iam-user-events:user-audit-q:USER_AUDIT_QUEUE_URL
iam-membership-events:membership-audit-q:MEMBERSHIP_AUDIT_QUEUE_URL
iam-tenant-events:tenant-audit-q:TENANT_AUDIT_QUEUE_URL
iam-delegation-events:delegation-audit-q:DELEGATION_AUDIT_QUEUE_URL
iam-serviceaccount-events:serviceaccount-audit-q:SERVICEACCOUNT_AUDIT_QUEUE_URL
tender-events:tender-audit-q:TENDER_AUDIT_QUEUE_URL
billing-events:billing-audit-q:BILLING_AUDIT_QUEUE_URL
usage-events:usage-audit-q:USAGE_AUDIT_QUEUE_URL
entitlement-events:entitlement-audit-q:ENTITLEMENT_AUDIT_QUEUE_URL
wf-workflow-events:wf-workflow-audit-q:WF_WORKFLOW_AUDIT_QUEUE_URL
wf-template-events:wf-template-audit-q:WF_TEMPLATE_AUDIT_QUEUE_URL
llm-generation-events:llm-generation-audit-q:LLM_GENERATION_AUDIT_QUEUE_URL
llm-index-events:llm-index-audit-q:LLM_INDEX_AUDIT_QUEUE_URL
"

# Each topic/queue pair is independent, so provision them concurrently: the
# script is ~90 sequential aws CLI calls, which on a loaded host took longer
# than floci's init-hook timeout. Each worker writes its summary line to its
# own file so the final summary keeps the PAIRS order.
work_dir=$(mktemp -d)
trap 'rm -rf "$work_dir"' EXIT
pids=""
i=0
for pair in $PAIRS; do
  i=$((i + 1))
  (
    topic="${pair%%:*}"; rest="${pair#*:}"; queue="${rest%%:*}"; envvar="${rest#*:}"
    topic_arn=$(aws sns create-topic --name "$topic" --query TopicArn --output text)
    queue_url=$(create_queue_with_dlq "$queue")
    subscribe_queue "$topic_arn" "$queue_url" "$queue"
    printf '  %s=%s\n' "$envvar" "$queue_url" > "$work_dir/$(printf '%02d' "$i")"
  ) &
  pids="$pids $!"
done
failed=0
for pid in $pids; do
  wait "$pid" || failed=1
done
if [ "$failed" -ne 0 ]; then
  echo "[init-floci] topic/queue provisioning failed" >&2
  exit 1
fi
summary=""
for f in "$work_dir"/*; do
  summary="${summary}$(cat "$f")\n"
done

aws s3api create-bucket --bucket "$BUCKET" \
  --create-bucket-configuration LocationConstraint="$AWS_REGION" \
  --object-lock-enabled-for-bucket >/dev/null
echo "S3 bucket: $BUCKET (Object Lock enabled)"

# iam-serviceaccount-events stays LAST (and alone, after the others finish):
# the compose healthcheck polls it to signal full provisioning.
reg_pids=""
for reg in iam-auth-events iam-user-events iam-membership-events iam-tenant-events iam-delegation-events; do
  aws glue create-registry --registry-name "$reg" >/dev/null &
  reg_pids="$reg_pids $!"
done
for pid in $reg_pids; do
  wait "$pid"
done
aws glue create-registry --registry-name iam-serviceaccount-events >/dev/null
echo "Glue registries created (read-only for this service)"

echo ""
echo "[init-floci] done."
printf '%b' "$summary"
echo "  AUDIT_ARCHIVE_BUCKET=$BUCKET"
