"""OptionsR Service: Scanner Optionsr — Phase 0 hello-world."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import structlog
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from optionsr_safety import parity_gated_startup

from optionsr_service_scanner_optionsr import __version__

SERVICE_NAME = "scanner_optionsr"

logger = structlog.get_logger(SERVICE_NAME)
tracer = trace.get_tracer(SERVICE_NAME)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Decision #11: indicator parity gate. The cockpit ingests TOS-derived
    # signals; refuse to start in live or live-shadow mode if any of the 7
    # required indicators has a missing, skipped, failing, or stale parity
    # test result. Backtest mode is exempt by design.
    async with parity_gated_startup(component_name=SERVICE_NAME, component_kind="service"):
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


_COCKPIT_PLACEHOLDER = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <title>OptionsR Cockpit</title>
    <style>
      body { font-family: system-ui, sans-serif; background: #0b0f14; color: #e7eef7;
             display: grid; place-items: center; height: 100vh; margin: 0; }
      .card { text-align: center; max-width: 640px; padding: 2rem;
              border: 1px solid #243140; border-radius: 12px; background: #0f1620; }
      h1 { margin: 0 0 0.5rem 0; font-size: 1.6rem; }
      p { color: #9fb0c2; line-height: 1.5; }
      code { color: #c8d4e0; }
    </style>
  </head>
  <body>
    <div class="card">
      <h1>Cockpit. Coming in Phase 4.</h1>
      <p>The OptionsR cockpit will recommend exact trades. Three-column layout:
         live recommendations feed, active positions and Greeks, discretionary
         construction with EV-graded submit. See <code>PLAN.md</code> for the
         full spec.</p>
    </div>
  </body>
</html>
"""


@app.get("/cockpit", response_class=HTMLResponse)
async def cockpit() -> str:
    """Cockpit placeholder. Phase 4 ships the full 3-column UI."""
    return _COCKPIT_PLACEHOLDER
