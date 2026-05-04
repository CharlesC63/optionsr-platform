"""Sleeve M -- Macro / Momentum real-kernel ``run_one_fold``.

Counterpart to the live scanner module
:mod:`optionsr_hypothesis.sleeves.m` (the dormant Phase-4+ Macro Index
Overlay scanner). This module owns the research-side backtest runner
that the Modal kernel invokes when ``kernel_mode="real"``; it walks
underlying daily bars and EOD chains and executes the locked Sleeve-M
algorithm per Sleeve Research Plan v1 §3.2 ("Macro / Momentum index
overlay") and the dormant-scanner spec in
``optionsr_hypothesis.sleeves.m``.

The kernel resolves this module via
``_resolve_sleeve_runner("m")`` -> ``sleeve_m.run_one_fold``.

Algorithm (Plan §3.2 + scanner m.py constants)
----------------------------------------------

1. **Multi-timeframe TSMOM**. Compute the M-Breadth-Ensemble score
   from total returns over the lookback set ``M_BREADTH_LOOKBACKS``
   (10, 20, 60, 120, 252). For each lookback ``L`` the per-bar
   ``tsmom_L = sign(close - close.shift(L))``. The ensemble score is
   the mean of those signs in ``[-1, +1]``. Trend confirmation requires
   ``|score| >= breadth_threshold`` (default 0.6, i.e. >= 4 of 5
   lookbacks aligned).

2. **Macro overlay**. The runner accepts three optional macro context
   columns on ``bars`` (resampled / merged upstream by the kernel):

   * ``yield_10y_delta_5d`` -- 5-day change in the 10y treasury yield.
   * ``dxy_z`` -- z-score of the dollar index.
   * ``vix_term_slope`` -- VIX1M / VIX3M - 1 (contango is negative).

   The bull macro gate is ``yield_delta <= 0`` (rates falling) AND
   ``dxy_z <= +1`` (dollar not extreme strong) AND
   ``vix_term_slope <= 0`` (term structure in contango). The bear gate
   flips all three signs. When a column is missing the gate is treated
   as satisfied (so unit tests that pass only bars still trade).

3. **Volatility regime**. Realised volatility (20-bar close-to-close
   stdev annualised) buckets into ``low / normal / high`` at fixed
   thresholds (12% / 24% annualised). Plan §3.2 limits sleeve M to
   *low* and *normal* vol when long calls; bear-side puts are allowed
   in *normal* vol. Extreme vol is a no-trade band.

4. **Structure selection** (Plan §3.2 verbatim):

   * Bull-confirmed + low/normal vol -> long ATM call, 60-90 DTE.
   * Bear-confirmed + normal vol     -> long ATM put, 45-60 DTE.

5. **Triple-barrier exit ladder** in this order:

   * ``upper_barrier`` -- pnl_pct >= +50% of premium paid.
   * ``lower_barrier`` -- pnl_pct <= -40% of premium paid (long-option
     stop-loss).
   * ``time_barrier`` -- held >= ``max_hold_bars`` (default 21 bars).
   * ``trend_break`` -- M-Breadth-Ensemble flips sign vs. the entry
     direction for ``decay_bar_count`` consecutive bars.

6. End-of-fold force-close marks any open position with the last
   available chain quote and labels the exit ``end_of_fold``.

7. Aggregate trades into the kernel result contract.

Result contract -- mirrors the synthetic kernel + the real-kernel cost
fields landed in PR #19 / #20: ``symbol``, ``sleeve``, ``fold_start``,
``fold_end``, ``params`` (json), ``n_trades``, ``sharpe``, ``hit_rate``,
``pnl``, ``max_dd``, ``profit_factor``, ``t_stat``, ``bid_ask_cost``,
``commission_cost``, ``total_fees``, ``kernel_version="1.0.0-real"``.

Edge-case behaviour
-------------------
* Empty / short bars -> zero-trade result (NaN sharpe / t_stat /
  profit_factor) so the 8-gate validator rejects it cleanly.
* Missing chain rows on entry -> structured WARN, trade skipped.
* ``n_trades < 2`` -> sharpe / t_stat / profit_factor returned as NaN
  rather than 0.0.

WIRING_PROVEN markers
---------------------
Every entry, every exit, every skip path emits a structured log
record (``sleeve_m.entry``, ``sleeve_m.exit``,
``sleeve_m.entry.skip_no_chain``, ``sleeve_m.entry.skip_no_match``).
The smoke driver compares the real-runner output row-by-row with the
placeholder fallback; row divergence on ``(n_trades, sharpe, hit_rate,
pnl, max_dd, bid_ask_cost, commission_cost, total_fees)`` proves the
dispatch reached this module.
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
SLEEVE_ID: Final[str] = "m"

DEFAULT_COMMISSION_PER_CONTRACT: Final[float] = 0.65

TRADING_DAYS_PER_YEAR: Final[int] = 252

# M-Breadth-Ensemble lookback set per Plan §3.2 / scanner m.py.
M_BREADTH_LOOKBACKS: Final[tuple[int, ...]] = (10, 20, 60, 120, 252)

# Trend-confirmation breadth threshold (mean of per-lookback signs).
DEFAULT_BREADTH_THRESHOLD: Final[float] = 0.6

# DTE windows per Plan §3.2.
M_BULL_DTE_RANGE: Final[tuple[int, int]] = (60, 90)
M_BEAR_DTE_RANGE: Final[tuple[int, int]] = (45, 60)

# Annualised realised-volatility regime buckets (close-to-close, 20-bar).
VOL_LOW_CEILING: Final[float] = 0.12
VOL_NORMAL_CEILING: Final[float] = 0.24
DEFAULT_VOL_LOOKBACK: Final[int] = 20

# Triple-barrier defaults: long-option risk profile.
DEFAULT_UPPER_BARRIER_PCT: Final[float] = 0.50
DEFAULT_LOWER_BARRIER_PCT: Final[float] = -0.40
DEFAULT_MAX_HOLD_BARS: Final[int] = 21
DEFAULT_DECAY_BAR_COUNT: Final[int] = 2

DIRECTION_BULL: Final[str] = "bull"
DIRECTION_BEAR: Final[str] = "bear"

STRATEGY_TOKENS: Final[tuple[str, ...]] = (
    "long_call",
    "long_put",
    "auto",
)

MACRO_COLUMNS: Final[tuple[str, ...]] = (
    "yield_10y_delta_5d",
    "dxy_z",
    "vix_term_slope",
)


# ---------------------------------------------------------------------------
# Indicator helpers (pure pandas / numpy)
# ---------------------------------------------------------------------------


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


def _tsmom_signs(close: pd.Series, lookbacks: tuple[int, ...]) -> pd.DataFrame:
    """Per-lookback TSMOM signs in [-1, 0, +1]."""

    out: dict[str, pd.Series] = {}
    for lb in lookbacks:
        diff = close - close.shift(lb)
        sign = np.sign(diff.fillna(0.0))
        out[f"tsmom_{lb}"] = sign.astype(float)
    return pd.DataFrame(out, index=close.index)


def _breadth_score(signs: pd.DataFrame) -> pd.Series:
    """Mean of per-lookback signs in [-1, +1]."""

    if signs.empty:
        return pd.Series(0.0, index=signs.index)
    return signs.mean(axis=1)


def _realised_vol(close: pd.Series, window: int = DEFAULT_VOL_LOOKBACK) -> pd.Series:
    """Annualised close-to-close stdev volatility."""

    log_ret = np.log(close / close.shift(1))
    rv = log_ret.rolling(window=window, min_periods=2).std(ddof=1) * math.sqrt(
        TRADING_DAYS_PER_YEAR
    )
    return rv.fillna(0.0)


def classify_vol(rv: float) -> str:
    if rv <= VOL_LOW_CEILING:
        return "low"
    if rv <= VOL_NORMAL_CEILING:
        return "normal"
    return "extreme"


def _macro_gate(row: pd.Series, direction: str) -> bool:
    """Return True if the macro overlay confirms ``direction``.

    Missing columns count as confirmation (treated as neutral context).
    """

    yld = row.get("yield_10y_delta_5d")
    dxy = row.get("dxy_z")
    vix_slope = row.get("vix_term_slope")
    if direction == DIRECTION_BULL:
        if yld is not None and not math.isnan(float(yld)) and float(yld) > 0.0:
            return False
        if dxy is not None and not math.isnan(float(dxy)) and float(dxy) > 1.0:
            return False
        return not (
            vix_slope is not None
            and not math.isnan(float(vix_slope))
            and float(vix_slope) > 0.0
        )
    if direction == DIRECTION_BEAR:
        if yld is not None and not math.isnan(float(yld)) and float(yld) < 0.0:
            return False
        if dxy is not None and not math.isnan(float(dxy)) and float(dxy) < -1.0:
            return False
        return not (
            vix_slope is not None
            and not math.isnan(float(vix_slope))
            and float(vix_slope) < 0.0
        )
    return False


# ---------------------------------------------------------------------------
# Classification (entry-side decision)
# ---------------------------------------------------------------------------


def classify_bar(
    *,
    breadth: float,
    rv_annualised: float,
    macro_row: pd.Series,
    breadth_threshold: float = DEFAULT_BREADTH_THRESHOLD,
) -> tuple[str, str]:
    """Map per-bar features to ``(direction, strategy)``.

    Returns ``("none", "none")`` when nothing fires.
    """

    vol_bucket = classify_vol(float(rv_annualised))
    if vol_bucket == "extreme":
        return ("none", "none")

    if (
        breadth >= breadth_threshold
        and vol_bucket in {"low", "normal"}
        and _macro_gate(macro_row, DIRECTION_BULL)
    ):
        return (DIRECTION_BULL, "long_call")
    if (
        breadth <= -breadth_threshold
        and vol_bucket == "normal"
        and _macro_gate(macro_row, DIRECTION_BEAR)
    ):
        return (DIRECTION_BEAR, "long_put")
    return ("none", "none")


def _strategy_matches_filter(strategy: str, filter_value: str) -> bool:
    if filter_value == "auto":
        return True
    return strategy == filter_value


def _dte_band_for(direction: str, params: dict[str, Any]) -> tuple[int, int]:
    raw = params.get("dte_band")
    if isinstance(raw, tuple | list) and len(raw) == 2:
        return (int(raw[0]), int(raw[1]))
    if direction == DIRECTION_BULL:
        return M_BULL_DTE_RANGE
    return M_BEAR_DTE_RANGE


def _resolve_strategy_filter(params: dict[str, Any]) -> str:
    raw = params.get("strategy_filter") or params.get("strategy") or "auto"
    raw_str = str(raw).lower()
    if raw_str not in STRATEGY_TOKENS:
        return "auto"
    return raw_str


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
        # Long option: pay entry premium, collect exit premium.
        return self.exit_premium - self.entry_premium

    @property
    def net_pnl(self) -> float:
        return self.gross_pnl - self.bid_ask_cost - self.commission_cost

    @property
    def trade_return(self) -> float:
        if self.entry_premium <= 0.0:
            return 0.0
        return self.net_pnl / self.entry_premium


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


def _filter_dte(
    chains_today: pd.DataFrame, *, asof: datetime.date, dte_band: tuple[int, int]
) -> pd.DataFrame:
    if "expiration" not in chains_today.columns:
        return chains_today
    dte = (
        chains_today["expiration"]
        .apply(_coerce_date)
        .apply(lambda d: (d - asof).days if d is not None else -1)
    )
    lo, hi = dte_band
    return chains_today.assign(_dte=dte).loc[lambda d: (d["_dte"] >= lo) & (d["_dte"] <= hi)]


def _select_atm_leg(
    chains_today: pd.DataFrame,
    *,
    right: str,
    underlying: float,
) -> pd.Series | None:
    """Pick the ATM option of the requested ``right`` (closest strike, then tightest spread)."""

    df = chains_today
    if "right" in df.columns:
        df = df[df["right"].astype(str).str.upper() == right.upper()]
    if df.empty or "strike" not in df.columns:
        return None
    strikes = df["strike"].astype(float)
    spread = (df["ask"].astype(float) - df["bid"].astype(float)).abs()
    df = (
        df.assign(
            _strike_dist=(strikes - float(underlying)).abs(),
            _spread=spread,
        )
        .sort_values(["_strike_dist", "_spread"])
        .reset_index(drop=True)
    )
    return df.iloc[0]


def _lookup_quote(
    chains_df: pd.DataFrame | None,
    date: datetime.date,
    expiration: datetime.date,
    strike: float,
    right: str,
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
    breadth_now: float,
    direction: str,
    bars_against_trend: int,
    upper_pct: float = DEFAULT_UPPER_BARRIER_PCT,
    lower_pct: float = DEFAULT_LOWER_BARRIER_PCT,
    max_bars: int = DEFAULT_MAX_HOLD_BARS,
    decay_bar_count: int = DEFAULT_DECAY_BAR_COUNT,
) -> str | None:
    """Long-option exit logic.

    Order of checks: upper (TP) -> lower (SL) -> time -> trend_break
    (M-Breadth-Ensemble flips against the entry direction for
    ``decay_bar_count`` consecutive bars).
    """

    if pnl_pct >= upper_pct:
        return "upper_barrier"
    if pnl_pct <= lower_pct:
        return "lower_barrier"
    if bars_since_entry >= max_bars:
        return "time_barrier"
    if bars_against_trend >= decay_bar_count:
        if direction == DIRECTION_BULL and breadth_now < 0.0:
            return "trend_break"
        if direction == DIRECTION_BEAR and breadth_now > 0.0:
            return "trend_break"
    return None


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
    """Run a Sleeve M backtest fold against real bars + EOD chains.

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

    lookbacks_raw = params.get("lookbacks", M_BREADTH_LOOKBACKS)
    lookbacks: tuple[int, ...]
    if isinstance(lookbacks_raw, tuple | list):
        lookbacks = tuple(int(x) for x in lookbacks_raw)
    else:
        lookbacks = M_BREADTH_LOOKBACKS
    breadth_threshold = float(params.get("breadth_threshold", DEFAULT_BREADTH_THRESHOLD))
    vol_lookback = int(params.get("vol_lookback", DEFAULT_VOL_LOOKBACK))
    upper_pct = float(params.get("upper_barrier_pct", DEFAULT_UPPER_BARRIER_PCT))
    lower_pct = float(params.get("lower_barrier_pct", DEFAULT_LOWER_BARRIER_PCT))
    max_bars = int(params.get("max_hold_bars", DEFAULT_MAX_HOLD_BARS))
    decay_bar_count = int(params.get("decay_bar_count", DEFAULT_DECAY_BAR_COUNT))
    commission_per_contract = float(
        params.get("commission_per_contract", DEFAULT_COMMISSION_PER_CONTRACT)
    )
    cooldown_days = int(params.get("cooldown_days", 1))
    strategy_filter = _resolve_strategy_filter(params)

    close = df["close"].astype(float)
    signs = _tsmom_signs(close, lookbacks)
    df["breadth"] = _breadth_score(signs)
    df["rv_annualised"] = _realised_vol(close, window=vol_lookback)
    for col in MACRO_COLUMNS:
        if col not in df.columns:
            df[col] = float("nan")

    chains_df = chains.copy() if (chains is not None and not chains.empty) else None
    if chains_df is not None and "asof_date" in chains_df.columns:
        chains_df["asof_date"] = chains_df["asof_date"].apply(_coerce_date)

    open_position: dict[str, Any] | None = None
    trades: list[_Trade] = []
    last_entry_date: datetime.date | None = None
    bars_since_entry = 0
    bars_against_trend = 0

    for i in range(len(df)):
        bar = df.iloc[i]
        date = bar["date"]
        if date is None:
            continue
        breadth_now = float(bar["breadth"])
        rv_now = float(bar["rv_annualised"])

        if open_position is not None:
            bars_since_entry += 1
            entry_dir = str(open_position["direction"])
            if (entry_dir == DIRECTION_BULL and breadth_now < 0.0) or (
                entry_dir == DIRECTION_BEAR and breadth_now > 0.0
            ):
                bars_against_trend += 1
            else:
                bars_against_trend = 0

            current_premium, current_spread = _mark_to_market(chains_df, date, open_position)
            entry_premium = float(open_position["entry_premium"])
            pnl_pct = (
                (current_premium - entry_premium) / entry_premium if entry_premium > 0 else 0.0
            )
            exit_reason = _decide_exit(
                bars_since_entry=bars_since_entry,
                pnl_pct=pnl_pct,
                breadth_now=breadth_now,
                direction=entry_dir,
                bars_against_trend=bars_against_trend,
                upper_pct=upper_pct,
                lower_pct=lower_pct,
                max_bars=max_bars,
                decay_bar_count=decay_bar_count,
            )
            if exit_reason is not None:
                legs = int(open_position["legs"])
                trades.append(
                    _Trade(
                        entry_date=open_position["entry_date"],
                        exit_date=date,
                        entry_premium=entry_premium,
                        exit_premium=float(current_premium),
                        bid_ask_cost=float(open_position["entry_spread"]) + float(current_spread),
                        commission_cost=2.0 * legs * commission_per_contract,
                        underlying_at_entry=float(open_position["underlying_at_entry"]),
                        structure=str(open_position["structure"]),
                        exit_reason=exit_reason,
                    )
                )
                logger.info(
                    "sleeve_m.exit",
                    extra={
                        "symbol": symbol,
                        "date": date.isoformat(),
                        "exit_reason": exit_reason,
                        "structure": open_position["structure"],
                        "pnl_pct": pnl_pct,
                    },
                )
                open_position = None
                bars_since_entry = 0
                bars_against_trend = 0
                continue
            open_position["last_premium"] = float(current_premium)
            continue

        direction, strategy = classify_bar(
            breadth=breadth_now,
            rv_annualised=rv_now,
            macro_row=bar,
            breadth_threshold=breadth_threshold,
        )
        if direction == "none":
            continue
        if not _strategy_matches_filter(strategy, strategy_filter):
            continue
        if last_entry_date is not None and (date - last_entry_date).days < cooldown_days:
            continue

        chains_today = _chains_at(chains_df, date)
        if chains_today is None or chains_today.empty:
            logger.warning(
                "sleeve_m.entry.skip_no_chain",
                extra={"symbol": symbol, "date": date.isoformat(), "fold": fold},
            )
            continue

        cl = float(bar["close"])
        dte_band = _dte_band_for(direction, params)
        opened = _open_position(
            chains_today=chains_today,
            symbol=symbol,
            asof=date,
            close=cl,
            direction=direction,
            strategy=strategy,
            dte_band=dte_band,
        )
        if opened is None:
            continue
        open_position = opened
        bars_since_entry = 0
        bars_against_trend = 0
        last_entry_date = date
        logger.info(
            "sleeve_m.entry",
            extra={
                "symbol": symbol,
                "date": date.isoformat(),
                "structure": strategy,
                "direction": direction,
                "breadth": breadth_now,
                "rv": rv_now,
                "entry_premium": float(opened["entry_premium"]),
            },
        )

    if open_position is not None and len(df) > 0:
        last_bar = df.iloc[-1]
        date = last_bar["date"]
        current_premium, current_spread = _mark_to_market(chains_df, date, open_position)
        legs = int(open_position["legs"])
        trades.append(
            _Trade(
                entry_date=open_position["entry_date"],
                exit_date=date,
                entry_premium=float(open_position["entry_premium"]),
                exit_premium=float(current_premium),
                bid_ask_cost=float(open_position["entry_spread"]) + float(current_spread),
                commission_cost=2.0 * legs * commission_per_contract,
                underlying_at_entry=float(open_position["underlying_at_entry"]),
                structure=str(open_position["structure"]),
                exit_reason="end_of_fold",
            )
        )

    return _summarise(trades, symbol=symbol, sleeve=sleeve, params=params, fold=fold)


