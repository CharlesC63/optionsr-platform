"""Sleeve M — Macro Index Overlay (Phase 4+ candidate).

Sleeve Research Plan §3. Long SPX calls/puts at 60-90 DTE conditioned on
the M-Breadth-Ensemble across [10,20,60,120,252]. Only enters live
research after fund equity > $50K and the swing book has 1+ year live
history — until then this scanner is gated to ``research`` mode and
emits zero candidates by default.

The stub treats Sleeve M as *DORMANT until activated*: scanner returns
zero candidates regardless of regime. The plugin contract (id +
applicable_regimes + scan) is still provided so the dispatcher and
tests cover all 12 sleeves uniformly.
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
class SleeveM:
    """Macro index overlay scanner (stub — Phase 4+ dormant)."""

    id: str = "M"
    # Pre-declares regimes for the day Sleeve M graduates. Until then,
    # scan() returns nothing so the dispatcher can keep the plugin live
    # without producing candidates.
    applicable_regimes: tuple[RegimeBands, ...] = (
        RegimeBands(trend="bull", vol_level="low", breadth="expanding", gex="any"),
        RegimeBands(trend="bull", vol_level="normal", breadth="expanding", gex="any"),
        RegimeBands(trend="bear", vol_level="normal", breadth="contracting", gex="any"),
    )

    def scan(self, _state: MarketState) -> SleeveScanResult:
        # Sleeve M is research-only until the fund matures past Phase 4.
        return SleeveScanResult()


SCANNER: SleeveScanner = SleeveM()


__all__ = ["SCANNER", "SleeveM"]
