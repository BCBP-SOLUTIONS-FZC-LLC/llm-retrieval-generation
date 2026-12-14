BEGIN;
SET LOCAL ROLE rag_owner;
SELECT set_config('app.tenant_id', '00000000-0000-7000-8000-4c4c4d000003', true);
DROP POLICY platform_read ON index_generations;
ALTER TABLE index_generations DROP CONSTRAINT ck_gen_profile_real;
-- Put the reference seed row back as 0005 wrote it. The two triggers are switched off for this one
-- statement (so record_version and updated_at stay as they were) and on again before the commit.
-- Rows 0009 backfilled for tenants are NOT reverted (they cannot be told from rows written later
-- with the interim ref); they keep a real ref, which the older code reads as plain text.
ALTER TABLE index_generations DISABLE TRIGGER trg_bump_record_version;
ALTER TABLE index_generations DISABLE TRIGGER trg_touch_updated_at;
UPDATE index_generations
   SET embedding_profile = 'unspecified'
 WHERE collection_id = '6ff0e42c-9ef0-56ce-b878-fc0c3be91314' AND generation = 1
   AND embedding_profile = 'en-nomic-embed-text@1';
ALTER TABLE index_generations ENABLE TRIGGER trg_touch_updated_at;
ALTER TABLE index_generations ENABLE TRIGGER trg_bump_record_version;
COMMIT;
