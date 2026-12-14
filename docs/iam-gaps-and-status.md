# Open items for IAM from the AI team

From: AI team (Retrieval and Generation service, the API)
To: IAM team

> **10 December 2026:** the Worker Pool repository is now `llm-retrieval-generation-workers`. The ServiceAccount, pod label and namespace named below are still `llm-workers` in the chart; they change when IAM and Platform confirm the new names (R-6, R-7 of the rename handoff). **11 December 2026:** the proposed Kubernetes namespace is `llm-retrieval-generation-workers` (LLD rev 2.195); IAM still lists the workers in `llm-workers`, and its open PR #84 admits Ingestion's `llm-ingestion` service on I-17 where Ingestion says the caller is the erase workers (`llm-ingestion-workers-erase`). Those are IAM's files; this table records them as they are.

Five items (item 4 is from the Worker Pool, `llm-workers`; item 5 is our reply to IAM's note). Each says what we need IAM to do. Read against the `main` of each IAM repository.

## 1. Admit our API on I-8, TAC-4 and `llm-context`

IAM's note to the workers admits the workers only and asks for our namespace, label and identity. Our reply:

| Item | Value |
| --- | --- |
| Caller identity | `llm-system`, on all three routes, and nothing else |
| Namespace | **Kubernetes namespace `llm-retrieval-generation` (11 Dec 2026, LLD rev 2.195; proposed, not confirmed or created by Platform, PL-11).** It replaces the shared `llm-rag` (4 Dec 2026), which is dropped; `tender-app` is withdrawn (Tender TND-Q66). Admit by ServiceAccount and pod label, never by namespace alone. IAM's files still list us in `tender-app`: stale, IAM's to change |
| ServiceAccount | `llm-retrieval-generation` |
| Pod label | `app.kubernetes.io/name: llm-retrieval-generation` (API pods only; our migration and sweep jobs share the ServiceAccount and must not be admitted) |
| Istio principal (staging, production) | `cluster.local/ns/llm-retrieval-generation/sa/llm-retrieval-generation` (proposed and not confirmed or created by Platform; was `llm-rag`, earlier `tender-app`) |
| Egress | TCP 8080 to `iam-org-membership`, `iam-tender-acl`, `iam-user-profile` in namespace `iam` |

**Do:** add this identity to the Org & Membership, Tender ACL and User Profile charts, and replace the User Profile placeholder (`rag-generation` in namespace `ai`, `values.yaml:366-369`).

## 2. Audit Log: entries from this service

IAM HLD v1.54 and v1.56 say three Audit Log queues exist on the LLM topics (`llm-generation-audit-q`, `llm-document-audit-q`, `llm-index-audit-q`). The Audit Log LLD (rev 0.38) and code have no such queues, no `llm.*` entry type, and do not admit this service on AL-5.

Proposed tiers: `compliance_7y` for `llm.generation.completed`, `llm.section.regenerated`, `llm.fact_conflict.resolved`, `llm.artefact.purged`; `security_3y` for `llm.artefact.archived`, `llm.section.flagged`; `access_90d` for `llm.generation.failed`, `llm.generation.cancelled`. Topic names are `llm-generation-events` and `llm-index-events` (the HLD writes `llm.generation.events`).

**Do:** decide which document is right, then add the queues, entry types and schemas (or admit our principal on AL-5), and correct the other document.

## 3. Gateway route to our public API and the operator `jwt_authn`

The AuthZ Enrichment LLD (§8.9.1, OP-G2) says the operator `jwt_authn` is "not yet configured" and belongs to the platform edge. No IAM repository lists our public routes (`/api/v1/generations`, `/api/v1/retrieval`, `/api/v1/collections`) or our operator route.

**Do:** tell us who owns that gateway configuration and whether it exists in any environment.

## 4. From the Worker Pool (`llm-workers`): where the five confirmations stand

Checked against the `main` of the IAM repositories. The Worker Pool's other IAM items are closed: the three `llm-system` caller changes are merged (Org & Membership #78, Tender ACL #34, User Profile #78), `TenantStateChanged` is emitted by Org & Membership, and the I-8 cache ceiling is 330 s. Whether anything is deployed cannot be read from a repository.

IAM's note asked the Worker Pool to confirm five things. Four are confirmed or answered here, and one waits on the clusters. **Needed from IAM: nothing for these.** Section 5 is the reply that states them.

| # | What IAM asked us to confirm | Whose | Status |
| --- | --- | --- | --- |
| 1 | `x-user-id: llm-system` and `x-tenant-roles: llm-system` work with the engine's system-caller context | AI team (engine) | Done: the engine and the API send them from one shared context (`rag/infrastructure/iam/system_caller.py`) |
| 2 | The Worker Pool chart uses ServiceAccount `llm-workers` and pod label `app.kubernetes.io/name: llm-workers` on every worker Deployment | Worker Pool | Confirmed from the chart |
| 3 | Istio sidecar injection on namespace `llm-workers` in staging and prod | Platform team | Open until the clusters exist |
| 4 | Egress from `llm-workers` to `iam-org-membership`, `iam-tender-acl`, `iam-user-profile` (namespace `iam`, TCP 8080) | Worker Pool, platform team | The chart names all three. The network policy is enforced when the platform team sets up the clusters |
| 5 | This API service's namespace, pod label and identity for its own `llm-context` call | AI team | Answered in section 1 of this document |

The namespace and ServiceAccount names are provisional until the platform team sets the final ones. They match the chart's defaults, so nothing is broken today. If one changes, the Worker Pool sends IAM the new names and IAM re-admits under them.

For this service's event queue: IAM's AsyncAPI lists `membership-rag-q` as proposed. The queue and its subscription are ours to create (IAM rev 2.42), and our subscription filter will list all three types we consume: `TenantMembershipsPurged`, `TenantStateChanged` and `MembershipRevoked`. IAM's tables name only the first two, so you may want to add `MembershipRevoked` to that row. No action is required of IAM.

Closed and not repeated: `x-plan` is one of `starter`, `pro`, `enterprise`.

## 5. Our reply to IAM's note

IAM's note to the Worker Pool asked for five confirmations, and asked this service for its identity. This is the reply, one line each. It is the same content as the table in item 4, stated to IAM.

1. **`x-user-id: llm-system` and `x-tenant-roles: llm-system`: confirmed.** All three IAM clients (memberships I-8, TAC-4 and `llm-context`) send `x-user-id: llm-system`, `x-tenant-roles: llm-system` and `x-tenant-id`, each header once, from one shared context (`rag/infrastructure/iam/system_caller.py`). It serves the API and the engine alike. Outside a request, a fresh request id is made and the correlation id follows it.
2. **Worker ServiceAccount and pod label: confirmed** from the Worker Pool's chart. ServiceAccount `llm-workers`, pod label `app.kubernetes.io/name: llm-workers`, on every worker Deployment.
3. **Istio sidecar injection on namespace `llm-workers`: open until the clusters exist.** The platform team sets it.
4. **Egress from `llm-workers` to `iam-org-membership`, `iam-tender-acl` and `iam-user-profile` (namespace `iam`, TCP 8080): declared in the chart.** The network policy is enforced when the platform team sets up the clusters.
5. **This API service's identity: in item 1 above.**

The namespace and ServiceAccount names are provisional until the platform team sets the final ones. If one changes, we send IAM the new names and IAM re-admits under them.
