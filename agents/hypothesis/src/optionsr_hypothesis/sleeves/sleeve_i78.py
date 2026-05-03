"""Sleeve I78 -- 78-Minute Intraday real-kernel ``run_one_fold``.

Counterpart to the live scanner module
:mod:`optionsr_hypothesis.sleeves.i78` (the gamma-pin / EOD-trend
intraday scanner used by the recommendation engine). This module owns
the research-side backtest runner that the Modal kernel invokes when
``kernel_mode="real"``; it walks underlying daily bars and executes a
daily-bar proxy of the locked Sleeve I78 (78-Minute Intraday, per
*Sleeve Research Plan v1* Section 2.4 and the I78 fine-tune ship memo
of 2026-05-01) entry/exit logic against the ThetaData EOD chain
snapshot.

The kernel resolves this module via
``_resolve_sleeve_runner("i78")`` -> ``sleeve_i78.run_one_fold``.

Algorithm
---------
1. Compute ATR(14), a typical-price VWAP proxy (cumulative
   sum(typical*volume) / sum(volume) over the fold), a rolling 20d
   close standard deviation versus the VWAP proxy, and a per-bar
   close-in-range and session range / ATR multiple proxy. Also derive
   a daily-bar GEX-concentration proxy from the ratio of the day's
   range to a 5-day median range (a stand-in for the live
   ``GEX_top1 / GEX_top2`` ratio that the scanner reads from
   :class:`MarketState.features` -- the real-runner cache does not
   ingest spotgamma yet, so we proxy from price-action concentration).
2. Walk day by day. The variant token (``pin_call_wall``,
   ``pin_put_wall``, ``eod_long``, ``eod_short``, ``auto``) selects
   the sub-mode. ``auto`` lets the runner pick whichever variant fires
   first (Pin tested before EOD per plan §2.4.3 step 1).
3. **Pin sub-mode** (Variant 1 from plan §2.4.3):
   gex_ratio >= ``gex_concentration_min`` (default 2.0) AND a
   confirmed VWAP deviation. Approaching the call wall (price drifting
   above VWAP) -> buy ATM puts. Approaching the put wall (price
   drifting below VWAP) -> buy ATM calls.
4. **EOD trend sub-mode** (Variant 2 from plan §2.4.3): session
   range / ATR(14) >= ``range_atr_min`` (default 1.0) AND
   ``close_in_range`` is decisive (>= ``close_in_range_long`` or
   <= ``close_in_range_short``). Long calls on up-trends, long puts on
   down-trends.
5. On trigger, "open" a position by picking the cheapest matching leg
   from the ``chains`` snapshot in the configured ``delta_band`` /
   ``dte_band``. The position is marked-to-mid daily; bid-ask cost is
   the entry+exit spread.
6. Close on whichever fires first: trailing stop (1.5*ATR), fixed-R
   target (0.6*ATR -- intraday-fast R, tighter than swing), time stop
   in DTE band, hard premium-zero, or a 50% premium haircut.
7. Aggregate trades into the kernel result contract.

Kernel result contract (matched to the synthetic kernel + the real
kernel cost fields landed in PR #19): ``symbol``, ``sleeve``,
``fold_start``, ``fold_end``, ``params`` (json), ``n_trades``,
``sharpe`` (annualised, per-trade returns), ``hit_rate``, ``pnl``
(cumulative on capital allocated), ``max_dd``, ``profit_factor``,
``t_stat`` (one-sample t on per-trade returns), ``bid_ask_cost``,
``commission_cost``, ``total_fees``, ``kernel_version="1.0.0-real"``.

Edge-case behaviour
-------------------
* Empty/short bars -> zero-trade result (NaN sharpe / t_stat).
* Missing chain rows on the entry date -> structured warning, trade
  skipped. This is expected on synthetic fixtures with sparse chains.
* ``n_trades < 2`` -> sharpe / t_stat / profit_factor returned as NaN
  rather than 0.0 so the 8-gate validator's sample_size + t_stat gates
  reject the row cleanly.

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
SLEEVE_ID: Final[str] = "i78"

# Default per-leg commission (matches the modal_runner default and the
# IBKR option commission floor in the sizing docs).
DEFAULT_COMMISSION_PER_CONTRACT: Final[float] = 0.65

# Quarter-Kelly proxy. Intraday-78 trades are sized at 0.5% of underlying
# notional per trade per the plan §2.4.4 sizing rule.
DEFAULT_NOTIONAL_RISK_FRAC: Final[float] = 0.005

TRADING_DAYS_PER_YEAR: Final[int] = 252

# DTE bands. I78 lives in 0DTE (Pin) / 1DTE (EOD) land per plan §2.4.4.
DTE_BANDS: Final[dict[str, tuple[int, int]]] = {
    "0": (0, 0),
    "0_1": (0, 1),
    "1": (1, 1),
}

# Delta bands. The runner reads abs(delta) so the same band works for
# both calls and puts. ATM is the canonical I78 leg per plan §2.4.4.
DELTA_BANDS: Final[dict[str, tuple[float, float]]] = {
    "atm": (0.45, 0.55),
    "slight_otm": (0.30, 0.45),
    "deep_atm": (0.50, 0.65),
}

VARIANT_TOKENS: Final[tuple[str, ...]] = (
    "pin_call_wall",
    "pin_put_wall",
    "eod_long",
    "eod_short",
    "auto",
)

# Pin gating thresholds (plan §2.4.3 / §2.4.5).
DEFAULT_GEX_CONCENTRATION_MIN: Final[float] = 2.0
DEFAULT_VWAP_DEV_MIN: Final[float] = 0.5  # in sigma units
DEFAULT_BORDERLINE_GEX_MIN: Final[float] = 1.5

# EOD gating thresholds (plan §2.4.3 step 4).
DEFAULT_RANGE_ATR_MIN: Final[float] = 1.0
DEFAULT_CLOSE_IN_RANGE_LONG: Final[float] = 0.7
DEFAULT_CLOSE_IN_RANGE_SHORT: Final[float] = 0.3

# Pin-score weights from plan §2.4.3 I78-Pin formula.
PIN_GEX_WEIGHT: Final[float] = 0.6
PIN_VWAP_WEIGHT: Final[float] = 0.4

# Defensive cap. I78 trades do not survive 3 trading days.
MAX_HOLD_DAYS: Final[int] = 3

# Trailing-stop ATR multiple for I78 (matches I39).
TRAIL_ATR_MULT: Final[float] = 1.5

# Fixed R multiple for I78. Tighter than I39 because intraday-78 R
# is calibrated against the second 78-min bar, not the first.
FIXED_R_MULT: Final[float] = 0.6


# ---------------------------------------------------------------------------
# Indicator helpers
# ---------------------------------------------------------------------------


def _atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    prev_close = close.shift(1)
    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()


def _typical_price(bar: pd.Series) -> float:
    return (float(bar["high"]) + float(bar["low"]) + float(bar["close"])) / 3.0


def _vwap_proxy(bars: pd.DataFrame) -> pd.Series:
    high = bars["high"] if "high" in bars.columns else bars["close"]
    low = bars["low"] if "low" in bars.columns else bars["close"]
    typical = (high + low + bars["close"]) / 3.0
    if "volume" in bars.columns:
        volume = bars["volume"].astype(float).clip(lower=0.0)
    else:
        volume = pd.Series(1.0, index=bars.index)
    cum_vp = (typical * volume).cumsum()
    cum_vol = volume.cumsum().replace(0.0, np.nan)
    return (cum_vp / cum_vol).fillna(typical)


def _vwap_sigma(bars: pd.DataFrame, vwap: pd.Series, window: int = 20) -> pd.Series:
    high = bars["high"] if "high" in bars.columns else bars["close"]
    low = bars["low"] if "low" in bars.columns else bars["close"]
    typical = (high + low + bars["close"]) / 3.0
    diff = typical - vwap
    return diff.rolling(window=window, min_periods=2).std(ddof=1).fillna(diff.abs())


def _close_in_range(bar: pd.Series) -> float:
    """Return ``(close - low) / (high - low)`` clamped to [0, 1].

    Proxies the live scanner's ``close_in_range`` feature.
    """

    high = float(bar["high"])
    low = float(bar["low"])
    close = float(bar["close"])
    span = high - low
    if span <= 0.0:
        return 0.5
    return float(min(1.0, max(0.0, (close - low) / span)))


def _session_range_atr_multiple(bar: pd.Series, atr: float) -> float:
    """Day's range / ATR(14). Plan §2.4.3 Step 4 EOD gate input."""

    if atr <= 0.0:
        return 0.0
    span = float(bar["high"]) - float(bar["low"])
    if span <= 0.0:
        return 0.0
    return span / atr


