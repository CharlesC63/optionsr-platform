"""Tests for the ``regime_aligned`` scanner."""

from __future__ import annotations

import httpx


def test_regime_aligned_keeps_only_aligned_tickers(app_client_factory) -> None:
    """Regime risk_on (default tide), only positive-bias names rank."""

    tide_payload = [
        {"timestamp": "2026-06-01", "net_call_premium": 5_000_000, "net_put_premium": 1_000_000},
    ]

    per_ticker = {
        "SPY": [{"net_call_premium": 3_000_000, "net_put_premium": 500_000}],
        "QQQ": [{"net_call_premium": 1_000_000, "net_put_premium": 250_000}],
        # AAPL goes against the regime — must be filtered out.
        "AAPL": [{"net_call_premium": 100_000, "net_put_premium": 2_000_000}],
    }

    def uw_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/market/market-tide":
            return httpx.Response(200, json={"data": tide_payload})
        ticker = request.url.path.split("/")[3]
        return httpx.Response(200, json={"data": per_ticker.get(ticker, [])})

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(uw_handler, empty)
    response = client.get("/scanners/regime_aligned")
    rows = response.json()["rows"]
    tickers = [r["ticker"] for r in rows]
    assert "AAPL" not in tickers
    assert tickers[0] == "SPY"
    # Regime flag is stamped onto every breakdown.
    assert all(r["score_breakdown"]["regime_risk_on"] == 1.0 for r in rows)


def test_regime_aligned_override_via_param(app_client_factory) -> None:
    per_ticker = {
        "SPY": [{"net_call_premium": 100_000, "net_put_premium": 1_000_000}],
        "QQQ": [{"net_call_premium": 1_500_000, "net_put_premium": 100_000}],
    }

    def uw_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/market/market-tide":
            # Tide says risk_on but we override to risk_off.
            return httpx.Response(
                200,
                json={"data": [{"net_call_premium": 5e6, "net_put_premium": 1e6}]},
            )
        ticker = request.url.path.split("/")[3]
        return httpx.Response(200, json={"data": per_ticker.get(ticker, [])})

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(uw_handler, empty)
    response = client.get("/scanners/regime_aligned?regime=risk_off")
    rows = response.json()["rows"]
    tickers = [r["ticker"] for r in rows]
    assert tickers[0] == "SPY"
    assert all(r["score_breakdown"]["regime_risk_on"] == 0.0 for r in rows)


def test_regime_aligned_handles_empty_tide(app_client_factory) -> None:
    def uw_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(uw_handler, empty)
    response = client.get("/scanners/regime_aligned")
    assert response.status_code == 200
    assert response.json()["rows"] == []
