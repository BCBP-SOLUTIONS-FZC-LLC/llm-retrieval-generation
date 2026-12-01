"""LLD 16.1: each latency SLO has a histogram bucket at its edge, so the SLI rules can read it."""

from __future__ import annotations

from typing import Any

import pytest

from rag.infrastructure.observability import generation_metrics as gm

EDGES = {
    "answer_first_token_seconds": 2.5,
    "answer_verified_seconds": 6,
    "draft_verified_seconds": 20,
    "extraction_duration_seconds": 90,
}


def test_slo_edges_are_buckets_of_the_four_latency_histograms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, tuple[float, ...]] = {}

    def fake(name: str, doc: str, labels: Any = (), **kw: Any) -> Any:
        seen[name.removeprefix(gm._p())] = tuple(kw.get("buckets") or ())
        return type("H", (), {"labels": lambda *a, **k: None})()

    monkeypatch.setattr(gm, "new_histogram", fake)
    monkeypatch.setattr(gm, "new_counter", lambda *a, **k: None)
    monkeypatch.setattr(gm, "new_gauge", lambda *a, **k: None)
    gm.PrometheusGenerationObserver()
    for name, edge in EDGES.items():
        assert edge in seen[name], f"{name} has no bucket at its SLO edge {edge}"
