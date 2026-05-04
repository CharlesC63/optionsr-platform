"""Vectorized feature library for OptionsR alpha mining.

All functions are pure pandas/numpy and operate on 1-D Series or
DataFrames indexed by date/time. They are designed to be safe to apply
to long historical panels without Python-level loops.

Categories
----------
* Trend       — ``sma``, ``ema``, ``macd``, ``adx``, ``aroon``
* Momentum    — ``rsi``, ``stochastic``, ``williams_r``, ``roc``
* Volatility  — ``atr``, ``bollinger_band_width``, ``realized_vol_close_to_close``,
                ``realized_vol_parkinson``, ``realized_vol_garman_klass``
* Volume      — ``obv``, ``vwap``, ``mfi``
* Microstr.   — ``bid_ask_spread``, ``kyle_lambda``, ``amihud_illiquidity``
* Options     — ``iv_rank``, ``iv_percentile``, ``term_structure_slope``,
                ``risk_reversal_25_delta``

Conventions
-----------
* All windowed functions accept ``min_periods`` and propagate ``NaN``
  before the window is full — never silently zero-fill, since AFML §3.1
  warns this corrupts label / feature alignment.
* RSI uses Wilder smoothing (the indicator-source-of-truth used elsewhere
  in OptionsR — see ``charles_tos_indicators_source.md``).
* MACD uses the canonical (12, 26, 9) defaults but accepts overrides.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

__all__ = [
    "adx",
    "amihud_illiquidity",
    "aroon",
    "atr",
    "bid_ask_spread",
    "bollinger_band_width",
    "ema",
    "iv_percentile",
    "iv_rank",
    "kyle_lambda",
    "macd",
    "mfi",
    "obv",
    "realized_vol_close_to_close",
    "realized_vol_garman_klass",
    "realized_vol_parkinson",
    "risk_reversal_25_delta",
    "roc",
    "rsi",
    "sma",
    "stochastic",
    "term_structure_slope",
    "vwap",
    "williams_r",
]


# ---------------------------------------------------------------------------
# Trend
# ---------------------------------------------------------------------------


def sma(series: pd.Series, window: int) -> pd.Series:
    """Simple moving average."""
    if window <= 0:
        raise ValueError(f"window must be positive, got {window}")
    return series.rolling(window=window, min_periods=window).mean()


def ema(series: pd.Series, span: int) -> pd.Series:
    """Exponential moving average (pandas ``adjust=False`` recursive form)."""
    if span <= 0:
        raise ValueError(f"span must be positive, got {span}")
    return series.ewm(span=span, adjust=False, min_periods=span).mean()


def macd(
    close: pd.Series,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> pd.DataFrame:
    """MACD line, signal line, and histogram.

    Returns a DataFrame with columns ``macd``, ``signal``, ``hist``.
    """
    if fast >= slow:
        raise ValueError(f"fast ({fast}) must be < slow ({slow})")
    fast_ema = ema(close, fast)
    slow_ema = ema(close, slow)
    macd_line = fast_ema - slow_ema
    signal_line = macd_line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    hist = macd_line - signal_line
    return pd.DataFrame({"macd": macd_line, "signal": signal_line, "hist": hist})


def _wilder_smooth(series: pd.Series, period: int) -> pd.Series:
    """Wilder smoothing (alpha = 1/period)."""
    return series.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()


def adx(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.DataFrame:
    """Average Directional Index with +DI / -DI.

    Returns columns ``plus_di``, ``minus_di``, ``adx``.
    """
    if period <= 0:
        raise ValueError(f"period must be positive, got {period}")
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = pd.Series(
        np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=high.index
    )
    minus_dm = pd.Series(
        np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=high.index
    )
    tr = _true_range(high, low, close)

    atr_ = _wilder_smooth(tr, period)
    plus_di = 100.0 * _wilder_smooth(plus_dm, period) / atr_.replace(0.0, np.nan)
    minus_di = 100.0 * _wilder_smooth(minus_dm, period) / atr_.replace(0.0, np.nan)
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, np.nan)
    adx_ = _wilder_smooth(dx, period)
    return pd.DataFrame({"plus_di": plus_di, "minus_di": minus_di, "adx": adx_})


def aroon(high: pd.Series, low: pd.Series, period: int = 14) -> pd.DataFrame:
    """Aroon up/down/oscillator.

    AroonUp = 100 * (period - bars_since_period_high) / period.
    AroonDown analogously on the low.
    """
    if period <= 0:
        raise ValueError(f"period must be positive, got {period}")
    window = period + 1

    def _bars_since_max(arr: np.ndarray) -> float:
        return float(window - 1 - int(np.argmax(arr)))

    def _bars_since_min(arr: np.ndarray) -> float:
        return float(window - 1 - int(np.argmin(arr)))

    bars_since_high = high.rolling(window=window, min_periods=window).apply(
        _bars_since_max, raw=True
    )
    bars_since_low = low.rolling(window=window, min_periods=window).apply(_bars_since_min, raw=True)
    aroon_up = 100.0 * (period - bars_since_high) / period
    aroon_down = 100.0 * (period - bars_since_low) / period
    return pd.DataFrame(
        {"aroon_up": aroon_up, "aroon_down": aroon_down, "aroon_osc": aroon_up - aroon_down}
    )


# ---------------------------------------------------------------------------
# Momentum
# ---------------------------------------------------------------------------


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Wilder RSI."""
    if period <= 0:
        raise ValueError(f"period must be positive, got {period}")
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = _wilder_smooth(gain, period)
    avg_loss = _wilder_smooth(loss, period)
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    out = 100.0 - 100.0 / (1.0 + rs)
    out = out.where(avg_loss != 0.0, 100.0)
    return out


