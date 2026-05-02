"""Strict EMA Fibonacci Stack indicator.

Computes the canonical 6-EMA Fibonacci stack `[8, 13, 21, 34, 55, 89]` and
reports stack alignment + slope per bar. This is the entry-trigger filter
used by Sleeve A (separate from the B3-Ensemble score).

Phase 1.1 — addresses cross-cutting follow-up #3 from
``optionsr_logs/decisions/2026-05-01_sleeve_a_design_locks.md``.

Design notes:

* Bullish stack: ``close > EMA8 > EMA13 > EMA21 > EMA34 > EMA55 > EMA89``,
  AND every EMA rising vs prior bar.
* Bearish stack: same chain inverted (close < ... < EMA89), all falling.
* The stack is strict — partial alignment does not fire. Strictness is the
  whole point of the Fib stack as an entry filter.
* This indicator complements (does not replace) the trend-ensemble lookback
  set ``[20, 60, 120, 252]`` used by the multi-lookback agreement gate.

References:
* Carter, John (2012) "Mastering the Trade" — popularized the 8/13/21/34/55/89
  Fib EMA stack in equity index futures.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

import pandas as pd

FIB_LOOKBACKS: tuple[int, ...] = (8, 13, 21, 34, 55, 89)
StackState = Literal["bull", "bear", "mixed", "none"]


@dataclass(frozen=True)
class FibStack:
    """Per-bar EMA Fib stack reading.

    Attributes:
        state: ``"bull"`` (aligned and rising), ``"bear"`` (aligned and
            falling), ``"mixed"`` (partial), or ``"none"`` (insufficient bars).
        emas: Dict {lookback: EMA value}.
        all_rising: True iff every EMA's diff > 0 at this bar.
        all_falling: True iff every EMA's diff < 0 at this bar.
        bull_aligned: ``close > EMA8 > EMA13 > EMA21 > EMA34 > EMA55 > EMA89``.
        bear_aligned: inverse chain.
    """

    state: StackState
    emas: dict[int, float]
    all_rising: bool
    all_falling: bool
    bull_aligned: bool
    bear_aligned: bool


class EmaFibStack:
    """Compute strict EMA Fib stack per bar.

    Example:
        >>> ind = EmaFibStack()
        >>> stacks = ind.compute(bars)
        >>> for ts, s in stacks.items():
        ...     if s.state == "bull":
        ...         print(ts, "bullish stack")
    """

    def __init__(self, lookbacks: tuple[int, ...] = FIB_LOOKBACKS) -> None:
        self.lookbacks = tuple(sorted(lookbacks))

    def compute(self, bars: pd.DataFrame) -> dict[pd.Timestamp, FibStack]:
        """Compute Fib-stack reading per bar.

        Args:
            bars: DataFrame with ``close`` column, indexed by timestamp.

        Returns:
            Dict mapping timestamp -> :class:`FibStack`.

        Raises:
            ValueError: If ``close`` column missing.
        """
        if "close" not in bars.columns:
            raise ValueError("EmaFibStack.compute: bars missing 'close' column")

        close = bars["close"]
        emas = {n: close.ewm(span=n, adjust=False).mean() for n in self.lookbacks}

        # Vectorized rising/falling per lookback.
        rising = {n: emas[n].diff() > 0 for n in self.lookbacks}
        falling = {n: emas[n].diff() < 0 for n in self.lookbacks}

        all_rising_series = pd.concat(list(rising.values()), axis=1).all(axis=1)
        all_falling_series = pd.concat(list(falling.values()), axis=1).all(axis=1)

        # Bullish chain: close > ema8 > ema13 > ema21 > ema34 > ema55 > ema89
        sorted_lb = self.lookbacks  # already sorted ascending
        bull_chain = close > emas[sorted_lb[0]]
        bear_chain = close < emas[sorted_lb[0]]
        for prev, curr in pairwise(sorted_lb):
            bull_chain = bull_chain & (emas[prev] > emas[curr])
            bear_chain = bear_chain & (emas[prev] < emas[curr])

        out: dict[pd.Timestamp, FibStack] = {}
        for ts in close.index:
            ema_at = {n: float(emas[n].loc[ts]) for n in self.lookbacks}
            ar = bool(all_rising_series.loc[ts]) if ts in all_rising_series.index else False
            af = bool(all_falling_series.loc[ts]) if ts in all_falling_series.index else False
            ba = bool(bull_chain.loc[ts]) if ts in bull_chain.index else False
            be = bool(bear_chain.loc[ts]) if ts in bear_chain.index else False
            if ba and ar:
                state: StackState = "bull"
            elif be and af:
                state = "bear"
            elif ba or be:
                state = "mixed"
            else:
                state = "none"
            out[ts] = FibStack(
                state=state,
                emas=ema_at,
                all_rising=ar,
                all_falling=af,
                bull_aligned=ba,
                bear_aligned=be,
            )
        return out
