"""CI guard (LLD §4.11): no migration resets the two load-bearing columns of ``collections``.

``active_index_generation`` and ``purge_epoch`` must never be reset by a migration.

Scans ``migrations/**/*.up.sql`` and fails (exit 1, one line per finding) on a statement that
drops, renames, retypes or re-defaults either column, assigns either in an UPDATE (or an
ON CONFLICT DO UPDATE) except the monotonic ``purge_epoch = purge_epoch + n``, disables a trigger
on ``collections``, or drops, truncates or renames the table. INSERT of a new row (the reference
seed) is fine: it resets nothing.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COLS = r"(?:active_index_generation|purge_epoch)"
_TBL = r'(?:(?:public\.)?"?collections"?)(?![\w"])'
_ALTER = re.compile(rf"^alter\s+table\s+(?:only\s+)?(?:if\s+exists\s+)?{_TBL}\s+(.*)$", re.S)
_ALTER_COL = [
    (rf"\bdrop\s+(?:column\s+)?(?:if\s+exists\s+)?{COLS}\b", "drops"),
    (rf"\brename\s+(?:column\s+)?{COLS}\s+to\b", "renames"),
    (rf"\balter\s+(?:column\s+)?{COLS}\s+(?:set\s+data\s+type|type)\b", "retypes"),
    (rf"\balter\s+(?:column\s+)?{COLS}\s+(?:set|drop)\s+(?:default|not\s+null)\b", "re-defaults"),
    (r"\bdisable\s+trigger\b", "disables a trigger on"),
    (r"\brename\s+to\b", "renames the table"),
]
_UPDATE = re.compile(rf"^update\s+(?:only\s+)?{_TBL}\s+(?:as\s+\w+\s+)?set\s+(.*)$", re.S)
_UPSERT = re.compile(rf"^insert\s+into\s+{_TBL}.*?\bdo\s+update\s+set\s+(.*)$", re.S)
_SAFE_EPOCH = re.compile(r"purge_epoch\s*=\s*(?:collections\.)?purge_epoch\s*\+\s*\d+\b")


def _statements(sql: str) -> list[str]:
    sql = re.sub(r"--[^\n]*", "", sql)
    sql = re.sub(r"/\*.*?\*/", "", sql, flags=re.S)
    # ponytail: splits on every ';', so a function body is scanned as fragments; strict, not lenient
    return [re.sub(r"\s+", " ", s).strip().lower() for s in sql.split(";") if s.strip()]


def scan_sql(sql: str) -> list[str]:
    """Findings for one migration's text (an empty list when it is safe)."""
    found: list[str] = []
    for st in _statements(sql):
        if re.match(rf"^(?:drop\s+table|truncate)\b.*{_TBL}", st):
            found.append(f"drops or truncates collections: {st[:80]}")
        if m := _ALTER.match(st):
            found += [
                f"{why} a guarded column of collections: {st[:80]}"
                for pat, why in _ALTER_COL
                if re.search(pat, m.group(1))
            ]
        for pat in (_UPDATE, _UPSERT):
            if (m := pat.match(st)) and re.search(rf"\b{COLS}\s*=", m.group(1).split(" where ")[0]):
                sets = _SAFE_EPOCH.sub("", m.group(1).split(" where ")[0])
                if re.search(rf"\b{COLS}\s*=", sets):
                    found.append(f"assigns a guarded column: {st[:80]}")
    return found


def scan_tree(root: Path) -> list[str]:
    """Findings (file: finding) for every ``*.up.sql`` under ``root``."""
    out: list[str] = []
    for f in sorted(root.glob("**/*.up.sql")):
        out += [f"{f.relative_to(root)}: {x}" for x in scan_sql(f.read_text())]
    return out


def main() -> int:
    """Scan the repository's migrations; exit 1 on any finding."""
    findings = scan_tree(ROOT / "migrations")
    print("\n".join(findings) if findings else "migration guard ok")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
