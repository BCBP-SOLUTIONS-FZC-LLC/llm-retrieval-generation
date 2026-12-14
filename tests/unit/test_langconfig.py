"""``langconfig``: the shared lexical normaliser (LLD §5.7.16a row 5)."""

from __future__ import annotations

import sys

import pytest

import langconfig
from langconfig import (
    LANGCONFIG_VERSION,
    UnknownLanguage,
    UnknownVersion,
    describe,
    languages,
    normalise,
    primary_subtag,
    text_search_config,
)
from rag.domain.retrieval.text import normalise_query


def test_version_and_languages() -> None:
    assert LANGCONFIG_VERSION == "1"
    assert languages() == ("en",)  # Arabic is not built: it waits for the owner
    assert text_search_config("en") == "simple"  # the lexical index's config today


def test_each_step_in_order() -> None:
    assert normalise("ＣＲＡＮＥ", "en") == "crane"  # NFKC: full-width to plain
    assert normalise("ﬁre", "en") == "fire"  # NFKC: ligature
    assert normalise("cra​ne﻿", "en") == "crane"  # zero-width removed
    assert normalise("a\x00b\x07c", "en") == "abc"  # control characters removed
    assert normalise("CRANE Erection", "en") == "crane erection"  # casefold
    assert normalise("Straße", "en") == "strasse"  # casefold, not lower()
    assert normalise("  a \t\n b  c  ", "en") == "a b c"  # whitespace collapsed, stripped
    assert normalise("line1\nline2", "en") == "line1 line2"  # a newline is not glued away


def test_steps_are_named_and_ordered_in_the_data() -> None:
    steps = describe()["languages"]["en"]["steps"]  # type: ignore[index]
    assert steps == ["nfkc", "strip_invisible", "casefold", "collapse_space", "strip"]


def test_idempotent_on_every_code_point() -> None:
    for cp in range(sys.maxunicode + 1):
        if 0xD800 <= cp <= 0xDFFF:
            continue
        once = normalise("a" + chr(cp) + " B", "en")
        assert normalise(once, "en") == once, hex(cp)


def test_same_output_on_the_index_and_the_query_path() -> None:
    chunk_text = "  The CRANE​  Erection\nPlan  "
    index_side = normalise(chunk_text, "en", LANGCONFIG_VERSION)
    query_side = normalise("the crane erection plan", "en", LANGCONFIG_VERSION)
    assert index_side == query_side == "the crane erection plan"
    assert normalise(chunk_text, "en") == index_side  # None means the version in force


def test_websearch_syntax_survives() -> None:
    assert (
        normalise('"Crane  Erection" -Tower OR Hoist', "en") == '"crane erection" -tower or hoist'
    )


def test_unknown_language_is_an_error_not_a_fallback() -> None:
    with pytest.raises(UnknownLanguage):
        normalise("مرحبا", "ar")
    with pytest.raises(UnknownLanguage):
        text_search_config("fr")
    with pytest.raises(UnknownLanguage):
        normalise("x", "en-GB")  # callers pass the primary subtag
    assert issubclass(UnknownLanguage, ValueError)


def test_unknown_version_is_an_error() -> None:
    with pytest.raises(UnknownVersion):
        normalise("x", "en", "2")
    with pytest.raises(UnknownVersion):
        languages("0")
    with pytest.raises(UnknownVersion):
        describe("9")


def test_primary_subtag() -> None:
    assert [primary_subtag(t) for t in ("en-GB", "EN", "ar_SA", "und")] == ["en", "en", "ar", "und"]


def test_describe_is_loggable() -> None:
    d = describe()
    assert d["langconfig_version"] == LANGCONFIG_VERSION
    assert d["languages"]["en"]["text_search_config"] == "simple"  # type: ignore[index]


def test_the_old_cache_key_form_is_unchanged() -> None:
    """normalise_query keeps its own meaning for the cache keys that use it (§11.1)."""
    assert normalise_query("  Crane   ERECTION\nAccess ") == "crane erection access"
    assert langconfig.normalise("  Crane   ERECTION\nAccess ", "en") == "crane erection access"
