"""OQ-128 in the corpus use cases: generation 1's profile, C-I1/C-I2 fields, C-I4 refusals."""

from __future__ import annotations

from dataclasses import replace

import pytest
from tests.support_corpus import (
    NATIVE_REF,
    NOW,
    PROFILE,
    PROFILES,
    TENANT,
    TENDER,
    TWO_PROFILES,
    World,
)

from rag.application.corpus.commands import ActivateGenerationCommand, ResolveCollectionCommand
from rag.application.corpus.generations import ActivateIndexGeneration
from rag.application.corpus.lifecycle import RestrictTender
from rag.application.corpus.resolve import GetCollectionPlacement, ResolveOrCreateCollection
from rag.domain.corpus.collection import TENANT_WIDE
from rag.domain.shared.enums import CollectionStatus as C
from rag.domain.shared.enums import IndexGenerationStatus as G
from rag.domain.shared.errors import DomainError, ErrorCode

OTHER_DIM = replace(
    PROFILES.get(PROFILE),  # type: ignore[type-var]
    profile_id="en-small-test",
    expected_model="small-model",
    dimension=384,
)


def _catalogue_with_other_dimension():  # type: ignore[no-untyped-def]
    from rag.infrastructure.embedding.catalogue import JsonProfileCatalogue

    return JsonProfileCatalogue({PROFILE: PROFILES.get(PROFILE), OTHER_DIM.ref: OTHER_DIM}, PROFILE)  # type: ignore[dict-item]


def _resolve(w: World, profiles=PROFILES) -> ResolveOrCreateCollection:  # type: ignore[no-untyped-def]
    return ResolveOrCreateCollection(w.tx, w.repos, w.events, profiles=profiles, clock=lambda: NOW)


def _activate(w: World, profiles=PROFILES) -> ActivateIndexGeneration:  # type: ignore[no-untyped-def]
    return ActivateIndexGeneration(w.tx, w.repos, w.events, profiles=profiles, clock=lambda: NOW)


# --- generation 1 and C-I1 / C-I2 -----------------------------------------------------------


async def test_generation_one_stores_the_configured_ref_never_the_placeholder() -> None:
    w = World()
    out = await _resolve(w, TWO_PROFILES).execute(ResolveCollectionCommand(TENANT, TENDER))
    [g] = w.state.generations.values()
    assert g.embedding_profile == PROFILE != "unspecified"
    assert (
        out.placement.embedding_profile is None
    )  # a tender's generation 1 is verified, not active


async def test_a_new_collection_takes_the_default_ref_of_the_catalogue() -> None:
    w = World()
    cat = _catalogue_with_other_dimension()
    cat.default_ref = OTHER_DIM.ref
    await _resolve(w, cat).execute(ResolveCollectionCommand(TENANT, TENDER))
    [g] = w.state.generations.values()
    assert g.embedding_profile == OTHER_DIM.ref


async def test_c_i1_and_c_i2_return_the_active_generations_profile_and_dimension() -> None:
    w = World()
    # a tenant-wide collection is created active, so its profile is known at once
    created = await _resolve(w).execute(ResolveCollectionCommand(TENANT, TENANT_WIDE))
    assert (created.placement.embedding_profile, created.placement.embedding_dimension) == (
        PROFILE,
        768,
    )
    again = await _resolve(w).execute(ResolveCollectionCommand(TENANT, TENANT_WIDE))
    assert again.placement == created.placement
    placed = await GetCollectionPlacement(w.tx, w.repos, profiles=PROFILES).execute(
        created.placement.collection_id
    )
    assert placed.embedding_profile == PROFILE and placed.embedding_dimension == 768


async def test_the_profile_is_null_while_no_generation_is_active() -> None:
    w = World()
    c = w.add_collection(status=C.PROVISIONING)
    p = await GetCollectionPlacement(w.tx, w.repos, profiles=PROFILES).execute(c.id)
    assert (p.embedding_profile, p.embedding_dimension) == (None, None)


async def test_a_ref_the_catalogue_lost_still_shows_with_no_dimension() -> None:
    w = World()
    c = w.add_collection(status=C.ACTIVE)
    w.state.generations[(c.id, 1)] = replace(
        w.state.generations[(c.id, 1)], embedding_profile="old@1"
    )
    p = await GetCollectionPlacement(w.tx, w.repos, profiles=PROFILES).execute(c.id)
    assert (p.embedding_profile, p.embedding_dimension) == ("old@1", None)


