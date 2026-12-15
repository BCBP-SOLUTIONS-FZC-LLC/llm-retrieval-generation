"""Engine building blocks: the refusals a block translates, and the guards around them."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from rag.domain.shared.enums import SectionState
from rag.domain.shared.errors import DomainError, ErrorCode
from rag.engine import blocks
from rag.engine.errors import InferenceUnavailable, ProfileInvalid


class _Tx:
    async def run_in_tx(self, fn: Any, *, read_only: bool = False) -> Any:
        return await fn(object())


def _refusal() -> DomainError:
    return DomainError(ErrorCode.INFERENCE_UNAVAILABLE, "no answer")


def _input(**extra: Any) -> Any:
    return SimpleNamespace(
        plan="standard",
        residency_mode="standard",
        scope_seed=SimpleNamespace(tender_id=None, collection_ids=(), collection_types=()),
        generation_run_id=str(uuid4()),
        capability="",
        domain_profile_version=1,
        domain="construction",
        tender_id=str(uuid4()),
        artefact_id=str(uuid4()),
        correlation_id="corr",
        target_ref=None,
        extras=extra,
    )


def _ctx(blocks_obj: Any, services: dict[str, Any] | None = None, **extra: Any) -> Any:
    async def identity_for(*_: Any, **__: Any) -> object:
        return object()

    wired = blocks_obj or SimpleNamespace()
    if blocks_obj is not None:
        wired.directory = SimpleNamespace(identity_for=identity_for)
    return SimpleNamespace(
        services=SimpleNamespace(blocks=blocks_obj, tx=_Tx(), **(services or {})),
        input=_input(**extra),
        tenant_id=uuid4(),
        principal_id=uuid4(),
        run_id=uuid4(),
    )


async def _raise(*_: Any, **__: Any) -> Any:
    raise _refusal()


def test_an_engine_built_without_its_blocks_says_so() -> None:
    with pytest.raises(RuntimeError, match="without its building blocks"):
        blocks._blocks(_ctx(None))  # noqa: SLF001


def test_compose_prompt_is_the_domain_composition() -> None:
    prompt = blocks.compose_prompt(
        task="answer",
        skeleton="skeleton",
        tenant_overrides="",
        user_context="",
        chunks=[],
        user_prompt="what is the bid bond?",
    )
    assert "what is the bid bond?" in prompt.user


async def test_a_retrieval_the_pipeline_refuses_is_the_engines_refusal() -> None:
    ctx = _ctx(SimpleNamespace(pipeline=SimpleNamespace(run=_raise)))
    with pytest.raises(InferenceUnavailable):
        await blocks.retrieve(ctx, "bond")


async def test_a_verification_the_ladder_refuses_is_the_engines_refusal() -> None:
    gateway = SimpleNamespace()
    ctx = _ctx(SimpleNamespace(gateway=gateway, verifier=SimpleNamespace(execute=_raise)))
    request = SimpleNamespace(
        text="t", evidence=[], refs={}, mandatory_clauses=(), compliance=False, section_label=None
    )
    prompt = SimpleNamespace(system="s", user="u")
    with pytest.raises(InferenceUnavailable):
        await blocks.verify(ctx, request, prompt=prompt, deadline_seconds=1.0)  # type: ignore[arg-type]


async def test_a_refiner_the_gateway_refuses_is_the_engines_refusal() -> None:
    async def stored(tx: Any, run_id: Any) -> str:
        return "make it shorter"

    ctx = _ctx(
        SimpleNamespace(refiner=SimpleNamespace(refine=_raise)),
        services={"engine": SimpleNamespace(stored_instruction=stored)},
    )
    with pytest.raises(InferenceUnavailable):
        await blocks.refine_instruction(
            ctx,
            section_text="t",
            section_type="scope",
            mandatory_clauses=(),
            facts=(),
            bundle=SimpleNamespace(),  # type: ignore[arg-type]
        )


def _extraction_ctx(section: Any, saved: list[Any], schemas: dict[str, Any]) -> Any:
    async def get_run(tx: Any, run_id: Any) -> Any:
        return SimpleNamespace(artefact_id=uuid4())

    async def get_artefact(tx: Any, artefact_id: Any) -> Any:
        return SimpleNamespace()

    async def list_sections(tx: Any, artefact_id: Any) -> list[Any]:
        return [section]

    async def save_section_state(tx: Any, s: Any) -> None:
        saved.append(s)

    async def prepare(identity: Any, request: Any) -> Any:
        request.check_pack(
            SimpleNamespace(domain_profile=SimpleNamespace(extraction_schemas=schemas))
        )
        raise AssertionError("an undeclared schema must stop the admission")

    return _ctx(
        SimpleNamespace(admit=SimpleNamespace(prepare=prepare)),
        services={
            "runs": SimpleNamespace(get_run=get_run, get_artefact=get_artefact),
            "engine": SimpleNamespace(
                list_sections=list_sections, save_section_state=save_section_state
            ),
        },
        schema_ref="tender_summary",
    )


async def test_an_extraction_whose_schema_the_pack_does_not_declare_is_an_invalid_profile() -> None:
    started: list[bool] = []
    section = SimpleNamespace(state=SectionState.GENERATING, start=lambda: started.append(True))
    saved: list[Any] = []
    with pytest.raises(ProfileInvalid):
        await blocks.run_extraction(_extraction_ctx(section, saved, schemas={}))
    assert started == [] and saved == []  # the section was already open


async def test_an_extraction_opens_its_one_section_before_it_admits() -> None:
    started: list[bool] = []
    section = SimpleNamespace(state=SectionState.PENDING, start=lambda: started.append(True))
    saved: list[Any] = []
    with pytest.raises(ProfileInvalid):
        await blocks.run_extraction(_extraction_ctx(section, saved, schemas={}))
    assert started == [True] and saved == [section]
