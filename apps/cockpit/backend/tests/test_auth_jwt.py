"""Tests for the Cognito JWT verification path with mocked JWKS."""

from unittest.mock import patch

import pytest
from fastapi import HTTPException

from cockpit.auth import _jwks_for, verify_token
from cockpit.config import Settings


def test_verify_token_unknown_kid() -> None:
    s = Settings(cognito_user_pool_id="us-east-1_test", cognito_region="us-east-1")
    fake_jwks = {"keys": [{"kid": "other"}]}
    fake_header = {"kid": "missing"}

    with patch("cockpit.auth._jwks_for", return_value=fake_jwks), patch(
        "cockpit.auth.jwt.get_unverified_header", return_value=fake_header
    ), pytest.raises(HTTPException) as excinfo:
        verify_token("dummy.token.value", s)
    assert excinfo.value.status_code == 401


def test_verify_token_decode_error() -> None:
    from jose.exceptions import JWTError

    s = Settings(cognito_user_pool_id="us-east-1_test")
    fake_jwks = {"keys": [{"kid": "k1"}]}
    fake_header = {"kid": "k1"}
    with patch("cockpit.auth._jwks_for", return_value=fake_jwks), patch(
        "cockpit.auth.jwt.get_unverified_header", return_value=fake_header
    ), patch("cockpit.auth.jwt.decode", side_effect=JWTError("bad sig")), pytest.raises(
        HTTPException
    ) as excinfo:
        verify_token("dummy.token", s)
    assert excinfo.value.status_code == 401
    assert "invalid token" in excinfo.value.detail


def test_verify_token_success() -> None:
    s = Settings(
        cognito_user_pool_id="us-east-1_test",
        cognito_app_client_id="abc",
    )
    fake_jwks = {"keys": [{"kid": "k1"}]}
    with patch("cockpit.auth._jwks_for", return_value=fake_jwks), patch(
        "cockpit.auth.jwt.get_unverified_header", return_value={"kid": "k1"}
    ), patch("cockpit.auth.jwt.decode", return_value={"sub": "user1"}):
        claims = verify_token("dummy.token", s)
        assert claims == {"sub": "user1"}


def test_jwks_fetch() -> None:
    """Smoke test the JWKS fetch helper — mock httpx.get."""
    _jwks_for.cache_clear()
    with patch("cockpit.auth.httpx.get") as mock_get:
        mock_get.return_value.json.return_value = {"keys": []}
        mock_get.return_value.raise_for_status = lambda: None
        out = _jwks_for("pool", "us-east-1")
        assert out == {"keys": []}
    _jwks_for.cache_clear()
