"""ThetaData intraday option-quote pull (top-5 only, one ticker per day).

Storage budget for intraday option chains is large — even the top-5 names
generate hundreds of MB per trading day. We restrict expiries to <= 90 DTE
and strikes to +/- 15% of underlying close, which captures the working set
that signal research actually consumes (front-month gamma + skew).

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
from .universe import TOP_5_INTRADAY

log = get_logger(__name__)

_OUTPUT_COLS = [
    "timestamp", "ticker", "expiration", "strike", "right",
    "bid", "ask", "bid_size", "ask_size", "last", "volume",
]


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

    rows: list[pd.DataFrame] = []
    for exp in expirations:
        try:
            strikes = client.list_strikes(ticker, exp)
        except Exception as e:  # noqa: BLE001
            log.warning(
                "list_strikes failed",
                extra={"ctx": {"ticker": ticker, "exp": exp.isoformat(), "err": repr(e)}},
            )
            continue

        lo = u_close * (1 - INTRADAY_STRIKE_WINDOW_PCT)
        hi = u_close * (1 + INTRADAY_STRIKE_WINDOW_PCT)
        in_window = [k for k in strikes if lo <= k <= hi]

        for strike in in_window:
            for right in ("C", "P"):
                contract_rows = _pull_contract_day(client, ticker, exp, strike, right, d)
                if contract_rows is not None and not contract_rows.empty:
                    rows.append(contract_rows)

    if not rows:
        return 0

    df = pd.concat(rows, ignore_index=True).reindex(columns=_OUTPUT_COLS)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".parquet.tmp")
    df.to_parquet(tmp, compression="snappy", index=False)
    tmp.replace(out_path)
    return len(df)


def _pull_contract_day(
    client: ThetaDataClient,
    ticker: str,
    exp: date,
    strike: float,
    right: str,
    d: date,
) -> pd.DataFrame | None:
    try:
        quotes = client.option_quote_minute(ticker, exp, strike, right, d)
        trades = client.option_trade_minute(ticker, exp, strike, right, d)
    except Exception as e:  # noqa: BLE001
        log.debug(
            "intraday contract skipped",
            extra={
                "ctx": {
                    "ticker": ticker, "exp": exp.isoformat(), "strike": strike,
                    "right": right, "err": repr(e),
                }
            },
        )
        return None
    if quotes.empty:
        return None

    df = quotes.copy()
    if not trades.empty:
        df = df.merge(
            trades[["ms_of_day", "price", "size"]].rename(
                columns={"price": "last", "size": "volume"}
            ),
            on="ms_of_day",
            how="left",
        )
    df["ticker"] = ticker
    df["expiration"] = exp
    df["strike"] = float(strike)
    df["right"] = right

    if "ms_of_day" in df.columns:
        # ms_of_day is millis since UTC midnight on `d`; convert to a UTC ts.
        df["timestamp"] = pd.to_datetime(d) + pd.to_timedelta(df["ms_of_day"], unit="ms")
    return df.reindex(columns=_OUTPUT_COLS)


__all__ = ["pull_ticker_day"]
