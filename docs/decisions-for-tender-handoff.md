# Decisions needed from the Tender handoff of 3 December 2026

Prepared 3 December 2026 for the decision-maker. Sources: `Tender/tender-to-rg-handoff.md`, Tender HLD v0.15 (`Tender/tender-hld-docs/tender-service-hld.md`), LLM HLD v0.31, our LLD rev 2.184 and the code on `main` plus PR #32.

> **Update, later on 3 December 2026.** Tender's handoff was revised after this was written. **R1 and R2 are now settled** in the direction recommended here (R1: the LLM subsystem owns the configuration; R2: option D, no classification route). **R4** is answered by Tender as open and narrowed (TND-Q65: Legal, IAM). **R5** is answered in part (`tender-app` withdrawn; TND-Q66 with Platform). Done in LLD rev 2.185: OQ-123, OQ-124 and OQ-126 closed, alert-rule namespace removed, IAM notes marked unverified. **Still yours:** amend LLM HLD v0.31 §6.4 and §9.3 and tell Ingestion (R1); Legal's three answers and an IAM event (R4); the Platform owner for the namespace (R5). The sections below are kept as the reasoning.

Four decisions are open. Each section gives the facts, the options, a recommendation, what the answer changes, and the exact line to send Tender once decided. Nothing here has been sent.

