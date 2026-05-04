"""Tests for the Massive/Benzinga client + app-state lifecycle helpers."""

from __future__ import annotations

import httpx
import pytest
from optionsr_service_scanner_optionsr.config import Settings, get_settings
from optionsr_service_scanner_optionsr.data.clients import (
    attach_clients,
    build_benzinga_client,
    build_uw_client,
    detach_clients,
)
from optionsr_service_scanner_optionsr.data.massive_benzinga import (
    MassiveBenzingaClient,
    MassiveBenzingaError,
)


@pytest.mark.asyncio
async def test_benzinga_client_pulls_earnings_envelope() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/benzinga/v1/earnings"
        assert request.url.params.get("date.gte") == "2026-01-01"
        assert request.url.params.get("date.lte") == "2026-01-15"
        return httpx.Response(
            200,
            json={"earnings": [{"ticker": "NVDA", "date": "2026-01-10"}]},
        )

    transport = httpx.MockTransport(handler)
    inner = httpx.AsyncClient(base_url=MassiveBenzingaClient.DEFAULT_BASE_URL, transport=transport)
    client = MassiveBenzingaClient(api_key="t", client=inner)
    rows = await client.earnings_calendar(date_gte="2026-01-01", date_lte="2026-01-15")
    assert rows == [{"ticker": "NVDA", "date": "2026-01-10"}]
    await client.aclose()


@pytest.mark.asyncio
async def test_benzinga_client_handles_results_envelope() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [{"ticker": "MSFT"}]})

    transport = httpx.MockTransport(handler)
    inner = httpx.AsyncClient(base_url=MassiveBenzingaClient.DEFAULT_BASE_URL, transport=transport)
    client = MassiveBenzingaClient(api_key="t", client=inner)
    assert await client.earnings_calendar() == [{"ticker": "MSFT"}]
    await client.aclose()


@pytest.mark.asyncio
async def test_benzinga_client_handles_top_level_list() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{"ticker": "AAPL"}])

    transport = httpx.MockTransport(handler)
    inner = httpx.AsyncClient(base_url=MassiveBenzingaClient.DEFAULT_BASE_URL, transport=transport)
    client = MassiveBenzingaClient(api_key="t", client=inner)
    assert await client.earnings_calendar() == [{"ticker": "AAPL"}]
    await client.aclose()


@pytest.mark.asyncio
async def test_benzinga_client_raises_on_4xx() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="forbidden")

    transport = httpx.MockTransport(handler)
    inner = httpx.AsyncClient(base_url=MassiveBenzingaClient.DEFAULT_BASE_URL, transport=transport)
    client = MassiveBenzingaClient(api_key="t", client=inner)
    with pytest.raises(MassiveBenzingaError):
        await client.earnings_calendar()
    await client.aclose()


@pytest.mark.asyncio
async def test_benzinga_client_wraps_transport_error() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    transport = httpx.MockTransport(handler)
    inner = httpx.AsyncClient(base_url=MassiveBenzingaClient.DEFAULT_BASE_URL, transport=transport)
    client = MassiveBenzingaClient(api_key="t", client=inner)
    with pytest.raises(MassiveBenzingaError):
        await client.earnings_calendar()
    await client.aclose()


def test_settings_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UW_API_KEY", "uw-test")
    monkeypatch.setenv("MASSIVE_API_KEY", "mv-test")
    s = Settings()
    assert s.uw_api_key == "uw-test"
    assert s.massive_api_key == "mv-test"


def test_get_settings_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("UW_API_KEY", "first")
    s1 = get_settings()
    monkeypatch.setenv("UW_API_KEY", "second")
    s2 = get_settings()
    assert s1 is s2  # cached
    get_settings.cache_clear()


def test_build_clients_succeed_without_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UW_API_KEY", raising=False)
    monkeypatch.delenv("MASSIVE_API_KEY", raising=False)
    get_settings.cache_clear()
    uw = build_uw_client()
    bz = build_benzinga_client()
    assert uw is not None
    assert bz is not None
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_attach_and_detach_round_trip() -> None:
    from fastapi import FastAPI

    app = FastAPI()
    attach_clients(app)
    assert app.state.uw_client is not None
    assert app.state.benzinga_client is not None
    # Idempotent — second attach is a no-op.
    first_uw = app.state.uw_client
    attach_clients(app)
    assert app.state.uw_client is first_uw
    await detach_clients(app)
    assert app.state.uw_client is None
    assert app.state.benzinga_client is None


def test_dependency_getters_pull_from_app_state() -> None:
    from fastapi import FastAPI, Request
    from optionsr_service_scanner_optionsr.dependencies import (
        get_benzinga_client,
        get_uw_client,
    )

    app = FastAPI()
    attach_clients(app)

    # Build a minimal request scope so we can call the deps directly.
    scope = {"type": "http", "app": app, "headers": []}
    request = Request(scope=scope)
    assert get_uw_client(request) is app.state.uw_client
    assert get_benzinga_client(request) is app.state.benzinga_client
