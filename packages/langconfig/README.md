# langconfig

One normaliser for the lexical index and the lexical query. Standard library only.

- **Version in force:** `LANGCONFIG_VERSION = "1"`.
- **Built:** English (`en`). Steps, in this order: `nfkc`, `strip_invisible` (zero-width and control
  characters; tab and newline stay), `casefold`, `collapse_space`, `strip`. Text-search config: `simple`.
- **Not built:** Arabic. It is a data addition (an `ar` entry in `_CONFIGS`), but the folding rules
  are the owner's decision, so they are **waiting for the owner's word** (Ingestion's R1 asked for
  Arabic letter folding). Nothing is guessed. Language routing is not built either.
- The code lives once, in `src/langconfig` of this repository. This folder only builds it as its own
  distribution (`langconfig`); the service wheel ships the same code.

## The contract (Ingestion and its workers)

```python
import langconfig

lang = langconfig.primary_subtag(chunk_language)  # "en-GB" -> "en"
text = langconfig.normalise(chunk_text, lang, version)  # BEFORE you build tsv
# tsv = to_tsvector(langconfig.text_search_config(lang, version), text)
# store langconfig.LANGCONFIG_VERSION as the chunk's language_config_version
```

1. Normalise chunk text with `normalise(text, lang, version)` before building `tsv`.
2. Record `language_config_version` with the chunk (the version you used).
3. The query side calls the same function; R&G does it for every lexical query.
4. An unknown language or version raises `UnknownLanguage` or `UnknownVersion`. There is no silent
   fallback: decide what the chunk does (for example index it under a configured language and say so).
5. `normalise` is pure and idempotent. A changed step or a new `LANGCONFIG_VERSION` means chunks
   built under the old version must be re-indexed (a new index generation) before the query side moves.

Use `describe()` for log lines.

## Install and release

Tag from `main`: `git tag -a langconfig-v0.1.0 -m "langconfig 0.1.0"` (created: `langconfig-v0.1.0`). Consumers
pin the tag:

```
langconfig @ git+ssh://git@github.com/BCBP-SOLUTIONS-FZC-LLC/llm-retrieval-generation.git@langconfig-v0.1.0#subdirectory=packages/langconfig
```

(Not verified against a real tag yet.) Do not install it together with the service wheel in one
environment: both provide the module `langconfig`.
