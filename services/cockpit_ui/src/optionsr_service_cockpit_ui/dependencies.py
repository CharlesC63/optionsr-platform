"""FastAPI dependencies — kept here so tests can override cleanly."""

from __future__ import annotations

from fastapi import Request

from .clients import ResearchClient, RiskClient
from .paper_log import JsonlPaperTradeBus, PaperSubmissionLog, PaperTradeBus
from .scanner_client import ScannerClient
from .viz_client import VizClient


def get_viz_client(request: Request) -> VizClient:
    """Return the :class:`VizClient` bound to ``app.state``."""
    client: VizClient | None = getattr(request.app.state, "viz_client", None)
    if client is None:  # pragma: no cover - guarded by lifespan
        raise RuntimeError("viz client is not attached to the application state")
    return client


def get_scanner_client(request: Request) -> ScannerClient:
    """Return the :class:`ScannerClient` bound to ``app.state``."""
    client: ScannerClient | None = getattr(request.app.state, "scanner_client", None)
    if client is None:  # pragma: no cover - guarded by lifespan
        raise RuntimeError("scanner client is not attached to the application state")
    return client


def get_research_client(request: Request) -> ResearchClient:
    """Return the :class:`ResearchClient` bound to ``app.state``."""
    client: ResearchClient | None = getattr(request.app.state, "research_client", None)
    if client is None:  # pragma: no cover - guarded by lifespan
        raise RuntimeError("research client is not attached to the application state")
    return client


def get_risk_client(request: Request) -> RiskClient:
    """Return the :class:`RiskClient` bound to ``app.state``."""
    client: RiskClient | None = getattr(request.app.state, "risk_client", None)
    if client is None:  # pragma: no cover - guarded by lifespan
        raise RuntimeError("risk client is not attached to the application state")
    return client


def get_paper_bus(request: Request) -> PaperTradeBus:
    """Return the paper-trade bus bound to ``app.state``."""
    bus: PaperTradeBus | None = getattr(request.app.state, "paper_bus", None)
    if bus is None:  # pragma: no cover - guarded by lifespan
        raise RuntimeError("paper bus is not attached to the application state")
    return bus


def get_paper_log(request: Request) -> PaperSubmissionLog:
    """Return the paper-submission log bound to ``app.state``."""
    log: PaperSubmissionLog | None = getattr(request.app.state, "paper_log", None)
    if log is None:  # pragma: no cover - guarded by lifespan
        raise RuntimeError("paper log is not attached to the application state")
    return log


__all__ = [
    "JsonlPaperTradeBus",
    "get_paper_bus",
    "get_paper_log",
    "get_research_client",
    "get_risk_client",
    "get_scanner_client",
    "get_viz_client",
]
