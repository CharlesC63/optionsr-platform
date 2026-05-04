"""Tests for the ``dark_pool_concentration`` scanner."""

from __future__ import annotations

import httpx


def test_dark_pool_concentration_ranks_by_notional(app_client_factory) -> None:
    prints = [
        # NVDA: one big print + a small one — high concentration.
        {"ticker": "NVDA", "price": 800.0, "size": 100_000},
        {"ticker": "NVDA", "price": 800.0, "size": 1_000},
        # SPY: four medium prints — low concentration but large notional.
        {"ticker": "SPY", "price": 500.0, "size": 50_000},
        {"ticker": "SPY", "price": 500.0, "size": 50_000},
        {"ticker": "SPY", "price": 500.0, "size": 50_000},
        {"ticker": "SPY", "price": 500.0, "size": 50_000},
        # Bad rows.
        {"ticker": "BAD", "price": 0, "size": 1000},
        {"ticker": "", "price": 100, "size": 100},
    ]

    def uw_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/darkpool/recent"
        return httpx.Response(200, json={"data": prints})

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(uw_handler, empty)
    response = client.get("/scanners/dark_pool_concentration")
    rows = response.json()["rows"]
    assert {r["ticker"] for r in rows} == {"NVDA", "SPY"}
    # NVDA notional = 800*101_000 = 80.8M; SPY notional = 500*200_000 = 100M.
    # SPY total notional > NVDA, but NVDA concentration is much higher.
    # Both score = notional * (1 + 0.5 * concentration). Compute:
    # NVDA: 80_800_000 * (1 + 0.5 * (80_000_000 / 80_800_001)) ~= 80_800_000 * 1.495
    # SPY:  100_000_000 * (1 + 0.5 * (25_000_000 / 100_000_001)) ~= 100_000_000 * 1.125
    # NVDA wins.
    assert rows[0]["ticker"] == "NVDA"
    assert rows[0]["score_breakdown"]["concentration"] > rows[1]["score_breakdown"]["concentration"]


def test_dark_pool_concentration_empty_payload(app_client_factory) -> None:
    def uw_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(uw_handler, empty)
    response = client.get("/scanners/dark_pool_concentration")
    assert response.json()["rows"] == []
