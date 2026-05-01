"""Sleeve A — Trend Continuation (Long).

Sleeve Research Plan §1.1. Activates on a strong-up trend in compressed or
normal vol with expanding breadth. ZNTH death-cross drives sizing scalar
to 0.25x (handled by Risk).

The real scanner inspects EMA Fib stack, B3-Ensemble, and a TSMOM
[10,20,60,120,252] composite. The stub returns one bullish debit-spread
candidate per applicable underlying so Risk can validate the v2 candidate
pipeline.
"""

from __future__ import annotations

from dataclasses import dataclass

from optionsr_hypothesis.candidates import LegHint
from optionsr_hypothesis.sleeves._stub_factory import build_stub_candidate
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveScanner,
    SleeveScanResult,
)


@dataclass(frozen=True)
class SleeveA:
    """Trend-continuation long scanner (stub)."""

    id: str = "A"
    applicable_regimes: tuple[RegimeBands, ...] = (
        RegimeBands(trend="bull", vol_level="low", breadth="expanding", gex="any"),
        RegimeBands(trend="bull", vol_level="normal", breadth="expanding", gex="any"),
        # "Strong Up" alias used by some regime sources.
        RegimeBands(trend="strong_up", vol_level="low", breadth="expanding", gex="any"),
        RegimeBands(trend="strong_up", vol_level="normal", breadth="expanding", gex="any"),
    )

    def scan(self, state: MarketState) -> SleeveScanResult:
        legs = (
            LegHint(right="C", action="buy", strike_hint="ATM", ratio=1),
            LegHint(right="C", action="sell", strike_hint="ATM+5", ratio=1),
        )
        candidates = tuple(
            build_stub_candidate(
                sleeve_id=self.id,
                underlying=symbol,
                rank=idx + 1,
                strategy_type="debit_spread",
                target_dte=45,
                legs=legs,
                features=state.features.get(symbol),
                n_live_trades=120,
            )
            for idx, symbol in enumerate(state.universe[:1])
        )
        return SleeveScanResult(candidates=candidates)


SCANNER: SleeveScanner = SleeveA()


__all__ = ["SCANNER", "SleeveA"]
