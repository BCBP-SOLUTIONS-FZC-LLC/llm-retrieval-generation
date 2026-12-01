"""CI-5: fail the build where LLD §24, the route map and the OpenAPI document disagree (ERR-1).

The error contract is kept in three places: the ``Returned by`` column of LLD §24, the route map
``src/rag/presentation/error_contract.json`` and the generated ``docs/swagger/swagger.json``. A
code added to one and not the others passes every other check, so this one compares them. It also
compares the codes with ``rag.domain.shared.errors``.

    python scripts/error_contract_check.py        # exit 1 and one line per difference
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rag.domain.shared.errors import ERROR_TAXONOMY, ErrorCode  # noqa: E402

LLD = ROOT / "docs/lld/llm-lld-retrieval-generation-service.md"
MAP = ROOT / "src/rag/presentation/error_contract.json"
SWAGGER = ROOT / "docs/swagger/swagger.json"
ALWAYS = {"VALIDATION_FAILED", "UNAUTHORIZED", "INTERNAL_ERROR", "REQUEST_TIMEOUT"}
"""Platform codes every route can return; the map holds the rest."""
PLATFORM_EXTRA = {"FORBIDDEN"}
"""A platform code §24 lists per route (P-3, P-6) that is not in this service's enum."""
ROUTE = re.compile(r"(?:R|A|W|P)-\d+|C-I\d+|C-M1")
ROW = re.compile(r"^\| (\d{3}) \| `([A-Z_]+)` \|.*\| ([^|]*) \|$")


def lld_rows() -> dict[str, tuple[int, set[str], set[str], bool]]:
    """§24's table: code to (status, routes, frame routes, whether the text names a class)."""
    lines = LLD.read_text().split("\n")
    start = next(i for i, line in enumerate(lines) if line.startswith("## 24."))
    end = next(
        i for i, line in enumerate(lines[start + 1 :], start + 1) if line.startswith("## 25.")
    )
    rows: dict[str, tuple[int, set[str], set[str], bool]] = {}
    for line in lines[start:end]:
        m = ROW.match(line)
        if not m:
            continue
        routes: set[str] = set()
        frame: set[str] = set()
        prose = False
        for token in re.sub(r"`[^`]*`", "", m[3]).split(","):
            t = token.strip()
            if ROUTE.fullmatch(t):
                routes.add(t)
            elif t.endswith("(frame)") and ROUTE.fullmatch(t.split()[0]):
                frame.add(t.split()[0])
            elif t and not t.startswith("all routes"):
                prose = True
        rows[m[2]] = (int(m[1]), routes, frame, prose)
    return rows


def check() -> list[str]:
    """Every difference found, one line each; empty when the three agree."""
    problems: list[str] = []
    rows = lld_rows()
    contract = json.loads(MAP.read_text())
    routes: dict[str, dict] = contract["routes"]
    expanded: dict[str, list[str]] = contract["prose_expanded"]
    swagger = json.loads(SWAGGER.read_text())

    # 1. §24 and the code agree on the codes and their HTTP statuses.
    enum = {c.value for c in ErrorCode}
    live = {c for c in rows if c not in ALWAYS}
    for code in sorted(enum - live):
        problems.append(f"{code}: in rag.domain.shared.errors, not in §24")
    for code in sorted(live - enum - PLATFORM_EXTRA):
        problems.append(f"{code}: in §24, not in rag.domain.shared.errors")
    for code in sorted(enum & live):
        if ERROR_TAXONOMY[ErrorCode(code)].status != rows[code][0]:
            problems.append(f"{code}: status differs between §24 and the code")

    # 2. §24 and the route map agree, route by route.
    in_map: dict[str, set[tuple[str, str]]] = {}
    frames: dict[str, set[str]] = {}
    for rid, route in routes.items():
        for status, codes in route["codes"].items():
            for code in codes:
                in_map.setdefault(code, set()).add((rid, status))
        for code in route["frame"]:
            frames.setdefault(code, set()).add(rid)
    for code, (status, listed, frame, prose) in sorted(rows.items()):
        if code in ALWAYS:
            continue
        mapped = {r for r, s in in_map.get(code, set()) if s == str(status)}
        wrong = {r for r, s in in_map.get(code, set()) if s != str(status)}
        for rid in sorted(listed - mapped):
            problems.append(f"{code}: §24 lists {rid}, the route map does not")
        for rid in sorted(wrong):
            problems.append(
                f"{code}: the route map has {rid} under another status than §24's {status}"
            )
        if not prose or code not in expanded:
            for rid in sorted(mapped - listed):
                problems.append(f"{code}: the route map has {rid}, §24 does not")
        if frames.get(code, set()) != frame:
            problems.append(f"{code}: stream-frame routes differ between §24 and the route map")
    for code in sorted(set(in_map) - set(rows)):
        problems.append(f"{code}: in the route map, not in §24")
    for code in sorted(enum):  # ERR-1: every live code is returned by a route
        if code not in in_map and code not in frames:
            problems.append(f"{code}: returned by no route")

    # 3. The route map and the OpenAPI document agree.
    ops = {
        (m, p): op
        for p, item in swagger["paths"].items()
        for m, op in item.items()
        if m in {"get", "post", "put", "delete", "patch"}
    }
    seen = set()
    for rid, route in routes.items():
        key = (route["method"], route["path"])
        seen.add(key)
        op = ops.get(key)
        if op is None:
            problems.append(f"{rid}: {key[0].upper()} {key[1]} is not in the OpenAPI document")
            continue
        if not op["description"].startswith(f"{rid}:"):
            problems.append(f"{rid}: the OpenAPI operation does not start with its route code")
        for status, codes in route["codes"].items():
            text = op["responses"].get(status, {}).get("description", "")
            for code in codes:
                if code not in text:
                    problems.append(
                        f"{rid}: {code} is not documented under {status} in the OpenAPI"
                    )
    for key in sorted(set(ops) - seen):
        problems.append(f"{key[0].upper()} {key[1]}: in the OpenAPI document, not in the route map")
    return problems


def main() -> int:
    """Print every difference and exit 1, or print one line and exit 0."""
    problems = check()
    for line in problems:
        print(line)
    if problems:
        print(f"error contract: {len(problems)} difference(s)")
        return 1
    print("error contract: §24, the route map, the code and the OpenAPI agree")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
