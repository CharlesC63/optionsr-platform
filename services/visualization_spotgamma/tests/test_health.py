"""Health + version endpoint tests for the visualization_spotgamma service."""

from __future__ import annotations

from fastapi.testclient import TestClient
from optionsr_service_visualization_spotgamma.main import app


def test_health_returns_ok() -> None:
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["service"] == "visualization_spotgamma"
    assert body["status"] == "ok"


def test_version_endpoint() -> None:
    with TestClient(app) as client:
        response = client.get("/version")
    assert response.status_code == 200
    assert response.json()["service"] == "visualization_spotgamma"
