"""Sleeve QB — Quick Bearish Mean Reversion.

Sleeve Research Plan §2.6. Fades a sharp counter-trend bounce inside a
confirmed downtrend. 1-5 day hold. Activates on strong-down trend in
normal/elevated vol with contracting or neutral breadth.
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
class SleeveQB:
    """Quick bearish MR scanner (stub)."""

    id: str = "QB"
    applicable_regimes: tuple[RegimeBands, ...] = (
        RegimeBands(trend="bear", vol_level="normal", breadth="contracting", gex="any"),
        RegimeBands(trend="bear", vol_level="normal", breadth="neutral", gex="any"),
        RegimeBands(trend="bear", vol_level="elevated", breadth="contracting", gex="any"),
        RegimeBands(trend="bear", vol_level="elevated", breadth="neutral", gex="any"),
        RegimeBands(trend="strong_down", vol_level="normal", breadth="contracting", gex="any"),
        RegimeBands(trend="strong_down", vol_level="elevated", breadth="contracting", gex="any"),
    )

    def scan(self, state: MarketState) -> SleeveScanResult:
        legs = (
            LegHint(right="P", action="buy", strike_hint="ATM", ratio=1),
            LegHint(right="P", action="sell", strike_hint="ATM-5", ratio=1),
        )
        candidates = tuple(
            build_stub_candidate(
                sleeve_id=self.id,
                underlying=symbol,
                rank=idx + 1,
                strategy_type="debit_spread",
                target_dte=5,
                legs=legs,
                features=state.features.get(symbol),
                n_live_trades=70,
            )
            for idx, symbol in enumerate(state.universe[:1])
        )
        return SleeveScanResult(candidates=candidates)


SCANNER: SleeveScanner = SleeveQB()


__all__ = ["SCANNER", "SleeveQB"]