def _gex_concentration_proxy(bars: pd.DataFrame, idx: int, *, window: int = 5) -> float:
    """Proxy ``GEX_top1 / GEX_top2`` from price-action concentration.

    The live scanner reads ``gex_concentration_ratio`` from
    :class:`MarketState.features`, which is sourced from spotgamma.
    The real-runner ThetaData cache does not carry that feed yet, so we
    proxy from the ratio of *today's* range to the 5-day median range.
    A wide-range day relative to its neighbours indicates concentrated
    dealer-flow exposure (range expansion = wall break or wall-defence
    failure), which is the state the live gate is designed to catch.

    Returns 1.0 (neutral) when there are not enough bars to compute the
    median or when today's range is non-positive.
    """

    if idx <= 0 or bars.empty:
        return 1.0
    bar = bars.iloc[idx]
    span = float(bar["high"]) - float(bar["low"])
    if span <= 0.0:
        return 1.0
    start = max(0, idx - window)
    history = bars.iloc[start:idx]
    if history.empty:
        return 1.0
    spans = (history["high"].astype(float) - history["low"].astype(float)).clip(lower=1e-9)
    median = float(spans.median())
    if median <= 0.0:
        return 1.0
    return span / median


def _pin_score(gex_ratio: float, vwap_dev_sigma: float) -> float:
    """I78-Pin ensemble score per plan §2.4.3."""

    return PIN_GEX_WEIGHT * gex_ratio + PIN_VWAP_WEIGHT * abs(vwap_dev_sigma)


