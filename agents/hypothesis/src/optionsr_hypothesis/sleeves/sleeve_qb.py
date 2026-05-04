"""Sleeve QB -- Quick Bearish Mean Reversion real-kernel ``run_one_fold``.

Counterpart to the live scanner module
:mod:`optionsr_hypothesis.sleeves.qb` (the ensemble scoring scanner used
by the recommendation engine). This module owns the **research-side
backtest runner** the Modal kernel invokes when ``kernel_mode="real"``.
It walks daily bars + EOD chains and executes the locked QB-Ensemble
algorithm per the [OptionsR Sleeve Research Plan v1
§2.6](file:///home/user/workspace/OptionsR_Sleeve_Research_Plan_v1.md).

The kernel resolves this module via
``_resolve_sleeve_runner("qb")`` -> ``sleeve_qb.run_one_fold`` (the
``sleeve_`` prefix wins over the live ``qb`` scanner module so the live
scanner stays untouched).

Algorithm (Plan §§2.6.1-2.6.7)
------------------------------

1. **Hard regime gate** -- descending EMA stack on the daily.
   Implemented as a daily moving-average ladder check:
   ``EMA(5) < EMA(10) < EMA(21) < EMA(50)`` evaluated on the close.
   A bull-trend bar is a kill-criterion violation per §2.6.7 and the
   runner refuses to enter.

2. **QB-Ensemble** on lookback set ``[2, 5, 10, 20]``:

   * QB-RSI: equal-weight mean of the percentile rank of RSI(L)
     across the trailing 252-day distribution.
   * QB-Bounce: equal-weight mean of three bounce-anatomy components:
     distance above falling EMA-21 / ATR(21), %-return over the
     lookback, volume-on-bounce vs lookback average. Each component is
     percentile-ranked over a trailing 252-day window.
   * Ensemble: ``0.5 * QB-RSI + 0.5 * QB-Bounce`` rescaled to ``[0, 1]``.

3. **Six entry gates** (§2.6.3):

   1. Regime gate from (1) above.
   2. Ensemble percentile in the top 15th percentile of the trailing
      252-day distribution (``ensemble_pctile >= 0.85``).
   3. Failed-breakout confirmation: the bounce bar closes in the lower
      half of its range (``close_in_bar_range <= 0.5``).
   4. Volume on bounce declining (``bounce_volume_ratio <= 1.0``).
   5. No positive catalyst within ``catalyst_blackout_days`` (default
      3) trading days. Caller passes a date set in
      ``params["positive_catalyst_dates"]``.
   6. RSI(14) inside ``[35, 60]`` -- not exhaustion-oversold (the
      explicit anti-overlap with B3 capitulation).

4. **Liquidity / risk gates** (§2.6.4 + locked sizing rules):

   7. Liquidity: ATM put spread <= ``liquidity_atm_spread_max``
      (default 0.05).
   8. Cooldown: at least ``cooldown_days`` (default 3) trading days
      since the last QB entry on this name.
   9. Daily cap: at most ``daily_cap`` (default 2) entries per
      fold-day across the universe.

5. **Structure**: put debit vertical, long ATM put + short ~15-20% OTM
   put, target DTE band ``[7, 21]`` per §2.6.4. Long delta target is
   ``-0.50`` (ATM put), short delta target is ``-0.20`` (OTM put).

6. **Triple-barrier exit** (§2.6.5):

   * upper_barrier: position pnl_pct >= ``+50%`` (TP).
   * lower_barrier: position pnl_pct <= ``-40%`` (SL).
   * time_barrier: held for ``max_hold_bars`` (default 5) bars.
   * trend_violation: descending-EMA-stack regime breaks while in the
     trade -- abandon the bounce-fade thesis.

Result contract
---------------

Mirrors PR #20 / #31 / #33: ``symbol``, ``sleeve``, ``fold_start``,
``fold_end``, ``params`` (json), ``n_trades``, ``sharpe``, ``hit_rate``,
``pnl``, ``max_dd``, ``profit_factor``, ``t_stat``, ``bid_ask_cost``,
``commission_cost``, ``total_fees``, ``kernel_version="1.0.0-real"``.

Edge cases
----------

* Empty / short bars -> zero-trade result (NaN sharpe / t_stat /
  profit_factor) so the 8-gate validator rejects it cleanly.
* Missing chain rows on entry -> structured WARN, trade skipped.
* Volume / catalysts absent -> degraded (synth) values so the substrate
  stays operable on the smoke fixture.
"""

from __future__ import annotations

import datetime
import json
import logging
import math
from dataclasses import dataclass
from typing import Any, Final

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

REAL_KERNEL_VERSION: Final[str] = "1.0.0-real"
SLEEVE_ID: Final[str] = "qb"

