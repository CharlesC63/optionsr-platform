"""OptionsR Service: Scanner-OptionsR — Phase 5.5 production app.

Closes Master Plan v2 §5.8 by exposing a *catalog* of named scanners.
Each scanner is a deterministic ranking function over a ticker
universe under a stated thesis; the cockpit (M14) consumes
``/scanners`` to list available scans and ``/scanners/{id}`` to run
one. Live trading paths never call this service — it is read-only.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import structlog
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from optionsr_data.adapters import UnusualWhalesClient
from optionsr_safety import parity_gated_startup

from optionsr_service_scanner_optionsr import __version__
from optionsr_service_scanner_optionsr.config import get_settings
from optionsr_service_scanner_optionsr.data.clients import (
    attach_clients,
    detach_clients,
)
from optionsr_service_scanner_optionsr.data.massive_benzinga import (
    MassiveBenzingaClient,
)
from optionsr_service_scanner_optionsr.dependencies import (
    get_benzinga_client,
    get_uw_client,
)
from optionsr_service_scanner_optionsr.scanners import REGISTRY
from optionsr_service_scanner_optionsr.scanners._helpers import now_utc
from optionsr_service_scanner_optionsr.scanners.base import (
    ScanContext,
    catalog_entry,
)
from optionsr_service_scanner_optionsr.schemas import (
    CatalogResponse,
    ScanResponse,
)

SERVICE_NAME = "scanner_optionsr"

logger = structlog.get_logger(SERVICE_NAME)
tracer = trace.get_tracer(SERVICE_NAME)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Decision #11: parity-gated startup, identical to the visualization
    # service. Backtest mode (the test default) bypasses the gate.
    async with parity_gated_startup(component_name=SERVICE_NAME, component_kind="service"):
        with tracer.start_as_current_span(f"service.{SERVICE_NAME}.startup"):
            attach_clients(app)
            logger.info(
                "service_alive",
                service=SERVICE_NAME,
                version=__version__,
                scanners=len(REGISTRY),
            )
        try:
            yield
        finally:
            await detach_clients(app)
            logger.info("service_shutdown", service=SERVICE_NAME)


app = FastAPI(
    title=f"OptionsR Service — {SERVICE_NAME}",
    version=__version__,
    lifespan=lifespan,
)
FastAPIInstrumentor.instrument_app(app)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "service": SERVICE_NAME,
        "status": "ok",
        "version": __version__,
        "scanners": len(REGISTRY),
    }


@app.get("/version")
async def version() -> dict[str, str]:
    return {"service": SERVICE_NAME, "version": __version__}


def _build_catalog() -> CatalogResponse:
    entries = [catalog_entry(s) for s in REGISTRY.values()]
    entries.sort(key=lambda e: e.id)
    return CatalogResponse(scanners=entries)


@app.get("/scanners", response_model=CatalogResponse)
async def list_scanners() -> CatalogResponse:
    """Return the full scanner catalog (id, title, thesis, params)."""
    return _build_catalog()


# Backwards-compatible alias for the M14 cockpit, which polls /scans.
@app.get("/scans", response_model=CatalogResponse, include_in_schema=False)
async def list_scanners_alias() -> CatalogResponse:
    return _build_catalog()


@app.get("/scanners/{scanner_id}", response_model=ScanResponse)
async def run_scanner(
    scanner_id: str,
    request: Request,
    limit: int = Query(default=50, ge=1, le=50),
    uw_client: UnusualWhalesClient = Depends(get_uw_client),
    bz_client: MassiveBenzingaClient = Depends(get_benzinga_client),
) -> ScanResponse:
    scanner = REGISTRY.get(scanner_id)
    if scanner is None:
        raise HTTPException(status_code=404, detail=f"unknown scanner: {scanner_id}")
    settings = get_settings()
    # Forward every non-reserved query param into the scanner ``params``
    # dict so each scanner can read its own knobs without us having to
    # know about them at the router level.
    reserved = {"limit"}
    params: dict[str, Any] = {k: v for k, v in request.query_params.items() if k not in reserved}
    ctx = ScanContext(
        universe=settings.default_universe,
        uw=uw_client,
        benzinga=bz_client,
        params=params,
    )
    rows = await scanner.run(ctx)
    rows = rows[:limit]
    return ScanResponse(
        scanner_id=scanner.id,
        title=scanner.title,
        thesis=scanner.thesis,
        generated_at=now_utc(),
        rows=rows,
        meta={"row_count": len(rows), "universe_size": len(settings.default_universe)},
    )


_PLACEHOLDER_HTML = """<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"/><title>Scanner-OptionsR</title></head>
  <body style="font-family: system-ui, sans-serif; background: #0b0f14; color: #e7eef7;">
    <h1>Scanner-OptionsR — JSON only.</h1>
    <p>See <code>/scanners</code> and <code>/scanners/{id}</code>. The
       cockpit (M14) renders these rows.</p>
  </body>
</html>
"""


@app.get("/cockpit", response_class=HTMLResponse, include_in_schema=False)
async def cockpit_placeholder() -> str:
    """Legacy placeholder retained for M14 smoke tests."""
    return _PLACEHOLDER_HTML
