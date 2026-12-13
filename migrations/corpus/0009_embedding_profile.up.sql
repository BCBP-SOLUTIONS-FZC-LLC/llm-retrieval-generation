-- The embedding profile is a real catalogue ref, never a placeholder (LLD §4.7.3 row 6, OQ-128).
-- 1. Every row that carries 'unspecified' (the reference seed row of 0005 and any tenant row a
--    development database holds) now names the interim profile.
-- 2. `ck_gen_profile_real` makes the database refuse 'unspecified' on any path that could write it.
-- 3. `platform_read`: a tenant session reads the PLATFORM sentinel's ACTIVE generation (SELECT only),
--    so the scope store and C-I2 know the reference collection's profile. Every tenant already reads
--    the reference collection itself; no other PLATFORM row (a generation still being built, a failed
--    one) becomes readable.
-- The value is the interim default of the shipped catalogue (`en-nomic-embed-text@1`, proposed).
BEGIN;
SET LOCAL ROLE rag_owner;
SELECT set_config('app.tenant_id', '00000000-0000-7000-8000-4c4c4d000003', true);

-- Every generation written before this migration carries 'unspecified' (C-I1 and RestrictTender wrote
-- it for each tenant's generation 1). FORCE row security applies to the owner too, so it is switched
-- off for this one statement and on again before the transaction ends (a failure rolls both back).
-- The profile given to those rows is the interim default of the shipped catalogue: the service was
-- never deployed (CHANGELOG), so these rows exist only in development databases. A database that
-- holds vectors built by another model must set the right ref before this runs.
-- The two bookkeeping triggers are off too: a backfill is not a change of the row, so record_version and
-- updated_at stay as they were (and the down restores the seed row exactly).
ALTER TABLE index_generations NO FORCE ROW LEVEL SECURITY;
ALTER TABLE index_generations DISABLE TRIGGER trg_bump_record_version;
ALTER TABLE index_generations DISABLE TRIGGER trg_touch_updated_at;
UPDATE index_generations
   SET embedding_profile = 'en-nomic-embed-text@1'
 WHERE embedding_profile = 'unspecified';
ALTER TABLE index_generations ENABLE TRIGGER trg_touch_updated_at;
ALTER TABLE index_generations ENABLE TRIGGER trg_bump_record_version;
ALTER TABLE index_generations FORCE ROW LEVEL SECURITY;

ALTER TABLE index_generations
  ADD CONSTRAINT ck_gen_profile_real CHECK (embedding_profile <> 'unspecified' AND embedding_profile <> '');

CREATE POLICY platform_read ON index_generations FOR SELECT
  USING (tenant_id = '00000000-0000-7000-8000-4c4c4d000003'::uuid AND status = 'active');
COMMIT;
