"""Our usage-feed forwarder against the real Usage & Metering ingest (peers profile).

Chain under test, all real: OTLP body -> ``usage_feed.app.create_app`` (our code, in a TestClient)
-> eventcommon ``SNSPublisher`` -> peer-floci topic ``gateway-events`` (ap-south-1) -> SNS filter
``EventType=ModelCallCompleted`` + raw delivery -> queue ``gateway-usage-q`` -> the peer's own
``/ingest`` container -> peer Postgres database ``usage`` (``usage_events``, ``usage_counters``);
rejects land on ``gateway-usage-q-dlq`` (the consumer forwards them with a ``DLQReason`` attribute).

Seed method: none needed for the feed (the peer creates the tenant's period and counters on the
first record). SQL on the peer database is used for exactly two things, said where it happens:
reading the result rows, and (read-route test only) setting ``tenant_metering.entitlement_version``
because the real server answers 404 until an ENT-I1 read happened and the stack has no Entitlements
wired into usage-metering. Every tenant id is a fresh uuid4; its rows and its dead letters are
deleted afterwards.
"""

from __future__ import annotations

import asyncio
import copy
import json
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import asyncpg
import boto3
import httpx
import pytest
from botocore.config import Config
from eventcommon import Envelope, new_envelope
from eventcommon.publisher import SNSConfig, SNSPublisher
from fastapi.testclient import TestClient

from tests.peers.conftest import FLOCI_URL
from usage_feed.app import EVENT_TYPE, SOURCE, create_app, envelope_of
from usage_feed.record import UsageRecord

SAMPLE = Path(__file__).parents[1] / "data" / "usage_feed_otlp_sample.json"
REGION = "ap-south-1"
TOPIC = f"arn:aws:sns:{REGION}:000000000000:gateway-events"
DLQ = "gateway-usage-q-dlq"
POLL_S = 60
XFCC = (
    "URI=spiffe://cluster.local/ns/commercial/sa/commercial-entitlements"  # peer's default reader
)


def _sqs() -> Any:
    return boto3.client(
        "sqs",
        region_name=REGION,
        endpoint_url=FLOCI_URL,
        aws_access_key_id="test",
        aws_secret_access_key="test",
        config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 1}),
    )


def _new_publisher() -> SNSPublisher:
    return SNSPublisher(SNSConfig(topic_arn=TOPIC, region=REGION, endpoint_url=FLOCI_URL))


class Recorder:
    """Real ``SNSPublisher`` that also remembers the envelope ids it published."""

    def __init__(self) -> None:
        self.inner = _new_publisher()
        self.ids: list[str] = []

    async def publish(self, env: Envelope[Any]) -> None:
        await self.inner.publish(env)
        self.ids.append(str(env.id))


def _sql(dsn: str, sql: str, *args: Any) -> list[asyncpg.Record]:
    async def run() -> list[asyncpg.Record]:
        conn = await asyncpg.connect(dsn, timeout=5)
        try:
            return await conn.fetch(sql, *args)
        finally:
            await conn.close()

    return asyncio.run(run())


def _wait(fn: Callable[[], Any], what: str) -> Any:
    deadline = time.monotonic() + POLL_S
    while True:
        got = fn()
        if got:
            return got
        if time.monotonic() > deadline:
            pytest.fail(f"timeout {POLL_S}s waiting for {what}")
        time.sleep(1)


def _dead_letters(tenant: str, *, delete: bool = False) -> list[dict[str, Any]]:
    """Messages of ``tenant`` on the DLQ (peeked and made visible again; others' are left alone)."""
    sqs = _sqs()
    url = sqs.get_queue_url(QueueName=DLQ)["QueueUrl"]
    out: list[dict[str, Any]] = []
    handles: list[str] = []  # everything read stays hidden (30 s) until the walk is over
    for _ in range(50):
        msgs = sqs.receive_message(
            QueueUrl=url,
            MaxNumberOfMessages=10,
            VisibilityTimeout=30,
            MessageAttributeNames=["All"],
        ).get("Messages", [])
        if not msgs:
            break
        for m in msgs:
            attrs = m.get("MessageAttributes", {})
            if attrs.get("TenantID", {}).get("StringValue") != tenant:
                handles.append(m["ReceiptHandle"])
                continue
            data = json.loads(m["Body"])["data"]
            out.append(
                {
                    "reason": attrs["DLQReason"]["StringValue"],
                    "call_id": data["call_id"],
                    "data": data,
                }
            )
            if delete:
                sqs.delete_message(QueueUrl=url, ReceiptHandle=m["ReceiptHandle"])
            else:
                handles.append(m["ReceiptHandle"])
    for h in handles:
        sqs.change_message_visibility(QueueUrl=url, ReceiptHandle=h, VisibilityTimeout=0)
    return out


