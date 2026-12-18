"""The error responses every route declares in the OpenAPI document.

FastAPI declares only the success status and a 422 the app never returns: its validation handler
answers 400 (VALIDATION_FAILED). Every error is an RFC 9457 problem. The statuses below are those
seen on the running service (workbook rows P1-77, P2-96, P3-77, P6-105, CM-78, R5-S1, R7-S1,
R6-S1, R4-S1 name the gaps this closes). Each route's specific statuses (403, 404, 409, 413,
422, 429, 503 ...) and the codes behind them come from ``error_contract.json``, the
machine-readable form of LLD §24's ``Returned by`` column (ERR-1, LD-95).
The app applies this to its own ``/openapi.json``, so the committed spec and the served one agree.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapicommon.problem import PROBLEM_MEDIA_TYPE, Problem

from rag.infrastructure.config import Settings
from rag.presentation.api.public.stream_models import SSE_DESCRIPTION, DraftFrame, VerdictFrame

NO_AUTH = {("get", "/api/internal/models")}
"""C-M1 holds no tenant and answers neither 401 nor 400 (LD-95, API-11)."""

STANDARD = {
    "400": "VALIDATION_FAILED: a request value is out of bounds or malformed.",
    "401": "UNAUTHORIZED: the identity headers are missing, repeated or not a canonical uuid.",
    "500": "INTERNAL_ERROR: an unclassified failure (the message is never returned).",
    "503": "A dependency this route needs cannot answer (the problem's errorCode names it).",
}

SUCCESS_VARIANTS: dict[tuple[str, str], dict[str, str]] = {
    ("post", "/api/v1/internal/collections/resolve"): {
        "201": (
            "C-I1 created the collection row: the same body as the 200 (the row already existed)."
        )
    },
    ("put", "/api/v1/collections/{collection_id}/retention"): {
        "201": "The first policy was created."
    },
    ("post", "/api/v1/generations"): {
        "200": "The Idempotency-Key replays the same body: the handle of the run already started."
    },
    ("post", "/api/v1/extractions/async"): {
        "200": "The Idempotency-Key replays the same body: the handle of the run already started."
    },
    ("post", "/api/v1/search"): {
        "206": "A degraded retrieval: degradation_markers names each stage."
    },
    ("post", "/api/v1/extractions"): {
        "206": "A degraded retrieval: degradation_markers names each stage."
    },
}
"""Success statuses other than the 200: the same body, a different meaning."""

STREAM_ROUTES = {
    ("post", "/api/v1/answers"): "generation_answer_deadline_seconds",
    ("post", "/api/v1/sections/drafts"): "generation_draft_deadline_seconds",
    ("post", "/api/v1/artefacts/{artefact_id}/sections/{section_ref}/regenerate"): (
        "generation_draft_deadline_seconds"
    ),
}
"""R-2, R-3 and A-6 answer ``text/event-stream``, not JSON (API-7, LLM-FE-Q18); the value is the
setting that bounds the draft model call (LLM-FE-Q16)."""

CONTRACT = json.loads((Path(__file__).parent / "error_contract.json").read_text())
"""The route map of LLD §24 (ERR-1, LD-95): codes per route and HTTP status.

