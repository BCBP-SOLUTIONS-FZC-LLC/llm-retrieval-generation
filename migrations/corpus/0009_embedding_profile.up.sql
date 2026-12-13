-- The embedding profile is a real catalogue ref, never a placeholder (LLD §4.7.3 row 6, OQ-128).
-- 1. The reference seed row of 0005 carried 'unspecified'; it now names the interim profile.
-- 2. `ck_gen_profile_real` makes the database refuse 'unspecified' on any path that could write it.
-- 3. `platform_read`: a tenant session reads the PLATFORM sentinel's generations (SELECT only), so
--    the scope store and C-I2 know the reference collection's profile. Every tenant already reads
--    the reference collection itself; nothing else of the PLATFORM tenant becomes readable.
-- The value is the interim default of the shipped catalogue (`en-nomic-embed-text@1`, proposed).
BEGIN;
SET LOCAL ROLE rag_owner;
SELECT set_config('app.tenant_id', '00000000-0000-7000-8000-4c4c4d000003', true);

UPDATE index_generations
   SET embedding_profile = 'en-nomic-embed-text@1'
 WHERE tenant_id = '00000000-0000-7000-8000-4c4c4d000003' AND embedding_profile = 'unspecified';

ALTER TABLE index_generations
  ADD CONSTRAINT ck_gen_profile_real CHECK (embedding_profile <> 'unspecified' AND embedding_profile <> '');

CREATE POLICY platform_read ON index_generations FOR SELECT
  USING (tenant_id = '00000000-0000-7000-8000-4c4c4d000003'::uuid);
COMMIT;