# ---------------------------------------------------------------------------
# Locked constants -- Plan §2.6.
# ---------------------------------------------------------------------------

#: Multi-lookback set per §2.6.3 (mean reversion family).
QB_LOOKBACKS: Final[tuple[int, ...]] = (2, 5, 10, 20)

#: Per-leg commission floor used when ``commission_per_contract`` is
#: not in the param dict. Matches the modal_runner default.
DEFAULT_COMMISSION_PER_CONTRACT: Final[float] = 0.65

#: Trading days per year for sharpe / t-stat annualisation.
TRADING_DAYS_PER_YEAR: Final[int] = 252

#: Trailing window for percentile ranking (§2.6.3).
PCTILE_WINDOW: Final[int] = 252

#: Default ensemble percentile gate -- top 15% per §2.6.3.2.
DEFAULT_ENSEMBLE_PCTILE_THRESHOLD: Final[float] = 0.85

#: Default failed-breakout ceiling (close in lower half of range).
DEFAULT_CLOSE_IN_RANGE_MAX: Final[float] = 0.5

#: Default bounce-volume declining ratio -- <= 1.0 means below average.
DEFAULT_BOUNCE_VOLUME_RATIO_MAX: Final[float] = 1.0

#: Default RSI(14) band -- not exhaustion-oversold (§2.6.3.6).
DEFAULT_RSI14_LOWER: Final[float] = 35.0
DEFAULT_RSI14_UPPER: Final[float] = 60.0

#: Default catalyst blackout window in trading days (§2.6.3.5).
DEFAULT_CATALYST_BLACKOUT_DAYS: Final[int] = 3

#: Default ATM-put spread liquidity ceiling (§2.6.4).
DEFAULT_ATM_SPREAD_MAX: Final[float] = 0.05

#: Default cooldown in trading days between consecutive QB entries on
#: the same name (locked sizing rules).
DEFAULT_COOLDOWN_DAYS: Final[int] = 3

#: Default daily cap on QB entries per fold-day.
DEFAULT_DAILY_CAP: Final[int] = 2

#: Default DTE band per §2.6.4 (mid of 7-21 trading days).
DEFAULT_DTE_BAND: Final[tuple[int, int]] = (7, 21)

#: Long / short delta targets for the put-debit spread (§2.6.4).
SPREAD_LONG_PUT_DELTA: Final[float] = 0.50
SPREAD_SHORT_PUT_DELTA: Final[float] = 0.20
DELTA_TOLERANCE: Final[float] = 0.10

#: Default triple-barrier exits (§2.6.5).
DEFAULT_UPPER_BARRIER_PCT: Final[float] = 0.50
DEFAULT_LOWER_BARRIER_PCT: Final[float] = -0.40
DEFAULT_MAX_HOLD_BARS: Final[int] = 5

#: Descending-EMA stack windows (§2.6.3.1).
EMA_FAST: Final[int] = 5
EMA_MED: Final[int] = 10
EMA_SLOW: Final[int] = 21
EMA_TREND: Final[int] = 50

#: ATR window for the EMA-21 distance component (§2.6.3 QB-Bounce).
ATR_WINDOW: Final[int] = 21


# ---------------------------------------------------------------------------
# Indicator helpers (pure pandas / numpy)
# ---------------------------------------------------------------------------


def _rsi(close: pd.Series, lookback: int) -> pd.Series:
    """Wilder RSI on ``close`` over ``lookback`` bars."""

    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1.0 / lookback, adjust=False, min_periods=lookback).mean()
    avg_loss = loss.ewm(alpha=1.0 / lookback, adjust=False, min_periods=lookback).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


def _atr(high: pd.Series, low: pd.Series, close: pd.Series, lookback: int) -> pd.Series:
    """Wilder ATR on the daily bar."""

    prev_close = close.shift(1)
    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1.0 / lookback, adjust=False, min_periods=lookback).mean()
    return atr.bfill().fillna(0.0)


def _ema(close: pd.Series, lookback: int) -> pd.Series:
    return close.ewm(span=lookback, adjust=False, min_periods=1).mean()


def _descending_ema_stack(close: pd.Series) -> pd.Series:
    """Boolean series: True when ``EMA5 < EMA10 < EMA21 < EMA50``.

    Per Plan §2.6.3.1 -- daily descending-stack hard gate.
    """

    e5 = _ema(close, EMA_FAST)
    e10 = _ema(close, EMA_MED)
    e21 = _ema(close, EMA_SLOW)
    e50 = _ema(close, EMA_TREND)
    return (e5 < e10) & (e10 < e21) & (e21 < e50)


