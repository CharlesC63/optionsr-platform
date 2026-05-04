"""OptionsR Service: Research Lab — Phase 6.5 (M16).

The Research Lab is a hypothesis sandbox where a quant authors a
candidate trade idea, attaches sleeve provenance, runs a quick sanity
backtest hook, and emits a structured ``TradeProposal`` event. The Lab
DOES NOT route orders — it proposes. The Cockpit (M17) pulls the
proposal, attaches a portfolio snapshot, and POSTs to the Risk Agent's
``/evaluate`` sidecar. Only after risk approval does the Cockpit
publish a ``paper_trade.submit`` event.

Routes:

- ``GET  /health``      — liveness
- ``GET  /version``     — version stamp
- ``GET  /proposals``   — list every persisted proposal
- ``POST /proposals``   — author a new proposal (runs sanity check,
                          persists, publishes ``research.proposal_created``)
- ``GET  /proposals/{id}`` — fetch one record
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import structlog
from fastapi import FastAPI, HTTPException
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from optionsr_service_research_lab import __version__

from .events import EventPublisher, JsonlEventPublisher
from .models import (
    SanityReport,
    TradeProposal,
    TradeProposalCreate,
    TradeProposalRecord,
)
from .sanity_check import run_sanity_check
from .storage import ProposalStore

SERVICE_NAME = "research_lab"

logger = structlog.get_logger(SERVICE_NAME)
tracer = trace.get_tracer(SERVICE_NAME)


def _default_data_root() -> Path:
    return Path(os.environ.get("RESEARCH_LAB_DATA_DIR", "data/research_lab"))


def _build_store(data_root: Path) -> ProposalStore:
    return ProposalStore(data_root / "proposals.jsonl")


def _build_publisher(data_root: Path) -> JsonlEventPublisher:
    return JsonlEventPublisher(data_root / "events.jsonl")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    data_root = _default_data_root()
    store = getattr(app.state, "store", None) or _build_store(data_root)
    publisher: EventPublisher = getattr(app.state, "publisher", None) or _build_publisher(
        data_root
    )
    app.state.store = store
    app.state.publisher = publisher
    with tracer.start_as_current_span(f"service.{SERVICE_NAME}.startup"):
        logger.info(
            "service_alive",
            service=SERVICE_NAME,
            version=__version__,
            data_root=str(data_root),
        )
    try:
        yield
    finally:
        logger.info("service_shutdown", service=SERVICE_NAME)


app = FastAPI(
    title=f"OptionsR Service — {SERVICE_NAME}",
    version=__version__,
    lifespan=lifespan,
)
FastAPIInstrumentor.instrument_app(app)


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
# Proposals
# ---------------------------------------------------------------------------


def _record_to_dict(record: TradeProposalRecord) -> dict[str, Any]:
    return record.model_dump(mode="json")


@app.get("/proposals")
async def list_proposals() -> dict[str, Any]:
    """Return every persisted proposal record, oldest first."""
    store: ProposalStore = app.state.store
    records = await store.list_all()
    return {
        "count": len(records),
        "items": [_record_to_dict(r) for r in records],
    }


@app.post("/proposals", status_code=201)
async def create_proposal(payload: TradeProposalCreate) -> dict[str, Any]:
    """Author a new proposal: sanity-check, persist, publish event."""
    store: ProposalStore = app.state.store
    publisher: EventPublisher = app.state.publisher

    proposal = TradeProposal(**payload.model_dump())
    sanity: SanityReport = run_sanity_check(proposal)
    record = await store.append(proposal, sanity)

    event_payload = {
        "proposal_id": proposal.id,
        "sleeve_id": proposal.sleeve_id,
        "ticker": proposal.ticker,
        "structure": proposal.structure,
        "expected_edge_bps": proposal.expected_edge_bps,
        "sanity": sanity.model_dump(mode="json"),
        "created_at": proposal.created_at.isoformat(),
    }
    await publisher.publish("research.proposal_created", event_payload)

    logger.info(
        "proposal_created",
        proposal_id=proposal.id,
        ticker=proposal.ticker,
        sleeve_id=proposal.sleeve_id,
        edge_bps=proposal.expected_edge_bps,
    )
    return _record_to_dict(record)


@app.get("/proposals/{proposal_id}")
async def get_proposal(proposal_id: str) -> dict[str, Any]:
    """Fetch a single proposal by id."""
    store: ProposalStore = app.state.store
    record = await store.get(proposal_id)
    if record is None:
        raise HTTPException(status_code=404, detail="proposal not found")
    return _record_to_dict(record)
