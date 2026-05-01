"""Sleeve I78 — 78-Minute Intraday.

Sleeve Research Plan §2.4. 78-minute bar intraday — a slower I39 cousin
with two sub-modes: pinning (positive concentrated GEX) and end-of-day
trend (any GEX, normal vol, trending breadth).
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
class SleeveI78:
    """78-minute intraday scanner (stub)."""

    id: str = "I78"
    applicable_regimes: tuple[RegimeBands, ...] = (
        # Pinning sub-mode
        RegimeBands(trend="any", vol_level="normal", breadth="any", gex="positive"),
        # End-of-day trend sub-mode
        RegimeBands(trend="any", vol_level="normal", breadth="expanding", gex="any"),
        RegimeBands(trend="any", vol_level="normal", breadth="contracting", gex="any"),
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
                n_live_trades=180,
            )
            for idx, symbol in enumerate(state.universe[:1])
        )
        return SleeveScanResult(candidates=candidates)


SCANNER: SleeveScanner = SleeveI78()


__all__ = ["SCANNER", "SleeveI78"]
