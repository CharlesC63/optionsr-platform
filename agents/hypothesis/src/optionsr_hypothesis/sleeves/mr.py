"""Sleeve MR — Pure Mean Reversion.

Sleeve Research Plan §2.2. Iron condors / iron butterflies sold into
neutral, normal-vol regimes with neutral breadth and positive GEX.
Target ~14 DTE; Risk caps net delta at near-zero.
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
class SleeveMR:
    """Pure mean-reversion scanner (stub)."""

    id: str = "MR"
    applicable_regimes: tuple[RegimeBands, ...] = (
        RegimeBands(trend="neutral", vol_level="normal", breadth="neutral", gex="positive"),
        RegimeBands(trend="neutral", vol_level="low", breadth="neutral", gex="positive"),
    )

    def scan(self, state: MarketState) -> SleeveScanResult:
        legs = (
            LegHint(right="P", action="sell", strike_hint="ATM-5", ratio=1),
            LegHint(right="P", action="buy", strike_hint="ATM-10", ratio=1),
            LegHint(right="C", action="sell", strike_hint="ATM+5", ratio=1),
            LegHint(right="C", action="buy", strike_hint="ATM+10", ratio=1),
        )
        candidates = tuple(
            build_stub_candidate(
                sleeve_id=self.id,
                underlying=symbol,
                rank=idx + 1,
                strategy_type="iron_condor",
                target_dte=14,
                legs=legs,
                features=state.features.get(symbol),
                n_live_trades=110,
            )
            for idx, symbol in enumerate(state.universe[:1])
        )
        return SleeveScanResult(candidates=candidates)


SCANNER: SleeveScanner = SleeveMR()


__all__ = ["SCANNER", "SleeveMR"]
