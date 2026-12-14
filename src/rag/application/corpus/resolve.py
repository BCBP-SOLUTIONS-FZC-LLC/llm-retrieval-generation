"""C-I1 resolve-or-create (§5.7.16, §13.6) and C-I2 placement (any status)."""

from __future__ import annotations

from uuid import UUID

from rag.application.corpus.commands import ResolveCollectionCommand
from rag.application.corpus.dtos import PlacementDto, ResolveResultDto
from rag.application.corpus.events import collection_provisioned
from rag.application.corpus.mappers import to_placement
from rag.application.corpus.ports import Clock, CorpusRepositories, ScopeInvalidator, utc_now
from rag.application.shared.embedding import ProfileCatalogue
from rag.application.shared.events import EventPublisher
from rag.application.shared.ports import TransactionRunner, TxHandle
from rag.domain.corpus.collection import (
    COLLECTION_NAMESPACE,
    PLATFORM,
    Collection,
    collection_type_for,
    pick_resolvable,
)
from rag.domain.corpus.errors import (
    CollectionFrozen,
    CollectionNotFound,
    CollectionNotProvisioned,
    CollectionPurging,
    CollectionSlotConflict,
)
from rag.domain.corpus.index_generation import IndexGeneration
from rag.domain.shared.enums import CollectionStatus, CollectionType, IndexGenerationStatus
from rag.domain.shared.errors import DomainError, ErrorCode


class ResolveOrCreateCollection:
    """C-I1: the only route that creates a collection row (COL-3)."""

    def __init__(
        self,
        tx: TransactionRunner,
        repos: CorpusRepositories,
        events: EventPublisher,
        *,
        profiles: ProfileCatalogue,
        namespace: UUID = COLLECTION_NAMESPACE,
        clock: Clock = utc_now,
        scope_cache: ScopeInvalidator | None = None,
    ) -> None:
        self._tx, self._r, self._events = tx, repos, events
        self._namespace, self._clock, self._scope_cache = namespace, clock, scope_cache
        self._profiles = profiles

    async def execute(self, cmd: ResolveCollectionCommand) -> ResolveResultDto:
        """Refuse a frozen or purged tenant (TL-3), else return or create the row (COL-11).

        A new ``tender`` row starts ``provisioning`` and is not in any scope until C-I4 activates
        it. A new ``tenant`` row starts ``active``, so it is, and the tenant's cached scopes go.
        """
        result = await self._tx.run_in_tx(lambda tx: self._run(tx, cmd))
        if (
            result.created
            and self._scope_cache is not None
            and collection_type_for(cmd.tender_id) is not CollectionType.TENDER
        ):
            await self._scope_cache.invalidate_scope(cmd.tenant_id)
        return result

    async def _run(self, tx: TxHandle, cmd: ResolveCollectionCommand) -> ResolveResultDto:
        lifecycle = await self._r.lifecycle.get(tx, cmd.tenant_id)
        if lifecycle is not None:  # TL-3: before any lookup, so a purged tenant is not rebuilt
            raise CollectionPurging() if lifecycle.purged else CollectionFrozen()

        type_ = collection_type_for(cmd.tender_id)
        owner = PLATFORM if type_ is CollectionType.REFERENCE else cmd.tenant_id
        row = await self._lookup(tx, owner, cmd.tender_id, type_)
        if row is not None:
            return await self._existing(tx, row)
        if type_ is CollectionType.REFERENCE:
            raise CollectionNotProvisioned()  # a cross-tenant corpus is a platform decision (COL-5)

        # Concurrent first documents of one tender, whatever their flags, queue here; the loser's
        # second lookup then finds the winner's row (LD-43, COL-11).
        await self._r.collections.lock_tender_slot(tx, owner, cmd.tender_id, type_)
        row = await self._lookup(tx, owner, cmd.tender_id, type_)
        if row is not None:
            return await self._existing(tx, row)

        new = Collection.create(
            tenant_id=cmd.tenant_id,
            tender_id=cmd.tender_id,
            # only a tender can be restricted (COL-7); absent behaves as false (LD-97)
            restricted=bool(cmd.tender_restricted) and type_ is CollectionType.TENDER,
            namespace=self._namespace,
        )
        try:
            created = await self._r.collections.insert(tx, new)
        except CollectionSlotConflict:  # a concurrent row of the other `restricted` flag (LD-43)
            created = False
        if not created:
            # The derived id or the slot is taken: re-read the winner (COL-11).
            row = await self._lookup(tx, owner, cmd.tender_id, type_)
            if row is None:  # held by a superseded row, which keeps its derived id for ever
                raise DomainError(
                    ErrorCode.COLLECTION_SLOT_UNAVAILABLE, "The tender's collection slot is held."
                )
            return await self._existing(tx, row)

        now = self._clock()
        first = IndexGeneration.first(
            collection_id=new.id,
            tenant_id=new.tenant_id,
            active=new.status is CollectionStatus.ACTIVE,
            now=now,
            embedding_profile=self._profiles.default_ref,  # interim: from configuration (OQ-128)
        )
        await self._r.generations.insert(tx, first)
        await self._events.publish(tx, collection_provisioned(new))
        placement = await placement_of(self._r, self._profiles, tx, new, active=first)
        return ResolveResultDto(placement, created=True)

    async def _lookup(
        self, tx: TxHandle, owner: UUID, tender_id: UUID, type_: CollectionType
    ) -> Collection | None:
        """The row C-I1 answers with (the lookup ignores `restricted`, LD-43).

        Rows exist but none can be answered: a ``migration_failed`` row holds the slot and nothing
        may be created beside it, so the caller gets ``409 COLLECTION_SLOT_UNAVAILABLE``.
        """
        rows = await self._r.collections.find_by_tender(tx, owner, tender_id, type_)
        row = pick_resolvable(rows)
        if row is None and rows:
            raise DomainError(
                ErrorCode.COLLECTION_SLOT_UNAVAILABLE,
                "The tender's collection slot is held by a failed promotion.",
            )
        return row

    async def _existing(self, tx: TxHandle, row: Collection) -> ResolveResultDto:
        if row.status is CollectionStatus.FROZEN:
            raise CollectionFrozen()
        if row.status is CollectionStatus.PURGING:
            raise CollectionPurging()
        placement = await placement_of(self._r, self._profiles, tx, row)
        return ResolveResultDto(placement, created=False)


