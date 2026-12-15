"""``embedinstruct``: the embedding profile record and its catalogue (LLD §4.7.3, §5.7.16a, OQ-128).

One source for how a language is embedded: the model it expects, the vector size, the instruction
prefixes (``search_query: ``, ``search_document: ``), the token limit and the tokenizer. Retrieval &
Generation and Ingestion both read it from here, so the two never hold copies that drift. Standard
library only.

A generation is bound to one profile by ``index_generations.embedding_profile``, which holds the
profile's ``ref`` (``"<profile_id>@<version>"``). Documents and queries must be embedded the same
way, so the query side reads the profile of each collection's active generation.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

EMBEDINSTRUCT_VERSION = "0.1.0"
SHIPPED_FILE = Path(__file__).with_name("embedding-profiles.json")
"""The catalogue file shipped in this package (interim, OQ-128)."""

INSTRUCTION_MODES = frozenset({"prepend", "native"})
"""``prepend``: the instruction text goes in front of the input. ``native``: the model takes the
instruction by itself, so nothing is added."""
STATUSES = frozenset({"proposed", "decided"})


class ProfileError(ValueError):
    """A profile record, or the catalogue file, is not valid."""


@dataclass(frozen=True, slots=True)
class EmbeddingProfile:
    """One catalogue record. Frozen: a changed value is a new ``version``."""

    profile_id: str
    version: int
    language: str
    expected_model: str
    dimension: int
    distance: str
    normalised: bool
    max_input_tokens: int
    truncation: str
    query_instruction: str
    document_instruction: str
    instruction_mode: str
    status: str = "proposed"
    model_digest: str | None = None
    """The model's content digest where a real source gives one (OQ-128). The backend's own value
    (Ollama's ``/api/tags`` digest today), not the Gateway's: its reply carries the model name
    only. ``None`` means no source yet; the C-I4 fingerprint check that would compare it is not
    built (LLD §4.7.3)."""
    tokenizer: str | None = None
    """The tokenizer family the model reads input with, so a caller can count tokens before sending
    (OQ-18; the Gateway's ``/tokenize`` answers 404 for ``embed``). From the backend's own metadata
    (Ollama's ``tokenizer.ggml.model``), which names the family only: the vocabulary revision is
    not in that source. ``None`` means no source yet."""

    def __post_init__(self) -> None:
        """Refuse a record that cannot work; the catalogue load fails loudly on it."""
        if not self.profile_id or "@" in self.profile_id:
            raise ProfileError(f"profile_id {self.profile_id!r} must be non-empty and have no '@'")
        if self.version < 1:
            raise ProfileError(f"{self.profile_id}: version must be 1 or more")
        if not self.expected_model:
            raise ProfileError(f"{self.ref}: expected_model is empty")
        if self.dimension < 1 or self.max_input_tokens < 1:
            raise ProfileError(f"{self.ref}: dimension and max_input_tokens must be positive")
        if self.instruction_mode not in INSTRUCTION_MODES:
            raise ProfileError(f"{self.ref}: instruction_mode {self.instruction_mode!r} is invalid")
        if self.status not in STATUSES:
            raise ProfileError(f"{self.ref}: status {self.status!r} is invalid")
        if self.model_digest is not None and not self.model_digest.strip():
            raise ProfileError(f"{self.ref}: model_digest is empty (leave it out for none)")
        if self.tokenizer is not None and not self.tokenizer.strip():
            raise ProfileError(f"{self.ref}: tokenizer is empty (leave it out for none)")

    @property
    def ref(self) -> str:
        """The value stored in ``index_generations.embedding_profile``."""
        return f"{self.profile_id}@{self.version}"

    def query_text(self, text: str) -> str:
        """The text to embed for a search query (``native`` adds nothing)."""
        if self.instruction_mode == "prepend":
            return f"{self.query_instruction}{text}"
        return text


def read_profiles(path: Path | None = None) -> Mapping[str, EmbeddingProfile]:
    """The profiles of ``path`` (default: the shipped file), keyed by ``ref``.

    Raises ``ProfileError`` for an unreadable file, a bad record, a duplicate ``ref`` or no profile.
    Unknown keys in a record are refused, so a typo cannot pass silently.
    """
    file = path or SHIPPED_FILE
    try:
        doc: Any = json.loads(file.read_text(encoding="utf-8"))
        parsed = [EmbeddingProfile(**r) for r in doc["profiles"]]
    except (OSError, ValueError, KeyError, TypeError) as exc:  # ProfileError is a ValueError
        raise ProfileError(f"embedding profile file {file}: {exc}") from exc
    by_ref: dict[str, EmbeddingProfile] = {}
    for p in parsed:
        if p.ref in by_ref:
            raise ProfileError(f"embedding profile file {file}: duplicate {p.ref}")
        by_ref[p.ref] = p
    if not by_ref:
        raise ProfileError(f"embedding profile file {file}: no profiles")
    return by_ref
