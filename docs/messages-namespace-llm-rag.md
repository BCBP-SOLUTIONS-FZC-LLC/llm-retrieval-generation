# Namespace proposal `llm-rag`: draft messages

> **Superseded on 11 December 2026 (LLD rev 2.195):** the shared `llm-rag` is dropped; each deployable has its own Kubernetes namespace (`llm-retrieval-generation` for this service). Kept as history.

3 December 2026. DRAFTS, not sent. Proposal only: Platform assigns the namespace. Replace `<ingestion ServiceAccount>` once Ingestion confirms it.

## 1. To Platform (decision needed; Tender TND-Q66, our PL-11)

Subject: Namespace for the Retrieval and Generation API and Ingestion

We propose one namespace, `llm-rag`, for the two deployables that share the corpus: Retrieval and Generation, and Ingestion. The Worker Pool stays in `llm-workers`.

What we need from you:
1. Confirm `llm-rag`, or give the name you prefer.
2. Confirm the service mesh sidecar is injected in it (our OQ-118; nobody on our side can check).
3. Confirm the stream gateway can admit our progress forwarder from it. The forwarder is planned, not built, so this is for later; its ServiceAccount is not yet chosen.

Constraints we will keep:
- Identity is by ServiceAccount plus pod label, never by namespace, because two services share it.
- ServiceAccounts: `llm-retrieval-generation` (our API, migration Job and sweep CronJobs) and `<ingestion ServiceAccount>`. They must stay separate.
- Each workload gets its own NetworkPolicy; no default allow within the namespace.
- Separate secrets and IRSA roles per service. Ingestion writes the corpus; we hold no write grant on documents.

Why now: Tender's Domain Profile Service cannot admit our API until the namespace is known, so search, answers, extraction and generation cannot read profiles. This is before their phase 1.

## 2. To IAM (Org and Membership, Tender ACL, User Profile)

Subject: Correction: our principal is unverified; proposed `llm-rag`

Our earlier note gave our Istio principal as `cluster.local/ns/tender-app/sa/llm-retrieval-generation`. That namespace is Tender's, and Tender has withdrawn it. Please treat that principal as unverified and do not rely on it.

Proposed, pending Platform: `cluster.local/ns/llm-rag/sa/llm-retrieval-generation`. We will confirm when Platform does.

Unchanged: ServiceAccount `llm-retrieval-generation`; pod label `app.kubernetes.io/name: llm-retrieval-generation` on API pods only (our migration and sweep jobs share the ServiceAccount and must not be admitted); caller `llm-system`; the three routes (I-8, TAC-4, `llm-context`).

Because Ingestion will share the namespace, please admit by ServiceAccount and pod label, never by namespace.

If you have already admitted `tender-app`, it is currently the wrong value: calls from our real namespace would be refused.

## 3. To Commercial Entitlements (ENT-I1)

Subject: Correction: our principal is unverified; proposed `llm-rag`

Your NetworkPolicy and authorization policy (your note of 30 November, PR #25) admit pods in `tender-app` with `app.kubernetes.io/name: llm-retrieval-generation`. `tender-app` is Tender's namespace and is withdrawn. Please treat it as unverified.

Proposed, pending Platform: namespace `llm-rag`, ServiceAccount `llm-retrieval-generation`, same pod label, port unchanged. Please keep the admission by principal and label, since Ingestion will share the namespace.

Our ENT-I1 client address stays empty in every environment until the namespace and the mesh sidecar are confirmed (our OQ-118), so nothing calls you yet.

## 4. To Tender (add to the reply, R5 row)

> Namespace is with Platform (your TND-Q66). We have proposed `llm-rag`, shared with Ingestion, with ServiceAccount `llm-retrieval-generation`. We will confirm when Platform does. The forwarder is the LD-110 progress forwarder; it is planned, not built.

## 5. To Ingestion (also carries the R1 request)

Subject: Namespace and language configuration

1. We proposed `llm-rag` to Platform for both our services. Please give us your ServiceAccount and pod label, and keep them distinct from ours. Do you already use another namespace?
2. Tender now says the LLM subsystem owns the language configuration (analyzers, translation behaviour, language routing, model preferences), and that Tender's Language Pack is terminology and presentation only. Our LLM HLD v0.31 §6.4 and §9.3 put the configuration inside the Language Pack. We are amending those sections. You consume most of it (analyzers, normalisation, indexing): do you agree, and which deployable should author and serve it?
