#!/bin/bash
# Floci ready-hook: runs each peer's own init-floci.sh (vendored, unmodified) against this one floci.
# Only SCHEMAS_DIR is rewritten, because the peers all expect their schemas at the same path and some
# file names collide (tenant_offboarded.json). Each script pins its own region (floci isolates regions).
set -euo pipefail
run() { # <repo> <schemas dir relative to repo, or ->
  local s="/peers/vendor/$1/scripts/init-floci.sh"
  echo "=== $1"
  if [ "$2" = "-" ]; then bash "$s"; else
    sed "s#^SCHEMAS_DIR=.*#SCHEMAS_DIR=/peers/vendor/$1/$2#" "$s" | bash
  fi
}
run iam-org-membership internal/adapter/outbound/eventbus/schemas
run iam-user-profile internal/eventschema
run commercial-entitlements-service internal/adapter/outbound/eventbus/schemas
run iam-catalog-admin internal/adapter/outbound/events/schemas
run iam-tender-acl -
# usage-metering's script takes its region from FLOCI_DEFAULT_REGION (ap-south-1 here) and its schemas from /etc/floci/init/schemas
mkdir -p /etc/floci/init && ln -sfn /peers/vendor/commercial-usage-metering-service/internal/adapter/outbound/eventbus/schemas /etc/floci/init/schemas
# usage-metering's script (at 18fd5eb) passes the filter as JSON, which this floci's aws CLI accepts: run unmodified.
echo "=== commercial-usage-metering-service"
bash /peers/vendor/commercial-usage-metering-service/scripts/init-floci.sh
echo "peers floci init complete"