async def placement_of(
    repos: CorpusRepositories,
    profiles: ProfileCatalogue,
    tx: TxHandle,
    c: Collection,
    *,
    active: IndexGeneration | None = None,
) -> PlacementDto:
    """The C-I1 / C-I2 body: the row plus the ACTIVE generation's profile and its dimension.

    Both are ``None`` while no generation is active (a new tender collection). The dimension is
    ``None`` as well where the catalogue does not know the ref (C-I4 would refuse it).
    """
    gen = active or await repos.generations.get_active(tx, c.id)
    if gen is None or gen.status is not IndexGenerationStatus.ACTIVE:
        return to_placement(c)
    known = profiles.get(gen.embedding_profile)
    return to_placement(
        c,
        embedding_profile=gen.embedding_profile,
        embedding_dimension=known.dimension if known else None,
    )


class GetCollectionPlacement:
    """C-I2: answers in every status, `purging` included (COL-13)."""

    def __init__(
        self, tx: TransactionRunner, repos: CorpusRepositories, *, profiles: ProfileCatalogue
    ) -> None:
        self._tx, self._r, self._profiles = tx, repos, profiles

    async def execute(self, collection_id: UUID) -> PlacementDto:
        """The row's placement, or ``COLLECTION_NOT_FOUND``."""

        async def work(tx: TxHandle) -> PlacementDto:
            row = await self._r.collections.get(tx, collection_id)
            if row is None:
                raise CollectionNotFound(f"No collection {collection_id}.")
            return await placement_of(self._r, self._profiles, tx, row)

        return await self._tx.run_in_tx(work, read_only=True)
