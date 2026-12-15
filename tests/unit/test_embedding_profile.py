"""The embedding-profile record and its catalogue file (OQ-128)."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

import pytest
from tests.support_corpus import NOW, TENANT

from embedinstruct import EmbeddingProfile, ProfileError
from rag.domain.corpus.index_generation import IndexGeneration
from rag.infrastructure.embedding.catalogue import SHIPPED_FILE, JsonProfileCatalogue


def _record(**over: object) -> dict[str, object]:
    base = json.loads(SHIPPED_FILE.read_text())["profiles"][0]
    return {**base, **over}


def _file(tmp_path: Path, *records: dict[str, object]) -> Path:
    path = tmp_path / "profiles.json"
    path.write_text(json.dumps({"profiles": list(records)}))
    return path


def test_the_shipped_file_holds_the_proposed_english_profile() -> None:
    cat = JsonProfileCatalogue.load("en-nomic-embed-text@1")
    p = cat.get("en-nomic-embed-text@1")
    assert p is not None and p.status == "proposed" and p.ref == "en-nomic-embed-text@1"
    assert (p.language, p.dimension, p.max_input_tokens, p.truncation) == ("en", 768, 2048, "none")
    assert cat.get("nope@1") is None


def test_a_query_gets_the_instruction_only_in_prepend_mode() -> None:
    p = JsonProfileCatalogue.load("en-nomic-embed-text@1").get("en-nomic-embed-text@1")
    assert p is not None and p.query_text("crane") == "search_query: crane"
    native = EmbeddingProfile(**{**asdict(p), "instruction_mode": "native"})
    assert native.query_text("crane") == "crane"


@pytest.mark.parametrize(
    "over",
    [
        {"dimension": 0},
        {"max_input_tokens": 0},
        {"version": 0},
        {"instruction_mode": "append"},
        {"status": "final"},
        {"expected_model": ""},
        {"profile_id": "a@b"},
    ],
)
def test_a_bad_record_fails_the_load_loudly(tmp_path: Path, over: dict[str, object]) -> None:
    with pytest.raises(ProfileError):
        JsonProfileCatalogue.load("en-nomic-embed-text@1", _file(tmp_path, _record(**over)))


def test_model_digest_is_optional_and_never_blank(tmp_path: Path) -> None:
    shipped = JsonProfileCatalogue.load("en-nomic-embed-text@1").get("en-nomic-embed-text@1")
    assert shipped is not None and shipped.model_digest is not None
    assert shipped.model_digest.startswith("0a109f422b47e3a3")  # Ollama /api/tags, 64 hex
    record = {k: v for k, v in _record().items() if k != "model_digest"}
    cat = JsonProfileCatalogue.load("en-nomic-embed-text@1", _file(tmp_path, record))
    assert cat.get("en-nomic-embed-text@1") is not None
    assert cat.get("en-nomic-embed-text@1").model_digest is None  # type: ignore[union-attr]
    with pytest.raises(ProfileError, match="model_digest"):
        JsonProfileCatalogue.load(
            "en-nomic-embed-text@1", _file(tmp_path, _record(model_digest=" "))
        )


def test_tokenizer_is_optional_and_never_blank(tmp_path: Path) -> None:
    shipped = JsonProfileCatalogue.load("en-nomic-embed-text@1").get("en-nomic-embed-text@1")
    assert shipped is not None and shipped.tokenizer == "bert"  # Ollama tokenizer.ggml.model
    record = {k: v for k, v in _record().items() if k != "tokenizer"}
    cat = JsonProfileCatalogue.load("en-nomic-embed-text@1", _file(tmp_path, record))
    assert cat.get("en-nomic-embed-text@1").tokenizer is None  # type: ignore[union-attr]
    with pytest.raises(ProfileError, match="tokenizer"):
        JsonProfileCatalogue.load("en-nomic-embed-text@1", _file(tmp_path, _record(tokenizer=" ")))


def test_the_file_must_be_readable_json_with_unique_refs(tmp_path: Path) -> None:
    with pytest.raises(ProfileError, match="duplicate"):
        JsonProfileCatalogue.load("en-nomic-embed-text@1", _file(tmp_path, _record(), _record()))
    with pytest.raises(ProfileError, match="no profiles"):
        JsonProfileCatalogue.load("x@1", _file(tmp_path))
    with pytest.raises(ProfileError):
        JsonProfileCatalogue.load("x@1", tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    with pytest.raises(ProfileError):
        JsonProfileCatalogue.load("x@1", bad)
    unknown_field = _file(tmp_path, _record(colour="red"))
    with pytest.raises(ProfileError):
        JsonProfileCatalogue.load("en-nomic-embed-text@1", unknown_field)


def test_the_default_ref_must_be_in_the_catalogue(tmp_path: Path) -> None:
    with pytest.raises(ProfileError, match="EMBEDDING_PROFILE"):
        JsonProfileCatalogue.load("en-other@1", _file(tmp_path, _record()))


@pytest.mark.parametrize("ref", ["unspecified", ""])
def test_a_first_generation_never_carries_a_placeholder_profile(ref: str) -> None:
    with pytest.raises(ValueError, match="real embedding profile"):
        IndexGeneration.first(
            collection_id=TENANT, tenant_id=TENANT, active=True, now=NOW, embedding_profile=ref
        )


async def test_the_repository_insert_refuses_the_placeholder_before_any_sql() -> None:
    from dataclasses import replace

    from rag.infrastructure.persistence.corpus.repositories import PgIndexGenerationRepository

    g = IndexGeneration.first(
        collection_id=TENANT, tenant_id=TENANT, active=True, now=NOW, embedding_profile="x@1"
    )
    with pytest.raises(ValueError, match="real embedding profile"):
        await PgIndexGenerationRepository().insert(
            None, replace(g, embedding_profile="unspecified")
        )


def test_the_package_reads_its_own_shipped_catalogue_without_the_service() -> None:
    """D-EMBEDINSTRUCT: the shipped file is the package's, and the values are the local profile."""
    from embedinstruct import SHIPPED_FILE as shipped
    from embedinstruct import read_profiles

    assert shipped.name == "embedding-profiles.json" and shipped.parent.name == "embedinstruct"
    p = read_profiles()["en-nomic-embed-text@1"]
    assert (p.status, p.dimension, p.query_instruction) == ("proposed", 768, "search_query: ")
    assert p.query_text("x") == "search_query: x"
