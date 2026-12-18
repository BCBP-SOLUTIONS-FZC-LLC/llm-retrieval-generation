-- `citation_map` (LLD §5.6, §5.7.8; Frontend LLM-FE-Q2): the provisional marker of each prompt
-- chunk (`c-NN`) and the chunk id it stood for, recorded when the section version is written so
-- a client can open a source from a marker, also on a replayed verdict. Ids only, no content.
-- Nullable: versions written before this migration, and callers that do not send one, have none.
-- The column is added once and never updated (ASV-1). Grants are table-level, so they cover it.
SET ROLE rag_owner;
ALTER TABLE artefact_section_versions
  ADD COLUMN IF NOT EXISTS citation_map jsonb;
RESET ROLE;
