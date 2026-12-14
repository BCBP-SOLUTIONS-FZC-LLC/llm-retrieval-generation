"""The progress forwarder (LD-110, the one exception to EVT-12).

Reads this service's own ``llm-generation-events`` on a queue of its own and posts each event,
unchanged, to the Workflow Stream Gateway's ``POST /api/v1/internal/events`` as the system caller
``llm-system``. It transports and never acts on an event's meaning. Off until both
``STREAM_QUEUE_URL`` and ``STREAM_BASE_URL`` are set.

*Peer contract* (gateway LLD v1.19, run against the real image: ``tests/peers``). The route and the
system caller are the Workflow team's decision LLM-8 (25 November 2026); the body is the event
envelope as it came off the queue (``Envelope.to_json``, byte for byte). The gateway does NOT
de-duplicate (its LLD §8, §9.2): a redelivery from the standard queue is a second frame, so a
consumer must apply frames idempotently by envelope id. Every event must name its readers in
``recipients``: a missing list is a 400, an empty one is a 200 that reaches nobody.

Outcomes: a 2xx acks. A timeout, a connection error, a 408, a 425, a 429 or a 5xx raises, so the
message is retried and the queue's redrive is the backstop. Any other 4xx can never succeed for
this message and is dead-lettered. The gateway answers 403 until Platform sets the namespace of this
service's ServiceAccount (proposed Kubernetes namespace ``llm-retrieval-generation``, not
confirmed; PL-11) and its routing file names that caller: that is logged as an alert and
dead-lettered, so a premature go-live is loud and the messages wait in the DLQ to be redriven,
not lost. The payload is never logged (OBS-2).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from eventcommon import Envelope
from fastapicommon.logging import get_logger
from fastapicommon.propagation import create_platform_http_client

from rag.infrastructure.events.consumers import Poison
from rag.infrastructure.iam.system_caller import as_llm_system

log = get_logger(__name__)

ROUTE = "/api/v1/internal/events"
TIMEOUT_SECONDS = 5.0
RETRY_STATUSES = frozenset({408, 425, 429})


class StreamGatewayForwarder:
    """Posts one envelope to the stream gateway; see the module docstring for the outcomes."""

    def __init__(self, base_url: str, *, timeout: float = TIMEOUT_SECONDS) -> None:
        self._base_url, self._timeout = base_url, timeout

    async def forward(self, env: Envelope[Any]) -> None:
        """Post ``env`` as ``llm-system``; return on a 2xx, raise to retry, ``Poison`` to park."""
        try:
            tenant = UUID(env.tenant_id)
        except ValueError as exc:
            raise Poison(f"tenant_id {env.tenant_id!r} is not a uuid") from exc
        body = env.to_json()
        with as_llm_system(tenant):
            async with create_platform_http_client(
                base_url=self._base_url, timeout=self._timeout
            ) as client:
                response = await client.post(
                    ROUTE, content=body, headers={"content-type": "application/json"}
                )
        status = response.status_code
        if status < 300:
            return
        fields = {"status": status, "event_type": env.type, "event_id": str(env.id)}
        if status in RETRY_STATUSES or status >= 500:
            log.warning("stream_gateway_unavailable", **fields)
            raise ConnectionError(f"stream gateway answered {status}")
        log.error("ALERT stream_gateway_refused", **fields)
        raise Poison(f"stream gateway refused the event with {status}")
