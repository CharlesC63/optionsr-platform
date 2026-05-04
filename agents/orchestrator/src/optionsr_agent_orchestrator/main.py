"""OptionsR Orchestrator Agent — Phase 0 hello-world.

Health and version endpoints, structured logging, OpenTelemetry traces.
Phase 1 wires the actual responsibilities described in PLAN.md.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import structlog
from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from optionsr_agent_orchestrator import __version__

AGENT_NAME = "orchestrator"

logger = structlog.get_logger(AGENT_NAME)
tracer = trace.get_tracer(AGENT_NAME)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    with tracer.start_as_current_span(f"agent.{AGENT_NAME}.startup"):
        logger.info("agent_alive", agent=AGENT_NAME, version=__version__)
    yield
    logger.info("agent_shutdown", agent=AGENT_NAME)


app = FastAPI(
    title=f"OptionsR Agent — {AGENT_NAME}",
    version=__version__,
    lifespan=lifespan,
)
FastAPIInstrumentor.instrument_app(app)


@app.get("/health")
async def health() -> dict[str, Any]:
    """Liveness check used by ECS health probes and `bootstrap_dev.sh`."""
    return {"agent": AGENT_NAME, "status": "ok", "version": __version__}


@app.get("/version")
async def version() -> dict[str, str]:
    return {"agent": AGENT_NAME, "version": __version__}
