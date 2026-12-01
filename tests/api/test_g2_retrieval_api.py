"""G2 over HTTP: #69 blank content, #63 the R-7 `domain` field and its 503."""

from __future__ import annotations

import pytest
from tests.api.test_retrieval_api import HEADERS, Harness, h  # noqa: F401 - `h` is the fixture

R7 = "/api/v1/required-input-checks"


@pytest.mark.parametrize("content", [" ", "   \n\t  ", "  "])
def test_69_blank_content_is_400_validation_failed(h: Harness, content: str) -> None:  # noqa: F811
    r = h.client.post("/api/v1/classification/propose", json={"content": content}, headers=HEADERS)
    assert r.status_code == 400 and r.json()["errorCode"] == "VALIDATION_FAILED"
    assert h.rig.gw.completions == []  # no model money spent


def test_63_domain_is_optional_and_validated_like_r3(h: Harness) -> None:  # noqa: F811
    ok = h.client.post(R7, json={"section_types": ["a"], "domain": "civil.v2"}, headers=HEADERS)
    assert ok.status_code == 200 and h.rig.packs.seen[-1]["domain"] == "civil.v2"
    bad = h.client.post(R7, json={"section_types": ["a"], "domain": "../x"}, headers=HEADERS)
    assert bad.status_code == 400 and bad.json()["errorCode"] == "VALIDATION_FAILED"
    none = h.client.post(R7, json={"section_types": ["a"]}, headers=HEADERS)
    assert none.status_code == 200 and h.rig.packs.seen[-1].get("domain") is None


def test_63_an_unreadable_pack_for_a_named_domain_is_503_pack_unavailable(h: Harness) -> None:  # noqa: F811
    h.rig.packs.down = True
    r = h.client.post(R7, json={"section_types": ["a"], "domain": "civil"}, headers=HEADERS)
    assert r.status_code == 503 and r.json()["errorCode"] == "PACK_UNAVAILABLE"
    again = h.client.post(R7, json={"section_types": ["a"]}, headers=HEADERS)
    assert again.status_code == 200  # no domain: today's platform default, unchanged
