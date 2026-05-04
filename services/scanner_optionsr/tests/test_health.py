"""Health + version + basic endpoint tests."""

from __future__ import annotations


def test_health_returns_ok(app_client_factory, empty_handler) -> None:
    client = app_client_factory(empty_handler, empty_handler)
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["service"] == "scanner_optionsr"
    assert body["status"] == "ok"
    assert body["scanners"] >= 8


def test_version_endpoint(app_client_factory, empty_handler) -> None:
    client = app_client_factory(empty_handler, empty_handler)
    response = client.get("/version")
    assert response.status_code == 200
    assert response.json()["service"] == "scanner_optionsr"


def test_cockpit_returns_html_placeholder(app_client_factory, empty_handler) -> None:
    client = app_client_factory(empty_handler, empty_handler)
    response = client.get("/cockpit")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "Scanner-OptionsR" in response.text


def test_app_lifespan_attaches_and_detaches_clients() -> None:
    """Boot the app through its lifespan to exercise startup/shutdown paths."""
    from fastapi.testclient import TestClient
    from optionsr_service_scanner_optionsr.main import app

    with TestClient(app) as tc:
        # During the context, lifespan has run -> clients are attached.
        assert app.state.uw_client is not None
        assert app.state.benzinga_client is not None
        # /health still answers without dependency overrides.
        assert tc.get("/health").status_code == 200
    # On exit, detach has run.
    assert app.state.uw_client is None
    assert app.state.benzinga_client is None
