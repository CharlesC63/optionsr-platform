"""Sleeve scanners — one module per OptionsR sleeve (12 total).

Each module exports a :class:`SleeveScanner`-conforming object named
``SCANNER`` so the dispatcher can register them by ID without each
sleeve carrying boilerplate registry plumbing.

Membership matches the 12 sleeves enumerated in
``OptionsR_Sleeve_Research_Plan_v1.md``:

A, A2, B1, B3, B4, MR, 0DTE, I39, I78, D, QB, M
"""

from __future__ import annotations

from optionsr_hypothesis.sleeves import (
    a,
    a2,
    b1,
    b3,
    b4,
    d,
    i39,
    i78,
    m,
    mr,
    qb,
    zerodte,
)
from optionsr_hypothesis.sleeves.base import (
    MarketState,
    RegimeBands,
    SleeveScanner,
    SleeveScanResult,
)


def all_scanners() -> dict[str, SleeveScanner]:
    """Return a mapping of ``sleeve_id → scanner`` for all 12 sleeves.

    Used by :class:`hypothesis.dispatcher.Dispatcher` at construction.
    """
    scanners: list[SleeveScanner] = [
        a.SCANNER,
        a2.SCANNER,
        b1.SCANNER,
        b3.SCANNER,
        b4.SCANNER,
        mr.SCANNER,
        zerodte.SCANNER,
        i39.SCANNER,
        i78.SCANNER,
        d.SCANNER,
        qb.SCANNER,
        m.SCANNER,
    ]
    return {s.id: s for s in scanners}


__all__ = [
    "MarketState",
    "RegimeBands",
    "SleeveScanResult",
    "SleeveScanner",
    "all_scanners",
]
