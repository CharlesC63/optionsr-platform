"""Sleeve B3 — Capitulation Long.

Sleeve Research Plan §1.3. Activates in elevated/panic vol with
contracting breadth and negative GEX, when 3+ B3 filters pass AND
B3-Ensemble score >= 10. Long calls or call debit spreads on a 60-90 DTE
horizon to ride the post-capitulation rebound.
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
class SleeveB3:
    """Capitulation-long scanner (stub)."""

    id: str = "B3"
    applicable_regimes: tuple[RegimeBands, ...] = (
        RegimeBands(trend="any", vol_level="elevated", breadth="contracting", gex="negative"),
        RegimeBands(trend="any", vol_level="extreme", breadth="contracting", gex="negative"),
        # "panic" is a colloquial alias used in the sleeve plan §5.1.
        RegimeBands(trend="any", vol_level="panic", breadth="contracting", gex="negative"),
    )

    def scan(self, state: MarketState) -> SleeveScanResult:
        legs = (
            LegHint(right="C", action="buy", strike_hint="ATM", ratio=1),
            LegHint(right="C", action="sell", strike_hint="ATM+10", ratio=1),
        )
        candidates = tuple(
            build_stub_candidate(
                sleeve_id=self.id,
                underlying=symbol,
                rank=idx + 1,
                strategy_type="debit_spread",
                target_dte=75,
                legs=legs,
                features=state.features.get(symbol),
                n_live_trades=200,
            )
            for idx, symbol in enumerate(state.universe[:1])
        )
        return SleeveScanResult(candidates=candidates)


SCANNER: SleeveScanner = SleeveB3()


__all__ = ["SCANNER", "SleeveB3"]
