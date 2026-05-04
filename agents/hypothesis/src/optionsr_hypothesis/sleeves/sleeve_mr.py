"""Sleeve MR -- Mean Reversion real-kernel ``run_one_fold``.

Counterpart to the live scanner module
:mod:`optionsr_hypothesis.sleeves.mr` (the RSI / Bollinger / VWAP scanner
used by the recommendation engine). This module owns the research-side
backtest runner that the Modal kernel invokes when
``kernel_mode="real"``; it walks underlying daily bars and EOD chains
and executes the locked Sleeve-MR algorithm per the fine-tune ship memo
``optionsr_logs/reviews/2026-05-01_sleeve_mr_fine_tune.md`` (Sleeve
Research Plan v1 §MR; Master Plan Lock 12).

The kernel resolves this module via
``_resolve_sleeve_runner("mr")`` -> ``sleeve_mr.run_one_fold``.

Algorithm (memo §3 + scanner mr.py)
-----------------------------------

1. Compute RSI(14), Bollinger(20, 2 sd) %B and width/mid, plus a typical
   price VWAP proxy (cumulative sum(typical*volume) / sum(volume) over
   the fold) and a rolling 20d standard-deviation z-score versus the
   VWAP proxy. These are the *same* feature names the live scanner
   reads from ``state.features[underlying]``.
2. Walk day by day. Per the scanner's :func:`classify`:

   * RSI <= 20  -> top-rank ``put_credit_spread`` (oversold-deep).
   * RSI <= 30  -> ``put_credit_spread`` (oversold).
   * RSI >= 80  -> top-rank ``call_credit_spread`` (overbought-deep).
   * RSI >= 70  -> ``call_credit_spread`` (overbought).
   * 40 <= RSI <= 60 AND bb_width_pct <= 0.04 -> ``iron_condor``
     (compressed).
   * 40 <= RSI <= 60 AND |vwap_z| >= 2.0 -> research-only (skip).

3. On trigger, "open" a position by selecting the matching legs from
   the EOD chain snapshot in the configured ``dte_band``. Strategies
   target 21 DTE for credit spreads, 14 DTE for iron condors per memo
   §3.2.
4. Exit on whichever fires first:

   * ``upper_barrier`` -- pnl_pct >= ``+50%`` of credit collected.
   * ``lower_barrier`` -- pnl_pct <= ``-100%`` of credit (max defined
     loss for a 5-wide credit spread).
   * ``time_barrier`` -- held >= ``max_hold_bars`` bars.
   * ``vwap_band_cross`` -- |vwap_z| collapses through 0.5 sigma
     (mean-reversion thesis fulfilled, lock the win).
   * ``signal_decay`` -- RSI returns to ``[40, 60]`` for ``decay_bar_count``
     consecutive bars (the extreme has unwound).

5. Aggregate trades into the kernel result contract.

Result contract -- mirrors the synthetic kernel + the real-kernel cost
fields landed in PR #19/#20: ``symbol``, ``sleeve``, ``fold_start``,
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
record. The smoke driver compares the real-runner output row-by-row
with the placeholder fallback; row divergence on any of the
``(n_trades, sharpe, hit_rate, pnl, max_dd, bid_ask_cost,
commission_cost, total_fees)`` columns proves the dispatch reached
this module.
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
SLEEVE_ID: Final[str] = "mr"

# Default per-leg commission (matches modal_runner default).
DEFAULT_COMMISSION_PER_CONTRACT: Final[float] = 0.65

TRADING_DAYS_PER_YEAR: Final[int] = 252

# RSI thresholds -- match scanner mr.py constants exactly.
RSI_DEEP_OVERSOLD: Final[float] = 20.0
RSI_OVERSOLD: Final[float] = 30.0
RSI_OVERBOUGHT: Final[float] = 70.0
RSI_DEEP_OVERBOUGHT: Final[float] = 80.0
RSI_NEUTRAL_LOW: Final[float] = 40.0
RSI_NEUTRAL_HIGH: Final[float] = 60.0

# Bollinger %B / width thresholds.
BB_LOWER_TOUCH: Final[float] = 0.05
BB_UPPER_TOUCH: Final[float] = 0.95
BB_WIDTH_COMPRESSION: Final[float] = 0.04

# VWAP-deviation z-score thresholds.
VWAP_Z_EXTREME: Final[float] = 2.0
VWAP_Z_REVERSION: Final[float] = 0.5  # exit when z drops back inside this

# Strategy DTE targets per memo §3.2.
DTE_CREDIT_SPREAD: Final[int] = 21
DTE_IRON_CONDOR: Final[int] = 14

# DTE bands for chain selection (lo, hi inclusive).
DTE_BANDS: Final[dict[str, tuple[int, int]]] = {
    "credit_spread": (14, 28),
    "iron_condor": (7, 21),
    "wide": (10, 35),
}

# Spread width in dollars (memo §3.2: 5-wide).
SPREAD_WIDTH: Final[float] = 5.0

# Triple-barrier exits: credit-spread risk profile (gain capped at credit
# collected, loss at width - credit). pnl_pct is normalised to credit.
DEFAULT_UPPER_BARRIER_PCT: Final[float] = 0.50
DEFAULT_LOWER_BARRIER_PCT: Final[float] = -1.00
DEFAULT_MAX_HOLD_BARS: Final[int] = 21
DEFAULT_DECAY_BAR_COUNT: Final[int] = 2

STRATEGY_TOKENS: Final[tuple[str, ...]] = (
    "put_credit_spread",
    "call_credit_spread",
    "iron_condor",
    "auto",
)


# ---------------------------------------------------------------------------
# Indicator helpers (pure pandas / numpy)
# ---------------------------------------------------------------------------


def _rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


def _bollinger(close: pd.Series, window: int = 20, sd: float = 2.0) -> tuple[pd.Series, pd.Series]:
    """Return (pct_b, width_pct) for Bollinger(window, sd)."""

    mid = close.rolling(window=window, min_periods=2).mean()
    std = close.rolling(window=window, min_periods=2).std(ddof=1)
    upper = mid + sd * std
    lower = mid - sd * std
    span = (upper - lower).replace(0.0, np.nan)
    pct_b = ((close - lower) / span).fillna(0.5)
    width_pct = ((upper - lower) / mid.replace(0.0, np.nan)).fillna(0.0)
    return pct_b, width_pct


def _typical_price(bars: pd.DataFrame) -> pd.Series:
    high = bars["high"] if "high" in bars.columns else bars["close"]
    low = bars["low"] if "low" in bars.columns else bars["close"]
    return (high + low + bars["close"]) / 3.0


def _vwap_proxy(bars: pd.DataFrame) -> pd.Series:
    typical = _typical_price(bars)
    if "volume" in bars.columns:
        volume = bars["volume"].astype(float).clip(lower=0.0)
    else:
        volume = pd.Series(1.0, index=bars.index)
    cum_vp = (typical * volume).cumsum()
    cum_vol = volume.cumsum().replace(0.0, np.nan)
    return (cum_vp / cum_vol).fillna(typical)


def _vwap_zscore(bars: pd.DataFrame, vwap: pd.Series, window: int = 20) -> pd.Series:
    typical = _typical_price(bars)
    diff = typical - vwap
    rolling_std = diff.rolling(window=window, min_periods=2).std(ddof=1)
    z = diff / rolling_std.replace(0.0, np.nan)
    return z.fillna(0.0)


# ---------------------------------------------------------------------------
# Classification (mirrors scanner classify())
# ---------------------------------------------------------------------------


def classify_bar(
    *,
    rsi: float,
    pct_b: float,
    width_pct: float,
    vwap_z: float,
) -> tuple[str, int]:
    """Map the per-bar features to ``(finding, rank_seed)``.

    Mirrors ``optionsr_hypothesis.sleeves.mr.classify`` so the runner
    fires on the same conditions the scanner does. Returns ``("none", 99)``
    when nothing fires.
    """

    abs_z = abs(float(vwap_z))
    if rsi <= RSI_DEEP_OVERSOLD:
        return ("oversold", 1)
    if rsi >= RSI_DEEP_OVERBOUGHT:
        return ("overbought", 1)
    if rsi <= RSI_OVERSOLD:
        return ("oversold", 2)
    if rsi >= RSI_OVERBOUGHT:
        return ("overbought", 2)
    if RSI_NEUTRAL_LOW <= rsi <= RSI_NEUTRAL_HIGH and width_pct <= BB_WIDTH_COMPRESSION:
        return ("compressed", 3)
    if RSI_NEUTRAL_LOW <= rsi <= RSI_NEUTRAL_HIGH and abs_z >= VWAP_Z_EXTREME:
        return ("vwap_divergence", 99)
    return ("none", 99)


def _strategy_for_finding(finding: str) -> str:
    if finding == "oversold":
        return "put_credit_spread"
    if finding == "overbought":
        return "call_credit_spread"
    if finding == "compressed":
        return "iron_condor"
    raise ValueError(f"finding {finding!r} is not tradable")


def _dte_target_for(strategy: str) -> int:
    if strategy == "iron_condor":
        return DTE_IRON_CONDOR
    return DTE_CREDIT_SPREAD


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
        # Credit-spread / iron-condor: we *collect* entry premium and
        # *pay* exit premium to close. PnL is collected - paid.
        return self.entry_premium - self.exit_premium

    @property
    def net_pnl(self) -> float:
        return self.gross_pnl - self.bid_ask_cost - self.commission_cost

    @property
    def trade_return(self) -> float:
        # Normalize to entry premium (the credit collected) so a 50% win
        # = +0.5 and a max-defined-loss = -1.0 (give or take fees).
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


def _select_leg(
    chains_today: pd.DataFrame,
    *,
    right: str,
    target_strike: float,
) -> pd.Series | None:
    """Pick the option closest to ``target_strike`` of the requested ``right``.

    Tie-breaks by smaller bid/ask spread.
    """

    df = chains_today
    if "right" in df.columns:
        df = df[df["right"].astype(str).str.upper() == right.upper()]
    if df.empty or "strike" not in df.columns:
        return None
    strikes = df["strike"].astype(float)
    spread = (df["ask"].astype(float) - df["bid"].astype(float)).abs()
    df = (
        df.assign(
            _strike_dist=(strikes - float(target_strike)).abs(),
            _spread=spread,
        )
        .sort_values(["_strike_dist", "_spread"])
        .reset_index(drop=True)
    )
    return df.iloc[0]


def _select_credit_spread(
    chains_today: pd.DataFrame,
    *,
    asof: datetime.date,
    dte_band: tuple[int, int],
    underlying: float,
    direction: str,  # "put" -> bull put credit spread, "call" -> bear call
    width: float = SPREAD_WIDTH,
) -> tuple[pd.Series, pd.Series] | None:
    """Pick a 5-wide credit-spread pair near the underlying.

    For a put credit spread (oversold direction): sell ATM-5 put, buy
    ATM-10 put (per scanner mr.py geometry).

    For a call credit spread (overbought): sell ATM+5 call, buy ATM+10
    call.
    """

    band = _filter_dte(chains_today, asof=asof, dte_band=dte_band)
    if band.empty:
        return None
    if direction == "put":
        short_strike = underlying - width
        long_strike = underlying - 2.0 * width
        right = "P"
    else:
        short_strike = underlying + width
        long_strike = underlying + 2.0 * width
        right = "C"
    short_leg = _select_leg(band, right=right, target_strike=short_strike)
    long_leg = _select_leg(band, right=right, target_strike=long_strike)
    if short_leg is None or long_leg is None:
        return None
    short_k = float(short_leg.get("strike", 0.0))
    long_k = float(long_leg.get("strike", 0.0))
    if direction == "put" and not (long_k < short_k):
        return None
    if direction == "call" and not (short_k < long_k):
        return None
    return short_leg, long_leg


def _select_iron_condor(
    chains_today: pd.DataFrame,
    *,
    asof: datetime.date,
    dte_band: tuple[int, int],
    underlying: float,
    width: float = SPREAD_WIDTH,
) -> tuple[pd.Series, pd.Series, pd.Series, pd.Series] | None:
    """Pick a symmetric 5-wide iron condor (short put, long put, short call, long call)."""

    band = _filter_dte(chains_today, asof=asof, dte_band=dte_band)
    if band.empty:
        return None
    sp = _select_leg(band, right="P", target_strike=underlying - width)
    lp = _select_leg(band, right="P", target_strike=underlying - 2.0 * width)
    sc = _select_leg(band, right="C", target_strike=underlying + width)
    lc = _select_leg(band, right="C", target_strike=underlying + 2.0 * width)
    if sp is None or lp is None or sc is None or lc is None:
        return None
    if not (
        float(lp.get("strike", 0.0)) < float(sp.get("strike", 0.0))
        and float(sc.get("strike", 0.0)) < float(lc.get("strike", 0.0))
    ):
        return None
    return sp, lp, sc, lc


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
    rsi_now: float,
    abs_vwap_z: float,
    bars_neutral_rsi: int,
    upper_pct: float = DEFAULT_UPPER_BARRIER_PCT,
    lower_pct: float = DEFAULT_LOWER_BARRIER_PCT,
    max_bars: int = DEFAULT_MAX_HOLD_BARS,
    decay_bar_count: int = DEFAULT_DECAY_BAR_COUNT,
    vwap_reversion_band: float = VWAP_Z_REVERSION,
) -> str | None:
    """Mean-reversion exit logic.

    Order of checks: upper (TP) -> lower (SL) -> time -> vwap_band_cross
    -> signal_decay (RSI back to neutral for N bars).
    """

    if pnl_pct >= upper_pct:
        return "upper_barrier"
    if pnl_pct <= lower_pct:
        return "lower_barrier"
    if bars_since_entry >= max_bars:
        return "time_barrier"
    if abs_vwap_z <= vwap_reversion_band and bars_since_entry >= 1:
        return "vwap_band_cross"
    if bars_neutral_rsi >= decay_bar_count and RSI_NEUTRAL_LOW <= rsi_now <= RSI_NEUTRAL_HIGH:
        return "signal_decay"
    return None


# ---------------------------------------------------------------------------
# Param resolution
# ---------------------------------------------------------------------------


def _resolve_strategy_filter(params: dict[str, Any]) -> str:
    raw = params.get("strategy_filter") or params.get("strategy") or "auto"
    raw_str = str(raw).lower()
    if raw_str not in STRATEGY_TOKENS:
        return "auto"
    return raw_str


def _strategy_matches_filter(strategy: str, filter_value: str) -> bool:
    if filter_value == "auto":
        return True
    return strategy == filter_value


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
    """Run a Sleeve MR backtest fold against real bars + EOD chains.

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

    rsi_period = int(params.get("rsi_period", 14))
    bb_window = int(params.get("bb_window", 20))
    bb_sd = float(params.get("bb_sd", 2.0))
    vwap_window = int(params.get("vwap_z_window", 20))
    upper_pct = float(params.get("upper_barrier_pct", DEFAULT_UPPER_BARRIER_PCT))
    lower_pct = float(params.get("lower_barrier_pct", DEFAULT_LOWER_BARRIER_PCT))
    max_bars = int(params.get("max_hold_bars", DEFAULT_MAX_HOLD_BARS))
    decay_bar_count = int(params.get("decay_bar_count", DEFAULT_DECAY_BAR_COUNT))
    vwap_reversion_band = float(params.get("vwap_reversion_band", VWAP_Z_REVERSION))
    spread_width = float(params.get("spread_width", SPREAD_WIDTH))
    commission_per_contract = float(
        params.get("commission_per_contract", DEFAULT_COMMISSION_PER_CONTRACT)
    )
    cooldown_days = int(params.get("cooldown_days", 1))
    strategy_filter = _resolve_strategy_filter(params)

    # Compute indicators.
    close = df["close"].astype(float)
    df["rsi_14"] = _rsi(close, period=rsi_period)
    pct_b, width_pct = _bollinger(close, window=bb_window, sd=bb_sd)
    df["bb_pct_b"] = pct_b
    df["bb_width_pct"] = width_pct
    vwap = _vwap_proxy(df)
    df["vwap"] = vwap
    df["vwap_z"] = _vwap_zscore(df, vwap, window=vwap_window)

    chains_df = chains.copy() if (chains is not None and not chains.empty) else None
    if chains_df is not None and "asof_date" in chains_df.columns:
        chains_df["asof_date"] = chains_df["asof_date"].apply(_coerce_date)

    open_position: dict[str, Any] | None = None
    trades: list[_Trade] = []
    last_entry_date: datetime.date | None = None
    bars_since_entry = 0
    bars_neutral_rsi = 0

    for i in range(len(df)):
        bar = df.iloc[i]
        date = bar["date"]
        if date is None:
            continue
        rsi_now = float(bar["rsi_14"])
        pct_b_now = float(bar["bb_pct_b"])
        width_now = float(bar["bb_width_pct"])
        vwap_z_now = float(bar["vwap_z"])
        abs_z_now = abs(vwap_z_now)
        in_neutral = RSI_NEUTRAL_LOW <= rsi_now <= RSI_NEUTRAL_HIGH

        # Track decay window across the loop.
        if open_position is not None:
            bars_since_entry += 1
        bars_neutral_rsi = bars_neutral_rsi + 1 if in_neutral else 0

        # ----- mark-to-market + exit on currently open trade ----------------
        if open_position is not None:
            current_premium, current_spread = _mark_to_market(chains_df, date, open_position)
            entry_premium = float(open_position["entry_premium"])
            pnl_pct = (
                (entry_premium - current_premium) / entry_premium if entry_premium > 0 else 0.0
            )
            exit_reason = _decide_exit(
                bars_since_entry=bars_since_entry,
                pnl_pct=pnl_pct,
                rsi_now=rsi_now,
                abs_vwap_z=abs_z_now,
                bars_neutral_rsi=bars_neutral_rsi,
                upper_pct=upper_pct,
                lower_pct=lower_pct,
                max_bars=max_bars,
                decay_bar_count=decay_bar_count,
                vwap_reversion_band=vwap_reversion_band,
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
                    "sleeve_mr.exit",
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
                continue
            open_position["last_premium"] = float(current_premium)
            continue

        # ----- entry-side -- classify and gate -----------------------------
        finding, _ = classify_bar(
            rsi=rsi_now, pct_b=pct_b_now, width_pct=width_now, vwap_z=vwap_z_now
        )
        if finding in {"none", "vwap_divergence"}:
            continue
        try:
            strategy = _strategy_for_finding(finding)
        except ValueError:
            continue
        if not _strategy_matches_filter(strategy, strategy_filter):
            continue

        if last_entry_date is not None and (date - last_entry_date).days < cooldown_days:
            continue

        chains_today = _chains_at(chains_df, date)
        if chains_today is None or chains_today.empty:
            logger.warning(
                "sleeve_mr.entry.skip_no_chain",
                extra={"symbol": symbol, "date": date.isoformat(), "fold": fold},
            )
            continue

        cl = float(bar["close"])
        dte_target = _dte_target_for(strategy)
        dte_band = _dte_band_for(strategy, params)

        opened = _open_position(
            chains_today=chains_today,
            chains_df=chains_df,
            symbol=symbol,
            asof=date,
            close=cl,
            strategy=strategy,
            dte_band=dte_band,
            dte_target=dte_target,
            spread_width=spread_width,
        )
        if opened is None:
            continue
        open_position = opened
        bars_since_entry = 0
        last_entry_date = date
        logger.info(
            "sleeve_mr.entry",
            extra={
                "symbol": symbol,
                "date": date.isoformat(),
                "structure": strategy,
                "rsi": rsi_now,
                "pct_b": pct_b_now,
                "vwap_z": vwap_z_now,
                "entry_premium": float(opened["entry_premium"]),
            },
        )

    # End-of-fold force-close.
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


def _dte_band_for(strategy: str, params: dict[str, Any]) -> tuple[int, int]:
    raw = params.get("dte_band")
    if isinstance(raw, str) and raw in DTE_BANDS:
        return DTE_BANDS[raw]
    if isinstance(raw, tuple | list) and len(raw) == 2:
        return (int(raw[0]), int(raw[1]))
    if strategy == "iron_condor":
        return DTE_BANDS["iron_condor"]
    return DTE_BANDS["credit_spread"]


def _open_position(
    *,
    chains_today: pd.DataFrame,
    chains_df: pd.DataFrame | None,
    symbol: str,
    asof: datetime.date,
    close: float,
    strategy: str,
    dte_band: tuple[int, int],
    dte_target: int,
    spread_width: float,
) -> dict[str, Any] | None:
    """Build an open-position dict for the chosen strategy.

    Returns ``None`` (and logs a structured WARN) when chains are empty
    or no matching legs are found.
    """

    if strategy == "iron_condor":
        legs = _select_iron_condor(
            chains_today,
            asof=asof,
            dte_band=dte_band,
            underlying=close,
            width=spread_width,
        )
        if legs is None:
            logger.warning(
                "sleeve_mr.entry.skip_no_match",
                extra={"symbol": symbol, "date": asof.isoformat(), "structure": strategy},
            )
            return None
        sp, lp, sc, lc = legs
        # Net credit = short premiums - long premiums.
        sp_mid = _quote_mid(sp)
        lp_mid = _quote_mid(lp)
        sc_mid = _quote_mid(sc)
        lc_mid = _quote_mid(lc)
        entry_premium = max(0.0, (sp_mid - lp_mid) + (sc_mid - lc_mid))
        entry_spread = _quote_spread(sp) + _quote_spread(lp) + _quote_spread(sc) + _quote_spread(lc)
        expiration = _coerce_date(sp.get("expiration"))
        if entry_premium <= 0.0 or expiration is None:
            return None
        return {
            "entry_date": asof,
            "entry_premium": float(entry_premium),
            "entry_spread": float(entry_spread),
            "underlying_at_entry": float(close),
            "expiration": expiration,
            "structure": "iron_condor",
            "short_put_strike": float(sp.get("strike", 0.0)),
            "long_put_strike": float(lp.get("strike", 0.0)),
            "short_call_strike": float(sc.get("strike", 0.0)),
            "long_call_strike": float(lc.get("strike", 0.0)),
            "legs": 4,
            "last_premium": float(entry_premium),
            "dte_target": dte_target,
        }

    direction = "put" if strategy == "put_credit_spread" else "call"
    spread = _select_credit_spread(
        chains_today,
        asof=asof,
        dte_band=dte_band,
        underlying=close,
        direction=direction,
        width=spread_width,
    )
    if spread is None:
        logger.warning(
            "sleeve_mr.entry.skip_no_match",
            extra={"symbol": symbol, "date": asof.isoformat(), "structure": strategy},
        )
        return None
    short_leg, long_leg = spread
    short_mid = _quote_mid(short_leg)
    long_mid = _quote_mid(long_leg)
    entry_premium = max(0.0, short_mid - long_mid)
    entry_spread = _quote_spread(short_leg) + _quote_spread(long_leg)
    expiration = _coerce_date(short_leg.get("expiration"))
    if entry_premium <= 0.0 or expiration is None:
        return None
    return {
        "entry_date": asof,
        "entry_premium": float(entry_premium),
        "entry_spread": float(entry_spread),
        "underlying_at_entry": float(close),
        "expiration": expiration,
        "structure": strategy,
        "short_strike": float(short_leg.get("strike", 0.0)),
        "long_strike": float(long_leg.get("strike", 0.0)),
        "right": "P" if direction == "put" else "C",
        "legs": 2,
        "last_premium": float(entry_premium),
        "dte_target": dte_target,
    }


def _mark_to_market(
    chains_df: pd.DataFrame | None,
    date: datetime.date,
    open_position: dict[str, Any],
) -> tuple[float, float]:
    """Return ``(current_premium, current_spread)`` for an open position."""

    structure = str(open_position["structure"])
    expiration = open_position["expiration"]

    if structure == "iron_condor":
        sp = _lookup_quote(chains_df, date, expiration, open_position["short_put_strike"], "P")
        lp = _lookup_quote(chains_df, date, expiration, open_position["long_put_strike"], "P")
        sc = _lookup_quote(chains_df, date, expiration, open_position["short_call_strike"], "C")
        lc = _lookup_quote(chains_df, date, expiration, open_position["long_call_strike"], "C")
        if any(q is None for q in (sp, lp, sc, lc)):
            return float(open_position["last_premium"]), 0.0
        assert sp is not None and lp is not None and sc is not None and lc is not None
        current = max(
            0.0,
            (_quote_mid(sp) - _quote_mid(lp)) + (_quote_mid(sc) - _quote_mid(lc)),
        )
        spread = _quote_spread(sp) + _quote_spread(lp) + _quote_spread(sc) + _quote_spread(lc)
        return current, spread

    right = str(open_position.get("right", "C"))
    short_quote = _lookup_quote(chains_df, date, expiration, open_position["short_strike"], right)
    long_quote = _lookup_quote(chains_df, date, expiration, open_position["long_strike"], right)
    if short_quote is None or long_quote is None:
        return float(open_position["last_premium"]), 0.0
    current = max(0.0, _quote_mid(short_quote) - _quote_mid(long_quote))
    spread = _quote_spread(short_quote) + _quote_spread(long_quote)
    return current, spread


__all__ = [
    "BB_LOWER_TOUCH",
    "BB_UPPER_TOUCH",
    "BB_WIDTH_COMPRESSION",
    "DEFAULT_COMMISSION_PER_CONTRACT",
    "DEFAULT_DECAY_BAR_COUNT",
    "DEFAULT_LOWER_BARRIER_PCT",
    "DEFAULT_MAX_HOLD_BARS",
    "DEFAULT_UPPER_BARRIER_PCT",
    "DTE_BANDS",
    "DTE_CREDIT_SPREAD",
    "DTE_IRON_CONDOR",
    "REAL_KERNEL_VERSION",
    "RSI_DEEP_OVERBOUGHT",
    "RSI_DEEP_OVERSOLD",
    "RSI_NEUTRAL_HIGH",
    "RSI_NEUTRAL_LOW",
    "RSI_OVERBOUGHT",
    "RSI_OVERSOLD",
    "SLEEVE_ID",
    "SPREAD_WIDTH",
    "STRATEGY_TOKENS",
    "VWAP_Z_EXTREME",
    "VWAP_Z_REVERSION",
    "classify_bar",
    "run_one_fold",
]
