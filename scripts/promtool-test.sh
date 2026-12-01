#!/usr/bin/env bash
# promtool check + test over deploy/prometheus (the same rule files the Helm chart renders).
# Uses `promtool` from PATH, else the pinned public Docker image.
set -euo pipefail
cd "$(dirname "$0")/.."
IMAGE=prom/prometheus:v2.55.1
if command -v promtool >/dev/null 2>&1; then
  run() { promtool "$@"; }
  D=deploy/prometheus
else
  run() { docker run --rm -v "$PWD/deploy/prometheus":/w --entrypoint promtool "$IMAGE" "$@"; }
  D=/w
fi
run check rules "$D/llm-alerts.rules.yaml" "$D/llm-slo.rules.yaml"
tests=()
for f in deploy/prometheus/tests/*.test.yaml; do tests+=("$D/tests/$(basename "$f")"); done
run test rules "${tests[@]}"
