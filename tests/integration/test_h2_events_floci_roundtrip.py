"""Outbox -> real relay -> floci SNS -> floci SQS -> real consumer -> ledger, end to end.

What is real: a Postgres 19 (testcontainers, or ``RAG_TEST_PG_DSN_BASE``) migrated by
``migrate_all`` and used through the service's own pools and ``PgTransactionRunner``;
``OutboxEventPublisher``; ``start_relays`` (eventcommon ``Runner`` + ``SNSPublisher`` +
``RoutingPublisher``); floci's SNS topics from ``scripts/init-floci.sh`` and a throwaway SQS queue
subscribed to them with raw delivery (as the init script's probe queue is); ``build_consumer``
(eventcommon ``SQSConsumer``) with the real ``member_revoked`` handler and the real
``eventcommon.inbox.Store`` ledger on ``processed_events``.

What is not: the ``EvictRevokedMember`` use case's two cache ports are the recording fake from
``tests/support_events.py`` (this proves the delivery and ledger path, not Valkey), and the inbound
``MembershipRevoked`` is published by this test (IAM is not here).

Skips, with a reason, when floci or Docker is unreachable. ``RAG_TEST_FLOCI_URL`` overrides the
endpoint. Every queue created here is deleted afterwards.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Callable, Iterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import boto3
import pytest
from botocore.config import Config
from eventcommon import new_envelope
from eventcommon.consumer import DLQConfig, SQSDLQPublisher
from eventcommon.publisher import SNSPublisher
from pgcommon import Pool
from tests.support_events import FakeMemberCaches

from rag.application.events import contracts as c
from rag.application.events.consumers import EvictRevokedMember
from rag.application.shared.events import DomainEvent
from rag.infrastructure.config import Settings
from rag.infrastructure.events import consumers as h
from rag.infrastructure.events.config import sns_config
from rag.infrastructure.events.publisher import EVENT_SOURCE, OutboxEventPublisher
from rag.infrastructure.events.relay import start_relays
from rag.infrastructure.events.runtime import QueueSpec, build_consumer
from rag.infrastructure.persistence.migrate import migrate_all
from rag.infrastructure.persistence.pools import pool_config
from rag.infrastructure.persistence.transactions import PgTransactionRunner

pytestmark = pytest.mark.integration

FLOCI_URL = os.environ.get("RAG_TEST_FLOCI_URL", "http://localhost:4568")
REGION, ACCOUNT = "eu-west-1", "000000000000"
GEN_TOPIC = f"arn:aws:sns:{REGION}:{ACCOUNT}:llm-generation-events"
IDX_TOPIC = f"arn:aws:sns:{REGION}:{ACCOUNT}:llm-index-events"
LOGIN, PASSWORD = "rag_h2_login", "h2-pw"
TENANT = UUID("0a3f0000-0000-7000-8000-0000000000a1")


def _aws(service: str) -> Any:
    return boto3.client(
        service,
        region_name=REGION,
        endpoint_url=FLOCI_URL,
        aws_access_key_id="test",
        aws_secret_access_key="test",
        config=Config(connect_timeout=3, read_timeout=30, retries={"max_attempts": 1}),
    )


@pytest.fixture(scope="module", autouse=True)
def floci_env() -> Iterator[None]:
    """The emulator's credentials for eventcommon's clients, and a reachability gate."""
    saved = {k: os.environ.get(k) for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")}
    os.environ["AWS_ACCESS_KEY_ID"] = os.environ["AWS_SECRET_ACCESS_KEY"] = "test"
    try:
        arns = {t["TopicArn"] for t in _aws("sns").list_topics()["Topics"]}
    except Exception as exc:
        pytest.skip(f"floci SNS not reachable at {FLOCI_URL}: {exc!r}")
    if not {GEN_TOPIC, IDX_TOPIC} <= arns:
        pytest.skip("floci topics from scripts/init-floci.sh are missing")
    yield
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


@pytest.fixture(scope="module")
def pg_base() -> Iterator[str]:
    if external := os.environ.get("RAG_TEST_PG_DSN_BASE"):
        yield external
        return
    pytest.importorskip("testcontainers.postgres")
    from testcontainers.postgres import PostgresContainer

    try:
        container = PostgresContainer("postgres:19-alpine", username="test", password="test")
        container.start()
    except Exception as exc:  # no Docker daemon
        pytest.skip(f"Docker unavailable: {exc}")
    yield f"postgresql://test:test@{container.get_container_host_ip()}:{container.get_exposed_port(5432)}"
    container.stop()


@pytest.fixture
async def gen_pool(pg_base: str) -> AsyncIterator[tuple[Pool, str]]:
    """A migrated ``llm_generation`` pool logged in as a non-superuser member of ``rag_app``."""
    dbs = {"corpus": "h2_corpus", "generation": "h2_generation"}
    admin = await asyncpg.connect(f"{pg_base}/postgres")
    for db in dbs.values():
        await admin.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        await admin.execute(f"CREATE DATABASE {db}")
    await admin.close()
    admin_dsns = {k: f"{pg_base}/{db}" for k, db in dbs.items()}
    await migrate_all(
        Settings(
            environment="test",
            corpus_migration_database_url=admin_dsns["corpus"],
            generation_migration_database_url=admin_dsns["generation"],
        )
    )
    conn = await asyncpg.connect(admin_dsns["generation"])
    await conn.execute(
        f"DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{LOGIN}') THEN "
        f"CREATE ROLE {LOGIN} LOGIN PASSWORD '{PASSWORD}' IN ROLE rag_app; END IF; END $$"
    )
    await conn.close()
    host = pg_base.split("@", 1)[1]
    app_dsn = f"postgresql://{LOGIN}:{PASSWORD}@{host}/{dbs['generation']}"
    settings = Settings(environment="test")
    pool = await Pool.create(
        pool_config(app_dsn, "generation", settings, max_conns=4, pgbouncer=False)
    )
    yield pool, admin_dsns["generation"]
    await pool.drain_and_close()


@pytest.fixture
def make_queue() -> Iterator[Callable[[], str]]:
    """Create a queue subscribed (raw delivery) to both outbound topics; delete it afterwards."""
    sqs, sns = _aws("sqs"), _aws("sns")
    made: list[tuple[str, list[str]]] = []
    dlqs: list[str] = []

    def make() -> str:
        name = f"h2-{uuid4().hex[:10]}"
        # SQSConsumer refuses to start on a queue with no RedrivePolicy: give it a DLQ, as
        # scripts/init-floci.sh does for the real inbound queues
        sqs.create_queue(QueueName=f"{name}-dlq")
        sqs.create_queue(QueueName=name)
        redrive = {
            "deadLetterTargetArn": f"arn:aws:sqs:{REGION}:{ACCOUNT}:{name}-dlq",
            "maxReceiveCount": "5",
        }
        sqs.set_queue_attributes(
            QueueUrl=f"{FLOCI_URL}/{ACCOUNT}/{name}",
            Attributes={"RedrivePolicy": json.dumps(redrive)},
        )
        dlqs.append(f"{FLOCI_URL}/{ACCOUNT}/{name}-dlq")
        # floci hands back http://floci:4566/... (FLOCI_HOSTNAME); the host needs its own port
        url = f"{FLOCI_URL}/{ACCOUNT}/{name}"
        arn = f"arn:aws:sqs:{REGION}:{ACCOUNT}:{name}"
        subs = [
            sns.subscribe(
                TopicArn=topic,
                Protocol="sqs",
                Endpoint=arn,
                Attributes={"RawMessageDelivery": "true"},
            )["SubscriptionArn"]
            for topic in (GEN_TOPIC, IDX_TOPIC)
        ]
        made.append((url, subs))
        return url

    yield make
    for url, subs in made:
        for sub in subs:
            sns.unsubscribe(SubscriptionArn=sub)
        sqs.delete_queue(QueueUrl=url)
    for url in dlqs:
        sqs.delete_queue(QueueUrl=url)


async def _eventually(check: Callable[[], Any], what: str, timeout: float = 30.0) -> Any:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        value = await asyncio.to_thread(check)  # boto3 is blocking; an async check returns a coro
        if asyncio.iscoroutine(value):
            value = await value
        if value:
            return value
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.25)


def _receive_all(queue_url: str) -> list[dict[str, Any]]:
    sqs = _aws("sqs")
    got = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10, WaitTimeSeconds=1)
    return [json.loads(m["Body"]) for m in got.get("Messages", [])]


async def test_outbox_row_is_relayed_to_floci_sns_and_arrives_on_a_subscribed_queue(
    gen_pool: tuple[Pool, str],
    make_queue: Callable[[], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool, admin_dsn = gen_pool
    monkeypatch.setenv("OUTBOX_POLL_INTERVAL", "200ms")
    queue = make_queue()
    settings = Settings(
        environment="test",
        aws_endpoint_url=FLOCI_URL,
        generation_topic_arn=GEN_TOPIC,
        index_topic_arn=IDX_TOPIC,
    )
    payload = c.payload_of(
        c.OutlineReady("8a11", "5c1c", 2, 12, "2026-10-30T08:40:00Z", tender_id="d1d1")
    )
    event = DomainEvent(c.OUTLINE_READY, TENANT, "tenders/d1d1", payload, correlation_id="corr-h2")

    # the state change and its event share one transaction: the row is there after commit
    await PgTransactionRunner(pool).run_in_tx(lambda tx: OutboxEventPublisher().publish(tx, event))
    admin = await asyncpg.connect(admin_dsn)
    try:
        assert await admin.fetchval("SELECT count(*) FROM outbox_events") == 1
        relays = start_relays(settings, {"generation": pool})
        try:
            bodies: list[dict[str, Any]] = []

            def collect() -> list[dict[str, Any]]:
                bodies.extend(_receive_all(queue))
                return bodies

            await _eventually(collect, "the relayed event on the subscribed queue")
            assert len(bodies) == 1
            env = bodies[0]
            assert env["type"] == c.OUTLINE_READY
            assert env["source"] == EVENT_SOURCE
            assert env["tenant_id"] == str(TENANT)
            assert env["subject"] == "tenders/d1d1"
            assert env["data"] == payload  # identifiers only: exactly the contract's fields (OBS-2)
            # the row is consumed from the outbox once published
            await _eventually(
                lambda: _published(admin_dsn), "the outbox row to be marked published"
            )
        finally:
            await relays.stop()
    finally:
        await admin.close()


async def _published(dsn: str) -> bool:
    conn = await asyncpg.connect(dsn)
    try:
        return bool(
            await conn.fetchval("SELECT bool_and(published_at IS NOT NULL) FROM outbox_events")
        )
    finally:
        await conn.close()


async def test_a_consumer_reads_the_message_from_sqs_and_a_redelivery_is_applied_once(
    gen_pool: tuple[Pool, str],
    make_queue: Callable[[], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool, admin_dsn = gen_pool
    monkeypatch.setenv("SQS_WAIT_SECONDS", "1")
    queue = make_queue()
    caches = FakeMemberCaches()
    services = SimpleNamespace(
        membership_revoked=EvictRevokedMember(scope=caches, user_context=caches)
    )
    settings = Settings(environment="test", aws_endpoint_url=FLOCI_URL, document_queue_url=queue)
    deliveries: list[str] = []

    def counting(svc: Any, store: Any) -> Any:
        inner = h.member_revoked(svc, store)

        async def handle(env: Any) -> None:
            deliveries.append(env.id)  # every delivery the real consumer hands the real handler
            await inner(env)

        return handle

    spec = QueueSpec("h2", "document_queue_url", "h2-membership", counting)
    dlq = SQSDLQPublisher(
        DLQConfig(region=REGION, endpoint_url=FLOCI_URL, consumer_name="h2-membership")
    )
    consumer = build_consumer(settings, spec, services, pool, dlq)  # type: ignore[arg-type]
    task = asyncio.create_task(consumer.start())

    user, other = uuid4(), uuid4()
    first = new_envelope(
        c.MEMBERSHIP_REVOKED, "someone-else", {"user_id": str(user)}, tenant_id=str(TENANT)
    )
    second = new_envelope(
        c.MEMBERSHIP_REVOKED, "someone-else", {"user_id": str(other)}, tenant_id=str(TENANT)
    )
    sns = SNSPublisher(sns_config(settings, GEN_TOPIC))
    admin = await asyncpg.connect(admin_dsn)
    try:
        await sns.publish(first)
        await sns.publish(first)  # the same envelope id delivered again (SNS/SQS are at-least-once)
        await sns.publish(second)  # a marker: once it is applied the duplicate has been seen too

        await _eventually(lambda: len(caches.user_entries) >= 2, "both distinct events applied")

        def drained() -> bool:
            a = _aws("sqs").get_queue_attributes(
                QueueUrl=queue,
                AttributeNames=[
                    "ApproximateNumberOfMessages",
                    "ApproximateNumberOfMessagesNotVisible",
                ],
            )["Attributes"]
            return all(int(v) == 0 for v in a.values())

        await _eventually(drained, "the queue to be empty (every delivery acknowledged)")
        await asyncio.sleep(1.0)  # a late redelivery would show up here

        assert sorted(deliveries) == sorted([first.id, first.id, second.id])  # it WAS redelivered
        assert sorted(caches.user_entries) == sorted([(TENANT, user), (TENANT, other)])
        assert caches.scope_drops == [TENANT, TENANT]  # one per applied event, not per delivery
        rows = await admin.fetch(
            "SELECT consumer, event_id FROM processed_events ORDER BY event_id"
        )
        assert sorted((r["consumer"], str(r["event_id"])) for r in rows) == sorted(
            ("h2-membership", e.id) for e in (first, second)
        )
    finally:
        await admin.close()
        await sns.close()
        await consumer.stop()
        await asyncio.gather(task, return_exceptions=True)
        await dlq.close()


NOTIFICATION_TYPES = [
    c.OUTLINE_READY,
    c.GENERATION_COMPLETED,
    c.ARTEFACT_REGENERATED,
    c.GENERATION_FAILED,
    c.GENERATION_SUSPENDED,
]


async def test_generation_suspended_is_relayed_with_its_event_type_attribute_and_a_filter_works(
    gen_pool: tuple[Pool, str],
    make_queue: Callable[[], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C-LLM-2: Notification's queue filters on ``EventType``; the real relay must set it."""
    pool, _ = gen_pool
    monkeypatch.setenv("OUTBOX_POLL_INTERVAL", "200ms")
    queue = make_queue()
    sns = _aws("sns")
    arn = f"arn:aws:sqs:{REGION}:{ACCOUNT}:{queue.rsplit('/', 1)[1]}"
    subs = [
        s["SubscriptionArn"]
        for s in sns.list_subscriptions_by_topic(TopicArn=GEN_TOPIC)["Subscriptions"]
        if s["Endpoint"] == arn
    ]
    assert len(subs) == 1
    sns.set_subscription_attributes(
        SubscriptionArn=subs[0],
        AttributeName="FilterPolicy",
        AttributeValue=json.dumps({"EventType": NOTIFICATION_TYPES}),
    )
    settings = Settings(
        environment="test",
        aws_endpoint_url=FLOCI_URL,
        generation_topic_arn=GEN_TOPIC,
        index_topic_arn=IDX_TOPIC,
    )
    suspended = c.GenerationSuspended(
        "8a11",
        "7b3e",
        "5c1c",
        c.RunFailureReason.QUOTA_EXHAUSTED,
        3,
        8,
        tender_id="d1d1",
        recipients=[c.Recipient("user", "u-1")],
    )
    started = c.build_event(TENANT, "tenders/d1d1", _a_started_event(), correlation_id="")
    wanted = c.build_event(TENANT, "tenders/d1d1", suspended, correlation_id="corr-h2")

    def run(tx: Any) -> Any:
        async def both() -> None:
            await OutboxEventPublisher().publish(tx, started)
            await OutboxEventPublisher().publish(tx, wanted)

        return both()

    await PgTransactionRunner(pool).run_in_tx(run)
    relays = start_relays(settings, {"generation": pool})
    try:
        got: list[dict[str, Any]] = []

        def collect() -> list[dict[str, Any]]:
            resp = _aws("sqs").receive_message(
                QueueUrl=queue,
                MaxNumberOfMessages=10,
                WaitTimeSeconds=1,
                MessageAttributeNames=["All"],
            )
            got.extend(resp.get("Messages", []))
            return got

        await _eventually(collect, "GenerationSuspended on the filtered queue")
        await asyncio.sleep(1.5)  # a wrongly passed GenerationStarted would arrive by now
        collect()
    finally:
        await relays.stop()
    assert len(got) == 1, [json.loads(m["Body"])["type"] for m in got]
    env = json.loads(got[0]["Body"])
    assert env["type"] == c.GENERATION_SUSPENDED
    assert got[0]["MessageAttributes"]["EventType"]["StringValue"] == c.GENERATION_SUSPENDED
    assert env["data"] == c.payload_of(suspended)
    assert env["data"]["recipients"] == [{"kind": "user", "id": "u-1"}]


