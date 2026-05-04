"""OptionsR universe definition for the M10 bulk pull.

The universe is split into three tiers driven by the Master Plan:

    SLEEVE_RESEARCH   11 names that drive the live signal-research sleeve.
    TOP_30_LIQUID     30 additional names that pad the universe to a tradable
                       breadth and round out factor exposures.
    TOP_5_INTRADAY    5 names that get the heavyweight intraday option-quote
                       backfill (storage cost is materially higher there, so
                       we restrict to the most liquid).

INTRADAY ⊂ FULL_UNIVERSE is enforced by ``_validate`` at import time so a
typo in either list fails fast rather than silently skipping work.
"""

from __future__ import annotations

from collections.abc import Sequence

SLEEVE_RESEARCH: tuple[str, ...] = (
    "SPY",
    "QQQ",
    "IWM",
    "NVDA",
    "MSFT",
    "AAPL",
    "GOOGL",
    "MU",
    "AMD",
    "META",
    "TSLA",
)

TOP_30_LIQUID: tuple[str, ...] = (
    "AMZN",
    "NFLX",
    "AVGO",
    "COST",
    "CRM",
    "ORCL",
    "ADBE",
    "CSCO",
    "INTC",
    "PYPL",
    "SHOP",
    "COIN",
    "PLTR",
    "SNOW",
    "UBER",
    "ABNB",
    "RBLX",
    "RIVN",
    "F",
    "BAC",
    "JPM",
    "GS",
    "XOM",
    "CVX",
    "GLD",
    "SLV",
    "USO",
    "TLT",
    "HYG",
    "VIX",
)

FULL_UNIVERSE: tuple[str, ...] = SLEEVE_RESEARCH + TOP_30_LIQUID

TOP_5_INTRADAY: tuple[str, ...] = ("SPY", "QQQ", "NVDA", "TSLA", "AAPL")


def _validate(full: Sequence[str], intraday: Sequence[str]) -> None:
    """Fail-fast invariants on the static universe."""
    if len(set(full)) != len(full):
        dupes = sorted({t for t in full if full.count(t) > 1})
        raise ValueError(f"FULL_UNIVERSE has duplicates: {dupes}")
    if len(full) != 41:
        raise ValueError(f"FULL_UNIVERSE must have 41 tickers, got {len(full)}")
    missing = [t for t in intraday if t not in full]
    if missing:
        raise ValueError(f"TOP_5_INTRADAY tickers not in FULL_UNIVERSE: {missing}")
    if len(intraday) != 5:
        raise ValueError(f"TOP_5_INTRADAY must have 5 tickers, got {len(intraday)}")


_validate(FULL_UNIVERSE, TOP_5_INTRADAY)


__all__ = [
    "FULL_UNIVERSE",
    "SLEEVE_RESEARCH",
    "TOP_30_LIQUID",
    "TOP_5_INTRADAY",
]
