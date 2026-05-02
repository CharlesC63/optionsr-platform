"""Auth dependency tests."""

import os
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from cockpit.auth import require_user
from cockpit.config import Settings, get_settings
from cockpit.main import create_app


@pytest.mark.asyncio
async def test_auth_disabled_returns_local_user() -> None:
    s = Settings(auth_disabled=True)
    from fastapi import Request

    scope = {"type": "http", "headers": []}
    req = Request(scope)
    user = await require_user(req, s)
    assert user["sub"] == "local-dev"


@pytest.mark.asyncio
async def test_missing_bearer_rejected() -> None:
    from fastapi import Request

    s = Settings(auth_disabled=False, cognito_user_pool_id="us-east-1_xxx")
    scope = {"type": "http", "headers": []}
    req = Request(scope)
    with pytest.raises(HTTPException) as excinfo:
        await require_user(req, s)
    assert excinfo.value.status_code == 401


def test_endpoints_reject_when_auth_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COCKPIT_AUTH_DISABLED", "false")
    monkeypatch.setenv("COCKPIT_COGNITO_USER_POOL_ID", "us-east-1_test")
    get_settings.cache_clear()
    try:
        client = TestClient(create_app())
        r = client.get("/api/positions")
        assert r.status_code == 401
    finally:
        monkeypatch.setenv("COCKPIT_AUTH_DISABLED", "true")
        monkeypatch.delenv("COCKPIT_COGNITO_USER_POOL_ID", raising=False)
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_verify_token_no_pool_configured() -> None:
    from cockpit.auth import verify_token

    s = Settings(auth_disabled=False, cognito_user_pool_id="")
    with pytest.raises(HTTPException) as excinfo:
        verify_token("dummy", s)
    assert excinfo.value.status_code == 500
