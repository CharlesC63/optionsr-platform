"""Squeeze Ultra — graduated TTM squeeze + EMA-stack composite.

Source math (from ``charles_tos_indicators_source.md`` section 7):

.. code-block:: text

    Length        = 13 (intraday) or 21 (daily+).  Default 21.
    UpperBB       = EMA(close, length) + 2.0 * StDev(close, length)
    LowerBB       = EMA(close, length) - 2.0 * StDev(close, length)
    shift         = EMA(TrueRange, length)

    Upper_KC_Low  = SMA(close, length) + shift * 2.0   // wide KC
    Upper_KC_Mid  = SMA(close, length) + shift * 1.5   // mid  KC
    Upper_KC_High = SMA(close, length) + shift * 1.0   // tight KC
    (mirrored for the lower bands)

    BolKelDeltaL  = UpperBB - Upper_KC_Low
    BolKelDeltaM  = UpperBB - Upper_KC_Mid
    BolKelDeltaH  = UpperBB - Upper_KC_High

    squeezeType =
        3  if BolKelDeltaH <= 0   // BB inside tightest KC — HIGH compression
        2  if BolKelDeltaM <= 0   // BB inside mid KC      — MID  compression  (ideal)
        1  if BolKelDeltaL <= 0   // BB inside widest KC   — LOW  compression
        0  otherwise              // no squeeze

    EMA8         = EMA(close, 8)
    EMA13        = EMA(close, 13)
    EMA21        = EMA(close, 21)

    isBullish    = EMA8  > EMA13 and EMA13 > EMA21      // stack aligned
    isSlopingUp  = EMA13 > EMA13[1] and EMA21 > EMA21[1] // both sloping up

    idealSqueezeLong = isBullish AND isSlopingUp AND squeezeType == 2

The TOS source only defines an ``idealSqueeze`` long signal. OptionsR mirrors
the construction for shorts: ``isBearish = EMA8 < EMA13 < EMA21`` and
``isSlopingDown = EMA13 < EMA13[1] AND EMA21 < EMA21[1]``.

Parameter rationale:
    - ``length=21``: TOS source comments specify ``length = 13 if intraday
      else 21``. Daily is the canonical OptionsR research timeframe.
    - ``bb_mult=2.0``: standard Bollinger band multiplier; matches TOS.
    - ``kc_mult_low=2.0``, ``kc_mult_mid=1.5``, ``kc_mult_high=1.0``: exact
      values from the TOS EasyLanguage source.
    - ``ema_short=8``, ``ema_mid=13``, ``ema_long=21``: exact from the source.
    - ``slope_lookback=1``: source uses ``EMA13 > EMA13[1]`` and
      ``EMA21 > EMA21[1]`` — single-bar slope. We expose this as a parameter
      in case research wants a longer slope confirmation, defaulting to 1.

Output values:
    +1 = ideal_squeeze_long   (mid squeeze + bullish stack + slope up)
    -1 = ideal_squeeze_short  (mid squeeze + bearish stack + slope down)
     0 = none

Metadata:
    ``ema_8``, ``ema_13``, ``ema_21`` — the three EMA series.
    ``bb_upper``, ``bb_lower`` — Bollinger bands.
    ``keltner_upper``, ``keltner_lower`` — mid Keltner channel (1.5x ATR).
    ``squeeze_type`` — int8 series in ``{0, 1, 2, 3}`` per the TOS scheme.
    ``stack_long`` — bool series, EMA8>EMA13>EMA21 AND both sloping up.
    ``stack_short`` — bool series, EMA8<EMA13<EMA21 AND both sloping down.
    ``state_str`` — string label: ``"IDEAL_LONG"``, ``"IDEAL_SHORT"``,
        ``"SQUEEZE"`` (compressed but stack not aligned), ``"NONE"``.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from optionsr_core.indicators._base import Indicator, IndicatorResult


@dataclass(frozen=True)
class SqueezeUltraParams:
    """Parameters for Squeeze Ultra.

    Attributes:
        length: Lookback for BB / Keltner / TR-EMA. Default 21.
        bb_mult: Bollinger band standard-deviation multiplier. Default 2.0.
        kc_mult_low: Wide Keltner multiplier (low compression). Default 2.0.
        kc_mult_mid: Mid Keltner multiplier (ideal compression). Default 1.5.
        kc_mult_high: Tight Keltner multiplier (high compression). Default 1.0.
        ema_short: Short EMA length for the stack. Default 8.
        ema_mid: Mid EMA length for the stack. Default 13.
        ema_long: Long EMA length for the stack. Default 21.
        slope_lookback: Bars over which both EMAs must rise (or fall) to
            count as sloping. Default 1 (matches TOS ``EMA[1]`` reference).
    """

    length: int = 21
    bb_mult: float = 2.0
    kc_mult_low: float = 2.0
    kc_mult_mid: float = 1.5
    kc_mult_high: float = 1.0
    ema_short: int = 8
    ema_mid: int = 13
    ema_long: int = 21
    slope_lookback: int = 1


def _ema(s: pd.Series, length: int) -> pd.Series:
    return s.ewm(span=length, adjust=False, min_periods=length).mean()


def _sma(s: pd.Series, length: int) -> pd.Series:
    return s.rolling(window=length, min_periods=length).mean()


def _true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev_close = close.shift(1)
    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    return pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)


def compute_squeeze_type(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    length: int,
    bb_mult: float,
    kc_mult_low: float,
    kc_mult_mid: float,
    kc_mult_high: float,
) -> tuple[pd.Series, pd.Series, pd.Series, pd.Series, pd.Series]:
    """Return ``(squeeze_type, bb_upper, bb_lower, kc_upper_mid, kc_lower_mid)``.

    ``squeeze_type`` is the int8 graduated tightness label per TOS:
    ``0`` = no squeeze, ``1`` = low (BB ⊆ widest KC), ``2`` = mid (BB ⊆ mid
    KC, ideal), ``3`` = high (BB ⊆ tightest KC). Higher numbers strictly
    imply lower numbers; we encode the maximum tightness reached.
    """
    ema_close = _ema(close, length)
    sma_close = _sma(close, length)
    std_close = close.rolling(window=length, min_periods=length).std(ddof=0)
    tr = _true_range(high, low, close)
    shift = _ema(tr, length)

    bb_upper = ema_close + bb_mult * std_close
    bb_lower = ema_close - bb_mult * std_close

    kc_upper_low = sma_close + kc_mult_low * shift
    kc_upper_mid = sma_close + kc_mult_mid * shift
    kc_upper_high = sma_close + kc_mult_high * shift
    kc_lower_mid = sma_close - kc_mult_mid * shift

    delta_low = bb_upper - kc_upper_low
    delta_mid = bb_upper - kc_upper_mid
    delta_high = bb_upper - kc_upper_high

    squeeze_type = pd.Series(
        np.select(
            [delta_high <= 0, delta_mid <= 0, delta_low <= 0],
            [3, 2, 1],
            default=0,
        ),
        index=close.index,
        dtype="int8",
        name="squeeze_type",
    )
    # During warmup any of the inputs may be NaN → squeeze_type collapses to
    # 0 by ``np.select`` default. Force NaN-aware: any NaN inputs yield 0
    # already, which is fine semantically (no compression detected yet).

    return squeeze_type, bb_upper, bb_lower, kc_upper_mid, kc_lower_mid


class SqueezeUltra(Indicator):
    """Squeeze Ultra — graduated TTM squeeze + EMA-stack composite.

    See module docstring for the full math and parameter rationale.
    """

    name = "Squeeze Ultra"

    def __init__(self, params: SqueezeUltraParams | None = None) -> None:
        self.params = params or SqueezeUltraParams()

    def compute(self, df: pd.DataFrame) -> IndicatorResult:
        self._validate_ohlcv(df)
        p = self.params

        high, low, close = df["high"], df["low"], df["close"]

        squeeze_type, bb_upper, bb_lower, kc_upper, kc_lower = compute_squeeze_type(
            high,
            low,
            close,
            p.length,
            p.bb_mult,
            p.kc_mult_low,
            p.kc_mult_mid,
            p.kc_mult_high,
        )

        ema_short = _ema(close, p.ema_short)
        ema_mid = _ema(close, p.ema_mid)
        ema_long = _ema(close, p.ema_long)

        # Slope over ``slope_lookback`` bars — both mid and long EMA must
        # have moved in the same direction across that window.
        sl = p.slope_lookback
        ema_mid_slope_up = ema_mid > ema_mid.shift(sl)
        ema_long_slope_up = ema_long > ema_long.shift(sl)
        ema_mid_slope_dn = ema_mid < ema_mid.shift(sl)
        ema_long_slope_dn = ema_long < ema_long.shift(sl)

        is_bullish = (ema_short > ema_mid) & (ema_mid > ema_long)
        is_bearish = (ema_short < ema_mid) & (ema_mid < ema_long)
        sloping_up = ema_mid_slope_up & ema_long_slope_up
        sloping_down = ema_mid_slope_dn & ema_long_slope_dn

        stack_long = (is_bullish & sloping_up).fillna(False).astype(bool)
        stack_long.name = "stack_long"
        stack_short = (is_bearish & sloping_down).fillna(False).astype(bool)
        stack_short.name = "stack_short"

        is_mid_squeeze = squeeze_type == 2
        ideal_long = stack_long & is_mid_squeeze
        ideal_short = stack_short & is_mid_squeeze

        values = pd.Series(
            np.select([ideal_long, ideal_short], [1, -1], default=0),
            index=df.index,
            dtype="int8",
            name="squeeze_ultra",
        )

        # Human-readable state label.
        in_squeeze = squeeze_type > 0
        state_str = pd.Series("NONE", index=df.index, dtype="string", name="state_str")
        state_str = state_str.mask(in_squeeze, "SQUEEZE")
        state_str = state_str.mask(ideal_long, "IDEAL_LONG")
        state_str = state_str.mask(ideal_short, "IDEAL_SHORT")

        return IndicatorResult(
            name=self.name,
            values=values,
            metadata={
                "ema_8": ema_short.rename("ema_8"),
                "ema_13": ema_mid.rename("ema_13"),
                "ema_21": ema_long.rename("ema_21"),
                "bb_upper": bb_upper.rename("bb_upper"),
                "bb_lower": bb_lower.rename("bb_lower"),
                "keltner_upper": kc_upper.rename("keltner_upper"),
                "keltner_lower": kc_lower.rename("keltner_lower"),
                "squeeze_type": squeeze_type,
                "stack_long": stack_long,
                "stack_short": stack_short,
                "state_str": state_str,
            },
            params={
                "length": p.length,
                "bb_mult": p.bb_mult,
                "kc_mult_low": p.kc_mult_low,
                "kc_mult_mid": p.kc_mult_mid,
                "kc_mult_high": p.kc_mult_high,
                "ema_short": p.ema_short,
                "ema_mid": p.ema_mid,
                "ema_long": p.ema_long,
                "slope_lookback": p.slope_lookback,
            },
        )
