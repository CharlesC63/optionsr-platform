"""Health + version endpoint tests for the hypothesis agent."""

from __future__ import annotations

from fastapi.testclient import TestClient
from optionsr_agent_hypothesis.main import app


def test_health_returns_ok() -> None:
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["agent"] == "hypothesis"
    assert body["status"] == "ok"
    assert "version" in body


def test_version_endpoint() -> None:
    with TestClient(app) as client:
        response = client.get("/version")
    assert response.status_code == 200
    assert response.json()["agent"] == "hypothesis"
