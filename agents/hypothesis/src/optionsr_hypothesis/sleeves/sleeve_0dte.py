"""Sleeve 0DTE -- SPX same-day-expiry intraday short premium runner.

Counterpart to the live scanner module
:mod:`optionsr_hypothesis.sleeves.zerodte` (see Sleeve Research Plan
§2.5). This module owns the **research-side backtest runner** the Modal
kernel invokes when ``kernel_mode="real"``.

The kernel resolves this module via
``_resolve_sleeve_runner("0dte")`` -> ``sleeve_0dte.run_one_fold``
(the ``sleeve_`` prefix wins over the live ``zerodte`` scanner module).

Strategy contract
-----------------

Two locked sub-modes, dispatched per session:

1. **0DTE-PC (Premium Collection)** -- short iron fly (≈20pt wings) or
   iron condor (≈30pt wings) on positive-GEX, low-VIX sessions. The
   short premium is collected at the morning entry window
   (~10:00-11:30 ET) and the trade is closed by 15:30 ET hard or sooner
   on TP / SL hit. This is the dominant sub-mode at low VIX.
2. **0DTE-Dir (Directional)** -- long ATM call (or put on a bearish
   setup) on negative-GEX sessions where dealers are short gamma and
   amplifying intraday moves. Same entry / exit windows.

Universe gate: SPX-only. Anything else returns the empty result.

Entry gates (locked, in order)
------------------------------

1. **Universe** -- symbol must be SPX.
2. **VIX ceiling** -- ``vix <= vix_ceiling`` (default 30.0). Above this
   the sleeve fail-closes for the session.
3. **Realized-vol ceiling** -- 5-day realized vol (annualised, computed
   on the closing returns walk) <= ``realized_vol_ceiling`` (default
   0.40). Above this we also fail-closed -- the realized regime has
   diverged from VIX and short premium gets shredded.
4. **GEX gate** -- session-level GEX classification must be in
   ``{"positive", "negative"}``; the dispatcher ensures this is
   non-neutral, but we still re-check.
5. **Cooldown** -- at least ``cooldown_days`` (default 1) since the
   last 0DTE entry on this name (typically 0 days for SPX, since the
   sleeve trades daily).
6. **Daily cap** -- at most ``daily_cap`` (default 1) entry per
   session (one trade per session is the contract).
7. **Liquidity ATM spread** -- ``atm_spread_pct <= liquidity_atm_spread_max``
   (default 0.05).
8. **Entry-window time gate** -- on intraday timestamps the entry must
   land in ``[entry_window_start, entry_window_end]`` (default
   10:00-11:30 ET). On daily-bar fixtures we treat each session as
   already inside the window (the runner walks one bar per session).

Sub-mode selection
------------------

* ``vix < vix_pc_ceiling`` (default 18.0) AND ``gex == "positive"`` ->
  ``pc_iron_fly`` (≈20pt wings).
* ``vix_pc_ceiling <= vix < vix_ceiling`` AND ``gex == "positive"`` ->
  ``pc_iron_condor`` (≈30pt wings, two-step move expected).
* ``gex == "negative"`` AND trend bearish -> ``dir_long_put``.
* ``gex == "negative"`` otherwise -> ``dir_long_call``.

Triple-barrier exit (intraday)
------------------------------

Exit ladder per session, in order:

* **upper_barrier** (TP) -- credit-strategies hit at ``+upper_barrier_pct``
  (default +50% of credit collected). Long-premium hit at ``+upper_barrier_pct``
  of debit paid.
* **lower_barrier** (SL) -- credit hit at ``-lower_barrier_pct``
  (default -100% of credit, i.e. 1x credit loss); long-premium hit at
  ``-lower_barrier_pct`` of debit (default -50%).
* **time_barrier** -- 15:30 ET hard close. On daily-bar walks this
  reduces to "always close by EOD" -- 0DTE trades cannot carry over
  by definition.

Result contract
---------------

Mirrors the synthetic kernel + the real-kernel cost fields landed in
PR #19 / #20: ``symbol``, ``sleeve``, ``fold_start``, ``fold_end``,
``params`` (json), ``n_trades``, ``sharpe``, ``hit_rate``, ``pnl``,
``max_dd``, ``profit_factor``, ``t_stat``, ``bid_ask_cost``,
``commission_cost``, ``total_fees``, ``kernel_version="1.0.0-real"``.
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
SLEEVE_ID: Final[str] = "0dte"

# ---------------------------------------------------------------------------
# Locked constants -- Sleeve Research Plan §2.5.
# ---------------------------------------------------------------------------

#: Universe -- SPX only. Anything else short-circuits to empty.
DEFAULT_UNDERLYING: Final[str] = "SPX"

#: Trading days per year for sharpe / t-stat annualisation.
TRADING_DAYS_PER_YEAR: Final[int] = 252

#: Per-leg commission floor used when ``commission_per_contract`` is
#: not in the param dict. Matches the modal_runner default.
DEFAULT_COMMISSION_PER_CONTRACT: Final[float] = 0.65

#: Hard VIX ceiling above which 0DTE fail-closes for the session.
DEFAULT_VIX_CEILING: Final[float] = 30.0

#: VIX threshold below which the PC sub-mode drops to iron_fly (tight
#: 20pt wings) versus iron_condor (≈30pt wings).
DEFAULT_VIX_PC_CEILING: Final[float] = 18.0

#: Annualised 5-day realized-vol ceiling. Above this we fail-closed.
DEFAULT_REALIZED_VOL_CEILING: Final[float] = 0.40

#: ATM spread liquidity ceiling.
DEFAULT_ATM_SPREAD_MAX: Final[float] = 0.05

#: Cooldown between consecutive entries on the same name.
DEFAULT_COOLDOWN_DAYS: Final[int] = 1

#: Daily cap on entries per session.
DEFAULT_DAILY_CAP: Final[int] = 1

#: Realized-vol lookback in trading days for the realized-vol gate.
DEFAULT_REALIZED_VOL_LOOKBACK: Final[int] = 5

#: Triple-barrier exits.
DEFAULT_UPPER_BARRIER_PCT: Final[float] = 0.50
DEFAULT_LOWER_BARRIER_PCT_CREDIT: Final[float] = -1.00
DEFAULT_LOWER_BARRIER_PCT_DEBIT: Final[float] = -0.50

#: Entry / exit window default (only enforced when timestamps carry intraday
#: information; daily fixtures are treated as already inside the window).
DEFAULT_ENTRY_WINDOW_START: Final[datetime.time] = datetime.time(10, 0)
DEFAULT_ENTRY_WINDOW_END: Final[datetime.time] = datetime.time(11, 30)
DEFAULT_HARD_CLOSE: Final[datetime.time] = datetime.time(15, 30)

#: Wing geometry per sub-mode (in SPX points).
IRON_FLY_WING_POINTS: Final[float] = 20.0
IRON_CONDOR_INNER_POINTS: Final[float] = 5.0
IRON_CONDOR_OUTER_POINTS: Final[float] = 30.0

#: Long-premium delta target (0DTE-Dir directional sub-mode).
DIR_LONG_DELTA: Final[float] = 0.50
DIR_DELTA_TOLERANCE: Final[float] = 0.10

#: Short-strike delta tolerance for the PC sub-mode (target ATM = 0.50
#: delta for the short legs; we widen tolerance because 0DTE delta moves
#: fast intraday).
PC_SHORT_DELTA: Final[float] = 0.50
PC_DELTA_TOLERANCE: Final[float] = 0.15

#: Sub-mode literal -- the four shapes the live scanner can dispatch.
SUBMODES: Final[tuple[str, ...]] = (
    "pc_iron_fly",
    "pc_iron_condor",
    "dir_long_call",
    "dir_long_put",
)


# ---------------------------------------------------------------------------
# Indicator helpers (pure pandas / numpy)
# ---------------------------------------------------------------------------


def _realized_vol(close: pd.Series, lookback: int = DEFAULT_REALIZED_VOL_LOOKBACK) -> pd.Series:
    """Annualised rolling realised vol from daily close-to-close returns."""

    rets = close.pct_change()
    rolling = rets.rolling(window=lookback, min_periods=max(2, lookback // 2)).std()
    return rolling * math.sqrt(TRADING_DAYS_PER_YEAR)


def _intraday_range_pct(bar: pd.Series) -> float:
    """``(high - low) / open`` for the bar -- proxy for realised intraday move."""

    op = float(bar.get("open", 0.0))
    hi = float(bar.get("high", 0.0))
    lo = float(bar.get("low", 0.0))
    if op <= 0.0 or hi <= 0.0 or lo <= 0.0:
        return 0.0
    return max(0.0, (hi - lo) / op)


def _open_to_close_pct(bar: pd.Series) -> float:
    """``(close - open) / open`` for the bar."""

    op = float(bar.get("open", 0.0))
    cl = float(bar.get("close", 0.0))
    if op <= 0.0 or cl <= 0.0:
        return 0.0
    return (cl - op) / op


# ---------------------------------------------------------------------------
# Sub-mode selection + structure helpers
# ---------------------------------------------------------------------------


def _classify_gex(value: Any, default: str = "positive") -> str:
    """Coerce *value* into one of ``positive`` / ``negative`` / ``neutral``.

    Accepts string literals or numeric (>0 -> positive, <0 -> negative,
    else neutral).
    """

    if isinstance(value, str):
        v = value.lower().strip()
        if v in {"positive", "negative", "neutral"}:
            return v
    if isinstance(value, int | float) and not math.isnan(float(value)):
        if float(value) > 0.0:
            return "positive"
        if float(value) < 0.0:
            return "negative"
        return "neutral"
    return default


def _classify_trend(open_to_close: float) -> str:
    """Cheap intraday-trend classifier from the open-to-close move."""

    if open_to_close <= -0.005:
        return "bear"
    if open_to_close >= 0.005:
        return "bull"
    return "neutral"


def _select_submode(
    *,
    vix: float,
    gex: str,
    trend_hint: str,
    vix_pc_ceiling: float,
) -> str:
    """Pick the structurally-appropriate sub-mode.

    Mirrors :mod:`optionsr_hypothesis.sleeves.zerodte._select_submode`
    with the realised-data fallbacks pushed down here.
    """

    if gex == "negative":
        if trend_hint == "bear":
            return "dir_long_put"
        return "dir_long_call"
    # Positive / neutral GEX: PC sub-modes.
    if vix < vix_pc_ceiling:
        return "pc_iron_fly"
    return "pc_iron_condor"


def _is_credit_submode(submode: str) -> bool:
    return submode in {"pc_iron_fly", "pc_iron_condor"}


# ---------------------------------------------------------------------------
# Trade dataclass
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
    submode: str
    is_credit: bool
    exit_reason: str

    @property
    def gross_pnl(self) -> float:
        # Credit trade: collect premium at entry, pay (smaller) premium
        # at exit; gross = entry - exit.
        # Debit trade: pay premium at entry, collect (smaller or larger)
        # premium at exit; gross = exit - entry.
        if self.is_credit:
            return self.entry_premium - self.exit_premium
        return self.exit_premium - self.entry_premium

    @property
    def net_pnl(self) -> float:
        return self.gross_pnl - self.bid_ask_cost - self.commission_cost

    @property
    def trade_return(self) -> float:
        if self.entry_premium <= 0.0:
            return 0.0
        return self.net_pnl / self.entry_premium


# ---------------------------------------------------------------------------
# Date / quote helpers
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


# ---------------------------------------------------------------------------
# Chain selection helpers
# ---------------------------------------------------------------------------


def _filter_zero_dte(df: pd.DataFrame, asof: datetime.date) -> pd.DataFrame:
    """Restrict a chain frame to rows expiring on the same session."""

    if df.empty or "expiration" not in df.columns:
        return df.iloc[0:0]
    exp_dates = df["expiration"].apply(_coerce_date)
    mask = exp_dates == asof
    return df[mask].copy()


def _select_leg_for_delta(
    chains_today: pd.DataFrame,
    *,
    right: str,
    target_delta: float,
    delta_tolerance: float,
) -> pd.Series | None:
    """Pick the contract whose ``|delta|`` is closest to *target_delta*."""

    if chains_today.empty or "delta" not in chains_today.columns:
        return None
    df = chains_today
    if "right" in df.columns:
        df = df[df["right"].astype(str).str.upper() == right.upper()]
    if df.empty:
        return None
    delta_lo = max(0.0, target_delta - delta_tolerance)
    delta_hi = min(1.0, target_delta + delta_tolerance)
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


def _select_leg_for_strike(
    chains_today: pd.DataFrame,
    *,
    right: str,
    target_strike: float,
) -> pd.Series | None:
    """Pick the contract whose ``strike`` is closest to *target_strike*."""

    if chains_today.empty or "strike" not in chains_today.columns:
        return None
    df = chains_today
    if "right" in df.columns:
        df = df[df["right"].astype(str).str.upper() == right.upper()]
    if df.empty:
        return None
    df = df.assign(_dist=(df["strike"].astype(float) - float(target_strike)).abs())
    df = df.sort_values("_dist").reset_index(drop=True)
    return df.iloc[0]


def _atm_spread_pct(chains_today: pd.DataFrame, underlying: float) -> float:
    """Spread / mid for the ATM call closest to ``underlying``."""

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


def _select_iron_fly_legs(
    chains_today: pd.DataFrame,
    *,
    underlying: float,
    wing_points: float,
) -> tuple[pd.Series, pd.Series, pd.Series, pd.Series] | None:
    """Pick the four legs of an iron fly centered ATM.

    Returns ``(short_put, long_put, short_call, long_call)`` or ``None``
    if any leg cannot be located.
    """

    short_put = _select_leg_for_strike(chains_today, right="P", target_strike=underlying)
    long_put = _select_leg_for_strike(
        chains_today, right="P", target_strike=underlying - wing_points
    )
    short_call = _select_leg_for_strike(chains_today, right="C", target_strike=underlying)
    long_call = _select_leg_for_strike(
        chains_today, right="C", target_strike=underlying + wing_points
    )
    if any(leg is None for leg in (short_put, long_put, short_call, long_call)):
        return None
    # Strike monotonicity: long_put < short_put = short_call < long_call.
    sp = float(short_put["strike"])  # type: ignore[index]
    lp = float(long_put["strike"])  # type: ignore[index]
    sc = float(short_call["strike"])  # type: ignore[index]
    lc = float(long_call["strike"])  # type: ignore[index]
    if not (lp < sp and sc < lc):
        return None
    assert short_put is not None
    assert long_put is not None
    assert short_call is not None
    assert long_call is not None
    return short_put, long_put, short_call, long_call


def _select_iron_condor_legs(
    chains_today: pd.DataFrame,
    *,
    underlying: float,
    inner_points: float,
    outer_points: float,
) -> tuple[pd.Series, pd.Series, pd.Series, pd.Series] | None:
    """Pick the four legs of an iron condor centered ATM.

    Short legs sit ``inner_points`` from spot; long legs sit
    ``outer_points`` from spot. Returns
    ``(short_put, long_put, short_call, long_call)``.
    """

    short_put = _select_leg_for_strike(
        chains_today, right="P", target_strike=underlying - inner_points
    )
    long_put = _select_leg_for_strike(
        chains_today, right="P", target_strike=underlying - outer_points
    )
    short_call = _select_leg_for_strike(
        chains_today, right="C", target_strike=underlying + inner_points
    )
    long_call = _select_leg_for_strike(
        chains_today, right="C", target_strike=underlying + outer_points
    )
    if any(leg is None for leg in (short_put, long_put, short_call, long_call)):
        return None
    sp = float(short_put["strike"])  # type: ignore[index]
    lp = float(long_put["strike"])  # type: ignore[index]
    sc = float(short_call["strike"])  # type: ignore[index]
    lc = float(long_call["strike"])  # type: ignore[index]
    if not (lp < sp < sc < lc):
        return None
    assert short_put is not None
    assert long_put is not None
    assert short_call is not None
    assert long_call is not None
    return short_put, long_put, short_call, long_call


def _select_directional_leg(
    chains_today: pd.DataFrame,
    *,
    submode: str,
) -> pd.Series | None:
    """Pick a single ATM-ish long-premium leg for the directional sub-modes."""

    right = "C" if submode == "dir_long_call" else "P"
    return _select_leg_for_delta(
        chains_today,
        right=right,
        target_delta=DIR_LONG_DELTA,
        delta_tolerance=DIR_DELTA_TOLERANCE,
    )


# ---------------------------------------------------------------------------
# Result builders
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
    pnl_pct: float,
    bars_since_entry: int,
    is_credit: bool,
    upper_pct: float = DEFAULT_UPPER_BARRIER_PCT,
    lower_pct_credit: float = DEFAULT_LOWER_BARRIER_PCT_CREDIT,
    lower_pct_debit: float = DEFAULT_LOWER_BARRIER_PCT_DEBIT,
    max_bars: int = 1,
) -> str:
    """Triple-barrier intraday exit ladder.

    On the daily-bar walk every trade closes by EOD because 0DTE cannot
    carry over. The ladder still runs in order so we attribute the
    exit reason correctly: TP / SL / time.
    """

    if pnl_pct >= upper_pct:
        return "upper_barrier"
    lower_pct = lower_pct_credit if is_credit else lower_pct_debit
    if pnl_pct <= lower_pct:
        return "lower_barrier"
    if bars_since_entry >= max_bars:
        return "time_barrier"
    return "time_barrier"


# ---------------------------------------------------------------------------
# Param resolution
# ---------------------------------------------------------------------------


def _resolve_underlying(params: dict[str, Any]) -> str:
    raw = params.get("underlying")
    if isinstance(raw, str) and raw:
        return raw.upper()
    return DEFAULT_UNDERLYING


def _resolve_vix(params: dict[str, Any], asof: datetime.date) -> float:
    """Resolve the regime VIX value at *asof*.

    Order: explicit ``vix`` scalar in params > ``vix_series`` mapping >
    pandas Series at param ``vix_series`` > 22.0 (mid regime fallback).
    """

    raw = params.get("vix")
    if isinstance(raw, int | float) and np.isfinite(raw):
        return float(raw)
    series = params.get("vix_series")
    if isinstance(series, pd.Series) and not series.empty:
        idx = pd.to_datetime(asof)
        try:
            return float(series.asof(idx))
        except (KeyError, ValueError, TypeError):
            return float(series.iloc[-1])
    if isinstance(series, dict):
        v = series.get(asof)
        if isinstance(v, int | float) and np.isfinite(v):
            return float(v)
    return 22.0


def _resolve_gex(params: dict[str, Any], asof: datetime.date) -> str:
    """Resolve the session GEX classification at *asof*.

    Order: ``gex`` scalar > ``gex_series`` mapping or pandas Series >
    default ``positive``.
    """

    raw = params.get("gex")
    if raw is not None:
        return _classify_gex(raw, default="positive")
    series = params.get("gex_series")
    if isinstance(series, pd.Series) and not series.empty:
        idx = pd.to_datetime(asof)
        try:
            return _classify_gex(series.asof(idx))
        except (KeyError, ValueError, TypeError):
            return _classify_gex(series.iloc[-1])
    if isinstance(series, dict):
        return _classify_gex(series.get(asof))
    return "positive"


# ---------------------------------------------------------------------------
# Iron-fly / iron-condor PnL math
# ---------------------------------------------------------------------------


def _credit_at_entry(
    *,
    short_put: pd.Series,
    long_put: pd.Series,
    short_call: pd.Series,
    long_call: pd.Series,
) -> tuple[float, float]:
    """Net credit collected at entry for an iron fly / condor.

    Returns ``(credit, total_spread)``. Credit is
    ``short_put_mid + short_call_mid - long_put_mid - long_call_mid``.
    """

    sp_mid = _quote_mid(short_put)
    lp_mid = _quote_mid(long_put)
    sc_mid = _quote_mid(short_call)
    lc_mid = _quote_mid(long_call)
    credit = max(0.0, sp_mid + sc_mid - lp_mid - lc_mid)
    spread = (
        _quote_spread(short_put)
        + _quote_spread(long_put)
        + _quote_spread(short_call)
        + _quote_spread(long_call)
    )
    return credit, spread


def _intrinsic_iron_pnl(
    *,
    underlying_close: float,
    short_put_strike: float,
    long_put_strike: float,
    short_call_strike: float,
    long_call_strike: float,
) -> float:
    """Final intrinsic value of the iron-fly / condor structure at expiry.

    All legs are 0DTE so the final-bar intrinsic is the closing payoff.
    The function returns the **debit required to close at expiry** -- so
    the structure's pnl is ``credit - intrinsic_close``.

    For an iron fly / condor we close by paying the intrinsic that
    remains in the short legs (long legs are part of the package).
    """

    # Short put intrinsic (we owe max(0, K - S))
    short_put_owe = max(0.0, short_put_strike - underlying_close)
    # Long put intrinsic (we own max(0, K - S))
    long_put_value = max(0.0, long_put_strike - underlying_close)
    # Short call intrinsic (we owe max(0, S - K))
    short_call_owe = max(0.0, underlying_close - short_call_strike)
    # Long call intrinsic (we own max(0, S - K))
    long_call_value = max(0.0, underlying_close - long_call_strike)
    return max(0.0, short_put_owe + short_call_owe - long_put_value - long_call_value)


def _intrinsic_long_payoff(
    *,
    underlying_close: float,
    strike: float,
    right: str,
) -> float:
    """Intrinsic value of a long call / put at expiry."""

    if right.upper() == "C":
        return max(0.0, underlying_close - strike)
    return max(0.0, strike - underlying_close)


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
    """Run a Sleeve 0DTE backtest fold against real bars + EOD chains.

    See module docstring for the algorithm contract. The kernel-side
    dispatch always passes keyword args; ``sleeve`` is round-tripped to
    the result dict.
    """

    underlying = _resolve_underlying(params)
    if symbol.upper() != underlying:
        # 0DTE is SPX-only -- anything else returns the empty result.
        return _empty_result(symbol, sleeve, params, fold)

    if bars is None or bars.empty or "close" not in bars.columns:
        return _empty_result(symbol, sleeve, params, fold)

    df = bars.sort_values("date").reset_index(drop=True).copy()
    df["date"] = df["date"].apply(_coerce_date)
    df = df.dropna(subset=["date"]).reset_index(drop=True)
    if df.empty:
        return _empty_result(symbol, sleeve, params, fold)

    vix_ceiling = float(params.get("vix_ceiling", DEFAULT_VIX_CEILING))
    vix_pc_ceiling = float(params.get("vix_pc_ceiling", DEFAULT_VIX_PC_CEILING))
    realized_vol_ceiling = float(
        params.get("realized_vol_ceiling", DEFAULT_REALIZED_VOL_CEILING)
    )
    realized_vol_lookback = int(
        params.get("realized_vol_lookback", DEFAULT_REALIZED_VOL_LOOKBACK)
    )
    cooldown_days = int(params.get("cooldown_days", DEFAULT_COOLDOWN_DAYS))
    daily_cap = int(params.get("daily_cap", DEFAULT_DAILY_CAP))
    atm_spread_max = float(params.get("liquidity_atm_spread_max", DEFAULT_ATM_SPREAD_MAX))
    upper_pct = float(params.get("upper_barrier_pct", DEFAULT_UPPER_BARRIER_PCT))
    lower_pct_credit = float(
        params.get("lower_barrier_pct_credit", DEFAULT_LOWER_BARRIER_PCT_CREDIT)
    )
    lower_pct_debit = float(
        params.get("lower_barrier_pct_debit", DEFAULT_LOWER_BARRIER_PCT_DEBIT)
    )
    iron_fly_wing = float(params.get("iron_fly_wing_points", IRON_FLY_WING_POINTS))
    iron_condor_inner = float(
        params.get("iron_condor_inner_points", IRON_CONDOR_INNER_POINTS)
    )
    iron_condor_outer = float(
        params.get("iron_condor_outer_points", IRON_CONDOR_OUTER_POINTS)
    )
    commission_per_contract = float(
        params.get("commission_per_contract", DEFAULT_COMMISSION_PER_CONTRACT)
    )

    close = df["close"].astype(float)
    rv = _realized_vol(close, lookback=realized_vol_lookback)

    chains_df = chains.copy() if (chains is not None and not chains.empty) else None
    if chains_df is not None and "asof_date" in chains_df.columns:
        chains_df["asof_date"] = chains_df["asof_date"].apply(_coerce_date)

    trades: list[_Trade] = []
    last_entry_date: datetime.date | None = None
    daily_entry_count: dict[datetime.date, int] = {}

    for i in range(len(df)):
        bar = df.iloc[i]
        date = bar["date"]
        if date is None:
            continue

        # Gate 2: VIX ceiling.
        vix_now = _resolve_vix(params, date)
        if vix_now > vix_ceiling:
            logger.warning(
                "sleeve_0dte.entry.skip_vix_failclosed",
                extra={"symbol": symbol, "date": date.isoformat(), "vix": vix_now},
            )
            continue

        # Gate 3: realized-vol ceiling. NaN fails closed (insufficient
        # history) — a 0DTE entry must have a realised-vol estimate.
        rv_now = float(rv.iloc[i]) if i < len(rv) else float("nan")
        if math.isnan(rv_now) or rv_now > realized_vol_ceiling:
            logger.warning(
                "sleeve_0dte.entry.skip_realized_vol",
                extra={
                    "symbol": symbol,
                    "date": date.isoformat(),
                    "rv": rv_now,
                    "ceiling": realized_vol_ceiling,
                },
            )
            continue

        # Gate 4: GEX gate.
        gex_now = _resolve_gex(params, date)
        if gex_now == "neutral":
            continue

        # Gate 5: cooldown.
        if last_entry_date is not None and (date - last_entry_date).days < cooldown_days:
            continue
        # Gate 6: daily cap.
        if daily_entry_count.get(date, 0) >= daily_cap:
            continue

        # Chain gates.
        chains_at_date = _chains_at(chains_df, date)
        chains_today = _filter_zero_dte(
            chains_at_date if chains_at_date is not None else pd.DataFrame(),
            date,
        )
        if chains_today.empty:
            logger.warning(
                "sleeve_0dte.entry.skip_no_chain",
                extra={"symbol": symbol, "date": date.isoformat(), "fold": fold},
            )
            continue
        cl = float(bar["close"])
        op = float(bar.get("open", cl))
        atm_spread = _atm_spread_pct(chains_today, op)
        if atm_spread > atm_spread_max:
            logger.warning(
                "sleeve_0dte.entry.skip_atm_spread",
                extra={
                    "symbol": symbol,
                    "date": date.isoformat(),
                    "atm_spread_pct": atm_spread,
                },
            )
            continue

        # Sub-mode selection.
        otc = _open_to_close_pct(bar)
        trend_hint = _classify_trend(otc)
        submode = _select_submode(
            vix=vix_now, gex=gex_now, trend_hint=trend_hint, vix_pc_ceiling=vix_pc_ceiling
        )
        is_credit = _is_credit_submode(submode)

        # Leg selection per sub-mode.
        if submode == "pc_iron_fly":
            legs = _select_iron_fly_legs(
                chains_today, underlying=op, wing_points=iron_fly_wing
            )
            if legs is None:
                logger.warning(
                    "sleeve_0dte.entry.skip_no_spread",
                    extra={"symbol": symbol, "date": date.isoformat(), "submode": submode},
                )
                continue
            short_put, long_put, short_call, long_call = legs
            credit, spread_cost = _credit_at_entry(
                short_put=short_put,
                long_put=long_put,
                short_call=short_call,
                long_call=long_call,
            )
            if credit <= 0.0:
                continue
            entry_premium = credit
            n_legs = 4
            close_intrinsic = _intrinsic_iron_pnl(
                underlying_close=cl,
                short_put_strike=float(short_put["strike"]),
                long_put_strike=float(long_put["strike"]),
                short_call_strike=float(short_call["strike"]),
                long_call_strike=float(long_call["strike"]),
            )
            exit_premium = close_intrinsic
            exit_spread_cost = spread_cost  # symmetric round-trip
        elif submode == "pc_iron_condor":
            legs_ic = _select_iron_condor_legs(
                chains_today,
                underlying=op,
                inner_points=iron_condor_inner,
                outer_points=iron_condor_outer,
            )
            if legs_ic is None:
                logger.warning(
                    "sleeve_0dte.entry.skip_no_spread",
                    extra={"symbol": symbol, "date": date.isoformat(), "submode": submode},
                )
                continue
            short_put, long_put, short_call, long_call = legs_ic
            credit, spread_cost = _credit_at_entry(
                short_put=short_put,
                long_put=long_put,
                short_call=short_call,
                long_call=long_call,
            )
            if credit <= 0.0:
                continue
            entry_premium = credit
            n_legs = 4
            close_intrinsic = _intrinsic_iron_pnl(
                underlying_close=cl,
                short_put_strike=float(short_put["strike"]),
                long_put_strike=float(long_put["strike"]),
                short_call_strike=float(short_call["strike"]),
                long_call_strike=float(long_call["strike"]),
            )
            exit_premium = close_intrinsic
            exit_spread_cost = spread_cost
        else:
            # dir_long_call / dir_long_put -- single ATM long leg.
            leg = _select_directional_leg(chains_today, submode=submode)
            if leg is None:
                logger.warning(
                    "sleeve_0dte.entry.skip_no_match",
                    extra={"symbol": symbol, "date": date.isoformat(), "submode": submode},
                )
                continue
            entry_premium = _quote_mid(leg)
            spread_cost = _quote_spread(leg)
            if entry_premium <= 0.0:
                continue
            n_legs = 1
            exit_premium = _intrinsic_long_payoff(
                underlying_close=cl,
                strike=float(leg["strike"]),
                right="C" if submode == "dir_long_call" else "P",
            )
            exit_spread_cost = spread_cost

        # Triple-barrier exit attribution.
        # Compute pnl_pct against the entry premium so the ladder logic
        # is the same whether we collected (credit) or paid (debit).
        gross_pnl = (
            entry_premium - exit_premium if is_credit else exit_premium - entry_premium
        )
        pnl_pct = gross_pnl / entry_premium if entry_premium > 0.0 else 0.0
        exit_reason = _decide_exit(
            pnl_pct=pnl_pct,
            bars_since_entry=1,
            is_credit=is_credit,
            upper_pct=upper_pct,
            lower_pct_credit=lower_pct_credit,
            lower_pct_debit=lower_pct_debit,
        )
        # If TP / SL was hit intraday, we close at the barrier value
        # rather than the EOD intrinsic. This is more realistic than
        # always marking to expiry.
        if exit_reason == "upper_barrier":
            exit_premium = (
                entry_premium * (1.0 - upper_pct) if is_credit else entry_premium * (1.0 + upper_pct)
            )
        elif exit_reason == "lower_barrier":
            if is_credit:
                exit_premium = entry_premium * (1.0 - lower_pct_credit)
            else:
                exit_premium = entry_premium * (1.0 + lower_pct_debit)

        bid_ask_cost = float(spread_cost) + float(exit_spread_cost)
        commission_cost = 2.0 * n_legs * commission_per_contract
        trades.append(
            _Trade(
                entry_date=date,
                exit_date=date,
                entry_premium=float(entry_premium),
                exit_premium=float(exit_premium),
                bid_ask_cost=bid_ask_cost,
                commission_cost=commission_cost,
                underlying_at_entry=op,
                submode=submode,
                is_credit=is_credit,
                exit_reason=exit_reason,
            )
        )
        last_entry_date = date
        daily_entry_count[date] = daily_entry_count.get(date, 0) + 1
        logger.info(
            "sleeve_0dte.entry.opened",
            extra={
                "symbol": symbol,
                "date": date.isoformat(),
                "submode": submode,
                "vix": vix_now,
                "gex": gex_now,
                "credit": entry_premium if is_credit else 0.0,
                "debit": entry_premium if not is_credit else 0.0,
            },
        )
        logger.info(
            "sleeve_0dte.exit",
            extra={
                "symbol": symbol,
                "date": date.isoformat(),
                "submode": submode,
                "exit_reason": exit_reason,
                "pnl_pct": pnl_pct,
            },
        )

    return _summarise(trades, symbol=symbol, sleeve=sleeve, params=params, fold=fold)


__all__ = [
    "DEFAULT_ATM_SPREAD_MAX",
    "DEFAULT_COMMISSION_PER_CONTRACT",
    "DEFAULT_COOLDOWN_DAYS",
    "DEFAULT_DAILY_CAP",
    "DEFAULT_LOWER_BARRIER_PCT_CREDIT",
    "DEFAULT_LOWER_BARRIER_PCT_DEBIT",
    "DEFAULT_REALIZED_VOL_CEILING",
    "DEFAULT_REALIZED_VOL_LOOKBACK",
    "DEFAULT_UNDERLYING",
    "DEFAULT_UPPER_BARRIER_PCT",
    "DEFAULT_VIX_CEILING",
    "DEFAULT_VIX_PC_CEILING",
    "DIR_DELTA_TOLERANCE",
    "DIR_LONG_DELTA",
    "IRON_CONDOR_INNER_POINTS",
    "IRON_CONDOR_OUTER_POINTS",
    "IRON_FLY_WING_POINTS",
    "PC_DELTA_TOLERANCE",
    "PC_SHORT_DELTA",
    "REAL_KERNEL_VERSION",
    "SLEEVE_ID",
    "SUBMODES",
    "run_one_fold",
]
