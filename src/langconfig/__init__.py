"""The shared lexical normaliser (LLD §5.7.16a row 5, Ingestion R1).

One function, ``normalise(text, language, version)``, is called IDENTICALLY by the index side (chunk
text before ``tsv`` is built) and the query side (the lexical query), so both fold text the same
way. Standard library only, so any deployable can import it.

The configuration is DATA (``_CONFIGS``): per version, per language, an ordered list of step names
and the Postgres text-search configuration name of the lexical index. A new language is a new
entry, not a new branch. Only English is built; Arabic waits for the owner's word (README).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

LANGCONFIG_VERSION = "1"
"""The version in force. Stored with every chunk (``language_config_version``) and in cache keys."""

__all__ = [
    "LANGCONFIG_VERSION",
    "LangConfigError",
    "UnknownLanguage",
    "UnknownVersion",
    "describe",
    "languages",
    "normalise",
    "primary_subtag",
    "text_search_config",
]


class LangConfigError(ValueError):
    """Base of every error here: a bad language or version is never silently replaced."""


class UnknownLanguage(LangConfigError):
    """The language has no entry in the configuration version asked for."""


class UnknownVersion(LangConfigError):
    """The configuration version is not one this package knows."""


# --- the steps (code); WHICH steps a language runs, and in what order, is data below -----------

_INVISIBLE = {ord(c) for c in "​‌‍⁠﻿"}  # zero-width space/joiners, BOM
_SPACE = re.compile(r"\s+")


def _strip_invisible(text: str) -> str:
    """Drop zero-width and control characters; tab and newline stay (they become one space)."""
    return "".join(
        c
        for c in text
        if ord(c) not in _INVISIBLE and (unicodedata.category(c) != "Cc" or c.isspace())
    )


_STEPS: dict[str, Callable[[str], str]] = {
    "nfkc": lambda t: unicodedata.normalize("NFKC", t),
    "strip_invisible": _strip_invisible,
    "casefold": str.casefold,
    "collapse_space": lambda t: _SPACE.sub(" ", t),
    "strip": str.strip,
}


@dataclass(frozen=True, slots=True)
class Language:
    """One language's entry: its steps, in order, and its lexical index's text-search config."""

    steps: tuple[str, ...]
    text_search_config: str


_LATIN_STEPS = ("nfkc", "strip_invisible", "casefold", "collapse_space", "strip")

_CONFIGS: dict[str, dict[str, Language]] = {
    "1": {
        "en": Language(steps=_LATIN_STEPS, text_search_config="simple"),
        # "ar": a data addition once the owner decides the folding (README); not built.
    },
}


def _entry(language: str, version: str | None) -> Language:
    v = LANGCONFIG_VERSION if version is None else version
    langs = _CONFIGS.get(v)
    if langs is None:
        raise UnknownVersion(
            f"language configuration version {v!r} is not known (known: {sorted(_CONFIGS)})"
        )
    entry = langs.get(language)
    if entry is None:
        raise UnknownLanguage(
            f"language {language!r} has no entry in version {v!r} (known: {sorted(langs)})"
        )
    return entry


def normalise(text: str, language: str, version: str | None = None) -> str:
    """``text`` folded by ``language``'s steps. ``version`` None means the version in force.

    Pure and idempotent. ``language`` is a primary subtag (``en``); see ``primary_subtag``.
    Raises ``UnknownLanguage`` or ``UnknownVersion``; there is no fallback.
    """
    for step in _entry(language, version).steps:
        text = _STEPS[step](text)
    return text


def text_search_config(language: str, version: str | None = None) -> str:
    """The Postgres text-search configuration name the lexical index uses for ``language``."""
    return _entry(language, version).text_search_config


def languages(version: str | None = None) -> tuple[str, ...]:
    """The languages configured in ``version`` (default: the one in force), sorted."""
    v = LANGCONFIG_VERSION if version is None else version
    if v not in _CONFIGS:
        raise UnknownVersion(f"language configuration version {v!r} is not known")
    return tuple(sorted(_CONFIGS[v]))


def primary_subtag(tag: str) -> str:
    """``en-GB`` -> ``en``: the key ``normalise`` takes from a BCP 47 tag."""
    return tag.replace("_", "-").split("-")[0].lower()


def describe(version: str | None = None) -> dict[str, object]:
    """A loggable summary: the version and, per language, its steps and text-search config."""
    v = LANGCONFIG_VERSION if version is None else version
    languages(v)  # raises UnknownVersion
    return {
        "langconfig_version": v,
        "languages": {
            k: {"steps": list(e.steps), "text_search_config": e.text_search_config}
            for k, e in sorted(_CONFIGS[v].items())
        },
    }
