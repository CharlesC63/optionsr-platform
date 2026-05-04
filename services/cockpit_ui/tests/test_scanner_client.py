"""Unit tests for :class:`ScannerClient` (M13b live consumption).

The Scanner-OptionsR catalog endpoint shipped in M13b. The client now
returns the JSON envelope on success or a :class:`ScannerClientError`
sentinel on failure. ``fetch_catalog`` is wrapped in a 5s TTL cache;
``run_scanner`` is never cached.
"""

from __future__ import annotations

import httpx
import pytest
import respx
from optionsr_service_cockpit_ui.scanner_client import (
    ScannerClient,
    ScannerClientError,
)

SCANNER_BASE = "http://scanner.test"


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


def test_base_url_strips_trailing_slash() -> None:
    inner = httpx.AsyncClient(base_url=SCANNER_BASE, timeout=1.0)
    client = ScannerClient(base_url=f"{SCANNER_BASE}/", client=inner)
    assert client.base_url == SCANNER_BASE
    assert client.catalog_ttl_s == 5.0


def test_negative_catalog_ttl_rejected() -> None:
    with pytest.raises(ValueError):
        ScannerClient(base_url=SCANNER_BASE, catalog_ttl_s=-1.0)


# ---------------------------------------------------------------------------
# health()
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_health_success(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/health").mock(
            return_value=httpx.Response(200, json={"status": "ok", "scanners": 8}),
        )
        body = await scanner_client.health()
    assert body == {"status": "ok", "scanners": 8}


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
        router.get("/health").mock(return_value=httpx.Response(200, json=["x"]))
        body = await scanner_client.health()
    assert body is None


# ---------------------------------------------------------------------------
# fetch_catalog()
# ---------------------------------------------------------------------------


_CATALOG_PAYLOAD = {
    "service": "scanner_optionsr",
    "scanners": [
        {
            "id": "iv_rank_high",
            "title": "High IV Rank + Put Skew",
            "thesis": "Premium-selling regime per §5.8.",
            "data_dependencies": ["UW /api/stock/{ticker}/interpolated-iv"],
            "params": [
                {
                    "name": "min_iv_rank",
                    "type": "float",
                    "default": 0.5,
                    "description": "Floor on iv_rank.",
                },
            ],
        },
        {
            "id": "gex_compression",
            "title": "GEX compression",
            "thesis": "Pinning regime.",
            "data_dependencies": [],
            "params": [],
        },
    ],
}