def stochastic(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    k_period: int = 14,
    d_period: int = 3,
) -> pd.DataFrame:
    """Stochastic oscillator (%K and %D)."""
    if k_period <= 0 or d_period <= 0:
        raise ValueError(f"periods must be positive, got k={k_period} d={d_period}")
    lowest = low.rolling(window=k_period, min_periods=k_period).min()
    highest = high.rolling(window=k_period, min_periods=k_period).max()
    span = (highest - lowest).replace(0.0, np.nan)
    k = 100.0 * (close - lowest) / span
    d = k.rolling(window=d_period, min_periods=d_period).mean()
    return pd.DataFrame({"k": k, "d": d})


def williams_r(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.Series:
    """Williams %R, scaled to [-100, 0]."""
    if period <= 0:
        raise ValueError(f"period must be positive, got {period}")
    highest = high.rolling(window=period, min_periods=period).max()
    lowest = low.rolling(window=period, min_periods=period).min()
    span = (highest - lowest).replace(0.0, np.nan)
    return -100.0 * (highest - close) / span


def roc(close: pd.Series, period: int = 12) -> pd.Series:
    """Rate of change in percent."""
    if period <= 0:
        raise ValueError(f"period must be positive, got {period}")
    prev = close.shift(period)
    return 100.0 * (close - prev) / prev.replace(0.0, np.nan)


# ---------------------------------------------------------------------------
# Volatility
# ---------------------------------------------------------------------------


def _true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev_close = close.shift(1)
    return pd.concat(
        [(high - low).abs(), (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)


def atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    """Wilder Average True Range."""
    if period <= 0:
        raise ValueError(f"period must be positive, got {period}")
    return _wilder_smooth(_true_range(high, low, close), period)


def bollinger_band_width(close: pd.Series, period: int = 20, num_std: float = 2.0) -> pd.Series:
    """Bollinger band width = (upper - lower) / middle."""
    if period <= 0:
        raise ValueError(f"period must be positive, got {period}")
    mid = close.rolling(window=period, min_periods=period).mean()
    sd = close.rolling(window=period, min_periods=period).std(ddof=0)
    upper = mid + num_std * sd
    lower = mid - num_std * sd
    return (upper - lower) / mid.replace(0.0, np.nan)


def realized_vol_close_to_close(
    close: pd.Series,
    window: int = 20,
    annualizer: float = 252.0,
) -> pd.Series:
    """Annualized close-to-close realized volatility."""
    if window <= 1:
        raise ValueError(f"window must be > 1, got {window}")
    log_ret = np.log(close / close.shift(1))
    sd = log_ret.rolling(window=window, min_periods=window).std(ddof=1)
    return sd * np.sqrt(annualizer)


def realized_vol_parkinson(
    high: pd.Series,
    low: pd.Series,
    window: int = 20,
    annualizer: float = 252.0,
) -> pd.Series:
    """Parkinson (1980) high-low realized volatility, annualized."""
    if window <= 0:
        raise ValueError(f"window must be positive, got {window}")
    factor = 1.0 / (4.0 * np.log(2.0))
    hl = np.log(high / low)
    var = factor * (hl * hl)
    rolling = var.rolling(window=window, min_periods=window).mean()
    return np.sqrt(rolling * annualizer)


def realized_vol_garman_klass(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    window: int = 20,
    annualizer: float = 252.0,
) -> pd.Series:
    """Garman-Klass (1980) OHLC realized volatility, annualized."""
    if window <= 0:
        raise ValueError(f"window must be positive, got {window}")
    log_hl_sq = 0.5 * (np.log(high / low) ** 2)
    log_co_sq = (2.0 * np.log(2.0) - 1.0) * (np.log(close / open_) ** 2)
    daily_var = log_hl_sq - log_co_sq
    rolling = daily_var.rolling(window=window, min_periods=window).mean()
    rolling = rolling.clip(lower=0.0)
    return np.sqrt(rolling * annualizer)


# ---------------------------------------------------------------------------
# Volume
# ---------------------------------------------------------------------------


def obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    """On-balance volume (cumulative)."""
    direction = np.sign(close.diff().fillna(0.0))
    signed_volume = direction * volume
    return signed_volume.cumsum()


def vwap(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    volume: pd.Series,
    window: int | None = None,
) -> pd.Series:
    """Volume-weighted average price.

    When ``window`` is ``None``, returns a session-cumulative VWAP. With a
    window, returns a rolling-window VWAP — useful as a fast intraday band.
    """
    typical = (high + low + close) / 3.0
    pv = typical * volume
    if window is None:
        return pv.cumsum() / volume.cumsum().replace(0.0, np.nan)
    if window <= 0:
        raise ValueError(f"window must be positive, got {window}")
    pv_roll = pv.rolling(window=window, min_periods=window).sum()
    v_roll = volume.rolling(window=window, min_periods=window).sum()
    return pv_roll / v_roll.replace(0.0, np.nan)


def mfi(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    volume: pd.Series,
    period: int = 14,
) -> pd.Series:
    """Money Flow Index in [0, 100]."""
    if period <= 0:
        raise ValueError(f"period must be positive, got {period}")
    typical = (high + low + close) / 3.0
    raw_flow = typical * volume
    direction = np.sign(typical.diff().fillna(0.0))
    pos_flow = raw_flow.where(direction > 0, 0.0)
    neg_flow = raw_flow.where(direction < 0, 0.0)
    pos_sum = pos_flow.rolling(window=period, min_periods=period).sum()
    neg_sum = neg_flow.rolling(window=period, min_periods=period).sum()
    ratio = pos_sum / neg_sum.replace(0.0, np.nan)
    out = 100.0 - 100.0 / (1.0 + ratio)
    out = out.where(neg_sum != 0.0, 100.0)
    return out


# ---------------------------------------------------------------------------
# Microstructure
# ---------------------------------------------------------------------------


def bid_ask_spread(bid: pd.Series, ask: pd.Series, *, normalize: bool = True) -> pd.Series:
    """Bid-ask spread.

    With ``normalize=True`` (default) returns the relative spread
    ``(ask - bid) / mid``; with ``normalize=False`` returns the dollar
    spread ``ask - bid``.
    """
    spread = ask - bid
    if not normalize:
        return spread
    mid = 0.5 * (ask + bid)
    return spread / mid.replace(0.0, np.nan)


def kyle_lambda(
    price: pd.Series,
    signed_volume: pd.Series,
    window: int = 20,
) -> pd.Series:
    """Kyle's lambda (price-impact slope) per AFML §19.4.

    Estimated as the rolling OLS slope of ``Δprice ~ signed_volume`` over
    ``window`` bars. Returned values are in price units per share / contract.

    Parameters
    ----------
    price
        Trade or mid price.
    signed_volume
        Volume signed by trade direction (e.g. tick rule or quote rule).
    window
        Rolling window length. Must be ≥ 2.
    """
    if window <= 1:
        raise ValueError(f"window must be > 1, got {window}")
    dp = price.diff()
    x = signed_volume
    y = dp

    x_mean = x.rolling(window=window, min_periods=window).mean()
    y_mean = y.rolling(window=window, min_periods=window).mean()
    xy_mean = (x * y).rolling(window=window, min_periods=window).mean()
    xx_mean = (x * x).rolling(window=window, min_periods=window).mean()
    cov = xy_mean - x_mean * y_mean
    var = xx_mean - x_mean * x_mean
    return cov / var.replace(0.0, np.nan)


def amihud_illiquidity(
    close: pd.Series,
    volume: pd.Series,
    window: int = 20,
) -> pd.Series:
    """Amihud (2002) illiquidity = mean(|return| / dollar_volume).

    Multiplied by 1e6 by convention so values are in basis points per
    million dollars traded.
    """
    if window <= 0:
        raise ValueError(f"window must be positive, got {window}")
    ret = close.pct_change().abs()
    dollar_vol = (close * volume).replace(0.0, np.nan)
    daily = ret / dollar_vol
    return daily.rolling(window=window, min_periods=window).mean() * 1e6


# ---------------------------------------------------------------------------
# Options-derived
# ---------------------------------------------------------------------------


def iv_rank(iv: pd.Series, window: int = 252) -> pd.Series:
    """IV rank in [0, 1]: where current IV sits between rolling min and max."""
    if window <= 1:
        raise ValueError(f"window must be > 1, got {window}")
    lo = iv.rolling(window=window, min_periods=window).min()
    hi = iv.rolling(window=window, min_periods=window).max()
    span = (hi - lo).replace(0.0, np.nan)
    return ((iv - lo) / span).clip(lower=0.0, upper=1.0)


def iv_percentile(iv: pd.Series, window: int = 252) -> pd.Series:
    """Fraction of trailing-window observations strictly less than current IV.

    Defined per CBOE convention (rolling percentile, **not** percentile rank
    of the current observation among the window).
    """
    if window <= 1:
        raise ValueError(f"window must be > 1, got {window}")

    def _pct(arr: np.ndarray) -> float:
        cur = float(arr[-1])
        prior = arr[:-1]
        if prior.size == 0:
            return float("nan")
        return float((prior < cur).mean())

    return iv.rolling(window=window, min_periods=window).apply(_pct, raw=True)


def term_structure_slope(near_iv: pd.Series, far_iv: pd.Series) -> pd.Series:
    """ATM-IV term structure slope ``(far_iv - near_iv) / near_iv``.

    Positive values denote contango (longer-dated IV richer than the
    front), negative values denote backwardation.
    """
    return (far_iv - near_iv) / near_iv.replace(0.0, np.nan)


def risk_reversal_25_delta(
    call_iv_25d: pd.Series,
    put_iv_25d: pd.Series,
) -> pd.Series:
    """25-delta risk reversal = IV(25-delta call) - IV(25-delta put).

    Positive ⇒ skew tilts toward calls (right-tail demand);
    negative ⇒ skew tilts toward puts (downside protection bid).
    """
    return call_iv_25d - put_iv_25d
