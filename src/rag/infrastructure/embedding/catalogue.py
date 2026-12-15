"""``ProfileCatalogue`` over a versioned JSON file shipped in the package (interim, OQ-128)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from embedinstruct import SHIPPED_FILE, EmbeddingProfile, ProfileError, read_profiles

__all__ = ["SHIPPED_FILE", "JsonProfileCatalogue", "load_catalogue"]


class JsonProfileCatalogue:
    """Read once at startup; a bad file raises ``ProfileError`` and the service does not start."""

    def __init__(self, profiles: Mapping[str, EmbeddingProfile], default_ref: str) -> None:
        if default_ref not in profiles:
            raise ProfileError(f"EMBEDDING_PROFILE {default_ref!r} is not in the catalogue")
        self._by_ref = dict(profiles)
        self.default_ref = default_ref

    @classmethod
    def load(cls, default_ref: str, path: Path | None = None) -> JsonProfileCatalogue:
        """The profiles of ``path`` (default: the shipped file); ``default_ref`` must be in it."""
        return cls(read_profiles(path), default_ref)

    def get(self, ref: str) -> EmbeddingProfile | None:
        """The profile for ``ref``, or ``None`` where the catalogue has none."""
        return self._by_ref.get(ref)


def load_catalogue(settings: Any) -> JsonProfileCatalogue:
    """The catalogue named by ``EMBEDDING_PROFILES_PATH`` (default: the shipped file).

    Raises ``ProfileError`` at startup for a bad file or an ``EMBEDDING_PROFILE`` it does not hold.
    """
    path = Path(settings.embedding_profiles_path) if settings.embedding_profiles_path else None
    return JsonProfileCatalogue.load(settings.embedding_profile, path)
