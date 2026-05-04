"""Shared fixtures + helpers for scanner_optionsr tests.

Wires the FastAPI app to UW + Benzinga clients backed by
``httpx.MockTransport`` so no test ever touches the real network.
``OPTIONSR_RUN_MODE=backtest`` keeps the parity gate happy.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any, cast

import httpx
import pytest
from fastapi.testclient import TestClient
from optionsr_data.adapters import UnusualWhalesClient
from optionsr_service_scanner_optionsr.data.massive_benzinga import (
    MassiveBenzingaClient,
)
from optionsr_service_scanner_optionsr.dependencies import (
    get_benzinga_client,
    get_uw_client,
)
from optionsr_service_scanner_optionsr.main import app


@pytest.fixture(autouse=True)
def _backtest_mode_for_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPTIONSR_RUN_MODE", "backtest")


def _make_uw_client(handler: Callable[[httpx.Request], httpx.Response]) -> UnusualWhalesClient:
    transport = httpx.MockTransport(handler)
    inner = httpx.AsyncClient(
        base_url=UnusualWhalesClient.DEFAULT_BASE_URL,
        transport=transport,
        headers={
            "Authorization": "Bearer test-token",
            "UW-CLIENT-API-ID": UnusualWhalesClient.CLIENT_ID,
            "Accept": "application/json",
        },
    )
    return UnusualWhalesClient(api_key="test-token", client=inner)


def _make_benzinga_client(
    handler: Callable[[httpx.Request], httpx.Response],
) -> MassiveBenzingaClient:
    transport = httpx.MockTransport(handler)
    inner = httpx.AsyncClient(
        base_url=MassiveBenzingaClient.DEFAULT_BASE_URL,
        transport=transport,
        headers={"Authorization": "Bearer test-token", "Accept": "application/json"},
    )
    return MassiveBenzingaClient(api_key="test-token", client=inner)


ClientFactory = Callable[
    [
        Callable[[httpx.Request], httpx.Response],
        Callable[[httpx.Request], httpx.Response],
    ],
    TestClient,
]


@pytest.fixture
def app_client_factory() -> Iterator[ClientFactory]:
    """Build a configured FastAPI ``TestClient``.

    Pass two handlers — one for UW, one for Benzinga.
    """
    created: list[TestClient] = []

    def _factory(
        uw_handler: Callable[[httpx.Request], httpx.Response],
        bz_handler: Callable[[httpx.Request], httpx.Response],
    ) -> TestClient:
        uw = _make_uw_client(uw_handler)
        bz = _make_benzinga_client(bz_handler)
        app.dependency_overrides[get_uw_client] = lambda: uw
        app.dependency_overrides[get_benzinga_client] = lambda: bz
        tc = TestClient(app)
        created.append(tc)
        return tc

    yield cast(ClientFactory, _factory)

    for tc in created:
        tc.close()
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# Plain helpers shared across test modules. They live here (and not in a
# separate file) because pytest's ``--import-mode=importlib`` does not
# treat the tests directory as a package.
# ---------------------------------------------------------------------------


def _json_response(data: Any, status: int = 200) -> httpx.Response:
    """Wrap ``data`` in the UW envelope shape ``{"data": ...}``."""
    return httpx.Response(status, json={"data": data})


def _empty_handler(_: httpx.Request) -> httpx.Response:
    """Default no-op upstream handler."""
    return httpx.Response(200, json={"data": []})


def _by_path(routes: dict[str, Any]) -> Callable[[httpx.Request], httpx.Response]:
    """Dispatch on exact path or prefix; unknown paths -> 404."""

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path in routes:
            entry = routes[path]
            return entry(request) if callable(entry) else entry
        for prefix, entry in routes.items():
            if path.startswith(prefix):
                return entry(request) if callable(entry) else entry
        return httpx.Response(404, json={"data": []})

    return _handler


@pytest.fixture
def json_response() -> Callable[..., httpx.Response]:
    return _json_response


@pytest.fixture
def empty_handler() -> Callable[[httpx.Request], httpx.Response]:
    return _empty_handler


@pytest.fixture
def by_path() -> Callable[[dict[str, Any]], Callable[[httpx.Request], httpx.Response]]:
    return _by_path
