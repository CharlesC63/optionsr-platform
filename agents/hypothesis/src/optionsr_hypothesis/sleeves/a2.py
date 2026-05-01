"""Sleeve A2 — Bearish Trend Continuation.

Sleeve Research Plan §2.1. Activates on a strong-down trend in normal or
elevated vol with contracting breadth. Long puts / put debit spreads at
~30 DTE.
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
class SleeveA2:
    """Bearish trend-continuation scanner (stub)."""

    id: str = "A2"
    applicable_regimes: tuple[RegimeBands, ...] = (
        RegimeBands(trend="bear", vol_level="normal", breadth="contracting", gex="any"),
        RegimeBands(trend="bear", vol_level="elevated", breadth="contracting", gex="any"),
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
                target_dte=30,
                legs=legs,
                features=state.features.get(symbol),
                n_live_trades=80,
            )
            for idx, symbol in enumerate(state.universe[:1])
        )
        return SleeveScanResult(candidates=candidates)


SCANNER: SleeveScanner = SleeveA2()


__all__ = ["SCANNER", "SleeveA2"]
