"""C-I4 activation (§13.7), C-I6 purge epoch, C-I8 promotion result (§13.5)."""

from __future__ import annotations

import asyncio
from uuid import UUID, uuid4

from fastapicommon.logging import get_logger

from rag.application.corpus.commands import (
    ActivateGenerationCommand,
    MigrationOutcome,
    MigrationResultCommand,
    RetryMigrationCommand,
)
from rag.application.corpus.dtos import (
    ActivationDto,
    MigrationResultDto,
    PurgeEpochDto,
    RetryMigrationDto,
)
from rag.application.corpus.events import (
    StatusReason,
    collection_status_changed,
    index_generation_activated,
)
from rag.application.corpus.ports import (
    Clock,
    CorpusRepositories,
    PointCounter,
    ScopeInvalidator,
    utc_now,
)
from rag.application.shared.embedding import ProfileCatalogue
from rag.application.shared.events import EventPublisher
from rag.application.shared.ports import TransactionRunner, TxHandle
from rag.domain.corpus.collection import Collection
from rag.domain.corpus.errors import (
    CollectionFrozen,
    CollectionNotFound,
    CollectionPurging,
    EmbeddingProfileMismatch,
    MigrationIncomplete,
    MigrationMismatch,
    OptimisticLockConflict,
)
from rag.domain.corpus.index_generation import IndexGeneration
from rag.domain.shared.enums import CollectionStatus, IndexGenerationStatus
from rag.domain.shared.errors import DomainError, ErrorCode

log = get_logger(__name__)

INT32_MAX = 2**31 - 1
"""``index_generations.generation`` is a 32-bit integer column."""
POINT_COUNT_TIMEOUT_SECONDS = 3.0
"""C-I8 counts Qdrant points while it holds two row locks; the count must end before the 5 s
``lock_timeout`` of a waiting writer does (Q50)."""
FAILURE_REASON_LOG_CHARS = 120


_NOT_CUT_OVER = frozenset({CollectionStatus.PROVISIONING, CollectionStatus.MIGRATION_FAILED})


