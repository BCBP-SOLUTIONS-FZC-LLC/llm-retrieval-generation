"""What the engine raises. It knows nothing of Temporal (WB-7); the activity wrappers translate.

Every message is fixed and content-free: an exception text can reach Temporal history, which
purge and erasure do not reach (ASYNC-12, workers LLD P0-4).
"""

from __future__ import annotations


class EngineError(Exception):
    """Base of every error the engine raises."""


class RunGone(EngineError):  # noqa: N818
    """The run's row no longer exists: a purge or an offboarding erased it (ART-9, EVT-15).

    Not a failure. The workflow ends quietly with a metric and pages nobody; there is nothing left
    to record a failure on (workers LLD P0-6).
    """

    def __init__(self) -> None:
        super().__init__("run_gone")


class ScopeRevoked(EngineError):  # noqa: N818
    """Re-resolved scope is empty: the principal can no longer read what the run needs."""

    def __init__(self) -> None:
        super().__init__("scope_revoked")


class QuotaRefused(EngineError):  # noqa: N818
    """The Gateway refused for quota. A result, not a failure: the run suspends (WP-8)."""

    def __init__(self) -> None:
        super().__init__("quota_refused")


class ResidencyRefused(EngineError):  # noqa: N818
    """No capacity in the residency the tenant requires. Terminal (WR-1)."""

    def __init__(self) -> None:
        super().__init__("residency_refused")


class SchemaViolation(EngineError):  # noqa: N818
    """A model answer broke the schema it was asked to follow. Terminal (WP-8)."""

    def __init__(self) -> None:
        super().__init__("schema_violation")


class ContentCheckFailed(EngineError):  # noqa: N818
    """A prompt layer matched the pinned profile's content policy (§15.3). Terminal: never retried.

    ``layer`` and ``rule`` name where and which; the text is never carried (ASYNC-12).
    """

    def __init__(self, layer: str = "", rule: str = "") -> None:
        super().__init__("content_check_failed")
        self.layer, self.rule = layer, rule


class ProfileInvalid(EngineError):  # noqa: N818
    """A content rule of the pinned profile does not compile: a profile fault, never a pass."""

    def __init__(self) -> None:
        super().__init__("profile_invalid")


class InferenceUnavailable(EngineError):  # noqa: N818
    """The Gateway or a backend could not answer. Retryable up to the activity's attempts."""

    def __init__(self) -> None:
        super().__init__("inference_unavailable")


class RunTerminal(EngineError):  # noqa: N818
    """The run already ended (cancelled, failed or complete) before this write: nothing was written.

    The API service or a purge got there first and its outcome stands (WB-6). The activity returns
    ``skipped_terminal`` and the workflow stops.
    """

    def __init__(self) -> None:
        super().__init__("run_terminal")


class ContentUnavailable(EngineError):  # noqa: N818
    """A section's stored text could not be read, or no longer matches its digest (ASV-4).

    Retryable: the object store may recover. The message never names the section or its text.
    """

    def __init__(self) -> None:
        super().__init__("content_unavailable")


class ContentIntegrityFailure(ContentUnavailable):  # noqa: N818
    """A section's stored text is permanently wrong. Not retryable: fail at once.

    Its bytes do not match the stored digest, or its reference lies outside the run's tenant
    prefix (ASV-4).

    A subclass of ``ContentUnavailable``, so a handler that does not tell them apart still works.
    """

    def __init__(self) -> None:
        EngineError.__init__(self, "content_integrity_failure")


class ProfileUnavailable(EngineError):  # noqa: N818
    """The run's Domain Profile cannot be served now (Tender outage). Retryable; never a default.

    Generation and extraction never run on the platform default profile, so an outage is a wait
    and a retry, not a degraded run (Tender, 27 Nov 2026).
    """

    def __init__(self) -> None:
        super().__init__("profile_unavailable")


class ProfileVersionNotFound(EngineError):  # noqa: N818
    """Tender holds no such Domain Profile version: the run's pinned version is gone. Terminal.

    A published version never changes and is never removed (Tender HLD §7.3), so this is not an
    outage. Do not retry and do not run on another profile; alert.
    """

    def __init__(self) -> None:
        super().__init__("profile_version_not_found")


class IamUnavailable(EngineError):  # noqa: N818
    """IAM (the I-8 memberships read or the TAC-4 tender check) could not answer. Retryable.

    A 5xx, a timeout, an unreachable host or an unreadable body. Never read as "not a member" or
    "no access": that would end live runs on an outage.
    """

    def __init__(self) -> None:
        super().__init__("iam_unavailable")


class IamRefused(EngineError):  # noqa: N818
    """IAM refused this caller (a 4xx on I-8 or TAC-4), or answered a status we do not know.

    A configuration or contract fault that a retry cannot fix: do not retry, and alert.
    """

    def __init__(self) -> None:
        super().__init__("iam_refused")


class TenantAccessSuspended(EngineError):  # noqa: N818
    """The tenant's subscription is ``suspended``. Resumable, but the run row is the pause state.

    IAM's answer is cached for up to 300 s, so this can arrive while the row still says
    ``generating``, and again after reactivation. Retry with backoff, bounded past that cache, and
    enter the suspended wait only when the row says ``suspended`` (written by the freeze consumer).
    """

    def __init__(self) -> None:
        super().__init__("tenant_access_suspended")


class TenantInactive(EngineError):  # noqa: N818
    """The tenant's subscription is ``trial_expired`` or ``offboarded``. Terminal."""

    def __init__(self) -> None:
        super().__init__("tenant_inactive")


class TenantReadOnly(EngineError):  # noqa: N818
    """The tenant is cancelled and in its read-only grace (``read_only``). Terminal for generation.

    Generation is a write, and a cancelled tenant keeps read access only (LD-46).
    """

    def __init__(self) -> None:
        super().__init__("tenant_read_only")


class NothingToMint(EngineError):  # noqa: N818
    """No section has a version, so there is no document to roll up. The workflow fails the run."""

    def __init__(self) -> None:
        super().__init__("nothing_to_mint")
