"""The profile client's transport (Tender HLD §7.3, LLD rev 2.156): route, reads and outcomes.

Over an in-memory transport. The body is not under test here: ``pack_codec`` still reads our old
wrapper (LLD rev 2.151), so a good answer is a bundle encoded the way the codec writes it.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

import httpx
import pytest
from tests.support_logs import RecordingLog
from tests.support_retrieval import bundle

from rag.application.packs.resolve import resolve_or_default
from rag.domain.packs.profile import PLATFORM_DEFAULT_BUNDLE, PackUnavailable, PackVersionNotFound
from rag.domain.shared.errors import DomainError, ErrorCode
from rag.infrastructure.cache.invalidation import ValkeyProfileCache
from rag.infrastructure.tender.pack_codec import bundle_to_dict
from rag.infrastructure.tender.packs import HttpPackResolver, ValkeyPackCache

TENANT = UUID("11111111-1111-4111-8111-111111111111")
NOT_FOUND = {"type": "about:blank", "status": 404, "errorCode": "PROFILE_VERSION_NOT_FOUND"}
Handler = Callable[[httpx.Request], httpx.Response]


def _resolver(handler: Handler, cache: ValkeyPackCache | None = None) -> HttpPackResolver:
    r = HttpPackResolver("http://tender.test", cache, backoff=(0.0, 0.0))
    r._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://tender.test"
    )
    return r


class Recorder:
    """Counts and keeps what a handler was asked, and answers with ``answer``."""

    def __init__(self, answer: Callable[[], httpx.Response]) -> None:
        self.answer, self.requests = answer, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.answer()


def _ok() -> httpx.Response:
    return httpx.Response(200, json=bundle_to_dict(bundle()))


class DictKV:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        self.data[key] = value

    async def delete(self, *keys: str) -> None:
        for key in keys:
            self.data.pop(key, None)


# --- the route and the two reads ---------------------------------------------------------------


async def test_a_latest_read_asks_the_domains_profile_with_no_version_at_all() -> None:
    rec = Recorder(_ok)
    await _resolver(rec).resolve(TENANT, domain="civil")
    (request,) = rec.requests
    assert request.url.path == f"/api/v1/internal/tenants/{TENANT}/domains/civil/profile"
    assert request.url.params.multi_items() == []  # neither `version` nor `held_version`
    assert request.headers["x-tenant-id"] == str(TENANT)


async def test_a_pinned_read_names_the_version_and_never_holds_one() -> None:
    rec = Recorder(_ok)
    await _resolver(rec).resolve(TENANT, domain="civil", pinned_version="v1+q3")
    (request,) = rec.requests
    assert request.url.params.multi_items() == [("version", "v1+q3")]  # both would be a 400


@pytest.mark.parametrize(
    "domain",
    [
        "..",
        ".",
        "../x",
        "a/b",
        "a:b",
        "x?y",
        "x#z",
        "a b",
        "-x",
        ".hidden",
        "a\x00b",
        "é",
        "x" * 257,
    ],
)
async def test_a_domain_that_is_not_a_key_is_refused_before_anything_is_asked(domain: str) -> None:
    """``..`` is collapsed by the HTTP client and would climb a path level; ``:`` breaks the key."""
    rec = Recorder(_ok)
    with pytest.raises(PackUnavailable):
        await _resolver(rec).resolve(TENANT, domain=domain)
    assert rec.requests == []


@pytest.mark.parametrize("domain", ["tender", "civil.eng-2", "A_b", "9x", "x" * 256])
async def test_a_domain_key_is_one_path_segment(domain: str) -> None:
    rec = Recorder(_ok)
    await _resolver(rec).resolve(TENANT, domain=domain)
    (request,) = rec.requests
    assert request.url.path == f"/api/v1/internal/tenants/{TENANT}/domains/{domain}/profile"


async def test_with_no_domain_nothing_is_asked() -> None:
    rec = Recorder(_ok)
    for domain in (None, ""):
        with pytest.raises(PackUnavailable):
            await _resolver(rec).resolve(TENANT, domain=domain)
    assert rec.requests == []


# --- the outcomes ------------------------------------------------------------------------------


async def test_a_pinned_version_the_service_does_not_hold_is_final_and_never_retried() -> None:
    rec = Recorder(lambda: httpx.Response(404, json=NOT_FOUND))
    with pytest.raises(PackVersionNotFound) as caught:
        await _resolver(rec).resolve(TENANT, domain="civil", pinned_version="gone")
    assert not isinstance(caught.value, PackUnavailable) and len(rec.requests) == 1


async def test_a_missing_version_is_an_answer_and_never_trips_the_breaker() -> None:
    answers = [httpx.Response(404, json=NOT_FOUND)] * 8 + [_ok()]
    rec = Recorder(lambda: answers[len(rec.requests) - 1])
    r = _resolver(rec)
    for _ in range(8):  # more than the breaker's five consecutive failures
        with pytest.raises(PackVersionNotFound):
            await r.resolve(TENANT, domain="civil", pinned_version="gone")
    assert (await r.resolve(TENANT, domain="civil")).domain_profile.version == "dp-1"


@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_a_refusal_is_not_retried_and_is_unavailable_never_a_missing_version(
    status: int,
) -> None:
    rec = Recorder(lambda: httpx.Response(status, json={"status": status}))
    with pytest.raises(PackUnavailable) as caught:
        await _resolver(rec).resolve(TENANT, domain="civil", pinned_version="v1")
    assert not isinstance(caught.value, PackVersionNotFound) and len(rec.requests) == 1


async def test_a_version_not_found_on_a_latest_read_is_not_a_missing_version() -> None:
    rec = Recorder(lambda: httpx.Response(404, json=NOT_FOUND))  # nothing was pinned
    with pytest.raises(PackUnavailable):
        await _resolver(rec).resolve(TENANT, domain="civil")


async def test_refusals_never_open_the_breaker_every_tenant_shares() -> None:
    """An unknown Domain is a user's typo; five of them must not take the profile away from all."""
    answers = [httpx.Response(404, json={"status": 404})] * 12 + [_ok()]
    rec = Recorder(lambda: answers[len(rec.requests) - 1])
    r = _resolver(rec)
    for _ in range(12):  # well past the breaker's five consecutive failures
        with pytest.raises(PackUnavailable):
            await r.resolve(TENANT, domain="nope")
    assert not r._breaker.is_open
    assert (await r.resolve(TENANT, domain="civil")).domain_profile.version == "dp-1"


