"""LD-110: the forwarder posts each event unchanged, as `llm-system`, and fails loudly."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from eventcommon import Envelope, new_envelope
from tests.api.test_lifespan import FakePool

from rag.application.events import contracts as c
from rag.infrastructure.config import Settings
from rag.infrastructure.events import consumers as h
from rag.infrastructure.events.runtime import QUEUES
from rag.infrastructure.stream import forwarder
from rag.infrastructure.stream.forwarder import StreamGatewayForwarder
from rag.presentation.dependencies import build_container
from rag.presentation.events_dependencies import build_consumer_services

TENANT = UUID("0a3f0000-0000-7000-8000-000000000001")


def event(tenant: str | UUID = TENANT) -> Envelope[Any]:
    """A progress event as ``llm-generation-events`` carries it."""
    return new_envelope(
        c.GENERATION_PROGRESSED,
        "llm-retrieval-generation",
        {"artefact_id": str(uuid4()), "sections_done": 2, "secret_section_text": "do not log"},
        tenant_id=str(tenant),
    )


def forwarder_over(handler: Any, monkeypatch: pytest.MonkeyPatch) -> StreamGatewayForwarder:
    """The real platform client (so the system-caller headers are the real ones) over a mock."""
    real = forwarder.create_platform_http_client

    def build(**kwargs: Any) -> httpx.AsyncClient:
        return real(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(forwarder, "create_platform_http_client", build)
    return StreamGatewayForwarder("http://stream.test")


async def test_the_event_is_posted_unchanged_as_the_system_caller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(202)

    env = event()
    await forwarder_over(handler, monkeypatch).forward(env)
    (req,) = seen
    assert (req.method, req.url.path) == ("POST", "/api/v1/internal/events")
    assert req.content.decode() == env.to_json()  # byte for byte what came off the queue
    assert req.headers["x-user-id"] == "llm-system"
    assert req.headers["x-tenant-roles"] == "llm-system"
    assert req.headers["x-tenant-id"] == str(TENANT)


@pytest.mark.parametrize("status", [408, 425, 429, 500, 502, 503])
async def test_a_transient_refusal_is_retried(status: int, monkeypatch: pytest.MonkeyPatch) -> None:
    fwd = forwarder_over(lambda r: httpx.Response(status), monkeypatch)
    with pytest.raises(ConnectionError):
        await fwd.forward(event())  # raised, so the message is not acked and the queue retries


async def test_a_timeout_or_dropped_connection_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow", request=request)

    with pytest.raises(httpx.HTTPError):
        await forwarder_over(down, monkeypatch).forward(event())


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
async def test_any_other_refusal_can_never_succeed_and_is_dead_lettered(
    status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """403 is the gateway before Platform sets our namespace (PL-11): loud, parked, not lost."""
    fwd = forwarder_over(lambda r: httpx.Response(status), monkeypatch)
    with pytest.raises(h.Poison):
        await fwd.forward(event())


async def test_a_refusal_alerts_and_logs_no_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    """OBS-2: ids, type and status only."""
    lines: list[tuple[str, dict[str, Any]]] = []

    class Rec:
        def error(self, name: str, **kw: Any) -> None:
            lines.append((name, kw))

        warning = info = error

    monkeypatch.setattr(forwarder, "log", Rec())
    env = event()
    fwd = forwarder_over(lambda r: httpx.Response(403), monkeypatch)
    with pytest.raises(h.Poison):
        await fwd.forward(env)
    ((name, fields),) = lines
    assert name == "ALERT stream_gateway_refused"
    assert fields == {"status": 403, "event_type": env.type, "event_id": str(env.id)}
    assert "do not log" not in str(lines)


async def test_a_tenant_that_is_not_a_uuid_is_dead_lettered_before_any_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called.append(1)
        return httpx.Response(200)

    with pytest.raises(h.Poison):
        await forwarder_over(handler, monkeypatch).forward(event("system"))
    assert called == []


def _services(**settings: object) -> h.ConsumerServices:
    settings.setdefault("environment", "test")
    s = Settings(**settings)
    container = build_container(s, FakePool("c", []), FakePool("g", []))  # type: ignore[arg-type]
    return build_consumer_services(s, container, object())  # type: ignore[arg-type]


def test_the_forwarder_is_a_queue_of_its_own_and_off_until_configured() -> None:
    spec = next(q for q in QUEUES if q.consumer == c.CONSUMER_STREAM_FORWARD)
    assert (spec.queue, spec.url_setting) == ("llm-generation-stream-q", "stream_queue_url")
    assert Settings(environment="test").stream_queue_url == ""  # not started by default


def test_the_gateway_address_builds_the_forwarder_and_its_absence_refuses_the_queue() -> None:
    assert _services().stream_forward is None
    on = _services(stream_base_url="http://stream.test")
    assert on.stream_forward is not None
    assert h.stream_forward(on, object()) is on.stream_forward  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="STREAM_BASE_URL"):
        h.stream_forward(_services(), object())  # type: ignore[arg-type]


def test_offboarding_receives_the_containers_valkey_cache() -> None:
    """The wiring the unit tests of ``OffboardTenant`` cannot see: the real cache is passed in."""
    container = build_container(
        Settings(environment="test", valkey_url="redis://localhost:1/0"),
        FakePool("c", []),  # type: ignore[arg-type]
        FakePool("g", []),  # type: ignore[arg-type]
    )
    assert container.scope.cache is not None
    assert container.corpus.offboard_tenant._tenant_cache is container.scope.cache
