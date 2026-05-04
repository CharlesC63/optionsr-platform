"""Health, version, and panel-catalog tests for the FastAPI app."""

from __future__ import annotations

import httpx
from fastapi.testclient import TestClient
from optionsr_service_visualization_spotgamma.main import app


def _empty_handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
    return httpx.Response(200, json={"data": []})


def test_health_returns_ok(app_client_factory) -> None:
    client = app_client_factory(_empty_handler)
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["service"] == "visualization_spotgamma"
    assert body["status"] == "ok"
    assert body["panels"] == 13


def test_version_endpoint(app_client_factory) -> None:
    client = app_client_factory(_empty_handler)
    response = client.get("/version")
    assert response.status_code == 200
    assert response.json()["service"] == "visualization_spotgamma"


def test_lifespan_attaches_default_uw_client(monkeypatch) -> None:
    """The lifespan must build a UW client when the app starts cold."""
    monkeypatch.setenv("UW_API_KEY", "lifespan-key")
    # Reset cached state so the lifespan rebuilds.
    app.state.uw_client = None
    app.dependency_overrides.clear()
    with TestClient(app) as tc:
        response = tc.get("/health")
        assert response.status_code == 200
        assert app.state.uw_client is not None


def test_panels_catalog_lists_thirteen_panels(app_client_factory) -> None:
    client = app_client_factory(_empty_handler)
    response = client.get("/panels")
    assert response.status_code == 200
    catalog = response.json()["panels"]
    panels = {row["panel"] for row in catalog}
    expected = {f"M{i:02d}" for i in range(1, 14)}
    assert panels == expected
