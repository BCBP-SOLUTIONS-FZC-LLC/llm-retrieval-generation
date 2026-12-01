"""G3: R-4 S3 pre-check (#72), verified output (#74), trigger in the request hash (#75)."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from tests.support_generate import SCHEMA, TENANT, TENDER, GenRig
from tests.support_retrieval import chunk, identity

from rag.application.generation.extract import StoreAvailability
from rag.application.generation.requests import ExtractCommand
from rag.application.retrieval.scope import ScopeSpec
from rag.domain.packs.generation import ExtractionSchema, FieldSpec
from rag.domain.shared.errors import DomainError, ErrorCode

CMD = ExtractCommand(TENDER, SCHEMA.ref, ScopeSpec(TENDER), idempotency_key=None)
TEXT = "Contract value EUR 4,820,000 excluding VAT, region Rotterdam."
LEGACY_R4_HASH = "8eaa3e424cc0a25417ad3aa18b3c853dcfe4d1e8c84e5121be5b574828a82fa3"
"""``request_hash`` of R-4 before the trigger joined it, over
``("extract", TENDER, "dp-civil/summary", [], [], [])`` (git HEAD's parts)."""


def rig(**kw: object) -> GenRig:
    r = GenRig(**kw)  # type: ignore[arg-type]
    r.dense.hits = [chunk(1, text=TEXT), chunk(2, text="Unrelated paving note.")]
    r.lexical.hits = []
    return r


# ---------------------------------------------------------------- #75: the trigger is hashed
async def test_r4_without_a_trigger_keeps_its_legacy_hash() -> None:
    r = rig()
    await r.extract.execute(identity(), replace(CMD, idempotency_key="k"))
    assert r.repo.run.request_hash == LEGACY_R4_HASH


async def test_r4_with_a_different_trigger_under_the_same_key_is_a_409() -> None:
    r = rig()
    cmd = replace(CMD, idempotency_key="k", trigger_document_version_id="dv-1")
    first = await r.extract.execute(identity(), cmd)
    assert r.repo.run.request_hash != LEGACY_R4_HASH
    again = await r.extract.execute(identity(), cmd)  # the same trigger still replays
    assert again.replay and again.artefact_id == first.artefact_id
    for other in ("dv-2", None):
        with pytest.raises(DomainError) as exc:
            await r.extract.execute(identity(), replace(cmd, trigger_document_version_id=other))
        assert exc.value.code is ErrorCode.IDEMPOTENCY_KEY_CONFLICT


# ---------------------------------------------------------------- #72: the S3 pre-check
class _Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


class _Probe:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[object] = []
        self.error = error

    async def __call__(self, tenant_id: object) -> None:
        self.calls.append(tenant_id)
        if self.error:
            raise self.error


async def test_a_failing_s3_probe_refuses_before_any_gateway_call_or_shell() -> None:
    r = rig()
    probe = _Probe(OSError("s3 down"))
    r.extract._availability = StoreAvailability(probe, timeout=1.0, ttl=10)
    with pytest.raises(DomainError) as exc:
        await r.extract.execute(identity(), CMD)
    assert exc.value.code is ErrorCode.ARTEFACT_STORE_UNWRITABLE
    assert r.stream_gw.completions == [] and not r.repo.runs  # no money, no shell
    assert probe.calls == [TENANT]


async def test_a_hung_s3_probe_times_out_as_unwritable() -> None:
    import asyncio

    async def hang(_: object) -> None:
        await asyncio.sleep(5)

    r = rig()
    r.extract._availability = StoreAvailability(hang, timeout=0.01, ttl=10)
    with pytest.raises(DomainError) as exc:
        await r.extract.execute(identity(), CMD)
    assert exc.value.code is ErrorCode.ARTEFACT_STORE_UNWRITABLE
    assert r.stream_gw.completions == []


async def test_a_cached_success_is_not_probed_again_inside_the_ttl() -> None:
    r = rig()
    probe, clock = _Probe(), _Clock()
    r.extract._availability = StoreAvailability(probe, timeout=1.0, ttl=10, clock=clock)
    await r.extract.execute(identity(), CMD)
    clock.now = 9.0
    await r.extract.execute(identity(), CMD)
    assert len(probe.calls) == 1
    clock.now = 10.5
    await r.extract.execute(identity(), CMD)
    assert len(probe.calls) == 2


async def test_a_failure_is_not_cached() -> None:
    r = rig()
    probe, clock = _Probe(OSError("x")), _Clock()
    r.extract._availability = StoreAvailability(probe, timeout=1.0, ttl=10, clock=clock)
    with pytest.raises(DomainError):
        await r.extract.execute(identity(), CMD)
    probe.error = None
    await r.extract.execute(identity(), CMD)  # recovers on the very next call
    assert len(probe.calls) == 2


# ---------------------------------------------------------------- #74: verified output
SCH = ExtractionSchema(
    "dp-civil/typed",
    "1.0.0",
    (
        FieldSpec("name", "string"),
        FieldSpec("value", "number"),
        FieldSpec("due", "date"),
        FieldSpec("insured", "boolean"),
    ),
    "typed",
)
SRC = "Employer: Acme Rail. Contract value EUR 4,820,000. Tender due 1 March 2026."


def typed(model: dict[str, object]) -> tuple[GenRig, ExtractCommand]:
    r = rig(packs_kw={"extraction_schemas": {SCH.ref: SCH}})
    r.dense.hits = [chunk(1, text=SRC), chunk(2, text="Unrelated paving note.")]
    r.stream_gw.extract_text = json.dumps(
        {"fields": {k: {"value": v, "chunk_ids": ["c-01"]} for k, v in model.items()}}
    )
    return r, replace(CMD, schema_ref=SCH.ref)


GAP = {"value": None, "gap": True, "gap_reason": "no_supporting_evidence"}


async def test_a_supported_string_and_number_are_values_marked_verified() -> None:
    r, cmd = typed({"name": "Acme Rail", "value": 4820000})
    out = await r.extract.execute(identity(), cmd)
    assert out.fields["name"]["value"] == "Acme Rail" and out.fields["name"]["verified"] is True
    assert out.fields["value"]["value"] == 4820000 and out.fields["value"]["verified"] is True


async def test_an_unsupported_string_becomes_a_gap_but_stays_counted_unsupported() -> None:
    r, cmd = typed({"name": "Globex Corp"})
    out = await r.extract.execute(identity(), cmd)
    assert out.fields["name"] == GAP
    assert r.repo.completions[0].groundedness.unsupported == 1  # type: ignore[union-attr]
    stored = json.loads(r.store.objects[r.repo.completions[0].section_version.content_ref])
    assert stored["fields"]["name"] == GAP  # the stored body says what the response says


async def test_an_unsupported_number_becomes_a_gap() -> None:
    r, cmd = typed({"value": 999})
    assert (await r.extract.execute(identity(), cmd)).fields["value"] == GAP


async def test_a_date_in_another_surface_form_stays_a_value_with_verified_false() -> None:
    r, cmd = typed({"due": "2026-03-01"})  # the text says "1 March 2026"
    f = (await r.extract.execute(identity(), cmd)).fields["due"]
    assert f["value"] == "2026-03-01" and f["verified"] is False and "gap" not in f
    assert f["provenance"]


async def test_a_boolean_stays_a_value_with_verified_false() -> None:
    r, cmd = typed({"insured": True})
    f = (await r.extract.execute(identity(), cmd)).fields["insured"]
    assert f["value"] is True and f["verified"] is False and "gap" not in f


async def test_a_miscited_value_carries_the_corrected_source() -> None:
    r, cmd = typed({"name": "Acme Rail"})
    r.stream_gw.extract_text = json.dumps(
        {"fields": {"name": {"value": "Acme Rail", "chunk_ids": ["c-02"]}}}
    )
    f = (await r.extract.execute(identity(), cmd)).fields["name"]
    assert [p["chunk_id"] for p in f["provenance"]] == ["v1:1"]  # was c-02 (v1:2)
    assert f["verified"] is True
