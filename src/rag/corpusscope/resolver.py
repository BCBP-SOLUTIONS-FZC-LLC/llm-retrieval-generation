"""Scope resolution (§6.2, §13.2): who may read which collections, at which level."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TypeVar
from uuid import UUID

from .errors import (
    ScopeError,
    ScopeLevelInsufficient,
    ScopeNotFound,
    ScopeStoreUnavailable,
    TenderAccessUnavailable,
)
from .model import (
    PLATFORM,
    STATUS_ACTIVE,
    TYPE_REFERENCE,
    TYPE_TENANT,
    TYPE_TENDER,
    CollectionRow,
    Level,
    Principal,
    ScopeRequest,
)
from .ports import CollectionStore, GrantProjector, ScopeCache, TenderAccess
from .token import ScopedCollection, ScopeToken

T = TypeVar("T")

_VERSION_SEP = "|"
"""Splits a cache entry into the corpus version it was resolved under and the token. A version is
hex, so the first separator is always the boundary; an entry from before versions began (it starts
with ``{``) never equals one and is a miss."""

GENERATING_ROLES = frozenset({"tenant_owner", "tenant_admin", "tender_admin", "member"})
"""§6.2 role table: IAM's four roles all resolve to ``generate``; no role means ``search``."""

TAC4_LEVELS = {"view": Level.ANSWER, "edit": Level.GENERATE, "approve": Level.GENERATE}
"""§4.7.2 (LD-21). An unknown label confers nothing (fail closed)."""

DEFAULT_WEIGHTS = {
    TYPE_TENDER: Decimal("1.00"),
    TYPE_TENANT: Decimal("0.85"),
    TYPE_REFERENCE: Decimal("0.70"),
}
"""HLD §7.3: L2 1.00, L1 0.85, L0 0.70 (rev 2.205; the first cut had 0.90 and 0.80, with no recorded
reason). A Domain Profile may choose other weights, which this library does not see, so these are
the fallback. ``weight_override`` on the row wins."""


MAX_PROJECTION_WRITES = 4
MAX_LIVE_PROJECTIONS = 32
"""CG-11 is best effort: at most this many writes run at once and this many tasks are live; past
that a projection is dropped, never queued, so it cannot degrade the authoritative scope read."""


def _mac(key: bytes, cache_key: str, version: str, body: str) -> str:
    """HMAC-SHA256 over the entry's key, version and body: it binds the token to where it lives."""
    return hmac.new(key, f"{cache_key}\n{version}\n{body}".encode(), hashlib.sha256).hexdigest()


def _digest(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def role_level(principal: Principal) -> Level:
    """The level a tenant role confers (§6.2): ``generate`` for any IAM role, else ``search``."""
    return Level.GENERATE if principal.roles & GENERATING_ROLES else Level.SEARCH


@dataclass(slots=True)
class ScopeResolver:
    """Resolves a ``ScopeToken``. Fails closed everywhere: no default scope, no breaker (§14.3).

    ``store_timeout_seconds`` bounds each primary read and TAC-4 call (100 ms, one retry).
    ``cache`` holds whole resolutions for ``cache_ttl_seconds`` (SCOPE-4); a cache error is a
    miss. ``clock`` is injectable for tests.
    """

    store: CollectionStore
    tac4: TenderAccess
    cache: ScopeCache | None = None
    token_ttl_seconds: int = 600
    cache_ttl_seconds: int = 60
    store_timeout_seconds: float = 0.1
    weights: dict[str, Decimal] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    projector: GrantProjector | None = None
    cache_hmac_key: bytes | None = None
    """Keys a MAC on every cache entry. ``token.resolution_hash`` is a plain SHA-256, so anyone who
    can write to the cache can recompute it and forge a scope; the MAC needs this key, which the
    cache never holds. ``None`` (local runs) stores and accepts an entry with no MAC."""
    _projections: set[asyncio.Task[None]] = field(default_factory=set, repr=False)
    _writes: asyncio.Semaphore = field(
        default_factory=lambda: asyncio.Semaphore(MAX_PROJECTION_WRITES), repr=False
    )

    async def resolve(
        self, principal: Principal, request: ScopeRequest, *, required: Level | None = None
    ) -> ScopeToken:
        """The token for ``request``; ``required`` is the operation's level (§5.3).

        Raises ``ScopeNotFound``, ``ScopeLevelInsufficient`` or ``ScopeStoreUnavailable``.
        """
        now = self.clock()
        token, version = await self._cached(principal, request, now)
        if token is None:
            answers: dict[UUID, tuple[Level | None, datetime]] = {}
            try:
                token = await self._fresh(principal, request, now, answers)
            finally:  # a no-access answer is an answer too (CG-5); an unread one is not recorded
                self._project(principal, answers)
            await self._store_cache(principal, request, token, version)
        if required is not None and token.level < required:
            raise ScopeLevelInsufficient(f"requires {required.label}, holds {token.level.label}")
        return token

    # --- cache -----------------------------------------------------------------------------

    def _key(self, principal: Principal, request: ScopeRequest) -> str:
        who = "-" if principal.principal_id is None else str(principal.principal_id)
        # The LLD key carries a department hash only; roles feed the level, so they join it.
        standing = _digest(
            ",".join(sorted(map(str, principal.departments))), ",".join(sorted(principal.roles))
        )
        asked = _digest(
            json.dumps(
                [
                    None if request.tender_id is None else str(request.tender_id),
                    sorted(map(str, request.collection_ids)),
                    sorted(request.collection_types),
                ]
            )
        )
        return f"{principal.tenant_id}:scope:{who}:{standing}:{asked}"

    async def _cached(
        self, principal: Principal, request: ScopeRequest, now: datetime
    ) -> tuple[ScopeToken | None, str | None]:
        """``(token, version)``: the token if one is cached and valid, and the corpus version.

        The version is read **before** any rows are, in the same round trip as the entry. A write
        that commits after that read moves the version on, so what this resolution stores is never
        served again; one that committed before it is in the rows this resolution loads.
        """
        if self.cache is None:
            return None, None
        try:
            raw, version = await asyncio.gather(
                self.cache.get(self._key(principal, request)),
                self.cache.scope_version(principal.tenant_id),
            )
        except Exception:  # a failing cache is a miss (§11.4)
            return None, None
        if raw is None or version is None:
            return None, version
        try:
            stored, _, rest = raw.partition(_VERSION_SEP)
            if stored != version:  # a collection write since this entry was made
                return None, version
            body = rest
            if self.cache_hmac_key is not None:
                mac, _, body = rest.partition(_VERSION_SEP)
                expected = _mac(self.cache_hmac_key, self._key(principal, request), version, body)
                if not hmac.compare_digest(mac, expected):  # forged, or moved from another key
                    return None, version
            token = ScopeToken.from_json(body)
        except Exception:  # a corrupt entry is a miss (§11.4)
            return None, version
        fresh = now - token.resolved_at < timedelta(seconds=self.cache_ttl_seconds)
        mine = (
            token.tenant_id == principal.tenant_id and token.principal_id == principal.principal_id
        )
        live = fresh and mine and now < token.expires_at
        return (token if live else None), version

    async def _store_cache(
        self,
        principal: Principal,
        request: ScopeRequest,
        token: ScopeToken,
        version: str | None,
    ) -> None:
        if self.cache is None or version is None:  # nothing can vouch for the entry: do not store
            return
        key, body = self._key(principal, request), token.to_json()
        entry = f"{version}{_VERSION_SEP}{body}"
        if self.cache_hmac_key is not None:
            mac = _mac(self.cache_hmac_key, key, version, body)
            entry = f"{version}{_VERSION_SEP}{mac}{_VERSION_SEP}{body}"
        try:
            await self.cache.set(key, entry, self.cache_ttl_seconds)
        except Exception:  # noqa: S110 - cache write is best effort
            pass

    # --- resolution ------------------------------------------------------------------------

    async def _read(
        self,
        call: Callable[[], Awaitable[T]],
        *,
        outage: type[ScopeStoreUnavailable] = ScopeStoreUnavailable,
    ) -> T:
        """100 ms, one retry, then ``ScopeStoreUnavailable`` (§13.2, §14.3). Never a default.

        ``outage`` is the error raised once both tries fail: the TAC-4 read names its own, so a
        caller can tell an identity-service outage from a store outage even where this limit, and
        not the client's, is what fired.
        """
        last: Exception | None = None
        for _ in range(2):
            try:
                return await asyncio.wait_for(call(), self.store_timeout_seconds)
            except ScopeError:
                raise
            except Exception as exc:
                last = exc
        raise outage("grant state could not be read") from last

    def _project(
        self, principal: Principal, answers: dict[UUID, tuple[Level | None, datetime]]
    ) -> None:
        """Hand one resolution's TAC-4 answers to the projector in a background task (CG-11).

        Never awaited by the request, and never raises into it: a failed, slow or dropped write
        changes nothing about the resolution.
        """
        projector, who = self.projector, principal.principal_id
        if projector is None or who is None or not answers:
            return
        if len(self._projections) >= MAX_LIVE_PROJECTIONS:
            return  # dropped, not queued: the next uncached resolution answers again

        async def run() -> None:
            async with self._writes:
                try:
                    await projector.project(principal.tenant_id, who, answers)
                except Exception:  # noqa: S110 - best effort; the projector logs ids itself
                    pass

        task = asyncio.get_running_loop().create_task(run())
        self._projections.add(task)
        task.add_done_callback(self._projections.discard)

    async def aclose(self) -> None:
        """Cancel and await the live projections (shutdown path)."""
        tasks = list(self._projections)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._projections.clear()

    async def _fresh(
        self,
        principal: Principal,
        request: ScopeRequest,
        now: datetime,
        answers: dict[UUID, tuple[Level | None, datetime]] | None = None,
    ) -> ScopeToken:
        rows = await self._read(lambda: self.store.load(principal.tenant_id))
        # Defence in depth beside RLS: only this tenant's rows and the PLATFORM reference rows.
        rows = [
            r
            for r in rows
            if r.tenant_id == principal.tenant_id
            or (r.type == TYPE_REFERENCE and r.tenant_id == PLATFORM)
        ]
        named = set(request.collection_ids)
        candidates = [r for r in rows if r.status == STATUS_ACTIVE]  # COL-10, SCOPE-11
        if request.collection_types:
            candidates = [r for r in candidates if r.type in request.collection_types]
        if request.tender_id is not None:
            candidates = [
                r for r in candidates if r.type != TYPE_TENDER or r.tender_id == request.tender_id
            ]
        if named:
            candidates = [r for r in candidates if r.id in named]

        tac_cache: dict[UUID, Level | None] = {}
        granted: list[tuple[CollectionRow, Level]] = []
        for row in candidates:
            level = await self._standing(principal, request, row, tac_cache, answers)
            if level is not None:
                granted.append((row, level))

        got = {r.id for r, _ in granted}
        # A named collection or tender that resolves nothing is a 404, never a silent narrowing.
        if named - got:
            raise ScopeNotFound("a named collection is not available")
        if request.tender_id is not None and not any(
            r.type == TYPE_TENDER and r.tender_id == request.tender_id for r, _ in granted
        ):
            raise ScopeNotFound("the named tender has no collection in scope")
        if not granted:
            raise ScopeNotFound("nothing is in scope")  # SCOPE-6: no fallback, no widening

        scoped = tuple(self._scoped(r, lvl) for r, lvl in granted)
        # Reference collections confer no standing (§6.2); counting them in the clamp would
        # make every unnamed request `search`. Deviation recorded in the plan.
        standing = [c.level for c in scoped if c.type != TYPE_REFERENCE] or [Level.SEARCH]
        return ScopeToken.create(
            tenant_id=principal.tenant_id,
            principal_id=principal.principal_id,
            collections=scoped,
            level=min(standing),
            clamped=len(set(standing)) > 1,
            resolved_at=now,
            expires_at=now + timedelta(seconds=self.token_ttl_seconds),
        )

    async def _standing(
        self,
        principal: Principal,
        request: ScopeRequest,
        row: CollectionRow,
        tac_cache: dict[UUID, Level | None],
        answers: dict[UUID, tuple[Level | None, datetime]] | None = None,
    ) -> Level | None:
        if row.type == TYPE_REFERENCE:
            return Level.SEARCH
        if row.type == TYPE_TENANT:
            return role_level(principal)
        if not row.is_restricted:
            mine = set(principal.departments)  # CG-1: departments, never a row
            if mine & set(row.owning_departments):
                return role_level(principal)
            # A shared department may read and search, and acts on nothing.
            return Level.SEARCH if mine & set(row.shared_departments) else None
        # Restricted: only where the request names the tender or the collection (§4.7.2).
        asked = request.tender_id == row.tender_id or row.id in request.collection_ids
        if not asked or principal.principal_id is None:
            return None
        if row.tender_id not in tac_cache:
            who = principal.principal_id
            label = await self._read(
                lambda: self.tac4.level(principal.tenant_id, row.tender_id, who),
                outage=TenderAccessUnavailable,
            )
            tac_cache[row.tender_id] = None if label is None else TAC4_LEVELS.get(label)
        if answers is not None:
            answers[row.id] = (tac_cache[row.tender_id], self.clock())
        return tac_cache[row.tender_id]

    def _scoped(self, row: CollectionRow, level: Level) -> ScopedCollection:
        weight = (
            Decimal(str(row.weight_override)).quantize(Decimal("0.01"))
            if row.weight_override is not None
            else self.weights[row.type]
        )
        return ScopedCollection(
            id=row.id,
            type=row.type,
            level=level,
            weight=weight,
            physical_collection=row.physical_collection,
            shard_key=row.shard_key,
            tenant_id=row.tenant_id,
            tender_id=row.tender_id,
            index_generation=row.active_generation,
            purge_epoch=row.purge_epoch,
            embedding_profile=row.active_embedding_profile,
        )
