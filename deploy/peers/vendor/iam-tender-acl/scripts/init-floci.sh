#!/usr/bin/env bash
# Floci ready-hook — provisions this service's two SQS subscriptions, each
# with its own DLQ (maxReceiveCount=5):
#   - tenant-lifecycle-tenderacl-q   — TenantMembershipsPurged (LLD §10.1)
#   - member-removal-tenderacl-q     — MembershipRevoked (ADR-0007
#     Wave 3 Phase 3)
# Matches api/asyncapi.yaml. Runs automatically on container start via the
# volume mount to /etc/floci/init/ready.d/.
#
# This service is receive-only: it never publishes anything (TAC-EVT-1,
# TAC-D5), so unlike iam-org-membership's own init-floci.sh there is no SNS
# topic to create, no SNS→SQS subscription to wire, and no Glue Schema
# Registry to provision (LLD §10.4/§10.5 — this service is a plain JSON
# consumer, not a GlueCodec producer). In production these queues are
# populated by SendMessage calls from iam-org-membership (the existing
# TenantMembershipsPurged relay, and MembershipRevoked emitted from
# MembershipService.RemoveUser and ProvisioningService.DeleteMember). For
# local dev/testing, send a message directly, e.g.:
#   docker compose exec floci aws sqs send-message --queue-url <tenant-lifecycle queue url> \
#     --message-body '{"id":"...","type":"TenantMembershipsPurged","tenant_id":"...","time":"..."}'
#   docker compose exec floci aws sqs send-message --queue-url <member-removal queue url> \
#     --message-body '{"id":"...","type":"MembershipRevoked","tenant_id":"...","subject":"<user_id>","time":"..."}'

set -euo pipefail

AWS_ACCOUNT=000000000000
AWS_REGION=us-east-1
MAX_RECEIVES=5

# The compat image's AWS CLI defaults to region us-east-1 regardless of
# FLOCI_DEFAULT_REGION — that already matches this service's own
# AWS_REGION, so no explicit --region override is needed on any call below,
# unlike iam-org-membership's ap-south-1 stack.
export AWS_DEFAULT_REGION="$AWS_REGION"
export AWS_REGION="$AWS_REGION"

queue_arn() { printf 'arn:aws:sqs:%s:%s:%s' "$AWS_REGION" "$AWS_ACCOUNT" "$1"; }

# provision_queue <base-queue-name>
# Creates <base>-dlq then <base>, with RedrivePolicy → <base>-dlq (max 5).
# Uses the JSON form of --attributes via a tempfile because the shorthand
# parser chokes on inline JSON values.
provision_queue() {
	local queue="$1"
	local dlq="${queue}-dlq"

	aws sqs create-queue --queue-name "$dlq" >/dev/null
	local dlq_arn
	dlq_arn=$(queue_arn "$dlq")

	local attrs
	attrs=$(mktemp)
	cat >"$attrs" <<EOF
{
  "RedrivePolicy": "{\"deadLetterTargetArn\":\"${dlq_arn}\",\"maxReceiveCount\":\"${MAX_RECEIVES}\"}"
}
EOF
	aws sqs create-queue --queue-name "$queue" --attributes "file://$attrs" >/dev/null
	rm -f "$attrs"

	echo "  Queue: $(aws sqs get-queue-url --queue-name "$queue" --output text)"
	echo "  DLQ:   $(aws sqs get-queue-url --queue-name "$dlq" --output text)"
}

provision_queue "tenant-lifecycle-tenderacl-q"
provision_queue "member-removal-tenderacl-q"

echo "Floci init complete."