def _vwap_dev_sigma(bar: pd.Series, vwap: float, sigma: float) -> float:
    """Return the per-bar VWAP deviation in sigma units."""

    if sigma <= 0.0:
        return 0.0
    typical = _typical_price(bar)
    return (typical - vwap) / sigma


def _pin_target_for(vwap_dev_sigma: float) -> str:
    """call_wall when VWAP-dev > 0 (price above VWAP), else put_wall."""

    return "call_wall" if vwap_dev_sigma > 0.0 else "put_wall"


def _pin_trigger_fires(
    *,
    gex_ratio: float,
    vwap_dev_sigma: float,
    gex_min: float,
    vwap_min: float,
    target: str,
) -> tuple[bool, str]:
    """Daily-bar proxy of the I78 Pin trigger.

    Returns ``(fires, right)`` where right is "P" when approaching the
    call wall (fade up -> long put) and "C" when approaching the put
    wall (fade down -> long call).
    """

    if gex_ratio < gex_min:
        return False, "C"
    if abs(vwap_dev_sigma) < vwap_min:
        return False, "C"
    if target == "call_wall":
        # Price stretched above VWAP confirms the call-wall bias.
        if vwap_dev_sigma <= 0.0:
            return False, "C"
        return True, "P"
    # target == put_wall: price stretched below VWAP confirms put-wall bias.
    if vwap_dev_sigma >= 0.0:
        return False, "C"
    return True, "C"


def _eod_trigger_fires(
    *,
    bar: pd.Series,
    atr: float,
    range_atr_min: float,
    long_thr: float,
    short_thr: float,
    direction_token: str,
) -> tuple[bool, str]:
    """Daily-bar proxy of the I78 EOD-trend trigger.

    Returns ``(fires, right)`` -- C for up-trend, P for down-trend. The
    ``direction_token`` (``"up"`` / ``"down"`` / ``"any"``) lets the
    caller force a specific side; the underlying gate still requires
    range>=ATR and a decisive close.
    """

    rng_mult = _session_range_atr_multiple(bar, atr)
    if rng_mult < range_atr_min:
        return False, "C"
    cir = _close_in_range(bar)
    is_up = cir >= long_thr
    is_down = cir <= short_thr
    if not is_up and not is_down:
        return False, "C"
    if direction_token == "up":
        return (is_up, "C") if is_up else (False, "C")
    if direction_token == "down":
        return (is_down, "P") if is_down else (False, "P")
    return (True, "C") if is_up else (True, "P")


