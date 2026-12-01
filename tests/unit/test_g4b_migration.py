"""``0008_retention_policy_history``: the text of the DDL carries the ruling's security shape."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

DIR = Path(__file__).resolve().parents[2] / "migrations" / "corpus"
UP = (DIR / "0008_retention_policy_history.up.sql").read_text()
DOWN = (DIR / "0008_retention_policy_history.down.sql").read_text()
T = "retention_policy_history"


def test_parses_and_follows_the_owner_convention() -> None:
    pglast = pytest.importorskip("pglast")
    assert pglast.parse_sql(UP) and pglast.parse_sql(DOWN)
    for sql in (UP, DOWN):
        assert "SET ROLE rag_owner;" in sql and sql.rstrip().endswith("RESET ROLE;")


def test_rls_forced_public_revoked_and_the_uniform_policy() -> None:
    assert f"ALTER TABLE {T} ENABLE ROW LEVEL SECURITY;" in UP
    assert f"ALTER TABLE {T} FORCE ROW LEVEL SECURITY;" in UP
    assert f"REVOKE ALL ON {T} FROM PUBLIC;" in UP
    assert re.search(rf"CREATE POLICY tenant_isolation ON {T}\s+USING\s+\(tenant_id = NULLIF", UP)
    assert "WITH CHECK (tenant_id = NULLIF" in UP


def test_append_only_grants_and_trigger() -> None:
    assert f"GRANT SELECT, INSERT ON {T} TO rag_app;" in UP
    assert f"REVOKE UPDATE ON {T} FROM rag_app;" in UP  # 0000's default privilege gives UPDATE
    assert not re.search(r"GRANT [^;]*\b(UPDATE|DELETE|ALL)\b[^;]* TO", UP)
    assert "rag_activity" not in re.sub(r"--[^\n]*", "", UP)
    assert re.search(
        rf"BEFORE UPDATE OR DELETE ON {T}\s+FOR EACH ROW EXECUTE FUNCTION reject_always\(\)", UP
    )


def test_down_drops_the_table() -> None:
    assert f"DROP TABLE IF EXISTS {T};" in DOWN
