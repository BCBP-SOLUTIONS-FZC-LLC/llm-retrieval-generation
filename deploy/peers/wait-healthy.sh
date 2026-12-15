#!/bin/sh
# Polls each peer's health endpoint from the host (the images are distroless: no in-container probe).
# Exit 0 when all answer; otherwise print the failing service's last 40 log lines and exit 1.
# Usage: wait-healthy.sh [timeout-seconds, default 180]
cd "$(dirname "$0")/../.." || exit 2
C="docker compose --profile peers"
T=${1:-180}
SERVICES="${PEER_SERVICES:-peer-org-membership:18081 peer-tender-acl:18082 peer-user-profile:18083 peer-entitlements:18084 peer-stream-gateway:18085 peer-catalog-admin:18086 peer-usage-metering:18087:/livez peer-usage-ingest:18088:/livez peer-mesh-proxy:18089 peer-audit-log:18090:/healthz}"
rc=0
for s in $SERVICES; do
  name=${s%%:*}; rest=${s#*:}; port=${rest%%:*}; path=/healthz; case $rest in *:*) path=${rest#*:};; esac; ok=0; i=0
  while [ "$i" -lt "$T" ]; do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "http://localhost:$port$path")
    [ "$code" = 200 ] && { ok=1; break; }
    i=$((i+2)); sleep 2
  done
  if [ $ok = 1 ]; then echo "OK   $name :$port$path 200"
  else echo "FAIL $name :$port$path last=$code"; $C logs --tail 40 "$name"; rc=1; fi
done
exit $rc