class ActivateIndexGeneration:
    """C-I4: flip the collection to a `verified` generation, atomically (IG-1, IG-5)."""

    def __init__(
        self,
        tx: TransactionRunner,
        repos: CorpusRepositories,
        events: EventPublisher,
        *,
        profiles: ProfileCatalogue,
        clock: Clock = utc_now,
        scope_cache: ScopeInvalidator | None = None,
    ) -> None:
        self._tx, self._r, self._events, self._clock = tx, repos, events, clock
        self._scope_cache, self._profiles = scope_cache, profiles

    async def execute(self, cmd: ActivateGenerationCommand) -> ActivationDto:
        """Idempotent for an already-active generation (LD-37); stale versions conflict.

        A scope token binds the active generation, so the collection's tenant (the PLATFORM
        sentinel for a reference collection, which every tenant reads) loses its cached scopes.
        """
        dto, owner = await self._tx.run_in_tx(lambda tx: self._run(tx, cmd))
        if self._scope_cache is not None:
            await self._scope_cache.invalidate_scope(owner)
        return dto

    async def _run(
        self, tx: TxHandle, cmd: ActivateGenerationCommand
    ) -> tuple[ActivationDto, UUID]:
        if not 1 <= cmd.generation <= INT32_MAX:  # no such generation, and no query to ask
            raise CollectionNotFound(
                f"Collection {cmd.collection_id} has no generation {cmd.generation}."
            )
        # The row lock serialises racing activations: the loser waits, then sees the moved
        # `record_version` and gets the documented 409 (LD-37), never a unique violation.
        c = await self._r.collections.get(tx, cmd.collection_id, lock=True)
        if c is None:
            raise CollectionNotFound(f"No collection {cmd.collection_id}.")
        if c.status is CollectionStatus.SUPERSEDED:  # a stale id: C-I1 never returns it
            raise CollectionNotFound(f"Collection {c.id} is superseded.")
        if c.is_promotion_target and c.status in _NOT_CUT_OVER:  # C-I8 activates it, not C-I4
            raise MigrationIncomplete(
                detail="A promotion target is activated by the cutover (C-I8), not by C-I4."
            )
        gen = await self._r.generations.get(tx, c.id, cmd.generation)
        if gen is None:
            raise CollectionNotFound(f"Collection {c.id} has no generation {cmd.generation}.")

        if gen.status is IndexGenerationStatus.ACTIVE:  # a retry after a lost response
            assert gen.activated_at is not None
            previous = await self._r.generations.retired_by_activation(
                tx, c.id, gen.activated_at, gen.generation
            )
            return ActivationDto(gen.generation, previous, c.record_version), c.tenant_id
        if c.status is CollectionStatus.FROZEN:
            raise CollectionFrozen()
        if c.status is CollectionStatus.PURGING:
            raise CollectionPurging()

        now = self._clock()
        activated = gen.activate(now)  # IG-5: GENERATION_NOT_VERIFIED for any other status
        current = await self._r.generations.get_active(tx, c.id)
        self._check_profile(gen, current, cmd.observed_embedding_model)
        if c.record_version != cmd.record_version:
            raise OptimisticLockConflict(
                "The collection changed; re-resolve and retry.", c.record_version
            )

        # The retire goes first: uq_gen_active admits one active generation (IG-1).
        previous = None
        if current is not None:
            await self._r.generations.update(tx, current.retire(now))
            previous = current.generation
        await self._r.generations.update(tx, activated)

        updated = c.with_active_generation(gen.generation)
        if c.status is CollectionStatus.PROVISIONING:  # the first activation makes it retrievable
            updated = updated.activate()
        version = await self._r.collections.update(tx, updated, c.record_version)
        if version is None:
            raise OptimisticLockConflict("The collection changed; re-resolve and retry.")
        await self._events.publish(tx, index_generation_activated(c, activated, previous))
        return ActivationDto(gen.generation, previous, version), c.tenant_id

    def _check_profile(
        self, gen: IndexGeneration, current: IndexGeneration | None, observed: str | None
    ) -> None:
        """OQ-128: activate only a generation whose profile the catalogue knows and Ingestion saw.

        A different dimension from the active generation's is refused until the Qdrant layout for
        it is decided (two generations share one physical collection).
        """
        profile = self._profiles.get(gen.embedding_profile)
        if profile is None:
            raise EmbeddingProfileMismatch(
                f"Generation {gen.generation} names embedding profile {gen.embedding_profile!r}, "
                "which the catalogue does not have."
            )
        if observed is not None and observed != profile.expected_model:
            raise EmbeddingProfileMismatch(
                f"Ingestion observed embedding model {observed!r}; profile {profile.ref} "
                f"expects {profile.expected_model!r}."
            )
        held = self._profiles.get(current.embedding_profile) if current else None
        if held is not None and held.dimension != profile.dimension:
            raise EmbeddingProfileMismatch(
                f"Profile {profile.ref} has dimension {profile.dimension}; the active generation "
                f"uses {held.dimension}. A change of dimension is not supported yet."
            )


class BumpPurgeEpoch:
    """C-I6: atomic increment, no `record_version` (§5.7.16, LD-98)."""

    def __init__(
        self,
        tx: TransactionRunner,
        repos: CorpusRepositories,
        *,
        scope_cache: ScopeInvalidator | None = None,
    ) -> None:
        self._tx, self._r, self._scope_cache = tx, repos, scope_cache

    async def execute(self, collection_id: UUID) -> PurgeEpochDto:
        """The new epoch, or ``COLLECTION_NOT_FOUND``.

        A scope token binds the epoch, and a retrieval set is cached under it (§11.3), so a stale
        token would keep serving a set that cites erased content. The collection's tenant (the
        PLATFORM sentinel for a reference collection) loses its cached scopes.
        """

        async def work(tx: TxHandle) -> tuple[PurgeEpochDto, UUID]:
            epoch = await self._r.collections.bump_purge_epoch(tx, collection_id)
            collection = await self._r.collections.get(tx, collection_id)
            if epoch is None or collection is None:
                raise CollectionNotFound(f"No collection {collection_id}.")
            return PurgeEpochDto(epoch), collection.tenant_id

        dto, owner = await self._tx.run_in_tx(work)
        if self._scope_cache is not None:
            await self._scope_cache.invalidate_scope(owner)
        return dto


