"""FastAPI dependencies — kept here so tests can override cleanly."""

from __future__ import annotations

from fastapi import Request

from .scanner_client import ScannerClient
from .viz_client import VizClient


def get_viz_client(request: Request) -> VizClient:
    """Return the :class:`VizClient` bound to ``app.state``."""
    client: VizClient | None = getattr(request.app.state, "viz_client", None)
    if client is None:  # pragma: no cover - guarded by lifespan
        raise RuntimeError("viz client is not attached to the application state")
    return client


def get_scanner_client(request: Request) -> ScannerClient:
    """Return the :class:`ScannerClient` bound to ``app.state``."""
    client: ScannerClient | None = getattr(request.app.state, "scanner_client", None)
    if client is None:  # pragma: no cover - guarded by lifespan
        raise RuntimeError("scanner client is not attached to the application state")
    return client
