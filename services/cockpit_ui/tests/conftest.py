"""Shared fixtures for cockpit_ui tests.

Every test wires the FastAPI app to ``VizClient`` / ``ScannerClient``
instances backed by ``respx.MockRouter`` so the network is never
touched. A fresh ``TTLCache`` is bound on each test so cache state
does not bleed between cases.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

# Allow ``import cockpit_test_fixtures`` from sibling test files without
# relying on package-relative imports (which break with pytest's
# ``--import-mode=importlib``).
sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from optionsr_service_cockpit_ui.cache import TTLCache
from optionsr_service_cockpit_ui.dependencies import (
    get_scanner_client,
    get_viz_client,
)
from optionsr_service_cockpit_ui.main import app
from optionsr_service_cockpit_ui.scanner_client import ScannerClient
from optionsr_service_cockpit_ui.viz_client import VizClient

VIZ_BASE = "http://viz.test"
SCANNER_BASE = "http://scanner.test"


@pytest.fixture
def viz_mock() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=VIZ_BASE, assert_all_called=False) as router:
        yield router


@pytest.fixture
def scanner_mock() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        yield router


@pytest.fixture
def cache() -> TTLCache:
    return TTLCache(ttl=5.0, max_entries=64)


@pytest.fixture
def viz_client(cache: TTLCache, viz_mock: respx.MockRouter) -> Iterator[VizClient]:
    inner = httpx.AsyncClient(base_url=VIZ_BASE, timeout=2.0)
    client = VizClient(base_url=VIZ_BASE, cache=cache, client=inner, timeout=2.0)
    yield client


@pytest.fixture
def scanner_client(scanner_mock: respx.MockRouter) -> Iterator[ScannerClient]:
    inner = httpx.AsyncClient(base_url=SCANNER_BASE, timeout=2.0)
    client = ScannerClient(base_url=SCANNER_BASE, client=inner, timeout=2.0)
    yield client


@pytest.fixture
def app_client(
    viz_client: VizClient,
    scanner_client: ScannerClient,
) -> Iterator[TestClient]:
    """FastAPI TestClient with viz + scanner deps overridden."""
    app.dependency_overrides[get_viz_client] = lambda: viz_client
    app.dependency_overrides[get_scanner_client] = lambda: scanner_client
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()
