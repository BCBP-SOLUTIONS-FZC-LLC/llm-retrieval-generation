"""Every alert's `runbook` annotation and every runbook link with an anchor must resolve."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
RULES = ROOT / "deploy/prometheus/llm-alerts.rules.yaml"
DOCS = [*ROOT.glob("docs/runbook-*.md"), *ROOT.glob("docs/observability/*.md")]
LINK = re.compile(r"\]\(([^)\s#]*)#([^)\s]+)\)")


def _slug(heading: str) -> str:
    """GitHub's heading anchor: lower case, punctuation dropped, spaces to hyphens."""
    text = re.sub(r"[^\w\- ]", "", heading.strip().lower())
    return text.replace(" ", "-")


def _anchors(path: Path) -> set[str]:
    in_code, out = False, set()
    for line in path.read_text().splitlines():
        if line.startswith("```"):
            in_code = not in_code
        elif not in_code and (m := re.match(r"#{1,6}\s+(.*)", line)):
            out.add(_slug(m.group(1)))
    return out


def _resolves(base: Path, target: str, anchor: str) -> bool:
    path = (base.parent / target).resolve() if target else base
    return path.is_file() and anchor in _anchors(path)


def _alert_runbooks() -> list[tuple[str, str]]:
    doc = yaml.safe_load(RULES.read_text())
    return [
        (r["alert"], r["annotations"]["runbook"])
        for g in doc["groups"]
        for r in g["rules"]
        if "alert" in r
    ]


@pytest.mark.parametrize(("alert", "runbook"), _alert_runbooks())
def test_alert_runbook_resolves(alert: str, runbook: str) -> None:
    target, _, anchor = runbook.partition("#")
    assert anchor, f"{alert}: runbook has no anchor"
    assert _resolves(ROOT / "x", target, anchor), f"{alert}: {runbook} does not resolve"


def _links() -> list[tuple[str, str, str]]:
    return [
        (str(p.relative_to(ROOT)), m.group(1), m.group(2))
        for p in DOCS
        for m in LINK.finditer(p.read_text())
    ]


@pytest.mark.parametrize(("doc", "target", "anchor"), _links())
def test_runbook_doc_links_resolve(doc: str, target: str, anchor: str) -> None:
    assert _resolves(ROOT / doc, target, anchor), f"{doc}: {target}#{anchor} does not resolve"
