"""ThetaData option chains pull (per-ticker, per-day).

This module is misnamed for historical reasons — it is the per-day daily
panel pull, not strictly intraday. A rename to ``thetadata_daily`` is
queued for the cleanup PR; until then the module name is kept stable so
the orchestrator import path does not churn.

The v3 strategy after the LOCK-38 pivot:

  - **Primary path (default).** Use ``/v3/option/history/greeks/eod`` for
    daily panels. One request per (ticker, expiration) returns every
    strike × every day in the window with the full greeks panel + OHLCV
    + NBBO size/exchange/condition. Curl-proven 1.2s/day single-day or
    8.9s/5-days bulk for liquid front-month chains.
  - **Optional intraday path.** When the operator passes
    ``include_intraday=True`` (or sets
    :data:`USE_GREEKS_ALL_FOR_INTRADAY` to ``True`` for global override),
    the per-day intraday minute panel is fetched via
    ``/v3/option/history/greeks/all`` at ``interval=1m``. This is gated
    to :data:`INTRADAY_SYMBOLS` (top-5 liquid names) because greeks/all
    server time runs 50-100s/call for liquid chains and the request
    volume balloons accordingly (LOCK-35, LOCK-37).

Strike-filter params are deliberately **never** sent on greeks/all —
curl-proved the v3 server hangs with a 0-byte response when any of
``start_strike`` / ``end_strike`` / ``strike_low`` / ``strike_high`` is
set. Filtering happens after the fetch in :func:`_apply_strike_window`.

Output: ``chains_intraday/{ticker}/{YYYY-MM-DD}.parquet`` (one file per
day) with snappy compression and a flat schema.
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from ._calendar import is_trading_day
from ._logging import get_logger
from .config import (
    INTRADAY_MAX_DTE_DAYS,
    INTRADAY_STRIKE_WINDOW_PCT,
    Paths,
)
from .thetadata_client import ThetaDataClient

log = get_logger(__name__)


# Module-level toggle. When False (default), the per-day panel is fetched
# via the fast ``greeks/eod`` endpoint regardless of the caller's
# ``include_intraday`` flag. Flip to True to force the slow intraday
# minute panel everywhere — useful for ad-hoc 0DTE / microstructure
# probes only. Production backfill leaves this off (LOCK-38).
USE_GREEKS_ALL_FOR_INTRADAY: bool = False

# Top-5 liquid symbols that are eligible for the slow intraday minute
# panel. Defined locally (rather than re-exporting :data:`TOP_5_INTRADAY`)
# so the gate is explicit at the call site and doesn't silently drift if
# the universe definition is reordered.
INTRADAY_SYMBOLS: tuple[str, ...] = ("SPY", "QQQ", "IWM", "AAPL", "NVDA")


_OUTPUT_COLS = [
    "timestamp", "ticker", "expiration", "strike", "right",
    "bid", "ask", "bid_size", "ask_size", "last", "volume",
]

# Columns emitted by the daily-panel (greeks/eod) path. Strictly richer
# than the intraday path: OHLCV + NBBO size/exchange/condition + the full
# greeks panel are all surfaced.
_DAILY_OUTPUT_COLS = [
    "date", "ticker", "expiration", "strike", "right",
    "open", "high", "low", "close", "volume",
    "bid", "ask", "bid_size", "ask_size",
    "delta", "gamma", "theta", "vega", "rho", "iv",
]

_INTRADAY_GREEKS_INTERVAL = "1m"


def pull_ticker_day(
    ticker: str,
    d: date,
    *,
    client: ThetaDataClient,
    paths: Paths,
    include_intraday: bool = False,
) -> int:
    """Pull the daily option chain panel for ``ticker`` on ``d``.

    Returns the number of rows written.

    By default uses the fast ``greeks/eod`` path (1.2s/day, full chain in
    one request, schema strictly richer than ``greeks/all``). When
    ``include_intraday=True`` and ``ticker`` is in
    :data:`INTRADAY_SYMBOLS`, additionally fetches the minute-bar panel
    via ``greeks/all`` and writes the intraday parquet next to the daily
    one. The module-level :data:`USE_GREEKS_ALL_FOR_INTRADAY` toggle can
    force the intraday path globally for ad-hoc probes.
    """
    if not is_trading_day(d):
        return 0

    underlying = client.stock_eod(ticker, d, d)
    if underlying.empty:
        return 0
    u_close = float(underlying.iloc[0].get("close") or 0.0)
    if u_close <= 0:
        return 0

    expirations = [
        e for e in client.list_expirations(ticker)
        if e >= d and (e - d).days <= INTRADAY_MAX_DTE_DAYS
    ]

    lo = u_close * (1 - INTRADAY_STRIKE_WINDOW_PCT)
    hi = u_close * (1 + INTRADAY_STRIKE_WINDOW_PCT)

    # ----- Primary path: greeks/eod (fast, full chain, richer schema) -----
    daily_rows: list[pd.DataFrame] = []
    for exp in expirations:
        frame = _pull_chain_eod(client, ticker, exp, d, lo, hi)
        if frame is not None and not frame.empty:
            daily_rows.append(frame)

    rows_written = 0
    if daily_rows:
        daily = pd.concat(daily_rows, ignore_index=True).reindex(columns=_DAILY_OUTPUT_COLS)
        daily_path = paths.theta_chains_intraday / ticker / f"{d.isoformat()}.daily.parquet"
        rows_written += _atomic_write_parquet(daily, daily_path)

    # ----- Optional intraday path: greeks/all minute panel, top-5 only -----
    want_intraday = include_intraday or USE_GREEKS_ALL_FOR_INTRADAY
    if want_intraday and ticker in INTRADAY_SYMBOLS:
        intraday_path = paths.theta_chains_intraday / ticker / f"{d.isoformat()}.parquet"
        if not intraday_path.exists():
            intraday_rows: list[pd.DataFrame] = []
            for exp in expirations:
                frame = _pull_chain_minute(client, ticker, exp, d, lo, hi)
                if frame is not None and not frame.empty:
                    intraday_rows.append(frame)
            if intraday_rows:
                intraday = pd.concat(intraday_rows, ignore_index=True).reindex(
                    columns=_OUTPUT_COLS
                )
                rows_written += _atomic_write_parquet(intraday, intraday_path)
    elif want_intraday:
        log.info(
            "skip non-INTRADAY_SYMBOLS ticker for intraday",
            extra={"ctx": {"ticker": ticker, "date": d.isoformat()}},
        )

    return rows_written


def _atomic_write_parquet(df: pd.DataFrame, path) -> int:
    """Write ``df`` to ``path`` atomically (tmp file + rename). Returns row count."""
    if df.empty:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    df.to_parquet(tmp, compression="snappy", index=False)
    tmp.replace(path)
    return len(df)


def _pull_chain_eod(
    client: ThetaDataClient,
    ticker: str,
    exp: date,
    d: date,
    lo: float,
    hi: float,
) -> pd.DataFrame | None:
    """Pull one (expiration) daily panel via ``greeks/eod`` for the single day ``d``.

    The wrapper passes ``start_date=end_date=d``; greeks/eod returns the
    full chain (every strike × both rights) for that day. We then filter
    to the strike window and project to :data:`_DAILY_OUTPUT_COLS`.
    """
    try:
        panel = client.option_greeks_eod(
            symbol=ticker,
            expiration=exp,
            start_date=d,
            end_date=d,
        )
    except Exception as e:  # noqa: BLE001
        log.debug(
            "greeks_eod skipped",
            extra={
                "ctx": {
                    "ticker": ticker,
                    "exp": exp.isoformat(),
                    "date": d.isoformat(),
                    "err": repr(e),
                }
            },
        )
        return None

    if panel.empty or "strike" not in panel.columns or "right" not in panel.columns:
        return None

    df = _apply_strike_window(panel, lo, hi)
    if df is None or df.empty:
        return None

    out = pd.DataFrame(
        {
            "date": d,
            "ticker": ticker,
            "expiration": exp,
            "strike": df["strike_f"].astype(float).values,
            "right": df["right"].astype(str).str.upper().values,
            "open": pd.to_numeric(df.get("open"), errors="coerce").values
                if "open" in df.columns else None,
            "high": pd.to_numeric(df.get("high"), errors="coerce").values
                if "high" in df.columns else None,
            "low": pd.to_numeric(df.get("low"), errors="coerce").values
                if "low" in df.columns else None,
            "close": pd.to_numeric(df.get("close"), errors="coerce").values
                if "close" in df.columns else None,
            "volume": pd.to_numeric(df.get("volume"), errors="coerce").values
                if "volume" in df.columns else None,
            "bid": pd.to_numeric(df.get("bid"), errors="coerce").values
                if "bid" in df.columns else None,
            "ask": pd.to_numeric(df.get("ask"), errors="coerce").values
                if "ask" in df.columns else None,
            "bid_size": pd.to_numeric(df.get("bid_size"), errors="coerce").values
                if "bid_size" in df.columns else None,
            "ask_size": pd.to_numeric(df.get("ask_size"), errors="coerce").values
                if "ask_size" in df.columns else None,
            "delta": pd.to_numeric(df.get("delta"), errors="coerce").values
                if "delta" in df.columns else None,
            "gamma": pd.to_numeric(df.get("gamma"), errors="coerce").values
                if "gamma" in df.columns else None,
            "theta": pd.to_numeric(df.get("theta"), errors="coerce").values
                if "theta" in df.columns else None,
            "vega": pd.to_numeric(df.get("vega"), errors="coerce").values
                if "vega" in df.columns else None,
            "rho": pd.to_numeric(df.get("rho"), errors="coerce").values
                if "rho" in df.columns else None,
            "iv": pd.to_numeric(
                df.get("implied_vol", df.get("iv")), errors="coerce"
            ).values if ("implied_vol" in df.columns or "iv" in df.columns) else None,
        }
    )
    return out.reindex(columns=_DAILY_OUTPUT_COLS)


def _pull_chain_minute(
    client: ThetaDataClient,
    ticker: str,
    exp: date,
    d: date,
    lo: float,
    hi: float,
) -> pd.DataFrame | None:
    """Pull one (expiration, day) minute panel via ``greeks/all``.

    Returns a DataFrame with one row per (strike, right, minute bar) in
    the strike window, projected to ``_OUTPUT_COLS``. ``last`` / ``volume``
    are not surfaced by greeks/all and remain null.

    Strike filtering happens *after* the fetch — the v3 server hangs
    when strike-filter params are sent on this endpoint (LOCK-37).
    """
    try:
        panel = client.option_greeks_all(
            symbol=ticker,
            expiration=exp,
            date_=d,
            interval=_INTRADAY_GREEKS_INTERVAL,
        )
    except Exception as e:  # noqa: BLE001
        log.debug(
            "greeks_all (1m) skipped",
            extra={
                "ctx": {
                    "ticker": ticker,
                    "exp": exp.isoformat(),
                    "date": d.isoformat(),
                    "err": repr(e),
                }
            },
        )
        return None

    if panel.empty or "strike" not in panel.columns or "right" not in panel.columns:
        return None

    df = _apply_strike_window(panel, lo, hi)
    if df is None or df.empty:
        return None

    if "timestamp" in df.columns:
        ts = pd.to_datetime(df["timestamp"], errors="coerce", utc=True)
    else:
        ts = pd.Series([pd.NaT] * len(df))

    out = pd.DataFrame(
        {
            "timestamp": ts.values,
            "ticker": ticker,
            "expiration": exp,
            "strike": df["strike_f"].astype(float).values,
            "right": df["right"].astype(str).str.upper().values,
            "bid": pd.to_numeric(df.get("bid"), errors="coerce").values,
            "ask": pd.to_numeric(df.get("ask"), errors="coerce").values,
            "bid_size": pd.to_numeric(df.get("bid_size"), errors="coerce").values
                if "bid_size" in df.columns else None,
            "ask_size": pd.to_numeric(df.get("ask_size"), errors="coerce").values
                if "ask_size" in df.columns else None,
            "last": None,
            "volume": None,
        }
    )
    return out.reindex(columns=_OUTPUT_COLS)


def _apply_strike_window(panel: pd.DataFrame, lo: float, hi: float) -> pd.DataFrame | None:
    """Filter ``panel`` to strikes within ``[lo, hi]``. Returns a copy with a
    parsed numeric ``strike_f`` column, or ``None`` if the result is empty.
    """
    df = panel.copy()
    df["strike_f"] = pd.to_numeric(df["strike"], errors="coerce")
    df = df[(df["strike_f"] >= lo) & (df["strike_f"] <= hi)]
    if df.empty:
        return None
    return df


# Note: :data:`INTRADAY_SYMBOLS` is intentionally defined locally rather
# than re-exporting :data:`TOP_5_INTRADAY` from ``universe.py``. The two
# tuples currently differ (TSLA in the universe vs. IWM here) — the
# cleanup PR that renames this module will reconcile them. Until then
# both names continue to mean what their docstrings say at their own
# call sites.


__all__ = [
    "INTRADAY_SYMBOLS",
    "USE_GREEKS_ALL_FOR_INTRADAY",
    "pull_ticker_day",
]
