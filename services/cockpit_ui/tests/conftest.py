"""Shared fixtures for cockpit_ui tests.

Every test wires the FastAPI app to ``VizClient`` / ``ScannerClient`` /
``ResearchClient`` / ``RiskClient`` instances backed by ``respx.MockRouter``
so the network is never touched. A fresh ``TTLCache`` is bound on each
test so cache state does not bleed between cases. The M17 ticket flow
adds in-memory ``FakeBus`` / ``FakeLog`` collaborators that capture
publishes and persists for assertion.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

# Allow ``import cockpit_test_fixtures`` from sibling test files without
# relying on package-relative imports (which break with pytest's
# ``--import-mode=importlib``).
sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from optionsr_service_cockpit_ui.cache import TTLCache
from optionsr_service_cockpit_ui.clients import ResearchClient, RiskClient
from optionsr_service_cockpit_ui.dependencies import (
    get_paper_bus,
    get_paper_log,
    get_research_client,
    get_risk_client,
    get_scanner_client,
    get_viz_client,
)
from optionsr_service_cockpit_ui.main import app
from optionsr_service_cockpit_ui.scanner_client import ScannerClient
from optionsr_service_cockpit_ui.viz_client import VizClient

VIZ_BASE = "http://viz.test"
SCANNER_BASE = "http://scanner.test"
RESEARCH_BASE = "http://research.test"
RISK_BASE = "http://risk.test"


@pytest.fixture
def viz_mock() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=VIZ_BASE, assert_all_called=False) as router:
        yield router


@pytest.fixture
def scanner_mock() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        yield router


@pytest.fixture
def research_mock() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=RESEARCH_BASE, assert_all_called=False) as router:
        yield router


@pytest.fixture
def risk_mock() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=RISK_BASE, assert_all_called=False) as router:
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
def research_client(research_mock: respx.MockRouter) -> Iterator[ResearchClient]:
    inner = httpx.AsyncClient(base_url=RESEARCH_BASE, timeout=2.0)
    client = ResearchClient(base_url=RESEARCH_BASE, client=inner, timeout=2.0)
    yield client


@pytest.fixture
def risk_client(risk_mock: respx.MockRouter) -> Iterator[RiskClient]:
    inner = httpx.AsyncClient(base_url=RISK_BASE, timeout=2.0)
    client = RiskClient(base_url=RISK_BASE, client=inner, timeout=2.0)
    yield client


class FakeBus:
    """In-memory paper-trade bus capturing publishes."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def publish(self, topic: str, payload: dict[str, Any]) -> None:
        self.events.append((topic, payload))


class FakeLog:
    """In-memory paper-submission log capturing entries."""

    def __init__(self) -> None:
        self.entries: list[dict[str, Any]] = []

    async def record(self, entry: dict[str, Any]) -> None:
        self.entries.append(entry)


@pytest.fixture
def paper_bus() -> FakeBus:
    return FakeBus()


@pytest.fixture
def paper_log() -> FakeLog:
    return FakeLog()


@pytest.fixture
def app_client(
    viz_client: VizClient,
    scanner_client: ScannerClient,
    research_client: ResearchClient,
    risk_client: RiskClient,
    paper_bus: FakeBus,
    paper_log: FakeLog,
) -> Iterator[TestClient]:
    """FastAPI TestClient with all upstream deps overridden."""
    app.dependency_overrides[get_viz_client] = lambda: viz_client
    app.dependency_overrides[get_scanner_client] = lambda: scanner_client
    app.dependency_overrides[get_research_client] = lambda: research_client
    app.dependency_overrides[get_risk_client] = lambda: risk_client
    app.dependency_overrides[get_paper_bus] = lambda: paper_bus
    app.dependency_overrides[get_paper_log] = lambda: paper_log
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()
