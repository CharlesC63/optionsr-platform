"""OptionsR Regime Agent — Phase 0 hello-world.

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
from optionsr_safety import parity_gated_startup

from optionsr_agent_regime import __version__

AGENT_NAME = "regime"

logger = structlog.get_logger(AGENT_NAME)
tracer = trace.get_tracer(AGENT_NAME)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Decision #11: refuse to start in live or live-shadow mode if any TOS
    # indicator parity test is missing, skipped, failing, or stale. Backtest
    # mode is exempt.
    async with parity_gated_startup(component_name=AGENT_NAME, component_kind="agent"):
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
