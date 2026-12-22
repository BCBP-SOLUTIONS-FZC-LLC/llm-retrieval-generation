-- `collection_id` and `purge_epoch` on `retrieval_set_purges` (LLD §18.9, restore check (2)): the
-- collection a purge marker belongs to and the `collections.purge_epoch` value the bump returned
-- just before the marker was written (§13.4 TX-1, then TX-2). After a restore, the corpus
-- database must not be behind a marker written here: `purge_epoch >= max(marker epoch)` per
-- collection. Ids and numbers only, no content.
-- Nullable: markers written before this migration, and the unused `RecordDocumentPurge` path, have
-- neither, and the check reports them and does not guess. Added once, never updated (RSP-1; the
-- immutability trigger fires on UPDATE only). Grants are table-level, so they cover both columns.
SET ROLE rag_owner;
ALTER TABLE retrieval_set_purges
  ADD COLUMN IF NOT EXISTS collection_id uuid,
  ADD COLUMN IF NOT EXISTS purge_epoch bigint;
RESET ROLE;
