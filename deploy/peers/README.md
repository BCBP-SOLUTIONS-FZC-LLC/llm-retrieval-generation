# Real peer services (compose profile `peers`)

```
docker compose --profile peers up -d      # the profile also starts the plain services (no `--profile` = unchanged)
deploy/peers/wait-healthy.sh [seconds]    # polls every peer from the host; exit 1 + `logs --tail 40` of the failing one
docker compose --profile peers down -v    # removes containers, network and the anonymous volumes
```
Everything lives in the root `docker-compose.yml` as `peer-*` services. Images are distroless amd64 (`platform: linux/amd64`, emulated on Apple silicon); no in-container healthchecks.

| service | host port | image (pinned by digest in the compose file) | source commit |
|---|---|---|---|
| peer-org-membership (IAM) | 18081 | iam-org-membership:main `sha256:762024ec...` | d29eb10 |
| peer-tender-acl (IAM) | 18082 | iam-tender-acl:main `sha256:db3744f2...` | 68ece9d |
| peer-user-profile (IAM) | 18083 | iam-user-profile:main `sha256:c7ec8152...` | 64af749 |
| peer-entitlements (Commercial) | 18084 | commercial-entitlements:main `sha256:1aef9368...` | 9673d55 |
| peer-stream-gateway | 18085 | workflow-stream-gateway:latest = 0.1.1 `sha256:be4c2893...` | 67c7bca |
| peer-mesh-proxy (nginx test double of the mesh sidecar, in front of peer-stream-gateway) | 18089 | nginx:1.29-alpine | n/a |
| peer-catalog-admin (IAM) | 18086 | iam-catalog-admin:main `sha256:b78ede33...` | 6d8a202 |
| peer-usage-metering (server) | 18087 (`/livez`) | commercial-usage-metering:main `sha256:28bb5117...` | 18fd5eb |
| peer-usage-ingest (`/ingest`, feed consumer) | 18088 (`/livez`) | same image | 18fd5eb |
| peer-usage-migrate (one-shot `/migrate`) | none | same image | 18fd5eb |
| peer-audit-log (IAM; server only) | 18090 | iam-audit-log:main `sha256:7bc06bf6...` | 33725fe |
| peer-audit-floci (its own floci, 2.6.0-compat) | 18567 | | |
| peer-postgres (postgres:17, one DB per peer) | 18432 (user `postgres`/`devpassword`) | | |
| peer-valkey (9.2-alpine, shared by every peer; the gateway's own compose pins 9.2) | 18379 | | |
| peer-floci (2.1.0-compat; one floci, both regions) | 18566 | | |

Existing services keep their ports (5535, 5536, 6381, 6335/6336, 4568, 4501, 8090, 1975, ...).

## What is real, what is not
- Real: the eight peer binaries (org-membership, tender-acl, user-profile, entitlements, stream gateway, catalog-admin, usage-metering, audit-log), their migrations (run on start; usage-metering by the `peer-usage-migrate` one-shot), their own `init-db.sql` and `init-floci.sh` (vendored unmodified in `vendor/<repo>/` at the commit above; iam-audit-log has no `init-db.sql`, `00-databases.sh` creates its database `audit`), real Postgres RLS roles, real SNS/SQS/Glue topology in floci.
- Not reproduced: pgbouncer (peers connect straight to Postgres with `PG_BOUNCER_MODE=false`), floci-ui for the peers, Temporal (optional in Entitlements, unset), the iam-audit-log reconciler binary (only its server runs, with its own `peer-audit-floci`; the peers publish to `peer-floci`, so their events do not reach it), JWT/mesh (header auth only; no sidecar adds `X-Forwarded-Client-Cert`, except the `peer-mesh-proxy` test double in front of the stream gateway, :18089, which stamps our identity `llm-retrieval-generation/llm-retrieval-generation`).
- One floci serves all peers: floci isolates by region and the peers use ap-south-1 (all but tender-acl) and us-east-1 (tender-acl); checked with SNS/SQS in three regions. A separate `peer-floci` (not the existing `floci`) because the peers' init scripts run as ready-hooks inside floci (a mount on the existing service) and are not re-runnable (Glue `create-schema` fails the second time) against `floci_data`. Not tested: running them against the existing floci.
- `init/00-peers-floci.sh` rewrites only `SCHEMAS_DIR` of the peer scripts that need it (their schema file names collide). usage-metering's script (at 18fd5eb) runs unmodified: it now builds the subscription attributes as JSON, which this floci's aws CLI accepts. Result: `gateway-usage-q` subscribed to `gateway-events`, filter `EventType=ModelCallCompleted`, raw delivery.

## Peer findings (found by running them)
1. usage-metering server PANICS at start when `AUDIT_LOG_BASE_URL` is unset (nil `*audit.Client` in the AL-5 `Probe`, platform-audit v0.1.2 client.go:312), although the code comment says it reports admitted. Compose sets it to `http://peer-audit-log:8080`, the real iam-audit-log of this stack.
2. Stream gateway keeps its REAL default `CALLER_IDENTITY_CHECK=true` (its own compose sets false; override with `STREAM_CALLER_IDENTITY_CHECK=false`). Our sender role `llm-system` gets 401 "missing or invalid internal caller identity"; role `iam-system` without a mesh certificate gets 403 "the caller may not publish events for th(is section)" (the vendored routing.yaml allows `llm/llm-retrieval-generation`; the compose mounts `deploy/peers/stream-gateway/routing.yaml`, the same file with the caller changed to `llm-retrieval-generation/llm-retrieval-generation`, as gateway PR #15 does). Fix: gateway PR #15 (`INTERNAL_CALLER_ROLES`); when its image is published, pin it, remove the strict xfail on `test_forwarder_gets_a_2xx_for_a_progress_event` and re-check the control tests that expect 401 for `llm-system`.
3. Entitlements `/api/v1/internal/*` with only `x-tenant-id` returns 401 "only accessible from internal services" (needs `x-service-token` or a mesh principal; not tried here).
4. Peers' own healthchecks (`wget`) cannot work in distroless images; Catalog Admin is required by org-membership and entitlements at start and is now real.
5. user-profile `llm-context` for an unknown user returns 200 with a defaults object (`preferred_model:""`, empty templates), never 404. TAC-4 with no grant returns 200 `{"has_access":false}`. I-8 for an unknown user returns 404 problem "no active membership in this tenant".

## Seeding (not done; from the peers' docs, not exercised)
tenant: org-membership I-1 create-tenant (needs a plan in catalog-admin) or SQL in `org_membership`; user: user-profile `POST /api/v1/internal/users` (role `iam-system`) or SQL; department: catalog-admin CAT-1 or SQL. tender-acl grant: TAC-2 (needs `tender_admin` and org-membership I-15) or SQL INSERT in `tender_acl`. Entitlements snapshot is computed on first read (calls org-membership I-17 and catalog) or SQL into `entitlement_snapshots`.
