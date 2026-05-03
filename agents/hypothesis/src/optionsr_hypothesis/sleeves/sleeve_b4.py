"""Sleeve B4 -- Post-Capitulation Rebound Fade real-kernel ``run_one_fold``.

Counterpart to the (intentionally dormant) live scanner module
:mod:`optionsr_hypothesis.sleeves.b4`. The dormant scanner's docstring
explicitly reserves B4 for a *distinct* future hypothesis on a
different timeframe than QB's 1-5 day hold and distinct from B3's
buy-the-capitulation entry. This module owns that future hypothesis
as the **research-side backtest runner** the Modal kernel invokes
when ``kernel_mode="real"``.

The kernel resolves this module via ``_resolve_sleeve_runner("b4")``
-> ``sleeve_b4.run_one_fold`` (the ``sleeve_`` prefix wins over the
live ``b4`` module which remains a no-op SCANNER per the dormancy
contract).

Strategy: post-capitulation rebound fade
----------------------------------------

Where Sleeve B3 *buys* the capitulation low and where Sleeve QB fades
short overbought rallies on a 1-5 day hold, B4 enters a **medium-hold
bearish position** *after* a sharp drawdown has reversed: it fades
the dead-cat bounce that often follows a 20%+ drawdown event. This
is structurally distinct from QB (longer hold, requires prior
drawdown context) and from B3 (opposite direction, opposite signal
sign).

Algorithm
---------

1. Four per-lookback components on lookback set ``[10, 20, 40, 60]``.
   Aligned so "more positive = stronger fade signal":

   * ``rebound_strength_L``    -- (close - rolling_min_L) / rolling_min_L,
                                  i.e. percent off the L-day low.
   * ``prior_drawdown_depth_L`` -- abs((rolling_min_L - rolling_max_L)
                                  / rolling_max_L) -- the magnitude of
                                  the drawdown the rebound is fading.
   * ``rsi_overbought_L``      -- RSI(L) clipped to [0, 100], rescaled
                                  so >=70 maps near 1.0.
   * ``vix_normalization``     -- 1 - normalised distance from the
                                  rolling 60d VIX low (smaller spread
                                  vs the recent low = more decay).

2. Per-lookback aggregation: equal-weight mean of the four components,
   winsorized at +/-3 sigma, rescaled to ``[0, 20]``.

3. Ensemble score: equal-weight mean across the four lookbacks.

4. **Entry gates (six)**:

   1. ensemble score >= ``ensemble_score_threshold`` (default 12.0).
   2. per-lookback agreement count >= ``per_lookback_agreement_count_min``
      (default 3 of 4) above ``per_lookback_agreement_floor`` (default 11.0).
   3. rsi_20 >= ``rsi_overbought_floor`` (default 70.0).
   4. drawdown_recovery_pct >= ``drawdown_recovery_floor`` (default 0.50)
      where ``drawdown_recovery_pct`` = (close - low_60) / (high_60 - low_60).
   5. earnings blackout (``earnings_blackout_days``, default 7).
   6. cooldown (``cooldown_days``, default 5) and daily_cap (default 2).

5. **Structure** (single-regime, fade puts):

   * ``put_debit_spread`` 21-30 DTE, long delta -0.45, short delta -0.20.
     Strict bear spread: short strike *below* long strike so debit > 0.

6. **Triple-barrier exit**:

   * upper_barrier (TP):  pnl_pct >= +40%.
   * lower_barrier (SL):  pnl_pct <= -50%.
   * time_barrier:        held for ``max_hold_bars`` (default 15) bars.
   * signal_decay:        ensemble below ``decay_threshold`` (default 10)
                          for ``decay_bar_count`` (default 2) bars.

Result contract mirrors B3 / A2 verbatim:
``symbol, sleeve, fold_start, fold_end, params (json), n_trades,
sharpe, hit_rate, pnl, max_dd, profit_factor, t_stat, bid_ask_cost,
commission_cost, total_fees, kernel_version="1.0.0-real"``.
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
SLEEVE_ID: Final[str] = "b4"

# ---------------------------------------------------------------------------
# Locked constants
# ---------------------------------------------------------------------------

#: Lookback set. Shorter than B3's because rebound-fade unfolds faster.
B4_LOOKBACKS: Final[tuple[int, ...]] = (10, 20, 40, 60)

#: Per-leg commission floor.
DEFAULT_COMMISSION_PER_CONTRACT: Final[float] = 0.65

#: Trading days per year for sharpe / t-stat annualisation.
TRADING_DAYS_PER_YEAR: Final[int] = 252

#: Default ensemble threshold (out of 20).
DEFAULT_ENSEMBLE_THRESHOLD: Final[float] = 12.0

#: Per-lookback agreement floor + count.
DEFAULT_PER_LOOKBACK_FLOOR: Final[float] = 11.0
DEFAULT_PER_LOOKBACK_COUNT: Final[int] = 3

#: RSI(20) overbought floor (gate 3).
DEFAULT_RSI_OVERBOUGHT_FLOOR: Final[float] = 70.0

#: Drawdown recovery floor (gate 4) -- close at >=50% of the 60d range.
DEFAULT_DRAWDOWN_RECOVERY_FLOOR: Final[float] = 0.50

#: Earnings blackout window in trading days.
DEFAULT_EARNINGS_BLACKOUT_DAYS: Final[int] = 7

#: Cooldown between consecutive B4 entries on the same name.
DEFAULT_COOLDOWN_DAYS: Final[int] = 5

#: Daily cap on B4 entries per fold-day.
DEFAULT_DAILY_CAP: Final[int] = 2

#: Triple-barrier defaults.
DEFAULT_UPPER_BARRIER_PCT: Final[float] = 0.40
DEFAULT_LOWER_BARRIER_PCT: Final[float] = -0.50
DEFAULT_MAX_HOLD_BARS: Final[int] = 15
DEFAULT_DECAY_THRESHOLD: Final[float] = 10.0
DEFAULT_DECAY_BAR_COUNT: Final[int] = 2

#: Structure DTE band (single-regime).
DTE_BAND_PUT_SPREAD: Final[tuple[int, int]] = (21, 30)

#: Long / short delta targets for the put-debit spread.
SPREAD_LONG_DELTA: Final[float] = 0.45
SPREAD_SHORT_DELTA: Final[float] = 0.20
DELTA_TOLERANCE: Final[float] = 0.05

#: Sign convention -- aligned so "more positive = stronger fade".
_COMPONENT_SIGN: Final[dict[str, float]] = {
    "rebound_strength": 1.0,
    "prior_drawdown_depth": 1.0,
    "rsi_overbought": 1.0,
    "vix_normalization": 1.0,
}

#: Component keys (stable order for ablation tests).
B4_COMPONENT_KEYS: Final[tuple[str, ...]] = (
    "rebound_strength",
    "prior_drawdown_depth",
    "rsi_overbought",
    "vix_normalization",
)


# ---------------------------------------------------------------------------
# Indicator helpers
# ---------------------------------------------------------------------------


def _rebound_strength(close: pd.Series, lookback: int) -> pd.Series:
    """Rebound score in [0, 1].

    (close - rolling_min_L) / rolling_min_L is the percent off the
    L-day low. Rescaled so a 15% rebound saturates to 1.0.
    """

    rolling_min = close.rolling(window=lookback, min_periods=1).min()
    rebound = (close - rolling_min) / rolling_min.replace(0.0, np.nan)
    raw = rebound.replace([np.inf, -np.inf], np.nan).fillna(0.0)
    return (raw / 0.15).clip(0.0, 1.0)


def _prior_drawdown_depth(close: pd.Series, lookback: int) -> pd.Series:
    """Prior-drawdown score in [0, 1].

    abs((rolling_min - rolling_max) / rolling_max) over the L-day
    window. Rescaled so a 25% drawdown saturates to 1.0.
    """

    rolling_min = close.rolling(window=lookback, min_periods=1).min()
    rolling_max = close.rolling(window=lookback, min_periods=1).max()
    dd = (rolling_min - rolling_max) / rolling_max.replace(0.0, np.nan)
    raw = dd.abs().replace([np.inf, -np.inf], np.nan).fillna(0.0)
    return (raw / 0.25).clip(0.0, 1.0)


def _rsi(close: pd.Series, lookback: int) -> pd.Series:
    """Wilder's RSI in [0, 100].

    When avg_loss is zero (an uninterrupted uptrend in the window),
    RSI saturates to 100; when avg_gain is zero, it saturates to 0.
    Constant series (both zero) is mapped to the neutral 50 reading.
    """

    diff = close.diff()
    gain = diff.clip(lower=0.0)
    loss = (-diff).clip(lower=0.0)
    avg_gain = gain.rolling(window=lookback, min_periods=lookback).mean()
    avg_loss = loss.rolling(window=lookback, min_periods=lookback).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    # Saturate by gain/loss sign when rs is NaN.
    saturate = pd.Series(np.full(len(close), 50.0), index=close.index)
    saturate = saturate.where(~((avg_loss == 0.0) & (avg_gain > 0.0)), 100.0)
    saturate = saturate.where(~((avg_gain == 0.0) & (avg_loss > 0.0)), 0.0)
    rsi = rsi.where(rsi.notna(), saturate)
    return rsi.fillna(50.0).clip(0.0, 100.0)


def _rsi_overbought_score(close: pd.Series, lookback: int) -> pd.Series:
    """Map RSI to a [0, 1] overbought score (>=70 saturates near 1.0).

    Linear ramp from 50 -> 1 to 80 -> 1, clipped below 50 to 0.
    """

    rsi = _rsi(close, lookback)
    score = (rsi - 50.0) / 30.0
    return score.clip(0.0, 1.0)


def _vix_normalization_score(vix: pd.Series, lookback: int = 60) -> pd.Series:
    """1 - normalised distance from rolling-60d VIX low.

    Maps a falling VIX (decay back toward the recent low) to ~1.0;
    a freshly spiking VIX maps to ~0.0.
    """

    rolling_min = vix.rolling(window=lookback, min_periods=2).min()
    rolling_max = vix.rolling(window=lookback, min_periods=2).max()
    span = (rolling_max - rolling_min).replace(0.0, np.nan)
    pos = (vix - rolling_min) / span
    score = 1.0 - pos
    return score.clip(0.0, 1.0).fillna(0.5)


def _drawdown_recovery_pct(close: pd.Series, lookback: int = 60) -> pd.Series:
    """(close - low_L) / (high_L - low_L) in [0, 1]."""

    rolling_min = close.rolling(window=lookback, min_periods=1).min()
    rolling_max = close.rolling(window=lookback, min_periods=1).max()
    span = (rolling_max - rolling_min).replace(0.0, np.nan)
    rec = (close - rolling_min) / span
    return rec.clip(0.0, 1.0).fillna(0.0)


def _winsorize(series: pd.Series, sigma: float = 3.0) -> pd.Series:
    if series.empty:
        return series
    mean = series.mean(skipna=True)
    std = series.std(skipna=True, ddof=0)
    if not np.isfinite(std) or std == 0.0:
        return series.fillna(0.0)
    upper = mean + sigma * std
    lower = mean - sigma * std
    return series.clip(lower=lower, upper=upper).fillna(mean)


def _rescale_to_b4_score(values: pd.Series) -> pd.Series:
    """Map a [0, 1]-ish equal-weight mean to [0, 20].

    Each component is in [0, 1], so the equal-weight mean is in
    [0, 1]. Linear rescale to [0, 20].
    """

    return (values * 20.0).clip(0.0, 20.0)


def _per_lookback_score(
    *,
    close: pd.Series,
    vix: pd.Series,
    lookback: int,
    drop_components: frozenset[str] = frozenset(),
) -> pd.Series:
    """Compute the per-lookback B4 score in [0, 20] for one symbol."""

    components: dict[str, pd.Series] = {}
    if "rebound_strength" not in drop_components:
        components["rebound_strength"] = _rebound_strength(close, lookback)
    if "prior_drawdown_depth" not in drop_components:
        components["prior_drawdown_depth"] = _prior_drawdown_depth(close, lookback)
    if "rsi_overbought" not in drop_components:
        components["rsi_overbought"] = _rsi_overbought_score(close, lookback)
    if "vix_normalization" not in drop_components:
        components["vix_normalization"] = _vix_normalization_score(vix)

    if not components:
        return pd.Series(np.zeros(len(close)), index=close.index)

    aligned = pd.DataFrame(components).reindex(close.index).fillna(0.0)
    signed = pd.DataFrame(
        {key: aligned[key] * _COMPONENT_SIGN.get(key, 1.0) for key in aligned.columns}
    )
    raw_mean = signed.mean(axis=1)
    winsorized = _winsorize(raw_mean)
    return _rescale_to_b4_score(winsorized)


def _ensemble_from_per_lookback(per_lookback_df: pd.DataFrame) -> pd.Series:
    if per_lookback_df.empty:
        return pd.Series(dtype=float)
    return per_lookback_df.mean(axis=1, skipna=True).fillna(0.0)


def _agreement_count(per_lookback_df: pd.DataFrame, threshold: float) -> pd.Series:
    if per_lookback_df.empty:
        return pd.Series(dtype=int)
    return (per_lookback_df >= threshold).sum(axis=1).astype(int)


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
    """Pick a put closest to ``target_delta`` (absolute value) inside the DTE band."""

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
    """Pick a put-debit spread (long ~0.45 delta, short ~0.20 delta).

    Bear put-debit: long higher-strike put + short lower-strike put.
    Debit is positive when long_strike > short_strike (the long put
    is more expensive because it's closer to ATM / further ITM).
    """

    long_leg = _select_put_for_entry(
        chains_today,
        asof=asof,
        dte_band=dte_band,
        target_delta=SPREAD_LONG_DELTA,
    )
    short_leg = _select_put_for_entry(
        chains_today,
        asof=asof,
        dte_band=dte_band,
        target_delta=SPREAD_SHORT_DELTA,
    )
    if long_leg is None or short_leg is None:
        return None
    if float(long_leg.get("strike", 0.0)) <= float(short_leg.get("strike", 0.0)):
        # Spread debit must be positive: long strike > short strike for puts.
        return None
    return long_leg, short_leg


def _atm_spread_pct(chains_today: pd.DataFrame, underlying: float) -> float:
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
    current_b4_ensemble: float,
    bars_below_decay: int,
    upper_pct: float = DEFAULT_UPPER_BARRIER_PCT,
    lower_pct: float = DEFAULT_LOWER_BARRIER_PCT,
    max_bars: int = DEFAULT_MAX_HOLD_BARS,
    decay_threshold: float = DEFAULT_DECAY_THRESHOLD,
    decay_bar_count: int = DEFAULT_DECAY_BAR_COUNT,
) -> str | None:
    """Triple-barrier exit. Order: upper -> lower -> time -> signal-decay."""

    if pnl_pct >= upper_pct:
        return "upper_barrier"
    if pnl_pct <= lower_pct:
        return "lower_barrier"
    if bars_since_entry >= max_bars:
        return "time_barrier"
    if bars_below_decay >= decay_bar_count and current_b4_ensemble < decay_threshold:
        return "signal_decay"
    return None


# ---------------------------------------------------------------------------
# Param resolution
# ---------------------------------------------------------------------------


def _resolve_lookbacks(params: dict[str, Any]) -> tuple[int, ...]:
    raw = params.get("lookbacks")
    if isinstance(raw, tuple | list) and raw:
        return tuple(int(x) for x in raw)
    return B4_LOOKBACKS


def _resolve_drop_components(params: dict[str, Any]) -> frozenset[str]:
    raw = params.get("drop_components")
    if isinstance(raw, tuple | list | set | frozenset):
        return frozenset(str(x) for x in raw)
    return frozenset()


def _resolve_vix_series(
    params: dict[str, Any], dates: pd.Series, default_vix: float = 22.0
) -> pd.Series:
    """Build a VIX series indexed to ``dates``.

    Order: pandas Series at ``params["vix_series"]`` > scalar ``params["vix"]``
    broadcast > constant ``default_vix``.
    """

    series = params.get("vix_series")
    if isinstance(series, pd.Series) and not series.empty:
        idx = pd.to_datetime(dates)
        try:
            aligned = series.reindex(idx).ffill().bfill()
            return aligned.reset_index(drop=True).astype(float)
        except (KeyError, ValueError, TypeError):
            return pd.Series([float(series.iloc[-1])] * len(dates))
    raw = params.get("vix")
    if isinstance(raw, int | float) and np.isfinite(raw):
        return pd.Series([float(raw)] * len(dates))
    return pd.Series([float(default_vix)] * len(dates))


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
    """Run a Sleeve B4 backtest fold against real bars + EOD chains.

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
    drop_components = _resolve_drop_components(params)
    ensemble_threshold = float(params.get("ensemble_score_threshold", DEFAULT_ENSEMBLE_THRESHOLD))
    per_lookback_floor = float(
        params.get("per_lookback_agreement_floor", DEFAULT_PER_LOOKBACK_FLOOR)
    )
    per_lookback_count_min = int(
        params.get("per_lookback_agreement_count_min", DEFAULT_PER_LOOKBACK_COUNT)
    )
    rsi_overbought_floor = float(params.get("rsi_overbought_floor", DEFAULT_RSI_OVERBOUGHT_FLOOR))
    drawdown_recovery_floor = float(
        params.get("drawdown_recovery_floor", DEFAULT_DRAWDOWN_RECOVERY_FLOOR)
    )
    earnings_blackout_days = int(
        params.get("earnings_blackout_days", DEFAULT_EARNINGS_BLACKOUT_DAYS)
    )
    cooldown_days = int(params.get("cooldown_days", DEFAULT_COOLDOWN_DAYS))
    daily_cap = int(params.get("daily_cap", DEFAULT_DAILY_CAP))
    upper_pct = float(params.get("upper_barrier_pct", DEFAULT_UPPER_BARRIER_PCT))
    lower_pct = float(params.get("lower_barrier_pct", DEFAULT_LOWER_BARRIER_PCT))
    max_bars = int(params.get("max_hold_bars", DEFAULT_MAX_HOLD_BARS))
    decay_threshold = float(params.get("decay_threshold", DEFAULT_DECAY_THRESHOLD))
    decay_bar_count = int(params.get("decay_bar_count", DEFAULT_DECAY_BAR_COUNT))
    commission_per_contract = float(
        params.get("commission_per_contract", DEFAULT_COMMISSION_PER_CONTRACT)
    )

    earnings_dates = {_coerce_date(x) for x in (params.get("earnings_dates") or [])}
    earnings_dates.discard(None)

    close = df["close"].astype(float)
    vix = _resolve_vix_series(params, df["date"])

    per_lookback: dict[int, pd.Series] = {}
    for lookback in lookbacks:
        per_lookback[lookback] = _per_lookback_score(
            close=close,
            vix=vix,
            lookback=lookback,
            drop_components=drop_components,
        )
    pl_df = pd.DataFrame(per_lookback)
    ensemble = _ensemble_from_per_lookback(pl_df)
    agreement = _agreement_count(pl_df, threshold=per_lookback_floor)

    # Derived gating series.
    rsi_20 = _rsi(close, 20)
    drawdown_recovery = _drawdown_recovery_pct(close, 60)

    chains_df = chains.copy() if (chains is not None and not chains.empty) else None
    if chains_df is not None and "asof_date" in chains_df.columns:
        chains_df["asof_date"] = chains_df["asof_date"].apply(_coerce_date)

    open_position: dict[str, Any] | None = None
    trades: list[_Trade] = []
    last_entry_date: datetime.date | None = None
    daily_entry_count: dict[datetime.date, int] = {}
    bars_below_decay = 0
    bars_since_entry = 0

    for i in range(len(df)):
        bar = df.iloc[i]
        date = bar["date"]
        if date is None:
            continue
        ens_now = float(ensemble.iloc[i]) if i < len(ensemble) else 0.0
        agr_now = int(agreement.iloc[i]) if i < len(agreement) else 0

        if open_position is None:
            bars_below_decay = bars_below_decay + 1 if ens_now < decay_threshold else 0
        else:
            bars_below_decay = bars_below_decay + 1 if ens_now < decay_threshold else 0
            bars_since_entry += 1

        # ----- mark-to-market + exit on currently open trade ----------------
        if open_position is not None:
            current_quote_long = _lookup_quote(
                chains_df, date, open_position["expiration"], open_position["strike"]
            )
            if current_quote_long is None:
                current_premium = open_position["last_premium"]
                current_spread = 0.0
            else:
                current_premium = _quote_mid(current_quote_long)
                current_spread = _quote_spread(current_quote_long)
                if open_position.get("structure") == "put_debit_spread":
                    short_quote = _lookup_quote(
                        chains_df,
                        date,
                        open_position["expiration"],
                        open_position["short_strike"],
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
                current_b4_ensemble=ens_now,
                bars_below_decay=bars_below_decay,
                upper_pct=upper_pct,
                lower_pct=lower_pct,
                max_bars=max_bars,
                decay_threshold=decay_threshold,
                decay_bar_count=decay_bar_count,
            )
            if exit_reason is not None:
                legs = 2 if open_position.get("structure") == "put_debit_spread" else 1
                trades.append(
                    _Trade(
                        entry_date=open_position["entry_date"],
                        exit_date=date,
                        entry_premium=entry_premium,
                        exit_premium=float(current_premium),
                        bid_ask_cost=float(open_position["entry_spread"]) + float(current_spread),
                        commission_cost=2.0 * legs * commission_per_contract,
                        underlying_at_entry=float(open_position["underlying_at_entry"]),
                        structure=str(open_position.get("structure", "put_debit_spread")),
                        exit_reason=exit_reason,
                    )
                )
                logger.info(
                    "sleeve_b4.exit.WIRING_PROVEN",
                    extra={
                        "symbol": symbol,
                        "date": date.isoformat(),
                        "exit_reason": exit_reason,
                        "pnl_pct": pnl_pct,
                    },
                )
                open_position = None
                bars_since_entry = 0
                continue
            else:
                open_position["last_premium"] = float(current_premium)
                continue

        # ----- entry-side gates ---------------------------------------------

        # Gate 5: earnings blackout.
        if any(date <= ed and (ed - date).days <= earnings_blackout_days for ed in earnings_dates):
            logger.debug(
                "sleeve_b4.entry.skip_earnings",
                extra={"symbol": symbol, "date": date.isoformat()},
            )
            continue
        # Gate 1: ensemble score threshold.
        if ens_now < ensemble_threshold:
            continue
        # Gate 2: per-lookback agreement count.
        if agr_now < per_lookback_count_min:
            continue
        # Gate 3: RSI(20) overbought floor.
        rsi_now = float(rsi_20.iloc[i]) if i < len(rsi_20) else 50.0
        if rsi_now < rsi_overbought_floor:
            continue
        # Gate 4: drawdown recovery floor.
        rec_now = float(drawdown_recovery.iloc[i]) if i < len(drawdown_recovery) else 0.0
        if rec_now < drawdown_recovery_floor:
            continue
        # Gate 6 (cooldown).
        if last_entry_date is not None and (date - last_entry_date).days < cooldown_days:
            continue
        # Gate 6 (daily cap).
        if daily_entry_count.get(date, 0) >= daily_cap:
            continue

        # Chain-side gate: ATM spread + structure leg pick.
        chains_today = _chains_at(chains_df, date)
        if chains_today is None or chains_today.empty:
            logger.warning(
                "sleeve_b4.entry.skip_no_chain",
                extra={"symbol": symbol, "date": date.isoformat(), "fold": fold},
            )
            continue
        cl = float(bar["close"])
        atm_spread = _atm_spread_pct(chains_today, cl)
        if atm_spread > float(params.get("liquidity_atm_spread_max", 0.05)):
            continue

        spread_legs = _select_put_spread_for_entry(
            chains_today, asof=date, dte_band=DTE_BAND_PUT_SPREAD
        )
        if spread_legs is None:
            logger.warning(
                "sleeve_b4.entry.skip_no_spread",
                extra={"symbol": symbol, "date": date.isoformat()},
            )
            continue
        long_leg, short_leg = spread_legs
        long_mid = _quote_mid(long_leg)
        short_mid = _quote_mid(short_leg)
        entry_premium = max(0.0, long_mid - short_mid)
        entry_spread = _quote_spread(long_leg) + _quote_spread(short_leg)
        expiration = _coerce_date(long_leg.get("expiration"))
        long_strike = float(long_leg["strike"])
        short_strike = float(short_leg["strike"])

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
            "structure": "put_debit_spread",
            "last_premium": float(entry_premium),
        }
        bars_since_entry = 0
        last_entry_date = date
        daily_entry_count[date] = daily_entry_count.get(date, 0) + 1
        logger.info(
            "sleeve_b4.entry.WIRING_PROVEN",
            extra={
                "symbol": symbol,
                "date": date.isoformat(),
                "structure": "put_debit_spread",
                "ensemble": ens_now,
                "agreement": agr_now,
                "rsi": rsi_now,
                "drawdown_recovery": rec_now,
            },
        )

    # End-of-fold force-close.
    if open_position is not None and len(df) > 0:
        last_bar = df.iloc[-1]
        date = last_bar["date"]
        current_quote = _lookup_quote(
            chains_df, date, open_position["expiration"], open_position["strike"]
        )
        if current_quote is not None:
            current_premium = _quote_mid(current_quote)
            current_spread = _quote_spread(current_quote)
            if open_position.get("structure") == "put_debit_spread":
                short_quote = _lookup_quote(
                    chains_df, date, open_position["expiration"], open_position["short_strike"]
                )
                if short_quote is not None:
                    current_premium = max(0.0, current_premium - _quote_mid(short_quote))
                    current_spread += _quote_spread(short_quote)
        else:
            current_premium = float(open_position["last_premium"])
            current_spread = 0.0
        legs = 2 if open_position.get("structure") == "put_debit_spread" else 1
        trades.append(
            _Trade(
                entry_date=open_position["entry_date"],
                exit_date=date,
                entry_premium=float(open_position["entry_premium"]),
                exit_premium=float(current_premium),
                bid_ask_cost=float(open_position["entry_spread"]) + float(current_spread),
                commission_cost=2.0 * legs * commission_per_contract,
                underlying_at_entry=float(open_position["underlying_at_entry"]),
                structure=str(open_position.get("structure", "put_debit_spread")),
                exit_reason="end_of_fold",
            )
        )
        logger.info(
            "sleeve_b4.exit.WIRING_PROVEN",
            extra={
                "symbol": symbol,
                "date": date.isoformat(),
                "exit_reason": "end_of_fold",
            },
        )

    return _summarise(trades, symbol=symbol, sleeve=sleeve, params=params, fold=fold)


