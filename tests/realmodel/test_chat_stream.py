"""Streaming chat through the gateway on a real model (Ollama via ``make gateway-up-ollama``).

The MUST-CHECK from the plan: the wire ends with ``data: [DONE]`` (else every answer would be
marked truncated by ``HttpModelGateway.generate_stream``), no ``incomplete`` chunk on a normal
stream, and the ``finish_reason`` values a real backend sends (``stop``, ``length``). Skips when
the ``draft`` class is still on the model stub.
"""

from __future__ import annotations

import json

import pytest

from rag.infrastructure.gateway.client import HttpModelGateway

from .conftest import CTX, STUB_MARKER, raw_sse

SYSTEM = "You are a terse assistant."
USER = "Name three colours, comma separated."


@pytest.fixture(autouse=True)
async def _real_chat(gw: HttpModelGateway) -> None:
    chunks = [
        c async for c in gw.generate_stream("draft", SYSTEM, USER, ctx=CTX, deadline_seconds=300)
    ]
    if STUB_MARKER in "".join(c.delta for c in chunks):
        pytest.skip("the draft class is on the model stub, not a real model (gateway-up-ollama)")


async def test_client_stream_is_complete_with_usage_and_stop(gw: HttpModelGateway) -> None:
    chunks = [
        c async for c in gw.generate_stream("draft", SYSTEM, USER, ctx=CTX, deadline_seconds=300)
    ]
    assert "".join(c.delta for c in chunks).strip()
    reasons = [c.finish_reason for c in chunks if c.finish_reason]
    assert "incomplete" not in reasons, f"backend omitted [DONE]: {reasons}"
    assert reasons == ["stop"], reasons
    assert any(c.completion_tokens > 0 and c.prompt_tokens > 0 for c in chunks), "no usage chunk"


def test_wire_ends_with_done_and_carries_stop(gateway_url: str) -> None:
    lines = raw_sse(
        gateway_url, {"model": "draft", "messages": [{"role": "user", "content": USER}]}
    )
    assert lines[-1] == "data: [DONE]", lines[-3:]
    reasons = [
        json.loads(ln[5:])["choices"][0].get("finish_reason")
        for ln in lines
        if ln.startswith("data:") and ln != "data: [DONE]" and json.loads(ln[5:]).get("choices")
    ]
    assert "stop" in reasons, reasons


def test_wire_reports_length_when_cut_by_max_tokens_and_still_ends_with_done(
    gateway_url: str,
) -> None:
    lines = raw_sse(
        gateway_url,
        {
            "model": "draft",
            "max_tokens": 3,
            "messages": [{"role": "user", "content": "Write a long story about a fox."}],
        },
    )
    assert lines[-1] == "data: [DONE]", lines[-3:]
    reasons = [
        json.loads(ln[5:])["choices"][0].get("finish_reason")
        for ln in lines
        if ln.startswith("data:") and ln != "data: [DONE]" and json.loads(ln[5:]).get("choices")
    ]
    assert "length" in reasons, reasons


async def test_complete_returns_text_from_a_real_model(gw: HttpModelGateway) -> None:
    result = await gw.complete(
        "judge", SYSTEM, 'Reply with the JSON {"ok": true}.', ctx=CTX, deadline_seconds=300
    )
    assert result.text.strip() and result.model
