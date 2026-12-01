"""G3 #90: a tier-1-derived correction needs overlap and enough content tokens."""

from __future__ import annotations

from rag.domain.verification.tiers import LadderThresholds, tier1

CLAIM_5 = "gate four access route cranes"  # 5 content tokens
CLAIM_3 = "gate four access"  # 3 content tokens
CHUNKS = {"a": "unrelated paving text", "b": "gate four access route cranes allowed"}


def test_the_defaults_are_the_settings_defaults() -> None:
    th = LadderThresholds()
    assert (th.correction_min_overlap, th.correction_min_content_tokens) == (0.75, 5)


def test_a_short_claim_no_longer_lifts_the_tier_with_a_correction() -> None:
    r = tier1(CLAIM_3, ["a"], CHUNKS, LadderThresholds())
    assert r.correction is None  # full overlap, but 3 content tokens < 5


def test_a_long_claim_at_high_overlap_keeps_its_correction() -> None:
    assert tier1(CLAIM_5, ["a"], CHUNKS, LadderThresholds()).correction == "b"


def test_overlap_between_the_routing_bar_and_the_correction_bar_is_not_corrected() -> None:
    claim = "gate four access route cranes"
    chunks = {"a": "x", "b": "gate four access route"}  # 4 of 5 = 0.80: corrected
    assert tier1(claim, ["a"], chunks, LadderThresholds()).correction == "b"
    chunks = {"a": "x", "b": "gate four access"}  # 3 of 5 = 0.60: above 0.60, below 0.75
    assert tier1(claim, ["a"], chunks, LadderThresholds()).correction is None


def test_the_bars_come_from_the_thresholds_passed_in() -> None:
    th = LadderThresholds(correction_min_overlap=0.5, correction_min_content_tokens=3)
    assert tier1(CLAIM_3, ["a"], CHUNKS, th).correction == "b"


def test_a_short_claim_with_a_correction_settles_unsupported_through_the_ladder() -> None:
    from rag.domain.shared.enums import ClaimOutcome
    from rag.domain.verification.tiers import settle_negative

    r = tier1(CLAIM_3, ["a"], CHUNKS, LadderThresholds())
    assert settle_negative(r.correction)[0] is ClaimOutcome.UNSUPPORTED
