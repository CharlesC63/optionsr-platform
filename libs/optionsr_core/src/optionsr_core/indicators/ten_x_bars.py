"""10x Bars — DMI/ADX trend-state candle painter.

This is the parity validation indicator: the simplest math in the stack and
therefore the easiest to validate against the ThinkOrSwim CSV export.

Source math (from ``charles_tos_indicators_source.md`` section 5):

.. code-block:: text

    ADX = ADX(14)
    DI+ = DI+(14)
    DI- = DI-(14)

    long    = (DI+ > DI-) and (ADX > 20)   -> green candles  ( +1 )
    short   = (DI- > DI+) and (ADX > 20)   -> red candles    ( -1 )
    neutral                                 -> yellow candles (  0 )

    aVol         = SMA(volume, 20)
    pVol         = (volume - aVol[-1]) / aVol[-1] * 100
    volStrength  = pVol >= 50              -> cyan dot at hl2

Wilder's smoothing is used for ATR, +DM, -DM, and ADX. This matches
ThinkOrSwim's ``ADX``, ``DMI``, and ``ADXR`` standard implementations.

Implementation notes:

* Fully vectorized. No per-row Python loops on the hot path.
* Wilder's smoothing is a recurrence ``s[t] = s[t-1] - s[t-1]/n + x[t]``
  for the running sum form, equivalent to an EMA with ``alpha = 1/n``.
  We use ``Series.ewm(alpha=1/n, adjust=False).mean()`` which is
  ``s[t] = (1 - alpha) * s[t-1] + alpha * x[t]`` — that gives the EMA
  rather than the sum form. They are equivalent up to a constant factor
  for DI computation since DI is a ratio (DM_smoothed / TR_smoothed).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from optionsr_core.indicators._base import Indicator, IndicatorResult


@dataclass(frozen=True)
class TenXBarsParams:
    """Parameters for 10x Bars.

    Attributes:
        adx_period: Wilder's smoothing period for ADX, +DI, -DI. Default 14.
        adx_threshold: Minimum ADX to declare a trending bar. Default 20.
        volume_period: SMA window for the volume baseline. Default 20.
        volume_strength_pct: Percent above prior-bar SMA to flag a volume spike.
            Default 50 (i.e. volume >= 1.5 * prior SMA).
    """

    adx_period: int = 14
    adx_threshold: float = 20.0
    volume_period: int = 20
    volume_strength_pct: float = 50.0


def _wilder_smooth(s: pd.Series, period: int) -> pd.Series:
    """Wilder's smoothing as an EMA with alpha = 1/period.

    For DI computation, the EMA form is equivalent to the running-sum form
    that Wilder originally specified, since DI is the ratio
    ``smoothed(DM) / smoothed(TR)`` and both numerator and denominator scale
    by the same constant.
    """
    return s.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()


def _true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev_close = close.shift(1)
    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    return pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)


def _directional_movement(high: pd.Series, low: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Compute +DM and -DM per Wilder's definition (vectorized)."""
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    return (
        pd.Series(plus_dm, index=high.index, name="+DM"),
        pd.Series(minus_dm, index=high.index, name="-DM"),
    )


def compute_dmi_adx(df: pd.DataFrame, period: int = 14) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Compute +DI, -DI, ADX series for the given OHLC DataFrame.

    Args:
        df: DataFrame with ``high``, ``low``, ``close`` columns.
        period: Wilder smoothing period.

    Returns:
        ``(plus_di, minus_di, adx)`` — each a ``pd.Series`` aligned to the
        input index. The first ``period`` bars of ADX are NaN by construction.
    """
    high, low, close = df["high"], df["low"], df["close"]

    tr = _true_range(high, low, close)
    plus_dm, minus_dm = _directional_movement(high, low)

    atr = _wilder_smooth(tr, period)
    plus_dm_s = _wilder_smooth(plus_dm, period)
    minus_dm_s = _wilder_smooth(minus_dm, period)

    # Avoid divide-by-zero. ATR can be zero only on flat bars; both DIs
    # collapse to NaN in that case which propagates correctly.
    plus_di = 100.0 * (plus_dm_s / atr.replace(0.0, np.nan))
    minus_di = 100.0 * (minus_dm_s / atr.replace(0.0, np.nan))

    di_sum = plus_di + minus_di
    dx = 100.0 * (plus_di - minus_di).abs() / di_sum.replace(0.0, np.nan)
    adx = _wilder_smooth(dx, period)

    return plus_di, minus_di, adx


class TenXBars(Indicator):
    """10x Bars — DMI/ADX trend-state candle painter.

    Output values:
        +1 = long_green   (DI+ > DI-, ADX > threshold)
        -1 = short_red    (DI- > DI+, ADX > threshold)
         0 = neutral_yellow

    Metadata:
        ``volume_strength``: ``pd.Series[bool]`` — True when volume spike fires.
        ``adx``, ``plus_di``, ``minus_di``: the underlying DMI/ADX series.
    """

    name = "10x Bars"

    def __init__(self, params: TenXBarsParams | None = None) -> None:
        self.params = params or TenXBarsParams()

    def compute(self, df: pd.DataFrame) -> IndicatorResult:
        self._validate_ohlcv(df)
        p = self.params

        plus_di, minus_di, adx = compute_dmi_adx(df, period=p.adx_period)

        long_mask = (plus_di > minus_di) & (adx > p.adx_threshold)
        short_mask = (minus_di > plus_di) & (adx > p.adx_threshold)

        # +1 long, -1 short, 0 neutral. Vectorized via np.select.
        values = pd.Series(
            np.select([long_mask, short_mask], [1, -1], default=0),
            index=df.index,
            dtype="int8",
            name="ten_x_bars",
        )
        # Bars before ADX is defined should be neutral by convention,
        # since there is no trend information yet.
        values = values.where(adx.notna(), other=0).astype("int8")

        # Volume strength: pVol = (volume - aVol[t-1]) / aVol[t-1] * 100
        # Note the lookback on the SMA — TOS uses prior-bar SMA, not current.
        a_vol = df["volume"].rolling(window=p.volume_period, min_periods=p.volume_period).mean()
        a_vol_prev = a_vol.shift(1)
        with np.errstate(divide="ignore", invalid="ignore"):
            p_vol = (df["volume"] - a_vol_prev) / a_vol_prev * 100.0
        volume_strength = (p_vol >= p.volume_strength_pct).fillna(False).astype(bool)
        volume_strength.name = "volume_strength"

        return IndicatorResult(
            name=self.name,
            values=values,
            metadata={
                "volume_strength": volume_strength,
                "adx": adx,
                "plus_di": plus_di,
                "minus_di": minus_di,
                "p_vol": p_vol,
            },
            params={
                "adx_period": p.adx_period,
                "adx_threshold": p.adx_threshold,
                "volume_period": p.volume_period,
                "volume_strength_pct": p.volume_strength_pct,
            },
        )
