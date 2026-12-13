BEGIN;
SET LOCAL ROLE rag_owner;
SELECT set_config('app.tenant_id', '00000000-0000-7000-8000-4c4c4d000003', true);
DROP POLICY platform_read ON index_generations;
ALTER TABLE index_generations DROP CONSTRAINT ck_gen_profile_real;
UPDATE index_generations
   SET embedding_profile = 'unspecified'
 WHERE tenant_id = '00000000-0000-7000-8000-4c4c4d000003' AND embedding_profile = 'en-nomic-embed-text@1';
COMMIT;