def _percentile_rank(values: pd.Series, window: int = PCTILE_WINDOW) -> pd.Series:
    """Trailing percentile rank in ``[0, 1]`` using ``window`` bars.

    Computes for each row ``t`` the fraction of values in the trailing
    ``window`` (including ``t``) that are <= ``values[t]``.
    """

    arr = values.to_numpy(dtype=float, copy=True)
    out = np.zeros_like(arr, dtype=float)
    n = len(arr)
    for i in range(n):
        lo = max(0, i - window + 1)
        slab = arr[lo : i + 1]
        if slab.size == 0:
            out[i] = 0.0
            continue
        finite = slab[np.isfinite(slab)]
        if finite.size == 0:
            out[i] = 0.0
            continue
        out[i] = float((finite <= arr[i]).sum()) / float(finite.size)
    return pd.Series(out, index=values.index)


def _qb_rsi_score(close: pd.Series, lookbacks: tuple[int, ...] = QB_LOOKBACKS) -> pd.Series:
    """QB-RSI: equal-weight mean of percentile-ranked RSI(L) across lookbacks."""

    parts: list[pd.Series] = []
    for lookback in lookbacks:
        rsi = _rsi(close, lookback)
        parts.append(_percentile_rank(rsi))
    if not parts:
        return pd.Series(np.zeros(len(close)), index=close.index)
    return pd.concat(parts, axis=1).mean(axis=1).fillna(0.0)


def _ema21_distance(close: pd.Series, atr: pd.Series) -> pd.Series:
    """Distance above falling EMA-21 normalised to ATR.

    Positive when ``close`` is above EMA-21, scaled by the local ATR so
    the magnitude is comparable across names. Used as a QB-Bounce input.
    """

    e21 = _ema(close, EMA_SLOW)
    atr_safe = atr.replace(0.0, np.nan)
    raw = (close - e21) / atr_safe
    return raw.fillna(0.0)


def _bounce_magnitude(close: pd.Series, lookback: int) -> pd.Series:
    """%-return over ``lookback`` -- positive numbers are upward bounces."""

    prev = close.shift(lookback)
    return ((close - prev) / prev).fillna(0.0)


def _bounce_volume(volume: pd.Series, lookback: int) -> pd.Series:
    """Volume / trailing-mean-volume over ``lookback`` bars."""

    rolling_mean = volume.rolling(window=lookback, min_periods=1).mean()
    ratio = volume / rolling_mean.replace(0.0, np.nan)
    return ratio.fillna(1.0)


def _qb_bounce_score(
    close: pd.Series,
    high: pd.Series,
    low: pd.Series,
    volume: pd.Series,
    lookbacks: tuple[int, ...] = QB_LOOKBACKS,
) -> pd.Series:
    """QB-Bounce: equal-weight mean of three percentile-ranked components."""

    atr = _atr(high, low, close, ATR_WINDOW)
    parts: list[pd.Series] = []
    distance = _percentile_rank(_ema21_distance(close, atr))
    parts.append(distance)
    for lookback in lookbacks:
        parts.append(_percentile_rank(_bounce_magnitude(close, lookback)))
        parts.append(_percentile_rank(_bounce_volume(volume, lookback)))
    if not parts:
        return pd.Series(np.zeros(len(close)), index=close.index)
    return pd.concat(parts, axis=1).mean(axis=1).fillna(0.0)


def _qb_ensemble(
    close: pd.Series,
    high: pd.Series,
    low: pd.Series,
    volume: pd.Series,
    lookbacks: tuple[int, ...] = QB_LOOKBACKS,
) -> pd.Series:
    """Compose ``0.5 * QB-RSI + 0.5 * QB-Bounce`` -- ensemble score in ``[0, 1]``."""

    rsi_score = _qb_rsi_score(close, lookbacks=lookbacks)
    bounce_score = _qb_bounce_score(close, high, low, volume, lookbacks=lookbacks)
    return (0.5 * rsi_score + 0.5 * bounce_score).clip(0.0, 1.0)


def _close_in_bar_range(
    open_: pd.Series, high: pd.Series, low: pd.Series, close: pd.Series
) -> pd.Series:
    """Per §2.6.3.3: ``(close - low) / (high - low)`` in ``[0, 1]``.

    Higher values mean the close is near the bar's high; we want the
    close in the **lower** half (<= 0.5) for a failed-breakout signal.
    Open is unused but accepted for signature symmetry with future
    intraday extensions.
    """

    _ = open_
    span = (high - low).replace(0.0, np.nan)
    raw = (close - low) / span
    return raw.fillna(0.5).clip(0.0, 1.0)


