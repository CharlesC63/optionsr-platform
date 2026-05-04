"""Tests for the UW HTTP client wrapper used by every panel router."""

from __future__ import annotations

import httpx
import pytest
from optionsr_data.adapters import (
    UnusualWhalesAuthError,
    UnusualWhalesClient,
    UnusualWhalesError,
)
from optionsr_service_visualization_spotgamma.config import Settings, get_settings
from optionsr_service_visualization_spotgamma.data.uw_client import (
    attach_client,
    build_client,
    detach_client,
)
from optionsr_service_visualization_spotgamma.main import app


def _client(handler) -> UnusualWhalesClient:
    transport = httpx.MockTransport(handler)
    inner = httpx.AsyncClient(
        base_url=UnusualWhalesClient.DEFAULT_BASE_URL,
        transport=transport,
        headers={
            "Authorization": "Bearer t",
            "UW-CLIENT-API-ID": UnusualWhalesClient.CLIENT_ID,
            "Accept": "application/json",
        },
    )
    return UnusualWhalesClient(api_key="t", client=inner)


def test_constructor_requires_api_key(monkeypatch) -> None:
    monkeypatch.delenv("UW_API_KEY", raising=False)
    with pytest.raises(UnusualWhalesAuthError):
        UnusualWhalesClient()


def test_constructor_reads_env_var(monkeypatch) -> None:
    monkeypatch.setenv("UW_API_KEY", "env-token")
    instance = UnusualWhalesClient()
    assert instance._api_key == "env-token"


@pytest.mark.asyncio
async def test_get_unwraps_data_envelope() -> None:
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["auth"] = request.headers["Authorization"]
        captured["client_id"] = request.headers["UW-CLIENT-API-ID"]
        return httpx.Response(200, json={"data": [{"x": 1}]})

    client = _client(handler)
    rows = await client._get("/api/test")
    await client.aclose()
    assert rows == [{"x": 1}]
    assert captured["auth"] == "Bearer t"
    assert captured["client_id"] == "100001"


@pytest.mark.asyncio
async def test_get_returns_raw_when_no_envelope() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[1, 2, 3])

    client = _client(handler)
    result = await client._get("/api/test")
    await client.aclose()
    assert result == [1, 2, 3]


@pytest.mark.asyncio
async def test_get_raises_on_4xx() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="not found")

    client = _client(handler)
    with pytest.raises(UnusualWhalesError):
        await client._get("/api/test")
    await client.aclose()


@pytest.mark.asyncio
async def test_get_raises_on_transport_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    client = _client(handler)
    with pytest.raises(UnusualWhalesError):
        await client._get("/api/test")
    await client.aclose()


@pytest.mark.asyncio
async def test_each_panel_endpoint_method_routes_correctly() -> None:
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        return httpx.Response(200, json={"data": []})

    client = _client(handler)
    await client.spot_gex_by_strike("spy")
    await client.greek_exposure_by_strike("spy")
    await client.net_prem_ticks("aapl")
    await client.darkpool_recent(limit=10)
    await client.darkpool_for_ticker("nvda")
    await client.flow_alerts(ticker="tsla", min_premium=100, is_otm=True, limit=5)
    await client.flow_alerts()
    await client.option_contracts("spy")
    await client.interpolated_iv("spy")
    await client.greeks("spy")
    await client.market_tide(interval_5m=True)
    await client.congress_recent_trades()
    await client.insider_transactions()
    await client.hottest_chains(min_premium=1000, min_volume_oi_ratio=2.0)
    await client.aclose()

    assert "/api/stock/SPY/spot-exposures/strike" in seen_paths
    assert "/api/stock/SPY/greek-exposure/strike" in seen_paths
    assert "/api/stock/AAPL/net-prem-ticks" in seen_paths
    assert "/api/darkpool/recent" in seen_paths
    assert "/api/darkpool/NVDA" in seen_paths
    assert "/api/option-trades/flow-alerts" in seen_paths
    assert "/api/stock/SPY/option-contracts" in seen_paths
    assert "/api/stock/SPY/interpolated-iv" in seen_paths
    assert "/api/stock/SPY/greeks" in seen_paths
    assert "/api/market/market-tide" in seen_paths
    assert "/api/congress/recent-trades" in seen_paths
    assert "/api/insider/transactions" in seen_paths
    assert "/api/screener/option-contracts" in seen_paths


def test_settings_default(monkeypatch) -> None:
    monkeypatch.delenv("UW_API_KEY", raising=False)
    get_settings.cache_clear()
    settings = get_settings()
    assert isinstance(settings, Settings)
    assert settings.uw_base_url.startswith("https://")
    get_settings.cache_clear()


def test_attach_and_detach_lifecycle(monkeypatch) -> None:
    monkeypatch.setenv("UW_API_KEY", "lifecycle-key")
    get_settings.cache_clear()
    app.state.uw_client = None
    attach_client(app)
    assert app.state.uw_client is not None
    # Idempotent — second attach is a no-op.
    bound = app.state.uw_client
    attach_client(app)
    assert app.state.uw_client is bound
    import asyncio

    asyncio.run(detach_client(app))
    assert app.state.uw_client is None
    # Detach with nothing bound is a no-op.
    asyncio.run(detach_client(app))
    get_settings.cache_clear()


def test_build_client_uses_fallback_when_no_key(monkeypatch) -> None:
    monkeypatch.delenv("UW_API_KEY", raising=False)
    get_settings.cache_clear()
    instance = build_client()
    assert isinstance(instance, UnusualWhalesClient)
    get_settings.cache_clear()
