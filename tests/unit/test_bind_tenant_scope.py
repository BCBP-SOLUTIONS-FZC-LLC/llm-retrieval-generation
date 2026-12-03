"""``bind_tenant_scope`` refuses what is not an ordinary tenant (RLS, §4.8.1)."""

from __future__ import annotations

from uuid import uuid4

import pytest

from rag.domain.corpus.collection import PLATFORM
from rag.infrastructure.persistence.pools import bind_tenant_scope


def test_the_platform_sentinel_cannot_be_bound() -> None:
    with pytest.raises(ValueError, match="PLATFORM"), bind_tenant_scope(PLATFORM):
        pass


def test_a_non_uuid_cannot_be_bound() -> None:
    with pytest.raises(TypeError), bind_tenant_scope("system"):  # type: ignore[arg-type]
        pass


def test_an_ordinary_tenant_binds() -> None:
    with bind_tenant_scope(uuid4()):
        pass
