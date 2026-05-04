"""Unit tests for the visualization HTTP client."""

from __future__ import annotations

import httpx
import pytest
import respx
from cockpit_test_fixtures import m01, m11
from optionsr_service_cockpit_ui.cache import TTLCache
from optionsr_service_cockpit_ui.viz_client import PANEL_PATHS, PanelError, VizClient

VIZ_BASE = "http://viz.test"


pytestmark = pytest.mark.asyncio


@pytest.fixture
def client_with_mock():
    cache = TTLCache(ttl=5.0)
    inner = httpx.AsyncClient(base_url=VIZ_BASE, timeout=2.0)
    client = VizClient(base_url=VIZ_BASE, cache=cache, client=inner)
    with respx.mock(base_url=VIZ_BASE, assert_all_called=False) as router:
        yield client, router, cache


async def test_panel_paths_cover_m01_through_m13() -> None:
    expected = {f"M{i:02d}" for i in range(1, 14)}
    assert set(PANEL_PATHS.keys()) == expected
    for path in PANEL_PATHS.values():
        assert path.startswith("/panels/m")


async def test_fetch_panel_success(client_with_mock) -> None:
    client, router, _ = client_with_mock
    router.get("/panels/m01").mock(return_value=httpx.Response(200, json=m01("SPY")))
    result = await client.fetch_panel("M01", {"ticker": "SPY"})
    assert isinstance(result, dict)
    assert result["panel"] == "M01"
    assert result["ticker"] == "SPY"


async def test_fetch_panel_lowercase_id_works(client_with_mock) -> None:
    client, router, _ = client_with_mock
    router.get("/panels/m11").mock(return_value=httpx.Response(200, json=m11()))
    result = await client.fetch_panel("m11")
    assert isinstance(result, dict)
    assert result["panel"] == "M11"


async def test_fetch_panel_caches_repeat_calls(client_with_mock) -> None:
    client, router, cache = client_with_mock
    route = router.get("/panels/m01").mock(return_value=httpx.Response(200, json=m01()))
    await client.fetch_panel("M01", {"ticker": "SPY"})
    await client.fetch_panel("M01", {"ticker": "SPY"})
    await client.fetch_panel("M01", {"ticker": "SPY"})
    assert route.call_count == 1
    assert len(cache) == 1


async def test_fetch_panel_distinct_params_distinct_cache(client_with_mock) -> None:
    client, router, cache = client_with_mock
    route = router.get("/panels/m01").mock(return_value=httpx.Response(200, json=m01()))
    await client.fetch_panel("M01", {"ticker": "SPY"})
    await client.fetch_panel("M01", {"ticker": "QQQ"})
    assert route.call_count == 2
    assert len(cache) == 2


async def test_fetch_panel_unknown_id_returns_error() -> None:
    cache = TTLCache(ttl=5.0)
    client = VizClient(base_url=VIZ_BASE, cache=cache)
    result = await client.fetch_panel("M99")
    assert isinstance(result, PanelError)
    assert result.status == 404
    await client.aclose()


async def test_fetch_panel_upstream_500(client_with_mock) -> None:
    client, router, _ = client_with_mock
    router.get("/panels/m02").mock(return_value=httpx.Response(500, json={"detail": "boom"}))
    result = await client.fetch_panel("M02", {"ticker": "SPY"})
    assert isinstance(result, PanelError)
    assert result.status == 500


async def test_fetch_panel_transport_error(client_with_mock) -> None:
    client, router, _ = client_with_mock
    router.get("/panels/m03").mock(side_effect=httpx.ConnectError("kaboom"))
    result = await client.fetch_panel("M03", {"ticker": "SPY"})
    assert isinstance(result, PanelError)
    assert result.status == 503


async def test_fetch_panel_invalid_json(client_with_mock) -> None:
    client, router, _ = client_with_mock
    router.get("/panels/m04").mock(
        return_value=httpx.Response(
            200,
            content=b"not json",
            headers={"content-type": "application/json"},
        )
    )
    result = await client.fetch_panel("M04", {"ticker": "SPY"})
    assert isinstance(result, PanelError)
    assert result.status == 502


async def test_fetch_panel_non_object_payload(client_with_mock) -> None:
    client, router, _ = client_with_mock
    router.get("/panels/m05").mock(return_value=httpx.Response(200, json=[1, 2, 3]))
    result = await client.fetch_panel("M05", {"ticker": "SPY"})
    assert isinstance(result, PanelError)
    assert result.status == 502


async def test_health_success(client_with_mock) -> None:
    client, router, _ = client_with_mock
    router.get("/health").mock(
        return_value=httpx.Response(200, json={"service": "viz", "status": "ok"})
    )
    result = await client.health()
    assert isinstance(result, dict)
    assert result["status"] == "ok"


async def test_health_transport_error(client_with_mock) -> None:
    client, router, _ = client_with_mock
    router.get("/health").mock(side_effect=httpx.ConnectError("down"))
    result = await client.health()
    assert isinstance(result, PanelError)
    assert result.status == 503


async def test_health_status_error(client_with_mock) -> None:
    client, router, _ = client_with_mock
    router.get("/health").mock(return_value=httpx.Response(503, json={"detail": "x"}))
    result = await client.health()
    assert isinstance(result, PanelError)
    assert result.status == 503


async def test_health_invalid_json(client_with_mock) -> None:
    client, router, _ = client_with_mock
    router.get("/health").mock(
        return_value=httpx.Response(
            200,
            content=b"not json",
            headers={"content-type": "application/json"},
        )
    )
    result = await client.health()
    assert isinstance(result, PanelError)
    assert result.status == 502


async def test_health_non_object(client_with_mock) -> None:
    client, router, _ = client_with_mock
    router.get("/health").mock(return_value=httpx.Response(200, json="ok"))
    result = await client.health()
    assert isinstance(result, PanelError)
    assert result.status == 502


async def test_aclose_closes_owned_client() -> None:
    cache = TTLCache(ttl=5.0)
    client = VizClient(base_url=VIZ_BASE, cache=cache)
    await client.aclose()  # no error


async def test_aclose_does_not_close_borrowed_client() -> None:
    cache = TTLCache(ttl=5.0)
    inner = httpx.AsyncClient(base_url=VIZ_BASE)
    client = VizClient(base_url=VIZ_BASE, cache=cache, client=inner)
    await client.aclose()
    # If aclose closed the borrowed client, this would raise.
    assert not inner.is_closed
    await inner.aclose()


async def test_base_url_strips_trailing_slash() -> None:
    cache = TTLCache(ttl=5.0)
    client = VizClient(base_url="http://example.test/", cache=cache)
    assert client.base_url == "http://example.test"
    await client.aclose()
