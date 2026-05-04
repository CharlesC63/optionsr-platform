"""Service-local thin wrapper over :class:`UnusualWhalesClient`.

Lifecycle is managed by the FastAPI app (created on startup, closed on
shutdown). All routers depend on :func:`get_uw_client` rather than
constructing a client directly so the test harness can substitute a
fake instance via ``app.dependency_overrides``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from optionsr_data.adapters import UnusualWhalesClient

from optionsr_service_visualization_spotgamma.config import get_settings

if TYPE_CHECKING:
    from fastapi import FastAPI


def build_client() -> UnusualWhalesClient:
    """Build a fresh client from settings."""
    settings = get_settings()
    return UnusualWhalesClient(
        api_key=settings.uw_api_key or "test-key-no-network",
        base_url=settings.uw_base_url,
        timeout=settings.request_timeout_s,
    )


def attach_client(app: FastAPI) -> None:
    """Bind a client to ``app.state.uw_client`` if not already present."""
    if not hasattr(app.state, "uw_client") or app.state.uw_client is None:
        app.state.uw_client = build_client()


async def detach_client(app: FastAPI) -> None:
    """Close the bound client if any."""
    client = getattr(app.state, "uw_client", None)
    if client is not None:
        await client.aclose()
        app.state.uw_client = None