def _open_position(
    *,
    chains_today: pd.DataFrame,
    symbol: str,
    asof: datetime.date,
    close: float,
    direction: str,
    strategy: str,
    dte_band: tuple[int, int],
) -> dict[str, Any] | None:
    """Build an open-position dict for an ATM long call/put."""

    band = _filter_dte(chains_today, asof=asof, dte_band=dte_band)
    if band.empty:
        logger.warning(
            "sleeve_m.entry.skip_no_match",
            extra={"symbol": symbol, "date": asof.isoformat(), "structure": strategy},
        )
        return None
    right = "C" if direction == DIRECTION_BULL else "P"
    leg = _select_atm_leg(band, right=right, underlying=close)
    if leg is None:
        logger.warning(
            "sleeve_m.entry.skip_no_match",
            extra={"symbol": symbol, "date": asof.isoformat(), "structure": strategy},
        )
        return None
    mid = _quote_mid(leg)
    spread = _quote_spread(leg)
    expiration = _coerce_date(leg.get("expiration"))
    if mid <= 0.0 or expiration is None:
        return None
    return {
        "entry_date": asof,
        "entry_premium": float(mid),
        "entry_spread": float(spread),
        "underlying_at_entry": float(close),
        "expiration": expiration,
        "structure": strategy,
        "direction": direction,
        "strike": float(leg.get("strike", 0.0)),
        "right": right,
        "legs": 1,
        "last_premium": float(mid),
    }


