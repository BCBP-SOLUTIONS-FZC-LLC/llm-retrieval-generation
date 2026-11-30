-- Removes exactly the two rows 0005 inserted, the generation first (it references the collection).
BEGIN;
SET LOCAL ROLE rag_owner;
SELECT set_config('app.tenant_id', '00000000-0000-7000-8000-4c4c4d000003', true);
DELETE FROM index_generations
 WHERE collection_id = '6ff0e42c-9ef0-56ce-b878-fc0c3be91314' AND generation = 1;
DELETE FROM collections WHERE id = '6ff0e42c-9ef0-56ce-b878-fc0c3be91314';
COMMIT;
