"""Unit tests for secret loaders.

We never hit AWS — boto3 is mocked at the client layer.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from scripts.m10_bulk_pull import secrets as sec_mod
from scripts.m10_bulk_pull.secrets import (
    SecretError,
    ThetaCredentials,
    _parse_thetadata_payload,
    get_massive_api_key,
)


def test_parse_thetadata_payload_ok() -> None:
    raw = json.dumps({"username": "alice", "password": "s3kret"})
    creds = _parse_thetadata_payload(raw)
    assert creds == ThetaCredentials(username="alice", password="s3kret")


def test_parse_thetadata_payload_repr_redacted() -> None:
    creds = _parse_thetadata_payload(
        json.dumps({"username": "alice42", "password": "hunter2"})
    )
    rendered = repr(creds)
    assert "alice42" not in rendered
    assert "hunter2" not in rendered
    assert rendered.count("***") == 2


def test_parse_thetadata_payload_invalid_json() -> None:
    with pytest.raises(SecretError, match="not valid JSON"):
        _parse_thetadata_payload("not json")


def test_parse_thetadata_payload_missing_fields() -> None:
    with pytest.raises(SecretError, match="missing"):
        _parse_thetadata_payload(json.dumps({"username": "u"}))


def test_parse_thetadata_payload_empty_fields() -> None:
    with pytest.raises(SecretError, match="empty"):
        _parse_thetadata_payload(json.dumps({"username": "u", "password": ""}))


def test_parse_thetadata_payload_non_object() -> None:
    with pytest.raises(SecretError, match="not an object"):
        _parse_thetadata_payload(json.dumps(["not", "an", "object"]))


def test_get_massive_api_key_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MASSIVE_API_KEY", raising=False)
    with pytest.raises(SecretError, match="MASSIVE_API_KEY"):
        get_massive_api_key()


def test_get_massive_api_key_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MASSIVE_API_KEY", "abc-123")
    assert get_massive_api_key() == "abc-123"


def test_get_thetadata_credentials_uses_secrets_manager() -> None:
    """boto3 path: secrets manager returns JSON SecretString, parsed correctly."""
    sec_mod.get_thetadata_credentials.cache_clear()  # type: ignore[attr-defined]

    fake_client = MagicMock()
    fake_client.get_secret_value.return_value = {
        "SecretString": json.dumps({"username": "u1", "password": "p1"})
    }

    with patch.object(sec_mod, "_secrets_client", return_value=fake_client):
        creds = sec_mod.get_thetadata_credentials()
        assert creds.username == "u1"
        assert creds.password == "p1"
    sec_mod.get_thetadata_credentials.cache_clear()  # type: ignore[attr-defined]


def test_get_thetadata_credentials_missing_string() -> None:
    sec_mod.get_thetadata_credentials.cache_clear()  # type: ignore[attr-defined]

    fake_client = MagicMock()
    fake_client.get_secret_value.return_value = {}

    with patch.object(sec_mod, "_secrets_client", return_value=fake_client):
        with pytest.raises(SecretError, match="no SecretString"):
            sec_mod.get_thetadata_credentials()
    sec_mod.get_thetadata_credentials.cache_clear()  # type: ignore[attr-defined]
