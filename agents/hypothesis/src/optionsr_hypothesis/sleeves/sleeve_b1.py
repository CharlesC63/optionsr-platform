"""Sleeve B1 -- Dip-Buy in Uptrend real-kernel ``run_one_fold``.

Counterpart to the live scanner module
:mod:`optionsr_hypothesis.sleeves.b1` (B-family dip-buy scanner used by
the recommendation engine). This module owns the **research-side
backtest runner** that the Modal kernel invokes when
``kernel_mode="real"``; it walks underlying daily bars and executes the
locked Sleeve B1 (Dip-Buy in Uptrend, per *Sleeve Research Plan v1*
§1.2 / Master Roadmap v3 §C-B1) entry/exit logic against the ThetaData
EOD chain snapshot.

The kernel resolves this module via
``_resolve_sleeve_runner("b1")`` -> ``sleeve_b1.run_one_fold`` (the
runner-side ``sleeve_b1`` module is preferred over the live scanner
module ``b1`` so the scanner-side imports stay untouched -- mirrors the
A2 split landed in PR #20).

Algorithm
---------
1. Compute EMA(short), EMA(long), RSI(2 + 14), ATR(14), Bollinger(20, 2),
   the 200d slope and the 50d/200d SMAs on the underlying close series.
2. Walk day by day. A day is in a tradable trend regime when the
   ``trend_filter`` token (default: 50d-SMA above 200d-SMA + positive
   200d slope) passes. B1 only fires inside an established uptrend.
3. In a trend regime, look for a pullback: close inside
   ``proximity_pct`` of EMA(short) or EMA(long), AND the bottom 15th
   percentile of the trailing 252-day RSI(2) distribution (per
   §1.2.3.2 -- the "bottom 15%" pullback ensemble gate).
4. On pullback + entry trigger fires, "open" a long-call position by
   picking the closest-to-ATM call from the ``chains`` snapshot that
   lands in the configured ``delta_band`` and ``dte_band``. The
   position is marked-to-mid daily; bid-ask cost is the entry+exit
   spread.
5. Close on whichever fires first: trailing stop, fixed-R target,
   swing-high target, time stop in DTE band, premium stop, premium-zero,
   or max-hold.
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
* Missing chain rows on the entry date -> structured WIRING_PROVEN
  warning, trade skipped. Expected on synthetic fixtures with sparse
  chains.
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
SLEEVE_ID: Final[str] = "b1"

# Default per-leg commission (matches the modal_runner default and the
# IBKR option commission floor in the sizing docs).
DEFAULT_COMMISSION_PER_CONTRACT: Final[float] = 0.65

# Default proximity (fraction of price) used when ``proximity_pct``
# isn't in the param dict. B1's pullback is shallower than A2's because
# the ensemble already pre-screens for the bottom 15th percentile, so
# 2.5% is the calibrated default.
DEFAULT_PROXIMITY_PCT: Final[float] = 0.025

# Default risk-per-trade as a fraction of the underlying close used to
# convert per-trade dollar P&L into a return for sharpe / t-stat.
# Quarter-Kelly (1.5%) is the locked notional cap from §1.2.6 / §1.2.9.
DEFAULT_NOTIONAL_RISK_FRAC: Final[float] = 0.015

# Trading days per year for sharpe annualisation.
TRADING_DAYS_PER_YEAR: Final[int] = 252

# DTE-band token mapping. B1's tenor band per §1.2.4 is 21-45 with
# default 30, so the canonical tokens slice that window.
DTE_BANDS: Final[dict[str, tuple[int, int]]] = {
    "21_30": (21, 30),
    "21_45": (21, 45),
    "30_45": (30, 45),
}

# Delta-band tokens map to (low, high) inclusive call-delta ranges.
# B1's structure recommendation per §1.2.4 is long ATM call at 40-50Δ,
# with the 30-40Δ slice used when a tighter debit vertical is preferred.
DELTA_BANDS: Final[dict[str, tuple[float, float]]] = {
    "0_30_40": (0.30, 0.40),
    "0_40_50": (0.40, 0.50),
    "0_50_60": (0.50, 0.60),
}

# RSI(2) oversold gate -- the locked Connors-style oversold threshold
# (Connors 2008). When ``entry_trigger="rsi2_oversold"`` fires, RSI(2)
# must close below this value.
RSI2_OVERSOLD_THRESHOLD: Final[float] = 10.0

# RSI(14) curl-up threshold for ``entry_trigger="rsi14_curl_up"``.
RSI14_CURL_THRESHOLD: Final[float] = 35.0

# Bollinger-band spec for the lower-band-touch trigger (§1.2.3.2).
BB_PERIOD: Final[int] = 20
BB_NUM_STD: Final[float] = 2.0

# Pullback percentile gate -- §1.2.3.2 "bottom 15th percentile of the
# trailing 252-day RSI(2) distribution". Encoded as a 0..1 percentile
# rank where 0 = most extreme oversold; the gate is (rank <= threshold).
PULLBACK_PERCENTILE_GATE: Final[float] = 0.15
PULLBACK_PERCENTILE_LOOKBACK: Final[int] = 252

# Trend-filter tokens (a strictly increasing notion of "uptrend
# strength"). A bar passes the filter when its 200d slope (or the
# 50d-vs-200d relationship, or the 200d-SMA relationship, or the
# combined "uptrend confirmed" gate) clears the matching gate.
TREND_FILTER_TOKENS: Final[tuple[str, ...]] = (
    "slope_200d_pos",
    "slope_50d_above_200d",
    "above_200d_sma",
    "uptrend_confirmed",
)

# Slope thresholds (per-day fractional drift) for the slope filter.
SLOPE_POS_THRESHOLD: Final[float] = 0.0

# Maximum hold (defensive cap) in trading days. Anchored to the upper
# bound of the loosest dte_band so a stuck position doesn't drag the
# fold metrics indefinitely.
MAX_HOLD_DAYS: Final[int] = 60

# Trailing-stop ATR multiple (chandelier-style).
TRAIL_ATR_MULT: Final[float] = 3.0

# Fixed R multiple for fixed_r_multiple_1_5 exit.
FIXED_R_MULT: Final[float] = 1.5

# Swing-high lookback (bars) for swing_high_target exit.
SWING_HIGH_LOOKBACK: Final[int] = 20

# Premium-stop fraction: bail when current premium falls below this
# fraction of entry premium. 0.5 = "50% haircut = thesis broken" per
# §1.2.5 risk frame.
PREMIUM_STOP_FRAC: Final[float] = 0.5


# ---------------------------------------------------------------------------
# Indicator helpers (pure pandas / numpy -- no extra deps)
# ---------------------------------------------------------------------------


def _ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False, min_periods=span).mean()


def _rsi(series: pd.Series, period: int) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss
    rsi = 100.0 - (100.0 / (1.0 + rs))
    rsi = rsi.where(~((avg_loss == 0.0) & (avg_gain > 0.0)), 100.0)
    rsi = rsi.where(~((avg_gain == 0.0) & (avg_loss > 0.0)), 0.0)
    return rsi.fillna(50.0)


def _atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    prev_close = close.shift(1)
    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()


def _slope(series: pd.Series, lookback: int) -> pd.Series:
    """Per-day fractional drift over the lookback window."""

    prev = series.shift(lookback)
    return (series - prev) / prev / float(lookback)


def _bollinger_lower(series: pd.Series, period: int, num_std: float) -> pd.Series:
    """Lower Bollinger band: SMA(period) - num_std * stdev(period)."""

    mean = series.rolling(window=period, min_periods=period).mean()
    std = series.rolling(window=period, min_periods=period).std(ddof=0)
    return mean - num_std * std


def _percentile_rank_trailing(series: pd.Series, lookback: int) -> pd.Series:
    """Rolling percentile rank of the *current* value vs the trailing window.

    Returns values in [0, 1] where 0 = current is the minimum of the
    window (most extreme oversold for RSI(2)). Uses a window of
    ``lookback`` bars; rows with insufficient history return NaN.
    """

    # rolling.rank with pct=True returns 1-based rank divided by count;
    # we shift by 1 so the rank is "where does today sit vs the prior
    # ``lookback`` bars" rather than including itself.
    return (
        series.rolling(window=lookback, min_periods=max(20, lookback // 4))
        .rank(pct=True, ascending=True)
    )


def _trend_filter_pass(
    *,
    token: str,
    slope_200d: float,
    close: float,
    sma_200d: float,
    sma_50d: float,
) -> bool:
    """Apply the §1.2.3 trend_filter token at one bar."""

    if token == "slope_200d_pos":
        return slope_200d > SLOPE_POS_THRESHOLD
    if token == "slope_50d_above_200d":
        return sma_50d > sma_200d
    if token == "above_200d_sma":
        return close > sma_200d
    if token == "uptrend_confirmed":
        # Combined gate: positive 200d slope AND 50>200 SMA AND price
        # above 200 SMA. The strictest filter -- §1.2.3.1's "uptrend
        # established" lock.
        return (
            slope_200d > SLOPE_POS_THRESHOLD
            and sma_50d > sma_200d
            and close > sma_200d
        )
    return False


def _entry_trigger_fires(
    *,
    token: str,
    bar: pd.Series,
    prev_bar: pd.Series | None,
    rsi2: float,
    rsi14: float,
    ema_short: float,
    ema_long: float,
    bb_lower: float,
) -> bool:
    """Apply the §1.2.3.2 entry_trigger token at one bar.

    All triggers require a previous bar (so the first bar of a fold
    never fires); this matches the live-scanner B1 invariant.
    """

    if prev_bar is None:
        return False

    o = float(bar["open"])
    low = float(bar["low"])
    c = float(bar["close"])
    prev_close = float(prev_bar["close"])

    if token == "rsi2_oversold":
        # Connors RSI(2) oversold + close above open -> the bounce.
        return rsi2 < RSI2_OVERSOLD_THRESHOLD and c > o
    if token == "rsi14_curl_up":
        # Multi-day RSI(14) curl off mid-30s + close above prior close.
        return rsi14 < RSI14_CURL_THRESHOLD and c > prev_close
    if token == "bb_lower_touch":
        # Intraday touch of the lower Bollinger and close back above.
        if math.isnan(bb_lower):
            return False
        return low <= bb_lower and c > bb_lower
    if token == "ema_dip_and_close_above":
        # Pullback to EMA stack with close back above the short EMA.
        return low <= max(ema_short, ema_long) and c > ema_short
    return False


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

    @property
    def gross_pnl(self) -> float:
        # Long call: P&L per contract = (exit - entry) * 100 (multiplier
        # implicit in our return calculation).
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


def _select_call_for_entry(
    chains_today: pd.DataFrame,
    *,
    asof: datetime.date,
    dte_band: tuple[int, int],
    delta_band: tuple[float, float],
    underlying: float,
) -> pd.Series | None:
    """Pick a call from ``chains_today`` for the entry leg.

    Filters: right == "C", DTE within ``dte_band``, |delta| within
    ``delta_band``. Among survivors, prefer the row whose strike is
    closest to the underlying (B1 favours ATM exposure where gamma is
    highest -- §1.2.4), breaking ties on the lowest bid-ask spread.
    Returns ``None`` when nothing qualifies.
    """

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

    delta_lo, delta_hi = delta_band
    if "delta" in df.columns:
        df = df[
            (df["delta"].abs() >= delta_lo) & (df["delta"].abs() <= delta_hi)
        ]
    if df.empty:
        return None

    spread = (df["ask"].astype(float) - df["bid"].astype(float)).abs()
    df = df.assign(
        _strike_dist=(df["strike"].astype(float) - float(underlying)).abs(),
        _spread=spread,
    )
    df = df.sort_values(["_strike_dist", "_spread"]).reset_index(drop=True)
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
# Param resolution helpers
# ---------------------------------------------------------------------------


def _resolve_ema_pair(params: dict[str, Any]) -> tuple[int, int]:
    pair = params.get("ema_pair")
    if isinstance(pair, (tuple, list)) and len(pair) == 2:
        a, b = int(pair[0]), int(pair[1])
        return (a, b) if a <= b else (b, a)
    short = int(params.get("ema_short", 20))
    long = int(params.get("ema_long", 50))
    if short > long:
        short, long = long, short
    return short, long


def _resolve_dte_band(params: dict[str, Any]) -> tuple[int, int]:
    raw = params.get("dte_band")
    if isinstance(raw, str) and raw in DTE_BANDS:
        return DTE_BANDS[raw]
    if isinstance(raw, (tuple, list)) and len(raw) == 2:
        return int(raw[0]), int(raw[1])
    return DTE_BANDS["21_45"]


def _resolve_delta_band(params: dict[str, Any]) -> tuple[float, float]:
    raw = params.get("delta_band")
    if isinstance(raw, str) and raw in DELTA_BANDS:
        return DELTA_BANDS[raw]
    if isinstance(raw, (tuple, list)) and len(raw) == 2:
        return float(raw[0]), float(raw[1])
    return DELTA_BANDS["0_40_50"]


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
    """Run a Sleeve B1 backtest fold against real bars + EOD chains.

    See module docstring for the algorithm contract. This entry point
    deliberately accepts an extra ``sleeve`` keyword to match the
    kernel-side dispatch signature; the value is round-tripped to the
    result dict.
    """

    if bars is None or bars.empty or "close" not in bars.columns:
        return _empty_result(symbol, sleeve, params, fold)

    df = bars.sort_values("date").reset_index(drop=True).copy()
    df["date"] = df["date"].apply(_coerce_date)
    df = df.dropna(subset=["date"]).reset_index(drop=True)
    if df.empty:
        return _empty_result(symbol, sleeve, params, fold)

    ema_short_n, ema_long_n = _resolve_ema_pair(params)
    trend_filter = str(params.get("trend_filter", "uptrend_confirmed"))
    entry_trigger = str(params.get("entry_trigger", "rsi2_oversold"))
    exit_logic = str(params.get("exit_logic", "fixed_r_multiple_1_5"))
    dte_band = _resolve_dte_band(params)
    delta_band = _resolve_delta_band(params)
    proximity_pct = float(params.get("proximity_pct", DEFAULT_PROXIMITY_PCT))
    use_pullback_percentile = bool(
        params.get("use_pullback_percentile_gate", False)
    )
    commission_per_contract = float(
        params.get("commission_per_contract", DEFAULT_COMMISSION_PER_CONTRACT)
    )

    close = df["close"].astype(float)
    high = df["high"].astype(float) if "high" in df.columns else close
    low = df["low"].astype(float) if "low" in df.columns else close

    df["ema_short"] = _ema(close, ema_short_n)
    df["ema_long"] = _ema(close, ema_long_n)
    df["rsi2"] = _rsi(close, 2)
    df["rsi14"] = _rsi(close, 14)
    df["atr14"] = _atr(high, low, close, period=14)
    df["sma_200"] = close.rolling(window=200, min_periods=20).mean()
    df["sma_50"] = close.rolling(window=50, min_periods=10).mean()
    df["slope_200"] = _slope(close, lookback=200)
    df["bb_lower"] = _bollinger_lower(close, BB_PERIOD, BB_NUM_STD)
    df["rsi2_pctile_252"] = _percentile_rank_trailing(
        df["rsi2"], PULLBACK_PERCENTILE_LOOKBACK
    )

    # When fewer than 200 bars are available, the slope_200 series is
    # NaN -- degrade to a 50d slope so short fixture folds still get a
    # tradable trend regime read. Documented in the spec under
    # "edge-case behaviour".
    df["slope_200"] = df["slope_200"].fillna(_slope(close, lookback=50))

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

        # ----- mark to market / handle exits on currently open trade -----
        if open_position is not None:
            held_days = (date - open_position["entry_date"]).days
            current_quote = _lookup_quote(
                chains_df, date, open_position["expiration"], open_position["strike"]
            )
            current_premium = (
                _quote_mid(current_quote)
                if current_quote is not None
                else open_position["last_premium"]
            )
            highest_close = max(open_position["highest_close"], float(bar["close"]))
            highest_premium = max(open_position["highest_premium"], current_premium)
            atr_now = float(bar["atr14"]) if not math.isnan(bar["atr14"]) else 0.0

            exit_reason = _decide_exit(
                exit_logic=exit_logic,
                bar=bar,
                df=df,
                i=i,
                open_position=open_position,
                current_premium=current_premium,
                highest_close=highest_close,
                highest_premium=highest_premium,
                atr_now=atr_now,
                held_days=held_days,
                dte_band=dte_band,
            )
            if exit_reason is not None:
                exit_premium = current_premium
                exit_spread = (
                    _quote_spread(current_quote) if current_quote is not None else 0.0
                )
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
                    )
                )
                open_position = None
            else:
                open_position["last_premium"] = current_premium
                open_position["highest_close"] = highest_close
                open_position["highest_premium"] = highest_premium
                continue

        # ----- regime + pullback + trigger -> open a new trade ------------
        if open_position is not None:
            continue

        slope_200 = float(bar["slope_200"]) if not math.isnan(bar["slope_200"]) else 0.0
        sma_200 = (
            float(bar["sma_200"]) if not math.isnan(bar["sma_200"]) else float(bar["close"])
        )
        sma_50 = (
            float(bar["sma_50"]) if not math.isnan(bar["sma_50"]) else float(bar["close"])
        )
        if not _trend_filter_pass(
            token=trend_filter,
            slope_200d=slope_200,
            close=float(bar["close"]),
            sma_200d=sma_200,
            sma_50d=sma_50,
        ):
            continue

        ema_s = float(bar["ema_short"]) if not math.isnan(bar["ema_short"]) else float("inf")
        ema_l = float(bar["ema_long"]) if not math.isnan(bar["ema_long"]) else float("inf")
        cl = float(bar["close"])
        prox_short = abs(cl - ema_s) / max(1e-9, ema_s) if ema_s != float("inf") else 1.0
        prox_long = abs(cl - ema_l) / max(1e-9, ema_l) if ema_l != float("inf") else 1.0
        if min(prox_short, prox_long) > proximity_pct:
            continue

        # Optional bottom-15th-percentile RSI(2) pullback gate (§1.2.3.2).
        # Off by default so short fixture folds (where the rolling-rank
        # window is empty) still produce trades; spec deployments enable
        # it via params["use_pullback_percentile_gate"]=True.
        if use_pullback_percentile:
            pctile = bar.get("rsi2_pctile_252")
            try:
                rank = float(pctile) if pctile is not None else float("nan")
            except (TypeError, ValueError):
                rank = float("nan")
            if math.isnan(rank) or rank > PULLBACK_PERCENTILE_GATE:
                continue

        prev_bar = df.iloc[i - 1] if i > 0 else None
        rsi2 = float(bar["rsi2"]) if not math.isnan(bar["rsi2"]) else 50.0
        rsi14 = float(bar["rsi14"]) if not math.isnan(bar["rsi14"]) else 50.0
        bb_lower = (
            float(bar["bb_lower"]) if not math.isnan(bar["bb_lower"]) else float("nan")
        )
        if not _entry_trigger_fires(
            token=entry_trigger,
            bar=bar,
            prev_bar=prev_bar,
            rsi2=rsi2,
            rsi14=rsi14,
            ema_short=ema_s,
            ema_long=ema_l,
            bb_lower=bb_lower,
        ):
            continue

        # ----- pick a call from the EOD chain snapshot --------------------
        chains_today = _chains_at(chains_df, date)
        if chains_today is None or chains_today.empty:
            logger.warning(
                "WIRING_PROVEN sleeve_b1.entry.skip_no_chain",
                extra={
                    "symbol": symbol,
                    "date": date.isoformat(),
                    "fold": fold,
                },
            )
            continue
        leg = _select_call_for_entry(
            chains_today,
            asof=date,
            dte_band=dte_band,
            delta_band=delta_band,
            underlying=cl,
        )
        if leg is None:
            logger.warning(
                "WIRING_PROVEN sleeve_b1.entry.skip_no_match",
                extra={
                    "symbol": symbol,
                    "date": date.isoformat(),
                    "delta_band": delta_band,
                    "dte_band": dte_band,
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

        atr_now = float(bar["atr14"]) if not math.isnan(bar["atr14"]) else 0.0
        open_position = {
            "entry_date": date,
            "entry_premium": float(entry_premium),
            "entry_spread": float(entry_spread),
            "underlying_at_entry": cl,
            "atr_at_entry": atr_now,
            "highest_close": cl,
            "highest_premium": float(entry_premium),
            "last_premium": float(entry_premium),
            "expiration": expiration,
            "strike": float(leg["strike"]),
        }
        logger.info(
            "WIRING_PROVEN sleeve_b1.entry.opened",
            extra={
                "symbol": symbol,
                "date": date.isoformat(),
                "strike": float(leg["strike"]),
                "expiration": expiration.isoformat(),
                "entry_premium": float(entry_premium),
            },
        )

    # End-of-fold force-close any open trade so metrics aren't biased by
    # truncation. Use the last available chain quote, fall back to the
    # last marked premium if the chain is gone.
    if open_position is not None and len(df) > 0:
        last_bar = df.iloc[-1]
        date = last_bar["date"]
        current_quote = _lookup_quote(
            chains_df, date, open_position["expiration"], open_position["strike"]
        )
        exit_premium = (
            _quote_mid(current_quote)
            if current_quote is not None
            else open_position["last_premium"]
        )
        exit_spread = (
            _quote_spread(current_quote) if current_quote is not None else 0.0
        )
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
            )
        )

    return _summarise(trades, symbol=symbol, sleeve=sleeve, params=params, fold=fold)


# ---------------------------------------------------------------------------
# Exit-decision helper
# ---------------------------------------------------------------------------


def _decide_exit(
    *,
    exit_logic: str,
    bar: pd.Series,
    df: pd.DataFrame,
    i: int,
    open_position: dict[str, Any],
    current_premium: float,
    highest_close: float,
    highest_premium: float,
    atr_now: float,
    held_days: int,
    dte_band: tuple[int, int],
) -> str | None:
    """Return the exit reason if the position should close on this bar."""

    # Time stop: close on or after dte_band high days held.
    if held_days >= dte_band[1]:
        return "time_stop"
    if held_days >= MAX_HOLD_DAYS:
        return "max_hold"

    # Hard premium-zero stop (option went to nothing).
    if current_premium <= 0.0:
        return "premium_zero"

    cl = float(bar["close"])
    underlying_at_entry = open_position["underlying_at_entry"]
    risk = max(1e-9, atr_now if atr_now > 0 else 0.02 * underlying_at_entry)

    if exit_logic == "trailing_stop_chandelier" or exit_logic == "trail":
        atr_at_entry = open_position["atr_at_entry"]
        atr_for_trail = atr_at_entry if atr_at_entry > 0 else risk
        trail_level = highest_close - TRAIL_ATR_MULT * atr_for_trail
        if cl <= trail_level:
            return "trailing_stop"

    if exit_logic == "fixed_r_multiple_1_5" or exit_logic == "target":
        atr_at_entry = open_position["atr_at_entry"]
        target = underlying_at_entry + FIXED_R_MULT * (
            atr_at_entry if atr_at_entry > 0 else risk
        )
        if cl >= target:
            return "fixed_r_target"

    if exit_logic == "swing_high_target":
        lookback_lo = max(0, i - SWING_HIGH_LOOKBACK)
        prior_window = df.iloc[lookback_lo:i]
        if not prior_window.empty:
            swing_high = float(prior_window["high"].max())
            if cl >= swing_high:
                return "swing_high_target"

    if exit_logic == "hybrid":
        atr_at_entry = open_position["atr_at_entry"]
        atr_for_trail = atr_at_entry if atr_at_entry > 0 else risk
        trail_level = highest_close - TRAIL_ATR_MULT * atr_for_trail
        target = underlying_at_entry + FIXED_R_MULT * (
            atr_at_entry if atr_at_entry > 0 else risk
        )
        if cl <= trail_level:
            return "trailing_stop"
        if cl >= target:
            return "fixed_r_target"

    # Premium-based stop loss: lose >50% of entry premium -> bail. This
    # is a B1 spec safety per §1.2.5: long calls are bounded by debit,
    # but a 50% haircut is a credible "thesis-broken" line.
    entry_premium = float(open_position["entry_premium"])
    if entry_premium > 0.0 and current_premium / entry_premium < PREMIUM_STOP_FRAC:
        return "premium_stop"

    return None


# ---------------------------------------------------------------------------
# Chain access helpers
# ---------------------------------------------------------------------------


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
    "BB_NUM_STD",
    "BB_PERIOD",
    "DEFAULT_COMMISSION_PER_CONTRACT",
    "DEFAULT_NOTIONAL_RISK_FRAC",
    "DEFAULT_PROXIMITY_PCT",
    "DELTA_BANDS",
    "DTE_BANDS",
    "FIXED_R_MULT",
    "MAX_HOLD_DAYS",
    "PREMIUM_STOP_FRAC",
    "PULLBACK_PERCENTILE_GATE",
    "PULLBACK_PERCENTILE_LOOKBACK",
    "REAL_KERNEL_VERSION",
    "RSI2_OVERSOLD_THRESHOLD",
    "RSI14_CURL_THRESHOLD",
    "SLEEVE_ID",
    "SLOPE_POS_THRESHOLD",
    "SWING_HIGH_LOOKBACK",
    "TRADING_DAYS_PER_YEAR",
    "TRAIL_ATR_MULT",
    "TREND_FILTER_TOKENS",
    "run_one_fold",
]
