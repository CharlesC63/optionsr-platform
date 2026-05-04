"""OptionsR Cockpit UI — Phase 5.5 (M14) FastAPI app.

Three operator views composed from the M01-M13 panels shipped by the
Visualization-SpotGamma service:

* ``/``                       — Overview (regime, market tide, P/C, net
                                premium, hottest chains, flow tape)
* ``/ticker/{symbol}``        — Per-ticker drilldown (GEX surface, net
                                gamma profile, IV smile, term structure,
                                regime, Greeks, dark pool prints)
* ``/scanner``                — Scanner-OptionsR catalog (placeholder
                                until the scanner service ships its
                                catalog endpoint).

Live updates are driven by a JSON proxy (``/api/panels/{id}``) that
re-uses the upstream-facing :class:`VizClient` and its TTL cache.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import structlog
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from . import __version__
from .cache import TTLCache
from .config import Settings, get_settings
from .dependencies import get_scanner_client, get_viz_client
from .scanner_client import ScannerClient
from .viz_client import PanelError, VizClient

SERVICE_NAME = "cockpit_ui"

_PACKAGE_ROOT = Path(__file__).resolve().parent
_SERVICE_ROOT = _PACKAGE_ROOT.parent.parent
_TEMPLATES_DIR = _SERVICE_ROOT / "templates"
_STATIC_DIR = _SERVICE_ROOT / "static"

logger = structlog.get_logger(SERVICE_NAME)
tracer = trace.get_tracer(SERVICE_NAME)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = get_settings()
    cache = TTLCache(ttl=settings.cache_ttl_s, max_entries=settings.cache_max_entries)
    viz = VizClient(
        base_url=settings.visualization_url,
        cache=cache,
        timeout=settings.request_timeout_s,
    )
    scanner = ScannerClient(
        base_url=settings.scanner_url,
        timeout=settings.request_timeout_s,
    )
    app.state.cache = cache
    app.state.viz_client = viz
    app.state.scanner_client = scanner
    with tracer.start_as_current_span(f"service.{SERVICE_NAME}.startup"):
        logger.info(
            "service_alive",
            service=SERVICE_NAME,
            version=__version__,
            visualization_url=settings.visualization_url,
            scanner_url=settings.scanner_url,
        )
    try:
        yield
    finally:
        await viz.aclose()
        await scanner.aclose()
        logger.info("service_shutdown", service=SERVICE_NAME)


app = FastAPI(
    title=f"OptionsR Service — {SERVICE_NAME}",
    version=__version__,
    lifespan=lifespan,
)
FastAPIInstrumentor.instrument_app(app)

templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))
app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")


# ---------------------------------------------------------------------------
# Health / version
# ---------------------------------------------------------------------------


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"service": SERVICE_NAME, "status": "ok", "version": __version__}


@app.get("/version")
async def version() -> dict[str, str]:
    return {"service": SERVICE_NAME, "version": __version__}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _envelope(panel_id: str, payload: dict[str, Any] | PanelError) -> dict[str, Any]:
    """Normalize panel results for templates: always returns a dict."""
    if isinstance(payload, PanelError):
        return {
            "panel": panel_id,
            "ok": False,
            "status": payload.status,
            "detail": payload.detail,
            "data": None,
        }
    return {"panel": panel_id, "ok": True, "data": payload}


# ---------------------------------------------------------------------------
# View 1 — Overview
# ---------------------------------------------------------------------------


@app.get("/", response_class=HTMLResponse, name="view_overview")
async def view_overview(
    request: Request,
    ticker: str | None = Query(default=None, max_length=8, pattern=r"^[A-Za-z\^.\-]{1,8}$"),
    viz: VizClient = Depends(get_viz_client),
) -> HTMLResponse:
    settings: Settings = get_settings()
    sym = (ticker or settings.default_ticker).upper()

    # Top status bar — regime (M03), market tide (M11), net premium (M04),
    # P/C signal derived from the option-walls panel (M07).
    regime = await viz.fetch_panel("M03", {"ticker": sym})
    tide = await viz.fetch_panel("M11")
    net_premium = await viz.fetch_panel("M04", {"ticker": sym})
    walls = await viz.fetch_panel("M07", {"ticker": sym})

    # Body — hottest chains (M13) and flow tape (M06).
    hottest = await viz.fetch_panel("M13")
    flow_tape = await viz.fetch_panel("M06")

    panels = {
        "regime": _envelope("M03", regime),
        "market_tide": _envelope("M11", tide),
        "net_premium": _envelope("M04", net_premium),
        "walls": _envelope("M07", walls),
        "hottest": _envelope("M13", hottest),
        "flow_tape": _envelope("M06", flow_tape),
    }

    return templates.TemplateResponse(
        request,
        "overview.html",
        {
            "ticker": sym,
            "panels": panels,
            "service_name": SERVICE_NAME,
            "version": __version__,
        },
    )


# ---------------------------------------------------------------------------
# View 2 — Ticker drilldown
# ---------------------------------------------------------------------------


@app.get(
    "/ticker/{symbol}",
    response_class=HTMLResponse,
    name="view_ticker",
)
async def view_ticker(
    request: Request,
    symbol: str,
    viz: VizClient = Depends(get_viz_client),
) -> HTMLResponse:
    sym = symbol.strip().upper()
    if not sym or len(sym) > 8 or not all(c.isalnum() or c in "^.-" for c in sym):
        raise HTTPException(status_code=400, detail="invalid ticker symbol")

    gex_surface = await viz.fetch_panel("M01", {"ticker": sym})
    net_gamma = await viz.fetch_panel("M02", {"ticker": sym})
    iv_smile = await viz.fetch_panel("M08", {"ticker": sym})
    term_structure = await viz.fetch_panel("M10", {"ticker": sym})
    regime = await viz.fetch_panel("M03", {"ticker": sym})
    greeks = await viz.fetch_panel("M09", {"ticker": sym})
    darkpool = await viz.fetch_panel("M05", {"ticker": sym})

    panels = {
        "gex_surface": _envelope("M01", gex_surface),
        "net_gamma": _envelope("M02", net_gamma),
        "iv_smile": _envelope("M08", iv_smile),
        "term_structure": _envelope("M10", term_structure),
        "regime": _envelope("M03", regime),
        "greeks": _envelope("M09", greeks),
        "darkpool": _envelope("M05", darkpool),
    }

    return templates.TemplateResponse(
        request,
        "ticker.html",
        {
            "ticker": sym,
            "panels": panels,
            "service_name": SERVICE_NAME,
            "version": __version__,
        },
    )


# ---------------------------------------------------------------------------
# View 3 — Scanner
# ---------------------------------------------------------------------------


@app.get("/scanner", response_class=HTMLResponse, name="view_scanner")
async def view_scanner(
    request: Request,
    scanner: ScannerClient = Depends(get_scanner_client),
) -> HTMLResponse:
    catalog = await scanner.fetch_catalog()
    health_payload = await scanner.health()
    return templates.TemplateResponse(
        request,
        "scanner.html",
        {
            "catalog": catalog,
            "scanner_health": health_payload,
            "service_name": SERVICE_NAME,
            "version": __version__,
        },
    )


# ---------------------------------------------------------------------------
# JSON proxy — used by minimal vanilla JS for live updates
# ---------------------------------------------------------------------------


@app.get("/api/panels/{panel_id}")
async def api_panel(
    panel_id: str,
    request: Request,
    viz: VizClient = Depends(get_viz_client),
) -> JSONResponse:
    pid = panel_id.upper()
    # Forward any query string verbatim (ticker, tenor, lookback…). FastAPI
    # exposes them via ``request.query_params`` as a multi-dict.
    params = dict(request.query_params.items())
    result = await viz.fetch_panel(pid, params)
    if isinstance(result, PanelError):
        return JSONResponse(
            status_code=result.status if 400 <= result.status < 600 else 502,
            content={
                "panel": result.panel,
                "ok": False,
                "status": result.status,
                "detail": result.detail,
            },
        )
    return JSONResponse(content={"panel": pid, "ok": True, "data": result})


@app.get("/api/health")
async def api_health(viz: VizClient = Depends(get_viz_client)) -> JSONResponse:
    """Compose cockpit health with upstream viz health."""
    upstream = await viz.health()
    if isinstance(upstream, PanelError):
        return JSONResponse(
            status_code=503,
            content={
                "service": SERVICE_NAME,
                "status": "degraded",
                "viz": {"status": upstream.status, "detail": upstream.detail},
            },
        )
    return JSONResponse(
        content={
            "service": SERVICE_NAME,
            "status": "ok",
            "viz": upstream,
        },
    )
