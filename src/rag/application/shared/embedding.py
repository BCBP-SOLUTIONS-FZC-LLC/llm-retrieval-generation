"""The embedding-profile catalogue port (interim values from a file, OQ-128)."""

from __future__ import annotations

from typing import Protocol

from rag.domain.shared.embedding_profile import EmbeddingProfile


class ProfileCatalogue(Protocol):
    """Which embedding profiles exist. ``default_ref`` names the one NEW generations get."""

    default_ref: str

    def get(self, ref: str) -> EmbeddingProfile | None:
        """The profile for ``ref``, or ``None``: an unknown ref is never guessed."""
        ...