``scripts/error_contract_check.py`` (CI-5) fails the build where this file, §24 and the generated
OpenAPI disagree, so a code added to one place and not the others cannot pass.
"""


def route_codes() -> dict[tuple[str, str], dict[str, list[str]]]:
    """The map keyed by ``(method, path)``: HTTP status to the codes the route returns there."""
    return {(r["method"], r["path"]): r["codes"] for r in CONTRACT["routes"].values()}


def _text(status: str, codes: list[str]) -> str:
    """One response description naming every code of the route at that status (ERR-1)."""
    named = ", ".join(codes)
    if status == "503":
        return f"{named}, or a dependency this route needs cannot answer (the problem's errorCode)."
    return f"{named}."


def _problem_schema() -> dict[str, Any]:
    """The wire shape of ``fastapicommon``'s ``Problem``, derived from its own fields.

    The library parses a problem into snake_case fields and writes it in camelCase; deriving the
    names here means this module spells out no problem member by hand (the architecture rule).
    """
    json_types = {"str": "string", "int": "integer"}
    properties: dict[str, Any] = {}
    for field in dataclasses.fields(Problem):
        if field.name == "extensions":  # every other top-level member the server adds
            continue
        head, *tail = field.name.split("_")
        name = head + "".join(part.title() for part in tail)
        if field.name == "validation_errors":
            properties[name] = {
                "type": "array",
                "items": {"type": "object", "properties": {"field": {}, "message": {}}},
            }
        else:
            kind = str(field.type).split(" ")[0]
            properties[name] = {"type": json_types.get(kind, "string")}
    return {
        "type": "object",
        "description": f"RFC 9457 problem, media type {PROBLEM_MEDIA_TYPE}.",
        "properties": properties,
        "required": ["type", "title", "status"],
        "additionalProperties": True,
    }


def _deadline_text(setting: str) -> str:
    """The model-call bound of a stream route, from the setting's own default."""
    seconds = Settings.model_fields[setting].default
    return (
        f" The draft model call is bounded at {seconds:g} s by default "
        f"(`{setting.upper()}`), counted from its dispatch; admission and retrieval before it "
        "(together under about 1.5 s, more if the Domain Profile is not cached) and verification "
        "after it are separate. A client's first-byte timeout must allow for this."
    )


def _stream_response(setting: str) -> dict[str, Any]:
    """The ``200`` of a stream route: the media type, and the frame shapes as ``x-sse-events``."""
    ref = "#/components/schemas/"
    return {
        "description": SSE_DESCRIPTION + _deadline_text(setting),
        "content": {
            "text/event-stream": {
                "schema": {
                    "type": "string",
                    "description": "`event: draft|verdict|error`, then `data:`: one JSON object.",
                },
                "x-sse-events": {
                    "draft": {"$ref": ref + "DraftFrame"},
                    "verdict": {"$ref": ref + "VerdictFrame"},
                    "error": {"$ref": ref + "Problem"},
                },
            }
        },
    }


def _frame_schemas() -> dict[str, Any]:
    """``DraftFrame``, ``VerdictFrame`` and what they nest, with ``$defs`` lifted to components."""
    out: dict[str, Any] = {}
    for model in (DraftFrame, VerdictFrame):
        schema = model.model_json_schema(ref_template="#/components/schemas/{model}")
        out.update(schema.pop("$defs", {}))
        out[model.__name__] = schema
    return out


def declare_responses(doc: dict[str, Any]) -> None:
    """Replace the default 422 and add the standard and per-route error responses in place."""
    schemas = doc.setdefault("components", {}).setdefault("schemas", {})
    schemas["Problem"] = _problem_schema()
    schemas.update(_frame_schemas())

    def problem(description: str) -> dict[str, Any]:
        content = {PROBLEM_MEDIA_TYPE: {"schema": {"$ref": "#/components/schemas/Problem"}}}
        return {"description": description, "content": content}

    for path, item in doc["paths"].items():
        for method, op in item.items():
            responses = op["responses"]
            responses.pop("422", None)  # the app answers a validation failure with 400
            key = (method, path)
            takes_input = bool(op.get("parameters") or op.get("requestBody"))
            for status, text in STANDARD.items():
                if key in NO_AUTH and status in {"400", "401"}:
                    continue
                if status == "400" and not takes_input:
                    continue
                responses.setdefault(status, problem(text))
            for status, text in SUCCESS_VARIANTS.get(key, {}).items():
                base = responses.get("200") or responses.get("202", {})
                responses[status] = {**base, "description": text}
            if key in STREAM_ROUTES:
                responses["200"] = _stream_response(STREAM_ROUTES[key])
            for status, codes in route_codes().get(key, {}).items():
                responses[status] = problem(_text(status, codes))
    for name in ("HTTPValidationError", "ValidationError"):
        schemas.pop(name, None)


def install(app: FastAPI) -> None:
    """Make ``app.openapi()`` carry the declared responses (computed once, like FastAPI's own)."""
    original = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            declare_responses(original())  # ``original`` stores the schema it returns
        return app.openapi_schema or {}

    app.openapi = openapi  # type: ignore[method-assign]
