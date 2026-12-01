"""Operator tools (LLD 18.9, 15.3): read-only checks run by hand after a restore and each quarter.

``python -m rag.infrastructure.ops.restore_check`` and
``python -m rag.infrastructure.ops.rls_check``.
Exit code: 0 every check passed, 2 a check failed or could not run (as the sweeps: 2 is an alert),
64 usage. Neither repairs anything (a repair under restore skew is a guess).
"""
