"""Rows 4, 5, 6 and 14 over HTTP: the new fields, the cancel code and the outline pattern."""

from __future__ import annotations

from tests.api.test_workflows_api import HEADERS, KEY, W1, Harness, h  # noqa: F401  (fixture)
from tests.support_workflows import TENDER, seed_document


def test_w1_accepts_and_records_regime_and_structure(h: Harness) -> None:  # noqa: F811
    r = h.post(
        "/api/v1/generations",
        {**W1, "regime": "UK-PCR/2015", "structure": "two-envelope"},
        {**HEADERS, **KEY},
    )
    assert r.status_code == 202, r.text
    run = h.rig.world.runs[__import__("uuid").UUID(r.json()["generation_id"])]
    assert (run.regime, run.structure) == ("UK-PCR/2015", "two-envelope")
    assert "regime" not in r.json() and "structure" not in r.json()  # nothing else is echoed


def test_w6_and_w1_refuse_a_nul_or_over_long_regime(h: Harness) -> None:  # noqa: F811
    for body, path in (
        ({**W1, "regime": "a\x00"}, "/api/v1/generations"),
        ({**W1, "structure": "a" * 257}, "/api/v1/generations"),
        (
            {"tender_id": str(TENDER), "schema_ref": "s", "regime": "a" * 257},
            "/api/v1/extractions/async",
        ),
    ):
        r = h.post(path, body, {**HEADERS, **KEY})
        assert r.status_code == 400 and r.json()["errorCode"] == "VALIDATION_FAILED", body


def test_w5_the_caller_text_is_accepted_and_only_the_code_is_signalled(h: Harness) -> None:  # noqa: F811
    _, run, _ = seed_document(h.rig.world)
    r = h.post(f"/api/v1/generations/{run.id}/cancel", {"reason": "Acme Ltd withdrew"})
    assert r.status_code == 202, r.text
    assert h.rig.workflows.signals == [(run.workflow_id, "cancel", {"reason": "caller_requested"})]


def test_w4_a_ref_with_control_chars_or_edge_space_is_a_400_and_a_pack_heading_is_accepted(
    h: Harness,  # noqa: F811
) -> None:
    _, run, _ = seed_document(h.rig.world, outline_version=2)
    url = f"/api/v1/generations/{run.id}/outline"
    for ref in ("a\nb", " sec", "sec ", "a\x00"):
        bad = h.post(url, {"outline_version": 2, "sections": [{"ref": ref, "type": "intro"}]})
        assert bad.status_code == 400 and bad.json()["errorCode"] == "VALIDATION_FAILED", ref
    spaced = h.post(
        url, {"outline_version": 2, "sections": [{"ref": "1. Scope / نطاق", "type": "intro"}]}
    )
    assert spaced.status_code == 202, spaced.text
    ok = h.post(
        url, {"outline_version": 2, "sections": [{"ref": "4.2", "type": "method_statement"}]}
    )
    assert ok.status_code == 202, ok.text


def test_a5_and_a6_accept_an_instruction_of_8000_characters_and_refuse_8001(h: Harness) -> None:  # noqa: F811
    from uuid import uuid4

    for path in (
        f"/api/v1/artefacts/{uuid4()}/regenerate",
        f"/api/v1/artefacts/{uuid4()}/sections/s/regenerate",
    ):
        over = h.post(path, {"base_version_id": str(uuid4()), "instruction": "x" * 8001})
        assert over.status_code == 400 and over.json()["errorCode"] == "VALIDATION_FAILED", path
        within = h.post(path, {"base_version_id": str(uuid4()), "instruction": "x" * 8000})
        assert within.status_code != 400, (
            path,
            within.text,
        )  # past validation: 404 for no such artefact