def _dead_letter_for(tenant: str, call_id: str) -> dict[str, Any]:
    return _wait(
        lambda: next((d for d in _dead_letters(tenant) if d["call_id"] == call_id), None),
        f"dead letter of {call_id}",
    )


def _record(tenant: str, **over: Any) -> UsageRecord:
    base: dict[str, Any] = {
        "call_id": str(uuid4()),
        "tenant_id": tenant,
        "payer": "tenant",
        "task_class": "draft",
        "capability": "draft-cap",
        "correlation_id": "corr-77",
        "model_profile": "draft",
        "backend": "model-X-1.2:Q",
        "tokens_in": 3,
        "tokens_out": 5,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
        "residency": "eu",
        "usage_reported": True,
    }
    return UsageRecord(**{**base, **over})


def _otlp(tenant: str, *, payer: str | None) -> tuple[dict[str, Any], dict[int, str]]:
    """The committed collector sample for ``tenant``: fresh call ids and end times (so a re-run is
    not deduplicated); ``payer`` replaces the fixture's ``payer-9`` when given. Returns the body and
    ``{span index: call id}`` for the spans whose call id was a uuid (span 4 keeps its non-uuid)."""
    body = copy.deepcopy(json.loads(SAMPLE.read_text()))
    ids: dict[int, str] = {}
    now = time.time_ns()
    spans = body["resourceSpans"][0]["scopeSpans"][0]["spans"]
    for i, span in enumerate(spans):
        span["endTimeUnixNano"] = str(now - 1_000_000_000 + i * 1_000_000)
        for a in span["attributes"]:
            if a["key"] == "tenant.id":
                a["value"]["stringValue"] = tenant
            elif a["key"] == "payer" and payer is not None:
                a["value"]["stringValue"] = payer
            elif a["key"] == "call.id" and a["value"]["stringValue"] != "not-a-uuid-123":
                a["value"]["stringValue"] = ids[i] = str(uuid4())
    return body, ids


