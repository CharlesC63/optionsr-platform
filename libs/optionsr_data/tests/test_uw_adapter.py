"""Tests for UnusualWhalesAdapter (filter) + UnusualWhalesClient (read)."""

from __future__ import annotations

import httpx
import pytest
from optionsr_data.adapters import (
    UnusualWhalesAdapter,
    UnusualWhalesAuthError,
    UnusualWhalesClient,
    UnusualWhalesError,
)


def test_filter_adapter_passes_by_default() -> None:
    adapter = UnusualWhalesAdapter()
    assert adapter.passes_filter({"ticker": "spy"}) is True


def test_client_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UW_API_KEY", raising=False)
    with pytest.raises(UnusualWhalesAuthError):
        UnusualWhalesClient()


def _client(handler) -> UnusualWhalesClient:
    transport = httpx.MockTransport(handler)
    inner = httpx.AsyncClient(
        base_url=UnusualWhalesClient.DEFAULT_BASE_URL,
        transport=transport,
        headers={
            "Authorization": "Bearer t",
            "UW-CLIENT-API-ID": "100001",
            "Accept": "application/json",
        },
    )
    return UnusualWhalesClient(api_key="t", client=inner)


@pytest.mark.asyncio
async def test_client_unwraps_data_envelope() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"ok": True}]})

    client = _client(handler)
    rows = await client.spot_gex_by_strike("spy")
    await client.aclose()
    assert rows == [{"ok": True}]


@pytest.mark.asyncio
async def test_client_raises_on_error_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    client = _client(handler)
    with pytest.raises(UnusualWhalesError):
        await client.market_tide()
    await client.aclose()
