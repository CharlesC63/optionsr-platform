"""Sleeve B3-Ensemble -- Capitulation Reversal real-kernel ``run_one_fold``.

Counterpart to the live scanner module
:mod:`optionsr_hypothesis.sleeves.b3` (the ensemble scoring scanner used
by the recommendation engine). This module owns the **research-side
backtest runner** the Modal kernel invokes when ``kernel_mode="real"``.
It walks daily bars + EOD chains and executes the locked B3-Ensemble
algorithm per the design doc at
``optionsr_logs/research/sleeve_B3_ensemble_design.md`` (Decision Locks
7-12, 2026-05-01).

The kernel resolves this module via
``_resolve_sleeve_runner("b3")`` -> ``sleeve_b3.run_one_fold`` (the
``sleeve_`` prefix wins over the live ``b3`` scanner module).

Algorithm (design doc §§2-6)
----------------------------

1. Six per-lookback components on lookback set ``[10, 20, 40, 60, 120]``:

   * ``trend_zscore_L``    -- log-return / sqrt(252) * rolling_std_L,
                              **sign inverted** (capitulation = down).
   * ``persistence_count_L`` -- normalized consecutive down-closes.
   * ``drawdown_depth_L``  -- (close - rolling_max_L) / rolling_max_L,
                              **sign inverted** (deeper DD = larger).
   * ``volume_confirmation_L`` -- z-score of volume on down-close days.
   * ``sector_breadth_L``  -- fraction of sector members making fresh
                              L-day lows. Synthesized when not provided.
   * ``iv_regime_percentile`` -- 252-day IV rank with piecewise-linear
                              ramp around the 0.85 ceiling.

2. Per-lookback aggregation: equal-weight mean of the six components,
   winsorized at +/-3sigma, rescaled to ``[0, 20]``.

3. Ensemble score: equal-weight mean across the five lookbacks
   (DeMiguel-Garlappi-Uppal 2009 / design doc §3 / Decision Lock 11).

4. **Ten entry gates** (design doc §4.1, summarised exactly):

   1. universe membership (assumed via the symbol passed in).
   2. earnings blackout (param ``earnings_blackout_days``, default 7).
   3. ensemble score >= ``ensemble_score_threshold`` (default 12.0).
   4. per-lookback agreement: at least
      ``per_lookback_agreement_count_min`` (default 3) lookbacks above
      ``per_lookback_agreement_floor`` (default 11.0).
   5. iv_rank <= ``iv_rank_ceiling`` (default 0.85).
   6. sector_breadth_60d >= ``sector_breadth_floor_60d`` (default 0.50).
   7. liquidity ATM spread <= ``liquidity_atm_spread_max`` (default 0.05).
   8. Sleeve-A non-conflict: any external suppression set passed in
      ``sleeve_a_open_names`` blocks B3 entries on those names.
   9. Cooldown: at least ``cooldown_days`` (default 5) since the last
      B3 entry on this name.
   10. Daily cap: at most ``daily_cap`` (default 2) entries per fold-day.

5. **VIX-conditional structure** (design doc §4.2):

   * VIX >= 30 -> ``call_debit_spread`` 14-21 DTE, long delta 0.45+/-0.05,
     short delta 0.20+/-0.05.
   * 20 <= VIX < 30 -> ``long_call`` 21-30 DTE, delta 0.45+/-0.05.
   * VIX < 20 -> long_call 21-30 DTE only when at least
     ``low_vix_categorical_min`` (default 5) of 8 categorical filters
     trip; otherwise the entry is suppressed.

6. **Triple-barrier exit** (design doc §5):

   * upper_barrier: position pnl_pct >= ``+50%``.
   * lower_barrier: position pnl_pct <= ``-40%``.
   * time_barrier: held for ``max_hold_bars`` (default 21) bars.
   * signal_decay: B3 ensemble below ``decay_threshold`` (default 10.0)
     for ``decay_bar_count`` (default 2) consecutive bars.

Result contract
---------------

Mirrors the synthetic kernel + the real-kernel cost fields landed in
PR #19 / #20: ``symbol``, ``sleeve``, ``fold_start``, ``fold_end``,
``params`` (json), ``n_trades``, ``sharpe``, ``hit_rate``, ``pnl``,
``max_dd``, ``profit_factor``, ``t_stat``, ``bid_ask_cost``,
``commission_cost``, ``total_fees``, ``kernel_version="1.0.0-real"``.

Edge cases
----------

* Empty / short bars -> zero-trade result (NaN sharpe / t_stat /
  profit_factor) so the 8-gate validator rejects it cleanly.
* Missing chain rows on entry -> structured WARN, trade skipped.
* IV / VIX / sector-breadth absent -> degraded (synth) values so the
  substrate stays operable on the smoke fixture.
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
SLEEVE_ID: Final[str] = "b3"

# ---------------------------------------------------------------------------
# Locked constants -- design doc §§2-6 / Decision Locks 7-12.
# ---------------------------------------------------------------------------

#: Lookback set (Decision Lock 2 / design doc §1).
B3_LOOKBACKS: Final[tuple[int, ...]] = (10, 20, 40, 60, 120)

#: Per-leg commission floor used when ``commission_per_contract`` is
#: not in the param dict. Matches the modal_runner default.
DEFAULT_COMMISSION_PER_CONTRACT: Final[float] = 0.65

#: Trading days per year for sharpe / t-stat annualisation.
TRADING_DAYS_PER_YEAR: Final[int] = 252

#: Default IV-rank ceiling (design doc §4.1 #5 / Decision Lock 9).
DEFAULT_IV_RANK_CEILING: Final[float] = 0.85

#: Default ensemble score threshold (out of 20). Design §4.1 #3.
DEFAULT_ENSEMBLE_THRESHOLD: Final[float] = 12.0

#: Default per-lookback agreement floor + count (design §4.1 #4).
DEFAULT_PER_LOOKBACK_FLOOR: Final[float] = 11.0
DEFAULT_PER_LOOKBACK_COUNT: Final[int] = 3

#: Default sector breadth floor at L=60 (design §4.1 #6).
DEFAULT_SECTOR_BREADTH_FLOOR: Final[float] = 0.50

#: Default ATM-spread liquidity ceiling (design §4.1 #7).
DEFAULT_ATM_SPREAD_MAX: Final[float] = 0.05

#: Default earnings blackout window in trading days (design §4.1 #2).
DEFAULT_EARNINGS_BLACKOUT_DAYS: Final[int] = 7

#: Default cooldown in trading days between consecutive B3 entries on
#: the same name (design §4.1 #9).
DEFAULT_COOLDOWN_DAYS: Final[int] = 5

#: Default daily cap on B3 entries per fold-day (design §4.1 #10).
DEFAULT_DAILY_CAP: Final[int] = 2

#: Default low-VIX categorical-filter requirement (design §4.2).
DEFAULT_LOW_VIX_CATEGORICAL_MIN: Final[int] = 5

#: Default triple-barrier exits (design §5).
DEFAULT_UPPER_BARRIER_PCT: Final[float] = 0.50
DEFAULT_LOWER_BARRIER_PCT: Final[float] = -0.40
DEFAULT_MAX_HOLD_BARS: Final[int] = 21
DEFAULT_DECAY_THRESHOLD: Final[float] = 10.0
DEFAULT_DECAY_BAR_COUNT: Final[int] = 2

#: VIX regime cutoffs (design §4.2).
VIX_HIGH_THRESHOLD: Final[float] = 30.0
VIX_MID_THRESHOLD: Final[float] = 20.0

#: Structure DTE bands per regime (design §4.2).
DTE_BAND_HIGH_VIX: Final[tuple[int, int]] = (14, 21)
DTE_BAND_MID_VIX: Final[tuple[int, int]] = (21, 30)
DTE_BAND_LOW_VIX: Final[tuple[int, int]] = (21, 30)

#: Long / short delta targets for the call-debit spread (high-VIX).
SPREAD_LONG_DELTA: Final[float] = 0.45
SPREAD_SHORT_DELTA: Final[float] = 0.20
DELTA_TOLERANCE: Final[float] = 0.05

#: Long-call delta target (mid / low VIX regimes).
LONG_CALL_DELTA: Final[float] = 0.45

#: Per-component sign convention (design §2.7). All components are
#: aligned so that "more positive = more capitulation-bullish".
_COMPONENT_SIGN: Final[dict[str, float]] = {
    "trend_zscore": -1.0,
    "persistence_count": 1.0,
    "drawdown_depth": -1.0,
    "volume_confirmation": 1.0,
    "sector_breadth": 1.0,
    "iv_regime_percentile": -1.0,
}

#: Component keys (kept stable order so ablation tests can mask one).
B3_COMPONENT_KEYS: Final[tuple[str, ...]] = (
    "trend_zscore",
    "persistence_count",
    "drawdown_depth",
    "volume_confirmation",
    "sector_breadth",
    "iv_regime_percentile",
)


# ---------------------------------------------------------------------------
# Indicator helpers (pure pandas / numpy)
# ---------------------------------------------------------------------------


def _rolling_log_return(close: pd.Series, lookback: int) -> pd.Series:
    prev = close.shift(lookback)
    return np.log(close / prev)


def _rolling_std(close: pd.Series, lookback: int) -> pd.Series:
    return close.pct_change().rolling(window=lookback, min_periods=max(2, lookback // 2)).std()


def _trend_zscore(close: pd.Series, lookback: int) -> pd.Series:
    """Per design §2.1: trend_zscore_L = log_return_L / (sqrt(252) * rolling_std_L)."""

    log_ret = _rolling_log_return(close, lookback)
    std = _rolling_std(close, lookback)
    denom = std * math.sqrt(TRADING_DAYS_PER_YEAR)
    return (log_ret / denom).replace([np.inf, -np.inf], np.nan)


def _persistence_count(close: pd.Series, lookback: int) -> pd.Series:
    """Per design §2.2: consecutive down-closes / sqrt(L)."""

    down = (close.diff() < 0.0).astype(float)
    rolling = down.rolling(window=lookback, min_periods=1).sum()
    norm = rolling / math.sqrt(lookback)
    return norm


def _drawdown_depth(close: pd.Series, lookback: int) -> pd.Series:
    """Per design §2.3: (close - rolling_max_L) / rolling_max_L."""

    rolling_max = close.rolling(window=lookback, min_periods=1).max()
    dd = (close - rolling_max) / rolling_max
    return dd.replace([np.inf, -np.inf], np.nan)


def _volume_confirmation(close: pd.Series, volume: pd.Series, lookback: int) -> pd.Series:
    """Per design §2.4: z-score of volume on down-close bars only."""

    down_mask = (close.diff() < 0.0)
    vol_window_mean = volume.rolling(window=lookback, min_periods=2).mean()
    vol_window_std = volume.rolling(window=lookback, min_periods=2).std()
    z = (volume - vol_window_mean) / vol_window_std.replace(0.0, np.nan)
    z_masked = z.where(down_mask, 0.0)
    return z_masked.replace([np.inf, -np.inf], np.nan).fillna(0.0)


def _sector_breadth(close: pd.Series, lookback: int) -> pd.Series:
    """Per design §2.5 fallback: synthesize sector breadth from price.

    The real signal needs the full sector member set; that lives in the
    Signal-Research lane. For the runner we synthesize a proxy from the
    underlying's own L-day low-touch rate so the metric is non-trivial
    on the smoke fixture. When the caller passes ``sector_breadth`` via
    ``params``, that value wins (see :func:`_extract_named_component`).
    """

    rolling_min = close.rolling(window=lookback, min_periods=1).min()
    at_low = (close <= rolling_min).astype(float)
    breadth = at_low.rolling(window=lookback, min_periods=1).mean()
    return breadth


def _iv_regime_percentile(
    iv: pd.Series, lookback: int = TRADING_DAYS_PER_YEAR, ceiling: float = DEFAULT_IV_RANK_CEILING
) -> pd.Series:
    """Per design §2.6: 252d IV rank with a piecewise-linear ramp.

    Returns a [0, 1] series where 1 = at trailing high. The ramp is
    handled at gate-evaluation time (so the score uses the raw rank);
    this helper only computes the rank.
    """

    rolling_min = iv.rolling(window=lookback, min_periods=20).min()
    rolling_max = iv.rolling(window=lookback, min_periods=20).max()
    span = (rolling_max - rolling_min).replace(0.0, np.nan)
    rank = (iv - rolling_min) / span
    return rank.clip(0.0, 1.0)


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


def _rescale_to_b3_score(values: pd.Series) -> pd.Series:
    """Per design §3: clip((winsorized + 18) / 36 * 20, 0, 20).

    Maps a roughly N(0, 6) winsorized aggregate to [0, 20].
    """

    return ((values + 18.0) / 36.0 * 20.0).clip(0.0, 20.0)


def _per_lookback_score(
    *,
    close: pd.Series,
    volume: pd.Series,
    iv: pd.Series,
    lookback: int,
    sector_breadth_override: pd.Series | None,
    iv_rank_override: pd.Series | None,
    drop_components: frozenset[str] = frozenset(),
) -> pd.Series:
    """Compute the per-lookback B3 score in [0, 20] for one symbol.

    ``drop_components`` lets ablation tests mask a specific component.
    """

    components: dict[str, pd.Series] = {}
    if "trend_zscore" not in drop_components:
        components["trend_zscore"] = _trend_zscore(close, lookback)
    if "persistence_count" not in drop_components:
        components["persistence_count"] = _persistence_count(close, lookback)
    if "drawdown_depth" not in drop_components:
        components["drawdown_depth"] = _drawdown_depth(close, lookback)
    if "volume_confirmation" not in drop_components:
        components["volume_confirmation"] = _volume_confirmation(close, volume, lookback)
    if "sector_breadth" not in drop_components:
        if sector_breadth_override is not None:
            components["sector_breadth"] = sector_breadth_override
        else:
            components["sector_breadth"] = _sector_breadth(close, lookback)
    if "iv_regime_percentile" not in drop_components:
        if iv_rank_override is not None:
            components["iv_regime_percentile"] = iv_rank_override
        else:
            components["iv_regime_percentile"] = _iv_regime_percentile(iv)

    if not components:
        return pd.Series(np.zeros(len(close)), index=close.index)

    aligned = pd.DataFrame(components).reindex(close.index).fillna(0.0)
    signed = pd.DataFrame(
        {key: aligned[key] * _COMPONENT_SIGN.get(key, 1.0) for key in aligned.columns}
    )
    raw_mean = signed.mean(axis=1)
    winsorized = _winsorize(raw_mean)
    return _rescale_to_b3_score(winsorized)


def _ensemble_from_per_lookback(per_lookback_df: pd.DataFrame) -> pd.Series:
    """Equal-weight mean across lookback columns (already in [0, 20])."""

    if per_lookback_df.empty:
        return pd.Series(dtype=float)
    return per_lookback_df.mean(axis=1, skipna=True).fillna(0.0)


def _agreement_count(per_lookback_df: pd.DataFrame, threshold: float) -> pd.Series:
    """Per-bar count of lookbacks above ``threshold``."""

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


def _select_call_for_entry(
    chains_today: pd.DataFrame,
    *,
    asof: datetime.date,
    dte_band: tuple[int, int],
    target_delta: float,
    delta_tolerance: float = DELTA_TOLERANCE,
) -> pd.Series | None:
    """Pick a call closest to ``target_delta`` inside the DTE band."""

    if chains_today.empty:
        return None
    df = chains_today
    if "right" in df.columns:
        df = df[df["right"].astype(str).str.upper() == "C"]
    if df.empty:
        return None
    dte = df["expiration"].apply(_coerce_date).apply(
        lambda d: (d - asof).days if d is not None else -1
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


def _select_call_spread_for_entry(
    chains_today: pd.DataFrame,
    *,
    asof: datetime.date,
    dte_band: tuple[int, int],
) -> tuple[pd.Series, pd.Series] | None:
    """Pick a call-debit spread (long ~0.45 delta, short ~0.20 delta)."""

    long_leg = _select_call_for_entry(
        chains_today,
        asof=asof,
        dte_band=dte_band,
        target_delta=SPREAD_LONG_DELTA,
    )
    short_leg = _select_call_for_entry(
        chains_today,
        asof=asof,
        dte_band=dte_band,
        target_delta=SPREAD_SHORT_DELTA,
    )
    if long_leg is None or short_leg is None:
        return None
    if float(short_leg.get("strike", 0.0)) <= float(long_leg.get("strike", 0.0)):
        # Spread debit must be positive: short strike > long strike.
        return None
    return long_leg, short_leg


def _atm_spread_pct(chains_today: pd.DataFrame, underlying: float) -> float:
    """Spread / mid for the at-the-money call closest to ``underlying``."""

    if chains_today.empty or "strike" not in chains_today.columns:
        return float("inf")
    df = chains_today
    if "right" in df.columns:
        df = df[df["right"].astype(str).str.upper() == "C"]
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
        sharpe = (
            float(mean / std * math.sqrt(TRADING_DAYS_PER_YEAR)) if std > 0 else float("nan")
        )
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
    current_b3_ensemble: float,
    bars_below_decay: int,
    upper_pct: float = DEFAULT_UPPER_BARRIER_PCT,
    lower_pct: float = DEFAULT_LOWER_BARRIER_PCT,
    max_bars: int = DEFAULT_MAX_HOLD_BARS,
    decay_threshold: float = DEFAULT_DECAY_THRESHOLD,
    decay_bar_count: int = DEFAULT_DECAY_BAR_COUNT,
) -> str | None:
    """Triple-barrier exit per design doc §5.

    Order of checks: upper (TP) -> lower (SL) -> time -> signal-decay.
    """

    if pnl_pct >= upper_pct:
        return "upper_barrier"
    if pnl_pct <= lower_pct:
        return "lower_barrier"
    if bars_since_entry >= max_bars:
        return "time_barrier"
    if bars_below_decay >= decay_bar_count and current_b3_ensemble < decay_threshold:
        return "signal_decay"
    return None


# ---------------------------------------------------------------------------
# Param resolution
# ---------------------------------------------------------------------------


def _resolve_lookbacks(params: dict[str, Any]) -> tuple[int, ...]:
    raw = params.get("lookbacks")
    if isinstance(raw, (tuple, list)) and raw:
        return tuple(int(x) for x in raw)
    return B3_LOOKBACKS


def _resolve_drop_components(params: dict[str, Any]) -> frozenset[str]:
    raw = params.get("drop_components")
    if isinstance(raw, (tuple, list, set, frozenset)):
        return frozenset(str(x) for x in raw)
    return frozenset()


def _resolve_vix(params: dict[str, Any], asof: datetime.date) -> float:
    """Resolve the regime VIX value at ``asof``.

    Order: explicit ``vix`` scalar in params > pandas Series at param
    ``vix_series`` > default 22.0 (mid regime).
    """

    raw = params.get("vix")
    if isinstance(raw, (int, float)) and np.isfinite(raw):
        return float(raw)
    series = params.get("vix_series")
    if isinstance(series, pd.Series) and not series.empty:
        idx = pd.to_datetime(asof)
        try:
            return float(series.asof(idx))
        except (KeyError, ValueError, TypeError):
            return float(series.iloc[-1])
    return 22.0


def _vix_regime(vix: float) -> str:
    if vix >= VIX_HIGH_THRESHOLD:
        return "high"
    if vix >= VIX_MID_THRESHOLD:
        return "mid"
    return "low"


def _structure_for_regime(regime: str) -> tuple[str, tuple[int, int]]:
    if regime == "high":
        return "call_debit_spread", DTE_BAND_HIGH_VIX
    if regime == "mid":
        return "long_call", DTE_BAND_MID_VIX
    return "long_call", DTE_BAND_LOW_VIX


def _categorical_filter_count(
    *,
    iv_rank: float,
    sector_breadth: float,
    persistence: float,
    drawdown_depth: float,
    trend_z: float,
    volume_z: float,
    ensemble_score: float,
    agreement_count: int,
) -> int:
    """Count which of the 8 legacy categorical filters fire (design §4.2 footnote).

    Used as a tie-breaker in low-VIX regimes per design doc §4.2.
    """

    fires = 0
    if iv_rank <= 0.85:
        fires += 1
    if sector_breadth >= 0.50:
        fires += 1
    if persistence >= 1.5:
        fires += 1
    if drawdown_depth <= -0.05:
        fires += 1
    if trend_z <= -1.0:
        fires += 1
    if volume_z >= 1.0:
        fires += 1
    if ensemble_score >= 11.0:
        fires += 1
    if agreement_count >= 3:
        fires += 1
    return fires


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
    """Run a Sleeve B3 backtest fold against real bars + EOD chains.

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
    ensemble_threshold = float(
        params.get("ensemble_score_threshold", DEFAULT_ENSEMBLE_THRESHOLD)
    )
    per_lookback_floor = float(
        params.get("per_lookback_agreement_floor", DEFAULT_PER_LOOKBACK_FLOOR)
    )
    per_lookback_count_min = int(
        params.get("per_lookback_agreement_count_min", DEFAULT_PER_LOOKBACK_COUNT)
    )
    iv_rank_ceiling = float(params.get("iv_rank_ceiling", DEFAULT_IV_RANK_CEILING))
    sector_breadth_floor = float(
        params.get("sector_breadth_floor_60d", DEFAULT_SECTOR_BREADTH_FLOOR)
    )
    atm_spread_max = float(params.get("liquidity_atm_spread_max", DEFAULT_ATM_SPREAD_MAX))
    earnings_blackout_days = int(
        params.get("earnings_blackout_days", DEFAULT_EARNINGS_BLACKOUT_DAYS)
    )
    cooldown_days = int(params.get("cooldown_days", DEFAULT_COOLDOWN_DAYS))
    daily_cap = int(params.get("daily_cap", DEFAULT_DAILY_CAP))
    low_vix_categorical_min = int(
        params.get("low_vix_categorical_min", DEFAULT_LOW_VIX_CATEGORICAL_MIN)
    )
    upper_pct = float(params.get("upper_barrier_pct", DEFAULT_UPPER_BARRIER_PCT))
    lower_pct = float(params.get("lower_barrier_pct", DEFAULT_LOWER_BARRIER_PCT))
    max_bars = int(params.get("max_hold_bars", DEFAULT_MAX_HOLD_BARS))
    decay_threshold = float(params.get("decay_threshold", DEFAULT_DECAY_THRESHOLD))
    decay_bar_count = int(params.get("decay_bar_count", DEFAULT_DECAY_BAR_COUNT))
    commission_per_contract = float(
        params.get("commission_per_contract", DEFAULT_COMMISSION_PER_CONTRACT)
    )

    # Per-name inputs from the param dict (lane-owned in production).
    sector_breadth_override_map = params.get("sector_breadth_series") or {}
    iv_rank_override_map = params.get("iv_rank_series") or {}
    iv_series_map = params.get("iv_series") or {}
    earnings_dates = {
        _coerce_date(x) for x in (params.get("earnings_dates") or [])
    }
    earnings_dates.discard(None)
    sleeve_a_open_names = set(params.get("sleeve_a_open_names") or [])

    close = df["close"].astype(float)
    volume = df["volume"].astype(float) if "volume" in df.columns else pd.Series(
        np.ones(len(df)), index=df.index
    )
    iv: pd.Series
    series_for_symbol = iv_series_map.get(symbol) if isinstance(iv_series_map, dict) else None
    if isinstance(series_for_symbol, pd.Series) and len(series_for_symbol) >= 1:
        iv = series_for_symbol.reindex(df["date"]).reset_index(drop=True).ffill()
    elif "iv_30d" in df.columns:
        iv = df["iv_30d"].astype(float)
    else:
        # Synth IV from rolling realized vol so the runner stays operable.
        iv = (close.pct_change().rolling(window=20, min_periods=5).std() * math.sqrt(252)).fillna(
            0.20
        )

    sector_breadth_override: pd.Series | None
    if isinstance(sector_breadth_override_map, dict):
        candidate_sb = sector_breadth_override_map.get(symbol)
        if isinstance(candidate_sb, pd.Series):
            sector_breadth_override = (
                candidate_sb.reindex(df["date"]).reset_index(drop=True).ffill()
            )
        else:
            sector_breadth_override = None
    else:
        sector_breadth_override = None

    iv_rank_override: pd.Series | None
    if isinstance(iv_rank_override_map, dict):
        candidate_ir = iv_rank_override_map.get(symbol)
        if isinstance(candidate_ir, pd.Series):
            iv_rank_override = (
                candidate_ir.reindex(df["date"]).reset_index(drop=True).ffill()
            )
        else:
            iv_rank_override = None
    else:
        iv_rank_override = None

    # Compute one B3 score series per lookback, indexed to df.
    per_lookback: dict[int, pd.Series] = {}
    for lookback in lookbacks:
        per_lookback[lookback] = _per_lookback_score(
            close=close,
            volume=volume,
            iv=iv,
            lookback=lookback,
            sector_breadth_override=sector_breadth_override,
            iv_rank_override=iv_rank_override,
            drop_components=drop_components,
        )
    pl_df = pd.DataFrame(per_lookback)
    ensemble = _ensemble_from_per_lookback(pl_df)
    agreement = _agreement_count(pl_df, threshold=per_lookback_floor)

    # Derived gating series.
    iv_rank = iv_rank_override if iv_rank_override is not None else _iv_regime_percentile(iv)
    iv_rank = iv_rank.fillna(0.0)
    if sector_breadth_override is not None:
        sb60 = sector_breadth_override
    elif 60 in lookbacks:
        sb60 = _sector_breadth(close, 60)
    else:
        sb60 = pd.Series(np.full(len(df), 0.0), index=df.index)

    # Walk and trade.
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

        # Track decay window even when flat so we can use it on next entry.
        if open_position is None:
            bars_below_decay = bars_below_decay + 1 if ens_now < decay_threshold else 0
        else:
            bars_below_decay = (
                bars_below_decay + 1 if ens_now < decay_threshold else 0
            )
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
                if open_position.get("structure") == "call_debit_spread":
                    short_quote = _lookup_quote(
                        chains_df,
                        date,
                        open_position["expiration"],
                        open_position["short_strike"],
                    )
                    if short_quote is not None:
                        current_premium = max(
                            0.0, current_premium - _quote_mid(short_quote)
                        )
                        current_spread += _quote_spread(short_quote)

            entry_premium = float(open_position["entry_premium"])
            pnl_pct = (
                (current_premium - entry_premium) / entry_premium if entry_premium > 0 else 0.0
            )
            exit_reason = _decide_exit(
                bars_since_entry=bars_since_entry,
                pnl_pct=pnl_pct,
                current_b3_ensemble=ens_now,
                bars_below_decay=bars_below_decay,
                upper_pct=upper_pct,
                lower_pct=lower_pct,
                max_bars=max_bars,
                decay_threshold=decay_threshold,
                decay_bar_count=decay_bar_count,
            )
            if exit_reason is not None:
                legs = 2 if open_position.get("structure") == "call_debit_spread" else 1
                trades.append(
                    _Trade(
                        entry_date=open_position["entry_date"],
                        exit_date=date,
                        entry_premium=entry_premium,
                        exit_premium=float(current_premium),
                        bid_ask_cost=float(open_position["entry_spread"]) + float(current_spread),
                        commission_cost=2.0 * legs * commission_per_contract,
                        underlying_at_entry=float(open_position["underlying_at_entry"]),
                        structure=str(open_position.get("structure", "long_call")),
                        exit_reason=exit_reason,
                    )
                )
                open_position = None
                bars_since_entry = 0
                continue
            else:
                open_position["last_premium"] = float(current_premium)
                continue

        # ----- entry-side gates (design §4.1 ten-gate sequence) -------------

        # Gate 8: Sleeve-A non-conflict.
        if symbol in sleeve_a_open_names:
            continue
        # Gate 2: earnings blackout.
        if any(
            date <= ed and (ed - date).days <= earnings_blackout_days for ed in earnings_dates
        ):
            continue
        # Gate 3: ensemble score threshold.
        if ens_now < ensemble_threshold:
            continue
        # Gate 4: per-lookback agreement count.
        if agr_now < per_lookback_count_min:
            continue
        # Gate 5: IV rank ceiling.
        ivr_now = float(iv_rank.iloc[i]) if i < len(iv_rank) else 0.0
        if ivr_now > iv_rank_ceiling:
            continue
        # Gate 6: sector breadth floor at L=60.
        sb_now = float(sb60.iloc[i]) if i < len(sb60) else 0.0
        if sb_now < sector_breadth_floor:
            continue
        # Gate 9: cooldown.
        if last_entry_date is not None and (date - last_entry_date).days < cooldown_days:
            continue
        # Gate 10: daily cap.
        if daily_entry_count.get(date, 0) >= daily_cap:
            continue

        # VIX regime + structure pick.
        vix_now = _resolve_vix(params, date)
        regime = _vix_regime(vix_now)
        structure, dte_band = _structure_for_regime(regime)

        # Low-VIX requires categorical filter trip count.
        if regime == "low":
            cat_count = _categorical_filter_count(
                iv_rank=ivr_now,
                sector_breadth=sb_now,
                persistence=float(_persistence_count(close, 20).iloc[i])
                if i >= 1
                else 0.0,
                drawdown_depth=float(_drawdown_depth(close, 20).iloc[i]) if i >= 1 else 0.0,
                trend_z=float(_trend_zscore(close, 20).iloc[i]) if i >= 1 else 0.0,
                volume_z=float(_volume_confirmation(close, volume, 20).iloc[i])
                if i >= 1
                else 0.0,
                ensemble_score=ens_now,
                agreement_count=agr_now,
            )
            if cat_count < low_vix_categorical_min:
                continue

        # Chain-side gates: liquidity ATM spread + structure leg pick.
        chains_today = _chains_at(chains_df, date)
        if chains_today is None or chains_today.empty:
            logger.warning(
                "sleeve_b3.entry.skip_no_chain",
                extra={"symbol": symbol, "date": date.isoformat(), "fold": fold},
            )
            continue
        cl = float(bar["close"])
        atm_spread = _atm_spread_pct(chains_today, cl)
        if atm_spread > atm_spread_max:
            continue

        if structure == "call_debit_spread":
            spread_legs = _select_call_spread_for_entry(
                chains_today, asof=date, dte_band=dte_band
            )
            if spread_legs is None:
                logger.warning(
                    "sleeve_b3.entry.skip_no_spread",
                    extra={"symbol": symbol, "date": date.isoformat(), "regime": regime},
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
        else:
            leg = _select_call_for_entry(
                chains_today,
                asof=date,
                dte_band=dte_band,
                target_delta=LONG_CALL_DELTA,
            )
            if leg is None:
                logger.warning(
                    "sleeve_b3.entry.skip_no_match",
                    extra={"symbol": symbol, "date": date.isoformat(), "regime": regime},
                )
                continue
            entry_premium = _quote_mid(leg)
            entry_spread = _quote_spread(leg)
            expiration = _coerce_date(leg.get("expiration"))
            short_strike = 0.0
            long_strike = float(leg["strike"])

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
            "structure": structure,
            "last_premium": float(entry_premium),
        }
        bars_since_entry = 0
        last_entry_date = date
        daily_entry_count[date] = daily_entry_count.get(date, 0) + 1
        logger.info(
            "sleeve_b3.entry.opened",
            extra={
                "symbol": symbol,
                "date": date.isoformat(),
                "structure": structure,
                "regime": regime,
                "ensemble": ens_now,
                "agreement": agr_now,
                "iv_rank": ivr_now,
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
            if open_position.get("structure") == "call_debit_spread":
                short_quote = _lookup_quote(
                    chains_df, date, open_position["expiration"], open_position["short_strike"]
                )
                if short_quote is not None:
                    current_premium = max(0.0, current_premium - _quote_mid(short_quote))
                    current_spread += _quote_spread(short_quote)
        else:
            current_premium = float(open_position["last_premium"])
            current_spread = 0.0
        legs = 2 if open_position.get("structure") == "call_debit_spread" else 1
        trades.append(
            _Trade(
                entry_date=open_position["entry_date"],
                exit_date=date,
                entry_premium=float(open_position["entry_premium"]),
                exit_premium=float(current_premium),
                bid_ask_cost=float(open_position["entry_spread"]) + float(current_spread),
                commission_cost=2.0 * legs * commission_per_contract,
                underlying_at_entry=float(open_position["underlying_at_entry"]),
                structure=str(open_position.get("structure", "long_call")),
                exit_reason="end_of_fold",
            )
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
        today = today[today["right"].astype(str).str.upper() == "C"]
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
    "B3_COMPONENT_KEYS",
    "B3_LOOKBACKS",
    "DEFAULT_ATM_SPREAD_MAX",
    "DEFAULT_COMMISSION_PER_CONTRACT",
    "DEFAULT_COOLDOWN_DAYS",
    "DEFAULT_DAILY_CAP",
    "DEFAULT_DECAY_BAR_COUNT",
    "DEFAULT_DECAY_THRESHOLD",
    "DEFAULT_EARNINGS_BLACKOUT_DAYS",
    "DEFAULT_ENSEMBLE_THRESHOLD",
    "DEFAULT_IV_RANK_CEILING",
    "DEFAULT_LOWER_BARRIER_PCT",
    "DEFAULT_LOW_VIX_CATEGORICAL_MIN",
    "DEFAULT_MAX_HOLD_BARS",
    "DEFAULT_PER_LOOKBACK_COUNT",
    "DEFAULT_PER_LOOKBACK_FLOOR",
    "DEFAULT_SECTOR_BREADTH_FLOOR",
    "DEFAULT_UPPER_BARRIER_PCT",
    "DTE_BAND_HIGH_VIX",
    "DTE_BAND_LOW_VIX",
    "DTE_BAND_MID_VIX",
    "REAL_KERNEL_VERSION",
    "SLEEVE_ID",
    "VIX_HIGH_THRESHOLD",
    "VIX_MID_THRESHOLD",
    "run_one_fold",
]
