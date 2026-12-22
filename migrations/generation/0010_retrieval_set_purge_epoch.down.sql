SET ROLE rag_owner;
ALTER TABLE retrieval_set_purges
  DROP COLUMN IF EXISTS purge_epoch,
  DROP COLUMN IF EXISTS collection_id;
RESET ROLE;
