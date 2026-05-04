"""Secret material loaders for the M10 pull.

ThetaData credentials are stored as a JSON-encoded blob in AWS Secrets
Manager (one secret rather than two so it can be rotated atomically). The
Massive API key is local-developer-only and read from an env var so we do
not pay the round-trip on every CLI invocation.

No secret value ever appears in logs. Callers receive a ``ThetaCredentials``
dataclass and pass it through to ``thetadata_client``.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import lru_cache

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from .config import (
    AWS_PROFILE,
    AWS_REGION,
    MASSIVE_API_KEY_ENV,
    SECRET_THETADATA,
)
from ._logging import get_logger

log = get_logger(__name__)


class SecretError(RuntimeError):
    """Raised when a secret cannot be located or parsed."""


@dataclass(frozen=True)
class ThetaCredentials:
    username: str
    password: str

    def __repr__(self) -> str:  # pragma: no cover - guard against accidental log
        return "ThetaCredentials(username=***, password=***)"


def _secrets_client(profile: str = AWS_PROFILE, region: str = AWS_REGION) -> object:
    """Build a boto3 SecretsManager client. Profile is honoured if set."""
    session = (
        boto3.Session(profile_name=profile, region_name=region)
        if profile
        else boto3.Session(region_name=region)
    )
    return session.client("secretsmanager")


@lru_cache(maxsize=1)
def get_thetadata_credentials() -> ThetaCredentials:
    """Fetch + parse the ThetaData secret. Cached for the process lifetime."""
    client = _secrets_client()
    try:
        resp = client.get_secret_value(SecretId=SECRET_THETADATA)
    except (BotoCoreError, ClientError) as e:
        raise SecretError(f"failed to read {SECRET_THETADATA}: {e!s}") from e

    raw = resp.get("SecretString")
    if not raw:
        raise SecretError(f"{SECRET_THETADATA} has no SecretString")

    return _parse_thetadata_payload(raw)


def _parse_thetadata_payload(raw: str) -> ThetaCredentials:
    """Parse the JSON-encoded ThetaData secret into a typed dataclass."""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as e:
        raise SecretError(f"thetadata secret is not valid JSON: {e!s}") from e

    if not isinstance(payload, dict):
        raise SecretError("thetadata secret payload is not an object")

    username = payload.get("username")
    password = payload.get("password")
    if not isinstance(username, str) or not isinstance(password, str):
        raise SecretError("thetadata secret missing 'username'/'password' string fields")
    if not username or not password:
        raise SecretError("thetadata secret has empty username or password")

    log.info("thetadata credentials loaded", extra={"ctx": {"source": SECRET_THETADATA}})
    return ThetaCredentials(username=username, password=password)


def get_massive_api_key() -> str:
    """Return the Massive API key from the environment.

    We deliberately do not stash this in Secrets Manager — Massive API usage
    is operator-driven and the key only ever exists on a dev workstation.
    """
    val = os.environ.get(MASSIVE_API_KEY_ENV, "").strip()
    if not val:
        raise SecretError(
            f"env var {MASSIVE_API_KEY_ENV} is not set; "
            f"see scripts/m10_bulk_pull/config.example.env"
        )
    return val


__all__ = [
    "SecretError",
    "ThetaCredentials",
    "get_massive_api_key",
    "get_thetadata_credentials",
]
