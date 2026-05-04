"""OptionsR Service: Visualization Spotgamma — Phase 0 hello-world."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import structlog
from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from optionsr_service_visualization_spotgamma import __version__

SERVICE_NAME = "visualization_spotgamma"

logger = structlog.get_logger(SERVICE_NAME)
tracer = trace.get_tracer(SERVICE_NAME)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    with tracer.start_as_current_span(f"service.{SERVICE_NAME}.startup"):
        logger.info("service_alive", service=SERVICE_NAME, version=__version__)
    yield
    logger.info("service_shutdown", service=SERVICE_NAME)


app = FastAPI(
    title=f"OptionsR Service — {SERVICE_NAME}",
    version=__version__,
    lifespan=lifespan,
)
FastAPIInstrumentor.instrument_app(app)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"service": SERVICE_NAME, "status": "ok", "version": __version__}


@app.get("/version")
async def version() -> dict[str, str]:
    return {"service": SERVICE_NAME, "version": __version__}