def _evaluate_variant(
    *,
    variant: str,
    bar: pd.Series,
    atr: float,
    vwap: float,
    sigma: float,
    gex_ratio: float,
    gex_min: float,
    vwap_min: float,
    range_atr_min: float,
    long_thr: float,
    short_thr: float,
) -> tuple[bool, str, str]:
    """Dispatch to the variant-specific trigger.

    Returns ``(fires, right, sub_mode)`` where sub_mode is "pin" or
    "eod" so the caller can route DTE selection (0DTE for pin, 1DTE
    for EOD per plan §2.4.4).
    """

    vwap_dev = _vwap_dev_sigma(bar, vwap, sigma)
    if variant == "pin_call_wall":
        fires, right = _pin_trigger_fires(
            gex_ratio=gex_ratio,
            vwap_dev_sigma=vwap_dev,
            gex_min=gex_min,
            vwap_min=vwap_min,
            target="call_wall",
        )
        return fires, right, "pin"
    if variant == "pin_put_wall":
        fires, right = _pin_trigger_fires(
            gex_ratio=gex_ratio,
            vwap_dev_sigma=vwap_dev,
            gex_min=gex_min,
            vwap_min=vwap_min,
            target="put_wall",
        )
        return fires, right, "pin"
    if variant == "eod_long":
        fires, right = _eod_trigger_fires(
            bar=bar,
            atr=atr,
            range_atr_min=range_atr_min,
            long_thr=long_thr,
            short_thr=short_thr,
            direction_token="up",
        )
        return fires, right, "eod"
    if variant == "eod_short":
        fires, right = _eod_trigger_fires(
            bar=bar,
            atr=atr,
            range_atr_min=range_atr_min,
            long_thr=long_thr,
            short_thr=short_thr,
            direction_token="down",
        )
        return fires, right, "eod"
    if variant == "auto":
        # Pin first per plan §2.4.3 step 1; fall back to EOD.
        target = _pin_target_for(vwap_dev)
        fires, right = _pin_trigger_fires(
            gex_ratio=gex_ratio,
            vwap_dev_sigma=vwap_dev,
            gex_min=gex_min,
            vwap_min=vwap_min,
            target=target,
        )
        if fires:
            return True, right, "pin"
        fires, right = _eod_trigger_fires(
            bar=bar,
            atr=atr,
            range_atr_min=range_atr_min,
            long_thr=long_thr,
            short_thr=short_thr,
            direction_token="any",
        )
        return fires, right, "eod"
    return False, "C", "pin"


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
    exit_reason: str
    right: str
    sub_mode: str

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


# ---------------------------------------------------------------------------
# Chain helpers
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


def _select_leg_for_entry(
    chains_today: pd.DataFrame,
    *,
    asof: datetime.date,
    dte_band: tuple[int, int],
    delta_band: tuple[float, float],
    right: str,
) -> pd.Series | None:
    """Pick a call or put from ``chains_today`` for the entry leg."""

    if chains_today.empty:
        return None
    df = chains_today
    if "right" in df.columns:
        df = df[df["right"].astype(str).str.upper() == right.upper()]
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

    if "delta" not in df.columns:
        return None
    delta_lo, delta_hi = delta_band
    df = df[(df["delta"].abs() >= delta_lo) & (df["delta"].abs() <= delta_hi)]
    if df.empty:
        return None

    centre = 0.5 * (delta_lo + delta_hi)
    spread = (df["ask"].astype(float) - df["bid"].astype(float)).abs()
    df = df.assign(
        _delta_dist=(df["delta"].abs() - centre).abs(),
        _spread=spread,
    )
    df = df.sort_values(["_delta_dist", "_spread"]).reset_index(drop=True)
    return df.iloc[0]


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


