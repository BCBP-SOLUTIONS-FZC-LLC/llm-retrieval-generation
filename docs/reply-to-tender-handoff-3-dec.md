# Reply to Tender: handoff of 3 December 2026 (HLD v0.15, updated note)

3 December 2026. Retrieval and Generation, LLD rev 2.185. DRAFT: not sent.

| Item | Reply |
| :--- | :--- |
| **R1** language configuration | Agreed and recorded. The LLM subsystem owns it; Tender's Language Pack is terminology and presentation only, and we consume only terminology. We are amending LLM HLD v0.31 §6.4 and §9.3 and raising it with Ingestion. *(HLD amendment and the Ingestion message are not done yet.)* |
| **R2** Regime and Structure | Confirmed against your note: option D. OQ-123 is closed. Extraction needs the two suggestion fields in the Domain Profile's extraction schema; our extraction takes whatever fields the profile defines, and nothing in it depends on Regime or Structure. We build no classification route. |
| **R3** TND-Q50 | Confirmed, each with tests: the `TenderDepartmentsChanged` consumer (including `chain_seq`, which is ignored; `version` still decides), `outline_skeletons` and `fact_keys` (a pack without them still loads), `tender_restricted`, recipients, `TenderPurged`. Not agreed: the wording "generation as our own workflow". The Worker Pool owns workflow orchestration and graphs; we expose generation capabilities through `rag.engine`. Subject to that, TND-Q50 may close. |
| **R4** erasure | Agreed with your narrowing: D-28 stays open under your TND-Q65. We wait for Legal's three answers and IAM's trigger event, then give a design and a date. We note the two cautions: a rotated salt makes older rows unfindable, and `principal_hash` has no index. |
| **R5** identity | Understood: `tender-app` is withdrawn. Namespace is with Platform (your TND-Q66). We have proposed `llm-rag`, shared with Ingestion, with ServiceAccount `llm-retrieval-generation`; we will confirm when Platform does. We have corrected our alert rules and marked the principal in our IAM notes unverified, and are telling IAM and Entitlements. The forwarder is the LD-110 progress forwarder; it is planned, not built, and has no identity yet. |
| **LLM-2** (OQ-124) | Agreed and closed. |
| **LLM-6** (OQ-126) | Closed. `GET /api/v1/artefacts/{id}/versions/{no}` returns `cited_document_versions` on each section's groundedness (`{document_id, document_version}`; built, PR #32). We have no message called the "verification frame"; please say which one you mean so we carry the ids there too. |

Also: our LLD paragraph on the missing purge event now names `TenderPurged`.
