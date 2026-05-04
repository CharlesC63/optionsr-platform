"""Panel router tests — M08 through M13."""

from __future__ import annotations

import httpx


def _json(data):
    return httpx.Response(200, json={"data": data})


def test_m08_iv_smile_groups_by_expiry(app_client_factory) -> None:
    rows = [
        {"expiry": "2026-06-20", "strike": 100, "iv": 0.35},
        {"expiry": "2026-06-20", "strike": 110, "iv": 0.32},
        {"expiry": "2026-07-18", "strike": 100, "iv": 0.30},
        {"expiry": "", "strike": 100, "iv": 0.30},  # skipped
        {"expiry": "2026-06-20", "strike": 0, "iv": 0.30},  # skipped
        {"expiry": "2026-06-20", "strike": 95, "iv": 0},  # skipped
    ]
    client = app_client_factory(lambda r: _json(rows))
    response = client.get("/panels/m08", params={"ticker": "spy"})
    assert response.status_code == 200
    body = response.json()
    assert body["panel"] == "M08"
    assert len(body["smiles"]) == 2
    assert body["smiles"][0]["expiry"] == "2026-06-20"
    assert len(body["smiles"][0]["points"]) == 2


def test_m08_iv_smile_filters_by_expiry(app_client_factory) -> None:
    rows = [
        {"expiry": "2026-06-20", "strike": 100, "iv": 0.35},
        {"expiry": "2026-07-18", "strike": 100, "iv": 0.30},
    ]
    client = app_client_factory(lambda r: _json(rows))
    response = client.get("/panels/m08", params={"ticker": "spy", "expiry": "2026-07-18"})
    body = response.json()
    assert len(body["smiles"]) == 1
    assert body["smiles"][0]["expiry"] == "2026-07-18"
    assert body["tenor"] == "2026-07-18"


def test_m09_greeks(app_client_factory) -> None:
    rows = [
        {
            "expiry": "2026-06-20",
            "strike": 100,
            "delta": 0.5,
            "gamma": 0.02,
            "vega": 0.1,
            "theta": -0.05,
        },
        {
            "expiry": "2026-06-20",
            "strike": 110,
            "delta": 0.3,
            "gamma": 0.01,
            "vega": 0.08,
            "theta": -0.04,
        },
    ]
    client = app_client_factory(lambda r: _json(rows))
    response = client.get("/panels/m09", params={"ticker": "spy"})
    assert response.status_code == 200
    body = response.json()
    assert body["panel"] == "M09"
    assert body["aggregate"]["delta"] == 0.8
    assert body["aggregate"]["gamma"] == 0.03
    assert len(body["rows"]) == 2


def test_m10_term_structure(app_client_factory) -> None:
    rows = [
        {"expiry": "2099-06-20", "atm_iv": 0.35},
        {"expiry": "2099-09-19", "atm_iv": 0.28},
        {"expiry": "bad-format", "atm_iv": 0.0},  # filtered out (iv <= 0)
    ]
    client = app_client_factory(lambda r: _json(rows))
    response = client.get("/panels/m10", params={"ticker": "spy"})
    assert response.status_code == 200
    body = response.json()
    assert body["panel"] == "M10"
    assert len(body["points"]) == 2
    assert body["backwardation"] is True


def test_m10_term_structure_contango(app_client_factory) -> None:
    rows = [
        {"expiry": "2099-06-20", "atm_iv": 0.20},
        {"expiry": "2099-09-19", "atm_iv": 0.30},
    ]
    client = app_client_factory(lambda r: _json(rows))
    response = client.get("/panels/m10", params={"ticker": "spy"})
    body = response.json()
    assert body["backwardation"] is False


def test_m10_term_structure_invalid_expiry_dte(app_client_factory) -> None:
    """An entry with a non-ISO expiry but valid IV still appears, with dte=0."""
    rows = [
        {"expiry": "bad-format", "atm_iv": 0.30},
    ]
    client = app_client_factory(lambda r: _json(rows))
    response = client.get("/panels/m10", params={"ticker": "spy"})
    body = response.json()
    assert len(body["points"]) == 1
    assert body["points"][0]["dte"] == 0


def test_m11_market_tide(app_client_factory) -> None:
    rows = [
        {
            "timestamp": "2026-05-05T14:00:00Z",
            "net_call_premium": 1000,
            "net_put_premium": 500,
            "net_volume": 100000,
        },
        {"timestamp": "bad", "net_call_premium": 0, "net_put_premium": 0},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/market/market-tide"
        return _json(rows)

    client = app_client_factory(handler)
    response = client.get("/panels/m11", params={"interval_5m": True})
    assert response.status_code == 200
    body = response.json()
    assert body["panel"] == "M11"
    assert len(body["points"]) == 1


def test_m12_political_insider(app_client_factory) -> None:
    pol_rows = [
        {
            "ticker": "spy",
            "politician": "J. Doe",
            "transaction": "buy",
            "amount": "$1k-$15k",
            "transaction_date": "2026-05-01",
        },
        {"ticker": "qqq", "politician": "K. Roe", "transaction": "sell"},  # filtered
    ]
    ins_rows = [
        {
            "ticker": "spy",
            "insider": "CEO",
            "transaction": "buy",
            "shares": 1000,
            "value": 500000,
            "transaction_date": "2026-05-02",
        },
        {"ticker": "tsla", "insider": "CFO", "transaction": "sell"},  # filtered
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if "congress" in request.url.path:
            return httpx.Response(200, json={"data": pol_rows})
        return httpx.Response(200, json={"data": ins_rows})

    client = app_client_factory(handler)
    response = client.get("/panels/m12", params={"ticker": "spy"})
    assert response.status_code == 200
    body = response.json()
    assert body["panel"] == "M12"
    assert body["ticker"] == "SPY"
    assert len(body["politicians"]) == 1
    assert len(body["insiders"]) == 1


def test_m12_political_insider_no_filter(app_client_factory) -> None:
    pol = [{"ticker": "a", "politician": "x", "transaction": "buy"}]
    ins = [{"ticker": "b", "insider": "y", "transaction": "sell"}]

    def handler(request: httpx.Request) -> httpx.Response:
        if "congress" in request.url.path:
            return httpx.Response(200, json={"data": pol})
        return httpx.Response(200, json={"data": ins})

    client = app_client_factory(handler)
    response = client.get("/panels/m12")
    body = response.json()
    assert body["ticker"] is None
    assert len(body["politicians"]) == 1
    assert len(body["insiders"]) == 1


def test_m13_hottest_chains(app_client_factory) -> None:
    rows = [
        {
            "ticker_symbol": "spy",
            "option_symbol": "SPY260620C00500000",
            "total_premium": 5_000_000,
            "total_volume": 10000,
            "volume_oi_ratio": 5.0,
            "type": "call",
        },
        {
            "ticker": "qqq",
            "total_premium": 1_000_000,
            "volume": 1000,
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/screener/option-contracts"
        return _json(rows)

    client = app_client_factory(handler)
    response = client.get(
        "/panels/m13",
        params={"limit": 25, "min_premium": 100, "min_volume_oi_ratio": 1.5},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["panel"] == "M13"
    assert len(body["chains"]) == 2
    assert body["chains"][0]["ticker"] == "SPY"
    assert body["chains"][1]["volume_oi_ratio"] is None
