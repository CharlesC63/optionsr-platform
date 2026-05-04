"""Pydantic response models for the M01-M13 panels.

Each panel returns a model with:

* ``panel`` — catalog id (``"M01"``…``"M13"``)
* ``ticker`` (where applicable)
* ``generated_at`` — ISO-8601 server timestamp
* ``data`` — panel-specific payload
* ``meta`` — free-form metadata for the cockpit (cadence, source URL, etc.)
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _Base(BaseModel):
    """Common envelope shared by every panel response."""

    model_config = ConfigDict(extra="forbid")

    panel: str
    generated_at: datetime
    meta: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# M01 — Dealer GEX surface
# ---------------------------------------------------------------------------


class GexStrikeRow(BaseModel):
    """One strike in the GEX surface."""

    strike: float
    call_gex: float = 0.0
    put_gex: float = 0.0
    net_gex: float = 0.0


class M01Response(_Base):
    ticker: str
    spot: float | None = None
    zero_gamma: float | None = None
    call_wall: float | None = None
    put_wall: float | None = None
    rows: list[GexStrikeRow]


# ---------------------------------------------------------------------------
# M02 — Net gamma profile (bowl)
# ---------------------------------------------------------------------------


class NetGammaPoint(BaseModel):
    spot: float
    net_gamma: float


class M02Response(_Base):
    ticker: str
    current_spot: float | None = None
    net_gamma_at_spot: float | None = None
    points: list[NetGammaPoint]


# ---------------------------------------------------------------------------
# M03 — GEX regime indicator
# ---------------------------------------------------------------------------


class M03Response(_Base):
    ticker: str
    regime: str  # "positive" | "negative" | "transition"
    net_gamma: float
    distance_to_flip: float | None = None


# ---------------------------------------------------------------------------
# M04 — Net premium flow
# ---------------------------------------------------------------------------


class NetPremiumTick(BaseModel):
    timestamp: datetime
    net_call_premium: float
    net_put_premium: float
    net_premium: float


class M04Response(_Base):
    ticker: str
    cumulative_net_call_premium: float
    cumulative_net_put_premium: float
    ticks: list[NetPremiumTick]


# ---------------------------------------------------------------------------
# M05 — Dark pool prints heatmap
# ---------------------------------------------------------------------------


class DarkpoolPrint(BaseModel):
    ticker: str
    price: float
    size: int
    notional: float
    executed_at: datetime


class M05Response(_Base):
    ticker: str | None
    prints: list[DarkpoolPrint]


# ---------------------------------------------------------------------------
# M06 — Options flow tape
# ---------------------------------------------------------------------------


class FlowAlert(BaseModel):
    ticker: str
    option_symbol: str | None = None
    side: str  # "call" | "put"
    aggressor: str | None = None
    sweep: bool = False
    multi_leg: bool = False
    total_premium: float
    total_size: int
    executed_at: datetime | None = None


class M06Response(_Base):
    ticker: str | None
    alerts: list[FlowAlert]


# ---------------------------------------------------------------------------
# M07 — Top call/put walls
# ---------------------------------------------------------------------------


class Wall(BaseModel):
    strike: float
    open_interest: int
    notional: float


class M07Response(_Base):
    ticker: str
    call_walls: list[Wall]
    put_walls: list[Wall]


# ---------------------------------------------------------------------------
# M08 — Interpolated IV surface (smile per tenor)
# ---------------------------------------------------------------------------


class IVSmilePoint(BaseModel):
    strike: float
    iv: float


class IVSmile(BaseModel):
    expiry: str
    points: list[IVSmilePoint]


class M08Response(_Base):
    ticker: str
    tenor: str | None
    smiles: list[IVSmile]


# ---------------------------------------------------------------------------
# M09 — Per-ticker Greeks
# ---------------------------------------------------------------------------


class GreeksRow(BaseModel):
    expiry: str
    strike: float
    delta: float = 0.0
    gamma: float = 0.0
    vega: float = 0.0
    theta: float = 0.0


class GreeksAggregate(BaseModel):
    delta: float = 0.0
    gamma: float = 0.0
    vega: float = 0.0
    theta: float = 0.0


class M09Response(_Base):
    ticker: str
    aggregate: GreeksAggregate
    rows: list[GreeksRow]


# ---------------------------------------------------------------------------
# M10 — Term structure curve
# ---------------------------------------------------------------------------


class TermStructurePoint(BaseModel):
    expiry: str
    dte: int
    atm_iv: float


class M10Response(_Base):
    ticker: str
    points: list[TermStructurePoint]
    backwardation: bool


# ---------------------------------------------------------------------------
# M11 — Market tide
# ---------------------------------------------------------------------------


class MarketTidePoint(BaseModel):
    timestamp: datetime
    net_call_premium: float
    net_put_premium: float
    net_volume: float | None = None


class M11Response(_Base):
    points: list[MarketTidePoint]


# ---------------------------------------------------------------------------
# M12 — Politician/insider trade overlays
# ---------------------------------------------------------------------------


class PoliticianTrade(BaseModel):
    ticker: str
    politician: str
    transaction: str
    amount: str | None = None
    transaction_date: str | None = None


class InsiderTrade(BaseModel):
    ticker: str
    insider: str
    transaction: str
    shares: int | None = None
    value: float | None = None
    transaction_date: str | None = None


class M12Response(_Base):
    ticker: str | None
    politicians: list[PoliticianTrade]
    insiders: list[InsiderTrade]


# ---------------------------------------------------------------------------
# M13 — Hottest chains
# ---------------------------------------------------------------------------


class HotChain(BaseModel):
    ticker: str
    option_symbol: str | None = None
    total_premium: float
    total_volume: int
    volume_oi_ratio: float | None = None
    side: str | None = None


class M13Response(_Base):
    chains: list[HotChain]
