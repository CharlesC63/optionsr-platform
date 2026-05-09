"""Health + version endpoint tests for the scanner_optionsr service."""

from __future__ import annotations

from fastapi.testclient import TestClient
from optionsr_service_scanner_optionsr.main import app


def test_health_returns_ok() -> None:
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["service"] == "scanner_optionsr"
    assert body["status"] == "ok"


def test_version_endpoint() -> None:
    with TestClient(app) as client:
        response = client.get("/version")
    assert response.status_code == 200
    assert response.json()["service"] == "scanner_optionsr"


def test_cockpit_returns_html_placeholder() -> None:
    with TestClient(app) as client:
        response = client.get("/cockpit")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "Coming in Phase 4" in response.text