def _lookup_quote(
    chains_df: pd.DataFrame | None,
    date: datetime.date,
    expiration: datetime.date,
    strike: float,
    *,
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
        row = today.loc[idx]
        if isinstance(row, pd.DataFrame):
            row = row.iloc[0]
        return row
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
# Param resolution
# ---------------------------------------------------------------------------


def _resolve_dte_band(params: dict[str, Any], *, sub_mode: str = "pin") -> tuple[int, int]:
    raw = params.get("dte_band")
    if isinstance(raw, str) and raw in DTE_BANDS:
        return DTE_BANDS[raw]
    if isinstance(raw, tuple | list) and len(raw) == 2:
        return int(raw[0]), int(raw[1])
    # Pin -> 0DTE, EOD -> 1DTE per plan §2.4.4.
    return DTE_BANDS["1"] if sub_mode == "eod" else DTE_BANDS["0"]


def _resolve_delta_band(params: dict[str, Any]) -> tuple[float, float]:
    raw = params.get("delta_band")
    if isinstance(raw, str) and raw in DELTA_BANDS:
        return DELTA_BANDS[raw]
    if isinstance(raw, tuple | list) and len(raw) == 2:
        return float(raw[0]), float(raw[1])
    return DELTA_BANDS["atm"]


# ---------------------------------------------------------------------------
# Exit decision
# ---------------------------------------------------------------------------


def _decide_exit(
    *,
    bar: pd.Series,
    open_position: dict[str, Any],
    current_premium: float,
    highest_close: float,
    lowest_close: float,
    atr_now: float,
    held_days: int,
    dte_band: tuple[int, int],
) -> str | None:
    """Return the exit reason if the position should close on this bar."""

    if held_days >= dte_band[1] + 1:
        return "time_stop"
    if held_days >= MAX_HOLD_DAYS:
        return "max_hold"
    if current_premium <= 0.0:
        return "premium_zero"

    cl = float(bar["close"])
    underlying_at_entry = open_position["underlying_at_entry"]
    risk = max(1e-9, atr_now if atr_now > 0 else 0.02 * underlying_at_entry)
    atr_at_entry = open_position["atr_at_entry"]
    risk_for_target = atr_at_entry if atr_at_entry > 0 else risk

    right = open_position["right"]
    if right == "C":
        target = underlying_at_entry + FIXED_R_MULT * risk_for_target
        trail_level = highest_close - TRAIL_ATR_MULT * risk_for_target
        if cl >= target:
            return "fixed_r_target"
        if cl <= trail_level:
            return "trailing_stop"
    else:
        target = underlying_at_entry - FIXED_R_MULT * risk_for_target
        trail_level = lowest_close + TRAIL_ATR_MULT * risk_for_target
        if cl <= target:
            return "fixed_r_target"
        if cl >= trail_level:
            return "trailing_stop"

    entry_premium = float(open_position["entry_premium"])
    if entry_premium > 0.0 and current_premium / entry_premium < 0.5:
        return "premium_stop"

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
    """Run a Sleeve I78 backtest fold against real bars + EOD chains."""

    if bars is None or bars.empty or "close" not in bars.columns:
        return _empty_result(symbol, sleeve, params, fold)

    df = bars.sort_values("date").reset_index(drop=True).copy()
    df["date"] = df["date"].apply(_coerce_date)
    df = df.dropna(subset=["date"]).reset_index(drop=True)
    if df.empty:
        return _empty_result(symbol, sleeve, params, fold)

    variant = str(params.get("variant", "auto"))
    delta_band = _resolve_delta_band(params)
    notional_risk_frac = float(params.get("notional_risk_frac", DEFAULT_NOTIONAL_RISK_FRAC))
    commission_per_contract = float(
        params.get("commission_per_contract", DEFAULT_COMMISSION_PER_CONTRACT)
    )

    gex_min = float(params.get("gex_concentration_min", DEFAULT_GEX_CONCENTRATION_MIN))
    vwap_min = float(params.get("vwap_dev_min", DEFAULT_VWAP_DEV_MIN))
    range_atr_min = float(params.get("range_atr_min", DEFAULT_RANGE_ATR_MIN))
    long_thr = float(params.get("close_in_range_long", DEFAULT_CLOSE_IN_RANGE_LONG))
    short_thr = float(params.get("close_in_range_short", DEFAULT_CLOSE_IN_RANGE_SHORT))

    close = df["close"].astype(float)
    if "high" not in df.columns:
        df["high"] = close
    if "low" not in df.columns:
        df["low"] = close
    high = df["high"].astype(float)
    low = df["low"].astype(float)

    df["atr14"] = _atr(high, low, close, period=14)
    df["vwap"] = _vwap_proxy(df)
    df["vwap_sigma"] = _vwap_sigma(df, df["vwap"], window=20)

    chains_df = chains.copy() if (chains is not None and not chains.empty) else None
    if chains_df is not None and "asof_date" in chains_df.columns:
        chains_df["asof_date"] = chains_df["asof_date"].apply(_coerce_date)

    open_position: dict[str, Any] | None = None
    trades: list[_Trade] = []

    for i in range(len(df)):
        bar = df.iloc[i]
        date = bar["date"]
        if date is None:
            continue

        if open_position is not None:
            held_days = (date - open_position["entry_date"]).days
            current_quote = _lookup_quote(
                chains_df,
                date,
                open_position["expiration"],
                open_position["strike"],
                right=open_position["right"],
            )
            current_premium = (
                _quote_mid(current_quote)
                if current_quote is not None
                else open_position["last_premium"]
            )
            highest_close = max(open_position["highest_close"], float(bar["close"]))
            lowest_close = min(open_position["lowest_close"], float(bar["close"]))
            atr_now = float(bar["atr14"]) if not math.isnan(bar["atr14"]) else 0.0

            exit_reason = _decide_exit(
                bar=bar,
                open_position=open_position,
                current_premium=current_premium,
                highest_close=highest_close,
                lowest_close=lowest_close,
                atr_now=atr_now,
                held_days=held_days,
                dte_band=open_position["dte_band"],
            )
            if exit_reason is not None:
                exit_premium = current_premium
                exit_spread = _quote_spread(current_quote) if current_quote is not None else 0.0
                trades.append(
                    _Trade(
                        entry_date=open_position["entry_date"],
                        exit_date=date,
                        entry_premium=open_position["entry_premium"],
                        exit_premium=exit_premium,
                        bid_ask_cost=open_position["entry_spread"] + exit_spread,
                        commission_cost=2.0 * commission_per_contract,
                        underlying_at_entry=open_position["underlying_at_entry"],
                        exit_reason=exit_reason,
                        right=open_position["right"],
                        sub_mode=open_position["sub_mode"],
                    )
                )
                logger.info(
                    "sleeve_i78.exit",
                    extra={
                        "symbol": symbol,
                        "date": date.isoformat(),
                        "exit_reason": exit_reason,
                        "sub_mode": open_position["sub_mode"],
                        "right": open_position["right"],
                    },
                )
                open_position = None
            else:
                open_position["last_premium"] = current_premium
                open_position["highest_close"] = highest_close
                open_position["lowest_close"] = lowest_close
                continue

        if open_position is not None:
            continue

        atr_now = float(bar["atr14"]) if not math.isnan(bar["atr14"]) else 0.0
        vwap_now = float(bar["vwap"]) if not math.isnan(bar["vwap"]) else _typical_price(bar)
        sigma = float(bar["vwap_sigma"]) if not math.isnan(bar["vwap_sigma"]) else 0.0
        gex_ratio = _gex_concentration_proxy(df, i, window=5)

        fires, right, sub_mode = _evaluate_variant(
            variant=variant,
            bar=bar,
            atr=atr_now,
            vwap=vwap_now,
            sigma=sigma,
            gex_ratio=gex_ratio,
            gex_min=gex_min,
            vwap_min=vwap_min,
            range_atr_min=range_atr_min,
            long_thr=long_thr,
            short_thr=short_thr,
        )
        if not fires:
            continue

        dte_band = _resolve_dte_band(params, sub_mode=sub_mode)

        chains_today = _chains_at(chains_df, date)
        if chains_today is None or chains_today.empty:
            logger.warning(
                "sleeve_i78.entry.skip_no_chain",
                extra={
                    "symbol": symbol,
                    "date": date.isoformat(),
                    "fold": fold,
                    "sub_mode": sub_mode,
                },
            )
            continue
        leg = _select_leg_for_entry(
            chains_today,
            asof=date,
            dte_band=dte_band,
            delta_band=delta_band,
            right=right,
        )
        if leg is None:
            logger.warning(
                "sleeve_i78.entry.skip_no_match",
                extra={
                    "symbol": symbol,
                    "date": date.isoformat(),
                    "delta_band": delta_band,
                    "dte_band": dte_band,
                    "right": right,
                    "sub_mode": sub_mode,
                },
            )
            continue

        entry_premium = _quote_mid(leg)
        if entry_premium <= 0.0:
            continue
        entry_spread = _quote_spread(leg)
        expiration = _coerce_date(leg.get("expiration"))
        if expiration is None:
            continue

        cl = float(bar["close"])
        risk_dollars = max(1e-9, notional_risk_frac * cl)
        open_position = {
            "entry_date": date,
            "entry_premium": float(entry_premium),
            "entry_spread": float(entry_spread),
            "underlying_at_entry": cl,
            "atr_at_entry": atr_now,
            "risk_dollars": risk_dollars,
            "highest_close": cl,
            "lowest_close": cl,
            "last_premium": float(entry_premium),
            "expiration": expiration,
            "strike": float(leg["strike"]),
            "right": right,
            "sub_mode": sub_mode,
            "dte_band": dte_band,
        }
        logger.info(
            "sleeve_i78.entry",
            extra={
                "symbol": symbol,
                "date": date.isoformat(),
                "right": right,
                "sub_mode": sub_mode,
                "strike": float(leg["strike"]),
                "expiration": expiration.isoformat(),
                "entry_premium": float(entry_premium),
            },
        )

    if open_position is not None and len(df) > 0:
        last_bar = df.iloc[-1]
        date = last_bar["date"]
        current_quote = _lookup_quote(
            chains_df,
            date,
            open_position["expiration"],
            open_position["strike"],
            right=open_position["right"],
        )
        exit_premium = (
            _quote_mid(current_quote)
            if current_quote is not None
            else open_position["last_premium"]
        )
        exit_spread = _quote_spread(current_quote) if current_quote is not None else 0.0
        trades.append(
            _Trade(
                entry_date=open_position["entry_date"],
                exit_date=date,
                entry_premium=open_position["entry_premium"],
                exit_premium=exit_premium,
                bid_ask_cost=open_position["entry_spread"] + exit_spread,
                commission_cost=2.0 * commission_per_contract,
                underlying_at_entry=open_position["underlying_at_entry"],
                exit_reason="end_of_fold",
                right=open_position["right"],
                sub_mode=open_position["sub_mode"],
            )
        )
        logger.info(
            "sleeve_i78.exit",
            extra={
                "symbol": symbol,
                "date": date.isoformat() if date is not None else None,
                "exit_reason": "end_of_fold",
                "sub_mode": open_position["sub_mode"],
                "right": open_position["right"],
            },
        )

    return _summarise(trades, symbol=symbol, sleeve=sleeve, params=params, fold=fold)


__all__ = [
    "DEFAULT_BORDERLINE_GEX_MIN",
    "DEFAULT_CLOSE_IN_RANGE_LONG",
    "DEFAULT_CLOSE_IN_RANGE_SHORT",
    "DEFAULT_COMMISSION_PER_CONTRACT",
    "DEFAULT_GEX_CONCENTRATION_MIN",
    "DEFAULT_NOTIONAL_RISK_FRAC",
    "DEFAULT_RANGE_ATR_MIN",
    "DEFAULT_VWAP_DEV_MIN",
    "DELTA_BANDS",
    "DTE_BANDS",
    "PIN_GEX_WEIGHT",
    "PIN_VWAP_WEIGHT",
    "REAL_KERNEL_VERSION",
    "SLEEVE_ID",
    "VARIANT_TOKENS",
    "run_one_fold",
]
