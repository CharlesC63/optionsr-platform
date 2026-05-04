"""Tests for MassiveAdapter — httpx MockTransport drives the HTTP path."""

from __future__ import annotations

import json
import os
from typing import Any

import httpx
import pandas as pd
import pytest
from optionsr_data.adapters.massive_adapter import (
    MassiveAdapter,
    MassiveAuthError,
    MassiveError,
)

MASSIVE_BASE = MassiveAdapter.DEFAULT_BASE_URL


def _make_adapter(
    transport: httpx.MockTransport,
    api_key: str = "test-key",
    cache: Any = None,
    max_per_minute: int = 1000,
) -> MassiveAdapter:
    adapter = MassiveAdapter(
        api_key=api_key,
        max_per_minute=max_per_minute,
        cache=cache,
    )
    adapter._client = httpx.AsyncClient(
        base_url=adapter._base_url,
        transport=transport,
        headers={"Authorization": f"Bearer {api_key}"},
    )
    return adapter


def _bars_payload(rows: list[dict[str, Any]], next_url: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"results": rows, "status": "OK", "count": len(rows)}
    if next_url:
        out["next_url"] = next_url
    return out


def test_constructor_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MASSIVE_API_KEY", raising=False)
    with pytest.raises(MassiveAuthError):
        MassiveAdapter()


def test_constructor_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MASSIVE_API_KEY", "env-key")
    adapter = MassiveAdapter()
    assert adapter._api_key == "env-key"


def test_parse_bar_size_known() -> None:
    assert MassiveAdapter._parse_bar_size("1d") == (1, "day")
    assert MassiveAdapter._parse_bar_size("5min") == (5, "minute")
    assert MassiveAdapter._parse_bar_size("daily") == (1, "day")


def test_parse_bar_size_unknown() -> None:
    with pytest.raises(ValueError):
        MassiveAdapter._parse_bar_size("12s")


@pytest.mark.asyncio
async def test_get_bars_async_normalizes_payload() -> None:
    rows = [
        {"t": 1704153600000, "o": 470.5, "h": 472.0, "l": 469.0, "c": 471.2, "v": 50_000},
        {"t": 1704240000000, "o": 471.5, "h": 473.0, "l": 470.5, "c": 472.5, "v": 60_000},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer test-key"
        assert "/v2/aggs/ticker/SPY/range/1/day/" in str(request.url)
        return httpx.Response(200, json=_bars_payload(rows))

    adapter = _make_adapter(httpx.MockTransport(handler))
    df = await adapter.get_bars_async(
        "spy",
        pd.Timestamp("2024-01-02"),
        pd.Timestamp("2024-01-03"),
        "1d",
    )
    await adapter.aclose()

    assert list(df.columns) == ["timestamp", "open", "high", "low", "close", "volume"]
    assert len(df) == 2
    assert df.iloc[0]["close"] == pytest.approx(471.2)
    assert df.iloc[1]["volume"] == 60_000


@pytest.mark.asyncio
async def test_get_bars_async_follows_pagination() -> None:
    page1 = [{"t": 1704153600000, "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0, "v": 1}]
    page2 = [{"t": 1704240000000, "o": 2.0, "h": 2.0, "l": 2.0, "c": 2.0, "v": 2}]
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url.path))
        if request.url.path.startswith("/v2/aggs/ticker/SPY"):
            return httpx.Response(200, json=_bars_payload(page1, next_url="/v2/next/page2"))
        if request.url.path == "/v2/next/page2":
            return httpx.Response(200, json=_bars_payload(page2))
        return httpx.Response(404, text="unexpected")

    adapter = _make_adapter(httpx.MockTransport(handler))
    df = await adapter.get_bars_async(
        "SPY",
        pd.Timestamp("2024-01-02"),
        pd.Timestamp("2024-01-03"),
        "1d",
    )
    await adapter.aclose()

    assert len(df) == 2
    assert calls[0].startswith("/v2/aggs/ticker/SPY")
    assert calls[1] == "/v2/next/page2"


@pytest.mark.asyncio
async def test_get_bars_async_empty_response_returns_empty_frame() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_bars_payload([]))

    adapter = _make_adapter(httpx.MockTransport(handler))
    df = await adapter.get_bars_async(
        "SPY",
        pd.Timestamp("2024-01-02"),
        pd.Timestamp("2024-01-03"),
        "1d",
    )
    await adapter.aclose()
    assert df.empty
    assert list(df.columns) == ["timestamp", "open", "high", "low", "close", "volume"]


@pytest.mark.asyncio
async def test_auth_error_on_401() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="bad key")

    adapter = _make_adapter(httpx.MockTransport(handler))
    with pytest.raises(MassiveAuthError):
        await adapter.get_bars_async(
            "SPY",
            pd.Timestamp("2024-01-02"),
            pd.Timestamp("2024-01-03"),
            "1d",
        )
    await adapter.aclose()


