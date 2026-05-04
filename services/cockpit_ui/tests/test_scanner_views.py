"""View-level tests for the M13b scanner go-live cockpit routes.

Three routes:

* ``GET /scanner`` — catalog grid (8 cards)
* ``GET /scanner/{id}`` — detail view (thesis + params form)
* ``POST /scanner/{id}/run`` — submit the form, render ranked rows
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from optionsr_service_cockpit_ui.scanner_client import ScannerClient

SCANNER_BASE = "http://scanner.test"


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


_SCANNER_IDS = (
    "dark_pool_concentration",
    "earnings_drift",
    "gex_compression",
    "iv_rank_high",
    "iv_rank_low",
    "regime_aligned",
    "term_structure_inversion",
    "unusual_flow",
)


def _catalog_response(ids: tuple[str, ...] = _SCANNER_IDS) -> dict[str, Any]:
    return {
        "service": "scanner_optionsr",
        "scanners": [
            {
                "id": sid,
                "title": f"{sid.replace('_', ' ').title()}",
                "thesis": f"Thesis text for {sid}.",
                "data_dependencies": [f"dep:{sid}"],
                "params": [
                    {
                        "name": "min_threshold",
                        "type": "float",
                        "default": 0.5,
                        "description": "Lower bound.",
                    },
                ],
            }
            for sid in ids
        ],
    }


def _scan_response(scanner_id: str = "iv_rank_high", n: int = 3) -> dict[str, Any]:
    return {
        "scanner_id": scanner_id,
        "title": "High IV Rank + Put Skew",
        "thesis": "Premium-selling regime per §5.8.",
        "generated_at": "2025-01-01T00:00:00Z",
        "rows": [
            {
                "rank": idx + 1,
                "ticker": ticker,
                "score": 0.9 - 0.1 * idx,
                "score_breakdown": {"iv_rank": 0.7, "put_skew": 0.2},
                "as_of_ts": "2025-01-01T00:00:00Z",
                "links": {"gex_panel": f"/panels/m01?ticker={ticker}"},
            }
            for idx, ticker in enumerate(["SPY", "QQQ", "IWM"][:n])
        ],
        "meta": {"row_count": n, "universe_size": 500},
    }


@pytest.fixture(autouse=True)
def _clear_scanner_cache(scanner_client: ScannerClient) -> None:
    scanner_client.invalidate_catalog_cache()


# ---------------------------------------------------------------------------
# /scanner — catalog
# ---------------------------------------------------------------------------


def test_scanner_view_renders_eight_scanner_cards(
    app_client: TestClient,
    scanner_mock: respx.MockRouter,
) -> None:
    scanner_mock.get("/health").mock(
        return_value=httpx.Response(200, json={"status": "ok", "scanners": 8}),
    )
    scanner_mock.get("/scanners").mock(
        return_value=httpx.Response(200, json=_catalog_response()),
    )
    resp = app_client.get("/scanner")
    assert resp.status_code == 200
    body = resp.text
    for sid in _SCANNER_IDS:
        assert sid in body, f"missing scanner id {sid} in catalog HTML"
    assert "8 scanners" in body or "scanners" in body.lower()


def test_scanner_view_friendly_fallback_on_upstream_error(
    app_client: TestClient,
    scanner_mock: respx.MockRouter,
) -> None:
    scanner_mock.get("/health").mock(side_effect=httpx.ConnectError("scanner down"))
    scanner_mock.get("/scanners").mock(side_effect=httpx.ConnectError("scanner down"))
    resp = app_client.get("/scanner")
    assert resp.status_code == 200
    body = resp.text.lower()
    assert "unavailable" in body or "scanner" in body
    assert "scanner-optionsr" in body


def test_scanner_view_caches_catalog_within_ttl(
    app_client: TestClient,
    scanner_mock: respx.MockRouter,
) -> None:
    scanner_mock.get("/health").mock(
        return_value=httpx.Response(200, json={"status": "ok"}),
    )
    catalog_route = scanner_mock.get("/scanners").mock(
        return_value=httpx.Response(200, json=_catalog_response()),
    )
    r1 = app_client.get("/scanner")
    r2 = app_client.get("/scanner")
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert catalog_route.call_count == 1


# ---------------------------------------------------------------------------
# /scanner/{id} — detail
# ---------------------------------------------------------------------------


def test_scanner_detail_renders_thesis_and_form(
    app_client: TestClient,
    scanner_mock: respx.MockRouter,
) -> None:
    scanner_mock.get("/health").mock(
        return_value=httpx.Response(200, json={"status": "ok"}),
    )
    scanner_mock.get("/scanners").mock(
        return_value=httpx.Response(200, json=_catalog_response()),
    )
    resp = app_client.get("/scanner/iv_rank_high")
    assert resp.status_code == 200
    body = resp.text
    assert "iv_rank_high" in body
    assert "Thesis text for iv_rank_high" in body
    assert 'name="min_threshold"' in body


def test_scanner_detail_unknown_id_404s(
    app_client: TestClient,
    scanner_mock: respx.MockRouter,
) -> None:
    scanner_mock.get("/health").mock(
        return_value=httpx.Response(200, json={"status": "ok"}),
    )
    scanner_mock.get("/scanners").mock(
        return_value=httpx.Response(200, json=_catalog_response()),
    )
    resp = app_client.get("/scanner/no_such_scanner")
    assert resp.status_code == 404


def test_scanner_detail_with_catalog_error_renders_friendly(
    app_client: TestClient,
    scanner_mock: respx.MockRouter,
) -> None:
    scanner_mock.get("/health").mock(side_effect=httpx.ConnectError("down"))
    scanner_mock.get("/scanners").mock(side_effect=httpx.ConnectError("down"))
    resp = app_client.get("/scanner/iv_rank_high")
    assert resp.status_code == 200
    assert "unavailable" in resp.text.lower()


# ---------------------------------------------------------------------------
# POST /scanner/{id}/run
# ---------------------------------------------------------------------------


def test_scanner_run_renders_ranked_rows(
    app_client: TestClient,
    scanner_mock: respx.MockRouter,
) -> None:
    scanner_mock.get("/health").mock(
        return_value=httpx.Response(200, json={"status": "ok"}),
    )
    scanner_mock.get("/scanners").mock(
        return_value=httpx.Response(200, json=_catalog_response()),
    )
    scanner_mock.get("/scanners/iv_rank_high").mock(
        return_value=httpx.Response(200, json=_scan_response("iv_rank_high", n=3)),
    )
    resp = app_client.post(
        "/scanner/iv_rank_high/run",
        data={"min_threshold": "0.6", "limit": "50"},
    )
    assert resp.status_code == 200
    body = resp.text
    for ticker in ("SPY", "QQQ", "IWM"):
        assert ticker in body
    assert "Top 3 ranked rows" in body or "ranked rows" in body
    assert resp.headers.get("Cache-Control") == "no-store"


def test_scanner_run_forwards_params(
    app_client: TestClient,
    scanner_mock: respx.MockRouter,
) -> None:
    captured: dict[str, str] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.update(dict(request.url.params))
        return httpx.Response(200, json=_scan_response("iv_rank_high", n=1))

    scanner_mock.get("/health").mock(
        return_value=httpx.Response(200, json={"status": "ok"}),
    )
    scanner_mock.get("/scanners").mock(
        return_value=httpx.Response(200, json=_catalog_response()),
    )
    scanner_mock.get("/scanners/iv_rank_high").mock(side_effect=_handler)
    resp = app_client.post(
        "/scanner/iv_rank_high/run",
        data={"min_threshold": "0.7", "limit": "5", "blank": ""},
    )
    assert resp.status_code == 200
    assert captured.get("min_threshold") == "0.7"
    assert captured.get("limit") == "5"
    assert "blank" not in captured


def test_scanner_run_upstream_error_renders_friendly(
    app_client: TestClient,
    scanner_mock: respx.MockRouter,
) -> None:
    scanner_mock.get("/health").mock(
        return_value=httpx.Response(200, json={"status": "ok"}),
    )
    scanner_mock.get("/scanners").mock(
        return_value=httpx.Response(200, json=_catalog_response()),
    )
    scanner_mock.get("/scanners/iv_rank_high").mock(
        return_value=httpx.Response(500, text="boom"),
    )
    resp = app_client.post(
        "/scanner/iv_rank_high/run",
        data={"min_threshold": "0.6"},
    )
    assert resp.status_code == 200
    body = resp.text.lower()
    assert "scanner-optionsr returned" in body or "error" in body


def test_scanner_run_unknown_scanner_404s(
    app_client: TestClient,
    scanner_mock: respx.MockRouter,
) -> None:
    scanner_mock.get("/health").mock(
        return_value=httpx.Response(200, json={"status": "ok"}),
    )
    scanner_mock.get("/scanners").mock(
        return_value=httpx.Response(200, json=_catalog_response()),
    )
    resp = app_client.post(
        "/scanner/nope/run",
        data={},
    )
    assert resp.status_code == 404


def test_scanner_run_renders_score_breakdown_and_links(
    app_client: TestClient,
    scanner_mock: respx.MockRouter,
) -> None:
    scanner_mock.get("/health").mock(
        return_value=httpx.Response(200, json={"status": "ok"}),
    )
    scanner_mock.get("/scanners").mock(
        return_value=httpx.Response(200, json=_catalog_response()),
    )
    scanner_mock.get("/scanners/iv_rank_high").mock(
        return_value=httpx.Response(200, json=_scan_response("iv_rank_high", n=1)),
    )
    resp = app_client.post(
        "/scanner/iv_rank_high/run",
        data={"min_threshold": "0.6"},
    )
    body = resp.text
    assert "iv_rank" in body
    assert "put_skew" in body
    assert "/panels/m01?ticker=SPY" in body
