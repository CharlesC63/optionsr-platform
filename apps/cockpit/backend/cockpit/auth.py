"""Cognito JWT verification dependency."""

from functools import lru_cache
from typing import Any

import httpx
from fastapi import Depends, HTTPException, Request, status
from jose import jwt
from jose.exceptions import JWTError

from cockpit.config import Settings, get_settings


@lru_cache(maxsize=4)
def _jwks_for(pool_id: str, region: str) -> dict[str, Any]:
    url = f"https://cognito-idp.{region}.amazonaws.com/{pool_id}/.well-known/jwks.json"
    resp = httpx.get(url, timeout=5.0)
    resp.raise_for_status()
    return resp.json()


def verify_token(token: str, settings: Settings) -> dict[str, Any]:
    if not settings.cognito_user_pool_id:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "auth not configured")
    jwks = _jwks_for(settings.cognito_user_pool_id, settings.cognito_region)
    try:
        unverified = jwt.get_unverified_header(token)
        key = next((k for k in jwks["keys"] if k["kid"] == unverified["kid"]), None)
        if key is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "unknown signing key")
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=settings.cognito_app_client_id or None,
            options={"verify_aud": bool(settings.cognito_app_client_id)},
        )
    except JWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, f"invalid token: {exc}") from exc
    return claims


async def require_user(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    if settings.auth_disabled:
        return {"sub": "local-dev", "username": "local"}
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
    return verify_token(auth.split(" ", 1)[1], settings)
