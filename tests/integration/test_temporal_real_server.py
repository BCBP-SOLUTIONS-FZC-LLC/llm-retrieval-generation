"""The Temporal adapter against a REAL dev server (the unit tests drive a fake client).

Needs Docker (``temporalio/temporal:latest``, ``server start-dev``) or ``RAG_TEST_TEMPORAL_ADDRESS``
(a server with the ``llm-generation`` namespace). A dummy ``GenerationWorkflow`` stands in for the
Worker Pool's: it records signals and ends on ``cancel``.
"""

from __future__ import annotations

import asyncio
import os
import socket
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from temporalio import workflow
from temporalio.client import Client
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from rag.application.workflows.ports import (
    SIGNAL_APPROVE,
    SIGNAL_CANCEL,
    SIGNAL_RESUME,
    SIGNAL_REVISE,
    StartOutcome,
    StartRequest,
)
from rag.domain.shared.errors import DomainError, ErrorCode
from rag.infrastructure.temporal.client import TemporalWorkflowClient

pytestmark = pytest.mark.integration

NAMESPACE = "llm-generation"
QUEUE = "g-temporal-test"


@workflow.defn(name="GenerationWorkflow")
class DummyGeneration:
    def __init__(self) -> None:
        self.seen: list[str] = []
        self.done = False

    @workflow.run
    async def run(self, run_input: dict[str, Any]) -> list[str]:
        await workflow.wait_condition(lambda: self.done)
        return self.seen

    @workflow.signal(name="approve_outline")
    def approve(self, payload: dict[str, Any]) -> None:
        self.seen.append(f"approve:{payload}")

    @workflow.signal(name="revise_outline")
    def revise(self, payload: dict[str, Any]) -> None:
        self.seen.append(f"revise:{payload}")

    @workflow.signal(name="resume")
    def resume(self) -> None:
        self.seen.append("resume")

    @workflow.signal(name="cancel")
    def cancel(self, payload: dict[str, Any]) -> None:
        self.seen.append(f"cancel:{payload}")
        self.done = True


@pytest.fixture(scope="module")
def address() -> Iterator[str]:
    if addr := os.environ.get("RAG_TEST_TEMPORAL_ADDRESS"):
        yield addr
        return
    pytest.importorskip("testcontainers.core.container")
    from testcontainers.core.container import DockerContainer

    try:
        c = (
            DockerContainer("temporalio/temporal:latest")
            .with_command(f"server start-dev --ip 0.0.0.0 --namespace {NAMESPACE}")
            .with_exposed_ports(7233)
        )
        with c:
            yield f"{c.get_container_host_ip()}:{c.get_exposed_port(7233)}"
    except Exception as exc:  # no Docker daemon
        pytest.skip(f"Docker unavailable: {exc}")


async def _connect(address: str) -> Client:
    last: Exception | None = None
    for _ in range(60):  # the namespace registers a moment after the port opens
        try:
            client = await Client.connect(address, namespace=NAMESPACE)
            await client.service_client.check_health()
            return client
        except Exception as exc:
            last = exc
            await asyncio.sleep(0.5)
    raise AssertionError(f"server not ready: {last}")


@asynccontextmanager
async def worker(address: str) -> AsyncIterator[Client]:
    client = await _connect(address)
    async with Worker(
        client,
        task_queue=QUEUE,
        workflows=[DummyGeneration],
        workflow_runner=UnsandboxedWorkflowRunner(),
    ):
        yield client


def adapter(address: str, **kw: Any) -> TemporalWorkflowClient:
    return TemporalWorkflowClient(
        lambda: Client.connect(address, namespace=NAMESPACE, lazy=True), **kw
    )


def req(wid: str, *, restart: bool = False) -> StartRequest:
    return StartRequest(wid, "GenerationWorkflow", QUEUE, {"tenant_id": "t"}, restart=restart)


