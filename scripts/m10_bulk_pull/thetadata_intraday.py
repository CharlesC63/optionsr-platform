"""ThetaData intraday option-quote pull (top-5 only, one ticker per day).

Storage budget for intraday option chains is large — even the top-5 names
generate hundreds of MB per trading day. We restrict expiries to <= 90 DTE
and strikes to +/- 15% of underlying close, which captures the working set
that signal research actually consumes (front-month gamma + skew).

The v3 strategy is to drive intraday I/O through the bulk
``/v3/option/history/greeks/all`` endpoint at ``interval=1m``. One request
returns every strike in the chain × every minute bar × the full greeks
panel (delta, gamma, theta, vega, rho, vanna, charm, vomma, speed, zomma,
color, ultima, implied_vol, …) plus bid/ask/bid_size/ask_size — for one
expiration on one date. Per-strike ``option_quote_minute`` /
``option_trade_minute`` calls would be ~5K requests per (ticker, day);
greeks/all collapses that to one call per active expiration.

Output: ``chains_intraday/{ticker}/{YYYY-MM-DD}.parquet`` (one file per
day) with snappy compression and a flat schema. ``last`` and ``volume``
are not surfaced by greeks/all and are left null; downstream consumers
that need trade prints can backfill via ``option_trade``.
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
from .universe import TOP_5_INTRADAY

log = get_logger(__name__)

_OUTPUT_COLS = [
    "timestamp", "ticker", "expiration", "strike", "right",
    "bid", "ask", "bid_size", "ask_size", "last", "volume",
]

_INTRADAY_GREEKS_INTERVAL = "1m"


def pull_ticker_day(
    ticker: str,
    d: date,
    *,
    client: ThetaDataClient,
    paths: Paths,
) -> int:
    """Pull intraday option quotes for ``ticker`` on ``d``. Returns row count."""
    if ticker not in TOP_5_INTRADAY:
        log.info(
            "skip non-top-5 intraday ticker",
            extra={"ctx": {"ticker": ticker, "date": d.isoformat()}},
        )
        return 0
    if not is_trading_day(d):
        return 0

    out_path = paths.theta_chains_intraday / ticker / f"{d.isoformat()}.parquet"
    if out_path.exists():
        log.info("skip existing intraday", extra={"ctx": {"path": str(out_path)}})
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

    rows: list[pd.DataFrame] = []
    for exp in expirations:
        frame = _pull_chain_minute(client, ticker, exp, d, lo, hi)
        if frame is not None and not frame.empty:
            rows.append(frame)

    if not rows:
        return 0

    df = pd.concat(rows, ignore_index=True).reindex(columns=_OUTPUT_COLS)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".parquet.tmp")
    df.to_parquet(tmp, compression="snappy", index=False)
    tmp.replace(out_path)
    return len(df)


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

    df = panel.copy()
    df["strike_f"] = pd.to_numeric(df["strike"], errors="coerce")
    df = df[(df["strike_f"] >= lo) & (df["strike_f"] <= hi)]
    if df.empty:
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
            "right": df["right"].astype(str).str.lower().values,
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


__all__ = ["pull_ticker_day"]
