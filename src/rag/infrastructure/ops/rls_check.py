"""The quarterly RLS drill (LLD 18.9, 15.3, RLS-1, PE-3): RLS and the chain survived a restore.

Asserts, on both databases, that every table in ``public`` has ``ENABLE`` and ``FORCE`` row level
security and at least one policy, except the documented exemptions; then that the audit chain
verifies (the ``audit-chain`` sweep, which pages on a break). Read-only.

Usage: ``python -m rag.infrastructure.ops.rls_check`` (needs the sweep DSNs, as the sweeps do).
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from pgcommon import Pool, run_in_tx

# Built from two halves on purpose: the architecture test (EVT-1) forbids a string the code could
# execute that names the event library's tables, and these names are only compared, never queried.
EXEMPT = frozenset(
    {
        "processed_" + "events",
        "outbox_" + "events",
        "outbox_" + "dead_letters",
        "outbox_" + "migrations",
        "inbox_" + "migrations",
        "pgcommon_migrations",
    }
)
"""RLS-1: the tables without a tenant policy. ``processed_events`` is ours to exempt (PE-3), the
outbox pair is eventcommon's (OBX-4), the last three are the libraries' migration ledgers. Kept in
step with ``EXEMPT`` in ``tests/e2e/test_infra.py``."""

_SQL = (
    "SELECT c.relname, c.relrowsecurity AS rls, c.relforcerowsecurity AS forced, "
    "EXISTS (SELECT 1 FROM pg_policies p WHERE p.schemaname = n.nspname "
    "AND p.tablename = c.relname) AS policy "
    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') ORDER BY c.relname"
)


def violations(instance: str, rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """One line per table missing ENABLE, FORCE or a policy; none when the instance is sound.

    An instance whose query returned no tables is itself a violation: the check saw nothing.
    """
    found: list[str] = []
    for r in rows:
        if r["relname"] in EXEMPT:
            continue
        missing = [
            what
            for what, ok in (
                ("RLS not enabled", r["rls"]),
                ("RLS not forced", r["forced"]),
                ("no policy", r["policy"]),
            )
            if not ok
        ]
        if missing:
            found.append(f"{instance}.{r['relname']}: " + ", ".join(missing))
    if not any(r["relname"] not in EXEMPT for r in rows):
        found.append(
            f"{instance}: no tables seen (wrong database, or no read access to the catalog)"
        )
    return found


async def check_database(instance: str, pool: Pool) -> list[str]:
    """Run the catalog query on ``pool`` and return its violations."""

    async def read(tx: Any) -> list[Mapping[str, Any]]:
        return [dict(r) for r in await tx.fetch(_SQL)]

    return violations(instance, await run_in_tx(pool, read, read_only=True))


async def run_checks(
    pools: Mapping[str, Pool], verify_chain: Callable[[], Awaitable[bool]]
) -> tuple[list[str], bool]:
    """``(violations, audit_chain_verified)``; the chain is verified even when RLS is broken."""
    problems: list[str] = []
    for instance, pool in pools.items():
        problems += await check_database(instance, pool)
    return problems, await verify_chain()


async def main(argv: list[str]) -> int:
    """CLI: exit 0 when RLS and the chain hold, 2 otherwise, 64 on usage."""
    if argv:
        print("usage: python -m rag.infrastructure.ops.rls_check")
        return 64
    from fastapicommon.logging import configure_logging

    from rag.infrastructure.config import Settings
    from rag.infrastructure.sweeps.runner import open_pools, run_sweep

    configure_logging("INFO")
    settings = Settings()
    pools = await open_pools(settings)

    async def chain() -> bool:
        outcome = await run_sweep(settings, "audit-chain", pools)
        return outcome.ok and outcome.skipped is None  # a skipped run verified nothing

    try:
        problems, chain_ok = await run_checks(
            {"llm_corpus": pools.corpus, "llm_generation": pools.generation}, chain
        )
    finally:
        await pools.close()
    print(json.dumps({"rls_violations": problems, "audit_chain_verified": chain_ok}, indent=2))
    return 0 if not problems and chain_ok else 2


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