# ---------------------------------------------------------------------------
# Trade dataclass + chain helpers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Trade:
    entry_date: datetime.date
    exit_date: datetime.date
    entry_premium: float
    exit_premium: float
    bid_ask_cost: float
    commission_cost: float
    underlying_at_entry: float
    structure: str
    exit_reason: str

    @property
    def gross_pnl(self) -> float:
        return self.exit_premium - self.entry_premium

    @property
    def net_pnl(self) -> float:
        return self.gross_pnl - self.bid_ask_cost - self.commission_cost

    @property
    def trade_return(self) -> float:
        if self.entry_premium <= 0.0:
            return 0.0
        return self.net_pnl / self.entry_premium


def _coerce_date(value: Any) -> datetime.date | None:
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if isinstance(value, pd.Timestamp):
        return datetime.date(value.year, value.month, value.day)
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _quote_mid(row: pd.Series) -> float:
    bid = float(row.get("bid", 0.0))
    ask = float(row.get("ask", 0.0))
    if bid <= 0.0 and ask <= 0.0:
        return float(row.get("last", 0.0))
    if ask <= 0.0:
        return bid
    if bid <= 0.0:
        return ask
    return 0.5 * (bid + ask)


def _quote_spread(row: pd.Series) -> float:
    bid = float(row.get("bid", 0.0))
    ask = float(row.get("ask", 0.0))
    if ask <= 0.0 or bid <= 0.0:
        return 0.0
    return max(0.0, ask - bid)


def _chains_at(chains_df: pd.DataFrame | None, date: datetime.date) -> pd.DataFrame | None:
    if chains_df is None or chains_df.empty:
        return None
    if "asof_date" in chains_df.columns:
        out = chains_df[chains_df["asof_date"] == date]
        return out if not out.empty else None
    return chains_df


def _select_put_for_entry(
    chains_today: pd.DataFrame,
    *,
    asof: datetime.date,
    dte_band: tuple[int, int],
    target_delta: float,
    delta_tolerance: float = DELTA_TOLERANCE,
) -> pd.Series | None:
    """Pick a put closest to ``target_delta`` (positive magnitude) inside the DTE band."""

    if chains_today.empty:
        return None
    df = chains_today
    if "right" in df.columns:
        df = df[df["right"].astype(str).str.upper() == "P"]
    if df.empty:
        return None
    dte = (
        df["expiration"]
        .apply(_coerce_date)
        .apply(lambda d: (d - asof).days if d is not None else -1)
    )
    dte_lo, dte_hi = dte_band
    df = df.assign(_dte=dte)
    df = df[(df["_dte"] >= dte_lo) & (df["_dte"] <= dte_hi)]
    if df.empty:
        return None
    delta_lo = max(0.0, target_delta - delta_tolerance)
    delta_hi = min(1.0, target_delta + delta_tolerance)
    if "delta" in df.columns:
        df = df[(df["delta"].abs() >= delta_lo) & (df["delta"].abs() <= delta_hi)]
    if df.empty:
        return None
    spread = (df["ask"].astype(float) - df["bid"].astype(float)).abs()
    df = df.assign(
        _delta_dist=(df["delta"].abs() - target_delta).abs(),
        _spread=spread,
    )
    df = df.sort_values(["_delta_dist", "_spread"]).reset_index(drop=True)
    return df.iloc[0]


def _select_put_spread_for_entry(
    chains_today: pd.DataFrame,
    *,
    asof: datetime.date,
    dte_band: tuple[int, int],
) -> tuple[pd.Series, pd.Series] | None:
    """Pick a put-debit spread (long ATM ~|delta|=0.50, short OTM ~|delta|=0.20)."""

    long_leg = _select_put_for_entry(
        chains_today,
        asof=asof,
        dte_band=dte_band,
        target_delta=SPREAD_LONG_PUT_DELTA,
    )
    short_leg = _select_put_for_entry(
        chains_today,
        asof=asof,
        dte_band=dte_band,
        target_delta=SPREAD_SHORT_PUT_DELTA,
    )
    if long_leg is None or short_leg is None:
        return None
    long_strike = float(long_leg.get("strike", 0.0))
    short_strike = float(short_leg.get("strike", 0.0))
    # For a put debit spread the short put strike must be **below** the
    # long put strike so the spread debit is positive.
    if short_strike >= long_strike:
        return None
    return long_leg, short_leg


def _atm_put_spread_pct(chains_today: pd.DataFrame, underlying: float) -> float:
    """Spread / mid for the at-the-money put closest to ``underlying``."""

    if chains_today.empty or "strike" not in chains_today.columns:
        return float("inf")
    df = chains_today
    if "right" in df.columns:
        df = df[df["right"].astype(str).str.upper() == "P"]
    if df.empty:
        return float("inf")
    df = df.assign(_dist=(df["strike"].astype(float) - float(underlying)).abs())
    df = df.sort_values("_dist")
    row = df.iloc[0]
    bid = float(row.get("bid", 0.0))
    ask = float(row.get("ask", 0.0))
    if bid <= 0.0 or ask <= 0.0:
        return float("inf")
    mid = 0.5 * (bid + ask)
    if mid <= 0.0:
        return float("inf")
    return (ask - bid) / mid


