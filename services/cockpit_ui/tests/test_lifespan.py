"""Lifespan + dependency-wiring tests.

These tests intentionally do *not* override the FastAPI dependencies —
they exercise the real ``lifespan`` context manager so we touch the
production code paths that build the cache, viz client and scanner
client from settings.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator

import httpx
import pytest
from fastapi.testclient import TestClient
from optionsr_service_cockpit_ui.cache import TTLCache
from optionsr_service_cockpit_ui.clients import ResearchClient, RiskClient
from optionsr_service_cockpit_ui.config import Settings, get_settings
from optionsr_service_cockpit_ui.dependencies import (
    get_paper_bus,
    get_paper_log,
    get_research_client,
    get_risk_client,
    get_scanner_client,
    get_viz_client,
)
from optionsr_service_cockpit_ui.main import app
from optionsr_service_cockpit_ui.paper_log import (
    JsonlPaperTradeBus,
    PaperSubmissionLog,
)
from optionsr_service_cockpit_ui.scanner_client import ScannerClient
from optionsr_service_cockpit_ui.viz_client import VizClient

_ENV_KEYS = (
    "VISUALIZATION_SPOTGAMMA_URL",
    "SCANNER_OPTIONSR_URL",
    "RESEARCH_LAB_URL",
    "RISK_AGENT_URL",
    "COCKPIT_PAPER_SUBMISSIONS_PATH",
    "COCKPIT_HTTP_TIMEOUT_S",
    "COCKPIT_CACHE_TTL_S",
    "COCKPIT_CACHE_MAX_ENTRIES",
    "COCKPIT_DEFAULT_TICKER",
)


@pytest.fixture(autouse=True)
def _reset_settings_and_overrides() -> Iterator[None]:
    """Each test gets a clean settings cache and dependency override map."""
    get_settings.cache_clear()
    app.dependency_overrides.clear()
    yield
    get_settings.cache_clear()
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# Settings defaults
# ---------------------------------------------------------------------------


def test_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    settings = Settings()
    assert settings.visualization_url == "http://localhost:8001"
    assert settings.scanner_url == "http://localhost:8003"
    assert settings.request_timeout_s == 5.0
    assert settings.cache_ttl_s == 5.0
    assert settings.cache_max_entries == 256
    assert settings.default_ticker == "SPY"


def test_get_settings_caches() -> None:
    a = get_settings()
    b = get_settings()
    assert a is b


# ---------------------------------------------------------------------------
# Lifespan attaches clients + cache
# ---------------------------------------------------------------------------


def test_lifespan_attaches_clients_and_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VISUALIZATION_SPOTGAMMA_URL", "http://viz.lifespan.test")
    monkeypatch.setenv("SCANNER_OPTIONSR_URL", "http://scanner.lifespan.test")
    monkeypatch.setenv("COCKPIT_CACHE_TTL_S", "3.5")
    monkeypatch.setenv("COCKPIT_CACHE_MAX_ENTRIES", "32")

    with TestClient(app) as tc:
        # Hitting any endpoint triggers lifespan startup.
        resp = tc.get("/health")
        assert resp.status_code == 200

        viz = app.state.viz_client
        scanner = app.state.scanner_client
        cache = app.state.cache
        assert isinstance(viz, VizClient)
        assert isinstance(scanner, ScannerClient)
        assert isinstance(cache, TTLCache)
        assert viz.base_url == "http://viz.lifespan.test"
        assert scanner.base_url == "http://scanner.lifespan.test"


def test_lifespan_uses_cache_ttl_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COCKPIT_CACHE_TTL_S", "1.25")
    monkeypatch.setenv("COCKPIT_CACHE_MAX_ENTRIES", "8")
    with TestClient(app) as tc:
        tc.get("/health")
        cache: TTLCache = app.state.cache
        assert cache.ttl == 1.25


# ---------------------------------------------------------------------------
# Dependency providers reach app.state
# ---------------------------------------------------------------------------


def test_real_viz_client_reachable_via_dependency() -> None:
    """``get_viz_client`` must read the live ``app.state.viz_client``."""
    with TestClient(app) as tc:
        tc.get("/health")
        # Synthesise a request-shaped object good enough for the dependency.
        request = type("R", (), {"app": app})()
        client = get_viz_client(request)  # type: ignore[arg-type]
        assert isinstance(client, VizClient)


def test_real_scanner_client_reachable_via_dependency() -> None:
    with TestClient(app) as tc:
        tc.get("/health")
        request = type("R", (), {"app": app})()
        client = get_scanner_client(request)  # type: ignore[arg-type]
        assert isinstance(client, ScannerClient)


# ---------------------------------------------------------------------------
# Borrowed httpx clients are closed by the caller
# ---------------------------------------------------------------------------


def test_borrowed_httpx_client_is_closed_by_caller() -> None:
    """``aclose`` on a borrowed inner must NOT close it."""
    inner = httpx.AsyncClient(base_url="http://x.test", timeout=1.0)
    viz = VizClient(
        base_url="http://x.test",
        cache=TTLCache(ttl=1.0, max_entries=4),
        client=inner,
    )
    asyncio.run(viz.aclose())
    assert not inner.is_closed
    asyncio.run(inner.aclose())
    assert inner.is_closed


# ---------------------------------------------------------------------------
# Reset env so other test files see defaults again
# ---------------------------------------------------------------------------


def test_env_isolation_smoke() -> None:
    """Sanity: clearing env vars yields default settings."""
    for key in _ENV_KEYS:
        os.environ.pop(key, None)
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.visualization_url == "http://localhost:8001"


# ---------------------------------------------------------------------------
# M17 — research / risk / paper bus / paper log lifespan wiring
# ---------------------------------------------------------------------------


def test_lifespan_attaches_research_and_risk_clients(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv("RESEARCH_LAB_URL", "http://research.lifespan.test")
    monkeypatch.setenv("RISK_AGENT_URL", "http://risk.lifespan.test")
    monkeypatch.setenv(
        "COCKPIT_PAPER_SUBMISSIONS_PATH",
        str(tmp_path / "sub.jsonl"),
    )
    with TestClient(app) as tc:
        tc.get("/health")
        research = app.state.research_client
        risk = app.state.risk_client
        bus = app.state.paper_bus
        log = app.state.paper_log
        assert isinstance(research, ResearchClient)
        assert isinstance(risk, RiskClient)
        assert isinstance(bus, JsonlPaperTradeBus)
        assert isinstance(log, PaperSubmissionLog)
        assert research.base_url == "http://research.lifespan.test"
        assert risk.base_url == "http://risk.lifespan.test"
        assert log.path == tmp_path / "sub.jsonl"


def test_real_research_client_reachable_via_dependency() -> None:
    with TestClient(app) as tc:
        tc.get("/health")
        request = type("R", (), {"app": app})()
        client = get_research_client(request)  # type: ignore[arg-type]
        assert isinstance(client, ResearchClient)


def test_real_risk_client_reachable_via_dependency() -> None:
    with TestClient(app) as tc:
        tc.get("/health")
        request = type("R", (), {"app": app})()
        client = get_risk_client(request)  # type: ignore[arg-type]
        assert isinstance(client, RiskClient)


def test_real_paper_bus_reachable_via_dependency() -> None:
    with TestClient(app) as tc:
        tc.get("/health")
        request = type("R", (), {"app": app})()
        bus = get_paper_bus(request)  # type: ignore[arg-type]
        assert isinstance(bus, JsonlPaperTradeBus)


def test_real_paper_log_reachable_via_dependency() -> None:
    with TestClient(app) as tc:
        tc.get("/health")
        request = type("R", (), {"app": app})()
        log = get_paper_log(request)  # type: ignore[arg-type]
        assert isinstance(log, PaperSubmissionLog)
