"""The recipient cap (Tender's reply of 9 December 2026, item F3)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from rag.domain.shared.errors import DomainError, ErrorCode
from rag.domain.workflows.recipient_cap import RecipientCap
from rag.infrastructure.config import Settings
from rag.presentation.workflows_dependencies import recipient_cap_of


def test_the_default_is_fifty_and_the_cap_itself_is_allowed() -> None:
    cap = RecipientCap()
    cap.enforce(50, "pro")
    with pytest.raises(DomainError) as exc:
        cap.enforce(51, "pro")
    assert exc.value.code is ErrorCode.RECIPIENTS_OVER_CAP


def test_a_plan_override_applies_to_that_plan_only() -> None:
    cap = RecipientCap(50, {"enterprise": 200})
    cap.enforce(200, "Enterprise")  # the plan header is matched in lower case
    cap.enforce(50, "pro")
    with pytest.raises(DomainError):
        cap.enforce(51, "pro")
    with pytest.raises(DomainError):
        cap.enforce(201, "enterprise")


def test_a_missing_plan_takes_the_default() -> None:
    assert RecipientCap(50, {"enterprise": 200}).limit(None) == 50


def test_the_settings_build_the_cap_and_bound_it() -> None:
    assert recipient_cap_of(Settings()).limit("pro") == 50
    s = Settings(recipient_cap=80, recipient_cap_enterprise=300)
    cap = recipient_cap_of(s)
    assert (cap.limit("starter"), cap.limit("enterprise")) == (80, 300)
    for bad in (0, 1001):
        with pytest.raises(ValidationError):
            Settings(recipient_cap=bad)
