-- Rows with no granter are P-3 projections of IAM's TAC-4 answers (CG-11): a re-derivable cache,
-- never an authority (CG-2). They are deleted rather than given an invented granter. The delete
-- runs as rag_owner with FORCE ROW LEVEL SECURITY lifted for its duration, because under FORCE the
-- owner sees no row without a tenant and this must not depend on a superuser migration role.
SET ROLE rag_owner;
ALTER TABLE collection_grants NO FORCE ROW LEVEL SECURITY;
DELETE FROM collection_grants WHERE granted_by IS NULL AND source = 'iam_overlay';
ALTER TABLE collection_grants DROP CONSTRAINT ck_grant_granter;
ALTER TABLE collection_grants FORCE ROW LEVEL SECURITY;
ALTER TABLE collection_grants ALTER COLUMN granted_by SET NOT NULL;
RESET ROLE;
