"""Real-peer tests: our clients against the real peer containers (compose profile ``peers``).

Start the stack first: ``docker compose --profile peers up -d && deploy/peers/wait-healthy.sh``.
Every test here needs the peer it names and is **skipped, with a reason, when that peer is not
reachable**, so the default run and CI are unaffected. They sit beside the fake-based tests, not
instead of them: a real peer proves the contract and the happy path; the fakes keep covering
outages and timeouts that a real peer cannot be made to produce on demand.

A test that fails here is a FINDING about the contract (ours or the peer's): record it with the
peer's real response, do not edit the test until it passes.
"""

from __future__ import annotations

import os
import socket
from collections.abc import Callable
from urllib.parse import urlparse

import pytest

HOST = os.environ.get("PEERS_HOST", "localhost")
# host ports of deploy/peers/README.md; override one with PEER_<NAME>_URL (upper case, `-` to `_`)
PORTS = {
    "org-membership": 18081,
    "tender-acl": 18082,
    "user-profile": 18083,
    "entitlements": 18084,
    "stream-gateway": 18085,
    "catalog-admin": 18086,
    "usage-metering": 18087,
    "usage-ingest": 18088,
    "mesh-proxy": 18089,  # nginx in front of the stream gateway, stamps X-Forwarded-Client-Cert
}
POSTGRES_PORT = int(os.environ.get("PEER_POSTGRES_PORT", "18432"))
POSTGRES_USER, POSTGRES_PASSWORD = "postgres", "devpassword"
FLOCI_URL = os.environ.get("PEER_FLOCI_URL", f"http://{HOST}:18566")


def pytest_configure(config: pytest.Config) -> None:
    """Register the marker (the pyproject list is not edited by test agents)."""
    config.addinivalue_line(
        "markers", "peers: needs the real peer containers (compose profile `peers`)"
    )


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark everything under tests/peers so ``-m peers`` selects it."""
    for item in items:
        if "/tests/peers/" in str(item.fspath):
            item.add_marker(pytest.mark.peers)


def _reachable(url: str) -> bool:
    parsed = urlparse(url)
    try:
        with socket.create_connection((parsed.hostname, parsed.port), timeout=1.0):
            return True
    except OSError:
        return False


@pytest.fixture(scope="session")
def peer_url() -> Callable[[str], str]:
    """``peer_url("tender-acl")`` is its base URL; the test skips when it is not reachable."""

    def get(name: str) -> str:
        url = os.environ.get(
            f"PEER_{name.upper().replace('-', '_')}_URL", f"http://{HOST}:{PORTS[name]}"
        )
        if not _reachable(url):
            pytest.skip(
                f"peer {name} is not reachable at {url}: run "
                "`docker compose --profile peers up -d && deploy/peers/wait-healthy.sh`"
            )
        return url

    return get


@pytest.fixture(scope="session")
def peer_dsn() -> Callable[[str], str]:
    """``peer_dsn("tender_acl")``: a DSN of one peer database on the shared peer Postgres.

    Seeding by SQL is used only where a peer has no internal route that creates the row; say so in
    the test's docstring.
    """

    def get(database: str) -> str:
        if not _reachable(f"http://{HOST}:{POSTGRES_PORT}"):
            pytest.skip(f"peer Postgres is not reachable at {HOST}:{POSTGRES_PORT}")
        return f"postgresql://{POSTGRES_USER}:{POSTGRES_PASSWORD}@{HOST}:{POSTGRES_PORT}/{database}"

    return get
