"""Tests for the ``gex_compression`` scanner."""

from __future__ import annotations

import httpx


def _gex_payload(strikes_and_gammas: list[tuple[float, float]], spot: float) -> list[dict]:
    return [{"strike": k, "total_gamma": g, "price": spot} for k, g in strikes_and_gammas]


def test_gex_compression_ranks_by_distance_to_flip(app_client_factory) -> None:
    """SPY has flip near spot (close), QQQ flip far away — SPY ranks first."""

    def handler(request: httpx.Request) -> httpx.Response:
        ticker = request.url.path.split("/")[3]  # /api/stock/<TICKER>/spot-exposures/strike
        if ticker == "SPY":
            return httpx.Response(
                200,
                json={
                    "data": _gex_payload([(495.0, 1.0), (500.0, -0.1), (505.0, -2.0)], spot=500.4)
                },
            )
        if ticker == "QQQ":
            return httpx.Response(
                200,
                json={"data": _gex_payload([(400.0, 5.0), (410.0, 4.0), (420.0, 3.0)], spot=405.0)},
            )
        # Other tickers: no usable data -> dropped by scanner.
        return httpx.Response(200, json={"data": []})

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(handler, empty)
    response = client.get("/scanners/gex_compression")
    assert response.status_code == 200
    body = response.json()
    rows = body["rows"]
    assert rows, "expected at least one ranked row"
    assert rows[0]["ticker"] == "SPY"
    assert rows[0]["rank"] == 1
    assert rows[0]["score"] > rows[-1]["score"]
    breakdown = rows[0]["score_breakdown"]
    assert "flip_strike" in breakdown
    assert "distance_pct" in breakdown


def test_gex_compression_handles_upstream_error(app_client_factory) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="upstream is on fire")

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(handler, empty)
    response = client.get("/scanners/gex_compression")
    assert response.status_code == 200
    assert response.json()["rows"] == []


def test_gex_compression_universe_override(app_client_factory) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        ticker = request.url.path.split("/")[3]
        seen.append(ticker)
        return httpx.Response(
            200,
            json={"data": _gex_payload([(99.0, 1.0), (100.0, -1.0)], spot=100.0)},
        )

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(handler, empty)
    response = client.get("/scanners/gex_compression?universe=ABC,DEF")
    assert response.status_code == 200
    # Universe override is honoured: only the two tickers we asked for
    # were fetched.
    assert sorted(seen) == ["ABC", "DEF"]
