"""G2: retrieval rulings #57, #47, #48, #63, #64, #65, #69 over fakes."""

from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

import pytest
from tests.support_retrieval import (
    TENANT,
    DictKV,
    FakeGateway,
    FakePacks,
    Rig,
    bundle,
    identity,
    scope,
    section_profile,
)

from rag.application.retrieval.classify import ProposeClassification
from rag.application.retrieval.dtos import (
    ClassificationCommand,
    PipelineRequest,
    RequiredInputCommand,
)
from rag.application.retrieval.scope import ScopeSpec
from rag.application.shared.gateway import GatewayUnavailable
from rag.domain.retrieval.sufficiency import RequiredInputRule
from rag.domain.shared.enums import RetrievalVerdict
from rag.domain.shared.errors import DomainError, ErrorCode
from rag.infrastructure.cache.invalidation import ValkeyProfileCache
from rag.infrastructure.tender.packs import ValkeyPackCache

SECRET = "zebra confidential merger"
REQ = PipelineRequest("crane erection access route", section_type="method_statement")


# --- #57 no raw text in a cache key ------------------------------------------------------------


async def test_57_no_cache_key_carries_the_question_text() -> None:
    """qemb, qref and rset keys are hashed: a key listing never shows what was asked."""
    keys: list[str] = []
    for refiner in (False, True):  # without the refiner the raw text is what is embedded
        rig = Rig(cache=True, refiner=refiner)
        await rig.pipeline.run(identity(), PipelineRequest(SECRET, section_type="method_statement"))
        keys += list(rig.kv.data)  # type: ignore[union-attr]
    for kind in ("qemb", "qref", "rset"):
        assert any(f":{kind}:" in k for k in keys), kind
    assert not [k for k in keys if "zebra" in k or "merger" in k or "confidential" in k]


async def test_57_the_hashed_keys_are_stable_for_the_same_question() -> None:
    """Same text (any case or spacing) gives the same key: the cache still hits."""
    rig = Rig(cache=True)
    await rig.pipeline.run(identity(), PipelineRequest(SECRET, section_type="method_statement"))
    first = set(rig.kv.data)  # type: ignore[union-attr]
    rig.provider.result = scope(epoch=9)  # past the rset entry, to reach qemb and qref again
    await rig.pipeline.run(
        identity(), PipelineRequest(f"  {SECRET.upper()} ", section_type="method_statement")
    )
    assert {k for k in first if ":qemb:" in k} <= set(rig.kv.data)  # type: ignore[union-attr]
    assert len(rig.gw.embeds) == 1  # the second run embedded nothing


class PackKV(DictKV):
    """A string cache that also deletes, as the Valkey client does."""

    async def delete(self, *keys: str) -> None:
        for k in keys:
            self.data.pop(k, None)


async def test_57_the_pack_key_does_not_carry_the_domain_text() -> None:
    kv = PackKV()
    await ValkeyPackCache(kv).put(TENANT, "secret-domain.v2", None, bundle())  # type: ignore[arg-type]
    assert kv.data and not [k for k in kv.data if "secret-domain" in k]


async def test_57_the_publish_invalidation_deletes_the_key_the_pack_cache_wrote() -> None:
    """The one that matters: a hashed write with an un-hashed delete would never evict."""
    kv = PackKV()
    cache = ValkeyPackCache(kv)  # type: ignore[arg-type]
    await cache.put(TENANT, "civil", None, bundle())
    await cache.put(TENANT, "rail", None, bundle())
    written = set(kv.data)
    await ValkeyProfileCache(kv).invalidate(TENANT, "civil", "en", "style")  # type: ignore[arg-type]
    assert await cache.get(TENANT, "civil", None) is None  # the latest entry is gone
    assert await cache.get(TENANT, "rail", None) is not None  # another Domain untouched
    assert await cache.get(TENANT, "civil", "dp-1") is not None  # a pinned version stays
    assert len(written - set(kv.data)) == 1  # exactly one key deleted


# --- #47 the verdict does not depend on the limit ----------------------------------------------


async def test_47_a_small_limit_does_not_change_the_verdict() -> None:
    """Limit 1 used to be judged on one chunk (needs 2 above the floor): insufficient."""
    rig = Rig()
    full = await rig.pipeline.run(identity(), REQ)
    one = await Rig().pipeline.run(identity(), replace(REQ, limit=1))
    assert full.verdict is RetrievalVerdict.SUFFICIENT
    assert one.verdict is RetrievalVerdict.SUFFICIENT and one.verdict_reason == full.verdict_reason
    assert len(one.chunks) == 1 and one.chunks[0].chunk_id == full.chunks[0].chunk_id
    assert not one.widened_retry  # no widened second search for a small limit


