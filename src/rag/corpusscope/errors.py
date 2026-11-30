"""Failures of scope resolution and filter construction. The service maps them to §24 codes."""

from __future__ import annotations


class ScopeError(Exception):
    """Base class."""


class ScopeNotFound(ScopeError):  # noqa: N818
    """Nothing in scope, or a named collection not granted/active: ``404`` (CG-8, SCOPE-6)."""


class ScopeLevelInsufficient(ScopeError):  # noqa: N818
    """A grant is held below the operation's level: ``403``."""


class ScopeStoreUnavailable(ScopeError):  # noqa: N818
    """Grant state cannot be read: refuse, never default (CG-4)."""


class TenderAccessUnavailable(ScopeStoreUnavailable):  # noqa: N818
    """TAC-4 could not answer (timeout, unreachable, 5xx, unreadable): retryable, not ``no access``.

    Still a ``ScopeStoreUnavailable``, so a caller that does not tell them apart refuses as before.
    """


class TenderAccessRefused(ScopeError):  # noqa: N818
    """TAC-4 refused the caller (a 4xx): a configuration or code fault, not an outage. No retry."""


class PhysicalCollectionMissing(ScopeError):  # noqa: N818
    """The vector store answered ``404``: no such collection (or shard) holds this one's points.

    Qdrant's answer, not an outage. What it means depends on the collection: for one that Ingestion
    has been writing to it is a fault and stays a failed search; for the ``reference`` collection,
    which exists as a row from the start but is loaded only when the platform decides to, it is an
    empty corpus. The caller decides, so this carries what it needs to.
    """

    def __init__(self, collection_id: object, collection_type: str) -> None:
        super().__init__(f"no vector collection for {collection_type} collection {collection_id}")
        self.collection_id = collection_id
        self.collection_type = collection_type


class ScopeExpired(ScopeError):  # noqa: N818
    """An expired token cannot build a filter (SCOPE-3). Callers re-resolve."""


class FilterError(ScopeError):
    """A filter cannot be built safely: bad sentinel, foreign collection, empty corpus."""
