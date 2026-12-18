SET ROLE rag_owner;
ALTER TABLE artefact_section_versions DROP COLUMN IF EXISTS citation_map;
RESET ROLE;
