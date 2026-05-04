"""FastAPI dependencies — kept in their own module so test overrides are simple."""

from __future__ import annotations

from fastapi import Request
from optionsr_data.adapters import UnusualWhalesClient


def get_uw_client(request: Request) -> UnusualWhalesClient:
    """Return the UW client bound to ``app.state``.

    Tests override this with ``app.dependency_overrides[get_uw_client]``.
    """
    client: UnusualWhalesClient | None = getattr(request.app.state, "uw_client", None)
    if client is None:  # pragma: no cover - guarded by lifespan
        raise RuntimeError("UW client is not attached to the application state.")
    return client
