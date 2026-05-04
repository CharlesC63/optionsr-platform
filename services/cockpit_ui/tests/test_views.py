"""View-level tests for the cockpit FastAPI app.

Each test wires the upstream viz/scanner via ``respx`` and asserts on
HTML markup or JSON payloads returned by the view. We deliberately
avoid pixel-level assertions and only check that the panel cards land
in the rendered output keyed by their catalog id.
"""

from __future__ import annotations

from typing import Any

import cockpit_test_fixtures as fx
import httpx
import respx
from fastapi.testclient import TestClient
from optionsr_service_cockpit_ui.viz_client import PANEL_PATHS

VIZ_BASE = "http://viz.test"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _stub_all_panels(viz_mock: respx.MockRouter, ticker: str = "SPY") -> None:
    """Wire happy-path responses for every M01-M13 panel."""
    bodies: dict[str, dict[str, Any]] = {
        "M01": fx.m01(ticker),
        "M02": fx.m02(ticker),
        "M03": fx.m03(ticker),
        "M04": fx.m04(ticker),
        "M05": fx.m05(ticker),
        "M06": fx.m06(),
        "M07": fx.m07(ticker),
        "M08": fx.m08(ticker),
        "M09": fx.m09(ticker),
        "M10": fx.m10(ticker),
        "M11": fx.m11(),
        "M12": fx.m12(),
        "M13": fx.m13(),
    }
    for pid, body in bodies.items():
        viz_mock.get(PANEL_PATHS[pid]).mock(return_value=httpx.Response(200, json=body))


# ---------------------------------------------------------------------------
# health / version
# ---------------------------------------------------------------------------


def test_health_endpoint(app_client: TestClient) -> None:
    resp = app_client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["service"] == "cockpit_ui"
    assert body["status"] == "ok"
    assert "version" in body


def test_version_endpoint(app_client: TestClient) -> None:
    resp = app_client.get("/version")
    assert resp.status_code == 200
    body = resp.json()
    assert body["service"] == "cockpit_ui"
    assert "version" in body


# ---------------------------------------------------------------------------
# /api/health composes upstream
# ---------------------------------------------------------------------------


def test_api_health_ok_when_upstream_ok(
    app_client: TestClient,
    viz_mock: respx.MockRouter,
) -> None:
    viz_mock.get("/health").mock(return_value=httpx.Response(200, json={"status": "ok"}))
    resp = app_client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["viz"] == {"status": "ok"}


def test_api_health_degraded_when_upstream_down(
    app_client: TestClient,
    viz_mock: respx.MockRouter,
) -> None:
    viz_mock.get("/health").mock(side_effect=httpx.ConnectError("upstream down"))
    resp = app_client.get("/api/health")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["viz"]["status"] == 503


# ---------------------------------------------------------------------------
# Overview view
# ---------------------------------------------------------------------------


def test_overview_renders_with_default_ticker(
    app_client: TestClient,
    viz_mock: respx.MockRouter,
) -> None:
    _stub_all_panels(viz_mock, ticker="SPY")
    resp = app_client.get("/")
    assert resp.status_code == 200
    body = resp.text
    assert "SPY" in body
    # Overview panels — id should be embedded in the card.
    for pid in ("M03", "M11", "M04", "M07", "M13", "M06"):
        assert pid in body


def test_overview_with_explicit_ticker(
    app_client: TestClient,
    viz_mock: respx.MockRouter,
) -> None:
    _stub_all_panels(viz_mock, ticker="QQQ")
    resp = app_client.get("/?ticker=qqq")
    assert resp.status_code == 200
    assert "QQQ" in resp.text


def test_overview_rejects_invalid_ticker(app_client: TestClient) -> None:
    resp = app_client.get("/?ticker=$$$invalid$$$")
    # FastAPI's Query regex/length validation -> 422.
    assert resp.status_code == 422


def test_overview_renders_error_card_when_panel_fails(
    app_client: TestClient,
    viz_mock: respx.MockRouter,
) -> None:
    # Stub every panel but force M07 to 500.
    _stub_all_panels(viz_mock, ticker="SPY")
    viz_mock.get(PANEL_PATHS["M07"]).mock(return_value=httpx.Response(500, text="boom"))
    resp = app_client.get("/")
    assert resp.status_code == 200
    # The error card surfaces the failure status; the page must still render.
    assert "500" in resp.text or "error" in resp.text.lower()


# ---------------------------------------------------------------------------
# Ticker view
# ---------------------------------------------------------------------------


