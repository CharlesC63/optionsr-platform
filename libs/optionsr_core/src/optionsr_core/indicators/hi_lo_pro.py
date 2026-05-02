"""Hi/Lo Pro — multi-threshold StochasticFull ladder.

Source math (from ``charles_tos_indicators_source.md`` section 6):

.. code-block:: text

    SlowK, SlowD = StochasticFull(over_bought=80, over_sold=20,
                                  K_period=14, D_period=3,
                                  averageType=EMA, slowing=3)

    Charles's TOS indicator fires arrows at 10 separate OB / 10 separate OS
    levels. Each level is an early/mid/late stage signal used as confluence
    with other indicators.

This module collapses the 10-level ladder into the 5-band classification
requested by the OptionsR task spec. The bands are:

    +2  OB_EXTREME    %D > 95         deep overbought
    +1  OB            80 < %D <= 95   overbought
     0  MIDDLE        20 <= %D <= 80  neutral
    -1  OS            5 <= %D < 20    oversold
    -2  OS_EXTREME    %D < 5          deep oversold

Parameter rationale:
    The TOS source code itself only exposes the StochasticFull(80, 20, ...)
    invocation and the ten OB/OS arrow levels. The five-band classification
    here is OptionsR's canonical compression. Defaults:

    - ``k_period=14``, ``d_period=3``, ``slowing=3``: textbook StochasticFull.
      The TOS source comment line ``StochasticFull(80, 20, P1, 3, EMA, P3=3)``
      uses ``P1`` (k_period) and ``P3=3`` (slowing); we default ``P1=14`` —
      the conventional lookback that matches TOS's default StochasticFull
      preset for daily charts.
    - ``ob_extreme=95``, ``ob=80``, ``os=20``, ``os_extreme=5``: standard
      StochasticFull extreme levels. The TOS ladder spans from ~29-31 to
      ~66-72 inside the OB/OS regions; the 5/95 outer thresholds keep our
      EXTREME band reserved for the deep-end signals (TOS's OB10 / OS10
      class) while OB/OS captures the mid-ladder zone.
    - Average type: EMA (matches TOS preset ``averageType=EMA``).

The secondary StochFull(28, 5) series is exposed in metadata so callers can
build their own ladder logic on top — Charles's discretionary read often
uses two stochastic timeframes simultaneously.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from optionsr_core.indicators._base import Indicator, IndicatorResult


@dataclass(frozen=True)
class HiLoProParams:
    """Parameters for Hi/Lo Pro.

    Attributes:
        k_period_fast: Lookback for the fast StochasticFull %K. Default 14.
        d_period_fast: Smoothing for the fast StochasticFull %D. Default 3.
        slowing_fast: Slowing factor for the fast %K (P3 in TOS). Default 3.
        k_period_slow: Lookback for the slow StochasticFull %K. Default 28.
        d_period_slow: Smoothing for the slow StochasticFull %D. Default 5.
        slowing_slow: Slowing factor for the slow %K. Default 3.
        ob_extreme: Upper threshold for the OB_EXTREME band. Default 95.
        ob: Upper threshold for the OB band. Default 80.
        os_: Lower threshold for the OS band. Default 20. (``os`` is reserved.)
        os_extreme: Lower threshold for the OS_EXTREME band. Default 5.
    """

    k_period_fast: int = 14
    d_period_fast: int = 3
    slowing_fast: int = 3
    k_period_slow: int = 28
    d_period_slow: int = 5
    slowing_slow: int = 3
    ob_extreme: float = 95.0
    ob: float = 80.0
    os_: float = 20.0
    os_extreme: float = 5.0


def _ema(s: pd.Series, span: int) -> pd.Series:
    return s.ewm(span=span, adjust=False, min_periods=span).mean()


def stochastic_full(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    k_period: int,
    d_period: int,
    slowing: int,
) -> tuple[pd.Series, pd.Series]:
    """Compute StochasticFull (%K_slow, %D) using EMA smoothing.

    The TOS implementation uses ``averageType=EMA`` for both the slowing of
    %K_fast into %K_slow and for the %D smoothing.

    Args:
        high: High price series.
        low: Low price series.
        close: Close price series.
        k_period: %K lookback.
        d_period: %D smoothing length.
        slowing: %K slowing length.

    Returns:
        ``(k_slow, d)`` — both ``pd.Series`` aligned to the input index. The
        first ``k_period - 1`` bars of %K_fast are NaN; smoothing extends the
        warmup further.
    """
    lowest_low = low.rolling(window=k_period, min_periods=k_period).min()
    highest_high = high.rolling(window=k_period, min_periods=k_period).max()
    span = highest_high - lowest_low
    # Avoid divide-by-zero on flat windows; produce NaN which propagates.
    k_fast = 100.0 * (close - lowest_low) / span.replace(0.0, np.nan)
    k_slow = _ema(k_fast, slowing)
    d = _ema(k_slow, d_period)
    return k_slow, d


class HiLoPro(Indicator):
    """Hi/Lo Pro — 5-band StochasticFull classifier.

    Output values (``int8``):
        +2 = OB_EXTREME   (%D > ob_extreme)
        +1 = OB           (ob < %D <= ob_extreme)
         0 = MIDDLE       (os_ <= %D <= ob)
        -1 = OS           (os_extreme <= %D < os_)
        -2 = OS_EXTREME   (%D < os_extreme)

    Bars before %D is defined are coded as 0 (MIDDLE) by convention since no
    classification is possible.

    Metadata:
        ``stoch_full_14`` (``%D`` of fast StochFull),
        ``stoch_full_28`` (``%D`` of slow StochFull),
        ``stoch_k_fast`` (``%K_slow`` of fast StochFull),
        ``stoch_k_slow`` (``%K_slow`` of slow StochFull),
        ``band_str`` — ``pd.Series[str]`` with human-readable labels:
        one of ``"OB_EXTREME"``, ``"OB"``, ``"MIDDLE"``, ``"OS"``,
        ``"OS_EXTREME"``, ``"NONE"`` (during warmup).
    """

    name = "Hi/Lo Pro"

    def __init__(self, params: HiLoProParams | None = None) -> None:
        self.params = params or HiLoProParams()

    def compute(self, df: pd.DataFrame) -> IndicatorResult:
        self._validate_ohlcv(df)
        p = self.params

        high = df["high"]
        low = df["low"]
        close = df["close"]

        k_fast, d_fast = stochastic_full(
            high, low, close, p.k_period_fast, p.d_period_fast, p.slowing_fast
        )
        k_slow, d_slow = stochastic_full(
            high, low, close, p.k_period_slow, p.d_period_slow, p.slowing_slow
        )

        # Primary classification keys off the fast %D (matches TOS preset).
        d = d_fast

        ob_extreme_mask = d > p.ob_extreme
        ob_mask = (d > p.ob) & ~ob_extreme_mask
        os_extreme_mask = d < p.os_extreme
        os_mask = (d < p.os_) & ~os_extreme_mask

        values = pd.Series(
            np.select(
                [ob_extreme_mask, ob_mask, os_mask, os_extreme_mask],
                [2, 1, -1, -2],
                default=0,
            ),
            index=df.index,
            dtype="int8",
            name="hi_lo_pro",
        )
        # Warmup bars (NaN %D) → MIDDLE (0) by convention.
        values = values.where(d.notna(), other=0).astype("int8")

        # Human-readable labels.
        label_map = {2: "OB_EXTREME", 1: "OB", 0: "MIDDLE", -1: "OS", -2: "OS_EXTREME"}
        band_str = values.map(label_map).astype("string")
        # Re-mark warmup bars as NONE for clarity.
        band_str = band_str.where(d.notna(), other="NONE")
        band_str.name = "band_str"

        return IndicatorResult(
            name=self.name,
            values=values,
            metadata={
                "stoch_full_14": d_fast.rename("stoch_full_14"),
                "stoch_full_28": d_slow.rename("stoch_full_28"),
                "stoch_k_fast": k_fast.rename("stoch_k_fast"),
                "stoch_k_slow": k_slow.rename("stoch_k_slow"),
                "band_str": band_str,
            },
            params={
                "k_period_fast": p.k_period_fast,
                "d_period_fast": p.d_period_fast,
                "slowing_fast": p.slowing_fast,
                "k_period_slow": p.k_period_slow,
                "d_period_slow": p.d_period_slow,
                "slowing_slow": p.slowing_slow,
                "ob_extreme": p.ob_extreme,
                "ob": p.ob,
                "os_": p.os_,
                "os_extreme": p.os_extreme,
            },
        )
