# Pin base images to SHA digests for reproducible, supply-chain-safe builds.
# Update with: make pin-base-images  (requires docker and network access)
# Current digests are tracked in .docker-digests; CI (validate-quality.yml,
# "Dockerfile base image digest check") fails when the two disagree: a bump to
# one (e.g. a Dependabot PR) must update the other.
FROM ghcr.io/astral-sh/uv:0.13.12@sha256:9a080616fc96583cc7014041433121eec66b0e00d255a25b4d9ba81397716fbb AS uv

FROM python:3.15.2-slim-trixie@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS builder

COPY --from=uv /uv /usr/local/bin/uv

# A C toolchain for the build stage only: asyncpg 0.31 (pinned below 0.32 by pgcommon 0.4.1) has no
# wheel for Python 3.15, so it is compiled here. The runtime stage has no compiler. Drop this when
# pgcommon allows asyncpg 0.32, which ships 3.15 wheels.
# hadolint ignore=DL3008
RUN apt-get update && \
    apt-get install -y --no-install-recommends gcc libc6-dev && \
    rm -rf /var/lib/apt/lists/*

# Bytecode is compiled once here; the runtime image has no compiler and a read-only code tree.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Dependencies first (a layer that changes only with uv.lock). The platform libraries
# (platform-fastapicommon, pgcommon, eventcommon) resolve from the registry recorded in uv.lock.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

# The package is installed editable at /app/src: the code finds migrations/, schemas/, api/ and
# docs/swagger/ relative to its own location, so the runtime image keeps this layout.
COPY src ./src
RUN uv sync --locked --no-dev

FROM python:3.15.2-slim-trixie@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

ARG BUILD_VERSION=dev

# Nothing installs at runtime: drop pip, whose vendored urllib3 and msgpack the CVE scan flags.
RUN python -m pip uninstall -y pip && rm -rf /usr/local/lib/python3.15/site-packages/pip*

# The pinned trixie base ships libzstd1 1.5.7+dfsg-1 (CVE-2026-124851, fixed in +deb13u1) and
# OpenSSL 3.5.9-1~deb13u1 (CVE-2026-107494 and CVE-2026-124709, QUIC denial of service, fixed in
# 3.5.10-1~deb13u1) and glibc 2.41-12+deb13u5 (CVE-2026-136270, fixed in +deb13u6) and shadow-utils
# 1:4.17.4-2 (`login.defs`, `passwd`: CVE-2026-150246, fixed in 1:4.17.5-0+deb13u1), which the CVE
# scan flags: upgrade only those until the base image is republished, then drop this layer.
RUN apt-get update && \
    apt-get install -y --no-install-recommends --only-upgrade \
        libzstd1 libssl3t64 openssl openssl-provider-legacy libc6 libc-bin login.defs passwd && \
    rm -rf /var/lib/apt/lists/*
ENV BUILD_VERSION=${BUILD_VERSION} \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

LABEL org.opencontainers.image.title="llm-retrieval-generation" \
      org.opencontainers.image.source="https://github.com/BCBP-SOLUTIONS-FZC-LLC/llm-retrieval-generation" \
      org.opencontainers.image.vendor="BCBP Solutions FZC LLC" \
      org.opencontainers.image.revision="${BUILD_VERSION}"

# Numeric, non-root user so a Kubernetes runAsNonRoot check can verify it.
RUN groupadd --system --gid 10001 app && \
    useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=builder --chown=10001:10001 /app/.venv /app/.venv
COPY --from=builder --chown=10001:10001 /app/src /app/src
# Runtime data the code reads: DDL for the init job, the derived event schemas and the generated
# API documents served at /docs and /asyncapi.
COPY --chown=10001:10001 migrations ./migrations
COPY --chown=10001:10001 schemas ./schemas
COPY --chown=10001:10001 api ./api
COPY --chown=10001:10001 docs/swagger ./docs/swagger

USER 10001:10001

EXPOSE 8080

# Liveness only: /ready depends on the databases and the relays, and Kubernetes probes it itself.
# This lets plain `docker run` / compose see a dead process; the chart's probes are authoritative.
HEALTHCHECK --interval=15s --timeout=3s --start-period=30s --retries=3 \
  CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/live', timeout=2)"]

# keep-alive 65 s outlives a load balancer's 60 s idle timeout; graceful shutdown 125 s outlasts REQUEST_TIMEOUT_SECONDS (120 s, LLD 18), so a request is never cut
# by the server stop; with the chart's 15 s preStop wait and the relays' 30 s drain, the chart's 190 s
# grace period covers all three.
# The same image runs three entrypoints; the deployment chooses by command:
#   API (default)   uvicorn --factory rag.presentation.main:create_app
#   migrations      python -m rag.infrastructure.persistence.migrate   (init job, one at a time)
#   sweeps          python -m rag.infrastructure.sweeps <name>         (CronJob)
ENTRYPOINT ["uvicorn", "--factory", "rag.presentation.main:create_app", "--host", "0.0.0.0", "--port", "8080", "--timeout-keep-alive", "65", "--timeout-graceful-shutdown", "125"]