| # | Decision | Who decides | Blocks | Urgency |
|---|---|---|---|---|
| R1 | Who owns language configuration | R&G technical lead (with Ingestion) | Tender TND-D42 alignment, TND-Q50 | Medium |
| R2 | Who proposes Regime and Structure | You (a product call, plus Tender's agreement) | TND-D118; possibly a new route | **High: our records conflict** |
| R4 | How one person's stored text is erased | You, with Legal | Tender §15.3 | Medium (legal clock unknown) |
| R5 | Namespace of the API and forwarder | Platform | Domain Profile Service admission; the stream gateway; IAM and Entitlements admission | **High: may already be wrong** |

---

## R1. Language configuration: who owns it

### What Tender asks
Confirm or object: the language configuration (analyzers, translation behaviour, language routing, model-selection preferences, per language) is owned, authored, stored and served by "the generation subsystem". The Domain Profile Service serves only Language Pack content and does not hold or proxy the configuration (Tender TND-D42, TND-Q29; Tender HLD around lines 3118 to 3128 and 5873).

### What the documents say
- **Tender:** its Language Pack is *Domain-owned*. It holds business terminology, clause wording, formatting conventions and presentation preferences. Language configuration is a separate thing, owned by the LLM subsystem.
- **LLM HLD v0.31 §9.3:** the Language Pack has five elements, **including** the lexical analyzer configuration and the preferred model profiles per task class. §6.4 adds that adding a language is "a Language Pack containing normalisation rules, an analyzer configuration, a translation configuration, and Model Profile preferences". So our HLD puts analyzers, translation and model preferences **inside** the Language Pack.
- **Our code:** what we consume from Tender is `LanguagePack(language, version, terminology)` only (`src/rag/domain/packs/profile.py:125`). We read no analyzer or routing data from Tender.
- **Our LLD:** rev 2.158 leaves ownership to the technical lead.

### The real issue
The two documents use "Language Pack" for **different things**. Tender's is terminology and formatting. Ours is five elements, three of which Tender says it does not hold. They do not disagree about *who holds the configuration* so much as about *what the word means*. The configuration is consumed by Ingestion (analyzers, normalisation, indexing), the Model Gateway (model preferences) and us (query planning). It is not mainly ours.

### Options
| Option | Meaning | Cost |
|---|---|---|
| A. Accept Tender's position | The LLM subsystem owns the configuration. Tender's Language Pack stays terminology only. | We amend LLM HLD §6.4 and §9.3 to say the configuration is LLM-owned and split it from Tender's pack. Ingestion's LLD (separate author) must agree: it is the main consumer. |
| B. Keep our HLD | The configuration travels in the Language Pack served by the Domain Profile Service. | Contradicts TND-D42; Tender must change HLD v0.15 and its Domain Profile Service must hold language config. |
| C. A and name the owner | As A, but also say which deployable authors and serves it. | Needs a decision we have not made: Ingestion, a config store here, or the Gateway. |

### Recommendation
**Option A, then C before Tender asks.** Tender's position matches where the consumers are (Ingestion and the Gateway), and our own code already consumes only terminology. Two cautions the earlier recommendation under-weighted:
1. "Generation subsystem" in Tender's text means the whole LLM subsystem, not R&G. We cannot confirm for Ingestion. Say "the LLM subsystem" and name R&G's own part only.
2. Accepting means editing our HLD, which is authoritative over our LLD where they disagree. That is a change to a signed document, not a reply.

### Reply if A is chosen
> The LLM subsystem owns the language configuration (analyzers, translation behaviour, language routing and model-selection preferences). Tender's Language Pack carries terminology and presentation only. Ingestion consumes most of this configuration; we are raising it with them and will name the authoring deployable separately. Our HLD §6.4 and §9.3 will be amended to split the two.

### Open follow-ups
Tell Ingestion; amend LLM HLD v0.31 §6.4 and §9.3; update LLD rev 2.158's note.

---

## R2. Who proposes Regime and Structure

### What Tender asks
Point to Tender's answer to LLM-1 that we recorded as "option D". If it cannot be found, Tender's TND-D118 stands: the retrieval side proposes Regime and Structure, a Tender Admin confirms or corrects.

### What the evidence shows
- Our LLD OQ-123 says "RESOLVED (rev 2.174 — answered by Tender)" and `docs/reply-to-tender-llm-generation-and-retrieval.md:32` says "Answered by Tender: Regime and Structure are set by a person, with the Key Tender Information suggestion only. That is option D."
- **Both are our own text.** The original note from Tender is not in this repository, and I found no copy under `Tender/` or `LLM/`. I cannot show where the answer came from.
- Tender's v0.15 HLD still records the opposite as **Settled** (TND-D118: retrieval proposes, an admin confirms).
- So the record is: we wrote down an answer nobody on Tender's side can find, and their signed-off HLD says something else.

### The conflict inside our own design
Our HLD D-38 and §5.7.19 say Tender **sends** `regime` and `structure`, and we record them and **never classify them** (GEN-9). Tender's D-118 asks us to **classify** them. These cannot both be true. Today we have no classification route.

### Options
| Option | Meaning | Cost |
|---|---|---|
| A. TND-D118 stands | We offer a route that proposes Regime and Structure from the package. | New route (a new id; never a retired one), a model call, a contract with Tender, tests, LLD sections, a change to D-38 and GEN-9. Real work. |
| B. Option D is true | A person sets them; the Key Tender Information only suggests. | Tender must edit v0.15 (it said it would, once it sees the answer). We build nothing. |
| C. Ask Tender to decide | We say we cannot source the answer and ask them to choose. | Costs nothing; but leaves it open. |

### Recommendation
**C now, with A as the default.** We cannot prove option D, so we should not rely on it. Send the honest statement below. If Tender confirms option D in writing, close OQ-123 properly; if not, accept TND-D118 and plan the route. Do **not** build the route speculatively: it is the one choice here that is expensive to undo.

Also correct our records: reopen OQ-123 and reword rev 2.174's "Answered by Tender" to "recorded as answered; source not found".

### Reply
> We recorded option D from your answer to LLM-1 but cannot locate the original, so we withdraw it as evidence. TND-D118 stands unless you confirm option D in writing. If it stands, we will need a classification route; we have not built one, and our HLD D-38 (Tender supplies Regime and Structure; we never classify) would change.

---

## R4. Erasing one person's stored text

### What Tender asks
Tender §15.3 expects an individual erasure request to reach live derived copies on our side. We have no route. Their question: how is one person's instruction text erased, or when will D-28 settle it?

### What we store about a person
| Where | What | Personal? | Notes |
|---|---|---|---|
| `instruction_refinements` | `original_instruction`, `refined_instruction`, `principal_hash` | Text may name people; hash is a pseudonym | Excluded from the ordinary retention sweep until Legal sets a figure (OQ-20). Deleted on `TenderPurged` only where reachable by version, section or conflict. |
| `query_refinements` | `original_query`, `refined_query`, `principal_hash` | Same | Same sweep exclusion. |
| `artefact_versions.instruction` | The instruction text, **in clear, no hash** | Yes | Part of the artefact. Not mentioned in OQ-127. |
| `generation_runs.run_input` (A-5) | The instruction, per OQ-127 | Yes | NULL on synchronous runs. |
| `generation_runs.principal_id`, `artefacts.created_by` | The user id in clear | Yes (identifier) | Needed for idempotency and scope. |
| `artefact_audit_chain` | Identifiers, types, hashes, dates | Low | **Kept 7 years; no role may delete** (AC-1). |

OQ-127 and §21.1 name only the refinement tables. **The same text also sits in `artefact_versions.instruction` and `run_input`**, so deleting refinement rows alone would not erase the person's text.

### How the hash behaves
`principal_hash` is `sha256("{tenant}:{principal}")` while `PRINCIPAL_HASH_SALT` is empty, otherwise HMAC-SHA256 keyed by the salt. Consequences:
- We can find a person's refinement rows **only if we still hold the salt they were written under.** Changing the salt (rev 2.178 says new rows then no longer share a cohort) makes older rows unfindable by hash.
- Rows written with an empty salt are findable by anyone who knows the user id and tenant.
- Neither table has an index on `principal_hash`, so erasure by hash is a scan.

### What triggers it
We already consume `MembershipRevoked` (`user_id`, `tenant_id`, from IAM). It means "membership removed", not "erase this person", and it fires on ordinary departures. Using it for erasure would over-delete or under-delete. We know of **no event** that says "erase this person". Tender's request would need a defined trigger: an IAM event, a Tender call, or an internal admin route.

### The two real tensions
1. **Erasure against the golden set.** OQ-20 keeps refinement rows for a year or more because they are the only planned source for evaluation sets D-23 and D-26. Erasing a person's rows removes some of that data. Anonymising (null the text, keep the hash and outcome) preserves counts but destroys the text the golden set needs.
2. **Erasure against artefacts.** Whether a generated artefact falls inside the erasure boundary is, per §21.1, "a legal reading as much as a technical one". Deleting `artefact_versions.instruction` alters a record the audit chain hashes.

### Options
| Option | Meaning | Cost |
|---|---|---|
| A. Refinement tables only | New operation deletes `instruction_refinements` and `query_refinements` rows by `principal_hash`. | Small. Leaves `instruction` and `run_input` text. Not what §15.3 asks for. |
| B. Tender's proposed shape (draft reply) | Erase by salted-hash identity; keep non-personal artefacts. | Medium. Needs the artefact and run-input text decision too, or it is A in disguise. |
| C. Full person erasure | Refinements, `artefact_versions.instruction`, `run_input`, with the audit chain untouched. | Largest. Needs Legal's answer on artefacts and the audit chain, a trigger, and an index. |
| D. Defer to D-28 | Say it is open, with the table above. | Nothing now. Tender's §15.3 stays unmet; they have said so. |

### Recommendation
**D now, aimed at C.** Do not send a design that erases only the refinement tables (A or B as drafted), because it would imply compliance while `artefact_versions.instruction` and `run_input` still hold the text. The draft reply currently says "erase `instruction_refinements` rows and keep non-personal artefacts"; **I recommend replacing it** with the honest scope below. Before building anything, get from Legal: (a) is an artefact inside the boundary, (b) may the audit chain keep hashes of erased text, (c) the retention figure for OQ-20.

### Reply
> No erasure route exists. A person's instruction text sits in four places on our side: `instruction_refinements`, `query_refinements`, the artefact version's instruction, and the run input for a long-form run. A route would need a trigger we do not have (no event says "erase this person"; `MembershipRevoked` means a departure) and Legal's answer on artefacts and the 7-year audit chain. D-28 remains open; we will give a date once Legal answers.

### Needed before building
Legal's three answers above; a trigger decision; an index on `principal_hash` if option A or B is chosen; a decision on the golden set (OQ-20).

---

## R5. Namespace of the API and the forwarder

### What Tender asks
The ServiceAccount and namespace of our API and our progress forwarder, so the Domain Profile Service can admit us (§19.8 step 5) and the stream gateway can admit the forwarder.

### Facts
- **ServiceAccount:** `llm-retrieval-generation` (`deploy/helm/values.yaml:17`). The API pods, migration Job and every sweep CronJob share it.
- **Namespace:** the chart sets none. It is whatever the install chooses.
- **The forwarder** (`src/usage_feed/`, LD-117) is not in this chart, and no manifest in this repo names its identity. Note that Tender's "progress forwarder" (LD-110, posts to the stream gateway) is **planned, not built**; `src/usage_feed/` is the usage feed. They may not be the same process. The handoff conflates them; confirm which Tender means.
- Everywhere else says `tender-app`, which Tender says is *its* namespace.

### Where `tender-app` is written down
| File | Effect if the real namespace differs |
|---|---|
| `docs/iam-gaps-and-status.md:15,18`, `docs/reply-to-iam-gaps-response.md:26,29` | **We told IAM our Istio principal is `cluster.local/ns/tender-app/sa/llm-retrieval-generation`.** If IAM admitted that, calls from a different namespace get refused. |
| LLD OQ-118 and rev 2.161 | Entitlements admits pods in `tender-app` with label `app.kubernetes.io/name: llm-retrieval-generation`. Same failure. |
| `deploy/prometheus/llm-alerts.rules.yaml:115,160-174` and `tests/alerts.test.yaml` | Alerts filter on `namespace="tender-app"`. In another namespace they **silently never fire**. |
| `deploy/helm/values.yaml:94` and `:98` | Comments; harmless. |
| LLD §18 | Already corrected in rev 2.184. |

### Why it matters
This is the only item with an operational failure mode that may **already exist**: if the real deployment is not in `tender-app`, then IAM and Entitlements admission and our alerts are already wrong. Nobody has verified. OQ-118 notes there is no infrastructure owner to ask.

### Options
| Option | Meaning |
|---|---|
| A. Wait for Platform | Reply as drafted; fix the references when Platform assigns the namespace. |
| B. Make the references robust now | Alerts match on cronjob name without a namespace (or on a templated value). The IAM docs say "namespace to be confirmed". |
| C. Ask Platform and tell IAM and Entitlements now | Platform names the namespace and the forwarder identity; we correct all four places in one change. |

### Recommendation
**C, with B for the alerts.** The alert change is ours and cheap, and removes a silent failure whatever Platform says. Then send IAM and Entitlements a short correction saying the namespace in their earlier note is unconfirmed. Finding out who at Platform owns this is the real blocker; the repo cannot answer it.

### Reply (as drafted, with the forwarder clarification)
> API ServiceAccount: `llm-retrieval-generation`. The namespace is not fixed by our manifests and is Platform's to assign (PL-11); please disregard `tender-app`. Our progress forwarder is planned, not built, so it has no identity yet. The usage feed is a separate process; tell us if that is the one you mean.

---

## Summary of what changes in documents once you decide

| Decision | Documents |
|---|---|
| R1 = A | LLM HLD v0.31 §6.4 and §9.3; LLD rev 2.158 note; message to Ingestion |
| R2 = C | Reopen OQ-123; reword LLD rev 2.174 and `docs/reply-to-tender-llm-generation-and-retrieval.md:32` |
| R4 = D | LLD OQ-127 and §21.1 (add the four stores); D-28 |
| R5 = C | LLD §18 (done); alert rules and tests; two IAM docs; correction to IAM and Entitlements |

## Corrections to the draft reply
`docs/reply-to-tender-handoff-3-dec.md` needs three changes before it is sent: the R4 row (replace the proposed design with the honest scope above), the R2 row (say we withdraw option D as evidence), and the R5 row (the forwarder point). The R3 and LLM-6 rows stand.
