"""LLD §5.1 route-coverage check: the §5.4 catalogue against docs/swagger/swagger.json.

Fails (exit 1, one line per difference) when a route this service hosts has no operation whose
description starts with ``<id>:``, an operation has no route id, a reserved or other-team row
has an operation, or the method and path differ. Path parameter names are ignored.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LLD = ROOT / "docs/lld/llm-lld-retrieval-generation-service.md"
SWAGGER = ROOT / "docs/swagger/swagger.json"
_ROW = re.compile(r"^\| ((?:R|A|W|P|C-I|C-M)-?\d+) \| (.*)$")
_ROUTE = re.compile(r"^`(GET|POST|PUT|PATCH|DELETE) (/[^`]*)`")
_METHODS = {"get", "post", "put", "patch", "delete"}


def _norm(path: str) -> str:
    return re.sub(r"\{[^}]*\}", "{}", path)


def catalogue(text: str) -> dict[str, tuple[str, str] | None]:
    """Route id to (METHOD, path), or None for a row that is not a route of this service."""
    section = text.split("### 5.4 Endpoint catalogue", 1)[1].split("### 5.5", 1)[0]
    rows: dict[str, tuple[str, str] | None] = {}
    for line in section.splitlines():
        m = _ROW.match(line)
        if not m:
            continue
        cell = m.group(2).split(" | ", 1)[0].strip()
        r = _ROUTE.match(cell)
        rows[m.group(1)] = (r.group(1), _norm(r.group(2))) if r else None
    # C-I3 and C-I9 are reserved in prose, P-4 and P-5 are unassigned: none is a table row
    for rid in ("C-I3", "C-I9", "P-4", "P-5"):
        rows.setdefault(rid, None)
    return rows


def check(lld_text: str, swagger: dict[str, object]) -> list[str]:
    """One line per difference between the §5.4 catalogue and the OpenAPI document."""
    rows = catalogue(lld_text)
    ops: dict[str, list[tuple[str, str]]] = {}
    out: list[str] = []
    paths = swagger["paths"]
    assert isinstance(paths, dict)
    for path, item in paths.items():
        for method, op in item.items():
            if method not in _METHODS:
                continue
            m = re.match(r"([A-Z]-(?:I|M)?\d+):", op.get("description", ""))
            if not m:
                out.append(f"{method.upper()} {path}: operation has no route id")
                continue
            ops.setdefault(m.group(1), []).append((method.upper(), _norm(path)))
    for rid, spec in rows.items():
        got = ops.get(rid, [])
        if spec is None:
            if got:
                out.append(f"{rid}: not a route of this service but has operation {got}")
        elif not got:
            out.append(f"{rid}: no operation")
        elif len(got) > 1:
            out.append(f"{rid}: {len(got)} operations {got}")
        elif got[0] != spec:
            out.append(f"{rid}: LLD {spec[0]} {spec[1]} but operation is {got[0][0]} {got[0][1]}")
    for rid in ops.keys() - rows.keys():
        out.append(f"{rid}: operation {ops[rid]} has an id not in §5.4")
    return sorted(out)


def main() -> int:
    """Check the committed LLD against the committed swagger; exit 1 on any difference."""
    diffs = check(LLD.read_text(), json.loads(SWAGGER.read_text()))
    for d in diffs:
        print(d)
    if not diffs:
        print("route coverage ok")
    return 1 if diffs else 0


if __name__ == "__main__":
    sys.exit(main())
