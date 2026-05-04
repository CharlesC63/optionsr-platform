"""App-level data client lifecycle helpers.

Both clients hang off ``app.state``; routers depend on
:func:`get_uw_client` / :func:`get_benzinga_client` so test harnesses
can substitute fakes via ``app.dependency_overrides``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from optionsr_data.adapters import UnusualWhalesClient

from optionsr_service_scanner_optionsr.config import get_settings
from optionsr_service_scanner_optionsr.data.massive_benzinga import (
    MassiveBenzingaClient,
)

if TYPE_CHECKING:
    from fastapi import FastAPI


def build_uw_client() -> UnusualWhalesClient:
    """Build a fresh UW client from settings."""
    settings = get_settings()
    return UnusualWhalesClient(
        api_key=settings.uw_api_key or "test-key-no-network",
        base_url=settings.uw_base_url,
        timeout=settings.request_timeout_s,
    )


def build_benzinga_client() -> MassiveBenzingaClient:
    """Build a fresh Massive/Benzinga client from settings."""
    settings = get_settings()
    return MassiveBenzingaClient(
        api_key=settings.massive_api_key or "test-key-no-network",
        base_url=settings.massive_base_url,
        timeout=settings.request_timeout_s,
    )


def attach_clients(app: FastAPI) -> None:
    """Bind UW + Benzinga clients to ``app.state`` if not already present."""
    if not hasattr(app.state, "uw_client") or app.state.uw_client is None:
        app.state.uw_client = build_uw_client()
    if not hasattr(app.state, "benzinga_client") or app.state.benzinga_client is None:
        app.state.benzinga_client = build_benzinga_client()


async def detach_clients(app: FastAPI) -> None:
    """Close any bound clients."""
    uw = getattr(app.state, "uw_client", None)
    if uw is not None:
        await uw.aclose()
        app.state.uw_client = None
    bz = getattr(app.state, "benzinga_client", None)
    if bz is not None:
        await bz.aclose()
        app.state.benzinga_client = None
