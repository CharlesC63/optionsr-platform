"""Panel router tests — M01 through M07."""

from __future__ import annotations

import httpx


def _json(data):
    return httpx.Response(200, json={"data": data})


def test_m01_gex_surface(app_client_factory) -> None:
    rows = [
        {"strike": 100, "call_gex": 1e8, "put_gex": 5e7},
        {"strike": 105, "call_gex": 5e7, "put_gex": 5e7},
        {"strike": 110, "call_gex": 2e7, "put_gex": 8e7},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert "/spot-exposures/strike" in request.url.path
        return _json(rows)

    client = app_client_factory(handler)
    response = client.get("/panels/m01", params={"ticker": "spy"})
    assert response.status_code == 200
    body = response.json()
    assert body["panel"] == "M01"
    assert body["ticker"] == "SPY"
    assert len(body["rows"]) == 3
    assert body["zero_gamma"] is not None
    assert body["call_wall"] == 100.0
    assert body["put_wall"] == 110.0


def test_m01_gex_surface_handles_dict_payload(app_client_factory) -> None:
    payload = {
        "strikes": [
            {"strike": 50, "call_gamma_oi": 1, "put_gamma_oi": 1},
            {"strike": 60, "call_gamma_oi": 0, "put_gamma_oi": 5},
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": payload})

    client = app_client_factory(handler)
    response = client.get("/panels/m01", params={"ticker": "qqq"})
    assert response.status_code == 200
    body = response.json()
    # First row has net_gex == 0 — branch hits the exact-zero path.
    assert body["zero_gamma"] == 50.0


def test_m02_net_gamma_profile(app_client_factory) -> None:
    rows = [
        {"strike": 95, "call_gex": 1e7, "put_gex": 0},
        {"strike": 100, "call_gex": 1e7, "put_gex": 1e7},
        {"strike": 105, "call_gex": 0, "put_gex": 1e7},
    ]

    client = app_client_factory(lambda r: _json(rows))
    response = client.get("/panels/m02", params={"ticker": "spy", "points": 5, "band_pct": 0.1})
    assert response.status_code == 200
    body = response.json()
    assert body["panel"] == "M02"
    assert len(body["points"]) == 5
    assert body["current_spot"] is not None


def test_m02_empty_payload(app_client_factory) -> None:
    client = app_client_factory(lambda r: _json([]))
    response = client.get("/panels/m02", params={"ticker": "xxx"})
    assert response.status_code == 200
    body = response.json()
    assert body["points"] == []
    assert body["current_spot"] is None


def test_m03_gex_regime_positive(app_client_factory) -> None:
    rows = [
        {"strike": 100, "call_gex": 5e9, "put_gex": 1e9},
        {"strike": 110, "call_gex": 4e9, "put_gex": 1e9},
    ]
    client = app_client_factory(lambda r: _json(rows))
    response = client.get("/panels/m03", params={"ticker": "spy"})
    assert response.status_code == 200
    assert response.json()["regime"] == "positive"


def test_m03_gex_regime_transition(app_client_factory) -> None:
    rows = [
        {"strike": 100, "call_gex": 1, "put_gex": 1},
    ]
    client = app_client_factory(lambda r: _json(rows))
    response = client.get("/panels/m03", params={"ticker": "qqq"})
    assert response.status_code == 200
    assert response.json()["regime"] == "transition"


def test_m03_gex_regime_negative(app_client_factory) -> None:
    rows = [
        {"strike": 100, "call_gex": 0, "put_gex": 5e9},
        {"strike": 110, "call_gex": 0, "put_gex": 5e9},
    ]
    client = app_client_factory(lambda r: _json(rows))
    response = client.get("/panels/m03", params={"ticker": "iwm"})
    assert response.status_code == 200
    body = response.json()
    assert body["regime"] == "negative"


def test_m04_net_premium_flow(app_client_factory) -> None:
    rows = [
        {
            "timestamp": "2026-05-05T13:30:00Z",
            "net_call_premium": 1000,
            "net_put_premium": 500,
        },
        {
            "timestamp": "2026-05-05T13:35:00Z",
            "net_call_premium": 200,
            "net_put_premium": 800,
        },
        {"timestamp": None, "net_call_premium": 0, "net_put_premium": 0},
    ]
    client = app_client_factory(lambda r: _json(rows))
    response = client.get("/panels/m04", params={"ticker": "spy"})
    assert response.status_code == 200
    body = response.json()
    assert body["panel"] == "M04"
    assert len(body["ticks"]) == 2
    assert body["cumulative_net_call_premium"] == 1200
    assert body["cumulative_net_put_premium"] == 1300


def test_m05_darkpool_market_wide(app_client_factory) -> None:
    rows = [
        {
            "ticker": "spy",
            "price": 500.5,
            "size": 1000,
            "premium": 500500,
            "executed_at": "2026-05-05T15:00:00Z",
        }
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/darkpool/recent"
        return _json(rows)

    client = app_client_factory(handler)
    response = client.get("/panels/m05", params={"limit": 10})
    assert response.status_code == 200
    body = response.json()
    assert body["panel"] == "M05"
    assert body["ticker"] is None
    assert len(body["prints"]) == 1
    assert body["prints"][0]["ticker"] == "SPY"


def test_m05_darkpool_per_ticker(app_client_factory) -> None:
    rows = [
        {
            "price": 100.0,
            "size": 10,
            "executed_at": "2026-05-05T15:00:00Z",
            "ticker": "nvda",
        },
        {"price": "bad", "size": "bad", "executed_at": ""},  # filtered
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert "/api/darkpool/NVDA" in request.url.path
        return _json(rows)

    client = app_client_factory(handler)
    response = client.get("/panels/m05", params={"ticker": "nvda"})
    assert response.status_code == 200
    body = response.json()
    assert body["ticker"] == "NVDA"
    assert len(body["prints"]) == 1


def test_m06_flow_tape(app_client_factory) -> None:
    rows = [
        {
            "ticker": "tsla",
            "type": "call",
            "total_premium": 1_000_000,
            "total_size": 250,
            "is_sweep": True,
            "executed_at": "2026-05-05T14:00:00Z",
        },
        {
            "ticker": "tsla",
            "is_call": False,
            "total_premium": 500_000,
            "size": 100,
            "multi_leg": True,
        },
    ]
    client = app_client_factory(lambda r: _json(rows))
    response = client.get(
        "/panels/m06",
        params={"ticker": "tsla", "limit": 50, "min_premium": 100, "is_otm": True},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["panel"] == "M06"
    assert len(body["alerts"]) == 2
    assert body["alerts"][0]["sweep"] is True
    assert body["alerts"][1]["side"] == "put"
    assert body["alerts"][1]["multi_leg"] is True


def test_m06_flow_tape_no_ticker(app_client_factory) -> None:
    client = app_client_factory(lambda r: _json([]))
    response = client.get("/panels/m06")
    assert response.status_code == 200
    assert response.json()["ticker"] is None


def test_m07_walls(app_client_factory) -> None:
    rows = [
        {"strike": 100, "open_interest": 50000, "option_type": "call"},
        {"strike": 100, "open_interest": 10000, "option_type": "call"},
        {"strike": 110, "open_interest": 30000, "option_type": "call"},
        {"strike": 90, "open_interest": 80000, "option_type": "put"},
        {"strike": 0, "open_interest": 1, "option_type": "put"},  # skipped
        {"strike": 95, "open_interest": 0, "option_type": "put"},  # skipped
    ]
    client = app_client_factory(lambda r: _json(rows))
    response = client.get("/panels/m07", params={"ticker": "spy", "top_n": 2})
    assert response.status_code == 200
    body = response.json()
    assert body["panel"] == "M07"
    assert body["call_walls"][0]["strike"] == 100.0
    assert body["call_walls"][0]["open_interest"] == 60000
    assert body["put_walls"][0]["strike"] == 90.0
