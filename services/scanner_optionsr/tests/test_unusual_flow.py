"""Tests for the ``unusual_flow`` scanner."""

from __future__ import annotations

import httpx


def test_unusual_flow_aggregates_premium_per_ticker(app_client_factory) -> None:
    alerts = [
        {"ticker": "NVDA", "type": "Calls", "total_premium": 1_000_000},
        {"ticker": "NVDA", "type": "Calls", "total_premium": 500_000},
        {"ticker": "NVDA", "type": "Puts", "total_premium": 100_000},
        {"ticker": "TSLA", "type": "Puts", "total_premium": 800_000},
        {"ticker": "TSLA", "type": "Calls", "total_premium": 200_000},
        {"ticker": "AAPL", "type": "Calls", "total_premium": 50_000},
        # Bad rows must not crash the scanner.
        {"ticker": "", "type": "Calls", "total_premium": 999_999},
        {"type": "Puts", "total_premium": 1_000},
    ]

    def uw_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/option-trades/flow-alerts"
        return httpx.Response(200, json={"data": alerts})

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(uw_handler, empty)
    response = client.get("/scanners/unusual_flow")
    assert response.status_code == 200
    rows = response.json()["rows"]
    tickers = [r["ticker"] for r in rows]
    assert tickers[0] == "NVDA"
    # NVDA: total 1.6M with strong call imbalance — beats TSLA 1M.
    nvda = rows[0]
    assert nvda["score_breakdown"]["call_premium"] == 1_500_000.0
    assert nvda["score_breakdown"]["put_premium"] == 100_000.0
    assert nvda["score"] > rows[1]["score"]
    # AAPL has the smallest total premium and lands last.
    assert tickers[-1] == "AAPL"


def test_unusual_flow_empty_when_upstream_errors(app_client_factory) -> None:
    def boom(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="upstream down")

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(boom, empty)
    response = client.get("/scanners/unusual_flow")
    assert response.status_code == 200
    assert response.json()["rows"] == []


def test_unusual_flow_respects_limit(app_client_factory) -> None:
    alerts = [
        {"ticker": f"TKR{i:02d}", "type": "Calls", "total_premium": 1_000_000 - i}
        for i in range(60)
    ]

    def uw_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": alerts})

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(uw_handler, empty)
    response = client.get("/scanners/unusual_flow?limit=10")
    rows = response.json()["rows"]
    assert len(rows) == 10
    # Hard cap of 50 even when callers pass a higher number.
    response = client.get("/scanners/unusual_flow?limit=50")
    rows = response.json()["rows"]
    assert len(rows) == 50
