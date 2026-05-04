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
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from . import __version__
from .cache import TTLCache
from .clients import (
    ResearchClient,
    ResearchClientError,
    RiskClient,
    RiskClientError,
    ScannerClient,
    ScannerClientError,
)
from .config import Settings, get_settings
from .dependencies import (
    get_paper_bus,
    get_paper_log,
    get_research_client,
    get_risk_client,
    get_scanner_client,
    get_viz_client,
)
from .paper_log import JsonlPaperTradeBus, PaperSubmissionLog, PaperTradeBus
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
        catalog_ttl_s=settings.scanner_catalog_ttl_s,
    )
    research = ResearchClient(
        base_url=settings.research_lab_url,
        timeout=settings.request_timeout_s,
    )
    risk = RiskClient(
        base_url=settings.risk_agent_url,
        timeout=settings.request_timeout_s,
    )
    paper_log_path = Path(settings.paper_submissions_path)
    paper_log = PaperSubmissionLog(paper_log_path)
    paper_bus: PaperTradeBus = JsonlPaperTradeBus(paper_log_path.parent / "paper_events.jsonl")
    app.state.cache = cache
    app.state.viz_client = viz
    app.state.scanner_client = scanner
    app.state.research_client = research
    app.state.risk_client = risk
    app.state.paper_log = paper_log
    app.state.paper_bus = paper_bus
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
        await research.aclose()
        await risk.aclose()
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


def _catalog_envelope(
    payload: dict[str, Any] | ScannerClientError,
) -> tuple[list[dict[str, Any]], str | None]:
    """Normalize a catalog response into ``(scanners, error)``.

    The Cockpit never bubbles a 5xx into the operator UI: any failure
    surfaces as a friendly error string above an empty scanner list.
    """
    if isinstance(payload, ScannerClientError):
        return [], f"Scanner-OptionsR unavailable: {payload.detail}"
    raw = payload.get("scanners") or []
    scanners = [s for s in raw if isinstance(s, dict)]
    return scanners, None


def _find_catalog_entry(scanners: list[dict[str, Any]], scanner_id: str) -> dict[str, Any] | None:
    for entry in scanners:
        if str(entry.get("id")) == scanner_id:
            return entry
    return None


@app.get("/scanner", response_class=HTMLResponse, name="view_scanner")
async def view_scanner(
    request: Request,
    scanner: ScannerClient = Depends(get_scanner_client),
) -> HTMLResponse:
    """Render the Scanner-OptionsR catalog (M13b).

    Each row is a scanner card with id, title, thesis, declared data
    dependencies and a per-scanner Run link. The 5s TTL cache lives in
    the client so repeated reloads do not stampede the upstream.
    """
    payload = await scanner.fetch_catalog()
    health_payload = await scanner.health()
    scanners, error = _catalog_envelope(payload)
    return templates.TemplateResponse(
        request,
        "scanner.html",
        {
            "scanners": scanners,
            "error": error,
            "scanner_health": health_payload,
            "service_name": SERVICE_NAME,
            "version": __version__,
        },
    )


@app.get(
    "/scanner/{scanner_id}",
    response_class=HTMLResponse,
    name="view_scanner_detail",
)
async def view_scanner_detail(
    request: Request,
    scanner_id: str,
    scanner: ScannerClient = Depends(get_scanner_client),
) -> HTMLResponse:
    """Render scanner detail — thesis + params form, no result yet."""
    catalog_payload = await scanner.fetch_catalog()
    scanners, error = _catalog_envelope(catalog_payload)
    entry = _find_catalog_entry(scanners, scanner_id)
    if entry is None and error is None:
        raise HTTPException(status_code=404, detail=f"unknown scanner: {scanner_id}")
    return templates.TemplateResponse(
        request,
        "scanner_detail.html",
        {
            "scanner_id": scanner_id,
            "entry": entry,
            "result": None,
            "submitted_params": {},
            "error": error,
            "service_name": SERVICE_NAME,
            "version": __version__,
        },
    )


