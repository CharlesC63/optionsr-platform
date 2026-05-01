"""Sleeve D — Premium Collection.

Sleeve Research Plan §2.7. Sells naked puts / short put spreads on
high-quality liquid names in neutral, normal-vol regimes with neutral
breadth and positive GEX. Sized down 50% in trending regimes; dormant in
elevated vol or panic.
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
class SleeveD:
    """Premium-collection scanner (stub)."""

    id: str = "D"
    applicable_regimes: tuple[RegimeBands, ...] = (
        RegimeBands(trend="neutral", vol_level="low", breadth="neutral", gex="positive"),
        RegimeBands(trend="neutral", vol_level="normal", breadth="neutral", gex="positive"),
        # Reduced-allocation bands handled by Risk via sleeve_alloc, not the
        # scanner — but we still scan in trending regimes so Risk can decide.
        RegimeBands(trend="bull", vol_level="low", breadth="any", gex="positive"),
        RegimeBands(trend="bull", vol_level="normal", breadth="any", gex="positive"),
        RegimeBands(trend="bear", vol_level="normal", breadth="any", gex="any"),
    )

    def scan(self, state: MarketState) -> SleeveScanResult:
        legs = (
            LegHint(right="P", action="sell", strike_hint="ATM-5", ratio=1),
            LegHint(right="P", action="buy", strike_hint="ATM-15", ratio=1),
        )
        candidates = tuple(
            build_stub_candidate(
                sleeve_id=self.id,
                underlying=symbol,
                rank=idx + 1,
                strategy_type="credit_spread",
                target_dte=30,
                legs=legs,
                features=state.features.get(symbol),
                n_live_trades=260,
            )
            for idx, symbol in enumerate(state.universe[:1])
        )
        return SleeveScanResult(candidates=candidates)


SCANNER: SleeveScanner = SleeveD()


__all__ = ["SCANNER", "SleeveD"]