@pytest.fixture(autouse=True)
def _floci_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """The emulator's credentials for eventcommon's boto clients (``test``/``test``)."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")


@pytest.fixture(scope="module")
def usage_dsn(peer_dsn: Callable[[str], str], peer_url: Callable[[str], str]) -> str:
    peer_url("usage-ingest")
    try:
        _sqs().get_queue_url(QueueName=DLQ)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"peer-floci queues are not reachable: {type(exc).__name__}")
    return peer_dsn("usage")


@pytest.fixture
def tenant(usage_dsn: str) -> Iterator[str]:
    t = str(uuid4())
    yield t
    # superuser, so RLS is bypassed; periods cascade to counters
    for table in ("usage_events", "usage_periods", "tenant_metering"):
        _sql(usage_dsn, f"DELETE FROM {table} WHERE tenant_id = $1::uuid", t)
    _dead_letters(t, delete=True)


def _events(dsn: str, tenant: str) -> list[asyncpg.Record]:
    return _sql(
        dsn,
        "SELECT call_id::text, tenant_id::text, tokens_in, tokens_out, backend, payer::text,"
        " model_profile, task_class, capability, correlation_id, residency"
        " FROM usage_events WHERE tenant_id = $1::uuid ORDER BY occurred_at",
        tenant,
    )


def _post(rec: Recorder, body: dict[str, Any]) -> httpx.Response:
    return TestClient(create_app(rec)).post("/v1/traces", content=json.dumps(body))


def test_forwarder_messages_are_ingested(usage_dsn: str, tenant: str) -> None:
    """Sample body (payer set to ``tenant``, as the Gateway's x-payer carries): each uuid span is
    stored with our tenant, call id, tokens and backend; the non-uuid span is dead-lettered; nothing
    else is. Seeds nothing (the peer creates the period); reads rows by SQL."""
    rec = Recorder()
    body, ids = _otlp(tenant, payer="tenant")
    r = _post(rec, body)
    assert (r.status_code, r.json()) == (200, {"partialSuccess": {}})
    assert len(rec.ids) == 6  # every span is a model call; our forwarder publishes all six

    rows = _wait(lambda: (x := _events(usage_dsn, tenant)) and len(x) >= 5 and x, "5 usage rows")
    by_call = {r["call_id"]: r for r in rows}
    assert set(by_call) == set(ids.values())
    chat0 = by_call[ids[0]]
    assert (chat0["tenant_id"], chat0["tokens_in"], chat0["tokens_out"]) == (tenant, 3, 5)
    assert (chat0["backend"], chat0["model_profile"], chat0["payer"]) == (
        "model-X-1.2:Q",
        "draft",
        "tenant",
    )
    assert (chat0["capability"], chat0["correlation_id"], chat0["residency"]) == (
        "draft-cap",
        "corr-77",
        "eu",
    )
    emb = by_call[ids[1]]  # embedding: no completion tokens, backend from embedding.model_name
    assert (emb["tokens_in"], emb["tokens_out"], emb["backend"]) == (2, 0, "model-X-1.2:Q")
    assert (by_call[ids[2]]["tokens_in"], by_call[ids[2]]["tokens_out"]) == (2, 5)
    rerank = by_call[ids[3]]  # reranker span: no token counts at all
    assert (rerank["tokens_in"], rerank["tokens_out"], rerank["backend"]) == (0, 0, "rerank")

    dead = _dead_letter_for(tenant, "not-a-uuid-123")  # the one span whose call id is not a uuid
    assert dead["reason"] == "invalid"
    assert [d["call_id"] for d in _dead_letters(tenant)] == ["not-a-uuid-123"]

    counters = _sql(
        usage_dsn,
        "SELECT used_tenant, used_platform, calls FROM usage_counters"
        " WHERE tenant_id = $1::uuid AND resource = 'llm_tokens'",
        tenant,
    )
    assert [tuple(c) for c in counters] == [(8 + 2 + 7 + 0 + 7, 0, 5)]


def test_fixture_payer_is_dead_lettered(usage_dsn: str, tenant: str) -> None:
    """CONTROL: the sample as committed carries ``payer-9``; the peer's schema allows only
    ``tenant`` or ``platform``, so the real ingest dead-letters those records as ``invalid`` and
    stores none, while our forwarder answers 200 (the docs say it passes the payer through)."""
    rec = Recorder()
    body, ids = _otlp(tenant, payer=None)
    assert _post(rec, body).status_code == 200
    dead = _dead_letter_for(tenant, ids[0])
    assert dead["reason"] == "invalid" and dead["data"]["payer"] == "payer-9"
    _wait(lambda: len(_dead_letters(tenant)) == 6, "all six spans dead-lettered")
    assert _events(usage_dsn, tenant) == []


def test_same_record_under_new_envelope_id_counts_once(usage_dsn: str, tenant: str) -> None:
    """At-least-once delivery: the same record published under two envelope ids is one row and one
    call in the counter (the peer dedupes on (month, call_id)); both envelopes are consumed (their
    ids are in the peer's ``processed_events`` ledger) and nothing is dead-lettered."""
    rec = Recorder()
    record = _record(tenant, tokens_in=11, tokens_out=13)
    asyncio.run(_publish_twice(rec, record))
    assert len(set(rec.ids)) == 2
    _wait(
        lambda: _sql(
            usage_dsn,
            "SELECT 1 FROM processed_events WHERE consumer = 'gateway-usage-q'"
            " AND event_id = ANY($1::uuid[]) HAVING count(*) = 2",
            rec.ids,
        ),
        "both envelopes in the inbox ledger",
    )
    rows = _events(usage_dsn, tenant)
    assert [(r["call_id"], r["tokens_in"], r["tokens_out"]) for r in rows] == [
        (record.call_id, 11, 13)
    ]
    counters = _sql(
        usage_dsn,
        "SELECT used_tenant, calls FROM usage_counters WHERE tenant_id = $1::uuid"
        " AND resource = 'llm_tokens'",
        tenant,
    )
    assert [tuple(c) for c in counters] == [(24, 1)]
    assert _dead_letters(tenant) == []


async def _publish_twice(rec: Recorder, record: UsageRecord) -> None:
    await rec.publish(envelope_of(record))
    await rec.publish(envelope_of(record))


def test_empty_backend_is_dead_lettered(usage_dsn: str, tenant: str) -> None:
    """Our forwarder never emits an empty backend (``record.py`` rejects it first), so this
    record is published straight through our ``envelope_of`` + ``SNSPublisher``. Real peer: DLQ
    reason ``invalid``, no usage row."""
    record = _record(tenant, backend="")
    asyncio.run(_new_publisher().publish(envelope_of(record)))
    assert _dead_letter_for(tenant, record.call_id)["reason"] == "invalid"
    assert _events(usage_dsn, tenant) == []


def test_content_field_is_dead_lettered(usage_dsn: str, tenant: str) -> None:
    """USG-INV-10: a record naming a content field (``prompt``) is dead-lettered with reason
    ``content`` (not ``invalid``) and stored nowhere. Published with our envelope helper and
    ``new_envelope`` since our forwarder cannot produce such a record."""
    record = _record(tenant)
    env = new_envelope(
        EVENT_TYPE,
        SOURCE,
        {**record.as_dict(), "prompt": "never"},
        tenant_id=tenant,
        correlation_id="x",
    )
    asyncio.run(_new_publisher().publish(env))
    assert _dead_letter_for(tenant, record.call_id)["reason"] == "content"
    assert _events(usage_dsn, tenant) == []


def test_usage_read_routes(usage_dsn: str, tenant: str, peer_url: Callable[[str], str]) -> None:
    """The real server's three read routes for a tenant the feed just metered.

    UM-O1 (operator: ``x-user-id`` uuid, ``x-tenant-roles: platform_operator``, ``x-tenant-id`` =
    path) shows the counter. UM-T1/UM-I1 answer 404 TENANT_NOT_METERED until an ENT-I1 read set
    ``tenant_metering.entitlement_version > 0`` (service.QueryService.View); nothing here performs
    that read, so the version is set BY SQL (superuser) and the same calls then answer 200. UM-I1
    reads the principal from ``X-Forwarded-Client-Cert`` (``URI=spiffe://...``), not from a header
    named like the env var: a missing or foreign principal is 403 CALLER_NOT_ADMITTED.
    """
    base = peer_url("usage-metering")
    rec = Recorder()
    record = _record(tenant, tokens_in=4, tokens_out=6)
    assert _post_record(rec, record)
    _wait(lambda: _events(usage_dsn, tenant), "usage row")
    t_hdr = {"x-tenant-id": tenant, "x-tenant-roles": "tenant_owner"}
    with httpx.Client(base_url=base, timeout=10) as c:
        op = c.get(
            f"/api/v1/operator/tenants/{tenant}/usage",
            headers={
                "x-tenant-id": tenant,
                "x-tenant-roles": "platform_operator",
                "x-user-id": str(uuid4()),
            },
        )
        assert op.status_code == 200
        counters = op.json()["periods"][0]["counters"]
        assert [(x["resource"], x["used"]) for x in counters] == [("llm_tokens", 10)]

        for resp in (
            c.get(f"/api/v1/tenants/{tenant}/usage", headers=t_hdr),
            c.get(
                f"/api/v1/internal/tenants/{tenant}/usage",
                headers={"X-Forwarded-Client-Cert": XFCC},
            ),
        ):
            assert (resp.status_code, resp.json()["errorCode"]) == (404, "TENANT_NOT_METERED")

        assert (
            c.get(f"/api/v1/internal/tenants/{tenant}/usage").json()["errorCode"]
            == "CALLER_NOT_ADMITTED"
        )
        other = {"X-Forwarded-Client-Cert": "URI=spiffe://cluster.local/ns/llm/sa/someone"}
        assert c.get(f"/api/v1/internal/tenants/{tenant}/usage", headers=other).status_code == 403
        assert (
            c.get(f"/api/v1/tenants/{tenant}/usage", headers={"x-tenant-id": tenant}).status_code
            == 403
        )

        _sql(
            usage_dsn,
            "UPDATE tenant_metering SET entitlement_version = 1,"
            ' effective_limits = \'{"llm_token_quota_monthly":{"value":1000}}\'::jsonb'
            " WHERE tenant_id = $1::uuid",
            tenant,
        )
        t1 = c.get(f"/api/v1/tenants/{tenant}/usage", headers=t_hdr)
        i1 = c.get(
            f"/api/v1/internal/tenants/{tenant}/usage", headers={"X-Forwarded-Client-Cert": XFCC}
        )
        assert (t1.status_code, i1.status_code) == (200, 200), (t1.text, i1.text)
        print("UM-T1 BODY", t1.text)
        assert {k: v for k, v in t1.json().items() if k != "freshness"} == {
            k: v for k, v in i1.json().items() if k != "freshness"
        }


def _post_record(rec: Recorder, record: UsageRecord) -> bool:
    asyncio.run(rec.publish(envelope_of(record)))
    return True
