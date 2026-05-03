"""SleeveScanner Protocol — the interface every sleeve implements.

Per Master Plan v2 §2.3, the Hypothesis Agent fans out to one scanner per
*active* sleeve on every market-data tick (or 30s schedule during RTH).
Each scanner declares which regime states activate it and emits zero or
more :class:`hypothesis.candidates.Candidate` objects.

Real scanner logic is delivered by the Sleeve Fine-Tuning Swarm in a
follow-up wave. The 12 stub modules in this package return deterministic
mock candidates derived from the input ``MarketState`` so Risk and
Execution can validate the v2 candidate pipeline end-to-end before any
real model is plugged in.
"""

from __future__ import annotations

import dataclasses
import datetime
from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from optionsr_hypothesis.candidates import Candidate


@dataclasses.dataclass(frozen=True)
class RegimeBands:
    """Compact regime tuple used to gate scanners.

    Mirrors the 4 axes from the Sleeve Research Plan §5.1 activation
    table: trend, vol_level, breadth (trajectory), gex.

    Each scanner declares the (trend, vol_level, breadth, gex) tuples
    that activate it. ``"any"`` is a wildcard.
    """

    trend: str  # "bull" | "neutral" | "bear" (or "strong_up"/"strong_down")
    vol_level: str  # "low" | "normal" | "elevated" | "extreme"
    breadth: str  # "expanding" | "neutral" | "contracting"
    gex: str  # "positive" | "negative" | "neutral"

    @classmethod
    def from_regime_update(cls, regime: Mapping[str, Any]) -> RegimeBands:
        """Project a ``regime_update.v1`` payload onto our 4-axis tuple.

        ``regime_update.v1`` doesn't carry breadth/gex directly — the
        Quant-I ``regime_context.v1`` extension does. We fall back to
        sane defaults so the dispatcher can still gate roughly.
        """
        trend = str(regime.get("trend", "neutral"))
        vol_level = str(regime.get("vol_level", "normal"))
        # regime_context.v1 may provide these; regime_update.v1 may not.
        breadth = str(regime.get("breadth", regime.get("trajectory", "neutral")))
        gex = str(regime.get("gex", "neutral"))
        return cls(trend=trend, vol_level=vol_level, breadth=breadth, gex=gex)


@dataclasses.dataclass(frozen=True)
class MarketState:
    """The agent-provided context every scanner reads.

    The real implementation will carry tick-level NBBO + Greeks + signal
    library evaluations. The stub uses a small, deterministic surface so
    sleeve stubs can produce schema-valid candidates without external
    data.
    """

    as_of: datetime.datetime
    universe: tuple[str, ...]
    regime: RegimeBands
    aum: float
    # Free-form features keyed by underlying for stub determinism.
    # Real implementation will replace this with a feature-store handle.
    features: Mapping[str, Mapping[str, float]] = dataclasses.field(default_factory=dict)
    # Optional override list of allocations from regime context.
    sleeve_overrides: Mapping[str, float] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True)
class SleeveResearchRequest:
    """A scanner's request to Signal Research for offline backtesting.

    Mirrors the v1 wire schema. The agent translates this into a
    ``sleeve_research_request`` outbox message when
    ``HypothesisSettings.emit_research_requests`` is True.
    """

    sleeve_id: str
    underlying: str
    scanner_finding_type: str
    summary: str
    evidence: Mapping[str, Any]
    priority: str = "normal"
    suggested_lookbacks: tuple[int, ...] | None = None
    candidate_signal_id: str | None = None


@dataclasses.dataclass(frozen=True)
class SleeveScanResult:
    """The full output of one scanner invocation.

    Attributes:
        candidates: zero-or-more candidate signals, in *scanner-local*
            rank order (1-based). The agent re-ranks across sleeves.
        research_requests: zero-or-more research requests fired off to
            Signal Research.
    """

    candidates: tuple[Candidate, ...] = ()
    research_requests: tuple[SleeveResearchRequest, ...] = ()


@runtime_checkable
class SleeveScanner(Protocol):
    """Plugin interface for sleeve scanners.

    Concrete sleeves implement this Protocol *structurally* — usually as
    a frozen dataclass with a ``scan`` method. Each sleeve module
    exports its singleton as ``SCANNER`` for the dispatcher to register.
    """

    @property
    def id(self) -> str:
        """The sleeve ID (e.g. ``"A"``, ``"B3"``, ``"0DTE"``)."""

    @property
    def applicable_regimes(self) -> tuple[RegimeBands, ...]:
        """Regime tuples that activate this scanner.

        ``"any"`` on any axis is treated as a wildcard by
        :func:`bands_match`.
        """

    def scan(self, state: MarketState) -> SleeveScanResult:
        """Produce zero or more candidates from *state*.

        Implementations MUST be deterministic given identical inputs (so
        that replay produces an identical ledger) and MUST return only
        candidates whose ``sleeve_id`` matches ``self.id``.
        """


def bands_match(scanner_band: RegimeBands, current: RegimeBands) -> bool:
    """Return True iff *current* matches *scanner_band* with ``"any"`` wildcards."""
    for declared, observed in (
        (scanner_band.trend, current.trend),
        (scanner_band.vol_level, current.vol_level),
        (scanner_band.breadth, current.breadth),
        (scanner_band.gex, current.gex),
    ):
        if declared == "any":
            continue
        if declared != observed:
            return False
    return True


def is_active(scanner: SleeveScanner, current: RegimeBands) -> bool:
    """Return True iff *scanner* declares any band that matches *current*.

    Wave-2 of the dispatcher calls this once per scanner per scan tick.
    """
    return any(bands_match(b, current) for b in scanner.applicable_regimes)


__all__ = [
    "MarketState",
    "RegimeBands",
    "SleeveResearchRequest",
    "SleeveScanResult",
    "SleeveScanner",
    "bands_match",
    "is_active",
]