# ---------------------------------------------------------------------------
# Result builder
# ---------------------------------------------------------------------------


def _empty_result(
    symbol: str,
    sleeve: str,
    params: dict[str, Any],
    fold: tuple[str, str],
) -> dict[str, Any]:
    fold_start, fold_end = fold
    return {
        "symbol": symbol,
        "sleeve": sleeve,
        "fold_start": fold_start,
        "fold_end": fold_end,
        "params": json.dumps(params, sort_keys=True, default=str),
        "n_trades": 0,
        "sharpe": float("nan"),
        "hit_rate": 0.0,
        "pnl": 0.0,
        "max_dd": 0.0,
        "profit_factor": float("nan"),
        "t_stat": float("nan"),
        "bid_ask_cost": 0.0,
        "commission_cost": 0.0,
        "total_fees": 0.0,
        "kernel_version": REAL_KERNEL_VERSION,
    }


def _summarise(
    trades: list[_Trade],
    *,
    symbol: str,
    sleeve: str,
    params: dict[str, Any],
    fold: tuple[str, str],
) -> dict[str, Any]:
    fold_start, fold_end = fold
    if not trades:
        return _empty_result(symbol, sleeve, params, fold)

    returns = np.array([t.trade_return for t in trades], dtype=float)
    n = len(returns)
    bid_ask_cost = float(sum(t.bid_ask_cost for t in trades))
    commission_cost = float(sum(t.commission_cost for t in trades))
    total_fees = bid_ask_cost + commission_cost
    pnl = float((1.0 + returns).prod() - 1.0)
    hit_rate = float((returns > 0.0).mean())

    if n >= 2:
        mean = float(returns.mean())
        std = float(returns.std(ddof=1))
        sharpe = float(mean / std * math.sqrt(TRADING_DAYS_PER_YEAR)) if std > 0 else float("nan")
        t_stat = float(mean / (std / math.sqrt(n))) if std > 0 else float("nan")
    else:
        sharpe = float("nan")
        t_stat = float("nan")

    gross_wins = float(np.where(returns > 0.0, returns, 0.0).sum())
    gross_losses = float(-np.where(returns < 0.0, returns, 0.0).sum())
    if gross_losses > 0.0:
        profit_factor = gross_wins / gross_losses
    elif gross_wins > 0.0:
        profit_factor = float("inf")
    else:
        profit_factor = float("nan")

    equity = np.cumprod(1.0 + returns)
    peaks = np.maximum.accumulate(equity)
    drawdowns = equity / peaks - 1.0
    max_dd = float(-drawdowns.min()) if drawdowns.size else 0.0

    return {
        "symbol": symbol,
        "sleeve": sleeve,
        "fold_start": fold_start,
        "fold_end": fold_end,
        "params": json.dumps(params, sort_keys=True, default=str),
        "n_trades": n,
        "sharpe": sharpe,
        "hit_rate": hit_rate,
        "pnl": pnl,
        "max_dd": max_dd,
        "profit_factor": profit_factor,
        "t_stat": t_stat,
        "bid_ask_cost": bid_ask_cost,
        "commission_cost": commission_cost,
        "total_fees": total_fees,
        "kernel_version": REAL_KERNEL_VERSION,
    }


# ---------------------------------------------------------------------------
# Exit decision
# ---------------------------------------------------------------------------


def _decide_exit(
    *,
    bars_since_entry: int,
    pnl_pct: float,
    descending_stack_now: bool,
    upper_pct: float = DEFAULT_UPPER_BARRIER_PCT,
    lower_pct: float = DEFAULT_LOWER_BARRIER_PCT,
    max_bars: int = DEFAULT_MAX_HOLD_BARS,
) -> str | None:
    """Triple-barrier exit per Plan §2.6.5.

    Order of checks: upper (TP) -> lower (SL) -> time -> trend-violation.
    The trend-violation barrier abandons the bounce-fade thesis as soon
    as the descending-EMA stack breaks while we are in the trade.
    """

    if pnl_pct >= upper_pct:
        return "upper_barrier"
    if pnl_pct <= lower_pct:
        return "lower_barrier"
    if bars_since_entry >= max_bars:
        return "time_barrier"
    if not descending_stack_now:
        return "trend_violation"
    return None


# ---------------------------------------------------------------------------
# Param resolution
# ---------------------------------------------------------------------------


def _resolve_lookbacks(params: dict[str, Any]) -> tuple[int, ...]:
    raw = params.get("lookbacks")
    if isinstance(raw, tuple | list) and raw:
        return tuple(int(x) for x in raw)
    return QB_LOOKBACKS


