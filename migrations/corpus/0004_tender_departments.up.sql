-- The departments of a Tender (TenderDepartmentsChanged, LLD rev 2.160). Tender states the full list
-- of departments that work on a Tender or have it shared read-only (a shared department searches
-- and acts on nothing, Tender HLD v0.14 §6.3), with a version that grows with
-- every change; the ordinary-Tender authorization path reads it (COL-6, CG-1). It is its own table,
-- not a column of `collections`: the event can arrive before the collection exists (C-I1 creates it
-- when the first document comes), and one writer keeps it free of any race with that creation.
-- `collections.owning_departments` stays as the answer for a Tender with no row here.
SET ROLE rag_owner;

CREATE TABLE tender_departments (
  tenant_id      uuid        NOT NULL,
  tender_id      uuid        NOT NULL,
  version        bigint      NOT NULL CHECK (version > 0),
  department_ids uuid[]      NOT NULL DEFAULT '{}',   -- the departments working on the Tender
  shared_department_ids uuid[] NOT NULL DEFAULT '{}', -- shared with it read-only; never also in department_ids
  updated_at     timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, tender_id)
);

ALTER TABLE tender_departments ENABLE ROW LEVEL SECURITY;
ALTER TABLE tender_departments FORCE ROW LEVEL SECURITY;
REVOKE ALL ON tender_departments FROM PUBLIC;
CREATE POLICY tenant_isolation ON tender_departments
  USING      (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
  WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);

-- rag_app writes (the consumer) and deletes (a Tender purge, phase two of a tenant purge).
GRANT SELECT, INSERT, UPDATE, DELETE ON tender_departments TO rag_app;
-- rag_activity reads: the engine's scope re-resolution runs the same store query as the API.
GRANT SELECT ON tender_departments TO rag_activity;

RESET ROLE;
