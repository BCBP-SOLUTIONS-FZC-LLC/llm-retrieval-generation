"""Wave-3a security-review fixes: key ambiguity and the ungranted tender-less artefact."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from rag.application.generation.artefact_access import require_artefact_access
from rag.domain.retrieval.text import digest
from rag.domain.shared.errors import DomainError, ErrorCode


def test_digest_parts_cannot_slide_across_the_separator() -> None:
    assert digest("x|y", "") != digest("x", "y")


class _Tx:
    async def run_in_tx(self, fn: Any, *, read_only: bool = False) -> Any:
        return await fn(None)


class _Reader:
    async def recorded_collection_ids(self, tx: Any, artefact_id: Any) -> Any:
        from rag.domain.generation.access import RecordedCollections

        return RecordedCollections(chunk_collection_ids=(uuid4(),))


class _Scope:
    def __init__(self, code: ErrorCode) -> None:
        self.code = code

    async def require_level(self, identity: Any, target: Any, level: Any) -> None:
        raise DomainError(self.code, "x")


@pytest.mark.parametrize("tender", [None, uuid4()])
async def test_ungranted_level_is_404_only_for_a_tenderless_artefact(tender: Any) -> None:
    call = require_artefact_access(
        _Tx(),  # type: ignore[arg-type]
        _Reader(),  # type: ignore[arg-type]
        _Scope(ErrorCode.GRANT_LEVEL_INSUFFICIENT),  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        artefact_id=uuid4(),
        tender_id=tender,
        created_by=None,
        level="answer",  # type: ignore[arg-type]
    )
    with pytest.raises(DomainError) as exc:
        await call
    want = ErrorCode.ARTEFACT_NOT_FOUND if tender is None else ErrorCode.GRANT_LEVEL_INSUFFICIENT
    assert exc.value.code is want
