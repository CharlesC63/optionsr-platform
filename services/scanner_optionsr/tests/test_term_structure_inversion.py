"""Tests for the ``term_structure_inversion`` scanner."""

from __future__ import annotations

import httpx


def test_term_structure_inversion_ranks_inverted(app_client_factory) -> None:
    table: dict[str, dict] = {
        # SPY: front 0.40, back 0.30 -> inverted by 1000 bps.
        "SPY": {"term_structure": [{"dte": 7, "iv": 0.40}, {"dte": 60, "iv": 0.30}]},
        # QQQ: normal contango (front < back) -> excluded.
        "QQQ": {"term_structure": [{"dte": 7, "iv": 0.20}, {"dte": 60, "iv": 0.25}]},
        # NVDA: inverted by 200 bps with very high front.
        "NVDA": {"term_structure": [{"dte": 5, "iv": 0.80}, {"dte": 45, "iv": 0.78}]},
    }

    def uw_handler(request: httpx.Request) -> httpx.Response:
        ticker = request.url.path.split("/")[3]
        return httpx.Response(200, json={"data": table.get(ticker, {})})

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(uw_handler, empty)
    response = client.get("/scanners/term_structure_inversion")
    rows = response.json()["rows"]
    tickers = [r["ticker"] for r in rows]
    assert "QQQ" not in tickers
    # SPY's 1000 bps inversion dominates NVDA's 200 bps even with the
    # high-front multiplier.
    assert tickers[0] == "SPY"
    assert "inversion_bps" in rows[0]["score_breakdown"]
    assert rows[0]["score_breakdown"]["inversion_bps"] > 0


def test_term_structure_handles_list_payload(app_client_factory) -> None:
    """The scanner also accepts a flat list of per-tenor rows."""

    def uw_handler(request: httpx.Request) -> httpx.Response:
        ticker = request.url.path.split("/")[3]
        if ticker == "SPY":
            return httpx.Response(
                200,
                json={"data": [{"dte": 7, "iv": 0.50}, {"dte": 60, "iv": 0.40}]},
            )
        return httpx.Response(200, json={"data": []})

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    client = app_client_factory(uw_handler, empty)
    response = client.get("/scanners/term_structure_inversion")
    rows = response.json()["rows"]
    assert any(r["ticker"] == "SPY" for r in rows)