def _resolve_dte_band(params: dict[str, Any]) -> tuple[int, int]:
    raw = params.get("dte_band")
    if isinstance(raw, tuple | list) and len(raw) == 2:
        return int(raw[0]), int(raw[1])
    return DEFAULT_DTE_BAND


def _resolve_catalyst_dates(params: dict[str, Any]) -> set[datetime.date]:
    raw = params.get("positive_catalyst_dates")
    if not raw:
        return set()
    out: set[datetime.date] = set()
    for x in raw:
        coerced = _coerce_date(x)
        if coerced is not None:
            out.add(coerced)
    return out


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def run_one_fold(
    *,
    symbol: str,
    params: dict[str, Any],
    fold: tuple[str, str],
    bars: pd.DataFrame,
    chains: pd.DataFrame | None,
    sleeve: str = SLEEVE_ID,
) -> dict[str, Any]:
    """Run a Sleeve QB backtest fold against real bars + EOD chains.

    See module docstring for the algorithm contract. The kernel-side
    dispatch always passes keyword args; ``sleeve`` is round-tripped to
    the result dict.
    """

    if bars is None or bars.empty or "close" not in bars.columns:
        return _empty_result(symbol, sleeve, params, fold)

    df = bars.sort_values("date").reset_index(drop=True).copy()
    df["date"] = df["date"].apply(_coerce_date)
    df = df.dropna(subset=["date"]).reset_index(drop=True)
    if df.empty:
        return _empty_result(symbol, sleeve, params, fold)

    lookbacks = _resolve_lookbacks(params)
    ensemble_pctile_threshold = float(
        params.get("ensemble_pctile_threshold", DEFAULT_ENSEMBLE_PCTILE_THRESHOLD)
    )
    close_in_range_max = float(params.get("close_in_range_max", DEFAULT_CLOSE_IN_RANGE_MAX))
    bounce_volume_ratio_max = float(
        params.get("bounce_volume_ratio_max", DEFAULT_BOUNCE_VOLUME_RATIO_MAX)
    )
    rsi14_lower = float(params.get("rsi14_lower", DEFAULT_RSI14_LOWER))
    rsi14_upper = float(params.get("rsi14_upper", DEFAULT_RSI14_UPPER))
    catalyst_blackout_days = int(
        params.get("catalyst_blackout_days", DEFAULT_CATALYST_BLACKOUT_DAYS)
    )
    atm_spread_max = float(params.get("liquidity_atm_spread_max", DEFAULT_ATM_SPREAD_MAX))
    cooldown_days = int(params.get("cooldown_days", DEFAULT_COOLDOWN_DAYS))
    daily_cap = int(params.get("daily_cap", DEFAULT_DAILY_CAP))
    upper_pct = float(params.get("upper_barrier_pct", DEFAULT_UPPER_BARRIER_PCT))
    lower_pct = float(params.get("lower_barrier_pct", DEFAULT_LOWER_BARRIER_PCT))
    max_bars = int(params.get("max_hold_bars", DEFAULT_MAX_HOLD_BARS))
    dte_band = _resolve_dte_band(params)
    commission_per_contract = float(
        params.get("commission_per_contract", DEFAULT_COMMISSION_PER_CONTRACT)
    )
    catalyst_dates = _resolve_catalyst_dates(params)

    close = df["close"].astype(float)
    high = df["high"].astype(float) if "high" in df.columns else close
    low = df["low"].astype(float) if "low" in df.columns else close
    open_ = df["open"].astype(float) if "open" in df.columns else close
    volume = (
        df["volume"].astype(float)
        if "volume" in df.columns
        else pd.Series(np.ones(len(df)), index=df.index)
    )

    descending = _descending_ema_stack(close)
    ensemble = _qb_ensemble(close, high, low, volume, lookbacks=lookbacks)
    pctile = _percentile_rank(ensemble)
    rsi14 = _rsi(close, 14)
    bar_pos = _close_in_bar_range(open_, high, low, close)
    bounce_volume_ratio = _bounce_volume(volume, lookbacks[-1] if lookbacks else 20)

    # Walk and trade.
    chains_df = chains.copy() if (chains is not None and not chains.empty) else None
    if chains_df is not None and "asof_date" in chains_df.columns:
        chains_df["asof_date"] = chains_df["asof_date"].apply(_coerce_date)

    open_position: dict[str, Any] | None = None
    trades: list[_Trade] = []
    last_entry_date: datetime.date | None = None
    daily_entry_count: dict[datetime.date, int] = {}
    bars_since_entry = 0

    for i in range(len(df)):
        bar = df.iloc[i]
        date = bar["date"]
        if date is None:
            continue
        descending_now = bool(descending.iloc[i]) if i < len(descending) else False

        # ----- mark-to-market + exit on currently open trade ----------------
        if open_position is not None:
            bars_since_entry += 1
            current_quote_long = _lookup_quote(
                chains_df,
                date,
                open_position["expiration"],
                open_position["strike"],
                right="P",
            )
            if current_quote_long is None:
                current_premium = float(open_position["last_premium"])
                current_spread = 0.0
            else:
                current_premium = _quote_mid(current_quote_long)
                current_spread = _quote_spread(current_quote_long)
                short_quote = _lookup_quote(
                    chains_df,
                    date,
                    open_position["expiration"],
                    open_position["short_strike"],
                    right="P",
                )
                if short_quote is not None:
                    current_premium = max(0.0, current_premium - _quote_mid(short_quote))
                    current_spread += _quote_spread(short_quote)

            entry_premium = float(open_position["entry_premium"])
            pnl_pct = (
                (current_premium - entry_premium) / entry_premium if entry_premium > 0 else 0.0
            )
            exit_reason = _decide_exit(
                bars_since_entry=bars_since_entry,
                pnl_pct=pnl_pct,
                descending_stack_now=descending_now,
                upper_pct=upper_pct,
                lower_pct=lower_pct,
                max_bars=max_bars,
            )
            if exit_reason is not None:
                legs = 2
                trades.append(
                    _Trade(
                        entry_date=open_position["entry_date"],
                        exit_date=date,
                        entry_premium=entry_premium,
                        exit_premium=float(current_premium),
                        bid_ask_cost=float(open_position["entry_spread"]) + float(current_spread),
                        commission_cost=2.0 * legs * commission_per_contract,
                        underlying_at_entry=float(open_position["underlying_at_entry"]),
                        structure="put_debit_spread",
                        exit_reason=exit_reason,
                    )
                )
                logger.info(
                    "sleeve_qb.exit",
                    extra={
                        "symbol": symbol,
                        "date": date.isoformat(),
                        "exit_reason": exit_reason,
                        "pnl_pct": float(pnl_pct),
                        "bars_since_entry": int(bars_since_entry),
                    },
                )
                open_position = None
                bars_since_entry = 0
                continue
            else:
                open_position["last_premium"] = float(current_premium)
                continue

        # ----- entry-side gates (Plan §2.6.3 sequence) ----------------------

        # Gate 1: hard regime gate -- descending EMA stack.
        if not descending_now:
            continue
        # Gate 2: ensemble percentile in top 15%.
        pctile_now = float(pctile.iloc[i]) if i < len(pctile) else 0.0
        if pctile_now < ensemble_pctile_threshold:
            continue
        # Gate 3: failed-breakout confirmation (close in lower half of range).
        bar_pos_now = float(bar_pos.iloc[i]) if i < len(bar_pos) else 1.0
        if bar_pos_now > close_in_range_max:
            continue
        # Gate 4: bounce volume declining.
        bvr_now = float(bounce_volume_ratio.iloc[i]) if i < len(bounce_volume_ratio) else 2.0
        if bvr_now > bounce_volume_ratio_max:
            continue
        # Gate 5: no positive catalyst within blackout window.
        if any(date <= cd and (cd - date).days <= catalyst_blackout_days for cd in catalyst_dates):
            continue
        # Gate 6: RSI(14) inside [35, 60].
        rsi14_now = float(rsi14.iloc[i]) if i < len(rsi14) else 50.0
        if rsi14_now < rsi14_lower or rsi14_now > rsi14_upper:
            continue
        # Gate 8: cooldown.
        if last_entry_date is not None and (date - last_entry_date).days < cooldown_days:
            continue
        # Gate 9: daily cap.
        if daily_entry_count.get(date, 0) >= daily_cap:
            continue

        # Gate 7: chain-side liquidity ATM spread + structure leg pick.
        chains_today = _chains_at(chains_df, date)
        if chains_today is None or chains_today.empty:
            logger.warning(
                "sleeve_qb.entry.skip_no_chain",
                extra={"symbol": symbol, "date": date.isoformat(), "fold": fold},
            )
            continue
        cl = float(bar["close"])
        atm_spread = _atm_put_spread_pct(chains_today, cl)
        if atm_spread > atm_spread_max:
            continue

        spread_legs = _select_put_spread_for_entry(chains_today, asof=date, dte_band=dte_band)
        if spread_legs is None:
            logger.warning(
                "sleeve_qb.entry.skip_no_spread",
                extra={"symbol": symbol, "date": date.isoformat(), "dte_band": list(dte_band)},
            )
            continue
        long_leg, short_leg = spread_legs
        long_mid = _quote_mid(long_leg)
        short_mid = _quote_mid(short_leg)
        entry_premium = max(0.0, long_mid - short_mid)
        entry_spread = _quote_spread(long_leg) + _quote_spread(short_leg)
        expiration = _coerce_date(long_leg.get("expiration"))
        short_strike = float(short_leg["strike"])
        long_strike = float(long_leg["strike"])

        if entry_premium <= 0.0 or expiration is None:
            continue

        open_position = {
            "entry_date": date,
            "entry_premium": float(entry_premium),
            "entry_spread": float(entry_spread),
            "underlying_at_entry": cl,
            "expiration": expiration,
            "strike": long_strike,
            "short_strike": short_strike,
            "last_premium": float(entry_premium),
        }
        bars_since_entry = 0
        last_entry_date = date
        daily_entry_count[date] = daily_entry_count.get(date, 0) + 1
        logger.info(
            "sleeve_qb.entry.opened",
            extra={
                "symbol": symbol,
                "date": date.isoformat(),
                "structure": "put_debit_spread",
                "ensemble_pctile": pctile_now,
                "rsi14": rsi14_now,
                "bar_pos": bar_pos_now,
                "bounce_vol_ratio": bvr_now,
            },
        )

    # End-of-fold force-close.
    if open_position is not None and len(df) > 0:
        last_bar = df.iloc[-1]
        date = last_bar["date"]
        current_quote = _lookup_quote(
            chains_df,
            date,
            open_position["expiration"],
            open_position["strike"],
            right="P",
        )
        if current_quote is not None:
            current_premium = _quote_mid(current_quote)
            current_spread = _quote_spread(current_quote)
            short_quote = _lookup_quote(
                chains_df,
                date,
                open_position["expiration"],
                open_position["short_strike"],
                right="P",
            )
            if short_quote is not None:
                current_premium = max(0.0, current_premium - _quote_mid(short_quote))
                current_spread += _quote_spread(short_quote)
        else:
            current_premium = float(open_position["last_premium"])
            current_spread = 0.0
        legs = 2
        trades.append(
            _Trade(
                entry_date=open_position["entry_date"],
                exit_date=date,
                entry_premium=float(open_position["entry_premium"]),
                exit_premium=float(current_premium),
                bid_ask_cost=float(open_position["entry_spread"]) + float(current_spread),
                commission_cost=2.0 * legs * commission_per_contract,
                underlying_at_entry=float(open_position["underlying_at_entry"]),
                structure="put_debit_spread",
                exit_reason="end_of_fold",
            )
        )

    return _summarise(trades, symbol=symbol, sleeve=sleeve, params=params, fold=fold)


