-- `regime` and `structure` (LLD §5.7.19, LD-83): two values the Tender Service sends on R-3, R-4,
-- W-1 and W-6. Recorded on the run exactly as sent and never interpreted (API-4). Nullable: a
-- request that names neither leaves both NULL. Grants are table-level, so they already cover these.
SET ROLE rag_owner;
ALTER TABLE generation_runs
  ADD COLUMN IF NOT EXISTS regime    text,
  ADD COLUMN IF NOT EXISTS structure text;
RESET ROLE;