class ReportMigrationResult:
    """C-I8: the promotion copy finished or failed; completion is the atomic cutover."""

    def __init__(
        self,
        tx: TransactionRunner,
        repos: CorpusRepositories,
        events: EventPublisher,
        points: PointCounter,
        *,
        clock: Clock = utc_now,
        scope_cache: ScopeInvalidator | None = None,
        count_timeout_seconds: float = POINT_COUNT_TIMEOUT_SECONDS,
    ) -> None:
        self._tx, self._r, self._events = tx, repos, events
        self._points, self._clock, self._scope_cache = points, clock, scope_cache
        self._count_timeout = count_timeout_seconds

    async def execute(self, cmd: MigrationResultCommand) -> MigrationResultDto:
        """Idempotent on ``migration_id``; ``points_copied`` is checked, not trusted.

        The cutover supersedes one collection and activates another in one transaction, so the
        tenant's cached scopes go (a failure moves nothing that is in scope, and drops them anyway).
        """
        dto, owner = await self._tx.run_in_tx(lambda tx: self._run(tx, cmd))
        if self._scope_cache is not None:
            await self._scope_cache.invalidate_scope(owner)
        return dto

    async def _run(
        self, tx: TxHandle, cmd: MigrationResultCommand
    ) -> tuple[MigrationResultDto, UUID]:
        target = await self._r.collections.get(tx, cmd.collection_id, lock=True)
        if target is None:
            raise CollectionNotFound(f"No collection {cmd.collection_id}.")
        return await self._apply(tx, cmd, target), target.tenant_id

    async def _apply(
        self, tx: TxHandle, cmd: MigrationResultCommand, target: Collection
    ) -> MigrationResultDto:
        if not target.is_promotion_target or target.migration_id != cmd.migration_id:
            raise MigrationMismatch("migration_id is not the attempt recorded on the target.")

        done = {
            MigrationOutcome.COMPLETE: CollectionStatus.ACTIVE,
            MigrationOutcome.FAILED: CollectionStatus.MIGRATION_FAILED,
        }[cmd.result]
        if target.status is done:  # a repeat of a result already processed
            return self._body(target)
        if target.status is not CollectionStatus.PROVISIONING:
            raise MigrationMismatch("The target is not in provisioning.")

        if cmd.result is MigrationOutcome.FAILED:
            return await self._fail(tx, target, cmd.reason)
        assert cmd.points_copied is not None  # validated at the boundary: 400 otherwise
        return await self._cutover(tx, target, cmd.points_copied)

    async def _fail(
        self, tx: TxHandle, target: Collection, reason: str | None
    ) -> MigrationResultDto:
        failed = target.fail_migration()  # the source stays active and keeps serving
        version = await self._save(tx, failed, target.record_version)
        # Ingestion's machine code (OBS-2: ids and the code only, bounded; never stored, Q40)
        log.warning(
            "promotion_failed",
            collection_id=str(target.id),
            migration_id=str(target.migration_id),
            reason=(reason or "")[:FAILURE_REASON_LOG_CHARS],
        )
        await self._events.publish(
            tx, collection_status_changed(target, failed, StatusReason.MIGRATION_FAILED)
        )
        return self._body(failed, version)

    async def _cutover(
        self, tx: TxHandle, target: Collection, points_copied: int
    ) -> MigrationResultDto:
        assert target.promoted_from is not None
        source = await self._r.collections.get(tx, target.promoted_from, lock=True)
        if source is None or source.status is not CollectionStatus.ACTIVE:
            raise MigrationMismatch("The source collection is not active.")
        if (source.tenant_id, source.tender_id) != (target.tenant_id, target.tender_id):
            raise MigrationMismatch("The source collection belongs to another tender.")
        expected = await self._count(source)
        if points_copied < expected:  # no cutover; Ingestion runs another catch-up copy
            raise MigrationIncomplete(expected, points_copied)

        now = self._clock()
        # One transaction: the source is superseded before the target activates (uq_coll_active).
        superseded = source.supersede()
        await self._save(tx, superseded, source.record_version)
        gen = await self._r.generations.get(tx, target.id, target.active_index_generation)
        if gen is not None and gen.status is IndexGenerationStatus.VERIFIED:
            await self._r.generations.update(tx, gen.activate(now))
        active = target.activate()
        version = await self._save(tx, active, target.record_version)
        for before, after in ((source, superseded), (target, active)):
            await self._events.publish(
                tx, collection_status_changed(before, after, StatusReason.PROMOTION_CUTOVER)
            )
        return self._body(active, version)

    async def _count(self, source: Collection) -> int:
        """The source's point count, bounded: the row locks are held meanwhile (Q50)."""
        try:
            async with asyncio.timeout(self._count_timeout):
                return await self._points.count_tender_points(source)
        except TimeoutError as exc:
            raise DomainError(
                ErrorCode.SCOPE_STORE_UNAVAILABLE, "The vector store did not answer in time."
            ) from exc

    async def _save(self, tx: TxHandle, c: Collection, expected: int) -> int:
        version = await self._r.collections.update(tx, c, expected)
        if version is None:
            raise OptimisticLockConflict("The collection changed; retry.")
        return version

    @staticmethod
    def _body(c: Collection, version: int | None = None) -> MigrationResultDto:
        return MigrationResultDto(
            c.id, c.status.value, c.record_version if version is None else version
        )


