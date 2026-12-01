"""A busy row lock on a generation write is the typed 503, not a 500 (``lock_timeout``, 55P03).

The statements here wait on row locks (``FOR UPDATE``, the audit chain head). Where the pool's
``lock_timeout`` expires, Postgres raises SQLSTATE 55P03; the routes list
``ARTEFACT_STORE_UNWRITABLE`` for exactly this ("the artefact could not be recorded, try again").
Mapped here, at the repository, so every unit of work through these classes gets it whichever
runner it is built on. The Worker Pool's ``PgEngineRepository`` and the sweeps' repositories are
not wrapped: their callers retry on the raw error.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Awaitable, Callable
from typing import Any

import pgcommon
from fastapicommon.logging import get_logger

from rag.domain.shared.errors import DomainError, ErrorCode

log = get_logger(__name__)


def _guard[**P, R](fn: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    @functools.wraps(fn)
    async def wrapped(*args: P.args, **kw: P.kwargs) -> R:
        try:
            return await fn(*args, **kw)
        except DomainError:
            raise
        except Exception as exc:
            if pgcommon.is_lock_not_available(exc):
                log.warning("generation_row_lock_busy", error_type=type(exc).__name__)
                raise DomainError(
                    ErrorCode.ARTEFACT_STORE_UNWRITABLE,
                    "The artefact store is busy; try again.",
                ) from exc
            raise

    return wrapped


def unwritable_on_lock_timeout[C: type[Any]](cls: C) -> C:
    """Class decorator: public coroutine methods map 55P03 to ``ARTEFACT_STORE_UNWRITABLE``."""
    for name, member in list(vars(cls).items()):
        if not name.startswith("_") and inspect.iscoroutinefunction(member):
            setattr(cls, name, _guard(member))
    return cls
