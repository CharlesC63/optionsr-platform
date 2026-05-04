"""Tests for the ``earnings_drift`` scanner."""

from __future__ import annotations

import httpx


def test_earnings_drift_pre_mode_ranks_by_proximity(app_client_factory) -> None:
    earnings = [
        {"ticker": "NVDA", "date": "2026-06-05"},  # +1 day
        {"ticker": "MSFT", "date": "2026-06-08"},  # +4 days
        {"ticker": "AAPL", "date": "2026-06-12"},  # +8 days, outside default window=7
    ]

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    def bz_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/benzinga/v1/earnings"
        return httpx.Response(200, json={"earnings": earnings})

    client = app_client_factory(empty, bz_handler)
    response = client.get(
        "/scanners/earnings_drift?mode=pre&reference_date=2026-06-04&window_days=7"
    )
    rows = response.json()["rows"]
    tickers = [r["ticker"] for r in rows]
    assert "AAPL" not in tickers  # outside window
    assert tickers[0] == "NVDA"
    assert rows[0]["score"] > rows[1]["score"]


def test_earnings_drift_post_mode_ranks_by_eps_surprise(app_client_factory) -> None:
    earnings = [
        {
            "ticker": "NVDA",
            "date": "2026-06-01",
            "eps_estimate": 1.0,
            "eps_actual": 1.5,  # +50% surprise
        },
        {
            "ticker": "MSFT",
            "date": "2026-06-02",
            "eps_estimate": 2.0,
            "eps_actual": 2.1,  # +5%
        },
        {
            "ticker": "AAPL",
            "date": "2026-06-03",
            "eps_estimate": 1.0,
            "eps_actual": 0.6,  # -40% miss
        },
    ]

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    def bz_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"earnings": earnings})

    client = app_client_factory(empty, bz_handler)
    response = client.get(
        "/scanners/earnings_drift?mode=post&reference_date=2026-06-04&window_days=14"
    )
    rows = response.json()["rows"]
    tickers = [r["ticker"] for r in rows]
    # NVDA's positive 50% surprise wins (gets the upside multiplier).
    assert tickers[0] == "NVDA"
    # AAPL's miss (40%) outranks MSFT's small beat (5%) on absolute magnitude.
    assert tickers[1] == "AAPL"
    assert tickers[2] == "MSFT"


def test_earnings_drift_empty_when_upstream_errors(app_client_factory) -> None:
    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    def boom(_: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="benzinga down")

    client = app_client_factory(empty, boom)
    response = client.get("/scanners/earnings_drift")
    assert response.status_code == 200
    assert response.json()["rows"] == []


def test_earnings_drift_skips_rows_with_unusable_estimates(app_client_factory) -> None:
    earnings = [
        {"ticker": "NVDA", "date": "2026-06-01", "eps_estimate": None, "eps_actual": 1.0},
        {"ticker": "MSFT", "date": "2026-06-02", "eps_estimate": 0.0, "eps_actual": 1.0},
        {"ticker": "AAPL", "date": "2026-06-03", "eps_estimate": 1.0, "eps_actual": 1.5},
    ]

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    def bz_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"earnings": earnings})

    client = app_client_factory(empty, bz_handler)
    response = client.get(
        "/scanners/earnings_drift?mode=post&reference_date=2026-06-04&window_days=14"
    )
    tickers = [r["ticker"] for r in response.json()["rows"]]
    assert tickers == ["AAPL"]