# --- C-I4 ------------------------------------------------------------------------------------


def _ready(profile: str = PROFILE) -> tuple[World, object]:
    w = World()
    c = w.add_collection(status=C.ACTIVE)
    w.add_generation(c, 2, G.VERIFIED, profile)
    return w, c


async def _refused(w: World, c, observed=None, profiles=PROFILES) -> DomainError:  # type: ignore[no-untyped-def]
    with pytest.raises(DomainError) as e:
        await _activate(w, profiles).execute(
            ActivateGenerationCommand(TENANT, c.id, 2, c.record_version, observed)
        )
    assert w.state.generations[(c.id, 2)].status is G.VERIFIED and not w.state.events(
        "IndexGenerationActivated"
    )
    return e.value


async def test_c_i4_refuses_a_generation_whose_profile_is_not_in_the_catalogue() -> None:
    w, c = _ready("ghost@3")
    err = await _refused(w, c)
    assert err.code is ErrorCode.EMBEDDING_PROFILE_MISMATCH and "ghost@3" in str(err)


async def test_c_i4_refuses_an_observed_model_other_than_the_expected_one() -> None:
    w, c = _ready()
    err = await _refused(w, c, observed="other-model")
    assert err.code is ErrorCode.EMBEDDING_PROFILE_MISMATCH and "other-model" in str(err)


async def test_c_i4_accepts_the_expected_model_and_an_absent_one() -> None:
    w, c = _ready()
    await _activate(w).execute(
        ActivateGenerationCommand(TENANT, c.id, 2, c.record_version, "nomic-embed-text")
    )
    assert w.state.generations[(c.id, 2)].status is G.ACTIVE
    w2, c2 = _ready()
    await _activate(w2).execute(ActivateGenerationCommand(TENANT, c2.id, 2, c2.record_version))
    assert w2.state.generations[(c2.id, 2)].status is G.ACTIVE


async def test_c_i4_refuses_a_change_of_dimension_and_allows_the_same_one() -> None:
    cat = _catalogue_with_other_dimension()
    w, c = _ready(OTHER_DIM.ref)  # 384 against the active generation's 768
    err = await _refused(w, c, profiles=cat)
    assert err.code is ErrorCode.EMBEDDING_PROFILE_MISMATCH and "dimension" in str(err)
    same, c2 = _ready(NATIVE_REF)  # a new model, same dimension: a new generation, accepted
    await _activate(same, TWO_PROFILES).execute(
        ActivateGenerationCommand(TENANT, c2.id, 2, c2.record_version, "native-model")
    )
    assert same.state.generations[(c2.id, 2)].status is G.ACTIVE


async def test_a_repeat_c_i4_for_an_active_generation_ignores_the_observed_model() -> None:
    """LD-37: the retry answers first; the profile checks never run for it."""
    w, c = _ready()
    cmd = ActivateGenerationCommand(TENANT, c.id, 2, c.record_version)
    first = await _activate(w).execute(cmd)
    again = await _activate(w).execute(replace(cmd, observed_embedding_model="whatever"))
    assert again == first


# --- a promotion target ----------------------------------------------------------------------


async def test_a_promotion_target_copies_the_sources_profile_not_todays_default() -> None:
    w = World()
    src = w.add_collection(status=C.ACTIVE)
    w.state.generations[(src.id, 1)] = replace(
        w.state.generations[(src.id, 1)], embedding_profile=NATIVE_REF
    )
    await RestrictTender(w.tx, w.repos, w.events, profiles=TWO_PROFILES, clock=lambda: NOW).execute(
        TENANT, TENDER
    )
    [target] = [c for c in w.state.collections.values() if c.restricted]
    assert w.state.generations[(target.id, 1)].embedding_profile == NATIVE_REF


async def test_a_restriction_before_any_document_takes_the_default_ref() -> None:
    w = World()
    await RestrictTender(w.tx, w.repos, w.events, profiles=PROFILES, clock=lambda: NOW).execute(
        TENANT, TENDER
    )
    [g] = w.state.generations.values()
    assert g.embedding_profile == PROFILE
