"""Sleeve 0DTE — SPX Zero-Day Expiry.

Sleeve Research Plan §2.5. SPX-only on the same-day expiration. Two
sub-modes:

- ``0DTE-Dir`` directional (long calls/puts on negative GEX days)
- ``0DTE-PC`` premium-collection (iron flies in neutral compressed regimes)

The stub picks whichever sub-mode the regime allows and emits one SPX
0DTE candidate.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from optionsr_hypothesis.candidates import LegHint
from optionsr_hypothesis.sleeves._stub_factory import build_stub_candidate
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveScanner,
    SleeveScanResult,
)


@dataclass(frozen=True)
class SleeveZeroDTE:
    """0DTE SPX scanner (stub)."""

    id: str = "0DTE"
    applicable_regimes: tuple[RegimeBands, ...] = (
        # 0DTE-Dir
        RegimeBands(trend="any", vol_level="normal", breadth="any", gex="negative"),
        RegimeBands(trend="any", vol_level="elevated", breadth="any", gex="negative"),
        # 0DTE-PC
        RegimeBands(trend="neutral", vol_level="low", breadth="neutral", gex="positive"),
        RegimeBands(trend="neutral", vol_level="normal", breadth="neutral", gex="positive"),
    )

    def scan(self, state: MarketState) -> SleeveScanResult:
        # Pick the richer leg shape based on GEX hint in regime.
        strategy: Literal["long_call", "iron_butterfly"]
        legs: tuple[LegHint, ...]
        if state.regime.gex == "negative":
            strategy = "long_call"
            legs = (LegHint(right="C", action="buy", strike_hint="ATM", ratio=1),)
        else:
            strategy = "iron_butterfly"
            legs = (
                LegHint(right="P", action="sell", strike_hint="ATM", ratio=1),
                LegHint(right="P", action="buy", strike_hint="ATM-2", ratio=1),
                LegHint(right="C", action="sell", strike_hint="ATM", ratio=1),
                LegHint(right="C", action="buy", strike_hint="ATM+2", ratio=1),
            )

        candidate = build_stub_candidate(
            sleeve_id=self.id,
            underlying="SPX",
            rank=1,
            strategy_type=strategy,
            target_dte=0,
            legs=legs,
            features=state.features.get("SPX"),
            n_live_trades=400,
        )
        return SleeveScanResult(candidates=(candidate,))


SCANNER: SleeveScanner = SleeveZeroDTE()


__all__ = ["SCANNER", "SleeveZeroDTE"]
