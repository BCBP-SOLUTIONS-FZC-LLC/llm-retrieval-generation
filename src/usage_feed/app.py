"""The OTLP/JSON receiver the collector posts to, and the publish of each record.

The contract with the collector is one route, ``POST /v1/traces`` (OTLP/HTTP, JSON, uncompressed).
A ``200`` means every record in the request is on the topic or was dropped for a reason that no
retry can fix; a ``503`` means a publish failed, so the collector's disk queue keeps the batch and
retries. Delivery is therefore at least once, and Usage & Metering drops a repeated record on
``call_id``. Neither a payload nor a prompt is ever logged: only ids, counts and field names.
"""

from __future__ import annotations

import json
from typing import Any, Protocol

from eventcommon import Envelope, new_envelope
from fastapi import FastAPI, Request, Response
from fastapicommon.logging import get_logger

from usage_feed.record import Rejected, UsageRecord, spans_of, to_record

log = get_logger(__name__)

EVENT_TYPE = "ModelCallCompleted"
SOURCE = "llm-usage-feed"


class Publisher(Protocol):
    """``eventcommon``'s ``SNSPublisher`` in production, a recorder in tests."""

    async def publish(self, env: Envelope[Any]) -> None:
        """Publish one envelope, or raise."""
        ...


def envelope_of(record: UsageRecord) -> Envelope[dict[str, Any]]:
    """The event for one record. The tenant rides the envelope, so a filter can use it."""
    return new_envelope(
        EVENT_TYPE,
        SOURCE,
        record.as_dict(),
        tenant_id=record.tenant_id,
        correlation_id=record.correlation_id,
    )


def create_app(publisher: Publisher) -> FastAPI:
    """The receiver over ``publisher``."""
    app = FastAPI(title="usage-feed", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/traces")
    async def traces(request: Request) -> Response:
        try:
            body = json.loads(await request.body())
            spans = spans_of(body)
        except ValueError, AttributeError, TypeError:
            log.error("usage_feed_unreadable_request")
            return Response(status_code=400)  # the collector does not retry a 400
        published = skipped = rejected = 0
        for span in spans:
            try:
                result = to_record(span)
            except ValueError, TypeError, KeyError:
                result = Rejected(("unparseable",), "")
            if result is None:
                skipped += 1
            elif isinstance(result, Rejected):
                rejected += 1
                log.error(
                    "ALERT usage_span_rejected",
                    call_id=result.call_id,
                    missing=list(result.missing),
                )
            else:
                try:
                    await publisher.publish(envelope_of(result))
                except Exception as exc:
                    log.warning(
                        "usage_publish_failed", call_id=result.call_id, error=type(exc).__name__
                    )
                    return Response(status_code=503)
                published += 1
        log.info("usage_batch", published=published, skipped=skipped, rejected=rejected)
        return Response(
            content=b'{"partialSuccess":{}}', media_type="application/json", status_code=200
        )

    return app
