"""Embed and rerank through the gateway on a real model (vLLM CPU via ``make gateway-up-vllm``)."""

from __future__ import annotations

import math

import pytest

from rag.infrastructure.gateway.client import HttpModelGateway

from .conftest import BACKEND, CTX

# the ollama config keeps rerank on the model stub (aigw-ollama.yaml), so there is no real model
needs_vllm_rerank = pytest.mark.skipif(
    BACKEND == "ollama", reason="rerank is on the stub in the ollama config; use gateway-up-vllm"
)

QUERY = "payment terms of the contract"
PASSAGES = [
    "Payment is due within thirty days of the invoice date.",
    "The weather in Dubai is hot and humid in August.",
    "Invoices are settled net 30 under the agreed payment terms.",
]


def _cos(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


async def _embed(gw: HttpModelGateway, texts: list[str]) -> list[list[float]]:
    # ponytail: EMBED_TIMEOUT is 0.3 s (client.py), tight for a cold CPU model; the first call may
    # fail with GatewayUnavailable. That is a finding, so no warm-up here: the test calls as-is.
    return await gw.embed(texts, ctx=CTX)


async def test_embed_dimension_is_the_models_and_equal_for_every_text(
    gw: HttpModelGateway, expected_embed_dim: int
) -> None:
    vectors = await _embed(gw, ["hello world", "a much longer second sentence about tenders"])
    assert len(vectors) == 2
    assert {len(v) for v in vectors} == {expected_embed_dim}
    assert all(math.isfinite(x) for v in vectors for x in v)


async def test_embed_is_semantic_not_constant(gw: HttpModelGateway) -> None:
    near_a, near_b, far = await _embed(
        gw, [PASSAGES[0], PASSAGES[2], "A recipe for lentil soup with cumin."]
    )
    assert _cos(near_a, near_b) > _cos(near_a, far)


@needs_vllm_rerank
async def test_rerank_orders_relevant_above_irrelevant_and_keeps_input_order(
    gw: HttpModelGateway,
) -> None:
    scores = await gw.rerank(QUERY, PASSAGES, ctx=CTX, deadline_seconds=30)
    assert len(scores) == len(PASSAGES)
    assert all(math.isfinite(s) for s in scores)
    assert min(scores[0], scores[2]) > scores[1]  # scores[i] belongs to PASSAGES[i]


@needs_vllm_rerank
async def test_rerank_scale_is_what_the_client_passes_through(gw: HttpModelGateway) -> None:
    """The client does no rescaling; record the scale the backend really uses (OQ-93).

    Raw logits are unbounded (a clearly irrelevant passage is usually negative); a sigmoid is in
    [0, 1]. Either is accepted, but the test fails if scores are not spread apart, because the
    pipeline's threshold logic needs separation, and it prints the numbers for the record.
    """
    scores = await gw.rerank(QUERY, PASSAGES, ctx=CTX, deadline_seconds=30)
    print(f"rerank scores: {scores}")  # noqa: T201  (shown with -s)
    assert max(scores) - min(scores) > 0.01
    if BACKEND == "vllm":  # MiniLM cross-encoder through vLLM: raw logits, not 0-1 (OQ-93)
        assert any(not 0.0 <= s <= 1.0 for s in scores), scores


@needs_vllm_rerank
async def test_rerank_single_passage_is_scored(gw: HttpModelGateway) -> None:
    scores = await gw.rerank(QUERY, [PASSAGES[0]], ctx=CTX, deadline_seconds=30)
    assert len(scores) == 1


@needs_vllm_rerank
@needs_vllm_rerank
@pytest.mark.parametrize("n", [1, 5])
async def test_rerank_returns_one_score_per_passage(gw: HttpModelGateway, n: int) -> None:
    passages = [f"passage number {i} about delivery schedules" for i in range(n)]
    assert len(await gw.rerank("delivery", passages, ctx=CTX, deadline_seconds=30)) == n