async def test_outages_still_open_the_breaker() -> None:
    rec = Recorder(lambda: httpx.Response(503))
    r = _resolver(rec)
    for _ in range(5):
        with pytest.raises(PackUnavailable):
            await r.resolve(TENANT, domain="civil")
    assert r._breaker.is_open  # a real outage still stops the calls


@pytest.mark.parametrize(
    ("status", "alerts"), [(401, True), (403, True), (400, False), (404, False)]
)
async def test_only_a_refusal_of_our_own_identity_alerts(
    monkeypatch: pytest.MonkeyPatch, status: int, alerts: bool
) -> None:
    import rag.infrastructure.tender.packs as packs_mod

    rec = RecordingLog()
    monkeypatch.setattr(packs_mod, "log", rec)
    with pytest.raises(PackUnavailable):
        await _resolver(Recorder(lambda: httpx.Response(status))).resolve(TENANT, domain="civil")
    assert bool(rec.find("ALERT profile_refused", "error")) is alerts


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503])
async def test_an_outage_or_try_later_is_retried_twice_and_is_unavailable(status: int) -> None:
    rec = Recorder(lambda: httpx.Response(status))
    with pytest.raises(PackUnavailable) as caught:
        await _resolver(rec).resolve(TENANT, domain="civil", pinned_version="v1")
    assert not isinstance(caught.value, PackVersionNotFound) and len(rec.requests) == 3


async def test_an_outage_that_clears_is_read_on_the_retry() -> None:
    answers = [httpx.Response(503), _ok()]
    rec = Recorder(lambda: answers[len(rec.requests) - 1])
    assert (await _resolver(rec).resolve(TENANT, domain="civil")).domain_profile.version == "dp-1"
    assert len(rec.requests) == 2


async def test_a_timeout_is_an_outage() -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(PackUnavailable):
        await _resolver(slow).resolve(TENANT, domain="civil")


# --- what the callers make of them -------------------------------------------------------------


async def test_a_missing_pinned_version_is_a_404_even_where_a_default_would_be_allowed() -> None:
    class Missing:
        async def resolve(self, tenant_id: UUID, **kw: object) -> object:
            raise PackVersionNotFound("gone")

    for allow_default in (True, False):
        with pytest.raises(DomainError) as caught:
            await resolve_or_default(
                Missing(),  # type: ignore[arg-type]
                TENANT,
                pinned_version="gone",
                allow_default=allow_default,
            )
        assert caught.value.code is ErrorCode.PROFILE_VERSION_NOT_FOUND
        assert caught.value.spec.status == 404


async def test_an_outage_still_degrades_for_answers_and_refuses_generation() -> None:
    class Down:
        async def resolve(self, tenant_id: UUID, **kw: object) -> object:
            raise PackUnavailable("down")

    got, markers = await resolve_or_default(Down(), TENANT)  # type: ignore[arg-type]
    assert got is PLATFORM_DEFAULT_BUNDLE and markers
    with pytest.raises(DomainError) as caught:
        await resolve_or_default(Down(), TENANT, allow_default=False)  # type: ignore[arg-type]
    assert caught.value.code is ErrorCode.PACK_UNAVAILABLE


# --- the cache and the publish event -----------------------------------------------------------


async def test_a_publish_drops_the_latest_entry_and_keeps_every_pinned_one() -> None:
    kv = DictKV()
    cache = ValkeyPackCache(kv)  # type: ignore[arg-type]
    rec = Recorder(_ok)
    r = _resolver(rec, cache)
    await r.resolve(TENANT, domain="civil")  # stored as `current` and under its own version
    await r.resolve(TENANT, domain="other")
    assert len(rec.requests) == 2

    assert await ValkeyProfileCache(kv).invalidate(TENANT, "civil", "en", "style") is None  # type: ignore[arg-type]
    assert await cache.get(TENANT, "civil", None) is None
    assert await cache.get(TENANT, "civil", "dp-1") is not None  # a published version never moves
    assert await cache.get(TENANT, "other", None) is not None  # another Domain is untouched
    await r.resolve(TENANT, domain="civil")
    assert len(rec.requests) == 3  # the next latest read goes back to the service
    assert await ValkeyProfileCache(kv).invalidate(TENANT, "absent", "en", "x") is None  # type: ignore[arg-type]
