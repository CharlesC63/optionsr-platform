"""FastAPI dependencies — kept in their own module so test overrides are simple."""

from __future__ import annotations

from fastapi import Request
from optionsr_data.adapters import UnusualWhalesClient

from optionsr_service_scanner_optionsr.data.massive_benzinga import (
    MassiveBenzingaClient,
)


def get_uw_client(request: Request) -> UnusualWhalesClient:
    """Return the UW client bound to ``app.state``."""
    client: UnusualWhalesClient | None = getattr(request.app.state, "uw_client", None)
    if client is None:  # pragma: no cover — guarded by lifespan
        raise RuntimeError("UW client is not attached to the application state.")
    return client


def get_benzinga_client(request: Request) -> MassiveBenzingaClient:
    """Return the Massive/Benzinga client bound to ``app.state``."""
    client: MassiveBenzingaClient | None = getattr(request.app.state, "benzinga_client", None)
    if client is None:  # pragma: no cover — guarded by lifespan
        raise RuntimeError("Benzinga client is not attached to the application state.")
    return client
