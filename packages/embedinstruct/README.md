# embedinstruct

The one source for how a language is embedded. Standard library only; it imports without `rag`.

- **Record:** `EmbeddingProfile` (frozen): `profile_id`, `version`, `language`, `expected_model`, `dimension`,
  `distance`, `normalised`, `max_input_tokens`, `truncation`, `query_instruction`, `document_instruction`,
  `instruction_mode` (`prepend` or `native`), `status` (`proposed` or `decided`), and optional `model_digest` and
  `tokenizer`. `ref` is `"<profile_id>@<version>"`. `query_text(text)` adds the query instruction.
- **Catalogue:** `embedding-profiles.json`, shipped in the package. `read_profiles(path=None)` returns
  `{ref: EmbeddingProfile}` and raises `ProfileError` for a bad file, a duplicate `ref`, an unknown key or no profile.
  `SHIPPED_FILE` is the path of the shipped file.
- **Values today:** one LOCAL profile, `en-nomic-embed-text@1`, status `proposed`. The production profile
  waits for the HLD D-5 evaluation. The values are the catalogue's, not this package's.
- The code lives once, in `src/embedinstruct` of this repository. This folder only builds it as its own
  distribution (`embedinstruct`); the service wheel ships the same code.

```python
from embedinstruct import read_profiles

profile = read_profiles()["en-nomic-embed-text@1"]
text = profile.query_text("payment terms")  # "search_query: payment terms"
# a document chunk is embedded as f"{profile.document_instruction}{chunk}" when instruction_mode is "prepend"
```

Pin it from the tag `embedinstruct-vX.Y.Z` with `#subdirectory=packages/embedinstruct`.
