"""Ready Aim Fire — multi-stochastic + TEMA + ADX trigger sequencer.

Source math (from ``charles_tos_indicators_source.md`` section 4):

.. code-block:: text

    k1 = StochFull(5, 3, EMA)   normalized to [-1, +1]
    k2 = StochFull(8, 5, EMA)   normalized
    k3 = StochFull(17, 5, EMA)  normalized

    tavg = TEMA(close, 28)
    savg = tavg shifted by 14 bars
    matr = 0.5 * ATR(10)
    tema_state = +1 if low  > savg + matr   (uptrend)
                 -1 if high < savg - matr   (downtrend)
                  0 otherwise

    # State machine — accumulator over k1 vs k2 confluence crosses.
    if k2 > 0:
        count_chg = -1 if k1 crossed below k2 (with k2[1] > 0)  else 0
    else:
        count_chg = +1 if k1 crossed above k2 (with k2[1] <= 0) else 0

    SC[t] = clipped(SC[t-1]) + count_chg[t]
        # When k2[t] > 0  : SC stays <= 0  (residual positive carry zeroed)
        # When k2[t] <= 0 : SC stays >= 0  (residual negative carry zeroed)

    |SC| == 1  →  READY
    |SC|  > 1  →  AIM
    sign(SC)   →  buy / sell direction

    # Major signal: recursive Fisher transform on k3.
    f3      = 0.5 * 0.5*ln((1+k3)/(1-k3))  +  0.5 * f3[t-1]
    MajorBuy  = f3[t-1] < -1.2  AND  f3[t] > f3[t-1]   (turn up below -1.2)
    MajorSell = f3[t-1] > +1.2  AND  f3[t] < f3[t-1]   (turn down above +1.2)

    FIRE = AIM state + Major signal in matching direction.

Output values:
     0 = NONE
    +1 = READY_LONG       SC == +1
    +2 = AIM_LONG         SC > +1
    +3 = FIRE_LONG        AIM_LONG and MajorBuy
    -1 = READY_SHORT      SC == -1
    -2 = AIM_SHORT        SC < -1
    -3 = FIRE_SHORT       AIM_SHORT and MajorSell

The TEMA state is exposed as metadata. Per Charles's discretionary read the
TEMA filter is used to ensure FIRE only triggers WITH the dominant trend,
but the indicator's primary state column is independent of tema_state so a
caller can apply that filter where appropriate.

Parameter rationale:
    The TOS source explicitly fixes the StochFull lookbacks (5/3, 8/5, 17/5),
    the TEMA period (28), the savg shift (14), the ATR period (10), the
    matr coefficient (0.5), and the Fisher trigger thresholds (±1.2). All
    are exposed as parameters but kept at the source-of-truth defaults.

    The "ADX" mentioned in the OptionsR task spec is *not* present in the
    EasyLanguage source for RAF. Charles's discretionary read uses 10x Bars
    (which is DMI/ADX-based) as a separate confluence filter. We expose
    ``adx_period`` and an optional ``adx_threshold`` parameter and compute
    ADX in metadata so callers can layer the ADX filter — but the primary
    state machine matches the source exactly.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from optionsr_core.indicators._base import Indicator, IndicatorResult
from optionsr_core.indicators.hi_lo_pro import stochastic_full
from optionsr_core.indicators.ten_x_bars import compute_dmi_adx

# State code constants — kept as module-level for clarity.
STATE_NONE = 0
STATE_READY_LONG = 1
STATE_AIM_LONG = 2
STATE_FIRE_LONG = 3
STATE_READY_SHORT = -1
STATE_AIM_SHORT = -2
STATE_FIRE_SHORT = -3

STATE_LABELS: dict[int, str] = {
    STATE_NONE: "NONE",
    STATE_READY_LONG: "READY_LONG",
    STATE_AIM_LONG: "AIM_LONG",
    STATE_FIRE_LONG: "FIRE_LONG",
    STATE_READY_SHORT: "READY_SHORT",
    STATE_AIM_SHORT: "AIM_SHORT",
    STATE_FIRE_SHORT: "FIRE_SHORT",
}


@dataclass(frozen=True)
class ReadyAimFireParams:
    """Parameters for Ready Aim Fire.

    Attributes:
        k1_period: %K lookback for the fast stochastic (k1). Default 5.
        k1_smoothing: %D / slowing for k1. Default 3.
        k2_period: %K lookback for the medium stochastic (k2). Default 8.
        k2_smoothing: %D / slowing for k2. Default 5.
        k3_period: %K lookback for the slow stochastic (k3). Default 17.
        k3_smoothing: %D / slowing for k3. Default 5.
        tema_period: TEMA lookback for the trend filter. Default 28.
        savg_shift: Lookback shift applied to TEMA to form ``savg``. Default 14.
        atr_period: ATR lookback for the trend-band width. Default 10.
        matr_coef: ATR coefficient for the trend band. Default 0.5.
        fisher_threshold: Magnitude of the Fisher major-signal trigger.
            Default 1.2.
        adx_period: ADX/DMI smoothing period exposed as metadata. Default 14.
        adx_threshold: ADX threshold suggested for the optional trend
            confluence filter (caller applies if desired). Default 20.
    """

    k1_period: int = 5
    k1_smoothing: int = 3
    k2_period: int = 8
    k2_smoothing: int = 5
    k3_period: int = 17
    k3_smoothing: int = 5
    tema_period: int = 28
    savg_shift: int = 14
    atr_period: int = 10
    matr_coef: float = 0.5
    fisher_threshold: float = 1.2
    adx_period: int = 14
    adx_threshold: float = 20.0


def _ema(s: pd.Series, length: int) -> pd.Series:
    return s.ewm(span=length, adjust=False, min_periods=length).mean()


def tema(s: pd.Series, length: int) -> pd.Series:
    """Triple-EMA (TEMA) — ``3*EMA1 - 3*EMA2 + EMA3``."""
    e1 = _ema(s, length)
    e2 = _ema(e1, length)
    e3 = _ema(e2, length)
    return 3.0 * e1 - 3.0 * e2 + e3


def _atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int) -> pd.Series:
    prev_close = close.shift(1)
    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()


def stoch_normalized(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    k_period: int,
    smoothing: int,
) -> pd.Series:
    """Return StochasticFull %D normalized to ``[-1, +1]``.

    The TOS source uses ``StochFull(P, S, EMA)`` and ``normalize`` it. Standard
    StochasticFull %D is in ``[0, 100]``; the linear normalization
    ``2 * %D / 100 - 1`` maps it to ``[-1, +1]``.
    """
    # Use d_period == smoothing per the TOS spec ``(P, S, EMA)``.
    _k_slow, d = stochastic_full(high, low, close, k_period, smoothing, smoothing)
    return d / 50.0 - 1.0


def fisher_transform(x: pd.Series, eps: float = 1e-6) -> pd.Series:
    """Recursive Ehlers Fisher transform.

    Args:
        x: Series in approximately ``[-1, +1]``. Values outside the open
           interval are clipped to ``(-1+eps, +1-eps)`` to keep the log
           defined.
        eps: Small positive guard for the clip.

    Returns:
        Recursive Fisher series ``f[t] = 0.5*atanh(x_clipped) + 0.5*f[t-1]``.
    """
    clipped = x.clip(lower=-1.0 + eps, upper=1.0 - eps)
    raw = 0.5 * np.log((1.0 + clipped) / (1.0 - clipped))
    # Recursive smoothing: ewm with alpha=0.5 (== 0.5*x + 0.5*prev).
    return raw.ewm(alpha=0.5, adjust=False).mean()


def compute_sc(k1: pd.Series, k2: pd.Series) -> pd.Series:
    """Vectorized stochastic-confluence accumulator (SC).

    Per the TOS source pseudocode, SC accumulates +1 / -1 / 0 each bar:
    +1 when k1 crosses above k2 in the bearish (k2<=0) regime, -1 when k1
    crosses below k2 in the bullish (k2>0) regime, with sign-aligned
    clipping at regime changes so SC resets across each k2 sign flip.

    Vectorization:
        Within each contiguous run of identical ``sign(k2)``, SC is the
        cumulative sum of ``count_chg``. At every regime boundary the
        clipping in the source pseudocode zeroes the opposite-sign carry,
        so we simply restart the cumsum at each block boundary.

    Returns:
        Integer ``pd.Series`` aligned to ``k1.index``.
    """
    k1_prev = k1.shift(1)
    k2_prev = k2.shift(1)

    # k2 regime: True when k2 > 0 (bullish/overbought territory → count sells).
    k2_pos = k2 > 0
    # Sell cross: k1 crossed below k2 (was above, now at-or-below) AND k2 was
    # also > 0 last bar (per source: "k2[1] > 0").
    sell_cross = (k1_prev > k2_prev) & (k1 <= k2) & (k2_prev > 0) & k2_pos
    # Buy cross: k1 crossed above k2 (was at-or-below, now above) AND k2 was
    # at-or-below 0 last bar (per source: "k2[1] <= 0").
    buy_cross = (k1_prev <= k2_prev) & (k1 > k2) & (k2_prev <= 0) & (~k2_pos)

    count_chg = pd.Series(
        np.select([sell_cross, buy_cross], [-1, 1], default=0),
        index=k1.index,
        dtype="int64",
    )

    # Identify regime blocks. A new block starts whenever sign(k2) flips —
    # NaN-aware: NaN treated as its own value (block-id increments).
    regime = pd.Series(np.where(k2_pos, 1, -1), index=k1.index, dtype="int8")
    regime = regime.where(k2.notna(), other=0).astype("int8")
    block_id = (regime != regime.shift(1)).cumsum()

    sc = count_chg.groupby(block_id).cumsum().astype("int64")
    sc.name = "sc"
    return sc


def compute_major_signals(f3: pd.Series, threshold: float) -> tuple[pd.Series, pd.Series]:
    """Return ``(major_buy, major_sell)`` boolean Series."""
    f3_prev = f3.shift(1)
    # Turn-up below -threshold: prior bar < -thr, current bar > prior bar.
    major_buy = (f3_prev < -threshold) & (f3 > f3_prev)
    # Turn-down above +threshold: prior bar > +thr, current bar < prior bar.
    major_sell = (f3_prev > threshold) & (f3 < f3_prev)
    return major_buy.fillna(False).astype(bool), major_sell.fillna(False).astype(bool)


class ReadyAimFire(Indicator):
    """Ready Aim Fire — multi-stochastic state-machine trigger sequencer.

    See module docstring for the full math, parameter rationale, and output
    encoding.

    Output values (``int8``) — ``0`` is NONE; sign indicates direction;
    magnitude indicates trigger stage:

    +1 READY_LONG   +2 AIM_LONG   +3 FIRE_LONG
    -1 READY_SHORT  -2 AIM_SHORT  -3 FIRE_SHORT

    Metadata:
        ``stoch_fast`` (k1, normalized), ``stoch_med`` (k2, normalized),
        ``stoch_slow`` (k3, normalized),
        ``tema``, ``savg``, ``matr``, ``tema_state`` (int8 +1/-1/0),
        ``adx``, ``plus_di``, ``minus_di``,
        ``sc`` (state accumulator), ``fisher`` (recursive Fisher of k3),
        ``major_buy`` / ``major_sell`` (bool Fisher trigger flags),
        ``state_str`` — human-readable ``pd.Series[str]``.
    """

    name = "Ready Aim Fire"

    def __init__(self, params: ReadyAimFireParams | None = None) -> None:
        self.params = params or ReadyAimFireParams()

    def compute(self, df: pd.DataFrame) -> IndicatorResult:
        self._validate_ohlcv(df)
        p = self.params
        high, low, close = df["high"], df["low"], df["close"]

        # 1) Three normalized stochastics.
        k1 = stoch_normalized(high, low, close, p.k1_period, p.k1_smoothing)
        k2 = stoch_normalized(high, low, close, p.k2_period, p.k2_smoothing)
        k3 = stoch_normalized(high, low, close, p.k3_period, p.k3_smoothing)

        # 2) TEMA-based trend state.
        tavg = tema(close, p.tema_period)
        savg = tavg.shift(p.savg_shift)
        matr = p.matr_coef * _atr(high, low, close, p.atr_period)

        upper_band = savg + matr
        lower_band = savg - matr
        tema_state = pd.Series(
            np.select([low > upper_band, high < lower_band], [1, -1], default=0),
            index=df.index,
            dtype="int8",
            name="tema_state",
        )

        # 3) State accumulator SC.
        sc = compute_sc(k1, k2)

        # 4) Fisher major signals on k3.
        f3 = fisher_transform(k3)
        major_buy, major_sell = compute_major_signals(f3, p.fisher_threshold)

        # 5) DMI/ADX (exposed as metadata for optional caller-side filtering).
        plus_di, minus_di, adx = compute_dmi_adx(df, period=p.adx_period)

        # 6) Encode state.
        # Stage from |SC|: 1 → READY, ≥2 → AIM.
        sc_abs = sc.abs()
        sc_sign = np.sign(sc.values).astype(np.int8)

        is_ready = sc_abs == 1
        is_aim = sc_abs >= 2

        # FIRE: AIM with matching direction major signal. Long uses major_buy;
        # short uses major_sell.
        fire_long = is_aim & (sc > 0) & major_buy
        fire_short = is_aim & (sc < 0) & major_sell

        # Construct state code. Order matters: FIRE > AIM > READY.
        ready_long = is_ready & (sc > 0)
        ready_short = is_ready & (sc < 0)
        aim_long = is_aim & (sc > 0) & ~fire_long
        aim_short = is_aim & (sc < 0) & ~fire_short

        values = pd.Series(
            np.select(
                [fire_long, fire_short, aim_long, aim_short, ready_long, ready_short],
                [
                    STATE_FIRE_LONG,
                    STATE_FIRE_SHORT,
                    STATE_AIM_LONG,
                    STATE_AIM_SHORT,
                    STATE_READY_LONG,
                    STATE_READY_SHORT,
                ],
                default=STATE_NONE,
            ),
            index=df.index,
            dtype="int8",
            name="ready_aim_fire",
        )

        # Human-readable label series.
        state_str = values.map(STATE_LABELS).astype("string")
        state_str.name = "state_str"

        # Suppress sc_sign unused-warning (kept for potential future use).
        _ = sc_sign

        return IndicatorResult(
            name=self.name,
            values=values,
            metadata={
                "stoch_fast": k1.rename("stoch_fast"),
                "stoch_med": k2.rename("stoch_med"),
                "stoch_slow": k3.rename("stoch_slow"),
                "tema": tavg.rename("tema"),
                "savg": savg.rename("savg"),
                "matr": matr.rename("matr"),
                "tema_state": tema_state,
                "adx": adx.rename("adx"),
                "plus_di": plus_di.rename("plus_di"),
                "minus_di": minus_di.rename("minus_di"),
                "sc": sc.rename("sc"),
                "fisher": f3.rename("fisher"),
                "major_buy": major_buy.rename("major_buy"),
                "major_sell": major_sell.rename("major_sell"),
                "state_str": state_str,
            },
            params={
                "k1_period": p.k1_period,
                "k1_smoothing": p.k1_smoothing,
                "k2_period": p.k2_period,
                "k2_smoothing": p.k2_smoothing,
                "k3_period": p.k3_period,
                "k3_smoothing": p.k3_smoothing,
                "tema_period": p.tema_period,
                "savg_shift": p.savg_shift,
                "atr_period": p.atr_period,
                "matr_coef": p.matr_coef,
                "fisher_threshold": p.fisher_threshold,
                "adx_period": p.adx_period,
                "adx_threshold": p.adx_threshold,
            },
        )