async def test_47_limits_share_one_cache_entry_and_each_gets_its_own_slice() -> None:
    rig = Rig(cache=True)
    first = await rig.pipeline.run(identity(), replace(REQ, limit=1))
    again = await rig.pipeline.run(identity(), replace(REQ, limit=3))
    assert [k for k in rig.kv.data if ":rset:" in k].__len__() == 1  # type: ignore[union-attr]
    assert again.cache_hit and len(first.chunks) == 1 and len(again.chunks) == 3
    assert len(rig.dense.calls) == 1  # the second request did no search


# --- #63 R-7 reads the Domain it is told and fails closed -------------------------------------


async def test_63_required_input_passes_the_requested_domain_to_the_resolver() -> None:

    rig = Rig()
    cmd = RequiredInputCommand(None, ScopeSpec(), None, ("method_statement",), domain="civil")
    await rig.required.execute(identity(), cmd)
    assert rig.packs.seen[0]["domain"] == "civil"


async def test_63_an_unreadable_pack_for_a_requested_domain_is_503_never_nothing_missing() -> None:

    rig = Rig(packs=FakePacks(down=True))
    cmd = RequiredInputCommand(None, ScopeSpec(), None, ("method_statement",), domain="civil")
    with pytest.raises(DomainError) as e:
        await rig.required.execute(identity(), cmd)
    assert e.value.code is ErrorCode.PACK_UNAVAILABLE
    assert rig.inspector.calls == 0 and rig.obs.of("gap") == []  # nothing counted, no gap reported


async def test_63_without_a_domain_the_platform_default_still_answers_as_today() -> None:

    rig = Rig(packs=FakePacks(down=True))
    cmd = RequiredInputCommand(None, ScopeSpec(), None, ("method_statement",))
    result = await rig.required.execute(identity(), cmd)
    assert result.profile_version == "platform-default-1"


# --- #64 identical counts are made once ---------------------------------------------------------


async def test_64_an_identical_role_or_entity_is_counted_once_per_request() -> None:

    rule = RequiredInputRule(
        document_roles=("drawing", "specification"), resolvable_entities=("standard",)
    )
    rig = Rig(
        packs=FakePacks(
            bundle(section_profile(), required_inputs={"a": rule, "b": rule, "c": rule})
        )
    )
    cmd = RequiredInputCommand(None, ScopeSpec(), None, ("a", "b", "c", "a"))
    await rig.required.execute(identity(), cmd)
    assert rig.inspector.calls == 3  # 2 roles + 1 entity, not 4 sections x 3


# --- #69 R-6 proposal cache --------------------------------------------------------------------

BODY = "Special conditions of contract: retention of 5% ... zebra"


def _classifier(gw, kv):  # type: ignore[no-untyped-def]

    return ProposeClassification(gw, FakePacks(), 1.0, cache=kv)


async def test_69_an_identical_proposal_is_served_from_the_cache_without_a_model_call() -> None:

    gw, kv = FakeGateway(), DictKV()
    gw.complete_text = '{"proposed_role":"drawing","confidence":0.5}'
    cmd = ClassificationCommand(BODY, "SCC.pdf", None)
    first = await _classifier(gw, kv).execute(identity(), cmd)
    again = await _classifier(gw, kv).execute(identity(), cmd)
    assert len(gw.completions) == 1 and again == first
    assert [k for k in kv.data if "zebra" in k or "SCC" in k or "retention" in k] == []
    (key,) = kv.data
    assert key.startswith(f"{TENANT}:")  # tenant-prefixed, the rest a hash


async def test_69_the_cache_is_per_tenant_and_per_request_shape() -> None:

    gw, kv = FakeGateway(), DictKV()
    gw.complete_text = '{"proposed_role":"drawing","confidence":0.5}'
    c = _classifier(gw, kv)
    cmd = ClassificationCommand(BODY, "SCC.pdf", None)
    await c.execute(identity(), cmd)
    other = replace(identity(), tenant_id=uuid4())
    await c.execute(other, cmd)  # another tenant never reads this tenant's entry
    await c.execute(identity(), ClassificationCommand(BODY, "other.pdf", None))
    await c.execute(identity(), ClassificationCommand(BODY, "SCC.pdf", "dp-civil"))
    assert len(gw.completions) == 4


async def test_69_a_failed_proposal_is_not_cached() -> None:

    gw, kv = FakeGateway(), DictKV()
    gw.complete_error = GatewayUnavailable()
    with pytest.raises(DomainError):
        await _classifier(gw, kv).execute(identity(), ClassificationCommand(BODY, None, None))
    assert kv.data == {}


async def test_69_the_entry_lives_sixty_seconds() -> None:

    ttls: list[int] = []

    class Kv(DictKV):
        async def set(self, key: str, value: str, ttl_seconds: int) -> None:
            ttls.append(ttl_seconds)
            await super().set(key, value, ttl_seconds)

    gw = FakeGateway()
    gw.complete_text = '{"proposed_role":"drawing","confidence":0.5}'
    await _classifier(gw, Kv()).execute(identity(), ClassificationCommand(BODY, None, None))
    assert ttls == [60]
