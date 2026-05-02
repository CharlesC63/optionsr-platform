"""Momentum Continuation — BB extreme + MACD histogram + volume.

Source math (reverse-engineered TOS source in
``charles_tos_indicators_source.md`` section 2):

.. code-block:: text

    sDev        = StDev(close, 20)
    ML          = SMA(close, 20)
    LowerBand   = ML - 2*sDev
    UpperBand   = ML + 2*sDev
    Value       = EMA(close, 12) - EMA(close, 26)   # MACD line
    Avg         = EMA(Value, 9)                     # MACD signal
    Diff        = Value - Avg                       # MACD histogram
    VA          = SMA(volume, 20)

    long  = close >= UpperBand AND Diff >  0 AND volume > 1.3 * VA
    short = close <= LowerBand AND Diff <  0 AND volume > 1.3 * VA

Parameter rationale:
    The TOS source originally uses ``PH <= 5`` (bars-since-last-touch of
    upper BB) plus ``volume > VA(50)`` and ``Diff >= 0``. The
    OptionsR-side spec (parent-task brief) tightens this to "close at or
    through the band right now" + "non-trivial volume surge (>1.3x)" +
    "histogram strictly positive". The 1.3x volume multiplier and the
    20-bar volume window were specified by the task brief; the BB(20, 2)
    and MACD(12, 26, 9) periods are the standard defaults the TOS source
    uses verbatim.

Implementation notes:
    * Vectorized. No bar loops.
    * Bollinger Bands use the population standard deviation (``ddof=0``)
      — matches TOS ``StDev`` default.
    * MACD uses ``ewm(span=N, adjust=False)`` — matches TOS ``ExpAverage``.
    * The volume average is the *prior* bar's SMA(20). This avoids the
      degenerate case where today's huge volume inflates VA itself,
      making it harder to clear ``1.3 * VA`` than it should be.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from optionsr_core.indicators._base import Indicator, IndicatorResult


@dataclass(frozen=True)
class MomentumContinuationParams:
    """Parameters for Momentum Continuation.

    Attributes:
        bb_period: Bollinger Bands SMA / StDev window. Default 20.
        bb_std: Bollinger Bands standard deviation multiplier. Default 2.0.
        macd_fast: MACD fast EMA span. Default 12.
        macd_slow: MACD slow EMA span. Default 26.
        macd_signal: MACD signal EMA span. Default 9.
        volume_period: SMA window for the volume baseline. Default 20.
        volume_multiplier: Volume must exceed ``multiplier * SMA(vol, N)``
            for the signal to fire. Default 1.3.
    """

    bb_period: int = 20
    bb_std: float = 2.0
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    volume_period: int = 20
    volume_multiplier: float = 1.3


def _ema(s: pd.Series, span: int) -> pd.Series:
    return s.ewm(span=span, adjust=False, min_periods=span).mean()


class MomentumContinuation(Indicator):
    """Momentum Continuation — fires WITH the breakout, not fading it.

    Output values:
        +1 = long continuation  (close at/above upper BB, MACD hist > 0, volume surge)
        -1 = short continuation (close at/below lower BB, MACD hist < 0, volume surge)
         0 = no signal

    Metadata:
        ``bb_upper``, ``bb_lower``: Bollinger Bands.
        ``macd_hist``: MACD histogram (Value - Avg).
        ``volume_avg20``: rolling SMA of volume (period = ``volume_period``).
    """

    name = "Momentum Continuation"

    def __init__(self, params: MomentumContinuationParams | None = None) -> None:
        self.params = params or MomentumContinuationParams()

    def compute(self, df: pd.DataFrame) -> IndicatorResult:
        self._validate_ohlcv(df)
        p = self.params

        close = df["close"].astype(float)
        volume = df["volume"].astype(float)

        # Bollinger Bands (population StDev — TOS default).
        ml = close.rolling(window=p.bb_period, min_periods=p.bb_period).mean()
        sd = close.rolling(window=p.bb_period, min_periods=p.bb_period).std(ddof=0)
        bb_upper = ml + p.bb_std * sd
        bb_lower = ml - p.bb_std * sd

        # MACD histogram.
        macd_line = _ema(close, p.macd_fast) - _ema(close, p.macd_slow)
        macd_signal = _ema(macd_line, p.macd_signal)
        macd_hist = macd_line - macd_signal

        # Volume average — use prior bar's SMA so today's volume doesn't
        # inflate its own benchmark.
        volume_avg = volume.rolling(window=p.volume_period, min_periods=p.volume_period).mean()
        volume_avg_prev = volume_avg.shift(1)
        volume_threshold = p.volume_multiplier * volume_avg_prev

        long_mask = (close >= bb_upper) & (macd_hist > 0) & (volume > volume_threshold)
        short_mask = (close <= bb_lower) & (macd_hist < 0) & (volume > volume_threshold)

        values = pd.Series(
            np.select([long_mask.fillna(False), short_mask.fillna(False)], [1, -1], default=0),
            index=df.index,
            dtype="int8",
            name="momentum_continuation",
        )

        # Series naming for downstream inspection.
        bb_upper.name = "bb_upper"
        bb_lower.name = "bb_lower"
        macd_hist.name = "macd_hist"
        volume_avg.name = "volume_avg20"

        return IndicatorResult(
            name=self.name,
            values=values,
            metadata={
                "bb_upper": bb_upper,
                "bb_lower": bb_lower,
                "macd_hist": macd_hist,
                "volume_avg20": volume_avg,
            },
            params={
                "bb_period": p.bb_period,
                "bb_std": p.bb_std,
                "macd_fast": p.macd_fast,
                "macd_slow": p.macd_slow,
                "macd_signal": p.macd_signal,
                "volume_period": p.volume_period,
                "volume_multiplier": p.volume_multiplier,
            },
        )