def _lookup_quote(
    chains_df: pd.DataFrame | None,
    date: datetime.date,
    expiration: datetime.date,
    strike: float,
) -> pd.Series | None:
    today = _chains_at(chains_df, date)
    if today is None or today.empty:
        return None
    if "right" in today.columns:
        today = today[today["right"].astype(str).str.upper() == "P"]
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
    "B4_COMPONENT_KEYS",
    "B4_LOOKBACKS",
    "DEFAULT_COMMISSION_PER_CONTRACT",
    "DEFAULT_COOLDOWN_DAYS",
    "DEFAULT_DAILY_CAP",
    "DEFAULT_DECAY_BAR_COUNT",
    "DEFAULT_DECAY_THRESHOLD",
    "DEFAULT_DRAWDOWN_RECOVERY_FLOOR",
    "DEFAULT_EARNINGS_BLACKOUT_DAYS",
    "DEFAULT_ENSEMBLE_THRESHOLD",
    "DEFAULT_LOWER_BARRIER_PCT",
    "DEFAULT_MAX_HOLD_BARS",
    "DEFAULT_PER_LOOKBACK_COUNT",
    "DEFAULT_PER_LOOKBACK_FLOOR",
    "DEFAULT_RSI_OVERBOUGHT_FLOOR",
    "DEFAULT_UPPER_BARRIER_PCT",
    "DTE_BAND_PUT_SPREAD",
    "REAL_KERNEL_VERSION",
    "SLEEVE_ID",
    "run_one_fold",
]
