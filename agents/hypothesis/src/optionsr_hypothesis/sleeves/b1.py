"""Sleeve B1 — Dip-Buy in Uptrend.

Sleeve Research Plan §1.2. Long calls / call debit spreads on ~14 DTE
when an uptrend pulls back to an EMA stack support and ensemble score
expands. Activates: strong-up trend, compressed/normal vol, neutral or
expanding breadth, positive GEX.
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
class SleeveB1:
    """Dip-buy in uptrend scanner (stub)."""

    id: str = "B1"
    applicable_regimes: tuple[RegimeBands, ...] = (
        RegimeBands(trend="bull", vol_level="low", breadth="neutral", gex="positive"),
        RegimeBands(trend="bull", vol_level="low", breadth="expanding", gex="positive"),
        RegimeBands(trend="bull", vol_level="normal", breadth="neutral", gex="positive"),
        RegimeBands(trend="bull", vol_level="normal", breadth="expanding", gex="positive"),
        RegimeBands(trend="strong_up", vol_level="low", breadth="neutral", gex="positive"),
        RegimeBands(trend="strong_up", vol_level="normal", breadth="expanding", gex="positive"),
    )

    def scan(self, state: MarketState) -> SleeveScanResult:
        legs = (
            LegHint(right="C", action="buy", strike_hint="ATM", ratio=1),
            LegHint(right="C", action="sell", strike_hint="ATM+3", ratio=1),
        )
        candidates = tuple(
            build_stub_candidate(
                sleeve_id=self.id,
                underlying=symbol,
                rank=idx + 1,
                strategy_type="debit_spread",
                target_dte=14,
                legs=legs,
                features=state.features.get(symbol),
                n_live_trades=150,
            )
            for idx, symbol in enumerate(state.universe[:1])
        )
        return SleeveScanResult(candidates=candidates)


SCANNER: SleeveScanner = SleeveB1()


__all__ = ["SCANNER", "SleeveB1"]
