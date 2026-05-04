"""OptionsR Service: Visualization-SpotGamma — Phase 4.5 production app.

Implements the M01-M13 panel inventory from Master Plan v2 §5.1 / §5.8.
Endpoints expose JSON only; the cockpit (M14) composes them into the
discretionary trading UI.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import structlog
from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from optionsr_service_visualization_spotgamma import __version__
from optionsr_service_visualization_spotgamma.data.uw_client import (
    attach_client,
    detach_client,
)
from optionsr_service_visualization_spotgamma.panels import ALL_ROUTERS

SERVICE_NAME = "visualization_spotgamma"

logger = structlog.get_logger(SERVICE_NAME)
tracer = trace.get_tracer(SERVICE_NAME)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    with tracer.start_as_current_span(f"service.{SERVICE_NAME}.startup"):
        attach_client(app)
        logger.info(
            "service_alive",
            service=SERVICE_NAME,
            version=__version__,
            panels=len(ALL_ROUTERS),
        )
    try:
        yield
    finally:
        await detach_client(app)
        logger.info("service_shutdown", service=SERVICE_NAME)


app = FastAPI(
    title=f"OptionsR Service — {SERVICE_NAME}",
    version=__version__,
    lifespan=lifespan,
)
FastAPIInstrumentor.instrument_app(app)

for router in ALL_ROUTERS:
    app.include_router(router)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "service": SERVICE_NAME,
        "status": "ok",
        "version": __version__,
        "panels": len(ALL_ROUTERS),
    }


@app.get("/version")
async def version() -> dict[str, str]:
    return {"service": SERVICE_NAME, "version": __version__}


@app.get("/panels")
async def list_panels() -> dict[str, Any]:
    """Return the catalog of mounted panels with their endpoints."""
    catalog = []
    for router in ALL_ROUTERS:
        for route in router.routes:
            path = getattr(route, "path", None)
            if path is None:
                continue
            catalog.append(
                {
                    "panel": str((router.tags or ["?"])[0]).upper(),
                    "path": path,
                    "name": getattr(route, "name", ""),
                }
            )
    return {"service": SERVICE_NAME, "panels": catalog}