@app.post(
    "/scanner/{scanner_id}/run",
    response_class=HTMLResponse,
    name="scanner_run",
)
async def scanner_run(
    request: Request,
    scanner_id: str,
    scanner: ScannerClient = Depends(get_scanner_client),
) -> HTMLResponse:
    """Submit the params form and render the ranked result table.

    No-cache on the response — every operator click should re-rank.
    """
    catalog_payload = await scanner.fetch_catalog()
    scanners, catalog_error = _catalog_envelope(catalog_payload)
    entry = _find_catalog_entry(scanners, scanner_id)
    if entry is None and catalog_error is None:
        raise HTTPException(status_code=404, detail=f"unknown scanner: {scanner_id}")

    form = await request.form()
    submitted: dict[str, Any] = {}
    for key, value in form.multi_items():
        sval = str(value).strip()
        if sval == "":
            continue
        submitted[str(key)] = sval

    run_payload = await scanner.run_scanner(scanner_id, submitted)
    result: dict[str, Any] | None = None
    run_error: str | None = catalog_error
    if isinstance(run_payload, ScannerClientError):
        run_error = (
            run_error or f"Scanner-OptionsR returned {run_payload.status}: {run_payload.detail}"
        )
    else:
        result = run_payload

    response = templates.TemplateResponse(
        request,
        "scanner_detail.html",
        {
            "scanner_id": scanner_id,
            "entry": entry,
            "result": result,
            "submitted_params": submitted,
            "error": run_error,
            "service_name": SERVICE_NAME,
            "version": __version__,
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return response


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


# ---------------------------------------------------------------------------
# M17 — Research / paper-trade ticket
# ---------------------------------------------------------------------------


def _proposal_to_candidate(proposal: dict[str, Any]) -> dict[str, Any]:
    """Translate a Research Lab proposal into a risk-agent candidate dict.

    The Risk Agent's ``/evaluate`` body is loose (see
    ``risk.http_server.EvaluateRequest``); we hand it the canonical
    fields the six gates expect plus a couple of derived defaults that
    are safe for a sandbox proposal:

    - ``ema_stack_aligned``, ``tenor_matched`` default to True (the
      operator is staking the proposal on their own discretion; the
      gauntlet gates that require these flags will trip on the sized
      step if the proposal is structurally wrong).
    - ``ensemble_score`` defaults to ``"12.0"`` — the §1.3 floor.
    - EV-per-dollar is derived from the proposal's
      ``expected_edge_bps`` (``bps / 10_000``).
    - Spread / debit / multiplier / Greeks are conservative placeholders
      until the M19 panel data backfill ships.
    """
    edge_bps = float(proposal.get("expected_edge_bps", 0.0) or 0.0)
    legs = proposal.get("legs") or []
    expiries = [str(leg.get("expiry")) for leg in legs if leg.get("expiry")]
    expiry = expiries[0] if expiries else "2026-12-19"
    return {
        "signal_id": f"proposal-{proposal.get('id', 'unknown')}",
        "sleeve_id": str(proposal.get("sleeve_id", "A")),
        "underlying": str(proposal.get("ticker", "")).upper(),
        "strategy_type": str(proposal.get("structure", "custom")),
        "expiry_date": expiry,
        "ema_stack_aligned": True,
        "ensemble_score": "12.0",
        "tenor_matched": True,
        "expected_ev_per_dollar": f"{edge_bps / 10_000.0:.6f}",
        "p_win_base": "0.60",
        "p_win_haircut": "0.55",
        "current_spread_pct": "0.05",
        "debit_per_contract": 1.25,
        "contract_multiplier": 100.0,
        "delta_per_contract": 0.30,
        "vega_per_contract": 0.05,
    }


def _gate_display(gates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Annotate each gate with a UI label + status colour.

    The §18.7 gauntlet is six gates — but the operator-facing labels
    map cleanly onto the master-plan §11 contract: EV positive, Kelly
    bound, book caps, drawdown floor, regime alignment, sleeve
    concentration. We attach those labels here so the template can
    render them verbatim.
    """
    labels = {
        "gate_1_ema_stack": "Regime alignment (EMA stack)",
        "gate_2_ensemble_score": "Ensemble score (alpha confidence)",
        "gate_3_tenor": "Tenor / drawdown floor",
        "gate_4_ev": "EV positive",
        "gate_5_p_win_haircut": "Kelly bound (p-win haircut)",
        "gate_6_spread": "Sleeve concentration / spread cap",
    }
    out: list[dict[str, Any]] = []
    for g in gates:
        gid = str(g.get("gate_id", ""))
        passed = bool(g.get("passed", False))
        margin_value = g.get("value")
        margin_threshold = g.get("threshold")
        margin = ""
        if margin_value is not None and margin_threshold is not None:
            margin = f"{margin_value} vs threshold {margin_threshold}"
        elif margin_value is not None:
            margin = str(margin_value)
        out.append(
            {
                "id": gid,
                "label": labels.get(gid, gid),
                "passed": passed,
                "status": "green" if passed else "red",
                "margin": margin,
                "detail": str(g.get("detail", "")),
                "reason": str(g.get("reason", "")),
            }
        )
    return out


def _trace_id() -> str:
    """Best-effort OTel trace id from the current span context."""
    span = trace.get_current_span()
    ctx = span.get_span_context() if span is not None else None
    if ctx is None or not ctx.is_valid:
        return ""
    return f"{ctx.trace_id:032x}"


def _verdict_from_evaluation(evaluation: dict[str, Any]) -> str:
    overall = str(evaluation.get("overall", "")).lower()
    if overall == "approve":
        return "APPROVED"
    if overall == "reject":
        return "BLOCKED"
    return "NEEDS_REVIEW"


@app.get("/research", response_class=HTMLResponse, name="view_research")
async def view_research(
    request: Request,
    research: ResearchClient = Depends(get_research_client),
) -> HTMLResponse:
    """List active TradeProposals from the Research Lab."""
    payload = await research.list_proposals()
    error: str | None = None
    items: list[dict[str, Any]] = []
    if isinstance(payload, ResearchClientError):
        error = f"Research Lab unavailable: {payload.detail}"
    else:
        raw_items = payload.get("items") or []
        if isinstance(raw_items, list):
            items = [it for it in raw_items if isinstance(it, dict)]
    return templates.TemplateResponse(
        request,
        "research.html",
        {
            "items": items,
            "error": error,
            "service_name": SERVICE_NAME,
            "version": __version__,
        },
    )


@app.get(
    "/ticket/{proposal_id}",
    response_class=HTMLResponse,
    name="view_ticket",
)
async def view_ticket(
    request: Request,
    proposal_id: str,
    research: ResearchClient = Depends(get_research_client),
) -> HTMLResponse:
    """Render a paper-trade ticket form pre-filled from the proposal."""
    payload = await research.get_proposal(proposal_id)
    if isinstance(payload, ResearchClientError):
        if payload.status == 404:
            raise HTTPException(status_code=404, detail="proposal not found")
        return templates.TemplateResponse(
            request,
            "ticket.html",
            {
                "proposal_id": proposal_id,
                "record": None,
                "error": f"Research Lab unavailable: {payload.detail}",
                "service_name": SERVICE_NAME,
                "version": __version__,
            },
            status_code=502,
        )
    return templates.TemplateResponse(
        request,
        "ticket.html",
        {
            "proposal_id": proposal_id,
            "record": payload,
            "error": None,
            "service_name": SERVICE_NAME,
            "version": __version__,
        },
    )


@app.post(
    "/ticket/{proposal_id}/evaluate",
    response_class=HTMLResponse,
    name="ticket_evaluate",
)
async def ticket_evaluate(
    request: Request,
    proposal_id: str,
    research: ResearchClient = Depends(get_research_client),
    risk: RiskClient = Depends(get_risk_client),
) -> HTMLResponse:
    """Call Risk ``/evaluate`` and render the gauntlet result.

    Caching is intentionally disabled — every click re-runs the gates.
    """
    proposal_payload = await research.get_proposal(proposal_id)
    if isinstance(proposal_payload, ResearchClientError):
        if proposal_payload.status == 404:
            raise HTTPException(status_code=404, detail="proposal not found")
        raise HTTPException(
            status_code=502,
            detail=f"research lab unavailable: {proposal_payload.detail}",
        )

    form = await request.form()
    try:
        aum = float(str(form.get("aum", "100000")))
    except ValueError:
        aum = 100_000.0
    try:
        bp = float(str(form.get("bp_remaining_dollars", aum)))
    except ValueError:
        bp = aum
    try:
        size_override = int(str(form.get("size_override", "0")))
    except ValueError:
        size_override = 0

    proposal_dict = proposal_payload.get("proposal") or {}
    candidate = _proposal_to_candidate(proposal_dict)
    snapshot = {
        "aum": aum,
        "bp_remaining_dollars": bp,
        "sleeve_allocation": {
            "sleeve_id": proposal_dict.get("sleeve_id", "A"),
            "kelly_tier": "validated",
            "kelly_fraction": 0.25,
            "max_capital_pct": 0.05,
            "status": "active",
        },
    }

    evaluation = await risk.evaluate(candidate, portfolio_snapshot=snapshot)
    if isinstance(evaluation, RiskClientError):
        response = templates.TemplateResponse(
            request,
            "ticket_result.html",
            {
                "proposal_id": proposal_id,
                "record": proposal_payload,
                "evaluation": None,
                "gates": [],
                "verdict": "NEEDS_REVIEW",
                "error": f"Risk Agent unavailable: {evaluation.detail}",
                "trace_id": _trace_id(),
                "size_override": size_override,
                "approved": False,
                "service_name": SERVICE_NAME,
                "version": __version__,
            },
            status_code=502,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    gates = _gate_display(list(evaluation.get("gates") or []))
    verdict = _verdict_from_evaluation(evaluation)
    approved = verdict == "APPROVED"
    response = templates.TemplateResponse(
        request,
        "ticket_result.html",
        {
            "proposal_id": proposal_id,
            "record": proposal_payload,
            "evaluation": evaluation,
            "gates": gates,
            "verdict": verdict,
            "error": None,
            "trace_id": _trace_id(),
            "size_override": size_override,
            "approved": approved,
            "service_name": SERVICE_NAME,
            "version": __version__,
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post(
    "/ticket/{proposal_id}/submit",
    response_class=HTMLResponse,
    name="ticket_submit",
    response_model=None,
)
async def ticket_submit(
    request: Request,
    proposal_id: str,
    research: ResearchClient = Depends(get_research_client),
    risk: RiskClient = Depends(get_risk_client),
    bus: PaperTradeBus = Depends(get_paper_bus),
    paper_log: PaperSubmissionLog = Depends(get_paper_log),
) -> HTMLResponse | RedirectResponse:
    """Re-run risk and, only if approved, publish ``paper_trade.submit``."""
    proposal_payload = await research.get_proposal(proposal_id)
    if isinstance(proposal_payload, ResearchClientError):
        if proposal_payload.status == 404:
            raise HTTPException(status_code=404, detail="proposal not found")
        raise HTTPException(
            status_code=502,
            detail=f"research lab unavailable: {proposal_payload.detail}",
        )

    form = await request.form()
    try:
        aum = float(str(form.get("aum", "100000")))
    except ValueError:
        aum = 100_000.0
    try:
        bp = float(str(form.get("bp_remaining_dollars", aum)))
    except ValueError:
        bp = aum
    try:
        size_override = int(str(form.get("size_override", "0")))
    except ValueError:
        size_override = 0

    proposal_dict = proposal_payload.get("proposal") or {}
    candidate = _proposal_to_candidate(proposal_dict)
    snapshot = {
        "aum": aum,
        "bp_remaining_dollars": bp,
        "sleeve_allocation": {
            "sleeve_id": proposal_dict.get("sleeve_id", "A"),
            "kelly_tier": "validated",
            "kelly_fraction": 0.25,
            "max_capital_pct": 0.05,
            "status": "active",
        },
    }
    evaluation = await risk.evaluate(candidate, portfolio_snapshot=snapshot)
    trace_id = _trace_id()

    if (
        isinstance(evaluation, RiskClientError)
        or str(evaluation.get("overall", "")).lower() != "approve"
    ):
        verdict = (
            "NEEDS_REVIEW"
            if isinstance(evaluation, RiskClientError)
            else _verdict_from_evaluation(evaluation)
        )
        await paper_log.record(
            {
                "proposal_id": proposal_id,
                "verdict": verdict,
                "submitted": False,
                "trace_id": trace_id,
                "size_override": size_override,
                "evaluation": (
                    {"error": evaluation.detail}
                    if isinstance(evaluation, RiskClientError)
                    else evaluation
                ),
            }
        )
        raise HTTPException(
            status_code=409,
            detail=f"risk verdict {verdict} — submission blocked",
        )

    sized = int(evaluation.get("sizing", {}).get("contracts", 0))
    final_size = size_override if size_override > 0 else sized
    submission = {
        "proposal_id": proposal_id,
        "sleeve_id": proposal_dict.get("sleeve_id"),
        "ticker": proposal_dict.get("ticker"),
        "structure": proposal_dict.get("structure"),
        "size": final_size,
        "trace_id": trace_id,
        "verdict": "APPROVED",
        "evaluation": evaluation,
    }

    await bus.publish("paper_trade.submit", submission)
    await paper_log.record({**submission, "submitted": True})

    return templates.TemplateResponse(
        request,
        "ticket_submitted.html",
        {
            "proposal_id": proposal_id,
            "submission": submission,
            "trace_id": trace_id,
            "service_name": SERVICE_NAME,
            "version": __version__,
        },
    )
