"""Reversal Signals — HOLB / LOHB at 21-bar extremes.

This is the swing-reversal indicator that fires on a single-bar
exhaustion pattern at a rolling 21-bar high or low.

Pattern definitions (from the parent task brief — these supersede the
shorter pseudocode in ``charles_tos_indicators_source.md`` section 3,
which was a sketch of an earlier TOS variant):

.. code-block:: text

    extreme_high_21 = Highest(high, 21)
    extreme_low_21  = Lowest(low, 21)

    HOLB (Higher-Open-Lower-Body) at 21-bar high  → short reversal:
        high  == extreme_high_21
        open  >  prev_close
        close <  open
        close <= prev_high

    LOHB (Lower-Open-Higher-Body) at 21-bar low   → long reversal:
        low   == extreme_low_21
        open  <  prev_close
        close >  open
        close >= prev_low

Output values:
    +1 = long reversal  (LOHB at 21-bar low)
    -1 = short reversal (HOLB at 21-bar high)
     0 = no signal

Parameter rationale:
    The 21-bar lookback comes directly from the TOS source. The pattern
    defines a "trapped longs/shorts" candle: a gap-aligned open that
    fails through the prior bar's high/low. We default ``lookback=21``
    and expose it as a parameter for sleeve-level sweeps.

Implementation notes:
    * Vectorized. ``rolling(21).max()`` / ``rolling(21).min()`` — no loops.
    * The ``Highest(high, 21)`` is *inclusive of the current bar* per
      standard TOS ``Highest(series, length)`` semantics — that's how a
      bar can equal the rolling max on its own bar.
    * Ties (current bar exactly equals the prior 21-bar high) count.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from optionsr_core.indicators._base import Indicator, IndicatorResult


@dataclass(frozen=True)
class ReversalSignalsParams:
    """Parameters for Reversal Signals.

    Attributes:
        lookback: Window for the rolling high / low extreme. Default 21.
    """

    lookback: int = 21


class ReversalSignals(Indicator):
    """Reversal Signals — HOLB/LOHB at 21-bar extremes.

    Output values:
        +1 = long reversal  (LOHB at 21-bar low)
        -1 = short reversal (HOLB at 21-bar high)
         0 = no signal

    Metadata:
        ``extreme_high_21``: rolling max of high over ``lookback`` bars.
        ``extreme_low_21``:  rolling min of low over ``lookback`` bars.
    """

    name = "Reversal Signals"

    def __init__(self, params: ReversalSignalsParams | None = None) -> None:
        self.params = params or ReversalSignalsParams()

    def compute(self, df: pd.DataFrame) -> IndicatorResult:
        self._validate_ohlcv(df)
        p = self.params
        n = p.lookback

        open_ = df["open"].astype(float)
        high = df["high"].astype(float)
        low = df["low"].astype(float)
        close = df["close"].astype(float)

        extreme_high = high.rolling(window=n, min_periods=n).max()
        extreme_low = low.rolling(window=n, min_periods=n).min()

        prev_close = close.shift(1)
        prev_high = high.shift(1)
        prev_low = low.shift(1)

        # HOLB at 21-bar high → short reversal (-1).
        short_mask = (
            (high == extreme_high) & (open_ > prev_close) & (close < open_) & (close <= prev_high)
        )

        # LOHB at 21-bar low → long reversal (+1).
        long_mask = (
            (low == extreme_low) & (open_ < prev_close) & (close > open_) & (close >= prev_low)
        )

        # Mutually exclusive in practice; if both ever fire on the same
        # bar (degenerate flat-day case), prefer "no signal" — that is
        # how ``np.select`` works with a default of 0 only when neither
        # condition is true. Here both can technically be true on bars
        # with high == low (zero-range bar). Treat that as neutral.
        both = long_mask & short_mask
        long_mask = long_mask & ~both
        short_mask = short_mask & ~both

        values = pd.Series(
            np.select(
                [long_mask.fillna(False), short_mask.fillna(False)],
                [1, -1],
                default=0,
            ),
            index=df.index,
            dtype="int8",
            name="reversal_signals",
        )

        extreme_high.name = "extreme_high_21"
        extreme_low.name = "extreme_low_21"

        return IndicatorResult(
            name=self.name,
            values=values,
            metadata={
                "extreme_high_21": extreme_high,
                "extreme_low_21": extreme_low,
            },
            params={"lookback": p.lookback},
        )
