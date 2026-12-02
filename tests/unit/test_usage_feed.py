"""The usage feed's forwarder: a Gateway span becomes one usage record, and failures are loud.

The span shapes are the ones read off Agent Router v1.2.0 with the header mapping on (the
attribute names and values are those observed; only the OTLP/JSON wrapping is built here).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from usage_feed import app as usage_app
from usage_feed.record import Rejected, UsageRecord, to_record

END = 1_796_136_000_000_000_000  # 2026-12-01T14:40:00Z


def attr(key: str, value: Any) -> dict[str, Any]:
    """An OTLP/JSON attribute (``intValue`` as a string, as the collector writes it)."""
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    return {"key": key, "value": {"stringValue": value}}


MAPPED = {
    "tenant.id": "0a3f0000-0000-7000-8000-000000000001",
    "call.id": "19b0fe8c-7443-4d5a-9770-7eeced407489",
    "residency": "eu",
    "payer": "tenant",
    "correlation.id": "corr-77",
    "capability": "answer",
}


def span(attrs: dict[str, Any], *, end: int | None = END) -> dict[str, Any]:
    body: dict[str, Any] = {"name": "x", "attributes": [attr(k, v) for k, v in attrs.items()]}
    if end is not None:
        body["endTimeUnixNano"] = str(end)
    return body


def chat(**over: Any) -> dict[str, Any]:
    base = {
        "openinference.span.kind": "LLM",
        "llm.model_name": "model-X-1.2:Q",
        "llm.invocation_parameters": '{"model":"draft"}',
        "llm.token_count.prompt": 2,
        "llm.token_count.completion": 5,
        "llm.token_count.total": 7,
        **MAPPED,
    }
    return span({**base, **over})


def record_of(s: dict[str, Any]) -> UsageRecord:
    result = to_record(s)
    assert isinstance(result, UsageRecord)
    return result


def test_a_chat_span_becomes_the_record_the_hld_lists() -> None:
    r = record_of(chat())
    assert r.as_dict() == {
        "call_id": MAPPED["call.id"],
        "tenant_id": MAPPED["tenant.id"],
        "payer": "tenant",
        "task_class": "draft",
        "capability": "answer",
        "correlation_id": "corr-77",
        "model_profile": "draft",
        "backend": "model-X-1.2:Q",  # the model that answered, character for character
        "tokens_in": 2,
        "tokens_out": 5,
        "timestamp": "2026-12-01T14:40:00.000Z",
        "residency": "eu",
        "usage_reported": True,
    }


def test_an_embedding_span_has_no_completion_tokens() -> None:
    s = span(
        {
            "openinference.span.kind": "EMBEDDING",
            "embedding.model_name": "nomic-embed-text",
            "embedding.invocation_parameters": '{"model":"embed"}',
            "llm.token_count.prompt": 2,
            "llm.token_count.total": 2,
            **MAPPED,
        }
    )
    r = record_of(s)
    assert (r.backend, r.task_class, r.tokens_in, r.tokens_out) == (
        "nomic-embed-text",
        "embed",
        2,
        0,
    )


def test_a_provider_that_names_no_model_gives_the_virtual_name_as_backend() -> None:
    """Observed: chat falls back to the request's model and embeddings come back empty. Usage &
    Metering rejects an empty ``backend`` (it goes to their DLQ), so the virtual name stands in for
    both; it matches no provider id, so they report ``unmapped_model``."""
    assert record_of(chat(**{"llm.model_name": "draft"})).backend == "draft"
    s = span(
        {
            "openinference.span.kind": "EMBEDDING",
            "embedding.model_name": "",
            "embedding.invocation_parameters": '{"model":"embed"}',
            **MAPPED,
        }
    )
    assert record_of(s).backend == "embed"


def test_a_span_with_no_backend_and_no_virtual_name_is_rejected_never_guessed() -> None:
    s = span({"openinference.span.kind": "EMBEDDING", "embedding.model_name": "", **MAPPED})
    result = to_record(s)
    assert isinstance(result, Rejected) and result.missing == ("backend",)


def test_a_rerank_span_has_no_tokens_and_its_model_is_the_virtual_name() -> None:
    s = span({"openinference.span.kind": "RERANKER", "reranker.model_name": "rerank", **MAPPED})
    r = record_of(s)
    assert (r.backend, r.task_class, r.tokens_in, r.tokens_out) == ("rerank", "rerank", 0, 0)
    assert r.usage_reported is False


def test_a_stream_the_upstream_gave_no_usage_for_is_marked_not_reported() -> None:
    s = span(
        {
            "openinference.span.kind": "LLM",
            "llm.model_name": "model-X-1.2:Q",
            "llm.invocation_parameters": '{"model":"draft"}',
            **MAPPED,
        }
    )
    r = record_of(s)
    assert (r.tokens_in, r.tokens_out, r.usage_reported) == (0, 0, False)


def test_a_span_that_is_not_a_model_call_is_skipped() -> None:
    assert to_record(span({"http.method": "GET"})) is None
    assert to_record(span({"openinference.span.kind": "CHAIN", **MAPPED})) is None


@pytest.mark.parametrize("missing", ["tenant.id", "call.id", "payer"])
def test_a_model_call_without_a_required_field_is_rejected_never_guessed(missing: str) -> None:
    s = chat()
    s["attributes"] = [a for a in s["attributes"] if a["key"] != missing]
    result = to_record(s)
    assert isinstance(result, Rejected) and result.missing == (missing,)


def test_a_model_call_with_no_end_time_is_rejected() -> None:
    s = span({"openinference.span.kind": "LLM", **MAPPED}, end=None)
    assert isinstance(to_record(s), Rejected)


class Recorder:
    """A ``Publisher`` that keeps what it was given, or fails."""

    def __init__(self, fail: bool = False) -> None:
        self.sent: list[Any] = []
        self.fail = fail

    async def publish(self, env: Any) -> None:
        if self.fail:
            raise ConnectionError("sns down")
        self.sent.append(env)


def post(publisher: Recorder, body: Any) -> Any:
    client = TestClient(usage_app.create_app(publisher))
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return client.post("/v1/traces", content=raw, headers={"content-type": "application/json"})


def export(*spans: dict[str, Any]) -> dict[str, Any]:
    return {"resourceSpans": [{"scopeSpans": [{"spans": list(spans)}]}]}


def test_each_model_call_is_published_as_one_event_with_its_tenant() -> None:
    rec = Recorder()
    r = post(rec, export(chat(), span({"http.method": "GET"})))
    assert r.status_code == 200
    (env,) = rec.sent
    assert (env.type, env.source, env.tenant_id) == (
        usage_app.EVENT_TYPE,
        usage_app.SOURCE,
        MAPPED["tenant.id"],
    )
    assert env.data["backend"] == "model-X-1.2:Q"


def test_a_failed_publish_is_a_503_so_the_collector_retries() -> None:
    assert post(Recorder(fail=True), export(chat())).status_code == 503


def test_an_unreadable_request_is_a_400_the_collector_does_not_retry() -> None:
    assert post(Recorder(), b"not json").status_code == 400
    assert post(Recorder(), [1, 2]).status_code == 400


def test_a_rejected_span_alerts_with_ids_only_and_does_not_fail_the_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lines: list[tuple[str, dict[str, Any]]] = []

    class Rec:
        def error(self, name: str, **kw: Any) -> None:
            lines.append((name, kw))

        warning = info = error

    monkeypatch.setattr(usage_app, "log", Rec())
    bad = chat()
    bad["attributes"] = [a for a in bad["attributes"] if a["key"] != "payer"]
    rec = Recorder()
    assert post(rec, export(bad, chat())).status_code == 200
    assert len(rec.sent) == 1  # the good span still went
    alert = next(kw for name, kw in lines if name == "ALERT usage_span_rejected")
    assert alert == {"call_id": MAPPED["call.id"], "missing": ["payer"]}
    assert "model-X" not in str(lines)  # nothing from the span's content


def test_a_real_collector_body_maps_to_the_records_the_queue_received() -> None:
    """A body exactly as the collector posted it in the end-to-end run (Agent Router v1.2.0,
    collector 0.110, the stub model `model-X-1.2:Q`): six spans, six records."""
    from pathlib import Path

    from usage_feed.record import spans_of

    body = json.loads(
        (Path(__file__).resolve().parents[1] / "data" / "usage_feed_otlp_sample.json").read_text()
    )
    records = [record_of(s) for s in spans_of(body)]
    assert [r.backend for r in records] == [
        "model-X-1.2:Q",
        "model-X-1.2:Q",
        "model-X-1.2:Q",
        "rerank",
        "model-X-1.2:Q",
        "model-X-1.2:Q",
    ]
    assert [(r.task_class, r.tokens_in, r.tokens_out, r.usage_reported) for r in records] == [
        ("draft", 3, 5, True),
        ("embed", 2, 0, True),
        ("draft", 2, 5, True),
        ("rerank", 0, 0, False),
        ("draft", 2, 5, True),
        ("draft", 2, 5, True),
    ]
    assert {r.payer for r in records} == {"payer-9"}
    assert all(r.tenant_id == "bb78def3-b92a-46fc-ae8e-ce07ad1cb17d" for r in records)
    assert len({r.call_id for r in records}) == 6


def test_a_span_with_a_non_numeric_token_count_is_rejected_not_a_500() -> None:
    bad = chat()
    bad["attributes"].append(attr("llm.token_count.prompt", "many"))
    r = post(Recorder(), export(bad))
    assert r.status_code == 200


HLD_FIELDS = {  # Commercial HLD v0.48 §10.2 and §13: the stored usage record
    "call_id", "tenant_id", "payer", "task_class", "capability", "correlation_id",
    "model_profile", "backend", "tokens_in", "tokens_out", "timestamp",
}  # fmt: skip
HLD_TASK_CLASSES = {  # Commercial HLD v0.48 §10.2: "AI team's names"
    "draft", "extract", "embed", "rerank", "judge", "refine-query", "refine-instruction",
}  # fmt: skip


def test_the_record_is_the_hlds_eleven_fields_plus_the_two_accepted_proposals() -> None:
    assert set(record_of(chat()).as_dict()) == HLD_FIELDS | {"residency", "usage_reported"}


def test_the_task_classes_we_send_are_the_seven_names_in_the_commercial_hld() -> None:
    from rag.application.shared import gateway as g

    sent = {v for k, v in vars(g).items() if k.startswith("TASK_") and isinstance(v, str)}
    assert sent == HLD_TASK_CLASSES
