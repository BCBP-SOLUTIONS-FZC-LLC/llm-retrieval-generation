# Reply to Tender: handoff of 3 December 2026 (HLD v0.15)

3 December 2026. Retrieval and Generation, LLD rev 2.184. DRAFT: not sent.

| Item | Reply |
| :--- | :--- |
| **R1** language configuration | Awaiting our technical lead. Recommendation: it stays with the generation platform; the Language Pack does not carry analyzers, translation, routing or model-selection preferences. |
| **R2** option D (OQ-123) | We cannot identify the source of the recorded answer. Until it is found, TND-D118 stands and the classification route proposes both Regime and Structure. |
| **R3** TND-Q50 | Confirmed, each with tests: the `TenderDepartmentsChanged` consumer (including `chain_seq`, which is ignored; `version` still decides), `outline_skeletons` and `fact_keys` (a pack without them still loads), `tender_restricted`, recipients. Not agreed: the wording "generation as our own workflow". The Worker Pool owns workflow orchestration and graphs; we expose generation capabilities through `rag.engine`. Subject to that correction, TND-Q50 may close. |
| **R4** erasure of a person's text | A gap: D-28 and OQ-127 are open and no erasure route exists for `instruction_refinements`. Proposed direction: an erasure operation keyed by the person's salted-hash identity that deletes their instruction-refinement rows and keeps non-personal artefacts. Final design stays with D-28. Retention figure is with Legal. |
| **R5** identity | API ServiceAccount: `llm-retrieval-generation`. Our manifests set no namespace and we cannot give a definitive one; assignment is Platform's (PL-11). Earlier notes said `tender-app`, which is yours; please disregard. The forwarder's identity is not specified in our manifests and needs Platform to confirm. |
| **LLM-2** (OQ-124) | Agreed. |
| **LLM-6** (OQ-126) | Accepted and built. `GET /api/v1/artefacts/{id}/versions/{no}` now returns `cited_document_versions` on each section's groundedness: `{document_id, document_version}`, de-duplicated, from the chunks the claims cite or are corrected to. No reverse lookup is needed. Additive. We have not found a "verification frame" in our contract; please say which message you mean so we carry the ids there too. |

Also noted: our LLD paragraph on the missing purge event is updated to `TenderPurged`.