def test_ticker_view_renders(
    app_client: TestClient,
    viz_mock: respx.MockRouter,
) -> None:
    _stub_all_panels(viz_mock, ticker="AAPL")
    resp = app_client.get("/ticker/AAPL")
    assert resp.status_code == 200
    body = resp.text
    assert "AAPL" in body
    for pid in ("M01", "M02", "M08", "M10", "M03", "M09", "M05"):
        assert pid in body


def test_ticker_view_uppercases_symbol(
    app_client: TestClient,
    viz_mock: respx.MockRouter,
) -> None:
    _stub_all_panels(viz_mock, ticker="AAPL")
    resp = app_client.get("/ticker/aapl")
    assert resp.status_code == 200
    assert "AAPL" in resp.text


def test_ticker_view_rejects_invalid_symbol(app_client: TestClient) -> None:
    resp = app_client.get("/ticker/!!!")
    assert resp.status_code == 400
    assert "invalid" in resp.json()["detail"].lower()


def test_ticker_view_rejects_too_long_symbol(app_client: TestClient) -> None:
    resp = app_client.get("/ticker/TOOLONGTICKER")
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Scanner view
# ---------------------------------------------------------------------------


def test_scanner_view_deferred_placeholder(
    app_client: TestClient,
    scanner_mock: respx.MockRouter,
) -> None:
    scanner_mock.get("/health").mock(return_value=httpx.Response(200, json={"status": "ok"}))
    scanner_mock.get("/scans").mock(return_value=httpx.Response(404))
    resp = app_client.get("/scanner")
    assert resp.status_code == 200
    body = resp.text.lower()
    assert "deferred" in body or "placeholder" in body or "not implemented" in body


def test_scanner_view_with_catalog(
    app_client: TestClient,
    scanner_mock: respx.MockRouter,
) -> None:
    scanner_mock.get("/health").mock(return_value=httpx.Response(200, json={"status": "ok"}))
    scanner_mock.get("/scans").mock(
        return_value=httpx.Response(
            200,
            json={"deferred": False, "scans": [{"id": "iv_rank", "name": "IV rank"}]},
        ),
    )
    resp = app_client.get("/scanner")
    assert resp.status_code == 200


def test_scanner_view_unreachable_health(
    app_client: TestClient,
    scanner_mock: respx.MockRouter,
) -> None:
    scanner_mock.get("/health").mock(side_effect=httpx.ConnectError("scanner down"))
    scanner_mock.get("/scans").mock(side_effect=httpx.ConnectError("scanner down"))
    resp = app_client.get("/scanner")
    assert resp.status_code == 200
    # Page must still render with a deferred/placeholder block.
    assert "scanner" in resp.text.lower()


# ---------------------------------------------------------------------------
# /api/panels/{id} JSON proxy
# ---------------------------------------------------------------------------


def test_api_panel_proxy_success(
    app_client: TestClient,
    viz_mock: respx.MockRouter,
) -> None:
    viz_mock.get(PANEL_PATHS["M01"]).mock(return_value=httpx.Response(200, json=fx.m01("SPY")))
    resp = app_client.get("/api/panels/M01?ticker=SPY")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["panel"] == "M01"
    assert body["data"]["ticker"] == "SPY"


def test_api_panel_proxy_lowercase_id_is_normalized(
    app_client: TestClient,
    viz_mock: respx.MockRouter,
) -> None:
    viz_mock.get(PANEL_PATHS["M03"]).mock(return_value=httpx.Response(200, json=fx.m03("SPY")))
    resp = app_client.get("/api/panels/m03?ticker=SPY")
    assert resp.status_code == 200
    assert resp.json()["panel"] == "M03"


def test_api_panel_proxy_unknown_id_returns_404(app_client: TestClient) -> None:
    resp = app_client.get("/api/panels/M99")
    assert resp.status_code == 404
    body = resp.json()
    assert body["ok"] is False
    assert body["status"] == 404


def test_api_panel_proxy_upstream_error(
    app_client: TestClient,
    viz_mock: respx.MockRouter,
) -> None:
    viz_mock.get(PANEL_PATHS["M01"]).mock(return_value=httpx.Response(500, text="boom"))
    resp = app_client.get("/api/panels/M01?ticker=SPY")
    assert resp.status_code == 500
    body = resp.json()
    assert body["ok"] is False
    assert body["status"] == 500


def test_api_panel_proxy_transport_error(
    app_client: TestClient,
    viz_mock: respx.MockRouter,
) -> None:
    viz_mock.get(PANEL_PATHS["M01"]).mock(side_effect=httpx.ConnectError("network gone"))
    resp = app_client.get("/api/panels/M01?ticker=SPY")
    assert resp.status_code == 503
    body = resp.json()
    assert body["ok"] is False
    assert body["status"] == 503
