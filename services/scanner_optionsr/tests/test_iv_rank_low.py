"""Tests for the ``iv_rank_low`` scanner."""

from __future__ import annotations

import httpx


def test_iv_rank_low_inverts_ranking(app_client_factory) -> None:
    table = {
        "SPY": {"iv_rank": 0.10, "put_skew": -0.10},  # cheap vol + call skew bonus
        "QQQ": {"iv_rank": 0.20, "put_skew": 0.0},
        "AAPL": {"iv_rank": 0.35, "put_skew": 0.0},
        "NVDA": {"iv_rank": 0.80, "put_skew": 0.0},  # excluded by default ceiling
    }

    def uw_handler(request: httpx.Request) -> httpx.Response:
        ticker = request.url.path.split("/")[3]
        return httpx.Response(200, json={"data": table.get(ticker, {})})

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(uw_handler, empty)
    response = client.get("/scanners/iv_rank_low")
    rows = response.json()["rows"]
    tickers = [r["ticker"] for r in rows]
    assert "NVDA" not in tickers
    assert tickers[0] == "SPY"  # lowest iv_rank + skew compression bonus


def test_iv_rank_low_ceiling_param(app_client_factory) -> None:
    def uw_handler(request: httpx.Request) -> httpx.Response:
        ticker = request.url.path.split("/")[3]
        return httpx.Response(
            200,
            json={"data": {"iv_rank": 0.50 if ticker == "SPY" else 0.10, "put_skew": 0.0}},
        )

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(uw_handler, empty)
    response = client.get("/scanners/iv_rank_low?max_iv_rank=0.20")
    tickers = [r["ticker"] for r in response.json()["rows"]]
    assert "SPY" not in tickers