async def test_start_signal_is_running_and_cancel(address: str) -> None:
    wid = f"{uuid.uuid4()}"
    async with worker(address) as raw:
        a = adapter(address)
        assert await a.start(req(wid)) is StartOutcome.STARTED
        assert await a.is_running(wid) is True
        await a.signal(wid, SIGNAL_APPROVE, {"outline_version": 1})
        await a.signal(wid, SIGNAL_REVISE, {"outline_version": 2, "sections": []})
        await a.signal(wid, SIGNAL_RESUME)
        await a.signal(wid, SIGNAL_CANCEL, {"reason": "r"})
        seen = await raw.get_workflow_handle(wid).result()
        assert [s.split(":")[0] for s in seen] == ["approve", "revise", "resume", "cancel"]
        assert await a.is_running(wid) is False


async def test_duplicate_start_running_and_closed(address: str) -> None:
    wid = f"{uuid.uuid4()}"
    async with worker(address) as raw:
        a = adapter(address)
        assert await a.start(req(wid)) is StartOutcome.STARTED
        assert await a.start(req(wid)) is StartOutcome.ALREADY_STARTED
        assert await a.start(req(wid, restart=True)) is StartOutcome.ALREADY_STARTED
        await a.signal(wid, SIGNAL_CANCEL, {"reason": "r"})
        await raw.get_workflow_handle(wid).result()
        assert await a.start(req(wid)) is StartOutcome.ALREADY_STARTED  # REJECT_DUPLICATE
        assert await a.start(req(wid, restart=True)) is StartOutcome.STARTED  # a new run
        assert await a.is_running(wid) is True
        await a.signal(wid, SIGNAL_CANCEL, {"reason": "r"})


async def test_signal_and_describe_of_a_missing_workflow(address: str) -> None:
    async with worker(address):
        a = adapter(address)
        wid = f"{uuid.uuid4()}"
        assert await a.is_running(wid) is False
        with pytest.raises(DomainError) as e:
            await a.signal(wid, SIGNAL_RESUME)
        assert e.value.code is ErrorCode.WORKFLOW_ENGINE_UNAVAILABLE


async def test_signal_to_a_closed_workflow(address: str) -> None:
    wid = f"{uuid.uuid4()}"
    async with worker(address) as raw:
        a = adapter(address)
        await a.start(req(wid))
        await a.signal(wid, SIGNAL_CANCEL, {"reason": "r"})
        await raw.get_workflow_handle(wid).result()
        with pytest.raises(DomainError) as e:
            await a.signal(wid, SIGNAL_RESUME)
        assert e.value.code is ErrorCode.WORKFLOW_ENGINE_UNAVAILABLE


async def test_wrong_namespace_is_unavailable_not_not_running(address: str) -> None:
    a = TemporalWorkflowClient(lambda: Client.connect(address, namespace="nope", lazy=True))
    with pytest.raises(DomainError) as e:
        await a.is_running("x")
    assert e.value.code is ErrorCode.WORKFLOW_ENGINE_UNAVAILABLE
    with pytest.raises(DomainError):
        await a.start(req("x"))


async def test_unreachable_address_fails_closed_at_first_call_not_at_connect() -> None:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listens here now
    a = adapter(f"127.0.0.1:{port}", timeout_seconds=0.5)
    t0 = time.monotonic()
    with pytest.raises(DomainError) as e:
        await a.is_running("x")
    assert e.value.code is ErrorCode.WORKFLOW_ENGINE_UNAVAILABLE
    assert time.monotonic() - t0 < 10


async def test_a_server_that_accepts_and_never_answers_times_out() -> None:
    async def hold(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        await asyncio.sleep(60)

    server = await asyncio.start_server(hold, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    a = adapter(f"127.0.0.1:{port}", timeout_seconds=0.5)
    t0 = time.monotonic()
    try:
        for call in (
            a.is_running("x"),
            a.signal("x", SIGNAL_RESUME),
            a.start(req("x")),
        ):
            with pytest.raises(DomainError) as e:
                await asyncio.wait_for(call, 30)
            assert e.value.code is ErrorCode.WORKFLOW_ENGINE_UNAVAILABLE
        assert time.monotonic() - t0 < 25
    finally:
        server.close()
