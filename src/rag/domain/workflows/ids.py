"""Deterministic workflow identity and task-queue choice (LLD §9.2, RUN-2, WP-10)."""

from __future__ import annotations

from uuid import UUID

from rag.domain.shared.errors import DomainError, ErrorCode

REGEN_PREFIX = "regen:"
KNOWN_PLANS = frozenset({"starter", "pro", "enterprise"})
"""The plan names IAM sends in ``x-plan``, compared in lower case (IAM note 2026-11-29, IA-4).

IAM's ``tenant_plan`` enum: a fourth plan needs a migration on their side. A trial is a status, not
a plan, and a ``model_tier`` is never a plan. Empty on an operator request.
"""
ENTERPRISE_PLANS = frozenset({"enterprise"})
"""Plans that get the enterprise queues, compared in lower case.

One constant so the API service and the Worker Pool (which imports the engine) can never disagree
on which tenants are enterprise (workers LLD WQ-1).
"""


def original_workflow_id(artefact_id: UUID) -> str:
    """An async original runs under its artefact's id (RUN-2)."""
    return str(artefact_id)


def regeneration_workflow_id(base_version_id: UUID) -> str:
    """A document regeneration runs under ``regen:{base_version_id}`` (RUN-2, LD-55).

    One artefact has many runs, so the artefact id would collide with the run that produced it;
    the base version belongs to exactly one artefact, so this id is unique and a repeat from the
    same base version computes the same id and is absorbed by the engine.
    """
    return f"{REGEN_PREFIX}{base_version_id}"


def require_known_plan(plan: str | None) -> str:
    """The plan in lower case, or ``403 PLAN_NOT_RECOGNISED`` where it is missing or unknown.

    The plan decides the queue and so the capacity a run gets: guessing a tier for a tenant whose
    plan we cannot place would run it where it should not be (H-9, workers LLD WQ-7).
    """
    if plan is None or plan.lower() not in KNOWN_PLANS:
        raise DomainError(ErrorCode.PLAN_NOT_RECOGNISED, "The tenant's plan is not recognised.")
    return plan.lower()


def task_queue_for(
    plan: str | None,
    residency_mode: str,
    *,
    default: str,
    enterprise: str,
    strict: str,
    enterprise_plans: frozenset[str] = ENTERPRISE_PLANS,
    dedicated: bool | None = None,
) -> str:
    """The queue for the tenant (WP-10): strict residency, then enterprise, else shared.

    Strict residency wins over plan: a strict tenant needs a queue of its own whatever it pays.
    A missing or unknown plan is refused first, for every residency (``require_known_plan``).

    ``dedicated`` is the choice made at run start from the tenant's grant (``DedicatedQueueChoice``)
    and stored with the run. Where it is ``None`` (a run from before it was stored, or no grant
    source) the plan decides, as it always did.
    """
    tier = require_known_plan(plan)
    if residency_mode != "standard":
        return strict
    if (tier in enterprise_plans) if dedicated is None else dedicated:
        return enterprise
    return default
