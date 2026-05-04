"""Tests for the ``iv_rank_high`` scanner."""

from __future__ import annotations

import httpx


def _payload_for(ticker: str) -> dict:
    table = {
        "SPY": {"iv_rank": 0.85, "put_skew": 0.12},
        "QQQ": {"iv_rank": 0.62, "put_skew": 0.05},
        "AAPL": {"iv_rank": 0.45, "put_skew": 0.20},  # below default min_iv_rank=0.5
        "NVDA": {"iv_rank": 0.92, "put_skew": -0.05},  # high but skew is mildly inverted
    }
    return table.get(ticker, {"iv_rank": 0.10, "put_skew": 0.0})


def test_iv_rank_high_filters_and_ranks(app_client_factory) -> None:
    def uw_handler(request: httpx.Request) -> httpx.Response:
        ticker = request.url.path.split("/")[3]
        return httpx.Response(200, json={"data": _payload_for(ticker)})

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(uw_handler, empty)
    response = client.get("/scanners/iv_rank_high")
    assert response.status_code == 200
    rows = response.json()["rows"]
    tickers = [r["ticker"] for r in rows]
    # AAPL excluded (iv_rank < 0.5). NVDA excluded? NVDA iv_rank=0.92 -> kept.
    assert "AAPL" not in tickers
    # NVDA has highest iv_rank but skew is negative -> score = 0.92 * 1.0
    # SPY: 0.85 * (1 + 0.5*0.12) = 0.85 * 1.06 = 0.901
    # NVDA wins on raw iv_rank.
    assert tickers[0] == "NVDA"
    assert tickers[1] == "SPY"


def test_iv_rank_high_handles_list_payload(app_client_factory) -> None:
    """UW sometimes returns a list of ATM rows; the scanner must handle that."""

    def uw_handler(request: httpx.Request) -> httpx.Response:
        ticker = request.url.path.split("/")[3]
        if ticker == "SPY":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"moneyness": 0.95, "iv_rank": 75, "put_skew": 0.1},
                        {"moneyness": 1.00, "iv_rank": 80, "put_skew": 0.15},
                        {"moneyness": 1.05, "iv_rank": 70, "put_skew": 0.05},
                    ]
                },
            )
        return httpx.Response(200, json={"data": []})

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(uw_handler, empty)
    response = client.get("/scanners/iv_rank_high")
    rows = response.json()["rows"]
    assert any(r["ticker"] == "SPY" for r in rows)
    spy = next(r for r in rows if r["ticker"] == "SPY")
    # 80/100 = 0.8 normalised iv_rank.
    assert abs(spy["score_breakdown"]["iv_rank"] - 0.80) < 1e-9


def test_iv_rank_high_min_param_lets_callers_widen(app_client_factory) -> None:
    def uw_handler(request: httpx.Request) -> httpx.Response:
        ticker = request.url.path.split("/")[3]
        return httpx.Response(200, json={"data": _payload_for(ticker)})

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(uw_handler, empty)
    response = client.get("/scanners/iv_rank_high?min_iv_rank=0.4")
    tickers = [r["ticker"] for r in response.json()["rows"]]
    assert "AAPL" in tickers
