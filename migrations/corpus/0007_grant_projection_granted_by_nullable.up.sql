-- P-3 projection (LLD 4.7.2, CG-11): TAC-4 (iam-lld-tender-acl-service 8.4) answers who holds a
-- level and when it expires, never who granted it, so this service has no value for `granted_by`
-- and must not invent one (CG-2). The column is nullable; a projected row leaves it NULL.
SET ROLE rag_owner;
ALTER TABLE collection_grants ALTER COLUMN granted_by DROP NOT NULL;
-- Only a projection may lack a granter: any other source still records who granted (CG-2).
ALTER TABLE collection_grants
  ADD CONSTRAINT ck_grant_granter CHECK (granted_by IS NOT NULL OR source = 'iam_overlay');
RESET ROLE;
