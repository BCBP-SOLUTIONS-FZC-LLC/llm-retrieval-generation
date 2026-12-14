#!/usr/bin/env bash
# OWASP Dependency-Check for the service's locked runtime dependencies.
#
# Ported from platform-fastapicommon v0.9.0, which ported platform-gincommon's .github/scripts/dependency-check.sh (same CLI release, same
# pinned SHA-256, same CVSS 7 threshold, same suppression rules). Dependency-Check has no uv.lock
# analyzer, so the locked runtime set (the same `uv export` the Dockerfile installs: no dev group,
# no extras) is installed into a throwaway venv and its site-packages is
# scanned (the Python distribution analyzer reads each dist-info). Trivy and pip-audit stay the
# primary gates; this is a second opinion that blocks on CVSS >= 7.0. Suppressions only through
# config/dependency-check-suppressions.xml (reason, owner, expiry).
#
# Needs NVD_API_KEY: without it the NVD download takes hours, so the script fails by design.
# Needs java (the runner has it) and uv in PATH.
#
# Usage: DEPCHECK_HOME=<dir> bash .github/scripts/dependency-check.sh
set -euo pipefail

VERSION="12.1.3"
SHA256="c79149ab46ce24b2c69d4734caa1afa4e62f128eec719733bb8f0eb406bdd0d6"
URL="https://github.com/dependency-check/DependencyCheck/releases/download/v${VERSION}/dependency-check-${VERSION}-release.zip"
CVSS_FAIL="${CVSS_FAIL:-7.0}"

if [ -z "${NVD_API_KEY:-}" ]; then
  echo "::error title=Dependency-Check::secret NVD_API_KEY is not set, so dependency-check cannot download the NVD data in reasonable time"
  exit 1
fi

home="${DEPCHECK_HOME:-${RUNNER_TEMP:-/tmp}/dependency-check}"
mkdir -p "$home"
zip="$home/dc.zip"
if [ ! -x "$home/dependency-check/bin/dependency-check.sh" ]; then
  curl -fsSL --retry 3 -o "$zip" "$URL"
  echo "${SHA256}  ${zip}" | sha256sum -c -
  unzip -q -o "$zip" -d "$home"
fi

# The locked runtime set, exactly as the Dockerfile exports it, in a venv of its own.
scan="$home/scan"
rm -rf "$scan"
mkdir -p "$scan"
uv export --quiet --frozen --no-dev --no-emit-project --no-hashes --no-header -o "$scan/requirements.txt"
uv venv --quiet "$scan/venv"
uv pip install --quiet --python "$scan/venv" --no-deps -r "$scan/requirements.txt"
site="$(find "$scan/venv" -type d -name site-packages | head -n 1)"
[ -n "$site" ] || { echo "::error title=Dependency-Check::no site-packages in the scan venv"; exit 1; }

dc="$home/dependency-check/bin/dependency-check.sh"
nvd=(--nvdApiKey "$NVD_API_KEY" --nvdApiDelay 1000 --nvdMaxRetryCount 10 --disableOssIndex
  --data "$home/data")

# The NVD API answers 5xx (524 timeouts) now and then, and a full first download is 450k records.
# Update on its own first, retrying: the workflow saves the data directory even when this fails,
# so every attempt (and the next run) resumes where the last one stopped.
updated=0
for attempt in 1 2 3 4; do
  if "$dc" --updateonly "${nvd[@]}"; then
    updated=1
    break
  fi
  echo "::warning title=Dependency-Check::NVD update attempt ${attempt} failed; retrying in 30 s"
  sleep 30
done
if [ "$updated" -ne 1 ]; then
  echo "::error title=Dependency-Check::the NVD data could not be updated after 4 attempts"
  exit 1
fi

mkdir -p target
exec "$dc" \
  --project llm-retrieval-generation \
  --scan "$site" \
  --suppression config/dependency-check-suppressions.xml \
  --noupdate \
  --failOnCVSS "$CVSS_FAIL" \
  --disableOssIndex \
  --data "$home/data" \
  --format HTML --format JSON \
  --out target