@pytest.mark.asyncio
async def test_retries_on_429_then_succeeds() -> None:
    rows = [{"t": 1704153600000, "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0, "v": 1}]
    state = {"calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        state["calls"] += 1
        if state["calls"] < 3:
            return httpx.Response(429, text="slow down")
        return httpx.Response(200, json=_bars_payload(rows))

    adapter = _make_adapter(httpx.MockTransport(handler))
    adapter.BACKOFF_BASE = 0.0  # type: ignore[misc]
    df = await adapter.get_bars_async(
        "SPY",
        pd.Timestamp("2024-01-02"),
        pd.Timestamp("2024-01-03"),
        "1d",
    )
    await adapter.aclose()
    assert len(df) == 1
    assert state["calls"] == 3


@pytest.mark.asyncio
async def test_retries_exhausted_on_persistent_500() -> None:
    state = {"calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        state["calls"] += 1
        return httpx.Response(500, text="boom")

    adapter = _make_adapter(httpx.MockTransport(handler))
    adapter.BACKOFF_BASE = 0.0  # type: ignore[misc]
    with pytest.raises(MassiveError):
        await adapter.get_bars_async(
            "SPY",
            pd.Timestamp("2024-01-02"),
            pd.Timestamp("2024-01-03"),
            "1d",
        )
    await adapter.aclose()
    assert state["calls"] == MassiveAdapter.DEFAULT_MAX_RETRIES


@pytest.mark.asyncio
async def test_get_chain_raises_not_implemented(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MASSIVE_API_KEY", "env-key")
    adapter = MassiveAdapter()
    with pytest.raises(NotImplementedError):
        adapter.get_chain("SPY", pd.Timestamp("2024-01-02"))


@pytest.mark.asyncio
async def test_ticker_details_unwraps_results() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v3/reference/tickers/SPY"
        return httpx.Response(
            200,
            json={"results": {"ticker": "SPY", "name": "SPDR S&P 500 ETF"}, "status": "OK"},
        )

    adapter = _make_adapter(httpx.MockTransport(handler))
    details = await adapter.get_ticker_details_async("SPY")
    await adapter.aclose()
    assert details["ticker"] == "SPY"
    assert details["name"] == "SPDR S&P 500 ETF"


@pytest.mark.asyncio
async def test_cache_hit_skips_http() -> None:
    cached_df = pd.DataFrame(
        {
            "timestamp": [pd.Timestamp("2024-01-02", tz="UTC")],
            "open": [1.0],
            "high": [1.0],
            "low": [1.0],
            "close": [1.0],
            "volume": [1],
        }
    )

    class StubCache:
        def __init__(self) -> None:
            self.read_calls: list[str] = []
            self.write_calls: list[str] = []

        def read_bars(self, provider: str, key: str) -> pd.DataFrame:
            self.read_calls.append(key)
            return cached_df

        def write_bars(self, provider: str, key: str, df: pd.DataFrame) -> None:
            self.write_calls.append(key)

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("HTTP must not be called when cache hits")

    cache = StubCache()
    adapter = _make_adapter(httpx.MockTransport(handler), cache=cache)
    df = await adapter.get_bars_async(
        "SPY",
        pd.Timestamp("2024-01-02"),
        pd.Timestamp("2024-01-03"),
        "1d",
    )
    await adapter.aclose()
    assert len(df) == 1
    assert cache.read_calls and not cache.write_calls


@pytest.mark.asyncio
async def test_cache_miss_writes_back() -> None:
    rows = [{"t": 1704153600000, "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0, "v": 1}]

    class StubCache:
        def __init__(self) -> None:
            self.read_calls: list[str] = []
            self.write_calls: list[str] = []

        def read_bars(self, provider: str, key: str) -> pd.DataFrame | None:
            self.read_calls.append(key)
            return None

        def write_bars(self, provider: str, key: str, df: pd.DataFrame) -> None:
            self.write_calls.append(key)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_bars_payload(rows))

    cache = StubCache()
    adapter = _make_adapter(httpx.MockTransport(handler), cache=cache)
    df = await adapter.get_bars_async(
        "SPY",
        pd.Timestamp("2024-01-02"),
        pd.Timestamp("2024-01-03"),
        "1d",
    )
    await adapter.aclose()
    assert len(df) == 1
    assert cache.read_calls and cache.write_calls


# ---------------------------------------------------------------------------
# Live-gated parity test
# ---------------------------------------------------------------------------


@pytest.mark.live
@pytest.mark.asyncio
async def test_live_massive_spy_daily() -> None:
    """Live: pull SPY daily bars and assert structural invariants."""
    if not os.environ.get("MASSIVE_API_KEY"):
        pytest.skip("MASSIVE_API_KEY not set")
    adapter = MassiveAdapter()
    try:
        df = await adapter.get_bars_async(
            "SPY",
            pd.Timestamp("2024-01-02"),
            pd.Timestamp("2024-01-05"),
            "1d",
        )
    finally:
        await adapter.aclose()
    assert not df.empty
    assert {"timestamp", "open", "high", "low", "close", "volume"}.issubset(df.columns)
    assert (df["volume"] > 0).all()


def test_payload_json_round_trip() -> None:
    body = _bars_payload(
        [{"t": 1, "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0, "v": 1}],
        next_url="/v2/next",
    )
    encoded = json.dumps(body)
    decoded = json.loads(encoded)
    assert decoded["next_url"] == "/v2/next"
    assert decoded["results"][0]["t"] == 1
