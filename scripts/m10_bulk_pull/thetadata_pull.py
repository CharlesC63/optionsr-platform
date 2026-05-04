"""ThetaData EOD chains pull (one ticker, one year).

For each trading day in ``year`` we:

 1. Fetch the underlying close from Theta Terminal (one cheap call).
 2. List all expirations and keep those <= ``EOD_MAX_DTE_DAYS`` away.
 3. For each expiration, list strikes and keep those within
    ``EOD_STRIKE_WINDOW_PCT`` of underlying close.
 4. For each (exp, strike, right) pull EOD OHLC + greeks.

Per-day rows are accumulated in memory and flushed once per calendar
month to ``chains_eod/{ticker}/{year}/{MM}.parquet`` with snappy compression.
The output schema is intentionally flat so downstream parquet readers don't
need a custom decoder.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd

from ._calendar import trading_days, year_bounds
from ._logging import get_logger
from .config import (
    EOD_MAX_DTE_DAYS,
    EOD_STRIKE_WINDOW_PCT,
    Paths,
)
from .pull_state import PullState, WorkUnit
from .thetadata_client import ThetaDataClient

log = get_logger(__name__)


_OUTPUT_COLS = [
    "date", "ticker", "expiration", "strike", "right",
    "open", "high", "low", "close", "volume", "oi",
    "bid", "ask",
    "delta", "gamma", "theta", "vega", "rho", "iv",
    "underlying_close",
]


def pull_ticker_year(
    ticker: str,
    year: int,
    *,
    client: ThetaDataClient,
    state: PullState,
    paths: Paths,
) -> int:
    """Pull EOD chains for ``ticker`` in ``year``. Returns row count written."""
    unit = WorkUnit(ticker=ticker, data_type="theta_eod", year=year)
    if state.is_completed(unit):
        log.info("skip completed", extra={"ctx": {"ticker": ticker, "year": year}})
        return 0

    state.mark_started(unit)
    try:
        rows = _pull_year_rows(ticker, year, client)
    except Exception as e:  # noqa: BLE001 — re-raised after marking failed
        state.mark_failed(unit, repr(e))
        raise

    if not rows.empty:
        _write_monthly(rows, ticker, year, paths)
    state.mark_completed(unit, len(rows))
    return len(rows)


def _pull_year_rows(ticker: str, year: int, client: ThetaDataClient) -> pd.DataFrame:
    """Build the flat year-frame for ``ticker``. No file I/O here."""
    y_start, y_end = year_bounds(year)
    days = trading_days(y_start, y_end)
    if not days:
        return pd.DataFrame(columns=_OUTPUT_COLS)

    underlying = client.stock_eod(ticker, y_start, y_end)
    underlying_by_day = _index_underlying_by_day(underlying)

    all_expirations = client.list_expirations(ticker)

    out: list[pd.DataFrame] = []
    for d in days:
        u_close = underlying_by_day.get(d)
        if u_close is None or u_close <= 0:
            continue

        active = [e for e in all_expirations if e >= d and (e - d).days <= EOD_MAX_DTE_DAYS]
        for exp in active:
            try:
                strikes = client.list_strikes(ticker, exp)
            except Exception as e:  # noqa: BLE001
                log.warning(
                    "list_strikes failed",
                    extra={"ctx": {"ticker": ticker, "exp": exp.isoformat(), "err": repr(e)}},
                )
                continue

            lo = u_close * (1 - EOD_STRIKE_WINDOW_PCT)
            hi = u_close * (1 + EOD_STRIKE_WINDOW_PCT)
            in_window = [k for k in strikes if lo <= k <= hi]

            for strike in in_window:
                for right in ("C", "P"):
                    frame = _pull_contract_day(
                        client, ticker, exp, strike, right, d, u_close
                    )
                    if frame is not None and not frame.empty:
                        out.append(frame)

    if not out:
        return pd.DataFrame(columns=_OUTPUT_COLS)
    return pd.concat(out, ignore_index=True).reindex(columns=_OUTPUT_COLS)


def _index_underlying_by_day(df: pd.DataFrame) -> dict[date, float]:
    """Pull underlying close into a {date: close} dict."""
    if df.empty:
        return {}
    # ThetaData stock/eod uses 'date' (YYYYMMDD int) and 'close' columns.
    if "date" not in df.columns or "close" not in df.columns:
        return {}
    out: dict[date, float] = {}
    for raw_d, c in zip(df["date"].tolist(), df["close"].tolist()):
        try:
            s = str(int(raw_d))
            out[date(int(s[0:4]), int(s[4:6]), int(s[6:8]))] = float(c)
        except (ValueError, IndexError):
            continue
    return out


def _pull_contract_day(
    client: ThetaDataClient,
    ticker: str,
    exp: date,
    strike: float,
    right: str,
    d: date,
    u_close: float,
) -> pd.DataFrame | None:
    """Fetch EOD + greeks for a single contract on ``d`` and join into one row."""
    try:
        eod = client.option_eod(ticker, exp, strike, right, d, d)
        greeks = client.option_greeks(ticker, exp, strike, right, d, d)
    except Exception as e:  # noqa: BLE001
        log.debug(
            "contract pull skipped",
            extra={
                "ctx": {
                    "ticker": ticker, "exp": exp.isoformat(), "strike": strike,
                    "right": right, "date": d.isoformat(), "err": repr(e),
                }
            },
        )
        return None
    if eod.empty:
        return None

    e0 = eod.iloc[0].to_dict()
    g0 = greeks.iloc[0].to_dict() if not greeks.empty else {}

    return pd.DataFrame(
        [
            {
                "date": d,
                "ticker": ticker,
                "expiration": exp,
                "strike": float(strike),
                "right": right,
                "open": _f(e0.get("open")),
                "high": _f(e0.get("high")),
                "low": _f(e0.get("low")),
                "close": _f(e0.get("close")),
                "volume": _i(e0.get("volume")),
                "oi": _i(e0.get("open_interest", e0.get("oi"))),
                "bid": _f(e0.get("bid")),
                "ask": _f(e0.get("ask")),
                "delta": _f(g0.get("delta")),
                "gamma": _f(g0.get("gamma")),
                "theta": _f(g0.get("theta")),
                "vega": _f(g0.get("vega")),
                "rho": _f(g0.get("rho")),
                "iv": _f(g0.get("iv", g0.get("implied_vol"))),
                "underlying_close": float(u_close),
            }
        ]
    )


def _f(v: object) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None  # filter NaN


def _i(v: object) -> int | None:
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _write_monthly(df: pd.DataFrame, ticker: str, year: int, paths: Paths) -> None:
    """Partition ``df`` by month and emit one parquet per month."""
    if df.empty:
        return
    out_dir = paths.theta_chains_eod / ticker / str(year)
    out_dir.mkdir(parents=True, exist_ok=True)
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    for month, chunk in df.groupby(df["date"].dt.month):
        path = out_dir / f"{int(month):02d}.parquet"
        # Atomic write via tmp file so a crash mid-write never leaves a
        # half-written file in place.
        tmp = path.with_suffix(".parquet.tmp")
        chunk.to_parquet(tmp, compression="snappy", index=False)
        Path(tmp).replace(path)


__all__ = ["pull_ticker_year"]
