"""One Gateway model-call span becomes one usage record (Commercial HLD §10.2).

The mapping is pure and total: a span either yields a record, or is skipped (not a model call), or
is rejected with a reason. A rejected span is never guessed into a record. The field sources were
read off real spans of Agent Router v1.2.0; Part 3 of ``docs/usage-feed-and-provider-model-map.md``
lists them.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

MODEL_CALL_KINDS = frozenset({"LLM", "EMBEDDING", "RERANKER"})
"""``openinference.span.kind`` values of a model call; any other span is not usage."""
MODEL_NAME_ATTRS = ("llm.model_name", "embedding.model_name", "reranker.model_name")
INVOCATION_ATTRS = (
    "llm.invocation_parameters",
    "embedding.invocation_parameters",
    "reranker.invocation_parameters",
)
REQUIRED = ("call.id", "tenant.id", "payer")
"""Header-mapped attributes a record needs (CD-40 makes ``payer`` required)."""


@dataclass(frozen=True, slots=True)
class UsageRecord:
    """The stored record, plus ``residency`` and ``usage_reported`` (see the schema document)."""

    call_id: str
    tenant_id: str
    payer: str
    task_class: str
    capability: str
    correlation_id: str
    model_profile: str
    backend: str
    tokens_in: int
    tokens_out: int
    timestamp: str
    residency: str
    usage_reported: bool

    def as_dict(self) -> dict[str, Any]:
        """The wire ``data`` of the event."""
        return asdict(self)


@dataclass(frozen=True, slots=True)
class Rejected:
    """A model-call span that cannot become a record: which fields were missing, never a value."""

    missing: tuple[str, ...]
    call_id: str


def _value(raw: dict[str, Any]) -> Any:
    """An OTLP/JSON ``AnyValue``: ``intValue`` arrives as a string, so read it back to an int."""
    for key in ("stringValue", "boolValue", "doubleValue"):
        if key in raw:
            return raw[key]
    if "intValue" in raw:
        return int(raw["intValue"])
    return None


def attributes(span: dict[str, Any]) -> dict[str, Any]:
    """The span's attributes as a plain dict."""
    return {a["key"]: _value(a.get("value", {})) for a in span.get("attributes", [])}


def _virtual_name(attrs: dict[str, Any], backend: str) -> str:
    """The name the caller sent (the task class): from the invocation parameters, else the model.

    A rerank span carries no invocation parameters, and its model name is the virtual name.
    """
    for name in INVOCATION_ATTRS:
        raw = attrs.get(name)
        if isinstance(raw, str):
            try:
                model = json.loads(raw).get("model")
            except ValueError, AttributeError:
                continue
            if isinstance(model, str) and model:
                return model
    return backend


def _end_time(span: dict[str, Any]) -> str:
    nanos = int(span["endTimeUnixNano"])
    return (
        datetime.fromtimestamp(nanos / 1e9, tz=UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def to_record(span: dict[str, Any]) -> UsageRecord | Rejected | None:
    """The record for ``span``; ``None`` if not a model call; ``Rejected`` if it is unusable."""
    attrs = attributes(span)
    if attrs.get("openinference.span.kind") not in MODEL_CALL_KINDS:
        return None
    missing = tuple(k for k in REQUIRED if not attrs.get(k))
    if missing or "endTimeUnixNano" not in span:
        return Rejected(missing or ("endTimeUnixNano",), str(attrs.get("call.id") or ""))
    backend = next((str(attrs[n]) for n in MODEL_NAME_ATTRS if n in attrs), "")
    virtual = _virtual_name(attrs, backend)
    # An embedding span can carry no model name; Usage & Metering rejects an empty `backend`, so
    # the virtual name stands in (as chat already does). With neither, there is nothing to send.
    backend = backend or virtual
    if not backend:
        return Rejected(("backend",), str(attrs["call.id"]))
    prompt = attrs.get("llm.token_count.prompt")
    return UsageRecord(
        call_id=str(attrs["call.id"]),
        tenant_id=str(attrs["tenant.id"]),
        payer=str(attrs["payer"]),
        task_class=virtual,
        capability=str(attrs.get("capability") or ""),
        correlation_id=str(attrs.get("correlation.id") or ""),
        model_profile=virtual,
        backend=backend,
        tokens_in=int(prompt or 0),
        tokens_out=int(attrs.get("llm.token_count.completion") or 0),
        timestamp=_end_time(span),
        residency=str(attrs.get("residency") or ""),
        usage_reported=prompt is not None,
    )


def spans_of(body: dict[str, Any]) -> list[dict[str, Any]]:
    """Every span of an OTLP/JSON ``ExportTraceServiceRequest``."""
    return [
        span
        for resource in body.get("resourceSpans", [])
        for scope in resource.get("scopeSpans", [])
        for span in scope.get("spans", [])
    ]
