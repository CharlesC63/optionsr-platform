"""Pydantic models for the Research Lab.

The :class:`TradeProposal` is the core artefact a quant authors when they
have a candidate idea worth running through the autonomous risk gauntlet.
The Lab owns the proposal lifecycle up to (but not including) order
routing — the Cockpit later pulls the proposal, attaches a portfolio
snapshot, and POSTs to the Risk Agent's ``/evaluate`` sidecar.

Design notes:

- The schema is deliberately permissive on the ``structure`` and
  ``legs`` fields because the Lab is a sandbox: a quant exploring a
  ratio butterfly is not yet committing to a wire-frozen leg shape.
  The Risk Agent's ``/evaluate`` body is loose for the same reason
  (see ``risk.http_server.EvaluateRequest``).
- ``provenance`` carries free-form scanner / panel back-references so
  the Cockpit can render "this idea came from M13 + scanner-001" hints
  on the ticket page.
- ``hypothesis_id`` is an optional FK into the ``hypotheses/`` registry
  shipped by the Hypothesis Agent. The Lab does not enforce the FK in
  this PR (no Postgres dependency) — it is recorded for downstream
  joins.
"""

from __future__ import annotations

import datetime as _dt
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Side = Literal["buy", "sell"]
Right = Literal["call", "put"]
Structure = Literal[
    "call",
    "put",
    "call_spread",
    "put_spread",
    "iron_condor",
    "calendar",
    "diagonal",
    "butterfly",
    "ratio",
    "custom",
]


class LegSpec(BaseModel):
    """A single option leg of a candidate structure."""

    model_config = ConfigDict(extra="forbid")

    side: Side = Field(..., description="``buy`` or ``sell``.")
    right: Right = Field(..., description="``call`` or ``put``.")
    strike: float = Field(..., gt=0.0, description="Strike price.")
    expiry: _dt.date = Field(..., description="Expiry date (ISO).")
    qty: int = Field(..., gt=0, description="Contracts on this leg (positive).")


class TradeProposal(BaseModel):
    """A research-lab trade proposal awaiting the risk gauntlet."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    created_at: _dt.datetime = Field(
        default_factory=lambda: _dt.datetime.now(_dt.UTC),
        description="UTC timestamp the proposal was authored.",
    )
    sleeve_id: str = Field(..., min_length=1, description="Sleeve provenance (e.g. ``A``).")
    ticker: str = Field(..., min_length=1, max_length=8, description="Underlying symbol.")
    structure: Structure = Field(..., description="Coarse structure tag.")
    legs: list[LegSpec] = Field(..., min_length=1, max_length=8)
    thesis: str = Field(..., min_length=1, description="Free-text rationale.")
    expected_edge_bps: float = Field(
        ..., description="Expected edge per dollar at risk, in basis points."
    )
    expected_holding_period_days: int = Field(..., gt=0, le=365)
    hypothesis_id: str | None = Field(
        default=None, description="Optional FK to ``hypotheses/`` registry."
    )
    provenance: dict[str, Any] = Field(
        default_factory=dict,
        description="Free-form back-references — scanner_id, panel_refs, etc.",
    )

    @field_validator("ticker")
    @classmethod
    def _ticker_upper(cls, v: str) -> str:
        return v.strip().upper()


class TradeProposalCreate(BaseModel):
    """Inbound payload for ``POST /proposals`` — id/created_at injected."""

    model_config = ConfigDict(extra="forbid")

    sleeve_id: str = Field(..., min_length=1)
    ticker: str = Field(..., min_length=1, max_length=8)
    structure: Structure
    legs: list[LegSpec] = Field(..., min_length=1, max_length=8)
    thesis: str = Field(..., min_length=1)
    expected_edge_bps: float
    expected_holding_period_days: int = Field(..., gt=0, le=365)
    hypothesis_id: str | None = None
    provenance: dict[str, Any] = Field(default_factory=dict)


class SanityReport(BaseModel):
    """Quick sanity-backtest output attached to a proposal."""

    model_config = ConfigDict(extra="forbid")

    edge_bps: float = Field(..., description="Synthetic 30-day edge in bps.")
    sharpe: float = Field(..., description="Annualised Sharpe of the synthetic curve.")
    max_drawdown_pct: float = Field(..., description="Max drawdown as a fraction of AUM.")
    horizon_days: int = Field(..., gt=0)
    is_stub: bool = Field(
        default=True,
        description="True when no real kernel/sleeve infra was wired — MVP default.",
    )
    notes: str = Field(default="")


class TradeProposalRecord(BaseModel):
    """The on-disk shape: proposal + attached sanity report."""

    model_config = ConfigDict(extra="forbid")

    proposal: TradeProposal
    sanity: SanityReport
