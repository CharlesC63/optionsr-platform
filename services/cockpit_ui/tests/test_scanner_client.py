"""Unit tests for :class:`ScannerClient`.

The scanner is Phase-0 hello-world (only ``/health`` and ``/version``).
``fetch_catalog`` therefore folds every error path into a
``deferred=True`` envelope so the cockpit can render a placeholder
without bubbling 5xx into the operator UI.
"""

from __future__ import annotations

import httpx
import pytest
import respx
from optionsr_service_cockpit_ui.scanner_client import ScannerClient

SCANNER_BASE = "http://scanner.test"


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


def test_base_url_strips_trailing_slash() -> None:
    inner = httpx.AsyncClient(base_url=SCANNER_BASE, timeout=1.0)
    client = ScannerClient(base_url=f"{SCANNER_BASE}/", client=inner)
    assert client.base_url == SCANNER_BASE


# ---------------------------------------------------------------------------
# health()
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_health_success(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/health").mock(
            return_value=httpx.Response(200, json={"status": "ok"}),
        )
        body = await scanner_client.health()
    assert body == {"status": "ok"}


@pytest.mark.asyncio
async def test_health_transport_error_returns_none(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/health").mock(side_effect=httpx.ConnectError("boom"))
        body = await scanner_client.health()
    assert body is None


@pytest.mark.asyncio
async def test_health_status_error_returns_none(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/health").mock(return_value=httpx.Response(500, text="oops"))
        body = await scanner_client.health()
    assert body is None


@pytest.mark.asyncio
async def test_health_invalid_json_returns_none(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/health").mock(
            return_value=httpx.Response(
                200, content=b"not json", headers={"content-type": "application/json"}
            ),
        )
        body = await scanner_client.health()
    assert body is None


@pytest.mark.asyncio
async def test_health_non_object_returns_none(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/health").mock(return_value=httpx.Response(200, json=["not", "an", "object"]))
        body = await scanner_client.health()
    assert body is None


# ---------------------------------------------------------------------------
# fetch_catalog()
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_catalog_success(scanner_client: ScannerClient) -> None:
    payload = {"deferred": False, "scans": [{"id": "iv_rank", "name": "IV rank screen"}]}
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scans").mock(return_value=httpx.Response(200, json=payload))
        body = await scanner_client.fetch_catalog()
    assert body == payload


@pytest.mark.asyncio
async def test_fetch_catalog_404_marks_deferred(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scans").mock(return_value=httpx.Response(404, text="not found"))
        body = await scanner_client.fetch_catalog()
    assert body["deferred"] is True
    assert "not implemented" in body["reason"]


@pytest.mark.asyncio
async def test_fetch_catalog_transport_error_marks_deferred(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scans").mock(side_effect=httpx.ConnectError("dns down"))
        body = await scanner_client.fetch_catalog()
    assert body["deferred"] is True
    assert "not implemented" in body["reason"]


@pytest.mark.asyncio
async def test_fetch_catalog_5xx_marks_deferred(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scans").mock(return_value=httpx.Response(500))
        body = await scanner_client.fetch_catalog()
    assert body["deferred"] is True
    assert "500" in body["reason"]


@pytest.mark.asyncio
async def test_fetch_catalog_invalid_json_marks_deferred(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scans").mock(
            return_value=httpx.Response(
                200, content=b"::not json::", headers={"content-type": "application/json"}
            ),
        )
        body = await scanner_client.fetch_catalog()
    assert body["deferred"] is True
    assert "invalid JSON" in body["reason"]


@pytest.mark.asyncio
async def test_fetch_catalog_non_object_marks_deferred(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scans").mock(return_value=httpx.Response(200, json=[1, 2, 3]))
        body = await scanner_client.fetch_catalog()
    assert body["deferred"] is True
    assert "not an object" in body["reason"]


# ---------------------------------------------------------------------------
# aclose()
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_aclose_owned_client_closes_inner() -> None:
    client = ScannerClient(base_url=SCANNER_BASE, timeout=1.0)
    inner = client._client
    assert not inner.is_closed
    await client.aclose()
    assert inner.is_closed


@pytest.mark.asyncio
async def test_aclose_borrowed_client_does_not_close_inner() -> None:
    inner = httpx.AsyncClient(base_url=SCANNER_BASE, timeout=1.0)
    client = ScannerClient(base_url=SCANNER_BASE, client=inner)
    await client.aclose()
    assert not inner.is_closed
    await inner.aclose()
