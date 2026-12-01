-- A trace of every retention policy and legal-hold change (LLD 4.7.4a, RP-5). P-6 appends one row,
-- in the transaction that writes the policy, so a rolled-back write leaves none. It lives in
-- llm_corpus, not in `artefact_audit_chain` (llm_generation, artefact-shaped): that table cannot
-- share P-6's transaction. A local trace, not the platform audit record, and it raises no event.
--
-- Append-only: rag_app holds SELECT and INSERT and nothing else (a policy change never rewrites its
-- past), and `reject_always` refuses UPDATE and DELETE for any role that gets the privilege. No
-- foreign key to `collections`: the history of a purged collection must not block, or be erased
-- by, the purge's DELETE; it carries ids and numbers only, no content. `changed_by` is the
-- caller's principal id.
SET ROLE rag_owner;

CREATE TABLE retention_policy_history (
  id                    uuid        PRIMARY KEY DEFAULT uuidv7(),
  tenant_id             uuid        NOT NULL,
  collection_id         uuid        NOT NULL,
  changed_by            uuid        NOT NULL,
  changed_at            timestamptz NOT NULL DEFAULT now(),
  previous_retain_days  int         CHECK (previous_retain_days > 0),  -- NULL on the first write
  previous_legal_hold   boolean,                                       -- NULL on the first write
  retain_days           int         NOT NULL CHECK (retain_days > 0),
  legal_hold            boolean     NOT NULL,
  record_version        bigint      NOT NULL CHECK (record_version > 0), -- the policy's new version
  CONSTRAINT ck_rph_previous CHECK ((previous_retain_days IS NULL) = (previous_legal_hold IS NULL))
);

CREATE INDEX ix_rph_collection ON retention_policy_history (tenant_id, collection_id, changed_at);

CREATE TRIGGER trg_rph_append_only BEFORE UPDATE OR DELETE ON retention_policy_history
  FOR EACH ROW EXECUTE FUNCTION reject_always();

ALTER TABLE retention_policy_history ENABLE ROW LEVEL SECURITY;
ALTER TABLE retention_policy_history FORCE ROW LEVEL SECURITY;
REVOKE ALL ON retention_policy_history FROM PUBLIC;
CREATE POLICY tenant_isolation ON retention_policy_history
  USING      (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
  WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);

-- 0000's default privileges give rag_app UPDATE on every new table: take it back. Nothing for
-- rag_activity or rag_sweeper (the Worker Pool and the sweeps never change a policy).
REVOKE UPDATE ON retention_policy_history FROM rag_app;
GRANT SELECT, INSERT ON retention_policy_history TO rag_app;

RESET ROLE;
