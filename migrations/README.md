# Migrations

Two instances, two directories, two ledgers (LLD §4.11). No foreign key crosses them.

```
migrations/corpus/       llm_corpus      (collections, grants, index_generations, retention, tenant_lifecycle)
migrations/generation/   llm_generation  (artefacts, runs, retrieval record, verification, audit chain, ...)
```

Runner: `pgcommon.migrate.Runner`, files named `NNNN_name.up.sql` + `NNNN_name.down.sql`, ledger
`pgcommon_migrations` in each database. Every `.up.sql` has a `.down.sql` that reverses it. Run from the
init container / pre-deploy job, never from a replica's boot path:

    python -m rag.infrastructure.persistence.migrate     # eventcommon outbox (+ inbox on llm_generation), then both sets

DDL role: `CORPUS_MIGRATION_DATABASE_URL` / `GENERATION_MIGRATION_DATABASE_URL` (direct to Postgres,
not PgBouncer; the runner's advisory lock is session-scoped).

## Numbering

`0000` and `0001` are reserved to the foundation. Every later slice takes the next free number **per
instance** (`0002`, `0003`, ... in merge order, no gaps, never renumbered). Names carry the instance, e.g.
`0002_corpus_tables`, `0002_generation_artefact_tables`.

| No. | corpus | generation |
|---|---|---|
| `0000_roles` | roles, schema grants, default privileges | same |
| `0001_types_and_functions` | enums (§4.7 + `grant_level`), §4.8.2 functions | enums (§4.2 + `evidence_tier`, `grant_level`), `pgcrypto`, §4.8.2 functions |
| `0002_corpus_tables` | five tables, indexes, `reject_generation_transition`, `reject_purged_change`, triggers, RLS + FORCE (uniform + read/write pair), per-table grants | |
| `0002_generation_tables` | | 18 tables, cross-table FKs (ART-2/AS-3/ART-9 cycles deferrable), indexes, §4.8.2 triggers + audit-chain functions, RLS + FORCE, §4.1 grants. No outbox and no `processed_events`: both are eventcommon's (applied before the numbered sets) |
| `0003_corpus_events_sweeps` | outbox grants for `rag_app`; role `rag_sweeper` + column grants and `FOR SELECT` policies on `tenant_lifecycle`, `collections` | |
| `0003_generation_events_sweeps` | | outbox grants (`rag_app`: S/I/U/D, `rag_activity`: INSERT + sequence); `rag_sweeper` on `artefacts`, `generation_runs`, `retrieval_sets`, `graph_checkpoints`, `artefact_audit_chain` |
| `0004_tender_departments` | `tender_departments`: one row per Tender with Tender's version and the working and the shared department ids; RLS + FORCE; `rag_app` S/I/U/D, `rag_activity` S | |
| `0004_generation_workflows` | | `uq_run_workflow` (RUN-2: one run row per `workflow_id`), `idx_fc_section` |
| `0005_reference_seed` | the reference collection and its generation 1 (rev 2.164): one explicit transaction, `PLATFORM` tenant setting `LOCAL`, `trg_generation_transition` off for the one insert and on again; idempotent; the down removes exactly those two rows | |
| `0005_generation_schema_violation_reason` | | `run_failure_reason` gains `schema_violation` (R-4); the down rebuilds the type, a row holding the value reads `internal` |
| `0006_tenant_state_watermarks` | `tenant_state_watermarks` (rev 2.173): IAM's `changed_at` of the newest applied freeze or restore, one row per tenant; RLS + FORCE; `rag_app` S/I/U, no DELETE, nothing for `rag_activity`; left by a tenant purge | |
| `0006_generation_worker_pool_support` | | `run_failure_reason` gains `tenant_suspended` (the down rebuilds the type, a row holding the value reads `internal`); `generation_runs.suspended_at`; `rag_sweeper` reads `status` and `updated_at` of `generation_runs`; `rag_activity` may `DELETE` an `artefact_sections` row, and the trigger `reject_unsafe_section_delete` refuses any section that is not `pending` or that holds a version |
| `0007_audit_source_service_default` | | `artefact_audit_chain.source_service` defaults to `llm-retrieval-generation` (was `llm-rag-service`); the default only, rows already written keep their value; the down restores the old default |
| `0007_grant_projection_granted_by_nullable` | `collection_grants.granted_by` nullable for `source = 'iam_overlay'` rows (`ck_grant_granter`, rev 2.178); the down deletes the `iam_overlay` rows | |
| `0008_retention_policy_history` / `0008_run_regime_structure` | `retention_policy_history` (rev 2.179): append-only, RLS + FORCE, `rag_app` SELECT and INSERT only, no foreign key | `generation_runs.regime` and `structure`, nullable text (rev 2.178) |
| `0009_embedding_profile` / `0009_section_version_citation_map` | the reference seed row names `en-nomic-embed-text@1`; `ck_gen_profile_real` refuses `unspecified`; policy `platform_read` (SELECT only) lets a tenant session read the PLATFORM generations (rev 2.198, OQ-128); the down restores all three | `artefact_section_versions.citation_map` jsonb, nullable (rev 2.208, LLM-FE-Q2): `c-NN` to chunk id of the prompt, written once with the version (ASV-1), ids only; the down drops the column |
| `0010_retrieval_set_purge_epoch` | | `retrieval_set_purges.collection_id` and `purge_epoch`, nullable (rev 2.209, restore check (2)); the down drops both |

The LLD's phase split (§4.11: tables, then FKs, then triggers/RLS, then seed) is applied **per file**: a slice's
file creates its tables, then the foreign keys to tables that already exist, then triggers, indexes, RLS
(`ENABLE` + `FORCE` + policy) and grants. A foreign key to a table a later slice creates (the `artefacts` <->
`artefact_versions` <-> `generation_runs` cycle, `ART-2`, `AS-3`) is added by the later file with `ALTER TABLE`.
The corpus seed (reference collection + generation 1, `IG-3`, `COL-3`) is `0005_reference_seed`.

## Conventions for DDL migrations

* Open with `SET ROLE rag_owner;` and finish with `RESET ROLE;` so every object is owned by `rag_owner`
  (nothing logs in as it; `FORCE ROW LEVEL SECURITY` then binds the owner, §4.1, §4.8.1). `0000` grants
  `rag_owner` to the migration role.
* Primary keys default to `uuidv7()` (PostgreSQL 19, LD-54; 18 is the documented minimum for native `uuidv7()` and is not tested).
* Every table except the library's own (`processed_events`, the `outbox_*` tables) gets the uniform
  `tenant_isolation` policy (§4.8.1, RLS-1); `collections` / `collection_grants` the read/write pair.

## Deviations from the LLD text (and why)

* §4.1 puts the per-table `GRANT`s in `0000`. A `GRANT ... ON <table>` fails before the table exists, so
  `0000` carries roles, schema usage and `ALTER DEFAULT PRIVILEGES FOR ROLE rag_owner` (gives `rag_app`
  `SELECT, INSERT, UPDATE` on every future table). The remaining per-table grants (`rag_app` `DELETE` lists,
  `REVOKE ... ON graph_checkpoints`, all `rag_activity` grants, corpus `tenant_lifecycle`) are issued in the file that creates the table.
* Roles are cluster-global: `0000` creates them idempotently and its `.down.sql` revokes this database's
  grants but keeps the roles and the migration role's `rag_owner` membership (the other instance may share the cluster).
* The `outbox_events` / `outbox_dead_letters` grants for `rag_app` / `rag_activity` are in `0003`, which
  therefore needs `eventcommon.outbox.apply_schema` to have run first: `migrate_all` applies the outbox
  **before** the numbered sets. The library's tables belong to the migration role, not `rag_owner`, so those
  grants are issued outside `SET ROLE rag_owner` (under it they would only warn and grant nothing).
* `0003` adds the NOLOGIN role `rag_sweeper`, the only way to ask "which tenants have work" (no role is
  `BYPASSRLS`): `SELECT` on filter columns only, one `FOR SELECT TO rag_sweeper USING (true)` policy per
  table, no write. The platform creates the sweep enumeration logins as members of it.
* `0002_corpus_tables` adds `collections.migration_id uuid` (nullable, set on a promotion target). The LLD
  (§5.7.16) defers it to Phase 2, but C-I8's `409 MIGRATION_MISMATCH` has nothing to compare against without it.
* The corpus seed (reference collection + generation 1, rev 2.164) is `0005_reference_seed`.
  `reject_generation_transition` admits an `active` INSERT only from `rag_app` / `rag_activity`, and the migration runs as
  `rag_owner`, which is neither. The file therefore switches that one trigger off for the single `INSERT` and on again; the file is an explicit `BEGIN` … `COMMIT`, atomic whether the runner sends it whole or split after every `;` (the trigger switch holds an `ACCESS EXCLUSIVE` lock until
  commit, so no other session sees it off, and a failure rolls it back). A test checks the trigger is enabled afterwards and still
  refuses an outsider. Chosen over granting `rag_app` to `rag_owner` (a standing change to who may write generations).
* The outbox schema (`eventcommon.apply_schema`) is applied to `llm_corpus` as well as `llm_generation`: corpus
  events (`IndexGenerationActivated`, `Collection*`) are enqueued on the connection of the `llm_corpus` transaction
  that changes the state (EVT-8, OBX-1), and one transaction cannot span both databases. One relay per table
  publishes through one routing publisher (`infrastructure/events/relay.py`); the grants are in `0003`.
* `0002_generation_tables`: `audit_chain_append()` hashes with built-in `sha256()` (no pgcrypto call), the
  append-only tables (`retrieval_sets`, `retrieval_set_chunks`, `retrieval_set_purges`,
  `artefact_section_versions`, `artefact_version_sections`) use `reject_always` on UPDATE because
  `reject_update_except()` called with no arguments never raises (empty `TG_ARGV` is NULL in plpgsql), and
  `idx_rs_tender` is added for the tender-purge delete by `tender_id`.