@pytest.mark.asyncio
async def test_fetch_catalog_success(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scanners").mock(return_value=httpx.Response(200, json=_CATALOG_PAYLOAD))
        body = await scanner_client.fetch_catalog()
    assert isinstance(body, dict)
    assert body == _CATALOG_PAYLOAD


@pytest.mark.asyncio
async def test_fetch_catalog_caches_within_ttl(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        route = router.get("/scanners").mock(
            return_value=httpx.Response(200, json=_CATALOG_PAYLOAD),
        )
        first = await scanner_client.fetch_catalog()
        second = await scanner_client.fetch_catalog()
        assert first == second
        assert route.call_count == 1


@pytest.mark.asyncio
async def test_fetch_catalog_invalidate_refetches(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        route = router.get("/scanners").mock(
            return_value=httpx.Response(200, json=_CATALOG_PAYLOAD),
        )
        await scanner_client.fetch_catalog()
        scanner_client.invalidate_catalog_cache()
        await scanner_client.fetch_catalog()
        assert route.call_count == 2


@pytest.mark.asyncio
async def test_fetch_catalog_404_returns_error(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scanners").mock(return_value=httpx.Response(404, text="not found"))
        body = await scanner_client.fetch_catalog()
    assert isinstance(body, ScannerClientError)
    assert body.status == 404


@pytest.mark.asyncio
async def test_fetch_catalog_transport_error_returns_error(
    scanner_client: ScannerClient,
) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scanners").mock(side_effect=httpx.ConnectError("dns down"))
        body = await scanner_client.fetch_catalog()
    assert isinstance(body, ScannerClientError)
    assert body.status == 599


@pytest.mark.asyncio
async def test_fetch_catalog_5xx_returns_error(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scanners").mock(return_value=httpx.Response(500, text="boom"))
        body = await scanner_client.fetch_catalog()
    assert isinstance(body, ScannerClientError)
    assert body.status == 500


@pytest.mark.asyncio
async def test_fetch_catalog_invalid_json_returns_error(
    scanner_client: ScannerClient,
) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scanners").mock(
            return_value=httpx.Response(
                200, content=b"::not json::", headers={"content-type": "application/json"}
            ),
        )
        body = await scanner_client.fetch_catalog()
    assert isinstance(body, ScannerClientError)
    assert body.status == 502
    assert "invalid JSON" in body.detail


@pytest.mark.asyncio
async def test_fetch_catalog_non_object_returns_error(
    scanner_client: ScannerClient,
) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scanners").mock(return_value=httpx.Response(200, json=[1, 2, 3]))
        body = await scanner_client.fetch_catalog()
    assert isinstance(body, ScannerClientError)
    assert body.status == 502


@pytest.mark.asyncio
async def test_fetch_catalog_error_does_not_poison_cache(
    scanner_client: ScannerClient,
) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        bad = router.get("/scanners").mock(return_value=httpx.Response(500))
        first = await scanner_client.fetch_catalog()
        assert isinstance(first, ScannerClientError)
        bad.mock(return_value=httpx.Response(200, json=_CATALOG_PAYLOAD))
        second = await scanner_client.fetch_catalog()
    assert isinstance(second, dict)


@pytest.mark.asyncio
async def test_fetch_catalog_zero_ttl_disables_cache() -> None:
    inner = httpx.AsyncClient(base_url=SCANNER_BASE, timeout=1.0)
    client = ScannerClient(base_url=SCANNER_BASE, client=inner, catalog_ttl_s=0.0)
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        route = router.get("/scanners").mock(
            return_value=httpx.Response(200, json=_CATALOG_PAYLOAD),
        )
        await client.fetch_catalog()
        await client.fetch_catalog()
    assert route.call_count == 2
    await inner.aclose()


# ---------------------------------------------------------------------------
# run_scanner()
# ---------------------------------------------------------------------------


_SCAN_PAYLOAD = {
    "scanner_id": "iv_rank_high",
    "title": "High IV Rank + Put Skew",
    "thesis": "Premium-selling regime per §5.8.",
    "generated_at": "2025-01-01T00:00:00Z",
    "rows": [
        {
            "rank": 1,
            "ticker": "SPY",
            "score": 0.82,
            "score_breakdown": {"iv_rank": 0.7, "put_skew": 0.3},
            "as_of_ts": "2025-01-01T00:00:00Z",
            "links": {"gex_panel": "/panels/m01?ticker=SPY"},
        },
    ],
    "meta": {"row_count": 1, "universe_size": 500},
}


@pytest.mark.asyncio
async def test_run_scanner_success(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scanners/iv_rank_high").mock(
            return_value=httpx.Response(200, json=_SCAN_PAYLOAD),
        )
        body = await scanner_client.run_scanner(
            "iv_rank_high", {"min_iv_rank": "0.6", "limit": "10"}
        )
    assert isinstance(body, dict)
    assert body["scanner_id"] == "iv_rank_high"
    assert len(body["rows"]) == 1


@pytest.mark.asyncio
async def test_run_scanner_strips_blank_params(scanner_client: ScannerClient) -> None:
    captured: dict[str, str] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.update(dict(request.url.params))
        return httpx.Response(200, json=_SCAN_PAYLOAD)

    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scanners/iv_rank_high").mock(side_effect=_handler)
        await scanner_client.run_scanner(
            "iv_rank_high",
            {"min_iv_rank": "0.6", "blank": "", "none_val": None, "spaces": "   "},
        )
    assert captured == {"min_iv_rank": "0.6"}


@pytest.mark.asyncio
async def test_run_scanner_404_returns_error(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scanners/nope").mock(return_value=httpx.Response(404, text="missing"))
        body = await scanner_client.run_scanner("nope")
    assert isinstance(body, ScannerClientError)
    assert body.status == 404


@pytest.mark.asyncio
async def test_run_scanner_transport_error_returns_error(
    scanner_client: ScannerClient,
) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scanners/x").mock(side_effect=httpx.ConnectError("down"))
        body = await scanner_client.run_scanner("x")
    assert isinstance(body, ScannerClientError)
    assert body.status == 599


@pytest.mark.asyncio
async def test_run_scanner_5xx_returns_error(scanner_client: ScannerClient) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scanners/x").mock(return_value=httpx.Response(500, text="boom"))
        body = await scanner_client.run_scanner("x")
    assert isinstance(body, ScannerClientError)
    assert body.status == 500


@pytest.mark.asyncio
async def test_run_scanner_invalid_json_returns_error(
    scanner_client: ScannerClient,
) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scanners/x").mock(
            return_value=httpx.Response(
                200, content=b"::nope::", headers={"content-type": "application/json"}
            ),
        )
        body = await scanner_client.run_scanner("x")
    assert isinstance(body, ScannerClientError)
    assert body.status == 502


@pytest.mark.asyncio
async def test_run_scanner_non_object_returns_error(
    scanner_client: ScannerClient,
) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        router.get("/scanners/x").mock(return_value=httpx.Response(200, json=[1, 2]))
        body = await scanner_client.run_scanner("x")
    assert isinstance(body, ScannerClientError)
    assert body.status == 502


@pytest.mark.asyncio
async def test_run_scanner_no_cache_repeats_request(
    scanner_client: ScannerClient,
) -> None:
    with respx.mock(base_url=SCANNER_BASE, assert_all_called=False) as router:
        route = router.get("/scanners/iv_rank_high").mock(
            return_value=httpx.Response(200, json=_SCAN_PAYLOAD),
        )
        await scanner_client.run_scanner("iv_rank_high")
        await scanner_client.run_scanner("iv_rank_high")
    assert route.call_count == 2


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


# ---------------------------------------------------------------------------
# Compatibility shim
# ---------------------------------------------------------------------------


def test_top_level_import_re_exports_class() -> None:
    """``optionsr_service_cockpit_ui.scanner_client`` must keep working."""
    from optionsr_service_cockpit_ui import scanner_client as shim

    assert shim.ScannerClient is ScannerClient
    assert shim.ScannerClientError is ScannerClientError
