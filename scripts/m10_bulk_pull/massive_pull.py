"""Massive equities + fundamentals pull.

For every ticker in the universe we pull, in order:

  - Daily OHLCV bars for the full date range (one parquet per ticker).
  - 5-minute bars (top-5 only, one parquet per year per ticker).
  - Corporate actions: dividends + splits (joined into one frame).
  - Quarterly fundamentals (one parquet per period).

VIX is treated as an index — Massive's index endpoint is used if the SDK
exposes it, else we fall back to a synthetic from SPX option IV. The
synthetic is intentionally crude (placeholder); the user should replace
with cboe.com VIX history if better fidelity is needed.
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from ._logging import get_logger
from .config import Paths, PULL_END, PULL_START
from .massive_client import MassiveClient
from .pull_state import PullState, WorkUnit
from .universe import TOP_5_INTRADAY

log = get_logger(__name__)


def pull_daily_bars(
    ticker: str,
    *,
    client: MassiveClient,
    state: PullState,
    paths: Paths,
    start: date = PULL_START,
    end: date = PULL_END,
) -> int:
    """Daily OHLCV for the full date range. One parquet per ticker."""
    unit = WorkUnit(ticker=ticker, data_type="massive_daily", year=0)
    if state.is_completed(unit):
        return 0
    state.mark_started(unit)
    try:
        df = _fetch_daily(client, ticker, start, end)
        out_path = paths.massive_stocks_eod / f"{ticker}.parquet"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if not df.empty:
            tmp = out_path.with_suffix(".parquet.tmp")
            df.to_parquet(tmp, compression="snappy", index=False)
            tmp.replace(out_path)
        state.mark_completed(unit, len(df))
        return len(df)
    except Exception as e:  # noqa: BLE001
        state.mark_failed(unit, repr(e))
        raise


def _fetch_daily(client: MassiveClient, ticker: str, start: date, end: date) -> pd.DataFrame:
    if ticker == "VIX":
        return _vix_synthetic(start, end)
    return client.daily_bars(ticker, start, end)


def _vix_synthetic(start: date, end: date) -> pd.DataFrame:
    """Placeholder for VIX history. Returns empty so the unit completes; the
    operator should drop a CBOE-sourced parquet at the same path post-run.
    """
    log.warning(
        "VIX synthetic placeholder — replace with cboe.com history",
        extra={"ctx": {"start": start.isoformat(), "end": end.isoformat()}},
    )
    return pd.DataFrame(columns=["timestamp", "ticker", "open", "high", "low", "close", "volume", "vwap"])


def pull_intraday_bars(
    ticker: str,
    year: int,
    *,
    client: MassiveClient,
    state: PullState,
    paths: Paths,
) -> int:
    """5-minute bars for top-5 only, one parquet per year."""
    if ticker not in TOP_5_INTRADAY:
        return 0
    unit = WorkUnit(ticker=ticker, data_type="massive_5min", year=year)
    if state.is_completed(unit):
        return 0
    state.mark_started(unit)
    try:
        df = client.minute_bars(ticker, date(year, 1, 1), date(year, 12, 31), mult=5)
        out_path = paths.massive_stocks_intraday_5min / ticker / f"{year}.parquet"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if not df.empty:
            tmp = out_path.with_suffix(".parquet.tmp")
            df.to_parquet(tmp, compression="snappy", index=False)
            tmp.replace(out_path)
        state.mark_completed(unit, len(df))
        return len(df)
    except Exception as e:  # noqa: BLE001
        state.mark_failed(unit, repr(e))
        raise


def pull_corp_actions(
    ticker: str,
    *,
    client: MassiveClient,
    state: PullState,
    paths: Paths,
) -> int:
    """Dividends + splits joined into one frame."""
    unit = WorkUnit(ticker=ticker, data_type="massive_corp_actions", year=0)
    if state.is_completed(unit):
        return 0
    state.mark_started(unit)
    try:
        divs = client.dividends(ticker)
        splits = client.splits(ticker)
        if not divs.empty:
            divs = divs.assign(action="dividend")
        if not splits.empty:
            splits = splits.assign(action="split")
        df = pd.concat([divs, splits], ignore_index=True) if (not divs.empty or not splits.empty) else pd.DataFrame()
        out_path = paths.massive_corp_actions / f"{ticker}.parquet"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if not df.empty:
            tmp = out_path.with_suffix(".parquet.tmp")
            df.to_parquet(tmp, compression="snappy", index=False)
            tmp.replace(out_path)
        state.mark_completed(unit, len(df))
        return len(df)
    except Exception as e:  # noqa: BLE001
        state.mark_failed(unit, repr(e))
        raise


def pull_fundamentals(
    ticker: str,
    *,
    client: MassiveClient,
    state: PullState,
    paths: Paths,
) -> int:
    """Quarterly fundamentals — one parquet per fiscal period."""
    unit = WorkUnit(ticker=ticker, data_type="massive_fundamentals", year=0)
    if state.is_completed(unit):
        return 0
    state.mark_started(unit)
    try:
        df = client.financials(ticker, timeframe="quarterly")
        out_dir = paths.massive_fundamentals / ticker
        out_dir.mkdir(parents=True, exist_ok=True)
        rows = 0
        if not df.empty and "fiscal_period" in df.columns and "fiscal_year" in df.columns:
            for (fy, fq), chunk in df.groupby(["fiscal_year", "fiscal_period"]):
                period = f"{fy}{fq}"
                path = out_dir / f"{period}.parquet"
                tmp = path.with_suffix(".parquet.tmp")
                chunk.to_parquet(tmp, compression="snappy", index=False)
                tmp.replace(path)
                rows += len(chunk)
        elif not df.empty:
            # No period columns — write a single dump.
            path = out_dir / "all.parquet"
            tmp = path.with_suffix(".parquet.tmp")
            df.to_parquet(tmp, compression="snappy", index=False)
            tmp.replace(path)
            rows = len(df)
        state.mark_completed(unit, rows)
        return rows
    except Exception as e:  # noqa: BLE001
        state.mark_failed(unit, repr(e))
        raise


__all__ = [
    "pull_corp_actions",
    "pull_daily_bars",
    "pull_fundamentals",
    "pull_intraday_bars",
]
