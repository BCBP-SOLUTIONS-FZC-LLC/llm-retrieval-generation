-- The reference collection and its generation 1 (LLD §4.11 "0005 seeds the rows that must exist
-- before the first request", COL-3, IG-3, COL-11). Nothing else creates it: C-I1 refuses to
-- (`COLLECTION_NOT_PROVISIONED`), so without this row a search against reference scope finds
-- nothing to read.
--
-- Rev 2.164. The id is UUIDv5(COLLECTION_NAMESPACE, "reference:{PLATFORM}:{REFERENCE}:false"), the
-- value `Collection.create` derives; tests/repository/test_reference_seed.py fails if the two
-- ever differ. Placement and the generation's profile names are the ones C-I1 writes for a
-- `reference` row (`derive_placement`, `UNSPECIFIED_PROFILE`): Ingestion's to confirm, not ours.
--
-- An explicit transaction, so it is atomic whichever way the runner sends the file: as one string
-- (its default) or split after every ';' (`x-multi-statement` in the DSN), where each chunk would
-- otherwise be its own transaction and a failure could leave the trigger switched off. The tenant
-- setting is LOCAL (RLS-6), the trigger switch is invisible to every other session (ALTER TABLE
-- holds its lock until commit), and a failure rolls all of it back, trigger included. Idempotent
-- on the primary keys, so a second run changes nothing.
BEGIN;
SET LOCAL ROLE rag_owner;

-- `tenant_write` admits only the bound tenant, and the row belongs to the PLATFORM sentinel.
SELECT set_config('app.tenant_id', '00000000-0000-7000-8000-4c4c4d000003', true);

INSERT INTO collections (
  id, tenant_id, type, tender_id, restricted, physical_collection, shard_key,
  active_index_generation, purge_epoch, status
) VALUES (
  '6ff0e42c-9ef0-56ce-b878-fc0c3be91314',
  '00000000-0000-7000-8000-4c4c4d000003',
  'reference',
  '00000000-0000-7000-8000-4c4c4d000002',
  false, 'reference', 'reference', 1, 0, 'active'
) ON CONFLICT (id) DO NOTHING;

-- IG-3: a generation is created `active` only by this service's roles (rag_app, rag_activity).
-- The migration runs as rag_owner, which is neither, so the guard is switched off for this one
-- insert and on again before the transaction ends.
ALTER TABLE index_generations DISABLE TRIGGER trg_generation_transition;
INSERT INTO index_generations (
  collection_id, generation, tenant_id, embedding_profile, chunker_version, status,
  registered_at, verified_at, activated_at
) VALUES (
  '6ff0e42c-9ef0-56ce-b878-fc0c3be91314', 1,
  '00000000-0000-7000-8000-4c4c4d000003',
  'unspecified', 'unspecified', 'active', now(), now(), now()
) ON CONFLICT (collection_id, generation) DO NOTHING;
ALTER TABLE index_generations ENABLE TRIGGER trg_generation_transition;
COMMIT;
