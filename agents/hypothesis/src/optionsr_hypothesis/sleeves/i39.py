"""Sleeve I39 — 39-Minute Intraday.

Sleeve Research Plan §2.3. 0-1 DTE intraday scalper using a 39-minute
bar. Two sub-modes (directional + VWAP fade); stub emits a single
directional long-call when GEX is negative.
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
class SleeveI39:
    """39-minute intraday scanner (stub)."""

    id: str = "I39"
    applicable_regimes: tuple[RegimeBands, ...] = (
        RegimeBands(trend="any", vol_level="normal", breadth="any", gex="negative"),
        RegimeBands(trend="any", vol_level="elevated", breadth="any", gex="negative"),
        RegimeBands(trend="any", vol_level="normal", breadth="any", gex="positive"),
    )

    def scan(self, state: MarketState) -> SleeveScanResult:
        legs = (LegHint(right="C", action="buy", strike_hint="ATM", ratio=1),)
        candidates = tuple(
            build_stub_candidate(
                sleeve_id=self.id,
                underlying=symbol,
                rank=idx + 1,
                strategy_type="long_call",
                target_dte=1,
                legs=legs,
                features=state.features.get(symbol),
                n_live_trades=300,
            )
            for idx, symbol in enumerate(state.universe[:1])
        )
        return SleeveScanResult(candidates=candidates)


SCANNER: SleeveScanner = SleeveI39()


__all__ = ["SCANNER", "SleeveI39"]
