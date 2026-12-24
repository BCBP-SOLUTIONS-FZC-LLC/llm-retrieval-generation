"""The most recipients one start call may name (Tender's reply of 9 December 2026, item F3).

A recipient is an identifier the run echoes on its events (LD-83). The cap is a setting, not a
constant: a large tenant has more departments and step holders than a small one. It is the same
for a tenant of one plan and can differ per plan; A-6 carries no plan, so it takes the default.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from rag.domain.shared.errors import DomainError, ErrorCode

HARD_MAX = 1000
"""The request model's own bound. No setting may exceed it, so a request cannot be unbounded."""


@dataclass(frozen=True, slots=True)
class RecipientCap:
    """The default cap and the per-plan overrides, both from settings."""

    default: int = 50
    by_plan: Mapping[str, int] = field(default_factory=dict)

    def limit(self, plan: str | None) -> int:
        """The cap that applies to ``plan`` (the default where it is missing or has no override)."""
        return self.by_plan.get((plan or "").lower(), self.default)

    def enforce(self, count: int, plan: str | None) -> None:
        """``422 RECIPIENTS_OVER_CAP`` where a call names more recipients than the cap."""
        limit = self.limit(plan)
        if count > limit:
            raise DomainError(
                ErrorCode.RECIPIENTS_OVER_CAP, f"A request may name at most {limit} recipients."
            )
