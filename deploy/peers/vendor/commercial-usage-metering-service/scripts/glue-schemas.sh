#!/usr/bin/env bash
# Glue Schema Registry helper for the events this service PRODUCES
# (registry usage-events; one schema per event type, named after the type).
#
#   scripts/glue-schemas.sh register   create each schema, or add a new version
#   scripts/glue-schemas.sh verify     check each schema's current definition resolves to an
#                                      AVAILABLE version: what the codec does at start-up
#                                      (events.NewGlueCodec), so run it before a deploy
#
# `make docker-up` already registers all of them in floci (scripts/init-floci.sh).
# This is for re-registering after a schema change without recreating the
# containers, and for real AWS (set no AWS_ENDPOINT_URL, use real credentials).
#
# Environment: GLUE_REGISTRY (default usage-events), AWS_REGION (default ap-south-1),
# AWS_ENDPOINT_URL (floci: http://localhost:4571), SCHEMA_DIR.
# Needs the aws CLI and python3.
set -euo pipefail

MODE="${1:-}"
REGISTRY="${GLUE_REGISTRY:-usage-events}"
REGION="${AWS_REGION:-ap-south-1}"
SCHEMA_DIR="${SCHEMA_DIR:-internal/adapter/outbound/eventbus/schemas}"

# file → event type. Keep in step with eventbus.EventTypes() and init-floci.sh.
PAIRS=(
  "tenant_quota_warning.json:TenantQuotaWarning"
  "tenant_quota_exceeded.json:TenantQuotaExceeded"
  "tenant_quota_restored.json:TenantQuotaRestored"
  "usage_period_closed.json:UsagePeriodClosed"
)

case "$MODE" in register | verify) ;; *)
  echo "usage: $0 register|verify" >&2
  exit 2
  ;;
esac
command -v aws >/dev/null || { echo "aws CLI not found" >&2; exit 1; }
command -v python3 >/dev/null || { echo "python3 not found" >&2; exit 1; }

aws_() { aws --region "$REGION" "$@"; }

# Compact JSON, as the codec looks a version up by its exact definition.
compact() {
  python3 -c 'import json,sys; print(json.dumps(json.load(open(sys.argv[1])), separators=(",", ":")))' "$1"
}

fail=0
for pair in "${PAIRS[@]}"; do
  file="${pair%%:*}"
  name="${pair##*:}"
  path="$SCHEMA_DIR/$file"
  [ -f "$path" ] || { echo "missing $path" >&2; fail=1; continue; }
  def="$(compact "$path")"

  if [ "$MODE" = "register" ]; then
    aws_ glue get-registry --registry-id RegistryName="$REGISTRY" >/dev/null 2>&1 \
      || aws_ glue create-registry --registry-name "$REGISTRY" >/dev/null
    if aws_ glue create-schema --registry-id RegistryName="$REGISTRY" --schema-name "$name" \
         --data-format JSON --compatibility BACKWARD --schema-definition "$def" >/dev/null 2>&1; then
      echo "  created   $name"
    else
      aws_ glue register-schema-version --schema-id RegistryName="$REGISTRY",SchemaName="$name" \
        --schema-definition "$def" >/dev/null
      echo "  versioned $name"
    fi
  else
    status="$(aws_ glue get-schema-by-definition \
      --schema-id RegistryName="$REGISTRY",SchemaName="$name" \
      --schema-definition "$def" --query Status --output text 2>/dev/null || echo MISSING)"
    if [ "$status" = "AVAILABLE" ]; then
      echo "  ok        $name"
    else
      echo "  NOT READY $name: $status (register it first)" >&2
      fail=1
    fi
  fi
done
[ "$fail" -eq 0 ] || exit 1
echo "glue-schemas: $MODE complete for registry $REGISTRY"
