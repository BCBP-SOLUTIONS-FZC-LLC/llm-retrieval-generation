"""Real-model contract tests: our gateway client against a REAL local model behind Agent Router.

Opt-in. Set ``REALMODEL_GATEWAY_URL`` (for example ``http://localhost:1975``) after
``make gateway-up-vllm`` (embed + rerank on vLLM) or ``make gateway-up-ollama`` (chat and embed on
Ollama). Without it every test skips with a reason. ``REALMODEL_BACKEND`` (``vllm`` or ``ollama``)
picks the expected embedding dimension; ``REALMODEL_EMBED_DIM`` overrides it.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest

from rag.application.shared.gateway import GatewayContext
from rag.infrastructure.config import Settings
from rag.infrastructure.gateway.client import HttpModelGateway

URL = os.environ.get("REALMODEL_GATEWAY_URL", "")
BACKEND = os.environ.get("REALMODEL_BACKEND", "")
EMBED_DIMS = {"vllm": 384, "ollama": 768}  # bge-small-en-v1.5; nomic-embed-text (compose files)
CTX = GatewayContext(plan="pro", residency_mode="standard", tenant_id=uuid4())
STUB_MARKER = "fake answer from the stub"


def pytest_configure(config: pytest.Config) -> None:
    """Register the marker (pyproject.toml is not ours to edit in this wave)."""
    config.addinivalue_line("markers", "realmodel: a real local model behind the gateway")


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark everything under this directory."""
    for item in items:
        if "/tests/realmodel/" in str(item.path):
            item.add_marker(pytest.mark.realmodel)


@pytest.fixture(scope="session")
def gateway_url() -> str:
    """The live gateway, or a skip."""
    if not URL:
        pytest.skip("REALMODEL_GATEWAY_URL not set (make gateway-up-vllm / gateway-up-ollama)")
    try:
        httpx.get(URL.rstrip("/") + "/v1/models", timeout=3)
    except httpx.HTTPError as exc:
        pytest.skip(f"gateway at {URL} not reachable: {exc}")
    return URL.rstrip("/")


@pytest.fixture
async def gw(gateway_url: str) -> AsyncIterator[HttpModelGateway]:
    """The repo's real client class pointed at the live gateway."""
    gateway = HttpModelGateway(Settings(gateway_base_url=gateway_url))
    yield gateway
    await gateway.aclose()


@pytest.fixture(scope="session")
def expected_embed_dim() -> int:
    """From REALMODEL_EMBED_DIM, else by backend; a skip if neither is given."""
    if os.environ.get("REALMODEL_EMBED_DIM"):
        return int(os.environ["REALMODEL_EMBED_DIM"])
    if BACKEND in EMBED_DIMS:
        return EMBED_DIMS[BACKEND]
    pytest.skip("set REALMODEL_BACKEND=vllm|ollama or REALMODEL_EMBED_DIM")


def raw_sse(base: str, body: dict[str, object]) -> list[str]:
    """The wire lines of a streamed chat call, exactly as the gateway sends them."""
    full = {"stream": True, "stream_options": {"include_usage": True}, **body}
    with httpx.stream("POST", base + "/v1/chat/completions", json=full, timeout=300) as response:
        response.raise_for_status()
        return [line for line in response.iter_lines() if line.strip()]