class RetryMigration:
    """Operator retry of a ``migration_failed`` promotion target (CLI ``retry-migration``).

    There is no route. Telling Ingestion to start a new copy is the C-I7 call, which is not built
    (OQ-41): until it exists this changes state and publishes the event, and nothing else.
    """

    def __init__(
        self, tx: TransactionRunner, repos: CorpusRepositories, events: EventPublisher
    ) -> None:
        self._tx, self._r, self._events = tx, repos, events

    async def execute(self, cmd: RetryMigrationCommand) -> RetryMigrationDto:
        """Back to ``provisioning`` under a fresh ``migration_id``, or a refusal."""
        return await self._tx.run_in_tx(lambda tx: self._run(tx, cmd))

    async def _run(self, tx: TxHandle, cmd: RetryMigrationCommand) -> RetryMigrationDto:
        target = await self._r.collections.get(tx, cmd.collection_id, lock=True)
        if target is None or target.tenant_id != cmd.tenant_id:
            raise CollectionNotFound(f"No collection {cmd.collection_id}.")
        if not target.is_promotion_target or target.status is not CollectionStatus.MIGRATION_FAILED:
            raise MigrationMismatch("Only a migration_failed promotion target can be retried.")
        assert target.promoted_from is not None
        source = await self._r.collections.get(tx, target.promoted_from, lock=True)
        if source is None or source.status is not CollectionStatus.ACTIVE:
            raise MigrationMismatch("The source is no longer active; the promotion is moot.")
        retried = target.retry_migration(uuid4())  # a late result of the dead attempt mismatches
        version = await self._r.collections.update(tx, retried, target.record_version)
        if version is None:  # locked, so only a defect reaches here
            raise OptimisticLockConflict("The collection changed; retry.")
        await self._events.publish(
            tx, collection_status_changed(target, retried, StatusReason.MIGRATION_RETRIED)
        )
        assert retried.migration_id is not None
        return RetryMigrationDto(retried.id, retried.status.value, retried.migration_id, version)
