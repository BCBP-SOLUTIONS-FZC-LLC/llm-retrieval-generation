# corpusscope

Scope resolution (`ScopeResolver`, `ScopeToken`) and the scoped Qdrant reader (`QdrantScopedReader`).
It is the one place that decides which collections a caller may read, and the only importer of
`qdrant_client` (DEP-1).

The code is in `src/rag/corpusscope` of `llm-retrieval-generation`; this folder only packages it,
the same way `packages/langconfig` does. It imports nothing from `rag`: every internal import is
relative, so `import corpusscope` and `import rag.corpusscope` are the same code.

Release tags: `corpusscope-v0.1.0` (tagged), `corpusscope-v0.1.1` (adds `py.typed`, so a consumer's type checker reads the annotations; the tag follows the merge of the pull request that adds it)
on `main`. Install from the tag with `#subdirectory=packages/corpusscope`.