def _a_started_event() -> Any:
    """A generation event outside Notification's filter (``GenerationCancelled``)."""
    return c.GenerationCancelled("8a11", "7b3e", "5c1c", "superseded", 1, 2, True)


class _RecordingResumer:
    available = True

    def __init__(self) -> None:
        self.resumed: list[Any] = []

    async def resume(self, run: Any) -> None:
        self.resumed.append(run)


async def test_a_glue_framed_tenant_quota_restored_off_sqs_resumes_a_suspended_run(
    gen_pool: tuple[Pool, str],
    make_queue: Callable[[], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Usage & Metering's real sample -> SQS -> ``GlueDecodeCodec`` -> ``quota_resume`` -> real
    ``PgRunDirectory`` and ledger. The resumer is a recorder (W-7 itself is tested elsewhere)."""
    from pathlib import Path

    from rag.application.events.consumers import ResumeSuspendedRuns
    from rag.infrastructure.events.runtime import QUEUES
    from rag.infrastructure.persistence.generation.ops import PgRunDirectory

    pool, admin_dsn = gen_pool
    monkeypatch.setenv("SQS_WAIT_SECONDS", "1")
    queue = make_queue()
    sample = json.loads(Path("tests/data/tenant_quota_restored_glue_envelope.json").read_text())
    tenant, tender, artefact, run_id, principal = (
        UUID(sample["tenant_id"]),
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    admin = await asyncpg.connect(admin_dsn)
    try:
        await admin.execute("SET session_replication_role = replica")
        await admin.execute(
            "INSERT INTO artefacts (id, tenant_id, tender_id, kind, capability, created_by, "
            "status) VALUES ($1, $2, $3, 'document', 'technical_proposal', $4, 'generating')",
            artefact, tenant, tender, principal,
        )  # fmt: skip
        await admin.execute(
            "INSERT INTO generation_runs (id, artefact_id, tenant_id, tender_id, principal_id, "
            "origin, workflow_id, run_input, requested_mode, effective_mode, eligibility_state, "
            "domain_profile_version, language_pack_version, status, failure_reason, suspended_at) "
            "VALUES ($1, $2, $3, $4, $5, 'original', $6, '{}'::jsonb, 'assistance', 'assistance', "
            "'GENERATABLE', 'dp-1', 'lp-1', 'suspended', 'quota_exhausted', now())",
            run_id, artefact, tenant, tender, principal, f"wf-{artefact}",
        )  # fmt: skip
        resumer = _RecordingResumer()
        services = SimpleNamespace(
            quota_resume=ResumeSuspendedRuns(
                PgTransactionRunner(pool), PgRunDirectory(), resumer, 10
            )
        )
        usage = next(q for q in QUEUES if q.queue == "usage-rag-q")
        assert usage.glue  # the production spec, not a copy of it
        settings = Settings(environment="test", aws_endpoint_url=FLOCI_URL, usage_queue_url=queue)
        dlq = SQSDLQPublisher(
            DLQConfig(region=REGION, endpoint_url=FLOCI_URL, consumer_name=usage.consumer)
        )
        consumer = build_consumer(settings, usage, services, pool, dlq)  # type: ignore[arg-type]
        task = asyncio.create_task(consumer.start())
        try:
            for _ in range(2):  # at-least-once: the same message delivered twice
                _aws("sqs").send_message(QueueUrl=queue, MessageBody=json.dumps(sample))
            await _eventually(lambda: len(resumer.resumed) >= 1, "the suspended run resumed")
            await asyncio.sleep(1.5)  # the duplicate must be ledgered, not applied again
            assert [r.run_id for r in resumer.resumed] == [run_id]
            assert resumer.resumed[0].principal_id == principal
            rows = await admin.fetch("SELECT consumer, event_id FROM processed_events")
            assert [(r["consumer"], str(r["event_id"])) for r in rows] == [
                (usage.consumer, sample["id"])
            ]
        finally:
            await consumer.stop()
            await asyncio.gather(task, return_exceptions=True)
            await dlq.close()
    finally:
        await admin.close()