def _lookup_quote(
    chains_df: pd.DataFrame | None,
    date: datetime.date,
    expiration: datetime.date,
    strike: float,
    *,
    right: str = "P",
) -> pd.Series | None:
    today = _chains_at(chains_df, date)
    if today is None or today.empty:
        return None
    if "right" in today.columns:
        today = today[today["right"].astype(str).str.upper() == right.upper()]
    if "expiration" in today.columns:
        exp_match = today["expiration"].apply(_coerce_date) == expiration
        today = today[exp_match]
    if today.empty:
        return None
    if "strike" in today.columns:
        diffs = (today["strike"].astype(float) - float(strike)).abs()
        idx = diffs.idxmin()
        return today.loc[idx]
    return today.iloc[0]


__all__ = [
    "ATR_WINDOW",
    "DEFAULT_ATM_SPREAD_MAX",
    "DEFAULT_BOUNCE_VOLUME_RATIO_MAX",
    "DEFAULT_CATALYST_BLACKOUT_DAYS",
    "DEFAULT_CLOSE_IN_RANGE_MAX",
    "DEFAULT_COMMISSION_PER_CONTRACT",
    "DEFAULT_COOLDOWN_DAYS",
    "DEFAULT_DAILY_CAP",
    "DEFAULT_DTE_BAND",
    "DEFAULT_ENSEMBLE_PCTILE_THRESHOLD",
    "DEFAULT_LOWER_BARRIER_PCT",
    "DEFAULT_MAX_HOLD_BARS",
    "DEFAULT_RSI14_LOWER",
    "DEFAULT_RSI14_UPPER",
    "DEFAULT_UPPER_BARRIER_PCT",
    "DELTA_TOLERANCE",
    "EMA_FAST",
    "EMA_MED",
    "EMA_SLOW",
    "EMA_TREND",
    "PCTILE_WINDOW",
    "QB_LOOKBACKS",
    "REAL_KERNEL_VERSION",
    "SLEEVE_ID",
    "SPREAD_LONG_PUT_DELTA",
    "SPREAD_SHORT_PUT_DELTA",
    "TRADING_DAYS_PER_YEAR",
    "run_one_fold",
]
