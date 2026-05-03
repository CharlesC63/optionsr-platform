"""Sleeve I39 -- 39-Minute Intraday real-kernel ``run_one_fold``.

Counterpart to the live scanner module
:mod:`optionsr_hypothesis.sleeves.i39` (the directional/VWAP-fade
scanner used by the recommendation engine). This module owns the
research-side backtest runner that the Modal kernel invokes when
``kernel_mode="real"``; it walks underlying daily bars and executes a
daily-bar proxy of the locked Sleeve I39 (39-Minute Intraday, per
*Sleeve Research Plan v1* Section I39 and the I39 fine-tune ship memo
of 2026-05-01) entry/exit logic against the ThetaData EOD chain
snapshot.

The kernel resolves this module via
``_resolve_sleeve_runner("i39")`` -> ``sleeve_i39.run_one_fold``.

Algorithm
---------
1. Compute ATR(14), a typical-price VWAP proxy (cumulative
   sum(typical*volume) / sum(volume) over the fold), a rolling 20d
   close standard deviation versus the VWAP proxy, and a 3d slope of
   close.
2. Walk day by day. The regime gate consumes the ``regime_filter``
   token (negative_gex / positive_gex / any) -- we proxy GEX state
   from gap and range behaviour because the fixture daily bars do not
   carry intraday flow. The trend gate consumes the ``trend_context``
   token (up / down / flat / any) and applies it to the 3d close
   slope.
3. In a tradable regime, evaluate the variant trigger
   (``orb_bullish``, ``orb_bearish``, ``vwap_fade``,
   ``mid_session_continuation``). Each emits (fires, right) so the
   runner knows whether to open a long call or a long put.
4. On trigger, "open" a position by picking the cheapest matching leg
   from the ``chains`` snapshot in the configured ``delta_band`` /
   ``dte_band``. The position is marked-to-mid daily; bid-ask cost is
   the entry+exit spread.
5. Close on whichever fires first: trailing stop (1.5*ATR), fixed-R
   target (0.75*ATR -- intraday R is tighter than swing R), time stop
   in DTE band, or hard premium-zero.
6. Aggregate trades into the kernel result contract.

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
SLEEVE_ID: Final[str] = "i39"

# Default per-leg commission (matches the modal_runner default and the
# IBKR option commission floor in the sizing docs).
DEFAULT_COMMISSION_PER_CONTRACT: Final[float] = 0.65

# Quarter-Kelly proxy. Intraday trades are sized smaller than swing:
# 0.5 percent of underlying notional per trade per the I39 spec
# Section 2.3.6.
DEFAULT_NOTIONAL_RISK_FRAC: Final[float] = 0.005

TRADING_DAYS_PER_YEAR: Final[int] = 252

# DTE bands. I39 lives in 0/1 DTE land.
DTE_BANDS: Final[dict[str, tuple[int, int]]] = {
    "0": (0, 0),
    "0_1": (0, 1),
    "1": (1, 1),
}

# Delta bands. The runner reads abs(delta) so the same band works for
# both calls and puts.
DELTA_BANDS: Final[dict[str, tuple[float, float]]] = {
    "atm": (0.45, 0.55),
    "slight_otm": (0.30, 0.45),
    "deep_atm": (0.50, 0.65),
}

VARIANT_TOKENS: Final[tuple[str, ...]] = (
    "orb_bullish",
    "orb_bearish",
    "vwap_fade",
    "mid_session_continuation",
)

REGIME_FILTER_TOKENS: Final[tuple[str, ...]] = (
    "negative_gex",
    "positive_gex",
    "any",
)

TREND_CONTEXT_TOKENS: Final[tuple[str, ...]] = ("up", "down", "flat", "any")

# Defensive cap. Intraday trades should not survive 3 trading days.
MAX_HOLD_DAYS: Final[int] = 3

# Trailing-stop ATR multiple for I39 (tighter than swing).
TRAIL_ATR_MULT: Final[float] = 1.5

# Fixed R multiple for I39 (intraday R is smaller).
FIXED_R_MULT: Final[float] = 0.75

# Daily-bar proxy thresholds for the four variant triggers. ATR-scaled
# so the same numbers work across SPY/QQQ price levels.
ORB_GAP_ATR_MULT: Final[float] = 0.25
VWAP_FADE_SIGMA: Final[float] = 1.5
TREND_LOOKBACK: Final[int] = 3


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
    typical = (bars["high"] + bars["low"] + bars["close"]) / 3.0
    if "volume" in bars.columns:
        volume = bars["volume"].astype(float).clip(lower=0.0)
    else:
        volume = pd.Series(1.0, index=bars.index)
    cum_vp = (typical * volume).cumsum()
    cum_vol = volume.cumsum().replace(0.0, np.nan)
    return (cum_vp / cum_vol).fillna(typical)


def _vwap_sigma(bars: pd.DataFrame, vwap: pd.Series, window: int = 20) -> pd.Series:
    typical = (bars["high"] + bars["low"] + bars["close"]) / 3.0
    diff = typical - vwap
    return diff.rolling(window=window, min_periods=2).std(ddof=1).fillna(diff.abs())


def _trend_slope(close: pd.Series, lookback: int = TREND_LOOKBACK) -> pd.Series:
    prev = close.shift(lookback)
    return (close - prev) / prev / float(lookback)


def _regime_filter_pass(token: str, *, gap_pct: float, range_pct: float) -> bool:
    """Apply the regime_filter token using daily-bar proxies for GEX state.

    negative_gex -> wide intraday range with a meaningful gap (chop /
    dealer-short conditions). positive_gex -> tight range, small gap
    (dealer-long suppression). any -> always pass.
    """

    if token == "any":
        return True
    if token == "negative_gex":
        return abs(gap_pct) >= 0.002 or range_pct >= 0.012
    if token == "positive_gex":
        return abs(gap_pct) < 0.002 and range_pct < 0.012
    return False


def _trend_context_pass(token: str, *, slope_3d: float) -> bool:
    if token == "any":
        return True
    if token == "up":
        return slope_3d > 1e-4
    if token == "down":
        return slope_3d < -1e-4
    if token == "flat":
        return abs(slope_3d) <= 1e-4
    return False


def _orb_trigger_fires(
    *, bar: pd.Series, prev_bar: pd.Series | None, atr: float, bullish: bool
) -> bool:
    """Daily-bar proxy of the opening-range-breakout trigger.

    Bullish ORB fires when the open gaps up versus prior close by at
    least ``ORB_GAP_ATR_MULT * ATR`` AND the close finishes above the
    open (range expansion in the direction of the gap). Bearish ORB is
    the symmetric condition.
    """

    if prev_bar is None or atr <= 0.0:
        return False
    o = float(bar["open"])
    c = float(bar["close"])
    prev_c = float(prev_bar["close"])
    gap = o - prev_c
    threshold = ORB_GAP_ATR_MULT * atr
    if bullish:
        return gap >= threshold and c > o
    return gap <= -threshold and c < o


def _vwap_fade_trigger_fires(*, bar: pd.Series, typical: float, sigma: float) -> tuple[bool, str]:
    """Daily-bar proxy of the VWAP fade trigger.

    Returns ``(fires, right)`` where right is "P" when the bar is
    stretched above VWAP (fade short -> long put) and "C" when it is
    stretched below VWAP (fade up -> long call).
    """

    if sigma <= 0.0:
        return False, "C"
    c = float(bar["close"])
    diff = c - typical
    if diff >= VWAP_FADE_SIGMA * sigma:
        return True, "P"
    if diff <= -VWAP_FADE_SIGMA * sigma:
        return True, "C"
    return False, "C"


def _mid_session_trigger_fires(
    *, bar: pd.Series, prev_bar: pd.Series | None, slope_3d: float
) -> tuple[bool, str]:
    """Daily-bar proxy of the mid-session continuation trigger.

    Fires when prior trend matches today's body direction. Returns
    ``(fires, right)`` -- C for bullish continuation, P for bearish.
    """

    if prev_bar is None:
        return False, "C"
    o = float(bar["open"])
    c = float(bar["close"])
    body = c - o
    if slope_3d > 1e-4 and body > 0.0:
        return True, "C"
    if slope_3d < -1e-4 and body < 0.0:
        return True, "P"
    return False, "C"


def _evaluate_variant(
    *,
    variant: str,
    bar: pd.Series,
    prev_bar: pd.Series | None,
    atr: float,
    typical: float,
    sigma: float,
    slope_3d: float,
) -> tuple[bool, str]:
    """Dispatch to the variant-specific trigger. Returns (fires, right)."""

    if variant == "orb_bullish":
        return _orb_trigger_fires(bar=bar, prev_bar=prev_bar, atr=atr, bullish=True), "C"
    if variant == "orb_bearish":
        return _orb_trigger_fires(bar=bar, prev_bar=prev_bar, atr=atr, bullish=False), "P"
    if variant == "vwap_fade":
        return _vwap_fade_trigger_fires(bar=bar, typical=typical, sigma=sigma)
    if variant == "mid_session_continuation":
        return _mid_session_trigger_fires(bar=bar, prev_bar=prev_bar, slope_3d=slope_3d)
    return False, "C"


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
# Param resolution
# ---------------------------------------------------------------------------


def _resolve_dte_band(params: dict[str, Any]) -> tuple[int, int]:
    raw = params.get("dte_band")
    if isinstance(raw, str) and raw in DTE_BANDS:
        return DTE_BANDS[raw]
    if isinstance(raw, tuple | list) and len(raw) == 2:
        return int(raw[0]), int(raw[1])
    return DTE_BANDS["0"]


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
    """Run a Sleeve I39 backtest fold against real bars + EOD chains."""

    if bars is None or bars.empty or "close" not in bars.columns:
        return _empty_result(symbol, sleeve, params, fold)

    df = bars.sort_values("date").reset_index(drop=True).copy()
    df["date"] = df["date"].apply(_coerce_date)
    df = df.dropna(subset=["date"]).reset_index(drop=True)
    if df.empty:
        return _empty_result(symbol, sleeve, params, fold)

    variant = str(params.get("variant", "orb_bullish"))
    regime_filter = str(params.get("regime_filter", "any"))
    trend_context = str(params.get("trend_context", "any"))
    dte_band = _resolve_dte_band(params)
    delta_band = _resolve_delta_band(params)
    notional_risk_frac = float(params.get("notional_risk_frac", DEFAULT_NOTIONAL_RISK_FRAC))
    commission_per_contract = float(
        params.get("commission_per_contract", DEFAULT_COMMISSION_PER_CONTRACT)
    )

    close = df["close"].astype(float)
    high = df["high"].astype(float) if "high" in df.columns else close
    low = df["low"].astype(float) if "low" in df.columns else close

    df["atr14"] = _atr(high, low, close, period=14)
    df["vwap"] = _vwap_proxy(df)
    df["vwap_sigma"] = _vwap_sigma(df, df["vwap"], window=20)
    df["slope_3d"] = _trend_slope(close, lookback=TREND_LOOKBACK).fillna(0.0)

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
                dte_band=dte_band,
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
                    )
                )
                open_position = None
            else:
                open_position["last_premium"] = current_premium
                open_position["highest_close"] = highest_close
                open_position["lowest_close"] = lowest_close
                continue

        if open_position is not None:
            continue

        prev_bar = df.iloc[i - 1] if i > 0 else None
        atr_now = float(bar["atr14"]) if not math.isnan(bar["atr14"]) else 0.0
        slope_3d = float(bar["slope_3d"]) if not math.isnan(bar["slope_3d"]) else 0.0

        if prev_bar is not None:
            prev_close = float(prev_bar["close"])
            gap_pct = (float(bar["open"]) - prev_close) / max(1e-9, prev_close)
        else:
            gap_pct = 0.0
        range_pct = (float(bar["high"]) - float(bar["low"])) / max(1e-9, float(bar["close"]))

        if not _regime_filter_pass(regime_filter, gap_pct=gap_pct, range_pct=range_pct):
            continue
        if not _trend_context_pass(trend_context, slope_3d=slope_3d):
            continue

        typical = _typical_price(bar)
        sigma = float(bar["vwap_sigma"]) if not math.isnan(bar["vwap_sigma"]) else 0.0
        fires, right = _evaluate_variant(
            variant=variant,
            bar=bar,
            prev_bar=prev_bar,
            atr=atr_now,
            typical=typical,
            sigma=sigma,
            slope_3d=slope_3d,
        )
        if not fires:
            continue

        chains_today = _chains_at(chains_df, date)
        if chains_today is None or chains_today.empty:
            logger.warning(
                "sleeve_i39.entry.skip_no_chain",
                extra={
                    "symbol": symbol,
                    "date": date.isoformat(),
                    "fold": fold,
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
                "sleeve_i39.entry.skip_no_match",
                extra={
                    "symbol": symbol,
                    "date": date.isoformat(),
                    "delta_band": delta_band,
                    "dte_band": dte_band,
                    "right": right,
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
        }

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
            )
        )

    return _summarise(trades, symbol=symbol, sleeve=sleeve, params=params, fold=fold)


__all__ = [
    "DEFAULT_COMMISSION_PER_CONTRACT",
    "DEFAULT_NOTIONAL_RISK_FRAC",
    "DELTA_BANDS",
    "DTE_BANDS",
    "REAL_KERNEL_VERSION",
    "REGIME_FILTER_TOKENS",
    "SLEEVE_ID",
    "TREND_CONTEXT_TOKENS",
    "VARIANT_TOKENS",
    "run_one_fold",
]
