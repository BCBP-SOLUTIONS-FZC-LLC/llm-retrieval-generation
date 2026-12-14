"""Corpus domain failures, each fixed to one §24 code (rendered by ``presentation/errors.py``)."""

from __future__ import annotations

from typing import Any

from rag.domain.shared.errors import DomainError, ErrorCode


class CollectionNotFound(DomainError):
    """``404 COLLECTION_NOT_FOUND``: absent, or not in the caller's scope (CG-8)."""

    def __init__(self, detail: str = "No such collection.") -> None:
        super().__init__(ErrorCode.COLLECTION_NOT_FOUND, detail)


class CollectionFrozen(DomainError):
    """``409 COLLECTION_FROZEN``: the tenant is suspended; the caller holds and retries."""

    def __init__(self, detail: str = "The tenant's corpus is frozen.") -> None:
        super().__init__(ErrorCode.COLLECTION_FROZEN, detail)


class CollectionPurging(DomainError):
    """``410 COLLECTION_PURGING``: the tender or tenant is being purged; the caller discards."""

    def __init__(self, detail: str = "The collection is being purged.") -> None:
        super().__init__(ErrorCode.COLLECTION_PURGING, detail)


class CollectionNotProvisioned(DomainError):
    """``409 COLLECTION_NOT_PROVISIONED``: a reference corpus is never created by an upload."""

    def __init__(self, detail: str = "The reference collection is not provisioned.") -> None:
        super().__init__(ErrorCode.COLLECTION_NOT_PROVISIONED, detail)


class GenerationNotVerified(DomainError):
    """``409 GENERATION_NOT_VERIFIED``: only a ``verified`` generation can be activated (IG-5)."""

    def __init__(self, detail: str = "The index generation is not verified.") -> None:
        super().__init__(ErrorCode.GENERATION_NOT_VERIFIED, detail)


class EmbeddingProfileMismatch(DomainError):
    """``409 EMBEDDING_PROFILE_MISMATCH``: the generation's profile cannot be activated (C-I4)."""

    def __init__(self, detail: str) -> None:
        super().__init__(ErrorCode.EMBEDDING_PROFILE_MISMATCH, detail)


class OptimisticLockConflict(DomainError):
    """``409 OPTIMISTIC_LOCK_CONFLICT``, carrying the current version as ``recordVersion``."""

    def __init__(self, detail: str, current_version: int | None = None) -> None:
        extensions: dict[str, Any] = {}
        if current_version is not None:
            extensions["recordVersion"] = current_version
        super().__init__(ErrorCode.OPTIMISTIC_LOCK_CONFLICT, detail, extensions=extensions)


class MigrationMismatch(DomainError):
    """``409 MIGRATION_MISMATCH``: not the recorded attempt, or not a provisioning target."""

    def __init__(self, detail: str) -> None:
        super().__init__(ErrorCode.MIGRATION_MISMATCH, detail)


class MigrationIncomplete(DomainError):
    """``409 MIGRATION_INCOMPLETE``: no cutover yet (C-I8 short count, or C-I4 on the target)."""

    def __init__(
        self,
        points_expected: int | None = None,
        points_reported: int | None = None,
        detail: str = "The copy reports fewer points than the source holds.",
    ) -> None:
        """Counts go in the body where there are some (C-I4 on an uncut target has none)."""
        extensions = (
            {}
            if points_expected is None or points_reported is None
            else {"pointsExpected": points_expected, "pointsReported": points_reported}
        )
        super().__init__(ErrorCode.MIGRATION_INCOMPLETE, detail, extensions=extensions)


class InvalidTransition(RuntimeError):
    """A state-machine edge the LLD does not draw. A defect of the caller, never a client error."""


class CollectionSlotConflict(Exception):  # noqa: N818 - named for the conflict, like the DB error
    """Another row holds this tender's slot under a different id (``uq_coll_tender``, COL-9).

    ``INSERT ... ON CONFLICT DO NOTHING`` swallows every unique violation, so a conflict that is
    not the concurrent first-document race on the derived id is raised here. It carries what
    Postgres' own error would (``sqlstate`` 23505 and the constraint name), which is exactly what
    ``pgcommon.is_unique_violation`` and ``pgcommon.constraint_name`` read, so callers classify it
    the same way and this layer never imports a database driver.
    """

    sqlstate = "23505"
    constraint_name = "uq_coll_tender"

    def __init__(self) -> None:
        super().__init__(self.constraint_name)


class ListTimedOut(Exception):  # noqa: N818 - named for the wait that ran out, like the DB errors
    """The P-1 list read did not answer within its bound (§14.3).

    The route answers the platform's ``503 REQUEST_TIMEOUT``. Never carries data.
    """
