"""Shared fixtures for visualization_spotgamma tests.

Every fixture wires the FastAPI app to a UW client backed by an
``httpx.MockTransport`` so no test ever touches the real network.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import cast

import httpx
import pytest
from fastapi.testclient import TestClient
from optionsr_data.adapters import UnusualWhalesClient
from optionsr_service_visualization_spotgamma.dependencies import get_uw_client
from optionsr_service_visualization_spotgamma.main import app


def make_client(handler: Callable[[httpx.Request], httpx.Response]) -> UnusualWhalesClient:
    """Build a :class:`UnusualWhalesClient` whose HTTP layer is a mock."""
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


@pytest.fixture
def make_uw_client() -> Callable[[Callable[[httpx.Request], httpx.Response]], UnusualWhalesClient]:
    """Factory returning configured UW clients."""
    return make_client


@pytest.fixture
def app_client_factory() -> Iterator[
    Callable[[Callable[[httpx.Request], httpx.Response]], TestClient]
]:
    """Factory that builds a configured FastAPI ``TestClient``.

    The factory installs a dependency override that returns a UW client
    backed by the supplied request handler. Cleanup runs after the test.
    """
    created: list[TestClient] = []

    def _factory(handler: Callable[[httpx.Request], httpx.Response]) -> TestClient:
        client = make_client(handler)
        app.dependency_overrides[get_uw_client] = lambda: client
        tc = TestClient(app)
        created.append(tc)
        return tc

    yield cast(Callable[[Callable[[httpx.Request], httpx.Response]], TestClient], _factory)

    for tc in created:
        tc.close()
    app.dependency_overrides.clear()