def _mark_to_market(
    chains_df: pd.DataFrame | None,
    date: datetime.date,
    open_position: dict[str, Any],
) -> tuple[float, float]:
    """Return ``(current_premium, current_spread)`` for an open long-option position."""

    expiration = open_position["expiration"]
    right = str(open_position["right"])
    quote = _lookup_quote(chains_df, date, expiration, open_position["strike"], right)
    if quote is None:
        return float(open_position["last_premium"]), 0.0
    return _quote_mid(quote), _quote_spread(quote)


__all__ = [
    "DEFAULT_BREADTH_THRESHOLD",
    "DEFAULT_COMMISSION_PER_CONTRACT",
    "DEFAULT_DECAY_BAR_COUNT",
    "DEFAULT_LOWER_BARRIER_PCT",
    "DEFAULT_MAX_HOLD_BARS",
    "DEFAULT_UPPER_BARRIER_PCT",
    "DEFAULT_VOL_LOOKBACK",
    "DIRECTION_BEAR",
    "DIRECTION_BULL",
    "MACRO_COLUMNS",
    "M_BEAR_DTE_RANGE",
    "M_BREADTH_LOOKBACKS",
    "M_BULL_DTE_RANGE",
    "REAL_KERNEL_VERSION",
    "SLEEVE_ID",
    "STRATEGY_TOKENS",
    "TRADING_DAYS_PER_YEAR",
    "VOL_LOW_CEILING",
    "VOL_NORMAL_CEILING",
    "classify_bar",
    "classify_vol",
    "run_one_fold",
]
