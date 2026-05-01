"""Sleeve B4 — Reserved Slot (succeeded by Sleeve QB).

Per Sleeve Research Plan §2.6 the underspecified B4 design was elevated
into the fully-specified Sleeve QB (Quick Bearish Mean Reversion).
B4 is preserved here as a separate scanner module so that:

1. The 12-sleeve plugin surface in Master Plan v2 §2.3 stays intact.
2. Future research that revives a distinct B4 (e.g. multi-day fade, the
   original generic "post-bounce short") has a dedicated home.

This stub returns *zero* candidates by default — its
``applicable_regimes`` is intentionally empty so the dispatcher always
considers it dormant. It is still wired through every test path so the
plugin contract is enforced.
"""

from __future__ import annotations

from dataclasses import dataclass

from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveScanner,
    SleeveScanResult,
)


@dataclass(frozen=True)
class SleeveB4:
    """B4 reserved slot — always dormant until research revives it."""

    id: str = "B4"
    applicable_regimes: tuple[RegimeBands, ...] = ()

    def scan(self, _state: MarketState) -> SleeveScanResult:
        # Always returns no candidates; QB handles the bearish-fade logic.
        return SleeveScanResult()


SCANNER: SleeveScanner = SleeveB4()


__all__ = ["SCANNER", "SleeveB4"]
